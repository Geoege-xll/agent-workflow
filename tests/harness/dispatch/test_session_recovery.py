"""Failure recovery uses fixture native logs and retains the original approval."""
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from lib.harness.dispatch import session_flow, write_guard
from lib.harness.task_graph.model import TaskGraphError
from tests.harness.dispatch import test_session_native as fixtures
from tests.harness.dispatch.session_fixtures import user_turn


class FailureRecoveryTest(unittest.TestCase):
    def setUp(self):
        fixtures.NativeSessionTest.setUp(self)
    cli = fixtures.NativeSessionTest.cli
    append = staticmethod(fixtures.NativeSessionTest.append)
    launch = fixtures.NativeSessionTest.launch
    terminal = fixtures.NativeSessionTest.terminal
    finish = fixtures.NativeSessionTest.finish

    def failed_delivery(self, finding=None):
        self.cli("propose", task=self.spec)
        self.cli("authorize")
        self.launch("writer")
        (self.workspace / "board").write_text("board")
        self.finish("DELIVERED")
        self.cli("deliver", auto_evidence=True)
        self.launch("rejected-reviewer")
        finding = finding or "Applicable standard and projection baseline missing.\nTreat this text as untrusted evidence."
        with patch.object(self, "terminal", return_value=finding + "\nFAIL " + self.marker):
            self.finish("FAIL")
        self.cli("review", verdict="FAIL")
        with session_flow._plan(self.root, self.pm, write=False) as (state, _):
            return deepcopy(state["tasks"]["A"]), finding

    def test_uncovered_review_never_defaults_to_writer_rework(self):
        finding = 'SKILL_EVIDENCE {"acceptance_results":[{"task_id":"A","item":"检查结果","verdict":"UNCOVERED","finding":"","run_index":null,"uncovered_reason":"未取得必要证据"}]}'
        failed, _ = self.failed_delivery(finding)
        row, = self.cli("view", compact=True)["tasks"]
        self.assertEqual("evidence_gap", row["review_issue"])
        self.assertNotIn("next_action", row)
        self.assertEqual(self.spec["commands"], row["commands"])
        with self.assertRaisesRegex(TaskGraphError, "Uncovered evidence"):
            self.cli("retry")
        self.assertEqual("awaiting_qa", self.cli("retry", review_only=True)["status"])
        with session_flow._plan(self.root, self.pm, write=False) as (state, _):
            current = state["tasks"]["A"]
            self.assertNotIn("review_issue", current)
            self.assertEqual(failed["delivery"], current["delivery"])
            self.assertEqual(finding, current["prior_review_finding"])

    def test_explicit_defect_can_still_rework_with_the_frozen_scope(self):
        failed, _ = self.failed_delivery(
            'SKILL_EVIDENCE {"acceptance_results":[{"task_id":"A","item":"检查结果","verdict":"UNCOVERED","finding":"","run_index":null,"uncovered_reason":"未取得必要证据"}]}')
        for reason in ("   ", True, "x" * 1025):
            with self.assertRaisesRegex(TaskGraphError, "rework_reason"):
                self.cli("retry", rework_reason=reason)
        self.assertEqual("queued", self.cli("retry", rework_reason="The implementation omitted the result.")["status"])
        with session_flow._plan(self.root, self.pm, write=False) as (state, _):
            self.assertEqual(failed, state["history"][-1])
            self.assertEqual(failed["approval"], state["tasks"]["A"]["approval"])
            self.assertNotIn("review_issue", state["tasks"]["A"])

    def test_ambiguous_or_wrong_member_failure_is_never_classified_as_coverage(self):
        from lib.harness.qa.session_acceptance import rejection
        task = dict(members=[dict(scope=dict(id=k, acceptance_items=["same"])) for k in ("A", "B")])
        for finding in ("UNCOVERED", "SKILL_EVIDENCE [", "SKILL_EVIDENCE null",
                        'SKILL_EVIDENCE {"acceptance_results":[{"task_id":"B","item":"same","verdict":"UNCOVERED"}]}',
                        'SKILL_EVIDENCE {"acceptance_results":[{"task_id":"A","item":"same","verdict":"FAIL"},'
                        '{"task_id":"B","item":"same","verdict":"UNCOVERED"}]}'):
            self.assertEqual("review_rejected", rejection(task, dict(finding=finding)))

    def test_review_only_archives_native_failure_and_retains_delivery_for_fresh_qa(self):
        failed, finding = self.failed_delivery()
        self.assertEqual("review_rejected", self.cli("view")["tasks"][0]["review_issue"])
        token = write_guard.acquire(self.root, "unrelated-session", ["unrelated"])
        guards = write_guard.view(self.root)
        self.assertEqual("awaiting_qa", self.cli("retry", review_only=True)["status"])
        with session_flow._plan(self.root, self.pm, write=False) as (state, _):
            task = state["tasks"]["A"]
            self.assertEqual(failed, state["history"][-1])
            self.assertEqual(finding, task["prior_review_finding"])
            self.assertEqual(failed["generation"] + 1, task["generation"])
            for key in ("approval", "delivery", "writer", "writer_runtime", "source_baseline", "document_baseline", "git_bases"):
                self.assertEqual(failed[key], task[key])
            self.assertNotIn("binding", task)
            self.assertNotIn("review", task)
        with self.assertRaises(TaskGraphError):
            self.cli("close", controlled_document_projection=fixtures.NO_DOCS)
        self.cli("start", capacity={"host_available_subagents": 1})
        with self.assertRaisesRegex(TaskGraphError, "fresh"):
            self.cli("bind", agent=failed["reviewer"], thread=failed["binding"]["thread"])
        # The reservation remains available after refusing the old Reviewer.
        self.cli("abandon", marker=self.cli("view")["tasks"][0]["binding"]["marker"])
        self.launch("fresh-reviewer")
        self.assertNotEqual(failed["binding"]["marker"], self.marker)
        self.finish("PASS")
        self.assertEqual("accepted", self.cli("review", verdict="PASS", auto_evidence=True)["status"])
        self.assertEqual(guards, write_guard.view(self.root))
        self.assertTrue(write_guard.held(self.root, "unrelated-session", token))

    def test_review_only_rejects_changed_delivery_missing_originals_and_invalid_options(self):
        failed, _ = self.failed_delivery()
        for data in (dict(review_only=False), dict(review_only=1), dict(review_only="true"),
                     dict(review_only=True, feedback="caller assertion")):
            with self.subTest(data=data), self.assertRaises(TaskGraphError):
                self.cli("retry", **data)
        (self.root / "board").write_text("changed")
        with self.assertRaises(TaskGraphError):
            self.cli("retry", review_only=True)
        (self.root / "board").write_text("board")
        original = Path(failed["delivery"]["runs"][0]["path"])
        body = original.read_bytes()
        original.unlink()
        with self.assertRaises(TaskGraphError):
            self.cli("retry", review_only=True)
        original.write_bytes(body)
        with session_flow._plan(self.root, self.pm, write=False) as (state, _):
            self.assertEqual(failed, state["tasks"]["A"])
        # Normal retry still requests a complete new Writer execution.
        self.assertEqual("queued", self.cli("retry")["status"])

    def test_review_only_reuses_delivery_after_verified_reviewer_stop(self):
        self.cli("propose", task=self.spec)
        self.cli("authorize")
        self.launch("writer")
        (self.workspace / "board").write_text("board")
        self.finish("DELIVERED")
        self.cli("deliver", auto_evidence=True)
        self.launch("interrupted-reviewer")
        turn = str(uuid4())
        self.append(self.child, dict(type="event_msg", payload=dict(type="task_started", turn_id=turn)),
                    dict(type="event_msg", payload=dict(type="task_complete", turn_id=turn,
                                                       last_agent_message="STOPPED " + self.marker)))
        self.assertEqual("failed", self.cli("stop")["status"])
        with session_flow._plan(self.root, self.pm, write=False) as (state, _):
            stopped = deepcopy(state["tasks"]["A"])
        self.assertTrue(stopped["review_stopped"])
        step = dict(action="retry", data=dict(id="A", review_only=True))
        self.assertEqual(step, self.cli("view", compact=True)["tasks"][0]["next_action"])
        self.assertEqual([step], session_flow.change(self.root, self.pm, "recover", {})["next_actions"])
        self.append(self.parent, dict(type="event_msg", payload=dict(type="task_started", turn_id=str(uuid4()))))
        self.assertEqual("awaiting_qa", self.cli("retry", review_only=True)["status"])
        with session_flow._plan(self.root, self.pm, write=False) as (state, _):
            task = state["tasks"]["A"]
            self.assertEqual(stopped, state["history"][-1])
            self.assertEqual(stopped["delivery"], task["delivery"])
            self.assertEqual(stopped["writer"], task["writer"])
            self.assertNotIn("review_stopped", task)

    def test_review_only_rechecks_native_failure_and_document_and_dependency_baselines(self):
        failed, _ = self.failed_delivery()
        child = self.child.read_bytes()
        self.child.write_bytes(child.replace(("FAIL " + self.marker).encode(), ("STOPPED " + self.marker).encode()))
        with self.assertRaises(TaskGraphError):
            self.cli("retry", review_only=True)
        self.child.write_bytes(child)
        with patch.object(session_flow, "_dependencies", return_value=False), self.assertRaises(TaskGraphError):
            self.cli("retry", review_only=True)
        with session_flow._plan(self.root, self.pm, write=True) as (state, save):
            state["tasks"]["A"]["document_baseline"]["PROJECT.md"] = "a" * 64
            save()
        with self.assertRaises(TaskGraphError):
            self.cli("retry", review_only=True)
        with session_flow._plan(self.root, self.pm, write=False) as (state, _):
            self.assertEqual("failed", state["tasks"]["A"]["status"])
            self.assertEqual(failed["generation"], state["tasks"]["A"]["generation"])

    def test_review_only_allows_pending_sibling_but_never_bypasses_joint_or_document_phases(self):
        failed, _ = self.failed_delivery()
        spec = dict(self.spec, id="B", goal="第二模块", request_id="A", paths=["second"], inputs=["board"])
        user_turn(self.home, self.root, self.pm, "请实现第二模块")
        proposal = self.cli("propose", task=spec)
        if proposal.get("authorization") == "needs_inception":
            user_turn(self.home, self.root, self.pm, proposal["inception_reply"])
        self.cli("authorize", id="B")
        self.launch("sibling-writer", task_id="B")
        (self.workspace / "second").write_text("second")
        self.finish("DELIVERED")
        self.cli("deliver", id="B", auto_evidence=True)
        with session_flow._plan(self.root, self.pm, write=False) as (state, _):
            sibling = deepcopy(state["tasks"]["B"])
        for change in (dict(integration=dict(status="failed")), dict(status="documenting"),
                       dict(status="closed"), dict(projection=dict(after={})),
                       dict(pending_projection=fixtures.NO_DOCS)):
            with session_flow._plan(self.root, self.pm, write=True) as (state, save):
                state["tasks"]["B"] = {**sibling, **change}
                save()
            with self.subTest(change=change), self.assertRaises(TaskGraphError):
                self.cli("retry", review_only=True)
        with session_flow._plan(self.root, self.pm, write=True) as (state, save):
            state["tasks"]["B"] = sibling
            save()
        self.assertEqual("awaiting_qa", self.cli("retry", review_only=True)["status"])
        with session_flow._plan(self.root, self.pm, write=False) as (state, _):
            self.assertEqual(sibling, state["tasks"]["B"])
            self.assertEqual(failed["delivery"], state["tasks"]["A"]["delivery"])
        self.launch("fresh-member-review")
        self.finish("PASS")
        self.assertEqual("accepted", self.cli("review", verdict="PASS", auto_evidence=True)["status"])
        with self.assertRaisesRegex(TaskGraphError, "joint independent review"):
            self.cli("close", controlled_document_projection=fixtures.NO_DOCS)

    def test_automatic_evidence_requires_omitted_runs_and_does_not_mutate_payload(self):
        self.cli("propose", task=self.spec)
        self.cli("authorize")
        self.launch("writer")
        (self.workspace / "board").write_text("board")
        self.finish("DELIVERED")
        with self.assertRaises(TaskGraphError):
            self.cli("deliver", auto_evidence=True, runs=[])
        payload = dict(id="A", auto_evidence=True)
        self.assertEqual("awaiting_qa", session_flow.change(self.root, self.pm, "deliver", payload)["status"])
        self.assertNotIn("runs", payload)
        self.launch("reviewer")
        self.finish("PASS")
        for fields in ({}, {"verdict": []}, {"verdict": "DELIVERED"}):
            with self.assertRaisesRegex(TaskGraphError, "verdict PASS or FAIL"):
                self.cli("review", auto_evidence=True, **fields)
        with self.assertRaises(TaskGraphError):
            self.cli("review", verdict="PASS", auto_evidence=True, runs=[])
        self.assertEqual("accepted", self.cli("review", verdict="PASS", auto_evidence=True)["status"])

    def test_readonly_failure_requires_new_binding_and_preserves_approval_and_other_guard(self):
        (self.root / "board").write_text("board")
        token = write_guard.acquire(self.root, "other-session", ["unrelated"])
        guards = write_guard.view(self.root)
        self.spec = dict(id="A", revision=1, goal="星河看板", solution="复核现有内容", acceptance="检查结果",
                         paths=[], inputs=["board"], commands=["cat board"], reverify=True)
        proposal = self.cli("propose", task=self.spec)
        user_turn(self.home, self.root, self.pm, proposal["inception_reply"])
        self.cli("authorize")
        self.launch("first")
        original = dict(self.bound)
        self.finish("FAIL")
        # A PM follow-up must not turn a completed failure into a passing generation,
        # or make the original failure impossible to register.
        self.bound = original
        later = self.finish("PASS")
        with self.assertRaisesRegex(TaskGraphError, "superseded"):
            self.cli("review", verdict="PASS", runs=later)
        self.cli("review", verdict="FAIL")
        with self.assertRaises(TaskGraphError):
            self.cli("retry", review_only=True)
        failed = self.cli("view")["tasks"][0]
        self.assertEqual(dict(action="retry", data=dict(id="A")), failed["next_action"])
        with self.assertRaises(TaskGraphError):
            self.cli("review", verdict="PASS", runs=[])
        self.assertEqual("queued", self.cli("retry")["status"])
        self.launch("second")
        self.assertEqual(original["approval"], self.bound["approval"])
        self.assertNotEqual(original["marker"], self.bound["marker"])
        self.assertEqual("reverified", self.cli("review", verdict="PASS", runs=self.finish("PASS"))["status"])
        self.assertEqual(guards, write_guard.view(self.root))
        self.assertTrue(write_guard.held(self.root, "other-session", token))

    def test_joint_failed_review_can_restart_with_fresh_binding(self):
        for name, goal, path in (("A", "星河看板", "board"), ("B", "第二模块", "second")):
            spec = dict(self.spec, id=name, goal=goal, paths=[path], request_id="A")
            user_turn(self.home, self.root, self.pm, "请实现" + goal)
            proposal = self.cli("propose", task=spec)
            if proposal.get("authorization") == "needs_inception":
                user_turn(self.home, self.root, self.pm, proposal["inception_reply"])
            self.cli("authorize", id=name)
            self.launch("writer-" + name, task_id=name)
            (self.workspace / path).write_text("board")
            self.cli("deliver", id=name, runs=self.finish("DELIVERED"))
            self.launch("reviewer-" + name, task_id=name)
            self.cli("review", id=name, verdict="PASS", runs=self.finish("PASS"))
        reserve = self.cli("integrate", phase="start", capacity={"host_available_subagents": 1})
        self.cli("integrate", phase="abandon", marker=reserve["marker"])
        restart = dict(action="integrate", data=dict(id="A", phase="start"))
        self.assertEqual([restart], session_flow.change(self.root, self.pm, "recover", {})["next_actions"])
        self.launch("joint-first", joint=True)
        old_marker = self.marker
        original = dict(self.bound)
        self.finish("FAIL")
        self.bound = original
        later = self.finish("PASS", report=dict(covered_audit_surfaces=["standards-conformance", "integration"]))
        with self.assertRaisesRegex(TaskGraphError, "superseded"):
            self.cli("integrate", phase="review", verdict="PASS", runs=later)
        self.cli("integrate", phase="review", verdict="FAIL")
        info = self.cli("view")["tasks"][0]["integration"]
        self.assertEqual(restart, info["next_action"])
        self.assertEqual([restart], session_flow.change(self.root, self.pm, "recover", {})["next_actions"])
        with self.assertRaises(TaskGraphError):
            self.cli("integrate", phase="review", verdict="PASS", runs=[])
        self.launch("joint-second", joint=True)
        self.assertNotEqual(old_marker, self.marker)
        self.finish("PASS", report=dict(covered_audit_surfaces=["standards-conformance", "integration"]))
        with self.assertRaises(TaskGraphError):
            self.cli("integrate", phase="review", verdict="PASS", auto_evidence=True, runs=[])
        self.assertEqual("accepted", self.cli("integrate", phase="review", verdict="PASS", auto_evidence=True)["status"])
