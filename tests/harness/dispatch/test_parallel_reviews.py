"""普通 Full 并行分组、批次异常与综合验收屏障。"""

import unittest
from uuid import uuid4

from lib.delivery.worktree_cli import head, scope
from lib.harness.dispatch.writer_to_qa import BUILD_PREFIX
from lib.harness.qa import batches
from lib.harness.task_graph import cli
from lib.harness.task_graph.model import Task, qa_ready
from tests.harness.dispatch import test_batch_review as batch


class ParallelReviewsTest(unittest.TestCase):
    def test_integration_failure_rechecks_stale_child_before_original_final_reviewer(self):
        self.check_failed_review(downgraded=False)

    def test_appended_request_failure_reuses_downgraded_reviewer_and_original_closure(self):
        self.check_failed_review(downgraded=True)

    def test_downgraded_integration_waits_for_stale_original_child_then_integrates_addition(self):
        self.check_failed_review(downgraded=False, append_third=True)

    def check_failed_review(self, *, downgraded, append_third=False):
        review = batch.BatchReviewTest()
        self.addCleanup(review.doCleanups)
        review.setUp()
        review.start(second=False, batch=not downgraded)
        f = review.f

        def reviewer():
            return review.qa, review.reviewer, review.thread, review.token, review.pack

        def restore(saved):
            review.qa, review.reviewer, review.thread, review.token, review.pack = saved
            f.agent, f.child = review.reviewer, review.thread

        first = reviewer()
        if not downgraded:
            first_pass = review.review("api-pass")
            self.assertEqual("settled", review.settle(first_pass)["status"])
        review.append("two")
        before_two = head(f.root)
        review.second_writer()
        second = f.write("two-scope.json", {"batch_writer_ids": ["two"],
                         "scope_ref": {"repositories": [scope(f.root, before_two, head(f.root))]}})
        ready = f.advance(scope=second, capacity=batch.fixture.CAPACITY)
        review.reviewer, review.thread = "/root/second", str(uuid4())
        review.bind_reviewer(ready)
        second_pass = review.settle(review.review("two-pass"))
        self.assertEqual("settled", second_pass["status"], second_pass)

        if downgraded:
            restore(first)
        else:
            review.reviewer, review.thread = "/root/integration", str(uuid4())
            review.bind_reviewer(f.advance(capacity=batch.fixture.CAPACITY))
        original = reviewer()
        self.assertEqual("request", review.pack["qa_checkpoint"]["kind"])
        if append_third:
            # 首次综合包已包含两个真正通过的子批。降级后仍在运行，不能动其范围。
            review.append("third")
            before = f.sha
            self.assertEqual("waiting", f.advance(scope=second)["qa"]["status"])
            self.assertEqual(before, f.sha)
        late = review.review("initial-fail", fail=True)
        failed = review.settle(late)
        self.assertEqual("batch" if downgraded or append_third else "request", failed.get("stage"), failed)
        before_fix = head(f.root)
        review.repair_api(failed)
        corrected = {"repositories": [scope(f.root, before_fix, head(f.root))]}
        corrected_batch = f.write("fix-api.json", {"batch_writer_ids": ["api"], "scope_ref": corrected})
        final = f.write("fix-full.json", {"repositories": [scope(f.root, review.base, head(f.root))]})

        # 新综合范围不能绕过过期子批，也不能把降级的原签收范围扩成所有 Writer。
        waiting = f.advance(scope=final, codex_rollout=f.rollout())
        self.assertTrue(waiting["writer"]["registered"], waiting)
        self.assertEqual("waiting", waiting["qa"]["status"], waiting)
        before = f.sha
        if append_third:
            parent = f.write("parent-fix.json", {"batch_writer_ids": ["api", "two"],
                             "scope_ref": {"repositories": [scope(f.root, review.base, head(f.root))]}})
            expected = [{"batch_writer_ids": ["api"], "writer_ids": ["api"]}]
            self.assertEqual(expected, waiting["qa"]["batch_candidates"])
            self.assertEqual(expected, review.checkpoint()["batch_candidates"])
            self.assertIn("requires current independent QA", f.advance(scope=parent)["qa"]["reason"])
            outdated = f.advance(scope=corrected_batch, expected="0" * 64)
            self.assertIn("record fingerprint", outdated["writer"]["reason"])
            self.assertNotIn("qa", outdated)
        overlap = f.write("fix-overlap.json", {"batch_writer_ids": ["api", "two"], "scope_ref": corrected})
        self.assertEqual("waiting", f.advance(scope=overlap)["qa"]["status"])
        self.assertEqual(before, f.sha)
        next_qa = f.advance(scope=corrected_batch)["qa"]
        self.assertEqual("continue_original_reviewer", next_qa["next_action"], next_qa)
        self.assertEqual(first[0], next_qa["target"])
        restore(first)
        review.resume()
        self.assertEqual({"kind": "batch", "writer_ids": ["api"]}, review.pack["qa_checkpoint"])
        self.assertEqual(corrected, review.pack["task"]["qa_scope_ref"])
        before = f.sha
        if append_third:
            self.assertEqual("blocked", review.settle(first_pass)["status"])
            self.assertEqual("waiting", f.advance(scope=parent)["qa"]["status"])
            self.assertNotIn("batch_candidates", review.checkpoint())
        self.assertEqual("blocked", review.settle(late)["status"])
        self.assertEqual("waiting", f.advance(scope=final)["qa"]["status"])
        self.assertEqual(before, f.sha)
        result = review.settle(review.review("api-rechecked"))
        self.assertEqual("batch", result.get("stage"), result)
        if not downgraded:
            restore(original)
        if append_third:
            # 子批已通过，原父批整体复审。独立第三组可并行；最终签回仍需要第三组。
            self.assertEqual([["api", "two"]], [row["writer_ids"] for row in review.checkpoint()["batch_candidates"]])
            ready = f.advance(scope=parent)["qa"]
            self.assertEqual(original[0], ready["target"])
            self.assertEqual("continue_original_reviewer", ready["next_action"])
            review.resume()
            self.assertEqual({"kind": "batch", "writer_ids": ["api", "two"]}, review.pack["qa_checkpoint"])
            parent_reviewer = reviewer()
            before_third = head(f.root)
            review.second_writer("third")
            final = f.scope
            third = f.write("third-alone.json", {"batch_writer_ids": ["third"],
                            "scope_ref": {"repositories": [scope(f.root, before_third, head(f.root))]}})
            larger = f.write("expanded.json", {"batch_writer_ids": ["api", "two", "third"],
                             "scope_ref": {"repositories": [scope(f.root, review.base, head(f.root))]}})
            before = f.sha
            self.assertIn("overlapping", f.advance(scope=larger)["qa"]["reason"])
            self.assertEqual(before, f.sha)
            ready = f.advance(scope=third, capacity=batch.fixture.CAPACITY)
            review.reviewer, review.thread = "/root/third-review", str(uuid4())
            review.bind_reviewer(ready)
            third_reviewer = reviewer()
            restore(parent_reviewer)
            self.assertEqual("blocked", review.settle(late)["status"])
            parent_result = review.settle(review.review("parent-accepted"))
            self.assertEqual("batch", parent_result.get("stage"), parent_result)
            self.assertEqual("waiting", f.advance(scope=final)["qa"]["status"])
            restore(third_reviewer)
            self.assertEqual("settled", review.settle(review.review("third-pass"))["status"])
            restore(parent_reviewer)
        next_qa = f.advance(scope=final)["qa"]
        self.assertEqual("continue_original_reviewer", next_qa["next_action"], next_qa)
        self.assertEqual(original[0], next_qa["target"])
        self.assertIn(second_pass["evidence"]["handoff"], [row["handoff"] for row in next_qa["batch_reviews"]])
        review.resume()
        expected_ids = ["api", "third", "two"] if append_third else ["api", "two"]
        self.assertEqual({"kind": "request", "writer_ids": expected_ids}, review.pack["qa_checkpoint"])
        self.assertEqual(original[1], review.pack["task"]["agent_ref"]["agent_id"])
        before = f.sha
        self.assertEqual("waiting", f.advance(scope=f.write("replace-active.json", corrected))["qa"]["status"])
        self.assertEqual("blocked", review.settle(late)["status"])
        self.assertEqual(before, f.sha)
        accepted = review.settle(review.review("integrated"))
        self.assertEqual("QA_PASSED", accepted.get("state"), accepted)

    def test_shared_dependencies_form_disjoint_groups_independent_of_order(self):
        def writer(key, *dependencies):
            return {"task_type": "writer", "id": key, "request_id": "req", "workflow_level": "Full",
                    "state": "BUILD_VERIFIED", "gates": [], "depends_on": list(dependencies),
                    "agent_ref": {"host": "codex", "agent_id": "/root/" + key},
                    "claim_basis_sha256": "a" * 64, "acceptance_evidence": [BUILD_PREFIX + "{}"]}

        qa = {"task_type": "qa", "id": "qa", "request_id": "req", "workflow_level": "Full", "gates": []}
        tasks = [qa, writer("a"), writer("b"), writer("c"), writer("d", "a"), writer("join", "d", "b")]
        graph = {"tasks": tasks}
        group = ["a", "b", "d", "join"]
        expected = [{"batch_writer_ids": keys, "writer_ids": keys} for keys in (group, ["c"])]
        self.assertEqual(expected, batches.candidates(graph, qa, [], root=None))
        tasks.reverse()
        self.assertEqual(expected, batches.candidates(graph, qa, [], root=None))
        self.assertEqual(expected[1:], batches.candidates(
            graph, qa, [{"status": "passed", "writer_ids": group}], root=None))
        # 过期批次按原闭包重验；共享依赖的下游等待，无关的 c 仍可并发。
        stale = [{"task_id": "prior", "writer_ids": ["a", "b", "d"], "status": "recheck_required"}]
        self.assertEqual([["a", "b", "d"], ["c"]], [
            row["writer_ids"] for row in batches.candidates(graph, qa, stale, root=None)])

    def test_withdrawal_blocks_own_closure_and_final_only(self):
        tasks = [Task("a", "req", state="BUILD_VERIFIED"), Task("b", "req", state="BUILD_VERIFIED"),
                 Task("final", "req", task_type="qa"),
                 Task("lost", "req", task_type="qa", qa_batch_parent="final", state="STOP_REQUESTED",
                      qa_batch_writers=("a",))]
        self.assertTrue(qa_ready(tasks, "req", writer_ids={"b"}))
        self.assertFalse(qa_ready(tasks, "req", writer_ids={"a"}))
        self.assertFalse(qa_ready(tasks, "req"))

    def test_failed_group_releases_slot_without_blocking_added_group_or_allowing_integration(self):
        review = batch.BatchReviewTest()
        self.addCleanup(review.doCleanups)
        review.setUp()
        review.start(second=False)
        f = review.f
        review.append("two")
        base = head(f.root)
        review.second_writer()
        second = f.write("two-only.json", {"batch_writer_ids": ["two"],
                         "scope_ref": {"repositories": [scope(f.root, base, head(f.root))]}})
        capacity = {"configured_subagents": 1, "host_available_subagents": 1}
        reserved = f.advance(scope=second, capacity=capacity)["qa"]
        self.assertIn("thread_capacity", reserved["claim_blockers"])
        f.agent, f.child = review.reviewer, review.thread
        failed = review.settle(review.review("first-fail", fail=True))
        self.assertEqual("FAILED", failed["state"], failed)
        self.assertFalse(failed["active"])
        ready = f.advance(scope=second, capacity=capacity)
        self.assertEqual("claim_reviewer", ready["qa"]["next_action"], ready)
        self.assertEqual(reserved["target"], ready["qa"]["target"])
        review.reviewer, review.thread = "/root/another", str(uuid4())
        review.bind_reviewer(ready)
        self.assertEqual("settled", review.settle(review.review("second-pass"))["status"])
        checkpoint = review.checkpoint()
        self.assertEqual(["failed", "passed"], [row["status"] for row in checkpoint["batch_reviews"]])
        self.assertNotIn("batch_candidates", checkpoint)
        self.assertFalse(cli._execute("qa-ready", f.load(), root=f.root)["qa_ready"])
        self.assertEqual("waiting", f.advance()["qa"]["status"])
