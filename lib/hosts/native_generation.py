"""两端原生派发、父子归属、代次以及停止事实的验证。"""
import re
import json
import hashlib
import os
from datetime import datetime

from lib.hosts import host_events, pm_inputs
from lib.hosts.dispatch_contract import _collaboration_arguments, codex_reuse_prompt, join_codex_waits, settle_native_events
from lib.hosts.native_processes import process_output_digest, codex_dispatch_aborted
from lib.hosts.native_tools import claude_reports, claude_turn_end, codex_call_result_matches, codex_cancelled_call, skill_read_digest
from lib.runtime.contracts import TaskGraphError, require
from lib.runtime import record_io as records

MAX_EVENTS = 50_000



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


def _check_resume_context(context, binding):
    require(context.get("cwd") == binding["workspace"], "wrong Codex workspace")


def _codex_slug(value: str, *, limit: int = 24) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")
    return slug[:limit].rstrip("_")


def codex_task_name(binding):
    """Public launch commitment; this does not authenticate or decode message text."""
    contract = {"version": "codex-task-v1", "prompt": prompt(_initial(binding), binding["kind"]),
                "workspace": binding["workspace"], "profile": binding["profile"],
                "fork_turns": "none"}
    encoded = json.dumps(contract, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    commitment = hashlib.sha256(encoded).hexdigest()
    # Older reservations predate task_id. Recompute their full commitment
    # from the original binding, never from a caller-supplied agent path.
    if ("task_id" not in binding and binding.get("launch_contract") == "codex-task-v1"
            and binding.get("agent") == "/root/awf_" + commitment):
        return "awf_" + commitment
    digest = commitment[:8]
    profile = binding.get("profile")
    role = profile.get("role") if isinstance(profile, dict) else None
    role_slug = _codex_slug(role.removeprefix("xy-")) if isinstance(role, str) and role else ""
    kind = binding.get("kind", "")
    parts = []
    if role_slug:
        parts.append(role_slug)
    if kind == "consultant":
        parts.append("consult")
    elif kind == "reviewer" and role_slug != "qa":
        parts.append("qa")
    elif not parts:
        parts.append(_codex_slug(kind) or "agent")
    raw_task = binding.get("task_id")
    task_slug = _codex_slug(raw_task) if isinstance(raw_task, str) else ""
    if task_slug and task_slug not in parts:
        parts.append(task_slug)
    parts.append(digest)
    name = "_".join(parts)
    if not name[0].isalpha():
        name = "agent_" + name
    return name


def _opaque_codex_message(value):
    # Recognize only the native stored envelope syntax; never interpret its contents.
    return isinstance(value, str) and bool(re.fullmatch(r"gAAAAA[A-Za-z0-9_-]{94,}={0,2}", value))


def _reuse_events(owner, agent, binding, resume, launch):
    """Project the PM evidence in one snapshot, including the rows used for opaque calls."""
    expected = [codex_reuse_prompt(agent, resume, events) for events in (True, False)]

    def select(number, row):
        result = launch(number, row)
        item = row.get("payload", {})
        kind = item.get("type")
        turn = item.get("turn_id")
        if result:
            if result[0] == "interacted":
                return "activity", (result[1], turn)
            return result
        if row.get("type") == "turn_context":
            return "context", (turn, item.get("root_turn_id"), item.get("cwd"))
        if row.get("type") == "event_msg":
            if kind in ("task_started", "task_complete", "turn_aborted"):
                return kind, (turn, item.get("root_turn_id"))
            event = item.get("item", {})
            if kind == "item_completed" and event.get("type") == "UserMessage":
                valid = item.get("thread_id") == owner and any(
                    event.get("content") == [dict(type="text", text=text, text_elements=[])]
                    for text in expected)
                return "instruction", turn if valid else None
        if row.get("type") == "response_item" and kind in ("function_call", "custom_tool_call"):
            if item.get("namespace") == "collaboration" and item.get("name") == "followup_task":
                args = _collaboration_arguments(item)
                if (set(args) == {"target", "message"} and args["target"] == agent
                        and _opaque_codex_message(args["message"])):
                    return "opaque", item.get("call_id")
            return "other_tool", None

    return select


def _reuse_launches(rows, binding):
    # A stored envelope alone proves nothing. Require a single, completed PM
    # turn with the exact generated instruction and just one matching call.
    parent = None
    launches = []
    for index, (kind, value) in enumerate(rows):
        if kind == "instruction" and value and index >= 2:
            start, context = rows[index-2:index]
            tail = rows[index+1:index+4]
            if len(tail) == 3 and tail[0][0] == "opaque":
                call = tail[0][1]
                require(not parent and call and start == ("task_started", (value, value))
                        and context[0] == "context" and context[1][:2] == (value, value)
                        and tail[1] == ("activity", (call, value))
                        and tail[2] == ("task_complete", (value, value)),
                        "ambiguous Codex reuse turn")
                _check_resume_context(dict(cwd=context[1][2]), binding)
                parent = value
                launches.append(("resume", call))
        if kind == "activity":
            launches.append(("interacted", value[0]))
        elif kind in ("spawn", "opaque_spawn", "started", "unverified_prompt", "resume"):
            launches.append((kind, value))
    return launches, parent


def _codex_child(number, row, *, stopping=False, execution_thread=None):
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
        # Preserve the historical event projection for in-flight receipt digests.
        # Permission fields are evidence only. The host determines their values.
        fields = ("turn_id", "root_turn_id", "cwd", "sandbox_policy", "approval_policy",
                  "permission_profile", "model", "effort")
    elif kind == "event_msg":
        payload = row["payload"]
        if execution_thread and payload.get("type") in {"item_started", "item_completed"}:
            item = payload.get("item")
            if isinstance(item, dict) and item.get("type") in {"CommandExecution", "FileChange"}:
                require(payload.get("thread_id") == execution_thread, "wrong native execution thread")
                # Never copy file bodies, command output or arguments into the plan.
                evidence = {k: item[k] for k in ("id", "type", "status", "exit_code", "process_id") if k in item}
                if payload["type"] == "item_completed" and item["type"] == "CommandExecution" and isinstance(item.get("aggregated_output"), str):
                    evidence["process_output_sha"] = process_output_digest(item["aggregated_output"])
                if payload["type"] == "item_completed" and (read := skill_read_digest(item)):
                    evidence["skill_read"] = read
                return dict(type=kind, payload=dict(type=payload["type"], turn_id=payload.get("turn_id"), item=evidence))
        if row["payload"].get("type") not in {"task_started", "task_complete", "turn_aborted", "user_message"}:
            return None
        fields = ("type", "turn_id", "root_turn_id", "turn_attribution", "reason", "message", "last_agent_message")
    elif stopping and kind == "inter_agent_communication_metadata":
        return row
    elif kind == "response_item":
        item = row["payload"]
        if stopping and item.get("type") == "agent_message":
            return row
        if "call_id" in item or item.get("type", "").endswith(("_call", "_call_output")):
            return row
        return None
    else:
        return None
    payload = row["payload"]
    event = dict(type=kind, payload={k: payload[k] for k in fields if k in payload})
    if stopping and payload.get("type") == "user_message":
        event["timestamp"] = row.get("timestamp")
    return event


def _child_projection(*, stopping, execution_thread):
    """A compacted rollout can restate the active context before continuing."""
    context = None
    compacted = False

    def select(number, row):
        nonlocal context, compacted
        event = _codex_child(number, row, stopping=stopping, execution_thread=execution_thread)
        kind = row.get("type")
        if kind == "turn_context":
            # Compare the entire source context, not just the receipt projection.
            digest = records.json_digest(row["payload"])
            if compacted and context is not None:
                require(digest == context, "Codex turn context changed across compaction")
                event = None
            context = digest
        elif kind == "event_msg" and row["payload"].get("type") in ("task_started", "task_complete", "turn_aborted"):
            context = None
        compacted = kind == "compacted" or (compacted and kind == "world_state")
        return event

    return select


def _receipt(text, marker):
    """Return a complete (signal, marker, report) from a single native response."""
    if not isinstance(text, str):
        return None
    # 正式协议标记须为完整 nonce。短标记仅兼容旧式绑定，不能把
    # 当前普通自然语言的两个单词解释为控制信号。
    pattern = r"xy-[0-9a-f]{32}" if re.fullmatch(r"xy-[0-9a-f]{32}", marker) else r"[A-Za-z0-9_-]+"
    match = re.fullmatch(rf"(READY|STOPPED|DELIVERED|PASS|FAIL|BOUND|CONSULTED|PATCH) ({pattern})", text)
    if match:
        return *match.groups(), None
    match = re.fullmatch(rf"(READY|STOPPED) ({pattern})", text.strip())
    if match:
        return *match.groups(), None
    # FAIL 的独立末行及结构化报告是已有协议；其余解释性文字不产生控制信号。
    lines = text.rstrip().splitlines()
    final = lines[-1].strip() if lines else ""
    match = re.fullmatch(rf"FAIL ({pattern})", final)
    if match:
        # FAIL 允许说明，但同一帧内重复或相互矛盾的完整控制行并非合法说明。
        if any(re.fullmatch(rf"(?:READY|STOPPED|DELIVERED|PASS|FAIL|BOUND|CONSULTED|PATCH) ({pattern})", line.strip())
               for line in lines[:-1]):
            return None
        return "FAIL", match[1], None
    body, separator, final = text.rpartition("\n")
    if not separator:
        return None
    for prefix, result in (("SKILL_EVIDENCE ", "PASS"), ("CONSULTATION ", "CONSULTED")):
        if not body.startswith(prefix):
            continue
        match = re.fullmatch(rf"{result} ({pattern})", final)
        if match:
            try:
                report = records.decode(body.removeprefix(prefix))
            except (ValueError, RecursionError):
                return None
            if isinstance(report, dict):
                return result, match[1], report
    return None


def _control(text, binding):
    receipt = _receipt(text, binding["marker"])
    return receipt[:2] if receipt else None


def _is_control(text, binding, *kinds):
    signal = _control(text, binding)
    return signal is not None and signal[0] in kinds


def _acknowledgment(text, binding, tools):
    signal = _control(text, binding)
    if signal and signal[0] in ("READY", "STOPPED"):
        require(not tools, "tool before native readiness or stop")
        return " ".join(signal)
    return text


def _message_pair(request, meta, event, complete, agent, trigger):
    sent, message, _ = request
    payload = (dict(type="encrypted_content", encrypted_content=message) if _opaque_codex_message(message)
               else dict(type="input_text", text=message))
    label = "NEW_TASK" if trigger else "MESSAGE"
    header = f"Message Type: {label}\nTask name: {agent}\nSender: /root\nPayload:\n"
    item = event["payload"]
    try:
        start, received = map(datetime.fromisoformat, (sent, event["timestamp"]))
        return bool(start.tzinfo and start < received and message
                    and meta["payload"].get("trigger_turn") is trigger
                    and event["type"] == "response_item" and item.get("type") == "agent_message"
                    and item.get("author") == "/root" and item.get("recipient") == agent
                    and item.get("internal_chat_message_metadata_passthrough", {}).get("turn_id") == complete["turn_id"]
                    and item.get("content") == [dict(type="input_text", text=header), payload])
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def _received(request, turn, complete, agent):
    sent, message, parent = request
    opaque = _opaque_codex_message(message)
    for event in turn:
        if event["type"] != "event_msg" or event["payload"].get("type") != "user_message":
            continue
        try:
            start, received = map(datetime.fromisoformat, (sent, event["timestamp"]))
            if start.tzinfo and start < received:
                if opaque:
                    return parent and _attributed(turn, complete, parent)
                if message and message == event["payload"].get("message"):
                    return True
        except (ValueError, TypeError, OverflowError):
            continue
    return False


def _receive_turn(request, outstanding, turn, complete, agent):
    """Only NEW_TASK starts work. Correlate any later MESSAGE in the same turn."""
    if request is None:
        return False, None
    deliveries = [i for i, e in enumerate(turn) if e["type"] == "inter_agent_communication_metadata"]
    bodies = sum(e["payload"].get("type") == "agent_message" for e in turn)
    if not deliveries and not bodies:
        trigger, data = request
        if trigger and _received(data, turn, complete, agent):
            return True, next(outstanding, None)
        return False, request

    parent = request[1][2]
    if (not parent or bodies != len(deliveries) or not _attributed(turn, complete, parent)
            or any(e["payload"].get("type") == "user_message" for e in turn)):
        return False, request
    for pos, i in enumerate(deliveries):
        if not (request and request[0] is (pos == 0) and request[1][2] == parent
                and i + 1 < len(turn)
                and _message_pair(request[1], turn[i], turn[i + 1], complete, agent, request[0])):
            require(pos == 0, "unmatched native message in active turn")
            return False, request
        request = next(outstanding, None)
    return True, request


def _attributed(turn, complete, parent):
    start = turn[0]["payload"]
    active = start["turn_id"]
    origin = start.get("turn_attribution") or {}
    return (start.get("root_turn_id") == complete.get("root_turn_id") == parent
            and origin.get("turn_id") == active
            and origin.get("root_turn_id") == origin.get("parent_turn_id") == parent
            and origin.get("initiating_agent_path") == "/root"
            and [(e["payload"].get("turn_id"), e["payload"].get("root_turn_id"))
                 for e in turn if e["type"] == "turn_context"] == [(active, parent)])


def _codex(root, owner, agent, thread, binding, *, stopping=False, preflight=False, delivering=False):
    settling = stopping or delivering
    profile = binding["profile"]
    startup = prompt(_initial(binding), binding["kind"])
    resume = prompt(binding["marker"], binding["kind"]) if binding.get("reuse") else None
    task_name = codex_task_name(binding) if binding.get("launch_contract") == "codex-task-v1" else None
    followups = {}
    acknowledged = set()
    call_rows = {}
    followup_rows = {}
    interactions = set()
    parent_turn = None
    turn_identity = None

    def launch(number, row):
        nonlocal parent_turn, turn_identity, thread
        if number == 0:
            pm_inputs._pm_metadata(row, owner, root)
        item = row.get("payload", {})
        if settling and row.get("type") == "event_msg":
            if item.get("type") == "task_started":
                parent_turn = item.get("turn_id")
                turn_identity = object() if isinstance(parent_turn, str) and parent_turn else None
            elif item.get("type") in ("task_complete", "turn_aborted"):
                parent_turn = None
                turn_identity = None
            elif item.get("type") in ("item_started", "item_completed"):
                event = item.get("item", {})
                if (event.get("type") == "SubAgentActivity" and event.get("kind") == "interacted"
                        and isinstance(event.get("id"), str)):
                    interactions.add(event.get("id"))
        if settling and row.get("type") == "response_item" and isinstance(item.get("call_id"), str):
            # 仅保留原生身份、顺序、轮次及明确的未派发终态，不缓存工具正文。
            identity = {k: item.get(k) for k in ("type", "call_id")}
            if codex_dispatch_aborted(item):
                identity["output"] = item["output"]
            metadata = item.get("internal_chat_message_metadata_passthrough")
            tagged = ("internal_chat_message_metadata_passthrough" not in item
                      or isinstance(metadata, dict) and metadata.get("turn_id") == parent_turn)
            call_record = (turn_identity if tagged else None, identity)
            call_rows.setdefault(item["call_id"], []).append(call_record)
        if (row.get("type") == "response_item" and item.get("type") == "function_call"
                and item.get("namespace") == "multi_agent_v1"
                and item.get("name") == "spawn_agent"):
            return "legacy_v1", item.get("call_id")
        if (row.get("type") == "response_item" and item.get("type") == "function_call"
                and item.get("namespace") == "collaboration"
                and item.get("name") in ("spawn_agent", "followup_task", "send_message")):
            args = _collaboration_arguments(item)
            if (settling and item["name"] in ("followup_task", "send_message")
                    and args.get("target") in (agent, agent.removeprefix("/root/"), thread)):
                cid = item["call_id"]
                require(isinstance(cid, str) and cid and cid not in followups, "ambiguous native follow-up")
                followups[cid] = (item["name"] == "followup_task",
                                  (row.get("timestamp"), args.get("message"), parent_turn))
                followup_rows[cid] = call_record
            if item["name"] == "send_message":
                return
            if (preflight and item["name"] == "followup_task"
                    and args.get("target") in (agent, agent.removeprefix("/root/"), thread)):
                require(_opaque_codex_message(args.get("message")) or
                        args.get("message") == "Use no tools. Do no work. Reply exactly BOUND " + binding["marker"],
                        "prior Codex dispatch, reconcile before retry")
                return "probe", item["call_id"]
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
                return "opaque_spawn" if contract_launch else "spawn", item["call_id"]
            if item["name"] == "spawn_agent" and agent == "/root/" + str(args.get("task_name")):
                return "unverified_prompt", item["call_id"]
            if resume and args.get("message") == resume:
                require(item["name"] == "followup_task" and args.get("target") == agent,
                        "wrong Codex reuse target")
                return "resume", item["call_id"]
        if row.get("type") == "event_msg" and item.get("type") == "item_completed":
            event = item.get("item", {})
            if (event.get("type") == "SubAgentActivity" and event.get("kind") in ("started", "interacted")
                    and (event.get("agent_path") == agent or thread is not None and event.get("agent_thread_id") == thread)):
                if thread is None and event["kind"] == "started" and event.get("agent_path") == agent:
                    thread = event.get("agent_thread_id")
                require(item.get("thread_id") == owner and event.get("agent_path") == agent
                        and event.get("agent_thread_id") == thread, "wrong native activity target")
                if settling and event["kind"] == "interacted":
                    require(event["id"] in followups and event["id"] not in acknowledged,
                            "unmatched native interaction at stop")
                    acknowledged.add(event["id"])
                return event["kind"], event["id"]

    paths = host_events.stop_rollouts(owner) if stopping else pm_inputs._pm_paths("codex", owner)
    has_parent = bool(paths)
    parent = None
    launches = []
    if not paths:
        # A deleted PM cannot vouch for a new binding. Its private, already
        # bound launch commitment is usable only to retire that exact child.
        require(stopping and not resume and task_name and not binding.get("unbound_stop")
                and binding.get("shared_nonce") and binding.get("shared_workspace")
                and binding["workspace"] == str(root) and agent == "/root/" + task_name,
                "missing original PM launch and no bound Codex commitment")
    elif resume and task_name and binding.get("codex_resume") and binding["kind"] == "writer":
        select = _reuse_events(owner, agent, binding, resume, launch)
        for path in paths:
            calls, matched = _reuse_launches(_rows(path, select), binding)
            launches.extend(calls)
            parent = matched or parent
    else:
        launches = [call for path in paths for call in _rows(path, launch)]
    cancelled = set()
    for cid, call in followup_rows.items():
        related = call_rows[cid]
        require(related[0] is call and len(related) <= 2, "ambiguous native follow-up result")
        if len(related) == 2:
            (call_turn, invocation), (result_turn, result) = related
            require(codex_call_result_matches(invocation, result), "wrong native follow-up result")
            if codex_cancelled_call(invocation, result):
                require(call_turn is not None and call_turn is result_turn and cid not in interactions,
                        "conflicting native follow-up cancellation")
                cancelled.add(cid)
    # 派发前取消只排除这一次未执行的调用，不能代替收到消息或独立的停写回执。
    require(acknowledged | cancelled == followups.keys(), "pending native follow-up at stop")
    launches = [(kind, value) for kind, value in launches if value not in cancelled]
    launches = [("spawn" if k == "opaque_spawn" else k, v) for k, v in launches]
    started = {value for kind, value in launches if kind == "started"}
    if preflight:
        probes = [value for kind, value in launches if kind == "probe"]
        require(len(probes) <= 1 and probes == [value for kind, value in launches if kind == "interacted"],
                "pending or ambiguous Codex follow-up")
        launches = [(kind, value) for kind, value in launches if kind != "probe"]
    legacy_v1 = any(k == "legacy_v1" for k, _ in launches)
    launches = [(k, v) for k, v in launches if k != "legacy_v1"]
    require(not any(kind == "unverified_prompt" and value in started for kind, value in launches),
            "Codex launch prompt unavailable or mismatched; READY alone cannot authorize binding")
    launches = [(kind, value) for kind, value in launches if kind != "unverified_prompt"]
    requests = [val for kind, val in launches if kind == "resume"]
    if resume:
        require(len(requests) == 1, "missing Codex followup")
    launches = [(k, v) for k, v in launches if k != "interacted" or v in requests]
    matched_launch = (
        not paths or [k for k, _ in launches] == ["spawn", "started"] + (["resume", "interacted"] if resume else [])
        and launches[0][1] and launches[0][1] == launches[1][1]
        and (not resume or launches[2][1] == launches[3][1] != launches[0][1])
    )
    if not matched_launch and legacy_v1:
        raise TaskGraphError(
            "missing matching native launch: Codex recorded legacy multi_agent_v1 spawn_agent "
            "without task_name/fork_turns; enable multi_agent_v2 "
            "(e.g. codex --enable multi_agent_v2 or [features] multi_agent_v2 = true in ~/.codex/config.toml)"
        )
    require(matched_launch, "missing matching native launch")

    require(isinstance(thread, str) and thread != owner and host_events.SESSION_UUID.fullmatch(thread),
            "Codex child thread UUID required")
    paths = host_events.stop_rollouts(thread) if stopping else host_events._child_rollouts(thread)
    require(len(paths) == 1, "missing or ambiguous Codex child")
    # Delivery acknowledgements do not retire a request. Match each to a
    # subsequent child input inside a verified turn. Keep receipt digests intact.
    outstanding = (entry for cid, entry in followups.items() if cid not in cancelled and cid not in requests)
    request = next(outstanding, None)

    execution_thread = thread if binding.get("host_permissions") and (
        binding.get("shared_workspace") or binding.get("native_settlement") or binding.get("native_tool_evidence")) else None
    events = _rows(next(iter(paths)), _child_projection(
        stopping=settling, execution_thread=execution_thread), child=True)
    require(events, "missing child metadata")
    # Desktop may prepend a synthetic context and inherited, call-less app replies.
    # Only strip the preamble before the first real turn. Never skip a child call.
    if len(events) > 1 and events[1]["type"] == "turn_context" and events[1]["payload"].get("turn_id") == "auto-compact-0":
        _check_resume_context(events[1]["payload"], binding)
        first = 2
        for row in events[first:]:
            item = row["payload"]
            if not (row["type"] == "response_item" and item.get("type") == "function_call_output"
                    and "call_id" not in item and item.get("namespace") == "codex_app"
                    and item.get("name") in {"create_thread", "send_message_to_thread"}):
                break
            first += 1
        events = events[:1] + events[first:]
    events = join_codex_waits(events)
    meta = events[0]["payload"]
    spawn = meta["source"]["subagent"]["thread_spawn"]
    require(meta["id"] == thread and meta["cwd"] == binding["workspace"] and spawn["parent_thread_id"] == owner
            and type(spawn["depth"]) is int and spawn["depth"] == 1 and spawn.get("agent_path", thread) == agent,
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
    pending_work_receipt = False
    shared = binding.get("shared_workspace")
    unbound_stop = shared and stopping and binding.get("unbound_stop")
    cancelled_before_context = set()
    read_only_role = binding.get("native_tool_evidence") and binding["kind"] in {"reviewer", "consultant"}
    for position, row in enumerate(events[1:], 1):
        if row["type"] == "inter_agent_communication_metadata" or row["payload"].get("type") == "agent_message":
            require(active, "pending native input at stop")
        if row.get("type") == "turn_context":
            if shared and not unbound_stop:
                require(active and row["payload"].get("turn_id") == active and active not in contexts and not tools,
                        "missing, late or duplicate shared turn context")
                _check_resume_context(row["payload"], binding)
                if not stopping:
                    for key in ("model", "effort"):
                        require(profile[key] is None or row["payload"].get(key) == profile[key],
                                "missing or mismatched shared native " + key + " preference")
                contexts.add(active)
            elif binding.get("codex_resume"):
                _check_resume_context(row["payload"], binding)
                contexts.add(row["payload"].get("turn_id"))
            elif read_only_role and not stopping:
                require(active and row["payload"].get("turn_id") == active and active not in contexts and not tools,
                        "missing, late or duplicate independent role context")
                _check_resume_context(row["payload"], binding)
                contexts.add(active)
            else:
                require(row["payload"].get("cwd", binding["workspace"]) == binding["workspace"],
                        "Codex child workspace changed")
            if not stopping and "mode" not in profile and not shared:
                for key in ("model", "effort"):
                    if profile[key] is not None:
                        require(row["payload"].get(key) == profile[key], "child preferences changed")
        if (row.get("type") == "response_item"
                and row["payload"].get("type", "").endswith("_call")):
            require(active, "tool outside native turn")
            if read_only_role and not stopping:
                require(active in contexts, "independent role tool without native turn context")
            tools = True
        if row.get("type") != "event_msg":
            continue
        item = row["payload"]
        if item.get("type") in {"item_started", "item_completed"}:
            require(active and item.get("turn_id") == active, "wrong native execution turn")
            if read_only_role and not stopping:
                require(active in contexts, "independent role execution without native turn context")
            tools = True
        if settling and item.get("type") == "user_message":
            require(active, "pending native input at stop")
        if item.get("type") == "task_started":
            require(not active and item.get("turn_id") and item["turn_id"] not in seen, "ambiguous child turn")
            active = item["turn_id"]
            seen.add(active)
            begin = position
        if item.get("type") == "turn_aborted":
            if shared and stopping:
                # An interrupted turn is never a receipt. It may precede a
                # separately completed stop by the same physical instance.
                require(active and active == item.get("turn_id") and item.get("reason") == "interrupted",
                        "ambiguous interrupted shared turn")
                if active not in contexts:
                    require(not tools or unbound_stop, "unverified tool before a shared interruption")
                    cancelled_before_context.add(active)
                active = None
                interrupted = True
                tools = False
                continue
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
            raw = item.get("last_agent_message")
            # The Writer may report STOPPED at the end of a tool-using work
            # turn. That is not a stop receipt. Retain it as a prior report
            # so the original parent's later, genuinely tool-free stop
            # response can settle that same generation.
            signal = _control(raw, binding)
            work_receipt = (stopping and shared and not unbound_stop and tools
                            and turns and turns[0] == "READY " + _initial(binding)
                            and signal is not None and (signal[0] == "READY"
                            or signal == ("STOPPED", binding["marker"])))
            if work_receipt:
                text = raw
            else:
                text = _acknowledgment(raw, binding, tools)
            if unbound_stop and binding.get("reuse") and text == "DELIVERED " + binding["previous_marker"]:
                activated = position + 1
            if not work_receipt and text == "READY " + binding["marker"]:
                if parent:
                    require(_attributed(events[begin:position], item, parent), "wrong Codex reuse turn attribution")
                if not unbound_stop:
                    activated = position + 1
            turn = events[begin:position]
            received, request = _receive_turn(request, outstanding, turn, item, agent)
            if settling and any(e["type"] == "inter_agent_communication_metadata"
                                or e["payload"].get("type") == "agent_message" for e in turn):
                if has_parent and (turns or text == "STOPPED " + binding["marker"]):
                    require(received or (resume and text == "READY " + binding["marker"] and parent),
                            "unmatched native follow-up at stop")
                require(all(e["payload"].get("author") == "/root" and e["payload"].get("recipient") == agent
                            for e in turn if e["payload"].get("type") == "agent_message"),
                        "wrong native message target")
            if received:
                # 已核实的新派发使先前停写终态失效。只有新回合再次无工具
                # 明确停写才可替换相邻旧回执；无对应新输入的重复回执仍拒绝。
                stop = "STOPPED " + binding["marker"]
                if (stopping and not pending_work_receipt and not tools and text == stop
                        and turns and turns[-1] == stop):
                    turns.pop()
                if pending_work_receipt:
                    require(not tools and text == "STOPPED " + binding["marker"],
                            "invalid prior work receipt needs a separate native stop")
                    turns.pop()
                    pending_work_receipt = False
            require(not pending_work_receipt, "missing separate native stop after invalid work receipt")
            pending_work_receipt = bool(work_receipt)
            turns.append(text)
            interrupted = False
            tools = False
            active = None
    require(request is None, "pending native follow-up at stop")
    require(not pending_work_receipt, "missing separate native stop after invalid work receipt")
    require(not active and not interrupted, "child is still running")
    require(turns, "missing terminal result")
    if preflight:
        require(bool(probes) == ("BOUND " + binding["marker"] in turns), "unverified or pending probe")
    if binding.get("codex_resume") or shared and not unbound_stop:
        require(contexts == seen - cancelled_before_context,
                "missing shared native turn context" if shared else "missing Codex CLI turn context")
    if task_name and not unbound_stop and (resume or not stopping):
        initial_ready = "READY " + _initial(binding)
        require(turns[0] == initial_ready and turns.count(initial_ready) == 1,
                "missing or ambiguous initial contract readiness")
    if stopping:
        settle_native_events("codex", events)
    if binding.get("thread") is None:
        binding["thread"] = thread
    return turns, events[begin:], events[activated:]


def claude_tool_id(value):
    # Claude assigns an opaque call ID. Its identity comes from the native
    # parent, matching tool result and preflight receipt, never the prefix.
    return isinstance(value, str) and bool(re.fullmatch(r"(?:call|toolu)_[A-Za-z0-9_-]{1,200}|[A-Za-z0-9]{32}", value))


def _claude_launch(root, owner, parent, agent, binding, validate_launch):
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
        main = pm_inputs._claude_main(row, owner, root)
        matched = None
        for block in blocks:
            if not isinstance(block, dict):
                continue
            if row.get("type") == "assistant" and block.get("type") == "tool_use":
                args = block.get("input", {})
                cid = block.get("id")
                if main and (call and cid == call or follow and cid == follow[0]):
                    raise TaskGraphError("ambiguous Claude reuse or launch ID")
                if block.get("name") == "Agent" and (args.get("prompt") == startup
                                                     or args.get("description") == marker):
                    require(main and call is None and claude_tool_id(cid)
                            and cid not in prior_ids, "missing or ambiguous Claude Agent launch")
                    require(args.get("prompt") == startup, "Claude startup prompt differs from the prepared invocation")
                    options = {k: args[k] for k in ("model", "effort") if args.get(k) is not None}
                    require(args.get("subagent_type") == selector and options == _options(profile, "claude"),
                            "native Claude role or preferences changed")
                    if binding.get("shared_workspace"):
                        require(validate_launch is not None, "missing shared Claude launch guard")
                        validate_launch(root, "claude:" + owner, binding, cid, args)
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


def _claude(root, owner, agent, binding, *, stopping=False, validate_launch=None):
    require(re.fullmatch(r"[A-Za-z0-9_-]{1,128}", agent), "invalid Claude child")
    parent = host_events._prepared_parent("claude", owner)
    resolved = _claude_launch(root, owner, parent, agent, binding, validate_launch)
    path = parent.parent / owner / "subagents" / f"agent-{agent}.jsonl"
    raw = _rows(path, _claude_child, child=True)
    require(all(row.get("agentId") == agent and row.get("sessionId") == owner
                and row.get("cwd") == binding["workspace"] and row.get("isSidechain") is True for row in raw),
            "wrong Claude child session or workspace")
    events = list(claude_reports(raw))
    activated = 0
    turns = []
    start = 0
    tools = False
    for position, row in enumerate(events):
        if row["type"] == "assistant":
            actual = row["message"].get("model")
            require(stopping or resolved is None or actual is None or resolved == actual,
                    "Claude parent and child model evidence disagree")
            tools |= any(b.get("type", "").endswith("tool_use") for b in row["message"]["content"])
        following = events[position + 1] if position + 1 < len(events) else {}
        if claude_turn_end(row, following):
            begin, start = start, position + 1
            text = "".join(block["text"] for block in row["message"]["content"] if block.get("type") == "text")
            turns.append(_acknowledgment(text, binding, tools))
            if binding.get("unbound_stop") and binding.get("reuse") and turns[-1] == "DELIVERED " + binding["previous_marker"]:
                activated = position + 1
            if not binding.get("unbound_stop") and turns[-1] == "READY " + binding["marker"]:
                activated = position + 1
            tools = False
    require(events and events[-1]["type"] == "assistant"
            and events[-1]["message"].get("stop_reason") == "end_turn", "Claude child still active")
    if stopping:
        settle_native_events("claude", events)
    return turns, events[begin:], events[activated:]


def stop_stamp(pm, binding):
    """A short-lived fingerprint for the gap between observation and guard release."""
    host, _, owner = pm.partition(":")
    if host == "codex":
        paths = host_events.stop_rollouts(owner)
        if binding.get("thread"):
            paths.extend(host_events.stop_rollouts(binding["thread"]))
    else:
        parent = host_events._prepared_parent(host, owner)
        agent = binding["agent"]
        require(re.fullmatch(r"[A-Za-z0-9_-]{1,128}", agent), "invalid Claude child")
        paths = [parent, parent.parent / owner / "subagents" / f"agent-{agent}.jsonl"]
    return records.json_digest({str(path): pm_inputs._stamp(path.lstat()) for path in paths})


def assert_no_launch(root, pm, binding):
    owner = pm.partition(":")[2]
    name = codex_task_name(binding) if binding.get("launch_contract") else None

    def select(number, row):
        if pm.startswith("claude:"):
            blocks = row.get("message", {}).get("content")
            if isinstance(blocks, list):
                for block in blocks:
                    if (block.get("type") == "tool_use" and block.get("name") in {"Agent", "SendMessage"}
                            and binding["marker"] in json.dumps(block["input"])):
                        return True
            return
        if number == 0:
            pm_inputs._pm_metadata(row, owner, root)
        call = row.get("payload", {})
        if (row["type"] == "response_item" and call.get("type") == "function_call"
                and call.get("namespace") == "collaboration" and call.get("name") in {"spawn_agent", "followup_task"}):
            args = _collaboration_arguments(call)
            message = args.get("message")
            if (not isinstance(message, str) or binding["marker"] in message
                    or (name and not binding["reuse"] and args.get("task_name") == name)
                    or (_opaque_codex_message(message) and (not name or args.get("target") == binding.get("agent")))):
                return True

    for path in pm_inputs._pm_paths(pm.partition(":")[0], owner):
        info = path.stat()
        with path.open("rb") as stream:
            require(info.st_size and os.pread(stream.fileno(), 1, info.st_size-1) == b"\n",
                    "incomplete launch history; retain the shared guard")
        require(not _rows(path, select) and path.stat().st_ctime_ns == info.st_ctime_ns,
                "possible shared launch; require native STOPPED with agent and thread before abandon")
