"""只读解析同任务结果结算证据，返回由原 records CAS 一次发布的字段。

该模块不派发、不查询原生宿主、不修改文件。PM负责核实实际原生观察与结果；
这里绑定其当前任务、完整接受包原字节、证据来源与验证约定，防止误用旧范围。
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
from typing import Any, Callable

from lib.harness.dispatch.continuation import validate_identity, validate_reference
from lib.harness.task_graph.request_scope import request_scopes
from lib.documents.standard_paths import builtin_source_path
from lib.harness.task_graph.model import TaskGraphError
from lib.runtime.task_sources import validate_task_source
from lib.harness.qa.verification_inputs import validate_command


SHA = re.compile(r"[0-9a-f]{64}\Z")
SETTLEMENT_PREFIX = "RESULT_VERIFIED settlement: "


def _object(value: Any, fields: set[str], label: str, *, optional: set[str] = frozenset()) -> dict:
    if not isinstance(value, dict) or set(value) - (fields | optional) or fields - set(value):
        raise TaskGraphError(f"{label} has missing or unsupported fields")
    return value


def _evidence(value: Any, read: Callable, label: str) -> bytes:
    """只读明确单文件，沿用4MiB、UTF-8包解析及链接/变化拒绝边界，不扫描目录。"""
    value = _object(value, {"path", "sha256"}, label)
    raw, sha = value["path"], value["sha256"]
    if (not isinstance(raw, str) or not raw or "\x00" in raw or not Path(raw).is_absolute()
            or str(Path(raw)) != raw or ".." in Path(raw).parts
            or not isinstance(sha, str) or not SHA.fullmatch(sha)):
        raise TaskGraphError(f"{label} requires an absolute path and lowercase byte SHA256")
    body = read(Path(raw))
    if hashlib.sha256(body).hexdigest() != sha:
        raise TaskGraphError(f"{label} fingerprint changed")
    if not body:
        raise TaskGraphError(f"{label} must reference non-empty evidence")
    return body


def _implementation_contract(task: dict) -> dict:
    """投影实例实际接受的实现合同，不把可追加的记录事实当成新实现范围。

    任务/请求/角色、目标、输入输出、路径、规范读取及验证约定均逐字段保留。
    acceptance_evidence承载PM后续记录的实际证据，handoff_assessment承载实际
    收尾判断；两者与state、退休状态同属记录元数据，不能要求实例为这些事实
    重新接受完整包。原生身份由外层独立核实，不能借此投影掩盖错绑。
    Light归一化补出的空调度字段只是同义表达，沿用原先的等价处理。
    """
    from lib.harness.task_graph.task_intent import CLAIM_FIELDS
    metadata = CLAIM_FIELDS | {"state", "agent_retired", "agent_ref", "handoff_assessment", "acceptance_evidence",
                               "revision_ack", "revision_result"}
    result = {key: value for key, value in task.items() if key not in metadata}
    for field in ("depends_on", "blocks", "gates", "semantic_locks"):
        result.setdefault(field, [])
    return result


def _record_tasks(value: Any) -> dict[str, dict]:
    """只识别schema 2记录；普通publish仍可写任意bytes/JSON，不引入新传输协议。"""
    if not isinstance(value, dict) or type(value.get("schema_version")) is not int or value["schema_version"] != 2:
        return {}
    tasks = [value["task"]] if "task" in value else value.get("tasks")
    if not isinstance(tasks, list) or any(not isinstance(task, dict) or not isinstance(task.get("id"), str)
                                         or not isinstance(task.get("task_type"), str) for task in tasks):
        return {}
    return {task["id"]: task for task in tasks}


def validate_new_settlement_sources(target: Path, before: bytes | None, after: bytes, *,
                                    read: Callable, decode: Callable) -> None:
    """在原CAS锁内拒绝本轮结算自毁证据，不回查所有历史收据。

    新文件、普通字节/JSON和未发生新结算的更新沿原publish语义。已生成收据是
    owner显式的不可变证据描述；只解析RUNNING→RESULT_VERIFIED新追加的一条。
    通过记录归属核对当前物理文件，涵盖迁移后的逻辑定位和大小写别名。
    最后一瞬的不合作外部替换仍受原发布边界限制，不宣称跨文件事务。
    """
    from lib.harness.task_graph.records import same_record

    if before is None:
        return
    try:
        old_tasks, new_tasks = _record_tasks(decode(before)), _record_tasks(decode(after))
    except (ValueError, UnicodeError):
        return
    for task_id, current in new_tasks.items():
        previous = old_tasks.get(task_id)
        if (previous is None or previous.get("state") != "RUNNING" or current.get("state") != "RESULT_VERIFIED"
                or previous.get("task_type") not in {"read_only", "evidence"}):
            continue
        old_evidence, evidence = previous.get("acceptance_evidence"), current.get("acceptance_evidence")
        if (not isinstance(old_evidence, list) or not isinstance(evidence, list)
                or len(evidence) != len(old_evidence) + 1 or evidence[:-1] != old_evidence
                or not isinstance(evidence[-1], str) or not evidence[-1].startswith(SETTLEMENT_PREFIX)):
            raise TaskGraphError("new result publication requires its exclusive settlement receipt")
        receipt = _object(decode(evidence[-1][len(SETTLEMENT_PREFIX):].encode("utf-8")),
                          {"schema_version", "agent_ref", "task_pack", "completion", "result", "verification"},
                          "settlement receipt", optional={"retire"})
        completion = _object(receipt["completion"], {"state", "agent_ref", "task_pack_sha256", "evidence"}, "receipt.completion")
        result = _object(receipt["result"], {"task_pack_sha256", "evidence"}, "receipt.result")
        if not isinstance(result["evidence"], list) or not isinstance(receipt["verification"], list):
            raise TaskGraphError("new settlement receipt must contain result and verification evidence arrays")
        references = [receipt["task_pack"], completion["evidence"], *result["evidence"]]
        for entry in receipt["verification"]:
            _object(entry, {"command", "exit_code", "evidence"}, "receipt.verification", optional={"expected"})
            references.append(entry["evidence"])
        checked = set()
        for reference in references:
            # 复用安全reader及SHA核验，避免路径在结算计算与发布之间已变化。
            # 同一独立日志可以被多个证据字段引用，但任何字段都不得别名目标。
            _object(reference, {"path", "sha256"}, "settlement source")
            if not isinstance(reference["path"], str) or not isinstance(reference["sha256"], str):
                raise TaskGraphError("settlement source requires a path and SHA string")
            key = (reference["path"], reference["sha256"])
            if key in checked:
                continue
            _evidence(reference, read, "settlement source")
            if same_record(Path(reference["path"]), target):
                raise TaskGraphError("settlement evidence must be physically independent from the record being published")
            checked.add(key)


def _overlap(first: str, second: str) -> bool:
    a, b = PurePosixPath(first).parts, PurePosixPath(second).parts
    return a[:min(len(a), len(b))] == b[:min(len(a), len(b))]


def _authority(payload: dict, task: dict) -> dict:
    """比较当前任务实际采用的权威，不要求Full接受包携带兄弟任务的标准。

    原导出器按任务读取来源、领域、owned范围投影标准；这里仅比较同一责任范围，
    不另行导出包、不读取兄弟会话，也不允许包自报标准覆盖覆写原记录的权威。
    """
    contract = copy.deepcopy(payload["standards_contract"])
    domains = {"design"} if task.get("surface_kind") == "design_ui" else {"engineering", "design"} if task.get("surface_kind") == "production_ui" else {"engineering"}
    sources = {doc["path"] for doc in task.get("controlled_document_access", {}).get("documents", [])}
    sources.update(ref["path"] for ref in task.get("ui_change", {}).get("design_authority_refs", []))
    selected = [leaf for leaf in contract["leaves"] if leaf["path"] in sources or (
        not sources and leaf["domain"] in domains and builtin_source_path(leaf["path"]) is not None)]
    contract["leaves"] = selected or [leaf for leaf in contract["leaves"] if leaf["domain"] in domains]
    for domain in ("engineering", "design"):
        available = {rule for leaf in contract["leaves"] if leaf["domain"] == domain for rule in leaf["rule_ids"]}
        key = f"required_{domain}_rule_ids"
        contract[key] = [rule for rule in contract[key] if domain in domains and rule in available]
    contract["protected_paths"] = [policy for policy in contract["protected_paths"]
                                   if any(_overlap(path, policy["path"]) for path in task["owned_paths"])]
    return contract


def settle_task(payload: dict, task: dict, value: Any, *, read: Callable, decode: Callable) -> dict:
    """返回结果态/证据/可选退休，发布仍由原update校验及CAS负责。

    completed是PM从实际原生工具核实后提供的观察；本地结构和哈希校验不能证明
    宿主确实运行、关闭或释放打开线程额度。未知或仍运行绝不按退休推定完成。
    """
    if task["task_type"] not in {"read_only", "evidence"} or task["state"] != "RUNNING":
        raise TaskGraphError("settle requires a RUNNING read_only or evidence task")
    validate_result(payload, task, value, read=read, decode=decode)
    # 已有acceptance_evidence承载最小来源绑定，不保存另一份状态或强制额外报告。
    summary = SETTLEMENT_PREFIX + json.dumps(value, ensure_ascii=False, sort_keys=True)
    fields = {"state": "RESULT_VERIFIED", "acceptance_evidence": [*task["acceptance_evidence"], summary]}
    if value.get("retire"):
        fields["agent_retired"] = True
    return fields


def validate_result(payload: dict, task: dict, value: Any, *, read: Callable, decode: Callable) -> None:
    """预检、提交和已结算回读使用相同的合同、原生身份和原始证据检查，不授予状态迁移。"""
    value = _object(value, {"schema_version", "agent_ref", "task_pack", "completion", "result", "verification"},
                    "settle", optional={"retire"})
    if type(value["schema_version"]) is not int or value["schema_version"] != 1:
        raise TaskGraphError("settle requires schema_version 1")
    reference = validate_reference(value["agent_ref"])
    if reference != task.get("agent_ref"):
        raise TaskGraphError("settle requires the original bound native agent_ref")
    if "retire" in value and not isinstance(value["retire"], bool):
        raise TaskGraphError("settle.retire must be a boolean")
    body = _evidence(value["task_pack"], read, "settle.task_pack")
    pack = decode(body)
    if (not isinstance(pack, dict) or type(pack.get("schema_version")) is not int
            or pack["schema_version"] != 2 or not isinstance(pack.get("task"), dict)
            or set(pack) - {"schema_version", "task", "standards_contract", "approved_gates", "requirements_fingerprint",
                            "runtime_binding", "ui_contract", "request_scope", "solution_approval_sources"}):
        raise TaskGraphError("settle requires a complete schema 2 Task Pack")
    # 3.0 接受包和原记录都必须属于当前插件/源码执行；不进入旧内容库补pin。
    # validate_task_source 仍是统一资源边界，存在旧字段时在调用它前明确失败关闭。
    if "runtime_binding" in pack or "runtime_binding" in payload:
        raise TaskGraphError("3.0 settlement rejects runtime_binding in accepted packs or records")
    validate_task_source(pack)
    validate_task_source(payload)
    accepted = pack["task"]
    if task.get("native_creation_host") == "codex":
        if "claim_basis_sha256" in accepted and accepted["claim_basis_sha256"] != task.get("claim_basis_sha256"):
            raise TaskGraphError("accepted Task Pack belongs to a different Codex claim")
        if "agent_ref" not in accepted:
            raise TaskGraphError("Codex settlement requires the Task Pack exported after binding")
    validate_identity(accepted)
    if (accepted.get("state") != "RUNNING"
            or ("agent_ref" in accepted and accepted["agent_ref"] != reference)
            or _implementation_contract(accepted) != _implementation_contract(task)):
        raise TaskGraphError("accepted Task Pack does not match the current task scope or identity")
    # 排除元数据只允许其合法变动，不能让不完整包或任意JSON冒充接受记录。
    # 原字节、completion/result/verification的来源与SHA仍在本函数和CAS发布锁
    # 内分别核验；这里不把当前可写记录转换成新的不可变接受证据。
    for recorded in (accepted, task):
        evidence = recorded.get("acceptance_evidence")
        if not isinstance(evidence, list) or any(not isinstance(item, str) or not item.strip() for item in evidence):
            raise TaskGraphError("accepted and current task acceptance_evidence must be string arrays")
    if pack.get("requirements_fingerprint") != payload.get("requirements_fingerprint"):
        raise TaskGraphError("accepted Task Pack requirements fingerprint changed")
    # 已接受的原始包必须与当前图里同一请求的范围一致；并行请求的范围无关。
    if request_scopes(pack).get(task["request_id"]) != request_scopes(payload).get(task["request_id"]):
        raise TaskGraphError("accepted Task Pack request_scope changed")
    # Light本身就是完整包；Full采用原导出器的任务相关权威投影。两种来源均只读。
    authority = payload["standards_contract"] if task["workflow_level"] == "Light" else _authority(payload, task)
    if pack.get("standards_contract") != authority:
        raise TaskGraphError("accepted Task Pack standards authority changed")
    gates = set(task.get("gates", []))
    if (not gates <= set(payload.get("approved_gates", []))
            or pack.get("approved_gates") != [gate for gate in payload.get("approved_gates", []) if gate in gates]):
        raise TaskGraphError("accepted Task Pack approvals do not match current required gates")
    sources = {gate: source for gate, source in payload.get("solution_approval_sources", {}).items() if gate in gates}
    if pack.get("solution_approval_sources", {}) != sources:
        raise TaskGraphError("accepted Task Pack solution approval sources changed")
    expected_ui = payload.get("ui_contract") if task.get("surface_kind") in {"production_ui", "design_ui"} else None
    if pack.get("ui_contract") != expected_ui:
        raise TaskGraphError("accepted Task Pack UI authority changed")

    completion = _object(value["completion"], {"state", "agent_ref", "task_pack_sha256", "evidence"}, "settle.completion")
    sha = value["task_pack"]["sha256"]
    if completion["state"] != "completed" or completion["agent_ref"] != reference or completion["task_pack_sha256"] != sha:
        raise TaskGraphError("native completion must match the original identity and accepted Task Pack SHA")
    _evidence(completion["evidence"], read, "settle.completion.evidence")
    result = _object(value["result"], {"task_pack_sha256", "evidence"}, "settle.result")
    if result["task_pack_sha256"] != sha or not isinstance(result["evidence"], list) or not result["evidence"]:
        raise TaskGraphError("result must bind the accepted Task Pack and non-empty evidence")
    for evidence in result["evidence"]:
        _evidence(evidence, read, "settle.result.evidence")
    verification = value["verification"]
    # 图和单包允许只读及证据任务省略命令。结算仍须提交验证数组，显式声明的命令也仍须逐条校验。
    commands = task.get("verification_commands", [])
    if (not isinstance(commands, list) or not isinstance(verification, list)
            or len(verification) != len(commands)):
        raise TaskGraphError("settle verification must cover each current command exactly once")
    for command, observed in zip(commands, verification):
        validate_command(command, "current verification command")
        entry = _object(observed, {"command", "exit_code", "evidence"}, "settle.verification", optional={"expected"})
        expected_command = command["run"] if isinstance(command, dict) else command
        if entry["command"] != expected_command or type(entry["exit_code"]) is not int:
            raise TaskGraphError("verification command or exit code is invalid")
        if isinstance(command, dict):
            # 预期负控/缺陷复现可以非零，但必须绑定原任务明确的expected约定；
            # 语义是否相符仍由PM核实实际证据，不能自动把任意非零解释成成功。
            if entry.get("expected") != command["expected"]:
                raise TaskGraphError("verification must bind the frozen expected outcome")
        elif entry["exit_code"] != 0 or "expected" in entry:
            raise TaskGraphError("verification failed; string commands require exit 0")
        _evidence(entry["evidence"], read, "settle.verification.evidence")
