"""共享输入与原件校验的异常合同。"""

class TaskGraphError(ValueError):
    """Session authorization, resource guard, or workflow contract violation."""


def require(condition, message):
    if not condition:
        raise TaskGraphError(message)
