"""Private session routing and silent Stop without packaged fixtures."""
import io
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.harness.dispatch import plan_objects, session_flow as flow, session_stop, session_storage
from lib.runtime.contracts import TaskGraphError
from lib.runtime.platform_fs import directory_lock
from platforms.claude.hooks import session_start as hook
from plugins import task_view


class ClaudeProgressTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.project = self.home / "project"
        self.project.mkdir()
        self.enterContext(patch.dict(os.environ, CLAUDE_PROJECT_DIR=str(self.project)))
        self.enterContext(patch.object(hook, "PLUGIN", Path(__file__).resolve().parents[3]))
        self.enterContext(patch.object(hook, "ENTRY", hook.PLUGIN, create=True))
        self.enterContext(patch.object(hook, "package_identity", return_value=("xy-workflow", "source")))
        self.event = dict(agent_type="xy-workflow:pm", session_id=str(uuid4()), cwd=str(self.project))

    def test_session_start_is_pm_only_and_plan_approval_is_scoped(self):
        start = dict(self.event, hook_event_name="SessionStart", source="compact")
        with patch("lib.harness.dispatch.harness_cli.session_command", return_value="read session-view") as command:
            context = hook.hook_output(start)["additionalContext"]
            command.assert_called_once_with(hook.PLUGIN, "claude", "claude:" + start["session_id"],
                                            "session-view", session_project=self.project)
            self.assertIn("session-authorize", context)
            self.assertNotIn("# Agent Workflow main session", context)
            for changes in (dict(agent_id="child"), dict(agent_type="xy-workflow:xy-qa"), dict(agent_type="other:pm")):
                self.assertIsNone(hook.hook_output({**start, **changes}))
        # Default main sessions without plugin agent_type still activate PM and inject main-session rules.
        plain_start = {k: v for k, v in start.items() if k != "agent_type"}
        with patch("lib.harness.dispatch.harness_cli.session_command", return_value="read session-view"):
            fallback_context = hook.hook_output(plain_start)["additionalContext"]
            self.assertIn("session-authorize", fallback_context)
            self.assertIn("# Agent Workflow main session", fallback_context)
        # UserPromptSubmit reminds main sessions (with or without agent_type) and skips children/other agents.
        prompt = dict(self.event, hook_event_name="UserPromptSubmit")
        reminder = hook.hook_output(prompt)["additionalContext"]
        self.assertIn("assessments and audits read-only", reminder)
        self.assertNotIn("session-authorize", reminder)
        self.assertIn("xy-workflow:xy-workflow", hook.hook_output(prompt)["additionalContext"])
        plain_prompt = {k: v for k, v in prompt.items() if k != "agent_type"}
        self.assertIn("xy-workflow:xy-workflow", hook.hook_output(plain_prompt)["additionalContext"])
        for changes in (dict(agent_id="child"), dict(agent_type="xy-workflow:xy-qa"), dict(agent_type="other:pm")):
            self.assertIsNone(hook.hook_output({**prompt, **changes}))
        post = dict(self.event, hook_event_name="PostToolUse", tool_name="ExitPlanMode", tool_use_id="call",
                    tool_response=dict(plan="private proposal", isAgent=False))
        context = hook.hook_output(post)["additionalContext"]
        self.assertIn(hook.digest(b"private proposal"), context)
        self.assertNotIn("private proposal", context)
        self.assertIsNone(hook.hook_output(dict(post, is_error=True)))
        plain_post = {k: v for k, v in post.items() if k != "agent_type"}
        self.assertIn(hook.digest(b"private proposal"), hook.hook_output(plain_post)["additionalContext"])

    def test_silent_stop_only_reads_own_session(self):
        sid = self.event["session_id"]
        with patch.dict(os.environ, CODEX_THREAD_ID=sid, CLAUDE_CODE_SESSION_ID=sid), \
                patch.object(Path, "cwd", return_value=self.project), \
                patch.object(session_stop, "stop_diagnostics", return_value=frozenset({"A"})) as read:
            for host in ("codex", "claude"):
                event = dict(self.event, hook_event_name="Stop", stop_hook_active=False)
                if host == "codex":
                    del event["agent_type"]
                with patch("lib.hosts.factory.packaged_host", return_value=host):
                    for changes in ({}, dict(agent_id="child"), dict(stop_hook_active=True),
                                    dict(session_id=str(uuid4())), dict(cwd=str(self.home))):
                        raw = json.dumps({**event, **changes}).encode()
                        with patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw))):
                            result = session_stop.check_pm_stop(host)
                        self.assertEqual(frozenset() if changes else frozenset({"A"}), result)
                    read.assert_called_once_with(self.project, host + ":" + sid)
                    read.reset_mock()

    def test_console_only_observes_guard_count(self):
        with patch.object(flow.write_guard, "view", return_value=[{"owner": "private"}]), \
                patch.object(flow, "view", side_effect=AssertionError):
            result = task_view._project("claude", self.project)
        self.assertEqual("ok", result["status"])
        self.assertEqual([], result["tasks"])
        self.assertNotIn("private", str(result))

    def test_stop_observes_current_commit_without_history_write_or_wait(self):
        sid = self.event["session_id"]
        data = self.home / "private"
        pm = "claude:" + sid
        options = dict(package=hook.PLUGIN)
        with session_storage.plan(data, self.project, pm, **options, write=True) as (state, save):
            state["tasks"] = {"A": dict(id="A", status="writing"), "B": dict(id="B", status="closed")}
            state["history"].append(dict(id="old", evidence="preserve"))
            save()
        folder = session_storage.locate(data, self.project, pm)
        def snapshot():
            return {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}

        original = snapshot()
        commit = json.loads(original[folder / "plan.json"])
        load = plan_objects.PlanObjects.load
        loaded = []

        def observe():
            event = dict(self.event, hook_event_name="Stop", stop_hook_active=False)
            with patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(event).encode()))):
                return session_stop.check_pm_stop("claude")

        with patch.dict(os.environ, CLAUDE_CODE_SESSION_ID=sid), patch.object(Path, "cwd", return_value=self.project), \
                patch.object(session_stop, "user_storage_root", return_value=data), \
                patch("lib.hosts.factory.packaged_host", return_value="claude"), \
                patch.object(plan_objects.PlanObjects, "load", autospec=True,
                             side_effect=lambda obj, key: loaded.append(key) or load(obj, key)):
            self.assertEqual({"A"}, observe())
            self.assertEqual([commit["current"]], loaded)
            with directory_lock(folder), patch("time.sleep", side_effect=AssertionError("Stop waited for a writer")):
                self.assertEqual({"state_unavailable"}, observe())
            self.assertEqual({"A"}, observe())
        with self.assertRaises(TaskGraphError), session_storage.plan(
                data, self.project, pm, **options, write=True, observe=True):
            self.fail("a partial observation cannot acquire a writable plan")
        self.assertEqual(original, snapshot())
