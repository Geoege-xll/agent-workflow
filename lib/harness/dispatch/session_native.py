"""Read only the current session's native child transcript. No pool or retained credentials."""
import re
import hashlib
import json
import shlex
from pathlib import Path

from lib.runtime.safe_text import read_file

from lib.harness.task_graph import records
from lib.harness.dispatch import host_events, native_evidence
from lib.harness.task_graph.model import TaskGraphError


MAX_EVENTS = 50_000


def require(condition, message):
    if not condition:
        raise TaskGraphError(message)


def _rows(path, select, *, child=False):
    return host_events._native_events(path, select, source="child" if child else "parent", limit=MAX_EVENTS)


def prompt(marker, kind):
    return f"Independent {kind}. Use no tools. Reply exactly READY {marker}"


def _options(profile, host):
    effort = "reasoning_effort" if host == "codex" else "effort"
    return {key: value for key, value in (("model", profile["model"]), (effort, profile["effort"]))
            if value is not None}


def _initial(binding):
    return binding["initial_marker"] if binding.get("reuse") else binding["marker"]


def activation_path(binding):
    marker = binding["marker"]
    require(re.fullmatch(r"xy-[0-9a-f]{32}", marker), "invalid activation marker")
    return Path(binding["workspace"]).parent / (marker + ".activation.txt")


def _check_resume_context(context, binding):
    require(context.get("cwd") == binding["workspace"], "wrong Codex CLI workspace")
    sandbox = context.get("sandbox_policy") or {}
    if binding["kind"] == "writer":
        require(sandbox.get("type") == "workspace-write"
                and sandbox.get("exclude_tmpdir_env_var") is True
                and sandbox.get("exclude_slash_tmp") is True
                and not sandbox.get("writable_roots"), "unconfined Codex Writer")
    else:
        require(sandbox.get("type") == "read-only", "Codex review requires a read-only sandbox")


def codex_turn(pm, cwd, text, *, writable=False):
    """Parameters for one turn/start on the resident parent, never on a child."""
    sandbox = dict(type="readOnly", networkAccess=False)
    if writable:
        sandbox.update(type="workspaceWrite", writableRoots=[],
                       excludeSlashTmp=True, excludeTmpdirEnvVar=True)
    return dict(threadId=pm.partition(":")[2], cwd=str(cwd), runtimeWorkspaceRoots=[str(cwd)],
                sandboxPolicy=sandbox, input=[dict(type="text", text=text)])


