"""宿主能力只读诊断：区分文档合同、已生成配置、版本探测与真实会话验收。"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess


COMMANDS = {"codex": "codex", "claude": "claude", "antigravity": "agy"}
DOCS = {
    "codex": "https://learn.chatgpt.com/docs/hooks",
    "claude": "https://code.claude.com/docs/en/sub-agents",
    "antigravity": "https://antigravity.google/docs/hooks",
}
FEATURE_DOCS = {
    "block_writes_outside_working_directories": "https://code.claude.com/docs/en/changelog#21314",
    "suffixed_window_env": "https://code.claude.com/docs/en/env-vars",
}
# 这些条目来自官方文档，不代表当前宿主已加载、已授权或已完成模型运行。
# 审阅界面明确标为人工审阅入口；不能由 /diff 或 /artifact 推出专用 AI review。
AGY_REFERENCE = "https://antigravity.google/docs/cli/reference/"
AGY_HEADLESS = "https://antigravity.google/docs/cli/headless/"
AGY_DISCOVERY = "https://antigravity.google/docs/customization-discovery"
AGY_SUBAGENTS = "https://antigravity.google/docs/subagents?app=cli"
CODEX_SUBAGENTS = "https://learn.chatgpt.com/docs/agent-configuration/subagents"
CODEX_COMMANDS = "https://learn.chatgpt.com/docs/developer-commands?surface=cli"
CODEX_SETTINGS = "https://learn.chatgpt.com/docs/reference/settings"
CODEX_APP_SERVER = "https://learn.chatgpt.com/docs/app-server"
CLAUDE_SUBAGENTS = "https://code.claude.com/docs/en/sub-agents"
# 以下描述一手文档中的能力及本包调用约束，不由 CLI 版本、文件存在或角色名称推导本会话工具。
# 特别是停止与关闭不能互换，fresh 字段也不能代替原生上下文隔离的实际核验。
CODEX_CAPABILITIES = {
    "custom_agent_parent_permissions": {"documentation": CODEX_SUBAGENTS, "interface": "custom agent TOML",
                                        "boundary": (
                                            "sandbox_mode, approval_policy, model_provider and mcp_servers do not "
                                            "override the parent's settings. The role text declares read-only "
                                            "duties. File generation alone does not prove native permission "
                                            "isolation.")},
    "fresh_subagent_context": {"documentation": CODEX_SUBAGENTS, "interface": "native subagent creation",
                               "boundary": (
                                   "Set fork_turns to 'none' explicitly with collaboration.spawn_agent. For other "
                                   "entry points, verify independent initial context. Never fall back to forking "
                                   "parent history.")},
    "native_stop_and_close": {"documentation": CODEX_SUBAGENTS, "interface": "steer / stop / close subagents",
                              "boundary": (
                                  "A documented entry does not prove close is currently available. An interrupt "
                                  "stops only current execution. If closure is unconfirmed, retire the instance "
                                  "and prohibit reuse.")},
    "cli_mid_turn_input": {"documentation": CODEX_COMMANDS, "interface": "Enter / Tab",
                           "boundary": (
                               "The current documentation assigns Enter to input for the current turn and Tab to "
                               "queuing for the next turn. Verify the actual client and key bindings. Do not "
                               "invent TOML settings.")},
    "app_followup_behavior": {"documentation": CODEX_SETTINGS, "interface": "General > Follow-up behavior",
                              "boundary": (
                                  "The App can steer the current run or queue input for the next run. Do not read "
                                  "or write the host database. The IDE's chatgpt.followUpQueueMode is not a "
                                  "general TOML setting.")},
    "app_server_steer": {"documentation": CODEX_APP_SERVER, "interface": "turn/steer",
                         "boundary": (
                             "Append input to the active turn with a matching expectedTurnId. Cancellation uses "
                             "turn/interrupt. Documentation does not prove the current session exposes or has "
                             "called this API.")},
}
CLAUDE_CAPABILITIES = {
    "fresh_named_subagent_context": {"documentation": CLAUDE_SUBAGENTS, "interface": "Agent(xy-*)",
                                     "boundary": (
                                         "Each ordinary named-role invocation creates a fresh instance with "
                                         "independent initial context. A fork copies parent history and must not "
                                         "be used for a new task.")},
    "send_message_resume": {"documentation": CLAUDE_SUBAGENTS, "interface": "SendMessage",
                            "boundary": (
                                "Follow-up retains prior context. Limit reuse to continuous work on the same task, "
                                "short rework or the same Reviewer in the same round. Teams need not be enabled.")},
    "task_stop": {"documentation": CLAUDE_SUBAGENTS, "interface": "TaskStop",
                  "boundary": (
                      "SendMessage may resume an instance after its current execution stops. A stop does not prove "
                      "context clearing, permanent closure or released open-thread capacity.")},
}
AGY_CAPABILITIES = {
    "diff_review_ui": {"documentation": AGY_REFERENCE, "interface": "/diff", "kind": "human_review_ui"},
    "artifact_review_ui": {"documentation": AGY_REFERENCE, "interface": "/artifact", "kind": "human_review_ui"},
    "independent_subagents": {"documentation": AGY_SUBAGENTS, "interface": "custom subagents"},
    "fresh_subagent_context": {"documentation": AGY_SUBAGENTS, "interface": "invoke_subagent",
                               "boundary": (
                                   "Include the complete current task in a self-contained initial Prompt. A new "
                                   "instance does not inherit parent session history and must still read current "
                                   "standards.")},
    "send_message_resume": {"documentation": AGY_SUBAGENTS, "interface": "message idle agent",
                            "boundary": (
                                "The documentation describes an idle Agent resuming with its context when it "
                                "receives a message. A terminated Agent cannot be awakened.")},
    "running_parent_message": {"documentation": AGY_SUBAGENTS, "interface": "Running > Parent control",
                               "boundary": (
                                   "The official documentation says a parent message can interrupt a running "
                                   "subagent. Do not infer non_interrupting_message from this. Wait when direct "
                                   "evidence is missing.")},
    "subagent_kill": {"documentation": AGY_SUBAGENTS, "interface": "native subagent termination",
                      "boundary": (
                          "A kill prevents the agent from waking again and removes its temporary worktree. "
                          "Preserve results, unique logs and necessary evidence first. Historical transcripts are "
                          "not permanently deleted.")},
    "conversation_resume": {"documentation": AGY_REFERENCE, "interface": "--continue / --conversation / /resume"},
    "context_usage": {"documentation": AGY_REFERENCE, "interface": "/context"},
    "quota_usage": {"documentation": AGY_REFERENCE, "interface": "/usage",
                    "boundary": "A model quota display does not prove token usage was collected for this task."},
    "headless_json": {"documentation": AGY_HEADLESS, "interface": "--output-format json / stream-json"},
    "structured_output_schema": {"documentation": AGY_HEADLESS, "interface": "--json-schema"},
    "cumulative_session_usage": {"documentation": AGY_HEADLESS, "interface": "result.usage",
                                 "counter_scope": "cumulative_session",
                                 "boundary": (
                                     "Streaming session usage is cumulative. Keep counters separate by session and "
                                     "do not sum each event.")},
    "skill_source_inspection": {"documentation": AGY_DISCOVERY, "interface": "/skills"},
    "skill_reload": {"documentation": AGY_DISCOVERY, "interface": "/skills reload"},
    "native_grill_me": {"documentation": "https://antigravity.google/docs/commands/grill-me/",
                        "interface": "/grill-me", "kind": "native_interview"},
    "native_plan": {"documentation": AGY_REFERENCE, "interface": "/plan", "kind": "native_planning"},
}
FEATURES = {
    "codex": (("session_start_fork", None), ("session_start_compact", None))
             + tuple((name, None) for name in CODEX_CAPABILITIES),
    "claude": (("background_subagents", None), ("send_message_resume", None),
               ("model_definition_precedence", (2, 1, 251)), ("model_force", (2, 1, 257)),
               ("role_auto_compact_window", (2, 1, 296)), ("suffixed_window_env", (2, 1, 304)),
               ("block_writes_outside_working_directories", (2, 1, 314)),
               ("per_invocation_effort", (2, 1, 292)))
              + tuple((name, None) for name in CLAUDE_CAPABILITIES if name != "send_message_resume"),
    "antigravity": (("session_start", None),) + tuple((name, None) for name in AGY_CAPABILITIES),
}
VERSION = re.compile(r"(?:codex-cli\s+|Claude Code\s+|Antigravity CLI\s+|agy\s+)?"
                     r"(\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]+)?)(?:\s+\(Claude Code\))?", re.I)


def client_version(host: str, *, probe: bool, environment: dict) -> dict:
    """默认不启动任何宿主；显式探测只执行固定参数，不返回宿主 stdout/stderr 原文。"""
    command = COMMANDS[host]
    result = {"command": command, "status": "not_probed", "version": None,
              "evidence_level": "runtime_unverified", "runtime_verified": False}
    if not probe:
        return result
    executable = shutil.which(command, path=environment.get("PATH", os.defpath))
    if executable is None:
        return result | {"status": "not_found"}
    try:
        # 固定 argv 和短超时；不运行 doctor/login/更新命令，错误文本也不混进诊断输出。
        completed = subprocess.run([executable, "--version"], stdin=subprocess.DEVNULL,
                                   capture_output=True, text=True, timeout=3, check=False, env=environment)
    except subprocess.TimeoutExpired:
        return result | {"status": "timeout"}
    except (OSError, UnicodeError):
        return result | {"status": "probe_failed"}
    if completed.returncode != 0:
        return result | {"status": "probe_failed"}
    # 只接受整行已知版本格式。预发行版本保留标记，不能按稳定版本推定最低版本条件。
    for line in completed.stdout.splitlines():
        match = VERSION.fullmatch(line.strip())
        if match:
            return result | {"status": "version_observed", "version": match[1], "evidence_level": "source_observed"}
    return result | {"status": "unrecognized_version"}


def diagnose(host: str, *, probe: bool = False,
             environment: dict | None = None) -> dict:
    """输出有界白名单元数据，不把版本满足条件误报为事件、权限或角色已运行成功。"""
    if host not in COMMANDS:
        raise ValueError("未知宿主")
    environment = dict(os.environ) if environment is None else environment
    client = client_version(host, probe=probe, environment=environment)
    version = client["version"]
    stable = tuple(map(int, version.split("."))) if version and re.fullmatch(r"\d+\.\d+\.\d+", version) else None
    capabilities = []
    for name, minimum in FEATURES[host]:
        eligible = None if minimum is None or stable is None else stable >= minimum
        capabilities.append({"name": name, "documentation": FEATURE_DOCS.get(name, DOCS[host]),
                             "minimum_version": ".".join(map(str, minimum)) if minimum else None,
                             "version_meets_minimum": eligible, "runtime_verified": False,
                             "evidence_level": "documented", "runtime_status": "runtime_unverified",
                             **{"codex": CODEX_CAPABILITIES, "claude": CLAUDE_CAPABILITIES,
                                "antigravity": AGY_CAPABILITIES}[host].get(name, {})})
    return {"platform": host, "documentation_snapshot": "2026-11-11", "client": client,
            "documented_capabilities": capabilities,
            "continuous_intake": continuous_intake_diagnostics(host),
            "agent_lifecycle_boundary": {
                "workflow_schema_version": 2, "context_policy": "handoff_only",
                "instance_policy": "fresh", "runtime_verified": False,
                "current_tool_surface": "not_inspected", "native_end_confirmed": False,
                "unavailable_end_action": "retire_without_reuse",
                "boundary": (
                    "An alias is not a native instance. Use a new ID for a new task and limit reuse to the same "
                    "task. At closeout, preserve results and evidence first. If termination is unavailable or "
                    "fails, retire the instance without claiming destruction, context clearing or released "
                    "capacity. Verify running and open-thread counts under the host's actual definitions. Do not "
                    "create an Agent pool or a second state machine."),
            },
            "review_boundary": {"dedicated_ai_review": {"status": "not_confirmed_in_reference",
                                 "documentation": AGY_REFERENCE, "evidence_level": "runtime_unverified",
                                 "runtime_verified": False},
                                "reason": (
                                    "The documentation lists diff and Artifact interfaces for human review. A "
                                    "dedicated /review AI command is unconfirmed. The panel does not prove "
                                    "completion of independent AI review.")}
                               if host == "antigravity" else None,
            "runtime_verified": False, "runtime_status": "runtime_unverified",
            "verification_boundary": (
                "Configuration projection and version information do not prove native trust, event delivery, "
                "model availability or actual role completion. Verify these in the target host session.")}


def continuous_intake_diagnostics(host: str) -> dict:
    """给出人工验收入口，不把配置/版本或另一次会话观察提升为运行事实。

    五项行为失败方式不同：收到 B 不证明 A 未中断，wait 返回不证明 parent-final
    后子实例仍可工作。分别保持 unknown，并由 PM 在获授权的目标原生会话留证。
    本诊断不扫描其他会话、不改宿主设置，也不探测模型或偷偷启动后台进程。
    """
    checks = (
        (
            "message_delivery",
            "Send B while A is running. Record when the PM actually receives B and in which target session.",
        ),
        (
            "wait_wakeup",
            "While the PM uses the current native wait, receive new user input or a Worker result and "
            "confirm that it wakes the PM to resume coordination.",
        ),
        (
            "original_task_continuity",
            "After receiving and dispatching B, confirm the same instance of A continues executing without "
            "stopping, restarting or duplicate dispatch.",
        ),
        (
            "same_agent_followup",
            "Confirm delivery of the complete revised agreement for the same task to the original ID. "
            "Verify idle follow-up separately from non-interrupting input during execution.",
        ),
        (
            "parent_final_lifecycle",
            "Separately observe the child instance's state, result delivery and ability to resume after the "
            "parent turn finishes or is interrupted.",
        ),
    )
    return {
        "current_tool_surface": "not_inspected",
        "observed_capabilities": {"non_interrupting_message": None, "idle_followup": None},
        "runtime_checks": [{"name": name, "status": "runtime_unverified", "runtime_verified": False,
                            "evidence_ref": None, "verification_hint": hint} for name, hint in checks],
        "documentation": {"codex": CODEX_SUBAGENTS, "claude": CLAUDE_SUBAGENTS, "antigravity": AGY_SUBAGENTS}[host],
        "source_boundary": (
            "AGY Running Parent control allows a parent message to interrupt. If non-interrupting input is "
            "unverified, wait for a running instance. For an idle instance, verify native resumption."
            if host == "antigravity" else
            "Verify capabilities with tools actually exposed and authorized in this session. "
            "Do not infer them from a product name, configuration or version."
        ),
        "client_not_found_scope": (
            "not_found means only that the executable was absent from the probed PATH, not that the user "
            "has not installed it."),
        "settings_policy": (
            "Provide only the target client's official entry points. Do not modify user settings, the "
            "environment or the host database."),
    }


if __name__ == "__main__":
    # 项目工作目录由同包入口确定；默认仅报告静态资料，显式选项才读取客户端版本。
    parser = argparse.ArgumentParser(description="只读检查宿主能力与会话证据边界")
    parser.add_argument("--platform", choices=tuple(COMMANDS), required=True)
    parser.add_argument("--probe-version", action="store_true")
    args = parser.parse_args()
    print(json.dumps(diagnose(args.platform, probe=args.probe_version), ensure_ascii=False))
