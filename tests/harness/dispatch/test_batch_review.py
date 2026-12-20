"""Exercise ordinary Full batch and final review against real Git, pool, delivery and QA records."""

import unittest
from uuid import uuid4

from lib.delivery.worktree_cli import git, head, scope
from lib.harness.dispatch import host_events, qa_settlement, task_delivery, task_pool
from lib.harness.qa import batches, foundation
from lib.harness.task_graph import cli
from lib.harness.task_graph.model import TaskGraphError
from tests.harness.dispatch import test_writer_qa_handoff as fixture
from tests.harness.qa.acceptance_fixtures import rows, self_check


class BatchReviewTest(unittest.TestCase):
    def setUp(self):
        self.f = fixture.WriterQAHandoffTest()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.qa = {**self.f.target, "task_id": "qa"}
        self.runs = {}
        self.reviewer = "/root/qa"
        self.thread = str(uuid4())

    def start(self, *, second=True, batch=True, claude=False, defer_review=False):
        f = self.f
        if claude:
            f.host, f.agent, f.pm = "claude", "fixture-writer", "claude:" + f.owner
            self.reviewer = "fixture-reviewer"
        command = "test -s src/one"
        f.start(second=second, checks=[{"run": command, "inputs": ["src/one"], "expected": "exit 0"}])
        self.writer = f.agent, f.child
        delivery = f.read_delivery(f.target, f.agent)
        self.writer_token = delivery[0]
        self.base = head(f.root)
        (f.root / "src/one").write_text("verified API")
        git(f.root, "add", "src/one")
        git(f.root, "commit", "-m", "first Writer")
        self.runs["api"] = f.run_delivery(command, "src/one", delivery=delivery)["checks"][0]["run_evidence"]
        self.first = {"repositories": [scope(f.root, self.base, head(f.root))]}
        f.scope = f.write("first-scope.json", self.first)
        if claude:
            self.claude_completed("## Build-verify\nWriter verification SHA-256: " + f.verification["sha256"])
        if defer_review:
            self.assertTrue(f.advance(codex_rollout=None if claude else f.rollout(), scope=None)["writer"]["registered"])
            return
        if batch and second:
            result = host_events.observe(f.root, f.pm, f.target, "writer", expected=f.sha, verification=f.verification,
                                         codex_rollout=None if claude else f.rollout())
            self.assertEqual("writer_or_integration_barrier", result["qa"]["reason"], result)
            checkpoint = self.checkpoint()
            self.assertEqual(checkpoint["next_action"], result["next_action"])
            self.assertEqual(checkpoint["batch_candidates"], result["qa"]["batch_candidates"])
            self.assertEqual("provide_exact_batch_scope", checkpoint["next_action"], checkpoint)
            self.assertEqual(["api"], checkpoint["batch_candidates"][0]["batch_writer_ids"])
            self.assertIn("batch_candidates", task_pool.qa_reminder(f.root, f.pm))
            before = f.sha
            for ids in ([], ["api", "second"], ["foreign"], ["api", "api"]):
                bad = f.write("bad.json", {"batch_writer_ids": ids, "scope_ref": self.first})
                self.assertEqual("waiting", f.advance(scope=bad)["qa"]["status"])
                self.assertEqual(before, f.sha)
        if batch:
            f.scope = f.write("batch.json", {"batch_writer_ids": ["api"], "scope_ref": self.first})
        result = f.advance(codex_rollout=None if claude else f.rollout(), capacity=fixture.CAPACITY)
        self.assertEqual("ready", result.get("qa", {}).get("status"), result)
        self.assertEqual("claim_reviewer", result["qa"]["next_action"], result)
        self.assertEqual(["api"], result["qa"]["checkpoint"]["writer_ids"])
        self.bind_reviewer(result)

    def bind_reviewer(self, result):
        f = self.f
        self.qa = result["qa"]["target"]
        claim = task_pool.operate(f.root, f.pm, "claim", fixture.CAPACITY, target=self.qa, expected=f.sha)
        if f.host == "claude":
            task_pool.arm_claude_observation(f.root, f.pm, self.qa, f.sha)
        f.agent, f.child = self.reviewer, self.thread
        task_pool.bind(f.root, f.pm, claim, {"host": f.host, "agent_id": f.agent})
        self.token, delivery = f.read_delivery(self.qa, f.agent)
        self.pack = delivery["task_pack"]

    def checkpoint(self):
        f = self.f
        return task_pool.resume_view(f.root, f.pm, request_id=f.request)["qa_checkpoints"][0]

    def claude_completed(self, text):
        f = self.f
        event = {"cwd": str(f.root), "session_id": f.owner, "hook_event_name": "PostToolUse",
                 "tool_name": "Agent", "tool_use_id": str(uuid4()), "tool_response": {"agentId": f.agent,
                 "status": "completed", "content": [{"type": "text", "text": text}]}}
        task_pool.observe_claude(event, project_dir=str(f.root))

    def review(self, name, *, fail=False):
        f = self.f
        rules = [rule for leaf in self.pack["standards_contract"]["leaves"] for rule in leaf["rule_ids"]]
        paths = self.pack["task"]["qa_scope_ref"]["repositories"][0]["changed_paths"]
        reading = f.delivery_cli(self.qa["task_id"], self.token, "read-standards")
        decisions = {
            "audit_result": "FAIL" if fail else "PASS",
            "verification_runs": [self.runs[key] for key in self.pack["qa_checkpoint"]["writer_ids"]],
            "review_method": {"selected": "host-native-review", "capability_evidence": ["fixture:review"]},
            "skill_evidence": {"skills_used": ["xy-qa-review"], "unavailable_required_skills": [],
                               "uncovered_audit_surfaces": []},
            "review_details": {"project_read": {"sha256": reading["sha256"], "excluded": []},
                               "findings": [], "verification": [],
                               "acceptance": [row for item in self.pack["acceptance_targets"]
                                              for row in rows(item, self.runs[item["writer_id"]])]},
            "path_groups": [{"paths": paths, "rule_ids": rules, "reason": "current batch changes"}],
            "rule_groups": [{"rule_ids": rules, "severity": "hard", "disposition": "pass",
                             "evidence_refs": ["diff:src/one"]}]}
        if fail:
            decisions["review_details"]["findings"] = [{"severity": "P1", "blocking": True,
                "owner_role": "xy-backend", "detail": "returns a stale result",
                "evidence_refs": ["file:src/one:1"], "next_step": "refresh this Writer output"}]
        formal = f.delivery_cli(self.qa["task_id"], self.token, "compose", "--input", f.write("decisions.json", decisions)["path"])
        handoff = f.write(name + ".json", formal)
        if f.host == "claude":
            return {"handoff": handoff}
        path = f.rollout(verification=handoff)
        path.write_text(path.read_text().replace("## Build-verify\\nWriter verification SHA-256: ",
                                                f"[Audit result] {formal['audit_result']}\\nQA handoff SHA-256: "))
        return {"handoff": handoff, "codex_rollout": path}

    def settle(self, proof, expected=None):
        return qa_settlement.settle(self.f.root, self.f.pm, self.qa, expected or self.f.sha, **proof)

    def append(self, key):
        f = self.f
        added = fixture.writer_graph(f.root)[0]["tasks"][0]
        added.update(id=key, agent_alias="root-backend-" + key, owned_paths=["src/" + key],
                     semantic_locks=[], verification_commands=["test -s src/" + key])
        for doc in added["controlled_document_access"]["documents"]:
            doc["applies_to"] = added["owned_paths"]
        f.update({"replan": {"request_id": f.request, "source": "approved independent addition", "add_writers": [added]}})
        task_pool.register(f.root, f.pm, str(f.original), f.sha, None)

    def second_writer(self, key="two", *, defer_scope=False):
        f = self.f
        f.target = {**f.target, "task_id": key}
        claim = task_pool.operate(f.root, f.pm, "claim", fixture.CAPACITY, target=f.target, expected=f.sha)
        f.agent, f.child = "/root/" + key, str(uuid4())
        task_pool.bind(f.root, f.pm, claim, {"host": f.host, "agent_id": f.agent})
        token, delivery = f.read_delivery(f.target, f.agent)
        path = "src/" + key
        (f.root / path).write_text(key + " result")
        git(f.root, "add", path)
        git(f.root, "commit", "-m", key + " Writer")
        receipt = f.delivery_cli(key, token, "run-verification", "--check-command", "test -s " + path,
                                 "--changed-path", path)["writer_verification"]
        receipt["self_review"] = self_check(delivery["task_pack"], receipt)
        self.runs[key] = receipt["checks"][0]["run_evidence"]
        f.verification = f.write(key + "-verification.json", receipt)
        f.scope = f.write(key + "-full-scope.json", {"repositories": [scope(f.root, self.base, head(f.root))]})
        return f.advance(codex_rollout=f.rollout(), scope=None if defer_scope else f.scope)

    def test_ready_handoff_preserves_other_parallel_choices(self):
        self.start(second=False, defer_review=True)
        self.append("two")
        f = self.f
        before = head(f.root)
        choices = self.second_writer(defer_scope=True)["qa"]["batch_candidates"]
        self.assertEqual([["api"], ["two"]], [item["batch_writer_ids"] for item in choices])
        second = f.write("two-only.json", {"batch_writer_ids": ["two"],
                         "scope_ref": {"repositories": [scope(f.root, before, head(f.root))]}})
        ready = f.advance(scope=second, capacity=fixture.CAPACITY)["qa"]
        self.assertEqual("claim_reviewer", ready["next_action"])
        self.assertEqual("provide_exact_batch_scope", ready["parallel_next_action"])
        self.assertEqual(choices[:1], ready.get("batch_candidates"))
        checkpoint = self.checkpoint()
        self.assertEqual(ready["batch_candidates"], checkpoint["batch_candidates"])
        self.assertEqual("check_qa_admission", checkpoint["batch_reviews"][0]["next_action"])
        self.assertIn("batch_candidates", task_pool.qa_reminder(f.root, f.pm))

    def resume(self):
        f = self.f
        key = self.qa["task_id"]
        f.agent, f.child = self.reviewer, self.thread
        f.update({"tasks": {key: {"set": {"state": "RUNNING"}}}})
        refreshed = task_delivery.refresh(f.root, f.pm, f.agent, f.request, key, self.token, installed=None)
        self.token = refreshed["delivery_credential"]
        self.pack = task_delivery.read_task(f.root, f.pm, f.agent, f.request, key, self.token,
                                            installed=None)["task_pack"]

    def test_pending_neighbor_and_independent_append_preserve_the_frozen_batch(self):
        self.start()
        f = self.f
        self.assertEqual("batch", self.pack["qa_checkpoint"]["kind"])
        before = f.sha
        self.append("added")
        self.assertEqual(self.pack, cli.export_current_task_pack(f.load(), self.qa["task_id"], root=f.root, record_path=f.original))
        proof = self.review("first")
        self.assertEqual("blocked", self.settle(proof, before)["status"])
        with self.assertRaisesRegex(TaskGraphError, "native QA settlement"):
            f.update({"tasks": {self.qa["task_id"]: {"accept_batch": proof}}})
        result = self.settle(proof)
        self.assertEqual(("settled", "batch", "DECLARED"), (result["status"], result.get("stage"), result["state"]), result)
        self.assertEqual("replayed", self.settle(proof)["status"])
        self.append("later")
        qa = next(item for item in f.load()["tasks"] if item["id"] == "qa")
        self.assertNotIn("request_receipt", qa)
        self.assertFalse(cli._execute("qa-ready", f.load(), root=f.root)["qa_ready"])
        checkpoint = self.checkpoint()
        self.assertNotIn("batch_candidates", checkpoint)
        self.assertEqual("passed", checkpoint["batch_reviews"][0]["status"])
        (f.root / "src/one").write_text("changed since acceptance")
        self.assertEqual("recheck_required", self.checkpoint()["batch_reviews"][0]["status"])

    def test_append_during_request_review_requires_a_distinct_full_integration_pass(self):
        self.start(second=False, batch=False)
        f = self.f
        proof = self.review("earlier")
        self.append("two")
        self.assertEqual(self.pack, cli.export_current_task_pack(f.load(), "qa", root=f.root, record_path=f.original))
        earlier = head(f.root)
        pending = self.second_writer()
        self.assertEqual("qa_batch_in_review", pending["qa"]["reason"], pending)
        self.assertEqual("provide_exact_batch_scope", pending["qa"]["next_action"])
        self.assertEqual(["two"], self.checkpoint()["batch_candidates"][0]["writer_ids"])
        self.assertEqual(self.pack, cli.export_current_task_pack(f.load(), "qa", root=f.root, record_path=f.original))
        second = f.write("two-scope.json", {"batch_writer_ids": ["two"],
                         "scope_ref": {"repositories": [scope(f.root, earlier, head(f.root))]}})
        ready = f.advance(scope=second, capacity=fixture.CAPACITY)
        self.assertEqual("claim_reviewer", ready["qa"]["next_action"], ready)
        parent = self.qa, self.reviewer, self.thread, self.token
        self.reviewer, self.thread = "/root/second-review", str(uuid4())
        self.bind_reviewer(ready)
        self.assertEqual({"kind": "batch", "writer_ids": ["two"]}, self.pack["qa_checkpoint"])
        self.assertEqual("blocked", self.settle(proof)["status"])
        # 旧综合包已转为首批。后加入的第二组仍在运行，不能阻止首批原件结算。
        current = self.qa, self.reviewer, self.thread, self.token
        self.qa, self.reviewer, self.thread, self.token = parent
        result = self.settle(proof)
        self.assertEqual("batch", result.get("stage"), result)
        self.assertFalse(result["active"])
        self.qa, self.reviewer, self.thread, self.token = current
        proof = self.review("two")
        result = self.settle(proof)
        self.assertEqual("batch", result.get("stage"), result)
        self.assertEqual("batch_already_reviewed", f.advance(scope=second)["qa"]["reason"])
        self.assertEqual(["passed", "passed"], [row["status"] for row in self.checkpoint()["batch_reviews"]])
        (f.root / "src/one").write_text("unexpected change")
        self.assertEqual(["recheck_required", "passed"], [row["status"] for row in self.checkpoint()["batch_reviews"]])
        self.assertEqual("waiting", f.advance()["qa"]["status"])
        (f.root / "src/one").write_text("verified API")
        self.assertEqual("continue_original_reviewer", f.advance()["qa"]["next_action"])
        self.qa, self.reviewer, self.thread, self.token = parent
        self.resume()
        self.assertEqual({"kind": "request", "writer_ids": ["api", "two"]}, self.pack["qa_checkpoint"])
        self.assertEqual("blocked", self.settle(proof)["status"])
        final = self.review("integration")
        (f.root / "src/one").write_text("unexpected change")
        self.assertEqual("blocked", self.settle(final)["status"])
        (f.root / "src/one").write_text("verified API")
        result = self.settle(final)
        self.assertEqual("QA_PASSED", result["state"], result)
        qa = next(item for item in f.load()["tasks"] if item["id"] == "qa")
        self.assertTrue(foundation.current_request_receipt(f.load(), qa, root=f.root, record_path=f.original))

    def test_only_reviewed_writer_can_be_returned_for_rework(self):
        self.start()
        result = self.settle(self.review("failed", fail=True))
        self.assertNotIn("batch_candidates", self.checkpoint())
        self.repair_api(result)
        f = self.f
        pending = f.advance(codex_rollout=f.rollout(), scope=None)["qa"]
        self.assertEqual("provide_exact_batch_scope", pending["next_action"])
        self.assertEqual([["api"]], [item["batch_writer_ids"] for item in pending["batch_candidates"]])
        self.assertEqual(pending["batch_candidates"], self.checkpoint()["batch_candidates"])
        f.scope = f.write("revised-scope.json", {"batch_writer_ids": ["api"],
                          "scope_ref": {"repositories": [scope(f.root, self.base, head(f.root))]}})
        ready = f.advance(codex_rollout=f.rollout())
        self.assertEqual("continue_original_reviewer", ready["qa"]["next_action"], ready)
        self.assertNotIn("batch_candidates", ready["qa"])
        checkpoint = self.checkpoint()
        self.assertNotIn("batch_candidates", checkpoint)
        self.assertEqual("inspect_original_reviewer", checkpoint["batch_reviews"][0]["next_action"])
        self.resume()
        rereview = self.settle(self.review("corrected"))
        self.assertEqual(("batch", "DECLARED"), (rereview.get("stage"), rereview["state"]), rereview)

    def repair_api(self, result):
        self.assertEqual("FAILED", result["state"], result)
        patch = result["rework"][0]
        self.assertEqual("api", patch["task_id"])
        self.f.update({"tasks": {"api": {"rework_from_qa": patch["rework_from_qa"]}}})
        tasks = self.f.load()["tasks"]
        self.assertEqual(1, tasks[0]["task_revision"])
        self.assertNotIn("task_revision", tasks[1])
        f = self.f
        f.target = {**f.target, "task_id": "api"}
        f.agent, f.child = self.writer
        f.update({"tasks": {"api": {"set": {"state": "RUNNING"}}}})
        token = task_delivery.refresh(f.root, f.pm, f.agent, f.request, "api", self.writer_token,
                                      installed=None)["delivery_credential"]
        delivered = task_delivery.read_task(f.root, f.pm, f.agent, f.request, "api", token, installed=None)
        task_delivery.acknowledge(f.root, f.pm, f.agent, f.request, "api", token, 1, "received revision", installed=None)
        (f.root / "src/one").write_text("corrected API")
        git(f.root, "add", "src/one")
        git(f.root, "commit", "-m", "correct finding")
        verification = f.delivery_cli("api", token, "run-verification", "--check-command", "test -s src/one",
                                      "--changed-path", "src/one")["writer_verification"]
        verification["self_review"] = self_check(delivered["task_pack"], verification)
        self.runs["api"] = verification["checks"][0]["run_evidence"]
        f.verification = f.write("revised.json", verification)

    def test_selection_requires_transitive_writer_dependencies(self):
        graph, _ = fixture.writer_graph(self.f.root, second=True)
        first, second, _, qa = graph["tasks"]
        second["depends_on"] = ["api"]
        first["blocks"] = ["second"]
        self.assertEqual(["api", "second"], batches.selection(graph, qa, ["second"])["writer_ids"])
        qa.update(qa_batch={"kind": "batch", "writer_ids": ["second"]}, qa_scope_ref={})
        with self.assertRaisesRegex(TaskGraphError, "complete Writer dependencies"):
            cli._execute("validate", graph, root=self.f.root)

    def test_claude_requires_current_independent_agent_completion(self):
        self.start(claude=True)
        proof = self.review("claude")
        self.assertEqual("waiting", self.settle(proof)["status"])
        self.claude_completed("[Audit result] PASS\nQA handoff SHA-256: " + proof["handoff"]["sha256"])
        result = self.settle(proof)
        self.assertEqual(("settled", "batch", "DECLARED"), (result["status"], result.get("stage"), result["state"]), result)
