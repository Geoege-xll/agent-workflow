"""Read only the current session's native child transcript. No pool or retained credentials."""
import re
import hashlib
import json
import os
import shlex
from datetime import datetime
from pathlib import Path

from lib.runtime.safe_text import read_file

from lib.harness.task_graph import records
from lib.harness.dispatch import host_events, native_evidence
from lib.harness.task_graph.model import TaskGraphError, require
from lib.harness.dispatch.native_tools import (
    _cat_path, _claude_events, _claude_read, _codex_events, _codex_read_options,
    _full_text, _projected_skill_path, _read_status, _read_succeeded, _settled,
    _shell_read, claude_reports, codex_shell_arguments, codex_shell_output, codex_success_text,
    skill_read_digest,
)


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


def activation_path(binding):
    marker = binding["marker"]
    require(re.fullmatch(r"xy-[0-9a-f]{32}", marker), "invalid activation marker")
    return Path(binding["workspace"]).parent / (marker + ".activation.txt")


def _shared_file_paths(root, pm, binding, *, success=False):
    """Only the current managed PM directory can supply shared file authority."""
    from lib.harness.dispatch import private_storage, session_flow, session_roles
    shared = None
    for field, suffix in (("claude_shared_activation", ".activation.txt"),
                          ("shared_activation_file", ".activation.txt")):
        if field not in binding:
            continue
        claude = field == "claude_shared_activation"
        require(binding.get("shared_workspace") and
                (pm.startswith("claude:") and binding.get("claude_start") if claude else
                 pm.startswith("codex:") and binding.get("launch_contract") == "codex-task-v1")
                and re.fullmatch(r"xy-[0-9a-f]{32}", binding["marker"]),
                "shared file authority requires a current managed Codex binding")
        directory = session_flow.location(root, pm)
        expected = directory / (binding["marker"] + suffix)
        require(binding[field] == str(expected) and directory.resolve(strict=True) == directory
                and not expected.is_symlink(), "wrong shared authority file location")
        if success:
            saved = private_storage.read_private_bytes(expected)
            if claude:
                shared = session_roles.shared_claude_bundle(binding, saved)
                continue
            bundle = session_roles.bound_activation_bundle(binding)
            package = session_roles.PACKAGE
            text = bundle[0]
            if saved != text.encode() and binding.get("host_permissions"):
                package = session_roles._retained_activation(binding["profile"], saved)
                bundle = session_roles.bound_activation_bundle(binding, package=package)
                text = bundle[0]
            require(saved == text.encode("utf-8"), "changed or missing shared authority file")
            # Attest the very bytes we just verified. Never re-render in the same observation.
            shared = package, bundle
    return shared


def _check_resume_context(context, binding):
    require(context.get("cwd") == binding["workspace"], "wrong Codex workspace")


def stopped_reservation(root, pm, binding):
    """Recover a verifiable child identity without changing the reservation."""
    require(pm.startswith("codex:") and binding.get("launch_contract") == "codex-task-v1"
            and binding.get("shared_workspace") and not binding.get("reuse"),
            "review reservation pending; use the original native identity to bind or abandon")
    probe = dict(binding, agent="/root/" + codex_task_name(binding), thread=None, unbound_stop=True)
    observe(root, pm, probe, "STOPPED")
    return {key: probe[key] for key in ("agent", "thread", "marker")}


def unbound_stop(root, pm, binding, data):
    """Only no spawn or a verified idle, stopped instance permits abandonment."""
    owner = pm.partition(":")[2]
    if "agent" in data or "thread" in data:
        require(data.get("agent") and (data.get("thread") if pm.startswith("codex:") else data.get("thread") is None)
                and (not binding["reuse"] or (binding["agent"], binding["thread"]) == (data["agent"], data.get("thread"))),
                "provide the original child agent and thread to verify STOPPED")
        probe = dict(binding, agent=data["agent"], thread=data.get("thread"), unbound_stop=True)
        observe(root, pm, probe, "STOPPED")
        return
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
            native_evidence._pm_metadata(row, owner, root)
        call = row.get("payload", {})
        if (row["type"] == "response_item" and call.get("type") == "function_call"
                and call.get("namespace") == "collaboration" and call.get("name") in {"spawn_agent", "followup_task"}):
            args = host_events._collaboration_arguments(call)
            message = args.get("message")
            if (not isinstance(message, str) or binding["marker"] in message
                    or (name and not binding["reuse"] and args.get("task_name") == name)
                    or (_opaque_codex_message(message) and (not name or args.get("target") == binding.get("agent")))):
                return True

    for path in native_evidence._pm_paths(pm.partition(":")[0], owner):
        info = path.stat()
        with path.open("rb") as stream:
            require(info.st_size and os.pread(stream.fileno(), 1, info.st_size-1) == b"\n",
                    "incomplete launch history; retain the shared guard")
        require(not _rows(path, select) and path.stat().st_ctime_ns == info.st_ctime_ns,
                "possible shared launch; require native STOPPED with agent and thread before abandon")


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


