"""Route the native Claude PM session and gate the managed child's first tool use."""

from __future__ import annotations

import json
import os
import shlex
from pathlib import Path
import sys
from uuid import RFC_4122, UUID


PLUGIN = Path(__file__).resolve().parents[1]
MAX_EVENT_BYTES = 4 * 1024 * 1024
PM_AGENT = "xy-workflow:pm"


if __name__ == "__main__":
    ENTRY = PLUGIN
    sys.path.insert(0, str(ENTRY))
    try:
        from plugins.source_pack import run_hook
        run_hook("session_start.py")
    except (ImportError, OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError):
        if sys.argv[1:] == ["quiet-stop"]:
            raise SystemExit(0)
        # Ordinary tools still belong to the host when the plugin is unavailable.
        # SessionStart must visibly fail rather than imply a valid managed entry.
        try:
            event = json.loads(sys.stdin.buffer.read(MAX_EVENT_BYTES + 1))
        except (ValueError, RecursionError, OSError):
            event = {}
        if isinstance(event, dict) and event.get("hook_event_name") in ("PreToolUse", "UserPromptSubmit"):
            raise SystemExit(0)
        raise SystemExit("xy-workflow runtime unavailable. Check the trusted installation.")

# 仅父 Stop 进入静默分支，不消费子实例交付证据。
if __name__ == "__runtime_hook__" and sys.argv[1:] == ["quiet-stop"]:
    from lib.harness.dispatch.session_flow import check_pm_stop
    check_pm_stop("claude")
    raise SystemExit(0)


from lib.harness.dispatch.private_storage import physical_name
from lib.harness.dispatch.host_events import validate_reference
from lib.harness.task_graph.records import decode, digest
from lib.hosts.factory import packaged_host


WORKFLOW_SKILL = "xy-workflow:xy-workflow"
SOURCES = ("startup", "resume", "clear", "compact", "fork")
PROMPT_REMINDER = (
    f"xy-workflow PM reminder: answer ordinary discussion and read-only queries directly; "
    f"for concrete implementation, specialist assessment, or independent audit, invoke Skill {WORKFLOW_SKILL} "
    "first, use session-propose and session-authorize, delegate execution to the bound specialist Worker, "
    "and complete independent QA before reporting."
)


def _is_pm_main_session(event: dict) -> bool:
    if "agent_id" in event or "agent_transcript_path" in event:
        return False
    return event.get("agent_type") in (None, "", PM_AGENT)


def _pm_fallback_instructions() -> str:
    # When Claude stops applying plugin settings.json {"agent": "pm"}, inject the
    # packaged main-session PM rules via SessionStart so new sessions stay active.
    for candidate in (PLUGIN / "agents/pm.md", ENTRY / "agents/pm.md",
                      PLUGIN / "main-session-context.md", PLUGIN / "plugins/main-session-context.md"):
        if candidate.is_file():
            text = candidate.read_text(encoding="utf-8").strip()
            if text.startswith("---\n"):
                _, _, text = text[4:].partition("\n---\n")
            text = text.strip()
            if text:
                return "\n\n" + text
    return ""


def session_identity(event: dict) -> str:
    value = event.get("session_id")
    if isinstance(value, str):
        parsed = UUID(value)
        if parsed.variant == RFC_4122 and str(parsed) == value:
            return "claude:" + value
    raise ValueError("expected a native Claude session ID")


def absolute_path(value: object) -> Path:
    if not isinstance(value, str) or any(ord(char) < 32 for char in value):
        raise ValueError("expected an absolute native path")
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("expected an absolute native path")
    return path


def directory(value: object) -> Path:
    path = absolute_path(value).resolve(strict=True)
    if not path.is_dir():
        raise ValueError("expected a native directory")
    return physical_name(path, directory=True) if sys.platform == "darwin" else path


def package_identity() -> tuple[str, str]:
    packaged_host(ENTRY, expected="claude", resources=(
        "hooks/hooks.json", "hooks/session_start.py", "agents/pm.md", "skills/xy-workflow/SKILL.md",
        "lib/python_runtime.sh", "plugins/source_pack.py", "platforms/claude/references/pm-integration.md",
    ))
    manifest = decode((ENTRY / ".claude-plugin/plugin.json").read_bytes())
    return manifest["name"], manifest["version"]


