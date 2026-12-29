"""Optional child-log import. Routing and task status belong to the PM and host."""
import hashlib
import json
import re

from lib.hosts import host_events, pm_inputs
from lib.hosts.dispatch_contract import join_codex_waits
from lib.hosts.native_processes import native_command_digest, process_output_digest
from lib.hosts.native_tools import claude_reports, claude_turn_end
from lib.runtime.contracts import Fault, require
from lib.runtime import record_io as records

MAX_EVENTS = 50_000


def prompt(marker, kind):
    return f"Independent {kind} ({marker}). Wait for the PM handoff before working."


def _initial(binding):
    return binding.get("initial_marker", binding["marker"])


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


def _codex_child(number, row, *, execution_thread=None):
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
        fields = ("turn_id", "cwd")
    elif kind == "event_msg":
        payload = row["payload"]
        if execution_thread and payload.get("type") in {"item_started", "item_completed"}:
            item = payload.get("item")
            if isinstance(item, dict) and item.get("type") in {"CommandExecution", "FileChange"}:
                require(payload.get("thread_id") == execution_thread, "wrong native execution thread")
                # Never copy file bodies, command output or arguments into the plan.
                evidence = {k: item[k] for k in ("id", "type", "status", "exit_code", "process_id", "call_id") if k in item}
                if "call_id" in payload:
                    require(evidence.get("call_id", payload["call_id"]) == payload["call_id"],
                            "conflicting native execution call")
                    evidence["call_id"] = payload["call_id"]
                if item["type"] == "CommandExecution" and (command_sha := native_command_digest(item)):
                    evidence["command_sha256"] = command_sha
                if payload["type"] == "item_completed" and item["type"] == "CommandExecution" and isinstance(item.get("aggregated_output"), str):
                    evidence["process_output_sha"] = process_output_digest(item["aggregated_output"])
                return dict(type=kind, payload=dict(type=payload["type"], turn_id=payload.get("turn_id"), item=evidence))
        if row["payload"].get("type") not in {"task_started", "task_complete", "turn_aborted", "user_message"}:
            return None
        fields = ("type", "turn_id", "last_agent_message")
    elif kind == "response_item":
        item = row["payload"]
        if "call_id" in item or item.get("type", "").endswith(("_call", "_call_output")):
            return row
        return None
    else:
        return None
    payload = row["payload"]
    return dict(type=kind, payload={k: payload[k] for k in fields if k in payload})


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


def stop_stamp(pm, binding):
    """A short-lived fingerprint for the gap between observation and guard release."""
    host, _, owner = pm.partition(":")
    if host == "codex":
        paths = host_events.stop_rollouts(owner)
        if binding.get("thread"):
            paths.extend(host_events.stop_rollouts(binding["thread"]))
    else:
        parent = host_events._prepared_parent(host, owner)
        paths = [parent]
        if agent := binding.get("agent"):
            require(re.fullmatch(r"[A-Za-z0-9_-]{1,128}", agent), "invalid Claude child")
            paths.append(parent.parent / owner / "subagents" / f"agent-{agent}.jsonl")
    return records.json_digest({str(path): pm_inputs._stamp(path.lstat()) for path in paths})


def _codex(root, owner, agent, thread, binding, *, stopping=False):
    """Only import data from the identified child in the expected workspace."""
    require(isinstance(thread, str) and thread != owner and host_events.SESSION_UUID.fullmatch(thread),
            "automatic import requires the Codex child thread")
    paths = host_events.stop_rollouts(thread) if stopping else host_events._child_rollouts(thread)
    require(len(paths) == 1, "missing or ambiguous Codex child")
    def project(number, row):
        return _codex_child(number, row, execution_thread=thread)
    rows = host_events._native_events(paths[0], project, source="child", limit=MAX_EVENTS)
    meta = rows and host_events.codex_session_metadata(rows[0], thread, binding["workspace"])
    spawn = meta and meta.get("source", {}).get("subagent", {}).get("thread_spawn", {})
    require(spawn and spawn.get("parent_thread_id") == owner
            and agent in (thread, spawn.get("agent_path")), "wrong child, parent or workspace")
    turns = []
    start = end = 0
    for n, row in enumerate(rows):
        item = row["payload"]
        if row["type"] == "turn_context":
            require(item.get("cwd", binding["workspace"]) == binding["workspace"], "wrong child workspace")
        if row["type"] != "event_msg":
            continue
        if item["type"] == "task_started":
            start = n
        if item["type"] == "task_complete":
            turns.append(item.get("last_agent_message") or "")
            end = n
    require(start and end == len(rows) - 1 and start < end
            and rows[start]["payload"]["turn_id"] == rows[end]["payload"]["turn_id"],
            "no complete child report available", code=Fault.PENDING)
    # Capture one actual work turn. Do not reconstruct the parent's orchestration.
    current = join_codex_waits(rows[start:])
    return turns, current, current if start == 1 else join_codex_waits(rows[1:])


def _claude(root, owner, agent, binding, *, stopping=False):
    require(re.fullmatch(r"[A-Za-z0-9_-]{1,128}", agent), "invalid Claude child")
    parent = host_events._prepared_parent("claude", owner)
    path = parent.parent / owner / "subagents" / f"agent-{agent}.jsonl"
    raw = host_events._native_events(path, _claude_child, source="child", limit=MAX_EVENTS)
    require(all(row.get("agentId") == agent and row.get("sessionId") == owner
                and row.get("cwd") == binding["workspace"] and row.get("isSidechain") is True for row in raw),
            "wrong Claude child session or workspace")
    events = list(claude_reports(raw))
    turns = []
    begin = end = 0
    for n, row in enumerate(events):
        if claude_turn_end(row, events[n+1] if n+1 < len(events) else {}):
            begin, end = end, n+1
            turns.append("".join(b["text"] for b in row["message"]["content"] if b.get("type") == "text"))
    require(turns and end == len(events), "no complete Claude report available", code=Fault.PENDING)
    return turns, events[begin:], events


def read(root, pm, binding, *, stopping=False):
    host, _, owner = pm.partition(":")
    if host == "codex":
        return _codex(root, owner, binding["agent"], binding.get("thread"), binding, stopping=stopping)
    require(host == "claude", "unsupported host")
    return _claude(root, owner, binding["agent"], binding, stopping=stopping)
