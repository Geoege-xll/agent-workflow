"""PM 在已有 Full 图中补上漏拆的 Writer，并修正待派或已签收 Writer 的归属或前置输入。"""

from __future__ import annotations

import copy
from pathlib import Path, PurePosixPath

from lib.documents.standard_paths import builtin_source_path
from lib.harness.dispatch.continuation import new_responsibility_alias, validate_new_alias
from lib.hosts.dispatch_contract import AGY_TASK_PACK_REFERENCE
from lib.harness.task_graph import task_intent
from lib.harness.task_graph.fields import safe_relative_path, string_list
from lib.harness.task_graph.model import TaskGraphError
from lib.harness.task_graph.standards import resolve_standards_contract, validate_standards_access
from lib.harness.task_graph.task_intent import PENDING, REVISION_FIELDS, record_revision, validate_writer_handoff


def _ids(value, label):
    if (not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() for item in value)
            or len(value) != len(set(value))):
        raise TaskGraphError(f"{label} requires a list of distinct non-empty strings")
    return value


def _correction_inputs(graph, correction):
    if not isinstance(correction, dict) or set(correction) - {"request_id", "source", "add_writers", "change_writers", "recheck_writers"}:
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
    if "recheck_writers" in correction:
        selected = _ids(correction["recheck_writers"], "recheck_writers")
        if additions or changes or not selected:
            raise TaskGraphError("recheck_writers requires a separate nonempty review")
        return request, source, original, [], {}
    if not isinstance(additions, list) or not isinstance(changes, dict) or not (additions or changes):
        raise TaskGraphError("replan requires add_writers or change_writers")
    return request, source, original, additions, changes


def _selected_access(task, selection, contract, root, adapters):
    from lib.harness.task_graph.initialize import _selected_leaf_documents, adapter_docs
    from lib.harness.task_graph.records import document_digest

    if "controlled_document_access" in task:
        raise TaskGraphError("use either selected_standards or controlled_document_access")
    if len(adapters) != 1:
        raise TaskGraphError("selected_standards requires an unambiguous adapter in the original request")
    adapter, = adapters
    docs, _ = adapter_docs(root, adapter)
    if (docs["standards"] != contract["index_path"] or docs["standards_root"].rstrip("/") != contract["root"]):
        raise TaskGraphError("project adapter does not match the frozen standards index and root")

    leaves = {path: {**leaf, "rule_ids": list(leaf["rule_ids"])}
              for path, leaf in contract["leaves"].items()}
    documents = _selected_leaf_documents(selection, leaves, "selected_standards")
    if contract["index_fingerprint"] is not None:
        documents.insert(0, {"path": contract["index_path"], "mode": "full",
                             "reason": "Check the project standards index for applicable leaves and exceptions.",
                             "sections_or_queries": [], "rule_ids": [],
                             "content_fingerprint": contract["index_fingerprint"]})
    else:
        index_path = root / contract["index_path"]
        if index_path.exists() or index_path.is_symlink():
            raise TaskGraphError("project standards index appeared after its absence was frozen")
    paths = _ids(task.get("owned_paths"), "new Writer owned_paths")
    for document in documents:
        # 内置叶摘要已由 resolve_standards_contract 按当前包校验；项目叶在实际项目读回。
        if (builtin_source_path(document["path"]) is None
                and document_digest(root, document["path"]) != document["content_fingerprint"]):
            raise TaskGraphError(f"frozen standards fingerprint is stale: {document['path']}")
        # 适用范围来自此批补丁明确列出的所有权，不沿用兄弟 Writer 的覆盖，也不自动选叶。
        document["applies_to"] = list(paths)
    return {"adapter": adapter, "documents": documents}


