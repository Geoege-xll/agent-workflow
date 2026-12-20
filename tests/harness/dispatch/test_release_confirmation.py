"""隔离项目与真实池入口，宿主日志由夹具提供。"""

import json
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.harness.dispatch import host_events, project_recovery, resource_ledger
from lib.harness.task_graph.model import TaskGraphError
from tests.harness.dispatch import test_project_recovery


class ReleaseConfirmationTest(unittest.TestCase):
    def setUp(self):
        case = self.case = test_project_recovery.ProjectRecoveryTest()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.root = case.f.root
        self.flags = ("--mode", "release", "--request-id", case.f.request)

    def test_preview_conflict_reported_before_confirmation_and_recoverable(self):
        run = self.case.command
        before = resource_ledger.inspect(self.root)
        preview = run(*self.flags)
        self.assertEqual(preview, run(*self.flags))
        other = ("--mode", "release-continue", "--request-id", self.case.f.request)
        for scope in (other, self.flags):
            self.assertIn("conflicting previews", run(*scope, error=True)["error"])
        self.case.message(preview["user_message"])
        self.assertIn("conflicting previews", run(*self.flags, "--apply", error=True)["error"])
        self.assertEqual(before, resource_ledger.inspect(self.root))
        self.assertEqual(preview, run(*self.flags))
        self.case.message("  **确认释放**\r\n")
        self.assertIn("snapshot", run(*other, "--apply", error=True)["error"])
        self.assertEqual("released", run(*self.flags, "--apply")["status"])
        run(*self.flags, "--apply", error=True)

    def test_codex_dual_record_does_not_create_a_second_user_input(self):
        run = self.case.command
        text = run(*self.flags)["user_message"]
        turn = str(uuid4())
        item = dict(type="UserMessage", id=str(uuid4()), content=[dict(type="text", text=text)])
        with self.case.path.open("a") as stream:
            for payload in (dict(type="task_started", turn_id=turn),
                            dict(type="item_completed", thread_id=self.case.owner, turn_id=turn, item=item),
                            dict(type="user_message", message=text)):
                stream.write(json.dumps(dict(type="event_msg", payload=payload)) + "\n")
        self.assertEqual("released", run(*self.flags, "--apply")["status"])

    def test_reject_quoted_mixed_and_intervening_inputs(self):
        run = self.case.command
        text = run(*self.flags)["user_message"]
        for answer in ("> " + text, "“" + text + "”", "**" + text, "****" + text + "****",
                       text + "\n附文", "**确认\n释放**", "确认 释放", "确认释放并续办"):
            self.case.message(answer)
            self.assertIn("native user confirmation", run(*self.flags, "--apply", error=True)["error"])
        self.case.message(text)
        self.assertIn("fresh", run(*self.flags, "--apply", error=True)["error"])
        self.assertTrue(resource_ledger.inspect(self.root)["leases"])

    def test_claude_list_content_and_tool_result_preserve_original_event(self):
        owner = self.case.f.owner
        folder = self.case.f.native / "claude"
        folder.mkdir()
        path = folder / (owner + ".jsonl")
        text = "确认释放并续办"

        def append(content, **extra):
            with path.open("a") as stream:
                stream.write(json.dumps(dict(type="user", sessionId=owner, cwd=str(self.root),
                    isSidechain=False, uuid=str(uuid4()), message=dict(role="user", content=content), **extra)) + "\n")

        def actor(expected=None):
            return project_recovery._actor(self.root, "claude:" + owner, "claude", expected)

        with (patch.dict(os.environ, CLAUDE_CODE_SESSION_ID=owner),
              patch("lib.hosts.factory.packaged_host", return_value="claude"),
              patch.object(host_events, "_claude_projects", return_value=folder.parent),
              patch("plugins.source_pack.session_data", return_value=folder / "session.json")):
            append("预览")
            event = actor()
            append([dict(type="text", text="\t**" + text + "** ")])
            approval = actor(text)
            self.assertEqual(event["current"], approval["previous"])
            append([dict(type="tool_result", content="其他文本")])
            self.assertEqual(approval, actor(text))
            append(text, isMeta=True)
            with self.assertRaises(TaskGraphError):
                actor(text)
