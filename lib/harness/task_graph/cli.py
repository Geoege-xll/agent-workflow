"""通过 JSON 快照为 PM 提供确定性的任务图门禁。

原有查询保持只读；显式 init/update/task 操作可创建内部快照、更新或导出任务包，不派发
Agent、不运行验证、不写项目计划，也不生成批准或 QA 结论。
"""

from __future__ import annotations

import argparse
import copy
from dataclasses import replace
from contextlib import nullcontext
import json
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lib.harness.task_graph import task_intent
from lib.harness.dispatch.continuation import HOSTS, OBSERVED_STATES, continuation
from lib.harness.task_graph.fields import (
    EXCEPTIONAL_GATE_RE, SHA256_RE, nonempty_string, paths_overlap, string_list,
)
from lib.harness.task_graph.model import (
    TaskGraphError, effective_dispatch_capacity, _qa_ready, _ready, _request_closure, validated_index,
)
from lib.harness.task_graph.snapshot import decode_tasks as _tasks, require_version
from lib.harness.task_graph.standards import resolve_standards_contract
from lib.harness.task_graph.surfaces import resolve_ui_contract, validate_plan_contract, validate_ui_change
from lib.hosts.dispatch_contract import DEFAULT_DISPATCH, DispatchPolicy, bound_export_reference
from lib.hosts.factory import dispatch_policy, handoff_policy, packaged_host
from lib.harness.task_graph.request_scope import request_scopes
from lib.harness.task_graph.solution_confirmation import bind_decisions, validate_decisions
from lib.documents.standard_paths import builtin_source_path
from lib.runtime.task_sources import project_root, validate_task_source
from lib.harness.qa.verification_inputs import command_fingerprints
from lib.delivery.worktree_policy import WorktreePolicyError, integration_ready, validate_execution
from lib.harness.task_graph.writer_prerequisites import business_confirmation, require_writer, reviewed_business_confirmations, writer_blockers

if TYPE_CHECKING:
    from lib.harness.dispatch.historical_evidence import HistoricalSupplementAuthority


PACK_FIELDS = {"native_closeout", "solution_approval_sources", "schema_version", "task", "standards_contract", "approved_gates", "request_scope",
               "requirements_fingerprint", "ui_contract", "runtime_binding", "reviewed_ui_changes",
               "qa_checkpoint", "qa_checkpoint_fingerprint", "qa_document_base", "reviewed_solution_decisions",
               "reviewed_business_confirmations", "qa_supplemental_writers", "acceptance_targets", "project_reading"}
REVIEWED_UI_FIELDS = {"id", "task_type", "role", "surface_kind", "workflow_level",
                      "qa_scope", "ui_change", "owned_paths", "gates", "audit_surfaces"}


def _reviewed_ui_change(writer: dict) -> dict:
    # 首签、独立签收和 PM 复核通常位于不同进程。字段白名单是集合，不能将其
    # 随机迭代顺序写进受摘要保护的包。只固定新投影的键序，保留原合同和列表顺序。
    return {key: copy.deepcopy(writer[key]) for key in sorted(REVIEWED_UI_FIELDS) if key in writer}


def pack_snapshot(payload: dict[str, Any]) -> dict[str, Any]:
    """将单包归一为仅供现有校验/更新核心使用的快照，不发布第二份图。

    调度边只存在于Full图；交接消费者不复制兄弟任务，也不能从引用重建兄弟历史。
    Light保留同一个Task.state，因此首次绑定、CAS与退役规则无需另造生命周期。
    """
    require_version(payload)
    if set(payload) - PACK_FIELDS or not isinstance(payload.get("task"), dict):
        raise TaskGraphError("schema 2 task pack must contain one task and only current contract fields")
    if not isinstance(payload.get("standards_contract"), dict):
        raise TaskGraphError("self-contained task pack requires standards_contract")
    result = {key: copy.deepcopy(value) for key, value in payload.items() if key != "task"}
    if "request_scope" in payload:
        result["request_scope"] = request_scopes(payload)
    task = copy.deepcopy(payload["task"])
    if task.get("workflow_level") == "Light" and (task.get("depends_on") or task.get("blocks")):
        raise TaskGraphError("Light single pack must not declare graph dependencies")
    task.setdefault("depends_on", [])
    task.setdefault("blocks", [])
    task.setdefault("semantic_locks", [])
    task.setdefault("gates", [])
    if task.get("workflow_level") == "Light":
        # Light 可以直接写成独立单包；不要求用户手算待决门，也不借此授予批准。
        bind_decisions(task)
    result.update(tasks=[task], request_id=task.get("request_id"), capacity=1,
                  active_paths=[], active_semantic_locks=[])
    return result


def replace_pack_task(payload: dict[str, Any], task: dict[str, Any], *,
                      approved_gates: list[str] | None = None,
                      solution_sources: dict | None = None,
                      standards_contract: dict | None = None) -> dict[str, Any]:
    """写回同一Light单包，剔除仅为核心校验补出的空调度边。"""
    result = copy.deepcopy(payload)
    result["task"] = copy.deepcopy(task)
    if solution_sources is not None:
        if solution_sources:
            result["solution_approval_sources"] = copy.deepcopy(solution_sources)
        else:
            result.pop("solution_approval_sources", None)
    if approved_gates is not None:
        result["approved_gates"] = copy.deepcopy(approved_gates)
    if standards_contract is not None:
        result["standards_contract"] = copy.deepcopy(standards_contract)
    if payload["task"].get("task_type") == "qa" and task.get("task_type") == "read_only":
        # 原QA包先按完整合同校验，不能先丢审查范围再把伪造元数据当作有效输入。
        # 仅records的临时就绪副本不携带QA专属字段；正式写回仍是qa，因此其范围
        # 不经过本分支，原包/导出/验收和verify-ui-scope的防伪逻辑保持完整。
        _execute("validate", payload)
        result.pop("reviewed_ui_changes", None)
        result.pop("acceptance_targets", None)
        result.pop("project_reading", None)
        result.pop("reviewed_business_confirmations", None)
        result.pop("reviewed_solution_decisions", None)
        result.pop("qa_document_base", None)
        result.pop("qa_supplemental_writers", None)
        result.pop("qa_checkpoint", None)
        result.pop("qa_checkpoint_fingerprint", None)
    for field in ("depends_on", "blocks", "semantic_locks", "gates"):
        if field not in payload["task"] and not result["task"].get(field):
            result["task"].pop(field, None)
    return result


def reviewed_solutions(writers: list[dict], source: dict) -> list[dict]:
    """独立 QA 只接收当前检查点的决定。相同请求和正文共享一条批准，保留实际采用者。

    approval_gate 精确定位原图 approved_gates 条目。早期记录没有用户消息引用时
    不补造一条；有真实来源的新记录同时传递 source_ref，供按原材料复核。
    """
    from lib.harness.task_graph.solution_confirmation import decision_gates
    sources = source.get("solution_approval_sources", {})
    reviewed = {}
    for writer in sorted(writers, key=lambda item: item["id"]):
        gates = decision_gates(writer)
        for decision in writer.get("solution_decisions", []):
            gate = gates[decision["id"]]
            item = reviewed.setdefault(gate, dict(request_id=writer["request_id"], **decision,
                                                  approval_gate=gate, writer_ids=[]))
            item["writer_ids"].append(writer["id"])
            if gate in sources:
                item["source_ref"] = sources[gate]
    return sorted(reviewed.values(), key=lambda item: (item["request_id"], item["id"]))


def validate_reviewed_solutions(pack: dict) -> None:
    """用正常 Writer 的请求/ID/正文编码复算批准，拒绝替换来源、重复决定和越界 Writer。"""
    from lib.harness.task_graph.solution_confirmation import decision_gates
    items = pack["reviewed_solution_decisions"]
    if pack["task"]["task_type"] != "qa" or not isinstance(items, list):
        raise TaskGraphError("reviewed_solution_decisions requires a QA pack and decision array")
    seen = set()
    for item in items:
        required = {"id", "content", "approval_gate", "request_id", "writer_ids"}
        if not isinstance(item, dict) or set(item) not in (required, required | {"source_ref"}):
            raise TaskGraphError("incomplete reviewed_solution_decisions entry")
        key = {"id": item["id"], "content": item["content"]}
        gate = decision_gates({"task_type": "writer", "request_id": item["request_id"],
                               "solution_decisions": [key]})[item["id"]]
        writers = item["writer_ids"]
        identity = (item["request_id"], item["id"])
        if (identity in seen or item["approval_gate"] != gate or gate not in pack.get("approved_gates", [])
                or ("source_ref" in item) != (gate in pack.get("solution_approval_sources", {}))
                or item.get("source_ref") != pack.get("solution_approval_sources", {}).get(gate)
                or not isinstance(writers, list) or not writers
                or any(not isinstance(value, str) or not value.strip() for value in writers)
                or writers != sorted(set(writers))
                or "qa_checkpoint" in pack and not set(writers) <= set(pack["qa_checkpoint"]["writer_ids"])):
            raise TaskGraphError("QA decision does not match its approved source or reviewed Writers")
        seen.add(identity)


