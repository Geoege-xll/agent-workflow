"""用隔离任务池重走 Writer、独立 PASS、原生退役和 Stop，不读取真实历史记录。"""

import json
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.delivery import qa_handoff_cli
from tests.harness.qa.acceptance_fixtures import project_check
from lib.delivery.worktree_cli import diff_bytes, git, head, scope
from lib.harness.dispatch import pool_records, qa_settlement, task_pool
from lib.harness.qa import foundation, verification_evidence
from lib.harness.task_graph import cli, records, standards
from tests.harness.dispatch import test_writer_qa_handoff as fixtures


class AcceptanceSnapshotTest(unittest.TestCase):
    def start(self, *, shared=False, with_runs=False):
        f = self.fixture = fixtures.WriterQAHandoffTest()
        self.addCleanup(f.doCleanups)
        f.setUp()
        if shared:
            self.start_shared(f)
        elif with_runs:
            command = "cat src/one"
            f.start(checks=[command], reviewer_checks=["test -s src/one"])
            self.writer_check = f.run_delivery(command, "src/one")["checks"][0]
        else:
            f.start(reviewer_checks=["test -s src/one"])
        self.complete_review(f, with_runs=with_runs, command=command if with_runs and not shared else None)

    def complete_review(self, f, *, reviewer="/root/reviewer", with_runs=False, command=None):
        self.assertEqual("ready", f.advance(codex_rollout=f.rollout())["qa"]["status"])
        self.qa = {**f.target, "task_id": "qa"}
        claim = task_pool.operate(f.root, f.pm, "claim", fixtures.CAPACITY, target=self.qa, expected=f.sha)
        f.agent, f.child = reviewer, str(uuid4())
        task_pool.bind(f.root, f.pm, claim, {"host": f.host, "agent_id": f.agent})
        pack = cli.export_current_task_pack(f.load(), "qa", root=f.root, record_path=f.original)
        proof = f.write("review-pack.json", pack)
        _, ref = qa_handoff_cli._current_qa_pack(Path(proof["path"]).read_bytes())
        rules = [rule for leaf in pack["standards_contract"]["leaves"] for rule in leaf["rule_ids"]]
        details = {"findings": [], "verification": []}
        if with_runs:
            # 使用真实 Runner、私有封存与 compose 生成两类引用，不能用空检查表替代。
            self.review_run = verification_evidence.run(f.root, f.pm, f.original, f.agent, proof,
                                                        "test -s src/one", 30)
            decisions = verification_evidence.compose(f.root, f.pm, f.original, f.agent, proof, {
                "audit_result": "PASS", "review_details": details,
                "verification_runs": [self.writer_check["run_evidence"], self.review_run["evidence"]]})
            details = decisions["review_details"]
            self.assertEqual([command, "test -s src/one"], [v["command"] for v in details["verification"]])
        else:
            self.review_run = verification_evidence.run(f.root, f.pm, f.original, f.agent, proof, "test -s src/one", 30)
            details = verification_evidence.compose(f.root, f.pm, f.original, f.agent, proof, {
                "audit_result": "PASS", "review_details": details,
                "verification_runs": [self.review_run["evidence"]]})["review_details"]
        details.update(project_check(pack, f.root))
        details["acceptance"] = [row for item in pack["acceptance_targets"]
                                 for row in fixtures.rows(item, self.review_run["evidence"])]
        receipt = qa_handoff_cli._compose_receipt({
            "task_pack_sha256": proof["sha256"], "audit_result": "PASS",
            "review_method": {"selected": "host-native-review", "capability_evidence": ["fixture:review"]},
            "skill_evidence": {"skills_used": ["xy-qa-review"], "unavailable_required_skills": [],
                               "uncovered_audit_surfaces": []},
            "review_details": details,
            "path_groups": [{"paths": list(foundation._frozen_scope_paths(pack["task"]["qa_scope_ref"])),
                             "rule_ids": rules, "reason": "reviewed files"}],
            "rule_groups": [{"rule_ids": rules, "severity": "hard", "disposition": "pass",
                             "evidence_refs": ["diff:src/one"]}]}, pack, ref)
        self.review = f.write("review.json", receipt)
        rollout = f.rollout(verification=self.review)
        rollout.write_text(rollout.read_text().replace("## Build-verify\\nWriter verification SHA-256: ",
                                                       "[Audit result] PASS\\nQA handoff SHA-256: "))
        result = qa_settlement.settle(f.root, f.pm, self.qa, f.sha, task_pack=proof,
                                      handoff=self.review, codex_rollout=rollout)
        self.assertEqual("settled", result["status"], result)
        identity = qa_settlement._identity(f.root, f.pm, self.qa, f.load()["tasks"][-1], "request")
        with task_pool._index(f.root, f.pm, create=False) as (index, _):
            self.seal = qa_settlement._seal_path(index, identity)
        self.diff = f.write("original.diff", diff_bytes(
            f.root, pack["task"]["qa_scope_ref"]["repositories"][0]["base_revision"], "HEAD"))
        self.preservation = f.write("manifest.json", [self.diff, self.review, proof, f.verification])

    def start_shared(self, f):
        # 独立领取和交付两个请求的 Writer。只退役下游，证明不会借用或改写上游状态。
        source, _ = fixtures.writer_graph(f.root, second=True)
        first, second, _, qa = source["tasks"]
        source["tasks"] = [first, second, qa]
        first["blocks"] = ["second"]
        second.update(request_id="consumer", depends_on=["api"], verification_commands=["cat src/two"])
        qa.update(request_id="consumer", verification_commands=["test -s src/one"])
        with patch.object(fixtures, "writer_graph", return_value=(source, None)):
            f.start()
        upstream = f.advance(codex_rollout=f.rollout(), scope=None)
        self.assertEqual("BUILD_VERIFIED", upstream["writer"]["state"], upstream)
        f.request = "consumer"
        f.target = {**f.target, "task_id": "second", "request_id": f.request}
        f.scratch = Path(records.scratch_workspace(f.root, f.request)["scratch_dir"])
        claim = task_pool.operate(f.root, f.pm, "claim", fixtures.CAPACITY, target=f.target, expected=f.sha)
        f.agent, f.child = "/root/consumer", str(uuid4())
        identity = {"agent_id": f.agent, "host": f.host}
        task_pool.bind(f.root, f.pm, claim, identity)
        pack = cli.export_current_task_pack(f.load(), "second", root=f.root, record_path=f.original)
        (f.root / "src/two").write_text("consumer")
        git(f.root, "add", "src/two")
        git(f.root, "commit", "-m", "consumer")
        base = git(f.root, "rev-parse", "HEAD~2").decode().strip()
        f.scope = f.write("scope.json", {"repositories": [scope(f.root, base, head(f.root))]})
        delivered = f.write("consumer-pack.json", pack)
        run = verification_evidence.run(f.root, f.pm, f.original, f.agent, delivered, "cat src/two", 30)
        receipt = {
            "schema_version": 1, "project": str(f.root), "pm_id": f.pm, **f.target,
            "agent_ref": identity, "claim_basis_sha256": claim["previous_sha256"], "task_revision": None,
            "task_pack": delivered,
            "files": {"src/two": foundation._scoped_content(f.root, "src/two")},
            "checks": [{**run["check"], "run_evidence": run["evidence"]}]}
        receipt["self_review"] = fixtures.self_check(pack, receipt)
        f.verification = f.write("consumer-verification.json", receipt)

    def retire(self, target):
        f = self.fixture
        agent = next(t["agent_ref"] for t in f.load()["tasks"] if t["id"] == target["task_id"])
        native = f.write(target["task_id"] + "-native.json", {"manual_retirement": agent})
        evidence = f.write("observation.json", {"schema_version": 1, "agent_ref": agent, "outcome": "retired",
                           "native_evidence": native, "preservation": self.preservation})
        result = task_pool.finish_closeout(f.root, f.pm, target, f.sha, Path(evidence["path"]))
        self.assertEqual("retired", result["status"], result)

    def checkpoint(self):
        f = self.fixture
        view = task_pool.resume_view(f.root, f.pm, request_id=f.request)
        self.assertTrue(view["qa_checkpoints"], view)
        return view["qa_checkpoints"][0]

    def stop(self):
        f = self.fixture
        return task_pool.qa_reminder(f.root, f.pm, codex_stop={"stop_hook_active": False})

    def test_stop_rechecks_real_retirement_between_snapshot_and_projection(self):
        self.start()
        f = self.fixture
        self.assertEqual("qa_passed", self.checkpoint()["phase"])
        read = task_pool._resume_report_snapshot
        revisions = []

        def retire_before_report(*args, **kwargs):
            revisions.append(f.sha)
            if len(revisions) == 1:
                self.retire(f.target)
                (f.root / "src/one").write_text("premature change")
            return read(*args, **kwargs)

        with patch.object(task_pool, "_resume_report_snapshot", retire_before_report):
            self.assertIn("resume-view --request-id request-1", self.stop())
        self.assertEqual(2, len(revisions))
        self.assertNotEqual(*revisions)
        self.assertEqual("qa_receipt_invalid", self.checkpoint()["phase"])
        self.assertEqual(revisions[-1], f.sha)

    def test_only_claude_stop_skips_binding_without_hiding_other_work(self):
        writer = {"state": "RUNNING", "phase": "binding_pending"}
        verified = {"state": "BUILD_VERIFIED", "phase": "build_verified"}
        startup = {"request_id": "launch", "state": "DECLARED", "phase": "writers_pending", "writers": [writer]}
        reviewer = {**startup, "state": "QA", "phase": "binding_pending", "writers": [verified]}
        child = {"status": "pending", "phase": "binding_pending"}
        batch = {**startup, "phase": "qa_blocked", "missing": ["current_batch_reviews"],
                 "writers": [verified], "batch_reviews": [child]}

        def stop(*checkpoints, host="claude"):
            view = {"qa_checkpoints": checkpoints, "blockers": []}
            with patch.object(task_pool, "resume_view", return_value=view):
                return task_pool.qa_reminder(Path.cwd(), host + ":pm")

        for item in (startup, reviewer, batch):
            with self.subTest(phase=item["phase"]):
                self.assertEqual("", stop(item))
                self.assertIn("--request-id launch", stop(item, host="codex"))
                self.assertIn("--request-id launch", stop({**item, "batch_candidates": [{"writer_ids": ["api"]}]}))
                active = {**child, "phase": "task_read_pending"}
                for other in (active, {"status": "recheck_required"}, {"status": "failed"}):
                    self.assertIn("--request-id launch", stop({**item, "batch_reviews": [child, other]}))
        for phase in ("task_read_pending", "writer_verification_pending", "unresolved"):
            work = {**startup, "request_id": "work", "writers": [writer, {**writer, "phase": phase}]}
            self.assertIn("--request-id work", stop(reviewer, work))
        self.assertIn("--request-id launch", stop({**batch, "missing": ["writer_or_integration_barrier"]}))

    def test_stop_rechecks_once_and_never_merges_partial_views(self):
        pending = {"request_id": "work", "state": "QA", "phase": "qa_receipt_pending", "writers": []}
        empty = {"qa_checkpoints": [], "blockers": []}
        for host, method, event in [("claude", "resume_view", None),
                                    ("codex", "_resume_view", {"stop_hook_active": False})]:
            def stop():
                return task_pool.qa_reminder(Path.cwd(), host + ":pm", codex_stop=event)

            for reason in ("originals_changed", "registration_changed", "unreadable_pool_index",
                           "unreadable_original", "request_scope_unknown"):
                partial = {"qa_checkpoints": [], "blockers": [{"reason": reason}]}
                work = {"qa_checkpoints": [pending], "blockers": []}
                with self.subTest(host=host, reason=reason):
                    with patch.object(task_pool, method, side_effect=[partial, work]) as read:
                        self.assertIn("--request-id work", stop())
                        self.assertEqual(2, read.call_count)
                    mixed = {**partial, "qa_checkpoints": [pending]}
                    with patch.object(task_pool, method, side_effect=[mixed, empty]):
                        self.assertEqual("", stop())
                    with patch.object(task_pool, method, return_value=partial) as read:
                        with self.assertRaisesRegex(OSError, "QA scope"):
                            stop()
                        self.assertEqual(2, read.call_count)
                    with patch.object(task_pool, method, return_value=mixed):
                        result = stop()
                        self.assertIn("resume-view", result)
                        self.assertNotIn("--request-id", result)
            with patch.object(task_pool, method, return_value=empty) as read:
                self.assertEqual("", stop())
                self.assertEqual(1, read.call_count)

    def test_shared_writer_keeps_its_original_request(self):
        self.start(shared=True)
        f = self.fixture
        self.retire(f.target)
        self.retire(self.qa)
        (f.root / "src/one").write_text("newer shared implementation")
        checkpoint = self.checkpoint()
        self.assertEqual("settled_snapshot", checkpoint.get("acceptance_basis"), checkpoint)
        self.assertEqual({("request-1", "api"), ("consumer", "second")},
                         {(w["request_id"], w["task_id"]) for w in checkpoint["writers"]})
        self.assertIn("--request-id request-1", self.stop())

    def test_rule_upgrade_only_uses_the_retired_graph_original(self):
        self.start(with_runs=True)
        f = self.fixture
        current = standards.builtin_standard_rule_catalog
        def upgraded(root):
            catalog = current(root)
            for item in catalog.values():
                item["content_fingerprint"] = "8" * 64
            return catalog

        def changed_helper(payload, root, command, **kw):
            return cli._execute(command, payload, root=root, **kw)

        def check_drift(accepted, *, invalid_run=False):
            # 只替换夹具的安装规则读数，原图、独立回执、恢复、闭包与提醒均跑真实实现。
            with (patch.object(pool_records.dispatch, "_query", changed_helper),
                  patch.object(standards, "builtin_standard_rule_catalog", upgraded),
                  patch.object(qa_handoff_cli, "builtin_standard_rule_catalog", upgraded)):
                view = task_pool.resume_view(f.root, f.pm)
                if invalid_run:
                    self.assertEqual("qa_receipt_invalid", self.checkpoint()["phase"])
                    self.assertTrue(self.stop())
                elif accepted:
                    self.assertEqual([], view["blockers"], view)
                    self.assertEqual("settled_snapshot", self.checkpoint()["acceptance_basis"])
                    self.assertFalse(self.stop())
                else:
                    self.assertFalse(view["accepted"])
                    self.assertEqual("unreadable_original", view["blockers"][0]["reason"])

        self.retire(f.target)
        check_drift(False)
        self.retire(self.qa)
        check_drift(True)
        for artifact in (self.writer_check["run_evidence"], self.writer_check["output"],
                         self.review_run["evidence"], self.review_run["output"]):
            with self.subTest(artifact=Path(artifact["path"]).name):
                path = records.record_path(Path(artifact["path"]))
                body = path.read_bytes()
                path.write_bytes(body + b"\n")
                try:
                    check_drift(False, invalid_run=True)
                finally:
                    path.write_bytes(body)
        seal = json.loads(self.seal.read_bytes())
        name = next(iter(seal["accepted_standards"]))
        seal["accepted_standards"][name] += "\n"
        task_pool._save(self.seal, seal)
        check_drift(False)

    def test_settlement_is_read_only_history_and_never_current_release_authority(self):
        self.start()
        f = self.fixture
        self.retire(f.target)
        code = f.root / "src/one"
        reviewed = code.read_bytes()
        code.write_text("premature change")
        self.assertEqual("qa_receipt_invalid", self.checkpoint()["phase"])
        self.assertTrue(self.stop())
        code.write_bytes(reviewed)
        self.retire(self.qa)
        original = f.sha
        code.write_text("future change")
        (f.root / "docs/STANDARDS.md").write_text("later authority")
        view = self.checkpoint()
        self.assertEqual(("qa_passed", "settled_snapshot"), (view["phase"], view.get("acceptance_basis")))
        self.assertFalse(self.stop())
        self.assertEqual(original, f.sha)
        graph = f.load()
        self.assertFalse(foundation.current_request_receipt(graph, graph["tasks"][-1], root=f.root))
        with self.assertRaisesRegex(ValueError, "release_receipt_not_current"):
            qa_handoff_cli.verify_release(f.original, f.request, graph["tasks"][-1]["qa_scope_ref"], root=f.root)
        self.assertEqual("blocked", qa_settlement.settle(f.root, f.pm, self.qa, original)["status"])

        # 同一 PM 追加另一个已交付 Writer 时，旧请求不占用新提醒，也不能让新人继承 PASS。
        source, _ = fixtures.writer_graph(f.root)
        source["request_id"] = "pending"
        for task in source["tasks"]:
            task.update(request_id="pending", agent_alias="new-" + task["id"])
        source["tasks"][0]["state"] = "BUILD_VERIFIED"
        new = f.write("other-graph.json", source)
        task_pool.register(f.root, f.pm, new["path"], new["sha256"], None)
        self.assertIn("--request-id pending", self.stop())
        self.assertEqual("settled_snapshot", self.checkpoint()["acceptance_basis"])

    def test_legacy_snapshot_and_corrupt_evidence(self):
        self.start()
        f = self.fixture
        self.retire(f.target)
        self.retire(self.qa)
        (f.root / "src/one").unlink()
        # 仅在隔离夹具模拟上版封存，原 QA 双摘要、交付与终态证据仍由正式入口产生。
        seal = json.loads(self.seal.read_bytes())
        files = seal.pop("accepted_files")
        seal.pop("native_sha256")
        seal.pop("accepted_standards")
        task_pool._save(self.seal, seal)
        self.assertEqual("settled_snapshot", self.checkpoint()["acceptance_basis"])
        for bad in ("invalid", {"turn_id": "orphan"}, {**seal["native"], "event_sha256": "0" * 64}):
            with self.subTest(invalid_native=bad):
                task_pool._save(self.seal, {**seal, "native": bad})
                self.assertEqual("qa_receipt_invalid", self.checkpoint()["phase"])
        task_pool._save(self.seal, seal)
        for proof in (self.diff, self.review, f.verification):
            with self.subTest(proof=Path(proof["path"]).name):
                path = records.record_path(Path(proof["path"]))
                body = path.read_bytes()
                path.write_bytes(b"invalid")
                self.assertEqual("qa_receipt_invalid", self.checkpoint()["phase"])
                path.write_bytes(body)
        files["src/one"][1] = 0o111
        task_pool._save(self.seal, {**seal, "accepted_files": files})
        self.assertEqual("qa_receipt_invalid", self.checkpoint()["phase"])
        task_pool._save(self.seal, {**seal, "identity": {**seal["identity"], "qa_review_revision": 2}})
        self.assertTrue(self.stop())
        self.assertEqual("qa_receipt_invalid", self.checkpoint()["phase"])
