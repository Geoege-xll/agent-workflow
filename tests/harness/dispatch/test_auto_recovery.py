"""原生格式日志、私有签收及持久任务池的自动回收边界。仅使用隔离夹具。"""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from threading import Barrier, Timer
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.harness.dispatch import execution_slots, host_events, task_pool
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

    def test_queued_messages_need_exact_parent_sequence_and_one_wakeup(self):
        case = self.case
        case.read()
        case.followup(message=True)
        # 空闲时的消息在同一子回合中先到，父调用、交互、结果都必须逐项对应。
        case.children[-7], case.children[-6] = case.children[-6], case.children[-7]
        case.write(case.child, case.children)
        self.assertTrue(self.row()["execution_active"])
        case.parents[5:13] = case.parents[9:13] + case.parents[5:9]
        case.write(case.parent, case.parents)
        case.write(case.child, case.children[:-6] + case.children[-5:])
        self.assertTrue(self.row()["execution_active"])
        case.write(case.child, case.children[:-6] + case.children[-6:-5] + case.children[-6:])
        self.assertTrue(self.row()["execution_active"])
        case.write(case.child, case.children[:-8] + [case.children[-7], case.children[-8]] + case.children[-6:])
        self.assertTrue(self.row()["execution_active"])
        case.write(case.child, case.children)
        self.assertFalse(self.row()["execution_active"])

    def test_only_adjacent_turn_can_receive_messages_before_parent_observes_completion(self):
        case = self.case
        case.read()
        case.followup(inventory=False)
        previous = case.parents.pop()
        for _ in range(2):
            case.contact("send_message")
        case.parents.append(previous)
        queued = case.children[-2:]
        del case.children[-2:]
        case.followup()
        turn = case.children[-7]["payload"]["turn_id"]
        for row in queued:
            row["payload"]["internal_chat_message_metadata_passthrough"] = {"turn_id": turn}
        case.children[-6:-6] = queued
        # 首次续派结束前已有两次互动，下一轮收到两条消息、唯一 NEW_TASK，再接收 19 条。
        tail = case.parents[-3:]
        del case.parents[-3:]
        ending = case.children[-5:]
        del case.children[-5:]
        for _ in range(19):
            case.contact("send_message")
        case.parents.extend(tail)
        case.children.extend(ending)
        case.write(case.parent, case.parents)
        new_task = len(case.children) - 25
        for delta, reason in ((-1, "missing_new_task"), (1, "duplicate_new_task")):
            case.write(case.child, case.children[:new_task] + case.children[new_task:new_task + 1] * (1 + delta)
                       + case.children[new_task + 1:])
            row = self.row()
            self.assertTrue(row["execution_active"])
            self.assertEqual(reason, row["terminal_blocker"])
            self.assertIn(reason, self.pool.release(case, error=True)["error"])
            self.assertNotIn("opaque-native-message", json.dumps(row))
        metadata = queued[0]["payload"]["internal_chat_message_metadata_passthrough"]
        metadata["turn_id"] = str(uuid4())
        case.write(case.child, case.children)
        self.assertEqual("message_turn_mismatch", self.row()["terminal_blocker"])
        metadata.clear()
        case.write(case.child, case.children)
        self.assertEqual("unmatched_queued_message", self.row()["terminal_blocker"])
        metadata["turn_id"] = turn
        case.write(case.child, case.children)
        case.write(case.parent, case.parents[:-2])
        self.assertEqual("incomplete_terminal_evidence", self.row()["terminal_blocker"])
        case.write(case.parent, case.parents)
        self.assertFalse(self.row()["execution_active"])

    def test_unbound_reservations_survive_busy_readback_and_do_not_double_claim(self):
        f = self.pool
        first, second, next_task = (f.pending(name) for name in ("reserve-a", "reserve-b", "three"))
        slots = ["--host-available-subagents", "2"]
        def args(target):
            return ["prepare-agent", *target, *slots, "--role", "xy-backend", "--selector", "xy-backend",
                    "--sources-sha256", f.launch["sources_sha256"], "--native-access", "available"]

        with patch.object(
                host_events, "_claim_state", side_effect=BlockingIOError("busy")):
            blocked = f.invoke(args(first), error=True)
        self.assertEqual("recover_original_claim", blocked["next_action"])
        # 此夹具不安装实体包，沿用该准备记录的来源；真实包的校验由 Agent 生命周期用例覆盖。
        with patch("lib.harness.dispatch.task_delivery.claim_source", return_value={"source_root": f.launch["package"]}):
            recovered = f.invoke([*args(first), "--recover"])
            retry = [*args(first), "--resume-unissued"]
            issued = f.invoke(retry)
            self.assertEqual("invoke_native_once", issued["next_action"])
            self.assertEqual(recovered["dispatch_marker"], issued["dispatch_marker"])
            self.assertIn("already issued", f.invoke(retry, error=True)["reason"])
            self.assertEqual(recovered, f.invoke([*args(first), "--recover"]))
        self.assertEqual("verify_original_native_call", recovered["next_action"])
        self.assertEqual(blocked["claim_sha256"], recovered["claim_sha256"])
        self.assertEqual("prepared", f.invoke(args(second))["status"])
        denied = f.invoke(args(next_task), error=True)
        self.assertEqual(["thread_capacity"], denied["admission_reasons"])
        snapshot = denied["capacity_snapshot"]
        self.assertEqual((2, 2, 0), tuple(snapshot[k] for k in (
            "host_available_subagents", "unbound_claims", "pending_resumes")))
        self.assertEqual({"reserve-a", "reserve-b"}, {r["request_id"] for r in snapshot["reservations"]})
        self.assertEqual(2, f.view()["admission"]["unbound_claims"])
        self.assertEqual("prepared", f.prepare(next_task, test_execution_slots.capacity(available=3))["status"])

    def test_unissued_launch_race_consumes_one_proof_even_if_response_lost(self):
        f = self.pool
        target = f.pending("interrupted")
        with patch.object(host_events, "_pack", side_effect=BlockingIOError("busy")):
            blocked = f.invoke(["prepare-agent", *target, *test_execution_slots.capacity(), "--role", "xy-backend",
                                "--selector", "xy-backend", "--sources-sha256", f.launch["sources_sha256"],
                                "--native-access", "available"], error=True)
        self.assertEqual("task_pack", blocked["phase"])
        def resume():
            return host_events.prepare_agent(
                f.f.root, f.f.pm, blocked["target"], blocked["claim_sha256"], {"host_available_subagents": 1},
                role="xy-backend", selector="xy-backend", definition=None, source_sha=f.launch["sources_sha256"],
                access="available", native_fields=[], claude_version=None, register=False, title=None,
                recover=False, resume_unissued=True)

        with patch("lib.harness.dispatch.task_delivery.claim_source", return_value={"source_root": f.launch["package"]}):
            with patch.object(task_pool, "current_native_pm", return_value=False):
                self.assertIn("original native PM", resume()["reason"])
            with ThreadPoolExecutor(max_workers=2) as jobs:
                attempts = [jobs.submit(resume) for _ in range(2)]
                results = [attempt.result(timeout=20) for attempt in attempts]
            self.assertEqual(1, sum(row["next_action"] == "invoke_native_once" for row in results), results)
            self.assertIn("already issued", resume()["reason"])
            self.assertEqual(1, f.view()["admission"]["unbound_claims"])

    def test_short_pool_lock_after_claim_waits_without_repeating_claim(self):
        import fcntl
        import os

        f = self.pool
        target = f.pending("brief")
        original = host_events._claim_state
        def competing_reader(*args, **kwargs):
            with patch.object(host_events, "_claim_state", original):
                fd = os.open(f.index.parent, os.O_RDONLY)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    timer = Timer(0.1, fcntl.flock, args=(fd, fcntl.LOCK_UN))
                    timer.start()
                    try:
                        return original(*args, **kwargs)
                    finally:
                        timer.join()
                finally:
                    os.close(fd)
        with patch.object(host_events, "_claim_state", competing_reader):
            self.assertEqual("invoke_native_once", f.prepare(target, test_execution_slots.capacity())["next_action"])
        self.assertEqual(1, f.view()["admission"]["unbound_claims"])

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
    def test_long_session_limits_private_locators_and_public_cli_only_reports_counts(self):
        from contextlib import redirect_stderr
        from io import StringIO
        from lib.harness.dispatch import admission, admission_cli
        from tests.harness.dispatch.test_dispatch_admission import AdmissionTest

        fixture = AdmissionTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        for number in range(11):
            key = "private-" + str(number)
            fixture.add_record(key, state="RUNNING", owned="src/" + key, lock=key)
        target = fixture.key(fixture.add_record("target"))
        _, views, _ = admission_cli._load(fixture.manifest)
        projection = admission.select_candidates(views, fixture.manifest["capacity"],
                                                 target=target, include_reservations=True)
        private = projection["capacity_snapshot"]
        self.assertEqual((8, 3, True, 11), (len(private["reservations"]), private["reservations_omitted"],
                                           private["reservations_truncated"], private["unbound_claims"]))
        manifest = fixture.workspace / "manifest.json"
        manifest.write_text(json.dumps(fixture.manifest))
        with redirect_stderr(StringIO()) as stream:
            status = admission_cli.main(["claim", "--input", str(manifest), "--record", target["record"],
                                         "--request-id", target["request_id"], "--task-id", target["task_id"]])
        self.assertEqual(2, status)
        self.assertNotIn("private-", stream.getvalue())
        rejection = json.loads(stream.getvalue())
        self.assertIn("thread_capacity", rejection["admission_reasons"])
        public = rejection["capacity_snapshot"]
        self.assertEqual(([], 11, 0), (public["reservations"], public["reservations_omitted"],
                                       public["remaining_subagent_slots"]))


    def test_batch_pack_and_handoff_survive_scratch_removal(self):
        fixture = test_task_pool.TaskPoolTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        scratch = Path(fixture.graph_call("scratch", "--request-id", "batch")["scratch_dir"])
        original = fixture.record("batch", level="Full")
        batches = []
        for batch in ("first", "second", "added"):
            refs = {}
            for label in ("task_pack", "handoff"):
                path = scratch / f"{batch}-{label}.json"
                path.write_text(json.dumps({"fixture": label, "batch": batch}))
                refs[label] = {"path": str(path), "sha256": records.digest(path.read_bytes())}
            batches.append(refs)
            current = {"tasks": [{"task_type": "qa", "qa_batch_receipts": list(batches)}]}
            task_pool.preserve_receipts(fixture.root, original, current)
            for ref in refs.values():
                Path(ref["path"]).unlink()
        scratch.rmdir()
        for refs in batches:
            for ref in refs.values():
                restored = records.read_record(Path(ref["path"]), root=fixture.root)
                self.assertEqual(ref["sha256"], records.digest(restored))
