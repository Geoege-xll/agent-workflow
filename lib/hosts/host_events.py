"""Read and verify native parent and child events."""

import hashlib
import os
from pathlib import Path
import pwd
import re
import stat
import sys
from typing import Any
import unicodedata

from lib.delivery.codex_rollout import MAX_RECORD, read_record
from lib.runtime.contracts import Fault, TaskGraphError
from lib.runtime.safe_text import open_file


SESSION_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z")
CODEX_THREAD_ID = r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}"
ROLLOUT = re.compile(
    rf"\d{{4}}/\d{{2}}/\d{{2}}/rollout-[\w:-]+-(?P<thread>{CODEX_THREAD_ID})(?:_{CODEX_THREAD_ID})?\.jsonl",
    re.ASCII,
)
HOSTS = frozenset({"codex", "claude", "antigravity"})
MAX_AGENT_ID_LENGTH = 256


class NativeResultPending(TaskGraphError):
    """The current native run has not published usable terminal evidence yet."""

    def __init__(self, message):
        super().__init__(message, code=Fault.PENDING)


def validate_reference(value: Any, label: str = "agent_ref") -> dict[str, str]:
    """Validate bounded native host + agent_id reference without normalizing identity."""
    if not isinstance(value, dict) or set(value) != {"host", "agent_id"}:
        raise TaskGraphError(f"{label} must contain exactly host and agent_id")
    host, agent_id = value["host"], value["agent_id"]
    if host not in HOSTS:
        raise TaskGraphError(f"{label}.host must be codex, claude or antigravity")
    if (not isinstance(agent_id, str) or not 1 <= len(agent_id) <= MAX_AGENT_ID_LENGTH
            or any(char.isspace() or unicodedata.category(char).startswith("C") for char in agent_id)):
        raise TaskGraphError(f"{label}.agent_id must be 1..256 characters without whitespace or controls")
    return value


def _codex_sessions() -> Path:
    return Path(pwd.getpwuid(os.getuid()).pw_dir) / ".codex" / "sessions"


def codex_rollout_thread(path: Path, *, recovery: bool = False) -> str | None:
    """Return the logical UUID of an original dated rollout path, or None if unrecognized."""
    home = _codex_sessions()
    if recovery and path.parent == home.parent / "archived_sessions":
        match = ROLLOUT.fullmatch("0000/00/00/" + path.name)
        return match["thread"] if match else None
    if not path.is_relative_to(home):
        raise TaskGraphError("supply the original Codex rollout in the system account session store")
    match = ROLLOUT.fullmatch(path.relative_to(home).as_posix())
    return match["thread"] if match else None


def codex_session_metadata(data: dict, thread: str, workspace: Path | str) -> dict | None:
    """Return first-row metadata only when it matches the expected logical thread and workspace."""
    payload = data.get("payload")
    if (data.get("type") == "session_meta" and isinstance(payload, dict)
            and payload.get("id") == thread and payload.get("cwd") == str(workspace)):
        return payload
    return None


def _claude_projects(*, require_data=True):
    default = Path(pwd.getpwuid(os.getuid()).pw_dir) / ".claude"
    raw = os.environ.get("CLAUDE_CONFIG_DIR")
    if not raw or raw == str(default):
        return default / "projects"
    from plugins.runtime_store import plugin_data_root
    config = Path(raw)
    try:
        data = plugin_data_root("claude")
        if (not config.is_absolute() or str(config) != raw or config.resolve(strict=True) != config
                or data.parent != config / "plugins/data"
                or (require_data or os.path.lexists(data)) and not data.is_dir()):
            raise TaskGraphError("Claude config does not match native plugin data")
        for directory in (config, config / "projects"):
            info = directory.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
                raise TaskGraphError("unsafe Claude configuration or projects directory")
    except (OSError, RuntimeError) as exc:
        raise TaskGraphError("cannot verify isolated Claude configuration") from exc
    return config / "projects"


def _native_events(path, project, *, source="parent", limit=2):
    child = source == "child"
    with open_file(path) as stream:
        if stream is None:
            raise NativeResultPending(f"await the original native {source} log")
        before = os.fstat(stream.fileno())
        if before.st_uid != os.getuid() or stat.S_IMODE(before.st_mode) & 0o022:
            raise TaskGraphError(f"native {source} log is writable by other accounts or not owned by current user")
        matches = []
        number = 0
        while (offset := stream.tell()) < before.st_size:
            record = read_record(stream, before.st_size - offset, source=source,
                                 limit=MAX_RECORD, compact=True)
            if record is None:
                if source == "child":
                    raise NativeResultPending("Codex startup rollout is still being written")
                break
            if (event := project(number, record.row)) is not None:
                matches.append((offset, record.size, record.sha256, event))
                if len(matches) > limit:
                    raise TaskGraphError("native creation evidence is ambiguous for this claim and call")
            number += 1
        current = path.lstat()
        if (current.st_dev, current.st_ino) != (before.st_dev, before.st_ino) or current.st_size < before.st_size:
            raise NativeResultPending(f"native {source} log changed during observation")
        if (current.st_size, current.st_mtime_ns, current.st_ctime_ns) != (
                before.st_size, before.st_mtime_ns, before.st_ctime_ns):
            if child:
                raise NativeResultPending("Codex startup rollout changed during observation")
            for offset, length, sha, _ in matches:
                if _range_digest(stream, offset, length) != sha:
                    raise NativeResultPending("native creation evidence changed during observation")
    return [event for _, _, _, event in matches]


def _range_digest(stream, offset, length):
    digest = hashlib.sha256()
    while length:
        block = os.pread(stream.fileno(), min(length, 65536), offset)
        if not block:
            return None
        offset += len(block)
        length -= len(block)
        digest.update(block)
    return digest.hexdigest()


def _child_rollouts(thread):
    return [item for item in _codex_sessions().glob(f"*/*/*/rollout-*-{thread}*.jsonl")
            if codex_rollout_thread(item) == thread]


def stop_rollouts(thread):
    """Include official archived segments only when checking termination."""
    if not SESSION_UUID.fullmatch(thread):
        raise TaskGraphError("expected native session UUID")
    archive = _codex_sessions().parent / "archived_sessions"
    return sorted(_child_rollouts(thread)) + sorted(
        path for path in archive.glob(f"rollout-*-{thread}*.jsonl")
        if codex_rollout_thread(path, recovery=True) == thread)


def _prepared_parent(host, owner, *, require_data=True):
    """Locate the unique PM session log; callers still verify host, project and events."""
    if not SESSION_UUID.fullmatch(owner):
        raise TaskGraphError("native lookup requires the original PM session UUID")
    paths = (_child_rollouts(owner) if host == "codex"
             else list(_claude_projects(require_data=require_data).glob(f"*/{owner}.jsonl")))
    if not paths:
        raise NativeResultPending("await the original PM log")
    if len(paths) != 1:
        raise TaskGraphError("ambiguous PM logs; supply the original parent log and its call ID")
    return paths[0]


native = sys.modules[__name__]
