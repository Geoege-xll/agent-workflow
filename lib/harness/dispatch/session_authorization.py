"""Freeze one decision for one scope or an ordered list in the private PM plan."""

import unicodedata

from lib.harness.dispatch import (
    native_evidence, session_inception, session_integration, task_admission,
)
from lib.harness.dispatch.session_authorization_question import batch_question_for
from lib.harness.task_graph.model import TaskGraphError, require
from lib.hosts import factory


def _ordinary(spec):
    # One batch cannot turn a prototype, an audit or a special gate into production.
    return (spec.get("ui", "none") == "none"
            and not any(spec.get(field) for field in (
                "reverify", "solution_consultation", "solution_decisions", "standards_exceptions",
                "skill_sources", "additional_business_confirmation", "drafts"))
            and spec.get("output_contracts", [spec["goal"]]) == [spec["goal"]])


def _batch(root, pm, tasks, specs, proposal=None):
    ids = [s["id"] for s in specs]
    goals = [s["goal"] for s in specs]
    append = bool(specs[0].get("append"))
    require(len(set(ids)) == len(specs) == len(set(goals)), "duplicate task or goal in proposal")
    require(all(_ordinary(s) and bool(s.get("append")) == append for s in specs),
            "use separate proposals for different decisions, reviews or exceptions")
    # Check sibling projections, existing approvals and current rules before any
    # member becomes visible. Dependencies must already exist in this PM session.
    siblings = dict(tasks)
    members = []
    for spec in specs:
        session_integration.validate_membership(root, siblings, spec)
        snapshot = session_inception._snapshot(root, pm, spec)
        siblings[spec["id"]] = dict(spec, status="queued", approval=snapshot)
        members.append(snapshot)
    digest = task_admission._digest([m["digest"] for m in members])
    verb = "追加" if append else "立项"
    reply = "确认全部" + verb
    changed = proposal and proposal.get("scope_changes")
    question = (batch_question_for(pm, proposal["anchor"], digest, goals, append)
                if proposal and proposal.get("native_question") and not changed else None)
    if question and question != proposal["native_question"]:
        raise TaskGraphError("native question differs from frozen proposal")
    event = native_evidence._actor(root, pm, factory.packaged_host(),
                                   expected=() if proposal else None,
                                   question=question)
    if not proposal:
        result = dict(ids=ids, anchor=event["current"], digest=digest, members=members, inception_reply=reply,
                      authorization="direct")
        if pm.startswith("claude:"):
            if q := batch_question_for(pm, event["current"], digest, goals, append):
                result["native_question"] = q
        return result
    require(proposal["digest"] == digest and proposal["members"] == members, "batch scope changed")
    session_inception.check_anchor(proposal, event)
    group = dict(ids=ids, digest=digest, anchor=proposal["anchor"])
    return [dict(member, batch=group, prior_decisions={}, event=event, key=event["current"])
            for member in members]


def _scope_keys(scope):
    return ("id:" + scope["id"], "goal:" + unicodedata.normalize("NFKC", scope["goal"]).strip().casefold())


def _scopes(proposal):
    """Keep only field hashes for comparison, even after an old batch leader is replaced."""
    members = proposal["members"] if "members" in proposal else [proposal]
    group = proposal.get("ids") or proposal.get("batch", {}).get("ids")
    for member in members:
        scope = member["scope"]
        fields = {key: task_admission._digest(value) for key, value in scope.items()}
        fields["$order"] = task_admission._digest(group)
        fields["$snapshot"] = member["digest"]
        yield _scope_keys(scope), fields


def _remember(state, proposal):
    for keys, fields in _scopes(proposal):
        for key in keys:
            state["scope_index"][key] = dict(fields=fields, changes=proposal.get("scope_changes", []))


def _scope_changes(state, proposal):
    # Seed historical sessions from their actual private records, not PM input.
    if "scope_index" not in state:
        state["scope_index"] = {}
        for task in [*state["history"], *state["tasks"].values()]:
            if set(task) == {"integration"} and isinstance(task["integration"], dict):
                continue
            require(isinstance(task.get("approval"), dict), "missing historical approval")
            _remember(state, task["approval"])
        for old in state["proposals"].values():
            if "group" not in old:
                _remember(state, old)
    changed = set()
    for keys, fields in _scopes(proposal):
        for key in keys:
            old = state["scope_index"].get(key)
            if old:
                changed.update(old["changes"])
                previous = old["fields"]
                changed.update(k for k in fields.keys() | previous.keys() if fields.get(k) != previous.get(k))
    if len(changed) > 1:
        changed.discard("$snapshot")
    return sorted(changed)


