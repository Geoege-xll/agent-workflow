"""派发准入使用的接口和AGY 任务包引用合同。"""

from collections import Counter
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


EVENT_RETURN = "Return after sending. The client receives completion events. Report send errors. "


def shared_turn(pm, binding, message, *, task_name=None, events=False):
    """Format the PM request without prescribing tool permissions or polling."""
    if task_name:
        arguments = dict(binding["profile"]["native_arguments"], task_name=task_name, message=message)
        operation = "spawn_agent"
    else:
        arguments = dict(target=binding["agent"], message=message)
        operation = "followup_task"
    text = (f"Use collaboration.{operation} exactly once with these literal fields. "
            "No other actions. Do not change permissions. "
            + (EVENT_RETURN if events else "Use the native completion when available. ")
            + json.dumps(arguments, ensure_ascii=False, separators=(",", ":")))
    turn = codex_turn(pm, binding["workspace"], text)
    args = ["--cd", binding["workspace"], "resume", pm.partition(":")[2]]
    return dict(app_server_turn=turn, cli_prompt=text, cli_arguments=args)


def codex_reuse_prompt(agent, ready, events):
    return ("Use collaboration.followup_task once with exactly these fields. No other actions. "
            + (EVENT_RETURN if events else "Use the native completion when available. ")
            + json.dumps(dict(target=agent, message=ready),
                         ensure_ascii=False, separators=(",", ":")))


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
    """Join only unambiguous completed cells. Keep other calls visibly incomplete."""
    # A repeated tool ID cannot complete a cell. Leave the ambiguous rows
    # untouched so they cannot provide a successful exit for any command.
    counts = Counter(row["payload"]["call_id"] for row in events if row["type"] == "response_item"
                     and isinstance(row["payload"].get("call_id"), str))
    result, scripts, cells, waits, seen = [], set(), {}, {}, set()
    for row in events:
        item = row["payload"]
        cid = item.get("call_id")
        if row["type"] != "response_item" or not isinstance(cid, str) or counts[cid] != 2:
            result.append(row)
            continue
        kind = item.get("type")
        if kind in {"custom_tool_call", "function_call"} and item.get("namespace") in (None, "functions"):
            if item.get("name") == "exec":
                scripts.add(cid)
            if item.get("name") == "wait":
                try:
                    args = records.decode(item["arguments"])
                    cell = args.get("cell_id")
                except (KeyError, TypeError, ValueError, AttributeError):
                    cell = None
                if isinstance(cell, str) and cell in cells:
                    chain, parts = cells.pop(cell)
                    if args.get("terminate", False) is False and cid not in waits:
                        waits[cid] = cell, [*chain, row], parts
                        continue
        output = item.get("output")
        header = _script_header(output)
        match = re.fullmatch(r"Script running with cell ID ([\w:.-]+)\nWall time [\d.]+ seconds\nOutput:\s*", header)
        segment = output[1:] if isinstance(output, list) else []
        if kind == "custom_tool_call_output" and cid in scripts and match:
            cell = match[1]
            if cell not in seen:
                cells[cell] = [row], segment
                seen.add(cell)
            else:
                cells.pop(cell, None)
            continue
        if kind == "function_call_output" and cid in waits:
            cell, chain, parts = waits.pop(cid)
            chain.append(row)
            parts.extend(segment)
            if match and match[1] == cell:
                cells[cell] = chain, parts
            elif isinstance(output, list) and header.split("\n", 1)[0] in {"Script completed", "Script failed"}:
                original = chain[0]
                result.append(dict(original, payload=dict(original["payload"], output=[output[0], *parts]),
                                   native_wait_chain=chain))
            continue
        result.append(row)
    return result


def native_permission_context(host):
    if host == "codex":
        return dict(hooks=["SessionStart", "Stop"])
    return dict(hooks=["SessionStart", "UserPromptSubmit", "Stop"],
                tools=["Agent", "SendMessage", "Read", "Bash"])


