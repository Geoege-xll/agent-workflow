"""Session capacity and physical resource identities."""

from __future__ import annotations

from dataclasses import dataclass

from lib.harness.task_graph.model import TaskGraphError


@dataclass(frozen=True)
class ResourceIdentity:
    """实际存在的每级节点身份，及从该节点到资源的名称语义后缀。

    文件系统读取只在 CLI 完成。同一 inode 的不同名称/硬链接共享空后缀；
    不存在路径以实际目录为锚点，仍能和该目录及其后代比较资源前缀。
    """

    anchors: tuple[tuple[tuple[int, int], tuple[str, ...]], ...]

    def overlaps(self, other: ResourceIdentity) -> bool:
        for left_node, left_suffix in self.anchors:
            for right_node, right_suffix in other.anchors:
                if left_node == right_node:
                    common = min(len(left_suffix), len(right_suffix))
                    if left_suffix[:common] == right_suffix[:common]:
                        return True
        return False


def require_slot(capacity: dict[str, int], active, *, writer: bool) -> None:
    """Apply the PM's tighter limits to the host's current free count.

    Only starting jobs need a reservation against that free count. A bound child
    already occupies a host slot, including while it waits for verified stop.
    """
    expected = {"configured_subagents", "configured_writers", "host_available_subagents"}
    if not isinstance(capacity, dict) or "host_available_subagents" not in capacity or set(capacity) - expected:
        raise TaskGraphError("capacity requires host_available_subagents and optional configured_subagents/configured_writers")
    for name, value in capacity.items():
        minimum = 0 if name == "host_available_subagents" else 1
        if type(value) is not int or value < minimum:
            raise TaskGraphError(f"{name} must be integer >= {minimum}")
    if (sum(job["status"] == "starting" for job in active) >= capacity["host_available_subagents"]
            or ("configured_subagents" in capacity and len(active) >= capacity["configured_subagents"])
            or (writer and "configured_writers" in capacity
                and sum(job["binding"]["kind"] == "writer" for job in active) >= capacity["configured_writers"])):
        raise TaskGraphError("no available native slot")
