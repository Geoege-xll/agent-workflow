"""Read a Writer proof from its original native completion surface."""

import os
from pathlib import Path
import re
import stat

from lib.delivery.codex_rollout import MAX_CHILD, read_record
from lib.harness.task_graph.model import TaskGraphError
from lib.runtime.safe_text import open_file


MARKER = re.compile(r"Writer verification SHA-256: ([a-f0-9]{64})")
CODEX_THREAD_ID = r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}"
ROLLOUT = re.compile(
    rf"\d{{4}}/\d{{2}}/\d{{2}}/rollout-[\w:-]+-(?P<thread>{CODEX_THREAD_ID})(?:_{CODEX_THREAD_ID})?\.jsonl",
    re.ASCII,
)
MAX_ROLLOUT = 64 * 1024 * 1024
MAX_LINE = 4 * 1024 * 1024


class NativeResultPending(TaskGraphError):
    """The current native run has not published usable terminal evidence yet."""


def verification_marker(text):
    if not isinstance(text, str) or len(text) > MAX_LINE:
        return None
    lines = text.splitlines()
    if not lines or lines[0] != "## Build-verify" or len(lines) < 2:
        return None
    match = MARKER.fullmatch(lines[1])
    return match[1] if match else None


def claude_marker(event, marker=verification_marker):
    """Project a specific receipt marker from the supported native result body."""
    if event["hook_event_name"] == "SubagentStop":
        return marker(event.get("last_assistant_message"))
    if event["hook_event_name"] != "PostToolUse":
        return None
    response = event["tool_response"]
    if response["status"] != "completed":
        return None
    content = response.get("content")
    if isinstance(content, str):
        return marker(content)
    if isinstance(content, list) and all(isinstance(row, dict) for row in content):
        markers = [value for row in content if row.get("type") == "text"
                   if (value := marker(row.get("text"))) is not None]
        if len(markers) == 1:
            return markers[0]
    return None


def _codex_sessions():
    import pwd

    # 只接受系统账户的原生日志目录，项目配置、shell HOME 和便携副本不能替代来源。
    return Path(pwd.getpwuid(os.getuid()).pw_dir) / ".codex" / "sessions"


def codex_rollout_thread(path, *, recovery=False):
    """Return the logical UUID of an original dated path, or None for an unrecognized name."""
    home = _codex_sessions()
    if recovery and path.parent == home.parent / "archived_sessions":
        # 归档目录由宿主平铺。只在撤销核查时识别原文件名，绝不为签收或验收换源。
        match = ROLLOUT.fullmatch("0000/00/00/" + path.name)
        return match["thread"] if match else None
    if not path.is_relative_to(home):
        raise TaskGraphError("supply the original Codex rollout in the system account session store")
    match = ROLLOUT.fullmatch(path.relative_to(home).as_posix())
    # 恢复时宿主只追加分段 UUID。第一段 UUID 仍是逻辑线程，由文件首行元数据另行核对。
    return match["thread"] if match else None


def codex_session_metadata(data, thread, workspace):
    """Return first-row metadata only when it matches the expected logical thread and workspace."""
    payload = data.get("payload")
    if (data.get("type") == "session_meta" and isinstance(payload, dict)
            and payload.get("id") == thread and payload.get("cwd") == str(workspace)):
        return payload
    return None


def _codex_child_metadata(data, thread, owner, agent, workspace):
    payload = codex_session_metadata(data, thread, workspace)
    if payload is None or thread == owner:
        return False
    source = payload.get("source")
    child = source.get("subagent") if isinstance(source, dict) else None
    spawn = child.get("thread_spawn") if isinstance(child, dict) else None
    return (isinstance(spawn, dict) and spawn.get("parent_thread_id") == owner
            and type(spawn.get("depth")) is int and spawn["depth"] == 1
            and (agent == thread or spawn.get("agent_path") == payload.get("agent_path") == agent))


def _final_text(payload):
    chunks = payload.get("content")
    if isinstance(chunks, list) and chunks and all(
            isinstance(chunk, dict) and chunk.get("type") == "output_text" and isinstance(chunk.get("text"), str)
            for chunk in chunks):
        return "".join(chunk["text"] for chunk in chunks)
    return None


def _uuid_message(event, thread, turn):
    """无路径的原生 UUID 子会话必须提供同轮 AgentMessage 镜像。"""
    item = event["item"]
    parts = item.get("content")
    if (event.get("thread_id") != thread or event.get("turn_id") != turn or "phase" in item
            or not isinstance(item.get("id"), str) or not item["id"].strip()
            or not isinstance(parts, list) or not parts or not all(
                isinstance(part, dict) and part.get("type") == "Text" and isinstance(part.get("text"), str)
                for part in parts)):
        return None
    return item["id"], "".join(part["text"] for part in parts)


