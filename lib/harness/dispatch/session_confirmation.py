"""Task-specific business decisions and visual acceptance from real PM user turns."""
from lib.harness.dispatch import native_evidence, task_admission
from lib.harness.task_graph.model import TaskGraphError
from lib.hosts import factory


def _concrete(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value.strip().lower() not in {
        "none", "tbd", "unknown", "n/a", "null", "[]", "{}", "待定"}


def _entries(value: object, label: str) -> None:
    if not isinstance(value, list) or not value or any(not _concrete(item) for item in value):
        raise TaskGraphError(f"{label} requires a non-empty list of concrete text")


def business_confirmation(task: dict) -> None:
    """Validate explicit exceptional business confirmations against task gates."""
    gates = {gate for gate in task["gates"] if gate.startswith("exceptional:")}
    protected = set()
    if task.get("task_type") == "writer":
        protected = {item["gate"] for item in task.get("standards_exceptions", [])}
    record = task.get("additional_business_confirmation")
    if "additional_business_confirmation" not in task:
        if gates - protected:
            raise TaskGraphError("exceptional gate requires its task's additional_business_confirmation")
        return
    fields = {"name", "reason", "decision_scope", "options", "evidence", "resume_condition"}
    if not isinstance(record, dict) or set(record) != fields:
        raise TaskGraphError("additional_business_confirmation requires name, reason, decision_scope, options, evidence and resume_condition")
    for field in ("name", "reason", "decision_scope", "resume_condition"):
        if not _concrete(record[field]):
            raise TaskGraphError(f"additional_business_confirmation.{field} must contain concrete text")
    for field in ("options", "evidence"):
        _entries(record[field], f"additional_business_confirmation.{field}")
    name = record["name"]
    gate = name if name.startswith("exceptional:") else f"exceptional:{name}"
    if gate not in gates or gates - protected - {gate}:
        raise TaskGraphError("additional_business_confirmation must match the task's exceptional gate")


def question(task, protected):
    if "additional_business_confirmation" not in task:
        return ""
    record = task["additional_business_confirmation"]
    if not isinstance(record, dict) or not isinstance(record.get("name"), str) or task.get("solution_consultation"):
        raise TaskGraphError("invalid Writer confirmation")
    name = record["name"].removeprefix("exceptional:")
    gate = "exceptional:" + name
    business_confirmation(dict(task, task_type="writer", gates=[*protected, gate]))
    answer = record["resume_condition"]
    if (gate in protected or not name or name.startswith("exceptional:")
            or any(not s.isprintable() or s.strip() != s for s in (name, answer))):
        raise TaskGraphError("use a distinct business gate and exact one-line answer")
    return "，确认 " + name + "，" + answer


def _live(root, task):
    from lib.documents.prototype_service import verified_delivery
    from lib.harness.qa import session_delivery
    adapter, _, paths = session_delivery.prototype_scope(root, task)
    try:
        live = verified_delivery(root, adapter, [str(path) for path in paths])
    except (ValueError, OSError) as exc:
        raise TaskGraphError(f"review unavailable, repeat session-visual prepare: {exc}") from exc
    if (live["request_id"] != task.get("request_id", task["id"])
            or live["plan_source"] != task["prototype_stage"]["plan"]):
        raise TaskGraphError("prototype review request or plan changed")
    return live


def sync_canvas(root, task):
    """Publish only the verified landing, without starting or approving a review."""
    import os
    from lib.documents.prototype_file_entry import MOUNT, VIEWER, prepare_delivery
    from lib.harness.dispatch import session_protected, session_workspace
    from lib.harness.qa import session_delivery
    session_delivery.check_stage(root, task)
    adapter, base, paths = session_delivery.prototype_scope(root, task)
    pages = [str(path) for path in paths]
    scope = [*task["paths"], str(base / ".gitignore"), str(base / VIEWER)]
    if not os.path.lexists(root / base / MOUNT):
        scope.append(str(base / MOUNT))
    session_protected.snapshot(root, dict(task, paths=scope))
    try:
        prepare_delivery(root, adapter, pages, legacy="entry_version" not in task["prototype_stage"])
    except (ValueError, OSError) as exc:
        raise TaskGraphError(f"prototype preparation failed: {exc}") from exc
    session_delivery.check_stage(root, task)
    preparation = task.get("idle_writer", {}).get("preparation")
    if preparation and task["status"] != "awaiting_visual":
        preparation["after"] = session_workspace.page_nodes(root, pages)
    return adapter, pages


def prepare(root, task, plan):
    """Only the explicit PM action can open the service and freeze visual evidence."""
    from lib.documents.prototype_service import open_service
    from lib.harness.qa import session_delivery
    request = task.get("request_id", task["id"])
    reopening = task["status"] == "awaiting_visual"
    if reopening and not session_delivery.delivery_current(root, task):
        raise TaskGraphError("stale prototype delivery")
    adapter, pages = sync_canvas(root, task)
    try:
        open_service(root, adapter, plan, request, pages)
    except (ValueError, OSError) as exc:
        raise TaskGraphError(f"prototype preparation failed: {exc}") from exc
    live = _live(root, task)
    if not reopening:
        task["prototype_evidence"] = session_delivery.prototype_evidence(root, task)
        session_delivery.deliver(root, task, task["prototype_runs"])
    session_delivery.check_stage(root, task)
    if not session_delivery.delivery_current(root, task):
        raise TaskGraphError("prototype changed during preparation")
    # A new verified tool payload may change review_id. Only explicit prepare
    # may rebind before acceptance; the previous preview is never transferable.
    task["delivery"]["prototype_review"] = live["review_id"]
    task.pop("visual_preview", None)
    task["status"] = "awaiting_visual"
    return dict(id=task["id"], status=task["status"], pages=task["prototype_evidence"], **live)


def rectifications(root, task, feedback):
    """Accept only current review items as input. They never change the approved scope."""
    from lib.prototype.feedback import validate_feedback
    live = _live(root, task)
    review = dict(request_id=live["request_id"], review_id=live["review_id"])
    if (not isinstance(feedback, dict) or feedback.get("schema_version") != 5
            or feedback.get("review") != review or review["review_id"] != task["delivery"]["prototype_review"]):
        raise TaskGraphError("expected feedback from the current prototype review")
    try:
        handoff = validate_feedback(root, task.get("adapter", "project.yaml"), feedback)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        raise TaskGraphError(f"invalid prototype feedback: {exc}") from exc
    if handoff["status"] != "current" or not handoff["changes"]:
        raise TaskGraphError("current rectification items required")
    return {k: handoff[k] for k in ("review", "changes", "anchors")}


def _basis(task):
    return dict(kind="visual", approval=task["approval"]["digest"],
                generation=task["generation"], pages=task["prototype_evidence"],
                delivery_sha256=task_admission._digest(task["delivery"]))


def visual(root, pm, state, task, data):
    """Only the current frozen prototype can receive visual approval, never a production PASS."""
    from lib.harness.qa import session_delivery
    if (task["status"] != "awaiting_visual" or task.get("ui") not in ("prototype_only", "prototype_first")
            or not task.get("prototype_evidence") or not session_delivery.delivery_current(root, task)):
        raise TaskGraphError("current verified prototype required")
    if not task.get("prototype_stage") or not task["delivery"].get("prototype_review"):
        raise TaskGraphError("missing managed prototype delivery; retry Writer")
    live = _live(root, task)
    if live["review_id"] != task["delivery"]["prototype_review"]:
        raise TaskGraphError("stale prototype review")
    basis = _basis(task)
    instance = task_admission._digest(live)
    reply = "确认验收原型 " + task["id"]
    if data["phase"] == "preview":
        event = native_evidence._actor(root, pm, factory.packaged_host())
        # A repeated preview request after a transport failure must not move a
        # still-valid answer to the wrong side of its original preview.
        prior = event.get("prior_anchors", ())
        existing = task.get("visual_preview", {})
        if (existing.get("anchor") in prior and event["current"] not in state["consumed"]
                and existing == dict(basis, instance=instance, anchor=existing["anchor"])):
            return dict(id=task["id"], status=task["status"], pages=basis["pages"],
                        reply=reply, authorization="confirmed", **live)
        task["visual_preview"] = dict(basis, instance=instance, anchor=event["current"])
        return dict(id=task["id"], status=task["status"], pages=basis["pages"], reply=reply, **live)
    if data["phase"] != "confirm":
        raise TaskGraphError("unknown visual acceptance phase")
    preview = task.get("visual_preview", {})
    event = native_evidence._actor(root, pm, factory.packaged_host())
    anchor = preview.get("anchor")
    if (not anchor or anchor not in event.get("prior_anchors", ())
            or preview != dict(basis, instance=instance, anchor=anchor)
            or event["current"] in state["consumed"] or not session_delivery.delivery_current(root, task)):
        raise TaskGraphError("current unconsumed visual reply required after preview")
    state["consumed"].append(event["current"])
    receipt = dict(basis, instance=instance, event=event["current"], anchor=anchor)
    digest = task_admission._digest(receipt)
    task.update(status="accepted", review=dict(receipt, sha256=digest))
    return dict(id=task["id"], status="accepted", visual_approval=digest)


def verify_visual(task):
    receipt = task["review"]
    basis = _basis(task)
    preview = task["visual_preview"]
    if not task["delivery"].get("prototype_review") or not preview.get("instance"):
        raise TaskGraphError("managed visual receipt required")
    basis["instance"] = preview["instance"]
    expected = dict(basis, anchor=preview["anchor"], event=receipt["event"])
    if (not receipt["event"] or not preview["anchor"] or preview != dict(basis, anchor=preview["anchor"])
            or receipt != dict(expected, sha256=task_admission._digest(expected))):
        raise TaskGraphError("stale visual approval")
