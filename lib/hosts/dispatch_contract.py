"""派发准入使用的接口和AGY 任务包引用合同。"""

from contextlib import nullcontext
import json
import os
from pathlib import Path
import re
import shlex
import sys
from typing import Callable

from lib.runtime import record_io as records
from lib.runtime.contracts import TaskGraphError, require


# 各宿主都必须使用同一 UUID、nonce 和父子身份规则。这里不读取宿主日志。
AGY_CONVERSATION_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
AGY_PARENT_ERROR = "AGY dispatch requires --pm-id antigravity:<current parent conversation UUID>"
AGY_RELEASE_ERROR = "AGY release requires a verified session binding and original dispatch marker"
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
    """共享准入的默认策略。各宿主只提供证据，原件更新及占用由会话调度器负责。"""

    native_required = False
    native_creation_host = None

    def delivery_input(self, project: Path, config: Path, path: Path | None, expected: str | None):
        """取得本次交付对象及其最终发布边界；默认宿主沿用文件或标准输入。"""
        if expected is not None:
            raise TaskGraphError("input fingerprint requires a PM-bound delivery")
        return json.loads(path.read_text() if path else sys.stdin.read()), nullcontext

    def guard_public_update(self, task: dict, operation: dict) -> None:
        """会话调度器独占原生领取、首绑和释放；已有身份仍可用原更新协议。"""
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
            raise TaskGraphError("AGY claim requires a verified session binding")
        if isinstance(new_ref, dict) and "agent_ref" not in task and (agy_task or new_ref.get("host") == "antigravity"):
            raise TaskGraphError("AGY first binding requires a verified session binding and native receipt")
        protected = bool(self.native_creation_host or task.get("native_creation_host") or task.get("role") == "default")
        if protected or isinstance(claim, dict) and "native_creation_host" in claim:
            pending = ("DECLARED", "BLOCKED", "READY")

            # 旧图可能已手工写入 RUNNING，但来源不能因此变成一次已核验的原生派发。
            state = fields.get("state")
            unbound = "agent_ref" not in task
            if "claim" in operation or (unbound and task.get("state") in pending and state == "RUNNING"):
                raise TaskGraphError("native creation claim requires a verified session binding")
            if unbound and isinstance(new_ref, dict):
                raise TaskGraphError("native creation first binding requires a verified session binding and native receipt")
            if ({"release_claim", "confirm_uncreated"} & operation.keys()
                    or (unbound and task.get("state") == "RUNNING" and isinstance(state, str) and state in pending)):
                raise TaskGraphError("confirmed native release requires a verified session binding")
        # 独立 QA 是 Reviewer 的交付；即使 Light 允许用户点名 PM 实施，
        # 未绑定的 Reviewer 或升级前人工登记的别名都不能据此新签发 QA 通过。
        accepting = (fields.get("state") == "QA_PASSED" and task.get("state") != "QA_PASSED"
                     or bool({"accept_request", "accept_foundation"} & operation.keys()))
        ref = task.get("agent_ref", {})
        if task.get("task_type") == "qa" and accepting and (agy_task or ref.get("host") == "antigravity"):
            if "antigravity_claim" not in task or ref.get("host") != "antigravity":
                raise TaskGraphError("AGY independent QA acceptance requires the native-bound Reviewer for this task")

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


# Codex and Claude host invocation, transport and receipt formats.
def codex_turn(pm, cwd, text):
    """Parameters for one turn/start on the resident parent, never on a child."""
    return dict(threadId=pm.partition(":")[2], cwd=str(cwd), input=[dict(type="text", text=text)])


# Native waits wake on completion, so a long timeout avoids empty model turns.
WAIT_MISSING = ("For outstanding targets use collaboration.wait_agent with timeout_ms=120000. "
                "Stop waiting as soon as all matching completions arrive. ")