def _project_writer_rules(payload: dict, writer: dict, contract: dict) -> None:
    """只隔离正式 QA 补录新加的规则。旧图无增量依据时保留完整的原叶和原顺序。"""
    from lib.harness.task_graph import records

    additions: dict[str, set[str]] = {}
    for task in payload["tasks"]:
        for item in records.qa_supplement_receipts(task):
            receipt = records.decode(item[len(records.QA_STANDARDS_SUPPLEMENT_PREFIX):])
            if not isinstance(receipt, dict) or "added_rules" not in receipt:
                continue
            if (set(receipt) != {"task_pack", "handoff", "rule_ids", "added_rules"}
                    or task.get("workflow_level") != "Full" or not task.get("agent_ref")
                    or not isinstance(receipt["added_rules"], dict)):
                raise TaskGraphError("QA additions require the original Full Reviewer")
            missing = set(string_list(receipt["rule_ids"], "QA rules"))
            reviewed = {doc["path"]: set(doc["rule_ids"])
                        for doc in task.get("controlled_document_access", {}).get("documents", [])
                        if doc["mode"] != "skip"}
            for path, rules in receipt["added_rules"].items():
                added = set(string_list(rules, "QA additions"))
                if not added or not added <= reviewed.get(path, set()) & missing:
                    raise TaskGraphError("QA additions must match the same reviewed source and rules")
                additions.setdefault(path, set()).update(added)
    if not additions:
        return
    selected = {doc["path"]: set(doc["rule_ids"])
                for doc in writer.get("controlled_document_access", {}).get("documents", [])}
    protected = {policy["rule_id"] for policy in contract["protected_paths"]
                 if any(paths_overlap(path, policy["path"]) for path in writer["owned_paths"])}
    for leaf in contract["leaves"]:
        path = leaf["path"]
        if path in additions:
            required = set(contract[f"required_{leaf['domain']}_rule_ids"])
            omit = additions[path] - required - protected - selected.get(path, set())
            leaf["rule_ids"] = [rule for rule in leaf["rule_ids"] if rule not in omit]


def export_task_pack(payload: dict[str, Any], task_id: str, *, root: Path | None = None,
                     require_current_qa: bool = False, freezing_qa_scope: bool = False,
                     record_path: Path | None = None) -> dict[str, Any]:
    """由当前已校验图导出唯一任务及适用依据，不携带其他任务或完整 PM 会话。"""
    pack, _ = task_pack_with_review_scope(payload, task_id, root=root, require_current_qa=require_current_qa,
                                          freezing_qa_scope=freezing_qa_scope, record_path=record_path)
    return pack


