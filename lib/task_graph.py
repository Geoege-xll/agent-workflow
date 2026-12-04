"""兼容已发布的任务图导入和历史序列化名称。"""

if not __package__:
    # 旧脚本从 lib 目录直接 import task_graph 时也要获得同一套类型和异常。
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lib.harness.task_graph.model import (
    EXCEPTIONAL_GATE_RE, SATISFIED_DEPENDENCY_STATES, SEMANTIC_LOCK_RE, SOLUTION_GATE_RE,
    VALID_STATES, VALID_TASK_TYPES, VISUAL_GATE_RE, WITHDRAWAL_STATES,
    Task, TaskGraphError, __all__, delivery_complete, downstream_tasks, effective_dispatch_capacity,
    qa_ready, ready_tasks, request_closure, validate_graph,
)
