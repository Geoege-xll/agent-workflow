"""Freeze one decision for one scope or an ordered list in the private PM plan."""

import unicodedata

from lib.harness.dispatch import (
    native_evidence, session_inception, session_integration, task_admission, user_decisions,
)
from lib.skills.confirmation_questions import batch_question_for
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
    question = (batch_question_for(pm, proposal["anchor"], digest, goals, append, version=proposal.get("question_version", 1))
                if proposal and proposal.get("native_question") and not changed else None)
    if question and question != proposal["native_question"]:
        raise TaskGraphError("native question differs from frozen proposal")
    event = native_evidence._actor(root, pm, factory.packaged_host(),
                                   expected=() if proposal else None,
                                   question=question, include_history=proposal is not None)
    if not proposal:
        result = dict(ids=ids, anchor=event["current"], digest=digest, members=members, inception_reply=reply,
                      authorization="direct", question_version=2)
        if not user_decisions.direct_ready(event, result, specs):
            result["authorization"] = "needs_inception"
        if pm.startswith("claude:"):
            if q := batch_question_for(pm, event["current"], digest, goals, append, version=result["question_version"]):
                result["native_question"] = q
        return result
    require(proposal["digest"] == digest and proposal["members"] == members, "batch scope changed")
    session_inception.check_anchor(proposal, event)
    event["decision_context"] = user_decisions.authorize(event, proposal, specs, controls=proposal.get("_controls"))
    group = dict(ids=ids, digest=digest, anchor=proposal["anchor"])
    return [dict(member, batch=group, prior_decisions={}, event=user_decisions.receipt(event), key=event["current"],
                 decision=user_decisions.seal(member, event, batch=group)) for member in members]


def _scope_keys(scope):
    return ("id:" + scope["id"], "goal:" + unicodedata.normalize("NFKC", scope["goal"]).strip().casefold())


def _scopes(proposal):
    """Keep only field hashes for comparison, even after an old batch leader is replaced."""
    members = proposal["members"] if "members" in proposal else [proposal]
    group = proposal.get("ids") or proposal.get("batch", {}).get("ids")
    for member in members:
        scope = member["scope"]
        fields = {key: task_admission._digest(value) for key, value in scope.items() if key != "revision"}
        fields["$order"] = task_admission._digest(group)
        # 业务快照排除纯执行修订；旧索引仍可读，范围发生变化时才重新提案。
        basis = {key: value for key, value in member.items() if key in (
            "project", "pm", "scope", "exception_gates", "exception_directories", "business_question",
            "solution_gates", "prototype_sha256", "prototype_dependencies", "standards_adapter_sha256")}
        fields["$snapshot"] = task_admission._digest(user_decisions.business_basis(basis))
        yield _scope_keys(scope), fields


def _remember(state, proposal):
    for keys, fields in _scopes(proposal):
        for key in keys:
            state["scope_index"][key] = dict(fields=fields, changes=proposal.get("scope_changes", []))


def _scope_changes(state, proposal):
    # Seed historical sessions from their actual private records, not PM input.
    if "scope_index" not in state or state.get("scope_index_version") != 2:
        previous_index = state.get("scope_index", {})
        state["scope_index"] = {}
        for task in [*state["history"], *state["tasks"].values()]:
            if set(task) == {"integration"} and isinstance(task["integration"], dict):
                continue
            require(isinstance(task.get("approval"), dict), "missing historical approval")
            _remember(state, task["approval"])
        for old in state["proposals"].values():
            if "group" not in old:
                _remember(state, old)
        # 旧索引中可能有已被覆盖的待决提案。其范围变化历史仍须保留。
        for key, prior in previous_index.items():
            row = state["scope_index"].setdefault(key, prior)
            row["changes"] = sorted((set(row["changes"]) | set(prior["changes"])) - {"revision"})
        state["scope_index_version"] = 2
    changed = set()
    for keys, fields in _scopes(proposal):
        for key in keys:
            old = state["scope_index"].get(key)
            if old:
                changed.update(old["changes"])
                previous = old["fields"]
                changed.update(k for k in fields.keys() | previous.keys() if k != "revision" and fields.get(k) != previous.get(k))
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
        proposal.update(scope_changes=changes, authorization="needs_inception")
        proposal.pop("native_question", None)
        # A previously approved scope is distinct from an ambiguous proposal that
        # never acquired authority. A new proposal after the former requires a
        # separate human decision even if its ID or batch grouping was changed.
        scopes = {key for keys, _ in _scopes(proposal) for key in keys}
        approved = [task["approval"] for task in [*state["history"], *state["tasks"].values()]
                    if isinstance(task.get("approval"), dict) and "scope" in task["approval"]]
        pending = [item for item in state["proposals"].values() if "group" not in item
                   and state["anchors"].get(item["anchor"]) == item["digest"]]
        if any(scopes.intersection(keys) for item in [*approved, *pending] for keys, _ in _scopes(item)):
            proposal["requires_linked_decision"] = True
    if len(names) == 1:
        old = state["tasks"].get(names[0])
        cancelled = bool(old and old["status"] == "cancelled")
        if cancelled:
            proposal["cancelled_revision"] = True
            proposal["requires_linked_decision"] = True
        plan = session_inception._plan(proposal["scope"], proposal, proposal.get("prior_decisions"))
        session_inception.register_confirmation(proposal, plan, cancelled=cancelled)
    elif any(state["tasks"].get(name, {}).get("status") == "cancelled" for name in names):
        raise TaskGraphError("cancelled scope requires a separate independent business decision")
    _remember(state, proposal)
    # Superseding a member retires the complete old proposal. Keep its anchor and
    # scope history for replay/change checks, but it is no longer a pending decision.
    previous = state["proposals"]
    leaders = {previous[name].get("group", name) for name in names if name in previous}
    for name, item in list(previous.items()):
        if item.get("group", name) in leaders:
            del previous[name]
    previous[names[0]] = proposal
    for name in names[1:]:
        state["proposals"][name] = dict(group=names[0], digest=digest, anchor=anchor)
    return proposal


