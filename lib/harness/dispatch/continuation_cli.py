"""只读续用查询入口：复用原记录校验，并显式接收动作意图和当前工具能力。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from lib.harness.dispatch.continuation import CAPABILITIES, HOSTS, INTENTS, OBSERVED_STATES, continuation
from lib.harness.task_graph.cli import _execute, read_claude_event
from lib.harness.task_graph.model import TaskGraphError
from lib.delivery.worktree_policy import WorktreePolicyError
from lib.harness.task_graph.records import decode, read_record


def main() -> int:
    """按任务图与 Light 单包共用的记录合同读取和校验，再计算当前实例的续用建议。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--host", choices=HOSTS, required=True)
    parser.add_argument("--observed-state", choices=OBSERVED_STATES, required=True)
    parser.add_argument("--claude-event", type=Path, help="当前终止通知对应的同 ID 单条原生 JSON 事件")
    parser.add_argument("--intent", choices=INTENTS, default="observe")
    parser.add_argument("--capability", choices=CAPABILITIES, action="append", default=[])
    args = parser.parse_args()
    try:
        if args.claude_event and args.host != "claude":
            raise TaskGraphError("--claude-event applies only to Claude continuation")
        payload = decode(read_record(args.input))
        if not isinstance(payload, dict):
            raise TaskGraphError("task record must be a JSON object")
        _execute("validate", payload)
        # 无执行节点的讨论范围可以与原请求一起恢复。空图确实没有可续用的实例。
        tasks = [payload["task"]] if "task" in payload else payload["tasks"]
        selected = next((task for task in tasks if task["id"] == args.task_id), None)
        if selected is None:
            raise TaskGraphError("unknown task ID")
        result = continuation(selected, args.host, args.observed_state,
                              intent=args.intent, capabilities=args.capability,
                              claude_event=read_claude_event(args.claude_event))
    except (TaskGraphError, WorktreePolicyError, OSError, UnicodeError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    # 拒绝续用也是合法查询结果；exit 2 专用于无效输入，不把被阻止误报为执行失败。
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
