"""Pure identities and delivery transitions for reports owned by the registered PM pool."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, replace
import json

from lib.harness.dispatch.continuation import validate_reference
from lib.harness.settlement.result import SHA
from lib.harness.task_graph.model import TaskGraphError, delivery_complete
from lib.harness.task_graph.records import digest


PENDING = "pending"
ATTEMPTED = "attempted"
CONFIRMED = "confirmed"
_SCHEMA_VERSION = 1
_OUTCOME_KINDS = ("accepted", "blocked", "failed", "withdrawn")


def _fingerprint(kind: str, value: object) -> str:
    return digest(json.dumps([kind, _SCHEMA_VERSION, value], sort_keys=True,
                             separators=(",", ":")).encode("ascii"))


def _require_sha(value: object, label: str) -> None:
    if not isinstance(value, str) or not SHA.fullmatch(value):
        raise TaskGraphError(f"{label} requires a lowercase SHA256")


def _require_id(value: object, label: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise TaskGraphError(f"{label} requires a non-empty ID")


def _validate_outcome(member: object, revision: object, kind: object) -> None:
    if not isinstance(member, BatchMember) or kind not in _OUTCOME_KINDS:
        raise TaskGraphError("invalid report outcome member or kind")
    if revision is not None and (type(revision) is not int or revision < 1):
        raise TaskGraphError("report outcome revision must be positive or absent")


@dataclass(frozen=True)
class ReportScope:
    """The checked physical project identity, PM pool identity and logical request ID."""

    project_sha256: str
    pm_sha256: str
    request_id: str

    def __post_init__(self) -> None:
        _require_sha(self.project_sha256, "report project identity")
        _require_sha(self.pm_sha256, "report PM identity")
        _require_id(self.request_id, "report request")


@dataclass(frozen=True, order=True)
class BatchMember:
    """A registered task keyed by its stable original binding, independent of graph bytes."""

    record_sha256: str
    task_id: str

    def __post_init__(self) -> None:
        _require_sha(self.record_sha256, "report original identity")
        _require_id(self.task_id, "report task")


@dataclass(frozen=True)
class BatchOutcome:
    """The pool's verified current outcome, using the fingerprint of its accepted evidence."""

    member: BatchMember
    revision: int | None
    agent_ref: dict[str, str] | None
    kind: str
    evidence_sha256: str

    def __post_init__(self) -> None:
        _validate_outcome(self.member, self.revision, self.kind)
        _require_sha(self.evidence_sha256, "accepted outcome evidence")
        if self.kind == "accepted" or self.agent_ref is not None:
            validate_reference(self.agent_ref)


def outcome_from_task(member: BatchMember, task: dict, *, qa_required: bool,
                      qa_acceptance: dict | None) -> BatchOutcome | None:
    """Project a registered task's adjudicated outcome, independent of host retirement."""
    state = task["state"]
    reference = task.get("agent_ref")
    from lib.harness.qa.batches import completed
    if delivery_complete(task["task_type"], state) or completed(task) and qa_acceptance is not None:
        if reference is None or qa_required and qa_acceptance is None:
            return None
        kind = "accepted"
    elif state in {"FAILED", "BLOCKED", "WITHDRAWN"}:
        kind = state.lower()
    else:
        return None
    fields = ("acceptance_evidence", "revision_result", "withdrawal", "qa_failed_pack_fingerprint", "qa_batch_receipts")
    evidence = {field: task[field] for field in fields if field in task}
    evidence["state"] = state
    if kind == "accepted" and qa_acceptance is not None:
        evidence["qa_acceptance"] = qa_acceptance
    return BatchOutcome(member, task.get("task_revision"), reference, kind, _fingerprint("task-evidence", evidence))


@dataclass(frozen=True)
class RecordedOutcome:
    member: BatchMember
    revision: int | None
    kind: str
    outcome_sha256: str

    def __post_init__(self) -> None:
        _validate_outcome(self.member, self.revision, self.kind)
        _require_sha(self.outcome_sha256, "report outcome identity")


@dataclass(frozen=True)
class BatchReport:
    scope: ReportScope
    outcomes: tuple[RecordedOutcome, ...]
    state: str = PENDING
    delivery_sha256: str | None = None

    def __post_init__(self) -> None:
        if (not isinstance(self.scope, ReportScope) or not isinstance(self.outcomes, tuple) or not self.outcomes
                or any(not isinstance(outcome, RecordedOutcome) for outcome in self.outcomes)):
            raise TaskGraphError("report requires a scope and verified outcome records")
        members = tuple(outcome.member for outcome in self.outcomes)
        if tuple(sorted(set(members))) != members:
            raise TaskGraphError("report requires unique, ordered outcome members")
        if self.state == CONFIRMED:
            _require_sha(self.delivery_sha256, "confirmed report delivery")
        elif self.state not in (PENDING, ATTEMPTED) or self.delivery_sha256 is not None:
            raise TaskGraphError("invalid report delivery state")

    @property
    def batch_id(self) -> str:
        return _fingerprint("pm-batch", [asdict(self.scope), [asdict(item.member) for item in self.outcomes]])

    @property
    def report_id(self) -> str:
        return _fingerprint("pm-batch-report", [self.batch_id, [asdict(item) for item in self.outcomes]])

    def to_dict(self) -> dict:
        """Return the minimized JSON record for the existing private pool authority."""
        return {"schema_version": _SCHEMA_VERSION, "scope": asdict(self.scope),
                "outcomes": [asdict(item) for item in self.outcomes], "state": self.state,
                "delivery_sha256": self.delivery_sha256, "batch_id": self.batch_id, "report_id": self.report_id}

    @classmethod
    def from_dict(cls, value: object, *, scope: ReportScope) -> BatchReport:
        """Read a record from the owning pool; reject corruption or a different scope."""
        if (not isinstance(value, dict) or set(value) != {
                "schema_version", "scope", "outcomes", "state", "delivery_sha256", "batch_id", "report_id"}
                or type(value["schema_version"]) is not int or value["schema_version"] != _SCHEMA_VERSION
                or not isinstance(scope, ReportScope) or value["scope"] != asdict(scope)
                or not isinstance(value["outcomes"], list)):
            raise TaskGraphError("invalid batch report record or scope")
        outcomes = []
        for item in value["outcomes"]:
            if not isinstance(item, dict) or set(item) != {"member", "revision", "kind", "outcome_sha256"}:
                raise TaskGraphError("invalid batch report outcome record")
            member = item["member"]
            if not isinstance(member, dict) or set(member) != {"record_sha256", "task_id"}:
                raise TaskGraphError("invalid batch report member record")
            outcomes.append(RecordedOutcome(BatchMember(**member), item["revision"], item["kind"], item["outcome_sha256"]))
        report = cls(scope, tuple(outcomes), value["state"], value["delivery_sha256"])
        if report.batch_id != value["batch_id"] or report.report_id != value["report_id"]:
            raise TaskGraphError("batch report identity does not match its record")
        return report