def parallel_message(root, pm, task, phase):
    """Recheck one idle Writer before the PM forwards any work."""
    from lib.harness.dispatch import session_roles
    require(phase in ("probe", "dispatch"), "unknown parallel dispatch phase")
    binding = task["binding"]
    agent, thread = binding["agent"], binding["thread"]
    marker, profile = binding["marker"], binding["profile"]
    require(binding.get("codex_resume") and not binding.get("reuse")
            and binding["kind"] == "writer" and binding.get("launch_contract") == "codex-task-v1",
            "expected a fresh managed Codex Writer")
    turns, events, _ = _codex(root, pm.partition(":")[2], agent, thread, binding)
    receipt = "BOUND " + marker
    expected = ["READY " + marker] + ([receipt] if phase == "dispatch" else [])
    require(turns == expected and not any(kind == "call" for kind, _ in _codex_events(events)),
            "expected an idle Writer with matching no-tool acknowledgments")
    _runtime("codex", binding, events, False)
    if phase == "probe":
        return dict(target=agent, message="Use no tools. Do no work. Reply exactly " + receipt)
    path = activation_path(binding)
    activation, (_, skills) = session_roles.activation_bundle(profile, marker)
    require(read_file(path) == activation.encode("utf-8"), "bound activation changed")
    files = [str(path)] + [name for name, _ in skills]
    scope = json.dumps(task["approval"]["scope"], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    message = (
        f"PM verified {profile['role']} in {binding['workspace']}. "
        "Read activation then Skills in order, one functions.exec each. Substitute each quoted PATH:\n"
        '// @exec: {"max_output_tokens":50000}\n'
        'text(await tools.exec_command({cmd:"cat -- PATH",max_output_tokens:50000}));\n'
        f"Paths: {json.dumps([shlex.quote(p) for p in files], ensure_ascii=False)}. "
        "For ordinary references (rules.md, verification-scope.md), locate headings first, "
        "read applicable ranges including prerequisites and exceptions once, full text if required or unclear. "
        "Batch independent authorized reads only, checking each. Stay in scope. "
        'For each literal approved verification command use its own functions.exec: '
        'text(await tools.exec_command({cmd:"COMMAND"})); Never combine verification calls. '
        f"On success reply exactly DELIVERED {marker}. Approved task data: {scope}")
    return dict(target=agent, message=message)


def codex_task_name(binding):
    """Public launch commitment; this does not authenticate or decode message text."""
    contract = {"version": "codex-task-v1", "prompt": prompt(_initial(binding), binding["kind"]),
                "workspace": binding["workspace"], "profile": binding["profile"],
                "fork_turns": "none"}
    encoded = json.dumps(contract, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    return "awf_" + hashlib.sha256(encoded).hexdigest()


def _opaque_codex_message(value):
    # Recognize only the native stored envelope syntax; never interpret its contents.
    return isinstance(value, str) and bool(re.fullmatch(r"gAAAAA[A-Za-z0-9_-]{94,}={0,2}", value))


def _codex_child(number, row):
    """Project native turn events, retaining exact tool rows for receipt matching."""
    # Count the original rows, including ignored progress events. Filtering
    # neither moves the metadata check nor expands the transcript budget.
    require(number < MAX_EVENTS, "too many Codex child events")
    kind = row.get("type")
    if number == 0 or kind == "session_meta":
        require(number == 0 and kind == "session_meta",
                "ambiguous child origin" if number else "missing child metadata")
        fields = ("id", "cwd", "source")
    elif kind == "turn_context":
        fields = ("turn_id", "cwd", "sandbox_policy", "model", "effort")
    elif kind == "event_msg":
        if row["payload"].get("type") not in {"task_started", "task_complete", "turn_aborted", "user_message"}:
            return None
        fields = ("type", "turn_id", "reason", "message", "last_agent_message")
    elif kind == "response_item":
        item = row["payload"]
        if "call_id" in item or item.get("type") in {"function_call", "custom_tool_call",
                                                     "function_call_output", "custom_tool_call_output"}:
            return row
        return None
    else:
        return None
    payload = row["payload"]
    return dict(type=kind, payload={k: payload[k] for k in fields if k in payload})


def _codex(root, owner, agent, thread, binding, *, stopping=False):
    profile = binding["profile"]
    startup = prompt(_initial(binding), binding["kind"])
    resume = prompt(binding["marker"], binding["kind"]) if binding.get("reuse") else None
    task_name = codex_task_name(binding) if binding.get("launch_contract") == "codex-task-v1" else None

    def launch(number, row):
        if number == 0:
            native_evidence._pm_metadata(row, owner, root)
        item = row.get("payload", {})
        if (row.get("type") == "response_item" and item.get("type") == "function_call"
                and item.get("namespace") == "collaboration"
                and item.get("name") in ("spawn_agent", "followup_task")):
            args = host_events._collaboration_arguments(item)
            contract_launch = (task_name and args.get("task_name") == task_name
                               and _opaque_codex_message(args.get("message")))
            if args.get("message") == startup or contract_launch:
                if task_name:
                    require(args.get("task_name") == task_name, "wrong Codex launch contract")
                require(item["name"] == "spawn_agent" and args.get("fork_turns") == "none"
                        and "/root/" + args["task_name"] == agent, "unexpected child or inherited context")
                require(("agent_type" not in args if profile.get("mode") == "injected"
                         else args.get("agent_type") == profile["selector"]) and
                        {key: args[key] for key in ("model", "reasoning_effort") if key in args}
                        == _options(profile, "codex"), "native Codex role or preferences changed")
                return "spawn", item["call_id"]
            if item["name"] == "spawn_agent" and agent == "/root/" + str(args.get("task_name")):
                return "unverified_prompt", item["call_id"]
            if resume and args.get("message") == resume:
                require(item["name"] == "followup_task" and args.get("target") == agent,
                        "wrong Codex reuse target")
                return "resume", item["call_id"]
        if row.get("type") == "event_msg" and item.get("type") == "item_completed":
            event = item.get("item", {})
            if (event.get("type") == "SubAgentActivity" and event.get("kind") in ("started", "interacted")
                    and (event.get("agent_path") == agent or event.get("agent_thread_id") == thread)):
                require(item.get("thread_id") == owner and event.get("agent_path") == agent
                        and event.get("agent_thread_id") == thread, "wrong native activity target")
                return event["kind"], event["id"]

    launches = [call for path in native_evidence._pm_paths("codex", owner)
                for call in _rows(path, launch)]
    started = {value for kind, value in launches if kind == "started"}
    require(not any(kind == "unverified_prompt" and value in started for kind, value in launches),
            "Codex launch prompt unavailable or mismatched; READY alone cannot authorize binding")
    launches = [(kind, value) for kind, value in launches if kind != "unverified_prompt"]
    requests = [val for kind, val in launches if kind == "resume"]
    if resume:
        require(len(requests) == 1, "missing Codex followup")
    launches = [(k, v) for k, v in launches if k != "interacted" or v in requests]
    require([k for k, _ in launches] == ["spawn", "started"] + (["resume", "interacted"] if resume else [])
            and launches[0][1] and launches[0][1] == launches[1][1]
            and (not resume or launches[2][1] == launches[3][1] != launches[0][1]),
            "missing matching native launch")

    require(isinstance(thread, str) and host_events.SESSION_UUID.fullmatch(thread),
            "Codex child thread UUID required")
    paths = host_events._child_rollouts(thread)
    require(len(paths) == 1, "missing or ambiguous Codex child")
    events = _rows(next(iter(paths)), _codex_child, child=True)
    require(events, "missing child metadata")
    meta = events[0]["payload"]
    spawn = meta["source"]["subagent"]["thread_spawn"]
    require(meta["id"] == thread and meta["cwd"] == binding["workspace"] and spawn["parent_thread_id"] == owner
            and spawn["depth"] == 1 and spawn.get("agent_path", thread) == agent,
            "wrong native child, parent or workspace")
    if profile.get("mode") == "injected":
        require(spawn.get("agent_role") in (None, "default"), "unexpected named child")
    else:
        require(spawn.get("agent_role") == profile["role"], "wrong child role")
    activated = 0
    turns = []
    active = None
    interrupted = False
    seen = set()
    tools = False
    contexts = set()
    cancelled_before_context = set()
    for position, row in enumerate(events[1:], 1):
        if row.get("type") == "turn_context":
            if binding.get("codex_resume"):
                _check_resume_context(row["payload"], binding)
                contexts.add(row["payload"].get("turn_id"))
            require(row["payload"].get("cwd", binding["workspace"]) == binding["workspace"],
                    "Codex child workspace changed")
        if row.get("type") == "turn_context" and "mode" not in profile:
            for key in ("model", "effort"):
                if profile[key] is not None:
                    require(row["payload"].get(key) == profile[key], "child preferences changed")
        if (row.get("type") == "response_item"
                and row["payload"].get("type") in {"function_call", "custom_tool_call"}):
            require(active, "tool outside native turn")
            tools = True
        if row.get("type") != "event_msg":
            continue
        item = row["payload"]
        if item.get("type") == "task_started":
            require(not active and item.get("turn_id") and item["turn_id"] not in seen, "ambiguous child turn")
            active = item["turn_id"]
            seen.add(active)
            begin = position
        if item.get("type") == "turn_aborted":
            # Disconnection can cancel a follow-up before Codex starts its
            # execution context. It conveys no authority, evidence or stop.
            # Only stop preflight and STOPPED verification can traverse it.
            if (stopping and binding.get("codex_resume") and turns
                    and active and active == item.get("turn_id") and item.get("reason") == "interrupted"
                    and not tools and active not in contexts and position == begin + 1):
                cancelled_before_context.add(active)
                active = None
                continue
            # Only a later completed turn of the same read-only Reviewer can
            # supply its verdict and commands. Retain all earlier tool evidence.
            require(binding["kind"] == "reviewer" and len(turns) == 1
                    and active and item.get("turn_id") == active
                    and item.get("reason") == "interrupted",
                    "unexpected interrupted Codex turn")
            active = None
            interrupted = True
            tools = False
            continue
        if item.get("type") == "task_complete":
            require(active and item.get("turn_id") == active, "wrong completed turn")
            text = item.get("last_agent_message")
            require(not tools or not str(text).startswith("READY "), "tool before native readiness")
            if text == "READY " + binding["marker"]:
                activated = position + 1
            turns.append(text)
            interrupted = False
            tools = False
            active = None
    require(not active and not interrupted, "child is still running")
    require(turns, "missing terminal result")
    if binding.get("codex_resume"):
        require(contexts == seen - cancelled_before_context, "missing Codex CLI turn context")
    if task_name:
        initial_ready = "READY " + _initial(binding)
        require(turns[0] == initial_ready and turns.count(initial_ready) == 1,
                "missing or ambiguous initial contract readiness")
    return turns, events[begin:], events[activated:]


def _claude_launch(root, owner, parent, agent, binding):
    """Verify the Agent launch and optional SendMessage together in the PM log."""
    marker = _initial(binding)
    startup = prompt(marker, binding["kind"])
    request = prompt(binding["marker"], binding["kind"]) if binding.get("reuse") else None
    profile = binding["profile"]
    selector = "general-purpose" if profile.get("mode") == "injected" else profile["selector"]
    call = follow = launch_uuid = resolved = None
    prior_ids = set()

    def select(_, row):
        # One host snapshot for launch, tool result and optional followup. Keep
        # only prior IDs until every expected launch or followup has appeared.
        nonlocal call, follow, launch_uuid, resolved
        blocks = row.get("message", {}).get("content")
        if not isinstance(blocks, list):
            return
        main = native_evidence._claude_main(row, owner, root)
        matched = None
        for block in blocks:
            if not isinstance(block, dict):
                continue
            if row.get("type") == "assistant" and block.get("type") == "tool_use":
                args = block.get("input", {})
                cid = block.get("id")
                if main and (call and cid == call or follow and cid == follow[0]):
                    raise TaskGraphError("ambiguous Claude reuse or launch ID")
                if block.get("name") == "Agent" and args.get("description") == marker:
                    require(main and call is None and isinstance(cid, str)
                            and re.fullmatch(r"(?:call|toolu)_[A-Za-z0-9_-]{1,200}", cid)
                            and cid not in prior_ids, "missing or ambiguous Claude Agent launch")
                    if binding.get("managed_worktree"):
                        require(args.get("isolation") == "worktree", "missing Claude isolation")
                    require(args.get("prompt") == startup, "Claude startup prompt differs from the prepared invocation")
                    options = {k: args[k] for k in ("model", "effort") if args.get(k) is not None}
                    require(args.get("subagent_type") == selector and options == _options(profile, "claude"),
                            "native Claude role or preferences changed")
                    call, launch_uuid = cid, row["uuid"]
                    matched = "call"
                if (main and request and block.get("name") == "SendMessage"
                        and args.get("message") == request):
                    require(call and not matched and not follow and isinstance(cid, str) and cid and args.get("to") == agent,
                            "wrong Claude reuse target")
                    require(cid not in prior_ids, "ambiguous Claude reuse")
                    follow = cid, row["uuid"]
                    matched = "follow"
            elif row.get("type") == "user" and block.get("type") == "tool_result":
                cid = block.get("tool_use_id")
                source = row.get("sourceToolAssistantUUID") or row.get("parentUuid")
                if main and call and cid == call:
                    output = row.get("toolUseResult")
                    require(not matched and not block.get("is_error") and source == launch_uuid
                            and isinstance(output, dict) and output.get("agentId") == agent
                            and output.get("status") in {"completed", "async_launched"},
                            "Claude Agent result does not match the PM launch")
                    resolved = output.get("resolvedModel")
                    matched = "result"
                elif main and follow and cid == follow[0]:
                    require(not matched and not block.get("is_error")
                            and source == follow[1],
                            "failed Claude reuse")
                    matched = "ack"
            else:
                continue
            if main and (not call or request and not follow) and isinstance(cid, str):
                prior_ids.add(cid)
        return matched

    sequence = _rows(parent, select)
    if request:
        require(sequence[2:] == ["follow", "ack"], "missing or ambiguous Claude reuse")
        sequence = sequence[:2]
    if binding.get("managed_worktree"):
        require(binding.get("worktree_agent") == agent and binding.get("worktree_call") == call,
                "Claude worktree agent or launch changed")
    require(sequence == ["call", "result"],
            "Claude Agent result does not match the PM launch")
    return resolved


def _claude_child(_, row):
    """Preserve response boundaries without retaining private reasoning blocks."""
    if row.get("type") not in ("assistant", "user"):
        return None
    if row["type"] == "assistant":
        blocks = row["message"]["content"]
        # Tool rows are matched byte-for-byte against submitted command evidence.
        if blocks and all(b.get("type") in {"thinking", "redacted_thinking"} for b in blocks):
            row = dict(row, message=dict(row["message"], content=[{"type": b["type"]} for b in blocks]))
    return row


def _claude(root, owner, agent, binding):
    require(re.fullmatch(r"[A-Za-z0-9_-]{1,128}", agent), "invalid Claude child")
    parent = host_events._prepared_parent("claude", owner)
    resolved = _claude_launch(root, owner, parent, agent, binding)
    path = parent.parent / owner / "subagents" / f"agent-{agent}.jsonl"
    events = _rows(path, _claude_child, child=True)
    activated = 0
    turns = []
    start = 0
    tools = False
    for position, row in enumerate(events):
        require(row.get("agentId") == agent and row.get("sessionId") == owner
                and row.get("cwd") == binding["workspace"] and row.get("isSidechain") is True,
                "wrong Claude child session or workspace")
        if row["type"] == "assistant":
            actual = row["message"].get("model")
            require(resolved is None or actual is None or resolved == actual,
                    "Claude parent and child model evidence disagree")
            tools |= any(b.get("type") == "tool_use" for b in row["message"]["content"])
        if row["type"] == "assistant" and row["message"].get("stop_reason") == "end_turn":
            # Claude Code may emit a separate end_turn record for the thinking
            # blocks of the same response. Keep the events and pending tools.
            message = row["message"]
            following = events[position + 1] if position + 1 < len(events) else {}
            next_message = following.get("message", {})
            if (message["content"] and all(block.get("type") in {"thinking", "redacted_thinking"}
                                           for block in message["content"])
                    and isinstance(message.get("id"), str) and message["id"].strip()
                    and following.get("type") == "assistant"
                    and next_message.get("stop_reason") == "end_turn"
                    and all(message.get(k) == next_message.get(k) for k in ("id", "model", "effort"))
                    and any(b.get("type") == "text" for b in next_message["content"])):
                continue
            begin, start = start, position + 1
            turns.append("".join(block["text"] for block in row["message"]["content"]
                                 if block.get("type") == "text"))
            if turns[-1] == "READY " + binding["marker"]:
                activated = position + 1
            require(not tools or not turns[-1].startswith("READY "), "tool before native readiness")
            tools = False
    require(events and events[-1]["type"] == "assistant"
            and events[-1]["message"].get("stop_reason") == "end_turn", "Claude child still active")
    return turns, events[begin:], events[activated:]


def codex_shell_arguments(call):
    """Recognize exactly one literal exec wrapper; never execute transcript code."""
    if call.get("type") == "function_call" and call.get("name") == "exec_command" and call.get("namespace") in (None, "functions"):
        return host_events._collaboration_arguments(call)
    if call.get("type") != "custom_tool_call" or call.get("name") != "exec" or call.get("namespace") not in (None, "functions"):
        return None
    source = call.get("input", "")
    # The outer exec renderer has a separate output budget from exec_command.
    source = re.sub(r'\A// @exec: \{"max_output_tokens": *[1-9][0-9]{0,6}\}\r?\n', '', source, count=1)
    match = re.fullmatch(r'\s*text\(await tools\.exec_command\((\{.*\})\)\);?\s*', source, re.S)
    if not match:
        return None
    # JSON strings protect embedded source text from key normalization.
    parts = re.split(r'("(?:[^"\\]|\\.)*")', match[1])
    for i in range(0, len(parts), 2):
        parts[i] = re.sub(r'([A-Za-z_][A-Za-z_0-9]*)\s*:', r'"\1":', parts[i])
    try:
        def unique(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("duplicate key")
                result[key] = value
            return result
        args = json.loads("".join(parts), object_pairs_hook=unique)
        return args if isinstance(args, dict) and isinstance(args.get("cmd"), str) else None
    except ValueError:
        return None


def codex_shell_output(result):
    raw = result.get("output")
    if result.get("type") != "custom_tool_call_output":
        return raw
    if not isinstance(raw, list) or len(raw) != 2:
        return None
    if any(not isinstance(b, dict) or b.get("type") != "input_text" or not isinstance(b.get("text"), str) for b in raw):
        return None
    return raw[1]["text"] if raw[0]["text"].startswith("Script completed") else None


def _codex_execution(result):
    """Distinguish an explicit process exit from an incomplete or ambiguous receipt."""
    raw = codex_shell_output(result)
    if not isinstance(raw, str):
        return None, None
    if raw.lstrip().startswith("{"):
        value = records.decode(raw)
        if (isinstance(value, dict) and type(value.get("exit_code")) is int
                and isinstance(value.get("output"), str) and value.get("session_id") is None):
            return value["exit_code"], value["output"]
        return None, None
    header, separator, text = raw.replace("\r\n", "\n").partition("\nOutput:")
    codes = re.findall(r"(?m)^Process exited with code (.*)$", header)
    if (separator and (not text or text.startswith("\n"))
            and len(codes) == 1 and re.fullmatch(r"0|[1-9][0-9]{0,2}", codes[0])):
        return int(codes[0]), text.removeprefix("\n")
    return None, None


def codex_success_text(result):
    """One success rule for Skill reads and command receipts, including empty stdout."""
    code, text = _codex_execution(result)
    return text if code == 0 else None


def _codex_events(events):
    """Only host-side user, runtime and tool events can attest activation."""
    for event in events:
        item = event.get("payload", {})
        kind = item.get("type")
        if event.get("type") == "event_msg" and kind == "task_started":
            yield "turn", item["turn_id"]
        elif event.get("type") == "event_msg" and kind in ("task_complete", "turn_aborted"):
            yield "end", None
        elif event.get("type") == "turn_context":
            yield "context", item
        elif event.get("type") == "event_msg" and kind == "user_message":
            yield "input", item.get("message")
        elif event.get("type") == "response_item":
            if kind in ("function_call", "custom_tool_call"):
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
                if block.get("type") == "tool_use":
                    yield "call", block
            yield "end", None
        elif isinstance(message["content"], str):
            text = message["content"]
            if event.get("isMeta") is True and event.get("origin") == {"kind": "coordinator"}:
                text = text.removeprefix("The coordinator sent a message while you were working:\n")
            yield "input", text
        else:
            for block in message["content"]:
                if block.get("type") == "text":
                    yield "input", block.get("text")
                elif block.get("type") == "tool_result":
                    yield "output", block


def _cat_path(command):
    if not isinstance(command, str) or not command.startswith("cat "):
        return None
    try:
        args = shlex.split(command)
    except ValueError:
        return None
    path = args[-1]
    # Native Writers sometimes single-quote even a shell-safe absolute path.
    literals = {shlex.quote(path)}
    if "'" not in path:
        literals.add("'" + path + "'")
    if any(command == prefix + literal for prefix in ("cat ", "cat -- ") for literal in literals):
        return path


def _claude_read(tool, args):
    """Only a complete Read or an explicit range can attest the approved text."""
    if (tool == "Read" and isinstance(args, dict) and set(args) <= {"file_path", "limit", "offset"}
            and type(args.get("limit", 1)) is int and args.get("limit", 1) > 0
            and type(args.get("offset", 1)) is int and args.get("offset", 1) >= 0):
        return args.get("file_path"), max(1, args.get("offset", 1)), args.get("limit")
    return None, 1, None


def _shell_read(command):
    if isinstance(command, str):
        match = re.fullmatch(r"sed -n '([1-9][0-9]{0,7}),([1-9][0-9]{0,7})p' (.+)", command)
        if match:
            start, end = map(int, match.groups()[:2])
            if end >= start:
                return _cat_path("cat " + match[3]), start, end - start + 1
        return _cat_path(command), 1, None
    return None, 1, None


def _full_text(content, expected, *, numbered=False, start=1):
    if not isinstance(content, str):
        return False
    content = content.replace("\r\n", "\n").removesuffix("\n")
    original = expected.replace("\r\n", "\n")
    expected = original.removesuffix("\n")
    if content == expected:
        return True
    if not numbered:
        return False
    lines = content.split("\n")
    for i, line in enumerate(lines):
        match = re.fullmatch(r"[ \t]*([0-9]+)(?:→|\t)(.*)", line)
        if not match or match[1] != str(i + start):
            return False
        lines[i] = match[2]
    # Claude Read may number the final empty line of a newline-terminated file.
    # Keep checking every line number, including that last line.
    return "\n".join(lines) in (expected, original)


def _read_status(host, result, expected, start=1):
    """Only an explicit host failure permits a retry. Damaged evidence never does."""
    if host == "claude":
        if result.get("is_error") is True:
            return "failed"
        if result.get("is_error", False) is not False:
            return "invalid"
        content = result.get("content")
        if isinstance(content, list):
            content = "".join(b["text"] for b in content if b.get("type") == "text")
    else:
        code, content = _codex_execution(result)
        if code is None:
            return "invalid"
        if code != 0:
            return "failed"
    return "verified" if _full_text(content, expected, numbered=host == "claude", start=start) else "invalid"


def _read_succeeded(host, result, expected, start=1):
    return _read_status(host, result, expected, start) == "verified"


def _codex_read_options(args, binding):
    return (set(args) <= {"cmd", "workdir", "yield_time_ms", "max_output_tokens", "login"}
            and args.get("workdir", binding["workspace"]) == binding["workspace"])


def _consultation_input(profile, workspace, path):
    if not isinstance(path, str) or not path or path.startswith("-") or not path.isprintable():
        return None
    base = Path(workspace)
    target = base / path
    if ".." in target.parts or not target.is_relative_to(base):
        return None
    if not any(target.is_relative_to(base / item) for item in profile["consultation_inputs"]):
        return None
    if target.resolve(strict=True) != target or not target.is_file() or target.stat().st_nlink != 1:
        return None
    return target


def consultation_read(profile, workspace, tool, args):
    """Claude hook 与原生回执共用已批准输入范围。"""
    from lib.harness.dispatch import session_roles
    if tool != "Read" or not isinstance(args, dict) or not profile.get("consultation_inputs"):
        return False
    path, _, _ = _claude_read(tool, args)
    try:
        return bool(isinstance(path, str) and (
            _consultation_input(profile, workspace, path)
            or path in session_roles.instructions(profile)["skill_files"]
            or session_roles.supplemental_material(profile, path)))
    except (ValueError, RuntimeError, OSError, KeyError, TypeError):
        return False


def _runtime(host, binding, events, success, *, verified_ids=frozenset(), review=None):
    profile = binding["profile"]
    observed = dict(model=None, effort=None, skills_read=[], role_verified=False,
                    supplemental_read=[], supplemental_sources={}, skill_commands_verified=[])
    try:
        return _attest(host, binding, events, success, profile, observed, verified_ids, review)
    except TaskGraphError as exc:
        exc.feedback = observed
        raise
    except (KeyError, TypeError, ValueError, AttributeError, OSError, RuntimeError) as exc:
        invalid = TaskGraphError("malformed native activation or runtime evidence")
        invalid.feedback = observed
        raise invalid from exc


def preference_matches(host, key, expected, actual):
    if expected is None or actual == expected:
        return True
    return (host == "claude" and key == "model" and expected in ("sonnet", "opus", "haiku", "fable")
            and isinstance(actual, str)
            and re.fullmatch(r"claude-" + expected + r"-[0-9]+(?:[.-][0-9]+)*", actual) is not None)


def claude_tool_preferences(profile, event):
    """PreToolUse can veto an explicit mismatch, never certify an entire turn."""
    effort = event.get("effort")
    if isinstance(effort, dict):
        effort = effort.get("level")
    return all(value is None or preference_matches("claude", key, profile.get(key), value)
               for key, value in (("model", event.get("model")), ("effort", effort)))


def _attest(host, binding, events, success, profile, observed, verified_ids, review):
    stream = _codex_events if host == "codex" else _claude_events
    if success:
        from lib.harness.dispatch import session_roles
        activation, (_, files) = session_roles.activation_bundle(profile, binding["marker"])
        paths = {path: (skill, body) for (path, body), skill in zip(files, profile["skills"], strict=True)}
    consulting = bool(profile.get("consultation_inputs"))
    input_reads = {}
    audited = set()
    pending = {}
    next_line = {}
    seen = set()
    remaining = set(verified_ids)
    reported = set()
    missing = set()
    turn = None
    activation_call = None
    claude_file = binding.get("claude_activation_file", False)
    if claude_file:
        require(host == "claude" and binding.get("managed_worktree") is True,
                "Claude file activation requires the bound managed workspace")
    file_activation = claude_file or (host == "codex" and binding.get("codex_resume"))
    for kind, item in stream(events):
        if kind == "turn":
            turn = item
            reported.clear()
        elif kind == "end" and success:
            turn = None
            missing.update({"model", "effort"} - reported)
            if any(profile[key] is not None for key in missing):
                observed.update(dict.fromkeys(missing))
            for key in ("model", "effort"):
                require(profile[key] is None or key in reported, "missing native " + key + " evidence")
        elif kind == "context":
            if host == "codex":
                require(turn and item.get("turn_id", turn) == turn, "wrong native runtime turn")
            for key in ("model", "effort"):
                value = item.get(key)
                if value is None:
                    continue
                require(isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_.:/-]{1,160}", value),
                        "invalid native runtime field")
                prior, observed[key] = observed[key], value
                require(preference_matches(host, key, profile[key], value)
                        and prior in (None, value), "child preferences changed")
                reported.add(key)
        elif success and kind == "input":
            if not observed["role_verified"] and not file_activation:
                require(isinstance(item, str) and item.startswith(activation), "missing current role activation")
                observed["role_verified"] = True
            else:
                require(isinstance(item, str) and activation not in item, "replayed role activation")
        elif success and kind == "call":
            call_id = item.get("call_id" if host == "codex" else "id")
            if call_id in verified_ids:
                # The final turn supplied the receipt. The same ID cannot also
                # represent an earlier attempt or precede a claimed Skill read.
                require(call_id in remaining and call_id not in seen, "replayed native command")
                remaining.remove(call_id)
                if review is not None:
                    read = set(observed["skills_read"]).union(observed["supplemental_read"])
                    require(set(review.get("skills_used", [])) <= read,
                            "unobserved Reviewer Skill before verified command")
            if claude_file:
                args = item.get("input")
                path = activation_path(binding)
                if not observed["role_verified"]:
                    require(item.get("name") == "Read" and args == {"file_path": str(path)}
                            and not activation_call and isinstance(call_id, str) and call_id and call_id not in seen
                            and read_file(path) == activation.encode("utf-8"),
                            "expected the bound Claude activation read first")
                    activation_call = call_id
                    seen.add(call_id)
                    continue
                require(not (isinstance(args, dict) and args.get("file_path") == str(path)),
                        "replayed role activation")
            if file_activation and not observed["role_verified"]:
                args = codex_shell_arguments(item)
                require(args and not activation_call and call_id and call_id not in seen
                        and _cat_path(args.get("cmd")) == str(activation_path(binding))
                        and args["cmd"].startswith("cat -- ")
                        and _codex_read_options(args, binding),
                        "expected the bound Codex activation read first")
                activation_call = item["call_id"]
                seen.add(activation_call)
                continue
            require(observed["role_verified"], "tool before role activation")
            if host == "codex":
                args = codex_shell_arguments(item) or {}
                path, first, limit = _shell_read(args.get("cmd"))
            else:
                path, first, limit = _claude_read(item.get("name"), item.get("input"))
            if consulting:
                require(path and call_id and call_id not in seen, "consultation accepts only scoped reads")
                if host == "codex":
                    require(_codex_read_options(args, binding),
                            "unexpected consultation launch options or workspace")
                if len(observed["skills_read"]) == len(paths):
                    target = _consultation_input(profile, binding["workspace"], path)
                    if target:
                        seen.add(call_id)
                        input_reads[call_id] = (target, first, limit)
                        continue
                    require(path in paths or session_roles.supplemental_material(profile, path),
                            "read outside consultation scope")
            if len(observed["skills_read"]) < len(paths):
                require(path in paths, "expected distinct native Skill read")
                if host == "codex":
                    require(_codex_read_options(args, binding), "unexpected Skill read options or workspace")
                material = (*paths[path], None)
            else:
                if (not isinstance(path, str) or not path.endswith("/SKILL.md")
                        or path in paths):
                    continue
                material = session_roles.supplemental_material(profile, path)
                if not material or material[0] in profile["skills"]:
                    continue
            require(isinstance(call_id, str) and call_id and call_id not in seen, "expected distinct native Skill read")
            seen.add(call_id)
            pending[call_id] = (*material, first, limit, item["type"])
        elif success and kind == "output":
            call_id = item.get("call_id" if host == "codex" else "tool_use_id")
            if activation_call:
                require(call_id == activation_call and _read_succeeded(host, item, activation),
                        "Claude activation read failed" if claude_file else "Codex activation read failed")
                observed["role_verified"] = True
                activation_call = None
                continue
            if call_id in input_reads:
                target, first, limit = input_reads.pop(call_id)
                body = read_file(target)
                require(body, "missing consultation input")
                lines = body.decode().replace("\r\n", "\n").splitlines(keepends=True)
                part = lines[first-1:first-1+limit] if limit else lines[first-1:]
                require(part and _read_succeeded(host, item, "".join(part), first), "invalid consultation read")
                audited.add(target.relative_to(binding["workspace"]).as_posix())
                continue
            if call_id in pending:
                skill, expected, source, first, limit, call_type = pending.pop(call_id)
                if host == "codex":
                    require(item["type"] == call_type + "_output", "mismatched Skill result type")
                lines = expected.replace("\r\n", "\n").splitlines(keepends=True)
                part = lines[first-1:first-1+limit] if limit else lines[first-1:]
                status = (_read_status(host, item, "".join(part), first)
                          if first == next_line.get(skill, 1) and part else "invalid")
                if status != "verified":
                    if source is not None:
                        continue
                    # Only an explicit failed read can be retried. Any task tool
                    # before a fresh complete read still fails the gate above.
                    require(status == "failed" and skill not in observed["skills_read"]
                            and not any(other[0] == skill for other in pending.values()),
                            "native Skill read failed")
                    next_line.pop(skill, None)
                    failures = observed.setdefault("skill_read_failures", {})
                    failures[skill] = failures.get(skill, 0) + 1
                    continue
                next_line[skill] = first + len(part)
                if next_line[skill] <= len(lines):
                    continue
                if source is None:
                    if skill not in observed["skills_read"]:
                        observed["skills_read"].append(skill)
                elif skill not in observed["supplemental_sources"]:
                    require(len(observed["supplemental_read"]) < 32, "too many supplemental Skills")
                    observed["supplemental_read"].append(skill)
                    observed["supplemental_sources"][skill] = source
            elif call_id in seen:
                raise TaskGraphError("repeated Skill read result")
            elif call_id:
                # An orphan result cannot be paired with a later Skill call.
                seen.add(call_id)
    if success:
        require(not remaining, "missing native command in the current activation")
        if consulting:
            require(audited and not input_reads, "missing consultation evidence")
            observed["consultation_reads"] = sorted(audited)
        observed.update(dict.fromkeys(missing))
        require(observed["role_verified"], "missing current role activation")
        require(set(observed.get("skill_read_failures", ())) <= set(observed["skills_read"]),
                "native Skill read failed, restart the file with a fresh call")
        require(not any(entry[2] is None for entry in pending.values())
                and set(observed["skills_read"]) == set(profile["skills"]), "unverified Skill reads")
    return observed


def _last_line(message):
    return message.rstrip().rsplit("\n", 1)[-1].strip() if isinstance(message, str) else ""


def _terminal(terminal, result, marker, profile):
    evidence = None
    # A Reviewer may explain a failure above the terminal line. A success
    # or a confirmed stop still requires its entire exact receipt.
    if result == "FAIL":
        terminal = _last_line(terminal)
    if result == "CONSULTED":
        require(isinstance(terminal, str) and terminal.startswith("CONSULTATION ")
                and terminal.count("\n") == 1, "missing native consultation report")
        first, terminal = terminal.split("\n")
        try:
            evidence = records.decode(first.removeprefix("CONSULTATION "))
        except ValueError as exc:
            raise TaskGraphError("invalid native consultation report") from exc
        require(isinstance(evidence, dict) and set(evidence) == {"facts", "options", "tradeoffs"}
                and all(isinstance(rows, list) and 1 <= len(rows) <= 32
                        and all(isinstance(v, str) and v.strip() and len(v) <= 4096 for v in rows)
                        for rows in evidence.values()), "invalid native consultation report")
    if result == "PASS" and profile.get("audit_surfaces"):
        require(isinstance(terminal, str) and terminal.startswith("SKILL_EVIDENCE ")
                and terminal.count("\n") == 1, "missing Skill audit evidence")
        first, terminal = terminal.split("\n")
        try:
            evidence = records.decode(first.removeprefix("SKILL_EVIDENCE "))
        except ValueError as exc:
            raise TaskGraphError("invalid Skill audit evidence") from exc
        require(isinstance(evidence, dict), "invalid Skill audit evidence")
    require(terminal == result + " " + marker, "missing current terminal result")
    return evidence


def observe(root, pm, binding, result=None, data=None):
    """A fresh child acknowledges the nonce first. No completion by PM assertion."""
    host, _, owner = pm.partition(":")
    marker = binding["marker"]
    agent = binding["agent"]
    profile = binding["profile"]
    if binding["kind"] == "consultant":
        require(profile.get("consultation_inputs") and profile.get("mode") and profile["role"] != "xy-qa"
                and result in (None, "CONSULTED", "STOPPED"), "consultation cannot grant implementation or review")
    else:
        require(result != "CONSULTED" and not profile.get("consultation_inputs"), "unexpected consultation")
    require(profile.get("host", host) == host, "wrong runtime host")
    require(profile.get("mode", "named") in ("named", "injected"), "unknown native mode")
    require(host in ("codex", "claude") and profile["selector"] ==
            (profile["role"] if host == "codex" else "xy-workflow:" + profile["role"]),
            "wrong native role selector")
    if binding.get("reuse"):
        require(binding["kind"] == "writer" and marker not in (_initial(binding), binding["previous_marker"]),
                "only an idle Writer may resume with a fresh marker")
    if host == "codex":
        turns, events, generation = _codex(root, owner, agent, binding["thread"], binding,
                                            stopping=result == "STOPPED")
    else:
        turns, events, generation = _claude(root, owner, agent, binding)
    ready = "READY " + marker
    require(turns and turns[0] == "READY " + _initial(binding) and turns.count(ready) == 1,
            "missing or replayed native readiness acknowledgment")
    if binding.get("reuse"):
        index = turns.index(ready)
        require(index >= 2 and turns[index-1] == "DELIVERED " + binding["previous_marker"]
                and "READY " + binding["previous_marker"] in turns[:index-1],
                "reuse requires the last completed Writer generation")
        turns = turns[index:]
    require(not any(str(t).startswith("READY ") for t in turns[1:]), "superseded native readiness")
    if result is None:
        require(len(turns) == 1, "already used native instance")
        return _runtime(host, binding, events, False) if "mode" in profile else None
    require(len(turns) >= 2, "missing current terminal result")
    evidence = _terminal(turns[-1], result, marker, profile)
    if result in ("DELIVERED", "PASS", "CONSULTED"):
        require(not any(_last_line(t) in ("FAIL " + marker, "STOPPED " + marker) for t in turns[1:-1]),
                "superseded native terminal result")
    if result == "CONSULTED":
        require(not any(str(t).endswith(" " + marker) for t in turns[1:-1]), "duplicate consultation result")
    verified_ids = frozenset()
    if data is not None and result != "CONSULTED":
        from lib.harness.qa.session_delivery import verify_origin
        verified_ids = verify_origin(root, data, events, cwd=binding["workspace"])
    if "mode" in profile and result in ("DELIVERED", "PASS", "CONSULTED"):
        observed = _runtime(host, binding, generation, True, verified_ids=verified_ids,
                            review=evidence if result == "PASS" else None)
        if evidence is not None:
            observed["consultation" if result == "CONSULTED" else "skill_evidence"] = evidence
        commands = profile.get("skill_commands", {})
        if commands:
            # verify_origin above binds each run to this final turn, command and successful result.
            runs = {run["command"] for run in data["runs"]} if data else set()
            for skill, command in commands.items():
                if (skill not in observed["skills_read"] or command not in runs
                        or (_shell_read(command)[0] or "").split("/")[-1] == "SKILL.md"):
                    error = TaskGraphError("missing distinct approved Skill command evidence")
                    error.feedback = observed
                    raise error
                observed["skill_commands_verified"].append(skill)
        return observed
