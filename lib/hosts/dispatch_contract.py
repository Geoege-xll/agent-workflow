"""派发准入使用的接口和AGY 任务包引用合同。"""

from contextlib import nullcontext
import json
from pathlib import Path
import re
import sys
from typing import Callable

from lib.harness.task_graph.model import TaskGraphError


# 各宿主都必须使用同一 UUID、nonce 和父子身份规则。这里不读取宿主日志。
AGY_CONVERSATION_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
AGY_PARENT_ERROR = "AGY dispatch requires --pm-id antigravity:<current parent conversation UUID>"
AGY_RELEASE_ERROR = "AGY release requires the current PM task pool and original dispatch marker"
AGY_TASK_PACK_REFERENCE = "task-pack-ref-v2"
AGY_NATIVE_HANDOFF_PROMPT = "XY-WORKFLOW-NATIVE-HANDOFF"
NATIVE_CREATION_HOSTS = ("codex", "claude")


def agy_handoff_placeholder(event: object) -> bool:
    if not isinstance(event, dict) or event.get("hookEventName") != "PreToolUse":
        return False
    tool = event.get("toolCall")
    if not isinstance(tool, dict) or tool.get("name") != "invoke_subagent":
        return False
    args = tool.get("args")
    if not isinstance(args, dict):
        return False
    if args.get("Prompt") == AGY_NATIVE_HANDOFF_PROMPT:
        return True
    # The tested transcript contract only binds one top-level creation. Catch the array form's
    # placeholder so an unsupported shape cannot launch the workflow's empty assignment.
    specs = args.get("Subagents")
    return isinstance(specs, list) and any(isinstance(spec, dict) and spec.get("Prompt") == AGY_NATIVE_HANDOFF_PROMPT
                                           for spec in specs)


def validate_claim(claim: dict) -> None:
    fields = {"parent", "nonce", "prompt_format", "pack_sha256", "pack_workspace"}
    if not isinstance(claim, dict) or claim.get("prompt_format") != AGY_TASK_PACK_REFERENCE:
        raise TaskGraphError("unsupported AGY claim prompt format")
    sha = claim.get("pack_sha256")
    workspace = claim.get("pack_workspace")
    if (not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha)
            or not isinstance(workspace, str) or not workspace.isprintable()
            or not Path(workspace).is_absolute() or str(Path(workspace)) != workspace
            or ".." in Path(workspace).parts):
        raise TaskGraphError("AGY claim requires a canonical workspace and task pack SHA-256")
    if (set(claim) != fields
            or not isinstance(claim["parent"], str) or not AGY_CONVERSATION_UUID.fullmatch(claim["parent"])
            or not isinstance(claim["nonce"], str) or not re.fullmatch(r"[0-9a-f]{64}", claim["nonce"])):
        raise TaskGraphError("invalid AGY parent or claim nonce")


def validate_child_id(parent: str, agent_id: str) -> None:
    if not isinstance(agent_id, str) or not AGY_CONVERSATION_UUID.fullmatch(agent_id) or parent == agent_id:
        raise TaskGraphError("AGY binding requires the child conversation UUID returned by invoke_subagent")


CODEX_ACK = "codex-startup-ack-v1"
CODEX_PREPARATION_MARKER = CODEX_ACK + ":writer:"


def codex_ack_required(receipt: dict) -> bool:
    marker = receipt.get("dispatch_marker")
    return marker == CODEX_ACK or (isinstance(marker, str) and
            re.fullmatch(re.escape(CODEX_PREPARATION_MARKER) + r"[0-9a-f]{64}", marker) is not None)


def reject_unexpected_marker(task: dict, receipt: dict) -> None:
    if "dispatch_marker" in receipt and "antigravity_claim" not in task:
        raise TaskGraphError("unexpected AGY dispatch marker on a non-AGY claim")


def bound_export_reference(task: dict) -> dict | None:
    """已绑定的历史 AGY 原件可用同一实例引用刷新旧交接副本。"""
    return task.get("agent_ref") if "antigravity_claim" in task else None