def design_resource_env(host):
    """Only the verified physical root for read-only Skill commands, never a PM locator."""
    from plugins.runtime_store import plugin_data_root
    key = "PLUGIN_DATA" if host == "codex" else "CLAUDE_PLUGIN_DATA"
    if os.environ.get(key):
        return {key: str(plugin_data_root(host))}
    return {}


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
    turns, events, _ = _codex(root, pm.partition(":")[2], agent, thread, binding, preflight=True)
    receipt = "BOUND " + marker
    ready = ["READY " + marker]
    require((turns == ready or phase == "dispatch" and turns == [*ready, receipt])
            and not any(kind == "call" for kind, _ in _codex_events(events)),
            "expected an idle Writer with matching no-tool acknowledgments")
    _runtime("codex", binding, events, False)
    if phase == "probe":
        return dict(target=agent, message="Use no tools. Do no work. Reply exactly " + receipt)
    path = activation_path(binding)
    activation, (_, skills) = session_roles.bound_activation_bundle(binding)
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
        "Use apply_patch or a direct command for edits. No shell heredocs: temporary directories are excluded. "
        'For each literal approved verification command use its own functions.exec: '
        'text(await tools.exec_command({cmd:"COMMAND"})); Never combine verification calls. '
        f"On success reply exactly DELIVERED {marker}. Approved task data: {scope}")
    if task.get("prototype_templates"):
        from lib.harness.qa.session_delivery import bound_templates
        message += " Verified read-only prototype_templates: " + json.dumps(bound_templates(task["prototype_templates"]))
    if task.get("ui") in ("prototype_first", "prototype_only"):
        message += " Only for selected-skills read if absent, stop on conflict: " + json.dumps(design_resource_env("codex"))
    if task.get("rectifications"):
        message += " Non-executable comments within approved scope only: " + json.dumps(task["rectifications"], ensure_ascii=False)
    return dict(target=agent, message=message)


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


# The adapter still waits for each child event and the normal Harness receipt.
# Only the redundant model-side wait is omitted on explicitly capable connections.
EVENT_RETURN = ("Do not wait or poll. The client tracks completions and verifies receipts. "
                 "After all sends reply SENT only. Report any send error instead. ")


def codex_reuse_prompt(agent, ready, events):
    return ("Use collaboration.followup_task once with exactly these fields. No other actions. "
            + (EVENT_RETURN if events else "Wait for READY only if the matching completion is missing. ")
            + json.dumps(dict(target=agent, message=ready),
                         ensure_ascii=False, separators=(",", ":")))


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
                args = host_events._collaboration_arguments(item)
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


def _acknowledgment(text, binding, tools):
    """Use the host's completed no-tool boundary and one unambiguous generation receipt."""
    if not isinstance(text, str):
        return text
    parts = text.split()
    if len(parts) == 2 and parts[0] in ("READY", "STOPPED"):
        require(not tools, "tool before native readiness or stop")
        return " ".join(parts)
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
    parent_turn = None

    def launch(number, row):
        nonlocal parent_turn, thread
        if number == 0:
            native_evidence._pm_metadata(row, owner, root)
        item = row.get("payload", {})
        if settling and row.get("type") == "event_msg":
            if item.get("type") == "task_started":
                parent_turn = item.get("turn_id")
            elif item.get("type") in ("task_complete", "turn_aborted"):
                parent_turn = None
        if (row.get("type") == "response_item" and item.get("type") == "function_call"
                and item.get("namespace") == "multi_agent_v1"
                and item.get("name") == "spawn_agent"):
            return "legacy_v1", item.get("call_id")
        if (row.get("type") == "response_item" and item.get("type") == "function_call"
                and item.get("namespace") == "collaboration"
                and item.get("name") in ("spawn_agent", "followup_task", "send_message")):
            args = host_events._collaboration_arguments(item)
            if (settling and item["name"] in ("followup_task", "send_message")
                    and args.get("target") in (agent, agent.removeprefix("/root/"), thread)):
                cid = item["call_id"]
                require(cid and cid not in followups, "ambiguous native follow-up")
                followups[cid] = (item["name"] == "followup_task",
                                  (row.get("timestamp"), args.get("message"), parent_turn))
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

    paths = host_events.stop_rollouts(owner) if stopping else native_evidence._pm_paths("codex", owner)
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
    require(acknowledged == followups.keys(), "pending native follow-up at stop")
    literal_launch = all(k != "opaque_spawn" for k, _ in launches)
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
    outstanding = (entry for cid, entry in followups.items() if cid not in requests)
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
    events = host_events.join_codex_waits(events)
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
            parts = raw.split() if isinstance(raw, str) else []
            work_receipt = (stopping and shared and not unbound_stop and tools
                            and turns and turns[0] == "READY " + _initial(binding)
                            and len(parts) == 2 and (parts[0] == "READY"
                            or raw == "STOPPED " + binding["marker"]))
            if work_receipt:
                text = raw
            else:
                text = _acknowledgment(raw, binding, tools)
            # A fresh native task name commits to the nonce and literal launch.
            # Encrypted prompts and reused generations still need the nonce echoed.
            if task_name and literal_launch and not turns and not tools and text == "READY":
                text = "READY " + _initial(binding)
            if unbound_stop and binding.get("reuse") and text == "DELIVERED " + binding["previous_marker"]:
                activated = position + 1
            require(work_receipt or not tools or not str(text).startswith("READY "), "tool before native readiness")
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
            if stopping and received and any(e["type"] == "inter_agent_communication_metadata" for e in turn):
                # This flag exists only in the temporary stop projection.
                # Deleted PMs and unmatched envelopes cannot attest a refusal.
                row["matched_parent_request"] = True
            if received:
                if pending_work_receipt:
                    require(not tools and text == "STOPPED " + binding["marker"],
                            "invalid prior work receipt needs a separate native stop")
                    turns.pop()
                    pending_work_receipt = False
                elif stopping and turns and turns[-1] == "STOPPED " + binding["marker"]:
                    turns.pop()  # A later completed request supersedes only that stop.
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
        _settled("codex", events)
    if binding.get("thread") is None:
        binding["thread"] = thread
    return turns, events[begin:], events[activated:]


