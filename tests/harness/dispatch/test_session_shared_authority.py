"""Shared native file authority works without projected user messages."""
import json
import os
from pathlib import Path
import shlex
import unittest
from unittest.mock import patch

from lib.harness.dispatch import private_storage, session_auto_evidence, session_flow, session_roles as roles
from lib.harness.qa import session_delivery
from lib.harness.task_graph.model import TaskGraphError
from tests.harness.dispatch import test_shared_workspace


class RetainedClaudeActivationTest(unittest.TestCase):
    def test_upgrade_preserves_verified_claude_material_and_private_handoff(self):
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
                       shared_workspace=True, host_permissions=True)

        def retained():
            return runtime_store.verify_retained_package(old, "claude", active=active)

        self.assertEqual(old, retained())
        with patch.object(roles, "PACKAGE", retained()):
            text, (_, skills) = roles.bound_activation_bundle(binding)
        self.assertTrue(skills)
        for path, body in skills:
            self.assertTrue(Path(path).is_relative_to(old))
            self.assertEqual(Path(path).read_bytes(), body.encode())
            self.assertIn(path, text)
        private_storage.store_handoff(file, text.encode(), plan_folder=file.parent)
        for changed in (text + " ", text.replace(str(old), str(active), 1), text.replace(str(old), str(active)),
                        text.replace(str(old), str(pair.root / "untrusted"))):
            with self.assertRaises(TaskGraphError):
                private_storage.store_handoff(file, changed.encode(), plan_folder=file.parent)
            self.assertEqual(text.encode(), private_storage.read_private_bytes(file))
        runtime_store._write_pointer(store, dict(state, retained=[state["active"]], previous=None))
        with self.assertRaises(RuntimeError):
            retained()
        runtime_store._write_pointer(store, state)
        self.assertEqual(old, retained())
        (old / "plugins/source_pack.py").write_text("changed")
        with self.assertRaises(RuntimeError):
            retained()


class RetainedCodexActivationTest(unittest.TestCase):
    def test_registered_fixed_and_managed_origins_have_the_same_verdict(self):
        from shutil import copytree
        from plugins import runtime_store
        from tests.packaging.test_runtime_store import RuntimePair, digest

        pair = RuntimePair(self)
        self.enterContext(patch.dict(os.environ, pair.env, clear=True))
        fixed = pair.fixed["codex"]
        managed = pair.activate("codex", pair.first) / "codex"
        # Distinct candidate pins with identical role, Skill and native bootstrap commitments.
        # The RuntimePair's normal second archive changes the latter's source_pack identity.
        manifest = json.loads(pair.first.read_bytes())
        manifest["source"]["tree_sha256"] = digest(b"second candidate")
        pair.first.write_text(json.dumps(manifest))
        active = pair.activate("codex", pair.first) / "codex"
        store = runtime_store._store("codex")
        state = runtime_store._state(store, "codex")
        fixed_sha = digest((fixed / "sources.json").read_bytes())
        pm, root = "codex:owner", pair.project
        self.enterContext(patch.object(session_flow, "user_storage_root", return_value=pair.root / "private"))
        with session_flow._plan(root, pm, write=True) as (_, save):
            save()
        task = dict(role="xy-backend", paths=["orders"])
        marker = "xy-" + "a" * 32
        file = session_flow.location(root, pm) / (marker + ".activation.txt")
        profile = roles.resolve(root, pm, task, "writer", mode="injected")
        profile.update(roles.session_skills.select(fixed, "codex", "codex", task, task["role"], "writer"))
        for name in ("roles/xy-backend.md", roles.session_skills.policy("codex"), "plugins/plugin-context.md"):
            profile["resources"][name] = digest((fixed / name).read_bytes())
        binding = dict(marker=marker, profile=profile, kind="writer", workspace=str(root),
                       shared_workspace=True, host_permissions=True, launch_contract="codex-task-v1")

        def retained(origin=fixed):
            return runtime_store.verify_retained_package(origin, "codex", active=active)

        for origin in (fixed, managed):
            with self.subTest(origin=origin):
                self.assertEqual(str(origin), runtime_store.retained_source(origin, "codex", fixed_sha)["root"])
                self.assertEqual(origin, retained(origin))
                with patch.object(roles, "PACKAGE", origin):
                    text, (_, skills) = roles.bound_activation_bundle(binding)
                self.assertTrue(skills)
                for path, body in skills:
                    self.assertTrue(Path(path).is_relative_to(origin))
                    self.assertEqual(Path(path).read_bytes(), body.encode())
                    self.assertIn(path, text)
                if origin == fixed:
                    saved = text.encode()
                    private_storage.store_handoff(file, saved, plan_folder=file.parent)
                else:
                    with self.assertRaises(TaskGraphError):
                        private_storage.store_handoff(file, text.encode(), plan_folder=file.parent)
        duplicate = pair.root / "unregistered"
        copytree(fixed, duplicate)
        for path in (duplicate, pair.fixed["claude"], fixed.parent / "unused" / ".." / fixed.name):
            with self.subTest(path=path), self.assertRaises(RuntimeError):
                retained(path)
        self.assertEqual(saved, private_storage.read_private_bytes(file))
        for entry in (None, dict(host="codex", sha256="0" * 64), dict(host="claude", sha256=fixed_sha)):
            entries = dict(state["entries"])
            if entry is None:
                entries.pop(str(fixed))
            else:
                entries[str(fixed)] = entry
            runtime_store._write_pointer(store, dict(state, entries=entries))
            with self.assertRaises(RuntimeError):
                retained()
        runtime_store._write_pointer(store, state)
        other_data = str(pair.root / "other-data")
        with patch.dict(pair.env, PLUGIN_DATA=other_data):
            pair.activate("codex", pair.first)
        with patch.dict(os.environ, PLUGIN_DATA=other_data):
            with self.assertRaises(RuntimeError):
                retained()
        for relative in ("roles/xy-backend.md", "plugins/source_pack.py"):
            path = fixed / relative
            body = path.read_bytes()
            path.write_bytes(body + b"changed")
            try:
                with self.assertRaises(RuntimeError):
                    retained()
            finally:
                path.write_bytes(body)
        changed_active = pair.activate("codex", pair.second) / "codex"
        with self.assertRaises(RuntimeError):
            retained()
        self.assertEqual(fixed, runtime_store.verify_retained_package(fixed, "codex", active=changed_active))
        self.assertEqual(saved, private_storage.read_private_bytes(file))


