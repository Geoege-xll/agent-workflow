"""Read native plan approvals without resuming or launching managed work."""

from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import re
from typing import NamedTuple

from lib.hosts import antigravity_dispatch as native
from lib.hosts.dispatch_contract import AGY_CONVERSATION_UUID
from lib.harness.task_graph.model import TaskGraphError
from lib.runtime.safe_text import open_file, read_file


_TRACE_BYTES = 2 * 1024 * 1024
_SYSTEM_PREFIX = (
    "The following is a <SYSTEM_MESSAGE> not actually sent by the user. "
    "It is provided by the system as important information to pay attention to.\n\n<SYSTEM_MESSAGE>\n"
)
_SYSTEM_SUFFIX = "\n</SYSTEM_MESSAGE>"
_WORKER_MESSAGE = re.compile(
    r"\[Message\] timestamp=\d{4}-\d{2}-\d{2}T[0-9:.+Z-]+ sender=(?P<sender>[0-9a-f-]+) "
    r"priority=MESSAGE_PRIORITY_HIGH content=(?P<body>.+)", re.DOTALL,
)
_RESULT_LINE = re.compile(r"\[Audit result\] (?:PASS|FAIL)[ \t]*|## Build-verify[ \t]*")
_PRE_INVOCATION = "The following system message was injected by a PreInvocation hook:\n"
_PLAN_ARTIFACT = "implementation_plan.md"
_PLAN_NOTICE = "XY Workflow native Proceed: "
_PLAN_BLOCKED = "XY Workflow could not verify the currently approved native plan."
_PLAN_INSTRUCTION = (
    "\nPreserve this native plan and approval for review. Antigravity managed writes are unsupported. "
    "Do not dispatch a Writer or implement in the parent."
)


class NativePlan(NamedTuple):
    step: int
    path: Path
    sha256: str

    @property
    def input_contract(self) -> str:
        return _PLAN_NOTICE + f"step {self.step}; {self.path}; SHA-256 {self.sha256}"


def _full_trace(path: Path) -> list[dict]:
    # 只读宿主完整日志的有界尾部快照。忽略尚未写完的快照，绝不从损坏或缺失记录推断顺序。
    with open_file(path) as stream:
        if stream is None:
            return []
        size = os.fstat(stream.fileno()).st_size
        start = max(0, size - _TRACE_BYTES)
        if start:
            stream.seek(start - 1)
            if stream.read(1) != b"\n":
                stream.readline(size - start)
        steps = []
        while stream.tell() < size:
            line = stream.readline(size - stream.tell())
            if not line.endswith(b"\n"):
                return []
            step = json.loads(line)
            if not isinstance(step, dict) or type(step.get("step_index")) is not int or step["step_index"] < 0:
                return []
            if steps and step["step_index"] != steps[-1]["step_index"] + 1:
                return []
            steps.append(step)
    return steps


def writer_result(path: Path, result_step: int, creation_anchor) -> tuple[str, str] | None:
    """Read the exact Writer result through a contiguous section of the same native snapshot."""
    with open_file(path) as stream:
        if stream is None:
            return None
        size = os.fstat(stream.fileno()).st_size
        anchor = creation_anchor(stream, size)
        if anchor is None or anchor[0] >= result_step:
            return None
        created, offset = anchor
        stream.seek(offset)
        end = min(size, offset + _TRACE_BYTES)
        # 创建前的旧断档不属于本轮；创建后到指定收件步骤之间，每条都必须有序、完整。
        for index in range(created + 1, result_step + 1):
            if stream.tell() >= end:
                return None
            line = stream.readline(end - stream.tell())
            if not line.endswith(b"\n"):
                return None
            try:
                step = json.loads(line)
            except (ValueError, RecursionError):
                return None
            if not isinstance(step, dict) or type(step.get("step_index")) is not int or step["step_index"] != index:
                return None
        return _worker_message(step)


def _system_body(step: dict, source: str) -> str:
    content = step.get("content")
    if (step.get("source") != source or step.get("type") != "SYSTEM_MESSAGE" or step.get("status") != "DONE"
            or not isinstance(content, str) or not native._field_complete(step, "content")
            or not content.startswith(_SYSTEM_PREFIX) or not content.endswith(_SYSTEM_SUFFIX)):
        return ""
    return content[len(_SYSTEM_PREFIX):-len(_SYSTEM_SUFFIX)]


def _worker_message(step: dict) -> tuple[str, str] | None:
    message = _WORKER_MESSAGE.fullmatch(_system_body(step, "SYSTEM"))
    if message is not None:
        sender, body = message.group("sender", "body")
        if AGY_CONVERSATION_UUID.fullmatch(sender) and _RESULT_LINE.fullmatch(body.partition("\n")[0]):
            return sender, body
    return None


def _model_reply(step: dict) -> bool:
    return step.get("source") == "MODEL" and step.get("type") == "PLANNER_RESPONSE"


def _user_input(step: dict) -> bool:
    return step.get("source") == "USER_EXPLICIT" and step.get("type") == "USER_INPUT"