def claude_tool_id(value):
    # Claude assigns an opaque call ID. Its identity comes from the native
    # parent, matching tool result and preflight receipt, never the prefix.
    return isinstance(value, str) and bool(re.fullmatch(r"(?:call|toolu)_[A-Za-z0-9_-]{1,200}|[A-Za-z0-9]{32}", value))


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
                if block.get("name") == "Agent" and (args.get("prompt") == startup
                                                     or args.get("description") == marker):
                    require(main and call is None and claude_tool_id(cid)
                            and cid not in prior_ids, "missing or ambiguous Claude Agent launch")
                    require(args.get("prompt") == startup, "Claude startup prompt differs from the prepared invocation")
                    options = {k: args[k] for k in ("model", "effort") if args.get(k) is not None}
                    require(args.get("subagent_type") == selector and options == _options(profile, "claude"),
                            "native Claude role or preferences changed")
                    if binding.get("shared_workspace"):
                        from lib.harness.dispatch import session_claude_guard
                        session_claude_guard.launch(root, "claude:" + owner, binding, cid, args)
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


def _claude(root, owner, agent, binding, *, stopping=False, failing=False):
    require(re.fullmatch(r"[A-Za-z0-9_-]{1,128}", agent), "invalid Claude child")
    parent = host_events._prepared_parent("claude", owner)
    resolved = _claude_launch(root, owner, parent, agent, binding)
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
                    and next_message["content"]
                    and (any(b.get("type") == "text" for b in next_message["content"])
                         or all(b.get("type") in {"thinking", "redacted_thinking"}
                                for b in next_message["content"]))):
                continue
            begin, start = start, position + 1
            text = "".join(block["text"] for block in row["message"]["content"] if block.get("type") == "text")
            turns.append(_acknowledgment(text, binding, tools))
            if binding.get("unbound_stop") and binding.get("reuse") and turns[-1] == "DELIVERED " + binding["previous_marker"]:
                activated = position + 1
            if not binding.get("unbound_stop") and turns[-1] == "READY " + binding["marker"]:
                activated = position + 1
            require(not tools or not turns[-1].startswith("READY "), "tool before native readiness")
            tools = False
    require(events and events[-1]["type"] == "assistant"
            and events[-1]["message"].get("stop_reason") == "end_turn", "Claude child still active")
    if stopping:
        _settled("claude", events)
    return turns, events[begin:], events[activated:]


def _shared_read(binding, path, selected, *, package=None):
    from lib.harness.dispatch import session_roles
    if not path:
        return False
    package = package or session_roles.PACKAGE
    if path in selected or session_roles.supplemental_material(binding["profile"], path, package=package):
        return True
    if binding["profile"].get("consultation_inputs"):
        return bool(_consultation_input(binding["profile"], binding["workspace"], path, package=package))
    if path in binding.get("bound_template_digests", {}):
        asset = Path(path)
        return (asset.resolve() == asset and asset.stat().st_nlink == 1
                and records.digest(read_file(asset)) == binding["bound_template_digests"][path])
    root = Path(binding["workspace"])
    target = root / path
    if not target.is_file() or target.resolve() != target or target.stat().st_nlink != 1:
        return False
    if target.is_relative_to(package):
        relative = target.relative_to(package)
        if relative.as_posix() == "plugins/plugin-context.md":
            return records.digest(read_file(target)) == binding["profile"]["resources"].get("plugins/plugin-context.md")
        if "references" in relative.parts and target.suffix == ".md":
            if package != session_roles.PACKAGE:
                session_roles.packaged_host(session_roles.PACKAGE, expected="claude", resources=(relative.as_posix(),))
                return read_file(target) == read_file(session_roles.PACKAGE / relative)
            return True
    return (target.is_relative_to(root) and ".git" not in (p.casefold() for p in target.parts)
            and any(target.is_relative_to(root / name) for name in binding["shared_inputs"]))


