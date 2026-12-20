"""校验任务图中的可选原生身份，并按 PM 当前观察提供只读续用建议。

原生工具仍由当前宿主暴露和执行。本模块不查询宿主、不发消息、不派发 Agent，
不保存另一份存活／权限／任务状态；ID 的形状校验也不能证明它真实存在。
"""

from __future__ import annotations

import hashlib
from typing import Any
import unicodedata
import re
from pathlib import PurePosixPath

from lib.harness.task_graph.model import TaskGraphError


HOSTS = ("codex", "claude", "antigravity")
OBSERVED_STATES = ("running", "idle", "cancelled", "missing", "unknown", "context_exhausted")
INTENTS = ("observe", "progress", "append", "independent")
CAPABILITIES = ("non_interrupting_message", "idle_followup")
MAX_AGENT_ID_LENGTH = 256
IDENTITY_FIELDS = frozenset({"workflow_level", "module", "role", "agent_alias", "instance_policy", "context_policy"})
ALIAS_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,127}\Z")
ALIAS_WORDS_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
MODULE_ALIAS_DIGEST_LENGTHS = (12, 16, 24, 32, 64)
ROLE_RE = re.compile(r"(?:default|xy-[a-z0-9]+(?:-[a-z0-9]+)*)\Z")
CLAUDE_EMPTY_SUMMARY = "Prompt is too long · automatic compaction failed: summarization produced empty response"


def new_responsibility_alias(module: str, role: str, *, digest_chars: int | None = None) -> str:
    """仅用于编写新任务；历史记录仍用原身份校验。"""
    if digest_chars is not None:
        name = "module-" + hashlib.sha256(module.encode("utf-8")).hexdigest()[:digest_chars]
    elif module == ".":
        name = "root"
    else:
        name = re.sub(r"[^a-z0-9]+", "-", module.lower()).strip("-")
        if not name or name == "root" or len(name) + len(role) - 2 > 128:
            name = "module-" + hashlib.sha256(module.encode("utf-8")).hexdigest()[:12]
    return name + "-" + role.removeprefix("xy-")


def validate_new_alias(task: dict[str, Any]) -> None:
    validate_identity(task)
    alias = task["agent_alias"]
    prefix = new_responsibility_alias(task["module"], task["role"])
    prefixes = [prefix]
    if task["module"] != ".":
        prefixes.extend(new_responsibility_alias(task["module"], task["role"], digest_chars=length)
                        for length in MODULE_ALIAS_DIGEST_LENGTHS)
    if not ALIAS_WORDS_RE.fullmatch(alias) or not any(
            alias == item or alias.startswith(item + "-") for item in prefixes):
        raise TaskGraphError(f"new task agent_alias must be {prefix} or {prefix}-<responsibility>")


