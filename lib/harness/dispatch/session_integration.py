"""Request-level QA in the PM's private plan, with no additional write authority."""
from pathlib import Path
from copy import deepcopy

from lib.documents import document_projection
from lib.harness.dispatch import session_protected, session_workspace, task_admission
from lib.harness.qa import session_delivery
from lib.harness.task_graph.model import TaskGraphError, require


def jobs(tasks):
    for task in tasks.values():
        yield task
        if "integration" in task:
            yield task["integration"]


def _production(task):
    return (not task.get("solution_consultation") and not task.get("reverify")
            and task.get("ui") not in ("prototype_first", "prototype_only"))


def _members(tasks, task):
    if not _production(task):
        return []
    request = task.get("request_id", task["id"])
    return sorted((t for t in tasks.values() if _production(t)
                   and t.get("request_id", t["id"]) == request
                   and t["status"] != "cancelled"), key=lambda t: ("integration" not in t, t["id"] != request, t["id"]))


def mutable(tasks, task):
    require(not any(t.get("integration", {}).get("status") in {"starting", "reviewing", "stopping"}
                    for t in _members(tasks, task)), "stop active integration first")


def validate_membership(root, tasks, spec):
    """Reject competing PM projections before the first document edit can invalidate a sibling."""
    if spec.get("solution_consultation") or spec.get("reverify"):
        return
    from lib.harness.dispatch.session_inception import decision_gates
    request = spec.get("request_id", spec["id"])
    gates = decision_gates(dict(spec, task_type="writer", request_id=request))

    def reserved(t):
        paths = document_projection.paths(root, t.get("adapter", "project.yaml"),
                                          t["controlled_document_projection"])
        return {p.casefold() for p in (*paths, *t.get("document_paths", []))}

    for other in _members(tasks, spec):
        if other["id"] != spec["id"]:
            shared = decision_gates(dict(other, task_type="writer", request_id=request))
            require(all(shared[key] == gates[key] for key in shared.keys() & gates.keys()),
                    "conflicting solution decision in request")
            require(other["status"] != "documenting", "finish PM projection before adding a batch")
            require(not reserved(spec) & reserved(other), "assign each PM document to a single batch")


def _aggregate(root, pm, tasks, group, checked=None):
    from lib.harness.dispatch.session_flow import _valid
    if checked is None:
        checked = {}
    require(len(group) > 1 and all(_valid(root, pm, tasks, t, checked) for t in group),
            "all current batch reviews required")
    lead = group[0]
    scope = dict(id=lead["id"], request_id=lead.get("request_id", lead["id"]), goal="联合验收", role=lead["role"],
                 revision=lead["revision"], adapter=lead.get("adapter", "project.yaml"))
    for key in ("paths", "inputs", "commands", "qa_required_skills", "qa_supplemental_skills",
                "qa_skill_triggers", "audit_surfaces"):
        scope[key] = list(dict.fromkeys(item for t in group for item in t.get(key, [])))
    for key in ("skill_sources", "qa_skill_commands"):
        scope[key] = {}
        for t in group:
            for name, value in t.get(key, {}).items():
                require(scope[key].setdefault(name, value) == value, "incompatible joint Skill contracts")
    for t in group:
        require(t.get("adapter", "project.yaml") == scope["adapter"], "inconsistent project adapters")
        for path in [t.get("prototype"), *session_protected.inputs(t)]:
            if path and path not in scope["inputs"]:
                scope["inputs"].append(path)
    if "integration" not in scope["audit_surfaces"]:
        scope["audit_surfaces"].append("integration")
    scope["members"] = [dict(scope=t["approval"]["scope"], generation=t["generation"],
                             approval=t["approval"]["digest"], review=t["review"]["sha256"],
                             repositories=t["delivery"]["repositories"]) for t in group]
    frozen = session_delivery.freeze(root, scope)
    digest = task_admission._digest([scope, frozen])
    return dict(scope, approval=dict(scope=scope, digest=digest), delivery=frozen)


def verify(root, pm, tasks, job, checked=None):
    expected = _aggregate(root, pm, tasks, _members(tasks, job), checked)
    require(all(job.get(k) == v for k, v in expected.items()), "integration scope changed")


def require_current(root, pm, tasks, task, checked=None):
    group = _members(tasks, task)
    if len(group) < 2:
        return
    job = group[0].get("integration", {})
    require(job.get("status") == "accepted", "joint independent review required")
    verify(root, pm, tasks, job, checked)
    session_delivery.validate_runs(root, job, job["receipt"], "reviewer")
    require(job["sha256"] == task_admission._digest([job["approval"]["digest"], job["receipt"]]),
            "invalid integration receipt")


def can_retry_review(tasks, task):
    """The same structural gates serve status hints and actual retry."""
    binding = task.get("binding", {})
    return bool(task["status"] == "failed" and _production(task)
                and task.get("review_issue") != "implementation_defect"
                and binding.get("kind") == "reviewer"
                and binding.get("agent") == task.get("reviewer") != task.get("writer")
                and task.get("writer") and task.get("delivery")
                and not task.get("reviewer_runtime", {}).get("native_stop_pending")
                and not task.get("guard") and not task.get("prototype_evidence")
                and not task.get("prototype_stage") and not task.get("members") and not task.get("integration")
                and not any(t.get("integration") or t["status"] in {"documenting", "closed"}
                            or t.get("pending_projection") or t.get("projection") for t in _members(tasks, task)))


