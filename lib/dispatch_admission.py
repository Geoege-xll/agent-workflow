"""3.1.5 已发布的准入导入路径，历史 pickle 也按此处的类名还原。"""

from typing import Any

from lib.harness.dispatch.admission import RecordView, ResourceIdentity, select_candidates


def task_key(record: RecordView, task: dict[str, Any]) -> dict[str, str]:
    return record.task_key(task)


def _paths(record: RecordView, task: dict[str, Any]) -> tuple[ResourceIdentity, ...]:
    return record.owned_resources(task)


def _overlap(left: ResourceIdentity, right: ResourceIdentity) -> bool:
    return left.overlaps(right)