def validate_identity(task: dict[str, Any]) -> None:
    """绑定职责别名与模块根；声明只约束交接，不证明宿主已隔离上下文。

    根模块`.`不是整个仓库写许可，实际授权仍由owned_paths及原有保护门禁限定。
    不接收继承/复制历史的替代策略，也不替调用方推断实际原生身份。
    """
    missing = IDENTITY_FIELDS - set(task)
    if missing:
        raise TaskGraphError("task is missing schema 2 identity field(s): " + ", ".join(sorted(missing)))
    if task["workflow_level"] not in ("Light", "Full"):
        raise TaskGraphError("workflow_level must be Light or Full")
    if task["instance_policy"] != "fresh" or task["context_policy"] != "handoff_only":
        raise TaskGraphError("schema 2 requires instance_policy fresh and context_policy handoff_only")
    for field, pattern in (("agent_alias", ALIAS_RE), ("role", ROLE_RE)):
        if not isinstance(task[field], str) or not pattern.fullmatch(task[field]):
            raise TaskGraphError(f"task {field} must be a bounded canonical identifier")
    if task["role"] == "default":
        surfaces = task.get("audit_surfaces")
        ui_audit = isinstance(surfaces, list) and any(surface in surfaces for surface in ("ui", "accessibility"))
        if (task.get("task_type") not in ("read_only", "evidence") or task.get("surface_kind") != "non_ui"
                or ui_audit):
            raise TaskGraphError("Codex default requires a non_ui read_only or evidence task")
        host = task.get("native_creation_host")
        reference = task.get("agent_ref")
        if (host not in (None, "codex")
                or isinstance(reference, dict) and reference.get("host") != "codex"):
            raise TaskGraphError("Codex default requires a Codex binding")
    module = task["module"]
    if (not isinstance(module, str) or not module.strip() or "\\" in module
            or PurePosixPath(module).is_absolute() or ".." in module.split("/")
            or any(char in module for char in "*?[]")
            or any(unicodedata.category(char).startswith("C") for char in module)
            or module != PurePosixPath(module).as_posix()):
        raise TaskGraphError("module must be a normalized project-relative module root (or .)")
    for path in task.get("owned_paths", []):
        if isinstance(path, str) and module != "." and not (
                path.rstrip("/") == module or path.startswith(module + "/")):
            raise TaskGraphError(f"owned_paths must stay inside module {module}: {path}")
    if "agent_retired" in task and not isinstance(task["agent_retired"], bool):
        raise TaskGraphError("agent_retired must be a boolean")
    if "handoff_assessment" in task:
        assessment = task["handoff_assessment"]
        if (not isinstance(assessment, dict)
                or set(assessment) != {"independent_qa", "documentation", "reason"}
                or any(assessment.get(key) not in ("required", "not_required")
                       for key in ("independent_qa", "documentation"))
                or not isinstance(assessment.get("reason"), str) or not assessment["reason"].strip()):
            raise TaskGraphError("handoff_assessment requires independent_qa, documentation and a non-empty reason")
        if task["workflow_level"] == "Full" and assessment["independent_qa"] != "required":
            raise TaskGraphError("Full handoff_assessment cannot waive independent QA")


def active(task: dict[str, Any]) -> bool:
    """沿用原任务图的活动语义：Writer 的 QA 已交接，显式 QA 的 QA 仍在审查。"""
    return task.get("state") in {"RUNNING", "STOP_REQUESTED"} or (
        task.get("task_type") == "qa" and task.get("state") == "QA"
    )


def validate_reference(value: Any, label: str = "agent_ref") -> dict[str, str]:
    """只接受有界原生 ID，不归一化或截断身份，避免不同身份被静默合并。

    原生 ID 可带路径分隔符（例如当前宿主的任务名），但不允许空白、控制字符
    或额外状态字段。真实 ID 必须来自 PM 已获授权的原生派发结果。
    """
    if not isinstance(value, dict) or set(value) != {"host", "agent_id"}:
        raise TaskGraphError(f"{label} must contain exactly host and agent_id")
    host, agent_id = value["host"], value["agent_id"]
    if host not in HOSTS:
        raise TaskGraphError(f"{label}.host must be codex, claude or antigravity")
    if (not isinstance(agent_id, str) or not 1 <= len(agent_id) <= MAX_AGENT_ID_LENGTH
            or any(char.isspace() or unicodedata.category(char).startswith("C") for char in agent_id)):
        raise TaskGraphError(f"{label}.agent_id must be 1..256 characters without whitespace or controls")
    return value


