"""Remind the current Codex PM to reconcile its registered result tasks before stopping."""

from __future__ import annotations

from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
import time


# 与其他宿主 Hook 一样，从脚本自身的物理安装根加载共用代码。命令使用 -I，
# 避免宿主 cwd 或 PYTHONPATH 中的同名模块改变任务查询的来源。
PLUGIN = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    ENTRY = PLUGIN
    sys.path.insert(0, str(ENTRY))
    from plugins.source_pack import run_hook
    try:
        run_hook("result_closeout.py")
    except (ImportError, OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError):
        print(json.dumps({"systemMessage": "xy-workflow runtime unavailable. Keep unresolved task occupancy."}))
        raise SystemExit(1)

from lib.harness.task_graph import records
from lib.harness.dispatch import task_pool
from lib.harness.dispatch.harness_cli import session_command
from lib.harness.dispatch.continuation import validate_reference
from lib.harness.dispatch.admission_cli import _project_directory, _same_directory
from lib.runtime.plugin_resources import PLUGIN_ENV
from lib.harness.task_graph.model import TaskGraphError


MAX_EVENT_BYTES = 4 * 1024 * 1024
POOL_UNAVAILABLE = ("xy-workflow could not verify this Codex session’s registered task pool. "
                    "Check the original pool and keep unresolved task occupancy.")


def continuation(root: Path, pm_id: str, request_id: str) -> dict:
    # 提示可能在稍后执行。项目和原 PM 只作断言，不能覆盖执行时的实际目录和线程。
    reports = session_command(ENTRY, "codex", pm_id, "--project", str(root), "--pm-id", pm_id,
                              "batch-reports", "--request-id", request_id)
    return {
        "decision": "block",
        "reason": (
            "Use SessionStart’s `resume-view` for bound read_only/evidence tasks. Respect pauses and withdrawals. "
            "Verify native completion, accepted revision, result and checks before settle-result. "
            f"Keep unresolved locks. After settlement check `{reports}`. Stop proves no delivery."
        ),
    }


def reconcile(event: object, output: ExitStack) -> dict:
    if (not isinstance(event, dict) or event.get("hook_event_name") != "Stop"
            or type(event.get("stop_hook_active")) is not bool
            or any(event.get(field) is not None for field in ("agent_id", "agent_type", "agent_transcript_path"))):
        return {}
    nested = event["stop_hook_active"]
    if nested and not isinstance(event.get("last_assistant_message"), str):
        return {}

    session = event.get("session_id")
    if os.environ.get("CODEX_THREAD_ID", session) != session:
        return {}
    for field in ("session_id", "turn_id"):
        validate_reference({"host": "codex", "agent_id": event.get(field)}, field)
    pm_id = "codex:" + session
    root = _project_directory(event.get("cwd"))
    if not _same_directory(root, Path.cwd()):
        raise TaskGraphError("Stop cwd is not the current physical workspace")

    # 使用本次官方 Hook 所加载的物理包，避免父进程残留其他版本的资源路径。
    os.environ[PLUGIN_ENV] = str(PLUGIN)
    snapshots = task_pool.registered_tasks(root, pm_id, historical_observation=True)
    if any(item.task.get("agent_ref") and item.task["state"] in ("RUNNING", "QA") for item in snapshots):
        task_pool.archive_stop_acceptances(root, pm_id, cwd=root, snapshots=snapshots)
    follow_up = {}
    for snapshot in snapshots:
        task = snapshot.task
        ref = task.get("agent_ref")
        # RUNNING 仍可能只是历史登记或尚未收尾。这里只决定是否提醒 PM 核对，
        # 不读取聊天历史、不推定最新修订已交付，也不消费任何子代理文本。
        if (not nested and task["task_type"] in {"read_only", "evidence"} and task["state"] == "RUNNING"
                and not task.get("withdrawal") and not task.get("agent_retired")
                and ref and ref["host"] == "codex" and ref["agent_id"] != session):
            follow_up = continuation(root, pm_id, task["request_id"])
            break
    # 没有 Full 实施时保留原来的轻量路径。两种待办共存时一同提示，避免首轮只收
    # 后台结果，下一轮又被 stop_hook_active 安全条件抑制而漏掉独立审查。
    if any(item.task["workflow_level"] == "Full" and item.task["task_type"] == "writer"
           for item in snapshots):
        # 续行后的最终答复可能首次包含完整报告行。仍核对报告，只在首次 Stop 提示。
        reminder = task_pool.qa_reminder(root, pm_id, codex_stop=event, output=output)
        if reminder:
            if follow_up:
                follow_up["reason"] += " " + reminder
            else:
                follow_up = {"decision": "block", "reason": reminder}
    return follow_up


def main() -> int:
    event = None
    try:
        body = sys.stdin.buffer.read(MAX_EVENT_BYTES + 1)
        if len(body) > MAX_EVENT_BYTES:
            raise ValueError("Stop event exceeds the input limit")
        event = records.decode(body)
        # 并发 Stop 或签收可能短暂持有原槽锁。只对锁冲突限时重读当前事实，
        # 不重试任何派发或结算。先前已记下的同一阻断不会再次写入。
        deadline = time.monotonic() + 0.5
        while True:
            try:
                with ExitStack() as delivery:
                    output = reconcile(event, delivery)
                    print(json.dumps(output, ensure_ascii=False), flush=True)
                return 0
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.025)
    except (ValueError, OSError, RecursionError):
        # Codex 显示信号但允许该轮结束。底层报错可能含私有记录路径或模型文本。
        output = {} if isinstance(event, dict) and event.get("stop_hook_active") is True else {
            "systemMessage": POOL_UNAVAILABLE}
    print(json.dumps(output, ensure_ascii=False))
    return 0


if __name__ in ("__main__", "__runtime_hook__"):
    raise SystemExit(main())