def codex_completed_turn(path, owner, agent, workspace, *, recovery=False):
    """Read the latest bound child's completed turn from the physical native store."""
    if path is None:
        raise NativeResultPending("await the original Codex child rollout")
    thread = codex_rollout_thread(path, recovery=recovery)
    if thread is None:
        raise TaskGraphError("Codex result requires a physical dated child rollout")
    with open_file(path) as stream:
        if stream is None:
            raise NativeResultPending("Codex child rollout is unavailable")
        before = os.fstat(stream.fileno())
        if before.st_uid != os.getuid() or stat.S_IMODE(before.st_mode) & 0o022 or before.st_size > MAX_CHILD:
            raise TaskGraphError("Codex child rollout is writable by other accounts or exceeds its read limit")
        turn, final, completion = None, None, None
        uuid_only = False
        mirror, answered, invalid = None, False, False
        progress, pending = set(), set()
        while (offset := stream.tell()) < before.st_size:
            record = read_record(stream, before.st_size - offset, source="child")
            if record is None:
                raise NativeResultPending("Codex child rollout is still being written")
            data = record.row
            if offset == 0 and not _codex_child_metadata(data, thread, owner, agent, workspace):
                raise TaskGraphError("Codex rollout does not match the bound child, parent and execution root")
            if offset == 0 and agent == thread:
                meta = data["payload"]
                spawn = meta["source"]["subagent"]["thread_spawn"]
                uuid_only = meta.get("agent_path") is None and spawn.get("agent_path") is None
            event = data.get("payload")
            if not isinstance(event, dict):
                continue
            kind = event.get("type")
            if data.get("type") == "event_msg":
                # 新轮、打断或新答复使上一份终态失效。只保留当前轮终态和最终答复的匹配。
                if kind == "task_started":
                    turn, final, completion = event.get("turn_id"), None, None
                    mirror, answered, invalid = None, False, False
                    progress.clear()
                    pending.clear()
                elif (uuid_only and kind == "item_completed" and isinstance(event.get("item"), dict)
                      and event["item"].get("type") == "AgentMessage"):
                    invalid |= mirror is not None or answered
                    mirror = _uuid_message(event, thread, turn)
                    invalid |= mirror is None or bool(pending) or mirror[0] in progress
                    completion = None
                elif kind == "task_complete" and event.get("error") is not None:
                    # A matching final can precede a failed completion. Require a new turn.
                    turn, final, completion = None, None, None
                elif uuid_only and kind == "task_complete":
                    invalid |= (completion is not None or not final or not turn or not isinstance(turn, str)
                                or event.get("turn_id") != turn or event.get("last_agent_message") != final)
                    completion = None if invalid else record.sha256
                elif kind == "turn_aborted":
                    turn, final, completion = None, None, None
                elif kind == "task_complete" and isinstance(turn, str) and turn and event.get("turn_id") == turn:
                    completion = record.sha256 if final == event.get("last_agent_message") else None
            elif (uuid_only and data.get("type") == "response_item"
                  and kind in {"function_call", "function_call_output"} and (answered or pending)):
                # UUID 宿主会在工具调用前发送无 phase 的进度。仅完整同轮调用与回包
                # 可以结束这一对进度镜像，之后仍要求全新消息与 task_complete 匹配。
                metadata = event.get("internal_chat_message_metadata_passthrough")
                call = event.get("call_id")
                invalid |= (not isinstance(metadata, dict) or metadata.get("turn_id") != turn
                            or not isinstance(call, str) or not call or completion is not None)
                completion = None
                if kind == "function_call" and isinstance(call, str):
                    invalid |= event.get("status") != "completed" or call in pending
                    pending.add(call)
                    if mirror:
                        progress.add(mirror[0])
                    mirror, answered, final = None, False, None
                elif isinstance(call, str):
                    invalid |= call not in pending
                    pending.discard(call)
            elif (data.get("type") == "response_item" and kind == "message" and event.get("role") == "assistant"
                  and (uuid_only or event.get("phase") == "final_answer")):
                final, completion = _final_text(event), None
                if uuid_only:
                    metadata = event.get("internal_chat_message_metadata_passthrough")
                    invalid |= (answered or "phase" in event or event.get("status") != "completed"
                                or not isinstance(metadata, dict) or metadata.get("turn_id") != turn
                                or mirror != (event.get("id"), final))
                    answered = True
        current = path.lstat()
        if ((current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns, current.st_ctime_ns)
                != (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)):
            raise NativeResultPending("Codex child rollout changed during observation")
    if not completion:
        raise NativeResultPending("await the bound Codex child's latest completed final answer")
    return final, {"source": str(path), "turn_id": turn, "event_sha256": completion}


def codex_result(path, owner, agent, workspace, verification_sha):
    """Match the latest actual completed turn to this Writer verification."""
    final, proof = codex_completed_turn(path, owner, agent, workspace)
    if verification_marker(final) != verification_sha:
        raise TaskGraphError("await the bound Codex child's latest completed final answer for this verification")
    return proof