def validate_references(tasks: list[dict[str, Any]]) -> None:
    """同图仅允许池绑定时形成的单链，独立原件的历史还须在准入时核对私有回执。

    已完成历史引用只作追溯，不能据此证明另一个任务已获派发或角色授权。
    该不变量在整个更新结果上校验，避免多任务补丁或重入 RUNNING 绕过冲突。
    """
    owners = {}
    aliases: dict[str, tuple[str, str]] = {}
    for task in tasks:
        validate_identity(task)
        binding = (task["module"], task["role"])
        if aliases.setdefault(task["agent_alias"], binding) != binding:
            raise TaskGraphError("agent_alias cannot drift between module or role bindings")
        if "agent_ref" not in task:
            continue
        reference = validate_reference(task["agent_ref"], f"task {task.get('id')}.agent_ref")
        key = (reference["host"], reference["agent_id"])
        owners.setdefault(key, []).append(task)
    for group in owners.values():
        if len(group) == 1:
            continue
        # 仅认可同类、同角色、同宿主的串行领取。禁止分叉、环、无主历史及同实例双占。
        chain = {row.get("native_predecessor"): row for row in group}
        row = chain.pop(None, None)
        valid = len(chain) == len(group) - 1 and sum(map(active, group)) <= 1
        for _ in group:
            if (not row or row.get("native_creation_host") != row["agent_ref"]["host"]
                    or not row.get("claim_basis_sha256") or row["role"] != group[0]["role"]
                    or row["task_type"] != group[0]["task_type"]):
                valid = False
                break
            row = chain.pop(row["claim_basis_sha256"], None)
        if not valid or chain:
            raise TaskGraphError("agent_ref is shared across tasks (including history)")


def check_binding(before: dict[str, Any], reference: Any) -> None:
    """首次绑定只补记已经运行的任务；已绑定身份仅允许同值幂等。

    先看补丁前状态，防止把 DECLARED→RUNNING 与首次绑定合在一起当作真实
    原生派发观察。换绑或清空须回到 PM 解决实际身份问题，不能静默覆盖历史。
    """
    validate_reference(reference)
    if "agent_ref" in before:
        if before["agent_ref"] != reference:
            raise TaskGraphError("existing agent_ref cannot be replaced or cleared")
    elif (before.get("agent_retired") and before.get("state") != "STOP_REQUESTED") or not active(before):
        raise TaskGraphError("first agent_ref binding requires an existing RUNNING task or explicit qa task in QA")


def _claude_context_exhausted(event: Any, reference: dict[str, str], host: str) -> bool:
    """仅判别 PM 从当前终止通知定位的单条原生事件；来源和时序仍由 PM 核实。

    转述、工具返回和成功压缩也可能带相同文字，不能对全文做关键词搜索。
    先核对原生身份，传错实例时拒绝整个查询，避免把另一实例的空闲状态用于续发。
    """
    if (host != "claude" or not isinstance(event, dict)
            or event.get("agentId") != reference["agent_id"]):
        raise TaskGraphError("Claude event must match the current bound native agent ID")
    message = event.get("message")
    if (event.get("type") != "assistant" or event.get("isSidechain") is not True
            or event.get("isApiErrorMessage") is not True or event.get("error") != "invalid_request"
            or not isinstance(message, dict) or message.get("model") != "<synthetic>"):
        return False
    content = message.get("content")
    return isinstance(content, list) and any(
        isinstance(block, dict) and block.get("type") == "text" and block.get("text") == CLAUDE_EMPTY_SUMMARY
        for block in content
    )