def new_report(scope: ReportScope, members: Iterable[BatchMember], outcomes: Iterable[BatchOutcome]) -> BatchReport:
    """Construct a pending report for exact frozen members and their current verified outcomes.

    The pool resolves originals, picks reportable outcomes and retains existing state on a
    duplicate report ID. Incomplete membership and duplicate or mismatched outcomes are errors.
    """
    members = tuple(members)
    if not members or any(not isinstance(member, BatchMember) for member in members) or len(set(members)) != len(members):
        raise TaskGraphError("report requires distinct frozen batch members")
    recorded = {}
    for outcome in outcomes:
        if not isinstance(outcome, BatchOutcome) or outcome.member in recorded:
            raise TaskGraphError("report requires one verified outcome per frozen member")
        recorded[outcome.member] = recorded_outcome(outcome)
    if recorded.keys() != set(members):
        raise TaskGraphError("report outcomes do not match the frozen batch members")
    return BatchReport(scope, tuple(recorded[member] for member in sorted(members)))


def recorded_outcome(outcome: BatchOutcome) -> RecordedOutcome:
    # 只保留验收材料和已绑定实例的身份摘要。原件更新、退休及其正文不参与标识。
    return RecordedOutcome(outcome.member, outcome.revision, outcome.kind,
                           _fingerprint("pm-batch-outcome", asdict(outcome)))


def observation_fingerprint(scope: ReportScope, result: dict) -> str:
    """Bind a minimized observation to the owning project, PM and request."""
    return _fingerprint("pm-batch-observation", [asdict(scope), result])


def mark_attempted(report: BatchReport) -> BatchReport:
    """Mark an actual publication attempt whose user-visible result is still unknown."""
    return replace(report, state=ATTEMPTED) if report.state == PENDING else report


@dataclass(frozen=True)
class VerifiedDelivery:
    """An owning host adapter's verified observation of an actual visible assistant message."""

    scope: ReportScope
    batch_id: str
    report_id: str
    message_id: str


@dataclass(frozen=True)
class VerifiedNotSent:
    """A host observation that publication for the exact version did not occur."""

    scope: ReportScope
    batch_id: str
    report_id: str


DeliveryVerifier = Callable[[BatchReport, object], VerifiedDelivery | VerifiedNotSent | None]


def _matching_observation(report: BatchReport, observed: object) -> bool:
    return (isinstance(observed, (VerifiedDelivery, VerifiedNotSent))
            and observed.scope == report.scope and observed.batch_id == report.batch_id
            and observed.report_id == report.report_id
            and (isinstance(observed, VerifiedNotSent)
                 or isinstance(observed.message_id, str) and bool(observed.message_id.strip())))


def observe_delivery(report: BatchReport, evidence: object, *,
                     verify: DeliveryVerifier) -> tuple[VerifiedDelivery | VerifiedNotSent | None, str | None]:
    """Only trusted host code can attest visibility or positively verify no publication."""
    observed = verify(report, evidence)
    if observed is None:
        return None, "native_delivery_unverified"
    if not _matching_observation(report, observed):
        return None, "native_delivery_evidence_mismatch"
    return observed, None


def reconcile_delivery(report: BatchReport, evidence: object, *, verify: DeliveryVerifier | None = None) -> BatchReport:
    """Confirm visible delivery through the host verifier, leaving unknown or unsent reports intact."""
    if report.state == CONFIRMED or verify is None:
        return report
    observed, _ = observe_delivery(report, evidence, verify=verify)
    if not isinstance(observed, VerifiedDelivery):
        return report
    return confirmed_delivery(report, observed)


def confirmed_delivery(report: BatchReport, observed: VerifiedDelivery) -> BatchReport:
    """Apply a matching visible observation already verified by the owning host."""
    if report.state == CONFIRMED or not isinstance(observed, VerifiedDelivery) or not _matching_observation(report, observed):
        return report
    return replace(report, state=CONFIRMED,
                   delivery_sha256=_fingerprint("pm-batch-visible-delivery", [report.report_id, observed.message_id]))
