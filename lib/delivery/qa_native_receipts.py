"""Bind a formal QA handoff digest to a current native Review completion."""

import re

from lib.delivery.writer_native_receipts import MAX_LINE, NativeResultPending, codex_completed_turn
from lib.harness.task_graph.model import TaskGraphError


VERDICT = re.compile(r"\[Audit result\] (PASS|FAIL)")
HANDOFF = re.compile(r"QA handoff SHA-256: ([a-f0-9]{64})")


def handoff_marker(text):
    """Project only the verdict and original formal handoff byte digest."""
    if not isinstance(text, str) or len(text) > MAX_LINE:
        return None
    lines = text.splitlines()
    if len(lines) < 2:
        return None
    verdict, sha = VERDICT.fullmatch(lines[0]), HANDOFF.fullmatch(lines[1])
    if verdict and sha:
        return {"verdict": verdict[1], "sha256": sha[1]}
    return None


def require_marker(marker, expected):
    if marker is None:
        raise NativeResultPending("await the bound Reviewer's current native terminal with the QA handoff digest")
    if marker != expected:
        raise TaskGraphError("native Review terminal identifies a different QA verdict or handoff SHA-256")


def codex_result(path, owner, agent, workspace, expected):
    final, proof = codex_completed_turn(path, owner, agent, workspace)
    require_marker(handoff_marker(final), expected)
    return proof