def _current(state, proposal, names):
    if not proposal or "group" in proposal or names != proposal.get("ids", [proposal.get("scope", {}).get("id")]):
        return False
    reference = dict(group=names[0], digest=proposal["digest"], anchor=proposal["anchor"])
    return all(state["proposals"].get(n) == reference for n in names[1:])


def _unique_question(state, proposal):
    if sum("group" not in item for item in state["proposals"].values()) == 1:
        return True
    return state.get("focused_proposal") == [proposal["anchor"], proposal["digest"]]


def _decisions(root, pm, tasks, specs, proposal):
    if any(tasks.get(spec["id"], {}).get("status") == "cancelled" for spec in specs):
        if len(specs) != 1 or not proposal.get("cancelled_revision") or not proposal.get("independent_confirmation"):
            raise session_inception.DecisionMismatch("cancelled scope requires a fresh independent business decision")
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
            decision = _decisions(root, pm, tasks, specs, dict(old, unique_pending=_unique_question(state, old), _controls=state.get("decision_controls")))[0]
        except session_inception.DecisionMismatch:
            pass
        else:
            require(decision["key"] == proposal["anchor"], "native input changed during retry")
            return dict(old, authorization="confirmed")
    # Clarification of one among multiple pending questions may focus it without
    # consuming the currently ambiguous answer. A later native user turn must
    # decide the newly anchored question before it can admit any work.
    focus = (old and old["digest"] == proposal["digest"] and old["anchor"] != proposal["anchor"]
             and _current(state, old, names) and not _unique_question(state, old))
    result = _register(state, save, names, proposal)
    state.pop("focused_proposal", None)
    if focus:
        result.update(authorization="needs_inception", requires_linked_decision=True)
        state["focused_proposal"] = [result["anchor"], result["digest"]]
    return result


def intake(root, pm, state, action, data, save, validate_spec, consume):
    """Caller holds the PM lock and saves on success. Never consume a partial group."""
    if action == "propose":
        return _propose(root, pm, state, data, save, validate_spec)
    tasks = state["tasks"]
    batch = "ids" in data
    names = data["ids"] if batch else [data["id"]]
    require(set(data) == ({"ids"} if batch else {"id"}) and isinstance(names, list) and names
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
    decision_proposal = dict(proposal, unique_pending=_unique_question(state, proposal), _controls=state.get("decision_controls"))
    if proposal.get("scope_changes") and "requires_linked_decision" not in proposal:
        keys = {key for spec in specs for key in _scope_keys(spec)}
        if any(keys.intersection(_scope_keys(task["approval"]["scope"]))
               for task in [*tasks.values(), *state["history"]]
               if isinstance(task.get("approval"), dict) and "scope" in task["approval"]):
            decision_proposal["requires_linked_decision"] = True
    approvals = _decisions(root, pm, tasks, specs, decision_proposal)
    consume(state, approvals[0]["key"])
    if state.get("focused_proposal") == [proposal["anchor"], proposal["digest"]]:
        state.pop("focused_proposal")
    if "scope_index" in state:
        _remember(state, dict(proposal, scope_changes=[]))
    for name, spec, approval in zip(names, specs, approvals, strict=True):
        del state["proposals"][name]
        if name in tasks:
            state["history"].append(tasks[name])
        tasks[name] = dict(spec, status="queued", approval=approval, generation=0)
    return dict(ids=names, status="queued") if batch else dict(id=names[0], status="queued")