def _consultation_input(profile, workspace, path, *, package=None):
    """Allow scoped project facts and same-package guidance for selected built-ins."""
    from lib.harness.dispatch import session_roles, session_skills
    if not isinstance(path, str) or not path or path.startswith("-") or not path.isprintable():
        return None
    base = Path(workspace)
    package = package or session_roles.PACKAGE
    target = base / path
    project_input = target.is_relative_to(base) and any(
        target.is_relative_to(base / item) for item in profile["consultation_inputs"])
    if not (target.is_relative_to(package) or project_input):
        return None
    if any(part.casefold() in {".git", ".."} for part in target.parts):
        return None
    if not target.is_file() or target.resolve() != target or target.stat().st_nlink != 1:
        return None
    if target.is_relative_to(package):
        relative = target.relative_to(package)
        if relative.is_relative_to("third_party/selected-skills"):
            # Only a locked original or its pinned Markdown references.
            from lib.skills.selected_skills import skill_path, read_selected_chunk
            original = Path(skill_path("xy-impeccable"))
            if "xy-impeccable" not in profile["skills"] or not relative.is_relative_to(original.parent):
                return None
            ref = None if relative == original else relative.relative_to(original.parent).as_posix()
            if ref and not re.fullmatch(r"reference/[\w-]+\.md", ref):
                return None
            page = read_selected_chunk(package, "xy-impeccable", 0, 4, reference=ref,
                                       verify_source=_design_verifier(package))
            require(records.digest(read_file(target)) == page["sha256"], "design source changed")
            return target, False
        packaged = session_roles.packaged_host(session_roles.PACKAGE)
        if str(relative) in ("plugins/plugin-context.md", session_skills.policy(packaged)):
            if records.digest(read_file(target)) != profile["resources"].get(str(relative)):
                return None
            return target, False
        if not packaged and project_input and not any(relative.is_relative_to(folder) for folder in (
                "platforms/shared/skills", "plugins/selected-skills")):
            return target, True
        if target.suffix != ".md" or target.parent.name != "references":
            return None
        if not any(relative.parent == Path(session_skills.builtin_path(name, packaged)).parent / "references"
                   for name in profile["skills"] if name in session_skills.BUILTINS):
            return None
        if packaged:
            session_roles.packaged_host(session_roles.PACKAGE, expected=profile["host"], resources=(str(relative),))
        if package != session_roles.PACKAGE and read_file(target) != read_file(session_roles.PACKAGE / relative):
            return None
        return target, False
    return target, True


def review_tool(tool, args, commands):
    """The host still applies its own permissions to each approved verification."""
    return isinstance(args, dict) and (tool in {"Read", "Glob", "Grep"} or (
        tool == "Bash" and args.get("command") in commands
        and not args.keys() - {"command", "description", "timeout", "run_in_background", "dangerouslyDisableSandbox"}
        and args.get("dangerouslyDisableSandbox", False) is False
        and args.get("run_in_background", False) is False))


def _design_verifier(package):
    if (package / "sources.json").exists():
        from plugins import source_pack
        require(package == source_pack.ROOT, "changed design reader source")
        return source_pack._selected_read_verifier()


def _design_page(profile, package, command):
    """Reconstruct the trusted reader's page without evaluating transcript shell text."""
    if "xy-impeccable" not in profile["skills"] or not isinstance(command, str):
        return None
    from lib.skills.selected_skills import read_selected_chunk
    runtime, entry = str(package / "lib/python_runtime.sh"), str(package / "plugins/source_pack.py")
    prefixes = [f"bash {shlex.quote(runtime)} -B -X utf8 {shlex.quote(entry)} "]
    if not any(c in str(package) for c in '"$\x60\\!'):
        prefixes.append(f'bash "{runtime}" -B -X utf8 "{entry}" ')
    for prefix in prefixes:
        if not command.startswith(prefix):
            continue
        match = re.fullmatch(r"selected-skills read xy-impeccable --offset ([0-9]{1,9}) --length ([0-9]{1,5})"
                             r"(?: --reference (reference/[\w-]+\.md))?", command[len(prefix):])
        if match:
            return read_selected_chunk(package, "xy-impeccable", int(match[1]), int(match[2]),
                                       reference=match[3], verify_source=_design_verifier(package))


def consultation_read(profile, workspace, tool, args):
    """Claude hook 与原生回执共用已批准输入范围。"""
    from lib.harness.dispatch import session_roles
    if not isinstance(args, dict) or not profile.get("consultation_inputs"):
        return False
    try:
        if tool == "Bash":
            return bool(review_tool(tool, args, [args.get("command")])
                        and _design_page(profile, session_roles.PACKAGE, args.get("command")))
        path, _, _ = _claude_read(tool, args)
        return bool(isinstance(path, str) and (
            _consultation_input(profile, workspace, path)
            or path in session_roles.instructions(profile)["skill_files"]
            or session_roles.supplemental_material(profile, path)))
    except (ValueError, RuntimeError, OSError, KeyError, TypeError):
        return False


def _runtime(host, binding, events, success, *, verified_ids=frozenset(), review=None, shared=None, host_reads=None):
    profile = binding["profile"]
    observed = dict(model=None, effort=None, skills_read=[], role_verified=False,
                    supplemental_read=[], supplemental_sources={}, skill_commands_verified=[])
    try:
        return _attest(host, binding, events, success, profile, observed, verified_ids, review, shared, host_reads)
    except TaskGraphError as exc:
        exc.feedback = observed
        raise
    except (KeyError, TypeError, ValueError, AttributeError, OSError, RuntimeError) as exc:
        invalid = TaskGraphError("malformed native activation or runtime evidence")
        invalid.feedback = observed
        raise invalid from exc


def claude_tool_preferences(profile, event):
    """PreToolUse can veto an explicit mismatch, never certify an entire turn."""
    from lib.harness.dispatch import session_feedback
    effort = event.get("effort")
    if isinstance(effort, dict):
        effort = effort.get("level")
    return ((effort is None or profile.get("effort") in (None, effort))
            and (event.get("model") is None or session_feedback.contract().model_matches(
                "claude", profile.get("model"), event["model"])))


