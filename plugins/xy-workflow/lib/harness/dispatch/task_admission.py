"""Proposal snapshot digest and display helpers.

Natural-language intent and confirmation understanding belongs to the PM model,
while Harness enforces native human-turn provenance, frozen scope snapshots,
locks, skills, standards and independent QA receipts.
"""

from lib.harness.task_graph.records import json_digest as _digest


def _inception_reply(plan):
    parts = ["确认立项"]
    if plan["prototype_route"]:
        parts.append(plan["prototype_route"])
    if plan["conflicts"]:
        parts.append("按已说明的冲突安排执行")
    return "，".join(parts)
