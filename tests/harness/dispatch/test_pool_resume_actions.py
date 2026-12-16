"""原 PM 的只读恢复建议及后续正式入口。所有原件、任务池和原生事件都在隔离夹具内。"""

import json
import unittest

from lib.harness.task_graph import records
from tests.harness.dispatch import test_execution_slots, test_task_pool


class PoolResumeActionsTest(unittest.TestCase):
    def execution(self):
        fixture = test_execution_slots.ExecutionSlotsTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        return fixture

    def test_five_occupied_two_waiting_recheck_before_release_and_keep_resource_locks(self):
        f = self.execution()
        cases = [f.case, *(f.bind_sibling("old-" + str(i)) for i in range(2, 6))]
        for case in cases:
            if case is not f.case:
                case.read()
        f.finish_together(cases[:4])
        # 旧实例 4 有结束消息但清单里没有它，实例 5 没有终态。两者均不得回收。
        inventory = f.case.parents[-1]["payload"]
        output = json.loads(inventory["output"])
        output["agents"].pop()
        inventory["output"] = json.dumps(output)
        f.case.write(f.case.parent, f.case.parents)
        waiting = [f.pending("queue-" + str(i)) for i in range(2)]
        capacity = test_execution_slots.capacity(5, 5, 5)

        def admission():
            return f.invoke(["view", *f.pool, *capacity])["admission"]

        self.assertEqual((5, []), (admission()["active_writers"], admission()["candidates"]))
        original = {case.f.original: case.f.original.read_bytes() for case in cases}
        private = {p: p.read_bytes() for p in f.index.parent.rglob("*") if p.is_file()}
        command = ["resume-view", *f.pool]
        view = f.invoke(command)
        self.assertFalse(view["blockers"])
        self.assertEqual(private, {p: p.read_bytes() for p in f.index.parent.rglob("*") if p.is_file()})
        self.assertEqual(5, admission()["active_writers"])
        rows = {r["request_id"]: r for r in view["in_flight"] if r["task_id"] == "api"}
        self.assertEqual(7, len(rows))
        for row in view["in_flight"]:
            if row["task_id"] == "qa":
                self.assertEqual(("writers_pending", "inspect_pending_writers"), (row["phase"], row["next_action"]))
        for case in cases[3:]:
            row = rows[case.f.request]
            self.assertTrue(row["execution_active"])
            self.assertNotIn("action_args", row)
            self.assertIn("list_agents", row["missing"])
            f.release(case, error=True)
        concise = f.invoke([*command, "--display", "concise", "--known-fingerprint", view["observation_sha256"]])
        self.assertLess(len(json.dumps(concise)), len(json.dumps(view)))
        self.assertEqual(view["in_flight"], concise["in_flight"])
        self.assertEqual("unchanged", f.invoke([*command, "--display", "concise", "--known-fingerprint",
                                              concise["observation_sha256"]])["status"])
        latest = view
        for case in cases[1:3]:
            self.assertEqual("refresh_resume_view", latest["after_each_action"])
            row = next(r for r in latest["in_flight"] if r["request_id"] == case.f.request and r["task_id"] == "api")
            self.assertEqual(("terminal_verified", "release_execution"), (row["phase"], row["next_action"]))
            self.assertNotIn(case.delivery, json.dumps(row))
            receipt = f.invoke(row["action_args"])
            self.assertTrue(receipt["active"])
            self.assertFalse(receipt["execution_active"])
            latest = f.invoke(latest["recheck_args"])
            released = next(r for r in latest["in_flight"] if r["request_id"] == case.f.request and r["task_id"] == "api")
            self.assertFalse(released["execution_active"])
            self.assertNotIn("action_args", released)
        self.assertEqual(original, {p: p.read_bytes() for p in original})
        self.assertEqual(3, admission()["active_writers"])
        self.assertEqual([item[5] for item in waiting], [item["record"] for item in admission()["candidates"]])
        f.pending("conflict-path", path="src/old-2")
        f.pending("conflict-lock", lock="old-3")
        blocked = {r["request_id"]: r["reasons"] for r in admission()["waiting"] if r["task_id"] == "api"}
        self.assertIn("path_conflict", blocked["conflict-path"])
        self.assertIn("semantic_lock_conflict", blocked["conflict-lock"])
        self.assertEqual("prepared", f.prepare(waiting[0], capacity)["status"])
        self.assertEqual("claimed", f.invoke(["claim", *waiting[1], *capacity])["status"])
        self.assertEqual(5, admission()["active_writers"])

        current = f.invoke(latest["recheck_args"])
        unread = next(r for r in current["in_flight"] if r["request_id"] == f.f.request and r["task_id"] == "api")
        self.assertEqual(("terminal_undelivered", "review_undelivered"), (unread["phase"], unread["next_action"]))
        self.assertEqual(records.digest(f.case.child.read_bytes()), unread["child_sha256"])
        f.release(f.case, error=True)
        review = [*unread["action_args"], *f.case.review()[-4:]]
        preview = f.invoke(review)
        self.assertEqual(("review_ready", True), (preview["status"], preview["active"]))
        self.assertEqual(5, admission()["active_writers"])
        settled = f.invoke([*review, "--confirm-sha256", preview["confirm_sha256"]])
        self.assertEqual(("withdrawn", "bound_undelivered"), (settled["status"], settled["outcome"]))
        self.assertEqual(4, admission()["active_writers"])
        after = f.invoke(current["recheck_args"])
        self.assertFalse(any(r.get("action_args") for r in after["in_flight"]))
        self.assertNotIn("recheck_args", after)

    def test_stale_release_cannot_consume_a_later_turn_under_the_same_graph_sha(self):
        f = self.execution()
        case = f.case
        case.read()
        case.followup()
        command = ["resume-view", *f.pool, "--request-id", f.f.request, "--display", "concise"]
        first = f.invoke(command)
        self.assertEqual(command, first["recheck_args"])
        old = next(row for row in first["in_flight"] if row["task_id"] == "api")
        receipt = f.invoke(old["action_args"])
        f.resume(case, receipt, *test_execution_slots.capacity())
        case.followup()
        self.assertEqual(old["sha256"], f.f.sha)
        denied = f.invoke(old["action_args"], error=True)
        self.assertIn("turn changed", denied["error"])
        self.assertEqual(1, f.view()["admission"]["active_writers"])
        latest = f.invoke(first["recheck_args"])
        new = next(row for row in latest["in_flight"] if row["task_id"] == "api")
        self.assertNotEqual(old["execution_turn_id"], new["execution_turn_id"])
        self.assertFalse(f.invoke(new["action_args"])["execution_active"])

    def test_normal_handoff_reclaims_execution_and_opens_review_without_manual_release(self):
        f = self.execution()
        self.assertEqual(1, f.view()["admission"]["active_writers"])
        f.verified_turn(release_first=False)
        self.assertEqual(0, f.view()["admission"]["active_writers"])
        checkpoint, = f.invoke(["resume-view", *f.pool])["qa_checkpoints"]
        self.assertEqual(("qa_dispatch_pending", "check_qa_admission"),
                         (checkpoint["phase"], checkpoint["next_action"]))

    def test_empty_pool_and_external_occupancy_are_distinct(self):
        f = test_task_pool.TaskPoolTest()
        self.addCleanup(f.doCleanups)
        f.setUp()
        empty = f.call(["resume-view"])
        self.assertFalse(empty["in_flight"] or empty["blockers"] or empty["pending_reporting"])
        path = f.record("external", level="Full")
        payload = json.loads(path.read_bytes())
        payload.update(active_paths=["src/external"], active_semantic_locks=["outside"])
        f.write(path, payload)
        f.reg(path)
        blocker, = f.call(["resume-view"])["blockers"]
        self.assertEqual(("record_occupancy_unresolved", ["src/external"], ["outside"]),
                         (blocker["reason"], blocker["external_paths"], blocker["external_locks"]))