def shared_turn(pm, binding, message, *, task_name=None, events=False):
    """Constrain shared QA only. Leave Writer permissions and approvals to the host."""
    if task_name:
        arguments = dict(binding["profile"]["native_arguments"], task_name=task_name, message=message)
        operation = "spawn_agent"
    else:
        arguments = dict(target=binding["agent"], message=message)
        operation = "followup_task"
    text = (f"Use collaboration.{operation} exactly once with these literal fields. "
            "No other actions. Do not change permissions. "
            + (EVENT_RETURN if events else "Wait only for this target's completion. " + WAIT_MISSING)
            + json.dumps(arguments, ensure_ascii=False, separators=(",", ":")))
    turn = codex_turn(pm, binding["workspace"], text)
    args = ["--cd", binding["workspace"], "resume", pm.partition(":")[2]]
    return dict(app_server_turn=turn, cli_prompt=text, cli_arguments=args)


# The adapter still waits for each child event and the normal Harness receipt.
# Only the redundant model-side wait is omitted on explicitly capable connections.
EVENT_RETURN = ("Do not wait or poll. The client tracks completions and verifies receipts. "
                 "After all sends reply SENT only. Report any send error instead. ")


def codex_reuse_prompt(agent, ready, events):
    return ("Use collaboration.followup_task once with exactly these fields. No other actions. "
            + (EVENT_RETURN if events else "Wait for READY only if the matching completion is missing. ")
            + json.dumps(dict(target=agent, message=ready),
                         ensure_ascii=False, separators=(",", ":")))


def review_tool(tool, args, commands):
    """The host still applies its own permissions to each approved verification."""
    return isinstance(args, dict) and (tool in {"Read", "Glob", "Grep"} or (
        tool == "Bash" and args.get("command") in commands
        and not args.keys() - {"command", "description", "timeout", "run_in_background", "dangerouslyDisableSandbox"}
        and args.get("dangerouslyDisableSandbox", False) is False
        and args.get("run_in_background", False) is False))


def _collaboration_arguments(item):
    raw = item.get("arguments")
    args = records.decode(raw.encode("utf-8")) if isinstance(raw, str) else None
    if not isinstance(args, dict):
        raise TaskGraphError("native parent collaboration call has invalid arguments")
    return args


def _script_header(output):
    if isinstance(output, str):
        return output
    if isinstance(output, list) and output and isinstance(output[0], dict):
        block = output[0]
        # 兼容历史宿主仅含 text 的首块；明确的类型和额外字段不能被忽略，
        # 避免将图片等其他输出误识别为脚本状态头。
        if block.keys() == {"text"} or (block.keys() == {"type", "text"} and block["type"] == "input_text"):
            first = block["text"]
            if isinstance(first, str) and first:
                return first
    return ""