def task_pack_with_review_scope(payload: dict, task_id: str, *, root: Path | None = None,
                                require_current_qa: bool = False, freezing_qa_scope: bool = False,
                                record_path: Path | None = None, builtin_catalog: dict | None = None,
                                historical_supplements: HistoricalSupplementAuthority | None = None,
                                accepted_files: dict | None = None,
                                ) -> tuple[dict, str | None]:
    """从同一次权威读取返回交接包与实际审查范围，不把 Reviewer 轮次当作返工。"""
    scope_fingerprint = None
    _execute("validate", payload, root=root, builtin_catalog=builtin_catalog)
    matches = [task for task in payload["tasks"] if task["id"] == task_id]
    if len(matches) != 1:
        raise TaskGraphError(f"unknown task ID: {task_id}")
    task = matches[0]
    if "qa_batch_parent" in task and not task.get("qa_batch"):
        raise TaskGraphError("completed batch requires a fresh freeze before another review")
    task_intent.check_delivery(payload, task)
    require_writer(payload, task, root)
    result = {"schema_version": 2, "task": copy.deepcopy(task_intent.handoff_task(task))}
    if task.get("writer_projection") == "forward_dependencies":
        # 权威图已检查双向一致性。下游新增依赖不改变本 Writer 的前置、权限或
        # 工作范围，保持签收包稳定；本项 depends_on、语义锁和其他合同照常交接。
        result["task"]["blocks"] = []
    scopes = request_scopes(payload)
    if task["request_id"] in scopes:
        result["request_scope"] = scopes[task["request_id"]]
    if "requirements_fingerprint" in payload:
        result["requirements_fingerprint"] = payload["requirements_fingerprint"]
    # 规范仍以原图为唯一权威；导出只投影当前任务已声明的读取来源。QA审查本请求
    # 闭包的Writer，因此保留该闭包所需规则，而不把整图其他请求的规范一起交接。
    relevant = [task]
    ordinary_qa = False
    request_qa = False
    if task["task_type"] == "qa":
        from lib.harness.qa.foundation import (checkpoint, fingerprint, is_ordinary_reviewer, request_fingerprints,
                                       review_supplements, verify_frozen_scope)
        ordinary_qa = is_ordinary_reviewer(task)
        if ordinary_qa:
            from lib.harness.qa.batches import reviewed_writers
            relevant = reviewed_writers(payload, task, builtin_catalog=builtin_catalog)
            result["qa_checkpoint"] = {"kind": task.get("qa_batch", {}).get("kind", "request"),
                                       "writer_ids": [item["id"] for item in relevant]}
            # 反向依赖和运行锁只服务权威图调度；其他请求新增下游不应使同一审查失效。
            result["task"]["blocks"] = []
            result["task"]["semantic_locks"] = []
            result["task"].pop("handoff_assessment", None)
        else:
            selected = checkpoint(payload, task, root=root)
            result["qa_checkpoint"] = selected
            if selected["kind"] == "foundation":
                scope_fingerprint = fingerprint(payload, task, root=root)
                result["qa_checkpoint_fingerprint"] = scope_fingerprint
            relevant = [item for item in payload["tasks"] if item["id"] in selected["writer_ids"]]
        request_qa = result["qa_checkpoint"]["kind"] in {"request", "batch"}
        if request_qa and not ordinary_qa and "qa_scope_ref" not in task and task["request_id"] not in payload.get("worktree_integrations", {}):
            # 分阶段请求可没有普通 QA 的冻结差异。只在实际单仓存在提交时把该
            # Git 对象写入最终独立包，以便后来核对 Writer 范围外的 PM 文档前像。
            from lib.runtime.task_sources import project_root
            from lib.delivery.worktree_cli import git
            repo = project_root(root)
            if (repo / ".git").exists():
                revision = git(repo, "rev-parse", "--verify", "--quiet", "HEAD^{commit}", allowed=(0, 1)).decode().strip()
                if revision:
                    result["qa_document_base"] = revision
        from lib.harness.qa.acceptance import target
        result["acceptance_targets"] = [target(item) for item in relevant if item["task_type"] == "writer"]
        decisions = reviewed_solutions(relevant, payload)
        if decisions:
            result["reviewed_solution_decisions"] = decisions
        relevant = relevant or [task]
        # 受审项可能来自非 UI Writer；只传受审者的完整例外及关联门，不带完整兄弟任务。
        exceptions = reviewed_business_confirmations(relevant)
        if exceptions:
            result["reviewed_business_confirmations"] = exceptions
        # 只投影请求闭包中生产 Writer 的审查合同，不给 QA 写权限或复制其他任务。
        result["reviewed_ui_changes"] = [_reviewed_ui_change(item) for item in relevant
                                         if item.get("surface_kind") == "production_ui"]
    domains = {domain for item in relevant for domain in (
        ("design",) if item.get("surface_kind") == "design_ui" else
        ("engineering", "design") if item.get("surface_kind") == "production_ui" else ("engineering",))}
    sources = {document["path"] for item in relevant
               for document in item.get("controlled_document_access", {}).get("documents", [])
               if not ordinary_qa or document["mode"] != "skip"}
    if ordinary_qa:
        # 原 Reviewer 的只读补派范围只进入自己的后续包，不进入其他 Writer 或请求。
        sources.update(document["path"] for document in task.get("controlled_document_access", {}).get("documents", [])
                       if document["mode"] != "skip" and document["rule_ids"])
    sources.update(ref["path"] for item in relevant
                   for ref in item.get("ui_change", {}).get("design_authority_refs", []))
    if "standards_contract" in payload:
        contract = copy.deepcopy(payload["standards_contract"])
        contract["leaves"] = [leaf for leaf in contract["leaves"] if leaf["path"] in sources or (
            not sources and leaf["domain"] in domains and builtin_source_path(leaf["path"]) is not None)]
        # 只读任务未显式选叶时仍携带其声明领域的当前依据；不生成不存在的规则源。
        if not contract["leaves"]:
            contract["leaves"] = [copy.deepcopy(leaf) for leaf in payload["standards_contract"]["leaves"] if leaf["domain"] in domains]
        if ordinary_qa and sources:
            rules = {rule for item in [task, *relevant]
                     for document in item.get("controlled_document_access", {}).get("documents", [])
                     if document["mode"] != "skip" for rule in document["rule_ids"]}
            rules.update(policy["rule_id"] for policy in contract["protected_paths"]
                         if any(paths_overlap(path, policy["path"]) for item in relevant for path in item["owned_paths"]))
            # 同一权威叶子可能被多个请求采用；只保留当前 Writer 所采用的规则，
            # 不让其他请求增加同一叶的选读条款改变当前包。规则文件的字节仍冻结。
            for leaf in contract["leaves"]:
                leaf["rule_ids"] = sorted(set(leaf["rule_ids"]) & rules)
        elif task["task_type"] == "writer" and task["workflow_level"] == "Full":
            _project_writer_rules(payload, task, contract)
        for domain in ("engineering", "design"):
            available = {rule for leaf in contract["leaves"] if leaf["domain"] == domain for rule in leaf["rule_ids"]}
            contract[f"required_{domain}_rule_ids"] = [rule for rule in contract[f"required_{domain}_rule_ids"] if domain in domains and rule in available]
        scopes = [path for item in relevant for path in item["owned_paths"]]
        contract["protected_paths"] = [policy for policy in contract["protected_paths"] if any(paths_overlap(path, policy["path"]) for path in scopes)]
        result["standards_contract"] = contract
        if task["task_type"] == "qa":
            from lib.documents.project_reading import review_hints
            reading_tasks = [task, *relevant]
            if hints := review_hints(reading_tasks, contract):
                result["project_reading"] = hints
    if (any(item.get("surface_kind") in {"production_ui", "design_ui"} for item in relevant)
            and "ui_contract" in payload):
        result["ui_contract"] = copy.deepcopy(payload["ui_contract"])
    # Reviewer自己的gates通常为空；仍须保留本请求闭包实际采用的批准，才能审查
    # 视觉/上游例外的来源。该集合只投影已有批准，不替任何任务生成新授权。
    relevant_gates = {gate for item in [task, *relevant] for gate in item["gates"]}
    result["approved_gates"] = [gate for gate in payload.get("approved_gates", []) if gate in relevant_gates]
    approval_sources = {gate: ref for gate, ref in payload.get("solution_approval_sources", {}).items()
                        if gate in result["approved_gates"]}
    if approval_sources:
        result["solution_approval_sources"] = approval_sources
    if request_qa:
        result["approved_gates"].sort(key=lambda gate: (gate != "requirements_approved", gate))
        if "standards_contract" not in result:
            raise TaskGraphError("self-contained task pack requires standards_contract")
        if require_current_qa and not relevant_gates <= set(result["approved_gates"]):
            raise TaskGraphError("request QA requires the current Writer and Reviewer approvals")
        writers = [item for item in relevant if item["task_type"] == "writer"]
        supplements = (review_supplements(payload, task, writers, root=root, record_path=record_path,
                                        standards_contract=result["standards_contract"],
                                        historical=historical_supplements) if ordinary_qa else [])
        if supplements:
            result["qa_supplemental_writers"] = supplements
            from lib.harness.task_graph import records
            supplemental_ui = []
            design_rules = set()
            for row in supplements:
                body = records.read_record(Path(row["record"]["path"]), root=root)
                if records.digest(body) != row["record"]["sha256"]:
                    raise TaskGraphError("supplemental Writer changed before acceptance projection")
                original = records.decode(body)
                writer = next(item for item in original["tasks"] if item["id"] == row["task_id"])
                result["acceptance_targets"].append(target(writer))
                reading_tasks.append(writer)
                if writer["surface_kind"] == "production_ui":
                    if result.setdefault("ui_contract", original["ui_contract"]) != original["ui_contract"]:
                        raise TaskGraphError("supplemental production Writers require a common UI contract")
                    supplemental_ui.append(_reviewed_ui_change(writer))
                    design_rules.update(original["standards_contract"]["required_design_rule_ids"])
            if supplemental_ui:
                result["reviewed_ui_changes"].extend(supplemental_ui)
                result["task"]["audit_surfaces"] = sorted(
                    set(result["task"].get("audit_surfaces", [])) | {"ui", "accessibility"})
                from lib.harness.qa.foundation import review_gates
                gates = review_gates(task, writers, result)
                result["approved_gates"] = sorted(gates, key=lambda gate: (gate != "requirements_approved", gate))
                design_rules.update(payload["standards_contract"]["required_design_rule_ids"])
                available = {rule for leaf in contract["leaves"] if leaf["domain"] == "design"
                             for rule in leaf["rule_ids"]}
                if not design_rules <= available:
                    raise TaskGraphError("supplemental production UI requires reviewed mandatory design rules")
                contract["required_design_rule_ids"] = sorted(design_rules)
            if hints := review_hints(reading_tasks, result["standards_contract"]):
                result["project_reading"] = hints
        fingerprint, scope_fingerprint = request_fingerprints(
            payload, task, writers, result, root=root, require_current=require_current_qa or freezing_qa_scope,
            supplements=supplements, accepted_files=accepted_files)
        result["qa_checkpoint_fingerprint"] = fingerprint
        if ((ordinary_qa or "qa_scope_ref" in task) and task["request_id"] not in payload.get("worktree_integrations", {})
                and (require_current_qa or freezing_qa_scope)):
            verify_frozen_scope(task, writers, scope_fingerprint, freezing=freezing_qa_scope, supplements=supplements)
        if freezing_qa_scope:
            result["task"]["qa_scope_fingerprint"] = scope_fingerprint
    _execute("validate", result, root=root, builtin_catalog=builtin_catalog)
    return result, scope_fingerprint


def export_current_task_pack(payload: dict[str, Any], task_id: str, *, root: Path | None,
                             record_path: Path | None = None) -> dict[str, Any]:
    """Project the exact member using the original Full or standalone Light export rules."""
    if "task" not in payload:
        return export_task_pack(payload, task_id, root=root, record_path=record_path)
    if payload["task"]["id"] != task_id or payload["task"].get("workflow_level") != "Light":
        raise TaskGraphError("single-pack task requires the authoritative Light task")
    snapshot = pack_snapshot(payload)
    task = snapshot["tasks"][0]
    validate_decisions(snapshot, for_handoff=True)
    task_intent.check_delivery(snapshot, task)
    require_writer(snapshot, task, root)
    if task["task_type"] == "qa" and "qa_scope_ref" in task:
        from lib.harness.qa.foundation import verify_light_scope
        verify_light_scope(task, root=root)
    exported = replace_pack_task(payload, task_intent.handoff_task(task))
    exported.pop("native_closeout", None)
    return exported


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Validate and evaluate a PM task graph JSON snapshot.")
    parser.add_argument(
        "command",
        choices=("validate", "ready", "qa-ready", "capacity", "init", "update", "task", "fingerprints", "scratch", "cleanup-scratch", "continuation", "verify-ui-scope", "verify-solution-scope", "memory-screen"),
    )
    parser.add_argument("--input", type=Path, help="JSON graph or explicit init decisions; omit to read UTF-8 JSON from stdin")
    parser.add_argument("--source", type=Path, help="scope authority or original PM user message rollout for pm-takeover")
    parser.add_argument("--patch", help="update patch JSON file, or - for stdin")
    parser.add_argument("--expect-sha256", help="old output fingerprint for writes, or prior metadata snapshot for scratch deletion")
    parser.add_argument("--task-id", help="existing task to export")
    parser.add_argument("--host", choices=HOSTS, help="current native host, only for continuation")
    parser.add_argument("--observed-state", choices=OBSERVED_STATES, help="PM's current native observation, only for continuation")
    parser.add_argument("--claude-event", type=Path, help="当前终止通知对应的同 ID 单条原生 JSON 事件，仅限 continuation")
    parser.add_argument("--output", type=Path, help="explicit new graph or task-pack output; never created by default")
    parser.add_argument("--root", type=Path, help="explicit root for initialization, selected file fingerprints or scratch workspace")
    parser.add_argument("--select", action="append", default=[], help="select an existing receipt fingerprint-map field")
    parser.add_argument("--pm-id", help="登记后重排、独立原型导出、请求清理或局部接手的原 PM 身份")
    parser.add_argument("--check-command", help="仅 fingerprints 使用：核对当前单包中这条命令声明的文件输入")
    parser.add_argument("--request-id", help="request identifier for deterministic scratch workspace allocation/cleanup")
    parser.add_argument("--all", action="store_true", help="clean all managed scratch workspaces for the project root")
    parser.add_argument("--dry-run", action="store_true", help="preview an update replan or scratch cleanup without writes")
    parser.add_argument("--keep", action="append", default=[], help="retain an exact existing scratch-relative regular file; repeat as needed")
    return parser