def prepare_preview(graph, correction, root):
    """整理可确定字段，分别校验新增 Writer 的身份、请求级 QA 及显式规范选择。"""
    prepared = copy.deepcopy(correction)
    request, _, original, additions, _ = _correction_inputs(graph, prepared)
    contract = resolve_standards_contract(graph)
    adapters = {task["controlled_document_access"]["adapter"] for task in original.values()
                if task["request_id"] == request and task["task_type"] == "writer"}
    reserved = {task["agent_alias"] for task in original.values()} | {
        item["agent_alias"] for item in additions
        if isinstance(item, dict) and isinstance(item.get("agent_alias"), str)}
    diagnostics = []

    for offset, task in enumerate(additions):
        index = len(original) + offset
        label = f"add_writers[{offset}]"
        if not isinstance(task, dict):
            diagnostics.append({"task": label, "field": "writer", "status": "error", "message": "expected an object"})
            continue
        task_id = task.get("id")
        if isinstance(task_id, str) and task_id.strip():
            label = task_id

        def report(field, status, message):
            diagnostics.append({"task": label, "field": field, "status": status, "message": message})

        # 显式身份和任何冲突都交回 PM；只在已有别名规则能给出未占用默认值时补缺。
        if "agent_alias" not in task and all(isinstance(task.get(field), str) for field in ("module", "role")):
            alias = new_responsibility_alias(task["module"], task["role"])
            if alias not in reserved:
                reserved.add(alias)
                task["agent_alias"] = alias
        try:
            # 原身份校验会遍历 owned_paths，先按同一列表形状约束任意草稿输入。
            _ids(task.get("owned_paths"), "new Writer owned_paths")
            for path in task["owned_paths"]:
                safe_relative_path(path, "new Writer owned_paths")
            validate_new_alias(task)
        except TaskGraphError as exc:
            report("agent_alias" if "agent_alias" in str(exc) else "identity", "error", str(exc))
        else:
            if "agent_alias" not in correction["add_writers"][offset]:
                report("agent_alias", "normalized", task["agent_alias"])

        if "qa_scope" not in task:
            task["qa_scope"] = "request"
            report("qa_scope", "normalized", "request")
        elif task["qa_scope"] != "request":
            report("qa_scope", "error", "Full Writer qa_scope must be 'request'")

        try:
            audit = string_list(task.get("audit_surfaces", []), "audit_surfaces")
        except TaskGraphError as exc:
            report("audit_surfaces", "error", str(exc))
            # 只在诊断副本提供固定验收面，避免其错误掩盖独立的规范缺项。
            audit = []
        else:
            if "standards-conformance" not in audit:
                report("audit_surfaces", "normalized", "added standards-conformance")
        task["audit_surfaces"] = list(audit) if "standards-conformance" in audit else [*audit, "standards-conformance"]

        try:
            if "selected_standards" in task:
                task["controlled_document_access"] = _selected_access(
                    task, task.pop("selected_standards"), contract, root, adapters)
            validate_standards_access(task, index, contract)
        except (OSError, ValueError, TypeError) as exc:
            report("controlled_document_access", "error", str(exc))
    return prepared, diagnostics


def _recheck(original, correction, registered):
    """仅重发原合同。下游已交付的 Writer 同轮失效，活动实例必须先完成停写核验。"""
    request = correction["request_id"]
    selected = set(correction["recheck_writers"])
    if not registered or not selected <= original.keys():
        raise TaskGraphError("recheck requires registered original Writers")
    for key in selected:
        task = original[key]
        if task["request_id"] != request or task["task_type"] != "writer":
            raise TaskGraphError("recheck requires the exact request Writers")
    affected = set(selected)
    pending = list(selected)
    while pending:
        for child in original[pending.pop()]["blocks"]:
            if child not in affected:
                affected.add(child)
                pending.append(child)
    for key in sorted(affected):
        task = original[key]
        if task["state"] in PENDING and key not in selected:
            continue
        if task["task_type"] == "qa" and task["state"] == "QA_PASSED" and not task.get("agent_retired"):
            continue  # records.update 按实际审查输入撤销本轮 PASS
        if (task["task_type"] != "writer" or task["workflow_level"] != "Full"
                or task["state"] != "BUILD_VERIFIED" or task.get("agent_retired")
                or not task.get("agent_ref") or not task.get("claim_basis_sha256")
                or task.get("withdrawal")):
            raise TaskGraphError("recheck requires available original Writers and inactive downstream tasks")
        source = "Recheck original delivery: " + correction["source"]
        task["acceptance_evidence"].append(source)
        record_revision(task, source)
        task["state"] = "DECLARED"