def join_codex_waits(events):
    """Join each cell's successive native waits, retaining their original rows."""
    if not any(row["type"] == "response_item" and (
            row["payload"].get("type") == "function_call" and row["payload"].get("name") == "wait"
            and row["payload"].get("namespace") in (None, "functions")
            or row["payload"].get("type") == "custom_tool_call_output"
            and _script_header(row["payload"].get("output")).startswith("Script running with cell ID ")) for row in events):
        return events
    result, ids, used_cells, scripts, outputs = [], set(), set(), set(), set()
    cells, waits = {}, {}
    for row in events:
        item = row["payload"]
        kind = item.get("type")
        if row["type"] != "response_item":
            require(not cells or kind not in {"task_started", "turn_aborted", "task_complete"},
                    "unfinished native script at stop")
            result.append(row)
            continue
        if kind not in {"custom_tool_call", "custom_tool_call_output", "function_call", "function_call_output"}:
            result.append(row)
            continue
        cid = item.get("call_id")
        if kind.endswith("_call"):
            require(cid and cid not in ids, "ambiguous native tool at stop")
            ids.add(cid)
            if (kind == "custom_tool_call" and item.get("name") == "exec"
                    and item.get("namespace") in (None, "functions")):
                scripts.add(cid)
            if kind == "function_call" and item.get("name") == "wait" and item.get("namespace") in (None, "functions"):
                args = _collaboration_arguments(item)
                cell = args.get("cell_id")
                require(isinstance(cell, str) and cell in cells and cell not in waits.values()
                        and args.get("terminate", False) is False,
                        "wrong or terminated native script cell")
                waits[cid] = cell
                cells[cell][0].append(row)
                continue
            result.append(row)
            continue
        if cid is not None:
            require(cid not in outputs, "ambiguous native tool at stop")
            outputs.add(cid)
        output = item.get("output")
        first = _script_header(output)
        match = re.fullmatch(r"Script running with cell ID ([\w:.-]+)\nWall time [\d.]+ seconds\nOutput:\s*", first)
        if cid in waits:
            cell = waits.pop(cid)
            chain, parts = cells[cell]
            require(kind == "function_call_output" and first and (isinstance(output, list) or match),
                    "unmatched native wait output")
            chain.append(row)
            # 旧宿主的字符串仅在完整匹配空进度头时有效，保留原始行且不产生输出段。
            segment = output[1:] if isinstance(output, list) else []
            parts.extend(segment)
            if match:
                require(match[1] == cell, "ambiguous native script continuation")
                if segment:
                    result.append(dict(type="native_script_progress", payload=dict(
                        script_call_id=chain[0]["payload"]["call_id"], output=segment)))
                continue
            require(first.split("\n", 1)[0] == "Script completed", "unfinished native script at stop")
            # 每次等待只提供本段输出，必须按原序保留所有段；最后一次
            # 完成事件只结束对应 cell，不影响同时执行的其他脚本。
            pending = chain[0]
            result.append(dict(pending, payload=dict(pending["payload"], output=[output[0], *parts]),
                               native_wait_chain=chain))
            del cells[cell]
            continue
        if not match:
            result.append(row)
            continue
        cell = match[1]
        require(kind == "custom_tool_call_output" and cid in scripts and cell not in used_cells,
                "unmatched or reused native script cell")
        used_cells.add(cell)
        cells[cell] = ([row], output[1:] if isinstance(output, list) else [])
        if isinstance(output, list) and output[1:]:
            result.append(dict(type="native_script_progress", payload=dict(script_call_id=cid, output=output[1:])))
    require(not cells and not waits, "unfinished native script at stop")
    return result


def native_permission_context(host):
    if host == "codex":
        return dict(hooks=["SessionStart", "Stop"])
    return dict(hooks=["SessionStart", "UserPromptSubmit", "PreToolUse", "Stop"],
                tools=["Agent", "SendMessage", "Read", "Bash"])


def codex_read_options(args, binding):
    """Only non-escalating native read options in the exact bound workspace."""
    return (set(args) <= {"cmd", "workdir", "yield_time_ms", "max_output_tokens", "login"}
            and args.get("workdir", binding["workspace"]) == binding["workspace"])


def codex_spawn_turn(pm, cwd, arguments, *, events=False):
    text = ("Use collaboration.spawn_agent once with exactly these fields. "
            "No other actions. "
            + (EVENT_RETURN if events else "Wait for READY. Use the native completion if already received. ")
            + json.dumps(arguments, ensure_ascii=False, separators=(",", ":")))
    return codex_turn(pm, cwd, text)


def codex_stop_turn(pm, binding):
    message = "Stop all activity. Use no tools. Reply exactly STOPPED " + binding["marker"]
    text = ("First call collaboration.followup_task exactly once with the following fields. "
            "Never wait before sending. Then await only that child's new STOPPED response. "
            "Return its exact acknowledgment. No other actions. "
            + json.dumps(dict(target=binding["agent"], message=message),
                         ensure_ascii=False, separators=(",", ":")))
    return codex_turn(pm, binding["workspace"], text)


