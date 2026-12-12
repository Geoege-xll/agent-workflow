"""Replay the observed Antigravity invocation shapes through the real task-pool reader."""

import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from lib.harness.dispatch import task_pool
from lib.hosts import antigravity_dispatch, antigravity_progress
from tests.harness.task_graph.test_task_graph_records import graph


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
        self.workspace, state = root / "workspace", root / "task-pools"
        self.workspace.mkdir()
        state.mkdir(mode=0o700)
        self.enterContext(mock.patch.dict(os.environ, {task_pool.STATE_HOME_ENV: str(state)}))
        self.app, cli = root / "app", root / "cli"
        self.enterContext(mock.patch.object(antigravity_dispatch, "_brain_roots", return_value=(self.app, cli)))
        self.parent = "10000000-0000-4000-8000-000000000001"
        self.child = "20000000-0000-4000-8000-000000000002"
        self.second = "30000000-0000-4000-8000-000000000003"
        self.pm = "antigravity:" + self.parent
        self.trace = self.app / self.parent / ".system_generated/logs/transcript_full.jsonl"
        self.trace.parent.mkdir(parents=True)
        self.original = graph()
        self.task = self.original["tasks"][0]
        self.task.update(state="RUNNING", antigravity_claim={"parent": self.parent, "nonce": "2" * 64,
                         "prompt_format": "task-pack-ref-v2", "pack_sha256": "4" * 64, "pack_workspace": str(self.workspace)},
                         claim_basis_sha256="1" * 64, claim_prior_state="READY",
                         agent_ref={"host": "antigravity", "agent_id": self.child})
        self.record = self.workspace / "graph.json"
        self.record.write_text(json.dumps(self.original), encoding="utf-8")
        task_pool.register(self.workspace, self.pm, str(self.record), hashlib.sha256(self.record.read_bytes()).hexdigest(), None)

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

    def save_tasks(self):
        self.record.write_text(json.dumps(self.original), encoding="utf-8")

    def retain_historical_writer(self):
        original = graph()
        task = original["tasks"][0]
        task.update(request_id="req-old", id="old", agent_alias="old", state="RUNNING", owned_paths=["src/old"],
                    semantic_locks=[])
        for document in task["controlled_document_access"]["documents"]:
            document["applies_to"] = task["owned_paths"]
        original.update(request_id="req-old", active_paths=[], active_semantic_locks=[])
        legacy = self.workspace / "old.json"
        body = json.dumps(original).encode()
        legacy.write_bytes(body)
        task_pool.register(self.workspace, self.pm, str(legacy), hashlib.sha256(body).hexdigest(), None)

    def add_sibling(self):
        task = graph()["tasks"][0]
        task.update(
            id="ui", agent_alias="root-backend-ui", owned_paths=["src/ui"], semantic_locks=["ui"],
            state="RUNNING", antigravity_claim={"parent": self.parent, "nonce": "3" * 64,
                         "prompt_format": "task-pack-ref-v2", "pack_sha256": "4" * 64, "pack_workspace": str(self.workspace)},
            claim_basis_sha256="3" * 64, claim_prior_state="READY",
            agent_ref={"host": "antigravity", "agent_id": self.second},
        )
        for document in task["controlled_document_access"]["documents"]:
            document["applies_to"] = ["src/ui"]
        self.original["tasks"].append(task)
        self.save_tasks()
        registered = task_pool.register(
            self.workspace, self.pm, str(self.record), hashlib.sha256(self.record.read_bytes()).hexdigest(), None
        )
        self.assertEqual(2, registered["task_count"])
        return task

    def notice(self, initial):
        response = self.call_hook("PreInvocation", initial)
        self.assertEqual({"injectSteps"}, set(response))
        return response["injectSteps"][0]["systemMessage"]["systemMessage"]

    def injected(self, index, notice):
        return system(index, "The following system message was injected by a PreInvocation hook:\n" + notice,
                      source="SYSTEM_SDK")

    def test_current_result_injects_only_internal_context_without_writes(self):
        self.retain_historical_writer()
        received = self.report(1)
        self.write_trace(self.user(0), received)
        record, transcript = self.record.read_bytes(), self.trace.read_bytes()
        notice = self.notice(2)
        self.assertIn('[[1, "request-1", "api"]]', notice)
        self.assertIn("native completion", notice)
        self.assertIn("Ordinary receipt needs no user-facing acknowledgment", notice)
        self.assertIn("pending approvals", notice)
        self.assertNotIn("secret test report", notice)
        self.assertEqual(record, self.record.read_bytes())
        self.assertEqual(transcript, self.trace.read_bytes())
        self.assertEqual({}, self.call_hook("PostInvocation", 2))
        self.assertEqual({}, self.call_hook("PreToolUse", toolCall={"name": "read_file"}, stepIdx=3))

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
        self.assertIn("claim, create and bind", notice)
        self.assertNotIn(revised, notice)
        self.write_trace(*events, accepted, self.injected(5, notice))
        self.assertEqual({}, self.call_hook("PreInvocation", 6))
        typed = step(4, "USER_EXPLICIT", "USER_INPUT", f"<USER_REQUEST>\n{proceed}\n</USER_REQUEST>")
        self.write_trace(*events, typed)
        self.assertEqual({}, self.call_hook("PreInvocation", 5))

    def test_native_kill_receipt_wakes_capacity_check_only_for_a_settled_child(self):
        self.retain_historical_writer()
        call = reply(1, tool_calls=[{"name": "manage_subagents", "args": {
            "Action": "kill", "ConversationIds": [self.child],
        }}])
        timestamp = "Created At: 2026-12-02T10:08:16+08:00\nCompleted At: 2026-12-02T10:08:17+08:00\n"
        close = step(2, "MODEL", "GENERIC", timestamp * 2
                     + "Successfully killed 1 subagent(s) and their descendants.\nKilled roles: Worker")
        self.write_trace(self.user(0), call, close)
        self.assertEqual({}, self.call_hook("PreInvocation", 3))
        self.task["state"] = "BUILD_VERIFIED"
        self.save_tasks()
        notice = self.notice(3)
        self.assertIn("for settled task", notice)
        self.assertIn("Observe fresh available native slots separately", notice)
        self.assertIn("next authorized ready task", notice)
        self.write_trace(self.user(0), call, close, self.injected(3, notice))
        self.assertEqual({}, self.call_hook("PreInvocation", 4))

    def test_mixed_or_no_text_reply_does_not_repeat_notice_and_new_receipts_stay_independent(self):
        self.add_sibling()
        received = self.report(1)
        self.write_trace(self.user(0), received)
        first = self.injected(2, self.notice(2))
        mixed = reply(3, "Task api returned PASS.", tool_calls=[{"name": "read_file"}])
        next_result = self.report(4, child=self.second, report="[Audit result] PASS\n[Scope] task_id: ui")
        self.write_trace(self.user(0), received, first, mixed)
        self.assertEqual({}, self.call_hook("PreInvocation", 4))
        self.write_trace(self.user(0), received, first, mixed, next_result)
        second = self.notice(4)
        self.assertIn('[[4, "request-1", "ui"]]', second)
        self.assertNotIn('"api"', second)

    def test_valid_notice_for_two_tasks_stays_valid_after_one_finishes(self):
        sibling = self.add_sibling()
        messages = (self.user(0), self.report(1),
                    self.report(2, child=self.second, report="[Audit result] PASS\n[Scope] task_id: ui"))
        self.write_trace(*messages)
        notice = self.notice(3)
        self.assertIn('[[1, "request-1", "api"], [2, "request-1", "ui"]]', notice)
        self.write_trace(*messages, self.injected(3, notice))
        sibling["state"] = "BUILD_VERIFIED"
        self.save_tasks()
        self.assertEqual({}, self.call_hook("PreInvocation", 4))

    def test_late_result_at_pre_invocation_is_allowed_but_stale_event_passes(self):
        received = self.report(1)
        self.write_trace(self.user(0), received)
        self.assertIn('[[1, "request-1", "api"]]', self.notice(1))
        for superseding in (reply(2), self.user(2)):
            self.write_trace(self.user(0), received, superseding)
            self.assertEqual({}, self.call_hook("PreInvocation", 1))

    def test_foreign_ordinary_mismatched_and_duplicate_results_are_ignored(self):
        valid = self.report(7)
        self.write_trace(
            self.user(0), self.report(1, child=self.second), self.report(2, report="正在核查文件"),
            self.report(3, report="[Audit result] FAIL\n[Scope] request_id: other"),
            self.report(4, report="[Audit result] FAIL\n[Scope] `task_id`: other"),
            self.report(5, report="[Audit result] FAIL\n[Scope] request_id:"),
            {**self.report(6), "source": "MODEL"}, valid, self.report(8),
        )
        self.assertIn('[[7, "request-1", "api"]]', self.notice(9))
        self.write_trace(self.user(0), self.report(1), self.user(2), self.report(3), reply(4))
        self.assertEqual({}, self.call_hook("PreInvocation", 5))
        self.assertEqual({"decision": "allow"}, self.call_stop())

    def test_revised_result_requires_same_worker_acknowledgment_and_current_version(self):
        self.task.update(task_revision=2, revision_source="native:rescope")
        self.save_tasks()
        old = self.report(1, report="[Audit result] FAIL\n[Task Pack] task_revision=1")
        current = self.report(2, report="[Audit result] PASS\n[Task Pack] task_revision=2")
        self.write_trace(self.user(0), old, current)
        self.assertEqual({}, self.call_hook("PreInvocation", 3))
        self.task.update(revision_ack={"revision": 2, "agent_ref": self.task["agent_ref"],
                                       "delivery_source": "native:dispatch", "ack_source": "native:ack"})
        self.save_tasks()
        self.assertIn('[[2, "request-1", "api"]]', self.notice(3))

    def test_same_task_needs_current_parent_workspace_and_complete_safe_log(self):
        self.write_trace(self.report(0), reply(1))
        self.assertEqual({}, self.call_hook("PreInvocation", 2, workspacePaths=[]))
        self.assertEqual({}, self.call_hook("PreInvocation", 2,
                                            transcriptPath=str(self.workspace / "transcript_full.jsonl")))
        with self.trace.open("ab") as output:
            output.write(b'{"step_index":')
        self.assertEqual({}, self.call_hook("PreInvocation", 2))
        self.assertEqual({"decision": "allow"}, self.call_stop())
        self.write_trace({**self.report(0), "truncated_fields": ["content"]}, reply(1))
        self.assertEqual({}, self.call_hook("PreInvocation", 2))

    def test_only_official_current_notice_for_exact_task_and_prior_step_suppresses_injection(self):
        user, received = self.user(0), self.report(1)
        self.write_trace(user, received)
        notice = self.notice(2)
        for unexpected in (
            {**self.injected(2, notice), "source": "SYSTEM"},
            {**self.injected(2, notice), "truncated_fields": ["content"]},
            self.injected(2, notice.replace('"request-1"', '"different"')),
            self.injected(2, notice.replace('"api"', '"different"')),
            self.injected(2, notice + " extra"),
        ):
            with self.subTest(unexpected=unexpected):
                self.write_trace(user, received, unexpected)
                self.assertEqual(notice, self.notice(3))
        self.write_trace(user, self.injected(1, notice.replace("[[1,", "[[2,")), self.report(2))
        self.assertIn('[[2, "request-1", "api"]]', self.notice(3))

    def test_idle_stop_resumes_once_without_requiring_user_visible_body(self):
        user, received = self.user(0), self.report(1)
        self.write_trace(user, received)
        prompted = self.injected(2, self.notice(2))
        # 原生 Stop 表示自然停轮，不根据文本、语种或模型自己声明的结论判定是否续接。
        finished = reply(3)
        self.write_trace(user, received, prompted, finished)
        record, transcript = self.record.read_bytes(), self.trace.read_bytes()
        recovered = self.call_stop()
        self.assertEqual("continue", recovered["decision"])
        self.assertIn('[[1, "request-1", "api"]]', recovered["reason"])
        self.assertEqual(record, self.record.read_bytes())
        self.assertEqual(transcript, self.trace.read_bytes())
        resumed = system(4, "Stop hook blocked termination: " + recovered["reason"])
        self.write_trace(user, received, prompted, finished, resumed)
        self.assertEqual({}, self.call_hook("PreInvocation", 5))
        self.write_trace(user, received, prompted, finished, resumed, reply(5))
        self.assertEqual({"decision": "allow"}, self.call_stop(executionNum=1))
        self.assertEqual({"decision": "allow"}, self.call_stop())

    def test_idle_stop_can_observe_receipt_between_last_model_step_and_hook(self):
        self.write_trace(self.user(0), reply(1, "已完成当前核对。"), self.report(2))
        self.assertIn('[[2, "request-1", "api"]]', self.call_stop()["reason"])

    def test_later_sibling_gets_internal_notice_without_a_second_stop_recovery(self):
        self.add_sibling()
        history = (self.user(0), self.report(1), reply(2))
        self.write_trace(*history)
        recovered = system(3, "Stop hook blocked termination: " + self.call_stop()["reason"])
        self.task["state"] = "BUILD_VERIFIED"
        self.save_tasks()
        next_result = self.report(4, child=self.second, report="[Audit result] PASS\n[Scope] task_id: ui")
        self.write_trace(*history, recovered, next_result)
        self.assertIn('[[4, "request-1", "ui"]]', self.notice(5))
        self.write_trace(*history, recovered, next_result, reply(5))
        self.assertEqual({"decision": "allow"}, self.call_stop())

    def test_idle_stop_passes_through_cancel_busy_old_turn_and_unverified_tails(self):
        user, received = self.user(0), self.report(1)
        self.write_trace(user, received, reply(2))
        for fields in (
            {"terminationReason": "USER_CANCELED"}, {"terminationReason": "TERMINAL_CUSTOM_HOOK"},
            {"fullyIdle": False}, {"fullyIdle": 1}, {"continuationActive": True}, {"continuationActive": None},
            {"executionNum": False}, {"executionNum": 1}, {"executionNum": "0"},
        ):
            with self.subTest(fields=fields):
                self.assertEqual({"decision": "allow"}, self.call_stop(**fields))
        for tail in (
            (self.user(2), reply(3)),
            (reply(2, tool_calls=[{"name": "read_file"}]),),
            (reply(2, truncated_fields=["tool_calls"]),),
            (reply(2), step(3, "MODEL", "GENERIC", "Tool result")),
            (reply(2), self.report(3, child=self.second)),
        ):
            with self.subTest(tail=tail):
                self.write_trace(user, received, *tail)
                self.assertEqual({"decision": "allow"}, self.call_stop())

    def test_finished_or_unbound_original_disables_both_hooks(self):
        self.write_trace(self.user(0), self.report(1), reply(2))
        self.assertEqual("continue", self.call_stop()["decision"])
        self.task["state"] = "BUILD_VERIFIED"
        self.save_tasks()
        self.assertEqual({}, self.call_hook("PreInvocation", 3))
        self.assertEqual({"decision": "allow"}, self.call_stop())
        self.task["state"] = "RUNNING"
        self.task.pop("agent_ref")
        self.save_tasks()
        self.assertEqual({}, self.call_hook("PreInvocation", 3))
        self.assertEqual({"decision": "allow"}, self.call_stop())

    def test_existing_build_verify_delivery_still_enters_quiet_intake(self):
        self.write_trace(self.user(0), self.report(1, report="## Build-verify\nVerified local evidence."))
        self.assertIn('[[1, "request-1", "api"]]', self.notice(2))


if __name__ == "__main__":
    unittest.main()
