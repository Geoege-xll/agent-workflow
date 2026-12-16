"""原生格式日志、私有签收及持久任务池的自动回收边界。仅使用隔离夹具。"""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.harness.dispatch import execution_slots, task_pool
from lib.harness.task_graph import records
from tests.harness.dispatch import test_execution_slots, test_task_pool


class AutoRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.pool = f = test_execution_slots.ExecutionSlotsTest()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.case = f.case
        self.recover = ["recover", *f.pool]

    def row(self):
        row, = self.pool.invoke(self.recover)["execution_recovery"]
        self.assertNotIn(self.case.delivery, json.dumps(row))
        return row

    def test_failed_tool_after_read_recovers_once_and_resumes_exact_instance(self):
        f, case = self.pool, self.case
        case.read()
        # 续派回合内工具退出 127，宿主已记录完成但没有 Writer 验证标记。
        case.followup(message=True)
        original = f.f.original.read_bytes()
        private = {p: p.read_bytes() for p in f.index.parent.rglob("*") if p.is_file()}
        self.assertEqual(1, f.view()["admission"]["active_writers"])
        self.assertEqual("terminal_verified", case.active_task()["phase"])
        self.assertEqual(private, {p: p.read_bytes() for p in f.index.parent.rglob("*") if p.is_file()})
        before = f.invoke(["inspect", *f.pool])
        row = self.row()
        self.assertEqual(("execution_released", "resume_execution", True, False, case.ref),
                         tuple(row[k] for k in ("phase", "next_action", "active", "execution_active", "agent_ref")))
        first = f.invoke(["inspect", *f.pool])
        self.assertEqual("released", first["executions"][0]["slot"])
        for key in ("paths", "locks"):
            self.assertEqual(before["leases"][0][key], first["leases"][0][key])
        self.assertEqual(row, self.row())
        self.assertEqual(first, f.invoke(["inspect", *f.pool]))
        f.invoke([*row["resume_args"], *test_execution_slots.capacity(available=0)], error=True)
        resumed = f.invoke([*row["resume_args"], *test_execution_slots.capacity()])
        self.assertEqual(("followup_task", case.ref), (resumed["next_action"], resumed["agent_ref"]))
        self.assertTrue(self.row()["execution_pending"])
        self.assertEqual("resumed", f.invoke(["inspect", *f.pool])["executions"][0]["slot"])
        case.followup()
        new = self.row()
        self.assertNotEqual(row["execution_turn_id"], new["execution_turn_id"])
        f.invoke([*row["resume_args"], *test_execution_slots.capacity()], error=True)
        self.assertEqual(original, f.f.original.read_bytes())

    def test_verified_marker_routes_to_review_without_accepting_it(self):
        f, case = self.pool, self.case
        case.read()
        case.followup()
        sha = records.digest(b"unverified fixture receipt")
        answer = "## Build-verify\nWriter verification SHA-256: " + sha
        case.children[-2]["payload"]["content"][0]["text"] = answer
        case.children[-1]["payload"]["last_agent_message"] = answer
        inventory = case.parents[-1]["payload"]
        payload = json.loads(inventory["output"])
        payload["agents"][-1]["agent_status"] = {"completed": answer}
        inventory["output"] = json.dumps(payload)
        case.write(case.child, case.children)
        case.write(case.parent, case.parents)
        row = self.row()
        self.assertEqual(("verify_original_writer_result", "writer-to-qa", sha),
                         (row["next_action"], row["result_entry"], row["writer_verification_sha256"]))
        self.assertEqual("RUNNING", f.f.writer()["state"])
        self.assertNotIn("resume_args", row)

    def test_admission_reclaims_only_verified_writer_and_keeps_resource_conflicts(self):
        f = self.pool
        unread, missing, finished = self.case, f.bind_sibling("unknown"), f.bind_sibling("done")
        missing.read()
        finished.read()
        f.finish_together([unread, finished, missing])
        inventory = unread.parents[-1]["payload"]
        payload = json.loads(inventory["output"])
        payload["agents"].pop()
        inventory["output"] = json.dumps(payload)
        unread.write(unread.parent, unread.parents)
        target = f.pending("waiting")
        f.pending("held-path", path="src/done")
        f.pending("held-lock", lock="done")
        slots = test_execution_slots.capacity(3, 3, 3)
        self.assertFalse(f.invoke(["view", *f.pool, *slots])["admission"]["candidates"])
        self.assertEqual("prepared", f.prepare(target, slots)["status"])
        rows = {row["request_id"]: row for row in f.invoke(self.recover)["execution_recovery"]}
        self.assertEqual("review_undelivered", rows[unread.f.request]["next_action"])
        self.assertEqual("settle-undelivered", rows[unread.f.request]["action_args"][0])
        self.assertTrue(rows[unread.f.request]["execution_active"])
        self.assertTrue(rows["unknown"]["execution_active"])
        self.assertIn("list_agents", rows["unknown"]["missing"])
        self.assertEqual(self.recover, rows["unknown"]["recheck_args"])
        self.assertFalse(rows["done"]["execution_active"])
        admission = f.view()["admission"]
        self.assertEqual(3, admission["active_writers"])
        denied = {row["request_id"]: row["reasons"] for row in admission["waiting"] if row["task_id"] == "api"}
        self.assertIn("path_conflict", denied["held-path"])
        self.assertIn("semantic_lock_conflict", denied["held-lock"])

    def test_foreign_host_unmatched_pm_and_interrupted_turn_cannot_release(self):
        f, case = self.pool, self.case
        case.read()
        case.followup()
        with patch.object(execution_slots, "os", SimpleNamespace(environ={})):
            self.assertNotIn("execution_recovery", f.invoke(self.recover))
        for host in ("claude", None):
            self.assertNotIn("execution_recovery", task_pool.recover(f.f.root, f.f.pm, installed=host))
        self.assertEqual(1, f.view()["admission"]["active_writers"])
        turn = str(uuid4())
        started = {"type": "event_msg", "payload": {"type": "task_started", "turn_id": turn}}
        aborted = {"type": "event_msg", "payload": {"type": "turn_aborted", "turn_id": turn}}
        stale = execution_slots.inspect_releases(f.f.root, f.f.pm, include_active=True)
        self.assertTrue(stale)
        case.write(case.child, [*case.children, started])
        with patch.object(execution_slots, "inspect_releases", return_value=stale):
            self.assertTrue(self.row()["execution_active"])
        case.write(case.child, [*case.children, started, aborted])
        self.assertIn("latest_completed_turn", self.row()["missing"])
        self.assertEqual("bound", f.invoke(["inspect", *f.pool])["executions"][0]["slot"])

    def test_direct_claim_reclaims_before_admission(self):
        f, case = self.pool, self.case
        case.read()
        case.followup()
        target = f.pending("queued")
        capacity = test_execution_slots.capacity(1, 1, 1)
        self.assertEqual("claimed", f.invoke(["claim", *target, *capacity])["status"])
        self.assertEqual("released", f.invoke(["inspect", *f.pool, "--request-id", f.f.request])["executions"][0]["slot"])

    def test_concurrent_recovery_cannot_double_release(self):
        f, case = self.pool, self.case
        case.read()
        case.followup()
        # 两个竞争恢复都已完成锁外观察。一个可遇到繁忙，最终只允许一次发布。
        before = f.invoke(["inspect", *f.pool])["executions"][0]
        self.assertEqual("bound", before["slot"])
        start = Barrier(2)
        inspect = execution_slots.inspect_releases

        def concurrent(*args, **kwargs):
            observations = inspect(*args, **kwargs)
            start.wait(timeout=10)
            return observations

        def attempt(_):
            try:
                return task_pool.recover(f.f.root, f.f.pm, installed="codex")["status"]
            except BlockingIOError:
                return "busy"

        with patch.object(execution_slots, "inspect_releases", side_effect=concurrent), ThreadPoolExecutor(2) as workers:
            self.assertIn("recovered", list(workers.map(attempt, range(2))))
        after = f.invoke(["inspect", *f.pool])["executions"][0]
        self.assertEqual(("released", before["generation"] + 1), (after["slot"], after["generation"]))


class BatchReceiptRecoveryTest(unittest.TestCase):
    def test_batch_pack_and_handoff_survive_scratch_removal(self):
        fixture = test_task_pool.TaskPoolTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        scratch = Path(fixture.graph_call("scratch", "--request-id", "batch")["scratch_dir"])
        original = fixture.record("batch", level="Full")
        refs = {}
        for label in ("task_pack", "handoff"):
            path = scratch / (label + ".json")
            path.write_text(json.dumps({"fixture": label}))
            refs[label] = {"path": str(path), "sha256": records.digest(path.read_bytes())}
        task_pool.preserve_receipts(fixture.root, original, {"tasks": [{"task_type": "qa", "qa_batch_receipts": [refs]}]})
        for ref in refs.values():
            Path(ref["path"]).unlink()
        scratch.rmdir()
        for ref in refs.values():
            self.assertEqual(ref["sha256"], records.digest(records.read_record(Path(ref["path"]), root=fixture.root)))
