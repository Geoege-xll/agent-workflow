"""Source-level Claude permissions for the PM's private native bindings."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.harness.dispatch import session_flow as flow
from platforms.claude.hooks import session_start as hook


class ClaudeAuthorizationTest(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = home / "project"
        self.cwd = home / "workspace"
        self.root.mkdir()
        self.cwd.mkdir()
        self.enterContext(patch.object(hook, "PLUGIN", Path(__file__).resolve().parents[3]))
        self.enterContext(patch.object(hook, "package_identity", return_value=("xy-workflow", "source")))
        self.enterContext(patch.dict(os.environ, CLAUDE_PROJECT_DIR=str(self.root)))
        self.enterContext(patch.object(flow, "user_storage_root", return_value=home / "private"))
        self.event = dict(hook_event_name="PreToolUse", agent_id="qa1", agent_type="xy-workflow:xy-qa",
                          session_id=str(uuid4()), cwd=str(self.cwd), tool_name="Read", tool_input={})
        scope = dict(id="A", revision=1, paths=["a"], solution="test", acceptance="a", goal="a", commands=["check"])
        pm = hook.session_identity(self.event)
        approval = flow.session_inception._snapshot(self.root, pm, scope)
        approval.update(event=dict(current="observed"), key="observed")
        binding = dict(workspace=str(self.cwd), agent="qa1", profile=dict(role="xy-qa", selector="xy-workflow:xy-qa"))
        with flow._plan(self.root, pm, write=True) as (state, save):
            state["agents"].append("qa1")
            state["tasks"]["A"] = dict(scope, approval=approval, binding=binding, status="reviewing")
            save()

    def test_named_role_uses_current_session_and_workspace_only(self):
        for value in ("xy-qa", "xy-workflow:xy-qa"):
            self.assertIsNone(hook.hook_output(dict(self.event, agent_type=value)))
        for changes in (dict(agent_type="xy-workflow:xy-web"), dict(agent_id="new"), dict(cwd=str(self.root))):
            with self.subTest(changes=changes):
                self.assertEqual("deny", hook.hook_output({**self.event, **changes})["permissionDecision"])
        self.assertIsNone(hook.hook_output(dict(self.event, tool_name="Bash", tool_input={"command": "check"})))
        self.assertIsNone(hook.hook_output(dict(self.event, session_id=str(uuid4()), cwd=str(self.root))))

    def test_tool_event_can_veto_but_cannot_grant_or_certify_preferences(self):
        pm = hook.session_identity(self.event)
        with flow._plan(self.root, pm, write=True) as (state, save):
            state["tasks"]["A"]["binding"]["profile"].update(model="sonnet", effort="high")
            save()
        event = dict(self.event, model="claude-sonnet-4-6", effort={"level": "high"})
        self.assertIsNone(hook.hook_output(event))
        self.assertIsNone(hook.hook_output(self.event))  # Older hosts still require final evidence.
        for overrides in (dict(model="claude-opus-4-6"), dict(effort={"level": "low"}),
                          dict(effort="medium"), dict(agent_id="other")):
            with self.subTest(overrides=overrides):
                self.assertEqual("deny", hook.hook_output({**event, **overrides})["permissionDecision"])
        with flow._plan(self.root, pm, write=False) as (state, _):
            self.assertEqual(state["tasks"]["A"]["status"], "reviewing")
            self.assertNotIn("reviewer_runtime", state["tasks"]["A"])

    def test_generic_injected_reviewer_requires_matching_binding_and_directory(self):
        pm = hook.session_identity(self.event)
        generic = dict(self.event, agent_type="general-purpose")
        self.assertEqual("deny", hook.hook_output(generic)["permissionDecision"])
        with flow._plan(self.root, pm, write=True) as (state, save):
            state["tasks"]["A"]["binding"]["profile"]["mode"] = "injected"
            save()
        self.assertIsNone(hook.hook_output(generic))
        self.assertEqual("deny", hook.hook_output(self.event)["permissionDecision"])
        self.assertIsNone(hook.hook_output(dict(generic, agent_id="unrelated", cwd=str(self.root))))
        folder = flow.location(self.root, pm) / "waiting"
        folder.mkdir()
        for unexpected in (None, "other:xy-qa", "xy-workflow:pm"):
            result = hook.hook_output(dict(generic, agent_type=unexpected, cwd=str(folder)))
            self.assertEqual("deny", result["permissionDecision"])
        self.assertEqual("deny", hook.hook_output(dict(generic, agent_id="unbound", cwd=str(folder)))["permissionDecision"])

    def test_unknown_state_never_grants_tools_or_leaks_paths(self):
        for failure in (BlockingIOError(), ValueError(str(self.root))):
            with patch.object(flow, "tool_status", side_effect=failure):
                result = hook.hook_output(self.event)
                self.assertEqual("deny", result["permissionDecision"])
                self.assertNotIn(str(self.root), result["permissionDecisionReason"])
        for name in ("other:xy-qa", "xy-workflow:pm", None):
            self.refused(dict(self.event, agent_type=name))
            self.assertIsNone(hook.hook_output(dict(self.event, agent_type=name, agent_id="unrelated", cwd=str(self.root))))

    def shared_child(self):
        pm = hook.session_identity(self.event)
        with flow._plan(self.root, pm, write=True) as (state, save):
            state["tasks"]["A"]["binding"].update(workspace=str(self.root), shared_workspace=True)
            save()
        event = dict(self.event, cwd=str(self.root), tool_name="Write", tool_input={"file_path": "a"})
        del event["agent_type"]
        return event

    def refused(self, event, status=None):
        result = hook.hook_output(event)
        self.assertEqual(result["permissionDecision"], "deny")
        reason = result["permissionDecisionReason"]
        if status:
            self.assertIn("[" + status + "]", reason)
        self.assertNotIn(str(self.root), reason)

    def test_shared_child_with_missing_or_wrong_role_cannot_escape_on_lock_or_read_failure(self):
        from lib.runtime.platform_fs import DirectoryLockBusy
        event = self.shared_child()
        for fields in ({}, {"agent_type": None}, {"agent_type": []}, {"agent_type": "other:xy-qa"},
                       {"agent_type": "xy-workflow:pm"}, {"agent_type": "general-purpose"}):
            child = dict(event, **fields)
            with self.subTest(role=fields):
                self.refused(child)
                with patch.object(flow.private_storage, "directory_lock", side_effect=DirectoryLockBusy(str(self.root))):
                    self.refused(child, "busy")
                for failure in (PermissionError(str(self.root)), OSError(str(self.root)), ValueError(str(self.root))):
                    with patch.object(flow.private_storage, "read_plan", side_effect=failure):
                        self.assertIsNone(hook.hook_output(child))
        self.assertFalse((self.root / "a").exists())

    def test_unreadable_plan_cannot_supply_identity_and_inconsistent_binding_is_rejected(self):
        event = self.shared_child()
        for child in (event, dict(event, agent_type="general-purpose")):
            with patch.object(flow.private_storage, "read_plan", return_value=None):
                self.assertIsNone(hook.hook_output(child))
            with patch.object(os.path, "lexists", return_value=False):
                self.assertIsNone(hook.hook_output(child))
        pm = hook.session_identity(event)
        with flow._plan(self.root, pm, write=True) as (state, save):
            state["agents"] = []
            save()
        self.refused(event, "invalid_record")
        self.refused(dict(event, agent_type="general-purpose"), "invalid_record")

    def test_shared_child_directory_contention_emits_a_native_denial(self):
        from contextlib import redirect_stdout
        import io
        import json
        import sys
        event = self.shared_child()
        folder = flow.location(self.root, hook.session_identity(event))
        lock = flow.private_storage.directory_lock
        # Use a second descriptor with the timeout already expired. Exercise
        # the real non-blocking flock without delaying the suite five seconds.
        def immediate(path, *, shared, deadline):
            return lock(path, shared=shared, deadline=0)
        stdin = io.TextIOWrapper(io.BytesIO(json.dumps(event).encode()))
        with stdin, lock(folder), patch.object(flow.private_storage, "directory_lock", side_effect=immediate), \
                patch.object(sys, "stdin", stdin), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(hook.main(), 0)
        result = json.loads(output.getvalue())["hookSpecificOutput"]
        self.assertEqual(result["permissionDecision"], "deny")
        self.assertIn("[busy]", result["permissionDecisionReason"])
        self.assertNotIn(str(folder), output.getvalue())

    def test_lost_role_requires_verified_negative_for_native_children_only(self):
        event = self.shared_child()
        ordinary = dict(event)
        del ordinary["agent_id"]
        with patch.object(flow, "_plan", side_effect=BlockingIOError()):
            self.assertIsNone(hook.hook_output(ordinary))
            self.assertIsNone(hook.hook_output(dict(ordinary, agent_type="other:pm")))
            self.assertIsNone(hook.hook_output(dict(ordinary, agent_transcript_path="unidentified-child")))
            self.assertIsNone(hook.hook_output(dict(event, hook_event_name="Stop")))
        other = dict(event, agent_id="unrelated")
        for fields in ({}, {"agent_type": "other:role"}, {"agent_type": "general-purpose"}):
            self.assertIsNone(hook.hook_output(dict(other, **fields)))
            self.assertIsNone(hook.hook_output(dict(event, session_id=str(uuid4()), **fields)))
        nested = self.root / "workflows"
        nested.mkdir()
        self.assertIsNone(hook.hook_output(dict(other, cwd=str(nested))))
        with patch.object(flow.private_storage, "directory_lock", side_effect=BlockingIOError()):
            self.assertIsNone(hook.hook_output(dict(other, cwd=str(nested))))

    def test_writer_tools_require_active_binding_and_matching_workspace(self):
        from lib.harness.dispatch import session_workspace as ws
        (self.root / "src").mkdir()
        (self.root / "src/input").write_text("read only")
        self.cwd.rmdir()
        scope = dict(id="A", paths=["src"], inputs=["src/input"])
        baseline = ws.create(self.root, self.cwd, scope)
        pm = hook.session_identity(self.event)
        with flow._plan(self.root, pm, write=True) as (state, save):
            task = state["tasks"]["A"]
            task.update(status="writing", isolation=baseline, guard={})
            save()
        with patch.object(flow, "_verify"), patch.object(flow, "_dependencies", return_value=True), \
                patch.object(flow.write_guard, "held"):
            for tool in ("Write", "Edit", "MultiEdit"):
                event = dict(self.event, tool_name=tool, tool_input=dict(file_path="src/output"))
                self.assertEqual("active", flow.tool_status(self.root, pm, "qa1", self.cwd, event))
            wrong_dir = self.root / "other"
            wrong_dir.mkdir()
            event = dict(self.event, tool_name="Write", tool_input=dict(file_path="src/output"))
            self.assertEqual("inactive", flow.tool_status(self.root, pm, "qa1", wrong_dir, event))
