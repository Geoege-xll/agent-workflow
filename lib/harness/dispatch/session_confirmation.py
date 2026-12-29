"""原型交付、整改和 PM 登记的用户视觉验收。"""
from lib.harness.dispatch import native_evidence, task_admission
from lib.harness.task_graph.model import TaskGraphError
from lib.hosts import factory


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
    from lib.documents.prototype_file_entry import MOUNT, VIEWER, portable_entry, prepare_delivery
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
        legacy = "entry_version" not in task["prototype_stage"]
        if legacy:
            from lib.runtime.safe_text import read_file
            # 已迁移的历史确认仍按旧阶段摘要复核；重开只使用现行入口，不逆迁移。
            legacy = not any(portable_entry(read_file(root / page)) for page in pages)
        prepare_delivery(root, adapter, pages, legacy=legacy)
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
    native_evidence._check_actor(root, pm, factory.packaged_host())
    scope = task_admission._digest([basis, instance])
    if data["phase"] == "preview":
        task["visual_preview"] = dict(basis, instance=instance, anchor=scope)
        return dict(id=task["id"], status=task["status"], pages=basis["pages"],
                    decision_scope=scope, decision_kind="visual", **live)
    if data["phase"] != "confirm":
        raise TaskGraphError("unknown visual acceptance phase")
    preview = task.get("visual_preview", {})
    if (not preview.get("anchor") or preview != dict(basis, instance=instance, anchor=preview["anchor"])
            or not session_delivery.delivery_current(root, task)):
        raise TaskGraphError("current visual preview required")
    decision = data.get("decision")
    key = task_admission.decision_key(decision, scope, "visual")
    if key in state["consumed"]:
        raise TaskGraphError("user instruction already applied")
    state["consumed"].append(key)
    if decision["outcome"] != "approve":
        state.setdefault("decision_controls", {})[key] = dict(
            task=task["id"], action=decision["outcome"], actor=pm, decision=decision)
        task.pop("visual_preview")
        return dict(id=task["id"], status=task["status"], outcome=decision["outcome"])
    receipt = dict(basis, instance=instance, event=key, anchor=preview["anchor"], decision=decision)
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
    if "decision" in receipt:
        decision = receipt["decision"]
        scope = task_admission._digest([_basis(task), preview["instance"]])
        key = task_admission.decision_key(decision, scope, "visual")
        if key != receipt["event"] or decision["outcome"] != "approve":
            raise TaskGraphError("invalid visual decision")
        expected["decision"] = decision
    if (not receipt["event"] or not preview["anchor"] or preview != dict(basis, anchor=preview["anchor"])
            or receipt != dict(expected, sha256=task_admission._digest(expected))):
        raise TaskGraphError("stale visual approval")
