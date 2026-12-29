"""Automatic capture uses only the latest successful evidence per approved command."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from lib.harness.dispatch import session_auto_evidence as capture
from lib.harness.task_graph.model import TaskGraphError


def pair(command='check', cid='c', code=0):
    return [dict(type='response_item', payload=dict(type='function_call', name='exec_command',
                namespace='functions', call_id=cid, arguments=json.dumps(dict(cmd=command)))),
            dict(type='response_item', payload=dict(type='function_call_output', call_id=cid,
                output=json.dumps(dict(exit_code=code, output='ok'))))]


class AutoEvidenceTest(unittest.TestCase):
    def setUp(self):
        self.temp = str(Path(self.enterContext(TemporaryDirectory())).resolve())
        self.root = Path(self.temp) / 'project'
        self.root.mkdir()
        self.storage = Path(self.temp) / 'private'
        self.storage.mkdir(mode=0o700)
        from lib.harness.dispatch import session_flow
        self.enterContext(patch.object(session_flow, 'user_storage_root', return_value=self.storage))
        for pm in ('codex:owner', 'codex:other'):
            with session_flow._plan(self.root, pm, write=True) as (_, save):
                save()
        self.binding = dict(marker='xy-current', agent='child', thread='thread', workspace=str(self.root))

    def prepare(self, events, commands=None):
        return capture.prepare(self.root, 'codex:owner', self.binding, events, commands or ['check'])

    def test_capture_roundtrip_and_identical_retry(self):
        runs, bodies, _ = self.prepare(pair())
        capture.publish(self.root, runs, bodies)
        self.assertEqual(capture.read(self.root, runs[0]['path']), bodies[0])
        capture.publish(self.root, runs, bodies)
        self.assertEqual(runs[0]['agent_id'], 'child')
        other, _, _ = capture.prepare(self.root, 'codex:other', self.binding, pair(), ['check'])
        self.assertNotEqual(other[0]['path'], runs[0]['path'])

    def test_receipt_identity_depends_on_the_binding_and_selected_pairs_only(self):
        runs, bodies, ids = self.prepare(pair())
        progress = dict(type="event_msg", payload=dict(type="progress", text="ordinary output"))
        self.assertEqual((runs, bodies, ids), self.prepare([progress, *pair("other", "d"), *pair()]))
        different, _, _ = self.prepare(pair(cid="different"))
        self.assertNotEqual(Path(runs[0]["path"]).parent, Path(different[0]["path"]).parent)
        self.binding["marker"] = "next"
        new, _, _ = self.prepare(pair())
        self.assertNotEqual(runs[0]["path"], new[0]["path"])

    def test_saved_result_requires_one_literal_call_and_unmodified_display(self):
        from lib.hosts.native_processes import codex_shell_arguments
        start = 'const r=await tools.exec_command({cmd:"check"});'
        call = dict(type="custom_tool_call", name="exec")
        for tail in ("text(r)", "store('check',r);text(r);"):
            self.assertEqual({"cmd": "check"}, codex_shell_arguments(dict(call, input=start + tail)))
        for tail in ("text(r.output)", "store('c',other);text(r)", "text(other)", "r.exit_code=0;text(r)",
                     "await tools.exec_command({});text(r)", "text(load('check'))"):
            self.assertIsNone(codex_shell_arguments(dict(call, input=start + tail)))

    def test_unrelated_command_cannot_reuse_selected_id(self):
        with self.assertRaises(TaskGraphError):
            self.prepare(pair() + pair("unrelated"))
        runs, _, ids = self.prepare(pair() + pair("other", "d"), ["check", "other"])
        self.assertEqual(frozenset({"c", "d"}), ids)
        self.assertEqual(["check", "other"], [r["command"] for r in runs])

    def test_reject_missing_failed_and_duplicate_ids_but_accept_local_retry_and_reordering(self):
        for events in ([], pair() + pair(), pair(code=1), pair() + [pair()[1]],
                       [pair()[1], pair()[0]]):
            with self.subTest(events=events), self.assertRaises(TaskGraphError):
                self.prepare(events)
        self.assertEqual({'other'}, self.prepare(pair() + pair(cid='other'))[2])
        runs, _, _ = self.prepare(pair('second', 'b') + pair('first', 'a'), ['first', 'second'])
        self.assertEqual(['first', 'second'], [r['command'] for r in runs])
        self.assertEqual(list(self.storage.rglob('*.jsonl')), [])

    def test_refuse_path_escape_conflict_and_symlink(self):
        runs, bodies, _ = self.prepare(pair())
        capture.publish(self.root, runs, bodies)
        path = Path(runs[0]['path'])
        path.write_bytes(b'conflict')
        with self.assertRaises(TaskGraphError):
            capture.publish(self.root, runs, bodies)
        self.assertEqual(path.read_bytes(), b'conflict')
        with self.assertRaises(TaskGraphError):
            capture.read(self.root, self.root / 'arbitrary.jsonl')
        path.unlink()
        path.symlink_to(self.root / 'elsewhere')
        with self.assertRaises((TaskGraphError, ValueError)):
            capture.publish(self.root, runs, bodies)

    def test_claude_pair_and_background_rejection(self):
        call = dict(type='assistant', cwd=str(self.root), message=dict(content=[
            dict(type='tool_use', name='Bash', id='bash', input=dict(command='check'))]))
        result = dict(type='user', cwd=str(self.root), message=dict(content=[
            dict(type='tool_result', tool_use_id='bash', is_error=False, content='ok')]))
        runs, bodies, ids = self.prepare([call, result])
        self.assertEqual(frozenset({call["message"]["content"][0]["id"]}), ids)
        self.assertEqual([call, result], [json.loads(row) for row in bodies[0].splitlines()])
        self.assertIs(type(runs[0]['exit_code']), int)
        self.assertEqual(0, runs[0]['exit_code'])
        response = result['message']['content'][0]
        explicit = dict(result, toolUseResult=dict(interrupted=False, exitCode=0),
                        message=dict(content=[dict(response, exit_code=0)]))
        confirmed, _, _ = self.prepare([call, explicit])
        self.assertEqual(confirmed[0]['exit_code'], 0)
        self.assertNotEqual(confirmed[0]['sha256'], runs[0]['sha256'])
        for field in ('exitCode', 'exit_code', 'interrupted'):
            for value in ((True,) if field == 'interrupted' else (1, False, '0')):
                fields = {field: value}
                for invalid in (dict(result, toolUseResult=fields),
                                dict(result, message=dict(content=[dict(response, **fields)]))):
                    with self.subTest(invalid=invalid), self.assertRaises(TaskGraphError):
                        self.prepare([call, invalid])
        for flag in (True, None, 0, 'false'):
            invalid = dict(response, is_error=flag)
            if flag is None:
                invalid.pop('is_error')
            with self.subTest(flag=flag), self.assertRaises(TaskGraphError):
                self.prepare([call, dict(result, message=dict(content=[invalid]))])
        with self.assertRaises(TaskGraphError):
            self.prepare([call, dict(result, cwd=self.temp)])
        with self.assertRaises(TaskGraphError):
            self.prepare([call, dict(result, message=dict(content=[dict(response, tool_use_id='other')]))])
        call['message']['content'][0]['input']['run_in_background'] = True
        with self.assertRaises(TaskGraphError):
            self.prepare([call, result])

    def observe(self, data, *, runtime_error=False):
        from lib.harness.dispatch import session_native
        binding = dict(self.binding, kind='writer', profile=dict(mode='injected', role='xy-backend',
                       selector='xy-backend', host='codex'))
        turns = ['READY xy-current', 'DELIVERED xy-current']
        work = [dict(type='event_msg', payload=dict(type='task_started', turn_id='work')),
                *pair(), dict(type='event_msg', payload=dict(type='task_complete', turn_id='work',
                                                           last_agent_message=turns[-1]))]
        # The actual host returns a complete final turn. Publication can verify bytes without a second replay.
        with patch.object(session_native.native_generation, 'read', return_value=(turns, work, work),
                          side_effect=TaskGraphError('runtime rejected') if runtime_error else None):
            return session_native.observe(self.root, 'codex:owner', binding, 'DELIVERED', data,
                                          approved_commands=['check'])

    def test_explicit_opt_in_and_empty_runs_do_not_authorize(self):
        self.assertEqual('pm', self.observe({})['source'])
        for data in (dict(auto_evidence=1), dict(auto_evidence=True, runs=[])):
            with self.subTest(data=data), self.assertRaises((TaskGraphError, KeyError)):
                self.observe(data)
        self.assertEqual(list(self.storage.rglob('*.jsonl')), [])
        data = dict(auto_evidence=True)
        self.observe(data)
        self.assertEqual(len(data['runs']), 1)

    def test_publication_checks_all_bytes_before_returning_runs(self):
        data = dict(auto_evidence=True)
        with patch.object(capture, 'read', return_value=b'changed after publication'):
            with self.assertRaisesRegex(TaskGraphError, 'published automatic evidence changed'):
                self.observe(data)
        self.assertNotIn('runs', data)
        self.observe(data)
        self.assertEqual(len(data['runs']), 1)

    def test_joint_batch_rejects_missing_changed_or_reordered_bytes_before_writing(self):
        runs, bodies, _ = self.prepare(pair() + pair('other', 'other'), ['check', 'other'])
        for invalid in (bodies[:1], [bodies[0], b'changed'], bodies[::-1]):
            with self.assertRaises(TaskGraphError):
                capture.publish(self.root, runs, invalid)
            self.assertEqual(list(self.storage.rglob('*.jsonl')), [])
        capture.publish(self.root, runs, bodies)
        self.assertEqual([capture.read(self.root, r['path']) for r in runs], bodies)

    def test_runtime_rejection_never_publishes_or_fills_runs(self):
        data = dict(auto_evidence=True)
        with self.assertRaisesRegex(TaskGraphError, 'runtime rejected'):
            self.observe(data, runtime_error=True)
        self.assertNotIn('runs', data)
        self.assertEqual(list(self.storage.rglob('*.jsonl')), [])

    def test_wrong_workspace_and_background_receipts_fail_before_publish(self):
        events = pair()
        events[0]['payload']['arguments'] = json.dumps(dict(cmd='check', workdir='/wrong'))
        with self.assertRaises(TaskGraphError):
            self.prepare(events)
        events = pair()
        events[1]['payload']['output'] = json.dumps(dict(exit_code=0, output='ok', session_id=12))
        with self.assertRaises(TaskGraphError):
            self.prepare(events)
        self.assertEqual(list(self.storage.rglob('*.jsonl')), [])

    def test_capture_stays_in_current_workflow_and_rejects_other_project(self):
        from lib.harness.dispatch import session_flow
        runs, bodies, _ = self.prepare(pair())
        path = Path(runs[0]['path'])
        self.assertTrue(path.is_relative_to(session_flow.location(self.root, 'codex:owner')))
        self.assertIn(capture.records.digest(str(self.root).encode()), path.parts)
        capture.publish(self.root, runs, bodies)
        other = self.root.with_name('other-project')
        other.mkdir()
        with self.assertRaises(TaskGraphError):
            capture.read(other, path)
        session = session_flow.location(self.root, 'codex:owner')
        moved = session.with_name('moved-original')
        session.rename(moved)
        session.symlink_to(moved, target_is_directory=True)
        with self.assertRaises((TaskGraphError, OSError, ValueError)):
            capture.read(self.root, path)
