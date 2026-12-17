"""把 PM 明示的精简决定机械组装为初始任务图，不推导业务权威。

本入口只补重复结构与当前文件指纹；规则选择、保护边界、门禁、批准及任务合同
仍来自输入。完成状态和执行身份不能经初始化导入，现有schema 2图继续使用 update。
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
import re
from typing import Any, Callable
from lib.harness.dispatch.continuation import MODULE_ALIAS_DIGEST_LENGTHS, new_responsibility_alias, validate_new_alias
from lib.harness.task_graph.solution_confirmation import bind_decisions
from lib.harness.qa.verification_inputs import validate_command

from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError
from lib.project.validate_project_config import validate_docs
from lib.documents.standard_paths import builtin_source_path, source_domain
from lib.documents.validate_project_docs import collect_standard_leaves, STANDARD_RULE_RE, validate_rule_definitions
from lib.runtime.task_sources import project_root, validate_task_source


INPUT_FIELDS = {
    "schema_version", "runtime_binding",
    "request_id", "request_scope", "requirements_fingerprint", "capacity", "approved_gates",
    "active_paths", "active_semantic_locks", "adapter_path", "standards", "tasks",
}
STANDARDS_FIELDS = {
    "index_path", "root", "required_engineering_rule_ids", "required_design_rule_ids",
    "leaves", "protected_paths",
}
TASK_FIELDS = {
    "controlled_document_projection",
    "workflow_level", "module", "agent_alias", "instance_policy", "context_policy",
    "id", "task_type", "role", "surface_kind", "design_mode", "goal", "depends_on",
    "blocks", "gates", "owned_paths", "semantic_locks", "input_contracts",
    "output_contracts", "acceptance_evidence", "verification_commands", "ui_change",
    "required_skills", "audit_surfaces", "standards_exceptions", "selected_standards", "foundation_task_id",
    "solution_decisions", "solution_consultation", "additional_business_confirmation",
}
SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")


def _object(value: Any, label: str, allowed: set[str], required: set[str]) -> dict[str, Any]:
    """白名单既约束精简格式，也阻止把旧图完成态、执行身份或权限容器带入新图。"""
    if not isinstance(value, dict):
        raise TaskGraphError(f"{label} must be an object")
    if set(value) - allowed:
        raise TaskGraphError(f"{label} has unsupported field(s): {', '.join(sorted(set(value) - allowed))}")
    if required - set(value):
        raise TaskGraphError(f"{label} is missing field(s): {', '.join(sorted(required - set(value)))}")
    return value


def _strings(value: Any, label: str, *, nonempty: bool = False) -> list[str]:
    if (not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() for item in value)
            or len(set(value)) != len(value) or (nonempty and not value)):
        raise TaskGraphError(f"{label} must contain unique non-empty strings")
    return value


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise TaskGraphError(f"{label} must be a non-empty string")
    return value


def _verification(value: Any, label: str) -> None:
    """复用单包校验保留两种命令表达与可选文件输入，初始化不执行命令。"""
    if not isinstance(value, list) or not value:
        raise TaskGraphError(f"{label} must contain verification commands")
    for position, command in enumerate(value):
        validate_command(command, f"{label}[{position}]")


def _selected_leaf_documents(value: Any, leaves: dict[str, dict[str, Any]], label: str) -> list[dict[str, Any]]:
    """将每个已选规范叶转换为读取合同，兼容原来的路径数组及带理由的显式决定。"""
    if not isinstance(value, list):
        raise TaskGraphError(f"{label} must be an array of leaf selections")
    documents = []
    seen: set[str] = set()
    for position, item in enumerate(value):
        item_label = f"{label}[{position}]"
        if isinstance(item, str):
            path = _text(item, item_label)
            mode = "targeted"
            reason = "Use the selected rule IDs to read the applicable clauses, their exceptions and direct references."
            sections = []
        else:
            _object(item, item_label, {"path", "mode", "reason", "sections_or_queries", "rule_ids"}, {"path", "mode", "reason"})
            path = _text(item["path"], f"{item_label}.path")
            mode = _text(item["mode"], f"{item_label}.mode")
            if mode not in ("targeted", "full"):
                raise TaskGraphError(f"{item_label}.mode must be targeted or full for a selected leaf")
            reason = _text(item["reason"], f"{item_label}.reason")
            sections = _strings(item.get("sections_or_queries", []), f"{item_label}.sections_or_queries")
        if path in seen:
            raise TaskGraphError(f"{label} must not duplicate paths: {path}")
        seen.add(path)
        if path not in leaves:
            raise TaskGraphError(f"{item_label} selects a leaf absent from standards: {path}")
        leaf = leaves[path]
        rule_ids = leaf["rule_ids"]
        if isinstance(item, dict) and "rule_ids" in item:
            rule_ids = _strings(item["rule_ids"], f"{item_label}.rule_ids", nonempty=True)
            if set(rule_ids) - set(leaf["rule_ids"]):
                raise TaskGraphError(f"{item_label} requires distinct rule IDs selected from {path}")
        # 旧路径写法已经采用此叶登记的全部 ID。附加章节仅补充定位信息，不能
        # 替换已选条款；显式全文决定则直接保留 PM 的理由及其提供的关注点。
        if mode == "targeted":
            sections = list(dict.fromkeys([*rule_ids, *sections]))
        documents.append({"path": path, "mode": mode, "reason": reason, "sections_or_queries": sections,
                          "rule_ids": rule_ids.copy(), "content_fingerprint": leaf["content_fingerprint"]})
    return documents


def adapter_docs(root: Path, relative: str) -> tuple[dict[str, str], str]:
    """复用适配器现有 docs 解析与路径校验；不发现业务模块或读取完整规范树。"""
    expected = records.file_digest(root, relative)
    body = records.read_record(root / relative)
    if records.digest(body) != expected:
        raise TaskGraphError("adapter changed while reading init decisions")
    lines = body.decode("utf-8").splitlines()
    # section_lines 只取首段；先拒绝重复或非块状 docs，避免解析时静默选择一份权威。
    sections = [line for line in lines if re.match(r"^docs\s*:", line)]
    if len(sections) != 1 or not re.fullmatch(r"docs:\s*(?:#.*)?", sections[0]):
        raise TaskGraphError("init adapter requires exactly one block docs section")
    errors: list[str] = []
    docs = validate_docs(lines, root, errors)
    if errors:
        raise TaskGraphError("invalid init adapter docs: " + "; ".join(errors))
    return docs, expected


def _default_aliases(tasks: list) -> dict[tuple[str, str], str]:
    """只给会合并成同一别名的不同模块分配稳定名称，保留显式别名和同模块分工要求。"""
    inferred, explicit = {}, {}
    for task in tasks:
        if not isinstance(task, dict) or not all(isinstance(task.get(key), str) for key in ("module", "role")):
            continue
        identity = (task["module"], task["role"])
        if isinstance(task.get("agent_alias"), str):
            explicit.setdefault(task["agent_alias"], set()).add(identity)
        elif "agent_alias" not in task:
            inferred.setdefault(new_responsibility_alias(*identity), set()).add(identity)
    aliases = {}
    reserved = set(inferred) | set(explicit)
    for alias, members in sorted(inferred.items()):
        if len(members | explicit.get(alias, set())) == 1:
            aliases[next(iter(members))] = alias
            continue
        for module, role in sorted(members):
            for length in MODULE_ALIAS_DIGEST_LENGTHS:
                candidate = new_responsibility_alias(module, role, digest_chars=length)
                if candidate not in reserved and len(candidate) <= 128:
                    reserved.add(candidate)
                    aliases[(module, role)] = candidate
                    break
            else:
                raise TaskGraphError("colliding module aliases require distinct explicit responsibilities")
    return aliases


def initialize(decisions: Any, root: Path, output: Path,
               validate: Callable[[str, dict[str, Any]], dict[str, Any]], *,
               input_path: Path | None = None, input_body: bytes | None = None) -> dict[str, Any]:
    """验证 PM 决定、补固定字段、复用原校验后，仅向明确的新文件原子发布。

    读取集合在发布前再次核对，失败不产生输出。最终发布仍用 records.publish 的
    安全读取、协作锁和 missing 前置条件，不另建备份、状态账本或执行器。
    """
    source = _object(decisions, "init decisions", INPUT_FIELDS,
                     {"schema_version", "request_id", "capacity", "standards", "tasks"})
    if type(source["schema_version"]) is not int or source["schema_version"] != 2:
        raise TaskGraphError("init schema_version must be integer 2")
    # JSON 标准不包含 NaN/Infinity；Python 解码器接受的扩展值不能落入正式记录。
    json.dumps(source, allow_nan=False)
    request_id = _text(source["request_id"], "request_id")
    if root.is_symlink():
        raise TaskGraphError("init root must not be a symlink")
    root = root.resolve(strict=True)
    root = project_root(root)
    if not root.is_dir():
        raise TaskGraphError("init root must be an existing directory")
    if output.exists() or output.is_symlink():
        raise TaskGraphError("init output must be a new file; update existing graphs with update")
    validate_task_source(source, root=root)

    sources: dict[str, str] = {}

    def fingerprint(relative: str) -> str:
        """每个显式文件只首次取指纹；不因同一叶被多任务使用而重复读取正文。"""
        _text(relative, "init fingerprint path")
        if relative not in sources:
            sources[relative] = records.document_digest(root, relative)
        return sources[relative]

    raw_standards = _object(source["standards"], "standards", STANDARDS_FIELDS,
                            {"required_engineering_rule_ids", "required_design_rule_ids", "leaves", "protected_paths"})
    standards = copy.deepcopy(raw_standards)
    # 回执沿用本次实际校验的适配器；显式内联规范路径的旧源包分支保留原默认。
    adapter = "project.yaml"
    if ("index_path" in standards) != ("root" in standards):
        raise TaskGraphError("standards.index_path and standards.root must be provided together")
    if "index_path" not in standards:
        # 插件适配器由项目引导入口明确选择。源树使用当前根配置，拒绝已退役安装目录。
        adapter = source.get("adapter_path", "project.yaml")
        if adapter not in ("project.yaml", ".awf/project.yaml"):
            raise TaskGraphError("adapter_path must be project.yaml or .awf/project.yaml")
        docs, adapter_fingerprint = adapter_docs(root, adapter)
        sources[adapter] = adapter_fingerprint
        standards.update(index_path=docs["standards"], root=docs["standards_root"].rstrip("/"))
    elif "adapter_path" in source:
        raise TaskGraphError("adapter_path cannot be combined with explicit standards.index_path/root")
    leaves = standards["leaves"]
    if not isinstance(leaves, list):
        raise TaskGraphError("standards.leaves must be an array")
    indexed_leaves: dict[str, dict[str, Any]] = {}
    for position, leaf in enumerate(leaves):
        label = f"standards.leaves[{position}]"
        _object(leaf, label, {"path", "domain", "rule_ids"}, {"path", "domain", "rule_ids"})
        path = _text(leaf["path"], f"{label}.path")
        _text(leaf["domain"], f"{label}.domain")
        rule_ids = _strings(leaf["rule_ids"], f"{label}.rule_ids", nonempty=True)
        if path in indexed_leaves:
            raise TaskGraphError("standards.leaves must not duplicate paths")
        leaf["content_fingerprint"] = fingerprint(path)
        if builtin_source_path(path) is None:
            # 保留说明文件不产生规范权威；init拥有真实root，须核对选定项目叶确有
            # 相同domain及规则ID，而不能只给任意备注文件贴一组规则编号。
            body_bytes = records.read_record(root / path)
            if records.digest(body_bytes) != leaf["content_fingerprint"]:
                raise TaskGraphError(f"init project standards changed while reading: {path}")
            text = body_bytes.decode("utf-8")
            errors: list[str] = []
            validate_rule_definitions(text, path, errors)
            matches = STANDARD_RULE_RE.findall(text)
            if errors or not matches or re.findall(r"(?im)^- Domain: (engineering|design)\s*$", text) != [leaf["domain"]]:
                raise TaskGraphError(f"selected project standards must contain valid rules and matching domain: {path}")
            if set(rule_ids) - {rule_id for rule_id, _severity in matches}:
                raise TaskGraphError(f"selected project standards claims unknown rule IDs: {path}")
        indexed_leaves[path] = leaf
    # 缺失索引只在没有项目规则叶时合法。保留配置路径用于以后新增专项规范；
    # 不创建空索引、不以占位SHA冒充已读取。实际缺失事实仅由有root的init确认。
    try:
        standards["index_fingerprint"] = fingerprint(standards["index_path"])
    except FileNotFoundError:
        if any(builtin_source_path(path) is None for path in indexed_leaves):
            raise TaskGraphError("project standards leaves require an existing standards index")
        relative_root = Path(standards["root"])
        if relative_root.is_absolute() or ".." in relative_root.parts or relative_root.as_posix() != standards["root"]:
            raise TaskGraphError("standards.root must be a normalized project-relative directory")
        project_standards = root / relative_root
        if not project_standards.resolve().is_relative_to(root) or any(parent.is_symlink() for parent in (project_standards, *project_standards.parents) if parent != root and root in parent.parents):
            raise TaskGraphError("standards.root must not use symlinks or escape the project")
        errors: list[str] = []
        documents = collect_standard_leaves(project_standards, errors) if project_standards.exists() else {}
        if errors:
            raise TaskGraphError("invalid project standards: " + "; ".join(errors))
        if any(STANDARD_RULE_RE.search(body) for body in documents.values()):
            raise TaskGraphError("existing project standards rules require a standards index")
        standards["index_fingerprint"] = None
    policies = standards["protected_paths"]
    if not isinstance(policies, list):
        raise TaskGraphError("standards.protected_paths must be an array")
    for position, policy in enumerate(policies):
        _object(policy, f"standards.protected_paths[{position}]",
                {"path", "rule_id", "allowed_paths", "direct_edit"}, {"path", "rule_id", "allowed_paths"})
        policy.setdefault("direct_edit", "forbidden_without_exception")

    graph = {key: copy.deepcopy(source[key]) for key in
             ("schema_version", "request_id", "capacity", "requirements_fingerprint") if key in source}
    if "request_scope" in source:
        # init 只组装当前请求；多请求快照按 request_id 取值，独立请求不会继承它。
        graph["request_scope"] = {request_id: source["request_scope"]}
    if "requirements_fingerprint" in graph and (
            not isinstance(graph["requirements_fingerprint"], str)
            or not SHA256_RE.fullmatch(graph["requirements_fingerprint"])):
        raise TaskGraphError("requirements_fingerprint must be lowercase SHA-256")
    for field in ("approved_gates", "active_paths", "active_semantic_locks"):
        graph[field] = copy.deepcopy(_strings(source.get(field, []), field))
    graph["standards_contract"] = standards
    raw_tasks = source["tasks"]
    if not isinstance(raw_tasks, list) or not raw_tasks:
        raise TaskGraphError("init tasks must be a non-empty array")
    default_aliases = _default_aliases(raw_tasks)
    tasks = []
    for position, raw_task in enumerate(raw_tasks):
        label = f"tasks[{position}]"
        _object(raw_task, label, TASK_FIELDS, {"id", "task_type", "gates", "owned_paths"})
        task = copy.deepcopy(raw_task)
        for field in ("id", "task_type", "role", "surface_kind", "design_mode"):
            if field in task:
                _text(task[field], f"{label}.{field}")
        inferred = "agent_alias" not in task and isinstance(task.get("module"), str) and isinstance(task.get("role"), str)
        if inferred:
            task["agent_alias"] = default_aliases[(task["module"], task["role"])]
        # 身份校验会遍历写入路径，先拒绝非数组，避免无效输入绕过 CLI 的结构化报错。
        _strings(task["owned_paths"], f"{label}.owned_paths")
        validate_new_alias(task)
        documents = _selected_leaf_documents(task.pop("selected_standards", []), indexed_leaves,
                                             f"{label}.selected_standards")
        if task["task_type"] == "writer":
            # 合同内容与适用规则都是 PM 决定；初始化只拒绝缺失，绝不生成替代需求。
            for field in ("goal", "role", "surface_kind"):
                _text(task.get(field), f"{label}.{field}")
            for field in ("input_contracts", "output_contracts", "acceptance_evidence"):
                _strings(task.get(field), f"{label}.{field}", nonempty=True)
            _verification(task.get("verification_commands"), f"{label}.verification_commands")
            from lib.harness.qa.acceptance import check_plan
            check_plan(task)
            from lib.harness.dispatch.document_projection import paths
            paths(root, adapter, task.get("controlled_document_projection"))
        task.update(request_id=request_id, state="DECLARED")
        bind_decisions(task)
        for field in ("depends_on", "blocks", "semantic_locks"):
            task.setdefault(field, [])
        if "role" in task:
            task["qa_scope"] = "request"
        audit = _strings(task.get("audit_surfaces", []), f"{label}.audit_surfaces")
        if task["task_type"] == "writer" and "standards-conformance" not in audit:
            audit.append("standards-conformance")
        if "role" in task or audit:
            task["audit_surfaces"] = audit
        if task["task_type"] == "writer" or documents:
            # 选择一条叶引用即显式采用该叶中 PM 已列明的规则集；不按文件后缀、
            # 技术栈或角色选择叶子，也不把 required_* 自动补进选择集合。
            if task["task_type"] == "writer":
                domains = ("design",) if task["surface_kind"] == "design_ui" else ("engineering", "design") if task["surface_kind"] == "production_ui" else ("engineering",)
                for domain in domains:
                    if not any(builtin_source_path(doc["path"]) is not None and source_domain(doc["path"], standards["root"]) == domain for doc in documents):
                        raise TaskGraphError(f"{label} new init requires a selected builtin {domain} standards source")
            if standards["index_fingerprint"] is not None:
                # 索引负责发现适用来源。只搜已选叶名会漏掉其他适用项，而且项目索引
                # 未约定统一的章节名；保留完整索引及真实依据，正文仍按各叶的决定读取。
                documents.insert(0, {"path": standards["index_path"], "mode": "full",
                                     "reason": ("Read the entire project standards index. Check the scope and exceptions "
                                                "of each entry for applicable standards missing from this task."),
                                     "sections_or_queries": [], "rule_ids": [],
                                     "content_fingerprint": standards["index_fingerprint"]})
            for document in documents:
                document["applies_to"] = copy.deepcopy(task["owned_paths"])
            task["controlled_document_access"] = {"adapter": adapter, "documents": documents}
        tasks.append(task)
    graph["tasks"] = tasks
    if any(task.get("surface_kind") in {"production_ui", "design_ui"} for task in tasks):
        # 原校验器已把原型根固定为 standards.root/prototype；此处不引入新边界。
        graph["ui_contract"] = {"prototype_paths": [f"{standards['root']}/prototype"]}

    validate("validate", graph)
    validate("ready", graph)  # 同时复用容量、批准与活动锁的现有输入校验；不写 READY 状态。
    validate_task_source(source, root=root)
    for relative, expected in sources.items():
        if records.document_digest(root, relative) != expected:
            raise TaskGraphError(f"init source fingerprint changed: {relative}")
    if standards["index_fingerprint"] is None:
        try:
            (root / standards["index_path"]).lstat()
        except FileNotFoundError:
            pass
        else:
            raise TaskGraphError("init absent standards index changed before publication")
    if input_path is not None and records.read_record(input_path) != input_body:
        raise TaskGraphError("init decision record changed before publication")
    body = (json.dumps(graph, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    records.publish(output, body, "missing", root=root)
    return {"initialized": True, "path": str(output.absolute()), "sha256": records.digest(body),
            "task_count": len(tasks)}
