"""Task-specific business decisions and visual acceptance from real PM user turns."""
from lib.harness.dispatch import native_evidence, task_admission
from lib.harness.task_graph.model import TaskGraphError
from lib.harness.task_graph.writer_prerequisites import business_confirmation
from lib.hosts import factory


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
    basis = _basis(task)
    reply = "确认验收原型 " + task["id"]
    if data["phase"] == "preview":
        event = native_evidence._actor(root, pm, factory.packaged_host())
        task["visual_preview"] = dict(basis, anchor=event["current"])
        return dict(id=task["id"], status=task["status"], pages=basis["pages"], reply=reply)
    if data["phase"] != "confirm":
        raise TaskGraphError("unknown visual acceptance phase")
    event = native_evidence._actor(root, pm, factory.packaged_host(), tuple(reply + end for end in ("", "。", "！")))
    if (not event["previous"] or task.get("visual_preview") != dict(basis, anchor=event["previous"])
            or event["current"] in state["consumed"] or not session_delivery.delivery_current(root, task)):
        raise TaskGraphError("current unconsumed visual reply required immediately after preview")
    state["consumed"].append(event["current"])
    receipt = dict(basis, event=event["current"], anchor=event["previous"])
    digest = task_admission._digest(receipt)
    task.update(status="accepted", review=dict(receipt, sha256=digest))
    return dict(id=task["id"], status="accepted", visual_approval=digest)


def verify_visual(task):
    receipt = task["review"]
    basis = _basis(task)
    preview = task["visual_preview"]
    expected = dict(basis, anchor=preview["anchor"], event=receipt["event"])
    if (not receipt["event"] or not preview["anchor"] or preview != dict(basis, anchor=preview["anchor"])
            or receipt != dict(expected, sha256=task_admission._digest(expected))):
        raise TaskGraphError("stale visual approval")