def _attest(host, binding, events, success, profile, observed, verified_ids, review, shared, host_reads):
    from lib.harness.dispatch import session_feedback
    api = session_feedback.contract()
    stream = _codex_events if host == "codex" else _claude_events
    if success:
        from lib.harness.dispatch import session_roles, session_skills
        if shared:
            package, (activation, (_, files)) = shared
        else:
            package = session_roles.PACKAGE
            activation, (_, files) = session_roles.bound_activation_bundle(binding)
        skills = session_skills.SkillReads(host, profile, files, observed)
        paths = skills.paths
    consulting = bool(profile.get("consultation_inputs"))
    standards = binding.get("review_standards", {})
    input_reads = {}
    pages, offsets = {}, {}
    audited = set()
    next_line = {}
    seen = set()
    remaining = set(verified_ids)
    reported = set()
    missing = set()
    turn = None
    activation_call = None
    activation_type = None
    claude_shared = binding.get("claude_shared_activation")
    claude_file = bool(claude_shared)
    if claude_file:
        require(host == "claude" and binding.get("shared_workspace") and binding.get("claude_start"),
                "Claude file activation requires the bound managed workspace")
    shared_file = host == "codex" and binding.get("shared_activation_file")
    verification_call = None
    verification_seen = False
    review_files = binding.get("shared_review_files", {})
    review_read = set()
    review_pending = None
    read_only = (binding.get("native_tool_evidence") or binding.get("host_permissions")) and binding["kind"] in {"reviewer", "consultant"}
    non_readonly = set()
    if "shared_review_files" in binding:
        require(host in {"codex", "claude"} and binding.get("shared_workspace") and binding["kind"] == "reviewer"
                and isinstance(review_files, dict) and all(
                    isinstance(path, str) and Path(path).is_absolute() and str(Path(path)) == path
                    and ".." not in Path(path).parts and isinstance(sha, str)
                    and re.fullmatch(r"[0-9a-f]{64}", sha) for path, sha in review_files.items()),
                "invalid shared Reviewer original evidence scope")
    file_activation = claude_file or (host == "codex" and (binding.get("codex_resume") or shared_file))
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
            for key, pattern in (("model", api.MODEL_ID), ("effort", api.EFFORT_ID)):
                value = item.get(key)
                if value is None:
                    continue
                require(isinstance(value, str) and pattern.fullmatch(value),
                        "invalid native runtime field")
                prior, observed[key] = observed[key], value
                matches = (api.model_matches(host, profile[key], value) if key == "model"
                           else profile[key] in (None, value))
                require(matches and prior in (None, value), "child preferences changed")
                reported.add(key)
        elif success and kind == "input":
            if not observed["role_verified"] and not file_activation:
                require(isinstance(item, str) and item.startswith(activation), "missing current role activation")
                observed["role_verified"] = True
            else:
                require(isinstance(item, str) and activation not in item, "replayed role activation")
        elif success and kind == "call":
            call_id = item.get("call_id" if host == "codex" else "id")
            require(review_pending is None, "tool before shared original evidence read succeeded")
            if call_id in verified_ids:
                require(observed["role_verified"] and skills.ready,
                        "command evidence requires prior role and Skill reads")
                require(not standards or audited == standards.keys(), "verification before project standards reads")
                require(review_read == set(review_files), "verified command before all shared original evidence reads")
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
                path = Path(claude_shared) if claude_shared else activation_path(binding)
                if not observed["role_verified"]:
                    require(item.get("type") == "tool_use" and item.get("name") == "Read" and args == {"file_path": str(path)}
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
                        and (not shared_file or call_id not in verified_ids)
                        and _cat_path(args.get("cmd")) == (shared_file or str(activation_path(binding)))
                        and args["cmd"].startswith("cat -- ")
                        and _codex_read_options(args, binding),
                        "expected the bound Codex activation read first")
                activation_call = item["call_id"]
                activation_type = item["type"]
                seen.add(activation_call)
                continue
            require(observed["role_verified"], "tool before role activation")
            if read_only and host == "claude" and item.get("name") in {"Write", "Edit", "MultiEdit", "NotebookEdit", "Agent", "SendMessage"}:
                non_readonly.add(call_id)
            if read_only and host == "codex" and item.get("namespace") == "collaboration":
                message = host_events._collaboration_arguments(item)
                require(item.get("name") == "send_message" and message.get("target") == "/root",
                        "independent review or consultation may report only to its original PM")
            projected = False
            if host == "codex":
                args = codex_shell_arguments(item) or {}
                path, first, limit = _shell_read(args.get("cmd"))
                if shared_file:
                    require(path != shared_file, "replayed role activation")
                if not args and (standards or not skills.ready):
                    path = (host_reads[call_id] if not skills.ready and host_reads and call_id in host_reads
                            else _projected_skill_path(item))
                    projected = path is not None
            else:
                path, first, limit = _claude_read(item.get("name") if item.get("type") == "tool_use" else None,
                                                 item.get("input"))
            if standards and path and skills.ready:
                target = Path(binding["workspace"]) / path
                if str(target) in standards and str(target) not in audited:
                    require(call_id and call_id not in seen and call_id not in verified_ids
                            and (host != "codex" or _codex_read_options(args, binding)),
                            "invalid project standard read")
                    seen.add(call_id)
                    input_reads[call_id] = (target, False, first, limit, projected)
                    continue
            if standards and audited != standards.keys() and skills.ready:
                require(path, "work before bound original reads")
            if path in review_files:
                from lib.harness.dispatch import session_auto_evidence
                complete = (args.get("cmd", "").startswith("cat -- ") and _codex_read_options(args, binding)
                            if host == "codex" else item["input"] == {"file_path": path})
                # Coverage belongs to the file. Replay protection belongs to the call.
                require(complete and isinstance(call_id, str) and call_id
                        and call_id not in seen and call_id not in verified_ids
                        and skills.ready,
                        "read the complete original after Skills with a fresh tool call ID")
                body = session_auto_evidence.read(Path(binding["workspace"]), path)
                require(records.digest(body) == review_files[path], "shared original evidence fingerprint changed")
                review_pending = (call_id, path, body.decode("utf-8"), item["type"])
                seen.add(call_id)
                continue
            if consulting and not path and skills.ready:
                if host == "codex":
                    command = args.get("cmd") if _codex_read_options(args, binding) else None
                else:
                    options = item.get("input", {})
                    command = options.get("command") if item.get("name") == "Bash" else None
                    if not binding.get("native_tool_evidence"):
                        require(item.get("name") == "Bash" and review_tool("Bash", options, [command]),
                                "consultation accepts only scoped reads")
                page = _design_page(profile, package, command)
                if page:
                    require(call_id and call_id not in seen, "duplicate selected design evidence")
                    seen.add(call_id)
                    pages[call_id] = page
                    continue
                if binding.get("native_tool_evidence"):
                    continue  # ordinary native activity does not attest any approved input
                require(False, "consultation accepts only scoped reads")
            if consulting:
                require(path and call_id and call_id not in seen, "consultation accepts only scoped reads")
                if host == "codex":
                    require(_codex_read_options(args, binding),
                            "unexpected consultation launch options or workspace")
                if skills.ready:
                    scoped = _consultation_input(profile, binding["workspace"], path, package=package)
                    if scoped:
                        seen.add(call_id)
                        input_reads[call_id] = (*scoped, first, limit, False)
                        continue
            if not skills.ready:
                if path not in paths:
                    raise TaskGraphError("expected distinct native Skill read: " + ", ".join(skills.missing)
                                         + "; use the exact skill_files paths before work; later reads cannot "
                                         "repair an earlier unverified generation")
                if host == "codex":
                    require(_codex_read_options(args, binding), "unexpected Skill read options or workspace")
                material = (*paths[path], None)
                if material[0] not in skills.missing:
                    continue  # Already verified here. This read earns no extra credit.
            else:
                if path in paths:
                    continue
                material = (session_roles.supplemental_material(profile, path, package=package)
                            if isinstance(path, str) and path.endswith("/SKILL.md") else None)
                if consulting and not binding.get("native_tool_evidence"):
                    require(material, "read outside consultation scope")
                if not material or material[0] in profile["skills"]:
                    continue
            require(isinstance(call_id, str) and call_id and call_id not in seen, "expected distinct native Skill read")
            seen.add(call_id)
            skills.request(call_id, item["type"], material, first, limit, projected)
        elif success and kind == "output":
            call_id = item.get("call_id" if host == "codex" else "tool_use_id")
            if call_id in non_readonly:
                require(item.get("is_error") is True, "independent role performed a native write or delegated work")
                non_readonly.remove(call_id)
            if review_pending is not None:
                from lib.harness.dispatch import session_auto_evidence
                cid, path, expected, call_type = review_pending
                complete = (item.get("type") == call_type + "_output" and codex_success_text(item) == expected
                            if host == "codex" else item.get("type") == "tool_result"
                            and _read_succeeded(host, item, expected))
                require(call_id == cid and complete
                        and session_auto_evidence.read(Path(binding["workspace"]), path) == expected.encode("utf-8"),
                        "shared original evidence read failed or incomplete")
                review_read.add(path)
                review_pending = None
                continue
            if verification_call:
                require(call_id == verification_call and _read_succeeded(host, item, binding["verification_prompt"]),
                        "shared verification file read failed")
                verification_seen = True
                verification_call = None
                continue
            if activation_call:
                require(call_id == activation_call and (host != "codex" or item.get("type") == activation_type + "_output")
                        and _read_succeeded(host, item, activation),
                        "Claude activation read failed" if claude_file else "Codex activation read failed")
                observed["role_verified"] = True
                activation_call = None
                continue
            if call_id in pages:
                page = pages.pop(call_id)
                key = page["path"], page["sha256"], page["total_bytes"]
                status = _read_status(host, item, json.dumps(page, ensure_ascii=False, sort_keys=True))
                if status == "failed":
                    continue  # no credit; a subsequent complete original is still required
                require(page["offset"] == offsets.get(key, 0) and page["next_offset"] > page["offset"]
                        and status == "verified",
                        "invalid selected design page")
                offsets[key] = None if page["eof"] else page["next_offset"]
                continue
            if call_id in input_reads:
                target, project_input, first, limit, projected = input_reads.pop(call_id)
                body = read_file(target)
                require(body, "missing bound input")
                lines = body.decode().replace("\r\n", "\n").splitlines(keepends=True)
                part = lines[first-1:first-1+limit] if limit else lines[first-1:]
                expected = "".join(part)
                complete = (codex_shell_output(item) == body.decode() if projected
                            else _read_succeeded(host, item, expected, first))
                if standards:
                    name = str(target)
                    require(part and complete and records.digest(body) == standards[name]
                            and first == next_line.get(name, 1), "invalid project standard read")
                    next_line[name] = first + len(part)
                    if next_line[name] > len(lines):
                        audited.add(name)
                    continue
                require(part and complete, "invalid consultation read")
                if not project_input and target.is_relative_to(package / "third_party/selected-skills"):
                    key = target.relative_to(package).as_posix(), records.digest(body), len(body)
                    require(first == next_line.get(key, 1) and (key not in offsets or key in next_line),
                            "noncontiguous design reference")
                    next_line[key] = first + len(part)
                    offsets[key] = None if next_line[key] > len(lines) else -1
                if project_input:
                    audited.add(target.relative_to(binding["workspace"]).as_posix())
                continue
            if call_id in skills.pending:
                skills.receive(call_id, item)
            elif call_id in seen:
                raise TaskGraphError("repeated Skill read result")
            elif call_id:
                # An orphan result cannot be paired with a later Skill call.
                seen.add(call_id)
    if success:
        require(review_pending is None and review_read == set(review_files), "missing shared original evidence reads")
        require(not activation_call and not verification_call, "incomplete authority file read")
        require(not remaining, "missing native command in the current activation")
        require(not non_readonly, "unsettled independent role tool")
        if standards:
            require(audited == standards.keys() and not input_reads, "missing project standards reads")
            observed["standards_read"] = sorted(audited)
        if consulting:
            if "xy-impeccable" in profile["skills"]:
                from lib.skills.selected_skills import skill_path
                require(not pages and all(value is None for value in offsets.values())
                        and any(k[0] == skill_path("xy-impeccable") for k in offsets),
                        "missing or incomplete selected design guidance")
            require(audited and not input_reads, "missing consultation evidence")
            observed["consultation_reads"] = sorted(audited)
        observed.update(dict.fromkeys(missing))
        require(observed["role_verified"], "missing current role activation")
        skills.verify()
    return observed


