"""特例业务确认的结构与显示文案。"""
from lib.runtime.contracts import TaskGraphError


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
