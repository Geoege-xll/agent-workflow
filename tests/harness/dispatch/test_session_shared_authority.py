"""Shared native file authority works without projected user messages."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from lib.harness.dispatch import session_native as native, session_flow
from lib.harness.task_graph.model import TaskGraphError


class RetainedClaudeActivationTest(unittest.TestCase):
    def test_upgrade_keeps_only_the_original_verified_activation_and_reads(self):
        from lib.harness.dispatch import private_storage, session_claude_guard as guard, session_roles as roles
        from plugins import runtime_store
        from tests.packaging.test_runtime_store import RuntimePair, digest

        pair = RuntimePair(self)
        self.enterContext(patch.dict(os.environ, pair.env, clear=True))
        store = runtime_store._store("claude", create=True)
        state = None
        roots = []
        # Unpack test data only. No interpreter or helper from either archive is run.
        for manifest in (pair.first, pair.second):
            raw = manifest.read_bytes()
            pin = digest(raw)
            _, row = runtime_store._parse_manifest(raw, pin, "claude")
            package = store / pin / "claude"
            package.mkdir(parents=True)
            (package.parent / runtime_store.MANIFEST).write_bytes(raw)
            runtime_store._unpack((manifest.parent / row["path"]).read_bytes(), package)
            state = runtime_store._publish(store, pin, state, {}, "claude")
            roots.append(package)
        old, active = roots
        pm, root = "claude:owner", pair.project
        self.enterContext(patch.object(session_flow, "user_storage_root", return_value=pair.root / "private"))
        with session_flow._plan(root, pm, write=True) as (_, save):
            save()
        marker = "xy-" + "a" * 32
        file = session_flow.location(root, pm) / (marker + ".activation.txt")
        task = dict(role="xy-backend", paths=["orders"])
        profile = roles.resolve(root, pm, task, "writer")
        selection = roles.session_skills.select(old, "claude", "claude", task, task["role"], "writer")
        profile.update(selection)
        for name in ("roles/xy-backend.md", roles.session_skills.policy("claude"), "plugins/plugin-context.md"):
            profile["resources"][name] = digest((old / name).read_bytes())
        binding = dict(marker=marker, profile=profile, kind="writer", agent="child", workspace=str(root),
                       shared_workspace=True, shared_inputs=[], shared_nonce="nonce", claude_start="toolu_start",
                       claude_shared_activation=str(file), host_permissions=True, native_tool_evidence=True)
        with patch.object(roles, "PACKAGE", old):
            text, (_, skills) = roles.activation_bundle(profile, marker, shared_nonce="nonce", host_permissions=True)
        private_storage.store_bytes(file, text.encode())
        self.enterContext(patch.object(roles, "PACKAGE", active))
        events = []

        with self.assertRaises(TaskGraphError):
            native._shared_file_paths(root, pm, binding, success=True)
        binding["claude_activation_sha256"] = digest(text.encode())
        with self.assertRaises(TaskGraphError):
            roles.shared_claude_bundle(binding, None)
        for index, (path, body) in enumerate([(str(file), text), *skills]):
            cid = f"toolu_{index}"
            call = dict(type="tool_use", name="Read", id=cid, input=dict(file_path=path))
            output = dict(type="tool_result", tool_use_id=cid, content=body, is_error=False)
            for role, block in (("assistant", call), ("user", output)):
                events.append(dict(type=role, message=dict(role=role, content=[block])))
        wrong = skills[0][0].replace(str(old), str(active))
        transcript = (["READY " + marker, "DELIVERED " + marker], events, events)
        with patch.object(native, "_claude", return_value=transcript):
            self.assertTrue(native.observe(root, pm, binding, "DELIVERED")["role_verified"])
            events[2]["message"]["content"][0]["input"]["file_path"] = wrong
            with self.assertRaisesRegex(TaskGraphError, "expected distinct native Skill"):
                native.observe(root, pm, binding, "DELIVERED")
        for changed in (text + " ", text.replace(str(old), str(active), 1), text.replace(str(old), str(active)),
                        text.replace(str(old), str(pair.root / "untrusted"))):
            private_storage.store_bytes(file, changed.encode())
            with self.assertRaises(TaskGraphError):
                native._shared_file_paths(root, pm, binding, success=True)
        private_storage.store_bytes(file, text.encode())
        runtime_store._write_pointer(store, dict(state, retained=[state["active"]], previous=None))
        with self.assertRaises(TaskGraphError):
            native._shared_file_paths(root, pm, binding, success=True)
        runtime_store._write_pointer(store, state)
        (old / "plugins/source_pack.py").write_text("changed")
        with self.assertRaises(TaskGraphError):
            native._shared_file_paths(root, pm, binding, success=True)


def pair(command, cid, output):
    return [dict(type='response_item', payload=dict(type='function_call', namespace='functions',
                 name='exec_command', call_id=cid, arguments=json.dumps(dict(cmd=command)))),
            dict(type='response_item', payload=dict(type='function_call_output', call_id=cid,
                 output=json.dumps(dict(exit_code=0, output=output))))]


class SharedAuthorityTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = self.home / 'project'
        self.root.mkdir()
        self.enterContext(patch.object(session_flow, 'user_storage_root', return_value=self.home / 'private'))
        self.pm = 'codex:owner'
        with session_flow._plan(self.root, self.pm, write=True) as (_, save):
            save()
        self.marker = 'xy-' + 'a' * 32
        self.activation = 'CURRENT ACTIVATION\n'
        self.verification = 'CURRENT VERIFICATION\n'
        self.directory = session_flow.location(self.root, self.pm)
        self.file = self.directory / (self.marker + '.activation.txt')
        self.verify = self.directory / (self.marker + '.verification.txt')
        for path, text in ((self.file, self.activation), (self.verify, self.verification)):
            path.write_text(text)
            path.chmod(0o600)
        self.binding = dict(marker=self.marker, agent='child', workspace=str(self.root), kind='writer',
                            launch_contract='codex-task-v1', shared_workspace=True,
                            shared_activation_file=str(self.file), shared_verification_file=str(self.verify),
                            verification_prompt=self.verification,
                            profile=dict(skills=['test-skill'], model=None, effort=None))
        self.enterContext(patch('lib.harness.dispatch.session_roles.activation_bundle',
                               return_value=(self.activation, (None, [('/skills/test/SKILL.md', 'SKILL BODY\n')]))))

    def events(self):
        return ([dict(type='event_msg', payload=dict(type='task_started', turn_id='patch'))]
                + pair('cat -- ' + str(self.file), 'activation', self.activation)
                + pair('cat -- /skills/test/SKILL.md', 'skill', 'SKILL BODY\n')
                + [dict(type='event_msg', payload=dict(type='task_complete', turn_id='patch'))]
                + [dict(type='event_msg', payload=dict(type='task_started', turn_id='verify'))]
                + pair('cat -- ' + str(self.verify), 'verification', self.verification)
                + pair('check', 'check', 'ok')
                + [dict(type='event_msg', payload=dict(type='task_complete', turn_id='verify'))])

    def runtime(self, events):
        return native._runtime('codex', self.binding, events, True, verified_ids=frozenset({'check'}))

    def test_file_activation_without_user_message(self):
        native._shared_file_paths(self.root, self.pm, self.binding, success=True)
        events = self.events()
        observed = self.runtime(events)
        self.assertTrue(observed['role_verified'])
        self.assertEqual(observed['skills_read'], ['test-skill'])

    def test_activation_requires_first_exact_successful_read(self):
        for mutate in ('skip', 'truncated', 'swap', 'replay', 'pending'):
            events = self.events()
            if mutate == 'skip':
                del events[1:3]
            elif mutate == 'truncated':
                events[2]['payload']['output'] = json.dumps(dict(exit_code=0, output='CURRENT'))
            elif mutate == 'swap':
                events[1:3], events[3:5] = events[3:5], events[1:3]
            elif mutate == 'replay':
                events[5:5] = pair('cat -- ' + str(self.file), 'again', self.activation)
            else:
                events[2:2] = pair('check', 'bypass', 'ok')
            with self.subTest(mutate=mutate), self.assertRaises(TaskGraphError):
                self.runtime(events)

    def test_retained_codex_activation_requires_exact_render_and_bound_origin(self):
        from lib.harness.dispatch import session_roles
        binding = dict(self.binding, host_permissions=True)
        original = self.home / "previous"
        saved = "PREVIOUS ACTIVATION"
        self.file.write_text(saved)
        def render(binding, package=None):
            return (saved if package == original else self.activation, (None, []))
        with patch.object(session_roles, "bound_activation_bundle", side_effect=render), \
                patch.object(session_roles, "_retained_activation", return_value=original) as retained:
            shared = native._shared_file_paths(self.root, self.pm, binding, success=True)
            retained.assert_called_once_with(binding["profile"], saved.encode())
            self.assertEqual(shared[0], original)
            self.file.write_text(saved + " changed")
            with self.assertRaises(TaskGraphError):
                native._shared_file_paths(self.root, self.pm, binding, success=True)

    def test_authority_file_location_and_bytes_are_bound(self):
        changed = dict(self.binding, shared_activation_file=str(self.home / 'other.txt'))
        with self.assertRaises(TaskGraphError):
            native._shared_file_paths(self.root, self.pm, changed, success=True)
        self.file.write_text('old authority')
        with self.assertRaises(TaskGraphError):
            native._shared_file_paths(self.root, self.pm, self.binding, success=True)

    def test_legacy_binding_still_needs_user_activation(self):
        del self.binding['shared_activation_file']
        with self.assertRaisesRegex(TaskGraphError, 'tool before role activation'):
            self.runtime(self.events())

    def test_authority_reads_cannot_double_as_approved_commands(self):
        with self.assertRaises(TaskGraphError):
            native._runtime('codex', self.binding, self.events(), True,
                            verified_ids=frozenset({'activation', 'check'}))

    def reviewer_original(self):
        from lib.harness.dispatch import session_auto_evidence
        writer = dict(self.binding, kind='writer', agent='writer')
        runs, bodies, _ = session_auto_evidence.prepare(self.root, self.pm, writer, pair('build', 'build', 'built'), ['build'])
        session_auto_evidence.publish(self.root, runs, bodies)
        self.binding['kind'] = 'reviewer'
        self.binding.pop('shared_verification_file', None)
        self.binding['shared_review_files'] = {runs[0]['path']: runs[0]['sha256']}
        read = pair('cat -- ' + runs[0]['path'], 'original', bodies[0].decode())
        return self.events()[:5], read, pair('check', 'check', 'ok')

    def test_shared_reviewer_reads_bound_original_after_skills_before_checks(self):
        prefix, original, command = self.reviewer_original()
        self.assertTrue(self.runtime(prefix + original + command)['role_verified'])

    def test_original_reread_validates_each_new_call_without_increasing_coverage(self):
        prefix, original, command = self.reviewer_original()
        path = next(iter(self.binding['shared_review_files']))
        reread = pair('cat -- ' + path, 'again', Path(path).read_text())
        self.assertTrue(self.runtime(prefix + original + reread + command)['role_verified'])
        with self.assertRaises(TaskGraphError):
            self.runtime(prefix + original + pair('cat -- ' + path, 'again', 'truncated') + command)
        self.binding['shared_review_files'][path + '.other'] = 'a' * 64
        with self.assertRaisesRegex(TaskGraphError, 'before all shared original'):
            self.runtime(prefix + original + reread + command)

    def test_shared_reviewer_rejects_missing_truncated_replayed_batched_and_early_original(self):
        prefix, original, command = self.reviewer_original()
        truncated = pair(json.loads(original[0]['payload']['arguments'])['cmd'],
                         'original', 'truncated')
        for events in (prefix + command, prefix + truncated + command,
                       prefix + original + original + command,
                       prefix[:3] + original + prefix[3:] + command,
                       prefix + original[:1] + command + original[1:]):
            with self.subTest(events=events), self.assertRaises(TaskGraphError):
                self.runtime(events)
        paged = json.loads(original[0]['payload']['arguments'])
        path = next(iter(self.binding['shared_review_files']))
        for cmd in ("sed -n '1,2p' " + path, 'cat -- ' + path + '; cat -- ' + path):
            with self.subTest(cmd=cmd), self.assertRaises(TaskGraphError):
                self.runtime(prefix + pair(cmd, 'original', 'anything') + command)

    def test_shared_reviewer_rejects_changed_original_digest_wrong_role_and_bypass(self):
        prefix, original, command = self.reviewer_original()
        path = next(iter(self.binding['shared_review_files']))
        self.binding['shared_review_files'][path] = '0' * 64
        with self.assertRaises(TaskGraphError):
            self.runtime(prefix + original + command)
        self.binding['kind'] = 'writer'
        with self.assertRaises(TaskGraphError):
            self.runtime(prefix + command)

    def test_shared_reviewer_original_cannot_be_an_approved_command(self):
        prefix, original, command = self.reviewer_original()
        with self.assertRaises(TaskGraphError):
            native._runtime('codex', self.binding, prefix + original + command, True,
                            verified_ids=frozenset({'original', 'check'}))
