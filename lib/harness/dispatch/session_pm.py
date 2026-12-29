"""Current document preflight and historical PM reports."""
import os
import shlex

from lib.harness.dispatch import (
    session_flow, session_integration, session_storage, session_inception, user_decisions,
)
from lib.documents import document_projection
from lib.hosts import document_receipts
from lib.harness.task_graph import records
from lib.harness.task_graph.fields import SHA256_RE
from lib.harness.task_graph.model import TaskGraphError, require


_FINAL = {"closed", "consulted", "reverified"}


def _document_commands(root, pm, task, name, entry):
    from plugins import source_pack

    host = pm.partition(":")[0]
    locators = session_storage.document_locators(session_flow.user_storage_root(), root, pm)
    if locators is None:
        entry = entry or source_pack.SESSION_ENTRY
        locators = [(entry, source_pack.session_data(entry, host, pm, root, publish=False))]
    identity = ["--pm-id", pm] if host == "claude" else []
    return {shlex.join(["/bin/bash", "-p", str(package / "plugins/xy-harness"), "read",
                        "--session-data", str(locator), *identity,
                        "session-pm-check", "document", task["id"], name])
            for package, locator in locators}


def _previous_write(root, pm, task, name, generation, current, entry):
    """Allow corrections only with this generation's preflight and linked native Write receipts."""
    commands = _document_commands(root, pm, task, name, entry)
    return document_receipts.claude_previous_write(root, pm.partition(":")[2], name, generation, current,
                                                  task["document_baseline"][name], commands)


def _codex_previous_add(root, pm, task, name, generation, current, entry):
    """Only native completions establish success. Never evaluate exec input or trust tool output."""
    decision = task["controlled_document_projection"]
    if (decision["change_type"] != "added" or name not in task.get("reviewed_plans", {})
            or name not in task.get("drafts", {}) or task["document_baseline"][name] is not None
            or task["drafts"] != task["approval"]["scope"].get("drafts")):
        return False
    owner = pm.partition(":")[2]
    commands = _document_commands(root, pm, task, name, entry)
    reply = dict(id=task["id"], revision=task["revision"], status="documenting", path=name,
                 before=None, document_generation=generation)
    layout, _ = document_projection._scope(root, task.get("adapter", "project.yaml"), decision)
    siblings = {str(root / layout["project"])} if decision["project_index_update"] == "required" else set()
    return document_receipts.codex_previous_add(root, owner, name, current, commands, reply, siblings)


def _document(root, pm, tasks, task, name, *, entry=None):
    require(task["status"] == "documenting", "use session-documents after independent acceptance")
    pending = task["pending_projection"]
    planned = task["controlled_document_projection"]
    require(planned["change_type"] == "none" or pending == planned, "document decision changed")
    paths = document_projection.paths(root, task.get("adapter", "project.yaml"), pending)
    require(name in paths and paths <= task["document_baseline"].keys(), "outside reviewed document scope")
    require(session_flow._valid(root, pm, tasks, task), "acceptance is no longer current")
    session_integration.require_current(root, pm, tasks, task)
    # Check this leaf independently so a completed sibling change is allowed.
    expected = task["document_baseline"][name]
    path = root / name
    require(path.resolve() == path, "unsafe document target")
    current = records.file_digest(root, name) if os.path.lexists(path) else None
    token = task.get("document_generation") or task.get("guard", {}).get("token")
    require(token, "missing document generation")
    generation = records.digest(token.encode())
    if current != expected:
        verified = (pm.startswith("claude:") and current and _previous_write(root, pm, task, name, generation, current, entry)
                    or pm.startswith("codex:") and current and expected is None
                    and _codex_previous_add(root, pm, task, name, generation, current, entry))
        require(verified,
                "document changed since acceptance, preserve edits and reconcile the original Write receipt")
    return dict(path=name, before=current, document_generation=generation)


def _recheck(root, pm, tasks, task):
    """Separate current member evidence from the joint receipt in this plan read."""
    checked = {}
    group = session_integration._members(tasks, task) if task["status"] == "closed" else []
    stale = [member for member in group or [task]
             if not session_flow._valid(root, pm, tasks, member, checked)]
    joint = f"joint review [{', '.join(member['id'] for member in group)}]"
    if stale:
        details = []
        if all(member is not task for member in stale):
            details.append(f"{task['id']} individual evidence is current")
        for member in stale:
            if member["status"] not in _FINAL:
                details.append(f"{member['id']} is {member['status']}. "
                               f"Use session-pm-check recheck {task['id']} after member acceptance")
                continue
            review = member.get("review")
            digest = review.get("sha256") if isinstance(review, dict) else None
            reference = f" against review {digest}" if isinstance(digest, str) and SHA256_RE.fullmatch(digest) else ""
            details.append(f"{member['id']} revision {member['revision']} final evidence is no longer current. "
                           f"Check the originals and dependencies{reference}, then use session-pm-check recheck {member['id']}")
        if len(group) > 1:
            details.append(f"{joint} requires recheck")
        raise TaskGraphError(". ".join(details))
    if task["status"] == "closed":
        try:
            session_integration.require_current(root, pm, tasks, task, checked)
        except TaskGraphError as exc:
            raise TaskGraphError(f"Individual evidence is current. {joint} evidence failed verification. {exc}. "
                                 f"Use session-pm-check recheck {task['id']}", code=exc.code) from exc


def check(root, pm, args, *, recheck=False):
    """One read of the original PM plan. Unknown operations fail closed."""
    require(len(args) >= 2 and (args[0], len(args)) in {("document", 3), ("report", 2), ("recheck", 2)},
            "PM may check document TASK PATH, report TASK or recheck TASK only. Delegate execution and testing.")
    action, name = args[:2]
    with session_flow._plan(root, pm, write=False) as (state, _):
        tasks = state["tasks"]
        require(not state.get("recover_guard") and name in tasks, "unknown PM task or interrupted transition")
        task = tasks[name]
        result = dict(id=name, status=task["status"], revision=task["revision"])
        if action == "document":
            if user_decisions.has_architecture_draft(task):
                session_inception.verify_current_decision(root, pm, task, tasks, controls=state.get("decision_controls"))
            result.update(_document(root, pm, tasks, task, args[2]))
        else:
            require(task["status"] in _FINAL,
                    f"task is {task['status']}. Use --compact session-view for progress. "
                    "Check report only after closed, consulted or reverified")
            if task.get("acceptance_record"):
                result["acceptance_record"] = task["acceptance_record"]
            if action == "report" and not recheck:
                return result
            _recheck(root, pm, tasks, task)
            if task["status"] == "closed":
                from lib.harness.qa.acceptance_retention import observed_historical_copy
                if observed_historical_copy(name):
                    # 一次等价报告即给出原审核摘要，不必为此再查整份会话视图。
                    result["review"] = task["review"]["sha256"]
        return result
