"""Session capacity."""

from __future__ import annotations

from lib.harness.task_graph.model import TaskGraphError


def require_slot(capacity: dict[str, int], active, *, writer: bool) -> None:
    """Only enforce explicit project limits. Native slots belong to the host."""
    if capacity is None:
        return
    expected = {"configured_subagents", "configured_writers", "host_available_subagents"}
    if not isinstance(capacity, dict) or set(capacity) - expected:
        raise TaskGraphError("capacity accepts optional configured_subagents/configured_writers")
    for name, value in capacity.items():
        minimum = 0 if name == "host_available_subagents" else 1
        if type(value) is not int or value < minimum:
            raise TaskGraphError(f"{name} must be integer >= {minimum}")
    if (("configured_subagents" in capacity and len(active) >= capacity["configured_subagents"])
            or (writer and "configured_writers" in capacity
                and sum(job["binding"]["kind"] == "writer" for job in active) >= capacity["configured_writers"])):
        raise TaskGraphError("no available native slot")
