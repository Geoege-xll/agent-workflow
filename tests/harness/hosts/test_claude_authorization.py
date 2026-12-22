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
        for changes in (dict(agent_type="xy-workflow:xy-web"), dict(agent_id="new"), dict(cwd=str(self.root)),
                        dict(session_id=str(uuid4())), dict(tool_name="Write", tool_input={"file_path": "a"}),
                        dict(tool_name="Bash", tool_input={"command": "other"}),
                        dict(tool_name="Bash", tool_input={"command": "check", "run_in_background": True})):
            with self.subTest(changes=changes):
                self.assertEqual("deny", hook.hook_output({**self.event, **changes})["permissionDecision"])
        self.assertIsNone(hook.hook_output(dict(self.event, tool_name="Bash", tool_input={"command": "check"})))

    def test_tool_event_can_veto_but_cannot_grant_or_certify_preferences(self):
        pm = hook.session_identity(self.event)
        with flow._plan(self.root, pm, write=True) as (state, save):
            state["tasks"]["A"]["binding"]["profile"].update(model="sonnet", effort="high")
            save()
        event = dict(self.event, model="claude-sonnet-4-6", effort={"level": "high"})
        self.assertIsNone(hook.hook_output(event))
        self.assertIsNone(hook.hook_output(self.event))  # Older hosts still require final evidence.
        for overrides in (dict(model="claude-opus-4-6"), dict(effort={"level": "low"}),
                          dict(effort="medium"), dict(tool_name="Write"), dict(agent_id="other")):
            with self.subTest(overrides=overrides):
                self.assertEqual("deny", hook.hook_output({**event, **overrides})["permissionDecision"])
        with flow._plan(self.root, pm, write=False) as (state, _):
            self.assertEqual(state["tasks"]["A"]["status"], "reviewing")
            self.assertNotIn("reviewer_runtime", state["tasks"]["A"])

    def test_generic_injected_reviewer_does_not_inherit_broad_tool_access(self):
        pm = hook.session_identity(self.event)
        generic = dict(self.event, agent_type="general-purpose")
        self.assertEqual("deny", hook.hook_output(generic)["permissionDecision"])
        with flow._plan(self.root, pm, write=True) as (state, save):
            state["tasks"]["A"]["binding"]["profile"]["mode"] = "injected"
            save()
        self.assertIsNone(hook.hook_output(generic))
        self.assertEqual("deny", hook.hook_output(dict(generic, tool_name="Write"))["permissionDecision"])
        self.assertEqual("deny", hook.hook_output(self.event)["permissionDecision"])
        self.assertIsNone(hook.hook_output(dict(generic, agent_id="unrelated", cwd=str(self.root))))
        folder = flow.location(self.root, pm) / "waiting"
        folder.mkdir()
        for unexpected in (None, "other:xy-qa", "xy-workflow:pm"):
            result = hook.hook_output(dict(generic, agent_type=unexpected, cwd=str(folder)))
            self.assertEqual("deny", result["permissionDecision"])
        self.assertEqual("deny", hook.hook_output(dict(generic, agent_id="unbound", cwd=str(folder)))["permissionDecision"])

    def test_claude_skill_tool_requires_current_bound_source_and_no_extra_arguments(self):
        pm = hook.session_identity(self.event)
        with flow._plan(self.root, pm, write=True) as (state, save):
            task = state["tasks"]["A"]
            task["binding"]["profile"] = flow.session_roles.resolve(self.root, pm, task, "reviewer")
            save()
        def invoke(skill, **extra):
            return hook.hook_output(dict(self.event, tool_name="Skill", tool_input=dict(skill=skill, **extra)))
        self.assertIsNone(invoke("xy-workflow:xy-qa-review"))
        for name in ("xy-qa-review", "other:xy-qa-review", "xy-workflow:xy-plan", "xy-workflow:xy-ui-design"):
            self.assertEqual("deny", invoke(name)["permissionDecision"])
        self.assertEqual("deny", invoke("xy-workflow:xy-qa-review", args="rewrite")["permissionDecision"])

    def test_unknown_state_never_grants_tools_or_leaks_paths(self):
        for failure in (BlockingIOError(), ValueError(str(self.root))):
            with patch.object(flow, "tool_status", side_effect=failure):
                result = hook.hook_output(self.event)
                self.assertEqual("deny", result["permissionDecision"])
                self.assertNotIn(str(self.root), result["permissionDecisionReason"])
        for name in ("other:xy-qa", "xy-workflow:pm", None):
            self.assertIsNone(hook.hook_output(dict(self.event, agent_type=name)))

    def test_writer_tools_use_frozen_physical_workspace_scope(self):
        from lib.harness.dispatch import session_workspace as ws
        (self.root / 'src').mkdir()
        (self.root / 'src/input').write_text('read only')
        self.cwd.rmdir()
        scope = dict(id='A', paths=['src'], inputs=['src/input'])
        baseline = ws.create(self.root, self.cwd, scope)
        pm = hook.session_identity(self.event)
        with flow._plan(self.root, pm, write=True) as (state, save):
            task = state['tasks']['A']
            task.update(status='writing', isolation=baseline, guard={})
            save()
        # These upstream approvals are orthogonal to the physical write target check.
        with patch.object(flow, '_verify'), patch.object(flow, '_dependencies', return_value=True), \
                patch.object(flow.write_guard, 'held'):
            for tool in ('Write', 'Edit', 'MultiEdit'):
                for name, expected in (('src/output', 'active'), ('src/input', 'no_match'),
                                       ('src/INPUT', 'no_match'), ('src-neighbor/file', 'no_match'),
                                       ('../project/src/file', 'no_match')):
                    with self.subTest(tool=tool, name=name):
                        event = dict(self.event, tool_name=tool, tool_input=dict(file_path=name))
                        self.assertEqual(expected, flow.tool_status(self.root, pm, 'qa1', self.cwd, event))
            self.cwd.rename(self.cwd.with_name('old-workspace'))
            self.cwd.mkdir()
            event = dict(self.event, tool_name='Write', tool_input=dict(file_path='src/output'))
            self.assertEqual('no_match', flow.tool_status(self.root, pm, 'qa1', self.cwd, event))
