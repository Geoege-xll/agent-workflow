"""把当前 Antigravity 会话中已绑定的原生结果交给 PM 在后台核验。"""

from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import re
from typing import NamedTuple

from lib.harness.dispatch import task_pool
from lib.harness.dispatch.admission_cli import _project_directory
from lib.harness.dispatch.continuation import active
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
_SCOPE_FIELDS = re.compile(r"\b(request_id|task_id|task_revision)`?[ \t]*[:=][ \t]*`?([^`\s,;/）)\]}]*)")
_PRE_INVOCATION = "The following system message was injected by a PreInvocation hook:\n"
_STOP = "Stop hook blocked termination: "
_RECEIPT_NOTICE = "XY Workflow native receipts (step, request_id, task_id): "
_PLAN_ARTIFACT = "implementation_plan.md"
_PLAN_NOTICE = "XY Workflow native Proceed: "
_PLAN_BLOCKED = "XY Workflow could not verify the currently approved native plan."
_CLOSE_NOTICE = "XY Workflow native close receipt for settled task: "
_CLOSE_RESULT = re.compile(
    rf"(?:{native._TIMESTAMPS}){{1,2}}Successfully killed 1 subagent\(s\) and their descendants\.\nKilled roles: [^\n]+"
)
_PLAN_INSTRUCTION = (
    "\nThis native approval authorizes the current plan once. Use the packaged xy-workflow PM procedure "
    "for the project in this session. Use the approved artifact and fingerprint in the current original, "
    "then claim, create and bind the Writer before implementation. Do not edit or run the implementation "
    "in the parent and do not ask for another approval for this same plan. Observe native capacity and tool "
    "permissions. See the Antigravity PM integration's App Proceed handoff."
)
_INTAKE_INSTRUCTION = (
    "\nReview the received results in the background. Before acceptance or settlement, verify the current "
    "task scope and revision, native completion, and actual evidence. Use the existing task-specific workflow "
    "to settle verified results before asking the host to close the exact worker. Keep the actual native "
    "close and fresh slot observation separate from settlement. Then dispatch the next authorized ready "
    "task as soon as a native slot is available. Ordinary receipt needs no user-facing acknowledgment. "
    "Honor the user's direction and pending approvals. Surface blockers that stop authorized work or need user action."
)


class _BoundResult(NamedTuple):
    request_id: str
    task_id: str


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


def _noticed_results(step: dict, source: str, origin: str) -> dict[int, _BoundResult]:
    body = _system_body(step, source)
    prefix = origin + _RECEIPT_NOTICE
    if not body.startswith(prefix) or not body.endswith(_INTAKE_INSTRUCTION):
        return {}
    try:
        notices = json.loads(body[len(prefix):-len(_INTAKE_INSTRUCTION)])
    except (ValueError, RecursionError):
        return {}
    if not isinstance(notices, list):
        return {}
    results = {}
    for row in notices:
        if (not isinstance(row, list) or len(row) != 3 or type(row[0]) is not int
                or not 0 <= row[0] < step["step_index"] or row[0] in results
                or any(not isinstance(value, str) or not value.strip() for value in row[1:])):
            return {}
        results[row[0]] = _BoundResult(row[1], row[2])
    return results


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


def _idle_tail(steps: list[dict], current: dict[int, _BoundResult], latest_user: int) -> bool:
    # 允许待处理回执紧跟最后一次模型调用；未知步骤或新用户输入意味着不能用旧 Stop 回调续轮。
    for step in reversed(steps):
        if step["step_index"] not in current:
            return (step["step_index"] > latest_user and _model_reply(step) and step.get("status") == "DONE"
                    and step.get("tool_calls", []) == [] and native._field_complete(step, "tool_calls"))
    return False


def _receipt_notice(current: dict[int, _BoundResult]) -> str:
    rows = [(index, *task) for index, task in current.items()]
    return _RECEIPT_NOTICE + json.dumps(rows) + _INTAKE_INSTRUCTION if rows else ""


def _close_notice(steps: list[dict], latest_user: int, root: Path, parent: str) -> str:
    # Only a current native tool/result pair can advance closeout. Closing a child does
    # not convey the host's actual available-thread count.
    index = next((i for i in range(len(steps) - 1, -1, -1) if _model_reply(steps[i])), -1)
    if index < 0:
        return ""
    model = steps[index]
    if (model["step_index"] <= latest_user or model.get("status") != "DONE"
            or not native._field_complete(model, "tool_calls")):
        return ""
    calls = model.get("tool_calls")
    if not isinstance(calls, list) or not calls or len(steps) != index + len(calls) + 1:
        return ""
    closed = set()
    for call, receipt in zip(calls, steps[index + 1:]):
        if not isinstance(call, dict) or call.get("name") != "manage_subagents":
            continue
        args = call.get("args")
        if not isinstance(args, dict) or args.get("Action") != "kill":
            continue
        targets = args.get("ConversationIds")
        if (isinstance(targets, list) and len(targets) == 1 and isinstance(targets[0], str)
                and AGY_CONVERSATION_UUID.fullmatch(targets[0]) and receipt.get("source") == "MODEL"
                and receipt.get("type") == "GENERIC" and receipt.get("status") == "DONE"
                and native._field_complete(receipt, "content") and isinstance(receipt.get("content"), str)
                and _CLOSE_RESULT.fullmatch(receipt["content"])):
            closed.add(targets[0])
    if not closed:
        return ""
    accepted = []
    for row in task_pool.registered_tasks(root, "antigravity:" + parent, historical_observation=True):
        task, ref = row.task, row.task.get("agent_ref", {})
        if (ref.get("host") == "antigravity" and ref.get("agent_id") in closed
                and task.get("antigravity_claim", {}).get("parent") == parent
                and task["state"] in {"RESULT_VERIFIED", "BUILD_VERIFIED", "QA_PASSED", "QA_FAILED"}):
            accepted.append((task["request_id"], task["id"]))
    if accepted:
        return (_CLOSE_NOTICE + json.dumps(accepted) + "\nObserve fresh available native slots separately. "
                "Refresh the task pool and claim and dispatch the next authorized ready task immediately "
                "when a slot is available. Keep capacity waits and routine closeout internal.")
    return ""