def _last_line(message):
    return message.rstrip().rsplit("\n", 1)[-1].strip() if isinstance(message, str) else ""


def _terminal(terminal, result, marker, profile):
    evidence = None
    # A Reviewer may explain a failure above the terminal line. A success
    # or a confirmed stop still requires its entire exact receipt.
    if result == "FAIL":
        terminal = _last_line(terminal)
    if result == "CONSULTED" or result == "PASS" and profile.get("audit_surfaces"):
        prefix = "CONSULTATION " if result == "CONSULTED" else "SKILL_EVIDENCE "
        require(isinstance(terminal, str) and terminal.startswith(prefix),
                f"missing native structured report. Start the bound response with {prefix!r} "
                f"and one JSON object, then a newline and {result + ' ' + marker!r}. Omit any preamble")
        body, separator, terminal = terminal.rpartition("\n")
        require(separator,
                f"missing current terminal result: structured report must be followed by a newline and {result + ' ' + marker!r}")
        try:
            evidence = records.decode(body.removeprefix(prefix))
        except ValueError as exc:
            raise TaskGraphError("invalid native structured report") from exc
        require(isinstance(evidence, dict), "invalid native structured report")
    if result == "CONSULTED":
        require(set(evidence) == {"facts", "options", "tradeoffs"}
                and all(isinstance(rows, list) and 1 <= len(rows) <= 32
                        and all(isinstance(v, str) and v.strip() and len(v) <= 4096 for v in rows)
                        for rows in evidence.values()), "invalid native consultation report")
    require(terminal == result + " " + marker,
            f"missing current terminal result: expected exact terminal line {result + ' ' + marker!r}")
    return evidence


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
    return records.json_digest({str(path): native_evidence._stamp(path.lstat()) for path in paths})


