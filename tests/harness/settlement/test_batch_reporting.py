from dataclasses import replace
import json
import unittest

from lib.harness.settlement.batch_reporting import (
    ATTEMPTED, CONFIRMED, PENDING, BatchMember, BatchOutcome, BatchReport, ReportScope,
    VerifiedDelivery, VerifiedNotSent, mark_attempted, new_report, observe_delivery, reconcile_delivery,
)
from lib.harness.task_graph.model import TaskGraphError
from lib.harness.task_graph.records import digest


class BatchReportingTests(unittest.TestCase):
    def setUp(self):
        self.scope = ReportScope(digest(b"project"), digest(b"PM"), "request-batch")
        self.first = BatchMember(digest(b"original-one"), "audit")
        self.second = BatchMember(digest(b"original-two"), "verification")
        self.members = [self.first, self.second]
        self.outcomes = [
            BatchOutcome(self.first, None, {"host": "codex", "agent_id": "native-worker-1"},
                         "accepted", digest(b"accepted audit receipt")),
            BatchOutcome(self.second, 1, {"host": "codex", "agent_id": "native-worker-2"},
                         "accepted", digest(b"accepted verification receipt")),
        ]

    def test_frozen_multiple_member_batch_has_stable_replay_identity(self):
        report = new_report(self.scope, self.members, self.outcomes)
        replay = new_report(self.scope, reversed(self.members), reversed(self.outcomes))
        next_batch = new_report(self.scope, [self.first], self.outcomes[:1])

        self.assertEqual(report, replay)
        self.assertEqual(report.batch_id, replay.batch_id)
        self.assertEqual(report.report_id, replay.report_id)
        self.assertEqual({outcome.member for outcome in report.outcomes}, set(self.members))
        self.assertNotEqual(report.batch_id, next_batch.batch_id)
        self.assertEqual(report.state, PENDING)

    def test_scope_and_superseded_outcomes_have_distinct_identities(self):
        original = new_report(self.scope, self.members, self.outcomes)
        for changes in ({"project_sha256": digest(b"another project")}, {"pm_sha256": digest(b"another PM")},
                        {"request_id": "another-request"}):
            with self.subTest(scope=changes):
                report = new_report(replace(self.scope, **changes), self.members, self.outcomes)
                self.assertNotEqual(original.batch_id, report.batch_id)
                self.assertNotEqual(original.report_id, report.report_id)

        for changes in ({"revision": 2}, {"evidence_sha256": digest(b"superseding result")},
                        {"agent_ref": {"host": "codex", "agent_id": "replacement-worker"}}):
            with self.subTest(outcome=changes):
                outcomes = [self.outcomes[0], replace(self.outcomes[1], **changes)]
                current = new_report(self.scope, self.members, outcomes)
                self.assertEqual(original.batch_id, current.batch_id)
                self.assertNotEqual(original.report_id, current.report_id)
                observation = self.visible_message(original)
                self.assertIs(reconcile_delivery(current, observation, verify=lambda _, proof: proof), current)

    def test_report_rejects_missing_wrong_and_duplicate_outcomes(self):
        wrong_member = replace(self.first, record_sha256=digest(b"another original"))
        wrong_outcome = replace(self.outcomes[0], member=wrong_member)
        for members, outcomes in ((self.members, self.outcomes[:1]), (self.members, [wrong_outcome, self.outcomes[1]]),
                                  (self.members, [*self.outcomes, self.outcomes[0]]),
                                  ([self.first, self.first], self.outcomes[:1])):
            with self.subTest(members=members, outcomes=outcomes):
                with self.assertRaises(TaskGraphError):
                    new_report(self.scope, members, outcomes)

        for changes in ({"agent_ref": None}, {"revision": True}, {"evidence_sha256": "accepted per worker"},
                        {"kind": "running"}):
            with self.subTest(outcome=changes):
                with self.assertRaises(TaskGraphError):
                    replace(self.outcomes[0], **changes)
        blocked = BatchOutcome(self.second, None, None, "blocked", digest(b"verified material blocker"))
        report = new_report(self.scope, self.members, [self.outcomes[0], blocked])
        self.assertEqual({item.kind for item in report.outcomes}, {"accepted", "blocked"})
        self.assertEqual(report.state, PENDING)

    def test_missing_or_wrong_delivery_proof_keeps_work_recoverable(self):
        report = new_report(self.scope, self.members, self.outcomes)
        attempted = mark_attempted(report)
        actual = self.visible_message(report)

        self.assertEqual(attempted.state, ATTEMPTED)
        self.assertEqual(attempted.report_id, report.report_id)
        self.assertIs(mark_attempted(attempted), attempted)
        for candidate in (None, True, "visible report text", {"event": "Stop"}, self.outcomes[0], actual):
            with self.subTest(candidate=candidate):
                self.assertIs(reconcile_delivery(report, candidate), report)
                self.assertIs(reconcile_delivery(attempted, candidate), attempted)

        wrong_scope = replace(self.scope, pm_sha256=digest(b"wrong PM"))
        for observed in (True, {"confirmed": True}, replace(actual, scope=wrong_scope),
                         replace(actual, batch_id=digest(b"wrong batch")), replace(actual, message_id="")):
            with self.subTest(observed=observed):
                self.assertIs(reconcile_delivery(attempted, object(), verify=lambda *_: observed), attempted)

    def test_native_delivery_confirmation_and_duplicate_receipt_survive_resume(self):
        report = new_report(self.scope, self.members, self.outcomes)
        pending, _ = self.resume(report)
        attempted, _ = self.resume(mark_attempted(pending))
        native_evidence = object()

        def verify(current, evidence):
            self.assertEqual(current.report_id, report.report_id)
            self.assertIs(evidence, native_evidence)
            return self.visible_message(current)

        self.assertEqual(pending.state, PENDING)
        self.assertEqual(attempted.state, ATTEMPTED)
        confirmed = reconcile_delivery(attempted, native_evidence, verify=verify)
        restored, body = self.resume(confirmed)
        self.assertEqual(restored, confirmed)
        self.assertEqual(restored.state, CONFIRMED)
        self.assertEqual(restored.report_id, pending.report_id)
        self.assertIs(reconcile_delivery(restored, native_evidence, verify=verify), restored)
        self.assertIs(mark_attempted(restored), restored)
        self.assertNotIn("native-worker-", body)
        self.assertNotIn("visible-message-id", body)
        self.assertNotIn(self.outcomes[0].evidence_sha256, body)

    def test_host_observation_distinguishes_unsent_unknown_and_mismatched_delivery(self):
        report = mark_attempted(new_report(self.scope, self.members, self.outcomes))
        unsent = VerifiedNotSent(report.scope, report.batch_id, report.report_id)
        self.assertEqual((unsent, None), observe_delivery(report, object(), verify=lambda *_: unsent))
        self.assertIs(report, reconcile_delivery(report, object(), verify=lambda *_: unsent))
        self.assertEqual((None, "native_delivery_unverified"), observe_delivery(report, None, verify=lambda *_: None))
        actual = self.visible_message(report)
        for wrong in ({"event": "Stop"}, {"event": "child-completed"}, "visible report text",
                      replace(unsent, report_id=digest(b"old version")),
                      replace(actual, scope=replace(self.scope, project_sha256=digest(b"wrong project"))),
                      replace(actual, scope=replace(self.scope, request_id="wrong request")),
                      replace(actual, report_id=digest(b"old version"))):
            with self.subTest(proof=wrong):
                self.assertEqual((None, "native_delivery_evidence_mismatch"),
                                 observe_delivery(report, wrong, verify=lambda _, evidence: evidence))

    def test_resume_rejects_corrupt_identity_state_or_scope(self):
        report = new_report(self.scope, self.members, self.outcomes)
        for change in ({"report_id": digest(b"wrong report")}, {"schema_version": True}, {"state": "delivered"},
                       {"state": CONFIRMED}, {"delivery_sha256": digest(b"unmatched receipt")},
                       {"outcomes": []}):
            with self.subTest(change=change):
                with self.assertRaises(TaskGraphError):
                    BatchReport.from_dict({**report.to_dict(), **change}, scope=self.scope)
        with self.assertRaises(TaskGraphError):
            BatchReport.from_dict(report.to_dict(), scope=replace(self.scope, request_id="unrelated"))

    def resume(self, report):
        body = json.dumps(report.to_dict())
        return BatchReport.from_dict(json.loads(body), scope=self.scope), body

    def visible_message(self, report):
        return VerifiedDelivery(self.scope, report.batch_id, report.report_id, "visible-message-id")