def codex_read_options(args, binding):
    """Only non-escalating native read options in the exact bound workspace."""
    return (set(args) <= {"cmd", "workdir", "yield_time_ms", "max_output_tokens", "login"}
            and args.get("workdir", binding["workspace"]) == binding["workspace"])


def codex_spawn_turn(pm, cwd, arguments, *, events=False):
    text = ("Use collaboration.spawn_agent once with exactly these fields. "
            "No other actions. "
            + (EVENT_RETURN if events else "Use the native completion when available. ")
            + json.dumps(arguments, ensure_ascii=False, separators=(",", ":")))
    return codex_turn(pm, cwd, text)


def codex_stop_turn(pm, binding):
    message = "Stop work and report any remaining writes or resource use for " + binding["marker"]
    text = ("First call collaboration.followup_task exactly once with the following fields. "
            "Use the native completion event. "
            "Return its exact acknowledgment. No other actions. "
            + json.dumps(dict(target=binding["agent"], message=message),
                         ensure_ascii=False, separators=(",", ":")))
    return codex_turn(pm, binding["workspace"], text)


def codex_parallel_turn(pm, root, binding, messages, phase, *, shared, events=False):
    """Format the authorized targets; client-owned event mode needs no model polling."""
    finish = ("Return immediately after sending. Do not wait for the child. "
              if phase == "dispatch" and len(messages) == 1 else
              "Use native completion events for the requested targets. ")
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
                 "expected a supported shared workspace launch")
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
    if profile["host"] == "codex" and "fork_turns" not in fields and "fork_context" in fields:
        options.pop("fork_turns", None)
        options["fork_context"] = False
    missing = sorted(options.keys() - fields)
    require(not missing, "native creation tool lacks required role, isolation, model or effort fields: "
             + ", ".join(missing))
    if "effort" in options:
        require(_supports_effort(data.get("claude_version")),
                 "Claude Agent effort requires an observed client version of at least 2.1.292")




def _codex_events(events):
    for event in events:
        item = event.get("payload", {})
        kind = item.get("type")
        if event["type"] == "event_msg" and kind in {"item_started", "item_completed"}:
            if item.get("item", {}).get("type") in {"CommandExecution", "FileChange"}:
                yield kind, item["item"]
        elif event["type"] == "response_item":
            if kind and kind.endswith("_call"):
                yield "call", item
            elif kind in ("function_call_output", "custom_tool_call_output"):
                yield "output", item


def native_event_settlement(host, events, *, workspace=None):
    """Observe facts for resource protection without interpreting turn choreography."""
    from lib.hosts.native_processes import NativeSettlement, settle_stream
    if host == "codex":
        return settle_stream(_codex_events(events), workspace=workspace)
    facts = NativeSettlement()
    pending = {}
    for event in events:
        message = event["message"]
        require(message.get("role") == event["type"], "untrusted Claude event role")
        for block in message["content"] if isinstance(message["content"], list) else ():
            if event["type"] == "assistant" and block.get("type", "").endswith("tool_use"):
                cid = block.get("id")
                name = pending[cid] = block.get("name")
                if name in {"Agent", "Task"} or block.get("input", {}).get("run_in_background"):
                    facts.unresolved[cid] = "unverified background work"
            elif event["type"] == "user" and block.get("type") == "tool_result":
                tool = pending.pop(block.get("tool_use_id"), None)
                if tool in {"Write", "Edit", "MultiEdit", "NotebookEdit"} and not block.get("is_error"):
                    facts.changed_files = True
        result = event.get("toolUseResult")
        if isinstance(result, dict) and result.get("backgroundTaskId"):
            facts.unresolved[None] = "unverified Claude background process"
        elif isinstance(result, dict) and result.get("interrupted") is True:
            facts.unknown[None] = "interrupted Claude tool"
    facts.unresolved.update(dict.fromkeys(pending, "unfinished native tool"))
    return facts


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
