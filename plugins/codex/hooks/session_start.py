#!/usr/bin/env python3
"""只向官方受信任SessionStart事件提供入口提醒，不读取任务或执行任何业务。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from uuid import RFC_4122, UUID


MAX_EVENT_BYTES = 16 * 1024


def unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = {}
    for name, value in pairs:
        if name in fields:
            raise ValueError("Duplicate hook event field")
        fields[name] = value
    return fields


def current_session_id() -> str | None:
    """只从本次官方事件取当前主会话 ID，不使用事件里的历史路径。"""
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
    if event.get("source") not in ("startup", "resume", "clear", "compact"):
        return None
    if "agent_id" in event or "agent_type" in event:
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
    return session_id


def main() -> int:
    """根目录来自已安装脚本物理位置，不从cwd或用户提供的路径猜测。

    Hook只输出短上下文；批准、分类、派发和QA仍由原工作流及主会话负责。
    不写trust、不访问账户/历史、不启动服务，未受宿主信任时由官方客户端跳过。
    """
    root = Path(__file__).resolve().parents[1]
    # SessionStart 不能证明当前用户调用了哪个 Skill，故这里只载入主会话分支规则，
    # 不提前读取业务权威、启动维护或创建任务；身份提示不参与写入绑定或审批。
    # 主会话在实际任务进入时依据宿主当前用户的显式调用证据选择对应分支。
    context = f"Physical plugin root: {root}. Business workflow: {root / 'skills/xy-workflow/SKILL.md'}.\n\n"
    session_id = current_session_id()
    if session_id:
        context += f"Current Codex PM task-pool identity: codex:{session_id}\n\n"
    context += (root / "main-session-context.md").read_text(encoding="utf-8")
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context}}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
