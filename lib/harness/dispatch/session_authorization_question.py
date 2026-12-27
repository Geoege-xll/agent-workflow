"""保留原有提案拒绝异常和弹窗入口，宿主只提供选择事实。"""
from lib.runtime.contracts import TaskGraphError
from lib.skills.confirmation_questions import question_for, batch_question_for


class DecisionMismatch(TaskGraphError):
    """User input did not decide this proposal. Distinct from a technical failure."""
