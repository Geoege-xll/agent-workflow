"""Route the native Claude PM session and gate the managed child's first tool use."""

from __future__ import annotations

import json
import os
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
        # 来源损坏时不能让未完成绑定的子代理因 Hook 异常而获得工具权限。
        # 只限制本插件的 Worker，保留 PM 修复入口及其他插件的原生权限。
        try:
            event = json.loads(sys.stdin.buffer.read(MAX_EVENT_BYTES + 1))
        except (ValueError, RecursionError, OSError):
            event = {}
        role = event.get("agent_type") if isinstance(event, dict) else None
        if (isinstance(role, str) and role.startswith("xy-workflow:") and role != PM_AGENT
                and event.get("hook_event_name") == "PreToolUse"):
            print(json.dumps({"hookSpecificOutput": {
                "hookEventName": "PreToolUse", "permissionDecision": "deny",
                "permissionDecisionReason": "[invalid_record] Ask the PM to verify the workflow runtime.",
            }}))
            raise SystemExit(0)
        raise SystemExit("xy-workflow runtime unavailable. Check the trusted installation.")

from lib.harness.dispatch import task_pool
from lib.harness.dispatch.admission_cli import physical_name
from lib.harness.dispatch.continuation import validate_reference
from lib.harness.task_graph.records import decode, digest
from lib.hosts.factory import packaged_host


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
        f"For an explicit standalone audit or delegated work, invoke Skill {WORKFLOW_SKILL} first. "
        "Keep plugin_root as the fixed PM source_pack.py entry for every request in this session. "
        "Verify the installed executable source before using its helpers. "
        "Keep discussion and status separate. Respect Claude permissions."
    )
    if event["source"] in ("resume", "compact"):
        # 恢复只给出当前 PM 的只读入口。路径逐项引用，避免空格或 shell 元字符
        # 改变命令。由任务池核对真实阶段，Hook 不猜测任务、读取原件或执行结算。
        observe = session_command(ENTRY, "claude", pm_id, "resume-view", "--display", "concise",
                                  session_project=project)
        context += (
            " For registered work, recover once with this read-only command:\n"
            f"{observe}\n"
            "Follow the matching row's phase, missing evidence and next_action. Keep unknown launches occupied. "
            "Verify the original child and actual completion before PM acceptance. "
            "Use only the relevant troubleshooting section on failure. Never search plugin code or private storage."
        )
    else:
        inspect = session_command(ENTRY, "claude", pm_id, "permissions", session_project=project)
        context += (
            " Inspect Harness storage for this PM with this read-only command:\n"
            f"{inspect}\n"
            " For new work use the packaged project_context.py inspect helper. "
            "Use prepare-agent to claim before native launch. Request only READY with zero tools. After durable binding, "
            "resume that same ID for task-read. Keep independent QA."
        )
    return context + (
        " Keep the exact --session-data argument after read or write along with --pm-id. "
        "For every other PM command put that --session-data argument immediately after source_pack.py. "
        "For project continuation use read inspect-recovery --discover then write project-recovery --mode continue --request-id REQUEST. "
        "On explicit 全部清理 or 安全释放并续办 or 强制解绑, use project-recovery under the current PM. "
        "Follow xy-workflow references/runtime-records.md#project-recovery. "
        "After binding, give the same child the official data root (parent of sessions) for "
        "source_pack.py --worker-data <root> helper --project <project> lib/task_pool_cli.py task-read. "
        "Keep the credential on private stdin. That child reuses returned plugin_data with --worker-data "
        "for bound qa_handoff_cli.py checks. Keep original PM, agent, request and task IDs. "
        "Never substitute paths or set host variables. Only write prepare-permissions prepares "
        "storage directories. Keep host approvals and never grant a general Bash prefix."
    )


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
        "Use the current original's readiness, claim and durable native Agent binding before substantive work. "
        "Keep the affected work pending if the native result, current scope or revision cannot be verified."
    )


TOOL_DENIALS = {
    "no_match": "Wait for the PM to verify the native binding, role and execution directory.",
    "inactive": "This task is stopping, retired or no longer active. Contact the PM.",
    "busy": "The task pool is busy or changed during verification. Retry after the update.",
    "invalid_record": "The plugin, registration or task original could not be verified. Ask the PM to inspect it.",
}


def worker_status(event: dict, role: str) -> str:
    from product.command_identity import load_identity

    try:
        if role not in load_identity(PLUGIN)["managed_roles"]:
            return "no_match"
        # 原生工作树只改变 cwd，登记身份仍属于发起项目。
        project = directory(os.environ.get("CLAUDE_PROJECT_DIR"))
        cwd = directory(event.get("cwd"))
        pm_id = session_identity(event)
        reference = validate_reference({"host": "claude", "agent_id": event.get("agent_id")})
    except (OSError, ValueError, RuntimeError):
        return "no_match"
    try:
        package_identity()
        return task_pool.claude_tool_status(project, pm_id, reference, role, cwd)
    except BlockingIOError:
        return "busy"
    except (OSError, ValueError, RuntimeError, KeyError, TypeError):
        # 原件和索引异常只返回稳定的分类，不把私有路径、原件或摘要发给子实例。
        return "invalid_record"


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
        status = worker_status(event, role)
        if status == "active":
            return None
        if status not in TOOL_DENIALS:
            status = "invalid_record"
        return {"hookEventName": kind, "permissionDecision": "deny",
                "permissionDecisionReason": f"[{status}] {TOOL_DENIALS[status]}"}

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


if __name__ in ("__main__", "__runtime_hook__"):
    if sys.argv[1:] == ["observe-claude"]:
        from lib.harness.dispatch.pool_cli import main as observe
        raise SystemExit(observe(["observe-claude"], entry=ENTRY))
    raise SystemExit(main())