def correct_plan(graph, correction, *, registered=False):
    """只修改 update 私有副本。外层复用完整图、QA 范围失效处理及原记录 CAS。"""
    from lib.harness.task_graph.initialize import TASK_FIELDS
    from lib.harness.dispatch.document_projection import assess

    request, source, original, additions, changes = _correction_inputs(graph, correction)
    if "recheck_writers" in correction:
        _recheck(original, correction, registered)
        return
    if additions:
        from lib.harness.qa.batches import preserve_review
        preserve_review(graph, request)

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
        assess(task, task)
        validate_new_alias(task)
        validate_writer_handoff(task)
        task["input_contracts"].append(f"Basis for the task split: {source}")
        task["blocks"] = []
        graph["tasks"].append(task)
        indexed[task["id"]] = task

    for key, fields in changes.items():
        task = original.get(key)
        running = (registered and task and task["state"] == "RUNNING" and task.get("agent_ref")
                   and task.get("claim_basis_sha256") and "antigravity_claim" not in task)
        if (not task or task["request_id"] != request or task["task_type"] != "writer"
                or task.get("agent_retired") or not (running or task["state"] in PENDING and not task.get("agent_ref"))):
            raise TaskGraphError("change_writers requires a pending unbound Writer or its original PM and bound claim")
        if (not isinstance(fields, dict) or not fields or set(fields) - (REVISION_FIELDS | {
                "depends_on", "owned_paths", "controlled_document_access"})
                or all(task.get(field) == value for field, value in fields.items())):
            raise TaskGraphError("change_writers requires a changed Writer contract, ownership or dependencies")
        task_intent._protect_startup_history(task, fields)
        if "owned_paths" in fields:
            paths = _ids(fields["owned_paths"], "revised owned_paths")
            if not paths or not registered and any(not any(PurePosixPath(path).is_relative_to(parent)
                                                           for parent in task["owned_paths"]) for path in paths):
                raise TaskGraphError("replan can only narrow an existing Writer's ownership without registered --pm-id")
            # 在办期间不得把原文件交回调度器；必须先走已证实停止的撤销或改派。
            if running and not set(task["owned_paths"]).issubset(paths):
                raise TaskGraphError("active Writer must retain every previous owned path until verified stop")
        if fields.keys() - {"depends_on"}:
            assess(task, fields)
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


def check_resources(root, graph, original, record_path):
    """图校验处理逻辑路径和规范；这里只验证新增物理资源及与同图实际租约的别名冲突。"""
    from lib.harness.dispatch import admission_cli as dispatch
    from lib.harness.dispatch.continuation import active
    from lib.harness.qa.document_policy import _grants, _layout
    from lib.harness.task_graph.model import exclusive_paths

    tasks = graph["tasks"]
    modes = {}
    held = {}
    added = {}
    layout = None
    for task in tasks:
        key = task["id"]
        before = original.get(key, {}).get("owned_paths", ())
        names = set(exclusive_paths(task)).difference(before)
        if not names:
            continue
        execution = dispatch.execution_root(graph, task, root)
        if layout is None:
            layout = _layout(root, tasks)
        _grants(execution, [task], layout["docs"])
        for name in names:
            path = execution / safe_relative_path(name, "new Writer path")
            parts = {part.casefold() for part in Path(name).parts}
            if (parts.intersection({".git", ".aws", ".ssh", ".codex", ".claude", ".awf", ".agent-workflow"})
                    or any(part == ".env" or part.startswith(".env.") for part in parts)
                    or record_path and record_path.absolute().is_relative_to(path)):
                raise TaskGraphError("replan cannot grant protected metadata or the task record")
            resource = dispatch._resource_identity(path, modes)
            if path.exists() and not (path.is_dir() or path.is_file() and path.stat().st_nlink == 1):
                raise TaskGraphError("replan requires a regular unaliased path")
            if active(task):
                added.setdefault(key, []).append(resource)
    if not added:
        return
    for task in tasks:
        if active(task):
            execution = dispatch.execution_root(graph, task, root)
            held[task["id"]] = [dispatch._resource_identity(execution / name, modes)
                                for name in exclusive_paths(task)]
    external = set(graph.get("active_paths", ())) - {
        name for task in tasks if active(task) for name in exclusive_paths(task)}
    held[None] = [dispatch._resource_identity(root / name, modes) for name in external]
    if any(new.overlaps(previous) for key, paths in added.items() for new in paths
           for other, leases in held.items() if other != key for previous in leases):
        raise TaskGraphError("replan overlaps an active physical resource")


def preserve_unbound_handoffs(original, updated, *, root, record_path):
    """初次绑定要复核领取时的 Prompt；只推迟会改变待绑定完整任务包的修正。"""
    from lib.harness.task_graph.cli import export_current_task_pack

    for task in original["tasks"]:
        if (task["state"] not in {"RUNNING", "QA"} or "agent_ref" in task
                or task.get("antigravity_claim", {}).get("prompt_format") != AGY_TASK_PACK_REFERENCE):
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
