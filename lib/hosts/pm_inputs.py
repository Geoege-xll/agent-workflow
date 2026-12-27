"""Current native PM identity and input sequence, independent of historical claims."""

from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
import os
from pathlib import Path
import re
import stat

from lib.hosts import host_events
from lib.hosts.native_questions import Answer, ClaudeQuestions, CodexQuestions
from lib.runtime.record_io import json_digest as _digest
from lib.runtime.contracts import TaskGraphError
from lib.runtime.safe_text import open_file


def _identity(info):
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_uid != os.getuid() or info.st_mode & 0o022):
        raise TaskGraphError("PM evidence requires an owned, single-link original rollout")
    return [info.st_dev, info.st_ino]


def _stamp(info):
    return _identity(info), info.st_size, info.st_ctime_ns, info.st_mtime_ns


def _pm_paths(host, owner, *, require_data=True):
    if host == "claude":
        return [host_events._prepared_parent(host, owner, require_data=require_data)]
    paths = sorted(host_events._child_rollouts(owner))
    if not paths:
        raise host_events.NativeResultPending("await the current PM rollout")
    return paths


def _pm_metadata(row, owner, root):
    meta = host_events.codex_session_metadata(row, owner, root)
    if not meta or isinstance(meta.get("source"), dict) and "subagent" in meta["source"]:
        raise TaskGraphError("require the current project PM rollout")


def verify_pm_session(host, owner, project):
    """Recover a locator only. No input, approval or execution follows from this check."""
    if host not in {"codex", "claude"} or not host_events.SESSION_UUID.fullmatch(owner):
        return False
    try:
        paths = _pm_paths(host, owner, require_data=False)
        for path in paths:
            with open_file(path) as stream:
                if stream is None:
                    return False
                info = os.fstat(stream.fileno())
                node = _identity(info)
                if host == "codex":
                    first = host_events.read_record(stream, info.st_size, source="parent")
                    if first is None:
                        return False
                    _pm_metadata(first.row, owner, project)
                elif not _claude_pm_record(stream, info.st_size, owner, project):
                    return False
                if _identity(path.lstat()) != node:
                    return False
        return paths == _pm_paths(host, owner, require_data=False)
    except (OSError, ValueError):
        return False


def _claude_pm_record(stream, size, owner, project):
    while stream.tell() < size:
        record = host_events.read_record(stream, size - stream.tell(), source="parent")
        if record is None:
            return False
        row = record.row
        kind = row.get("type")
        if kind not in {"user", "assistant"} or not _claude_pm_row(row, owner, project):
            continue
        if kind == "user" and any(k in row for k in ("origin", "turnOrigin", "entrypoint", "userType")):
            if row.get("entrypoint") != "cli" or row.get("userType") != "external":
                continue
        return True
    return False


def _claude_cwd(row, root):
    raw = row.get("cwd")
    if not isinstance(raw, str) or not raw:
        return False
    root_text = str(root)
    if raw == root_text:
        return True
    path = Path(raw)
    if not path.is_absolute() or ".." in path.parts or str(path) != raw:
        return False
    if not path.is_relative_to(root):
        return False
    if root.exists():
        try:
            phys_root = root.resolve(strict=True)
            if path.exists():
                return path.resolve(strict=True).is_relative_to(phys_root)
            for ancestor in path.parents:
                if ancestor.exists():
                    return ancestor.resolve(strict=True).is_relative_to(phys_root)
        except OSError:
            return False
    return True


def _claude_pm_row(row, owner, root):
    return (row.get("sessionId") == owner and _claude_cwd(row, root)
            and row.get("isSidechain") is False and not row.get("agentId")
            and isinstance(row.get("message"), dict)
            and row["message"].get("role") == row.get("type"))


def _claude_main(row, owner, root):
    return bool(row.get("uuid")) and _claude_pm_row(row, owner, root)