def read_claude_event(path: Path | None) -> dict[str, Any] | None:
    """双入口复用有界、安全的记录读取；只接收调用方明确指定的一条事件，不发现或遍历会话。"""
    if path is None:
        return None
    from lib.harness.task_graph.records import decode, read_record
    event = decode(read_record(path))
    if not isinstance(event, dict):
        raise TaskGraphError("--claude-event requires a single native event object")
    return event


def _read_payload(command: str, path: Path | None) -> dict[str, Any]:
    from lib.harness.task_graph.records import decode, read_record
    try:
        # 有路径的就绪查询与更新共用同一份权威原件。stdin 没有登记身份，
        # 即使项目里有同请求的持久原件，也只计算调用方提交的快照。
        if path is None:
            raw = sys.stdin.read()
        elif command in {"ready", "qa-ready"}:
            raw = read_record(path, root=project_root(None))
        else:
            raw = path.read_text(encoding="utf-8")
        value = decode(raw)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise TaskGraphError(f"cannot read task graph JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise TaskGraphError("task graph input must be a JSON object")
    return value


def _nonnegative_integer(payload: dict[str, Any], key: str) -> int:
    value = payload.get(key)
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise TaskGraphError(f"{key} must be an integer >= 0")
    return value


def _positive_integer(payload: dict[str, Any], key: str) -> int:
    value = _nonnegative_integer(payload, key)
    if value < 1:
        raise TaskGraphError(f"{key} must be an integer >= 1")
    return value


def _execute(command: str, payload: dict[str, Any], *, root: Path | None = None,
             record_path: Path | None = None, builtin_catalog: dict | None = None,
             reviewer_id: str | None = None) -> dict[str, Any]:
    if command == "capacity":
        return {
            "capacity": effective_dispatch_capacity(
                configured_subagents=_positive_integer(payload, "configured_subagents") if "configured_subagents" in payload else None,
                configured_writers=_positive_integer(payload, "configured_writers") if "configured_writers" in payload else None,
                host_available_subagents=_nonnegative_integer(
                    payload, "host_available_subagents"
                ),
                active_subagents=_nonnegative_integer(payload, "active_subagents")
                if "active_subagents" in payload or "configured_subagents" in payload else 0,
                active_writers=_nonnegative_integer(payload, "active_writers")
                if "active_writers" in payload or "configured_writers" in payload else 0,
            )
        }

    is_pack = "task" in payload
    snapshot = pack_snapshot(payload) if is_pack else payload
    if is_pack:
        # Full交接包的依赖已在权威图中校验；只保留当前任务做局部合同核验，
        # 不向接收方复制依赖任务，也不拿单包假冒请求级READY/QA-ready证据。
        snapshot["tasks"][0]["depends_on"] = []
        snapshot["tasks"][0]["blocks"] = []
        if command != "validate" and payload["task"].get("workflow_level") == "Full":
            raise TaskGraphError("Full readiness queries require the authoritative graph")
        if payload["task"].get("task_type") == "writer":
            task_intent.validate_writer_handoff(payload["task"])
    tasks = _tasks(snapshot, handoff=is_pack, root=root, builtin_catalog=builtin_catalog)
    indexed = validated_index(tasks)
    if is_pack:
        checkpoint = payload.get("qa_checkpoint")
        handoff_task = payload["task"]
        foundation = handoff_task.get("foundation_task_id")
        from lib.harness.qa.foundation import is_ordinary_reviewer
        ordinary = is_ordinary_reviewer(handoff_task)
        if "qa_document_base" in payload and (not foundation or not isinstance(checkpoint, dict)
                or checkpoint.get("kind") != "request" or not isinstance(payload["qa_document_base"], str)
                or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", payload["qa_document_base"])):
            raise TaskGraphError("qa_document_base requires a final Foundation QA pack and Git commit")
        if foundation or ordinary and ("qa_checkpoint" in payload or "qa_checkpoint_fingerprint" in payload):
            if (not isinstance(checkpoint, dict) or set(checkpoint) != {"kind", "writer_ids"}
                    or checkpoint.get("kind") not in (("foundation", "request") if foundation else ("request", "batch"))
                    or not isinstance(checkpoint.get("writer_ids"), list)
                    or any(not isinstance(item, str) or not item for item in checkpoint["writer_ids"])
                    or checkpoint["writer_ids"] != sorted(set(checkpoint["writer_ids"]))
                    or foundation and foundation not in checkpoint["writer_ids"]
                    or not isinstance(payload.get("qa_checkpoint_fingerprint"), str)
                    or not SHA256_RE.fullmatch(payload["qa_checkpoint_fingerprint"])):
                raise TaskGraphError("Full QA pack requires a valid checkpoint and fingerprint")
        elif "qa_checkpoint" in payload or "qa_checkpoint_fingerprint" in payload:
            raise TaskGraphError("QA checkpoint metadata requires Full QA")
        if "qa_supplemental_writers" in payload:
            from lib.harness.qa.foundation import validate_supplements
            if not ordinary or not checkpoint or not payload["qa_supplemental_writers"]:
                raise TaskGraphError("supplemental Writers require an ordinary Full request QA checkpoint")
            validate_supplements(handoff_task, payload["qa_supplemental_writers"], pre_bind_pack=True)
    if is_pack and "project_reading" in payload:
        hints = payload["project_reading"]
        leaves = {leaf["path"] for leaf in payload["standards_contract"]["leaves"]
                  if not builtin_source_path(leaf["path"])}
        if (payload["task"]["task_type"] != "qa" or not isinstance(hints, dict) or not hints
                or set(hints) - leaves or any(v is not None and (not isinstance(v, list) or not v
                or not all(isinstance(q, str) and q.strip() for q in v)) for v in hints.values())):
            raise TaskGraphError("invalid QA project_reading projection")
    if is_pack and "acceptance_targets" in payload:
        from lib.harness.qa.acceptance import validate_targets
        validate_targets(payload)
    if is_pack and "reviewed_solution_decisions" in payload:
        validate_reviewed_solutions(payload)
    if is_pack and "reviewed_business_confirmations" in payload:
        checkpoint = payload.get("qa_checkpoint", {})
        rows = payload["reviewed_business_confirmations"]
        if (payload["task"]["task_type"] != "qa" or not isinstance(rows, list) or not rows
                or not checkpoint and payload["task"].get("workflow_level") != "Light"):
            raise TaskGraphError("reviewed_business_confirmations requires the current QA checkpoint")
        seen = set()
        for row in rows:
            if (not isinstance(row, dict) or set(row) != {"writer_id", "request_id", "gates", "additional_business_confirmation"}
                    or not isinstance(row["writer_id"], str) or row["writer_id"] in seen
                    or checkpoint and row["writer_id"] not in checkpoint["writer_ids"]
                    or not checkpoint and row["request_id"] != payload["task"]["request_id"]
                    or not isinstance(row["request_id"], str) or not row["request_id"].strip()
                    or not isinstance(row["gates"], list) or len(row["gates"]) != 1
                    or not isinstance(row["gates"][0], str) or not EXCEPTIONAL_GATE_RE.fullmatch(row["gates"][0])
                    or row["gates"][0] not in payload.get("approved_gates", [])):
                raise TaskGraphError("reviewed_business_confirmations must identify a reviewed Writer and its exact exceptional gate")
            seen.add(row["writer_id"])
            business_confirmation(row)
    if is_pack and payload["task"].get("foundation_task_id") and "reviewed_ui_changes" not in payload:
        raise TaskGraphError("Foundation QA pack requires complete reviewed_ui_changes")
    if is_pack and "reviewed_ui_changes" in payload:
        # 交接包中的投影只能由 QA 消费；逐项复用生产路由校验，防止格式合法但
        # 不完整或伪造的依据成为审查依据。实际请求范围仍以权威图及其导出字节为准。
        if payload["task"].get("task_type") != "qa":
            raise TaskGraphError("reviewed_ui_changes is only valid for QA packs")
        reviewed = payload["reviewed_ui_changes"]
        if not isinstance(reviewed, list):
            raise TaskGraphError("reviewed_ui_changes must be an array")
        prototype_paths = resolve_ui_contract(payload, bool(reviewed))
        contract = resolve_standards_contract(payload, builtin_catalog=builtin_catalog)
        root = contract["root"] if contract else None
        fingerprints = {path: leaf["content_fingerprint"] for path, leaf in
                        (contract["leaves"].items() if contract else ())
                        if leaf["domain"] == "design"}
        seen = set()
        for index, item in enumerate(reviewed):
            optional = {"qa_scope"} if isinstance(item, dict) and item.get("workflow_level") == "Light" else set()
            if (not isinstance(item, dict) or set(item) - REVIEWED_UI_FIELDS
                    or REVIEWED_UI_FIELDS - set(item) - optional):
                raise TaskGraphError("reviewed_ui_changes entries require complete production writer fields")
            if item["task_type"] != "writer" or item["surface_kind"] != "production_ui":
                raise TaskGraphError("reviewed_ui_changes entries must describe production writers")
            identity = nonempty_string(item["id"], "reviewed_ui_changes.id")
            if identity in seen:
                raise TaskGraphError("reviewed_ui_changes contains duplicate writer IDs")
            seen.add(identity)
            # 受审投影上文已限定为生产 Writer；这里不能继承独立设计单包的准入范围。
            validate_plan_contract(item, index, prototype_paths, root, request_scope=None)
            validate_ui_change(item, index, prototype_paths, root, fingerprints,
                                payload.get("requirements_fingerprint"))
        reviewed_writer_ids = set(payload.get("qa_checkpoint", {}).get("writer_ids", []))
        reviewed_writer_ids.update(row["task_id"] for row in payload.get("qa_supplemental_writers", []))
        if payload.get("qa_checkpoint") and (foundation and not seen or not seen <= reviewed_writer_ids):
            raise TaskGraphError("QA checkpoint must include its production UI review scope")
        if reviewed and not {"ui", "accessibility"}.issubset(
            string_list(payload["task"].get("audit_surfaces"), "QA audit_surfaces")
        ):
            raise TaskGraphError("production UI QA requires ui and accessibility audit surfaces")
    if not is_pack:
        # 请求闭包可能包含跨请求的共享 Writer；统一 QA 必须覆盖其中的界面和无障碍。
        for raw in snapshot["tasks"]:
            if raw["task_type"] != "qa":
                continue
            closure = _request_closure(indexed, raw["request_id"])
            if any(item["id"] in closure and item.get("task_type") == "writer"
                   and item.get("surface_kind") == "production_ui" for item in snapshot["tasks"]):
                surfaces = set(string_list(raw.get("audit_surfaces"), "QA audit_surfaces"))
                if not {"ui", "accessibility"}.issubset(surfaces):
                    raise TaskGraphError("production UI QA requires ui and accessibility audit surfaces")
    if not is_pack:
        validate_execution(payload)
    if command == "validate":
        return {"status": "valid"}
    if command == "ready":
        if not is_pack:
            from lib.harness.qa.foundation import current_request_receipt, is_full_reviewer
            # 原图可保留早期 QA_PASSED 供追溯；调度只把当前可校验的验收视为完成依赖。
            stale = {task["id"] for task in snapshot["tasks"] if is_full_reviewer(task)
                     and task["state"] == "QA_PASSED"
                     and not current_request_receipt(snapshot, task, root=root, record_path=record_path)}
            pending = list(stale)
            while pending:
                for child in indexed[pending.pop()].blocks:
                    if child not in stale:
                        stale.add(child)
                        pending.append(child)
            for key in stale:
                indexed[key] = replace(indexed[key], state="BLOCKED")
        return {
            "ready": _foundation_ready(snapshot, _ready(
                indexed,
                approved_gates=set(
                    string_list(snapshot.get("approved_gates", []), "approved_gates")
                ),
                active_paths=set(string_list(snapshot.get("active_paths"), "active_paths")),
                active_semantic_locks=set(
                    string_list(
                        snapshot.get("active_semantic_locks"), "active_semantic_locks"
                    )
                ),
                capacity=len(tasks),
            ), root=root, record_path=record_path)
        }
    request_id = snapshot.get("request_id")
    if not isinstance(request_id, str) or not request_id.strip():
        raise TaskGraphError("request_id must be a non-empty string")
    if request_scopes(snapshot).get(request_id) in ("discussion_only", "prototype_only"):
        # 设计结果由页面自查和用户视觉确认收口，即使该 Writer 已完成，也没有生产验收。
        return {"qa_ready": False, "request_id": request_id}
    # 分支各自验证成功不等于组合正确；只有 worktree 分支额外检查集成证据。
    from lib.harness.qa.foundation import checkpoint, is_review_only_original, review_supplements
    from lib.harness.qa import batches
    qa = next((task for task in snapshot["tasks"] if task["task_type"] == "qa"
               and task["request_id"] == request_id and (task["id"] == reviewer_id if reviewer_id is not None
                                                        else "qa_batch_parent" not in task)), None)
    if reviewer_id is not None and not qa:
        raise TaskGraphError("qa-ready requires the exact same-request Reviewer")
    if qa and batches.completed(qa):
        return {"qa_ready": False, "request_id": request_id}
    closure = _request_closure(indexed, request_id)
    if qa and (qa.get("foundation_task_id") or qa.get("qa_batch")):
        ids = set(checkpoint(snapshot, qa, root=root)["writer_ids"])
        ready = _qa_ready(indexed, request_id, closure, writer_ids=ids)
    elif qa and is_review_only_original(snapshot, qa) and record_path is not None:
        ids = closure
        ready = bool(qa.get("qa_scope_ref") and review_supplements(
            snapshot, qa, [], root=root, record_path=record_path, standards_contract=snapshot["standards_contract"]))
    else:
        ids = closure
        ready = _qa_ready(indexed, request_id, closure) and (not qa or all(
            batches.completed(task) for task in batches.reviewers(snapshot, qa)))
    # 历史构建状态仍可阅读；原型返工、阶段回执过期或缺批准时不能继续发起新的正式审查。
    ready = ready and not any(writer_blockers(snapshot, item, root, review_request=request_id) for item in snapshot["tasks"]
                              if item["id"] in ids and item["task_type"] == "writer")
    return {"qa_ready": ready and integration_ready(payload, request_id),
            "request_id": request_id}


def _foundation_ready(payload: dict[str, Any], candidates: list[str], *, root: Path | None = None,
                      record_path: Path | None = None) -> list[str]:
    """在原依赖、批准、锁规则上检查实际方案前置交付和 Foundation 阶段证据。"""
    selected = set(candidates)
    blocked = {item["id"] for item in payload["tasks"] if item["id"] in selected and writer_blockers(payload, item, root)}
    eligible = [task_id for task_id in candidates if task_id not in blocked]
    capacity = _nonnegative_integer(payload, "capacity")
    first = eligible[:capacity]
    if not first or record_path is None:
        return first
    from lib.harness.task_graph.shared_solution_records import filter_ready
    # 有名额不代表已通过共享方案门。优先复核原先会查询的候选；只有其中一项被挡下
    # 才从原始排序的后续候选补足名额。普通图和已批准的首批不额外读取任何成员。
    ready = filter_ready(record_path, payload["tasks"], first)
    remaining = capacity - len(ready)
    if remaining and len(eligible) > capacity:
        later = filter_ready(record_path, payload["tasks"], eligible[capacity:])
        ready.extend(later[:remaining])
    return ready


def _verify_solution_scope(pack: dict, source: dict, *, record_path: Path | None = None) -> None:
    """按原图或同请求 Light Writer 单包回验，防止省略未列出的非 UI 决定或批准出处。"""
    _execute("validate", pack)
    _execute("validate", source)
    qa = pack.get("task", {})
    if qa.get("task_type") != "qa":
        raise TaskGraphError("solution scope verification requires a QA pack")
    if "task" in source:
        writer = source["task"]
        if (qa.get("workflow_level") != "Light" or writer.get("workflow_level") != "Light"
                or qa["request_id"] != writer["request_id"] or writer["task_type"] != "writer"):
            raise TaskGraphError("Light solution verification requires the same request's Writer pack")
        expected = reviewed_solutions([writer], source)
        expected_business = reviewed_business_confirmations([writer])
    else:
        exported = export_task_pack(source, qa["id"], record_path=record_path)
        if any(qa.get(key) != exported["task"].get(key) for key in ("request_id", "role", "agent_alias", "agent_ref")):
            raise TaskGraphError("QA solution scope Reviewer differs from authoritative graph")
        expected = exported.get("reviewed_solution_decisions", [])
        expected_business = exported.get("reviewed_business_confirmations", [])
    if pack.get("reviewed_business_confirmations", []) != expected_business:
        raise TaskGraphError("QA business confirmations differ from their authoritative source")
    if (pack.get("reviewed_solution_decisions", []) != expected
            or any(row["approval_gate"] not in source.get("approved_gates", []) for row in expected)):
        raise TaskGraphError("QA solution decisions differ from their authoritative source")


def _verify_ui_scope(pack: dict[str, Any], source: dict[str, Any], *, record_path: Path | None = None) -> None:
    """对照现存权威来源确认生产界面范围；单包自报的空列表不能证明完整性。"""
    _execute("validate", pack)
    if "task" not in pack or pack["task"].get("task_type") != "qa" or pack["task"].get("role") != "xy-qa":
        raise TaskGraphError("UI scope verification requires a QA task pack")
    _execute("validate", source)
    qa = pack["task"]
    if "task" in source:
        # Light 没有图，来源必须是同请求的当前生产 Writer 单包，不能用 QA 自报代替。
        writer = source["task"]
        if (qa.get("workflow_level") != "Light" or writer.get("workflow_level") != "Light"
                or writer.get("task_type") != "writer" or writer.get("surface_kind") != "production_ui"
                or writer.get("request_id") != qa.get("request_id")):
            raise TaskGraphError("Light UI scope requires the same request's production writer pack")
        expected = [_reviewed_ui_change(writer)]
        expected_decisions = reviewed_solutions([writer], source)
        expected_business = reviewed_business_confirmations([writer])
        expected_contract = source.get("ui_contract")
        expected_requirements = source.get("requirements_fingerprint")
    else:
        if qa.get("workflow_level") != "Full":
            raise TaskGraphError("Full graph cannot serve as Light UI scope source")
        exported = export_task_pack(source, qa.get("id"), record_path=record_path)
        if any(exported["task"].get(field) != qa.get(field)
               for field in ("id", "request_id", "task_type", "role", "agent_alias")):
            raise TaskGraphError("QA identity does not match the authoritative graph")
        expected = exported["reviewed_ui_changes"]
        expected_decisions = exported.get("reviewed_solution_decisions", [])
        expected_business = exported.get("reviewed_business_confirmations", [])
        expected_contract = exported.get("ui_contract")
        expected_requirements = exported.get("requirements_fingerprint")
    if "task" not in source and (pack.get("acceptance_targets") != exported.get("acceptance_targets")
            or pack.get("project_reading") != exported.get("project_reading")
            or pack.get("qa_supplemental_writers") != exported.get("qa_supplemental_writers")
            or pack.get("qa_checkpoint") != exported.get("qa_checkpoint")
            or pack.get("qa_checkpoint_fingerprint") != exported.get("qa_checkpoint_fingerprint")):
        raise TaskGraphError("QA checkpoint differs from its authoritative source")
    if expected_business != pack.get("reviewed_business_confirmations", []):
        raise TaskGraphError("QA business confirmations differ from their authoritative source")
    if (expected_decisions != pack.get("reviewed_solution_decisions", [])
            or any(row["approval_gate"] not in source.get("approved_gates", []) for row in expected_decisions)):
        raise TaskGraphError("QA solution decisions differ from their authoritative source")
    if source.get("runtime_binding") != pack.get("runtime_binding"):
        raise TaskGraphError("UI scope source and QA pack runtime bindings differ")
    if request_scopes(source).get(qa["request_id"]) != pack.get("request_scope"):
        raise TaskGraphError("QA request_scope differs from its authoritative source")
    if (not expected or pack.get("reviewed_ui_changes") != expected
            or pack.get("ui_contract") != expected_contract
            or pack.get("requirements_fingerprint") != expected_requirements):
        raise TaskGraphError("QA production UI scope differs from its authoritative source")
    if not {"ui", "accessibility"}.issubset(qa.get("audit_surfaces", [])):
        raise TaskGraphError("production UI QA requires ui and accessibility audit surfaces")


def main() -> int:
    args = _parser().parse_args()
    try:
        if args.pm_id is not None and args.command not in {"task", "update", "cleanup-scratch", "pm-takeover", "pm-return"}:
            raise TaskGraphError("--pm-id applies only to standalone prototype task export and request cleanup")
        if args.check_command is not None and (args.command != "fingerprints" or not args.check_command.strip()):
            raise TaskGraphError("--check-command requires fingerprints and an exact nonempty command")
        if args.claude_event and (args.command != "continuation" or args.host != "claude"):
            raise TaskGraphError("--claude-event applies only to Claude continuation")
        if args.dry_run and args.command not in {"cleanup-scratch", "update"}:
            raise TaskGraphError("--dry-run applies only to cleanup-scratch or an update replan")
        if args.keep and args.command != "cleanup-scratch":
            raise TaskGraphError("--keep applies only to cleanup-scratch")
        if args.command == "memory-screen":
            if not args.root or any((args.output, args.source, args.patch, args.select, args.expect_sha256,
                                     args.task_id, args.host, args.observed_state, args.request_id, args.all)):
                raise TaskGraphError("memory-screen requires --root and an optional --input only")
            from lib.documents.knowledge import screen_memory
            from lib.harness.task_graph import records
            validate_task_source({}, root=args.root)
            selection = records.decode(records.read_record(args.input)) if args.input else {}
            result = screen_memory(project_root(args.root), selection)
        elif args.command in {"verify-ui-scope", "verify-solution-scope"}:
            if (not args.input or not args.source or any((args.patch, args.expect_sha256,
                    args.task_id, args.host, args.observed_state, args.output, args.root,
                    args.select, args.request_id, args.all))):
                raise TaskGraphError(f"{args.command} requires --input and --source only")
            from lib.harness.task_graph import records
            pack_body, source_body = records.read_record(args.input), records.read_record(args.source)
            verify_scope = _verify_ui_scope if args.command == "verify-ui-scope" else _verify_solution_scope
            verify_scope(records.decode(pack_body), records.decode(source_body), record_path=args.source)
            result = {"status": "valid", "task_pack_sha256": records.digest(pack_body),
                      "source_sha256": records.digest(source_body)}
        elif args.source and args.command != "task" and not args.check_command:
            raise TaskGraphError("--source applies only to scope verification or Light QA export")
        elif args.command == "continuation":
            if (not args.input or not args.task_id or not args.host or not args.observed_state
                    or any((args.patch, args.expect_sha256, args.output, args.root, args.select, args.request_id, args.all))):
                raise TaskGraphError("continuation requires --input, --task-id, --host and --observed-state only")
            payload = _read_payload(args.command, args.input)
            _execute("validate", payload)
            tasks = [payload["task"]] if "task" in payload else payload["tasks"]
            matches = [task for task in tasks if task["id"] == args.task_id]
            if not matches:
                raise TaskGraphError(f"unknown task ID: {args.task_id}")
            result = continuation(matches[0], args.host, args.observed_state,
                                  claude_event=read_claude_event(args.claude_event))
        elif args.host or args.observed_state:
            raise TaskGraphError("--host and --observed-state apply only to continuation")
        elif args.command in {"init", "update", "task", "fingerprints", "scratch", "cleanup-scratch"}:
            result = _record_command(args)
        else:
            if any((args.patch, args.expect_sha256, args.task_id and args.command != "qa-ready", args.output, args.root, args.select, args.request_id, args.all)):
                raise TaskGraphError("record-operation options do not apply to read-only queries")
            payload = _read_payload(args.command, args.input)
            result = _execute(args.command, payload, record_path=args.input, reviewer_id=args.task_id)
    except (TaskGraphError, WorktreePolicyError, OSError, UnicodeError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    if args.command == "cleanup-scratch" and result.get("status") == "failed":
        # 删除可能已部分发生；保留完整的实际成功计数，并让调用者收到非零退出码。
        print(json.dumps(result, ensure_ascii=False, sort_keys=True), file=sys.stderr)
        return 2
    if args.command == "update" and args.dry_run and result["status"] == "blocked":
        print(json.dumps(result, ensure_ascii=False, sort_keys=True), file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    if args.command == "fingerprints" and not result["matched"]:
        return 1
    return 0


def is_standalone_prototype(payload: dict) -> bool:
    """只收紧新启用的 Light 仅原型原件；导出的 Full 单包仍由原图管理。"""
    return (payload.get("request_scope") == "prototype_only" and isinstance(payload.get("task"), dict)
            and payload["task"].get("workflow_level") == "Light")


def publish_task_update(path, root, payload, body, expected, patch, *,
                        policy: DispatchPolicy = DEFAULT_DISPATCH, check_replan=None):
    """Validate and publish unregistered graph edits with compare-and-swap."""
    from lib.harness.task_graph import records

    if records.digest(body) != expected:
        raise TaskGraphError("graph fingerprint differs from --expect-sha256")
    if isinstance(patch, dict) and "supplement_qa_standards" in patch:
        raise TaskGraphError("standards supplement requires a new approved revision")
    historical_fail = records.historical_fail_operation(patch)
    if historical_fail is not None and "task" in payload:
        raise TaskGraphError("historical QA FAIL requires the registered authoritative original graph")
    # AGY 的首次身份只能由宿主核验原生回执。公开 update 同时服务 Light 和 Full，
    # 不能通过改写 --host、伪造领取字段或用已经 RUNNING 的旧图绕开此检查。
    # 已有引用由原更新协议处理，因此历史读取、同值重放和其它宿主保持兼容。
    # 独占历史恢复不包含首绑或领取操作，原图在 records.update 内按历史规则验证后才可使用任务字段。
    if (historical_fail is None and isinstance(patch, dict)
            and isinstance(patch.get("tasks"), dict)):
        for task in ([payload["task"]] if "task" in payload else payload["tasks"]):
            operation = patch["tasks"].get(task["id"])
            if isinstance(operation, dict):
                from lib.harness.qa.batches import reviewers
                if "accept_batch" in operation or ("accept_request" in operation and (
                        task.get("qa_batch_receipts") or task.get("qa_batch_parent") or reviewers(payload, task))):
                    raise TaskGraphError("batch review requires the original native QA settlement")
                freeze = operation.get("freeze_qa_scope")
                if isinstance(freeze, dict) and ("batch_writer_ids" in freeze or task.get("qa_batch_receipts")
                                                 or task.get("qa_batch_parent") or reviewers(payload, task)):
                    raise TaskGraphError("batch scope requires writer-to-qa and the exact current diff")
                policy.guard_public_update(task, operation)
    if "task" in payload:
        if payload["task"].get("workflow_level") != "Light":
            raise TaskGraphError("Full task updates require the authoritative graph")
        if not isinstance(patch, dict) or set(patch) - {
                "tasks", "refresh_documents", "approve_solutions", "revoke_solutions", "supplement_qa_standards"}:
            raise TaskGraphError("Light update supports only its current task, refresh_documents or solution approval updates")
        # 独立仅原型的领取和首次绑定要有当前 PM的完整准入／身份核对。
        # 这个调用标志仅来自池锁内的内存调用；公开 JSON、CLI 选项和环境不授予它。
        if is_standalone_prototype(payload):
            task = payload["task"]
            changes = patch.get("tasks")
            operation = changes.get(task["id"]) if isinstance(changes, dict) else None
            if isinstance(operation, dict):
                fields = operation.get("set")
                first_binding = isinstance(fields, dict) and "agent_ref" in fields and "agent_ref" not in task
                if "claim" in operation or first_binding:
                    raise TaskGraphError("standalone prototype claim or first binding requires a verified session binding")
        # 仍调用同一个update核心和CAS发布，不保存内部归一快照。
        def validate_single(command: str, value: dict[str, Any]) -> dict[str, Any]:
            current = replace_pack_task(payload, value["tasks"][0], approved_gates=value.get("approved_gates"),
                                        solution_sources=value.get("solution_approval_sources", {}),
                                        standards_contract=value["standards_contract"])
            return _execute(command, current, root=root)
        updated_snapshot = records.update(pack_snapshot(payload), patch, root, validate_single, record_sha=expected,
                                          original_path=path)
        updated = replace_pack_task(payload, updated_snapshot["tasks"][0],
                                    approved_gates=updated_snapshot.get("approved_gates"),
                                    solution_sources=updated_snapshot.get("solution_approval_sources", {}),
                                    standards_contract=updated_snapshot["standards_contract"])
    else:
        updated = records.update(payload, patch, root,
                                 lambda command, graph: _execute(command, graph, root=root, record_path=path),
                                 record_sha=expected, original_path=path,
                                 check_replan=check_replan)
    new_body = body if updated == payload else (json.dumps(updated, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    new_sha = records.digest(new_body)
    changed = records.publish(path, new_body, expected, root=root, task_update=patch)
    return {"updated": changed, "sha256": new_sha}


def _record_command(args: argparse.Namespace) -> dict[str, Any]:
    """按需加载记录工具，不改变现有纯计算 API 或只读查询的输出。"""
    from lib.harness.task_graph import records
    if args.root is not None:
        # scratch／普通文件指纹同样不能误用另一项目；检查一致性不授予核心读取权。
        validate_task_source({}, root=args.root)
    if args.command in {"init", "task"} and args.output:
        from lib.harness.qa.document_policy import check_destination
        check_destination(project_root(args.root), args.output)
    if args.command in {"scratch", "cleanup-scratch"}:
        # 以当前代码所属实体包识别 AGY，不接受任务参数、角色或环境变量切换宿主。
        host = packaged_host()
        handoff = handoff_policy(host)
    if args.command == "scratch":
        if args.root is None or any((args.input, args.patch, args.expect_sha256, args.task_id, args.output, args.select, args.all)):
            raise TaskGraphError("scratch requires --root and accepts only --request-id")
        return records.scratch_workspace(args.root, args.request_id, handoff=handoff)
    if args.command == "cleanup-scratch":
        if args.root is None or any((args.input, args.patch, args.task_id, args.output, args.select)):
            raise TaskGraphError("cleanup-scratch requires --root and accepts --request-id/--all, --dry-run, --keep and --expect-sha256")
        from lib.harness.task_graph.records import ScratchCleanupError
        from lib.harness.dispatch.historical_evidence import cleanup_request, cleanup_unregistered
        root = project_root(args.root)
        try:
            if args.pm_id is not None:
                if args.all or not args.request_id:
                    raise TaskGraphError("registered request cleanup requires the exact --request-id")
                return cleanup_request(root, args.pm_id, args.request_id, dry_run=args.dry_run,
                                       keep=tuple(args.keep), expected=args.expect_sha256,
                                       handoff=handoff, installed=host)
            return cleanup_unregistered(root, args.request_id, remove_all=args.all, dry_run=args.dry_run,
                                        keep=tuple(args.keep), expected=args.expect_sha256, handoff=handoff)
        except ScratchCleanupError as exc:
            return exc.report
    if args.request_id or args.all:
        raise TaskGraphError("--request-id and --all apply only to scratch and cleanup-scratch")
    if args.command == "init":
        if args.root is None or args.output is None or any((args.patch, args.expect_sha256, args.task_id, args.select)):
            raise TaskGraphError("init requires --root and an explicit new --output; accepts only --input")
        from lib.harness.task_graph.initialize import initialize
        body = records.read_record(args.input, root=args.root) if args.input else sys.stdin.buffer.read()
        return initialize(records.decode(body), args.root, args.output,
                          lambda command, graph: _execute(command, graph, root=args.root),
                          input_path=args.input, input_body=body)
    root = project_root(args.root)
    body = records.read_record(args.input, root=root) if args.input else sys.stdin.buffer.read()
    payload = records.decode(body)
    if args.command == "fingerprints":
        if args.root is None or any((args.patch, args.output, args.task_id, args.expect_sha256)):
            raise TaskGraphError("fingerprints requires --root and accepts only --input/--select")
        if args.check_command:
            if not args.input or args.select or not isinstance(payload, dict) or "task" not in payload:
                raise TaskGraphError("--check-command requires the current single Task Pack and no --select")
            _execute("validate", payload, root=args.root)
            previous = records.decode(records.read_record(args.source)) if args.source else None
            if args.source and not isinstance(previous, dict):
                raise TaskGraphError("previous command fingerprints require an object")
            return command_fingerprints(args.root, payload, args.check_command, previous)
        return records.fingerprints(args.root, payload, args.select)
    if not args.input:
        raise TaskGraphError("update/task requires an existing --input graph")
    if not isinstance(payload, dict):
        raise TaskGraphError("task graph input must be a JSON object")
    if args.command == "update":
        if not args.patch or any((args.output, args.task_id, args.select)) or (
                not args.pm_id and not args.expect_sha256):
            raise TaskGraphError("update requires --patch and --expect-sha256 or registered replan --pm-id")
        expected = records.digest(body)
        if args.expect_sha256 is not None and args.expect_sha256 != expected:
            raise TaskGraphError("graph fingerprint differs from --expect-sha256")
        patch_body = sys.stdin.buffer.read() if args.patch == "-" else records.read_record(Path(args.patch))
        patch = records.decode(patch_body)
        context = nullcontext()
        if args.pm_id is not None:
            raise TaskGraphError("use the session Harness for changes to approved work")
        elif records.historical_fail_operation(patch) is None:
            _execute("validate", payload, root=args.root)
        with context as check:
            if args.dry_run:
                report = records.preview_replan(
                    payload, patch, root,
                    lambda command, graph: _execute(command, graph, root=root, record_path=args.input),
                    record_sha=expected, original_path=args.input, check_replan=check)
                if records.read_record(args.input, root=root) != body:
                    raise TaskGraphError("graph fingerprint changed during replan preflight")
                return report
            return publish_task_update(args.input, root, payload, body, expected, patch,
                                       policy=dispatch_policy(), check_replan=check)
    if args.pm_id is not None and not is_standalone_prototype(payload):
        raise TaskGraphError("--pm-id applies only to standalone prototype task export")
    _execute("validate", payload, root=args.root)
    if any((args.patch, args.select)):
        raise TaskGraphError("task accepts only --input, --task-id and explicit output options")
    if "task" in payload:
        if args.task_id or payload["task"].get("workflow_level") != "Light":
            raise TaskGraphError("single-pack task input requires Light and no --task-id")
        # 独立包同时是 Light 权威记录，validate/ready 允许保留待决定稿；task 是
        # Writer 交接出口，因此发布前必须核实每个当前方案均已获批。
        exported = export_current_task_pack(payload, payload["task"]["id"], root=args.root)
        if is_standalone_prototype(payload):
            if not args.pm_id or "claim_basis_sha256" not in payload["task"] or payload["task"]["state"] in task_intent.PENDING:
                raise TaskGraphError("standalone prototype handoff requires --pm-id and its claimed original pack")
            from lib.harness.dispatch.historical_evidence import check_handoff
            check_handoff(project_root(args.root), args.pm_id, args.input, records.digest(body))
    else:
        if not args.task_id:
            raise TaskGraphError("graph task export requires --task-id")
        exported = export_task_pack(payload, args.task_id, root=args.root, record_path=args.input)
    if args.source:
        # Light 没有权威图。仅从明示的同请求 Writer 原包派生可读批准，去掉模板里
        # 已经过时的决定。验收前仍可用 verify-solution-scope 对比这两份原始来源。
        source_body = records.read_record(args.source)
        source = records.decode(source_body)
        _execute("validate", source, root=args.root)
        writer = source.get("task", {})
        if (exported["task"].get("workflow_level") != "Light" or exported["task"]["task_type"] != "qa"
                or writer.get("workflow_level") != "Light" or writer.get("task_type") != "writer"
                or writer["request_id"] != exported["task"]["request_id"]):
            raise TaskGraphError("--source for task requires a Light QA and its same-request Light Writer")
        task_intent.check_delivery(pack_snapshot(source), writer)
        if writer.get("solution_decisions"):
            from lib.harness.task_graph.shared_solution_records import filter_ready
            if not filter_ready(args.source, [writer], [writer["id"]]):
                raise TaskGraphError("QA export requires current shared solution approvals")
        for field, rows in (("reviewed_solution_decisions", reviewed_solutions([writer], source)),
                            ("reviewed_business_confirmations", reviewed_business_confirmations([writer]))):
            if rows:
                exported[field] = rows
            else:
                exported.pop(field, None)
        # 只带入此 Writer 真正采用且已经批准的门；QA 模板上独立的自身门继续保留。
        wanted = set(writer.get("gates", [])) | {row["approval_gate"] for row in exported.get("reviewed_solution_decisions", [])}
        exported["approved_gates"] = sorted((wanted & set(source.get("approved_gates", [])))
                                            | (set(exported["task"].get("gates", [])) & set(exported.get("approved_gates", []))))
        sources = {gate: value for gate, value in source.get("solution_approval_sources", {}).items() if gate in wanted}
        if sources:
            exported["solution_approval_sources"] = sources
        else:
            exported.pop("solution_approval_sources", None)
        _verify_solution_scope(exported, source)
        if records.read_record(args.source) != source_body:
            raise TaskGraphError("Light Writer changed during QA export")
    if exported["task"].get("solution_decisions"):
        from lib.harness.task_graph.shared_solution_records import filter_ready
        chosen = exported["task"]
        if not filter_ready(args.input, [chosen], [chosen["id"]]):
            raise TaskGraphError("task requires current shared solution approval in every registered record")
    if args.output is None:
        if args.expect_sha256:
            raise TaskGraphError("--expect-sha256 requires an explicit --output")
        return exported
    if args.source and args.output.resolve() == args.source.resolve():
        raise TaskGraphError("QA export must preserve its original Light Writer")
    if (args.output.resolve() == args.input.resolve()
            or records.same_record(args.output, args.input) or not args.expect_sha256):
        raise TaskGraphError("task output must differ from graph and requires --expect-sha256 (or missing)")
    new_body = (json.dumps(exported, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if records.read_record(args.input) != body:
        raise TaskGraphError("graph changed during task export")
    # Light 原件与导出的交接包外形相同。原件已通过 AGY 领取及绑定时，允许
    # 合法地用最新同实例的引用刷新旧交接包；旧文件中的未证实身份不能据此变成新绑定。
    original = payload["task"] if "task" in payload else next(t for t in payload["tasks"] if t["id"] == args.task_id)
    if args.output.is_file():
        from lib.runtime.safe_text import read_file
        previous = read_file(args.output.absolute())
        if previous is not None and records.digest(previous) == args.expect_sha256:
            try:
                previous_record = records.decode(previous)
            except ValueError:
                previous_record = None
            if isinstance(previous_record, dict) and "native_closeout" in previous_record:
                raise TaskGraphError("task export cannot overwrite an original containing native closeout metadata")
    changed = records.publish(args.output, new_body, args.expect_sha256, root=root,
                              bound_export=bound_export_reference(original), policy=dispatch_policy())
    receipt = {"exported": changed, "sha256": records.digest(new_body), "graph_sha256": records.digest(body)}
    if original["task_type"] in {"read_only", "evidence"} and original["state"] == "RUNNING":
        # 导出位置属于交接回执，不进可变原图。仅原 PM 核实实际交付后才能把这份回执用于结算。
        receipt.update(task_pack={"path": str(args.output.absolute()), "sha256": receipt["sha256"]},
                       target={"record": str(args.input.absolute()), "request_id": original["request_id"],
                               "task_id": original["id"]},
                       next_action="Use the session Harness for current delivery and independent review")
    return receipt


if __name__ == "__main__":
    raise SystemExit(main())