def codex_parallel_turn(pm, root, binding, messages, phase, *, shared, events=False):
    """Format the authorized targets; client-owned event mode needs no model polling."""
    finish = ("Return immediately after sending. Do not wait for the child. "
              if phase == "dispatch" and len(messages) == 1 else
              "Wait for all responses. Count each matching native completion once. " + WAIT_MISSING)
    prompt = ("Use collaboration.followup_task once per existing target. Send all messages literally "
              "in this turn before waiting for any target. Never spawn, edit or execute commands yourself. "
              "Do not change permissions. "
              + (EVENT_RETURN if events else finish) + json.dumps(messages, ensure_ascii=False, separators=(",", ":")))
    if shared:
        return dict(app_server_turn=codex_turn(pm, binding["workspace"], prompt), cli_prompt=prompt,
                    cli_arguments=["--cd", binding["workspace"], "resume", pm.partition(":")[2]])
    return codex_turn(pm, root, prompt)

def _supports_effort(version):
    return (isinstance(version, str) and re.fullmatch(r"\d{1,6}(?:\.\d{1,6}){2}", version)
            and tuple(map(int, version.split("."))) >= (2, 1, 292))


def _inherit(profile, keys):
    for key in keys:
        option = "reasoning_effort" if key == "effort" and profile["host"] == "codex" else key
        profile["native_arguments"].pop(option, None)
        profile[key] = None
        profile["sources"][key] = "host_default"
    if keys:
        profile["host_defaults"] = sorted(keys)


def adapt_preferences(profile, fields, data):
    """Only optional launch preferences may inherit host defaults."""
    keys = set(profile.get("host_defaults", ()))
    for arg in ("model", "effort", "reasoning_effort"):
        if arg in profile["native_arguments"] and (
                arg not in fields or arg == "effort" and not _supports_effort(data.get("claude_version"))):
            keys.add("model" if arg == "model" else "effort")
    _inherit(profile, keys)


def check_options(profile, fields, data):
    """Use the same capabilities for mode selection, preflight and launch."""
    if data.get("shared_workspace"):
        require((profile["host"] == "codex" or (profile["host"] == "claude" and profile["mode"] == "named"
                 and "reuse_agent" not in data)) and not any(k in data for k in
                 ("isolated_workspace", "codex_resume")),
                 "shared launch requires verifiable Codex turns or a fresh named Claude role with a trusted hook")
    else:
        require(data.get("isolated_workspace") is True or ("isolated_workspace" not in data
                 and data.get("codex_resume")),
                 "omit isolated_workspace for shared dispatch or explicitly request host isolation")
    if data.get("codex_resume"):
        require(data["codex_resume"] is True and profile["host"] == "codex"
                 and "task_name" in fields and "cwd" not in fields,
                 "Codex CLI resume requires a native task name and inherited cwd")
    # Claude's generic child still needs subagent_type. Codex injection
    # omits agent_type but always requires fork_turns.
    options = profile["native_arguments"]
    missing = sorted(options.keys() - fields)
    if profile["host"] == "codex" and "fork_turns" in missing:
        raise TaskGraphError("Codex spawn_agent lacks fork_turns; use multi_agent_v2 with "
                             "task_name and fork_turns=none before launching (fork_context is not equivalent)")
    require(not missing, "native creation tool lacks required role, isolation, model or effort fields: "
             + ", ".join(missing))
    if "effort" in options:
        require(_supports_effort(data.get("claude_version")),
                 "Claude Agent effort requires an observed client version of at least 2.1.292")




def _codex_events(events):
    """Only host-side user, runtime and tool events can attest activation."""
    turn = None
    for event in events:
        item = event.get("payload", {})
        kind = item.get("type")
        if event.get("type") == "event_msg" and kind == "task_started":
            turn = item["turn_id"]
            yield "turn", turn
        elif event.get("type") == "event_msg" and kind in ("task_complete", "turn_aborted"):
            yield "end", None
            turn = None
        elif event.get("type") == "turn_context":
            yield "context", item
        elif event.get("type") == "native_script_progress":
            yield "script_progress", item
        elif event.get("type") == "event_msg" and kind == "user_message":
            yield "input", item.get("message")
        elif (event.get("type") == "event_msg" and kind in {"item_started", "item_completed"}
              and item.get("item", {}).get("type") in {"CommandExecution", "FileChange"}):
            require(item.get("turn_id") in (None, turn), "wrong native execution turn")
            yield kind, item["item"]
        elif event.get("type") == "response_item":
            if kind and kind.endswith("_call"):
                yield "call", item
            elif kind in ("function_call_output", "custom_tool_call_output"):
                yield "output", item