def failed(tasks, task):
    group = _members(tasks, task)
    return len(group) > 1 and group[0].get("integration", {}).get("status") == "failed"


def _summary(root, pm, tasks, task, checked=None, *, recheck=False):
    group = _members(tasks, task)
    if len(group) < 2:
        return
    job = group[0].get("integration", {})
    phase = job.get("status", "required")
    info = dict(lead=group[0]["id"], members=[t["id"] for t in group], status=phase)
    if phase in {"starting", "reviewing", "stopping"}:
        info["binding"] = job["binding"]
    elif phase == "accepted" and not recheck and all(t["status"] == "closed" for t in group):
        info["sha256"] = job["sha256"]
    elif phase == "accepted":
        try:
            require_current(root, pm, tasks, task, checked)
            info["sha256"] = job["sha256"]
        except (TaskGraphError, KeyError, OSError):
            info["status"] = "recheck_required"
    if phase in {"failed", "stopping"} and job.get("review_issue"):
        info["review_issue"] = job["review_issue"]
    if job.get("resource_pending"):
        info.update(resource_pending=True, recorded_status=job["after_stop"], marker=job["binding"]["marker"],
                    next_action=dict(action="integrate", data=dict(id=group[0]["id"], phase="stop")))
    if phase == "stopping" and job.get("reviewer_runtime", {}).get("native_stop_pending"):
        info["verdict"] = "FAIL"
        info["next_action"] = dict(action="integrate", data=dict(id=group[0]["id"], phase="stop"))
    if phase == "abandoned" or phase == "failed" and (not job.get("review_issue")
            or job.get("reviewer_runtime", {}).get("finding") == ""):
        info["next_action"] = dict(action="integrate", data=dict(id=group[0]["id"], phase="start"))
    return info


def describe(root, pm, tasks, task, row, summaries, checked=None, *, recheck=False):
    if not _production(task):
        return
    request = task.get("request_id", task["id"])
    if request not in summaries:
        summaries[request] = _summary(root, pm, tasks, task, checked, recheck=recheck)
    if info := summaries[request]:
        row["integration"] = info


def transition(root, pm, state, lead, data, save):
    data = deepcopy(data)
    from lib.harness.dispatch import session_flow as flow
    tasks = state["tasks"]
    group = _members(tasks, lead)
    phase = data["phase"]
    require(len(group) > 1 and group[0] is lead, "use request lead for joint review")
    if phase == "start":
        mutable(tasks, lead)
        for member in group:
            flow.session_inception.verify_current_decision(root, pm, member, tasks, controls=state.get("decision_controls"))
        job = _aggregate(root, pm, tasks, group)
        prior = lead.get("integration")
        if prior:
            try:
                require_current(root, pm, tasks, lead)
            except (TaskGraphError, KeyError, OSError):
                pass  # Missing or stale independent evidence must be obtainable again.
            else:
                raise TaskGraphError("current integration already passed")
        job.update(status="awaiting_qa")
        launch = flow._start(root, pm, state, job, data, save)
        if prior:
            state["history"].append(dict(integration=prior))
        lead["integration"] = job
        return launch
    job = lead.get("integration", {})
    binding = job.get("binding")
    require(binding and (job["status"] in {"starting", "reviewing"} or
                         phase == "stop" and job["status"] == "stopping"), "no active joint review")
    if phase == "abandon":
        flow._abandon_reservation(root, pm, state, job, data)
    elif phase == "stop":
        require(job["status"] in {"reviewing", "stopping"}, "no bound reviewer")
        flow._finish_stop(root, pm, state, job, save, data)
        return dict(id=lead["id"], status=job["status"])
    else:
        if phase == "bind":
            verify(root, pm, tasks, job)
            return flow._bind(root, pm, state, job, data, save)
        require(phase == "review" and job["status"] == "reviewing", "invalid joint review")
        verdict = flow._review_verdict(data)
        if binding.get("shared_workspace"):
            flow._check_resources(root, job)
        passed = verdict == "PASS"
        if passed:
            verify(root, pm, tasks, job)
            flow.verify_review_originals(root, pm, tasks, job)
        else:
            require(job["approval"]["digest"] == task_admission._digest([job["approval"]["scope"], job["delivery"]]),
                    "invalid original integration scope")
        runtime = flow._observe_result(root, pm, job, verdict, data)
        if passed:
            data["runs"] = session_delivery.ordered_runs(job["commands"], data.get("runs"))
            flow._audit_review(job, runtime, data["runs"])
            session_workspace.verify(Path(binding["workspace"]), job, job["isolation"], readonly=True)
            session_workspace.unchanged(root, job, job["isolation"])
            data["runs"] = session_delivery.validate_runs(root, job, data, "reviewer")
            session_delivery.independent_runs(root, data["runs"],
                [run for t in group for key in ("delivery", "review") for run in t[key]["runs"]])
            receipt = dict(runs=data["runs"], reviewer=job["reviewer"], runtime=runtime)
            job.update(status="accepted", receipt=receipt,
                       sha256=task_admission._digest([job["approval"]["digest"], receipt]))
            flow._release_result(root, pm, state, job, runtime, status="reviewing", data=data)
            return dict(id=lead["id"], status=job["status"], review=job["sha256"], runtime=runtime)
        flow._record_rejection(root, pm, state, job, runtime, data)
    result = dict(id=lead["id"], status=job["status"])
    if phase == "review":
        result["verdict"] = "FAIL"
    if job.get("review_issue"):
        result["review_issue"] = job["review_issue"]
    return result