_CLAUDE_HUMAN_PROMPT_SOURCES = ("typed", "suggestion_accepted")
_OWN_NOTE_CONTINUATION = (
    "[Your previous response had no visible output. "
    "Please continue and produce a user-visible response.]"
)
_LOCAL_COMMAND_RE = re.compile(
    r"<command-name>/[\w.-]+(?::[\w.-]+)*</command-name>\s*"
    r"<command-message>[^<>]*</command-message>\s*"
    r"<command-args>[^<>]*</command-args>",
    re.DOTALL,
)
_SLASH_SKILL_RE = re.compile(
    r"<command-message>[^<>]+</command-message>\s*"
    r"<command-name>/(?P<name>[\w.-]+(?::[\w.-]+)*)</command-name>"
    r"(?:\s*<command-args>(?P<args>.*?)</command-args>)?",
    re.DOTALL,
)


def _claude_human_source(row, content):
    # Accept new provenance only as a complete, consistent native tuple.
    expected = dict(origin={"kind": "human"}, turnOrigin="human",
                    entrypoint="cli", userType="external")
    if (not any(key in row for key in ("origin", "turnOrigin", "promptSource", "rowSource"))
            and row.get("entrypoint") == "cli" and row.get("userType") == "external"):
        return isinstance(content, str)
    if any(key in row for key in (*expected, "promptSource")):
        source = row.get("promptSource")
        return (isinstance(content, str)
                and source in _CLAUDE_HUMAN_PROMPT_SOURCES
                and (source != "suggestion_accepted" or row.get("acceptedSuggestion", True) is True)
                and all(row.get(k) == v for k, v in expected.items()))
    return True  # Preserve native records predating provenance fields.


def _local_command_caveat(row, owner, root, content):
    return (isinstance(content, str)
            and content.startswith("<local-command-caveat>")
            and content.endswith("</local-command-caveat>")
            and _claude_main(row, owner, root) and _skill_cli_record(row, owner)
            and row.get("isMeta") is True and not row.get("turnCompanion")
            and row.get("rowSource") == "harness"
            and isinstance(row.get("promptId"), str) and bool(row["promptId"])
            and "sourceToolUseID" not in row and "sourceToolAssistantUUID" not in row)


def _local_command_invocation(row, owner, root, content, caveat):
    return (bool(caveat) and isinstance(content, str)
            and _LOCAL_COMMAND_RE.fullmatch(content.strip()) is not None
            and _claude_main(row, owner, root) and _skill_cli_record(row, owner)
            and not row.get("isMeta") and not row.get("turnCompanion")
            and row.get("rowSource") == "local"
            and row.get("parentUuid") == caveat[0] and row.get("promptId") == caveat[1]
            and "sourceToolUseID" not in row and "sourceToolAssistantUUID" not in row)


def _local_command_stdout(row, owner, root, content, cmd_out):
    return (bool(cmd_out) and isinstance(content, str)
            and content.startswith("<local-command-stdout>")
            and content.endswith("</local-command-stdout>")
            and _claude_main(row, owner, root) and _skill_cli_record(row, owner)
            and not row.get("isMeta") and not row.get("turnCompanion")
            and row.get("parentUuid") == cmd_out[0] and row.get("promptId") == cmd_out[1]
            and "sourceToolUseID" not in row and "sourceToolAssistantUUID" not in row)


def _slash_skill_invocation(row, owner, root, content):
    if (not isinstance(content, str) or not _claude_main(row, owner, root)
            or row.get("isMeta") or row.get("turnCompanion")
            or row.get("sourceToolUseID") or row.get("isCompactSummary")
            or any(row.get(k) for k in ("sourceToolAssistantUUID", "source", "isSynthetic",
                                        "sender", "agent_id", "is_meta"))
            or row.get("origin") != {"kind": "human"} or row.get("turnOrigin") != "human"
            or row.get("entrypoint") != "cli" or row.get("userType") != "external"
            or ("promptSource" in row and row.get("promptSource") not in _CLAUDE_HUMAN_PROMPT_SOURCES)
            or not _uuid(row.get("promptId")) or row.get("promptId") != row.get("turnPromptId")
            or not _turn_position(row.get("turnPosition"))):
        return None
    match = _SLASH_SKILL_RE.fullmatch(content.strip())
    if not match:
        return None
    return match.group("name"), (match.group("args") or "").strip()


