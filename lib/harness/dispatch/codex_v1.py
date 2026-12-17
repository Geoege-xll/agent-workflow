"""Verify Codex's UUID-based CollabAgentToolCall transport from native records only."""

import re

from lib.delivery import writer_native_receipts as native
from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError


def arguments(options, message):
    # Only explicit choices can be compared with both the spawn event and turn_context.
    if not options or not all(isinstance(options.get(k), str) and options[k]
                              for k in ("agent_type", "model", "reasoning_effort")):
        return {}
    return {"codex_v1_arguments": {k: options[k] for k in ("agent_type", "model", "reasoning_effort")}
            | {"message": message, "fork_context": False}}


def activity(row):
    event = row.get("payload")
    if row.get("type") == "event_msg" and isinstance(event, dict) and event.get("type") == "item_completed":
        item = event.get("item")
        if isinstance(item, dict) and item.get("type") == "CollabAgentToolCall":
            return item
    return {}


def _require(condition):
    if not condition:
        raise TaskGraphError("Codex v1 requires an exact native creation and fresh, tool-free startup receipt")


def creation(parents, path, owner, call_id, marker, role, args, bound):
    _require(args and args["agent_type"] == role)

    def select(_, row):
        event = row["payload"]
        if row["type"] == "response_item":
            if event.get("call_id") != call_id:
                if event.get("name") == "spawn_agent":
                    _require(marker not in str(event.get("arguments")))
                return
            meta = event.get("internal_chat_message_metadata_passthrough")
            _require(isinstance(meta, dict))
            if event.get("type") == "function_call_output":
                raw = event.get("output")
                _require(isinstance(raw, str))
                return "result", meta.get("turn_id"), records.decode(raw.encode())
            raw = event.get("arguments")
            actual = records.decode(raw.encode()) if isinstance(raw, str) else None
            _require(event.get("type") == "function_call" and event.get("namespace") == "multi_agent_v1"
                     and event.get("name") == "spawn_agent" and event.get("status") == "completed"
                     and actual == args and actual["fork_context"] is False)
            return "call", meta.get("turn_id")
        item = activity(row)
        prompt = item.get("prompt")
        if item.get("id") != call_id:
            if item.get("tool") == "spawn_agent" and isinstance(prompt, str) and marker in prompt:
                raise TaskGraphError("another Codex v1 creation names the claim")
            return
        event = row["payload"]
        receivers = item.get("receiver_agents")
        _require(item.get("tool") == "spawn_agent" and item.get("status") == "completed"
                 and event.get("thread_id") == item.get("sender_thread_id") == owner
                 and isinstance(receivers, list) and len(receivers) == 1 and isinstance(receivers[0], dict)
                 and prompt == args["message"] and receivers[0].get("agent_role") == role
                 and all(item.get(k) == args[k] for k in ("model", "reasoning_effort")))
        thread = receivers[0].get("thread_id")
        _require(isinstance(thread, str) and re.fullmatch(native.CODEX_THREAD_ID, thread) and thread != owner
                 and item.get("receiver_thread_ids") == [thread] and bound in (None, thread)
                 and isinstance(event.get("turn_id"), str) and re.fullmatch(native.CODEX_THREAD_ID, event["turn_id"]))
        return "activity", event["turn_id"], thread, receivers[0].get("agent_nickname"), row.get("timestamp")

    matches = parents.events(path, select, limit=3)
    for other in parents.paths:
        if other != path:
            _require(not parents.events(other, select))
    _require([event[0] for event, _ in matches] == ["call", "activity", "result"][:len(matches)])
    if len(matches) < 3:
        raise native.NativeResultPending("await the completed native Codex v1 spawn")
    (call, call_sha), (spawn, activity_sha), (result, result_sha) = matches
    _, parent_turn, thread, nickname, timestamp = spawn
    _require(call[1] == parent_turn == result[1] and isinstance(nickname, str) and nickname
             and result[2] == {"agent_id": thread, "nickname": nickname})

    def contacts(_, row):
        item = activity(row)
        event = row["payload"]
        if (not bound and event.get("type") == "function_call" and event.get("namespace") == "multi_agent_v1"
                and event.get("name") != "wait_agent"):
            _require(thread not in str(event.get("arguments")))
        if item and item.get("id") != call_id and thread in (item.get("receiver_thread_ids") or []):
            _require(item.get("tool") == "wait" or bound and item.get("tool") != "spawn_agent")

    for segment in parents.paths:
        parents.events(segment, contacts)
    return thread, parent_turn, timestamp, call_sha, activity_sha, result_sha, nickname


