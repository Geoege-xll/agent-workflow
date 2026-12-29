"""Native session continuity: original physical histories and real package entry points.

Host events in the protocol fixtures are synthetic. The package tests run both
actual product ZIPs and their unmodified native hooks/CLI, without a live model
or writing the system account's transcript/guard directories.
"""
from contextlib import redirect_stdout
import json
import io
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import threading
import shutil
import unittest
from unittest.mock import patch
from uuid import uuid4
import zipfile

from lib.harness.dispatch import harness_cli, private_storage, session_flow, session_pm, session_roles, session_storage
from lib.harness.dispatch import write_guard
from lib.hosts import document_receipts, host_events
from lib.maintenance import workflow
from lib.runtime import record_io
from lib.runtime.contracts import Fault, TaskGraphError
from lib.runtime.platform_fs import directory_lock
from plugins import runtime_store
from platforms.claude.hooks import session_start as claude_hook
from tests.harness.dispatch import test_session_native, test_session_pm
from tests.harness.dispatch.session_fixtures import pm_decision, user_turn
from tests.packaging.test_plugin_delivery import builder, isolated_environment
from tests.packaging.test_runtime_store import build_pair


class NativeLayout:
    def __init__(self, home, host):
        self.config = home / ('.codex' if host == 'codex' else '.claude')
        self.host = host
        self.plugins = self.config / 'plugins'
        self.data = self.plugins / 'data'
        self.data.mkdir(parents=True, exist_ok=True)

    def market(self, name, version='0.4.52'):
        root = self.data / ('xy-workflow-' + name)
        root.mkdir(mode=0o700, exist_ok=True)
        entry = self.plugins / 'cache' / name / 'xy-workflow' / version
        entry.mkdir(parents=True, exist_ok=True)
        return root, entry

    @staticmethod
    def locator(data, entry, project, pm):
        folder = data / 'sessions'
        folder.mkdir(mode=0o700, exist_ok=True)
        body = session_storage._session_binding(entry, project, pm, data)
        path = folder / (record_io.digest(body) + '.json')
        private_storage.store_bytes(path, body)
        return path