def _slash_skill_companion(row, owner, root, content, slash):
    if not slash or not _claude_main(row, owner, root) or not _skill_cli_record(row, owner):
        return False
    slash_uuid, slash_prompt, skill = slash
    if (row.get("isMeta") is not True or row.get("turnCompanion") is not True
            or row.get("rowSource") != "local"
            or row.get("parentUuid") != slash_uuid or row.get("promptId") != slash_prompt
            or "sourceToolUseID" in row or "sourceToolAssistantUUID" in row):
        return False
    if isinstance(content, str):
        return content == f"Skill /{skill} is already loaded above; instructions unchanged."
    return (isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict)
            and content[0].get("type") == "text" and isinstance(content[0].get("text"), str)
            and content[0]["text"].startswith("Base directory for this skill: "))


def _own_note_continuation(row, owner, root, content, active_prompt):
    return (bool(active_prompt) and isinstance(content, str)
            and content == _OWN_NOTE_CONTINUATION
            and _claude_main(row, owner, root) and _skill_cli_record(row, owner)
            and row.get("isMeta") is True and row.get("turnCompanion") is True
            and row.get("ownNote") is True
            and row.get("promptId") == active_prompt
            and "sourceToolUseID" not in row and "sourceToolAssistantUUID" not in row)


def _skill_cli_record(row, owner):
    return (isinstance(row.get("uuid"), str) and bool(row["uuid"])
            and row.get("session_id", owner) == owner
            and "is_meta" not in row
            and ("promptId" not in row or (isinstance(row["promptId"], str) and bool(row["promptId"])))
            and row.get("entrypoint") == "cli" and row.get("userType") == "external"
            and not any(k in row for k in ("origin", "turnOrigin", "promptSource", "source", "sender",
                                            "agent_id", "isSynthetic", "isCompactSummary")))


class _SkillResponse:
    """A Claude response may span several assistant rows. Link by IDs, not adjacency."""

    def __init__(self):
        self.calls = {}
        self.clear()

    def clear(self):
        self.message = None
        self.calls.clear()

    def assistant(self, row, owner):
        message = row["message"]
        mid = message.get("id")
        if not isinstance(mid, str) or not mid or mid != self.message:
            self.calls.clear()
        self.message = mid
        blocks = message.get("content")
        if not isinstance(blocks, list):
            return
        for block in blocks:
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            key = block.get("id")
            if not isinstance(key, str) or not key:
                continue
            if key in self.calls or block.get("name") != "Skill":
                self.calls[key] = None
                continue
            args = block.get("input")
            skill = args.get("skill") if isinstance(args, dict) and _skill_cli_record(row, owner) else None
            self.calls[key] = row["uuid"], skill, row.get("promptId")

    def result(self, row, owner, block):
        key = block.get("tool_use_id")
        call = self.calls.get(key) if isinstance(key, str) else None
        if call:
            self.calls[key] = None
        if (not call or block.get("is_error", False) is not False
                or row.get("parentUuid") != call[0] or row.get("sourceToolAssistantUUID") != call[0]
                or call[2] not in (None, row.get("promptId"))):
            return None
        name = call[1] if (_skill_cli_record(row, owner)
                           and block.get("content") == f"Launching skill: {call[1]}") else None
        return row["uuid"], key, name, row.get("promptId")


def _cached_skill_notice(row, owner, root, content, result):
    """Claude CLI can replace a Skill body with a linked, literal cache notice."""
    if not result or not isinstance(content, str) or not _claude_main(row, owner, root):
        return False
    result_id, tool_id, skill, prompt_id = result
    return (isinstance(skill, str) and re.fullmatch(r"[\w.-]+(?::[\w.-]+)*", skill, re.ASCII)
            and isinstance(prompt_id, str) and prompt_id and row.get("promptId") == prompt_id
            and row.get("isMeta") is True and row.get("turnCompanion") is True
            and row.get("parentUuid") == result_id and row.get("sourceToolUseID") == tool_id
            and _skill_cli_record(row, owner) and "sourceToolAssistantUUID" not in row
            and content == f"Skill /{skill} is already loaded above; instructions unchanged.")


_COMPACT_LIMIT = 4096  # Bound both one turn's chain and the set of original prompt IDs.