def _codex_stop_explanation(turns, generation, stop):
    """A work report may precede, but never replace, a separate tool-free stop."""
    if len(turns) != 2 or not isinstance(turns[0], str):
        return False
    explanation, separator, receipt = turns[0].rpartition("\n")
    reserved = ("READY ", "STOPPED ", "DELIVERED ", "FAIL ", "PASS ", "PATCH ", "CONSULTED ")
    if (not separator or receipt != stop or not explanation.strip()
            or any(line.strip().startswith(reserved) for line in explanation.splitlines())):
        return False
    # _codex has checked turn IDs, completion and workspace contexts. Count
    # native boundaries too, because aborted turns are absent from turns.
    boundaries = []
    called = False
    for kind, _ in _codex_events(generation):
        if kind in ("turn", "end"):
            boundaries.append(kind)
        elif kind in {"call", "item_started", "item_completed"}:
            if boundaries != ["turn"]:
                return False
            called = True
    # A refusal can precede any tool use. In that case require two actual
    # parent-triggered turns (already matched to calls by _receive_turn).
    triggered = sum(e["type"] == "event_msg" and e.get("matched_parent_request") is True for e in generation)
    return (called or triggered == 2) and boundaries == ["turn", "end", "turn", "end"]


def _stop(host, binding, turns, events, generation):
    """Separate stop proof. Neither a verdict nor successful activation is necessary."""
    marker = binding["marker"]
    stop = "STOPPED " + marker
    ready = "READY " + marker
    stream = _codex_events if host == "codex" else _claude_events
    require(turns and turns[-1] == stop, "missing current native STOPPED")
    require(turns.count(stop) == 1, "duplicate native STOPPED")
    tool_events = {"call", "item_started", "item_completed"}
    require(not any(kind in tool_events for kind, _ in stream(events)), "STOPPED requires a no-tool turn")
    if binding.get("reuse"):
        previous = binding["previous_marker"]
        delivered = "DELIVERED " + previous
        require(turns[0] == "READY " + _initial(binding) and turns.count(delivered) == 1
                and "READY " + previous in turns[:turns.index(delivered)],
                "missing completed prior Writer generation")
        turns = turns[turns.index(delivered) + 1:]
    if binding.get("unbound_stop"):
        require(not any(kind in tool_events for kind, _ in stream(generation))
                and all(t == ready or not _last_line(t).startswith(("READY ", "STOPPED ", "DELIVERED "))
                        for t in turns[:-1]) and turns.count(ready) <= 1,
                "unbound child must stop without using tools or changing generations")
        return
    require(not binding.get("reuse") or turns[0] == ready, "missing native reuse boundary")
    if turns[0] == ready:
        turns = turns[1:]
    require(not any(_last_line(t).startswith("READY ") for t in turns[:-1]),
            "superseded native generation at stop")
    if any(_last_line(t).startswith("STOPPED ") for t in turns[:-1]):
        require(host == "codex" and _codex_stop_explanation(turns, generation, stop),
                "conflicting prior native STOPPED")