class ProtocolContinuityTest(unittest.TestCase):
    def fixture(self):
        instance = test_session_native.NativeSessionTest()
        self.addCleanup(instance.doCleanups)
        instance.setUp()
        return instance

    def test_maintenance_cannot_infer_a_verdict_from_reviewer_readiness(self):
        fixture = self.fixture()
        layout = NativeLayout(fixture.home, 'codex')
        old, first_entry = layout.market('initial')
        new, next_entry = layout.market('replacement')
        root, pm = fixture.root, fixture.pm
        generation = session_storage.register(old, root, pm, first_entry, 'a' * 64)
        with patch.object(session_flow, 'user_storage_root', return_value=old), session_storage.invocation(generation):
            fixture.start_review()
            folder = session_flow.location(root, pm)
        session_storage.register(new, root, pm, next_entry, 'b' * 64)
        with patch.object(session_flow, 'user_storage_root', return_value=new):
            self.assertEqual(folder, session_flow.location(root, pm))
            pending = workflow.recover_plan(new, 'codex', root, pm, session_roles.PACKAGE, '0' * 64)
        self.assertEqual('reviewing', pending['original']['tasks'][0]['status'])
        self.assertEqual([], pending['receipts'])
        self.assertTrue(any(row['id'] == 'A' and row['action'] == 'review' for row in pending['pending_receipts']))

    def test_targeted_maintenance_stop_requires_original_receipt(self):
        fixture = self.fixture()
        layout = NativeLayout(fixture.home, 'codex')
        data, entry = layout.market('targeted')
        root, pm = fixture.root, fixture.pm
        generation = session_storage.register(data, root, pm, entry, 'a' * 64)
        self.enterContext(patch.object(session_flow, 'user_storage_root', return_value=data))
        with session_storage.invocation(generation):
            fixture.start_review()
        pointer = session_flow.location(root, pm) / 'plan.json'
        original = pointer.read_bytes()

        def recover(task):
            return workflow.recover_plan(data, 'codex', root, pm, session_roles.PACKAGE, '0' * 64,
                                         stopped_task=task)

        for task in ('absent', 'A'):
            with self.assertRaises(TaskGraphError):
                recover(task)
            self.assertEqual(original, pointer.read_bytes())
        fixture.finish('STOPPED')
        with patch.object(session_flow, '_recover_stopped', side_effect=AssertionError('unscoped recovery')):
            self.assertEqual(recover('A')['receipts'], [dict(id='A', action='stop', status='failed')])
        after = pointer.read_bytes()
        with self.assertRaises(TaskGraphError):
            recover('A')
        self.assertEqual(after, pointer.read_bytes())

    def test_targeted_stop_rechecks_binding_and_pending_guard_before_any_recovery(self):
        fixture = self.fixture()
        data, entry = NativeLayout(fixture.home, 'codex').market('stop-race')
        root, pm = fixture.root, fixture.pm
        generation = session_storage.register(data, root, pm, entry, 'a' * 64)
        self.enterContext(patch.object(session_flow, 'user_storage_root', return_value=data))
        self.enterContext(session_storage.invocation(generation))
        fixture.start_review()
        pointer = session_flow.location(root, pm) / 'plan.json'
        owner = pm + '/B/1/1'
        guard = dict(owner=owner, token=write_guard.acquire(root, owner, ['ddl:orders']))
        change = session_flow.change

        def race(*args, **kwargs):
            # Publish B's interrupted release after the maintenance read, before the write lock.
            with session_flow._plan(root, pm, write=True) as (state, save):
                state['recover_guard'] = guard
                if replaced:
                    state['tasks']['A']['binding']['marker'] = 'xy-' + 'f' * 32
                save()
            before = pointer.read_bytes()
            with patch.object(private_storage, 'save_plan', wraps=private_storage.save_plan) as publish:
                try:
                    return change(*args, **kwargs)
                finally:
                    self.assertEqual(0, publish.call_count)
                    self.assertEqual(before, pointer.read_bytes())
                    write_guard.held(root, **guard, locks=['ddl:orders'])

        for replaced in (False, True):
            with self.subTest(replaced=replaced), patch.object(session_flow, 'change', side_effect=race):
                with self.assertRaises(TaskGraphError) as failure:
                    workflow.recover_plan(data, 'codex', root, pm, session_roles.PACKAGE, '0' * 64,
                                          stopped_task='A')
                self.assertEqual(Fault.CHANGED, failure.exception.code)
                self.assertIn('binding changed' if replaced else 'pending', str(failure.exception))
            with session_flow._plan(root, pm, write=True) as (state, save):
                self.assertEqual(guard, state.pop('recover_guard'))
                save()

    def test_original_codex_auto_receipts_document_gate_and_reverse_switch(self):
        fixture = self.fixture()
        layout = NativeLayout(fixture.home, 'codex')
        old, old_entry = layout.market('initial')
        new, new_entry = layout.market('replacement')
        selected = [old]
        self.enterContext(patch.object(session_flow, 'user_storage_root', side_effect=lambda: selected[0]))
        pm, root = fixture.pm, fixture.root
        old_locator = layout.locator(old, old_entry, root, pm)
        def recover():
            # The ordinary Harness recovery route accepts only {}, without an id.
            output = io.StringIO()
            with io.TextIOWrapper(io.BytesIO(b'{}')) as stdin, patch('sys.stdin', stdin), redirect_stdout(output):
                harness_cli.main(root, {'host': 'codex'}, 'write', ['session-recover'])
            return json.loads(output.getvalue())
        topic, index, draft, projection = fixture.prepare_topic()
        projection = dict(controlled_document_projection=projection)
        fixture.spec.update(drafts={topic.relative_to(root).as_posix(): draft}, **projection)
        # Simulate the pre-fix writer: the original directory and receipt paths
        # were set by the marketplace, not by the new history locator.
        with patch.object(session_storage, 'namespace', return_value=None):
            proposal = fixture.cli('propose', task=fixture.spec)
            fixture.cli('authorize', decision=pm_decision(proposal))
            approval = fixture.launch('author')['approval']
            (fixture.workspace / 'board').write_text('board')
            fixture.finish('DELIVERED')
            self.assertEqual('awaiting_qa', fixture.cli('deliver', auto_evidence=True)['status'])
            original = session_flow.location(root, pm)
        previous = private_storage.read_plan(original / 'plan.json')
        pointer = (original / 'plan.json').read_bytes()
        runs = previous['tasks']['A']['delivery']['runs']
        self.assertTrue(Path(runs[0]['path']).is_relative_to(original))
        selected[0] = new
        self.assertEqual(original, session_flow.location(root, pm))
        self.assertEqual('awaiting_qa', fixture.cli('view')['tasks'][0]['status'])
        with self.assertRaisesRegex(TaskGraphError, 'read-only'):
            recover()
        generation = session_storage.register(new, root, pm, new_entry, 'f' * 64)
        self.assertEqual(pointer, (original / 'plan.json').read_bytes())
        self.assertTrue(old_locator.is_file())
        self.assertFalse((new / 'workflows' / original.name).exists())
        with session_flow._plan(root, pm, write=False) as (same, _):
            self.assertEqual(previous, same)
        # In-flight protection and maintenance resolve the same original ledger.
        with self.assertRaisesRegex(RuntimeError, '在途'):
            runtime_store._check_workflows(new, host='codex')
        preview = workflow.preview(new, 'codex', 'cleanup')
        self.assertTrue(any(row['path'] == str(original) for row in preview['retained']))
        with session_storage.invocation(generation):
            recover()
            fixture.launch('independent-audit')
            fixture.finish('PASS')
            with session_storage.invocation(None):
                settled = workflow.recover_plan(new, 'codex', root, pm, session_roles.PACKAGE, '0' * 64)
                self.assertEqual('accepted', settled['original']['tasks'][0]['status'])
                self.assertEqual('review', settled['receipts'][0]['action'])
            receipt = private_storage.read_plan(original / 'plan.json')['tasks']['A']['review']['sha256']
            fixture.cli('documents', **projection)
            topic.write_text(draft.replace('版本: none', '版本: v1')
                             + '\n## 验收结果与当前已交付行为\n看板显示订单。\n'
                             + '\n## 批准依据与必要证据\n- 批准依据: ' + approval + '\n- 验收证据: ' + receipt + '\n')
            with self.assertRaises(TaskGraphError):
                fixture.cli('close', **projection)
            index.write_text('# 项目\n## 主题目录\n- [看板](plans/export.md)\n')
            fixture.cli('close', **projection)
        self.assertEqual('closed', session_pm.check(root, pm, ['report', 'A'])['status'])
        self.assertFalse(write_guard.view(root))
        after = private_storage.read_plan(original / 'plan.json')
        self.assertEqual(runs, after['tasks']['A']['delivery']['runs'])
        self.assertEqual(previous['consumed'], after['consumed'])
        selected[0] = old
        self.assertEqual('closed', fixture.cli('view')['tasks'][0]['status'])
        with session_storage.invocation(generation), self.assertRaisesRegex(TaskGraphError, 'read-only'):
            recover()
        reversed_generation = session_storage.register(old, root, pm, old_entry, 'e' * 64)
        self.assertNotEqual(generation, reversed_generation)
        with session_storage.invocation(reversed_generation):
            recover()
        self.assertEqual('closed', session_pm.check(root, pm, ['report', 'A'])['status'])
        self.assertEqual(original, session_flow.location(root, pm))
        self.assertFalse((new / 'workflows' / original.name).exists())
        self.assertEqual('e' * 64, session_storage._record(layout.data, original.name)['entry_sha256'])

    def test_claude_original_native_delivery_then_fresh_reviewer(self):
        fixture = self.fixture()
        layout = NativeLayout(fixture.home, 'claude')
        old, old_entry = layout.market('previous')
        new, new_entry = layout.market('next')
        pm = 'claude:' + fixture.owner
        layout.locator(old, old_entry, fixture.root, pm)
        selected = [old]
        real_namespace = session_storage.namespace
        self.enterContext(patch.object(session_flow, 'user_storage_root', side_effect=lambda: selected[0]))
        self.enterContext(patch.object(session_storage, 'namespace', side_effect=lambda data, host:
            None if selected[0] == old else real_namespace(data, host)))
        fixture.host = fixture.packaged.return_value = 'claude'
        fixture.pm = pm
        self.enterContext(patch.dict(os.environ, CLAUDE_CODE_SESSION_ID=fixture.owner))
        logs = fixture.home / '.claude/projects'
        self.enterContext(patch.object(host_events, '_claude_projects', return_value=logs))
        user_turn(fixture.home, fixture.root, pm, '请实现星河看板')
        parent = next(logs.rglob('*.jsonl'))
        proposal = fixture.cli('propose', task=fixture.spec)
        fixture.cli('authorize', decision=pm_decision(proposal))

        def complete(kind, result):
            start = fixture.cli('start', mode='named', capacity={'host_available_subagents': 1})
            self.assertEqual(kind, start['kind'])
            agent = 'agent-' + kind
            workspace = Path(start['workspace'])
            child = parent.parent / fixture.owner / 'subagents' / f'agent-{agent}.jsonl'
            child.parent.mkdir(parents=True, exist_ok=True)
            fixture.cli('bind', agent=agent)
            if kind == 'writer':
                (workspace / 'board').write_text(fixture.content)

            def event(role, block, **metadata):
                return dict(type=role, uuid=str(uuid4()), sessionId=fixture.owner, agentId=agent,
                            cwd=str(workspace), isSidechain=True, message=dict(role=role, content=[block], **metadata))

            uid = 'toolu_' + kind
            fixture.append(child,
                event('assistant', dict(type='tool_use', name='Bash', id=uid,
                      input=dict(command='cat board')), stop_reason='tool_use'),
                event('user', dict(type='tool_result', tool_use_id=uid, is_error=False,
                      content=(workspace / 'board').read_text())),
                event('assistant', dict(type='text', text=fixture.terminal(result, start['marker'])),
                      id='msg_' + kind, stop_reason='end_turn'))
            return agent

        writer = complete('writer', 'DELIVERED')
        self.assertEqual('awaiting_qa', fixture.cli('deliver', auto_evidence=True)['status'])
        path = session_flow.location(fixture.root, pm)
        original = private_storage.read_plan(path / 'plan.json')['tasks']['A']['delivery']
        selected[0] = new
        generation = session_storage.register(new, fixture.root, pm, new_entry, 'a' * 64)
        self.assertEqual(path, session_flow.location(fixture.root, pm))
        self.assertEqual('awaiting_qa', fixture.cli('view')['tasks'][0]['status'])
        with session_storage.invocation(generation):
            reviewer = complete('reviewer', 'PASS')
            self.assertNotEqual(writer, reviewer)
            self.assertEqual('accepted', fixture.cli('review', verdict='PASS', auto_evidence=True)['status'])
            fixture.cli('close', controlled_document_projection=fixture.spec['controlled_document_projection'])
        self.assertEqual('closed', session_pm.check(fixture.root, pm, ['report', 'A'])['status'])
        task = private_storage.read_plan(path / 'plan.json')['tasks']['A']
        self.assertEqual(original, task['delivery'])
        for receipt, agent in ((task['delivery'], writer), (task['review'], reviewer)):
            run, = receipt['runs']
            self.assertEqual(agent, run['agent_id'])
            self.assertEqual(run['sha256'], record_io.digest(Path(run['path']).read_bytes()))

    def test_claude_document_correction_keeps_original_write_chain_across_markets(self):
        fixture = test_session_pm.SessionPMTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        layout = NativeLayout(fixture.entry.parent, 'claude')
        old, first_entry = layout.market('doc-old')
        new, next_entry = layout.market('doc-new')
        root, pm = fixture.root, fixture.pm
        selected = [old]
        self.enterContext(patch.object(session_flow, 'user_storage_root', side_effect=lambda: selected[0]))
        def register(data, entry, pin):
            generation = session_storage.register(data, root, pm, entry, pin)
            # 模拟 SessionStart 的原生定位器发布，文档检查及写入回执校验均走真实 Harness。
            value = json.loads(session_storage._session_binding(entry, root, pm, data))
            value[0] = 2
            value.append(generation)
            body = json.dumps(value, separators=(',', ':')).encode()
            directory = data / 'sessions'
            directory.mkdir(mode=0o700, exist_ok=True)
            locator = directory / (record_io.digest(body) + '.json')
            private_storage.store_bytes(locator, body)
            return generation, locator

        old_generation, old_record = register(old, first_entry, 'a' * 64)
        digest = fixture.docs.accepted()
        body = dict(id='export', **fixture.docs.projection)
        path = fixture.docs.topic
        name = path.relative_to(root).as_posix()
        arguments = ['document', 'export', name]
        with session_storage.invocation(old_generation):
            fixture.plan('accepted')
            session_flow.change(root, pm, 'documents', body)
        preflight = fixture.check(*arguments)
        def command(entry, record):
            return shlex.join(['/bin/bash', '-p', str(entry / 'plugins/xy-harness'), 'read',
                               '--session-data', str(record), '--pm-id', pm, 'session-pm-check', *arguments])
        folder = fixture.projects / 'project'
        folder.mkdir(parents=True)
        log = folder / (pm[7:] + '.jsonl')
        def tool(name, args, result):
            cid = str(uuid4())
            def event(role, block, **kwargs):
                return dict(sessionId=pm[7:], cwd=str(root), isSidechain=False, type=role,
                            message=dict(role=role, content=[block]), **kwargs)
            test_session_native.NativeSessionTest.append(log,
                event('assistant', dict(type='tool_use', id=cid, name=name, input=args), uuid=cid),
                event('user', dict(type='tool_result', tool_use_id=cid, is_error=False),
                      parentUuid=cid, uuid=str(uuid4()), toolUseResult=result))
        original_command = command(first_entry, old_record)
        tool('Bash', dict(command=original_command), dict(stdout=json.dumps(preflight)))
        content = '待修正'
        path.write_text(content)
        tool('Write', dict(file_path=str(path), content=content),
             dict(filePath=str(path), content=content, originalFile=None))
        with session_storage.invocation(old_generation), self.assertRaises(TaskGraphError):
            session_flow.change(root, pm, 'close', body)
        selected[0] = new
        next_generation, next_record = register(new, next_entry, 'b' * 64)
        result = fixture.check(*arguments)
        self.assertEqual(preflight['document_generation'], result['document_generation'])
        self.assertEqual(record_io.digest(content.encode()), result['before'])
        # 一个无关的定位器不能因为相同 PM 输出或文件内容而获得回执能力。
        original_log = log.read_text()
        log.write_text(original_log.replace(str(old_record), str(old_record.with_name('0' * 64 + '.json'))))
        with self.assertRaises(TaskGraphError):
            fixture.check(*arguments)
        log.write_text(original_log)
        tool('Bash', dict(command=command(next_entry, next_record)), dict(stdout=json.dumps(result)))
        final = (test_session_pm.delivery_fixtures.DRAFT.replace('版本: none', '版本: v1')
                 + '\n## 验收结果与当前已交付行为\n订单可导出。\n'
                 + '\n## 批准依据与必要证据\n- 批准依据: ' + fixture.docs.task['approval']['digest']
                 + '\n- 验收证据: ' + digest + '\n')
        path.write_text(final)
        tool('Write', dict(file_path=str(path), content=final),
             dict(filePath=str(path), content=final, originalFile=content))
        self.assertEqual(record_io.digest(final.encode()), fixture.check(*arguments)['before'])
        fixture.docs.index.write_text('# 项目\n## 主题目录\n- [导出](plans/export.md)\n')
        with session_storage.invocation(next_generation):
            session_flow.change(root, pm, 'close', body)
        self.assertEqual('closed', fixture.check('report', 'export')['status'])
        self.assertFalse(write_guard.view(root))


class BoundaryTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.project = self.home / 'project'
        self.project.mkdir()

    def test_codex_remount_preserves_legacy_plan_and_receipts(self):
        layout = NativeLayout(self.home, 'codex')
        base, entry = layout.market('before', '0.4.51')
        data, replacement = layout.market('after')
        owner = str(uuid4())
        pm = 'codex:' + owner
        project = self.project
        folder = base / 'workflows' / session_storage._key(project, pm)
        folder.mkdir(mode=0o700, parents=True)
        folder.parent.chmod(0o700)
        pointer = folder / 'plan.json'
        state = dict(identity=[str(project), private_storage.node_identity(project), pm],
                     tasks={}, history=[], proposals={}, anchors={}, agents=[], consumed=[],
                     runtime_origins={str(entry): 'a' * 64})
        private_storage.save_plan(pointer, state)
        before = pointer.read_bytes()
        sessions = base / 'sessions'
        sessions.mkdir(mode=0o700)
        binding = json.loads(session_storage._session_binding(entry, project, pm, base))
        for node in binding[4][1:]:
            node[1] += 1
        body = json.dumps(binding, separators=(',', ':')).encode()
        original = sessions / (record_io.digest(body) + '.json')
        private_storage.store_bytes(original, body)
        entry.rmdir()  # Host has already removed the old marketplace package.
        logs = layout.config / 'sessions'
        log = logs / '2026/02/01' / f'rollout-example-{owner}.jsonl'
        log.parent.mkdir(parents=True)
        self.enterContext(patch.object(host_events, '_codex_sessions', return_value=logs))
        command = shlex.join(['/bin/bash', '-p', str(entry / 'plugins/xy-harness'), 'read',
                              '--session-data', str(original), '--compact', 'session-view'])
        text = (f'Physical plugin root: {entry}. Fixed P for all PM source_pack.py calls, including new work.\n\n'
                f'Current Codex PM session identity: {pm}\n'
                f'Native SessionStart source: startup. Physical working directory: {json.dumps(str(project))}.\n\n'
                f'Original PM/root on resume or compact:\n{command}\n')

        def publish(role='developer', cwd=project, context=text):
            metadata = dict(type='session_meta', payload=dict(id=owner, cwd=str(cwd)))
            message = dict(type='message', role=role, content=[dict(type='input_text', text=context)])
            log.write_text(json.dumps(metadata) + '\n' +
                           json.dumps(dict(type='response_item', payload=message)) + '\n')

        publish()
        with patch.object(session_storage, '_same_mac_volume', return_value=False):
            with self.assertRaisesRegex(TaskGraphError, 'registration'):
                session_storage.locate(data, project, pm)
        # Exercise the Darwin branch on non-Mac test runners too.
        if sys.platform != 'darwin':
            self.enterContext(patch.object(session_storage, '_same_mac_volume', return_value=True))
        for kwargs in (dict(role='user'), dict(role='assistant'), dict(cwd=self.home),
                       dict(context=text.replace(owner, str(uuid4()))),
                       dict(context=text.replace('session-view', 'session-recover'))):
            publish(**kwargs)
            with self.subTest(kwargs.keys()), self.assertRaises(TaskGraphError):
                session_storage.register(data, project, pm, replacement, 'b' * 64)
        header = f'Current Codex PM session identity: {pm}\n'
        publish(context=text + header.replace(owner, str(uuid4())))
        with self.assertRaisesRegex(TaskGraphError, 'registration'):
            session_storage.locate(data, project, pm)
        # A second valid locator with another old device number cannot win by order.
        for node in binding[4][1:]:
            node[1] += 1
        other = json.dumps(binding, separators=(',', ':')).encode()
        alternative = sessions / (record_io.digest(other) + '.json')
        private_storage.store_bytes(alternative, other)
        publish(context=text + command.replace(str(original), str(alternative)))
        with self.assertRaisesRegex(TaskGraphError, 'ambiguous remounted'):
            session_storage.locate(data, project, pm)
        publish(context=header + '旧版会话查询\n\n' + command.replace('--compact ', ''))
        original.write_bytes(body + b' ')
        with self.assertRaisesRegex(TaskGraphError, 'registration changed'):
            session_storage.locate(data, project, pm)
        original.write_bytes(body)
        self.assertEqual(folder, session_storage.locate(data, project, pm))
        def index():
            return workflow.register_history(data, 'codex', project, pm, replacement, 'b' * 64)

        with patch.object(Path, 'cwd', return_value=project), \
                patch('lib.hosts.factory.packaged_host', return_value='codex'), \
                patch.dict(os.environ, CODEX_THREAD_ID=owner), \
                patch.object(runtime_store, '_fixed_source') as check_entry:
            (data / 'sessions').mkdir(mode=0o700)
            with self.assertRaisesRegex(TaskGraphError, 'missing original native startup'):
                index()
            current = layout.locator(data, replacement, project, pm)
            with patch.dict(os.environ, CODEX_THREAD_ID=str(uuid4())), self.assertRaises(ValueError):
                index()
            self.assertEqual(index(), dict(status='indexed', tasks={}, history=0, credentials_issued=False,
                                           next_action='resume_original_native_session'))
            check_entry.assert_called_with(replacement, 'codex', 'b' * 64)
            self.assertFalse(index()['credentials_issued'])
            self.assertEqual([current], list(current.parent.iterdir()))
            with self.assertRaisesRegex(TaskGraphError, 'another startup'):
                session_storage.register(data, project, pm, replacement, 'c' * 64, history_only=True)
            with self.assertRaisesRegex(TaskGraphError, 'read-only'):
                with session_storage.transaction(data, project, pm, write=True):
                    self.fail('indexing must not authorize writes')
        generation = session_storage.register(data, project, pm, replacement, 'b' * 64)
        self.assertEqual(generation, session_storage.register(data, project, pm, replacement, 'b' * 64))
        self.assertIn((entry, original), session_storage.document_locators(data, project, pm))
        with self.assertRaisesRegex(TaskGraphError, 'read-only'):
            with session_storage.transaction(data, project, pm, write=True):
                self.fail('historical locator authorized a write')
        self.assertEqual(body, original.read_bytes())
        self.assertEqual(before, pointer.read_bytes())

    def test_codex_document_receipts_keep_both_device_numbers_without_rotating_startup(self):
        layout = NativeLayout(self.home, 'codex')
        base, entry = layout.market('original', '0.4.51')
        data, replacement = layout.market('current')
        root, owner = self.project, str(uuid4())
        pm = 'codex:' + owner
        folder = base / 'workflows' / session_storage._key(root, pm)
        folder.mkdir(mode=0o700, parents=True)
        folder.parent.chmod(0o700)
        pointer = folder / 'plan.json'
        private_storage.save_plan(pointer, dict(identity=[str(root), private_storage.node_identity(root), pm],
                                               tasks={}, history=[], runtime_origins={str(entry): 'a' * 64}))
        before = pointer.read_bytes()
        current = layout.locator(base, entry, root, pm)
        startup = layout.locator(data, replacement, root, pm)
        old = json.loads(current.read_bytes())
        for node in old[4][1:]:
            node[1] += 1
        raw = json.dumps(old, separators=(',', ':')).encode()
        prior = current.with_name(record_io.digest(raw) + '.json')
        private_storage.store_bytes(prior, raw)
        logs = layout.config / 'sessions'
        log = logs / '2026/02/01' / f'rollout-example-{owner}.jsonl'
        log.parent.mkdir(parents=True)
        self.enterContext(patch.object(host_events, '_codex_sessions', return_value=logs))
        self.enterContext(patch.object(session_storage, '_same_mac_volume', return_value=True))
        self.enterContext(patch.object(session_flow, 'user_storage_root', return_value=data))
        name = 'topic.md'
        target = root / name
        target.write_text('draft\n')
        digest = record_io.digest(target.read_bytes())
        reply = dict(id='A', revision=1, status='documenting', path=name, before=None, document_generation='g')
        turn = str(uuid4())

        def command(locator, *args):
            return shlex.join(['/bin/bash', '-p', str(entry / 'plugins/xy-harness'), 'read',
                               '--session-data', str(locator), *args])

        def completed(item, start):
            return dict(type='event_msg', payload=dict(type='item_completed', thread_id=owner, turn_id=turn,
                        started_at_ms=start, completed_at_ms=start + 1, item=item))

        def publish(locator):
            hint = f'Current Codex PM session identity: {pm}\n' + command(prior, '--compact', 'session-view')
            check = command(locator, 'session-pm-check', 'document', 'A', name)
            add = f'*** Begin Patch\n*** Add File: {target}\n+draft\n*** End Patch'
            rows = [
                dict(type='session_meta', payload=dict(id=owner, cwd=str(root))),
                dict(type='response_item', payload=dict(type='message', role='developer',
                     content=[dict(type='input_text', text=hint)])),
                completed(dict(type='CommandExecution', id='check', cwd=str(root), source='unified_exec_startup',
                               command=['/bin/zsh', '-lc', check], status='completed', exit_code=0,
                               aggregated_output=json.dumps(reply)), 1),
                dict(type='response_item', payload=dict(type='custom_tool_call', name='exec', status='completed',
                     input='text(await tools.apply_patch(' + json.dumps(add) + '));')),
                completed(dict(type='FileChange', id='add', status='completed', stderr='',
                               stdout=f'Success. Updated the following files:\nA {target}\n',
                               changes={str(target): dict(type='add', content='draft\n')}), 3),
            ]
            log.write_text(''.join(json.dumps(row) + '\n' for row in rows))

        # No session directory enumeration, even when an old receipt is missing or damaged.
        listing = Path.iterdir

        def directories(path):
            self.assertNotEqual(path, current.parent)
            return listing(path)

        self.enterContext(patch.object(Path, 'iterdir', directories))
        state = private_storage.read_plan(pointer)
        exact = [[str(entry), str(current)]]
        self.assertEqual(exact, session_storage._registered(base, root, pm, state, include_receipts=True))
        publish(prior)
        prior.write_bytes(raw + b' ')
        self.assertEqual(exact, session_storage._registered(base, root, pm, state, include_receipts=True))
        prior.write_bytes(raw)
        for node in old[4][1:]:
            node[1] += 1
        other = json.dumps(old, separators=(',', ':')).encode()
        alternative = current.with_name(record_io.digest(other) + '.json')
        private_storage.store_bytes(alternative, other)
        with patch('lib.hosts.pm_inputs.legacy_codex_start_locators', return_value={prior, alternative}):
            self.assertEqual(exact, session_storage._registered(base, root, pm, state, include_receipts=True))
        session_storage.register(data, root, pm, replacement, 'b' * 64, history_only=True)
        generation = session_storage.active_generation(data, root, pm, replacement, 'b' * 64)
        self.assertTrue(generation)
        adopted = session_storage.document_locators(data, root, pm)
        self.assertCountEqual([(entry, prior), (entry, current)], adopted)
        for locator in (prior, current):
            with self.subTest(locator=locator):
                publish(locator)
                with session_flow._plan(root, pm, write=False):
                    commands = session_pm._document_commands(root, pm, reply, name, replacement)
                    self.assertTrue(document_receipts.codex_previous_add(root, owner, name, digest, commands, reply, set()))
        # Earlier indexes only captured the exact device. Reprove the old locator
        # against the locked plan without editing that index or rotating its generation.
        index = layout.data / session_storage.STABLE / 'locations' / folder.name
        record = json.loads(index.read_bytes())
        record['receipt_locators'] = exact
        del record['checksum']
        record['checksum'] = record_io.json_digest(record)
        index.write_bytes(private_storage.json_body(record))
        indexed = index.read_bytes()
        publish(prior)
        with session_flow._plan(root, pm, write=False):
            commands = session_pm._document_commands(root, pm, reply, name, replacement)
            self.assertTrue(document_receipts.codex_previous_add(root, owner, name, digest, commands, reply, set()))
        self.assertEqual(generation, session_storage.register(data, root, pm, replacement, 'b' * 64))
        self.assertEqual(indexed, index.read_bytes())
        self.assertEqual([startup], list(startup.parent.iterdir()))
        self.assertEqual(before, pointer.read_bytes())
        self.assertEqual(raw, prior.read_bytes())

    def test_remount_only_allows_a_single_device_change(self):
        expected = session_storage._session_binding(self.home, self.project, 'codex:test', self.home)
        prior = json.loads(expected)
        for node in prior[4][1:]:
            node[1] += 1
        for index, field, value in ((1, 0, '/elsewhere'), (2, 2, 0), (1, 1, True),
                                    (2, 1, prior[4][1][1] + 1), (0, 0, '/another')):
            with self.subTest(index=index, field=field):
                changed = json.loads(json.dumps(prior))
                changed[4][index][field] = value
                raw = json.dumps(changed, separators=(',', ':')).encode()
                self.assertFalse(session_storage._remounted_v1(raw, expected))

    def test_claude_ambiguous_history_blocks_harness_but_not_native_tools(self):
        layout = NativeLayout(self.home, 'claude')
        old, first_entry = layout.market('claim-old')
        new, next_entry = layout.market('claim-new')
        self.enterContext(patch.dict(os.environ, CLAUDE_PROJECT_DIR=str(self.project)))
        self.enterContext(patch.object(session_flow, 'user_storage_root', return_value=new))

        for origin in ('legacy', 'adopted', 'stable'):
            with self.subTest(origin=origin):
                pm = 'claude:' + str(uuid4())
                if origin == 'stable':
                    session_storage.register(new, self.project, pm, next_entry, 'a' * 64)
                    folder = session_storage.locate(new, self.project, pm)
                else:
                    folder = old / 'workflows' / session_storage._key(self.project, pm)
                    folder.mkdir(mode=0o700, parents=True)
                    folder.parent.chmod(0o700)
                    layout.locator(old, first_entry, self.project, pm)
                agent = 'known-writer'
                binding = dict(workspace=str(self.project), agent=agent, shared_workspace=True)
                state = dict(identity=[str(self.project), private_storage.node_identity(self.project), pm],
                             tasks={'A': dict(binding=binding, status='stopping')},
                             history=[], consumed=[], proposals={}, anchors={}, agents=[agent])
                pointer = folder / 'plan.json'
                if origin == 'legacy':
                    private_storage.store_bytes(pointer, private_storage.json_body(state))
                else:
                    private_storage.save_plan(pointer, state)
                if origin == 'adopted':
                    session_storage.register(new, self.project, pm, next_entry, 'a' * 64)
                body = pointer.read_bytes()
                duplicate = (old if origin == 'stable' else new) / 'workflows' / folder.name
                duplicate.mkdir(mode=0o700, parents=True)
                duplicate.parent.chmod(0o700)
                other = duplicate / 'plan.json'
                private_storage.save_plan(other, dict(state, tasks={}, agents=[]))
                other_body = other.read_bytes()
                with self.assertRaisesRegex(TaskGraphError, 'conflicting'):
                    session_storage.register(new, self.project, pm, next_entry, 'b' * 64)
                for claimant in (agent, 'unrelated'):
                    event = dict(hook_event_name='PreToolUse', session_id=pm.split(':')[1], cwd=str(self.project),
                                 agent_type='xy-workflow:xy-backend', agent_id=claimant, tool_name='Bash',
                                 tool_input={'command': 'echo fixture-only'})
                    self.assertIsNone(claude_hook.hook_output(event))
                self.assertEqual(body, pointer.read_bytes())
                self.assertEqual(other_body, other.read_bytes())
                duplicate.rename(duplicate.with_name('preserved-' + folder.name))
                self.assertEqual(folder, session_storage.locate(new, self.project, pm))

    def test_claude_duplicate_before_first_plan_never_initializes_or_replaces_history(self):
        layout = NativeLayout(self.home, 'claude')
        old, _ = layout.market('unused')
        new, entry = layout.market('registered')
        pm = 'claude:' + str(uuid4())
        session_storage.register(new, self.project, pm, entry, 'a' * 64)
        folder = session_storage.locate(new, self.project, pm)
        duplicate = old / 'workflows' / folder.name
        duplicate.mkdir(parents=True, mode=0o700)
        duplicate.parent.chmod(0o700)
        pointer = folder / 'plan.json'
        with self.assertRaisesRegex(TaskGraphError, 'conflicting'):
            session_storage.register(new, self.project, pm, entry, 'b' * 64)
        self.assertFalse(pointer.exists())
        corrupt = b'{"format":"unrecognized"}'
        private_storage.store_bytes(pointer, corrupt)
        duplicate.rmdir()
        with patch.object(session_flow, 'user_storage_root', return_value=new), self.assertRaises(TaskGraphError):
            with session_flow._plan(self.project, pm, write=False):
                self.fail('corrupt history was treated as a new plan')
        self.assertEqual(corrupt, pointer.read_bytes())

    def test_conflicting_unregistered_missing_linked_and_unsupported_origins(self):
        for host in ('codex', 'claude'):
            with self.subTest(host=host):
                layout = NativeLayout(self.home, host)
                first, first_entry = layout.market('old')
                second, second_entry = layout.market('new')
                pm = host + ':' + str(uuid4())
                key = session_storage._key(self.project, pm)
                old = first / 'workflows' / key
                old.mkdir(mode=0o700, parents=True)
                old.parent.chmod(0o700)
                state = dict(identity=[str(self.project), private_storage.node_identity(self.project), pm],
                             tasks={}, history=[], consumed=[], proposals={}, anchors={}, agents=[])
                private_storage.save_plan(old / 'plan.json', state)
                with self.assertRaisesRegex(TaskGraphError, 'registration'):
                    session_storage.locate(second, self.project, pm)
                layout.locator(first, first_entry, self.project, pm)
                self.assertEqual(old, session_storage.locate(second, self.project, pm))
                switched, started = threading.Event(), threading.Event()
                generations = []
                def switch_legacy():
                    started.set()
                    generations.append(session_storage.register(second, self.project, pm, second_entry, 'a' * 64))
                    switched.set()
                # An already-running historical writer may know only the physical
                # plan lock, so adoption also waits for that original lock.
                with directory_lock(old):
                    waiter = threading.Thread(target=switch_legacy)
                    waiter.start()
                    self.assertTrue(started.wait(1))
                    self.assertFalse(switched.wait(.1))
                waiter.join(6)
                self.assertTrue(switched.is_set())
                generation = generations[0]
                self.assertEqual(generation, session_storage.register(second, self.project, pm, second_entry, 'a' * 64))
                duplicate = second / 'workflows' / key
                duplicate.mkdir(mode=0o700, parents=True)
                duplicate.parent.chmod(0o700)
                with self.assertRaisesRegex(TaskGraphError, 'conflicting'):
                    session_storage.locate(second, self.project, pm)
                duplicate.rmdir()
                duplicate.symlink_to(old, target_is_directory=True)
                with self.assertRaises(TaskGraphError):
                    session_storage.locate(second, self.project, pm)
                duplicate.unlink()
                unsupported = self.home / ('unsupported-' + host)
                unsupported.mkdir()
                with self.assertRaisesRegex(RuntimeError, '无法识别'):
                    runtime_store._check_workflows(second, host=host, target=unsupported)
                former_locator = unsupported / 'lib/harness/dispatch/session_storage.py'
                former_locator.parent.mkdir(parents=True)
                former_locator.write_text('# Native location reader without receipt-locator format support\n')
                with self.assertRaisesRegex(RuntimeError, '无法识别'):
                    runtime_store._check_workflows(second, host=host, target=unsupported)
                # A replacement of the original physical plan cannot reset history.
                moved = old.with_name('detached')
                old.rename(moved)
                old.mkdir(mode=0o700)
                with self.assertRaisesRegex(TaskGraphError, 'identity changed'):
                    session_storage.locate(second, self.project, pm)
                old.rmdir()
                moved.rename(old)
                original = old / 'plan.json'
                body = original.read_bytes()
                private_storage.store_bytes(original, b'{"format":"unknown"}')
                with patch.object(session_flow, 'user_storage_root', return_value=second):
                    with self.assertRaises(TaskGraphError):
                        with session_flow._plan(self.project, pm, write=False):
                            pass
                private_storage.store_bytes(original, body)
                self.assertEqual(old, session_storage.locate(second, self.project, pm))

    def test_adopted_legacy_plan_loss_never_becomes_an_empty_plan(self):
        for host in ('codex', 'claude'):
            with self.subTest(host=host):
                layout = NativeLayout(self.home, host)
                old, first_entry = layout.market('legacy-loss')
                new, next_entry = layout.market('restore-loss')
                pm = host + ':' + str(uuid4())
                folder = old / 'workflows' / session_storage._key(self.project, pm)
                folder.mkdir(mode=0o700, parents=True)
                folder.parent.chmod(0o700)
                layout.locator(old, first_entry, self.project, pm)
                state = dict(identity=[str(self.project), private_storage.node_identity(self.project), pm],
                             tasks={}, history=[{'prior': 'unchanged'}], consumed=['decision'], proposals={},
                             anchors={}, agents=[], runtime_origins={}, runtime_origins_complete=True)
                pointer = folder / 'plan.json'
                private_storage.store_bytes(pointer, private_storage.json_body(state))
                generation = session_storage.register(new, self.project, pm, next_entry, 'a' * 64)
                original = pointer.read_bytes()
                pointer.unlink()
                # A valid current locator and successful SessionStart cannot reset the legacy ledger.
                self.assertFalse((folder / 'plan.json.committed').exists())
                with patch.object(session_flow, 'user_storage_root', return_value=new), session_storage.invocation(generation):
                    with self.assertRaisesRegex(TaskGraphError, 'missing original legacy'):
                        session_flow.view(self.project, pm)
                    with self.assertRaisesRegex(TaskGraphError, 'missing original legacy'):
                        with session_flow._plan(self.project, pm, write=True) as (_, save):
                            save()
                with self.assertRaisesRegex(TaskGraphError, 'missing original legacy'):
                    session_storage.register(new, self.project, pm, next_entry, 'a' * 64)
                self.assertFalse(pointer.exists())
                self.assertFalse((new / 'workflows' / folder.name).exists())
                self.assertFalse((folder / 'plan-objects').exists())
                private_storage.store_bytes(pointer, original)
                with patch.object(session_flow, 'user_storage_root', return_value=new):
                    with session_flow._plan(self.project, pm, write=False) as (restored, _):
                        self.assertEqual(state, restored)

    def test_stable_history_cleanup_preview_uses_same_protection_and_explicit_scope(self):
        layout = NativeLayout(self.home, 'codex')
        first, entry = layout.market('one')
        second, _ = layout.market('two')
        pm = 'codex:' + str(uuid4())
        generation = session_storage.register(first, self.project, pm, entry, 'a' * 64)
        self.enterContext(patch.object(session_flow, 'user_storage_root', return_value=first))
        self.enterContext(patch.object(write_guard, 'storage_root', return_value=self.home / 'guards'))
        self.enterContext(patch.dict(os.environ, PLUGIN_DATA=str(first)))
        with session_storage.invocation(generation), session_flow._plan(self.project, pm, write=True) as (state, save):
            save()
        folder = session_flow.location(self.project, pm)
        stable = folder.parent.parent
        marker = 'xy-' + 'c' * 32
        orphan = folder / (marker + '.activation.txt')
        private_storage.store_handoff(orphan, b'unreferenced isolated fixture', plan_folder=folder)
        self.assertFalse(workflow.preview(second, 'codex', 'cleanup')['objects'])
        owner = pm + '/A/1'
        guard = write_guard.acquire(self.project, owner, ['ddl:board'])
        protected = workflow.preview(stable, 'codex', 'cleanup')
        self.assertTrue(any(row['code'] == 'resource_busy' for row in protected['retained']))
        self.assertFalse(protected['objects'])
        write_guard.release(self.project, owner, guard, stopped=True)
        plan = workflow.preview(stable, 'codex', 'cleanup')
        self.assertIn(str(orphan), [row['path'] for row in plan['objects']])
        self.assertFalse(any(row['path'].endswith('plan.json') for row in plan['objects']))
        with patch('lib.maintenance.authorization.approve_desktop', return_value=True):
            result = workflow.apply_desktop(stable, 'codex', 'cleanup')
        self.assertEqual('completed', result['status'])
        self.assertFalse(orphan.exists())
        self.assertIsNotNone(private_storage.read_plan(folder / 'plan.json'))
        self.assertEqual(folder, session_storage.locate(second, self.project, pm))
        other_layout = NativeLayout(self.home / 'other-profile', 'codex')
        other, _ = other_layout.market('one')
        self.assertNotEqual(folder, session_storage.locate(other, self.project, pm))
        with self.assertRaisesRegex(TaskGraphError, 'host account mismatch'):
            session_storage.locate(first, self.project, 'claude:' + pm.split(':')[1])

    def test_market_switch_waits_for_current_transaction_and_rotates_generation(self):
        layout = NativeLayout(self.home, 'codex')
        first, first_entry = layout.market('one')
        second, second_entry = layout.market('two')
        pm = 'codex:' + str(uuid4())
        first_generation = session_storage.register(first, self.project, pm, first_entry, 'a' * 64)
        target = session_storage.locate(first, self.project, pm)
        finished, entered = threading.Event(), threading.Event()
        values = []

        def switch():
            entered.set()
            values.append(session_storage.register(second, self.project, pm, second_entry, 'b' * 64))
            finished.set()

        with session_storage.invocation(first_generation), session_storage.transaction(first, self.project, pm, write=True):
            thread = threading.Thread(target=switch)
            thread.start()
            self.assertTrue(entered.wait(1))
            self.assertFalse(finished.wait(.15))
        thread.join(6)
        self.assertTrue(finished.is_set())
        with session_storage.invocation(first_generation), self.assertRaises(TaskGraphError):
            with session_storage.transaction(first, self.project, pm, write=True):
                pass
        self.assertEqual(target, session_storage.locate(second, self.project, pm))
        final = session_storage.register(first, self.project, pm, first_entry, 'a' * 64)
        self.assertNotIn(final, (first_generation, values[0]))
        with session_storage.invocation(first_generation), self.assertRaises(TaskGraphError):
            with session_storage.transaction(first, self.project, pm, write=True):
                pass
        with session_storage.invocation(final), session_storage.transaction(first, self.project, pm, write=True):
            self.assertEqual(target, session_storage.locate(first, self.project, pm))


class RealPackageEntryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = Path(cls.enterClassContext(tempfile.TemporaryDirectory())).resolve()
        cls.manifest, cls.pin = build_pair(cls.home)
        cls.artifacts = {row['host']: cls.home / row['path']
                         for row in json.loads(cls.manifest.read_bytes())['artifacts']}

    def test_both_built_native_entries_rotate_and_reject_old_locator(self):
        for host, archive in self.artifacts.items():
            with self.subTest(host=host):
                layout = NativeLayout(self.home, host)
                first, first_entry = layout.market('first-market')
                second, second_entry = layout.market('second-market')
                for entry in (first_entry, second_entry):
                    builder.unpack_archive(archive, entry)
                with zipfile.ZipFile(archive) as bundle:
                    for name in ('lib/harness/dispatch/session_storage.py', 'plugins/source_pack.py',
                                 'lib/maintenance/workflow.py', 'plugins/runtime_store.py'):
                        digest = json.loads(bundle.read('sources.json'))['payload_sha256'][name]
                        self.assertEqual(record_io.digest(bundle.read(name)), digest)
                project = self.home / ('business-' + host)
                project.mkdir()
                owner = str(uuid4())
                env = isolated_environment(self.home)
                env['CLAUDE_CONFIG_DIR'] = str(self.home / '.claude')
                env['CLAUDE_PROJECT_DIR'] = str(project)
                var = 'PLUGIN_DATA' if host == 'codex' else 'CLAUDE_PLUGIN_DATA'
                env['CODEX_THREAD_ID' if host == 'codex' else 'CLAUDE_CODE_SESSION_ID'] = owner
                def invoke(args, *, event=None, success=True):
                    result = subprocess.run([str(arg) for arg in args], cwd=project, env=env,
                                            input=json.dumps(event) if event is not None else '', text=True,
                                            capture_output=True, timeout=90)
                    self.assertEqual(0 if success else 2, result.returncode, result.stderr or result.stdout)
                    return result
                def hook(data, entry):
                    env[var] = str(data)
                    event = dict(hook_event_name='SessionStart', source='resume', cwd=str(project), session_id=owner)
                    if host == 'claude':
                        event['agent_type'] = 'xy-workflow:pm'
                    output = json.loads(invoke([sys.executable, '-IB', entry / 'hooks/session_start.py'], event=event).stdout)
                    line = next(line for line in output['hookSpecificOutput']['additionalContext'].splitlines()
                                if line.startswith('/bin/bash -p '))
                    command = shlex.split(line)
                    self.assertEqual(2, json.loads(Path(command[5]).read_bytes())[0])
                    return command[:-1]
                command1 = hook(first, first_entry)
                status = json.loads(invoke([*command1, 'source']).stdout)
                self.assertEqual(host, status['host'])
                key = session_storage._key(project, host + ':' + owner)
                location = layout.data / session_storage.STABLE / 'workflows' / key
                self.assertTrue(location.is_dir())
                command2 = hook(second, second_entry)
                self.assertNotEqual(command1[5], command2[5])
                self.assertTrue(location.is_dir())
                self.assertFalse((second / 'workflows' / key).exists())
                self.assertEqual(host, json.loads(invoke([*command2, 'source']).stdout)['host'])
                # An old locator cannot be paired with a different fixed market entry,
                # even with absent native data variables in the shell.
                env.pop(var)
                crossed = [*command2]
                crossed[5] = command1[5]
                self.assertIn('different marketplace', invoke([*crossed, 'source'], success=False).stderr)
                env[var] = str(first)
                stale = [*command1]
                stale[3] = 'write'
                self.assertIn('read-only', invoke([*stale, 'prepare-permissions'], success=False).stderr)
                back = hook(first, first_entry)
                self.assertNotEqual(command1[5], back[5])
                self.assertIn('read-only', invoke([*stale, 'prepare-permissions'], success=False).stderr)
                # The stable pointer was committed, but its per-entry locator was lost
                # before publication. A repeated trusted SessionStart restores that
                # same generation without creating a second history.
                Path(back[5]).unlink()
                self.assertEqual(back, hook(first, first_entry))
                self.assertTrue(Path(back[5]).is_file())
                self.assertEqual(host, json.loads(invoke([*back, 'source']).stdout)['host'])
                self.assertEqual(1, len(list(location.parent.iterdir())))
                # A real managed-runtime activation also sees the stable history.
                activated = json.loads(invoke([sys.executable, '-IB', first_entry / 'plugins/runtime_store.py',
                                               'activate', '--manifest', self.manifest, '--sha256', self.pin]).stdout)
                self.assertEqual(self.pin, activated['active'])
                self.assertEqual(back, hook(first, first_entry))
                self.assertEqual(host, json.loads(invoke([*back, 'source']).stdout)['host'])
                if host == 'claude':
                    hooks = json.loads((first_entry / 'hooks/hooks.json').read_bytes())['hooks']
                    self.assertEqual({'SessionStart', 'UserPromptSubmit', 'PostToolUse', 'Stop'}, set(hooks))
                    # Even a stale host event cannot grant permissions or create a plan.
                    pointer = location / 'plan.json'
                    self.assertFalse(pointer.exists())
                    event = dict(hook_event_name='PreToolUse', session_id=owner, cwd=str(project),
                                 agent_type='xy-workflow:xy-backend', agent_id='registered-writer',
                                 tool_name='Bash', tool_input={'command': 'echo fixture-only'})
                    result = invoke([sys.executable, '-IB', first_entry / 'hooks/session_start.py'], event=event)
                    self.assertEqual('', result.stdout)
                    self.assertFalse(pointer.exists())

    def test_independent_packaged_maintenance_recovers_both_hosts_without_sessionstart(self):
        # 真实独立包校验和入口，唯一替换是用户级共享 guard 根，以免访问真实保护数据。
        runner = """
from pathlib import Path
import sys
from unittest.mock import patch
package, guards, *args = sys.argv[1:]
sys.path.insert(0, package)
from lib.harness.dispatch import write_guard
from plugins.maintenance import workflow_maintenance
with patch.object(write_guard, 'storage_root', return_value=Path(guards)):
    raise SystemExit(workflow_maintenance.main(args))
"""
        for host, archive in self.artifacts.items():
            with self.subTest(host=host):
                home = self.home / ('offline-' + host)
                home.mkdir()
                layout = NativeLayout(home, host)
                old, first_entry = layout.market('legacy')
                new, next_entry = layout.market('current')
                independent = home / 'independent'
                independent.mkdir()
                for entry in (first_entry, next_entry, independent):
                    builder.unpack_archive(archive, entry)
                project = home / 'business'
                project.mkdir()
                owner = str(uuid4())
                pm = host + ':' + owner
                folder = old / 'workflows' / session_storage._key(project, pm)
                folder.mkdir(mode=0o700, parents=True)
                folder.parent.chmod(0o700)
                layout.locator(old, first_entry, project, pm)
                state = dict(identity=[str(project), private_storage.node_identity(project), pm], tasks={},
                             history=[], consumed=['original-decision'], proposals={}, anchors={}, agents=[],
                             runtime_origins={}, runtime_origins_complete=True)
                file = folder / 'plan.json'
                private_storage.store_bytes(file, private_storage.json_body(state))
                before = file.read_bytes()
                env = isolated_environment(home)
                env.update(CLAUDE_CONFIG_DIR=str(layout.config), CLAUDE_PROJECT_DIR=str(project), CODEX_HOME=str(layout.config))
                var = 'PLUGIN_DATA' if host == 'codex' else 'CLAUDE_PLUGIN_DATA'
                env[var] = str(new)
                env.pop('CLAUDE_CODE_SESSION_ID', None)
                def recover(data, target=pm, *, success=True):
                    env[var] = str(data)
                    process = subprocess.run([sys.executable, '-IB', '-c', runner, str(independent),
                                              str(home / 'guards'), '--host', host, '--manifest', str(self.manifest),
                                              '--manifest-sha256', self.pin, '--data-root', str(data), 'recover',
                                              '--project', str(project), '--pm', target], cwd=project, env=env,
                                             capture_output=True, text=True, timeout=90)
                    self.assertEqual(0 if success else 1, process.returncode, process.stderr or process.stdout)
                    return json.loads(process.stdout)
                self.assertEqual('reconciled', recover(new)['status'])
                self.assertEqual(before, file.read_bytes())
                self.assertFalse((layout.data / session_storage.STABLE / 'locations').exists())
                self.assertEqual('blocked', recover(new, host + ':' + str(uuid4()), success=False)['status'])
                # 当前代次已经切换时，从历史物理根调用的独立恢复仍可核验唯一原件，普通旧入口无权写。
                generation = session_storage.register(new, project, pm, next_entry,
                                                      record_io.digest((next_entry / 'sources.json').read_bytes()))
                self.assertEqual('reconciled', recover(old)['status'])
                self.assertEqual(before, file.read_bytes())
                with session_storage.invocation(generation), self.assertRaisesRegex(TaskGraphError, 'read-only'):
                    with session_storage.transaction(old, project, pm, write=True):
                        pass
                self.assertFalse((new / 'workflows' / folder.name).exists())

    def test_actual_new_codex_entry_full_protocol_with_isolated_native_events(self):
        # Actual unmodified packaged entry plus synthetic host records. The two
        # patches constrain the fixture's native logs and cross-host guard to
        # its scratch account; they do not replace a workflow verification gate.
        fixture = test_session_native.NativeSessionTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        layout = NativeLayout(fixture.home, 'codex')
        initial, first_entry = layout.market('before-market')
        update, next_entry = layout.market('after-market')
        for entry in (first_entry, next_entry):
            builder.unpack_archive(self.artifacts['codex'], entry)
        definitions = layout.config / 'agents'
        definitions.mkdir(exist_ok=True)
        for role in ('xy-backend', 'xy-qa'):
            shutil.copyfile(first_entry / 'native-agent-templates/codex' / (role + '.toml'),
                            definitions / (role + '.toml'))
        root = fixture.root
        topic, index, draft, projection = fixture.prepare_topic()
        projection = dict(controlled_document_projection=projection)
        fixture.spec.update(drafts={topic.relative_to(root).as_posix(): draft}, **projection)
        env = isolated_environment(fixture.home)
        env.update(CODEX_HOME=str(layout.config), CODEX_THREAD_ID=fixture.owner)
        data, entry, prefix = initial, first_entry, None

        def start_hook(selected, package):
            env['PLUGIN_DATA'] = str(selected)
            event = dict(hook_event_name='SessionStart', source='resume', cwd=str(root), session_id=fixture.owner)
            result = subprocess.run([sys.executable, '-IB', str(package / 'hooks/session_start.py')],
                                    cwd=root, input=json.dumps(event), text=True, env=env,
                                    capture_output=True, timeout=90)
            self.assertEqual(0, result.returncode, result.stderr)
            context = json.loads(result.stdout)['hookSpecificOutput']['additionalContext']
            line = next(row for row in context.splitlines() if row.startswith('/bin/bash -p '))
            return shlex.split(line)[5]

        runner = '''
from pathlib import Path
import sys
from unittest.mock import patch
pkg, logs, guards, *args = sys.argv[1:]
sys.path.insert(0, pkg)
from lib.hosts import host_events
from lib.harness.dispatch import write_guard
from plugins import source_pack
with patch.object(host_events, '_codex_sessions', return_value=Path(logs)), \\
        patch.object(write_guard, 'storage_root', return_value=Path(guards)):
    raise SystemExit(source_pack.main(args))
'''
        prefix = start_hook(data, entry)

        def command(mode, *args, payload=None, success=True):
            proc = subprocess.run([sys.executable, '-IB', '-c', runner, str(entry), str(fixture.logs),
                                  str(fixture.home / 'guards'), 'harness', mode, '--session-data', prefix, *args],
                                  cwd=root, input=json.dumps(payload) if payload is not None else '',
                                  text=True, env=env, capture_output=True, timeout=90)
            self.assertEqual(0 if success else 2, proc.returncode, proc.stderr or proc.stdout)
            return json.loads(proc.stdout) if success else proc.stderr

        def cli(action, *, compact=False, launch_transport=None, default_workspace=False, **kwargs):
            if action == 'start':
                kwargs.setdefault('native_fields', ['agent_type', 'fork_turns'])
                if not default_workspace:
                    kwargs.setdefault('isolated_workspace', True)
            arguments = (['--compact'] if compact else []) + (
                ['--launch-transport', launch_transport] if launch_transport else []) + ['session-' + action]
            result = command('read' if action == 'view' else 'write', *arguments,
                             payload=None if action == 'view' else {'id': 'A', **kwargs})
            if action == 'bind':
                fixture.bound = result
            return result

        self.enterContext(patch.object(fixture, 'cli', side_effect=cli))
        self.assertEqual([], command('read', 'session-view')['tasks'])
        proposal = fixture.cli('propose', task=fixture.spec)
        fixture.cli('authorize', decision=pm_decision(proposal))
        approval = fixture.launch('packaged-writer')['approval']
        (fixture.workspace / 'board').write_text('board')
        fixture.finish('DELIVERED')
        self.assertEqual('awaiting_qa', fixture.cli('deliver', auto_evidence=True)['status'])
        original = session_storage.locate(initial, root, fixture.pm)
        prior = private_storage.read_plan(original / 'plan.json')
        data, entry = update, next_entry
        prefix = start_hook(data, entry)
        self.assertEqual('awaiting_qa', command('read', 'session-view')['tasks'][0]['status'])
        self.assertIn('awaiting_qa', command('read', 'session-pm-check', 'report', 'A', success=False))
        command('write', 'session-recover', payload={})
        fixture.launch('packaged-independent-reviewer')
        fixture.finish('PASS')
        receipt = fixture.cli('review', verdict='PASS', auto_evidence=True)['review']
        fixture.cli('documents', **projection)
        name = topic.relative_to(root).as_posix()
        preflight = command('read', 'session-pm-check', 'document', 'A', name)
        old_command = shlex.join(['/bin/bash', '-p', str(entry / 'plugins/xy-harness'), 'read',
                                  '--session-data', prefix, 'session-pm-check', 'document', 'A', name])
        turn = str(uuid4())
        def document_event(item, start, end):
            return dict(type='event_msg', payload=dict(type='item_completed', thread_id=fixture.owner,
                        turn_id=turn, started_at_ms=start, completed_at_ms=end, item=item))
        execution = dict(type='CommandExecution', id='doc-check', cwd=str(root), source='unified_exec_startup',
                         command=['/bin/zsh', '-lc', old_command], status='completed', exit_code=0,
                         aggregated_output=json.dumps(preflight))
        content = '待纠正\n'
        patch_text = f'*** Begin Patch\n*** Add File: {topic}\n+待纠正\n*** End Patch'
        call = dict(type='response_item', payload=dict(type='custom_tool_call', name='exec', status='completed',
                    input='text(await tools.apply_patch(' + json.dumps(patch_text) + '));'))
        change = dict(type='FileChange', id='doc-add', status='completed', stderr='',
                      stdout=f'Success. Updated the following files:\nA {topic}\n',
                      changes={str(topic): dict(type='add', content=content)})
        topic.write_text(content)
        fixture.append(fixture.parent, document_event(execution, 2, 4), call, document_event(change, 5, 7))
        self.assertTrue(command('write', 'session-close', payload={'id': 'A', **projection}, success=False))
        # Switch again during documenting, after the preceding native preflight and successful Add.
        data, entry = initial, first_entry
        prefix = start_hook(data, entry)
        corrected = command('read', 'session-pm-check', 'document', 'A', name)
        self.assertEqual(preflight['document_generation'], corrected['document_generation'])
        self.assertEqual(record_io.digest(content.encode()), corrected['before'])
        topic.write_text('未经回执的变更\n')
        self.assertIn('document changed', command('read', 'session-pm-check', 'document', 'A', name, success=False))
        topic.write_text(content)
        self.assertEqual(corrected, command('read', 'session-pm-check', 'document', 'A', name))
        topic.write_text(draft.replace('版本: none', '版本: v1')
                         + '\n## 验收结果与当前已交付行为\n看板显示订单。\n'
                         + '\n## 批准依据与必要证据\n- 批准依据: ' + approval + '\n- 验收证据: ' + receipt + '\n')
        index.write_text('# 项目\n## 主题目录\n- [看板](plans/export.md)\n')
        fixture.cli('close', **projection)
        report = command('read', 'session-pm-check', 'report', 'A')
        self.assertEqual('closed', report['status'])
        # Neither original package is available to the new SessionStart reader.
        data, entry = layout.market('history-reader')
        builder.unpack_archive(self.artifacts['codex'], entry)
        first_entry.rename(fixture.home / 'detached-writer-package')
        next_entry.rename(fixture.home / 'detached-review-package')
        pointer = (original / 'plan.json').read_bytes()
        prefix = start_hook(data, entry)
        self.assertEqual(report, command('read', 'session-pm-check', 'report', 'A'))
        self.assertEqual('closed', command('read', 'session-view')['tasks'][0]['status'])
        self.assertEqual(pointer, (original / 'plan.json').read_bytes())
        self.assertEqual(original, session_storage.locate(data, root, fixture.pm))
        current = private_storage.read_plan(original / 'plan.json')
        self.assertEqual(prior['tasks']['A']['delivery'], current['tasks']['A']['delivery'])
        self.assertEqual(receipt, current['tasks']['A']['review']['sha256'])
        self.assertEqual(prior['consumed'], current['consumed'])

    def test_pinned_historical_source_is_read_only_and_foreign_source_rejected(self):
        from lib.harness.dispatch import session_roles
        for host, archive in self.artifacts.items():
            with self.subTest(host=host), patch.dict(os.environ, clear=False):
                isolated = self.home / ('source-proof-' + host)
                isolated.mkdir()
                layout = NativeLayout(isolated, host)
                old, old_entry = layout.market('old')
                current, entry = layout.market('new')
                other_layout = NativeLayout(isolated / 'other-account', host)
                _, foreign = other_layout.market('unrelated')
                for root in (old_entry, entry, foreign):
                    builder.unpack_archive(archive, root)
                project = isolated / 'business'
                project.mkdir()
                pm = host + ':' + str(uuid4())
                variable = 'PLUGIN_DATA' if host == 'codex' else 'CLAUDE_PLUGIN_DATA'
                os.environ[variable] = str(current)
                pinned = record_io.digest((old_entry / 'sources.json').read_bytes())
                generation = session_storage.register(current, project, pm, entry, pinned)
                with patch.object(session_flow, 'user_storage_root', return_value=current), \
                        patch.object(session_roles, 'PACKAGE', entry), session_storage.invocation(generation):
                    with session_flow._plan(project, pm, write=True) as (state, save):
                        state['runtime_origins'] = {str(old_entry): pinned, str(foreign): pinned}
                        save()
                    with self.assertRaises(RuntimeError):
                        runtime_store.verify_retained_package(old_entry, host, active=entry)
                    # Only the locked original plan permits verified historical reads.
                    with session_flow._plan(project, pm, write=False):
                        self.assertEqual(old_entry, runtime_store.verify_retained_package(old_entry, host, active=entry))
                        with self.assertRaises(RuntimeError):
                            runtime_store.verify_retained_package(foreign, host, active=entry)
                    self.assertEqual(entry, runtime_store.resolve_runtime(entry))
                    # A pinned manifest does not excuse a modified payload.
                    (old_entry / 'plugins/source_pack.py').write_text('raise SystemExit(17)')
                    with session_flow._plan(project, pm, write=False), self.assertRaises(RuntimeError):
                        runtime_store.verify_retained_package(old_entry, host, active=entry)
                    self.assertEqual(entry, runtime_store.resolve_runtime(entry))
