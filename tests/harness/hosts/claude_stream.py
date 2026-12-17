"""Claude Code 隔离验证用的单轮 stream-json 对话，工具白名单仍由启动者设置。"""

import json
import math
import os
import select
import subprocess
import time
from collections.abc import Callable


def _identifier(event: dict, name: str) -> str:
    value = event.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"missing or invalid Claude {name}")
    return value


def _update_tasks(active: dict, event: dict) -> None:
    subtype = event.get("subtype")
    if subtype == "background_tasks_changed":
        # 原生快照覆盖全部在跑任务，可能先于 task_started。嵌套任务按自己的 ID 收尾。
        active.clear()
        for task in event["tasks"]:
            if not task.get("ambient"):
                active[_identifier(task, "task_id")] = task.get("run_id")
        return
    if subtype not in ("task_started", "task_updated", "task_notification"):
        return

    task_id = _identifier(event, "task_id")
    run_id = event.get("run_id")
    if run_id and task_id in active and active[task_id] and run_id < active[task_id]:
        # 同一 task_id 的 run_id 按启动顺序递增。旧轮转后台或结束均不改变新轮。
        return
    if subtype == "task_notification":
        if event.get("status") not in ("completed", "failed", "stopped"):
            raise ValueError("invalid Claude task_notification status")
        # 恢复执行可沿用 task_id，旧客户端或恢复时可能仅有 task_id。
        if run_id is None or active.get(task_id) in (None, run_id):
            active.pop(task_id, None)
    elif subtype == "task_started":
        # 前台工具本身阻塞调用者，只有转到后台时才需要等待通知。
        if not event.get("ambient") and event.get("is_backgrounded") is not False:
            active[task_id] = run_id
    elif event["patch"].get("is_backgrounded") is True:
        active[task_id] = run_id


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Claude stream deadline expired")
    return remaining


def _send(pipe, message: dict, deadline: float) -> None:
    data = memoryview((json.dumps(message) + "\n").encode())
    while data:
        if not select.select([], [pipe], [], _remaining(deadline))[1]:
            raise TimeoutError("Claude stdin blocked")
        data = data[os.write(pipe.fileno(), data):]


def _events(pipe, deadline: float):
    # 只等可读再 readline 仍可能卡在半行。直接按字节分帧，避免文本缓冲吞掉下一条权限请求。
    pending = bytearray()
    while True:
        if not select.select([pipe], [], [], _remaining(deadline))[0]:
            raise TimeoutError("Claude stdout stalled")
        chunk = os.read(pipe.fileno(), 65536)
        if not chunk:
            if pending:
                raise EOFError("incomplete Claude stream frame")
            return
        frames = chunk.split(b"\n")
        for frame in frames[:-1]:
            pending.extend(frame)
            event = json.loads(pending)
            pending.clear()
            if not isinstance(event, dict):
                raise ValueError("invalid Claude stream event")
            yield event
        pending.extend(frames[-1])


def run_stream(proc: subprocess.Popen, user_message: dict, on_event: Callable[[dict], None],
               *, timeout: float = 900) -> int:
    """接管新启动的 POSIX Claude 子进程及 stdin/stdout 管道，stderr 由调用方重定向。

    发送一条 user 消息，逐条交给同步日志回调。返回进程退出码，业务结果由调用者检查。
    超时秒数覆盖管道读写和进程退出。协议、管道或回调异常均终止并回收进程，原样上抛。
    """
    active = {}
    try:
        if not math.isfinite(timeout) or timeout <= 0 or user_message.get("type") != "user":
            raise ValueError("expected positive timeout and one Claude user message")
        deadline = time.monotonic() + timeout
        os.set_blocking(proc.stdin.fileno(), False)
        _send(proc.stdin, user_message, deadline)
        for event in _events(proc.stdout, deadline):
            kind = _identifier(event, "type")
            if kind == "system":
                _update_tasks(active, event)
                if active and proc.stdin.closed:
                    raise ValueError("Claude task after final result")
            elif kind == "control_request":
                # 不回显参数，不扩权。success 只表示协议响应已处理，内部决定固定拒绝。
                if proc.stdin.closed or event["request"].get("subtype") != "can_use_tool":
                    raise ValueError("late or unsupported Claude control request")
                _send(proc.stdin, {"type": "control_response", "response": {
                    "subtype": "success", "request_id": _identifier(event, "request_id"),
                    "response": {"behavior": "deny",
                                 "message": "Unplanned authorization. Stop this step and report."},
                }}, deadline)
            elif kind == "result" and not active and not proc.stdin.closed:
                # 首个 result 仅代表外层回复。通知后仍要处理该轮请求，直到新的 result。
                proc.stdin.close()
            on_event(event)
        if active or not proc.stdin.closed:
            raise EOFError("Claude exited before final result")
        try:
            return proc.wait(timeout=_remaining(deadline))
        except subprocess.TimeoutExpired:
            raise TimeoutError("Claude did not exit after final result") from None
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        proc.stdin.close()
        proc.stdout.close()