def _uuid(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", value) is not None


def _turn_position(value):
    return (isinstance(value, dict) and set(value) == {"turnIndex", "promptIndex"}
            and all(type(v) is int and v >= 0 for v in value.values()))


def _compact_node(row, owner, root):
    return (_uuid(row.get("uuid")) and row.get("sessionId") == row.get("session_id", owner) == owner
            and _claude_cwd(row, root) and row.get("isSidechain") is False
            and row.get("entrypoint") == "cli" and row.get("userType") == "external"
            and not any(k in row for k in ("agentId", "agent_id", "sender", "source", "isSynthetic", "is_meta")))


@dataclass
class _ClaudeTurn:
    """One typed turn's native parent chain. Never retain transcripts or search earlier turns."""
    human: str
    prompt: str
    position: dict
    nodes: dict
    anchor: str | None = None
    pending_tools: dict = field(default_factory=dict)

    @classmethod
    def start(cls, row, owner, root):
        # Called only after the complete human provenance check.
        prompt, position = row.get("promptId"), row.get("turnPosition")
        if (_compact_node(row, owner, root)
                and row.get("promptSource") in _CLAUDE_HUMAN_PROMPT_SOURCES
                and _uuid(prompt) and prompt == row.get("turnPromptId")
                and _turn_position(position)):
            return cls(row["uuid"], prompt, position, {row["uuid"]: "user"})

    def boundary(self, row, parent):
        meta = row.get("compactMetadata")
        if (self.anchor or row.get("subtype") != "compact_boundary" or row.get("parentUuid", False) is not None
                or row.get("logicalParentUuid") != parent or not isinstance(meta, dict) or meta.get("trigger") != "auto"):
            return False
        segment, preserved = meta.get("preservedSegment"), meta.get("preservedMessages")
        if not isinstance(segment, dict) or not isinstance(preserved, dict):
            return False
        head, anchor = segment.get("headUuid"), segment.get("anchorUuid")
        if (not _uuid(head) or self.nodes.get(head) != "assistant" or segment.get("tailUuid") != parent
                or not _uuid(anchor) or anchor in self.nodes or anchor != preserved.get("anchorUuid")):
            return False
        # Progress records may also occur in allUuids. The actual retained
        # messages must match the observed suffix of the current turn.
        messages = [key for key, kind in self.nodes.items() if kind in ("assistant", "user")]
        kept = messages[messages.index(head):]
        all_ids = preserved.get("allUuids")
        if (kept[-1] != parent or preserved.get("uuids") != kept
                or not isinstance(all_ids, list) or not 1 <= len(all_ids) <= _COMPACT_LIMIT
                or not all(map(_uuid, all_ids)) or len(set(all_ids)) != len(all_ids)
                or all_ids[0] != head or all_ids[-1] != parent or anchor in all_ids or row["uuid"] in all_ids
                or [key for key in all_ids if key in self.nodes] != kept):
            return False
        self.anchor = anchor
        return True

    def advance(self, row, owner, root):
        kind = row.get("type")
        if kind not in ("assistant", "user", "attachment", "system"):
            return self.anchor is None
        if (len(self.nodes) >= _COMPACT_LIMIT or not _compact_node(row, owner, root) or row["uuid"] in self.nodes
                or row.get("promptId", self.prompt) != self.prompt or row.get("turnPromptId", self.prompt) != self.prompt
                or any(k in row for k in ("origin", "turnOrigin", "promptSource", "isCompactSummary",
                                          "isVisibleInTranscriptOnly", "summarizedTurnPromptUuids"))
                or kind != "user" and any(k in row for k in ("isMeta", "turnCompanion", "sourceToolUseID",
                                                              "sourceToolAssistantUUID"))):
            return False
        parent = next(reversed(self.nodes))
        blocks = row["message"].get("content") if _claude_main(row, owner, root) else None
        block = blocks[0] if isinstance(blocks, list) and len(blocks) == 1 and isinstance(blocks[0], dict) else {}
        if self.anchor:
            if kind != "attachment" or row.get("parentUuid") != parent:
                return False
            attachment = row.get("attachment")
            if (not isinstance(attachment, dict) or not isinstance(attachment.get("type"), str)
                    or not attachment["type"] or "message" in row):
                return False
            self.nodes[row["uuid"]] = kind
            return True
        if kind == "system":
            if self.pending_tools or not self.boundary(row, parent):
                return False
        elif kind == "attachment":
            attachment = row.get("attachment")
            if (self.pending_tools or row.get("parentUuid") != parent
                    or not isinstance(attachment, dict) or not isinstance(attachment.get("type"), str)
                    or not attachment["type"] or "message" in row):
                return False
        elif kind == "assistant":
            if row.get("parentUuid") != parent:
                return False
            if self.pending_tools and self.nodes[parent] != "assistant":
                return False
            if not isinstance(blocks, list) or not blocks or not all(isinstance(item, dict) for item in blocks):
                return False
            tool_blocks = [item for item in blocks if item.get("type") == "tool_use"]
            other_types = {item.get("type") for item in blocks if item.get("type") != "tool_use"}
            if not other_types.issubset({"thinking", "redacted_thinking"}):
                return False
            if not tool_blocks and self.pending_tools:
                return False
            for item in tool_blocks:
                tool = item.get("id")
                if not isinstance(tool, str) or not 1 <= len(tool) <= 512 or tool in self.pending_tools:
                    return False
                self.pending_tools[tool] = row["uuid"]
        elif kind == "user":
            if row.get("promptId") != self.prompt or not _claude_main(row, owner, root):
                return False
            if block.get("type") == "tool_result":
                tool_id = block.get("tool_use_id")
                expected_asst = self.pending_tools.get(tool_id) if isinstance(tool_id, str) else None
                if (not expected_asst or row.get("sourceToolAssistantUUID") != expected_asst
                        or row.get("parentUuid") not in (expected_asst, parent)):
                    return False
                del self.pending_tools[tool_id]
            elif (not self.pending_tools and row.get("parentUuid") == parent
                  and row.get("turnCompanion") is True):
                pass
            else:
                return False
        self.nodes[row["uuid"]] = kind
        return True

    def summary(self, row, owner, root):
        return (self.anchor is not None and row.get("type") == "user" and row.get("uuid") == self.anchor
                and self.anchor not in self.nodes and row.get("parentUuid") == next(reversed(self.nodes))
                and _compact_node(row, owner, root) and _claude_main(row, owner, root)
                and row.get("isCompactSummary") is True and row.get("isVisibleInTranscriptOnly") is True
                and row.get("summarizedTurnPromptUuids") == [self.human]
                and row.get("promptId") == row.get("turnPromptId") == self.prompt
                and row.get("turnOrigin") == "human" and _turn_position(row.get("turnPosition"))
                and row["turnPosition"] == self.position
                and not any(k in row for k in ("origin", "promptSource", "isMeta", "turnCompanion",
                                                "sourceToolUseID", "sourceToolAssistantUUID"))
                and isinstance(row["message"].get("content"), str) and bool(row["message"]["content"]))


@dataclass(frozen=True)
class _InputSegment:
    first: datetime | None
    last: datetime | None
    current: str
    previous: str | None
    latest: str | Answer | None
    timestamp: str | None
    synchronous: bool
    prior_text: str | None
    inputs: list
    displayed_questions: tuple


def _input_segment(root, host, owner, path, stamp, identities):
    # 每段独立解析，回合、镜像和消息内容绝不从另一段补足。
    latest = turn = previous = timestamp = mirror = None
    prior_text = last_text = None
    chain = current = seed = _digest([owner, str(path), stamp[0]])
    first = last = None
    ordered = True
    inputs = []
    pending_displays = set()
    preceding_displays = ()
    questions = CodexQuestions(owner, identities)
    claude_questions = ClaudeQuestions(owner, identities)

    def boundary(row, identity=None):
        nonlocal first, last, ordered
        if identity:
            key = (row["payload"]["type"], identity)
            if not isinstance(identity, str) or key in identities:
                raise TaskGraphError("ambiguous native PM event identity")
            identities.add(key)
        try:
            moment = datetime.fromisoformat(row.get("timestamp"))
            if moment.utcoffset() is None or last and moment < last:
                ordered = False
            first = first or moment
            last = moment
        except (TypeError, ValueError, OverflowError):
            ordered = False

    def user_event(number, row):
        nonlocal current, previous, timestamp, chain, preceding_displays
        preceding_displays = tuple(sorted(pending_displays))
        pending_displays.clear()
        skills.clear()
        timestamp = row.get("timestamp")
        # 只记用户事件序列。工具输出、助手答复或重复读取不产生新的批准。
        previous, current = current, _digest([chain, number, row])
        chain = current
        inputs.append([current, None])

    def codex_input(number, row, kind):
        nonlocal mirror, prior_text, last_text
        questions.pending = None
        # 同一回合可同时记录 UserMessage 和兼容事件 user_message。仅相邻、已独立
        # 验证、原文完全一致的异构对复用首条事件身份，迟到的副本不能再消费一次。
        if turn and latest and mirror and mirror[0] != kind and mirror[1] == latest:
            mirror = None
            return
        user_event(number, row)
        prior_text, last_text = last_text, latest if isinstance(latest, str) else None
        inputs[-1][1] = latest
        mirror = (kind, latest) if turn and isinstance(latest, str) else None

    skills = _SkillResponse()
    skill_result = compact = None
    slash_skill = local_caveat = local_cmd = active_prompt = None
    human_ids = set()

    def observe(number, row):
        nonlocal latest, turn, mirror, skill_result, chain, compact, prior_text, last_text
        nonlocal slash_skill, local_caveat, local_cmd, active_prompt
        if compact:
            if compact.summary(row, owner, root):
                # Older versions hashed this row. Retain that historical prefix
                # without changing the original human decision or consumption key.
                chain = _digest([chain, number, row])
                compact.nodes[row["uuid"]] = "user"
                compact.anchor = None
                skills.clear()
                skill_result = None
                return
            if not compact.advance(row, owner, root):
                if compact.anchor:
                    latest = None
                compact = None
        if host == "codex":
            if number == 0:
                _pm_metadata(row, owner, root)
            elif row.get("type") == "session_meta":
                raise TaskGraphError("ambiguous PM identity")
            item = row.get("payload")
            if row.get("type") != "event_msg" or not isinstance(item, dict):
                if row.get("type") == "response_item" and isinstance(item, dict) and item.get("role") != "user":
                    mirror = None
                    if (turn and item.get("type") == "message" and item.get("role") == "assistant"
                            and item.get("turn_id", turn) == turn and item.get("thread_id", owner) == owner
                            and not any(obj.get(k) for obj in (row, item) for k in (
                                "source", "sender", "agent_id", "origin", "is_meta"))
                            and item.get("phase", "final_answer") == "final_answer"):
                        content = item.get("content")
                        if (isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict)
                                and content[0].get("type") == "output_text" and isinstance(content[0].get("text"), str)):
                            pending_displays.add(_digest(content[0]["text"]))
                    answer = questions.observe(row, item, turn)
                    if answer is not None:
                        boundary(row)
                        last_text = None
                        latest = answer
                        user_event(number, dict(row, native_question_digest=answer.question))
                        inputs[-1][1] = answer
                return
            kind = item.get("type")
            if kind not in ("user_message", "item_started", "item_completed"):
                mirror = None
            if kind == "task_started":
                questions.pending = None
                turn = item.get("turn_id")
                boundary(row, turn)
                latest = None
            elif kind == "user_message":
                boundary(row)
                latest = None
                if (item.get("thread_id", owner) == owner and not item.get("images")
                        and item.get("turn_id", turn) == turn
                        and not any(item.get(k) or row.get(k) for k in ("source", "sender", "agent_id", "origin", "is_meta"))
                        and not item.get("local_images") and not item.get("text_elements")):
                    latest = item.get("message")
                codex_input(number, row, kind)
            elif kind in ("item_started", "item_completed") and isinstance(item.get("item"), dict):
                user = item["item"]
                if user.get("type") != "UserMessage":
                    mirror = None
                    return
                boundary(row, user.get("id") if kind == "item_completed" else None)
                latest = None
                content = user.get("content")
                if (kind == "item_completed" and item.get("thread_id") == owner and user.get("id")
                        and not any(obj.get(k) for obj in (row, item, user) for k in ("source", "sender", "agent_id", "origin", "is_meta"))
                        and item.get("turn_id") and item["turn_id"] == turn
                        and isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict)
                        and content[0].get("type") == "text" and not content[0].get("text_elements")):
                    latest = content[0].get("text")
                if kind == "item_completed":
                    codex_input(number, row, kind)
        elif row.get("type") == "assistant":
            skill_result = slash_skill = local_caveat = local_cmd = None
            if _claude_main(row, owner, root):
                claude_questions.observe_assistant(row, True)
                skills.assistant(row, owner)
                blocks = row["message"].get("content")
                if (not any(row.get(k) for k in ("source", "sender", "agentId", "agent_id", "isSynthetic", "isMeta"))
                        and isinstance(blocks, list) and len(blocks) == 1 and isinstance(blocks[0], dict)
                        and blocks[0].get("type") == "text" and isinstance(blocks[0].get("text"), str)):
                    pending_displays.add(_digest(blocks[0]["text"]))
            else:
                skills.clear()
        elif row.get("type") == "user":
            message = row.get("message", {})
            content = message.get("content")
            result = skill_result
            slash, caveat, cmd_out = slash_skill, local_caveat, local_cmd
            skill_result = slash_skill = local_caveat = local_cmd = None
            if row.get("isCompactSummary") or row.get("isVisibleInTranscriptOnly") or "summarizedTurnPromptUuids" in row:
                claude_questions.clear()
                last_text = None
                user_event(number, row)
                latest = compact = active_prompt = None
                return
            if _cached_skill_notice(row, owner, root, content, result):
                # Older releases hashed this notice. Preserve subsequent proposal
                # anchors without making a notice a new decision or consumption key.
                chain = _digest([chain, number, row])
                return
            if _local_command_caveat(row, owner, root, content):
                local_caveat = (row["uuid"], row["promptId"])
                return
            if _local_command_invocation(row, owner, root, content, caveat):
                local_cmd = (row["uuid"], row["promptId"])
                return
            if _local_command_stdout(row, owner, root, content, cmd_out):
                return
            if _slash_skill_companion(row, owner, root, content, slash):
                return
            if _own_note_continuation(row, owner, root, content, active_prompt):
                return
            # Claude appends a tool's Skill body as a companion user record. Only
            # the linked call → result → companion chain is transparent to consent.
            valid_main = _claude_main(row, owner, root)
            if (valid_main and isinstance(content, list) and len(content) == 1
                    and isinstance(content[0], dict)):
                block = content[0]
                if block.get("type") == "tool_result":
                    skill_result = skills.result(row, owner, block)
                if (result and row.get("isMeta") is True and row.get("turnCompanion") is True
                        and (row.get("parentUuid"), row.get("sourceToolUseID")) == result[:2]
                        and row.get("promptId") == result[3]
                        and block.get("type") == "text" and isinstance(block.get("text"), str)
                        and block["text"].startswith("Base directory for this skill: ")):
                    return
            answer = claude_questions.observe_user(row, valid_main)
            if answer is not None:
                last_text = None
                latest = answer
                compact = active_prompt = None
                user_event(number, dict(row, native_question_digest=answer.question))
                inputs[-1][1] = answer
                return
            if isinstance(content, list) and content and all(
                    isinstance(item, dict) and item.get("type") == "tool_result" for item in content):
                return
            claude_questions.clear()
            invoked = _slash_skill_invocation(row, owner, root, content)
            if invoked is not None:
                skill_name, skill_args = invoked
                slash_skill = (row["uuid"], row["promptId"], skill_name)
                if not skill_args:
                    if latest:
                        active_prompt = row["promptId"]
                    return
                user_event(number, row)
                prior_text, last_text = last_text, skill_args
                latest, compact, active_prompt = skill_args, None, row["promptId"]
                inputs[-1][1] = latest
                return
            user_event(number, row)
            prior_text, last_text = last_text, None
            latest = compact = active_prompt = None
            if (_claude_main(row, owner, root)
                    and not row.get("isMeta") and not row.get("turnCompanion")
                    and not row.get("sourceToolUseID") and not row.get("isCompactSummary")
                    and not any(row.get(k) for k in ("sourceToolAssistantUUID", "source", "rowSource",
                                                     "isSynthetic", "sender", "agent_id", "is_meta"))
                    and _claude_human_source(row, content)):
                if (isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict)
                        and content[0].get("type") == "text"):
                    content = content[0].get("text")
                latest = content if isinstance(content, str) else None
                if latest:
                    active_prompt = row.get("promptId") if _uuid(row.get("promptId")) else None
                    compact = _ClaudeTurn.start(row, owner, root)
                    if compact:
                        if compact.human in human_ids:
                            latest = compact = active_prompt = None
                        elif len(human_ids) >= _COMPACT_LIMIT:
                            compact = None
                        else:
                            human_ids.add(compact.human)
                last_text = latest
                inputs[-1][1] = latest

    host_events._native_events(path, observe, source="child" if host == "codex" else "parent")
    if compact and compact.anchor:
        latest = None  # Incomplete compact chain, await the linked summary.
    with open_file(path) as stream:
        if stream is None or not stamp[1]:
            raise TaskGraphError("missing current native PM session")
        stream.seek(-1, 2)
        if stream.read() != b"\n" or _stamp(path.lstat()) != stamp:
            raise TaskGraphError("await a stable PM user event")
    if previous is None and first is None and ordered:
        return None
    synchronous = claude_questions.synchronous if host == "claude" else questions.synchronous
    return _InputSegment(first if ordered else None, last, current,
                         previous if previous != seed else None, latest, timestamp, synchronous, prior_text, inputs, preceding_displays)


