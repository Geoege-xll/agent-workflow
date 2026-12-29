"""宿主调用参数、回执格式与 AGY 原生任务包引用。"""

from collections import Counter
import json
import os
from pathlib import Path
import re
import shlex
import sys

from lib.runtime import record_io as records
from lib.runtime.contracts import TaskGraphError, require


# 各宿主都必须使用同一 UUID、nonce 和父子身份规则。这里不读取宿主日志。
AGY_CONVERSATION_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
AGY_PARENT_ERROR = "AGY dispatch requires --pm-id antigravity:<current parent conversation UUID>"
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


def validate_child_id(parent: str, agent_id: str) -> None:
    if not isinstance(agent_id, str) or not AGY_CONVERSATION_UUID.fullmatch(agent_id) or parent == agent_id:
        raise TaskGraphError("AGY binding requires the child conversation UUID returned by invoke_subagent")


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




def _context_only(item):
    """External context metadata has neither a tool result nor a call to settle."""
    return (item.keys() == {"type", "namespace", "name", "id"} and item["type"] == "function_call_output"
            and all(isinstance(value, str) and value.strip() for value in item.values())
            and item["namespace"] != "functions"
            and item["name"] not in {"exec", "exec_command", "write_stdin", "wait", "spawn_agent"})


def _codex_events(events):
    turn = None
    for event in events:
        item = event.get("payload", {})
        kind = item.get("type")
        if event["type"] == "event_msg":
            if kind == "task_started":
                turn = item.get("turn_id")
            elif kind in {"task_complete", "turn_aborted"}:
                turn = None
            elif kind in {"item_started", "item_completed"}:
                execution = item.get("item")
                if isinstance(execution, dict) and execution.get("type") in {"CommandExecution", "FileChange"}:
                    # A delayed exit can still carry its original turn identity.
                    yield kind, dict(execution, turn_id=item.get("turn_id"))
        elif event["type"] == "response_item":
            if isinstance(kind, str) and kind.endswith("_call"):
                yield "call", dict(item, turn_id=item.get("turn_id", turn))
            elif kind in ("function_call_output", "custom_tool_call_output") and not _context_only(item):
                yield "output", dict(item, turn_id=item.get("turn_id", turn))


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