def start_context(event: dict, project: Path, pm_id: str, name: str, version: str) -> str:
    from lib.harness.dispatch.harness_cli import session_command

    facts = {
        "pm_id": pm_id, "project_root": str(project), "plugin_root": str(ENTRY),
        "runtime_version": (PLUGIN / "product/PLUGIN_VERSION").read_text().strip(),
        "plugin_name": name, "plugin_version": version, "source": event["source"],
    }
    context = (
        "Current native Claude PM session and verified plugin source: " + json.dumps(facts) + ". "
        f"For specialist assessment, independent audit or delegated work, invoke Skill {WORKFLOW_SKILL} first. "
        "Keep plugin_root as the fixed PM source_pack.py entry for every request in this session. "
        "Verify the installed executable source before using its helpers. "
        "Keep discussion and status separate. Respect Claude permissions."
    )
    observe = session_command(ENTRY, "claude", pm_id, "session-view", session_project=project)
    context = context + (
        " Inspect only this PM plan on recovery with the read-only command:\n"
        f"{observe}\n"
        'Keep --session-data after read or write and --pm-id unchanged. Use session-propose with {"task":SPEC} and '
        "session-authorize for new work. Report native_fields and isolated_workspace honestly. "
        "For session writes replace read with write and session-view with the action followed by one "
        "single-quoted JSON argument, e.g. session-authorize '{\"id\":\"TASK\"}'. No heredoc or pipe. "
        "Before proposing, read Inception and dispatch in xy-workflow/references/runtime-records.md. "
        "Claude owns ordinary tool permissions, including Shell, remote queries, Skills and native tools. "
        "Use the fixed foreground Harness entry only for the business session protocol. "
        "For commissioned work, keep PM coordination and delegate implementation and independent QA. "
        "Use the selected named or injected role with the returned prompt and "
        "description marker, no tools before session-bind. Send the exact activation before the task. "
        "Check shared guards, independent QA "
        "and PM document sync. Never grant a general Bash prefix or adopt another PM's work."
    )
    if event.get("agent_type") != PM_AGENT:
        context += _pm_fallback_instructions()
    return context


def approval_context(event: dict, project: Path, pm_id: str) -> str | None:
    result = event.get("tool_response")
    if (not isinstance(result, dict) or result.get("isAgent") is not False
            or result.get("awaitingLeaderApproval", False) is not False
            or event.get("is_error", False) is not False):
        return None
    plan = result.get("plan")
    if not isinstance(plan, str) or not plan.strip():
        return None
    use_id = validate_reference({"host": "claude", "agent_id": event.get("tool_use_id")})["agent_id"]
    # 只投影当前原生工具回执。批准适用的请求和业务门由 PM 核对，Hook 不修改任何原件。
    approved_sha = digest(plan.encode("utf-8"))
    facts = {
        "pm_id": pm_id, "project_root": str(project), "tool_use_id": use_id,
        "approved_plan_sha256": approved_sha,
    }
    if "filePath" in result:
        facts["native_plan_path"] = str(absolute_path(result["filePath"]))
    return (
        "Claude returned a native ExitPlanMode result for this PM turn. The following facts locate that result. "
        "Approval facts: " + json.dumps(facts) + ". "
        f"Continue through Skill {WORKFLOW_SKILL} in this PM turn. "
        "Match the actual successful tool result and exact approved plan bytes to the pending request, "
        "scope and revision in this same PM session and physical project. "
        "For a matching first intake, preserve the result reference with the approved plan and record the "
        "requirements decision through the existing intake. Keep separately required gates and tool permissions. "
        "Verify session authorization, the named native binding and current write guards before work. "
        "Keep the affected work pending if the native result, current scope or revision cannot be verified."
    )


TOOL_DENIALS = {
    "preference_mismatch": "The native model or effort differs from the requested role settings. Ask the PM to recheck the launch.",
    "no_match": "Wait for the PM to verify the native binding, role and execution directory.",
    "inactive": "This task is stopping, retired or no longer active. Contact the PM.",
    "busy": "The session is busy or changed during verification. Retry after the update.",
    "invalid_record": "The plugin or session binding could not be verified. Ask the PM to inspect it.",
}


