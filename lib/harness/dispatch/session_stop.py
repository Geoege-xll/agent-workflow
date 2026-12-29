"""Read one parent session at Stop without importing the workflow or waiting for writers."""
import os
from pathlib import Path
import sys
from uuid import UUID

from lib.harness.dispatch import session_storage
from lib.hosts import factory
from lib.runtime import record_io
from lib.runtime.platform_fs import user_storage_root


def stop_diagnostics(root, pm):
    """Bounded to this session. No QA replay, writes or lease recovery from Stop."""
    with session_storage.plan(user_storage_root(), root, pm, package=factory.ROOT,
                              write=False, observe=True) as (state, _):
        return frozenset(t["id"] for t in state["tasks"].values()
                         if t["status"] not in {"closed", "cancelled", "consulted", "reverified"})


def check_pm_stop(host):
    """A single bounded native Stop read. Never emit reminders or change session state."""
    try:
        event = record_io.decode(sys.stdin.buffer.read1(65536))
        if (not isinstance(event, dict) or event.get("hook_event_name") != "Stop"
                or event.get("stop_hook_active") is not False or event.get("agent_id") is not None
                or event.get("agent_transcript_path") is not None
                or event.get("agent_type") not in ((None, "xy-workflow:pm") if host == "claude" else (None,))):
            return frozenset()
        session = event["session_id"]
        native = "CODEX_THREAD_ID" if host == "codex" else "CLAUDE_CODE_SESSION_ID"
        if (not isinstance(session, str) or str(UUID(session)) != session
                or os.environ.get(native, session) != session):
            return frozenset()
        cwd = Path.cwd()
        root = Path(os.environ.get("CLAUDE_PROJECT_DIR", str(cwd))) if host == "claude" else cwd
        if (str(cwd) != event["cwd"] or not cwd.is_relative_to(root)
                or root.resolve(strict=True) != root or factory.packaged_host(expected=host) != host):
            return frozenset()
        return stop_diagnostics(root, host + ":" + session)
    except (ValueError, KeyError, AttributeError, TypeError, RecursionError, OSError, RuntimeError):
        return frozenset({"state_unavailable"})