_input_materials = ContextVar("native_input_verification", default=None)


@contextmanager
def input_read_scope():
    # 同一受管操作中提案、授权重试只复用本次完整核验过的原生输入。
    # 不跨操作、不跨 PM，也不把当前输入视为后续的执行回执。
    token = _input_materials.set({})
    try:
        yield
    finally:
        _input_materials.reset(token)


def latest_input(root, host, owner):
    """核验当前原生人类输入或弹窗选择，保留原生顺序指纹及选择原件。"""
    paths = _pm_paths(host, owner)
    stamps = {path: _stamp(path.lstat()) for path in paths}
    materials = _input_materials.get()
    cache_key = str(root), host, owner
    if materials is not None and cache_key in materials:
        cached_paths, cached_stamps, result = materials[cache_key]
        if paths != cached_paths or stamps != cached_stamps:
            raise TaskGraphError("native PM input changed during verification")
        return deepcopy(result)
    identities = set()
    segments = [segment for path in paths
                if (segment := _input_segment(root, host, owner, path, stamps[path], identities))]
    if paths != _pm_paths(host, owner) or any(_stamp(p.lstat()) != stamps[p] for p in paths):
        raise TaskGraphError("await stable native PM segments")
    # 只有实际含输入或新回合的多段需要跨段排序。日志名、mtime、目录枚举顺序
    # 均不能证明先后。时间范围重叠、缺时区或逆序时不推断用户意图。
    if len(segments) > 1:
        if any(s.first is None for s in segments):
            raise TaskGraphError("ambiguous native PM event order")
        segments.sort(key=lambda s: s.first)
        if any(a.last >= b.first for a, b in zip(segments, segments[1:])):
            raise TaskGraphError("ambiguous native PM event order")
    current = None
    previous = None
    history = []
    input_history = []
    for segment in segments:
        # 保持单段回执兼容。新段第一条输入直接承接上段尾，随后只拼接各段
        # 的事件链摘要，任何历史输入或原件节点变化都会使旧锚点失效。
        for key, value in segment.inputs:
            fingerprint = key if current is None else _digest([current, key])
            history.append(fingerprint)
            input_history.append((fingerprint, value))
        previous = segment.previous
        if current is not None:
            previous = _digest([current, previous]) if previous else current
        current = segment.current if current is None else _digest([current, segment.current])
    prior_anchors = tuple(history[:-1])
    latest = segments[-1].latest if segments else None
    result = latest, dict(current=current, previous=previous, timestamp=segments[-1].timestamp if segments else None,
                          prior_anchors=prior_anchors, input_history=input_history)
    if segments and segments[-1].displayed_questions:
        result[1]["displayed_questions"] = segments[-1].displayed_questions
    if materials is not None:
        materials[cache_key] = paths, stamps, deepcopy(result)
    return result