def _register(state, save, names, proposal):
    anchor, digest = proposal["anchor"], proposal["digest"]
    if state["anchors"].setdefault(anchor, digest) != digest:
        state["anchors"][anchor] = None
        save()
        raise TaskGraphError("ambiguous proposal for this user turn; clarify the affected scope")
    if changes := _scope_changes(state, proposal):
        proposal.update(scope_changes=changes)
        proposal.pop("native_question", None)
        old = state["tasks"].get(names[0])
        if (len(names) == 1 and old and old["status"] == "cancelled"
                and old["revision"] + 1 == proposal["scope"]["revision"]):
            proposal["cancelled_revision"] = True
    _remember(state, proposal)
    state["proposals"][names[0]] = proposal
    for name in names[1:]:
        state["proposals"][name] = dict(group=names[0], digest=digest, anchor=anchor)
    return proposal


def _current(state, proposal, names):
    if not proposal or "group" in proposal or names != proposal.get("ids", [proposal.get("scope", {}).get("id")]):
        return False
    reference = dict(group=names[0], digest=proposal["digest"], anchor=proposal["anchor"])
    return all(state["proposals"].get(n) == reference for n in names[1:])


def _decisions(root, pm, tasks, specs, proposal):
    if len(specs) > 1:
        return _batch(root, pm, tasks, specs, proposal)
    return [session_inception.authorize(root, pm, specs[0], proposal, tasks)]


def _propose(root, pm, state, data, save, validate_spec):
    tasks = state["tasks"]
    batch = "tasks" in data
    if batch:
        require(set(data) == {"tasks"} and isinstance(data["tasks"], list) and 2 <= len(data["tasks"]) <= 64,
                "expected an ordered list of 2 to 64 tasks")
        specs = [validate_spec(s) for s in data["tasks"]]
        names = [s["id"] for s in specs]
        proposal = _batch(root, pm, tasks, specs)
    else:
        require(isinstance(data.get("task"), dict) and not data.keys() - {"task", "id"},
                'session-propose expects {"task": SPEC}. Put all fields inside the task object, '
                'never a string. For a Writer include id, revision, goal, solution, acceptance, paths, '
                'commands and controlled_document_projection. See runtime-records.md#inception-and-dispatch.')
        spec = validate_spec(data["task"])
        specs = [spec]
        names = [spec["id"]]
        proposal = session_inception.propose(root, pm, spec, tasks)
    old = state["proposals"].get(names[0])
    # A transport retry may repeat propose after a valid answer. Never overwrite
    # that original anchor. Re-read the actual answer, including all special gates.
    if (old and old["anchor"] != proposal["anchor"] and old["digest"] == proposal["digest"]
            and state["anchors"].get(old["anchor"]) == old["digest"]
            and _current(state, old, names)
            and proposal["anchor"] not in state.get("consumed", [])):
        try:
            decision = _decisions(root, pm, tasks, specs, dict(old, unique_pending=len(state["proposals"]) == 1))[0]
        except session_inception.DecisionMismatch:
            pass
        else:
            require(decision["key"] == proposal["anchor"], "native input changed during retry")
            return dict(old, authorization="confirmed")
    return _register(state, save, names, proposal)


def intake(root, pm, state, action, data, save, validate_spec, consume):
    """Caller holds the PM lock and saves on success. Never consume a partial group."""
    if action == "propose":
        return _propose(root, pm, state, data, save, validate_spec)
    tasks = state["tasks"]
    batch = "ids" in data
    names = data["ids"] if batch else [data["id"]]
    require((not batch or set(data) == {"ids"}) and isinstance(names, list) and names
            and all(isinstance(n, str) and n in state["proposals"] for n in names),
            "missing pending proposal; check this PM's current tasks before retrying")
    proposal = state["proposals"][names[0]]
    require(batch == ("members" in proposal) and _current(state, proposal, names),
            "use the original ordered task list; partial or superseded proposal")
    require(state["anchors"][proposal["anchor"]] == proposal["digest"], "ambiguous user proposal")
    specs = [s["scope"] for s in proposal["members"]] if batch else [proposal["scope"]]
    for spec in specs:
        session_integration.validate_membership(root, tasks, spec)
        session_integration.mutable(tasks, spec)
        old = tasks.get(spec["id"])
        if old:
            session_integration.mutable(tasks, old)
            require(old["status"] in {"closed", "consulted", "reverified", "cancelled", "paused", "failed"}
                    and not old.get("guard") and old["revision"] + 1 == spec["revision"],
                    "previous execution has not stopped or revision changed")
    approvals = _decisions(root, pm, tasks, specs, dict(proposal, unique_pending=len(state["proposals"]) == 1))
    consume(state, approvals[0]["key"])
    if "scope_index" in state:
        _remember(state, dict(proposal, scope_changes=[]))
    for name, spec, approval in zip(names, specs, approvals, strict=True):
        del state["proposals"][name]
        if name in tasks:
            state["history"].append(tasks[name])
        tasks[name] = dict(spec, status="queued", approval=approval, generation=0)
    return dict(ids=names, status="queued") if batch else dict(id=names[0], status="queued")
