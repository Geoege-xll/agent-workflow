#!/usr/bin/env python3
"""只向官方受信任SessionStart事件提供入口提醒，不读取任务或执行任何业务。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from uuid import RFC_4122, UUID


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
    context = f"Physical plugin root: {root}. Business workflow: {root / 'skills/xy-workflow/SKILL.md'}.\n\n"
    session = current_session()
    if session:
        session_id, cwd, source = session
        context += (f"Current Codex PM task-pool identity: codex:{session_id}\n"
                    f"Native SessionStart source: {source}. Physical working directory: {json.dumps(str(cwd))}.\n\n")
    # 这里只准备主会话分支与权限说明，不读取项目内容、账户或历史，也不尝试建立任务。
    context += (
        "For a commissioned managed audit or implementation, read "
        "`platforms/codex/references/pm-integration.md` from that plugin root before intake or native creation. "
        "Use the original, current user approval for intake. A native plan handoff prompt alone does not establish approval. "
        "On resume or compaction, use pool batch-reports for the current request before retrying a user report. "
        "Managed intake can write request scratch, the task-pool index and receipts in private workflow storage. "
        "A read-only audit keeps business files read-only. Respect any ban on bookkeeping writes. "
        "Use normal Codex sandboxing and approval for the exact operation.\n\n"
    )
    context += (root / "main-session-context.md").read_text(encoding="utf-8")
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context}}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
