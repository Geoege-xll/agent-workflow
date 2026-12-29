"""Register explicit PM decisions for private, frozen single or ordered proposals."""

from itertools import chain

from lib.harness.dispatch import (
    native_evidence, session_inception, session_integration, task_admission, user_decisions,
)
from lib.runtime.contracts import Fault, require
from lib.hosts import factory


def _ordinary(spec):
    return (spec.get("ui", "none") == "none"
            and not any(spec.get(field) for field in (
                "reverify", "solution_consultation", "solution_decisions", "standards_exceptions",
                "skill_sources", "additional_business_confirmation", "drafts"))
            and spec.get("output_contracts", [spec["goal"]]) == [spec["goal"]])


def _batch(root, pm, tasks, specs):
    ids = [s["id"] for s in specs]
    append = bool(specs[0].get("append"))
    require(len(set(ids)) == len(specs) == len({s["goal"] for s in specs}), "duplicate task or goal in proposal")
    require(all(_ordinary(s) and bool(s.get("append")) == append for s in specs)
            and not user_decisions.high_impact(specs),
            "use separate proposals for different decisions, high impact, reviews or exceptions")
    siblings = dict(tasks)
    members = []
    for spec in specs:
        session_integration.validate_membership(root, siblings, spec)
        session_inception.validate_document_contract(root, spec)
        snapshot = session_inception._snapshot(root, pm, spec)
        siblings[spec["id"]] = dict(spec, status="queued", approval=snapshot)
        members.append(snapshot)
    return dict(ids=ids, digest=task_admission._digest([m["digest"] for m in members]),
                members=members, decision_kind="ordinary")


def _cancelled_sources(state, names):
    """History also contains joint reviews, which have no task-level approval."""
    for old in chain(state["tasks"].values(), state["history"]):
        if old.get("status") == "cancelled" and old.get("id") in names:
            approval = old["approval"]
            event = approval["event"]
            decision = event.get("decision_context", {}).get("decision")
            yield decision["source"] if decision else approval["pm"] + "#" + event["current"]


def _propose(root, pm, state, data, validate_spec):
    tasks = state["tasks"]
    if "tasks" in data:
        require(set(data) == {"tasks"} and isinstance(data["tasks"], list) and 2 <= len(data["tasks"]) <= 64,
                "expected an ordered list of 2 to 64 tasks")
        proposal = _batch(root, pm, tasks, [validate_spec(s) for s in data["tasks"]])
        names = proposal["ids"]
    else:
        require(isinstance(data.get("task"), dict) and not data.keys() - {"task", "id"},
                'session-propose expects {"task": SPEC}. Put all fields inside the task object.')
        spec = validate_spec(data["task"])
        names = [spec["id"]]
        proposal = session_inception.propose(root, pm, spec, tasks)

    # A replacement invalidates the ordered decision, not the deferred work.
    # Preserve each unselected member's original snapshot. It will be checked
    # against the current project on authorization, like any single proposal.
    pending = state["proposals"]
    leaders = {pending[n].get("group", n) for n in names if n in pending}
    for leader in leaders:
        for member in pending[leader].get("members", ()):
            spec = member["scope"]
            if spec["id"] not in names:
                pending[spec["id"]] = dict(member, prior_decisions={}, decision_kind=user_decisions.kind([spec]))
    pending[names[0]] = proposal
    for name in names[1:]:
        pending[name] = dict(group=names[0], digest=proposal["digest"])
    return proposal


def _pending(state, data):
    batch = "ids" in data
    names = data["ids"] if batch else [data.get("id")]
    fields = {"ids", "decision"} if batch else {"id", "decision", "architecture_decision"}
    pending = state["proposals"]
    require(not data.keys() - fields and isinstance(names, list) and names
            and all(isinstance(n, str) and n in pending for n in names),
            "missing pending proposal; check this PM's current tasks before retrying")
    proposal = pending[names[0]]
    require("group" not in proposal and batch == ("members" in proposal)
            and names == proposal.get("ids", [proposal.get("scope", {}).get("id")])
            and all(pending[n].get("group") == names[0] and pending[n]["digest"] == proposal["digest"]
                    for n in names[1:]), "use the original ordered task list; partial or superseded proposal")
    return names, proposal


def intake(root, pm, state, action, data, validate_spec):
    """Caller holds the private plan lock and commits the entire change once."""
    native_evidence._check_actor(root, pm, factory.packaged_host())
    if action == "propose":
        return _propose(root, pm, state, data, validate_spec)
    require(action == "authorize", "unknown intake operation")
    tasks = state["tasks"]
    names, proposal = _pending(state, data)
    specs = [s["scope"] for s in proposal.get("members", [proposal])]
    decision = data.get("decision")
    key = task_admission.decision_key(decision, proposal["digest"], user_decisions.kind(specs))
    if decision["outcome"] != "approve":
        task_admission.consume(state, names, decision, key)
        state.setdefault("decision_controls", {})[key] = dict(
            ids=names, action=decision["outcome"], actor=pm, decision=decision)
        for name in names:
            del state["proposals"][name]
        return dict(ids=names, status=decision["outcome"])
    require(decision["source"] not in _cancelled_sources(state, names),
            "cancelled source requires a new decision", code=Fault.AUTHORIZATION)

    for spec in specs:
        session_integration.validate_membership(root, tasks, spec)
        session_integration.mutable(tasks, spec)
        old = tasks.get(spec["id"])
        if old:
            session_integration.mutable(tasks, old)
            require(old["status"] in {"closed", "consulted", "reverified", "cancelled", "paused", "failed"}
                    and not old.get("guard") and old["revision"] + 1 == spec["revision"],
                    "previous execution has not stopped or revision changed")
    if "members" in proposal:
        current = _batch(root, pm, tasks, specs)
        require(current["digest"] == proposal["digest"] and current["members"] == proposal["members"],
                "batch scope changed")
        event = user_decisions.register(pm, current, decision)
        group = dict(ids=names, digest=proposal["digest"])
        approvals = [dict(member, batch=group, prior_decisions={}, event=event, key=event["current"],
                          decision=user_decisions.seal(member, event, batch=group)) for member in current["members"]]
    else:
        approvals = [session_inception.authorize(root, pm, specs[0], proposal, tasks, decision=decision,
                                                 document_decision=data.get("architecture_decision"))]
    task_admission.consume(state, names, decision, key)
    for name, spec, approval in zip(names, specs, approvals, strict=True):
        del state["proposals"][name]
        if name in tasks:
            state["history"].append(tasks[name])
        tasks[name] = dict(spec, status="queued", approval=approval, generation=0)
    return dict(ids=names, status="queued") if "members" in proposal else dict(id=names[0], status="queued")
