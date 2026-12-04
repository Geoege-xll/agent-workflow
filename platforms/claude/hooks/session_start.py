"""Route the native Claude PM session and gate the managed child's first tool use."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from uuid import RFC_4122, UUID


PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN))

from lib.harness.dispatch import task_pool
from lib.harness.dispatch.admission_cli import physical_name
from lib.harness.dispatch.continuation import active, validate_reference
from lib.harness.task_graph.records import decode, digest
from lib.hosts.factory import packaged_host


MAX_EVENT_BYTES = 4 * 1024 * 1024
PM_AGENT = "xy-workflow:pm"
WORKFLOW_SKILL = "xy-workflow:xy-workflow"
SOURCES = ("startup", "resume", "clear", "compact", "fork")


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
    packaged_host(PLUGIN, expected="claude", resources=(
        "hooks/hooks.json", "hooks/session_start.py", "agents/pm.md", "skills/xy-workflow/SKILL.md",
        "lib/python_runtime.sh", "plugins/source_pack.py", "platforms/claude/references/pm-integration.md",
    ))
    manifest = decode((PLUGIN / ".claude-plugin/plugin.json").read_bytes())
    return manifest["name"], manifest["version"]


def start_context(event: dict, project: Path, pm_id: str, name: str, version: str) -> str:
    facts = {
        "pm_id": pm_id, "project_root": str(project), "plugin_root": str(PLUGIN),
        "plugin_name": name, "plugin_version": version, "source": event["source"],
    }
    context = (
        "Current native Claude PM session and verified plugin source: " + json.dumps(facts) + ". "
        f"For an explicit standalone audit or delegated work, invoke Skill {WORKFLOW_SKILL} first. "
        f"Use this package's {PLUGIN / 'platforms/claude/references/pm-integration.md'} for the native route. "
        "Read required package resources from this root. Inspect the project with its packaged project_context.py "
        "helper. Use this project and PM identity for scratch, original registration, claims and exact recovery. "
        "Keep discussion and status on their own routes. Apply normal Claude permissions to every operation."
    )
    if event["source"] in ("resume", "compact"):
        context += (
            " Recover outstanding result and report state for each known current request with "
            "the task pool's batch-reports in this same project and PM slot."
        )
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
        "Use the current original's readiness, claim and durable native Writer binding before substantive work. "
        "Keep the affected work pending if the native result, current scope or revision cannot be verified."
    )


def worker_is_bound(event: dict, pm_id: str, role: str) -> bool:
    # CLAUDE_PROJECT_DIR stays at the initiating project even when native Agent uses a worktree.
    project = directory(os.environ.get("CLAUDE_PROJECT_DIR"))
    cwd = directory(event.get("cwd"))
    reference = validate_reference({"host": "claude", "agent_id": event.get("agent_id")})
    # 已认证的旧登记保留占用，不参与本次身份匹配。共享读回重新校验当前原件及其登记，
    # 碰到未知来源或损坏原件仍拒绝，避免用不完整的任务池授予工具访问。
    matched = [
        row for row in task_pool.registered_tasks(project, pm_id, historical_observation=True)
        if row.task.get("agent_ref") == reference and row.task["role"] == role
        and row.task["state"] != "STOP_REQUESTED" and active(row.task) and not row.task.get("agent_retired")
        and cwd.is_relative_to(row.execution_root)
    ]
    return len(matched) == 1


def hook_output(event: dict) -> dict | None:
    kind = event.get("hook_event_name")
    agent_type = event.get("agent_type")
    if kind == "PreToolUse":
        # Parent tools and other plugins retain the host's regular permissions.
        if not isinstance(agent_type, str):
            return None
        namespace, _, role = agent_type.partition(":")
        if namespace != PM_AGENT.partition(":")[0] or role == "pm":
            return None
        from product.command_identity import load_identity

        try:
            identity = load_identity(PLUGIN)
            if role not in identity["managed_roles"]:
                return None
            package_identity()
            if worker_is_bound(event, session_identity(event), role):
                return None
        except (OSError, ValueError, RecursionError):
            pass
        return {"hookEventName": kind, "permissionDecision": "deny", "permissionDecisionReason": (
            "This managed Claude role needs its own active native binding in the initiating project and PM session. "
            "Wait for the PM to verify and deliver that binding through the original native Agent."
        )}

    if agent_type != PM_AGENT or "agent_id" in event:
        return None
    if kind == "SessionStart" and event.get("source") in SOURCES:
        cwd = directory(event.get("cwd"))
        project = directory(os.environ.get("CLAUDE_PROJECT_DIR", str(cwd)))
        if not cwd.is_relative_to(project):
            return None
        context = start_context(event, project, session_identity(event), *package_identity())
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


if __name__ == "__main__":
    raise SystemExit(main())
