"""AGY native reads stay available without managed write authorization."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from lib.hosts import antigravity_dispatch, antigravity_native_hook
from lib.hosts.dispatch_contract import AGY_NATIVE_HANDOFF_PROMPT
from tests.harness.hosts.test_antigravity_progress import reply, step


class AntigravityNativeHookTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = self.base / "project"
        (self.root / "src").mkdir(parents=True)
        self.parent = "10000000-0000-4000-8000-000000000001"
        self.child = "20000000-0000-4000-8000-000000000002"
        self.pm = "antigravity:" + self.parent
        self.brain = self.base / "app"
        for module in (antigravity_dispatch, antigravity_native_hook):
            self.enterContext(mock.patch.object(module, "_brain_roots", return_value=(self.brain, self.base / "cli")))
        self.transcript = str(self.brain / self.parent / antigravity_dispatch._LOG)

    def event(self, *, args=None, **fields):
        event = {"hookEventName": "PreToolUse", "conversationId": self.parent, "cwd": str(self.root),
                 "workspacePaths": [str(self.root)], "transcriptPath": self.transcript,
                 "toolCall": {"name": "invoke_subagent", "args": {
                     "Prompt": AGY_NATIVE_HANDOFF_PROMPT, "Role": "Writer", "TypeName": "xy-backend", **(args or {}),
                 }}}
        return {**event, **fields}

    def write_trace(self, conversation, *steps):
        path = self.brain / conversation / antigravity_dispatch._FULL_LOG
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in steps), encoding="utf-8")
        return path


    def test_managed_prompt_denied_and_ordinary_tools_available(self):
        handle = antigravity_native_hook.handle
        self.assertEqual("deny", handle(self.event())["decision"])
        self.assertEqual("deny", handle(self.event(args={"Prompt": "", "Subagents": [
            {"Prompt": AGY_NATIVE_HANDOFF_PROMPT}]}))["decision"])
        self.assertEqual("allow", handle(self.event(args={"Prompt": "Independent question"}))["decision"])
        previous = "XY-WORKFLOW-CLAIM abc\nXY-WORKFLOW-TASK-PACK-REF-V2\nPath: xyz"
        self.assertEqual("deny", handle(self.event(args={"Prompt": previous}))["decision"])
        self.assertEqual("deny", handle(self.event(lastUserInput=previous,
            toolCall={"name": "run_command", "args": {}}))["decision"])

    def test_proceed_blocks_direct_execution_and_preserves_read_only_tools(self):
        directory = self.brain / self.parent
        directory.mkdir(parents=True)
        path = directory / "implementation_plan.md"
        content = "# Current approved plan\n"
        path.write_text(content, encoding="utf-8")
        timestamp = "Created At: 2026-12-02T10:34:23+08:00\nCompleted At: 2026-12-02T10:34:24+08:00\n"
        write = reply(0, tool_calls=[{"name": "write_file", "args": {
            "Path": str(path), "Content": content, "ArtifactMetadata": {"RequestFeedback": True, "UserFacing": True},
        }}])
        approved = step(2, "USER_EXPLICIT", "USER_INPUT", f"Comments on artifact URI: {path.as_uri()}\n\n"
                        "The user has approved this document.\n\n\n<USER_REQUEST>\n\n</USER_REQUEST>\n"
                        "<ADDITIONAL_METADATA>\nThe current local time is 10:34:55.\n</ADDITIONAL_METADATA>")
        events = (write, step(1, "MODEL", "GENERIC", timestamp * 2 + "Created file."), approved)
        self.write_trace(self.parent, *events)
        read = self.event(toolCall={"name": "read_file", "args": {"Path": str(path)}})
        self.assertEqual({"decision": "allow"}, antigravity_native_hook.handle(read))
        edit = self.event(toolCall={"name": "edit_file", "args": {"Path": str(self.root / "src/api")}})
        shell = self.event(toolCall={"name": "run_command", "args": {"CommandLine": "python3 application.py"}})
        for tool in (edit, shell):
            self.assertIn("unsupported", antigravity_native_hook.handle(tool)["reason"])
        path.write_text("# Changed after approval\n", encoding="utf-8")
        self.assertIn("could not verify", antigravity_native_hook.handle(read)["reason"])
        self.write_trace(self.parent, *events, step(3, "USER_EXPLICIT", "USER_INPUT", "A later distinct request"))
        self.assertEqual({"decision": "allow"}, antigravity_native_hook.handle(edit))