def _matches_result_scope(body: str, task: dict) -> bool:
    header = "\n".join(body.splitlines()[:5])
    fields = _SCOPE_FIELDS.findall(header)
    declared = dict(fields)
    if (any(declared[key] != value for key, value in fields)
            or declared.get("request_id", task["request_id"]) != task["request_id"]
            or declared.get("task_id", task["id"]) != task["id"]):
        return False
    revision = task.get("task_revision")
    if revision is not None:
        return bool(task.get("revision_ack")) and declared.get("task_revision") == str(revision)
    return "task_revision" not in declared


def _current_messages(root: Path, parent: str, messages: dict[int, tuple[str, str]],
                      latest_user: int) -> dict[int, _BoundResult]:
    by_sender = {}
    for original in task_pool.registered_tasks(root, "antigravity:" + parent, historical_observation=True):
        task = original.task
        ref = task.get("agent_ref", {})
        if ref.get("host") == "antigravity":
            by_sender.setdefault(ref["agent_id"], []).append(task)
    current = {}
    # 原生日志中的同一交付可能重复出现。旧用户轮中的副本也用于去重，不能把旧结果当成新到达。
    first_deliveries = {}
    for index, message in messages.items():
        first_deliveries.setdefault(message, index)
    for (sender, body), index in first_deliveries.items():
        matches = by_sender.get(sender, ())
        if index <= latest_user or sender == parent or len(matches) != 1:
            continue
        task = matches[0]
        if (not active(task) or task["state"] == "STOP_REQUESTED" or task.get("withdrawal") or task.get("agent_retired")
                or task.get("antigravity_claim", {}).get("parent") != parent):
            continue
        if _matches_result_scope(body, task):
            current[index] = _BoundResult(task["request_id"], task["id"])
    return current


def handle(event: dict) -> dict:
    """Return internal hook output without writing task state or sending a chat message."""
    if not isinstance(event, dict):
        return {}
    hook = event.get("hookEventName")
    stopping = hook == "Stop"
    no_action = {"decision": "allow"} if stopping else {}
    if stopping:
        execution = event.get("executionNum")
        if (type(execution) is not int or execution != 0 or event.get("terminationReason") != "NO_TOOL_CALL"
                or event.get("fullyIdle") is not True or event.get("continuationActive") is not False):
            return no_action
    else:
        initial = event.get("initialNumSteps")
        if hook != "PreInvocation" or type(initial) is not int or initial < 0:
            return no_action
    parent = event.get("conversationId")
    cwd = event.get("cwd")
    workspaces = event.get("workspacePaths")
    if (not isinstance(parent, str) or not AGY_CONVERSATION_UUID.fullmatch(parent)
            or not isinstance(cwd, str) or not isinstance(workspaces, list) or cwd not in workspaces):
        return no_action
    output = []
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
        if not stopping:
            # 宿主计数取自回调创建时。回调读取日志时可能已有新的原生结果，但若模型或真实用户
            # 已经开始下一步，这次过期回调不得补发提醒。
            if (steps[-1]["step_index"] < initial - 1 or any(
                    _model_reply(step) or _user_input(step) for step in steps if step["step_index"] >= initial)):
                return no_action
        latest_user = next((step["step_index"] for step in reversed(steps) if _user_input(step)), -1)
        if not stopping and (notice := _plan_notice(steps, path.parents[2])):
            output.append({"systemMessage": {"systemMessage": notice}})
        project = _project_directory(cwd)
        if not stopping and (notice := _close_notice(steps, latest_user, project, parent)):
            output.append({"systemMessage": {"systemMessage": notice}})
        messages = {step["step_index"]: message for step in steps if (message := _worker_message(step)) is not None}
        current = _current_messages(project, parent, messages, latest_user) if messages else {}
    except (OSError, ValueError, RecursionError):
        return {"injectSteps": output} if output else no_action
    if not current:
        return {"injectSteps": output} if output else no_action
    stopped = {}
    indicated = {}
    for step in steps:
        if step["step_index"] > latest_user:
            stopped.update(_noticed_results(step, "SYSTEM", _STOP))
            if not stopping:
                indicated.update(_noticed_results(step, "SYSTEM_SDK", _PRE_INVOCATION))
    if stopping:
        # 提示只表示已提供上下文，原件仍在运行才需要停轮补救。宿主尝试次数和原生提示共同防止再入。
        if not stopped and _idle_tail(steps, current, latest_user):
            return {"decision": "continue", "reason": _receipt_notice(current)}
        return no_action
    pending = {index: task for index, task in current.items()
               if task not in (stopped.get(index), indicated.get(index))}
    if notice := _receipt_notice(pending):
        output.append({"systemMessage": {"systemMessage": notice}})
    return {"injectSteps": output} if output else no_action
