"""Two simultaneous, separately claimed reviews on the same authoritative Full graph."""

import unittest
from uuid import uuid4

from lib.delivery.worktree_cli import head, scope
from lib.harness.dispatch import task_pool
from lib.harness.settlement import closeout
from lib.harness.task_graph import cli
from lib.harness.task_graph.model import TaskGraphError
from tests.harness.dispatch import test_batch_review as batch
from tests.harness.dispatch import test_dispatch_admission as admission


class IndependentReviewersTest(unittest.TestCase):
    def test_parallel_reviews_do_not_share_authority_and_final_review_is_distinct(self):
        review = batch.BatchReviewTest()
        self.addCleanup(review.doCleanups)
        review.setUp()
        review.start(second=False)
        f = review.f
        first = review.qa, review.reviewer, review.thread, review.token, review.pack
        self.assertNotEqual("qa", review.qa["task_id"])
        review.append("two")
        base = head(f.root)
        progress = review.second_writer()["qa"]
        self.assertEqual("waiting", progress["status"])
        checkpoint = review.checkpoint()
        self.assertEqual([], checkpoint["pending_writer_ids"])
        self.assertEqual("provide_exact_batch_scope", checkpoint["next_action"])
        self.assertEqual(progress["batch_candidates"], checkpoint["batch_candidates"])
        self.assertEqual([{"batch_writer_ids": ["two"], "writer_ids": ["two"]}], checkpoint["batch_candidates"])
        self.assertEqual("verify_original_qa_result", checkpoint["batch_reviews"][0]["next_action"])
        second = f.write("two-only.json", {"batch_writer_ids": ["two"],
                         "scope_ref": {"repositories": [scope(f.root, base, head(f.root))]}})
        before = f.sha
        overlap = f.write("both.json", {"batch_writer_ids": ["api", "two"],
                          "scope_ref": {"repositories": [scope(f.root, review.base, head(f.root))]}})
        self.assertIn("overlapping", f.advance(scope=overlap)["qa"]["reason"])
        self.assertEqual(before, f.sha)
        ready = f.advance(scope=second, capacity=batch.fixture.CAPACITY)
        self.assertEqual("claim_reviewer", ready["qa"]["next_action"], ready)
        review.reviewer, review.thread = "/root/another", str(uuid4())
        review.bind_reviewer(ready)
        self.assertEqual(["two"], review.pack["qa_checkpoint"]["writer_ids"])
        self.assertNotEqual(first[0], review.qa)
        state = f.load()
        self.assertEqual(2, len([t for t in state["tasks"] if t.get("qa_batch_parent") and t["state"] == "RUNNING"]))
        self.assertNotIn("batch_candidates", review.checkpoint())
        self.assertFalse(cli._execute("qa-ready", state, root=f.root)["qa_ready"])
        forged = next(task for task in state["tasks"] if task["id"] == review.qa["task_id"])
        forged["qa_batch"]["writer_ids"] = ["api"]
        with self.assertRaisesRegex(TaskGraphError, "exact frozen checkpoint"):
            cli._execute("validate", state, root=f.root)
        second_proof = review.review("second-report")
        settled = review.settle(second_proof)
        self.assertEqual("settled", settled["status"])
        self.assertFalse(settled["active"])
        self.assertEqual("batch_already_reviewed", f.advance(scope=second)["qa"]["reason"])
        review.qa, review.reviewer, review.thread, review.token, review.pack = first
        f.agent, f.child = review.reviewer, review.thread
        before = f.sha
        self.assertEqual("blocked", review.settle(second_proof)["status"])
        self.assertEqual(before, f.sha)
        self.assertEqual("settled", review.settle(review.review("first-report"))["status"])
        reviews = review.checkpoint()["batch_reviews"]
        self.assertEqual(["passed", "passed"], [item["status"] for item in reviews])
        final = f.advance(capacity=batch.fixture.CAPACITY)
        self.assertEqual("qa", final["qa"]["target"]["task_id"], final)
        self.assertEqual(reviews, final["qa"]["batch_reviews"])
        review.reviewer, review.thread = "/root/final", str(uuid4())
        review.bind_reviewer(final)
        self.assertEqual({"kind": "request", "writer_ids": ["api", "two"]}, review.pack["qa_checkpoint"])
        proof = review.review("combined")
        self.assertEqual("QA_PASSED", review.settle(proof)["state"])
        snap = task_pool._snapshot(f.root, str(f.original))
        self.assertIsNone(closeout.accepted(f.root, closeout.request_tasks([snap], f.request)))


def load_tests(loader, tests, pattern):
    # 同一入口也验证跨批返工隔离、追加、变更失效、容量和 Claude 完成证据。
    tests.addTests(loader.loadTestsFromTestCase(batch.BatchReviewTest))
    for case in ("test_explicit_claim_uses_real_occupancy_instead_of_neighbor_suggestions",
                 "test_optional_limits_retain_real_host_and_configured_constraints",
                 "test_missing_neighbor_baseline_cannot_reserve_an_unissued_claim"):
        tests.addTest(admission.AdmissionTest(case))
    return tests