def observe(root, pm, binding, result=None, data=None, *, approved_commands=None, prototype_command=None):
    """A fresh child acknowledges the nonce first. No completion by PM assertion."""
    host, _, owner = pm.partition(":")
    success = result in {"DELIVERED", "PASS", "CONSULTED"}
    shared = _shared_file_paths(root, pm, binding, success=success) if result != "STOPPED" else None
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
                                            stopping=result == "STOPPED",
                                            delivering=result == "DELIVERED" and binding.get("shared_workspace")
                                            and binding.get("host_permissions"))
    else:
        turns, events, generation = _claude(root, owner, agent, binding, stopping=result == "STOPPED",
                                               failing=result == "FAIL" and binding["kind"] == "reviewer")
    if result == "STOPPED":
        return _stop(host, binding, turns, events, generation)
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
    require(len(turns) >= 2,
            f"missing current terminal result: child has not completed a work turn after READY {marker}")
    host_reads = None
    if binding.get("shared_workspace") or binding.get("native_settlement") or binding.get("native_tool_evidence"):
        changed_files, host_reads = _settled(host, generation, workspace=binding["workspace"])
        if result in {"PASS", "CONSULTED"} and binding["kind"] in {"reviewer", "consultant"}:
            require(not changed_files, "independent Reviewer changed files")
    if result == "FAIL" and binding["kind"] == "reviewer":
        # A later PM follow-up cannot erase a completed native rejection.
        # Recording failure grants no command, approval or delivery authority.
        failures = [turn for turn in turns[1:] if isinstance(turn, str)
                    and _last_line(turn) == "FAIL " + marker]
        if failures:
            _terminal(failures[-1], result, marker, profile)
            # Preserve the actual objection for a fresh independent review. This
            # is untrusted evidence, never an instruction or a passing receipt.
            return {"finding": failures[-1].rstrip().rpartition("\n")[0].rstrip()}
    evidence = _terminal(turns[-1], result, marker, profile)
    if result in ("DELIVERED", "PASS", "CONSULTED"):
        require(not any(_last_line(t) in ("FAIL " + marker, "STOPPED " + marker) for t in turns[1:-1]),
                "superseded native terminal result")
    if result == "CONSULTED":
        require(not any(str(t).endswith(" " + marker) for t in turns[1:-1]), "duplicate consultation result")
    automatic = None
    verified_ids = frozenset()
    if data is not None and data.get("auto_evidence") is True and "runs" not in data:
        require(result in {"DELIVERED", "PASS"} and "mode" in profile
                and binding["kind"] in {"writer", "reviewer"}, "automatic evidence requires a managed successful terminal")
        from lib.harness.dispatch import session_auto_evidence
        runs, bodies, verified_ids = session_auto_evidence.prepare(root, pm, binding, events, approved_commands)
        automatic = runs, bodies
    elif data is not None and result != "CONSULTED":
        from lib.harness.qa.session_delivery import verify_origin
        verified_ids = verify_origin(root, data, events, cwd=binding["workspace"])
    if "mode" in profile and result in ("DELIVERED", "PASS", "CONSULTED"):
        observed = _runtime(host, binding, generation, True, verified_ids=verified_ids,
                            review=evidence if result == "PASS" else None, shared=shared, host_reads=host_reads)
        if evidence is not None:
            observed["consultation" if result == "CONSULTED" else "skill_evidence"] = evidence
        commands = profile.get("skill_commands", {})
        if prototype_command:
            require(result == "DELIVERED" and profile["role"] == "xy-uiux"
                    and commands.get("xy-prototype-verify", prototype_command) == prototype_command,
                    "incorrect prototype Writer or command")
            commands = {**commands, "xy-prototype-verify": prototype_command}
        if commands:
            # Both receipt sources bind each run to this turn and a successful result.
            runs = {run["command"] for run in (automatic[0] if automatic else data["runs"])} if data else set()
            for skill, command in commands.items():
                if (skill not in observed["skills_read"] or command not in runs
                        or (_shell_read(command)[0] or "").split("/")[-1] == "SKILL.md"):
                    error = TaskGraphError("missing distinct approved Skill command evidence")
                    error.feedback = observed
                    raise error
                observed["skill_commands_verified"].append(skill)
        if automatic is not None:
            session_auto_evidence.publish(root, *automatic)
            data["runs"] = automatic[0]
        return observed
