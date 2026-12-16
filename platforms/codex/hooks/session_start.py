#!/usr/bin/env python3
"""只向官方受信任SessionStart事件提供入口提醒，不读取任务或执行任何业务。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from uuid import RFC_4122, UUID


if __name__ == "__main__":
    # 先固定本次事件的代码与资源，再读取 stdin。恢复命令始终使用宿主加载的入口。
    ENTRY = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(ENTRY))
    from plugins.source_pack import run_hook
    try:
        run_hook("session_start.py")
    except (ImportError, OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError):
        print(json.dumps({"systemMessage": "xy-workflow runtime unavailable. Check the trusted installation."}))
        raise SystemExit(1)


MAX_EVENT_BYTES = 16 * 1024
SESSION_SOURCES = ("startup", "resume", "clear", "compact")


def unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = {}
    for name, value in pairs:
        if name in fields:
            raise ValueError("Duplicate hook event field")
        fields[name] = value
    return fields


def current_session() -> tuple[str, Path, str] | None:
    """只从本次事件核对原生主会话、工作目录和启动来源。"""
    if sys.stdin.isatty():
        return None
    try:
        raw = sys.stdin.buffer.read(MAX_EVENT_BYTES + 1)
        if not raw or len(raw) > MAX_EVENT_BYTES:
            return None
        event = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields)
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(event, dict) or event.get("hook_event_name") != "SessionStart":
        return None
    source = event.get("source")
    if source not in SESSION_SOURCES:
        return None
    if any(field in event for field in ("agent_id", "agent_type", "agent_transcript_path")):
        return None
    session_id = event.get("session_id")
    if not isinstance(session_id, str):
        return None
    try:
        parsed = UUID(session_id)
    except ValueError:
        return None
    if parsed.variant != RFC_4122 or str(parsed) != session_id:
        return None
    cwd = event.get("cwd")
    if not isinstance(cwd, str) or not Path(cwd).is_absolute():
        return None
    try:
        physical_cwd = Path.cwd().resolve(strict=True)
        if not Path(cwd).samefile(physical_cwd):
            return None
    except (OSError, ValueError):
        return None
    return session_id, physical_cwd, source


def main() -> int:
    """根目录来自已安装脚本物理位置，不从cwd或用户提供的路径猜测。

    Hook只输出短上下文；批准、分类、派发和QA仍由原工作流及主会话负责。
    不写trust、不访问账户/历史、不启动服务，未受宿主信任时由官方客户端跳过。
    """
    root = Path(__file__).resolve().parents[1]
    context = (f"Physical plugin root: {ENTRY}. Keep this fixed P for each PM source_pack.py call, "
               f"including new work in this session. Current business workflow: {root / 'skills/xy-workflow/SKILL.md'}.\n\n")
    session = current_session()
    if session:
        session_id, cwd, source = session
        context += (f"Current Codex PM task-pool identity: codex:{session_id}\n"
                    f"Native SessionStart source: {source}. Physical working directory: {json.dumps(str(cwd))}.\n\n")
    # 只提供分支入口，不从事件拼接 Shell 参数或代替 PM 查池。恢复决策由
    # 已核验项目、原 PM 的只读视图给出，不能从上下文猜测阶段或重复创建。
    context += (
        "On managed resume/compact use verified plugin P, project R and original PM M above.\n"
        'bash "$P/lib/python_runtime.sh" -B -X utf8 "$P/plugins/source_pack.py" helper --project "$R" '
        'lib/task_pool_cli.py resume-view --root "$R" --pm-id "$M"\n'
        "Follow phase, missing and next_action. Keep unknown launches occupied. "
        'For pending_reporting, use `batch-reports --request-id "$request_id"` with the same R and M.\n'
        "For role checks or errors use the relevant section of platforms/codex/references/pm-integration.md. "
        "Use the original, current user approval for intake. A native plan handoff prompt alone does not establish approval. "
        "Intake may write scratch and private workflow storage. Honor bookkeeping restrictions, "
        "read-only audit scope and normal Codex sandboxing and approval.\n\n"
    )
    context += (root / "main-session-context.md").read_text(encoding="utf-8")
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context}}))
    return 0


if __name__ in ("__main__", "__runtime_hook__"):
    raise SystemExit(main())