def startup(path, root, owner, thread, parent_turn, args, expected, read_events, replay, nickname):
    turn = None
    final = None
    phase = None

    def project(number, row):
        nonlocal turn, final, phase
        data = row.get("payload")
        _require(isinstance(data, dict))
        source, kind = row.get("type"), data.get("type")
        if number == 0:
            _require(native._codex_child_metadata(row, thread, owner, thread, root))
            spawn = data["source"]["subagent"]["thread_spawn"]
            _require(data.get("parent_thread_id") == data.get("session_id") == owner
                     and data.get("multi_agent_version") == "v1" and data.get("thread_source") == "subagent"
                     and data.get("agent_role") == spawn.get("agent_role") == args["agent_type"]
                     and data.get("agent_nickname") == spawn.get("agent_nickname") == nickname
                     and spawn.get("agent_path") is None
                     and data.get("agent_path") is None)
            return
        if source == "event_msg" and kind == "task_started":
            turn = data.get("turn_id")
            attr = data.get("turn_attribution")
            _require(isinstance(turn, str) and re.fullmatch(native.CODEX_THREAD_ID, turn)
                     and isinstance(attr, dict) and attr.get("turn_id") == turn
                     and attr.get("parent_turn_id") == parent_turn)
            return "start"
        _require(turn is not None)
        if source == "turn_context":
            _require(data.get("turn_id") == turn and data.get("model") == args["model"]
                     and data.get("effort") == args["reasoning_effort"])
            return "context"
        if source in ("world_state", "token_usage_record"):
            return
        if source == "event_msg":
            if kind == "task_complete":
                _require(data.get("error") is None and data.get("turn_id") == turn
                         and data.get("last_agent_message") == expected)
                return "complete"
            if kind in ("thread_settings_applied", "token_count"):
                return
            item = data.get("item")
            _require(kind == "item_completed" and data.get("thread_id") == thread
                     and data.get("turn_id") == turn and isinstance(item, dict))
            if item.get("type") == "Reasoning":
                return
            if item.get("type") == "UserMessage":
                _require(item.get("content") == [{"type": "text", "text": args["message"], "text_elements": []}])
                return "input"
            final, phase = item.get("id"), item.get("phase")
            _require(item.get("type") == "AgentMessage" and isinstance(final, str) and final
                     and phase in (None, "final_answer") and item.get("content") == [{"type": "Text", "text": expected}])
            return "answer"
        _require(source == "response_item")
        if kind == "reasoning":
            return
        _require(kind == "message")
        if data.get("role") == "developer":
            return
        meta = data.get("internal_chat_message_metadata_passthrough")
        _require(isinstance(meta, dict) and meta.get("turn_id") == turn)
        if data.get("role") == "user":
            if meta.get("content_item_kinds") == ["environments.environment_context"]:
                _require(meta.get("content_item_metadata") == [{"provenance": {"type": "harness", "hook": False}}])
                return
            _require(meta.get("content_item_kinds") == ["user.text"]
                     and data.get("content") == [{"type": "input_text", "text": args["message"]}])
            return "delivery"
        _require(data.get("role") == "assistant" and data.get("status") == "completed"
                 and data.get("id") == final and data.get("phase") == phase and native._final_text(data) == expected)
        return "final"

    order = ["start", "context", "delivery", "input", "answer", "final", "complete"]
    events = read_events(path, project, source="child", limit=len(order),
                         stop_after=(lambda event: event == "complete") if replay else None)
    _require([kind for kind, _ in events] == order[:len(events)])
    if len(events) != len(order):
        raise native.NativeResultPending("await the complete native Codex v1 acknowledgment")
    hashes = dict(events)
    return {"source": str(path), "thread_id": thread, "turn_id": turn, "delivery_sha256": hashes["delivery"],
            "final_sha256": hashes["final"], "event_sha256": hashes["complete"]}
