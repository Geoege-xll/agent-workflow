"""以真实双向管道复现 Claude 外层回复先于后台权限请求的时序。"""

import json
import subprocess
import sys
import unittest

from tests.harness.hosts.claude_stream import run_stream


USER = {"type": "user", "message": {"role": "user", "content": "检查"}}
RESULT = {"type": "result", "subtype": "success"}
TASK = {"task_id": "worker", "run_id": "second"}
START = {"type": "system", "subtype": "task_started", **TASK, "is_backgrounded": True}
NOTICE = {"type": "system", "subtype": "task_notification", **TASK, "status": "completed"}
SNAPSHOT = {"type": "system", "subtype": "background_tasks_changed", "tasks": [TASK]}
REQUEST = {"type": "control_request", "request_id": "request-1",
           "request": {"subtype": "can_use_tool", "tool_name": "Read", "input": {"file_path": "private"}}}

# 只在真实收到拒绝后再发下一条消息，最后从对端确认 EOF，任何多发或重试均使子进程失败。
PEER = """
import json, os, sys, time
user, events = json.loads(sys.argv[1])
assert json.loads(input()) == user
for event in events:
    print(json.dumps(event), flush=True)
    if event["type"] == "control_request" and event["request"]["subtype"] == "can_use_tool":
        answer = json.loads(input())
        assert answer["type"] == "control_response"
        response = answer["response"]
        assert response["subtype"] == "success" and response["request_id"] == event["request_id"]
        assert response["response"]["behavior"] == "deny" and response["response"]["message"]
        assert "private" not in str(answer)
"""


class ClaudeStreamTests(unittest.TestCase):
    def exchange(self, events, *, end="assert sys.stdin.read() == ''", timeout=5):
        proc = subprocess.Popen([sys.executable, "-I", "-c", PEER + end, json.dumps([USER, events])],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        received = []
        try:
            code = run_stream(proc, USER, received.append, timeout=timeout)
        finally:
            self.assertIsNotNone(proc.returncode)
            self.assertTrue(proc.stdin.closed and proc.stdout.closed)
        self.assertEqual(received, events)
        return code

    def test_outer_result_does_not_close_child_permissions(self):
        # task_updated 的完成时间先于通知，通知与最终结果之间仍可有权限请求。
        update = {"type": "system", "subtype": "task_updated", **TASK,
                  "patch": {"status": "completed", "end_time": 123}}
        events = [SNAPSHOT, START, RESULT, REQUEST, update, NOTICE, {**SNAPSHOT, "tasks": []},
                  {**REQUEST, "request_id": "request-2"}, RESULT]
        self.assertEqual(self.exchange(events), 0)

    def test_no_background_work_needs_no_second_result(self):
        for prefix in ([], [{**START, "is_backgrounded": False}], [{**START, "ambient": True}],
                       [START, NOTICE]):
            with self.subTest(prefix=prefix):
                self.assertEqual(self.exchange([*prefix, RESULT]), 0)

    def test_foreground_moves_to_background_and_old_run_cannot_finish_it(self):
        events = [{**START, "is_backgrounded": False},
                  {"type": "system", "subtype": "task_updated", **TASK, "patch": {"is_backgrounded": True}},
                  {**NOTICE, "run_id": "first"}, RESULT, REQUEST, {**NOTICE, "status": "stopped"}, RESULT]
        self.assertEqual(self.exchange(events), 0)

    def test_nested_worker_outlives_parent(self):
        child = {"task_id": "child", "run_id": "nested", "parent_task_id": TASK["task_id"]}
        events = [START, {**START, **child}, NOTICE, RESULT, REQUEST,
                  {**NOTICE, **child, "status": "failed"}, {**RESULT, "subtype": "error_during_execution"}]
        self.assertEqual(self.exchange(events, end="sys.exit(7)"), 7)

    def test_missing_notice_or_final_result_is_not_success(self):
        for events in ([], [START, RESULT], [START, RESULT, NOTICE]):
            with self.subTest(events=events), self.assertRaisesRegex(EOFError, "before final result"):
                self.exchange(events, end="")

    def test_unsupported_control_request_aborts_without_authorization(self):
        with self.assertRaisesRegex(ValueError, "unsupported"):
            self.exchange([{**REQUEST, "request": {"subtype": "unknown"}}])

    def test_lost_permission_channel_is_not_retried(self):
        # 先断开对端再发请求，确保写入失败不会被后续伪成功结果掩盖。
        end = f"os.close(0); print(json.dumps({REQUEST!r})); print(json.dumps({RESULT!r}), flush=True)"
        with self.assertRaises(BrokenPipeError):
            self.exchange([START, RESULT], end=end)

    def test_unterminated_frame_cannot_keep_process_alive(self):
        with self.assertRaises(TimeoutError):
            self.exchange([START, RESULT], end="print('{', end='', flush=True); time.sleep(30)", timeout=0.5)