def continuation(task: dict[str, Any], host: str, observed_state: str, *,
                 intent: str | None = None, capabilities: tuple[str, ...] = (),
                 claude_event: dict[str, Any] | None = None) -> dict[str, Any]:
    """按当前观察、动作意图与实际能力返回建议，不执行原生动作。

    不传 intent 的旧调用保留 running→wait、idle→followup 合同；新调用必须显式
    声明当前工具已核实的能力。文档、版本和配置均不能推导消息不会中断运行。
    追加的批准、完整修订交接和收到修订的确认仍由 PM 负责，不能由本纯查询生成。
    """
    if host not in HOSTS or observed_state not in OBSERVED_STATES:
        raise TaskGraphError("continuation requires a supported host and explicit observed-state")
    if intent is not None and intent not in INTENTS:
        raise TaskGraphError("unsupported continuation intent")
    if (not isinstance(capabilities, (tuple, list))
            or any(not isinstance(item, str) or item not in CAPABILITIES for item in capabilities)
            or len(set(capabilities)) != len(capabilities)):
        raise TaskGraphError("continuation capabilities must be unique supported names")
    if intent is None and capabilities:
        raise TaskGraphError("explicit capabilities require an explicit continuation intent")
    reference = task.get("agent_ref")
    reason = "unbound"
    if reference is not None:
        validate_reference(reference)
        if task.get("state") in {"STOP_REQUESTED", "WITHDRAWN"}:
            reason = "withdrawal"
        elif task.get("agent_retired"):
            reason = "agent_retired"
        elif reference["host"] != host:
            reason = "host_mismatch"
        elif not active(task):
            reason = "task_not_active"
        else:
            reason = observed_state
            # 原生工具仍可能把这次失败的实例显示为 idle；先保留既有取消等否决，
            # 再用同 ID 的明确终止事件阻止 message/followup，包括无 intent 的旧入口。
            if claude_event is not None:
                exhausted = _claude_context_exhausted(claude_event, reference, host)
                if reason == "context_exhausted" and not exhausted:
                    raise TaskGraphError("Claude event does not confirm the claimed context exhaustion")
                if exhausted and reason in {"idle", "running", "unknown"}:
                    reason = "context_exhausted"
    elif task.get("agent_retired"):
        reason = "agent_retired"
    allowed = reason in {"running", "idle"}
    result = {
        "task_id": task["id"], "agent_alias": task["agent_alias"], "agent_ref": reference, "observed_state": observed_state,
        "reuse_allowed": allowed, "reason": reason,
        "action": "wait" if reason == "running" else "followup" if reason == "idle" else "blocked",
        "handoff_required": True,
        "advice": (
            "Check the complete current Task Pack, scope, role and authorization before reusing the same "
            "ID with the current host's native tool. Wait first if the instance is running."
            if allowed else "Stop automatic continuation. The PM must verify the native identity, current host "
            "observation and task authorization. This query does not create a replacement Agent."
        ),
        "limitations": ("An ID alone cannot establish liveness, role permissions, approval or completion. "
                        "This query does not dispatch, send messages or change state."),
    }
    if reason == "context_exhausted":
        result["advice"] = ("Keep the reference to the termination event. The PM handles recovery of the current task. "
                            "Stop automatic replay to this ID.")
        if task.get("task_type") == "qa":
            result["advice"] += (" Preserve the Writer's verification evidence and the original Reviewer's identity. "
                                 "Independent QA remains pending without a valid receipt for this round.")
    if intent is None:
        return result

    # 先保留身份、取消与退役拒绝，再考虑意图；独立任务也不能借此复活旧实例。
    # 能力只是调用方刚核实的工具事实，不落盘、不形成另一份生命周期状态。
    result.update(intent=intent, capabilities=list(capabilities), revision_required=intent == "append",
                  acceptance_requires_ack=intent == "append", runtime_verified=False)
    if not allowed:
        return result
    if intent == "independent":
        result.update(action="new_task", reason="independent_task", reuse_allowed=False,
                      advice=("The PM creates a separately approved record and a fresh instance for each independent "
                              "request. Do not append it to the original instance or reuse its old result."))
    elif observed_state == "running":
        if intent in {"progress", "append"} and "non_interrupting_message" in capabilities:
            result.update(action="message", reason="non_interrupting_message_available",
                          advice=("Send to the same native ID through the verified non-interrupting message tool. "
                                  "Keep the original task running. Never substitute interrupt for steer."))
        else:
            result.update(action="wait", reason="running" if intent == "observe" else "non_interrupting_message_unavailable",
                          advice=("Wait for the original instance's next report or completion. Do not interrupt, "
                                  "restart, dispatch a duplicate or poll its history."))
    elif "idle_followup" not in capabilities:
        result.update(action="blocked", reason="idle_followup_unavailable", reuse_allowed=False,
                      advice=("The PM must verify that this host can resume the idle instance. "
                              "A new user session cannot stand in for continuation on the same instance."))
    else:
        result.update(advice=("Check the complete current Task Pack, role and authorization, then resume the same "
                              "idle ID using the current native follow-up tool."))
    if intent == "append":
        result["advice"] += (" Before adding work, revise the complete contract and obtain the necessary approvals. "
                             "Confirm the Worker received the revision before accepting results for the new scope. "
                             "Earlier results do not establish completion of that scope.")
    return result