def worker_status(event: dict) -> str:
    """Apply business checks only to a verifiably claimed native instance."""
    claimed = False
    project = pm_id = reference = None
    try:
        project = directory(os.environ.get("CLAUDE_PROJECT_DIR"))
        cwd = directory(event.get("cwd"))
        pm_id = session_identity(event)
        reference = validate_reference({"host": "claude", "agent_id": event.get("agent_id")})
        from lib.harness.dispatch import session_flow, session_workspace
        claimed = (session_workspace.inside_external_copy(cwd)
                   or cwd.is_relative_to(session_flow.location(project, pm_id).parent))
        status = session_flow.tool_status(project, pm_id, reference["agent_id"], cwd, event)
        if status is None:
            return "inactive" if claimed else "unmanaged"
        claimed = True
        package_identity()
        return status
    except (ImportError, OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError, IndexError) as exc:
        if not claimed and project is not None and pm_id is not None and reference is not None:
            from lib.harness.dispatch import session_flow
            claimed = session_flow.claimed_native_agent(project, pm_id, reference["agent_id"])
        if not claimed:
            return "unmanaged"
        return "busy" if isinstance(exc, BlockingIOError) else "invalid_record"


def observe_pm_launch(event: dict) -> None:
    from lib.harness.dispatch import harness_cli, session_pm
    from plugins.source_pack import session_data

    if not session_pm.managed_launch_event(event):
        return
    project = directory(os.environ["CLAUDE_PROJECT_DIR"])
    pm = session_identity(event)
    harness_cli._identity("claude", pm)
    package_identity()
    record = session_data(ENTRY, "claude", pm, project, publish=False)
    session_pm.observe_claude_launch(project, directory(event["cwd"]), pm, ENTRY, record, event)


def hook_output(event: dict) -> dict | None:
    kind = event.get("hook_event_name")
    if kind == "PreToolUse":
        if _is_pm_main_session(event):
            try:
                observe_pm_launch(event)
            except (ImportError, OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError, IndexError):
                # This is only a business observation. Without it the managed
                # shared reservation/bind cannot be accepted. Never veto Bash.
                pass
            return None
        # Ordinary parent calls and non-Harness native agents retain host permissions.
        if "agent_id" not in event and "agent_transcript_path" not in event:
            return None
        status = worker_status(event)
        if status in ("active", "unmanaged"):
            return None
        if status not in TOOL_DENIALS:
            status = "invalid_record"
        return {"hookEventName": kind, "permissionDecision": "deny",
                "permissionDecisionReason": f"[{status}] {TOOL_DENIALS[status]}"}

    if not _is_pm_main_session(event):
        return None
    if kind == "SessionStart" and event.get("source") in SOURCES:
        cwd = directory(event.get("cwd"))
        project = directory(os.environ.get("CLAUDE_PROJECT_DIR", str(cwd)))
        if not cwd.is_relative_to(project):
            return None
        context = start_context(event, project, session_identity(event), *package_identity())
    elif kind == "UserPromptSubmit":
        cwd = directory(event.get("cwd"))
        project = directory(os.environ.get("CLAUDE_PROJECT_DIR", str(cwd)))
        if not cwd.is_relative_to(project):
            return None
        session_identity(event)
        context = PROMPT_REMINDER
    elif kind == "PostToolUse" and event.get("tool_name") == "ExitPlanMode":
        project = directory(os.environ.get("CLAUDE_PROJECT_DIR"))
        if not directory(event.get("cwd")).is_relative_to(project):
            return None
        context = approval_context(event, project, session_identity(event))
        if context:
            package_identity()
    else:
        return None
    return {"hookEventName": kind, "additionalContext": context} if context else None


def main() -> int:
    try:
        raw = sys.stdin.buffer.read(MAX_EVENT_BYTES + 1)
        if not raw or len(raw) > MAX_EVENT_BYTES:
            return 0
        event = decode(raw)
        output = hook_output(event) if isinstance(event, dict) else None
        if output:
            print(json.dumps({"hookSpecificOutput": output}))
    except (OSError, ValueError, RecursionError):
        return 0
    return 0


if __name__ in ("__main__", "__runtime_hook__"):
    raise SystemExit(main())
