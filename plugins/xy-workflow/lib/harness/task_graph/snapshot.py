"""把已校验的 schema 2 权威记录映射为调度器使用的任务。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from lib.harness.task_graph import task_intent
from lib.harness.dispatch.continuation import validate_references
from lib.harness.task_graph.request_scope import request_scopes, validate_scoped_tasks
from lib.harness.task_graph.solution_confirmation import validate_decisions
from lib.runtime.task_sources import validate_task_source
from lib.harness.qa.verification_inputs import validate_command
from lib.harness.task_graph.writer_prerequisites import business_confirmation, validate_visual_record

from .fields import string_list
from .model import Task, TaskGraphError
from .standards import resolve_standards_contract, validate_standards_access
from .surfaces import (
    resolve_ui_contract, validate_plan_contract, validate_ui_change, validate_ui_dependencies,
)


GRAPH_FIELDS = {
    "id",
    "request_id",
    "task_type",
    "depends_on",
    "blocks",
    "gates",
    "owned_paths",
    "semantic_locks",
    "state",
}
PLAN_ONLY_FIELDS = task_intent.RECORD_FIELDS | {
    "controlled_document_projection",
    "workflow_level", "module", "agent_alias", "instance_policy", "context_policy",
    "agent_retired", "handoff_assessment",
    "agent_ref",
    "execution_workspace",
    "role",
    "goal",
    "input_contracts",
    "output_contracts",
    "acceptance_evidence",
    "verification_commands",
    "ui_change",
    "required_skills",
    "audit_surfaces",
    "surface_kind",
    "design_mode",
    "qa_scope",
    "controlled_document_access",
    "standards_exceptions", "additional_business_confirmation", "visual_approval",
    "foundation_task_id", "foundation_receipt", "request_receipt", "qa_review_revision", "qa_projection",
    "qa_batch", "qa_batch_receipts", "qa_batch_parent",
    "qa_scope_ref", "qa_scope_fingerprint", "qa_projection_baselines", "solution_decisions", "solution_consultation",
}


def require_version(payload: dict[str, Any]) -> None:
    """schema 2直接拒绝旧格式；不会把缺版本、布尔或字符串版本静默升级。"""
    if type(payload.get("schema_version")) is not int or payload["schema_version"] != 2:
        raise TaskGraphError("schema_version must be integer 2; old formats are not accepted")
    validate_task_source(payload)


def decode_tasks(payload: dict[str, Any], *, handoff: bool = False, root: Path | None = None,
                 builtin_catalog: dict | None = None) -> list[Task]:
    require_version(payload)
    raw_tasks = payload.get("tasks")
    if not isinstance(raw_tasks, list):
        raise TaskGraphError("tasks must be an array")
    typed_raw_tasks: list[dict[str, Any]] = []
    ui_task_present = False
    for index, raw in enumerate(raw_tasks):
        if not isinstance(raw, dict):
            raise TaskGraphError(f"tasks[{index}] must be an object")
        typed_raw_tasks.append(raw)
        ui_task_present = ui_task_present or raw.get("surface_kind") in ("production_ui", "design_ui")
    prototype_paths = resolve_ui_contract(payload, ui_task_present)
    standards_contract = resolve_standards_contract(payload, builtin_catalog=builtin_catalog)
    design_standards_root = (
        standards_contract["root"] if standards_contract is not None else None
    )
    design_standard_fingerprints = {
        path: leaf["content_fingerprint"]
        for path, leaf in (
            standards_contract["leaves"].items()
            if standards_contract is not None
            else ()
        )
        if leaf["domain"] == "design"
    }
    if design_standards_root is not None and prototype_paths:
        # 原型已经并入统一设计权威分支。运行时快照只能冻结这个由适配器推导的
        # 单一目录，不能重新声明一个平行或更宽的设计路径。
        expected_prototype_root = f"{design_standards_root}/prototype"
        if prototype_paths != (expected_prototype_root,):
            raise TaskGraphError(
                "ui_contract.prototype_paths must equal "
                "standards_contract.root/prototype"
            )

    if "native_closeout" in payload:
        from lib.harness.settlement.closeout import validate_metadata
        validate_metadata(payload, typed_raw_tasks)
    tasks: list[Task] = []
    scopes = request_scopes(payload)
    for index, raw in enumerate(typed_raw_tasks):
        unknown = set(raw) - GRAPH_FIELDS - PLAN_ONLY_FIELDS
        if unknown:
            raise TaskGraphError(
                f"tasks[{index}] has unsupported field(s): {', '.join(sorted(unknown))}"
            )
        missing = GRAPH_FIELDS - set(raw)
        if missing:
            raise TaskGraphError(
                f"tasks[{index}] is missing scheduler field(s): {', '.join(sorted(missing))}"
            )
        if "controlled_document_projection" in raw:
            from lib.harness.dispatch.document_projection import paths, validate
            decision = validate(raw["controlled_document_projection"])
            if raw["task_type"] != "writer":
                raise TaskGraphError("controlled_document_projection belongs to a Writer")
            access = raw.get("controlled_document_access")
            if root is not None and isinstance(access, dict):
                paths(root, access.get("adapter"), decision)
            assessment = raw.get("handoff_assessment")
            if raw.get("workflow_level") == "Full" and isinstance(assessment, dict):
                expected = "required" if decision["change_type"] != "none" else "not_required"
                if assessment.get("documentation") != expected:
                    raise TaskGraphError("handoff_assessment conflicts with controlled_document_projection")
        if not handoff and raw.get("workflow_level") != "Full":
            raise TaskGraphError("graph tasks require workflow_level Full; Light uses a single task pack")
        # 原图、单包、交接与修订共用命令语法。只有自足 Writer 另要求非空，
        # 历史图及只读观察任务仍可没有命令或以空列表表示无需运行命令。
        if "verification_commands" in raw:
            if not isinstance(raw["verification_commands"], list):
                raise TaskGraphError("verification_commands must be an array")
            for command in raw["verification_commands"]:
                validate_command(command, "verification_commands")
        validate_plan_contract(raw, index, prototype_paths, design_standards_root,
                                scopes.get(raw["request_id"]) if isinstance(raw["request_id"], str) else None)
        validate_ui_change(
            raw,
            index,
            prototype_paths,
            design_standards_root,
            design_standard_fingerprints,
            payload.get("requirements_fingerprint"),
        )
        validate_standards_access(raw, index, standards_contract)
        task_id = raw["id"]
        request_id = raw["request_id"]
        task_type = raw["task_type"]
        state = raw["state"]
        if not all(isinstance(value, str) for value in (task_id, request_id, task_type, state)):
            raise TaskGraphError(f"tasks[{index}] scalar scheduler fields must be strings")
        gates = string_list(raw["gates"], f"tasks[{index}].gates")
        task_intent.validate_intent(raw)
        business_confirmation(raw)
        validate_visual_record(payload, raw)
        # Full保留需求确认；Light不会因复用校验器而被提升为Full。UI及保护路径的
        # 专用门禁仍由各自原校验器执行，此处不为Light增加绕过分支。
        if task_type == "writer" and raw.get("workflow_level") == "Full" and "requirements_approved" not in gates:
            raise TaskGraphError(f"tasks[{index}] writer requires requirements_approved")
        tasks.append(
            Task(
                id=task_id,
                request_id=request_id,
                task_type=task_type,
                depends_on=string_list(raw["depends_on"], f"tasks[{index}].depends_on"),
                blocks=string_list(raw["blocks"], f"tasks[{index}].blocks"),
                gates=gates,
                owned_paths=string_list(raw["owned_paths"], f"tasks[{index}].owned_paths"),
                semantic_locks=string_list(
                    raw["semantic_locks"], f"tasks[{index}].semantic_locks"
                ),
                state=state,
                agent_retired=raw.get("agent_retired", False),
                qa_batch_parent=raw.get("qa_batch_parent"),
                qa_batch_writers=string_list(raw["qa_batch"].get("writer_ids"), f"tasks[{index}].qa_batch.writer_ids")
                if isinstance(raw.get("qa_batch"), dict) else (),
            )
        )
    validate_scoped_tasks(payload, design_standards_root, root)
    validate_decisions(payload, for_handoff=handoff and any(
        task.get("workflow_level") == "Full" for task in typed_raw_tasks))
    if not handoff:
        validate_ui_dependencies(typed_raw_tasks, prototype_paths)
    from lib.harness.qa.foundation import validate_contract
    validate_contract(payload, handoff=handoff)
    # 原生ID只作身份元数据；退役标记仅排除后续派发，不另存宿主存活或任务状态。
    validate_references(typed_raw_tasks)
    return tasks