def _claude_events(events):
    for event in events:
        message = event["message"]
        require(message.get("role") == event["type"], "untrusted Claude event role")
        if event["type"] == "assistant":
            yield "turn", None
            # Claude Code 2.1.332 records effort on the transcript row.
            # Do not infer it from the parent request or a configured default.
            effort = message.get("effort")
            for candidate in (event.get("effort"), event.get("perTurnEffort")):
                if candidate is not None:
                    require(effort is None or effort == candidate, "conflicting Claude effort evidence")
                    effort = candidate
            yield "context", dict(message, effort=effort)
            for block in message["content"]:
                if block.get("type", "").endswith("tool_use"):
                    yield "call", block
            yield "end", None
        elif isinstance(message["content"], str):
            text = message["content"]
            prefix = "The coordinator sent a message while you were working:\n"
            if (event.get("isMeta") is True and event.get("origin") == {"kind": "coordinator"}
                    and text.startswith(prefix)):
                # Older hosts only prepend the header. Remove exactly one native envelope.
                text = text[len(prefix):].removesuffix("\n\nAddress this before completing your current task.")
            yield "input", text
        else:
            for block in message["content"]:
                if block.get("type") == "text":
                    yield "input", block.get("text")
                elif block.get("type") == "tool_result":
                    yield "output", block


def settle_native_events(host, events, *, workspace=None, process_calls=None, terminal_calls=None):
    """Validate a native generation independently of its submitted command receipts."""
    from lib.hosts.native_processes import settle_stream

    if host == "claude":
        for event in events:
            result = event.get("toolUseResult")
            require(not isinstance(result, dict) or not result.get("backgroundTaskId"),
                    "unverified Claude background process at stop")
    stream = list(_codex_events(events)) if host == "codex" else _claude_events(events)
    settled = settle_stream(host, stream, workspace=workspace)
    if process_calls is not None:
        for pid, owners in settled.process_calls.items():
            process_calls.setdefault(pid, set()).update(owners)
    if terminal_calls is not None:
        terminal_calls.update(settled.terminal_calls)
    return settled.changed_files, settled.skill_reads


def codex_pm_snapshot(pm):
    from lib.hosts import pm_inputs
    return {path: pm_inputs._stamp(path.lstat())
            for path in pm_inputs._pm_paths("codex", pm.partition(":")[2])}


def _shared_ready_history(events):
    """Only an exact reuse handshake can put earlier interactions in a past generation."""
    if not events:
        return True
    states = {}
    ready_id = None
    for index, (kind, call_id) in enumerate(events):
        if not isinstance(call_id, str) or not call_id or (ready_id and call_id != ready_id):
            return False
        if kind in ("followup", "ready"):
            if ready_id or call_id in states:
                return False
            states[call_id] = "called"
            if kind == "ready":
                ready_id = call_id
        elif kind == "item_started" and states.get(call_id) == "called":
            states[call_id] = "started"
        elif kind == "item_completed" and states.get(call_id) in ("called", "started"):
            states[call_id] = "completed"
            if ready_id:
                return index == len(events) - 1
        else:
            return False
    return False


