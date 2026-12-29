"""Scope and evidence identifiers shared by PM intake and execution receipts."""

from lib.harness.task_graph.records import json_digest as _digest
from lib.runtime.contracts import Fault, require


def decision_key(decision, scope, kind, *, recorded=None):
    """One instruction may cover multiple scopes. Relabelling its outcome cannot renew it."""
    require(isinstance(decision, dict) and set(decision) in (
        {"source", "scope", "outcome", "kind", "quote"},
        {"source", "scope", "outcome", "kind", "reference"}),
        "explicit decision required. Supply decision.source, scope, outcome, kind and either quote or reference",
        code=Fault.AUTHORIZATION)
    source = decision["source"]
    evidence = decision.get("quote", decision.get("reference"))
    require(isinstance(source, str) and source and source.strip() == source
            and isinstance(evidence, str) and evidence.strip()
            and ("reference" not in decision or evidence == evidence.strip())
            and decision["scope"] == scope and decision["kind"] == kind
            and decision["outcome"] in ("approve", "refuse", "withdraw"),
            "missing user evidence, wrong decision kind or scope", code=Fault.AUTHORIZATION)
    # The old quote form already encoded this identity. Retain its digest so
    # in-flight plans need no migration. A historical reference key is valid
    # only when verifying that exact sealed receipt, never for new decisions.
    if recorded is not None and "reference" in decision:
        legacy = _digest(["user_decision", scope, source, decision["reference"]])
        if recorded == legacy:
            return legacy
    return _digest(["user_decision", scope, source, None])


def require_current_source(controls, names, decision):
    """The source belongs to the affected work, not to a quote format or a live viewer."""
    names = set(names)
    for row in (controls or {}).values():
        if row.get("action") not in ("refuse", "withdraw"):
            continue
        prior = row.get("decision", {})
        # Proposal denials concern the ordered task ids. Visual denials
        # concern one reviewed task, independently of the service instance.
        targets = (row.get("task"),) if decision["kind"] == "visual" else row.get("ids", ())
        if not names.isdisjoint(targets) or prior.get("scope") == decision["scope"]:
            require(prior.get("source") != decision["source"],
                    "refused or withdrawn source requires a new decision", code=Fault.AUTHORIZATION)


def consume(state, names, decision, key):
    require_current_source(state.get("decision_controls"), names, decision)
    require(key not in state["consumed"], "user instruction already applied", code=Fault.AUTHORIZATION)
    state["consumed"].append(key)