def pair(command, cid, output):
    return [dict(type='response_item', payload=dict(type='function_call', namespace='functions',
                 name='exec_command', call_id=cid, arguments=json.dumps(dict(cmd=command)))),
            dict(type='response_item', payload=dict(type='function_call_output', call_id=cid,
                 output=json.dumps(dict(exit_code=0, output=output))))]


class SharedAuthorityTest(unittest.TestCase):
    def setUp(self):
        flow = self.flow = test_shared_workspace.SharedWorkspaceTest()
        self.addCleanup(flow.doCleanups)
        flow.setUp()
        flow.contract_writer()
        self.root, self.pm = flow.root, flow.fixture.pm
        self.file = Path(flow.bound["instructions"]["activation_file"])
        with session_flow._plan(self.root, self.pm, write=False) as (state, _):
            self.task = state["tasks"]["A"]
        self.binding = self.task["binding"]

    def capture(self, events):
        return session_auto_evidence.prepare(self.root, self.pm, self.binding, events, ["cat board"])

    def test_bound_authority_matches_original_role_and_skills(self):
        text, (_, skills) = roles.bound_activation_bundle(self.binding)
        self.assertEqual(session_flow.location(self.root, self.pm), self.file.parent)
        self.assertEqual(text.encode(), private_storage.read_private_bytes(self.file))
        self.assertIn(self.flow.marker, text)
        self.assertTrue(skills)
        for path, body in skills:
            self.assertEqual(Path(path).read_bytes(), body.encode())
            self.assertIn(path, text)

    def test_role_and_launch_options_cannot_be_substituted(self):
        roles.verify_profile(self.root, self.pm, self.task, self.binding)
        profile = self.binding["profile"]
        for change in (dict(skills=[]), dict(role="xy-qa"), dict(host="claude"),
                       dict(native_arguments=dict(profile["native_arguments"], fork_turns="all"))):
            with self.subTest(change=change), self.assertRaises(TaskGraphError):
                roles.verify_profile(self.root, self.pm, self.task, dict(self.binding, profile=dict(profile, **change)))

    def test_private_handoff_retry_preserves_original_bytes(self):
        body = self.file.read_bytes()
        private_storage.store_handoff(self.file, body, plan_folder=self.file.parent)
        with self.assertRaises(TaskGraphError):
            private_storage.store_handoff(self.file, body + b"changed", plan_folder=self.file.parent)
        self.assertEqual(body, self.file.read_bytes())
        self.file.chmod(0o644)
        with self.assertRaises(TaskGraphError):
            private_storage.read_private_bytes(self.file)
        self.file.chmod(0o600)
        target = self.file.rename(self.file.with_suffix(".other"))
        self.file.symlink_to(target)
        with self.assertRaisesRegex(ValueError, "single-link regular file"):
            private_storage.read_private_bytes(self.file)
        self.assertEqual(body, target.read_bytes())

    def test_handoff_reads_neither_required_nor_accepted_as_command_receipts(self):
        reads = pair("cat -- " + shlex.quote(str(self.file)), "handoff", self.file.read_text())
        command = pair("cat board", "check", "board")
        with self.assertRaises(TaskGraphError):
            self.capture(reads)
        for events in (command, command + reads, reads + command):
            runs, bodies, ids = self.capture(events)
            self.assertEqual({"check"}, ids)
            self.assertEqual([self.flow.agent], [r["agent_id"] for r in runs])
            self.assertEqual(command, [json.loads(line) for line in bodies[0].splitlines()])

    def test_only_complete_successful_approved_command_is_evidence(self):
        for case in ("missing", "pending", "wrong-path", "batch", "tool", "exit", "truncated",
                     "wrong-workspace", "wrong-call", "replay"):
            events = pair("cat board", "check", "board")
            call, result = (e["payload"] for e in events)
            if case == "missing":
                events.clear()
            elif case == "pending":
                events.pop()
            elif case == "wrong-path":
                call["arguments"] = json.dumps(dict(cmd="cat other"))
            elif case == "batch":
                call["arguments"] = json.dumps(dict(cmd="cat board; cat board"))
            elif case == "tool":
                call["name"] = "Read"
            elif case == "exit":
                result["output"] = json.dumps(dict(exit_code=1, output="board"))
            elif case == "truncated":
                result["output"] = json.dumps(dict(exit_code=0, output="Warning: truncated output (100 bytes)"))
            elif case == "wrong-workspace":
                call["arguments"] = json.dumps(dict(cmd="cat board", workdir=str(self.root.parent)))
            elif case == "wrong-call":
                result["call_id"] = "unrelated"
            else:
                events += events
            with self.subTest(case=case), self.assertRaises(TaskGraphError):
                self.capture(events)

    def original(self):
        runs, bodies, _ = self.capture(pair("cat board", "check", "board"))
        session_auto_evidence.publish(self.root, runs, bodies)
        return runs[0], bodies[0]

    def test_original_bound_to_project_pm_actor_and_digest(self):
        run, body = self.original()
        self.assertEqual(body, session_auto_evidence.read(self.root, run["path"]))
        session_delivery.validate_runs(self.root, self.task, dict(runs=[run]), "writer", pm=self.pm)
        other = self.root.parent / "other-project"
        other.mkdir()
        for root, pm, change in ((other, self.pm, {}), (self.root.parent, self.pm, {}),
                                 (self.root, "codex:other", {}), (self.root, self.pm, dict(sha256="0" * 64)),
                                 (self.root, self.pm, dict(agent_id="other")), (self.root, self.pm, dict(call_id="other"))):
            with self.subTest(root=root, pm=pm, change=change), self.assertRaises(TaskGraphError):
                session_delivery.validate_runs(root, self.task, dict(runs=[dict(run, **change)]), "writer", pm=pm)

    def test_reread_checks_original_again_and_rejects_substitution(self):
        run, body = self.original()
        path = Path(run["path"])
        for damaged in (body[:10], body + b"changed"):
            session_delivery.validate_runs(self.root, self.task, dict(runs=[run]), "writer", pm=self.pm)
            path.write_bytes(damaged)
            with self.assertRaises(TaskGraphError):
                session_delivery.validate_runs(self.root, self.task, dict(runs=[run]), "writer", pm=self.pm)
            path.write_bytes(body)
        other = path.rename(path.with_suffix(".other"))
        path.symlink_to(other)
        with self.assertRaises(TaskGraphError):
            session_delivery.validate_runs(self.root, self.task, dict(runs=[run]), "writer", pm=self.pm)

    def reviewer(self):
        flow = self.flow
        flow.board.write_text("board")
        flow.turn("DELIVERED " + flow.marker, calls=flow.command("cat board", "board"))
        self.assertEqual("awaiting_qa", flow.cli("deliver", auto_evidence=True)["status"])
        launch = flow.reserve(contract=True)
        flow.spawn(launch, launch["task_name"])
        self.assertNotEqual(self.binding["agent"], flow.agent)
        self.assertEqual("reviewing", flow.bind()["status"])
        original, = flow.bound["instructions"]["review_runs"]
        self.assertEqual(self.binding["agent"], original["agent_id"])
        return Path(original["path"])

    def test_review_requires_intact_writer_original_even_after_qa_check(self):
        path = self.reviewer()
        flow = self.flow
        flow.runs(reviewer=True)
        body = path.read_bytes()
        path.unlink()
        for changed in (None, body[:10], body + b"changed"):
            if changed is not None:
                path.write_bytes(changed)
                path.chmod(0o600)
            with self.subTest(changed=changed is not None), self.assertRaises(TaskGraphError):
                flow.cli("review", verdict="PASS", auto_evidence=True)
            self.assertEqual("reviewing", flow.cli("view")["tasks"][0]["status"])
        path.write_bytes(body)
        self.assertEqual("accepted", flow.cli("review", verdict="PASS", auto_evidence=True)["status"])
        self.assertFalse(flow.guard())

    def test_review_original_is_no_substitute_for_independent_execution(self):
        path = self.reviewer()
        flow = self.flow
        flow.turn(flow.fixture.terminal("PASS", flow.marker),
                  calls=flow.command("cat -- " + shlex.quote(str(path)), path.read_text()))
        with self.assertRaises(TaskGraphError):
            flow.cli("review", verdict="PASS", auto_evidence=True)
        self.assertEqual("reviewing", flow.cli("view")["tasks"][0]["status"])
        flow.runs(reviewer=True)
        self.assertEqual("accepted", flow.cli("review", verdict="PASS", auto_evidence=True)["status"])