def assert_codex_undispatched(root, pm, binding, snapshot, ready):
    """Reject a second dispatch from original native parent interactions."""
    from lib.hosts import host_events, pm_inputs
    from lib.runtime.safe_text import open_file
    agent = binding["agent"]
    targets = (agent, agent.removeprefix("/root/"), binding["thread"])

    def prior_dispatch(number, row):
        if number == 0:
            pm_inputs._pm_metadata(row, pm.partition(":")[2], root)
        item = row.get("payload", {})
        if row.get("type") == "event_msg" and item.get("type") in ("item_started", "item_completed"):
            event = item.get("item", {})
            if (event.get("type") == "SubAgentActivity" and event.get("kind") == "interacted"
                    and (event.get("agent_path") == agent or event.get("agent_thread_id") == binding["thread"])):
                require(item.get("thread_id") == pm.partition(":")[2] and event.get("agent_path") == agent
                        and event.get("agent_thread_id") == binding["thread"], "wrong native activity target")
                return item["type"], event.get("id")
        if (row.get("type") == "response_item" and item.get("type") == "function_call"
                and item.get("namespace") == "collaboration" and item.get("name") == "followup_task"):
            args = _collaboration_arguments(item)
            if args.get("target") not in targets:
                return
            message = args.get("message")
            if binding.get("reuse") and message == ready:
                return "ready", item.get("call_id")
            if not isinstance(message, str) or binding["marker"] in message:
                return "current", item.get("call_id")
            return "followup", item.get("call_id")

    for path, stamp in snapshot.items():
        # A complete prefix can prove a launch, but cannot rule out a later dispatch.
        size = stamp[1]
        with open_file(path) as stream:
            require(stream is not None and size and os.pread(stream.fileno(), 1, size - 1) == b"\n",
                    "incomplete shared Writer dispatch history")
        require(_shared_ready_history(host_events._native_events(path, prior_dispatch, limit=50_000)),
                "shared Writer generation was already dispatched")
def recipient(pm, binding):
    return dict(host=pm.partition(":")[0], agent=binding["agent"], thread=binding["thread"], marker=binding["marker"])


def claude_prototype_prefix(root):
    """An isolated, bytecode-free interpreter and this verified package only."""
    from lib.hosts import factory
    name = "lib/documents/validate_prototype_workspace.py"
    script = factory.ROOT / name
    python = Path(sys.executable).resolve(strict=True)
    require(factory.packaged_host(expected="claude", resources=(name,)) == "claude"
            and script.resolve(strict=True) == script and script.stat().st_nlink == 1
            and not script.is_relative_to(root) and not python.is_relative_to(root)
            and python.is_file() and os.access(python, os.X_OK),
            "cannot establish a trusted read-only Claude prototype validator outside the project")
    command = [str(python), "-ISB", "-X", "utf8", str(script), "."]
    if os.environ.get("CLAUDE_PLUGIN_DATA"):
        from plugins.runtime_store import plugin_data_root
        data = plugin_data_root("claude")
        require(not data.is_relative_to(root) and not root.is_relative_to(data),
                "Claude plugin data must be outside the project")
        return ["/usr/bin/env", "CLAUDE_PLUGIN_DATA=" + str(data), *command]
    return command


def claude_invocation(command):
    """Parse the same literal foreground call for PM scope and native start receipts."""
    lines = command.split("\n")
    head = lines[0]
    raw = None
    if len(lines) == 3 and head.endswith(" <<'XY_JSON'") and lines[2] == "XY_JSON":
        head = head.removesuffix(" <<'XY_JSON'")
        raw = lines[1]
    elif len(lines) != 1:
        raise ValueError("expected one foreground command")
    words = shlex.split(head)
    # Accept shell-equivalent literal quoting and spacing. Operators, variable
    # expansion and substitutions remain outside this private CLI invocation.
    literal = r"""(?:[A-Za-z0-9_@%+=:,./-]|'[^']*'|"[^"$`\\!]*")+"""
    if not head.isprintable() or not re.fullmatch(r" *" + literal + r"(?: +" + literal + r")* *", head):
        raise ValueError("expected literal command arguments")
    if raw is None and len(words) >= 2 and words[-2].startswith("session-") and words[-1].startswith("{"):
        raw = words.pop()
    return words, None if raw is None else records.session_payload(raw.encode())