def _proceed_content(content: object, path: Path) -> bool:
    if not isinstance(content, str):
        return False
    lines = content.splitlines()
    # Proceed produces a host-generated empty request for this exact artifact. Text typed by
    # the user is inside USER_REQUEST and never matches this envelope.
    return len(lines) >= 10 and lines[:9] == [
        f"Comments on artifact URI: {path.as_uri()}", "", "The user has approved this document.",
        "", "", "<USER_REQUEST>", "", "</USER_REQUEST>", "<ADDITIONAL_METADATA>",
    ] and lines[-1:] == ["</ADDITIONAL_METADATA>"]


def current_native_plan(steps: list[dict], directory: Path) -> NativePlan | None:
    """Verify the currently approved App artifact against the latest native reviewable write."""
    approval = next((step for step in reversed(steps) if _user_input(step)), None)
    path = directory / _PLAN_ARTIFACT
    if approval is None or not _proceed_content(approval.get("content"), path):
        return None
    if approval.get("status") != "DONE" or not native._field_complete(approval, "content"):
        raise TaskGraphError(_PLAN_BLOCKED)
    for index in range(len(steps) - 1, -1, -1):
        step = steps[index]
        if step["step_index"] >= approval["step_index"] or not _model_reply(step):
            continue
        calls = step.get("tool_calls", [])
        if not isinstance(calls, list) or not native._field_complete(step, "tool_calls"):
            raise TaskGraphError(_PLAN_BLOCKED)
        for offset, call in reversed(list(enumerate(calls, start=1))):
            if not isinstance(call, dict) or not isinstance(call.get("args"), dict):
                raise TaskGraphError(_PLAN_BLOCKED)
            args = call.get("args", {})
            if call.get("name") not in ("write_file", "edit_file") or args.get("Path") != str(path):
                continue
            receipt = steps[index + offset] if index + offset < len(steps) else {}
            content = args.get("Content")
            metadata = args.get("ArtifactMetadata")
            if (step.get("status") != "DONE" or call["name"] != "write_file"
                    or not isinstance(metadata, dict) or metadata.get("RequestFeedback") is not True
                    or metadata.get("UserFacing") is not True or not isinstance(content, str) or not content.strip()
                    or receipt.get("step_index", approval["step_index"]) >= approval["step_index"]
                    or receipt.get("source") != "MODEL" or receipt.get("type") != "GENERIC"
                    or receipt.get("status") != "DONE" or not native._field_complete(receipt, "content")
                    or not isinstance(receipt.get("content"), str)
                    or not re.fullmatch(rf"(?:{native._TIMESTAMPS}){{1,2}}Created file\.", receipt["content"])):
                raise TaskGraphError(_PLAN_BLOCKED)
            body = read_file(path)
            if body is None or body != content.encode("utf-8"):
                raise TaskGraphError(_PLAN_BLOCKED)
            return NativePlan(approval["step_index"], path, sha256(body).hexdigest())
    raise TaskGraphError(_PLAN_BLOCKED)


def _plan_notice(steps: list[dict], directory: Path) -> str:
    try:
        plan = current_native_plan(steps, directory)
    except (OSError, ValueError, RecursionError):
        latest_user = next((step["step_index"] for step in reversed(steps) if _user_input(step)), -1)
        notice = _PLAN_BLOCKED + " Preserve the current artifact and resolve the native evidence before dispatch."
    else:
        if plan is None:
            return ""
        latest_user = plan.step
        notice = plan.input_contract + _PLAN_INSTRUCTION
    if any(step["step_index"] > latest_user
           and _system_body(step, "SYSTEM_SDK") == _PRE_INVOCATION + notice for step in steps):
        return ""
    return notice


def handle(event: dict) -> dict:
    """Return internal hook output without writing task state or sending a chat message."""
    if not isinstance(event, dict):
        return {}
    hook = event.get("hookEventName")
    if hook == "Stop":
        return {"decision": "allow"}
    no_action = {}
    initial = event.get("initialNumSteps")
    if hook != "PreInvocation" or type(initial) is not int or initial < 0:
        return no_action
    parent = event.get("conversationId")
    cwd = event.get("cwd")
    workspaces = event.get("workspacePaths")
    if (not isinstance(parent, str) or not AGY_CONVERSATION_UUID.fullmatch(parent)
            or not isinstance(cwd, str) or not isinstance(workspaces, list) or cwd not in workspaces):
        return no_action
    try:
        # 路径来自官方调用事件，但实际读取只能落在已核实的本机宿主会话叶目录。
        path = next((brain / parent / native._FULL_LOG for brain in native._brain_roots()
                     if event.get("transcriptPath") in (str(brain / parent / native._LOG),
                                                        str(brain / parent / native._FULL_LOG))), None)
        if path is None:
            return no_action
        steps = _full_trace(path)
        if not steps:
            return no_action
        if steps[-1]["step_index"] < initial - 1 or any(
                _model_reply(step) or _user_input(step) for step in steps if step["step_index"] >= initial):
            return no_action
        if notice := _plan_notice(steps, path.parents[2]):
            return {"injectSteps": [{"systemMessage": {"systemMessage": notice}}]}
    except (OSError, ValueError, RecursionError):
        return no_action
    return no_action
