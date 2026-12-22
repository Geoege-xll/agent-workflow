"""Verify current native plan notices and quiet completion."""

import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from lib.hosts import antigravity_dispatch, antigravity_progress


def step(index, source, kind, content, **fields):
    return {"step_index": index, "source": source, "type": kind, "status": "DONE", "content": content, **fields}


def system(index, body, *, source="SYSTEM"):
    return step(index, source, "SYSTEM_MESSAGE", (
        "The following is a <SYSTEM_MESSAGE> not actually sent by the user. "
        "It is provided by the system as important information to pay attention to.\n\n<SYSTEM_MESSAGE>\n"
        + body + "\n</SYSTEM_MESSAGE>"
    ))


def reply(index, body="", **fields):
    return step(index, "MODEL", "PLANNER_RESPONSE", body, **fields)


class AntigravityProgressTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.workspace = root / "workspace"
        self.workspace.mkdir()
        self.app, cli = root / "app", root / "cli"
        self.enterContext(mock.patch.object(antigravity_dispatch, "_brain_roots", return_value=(self.app, cli)))
        self.parent = "10000000-0000-4000-8000-000000000001"
        self.child = "20000000-0000-4000-8000-000000000002"
        self.second = "30000000-0000-4000-8000-000000000003"
        self.pm = "antigravity:" + self.parent
        self.trace = self.app / self.parent / ".system_generated/logs/transcript_full.jsonl"
        self.trace.parent.mkdir(parents=True)

    def call_hook(self, hook, initial=None, **fields):
        if initial is not None:
            fields["initialNumSteps"] = initial
        return antigravity_progress.handle({
            "hookEventName": hook, "conversationId": self.parent,
            "cwd": str(self.workspace), "workspacePaths": [str(self.workspace)],
            "transcriptPath": str(self.trace.with_name("transcript.jsonl")), **fields,
        })

    def call_stop(self, **fields):
        native_fields = {"executionNum": 0, "terminationReason": "NO_TOOL_CALL", "fullyIdle": True,
                         "continuationActive": False, "transcriptPath": str(self.trace)}
        return self.call_hook("Stop", **(native_fields | fields))

    def write_trace(self, *steps):
        self.trace.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in steps), encoding="utf-8")

    def report(self, index, *, child=None, report=None):
        return system(index, "[Message] timestamp=2026-12-01T13:28:51Z sender=" + (child or self.child)
                      + " priority=MESSAGE_PRIORITY_HIGH content=" + (report or
                          "[Audit result] FAIL\n[Scope] （`request_id: request-1` / `task_id: api`）\nsecret test report"))

    def user(self, index):
        return step(index, "USER_EXPLICIT", "USER_INPUT", "继续核查配置。")


    def notice(self, initial):
        response = self.call_hook("PreInvocation", initial)
        self.assertEqual({"injectSteps"}, set(response))
        return response["injectSteps"][0]["systemMessage"]["systemMessage"]

    def injected(self, index, notice):
        return system(index, "The following system message was injected by a PreInvocation hook:\n" + notice,
                      source="SYSTEM_SDK")

    def test_old_native_result_never_restarts_work(self):
        self.write_trace(self.user(0), self.report(1))
        self.assertEqual({}, self.call_hook("PreInvocation", 2))
        self.assertEqual({"decision": "allow"}, self.call_stop())

    def test_current_proceed_is_injected_once_with_the_exact_native_revision(self):
        path = self.trace.parents[2] / "implementation_plan.md"
        revised = "# Latest approved revision\n"
        path.write_text(revised, encoding="utf-8")
        initial = reply(0, tool_calls=[{"name": "write_file", "args": {
            "Path": str(path), "Content": "# Initial revision\n",
            "ArtifactMetadata": {"RequestFeedback": True, "UserFacing": True},
        }}])
        write = reply(2, tool_calls=[{"name": "write_file", "args": {
            "Path": str(path), "Content": revised, "ArtifactMetadata": {"RequestFeedback": True, "UserFacing": True},
        }}])
        timestamps = "Created At: 2026-12-02T10:34:23+08:00\nCompleted At: 2026-12-02T10:34:24+08:00\n"
        ack = timestamps * 2 + "Created file."
        proceed = (f"Comments on artifact URI: {path.as_uri()}\n\nThe user has approved this document.\n\n\n"
                   "<USER_REQUEST>\n\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\n"
                   "The current local time is 10:34:55.\n</ADDITIONAL_METADATA>")
        accepted = step(4, "USER_EXPLICIT", "USER_INPUT", proceed)
        events = (initial, step(1, "MODEL", "GENERIC", ack), write, step(3, "MODEL", "GENERIC", ack))
        self.write_trace(*events, accepted)
        notice = self.notice(5)
        self.assertIn(hashlib.sha256(revised.encode()).hexdigest(), notice)
        self.assertIn("managed writes are unsupported", notice)
        self.assertNotIn(revised, notice)
        self.write_trace(*events, accepted, self.injected(5, notice))
        self.assertEqual({}, self.call_hook("PreInvocation", 6))
        typed = step(4, "USER_EXPLICIT", "USER_INPUT", f"<USER_REQUEST>\n{proceed}\n</USER_REQUEST>")
        self.write_trace(*events, typed)
        self.assertEqual({}, self.call_hook("PreInvocation", 5))