class DispatchPolicy:
    """共享准入的默认策略。各宿主只提供证据，原件更新及占用由任务池负责。"""

    native_required = False
    native_creation_host = None

    def delivery_input(self, project: Path, config: Path, path: Path | None, expected: str | None):
        """取得本次交付对象及其最终发布边界；默认宿主沿用文件或标准输入。"""
        if expected is not None:
            raise TaskGraphError("input fingerprint requires a PM-bound delivery")
        return json.loads(path.read_text() if path else sys.stdin.read()), nullcontext

    def guard_public_update(self, task: dict, operation: dict) -> None:
        """任务池独占原生领取、首绑和释放；已有身份仍可用原更新协议。"""
        fields = operation.get("set")
        fields = fields if isinstance(fields, dict) else {}
        new_ref = fields.get("agent_ref")
        claim = operation.get("claim")
        agy_task = "antigravity_claim" in task or self.native_required
        if "antigravity_claim" in task and {"release_claim", "confirm_uncreated"} & operation.keys():
            # 两类释放都会归还名额，只有持原 PM 领取回执的池入口可在核对标记后发布。
            # 普通 withdraw 继续允许登记用户撤回；创建结果未确认时仍处于 STOP_REQUESTED。
            raise TaskGraphError(AGY_RELEASE_ERROR)
        if isinstance(claim, dict) and (agy_task or "antigravity_claim" in claim):
            raise TaskGraphError("AGY claim requires the current PM task pool")
        if isinstance(new_ref, dict) and "agent_ref" not in task and (agy_task or new_ref.get("host") == "antigravity"):
            raise TaskGraphError("AGY first binding requires the current PM task pool and native receipt")
        protected = bool(self.native_creation_host or task.get("native_creation_host") or task.get("role") == "default")
        if protected or isinstance(claim, dict) and "native_creation_host" in claim:
            from lib.harness.task_graph.task_intent import PENDING

            # 旧图可能已手工写入 RUNNING，但来源不能因此变成一次已核验的原生派发。
            state = fields.get("state")
            unbound = "agent_ref" not in task
            if "claim" in operation or (unbound and task.get("state") in PENDING and state == "RUNNING"):
                raise TaskGraphError("native creation claim requires the current PM task pool")
            if unbound and isinstance(new_ref, dict):
                raise TaskGraphError("native creation first binding requires the current PM task pool and native receipt")
            if ({"release_claim", "confirm_uncreated"} & operation.keys()
                    or (unbound and task.get("state") == "RUNNING" and isinstance(state, str) and state in PENDING)):
                raise TaskGraphError("confirmed native release requires the current PM task pool")
        # 独立 QA 是 Reviewer 的交付；即使 Light 允许用户点名 PM 实施，
        # 未绑定的 Reviewer 或升级前人工登记的别名都不能据此新签发 QA 通过。
        accepting = (fields.get("state") == "QA_PASSED" and task.get("state") != "QA_PASSED"
                     or bool({"accept_request", "accept_foundation"} & operation.keys()))
        ref = task.get("agent_ref", {})
        if task.get("task_type") == "qa" and accepting and (agy_task or ref.get("host") == "antigravity"):
            if "antigravity_claim" not in task or ref.get("host") != "antigravity":
                raise TaskGraphError("AGY independent QA acceptance requires the native-bound Reviewer for this task")

    def check_pool_claim(self) -> None:
        """在创建登记项或领取前校验本端所需的 PM 身份。"""

    def check_claim_target(self, root: Path, payload: dict, task: dict, *,
                           record_path: Path | None = None) -> None:
        """在持准入锁的原件快照上核对宿主派发前置证据。"""

    def claim_fields(self, root: Path, target: dict, basis: str) -> tuple[dict, dict]:
        """分别返回要加入原件和本次回执的宿主字段。"""
        return {}, {}

    def require_current_claim(self, task: dict, receipt: dict) -> None:
        """实体宿主必须按本次原生领取协议处理首绑和释放，不能凭旧回执推断来源。"""
        if self.native_creation_host and task.get("native_creation_host") != self.native_creation_host:
            raise TaskGraphError("current managed claim requires its original native host")
        if self.native_creation_host == "codex" and not codex_ack_required(receipt):
            raise TaskGraphError("Codex claim requires the startup acknowledgment protocol")

    def check_release(self, root: Path, target: dict, task: dict, receipt: dict) -> bool:
        """校验本次回执；返回是否须使用持池锁的发布入口。"""
        reject_unexpected_marker(task, receipt)
        if "antigravity_claim" in task:
            # 其他宿主可以阅读并继续跟踪旧占用，释放须回到负责创建的 AGY 池。
            raise TaskGraphError(AGY_RELEASE_ERROR)
        return False

    def check_binding(self, root: Path, target: dict, task: dict, receipt: dict,
                      reference: dict, execution_root: Callable[[], Path]) -> None:
        if "antigravity_claim" in task or reference["host"] == "antigravity":
            raise TaskGraphError(AGY_PARENT_ERROR)


DEFAULT_DISPATCH = DispatchPolicy()


class ManagedCreationDispatch(DispatchPolicy):
    """由实体 Codex 或 Claude 包启用；领取回执继续使用原有 v1 格式。"""

    def __init__(self, host: str):
        self.native_creation_host = host

    def claim_fields(self, root: Path, target: dict, basis: str) -> tuple[dict, dict]:
        return {"native_creation_host": self.native_creation_host}, {}
