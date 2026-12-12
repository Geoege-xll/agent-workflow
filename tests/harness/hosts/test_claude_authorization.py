"""Exercise the packaged PreToolUse gate with overlapping readers and authoritative writes."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
from threading import Barrier
from unittest import mock

from lib.harness.dispatch import task_pool
from lib.harness.task_graph import records
from lib.runtime.platform_fs import directory_lock
from tests.harness.hosts.test_claude_progress import ClaudeHookFixture, GRAPH, SESSION


class ClaudeAuthorizationTest(ClaudeHookFixture):
    agent = "a4d2c8f1e0b3a297"
    event = {"hook_event_name": "PreToolUse", "tool_name": "Read", "agent_id": agent,
             "agent_type": "xy-workflow:xy-backend", "tool_input": {"file_path": "src/one"}}

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, self.env))
        request = "parallel-reader"
        scratch = self.helper(GRAPH, "scratch", "--root", self.project, "--request-id", request)
        self.original, self.task_id, claim, _ = self.claim_and_arm(request, folder=Path(scratch["scratch_dir"]))
        self.bind_worker(claim, self.agent)
        self.index, = Path(self.env["AWF_TASK_POOL_STATE_HOME"]).glob("projects/*/*/index.json")
        self.stored = records.record_path(self.original, root=self.project)
        self.assertNotEqual(self.original, self.stored)

    def deny(self, status, **changes):
        output = json.loads(self.native_hook({**self.event, **changes}))["hookSpecificOutput"]
        self.assertEqual("deny", output["permissionDecision"])
        self.assertTrue(output["permissionDecisionReason"].startswith(f"[{status}]"), output)
        self.assertNotIn(str(self.work), output["permissionDecisionReason"])

    def update(self, original, identifier, operation):
        patch = self.work / "update.json"
        patch.write_text(json.dumps({"tasks": {identifier: operation}}), encoding="utf-8")
        sha = records.digest(records.read_record(original, root=self.project))
        self.helper(GRAPH, "update", "--root", self.project, "--input", original,
                    "--patch", patch, "--expect-sha256", sha)

    def test_concurrent_native_reads_share_both_directory_locks_without_writes(self):
        before = self.index.read_bytes(), self.stored.read_bytes()
        # 先持有独立共享锁，哪怕子进程调度顺序变化，排他读实现也不能靠串行侥幸通过。
        with directory_lock(self.index.parent, shared=True), directory_lock(self.stored.parent, shared=True):
            for readers in (2, 4, 8):
                with self.subTest(readers=readers), ThreadPoolExecutor(max_workers=readers) as pool:
                    barrier = Barrier(readers, timeout=10)

                    def read(number):
                        barrier.wait()
                        return self.native_hook({**self.event, "tool_use_id": f"read_{number}"})

                    self.assertEqual([""] * readers, list(pool.map(read, range(readers))))
        self.assertEqual(before, (self.index.read_bytes(), self.stored.read_bytes()))

    def test_busy_writers_recovery_and_invalid_original_have_separate_outcomes(self):
        for lock in (directory_lock(self.index.parent), records._publication_lock(self.stored)):
            with lock:
                self.deny("busy")
            self.assertEqual("", self.native_hook(self.event))
        self.deny("no_match", agent_type="xy-workflow:unknown")
        before = self.stored.read_bytes()
        self.stored.write_bytes(b"broken")
        self.deny("invalid_record")
        self.stored.write_bytes(before)
        self.assertEqual("", self.native_hook(self.event))
        self.stored.unlink()
        self.deny("invalid_record")

    def test_only_occupying_records_are_validated_and_concurrent_stop_fences_authorization(self):
        past, past_id = self.register_worker("past")
        self.update(past, past_id, {"withdraw": {"reason": "withdrawn before claim"}})
        self.assertEqual("recovered", self.pool("recover")["status"])
        self.register_worker("waiting")
        self.assertEqual("", self.native_hook(self.event))
        before = self.index.read_bytes()
        read = task_pool._read_pool

        def stop_after_read(root, entries):
            # 原件查询结束到最终放行之间插入真实 CAS；写入没有触碰 PM 索引。
            self.assertEqual({str(self.original)}, set(entries))
            snapshots, errors = read(root, entries)
            self.assertEqual([], errors)
            self.assertEqual("RUNNING", snapshots[0].tasks[0]["state"])
            self.update(self.original, self.task_id, {"withdraw": {"reason": "user stopped the task"}})
            return snapshots, errors

        with mock.patch.object(task_pool, "_read_pool", side_effect=stop_after_read):
            status = task_pool.claude_tool_status(
                self.project, "claude:" + SESSION, {"host": "claude", "agent_id": self.agent},
                "xy-backend", self.project)
        self.assertEqual("busy", status)
        self.assertEqual(before, self.index.read_bytes())
        self.deny("inactive")
        self.update(self.original, self.task_id, {"confirm_stop": {
            "agent_ref": {"host": "claude", "agent_id": self.agent},
            "observed_state": "stopped", "source": "synthetic stop confirmation"}})
        self.deny("inactive")
