"""PM 在已有 Full 图中补上漏拆的 Writer，并修正待派 Writer 的归属或前置输入。"""

from __future__ import annotations

import copy
from pathlib import PurePosixPath

from lib.harness.dispatch.continuation import validate_new_alias
from lib.hosts.dispatch_contract import AGY_TASK_PACK_PROMPT, AGY_TASK_PACK_REFERENCE
from lib.harness.task_graph.model import TaskGraphError
from lib.harness.task_graph.task_intent import PENDING, REVISION_FIELDS, record_revision, validate_writer_handoff


def _ids(value, label):
    if (not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() for item in value)
            or len(value) != len(set(value))):
        raise TaskGraphError(f"{label} requires a list of distinct non-empty strings")
    return value


def correct_plan(graph, correction):
    """只修改 update 私有副本。外层复用完整图、QA 范围失效处理及原记录 CAS。"""
    from lib.harness.task_graph.initialize import TASK_FIELDS

    if not isinstance(correction, dict) or set(correction) - {"request_id", "source", "add_writers", "change_writers"}:
        raise TaskGraphError("replan requires request_id, source and explicit Writer changes")
    request = correction.get("request_id")
    source = correction.get("source")
    original = {task["id"]: task for task in graph["tasks"]}
    if (not isinstance(request, str) or not any(
            item["request_id"] == request and item["task_type"] == "writer" and item["workflow_level"] == "Full"
            for item in original.values()) or not isinstance(source, str) or not source.strip()):
        raise TaskGraphError("replan requires an existing Full Writer request and a feedback source")
    additions = correction.get("add_writers", [])
    changes = correction.get("change_writers", {})
    if not isinstance(additions, list) or not isinstance(changes, dict) or not (additions or changes):
        raise TaskGraphError("replan requires add_writers or change_writers")

    indexed = original.copy()
    allowed = (TASK_FIELDS - {"selected_standards"}) | {
        "request_id", "state", "qa_scope", "controlled_document_access", "execution_workspace"}
    for item in additions:
        # 新节点只接受完整的初始任务合同。原生身份、领取/完成证据和批准仍由各自的入口产生。
        if (not isinstance(item, dict) or set(item) - allowed or item.get("workflow_level") != "Full"
                or item.get("task_type") != "writer" or item.get("request_id") != request
                or item.get("state") != "DECLARED" or item.get("blocks", []) != []
                or not isinstance(item.get("id"), str) or not item["id"].strip() or item["id"] in indexed):
            raise TaskGraphError("add_writers requires fresh DECLARED Writer contracts in the named request")
        task = copy.deepcopy(item)
        _ids(task.get("owned_paths"), "new Writer owned_paths")
        validate_new_alias(task)
        validate_writer_handoff(task)
        task["input_contracts"].append(f"Basis for the task split: {source}")
        task["blocks"] = []
        graph["tasks"].append(task)
        indexed[task["id"]] = task

    for key, fields in changes.items():
        task = original.get(key)
        if (not task or task["request_id"] != request or task["task_type"] != "writer"
                or task["state"] not in PENDING or task.get("agent_ref") or task.get("agent_retired")):
            raise TaskGraphError("change_writers requires a pending unbound Writer in the named request")
        if (not isinstance(fields, dict) or not fields or set(fields) - (REVISION_FIELDS | {
                "depends_on", "owned_paths", "controlled_document_access"})
                or all(task.get(field) == value for field, value in fields.items())):
            raise TaskGraphError("change_writers requires a changed Writer contract, ownership or dependencies")
        if "owned_paths" in fields:
            paths = _ids(fields["owned_paths"], "revised owned_paths")
            if not paths or any(not any(PurePosixPath(path).is_relative_to(parent)
                                        for parent in task["owned_paths"]) for path in paths):
                raise TaskGraphError("replan can only narrow an existing Writer's ownership")
        task.update(copy.deepcopy(fields))
        validate_writer_handoff(task)
        record_revision(task, source)

    # depends_on 由 PM 明示，blocks 只维护对应反向边。既有反向边保持次序，
    # 已交付的无关 Writer 保留原合同、状态及证据；新增下游不更改其交付结果。
    children = {key: [] for key in indexed}
    for task in indexed.values():
        for dep in _ids(task.get("depends_on"), "depends_on"):
            if dep not in indexed:
                raise TaskGraphError(f"task {task['id']} depends on unknown task: {dep}")
            children[dep].append(task["id"])
    for key, task in indexed.items():
        ordered_children = children[key]
        current_children = set(ordered_children)
        retained = [child for child in task["blocks"] if child in current_children]
        kept = set(retained)
        task["blocks"] = retained + [child for child in ordered_children if child not in kept]


def preserve_unbound_handoffs(original, updated, *, root, record_path):
    """初次绑定要复核领取时的 Prompt；只推迟会改变待绑定完整任务包的修正。"""
    from lib.harness.task_graph.cli import export_current_task_pack

    for task in original["tasks"]:
        if (task["state"] not in {"RUNNING", "QA"} or "agent_ref" in task
                or task.get("antigravity_claim", {}).get("prompt_format")
                not in (AGY_TASK_PACK_PROMPT, AGY_TASK_PACK_REFERENCE)):
            continue
        # Writer 的反向边和 Reviewer 的范围都可能因其他节点的修正而变。
        # 和 AGY 首次绑定使用同一完整包投影；其他成员更新仍可通过正常 CAS 发布。
        task_id = task["id"]
        message = f"replan must preserve the original AGY handoff for {task_id}; bind its child before retrying"
        try:
            before = export_current_task_pack(original, task_id, root=root, record_path=record_path)
            after = export_current_task_pack(updated, task_id, root=root, record_path=record_path)
        except TaskGraphError as exc:
            raise TaskGraphError(f"{message}: {exc}") from exc
        if before != after:
            raise TaskGraphError(message)
