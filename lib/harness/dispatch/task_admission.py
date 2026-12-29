"""Scope and evidence identifiers shared by PM intake and execution receipts."""

from lib.harness.task_graph.records import json_digest as _digest
from lib.runtime.contracts import Fault, require


def decision_key(decision, scope, kind):
    """One instruction may cover multiple scopes. Relabelling its outcome cannot renew it."""
    require(isinstance(decision, dict) and set(decision) in (
        {"source", "scope", "outcome", "kind", "quote"},
        {"source", "scope", "outcome", "kind", "reference"}),
        "record decision.source, scope, outcome, kind and either quote or reference",
        code=Fault.AUTHORIZATION)
    source = decision["source"]
    evidence = decision.get("quote", decision.get("reference"))
    require(isinstance(source, str) and source and source.strip() == source
            and isinstance(evidence, str) and evidence.strip()
            and ("reference" not in decision or evidence == evidence.strip())
            and decision["scope"] == scope and decision["kind"] == kind
            and decision["outcome"] in ("approve", "refuse", "withdraw"),
            "missing user evidence, wrong decision kind or scope", code=Fault.AUTHORIZATION)
    return _digest(["user_decision", scope, source, decision.get("reference")])
