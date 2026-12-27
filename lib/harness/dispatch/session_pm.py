"""PM document evidence and Claude managed launch observation.

The native host owns ordinary tools. A successful check never replaces
session-bind, native tool permission or session-close.
"""
import os
import re
import shlex

from lib.harness.dispatch import (
    harness_cli, session_flow, session_integration,
    session_native,
)
from lib.documents import document_projection
from lib.hosts import host_events, document_receipts
from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError, require


def _previous_write(root, pm, task, name, generation, current, entry):
    """Allow corrections only with this generation's preflight and linked native Write receipts."""
    from plugins import source_pack

    owner = pm.partition(":")[2]
    entry = entry or source_pack.SESSION_ENTRY
    record = source_pack.session_data(entry, "claude", pm, root, publish=False)
    command = shlex.join(["/bin/bash", "-p", str(entry / "plugins/xy-harness"), "read",
                          "--session-data", str(record), "--pm-id", pm,
                          "session-pm-check", "document", task["id"], name])
    return document_receipts.claude_previous_write(root, owner, name, generation, current,
                                                  task["document_baseline"][name], command)


def _codex_previous_add(root, pm, task, name, generation, current, entry):
    """Only native completions establish success. Never evaluate exec input or trust tool output."""
    from plugins import source_pack

    decision = task["controlled_document_projection"]
    if (decision["change_type"] != "added" or name not in task.get("reviewed_plans", {})
            or name not in task.get("drafts", {}) or task["document_baseline"][name] is not None
            or task["drafts"] != task["approval"]["scope"].get("drafts")):
        return False
    owner = pm.partition(":")[2]
    entry = entry or source_pack.SESSION_ENTRY
    record = source_pack.session_data(entry, "codex", pm, root, publish=False)
    command = shlex.join(["/bin/bash", "-p", str(entry / "plugins/xy-harness"), "read",
                          "--session-data", str(record), "session-pm-check", "document", task["id"], name])
    reply = dict(id=task["id"], revision=task["revision"], status="documenting", path=name,
                 before=None, document_generation=generation)
    layout, _ = document_projection._scope(root, task.get("adapter", "project.yaml"), decision)
    siblings = {str(root / layout["project"])} if decision["project_index_update"] == "required" else set()
    return document_receipts.codex_previous_add(root, owner, name, current, command, reply, siblings)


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


def check(root, pm, args):
    """One read of the original PM plan. Unknown operations fail closed."""
    require(len(args) >= 2 and (args[0], len(args)) in {("document", 3), ("report", 2)},
            "PM may check document TASK PATH or report TASK only. Delegate execution and testing.")
    action, name = args[:2]
    with session_flow._plan(root, pm, write=False) as (state, _):
        tasks = state["tasks"]
        require(not state.get("recover_guard") and name in tasks, "unknown PM task or interrupted transition")
        task = tasks[name]
        result = dict(id=name, status=task["status"], revision=task["revision"])
        if action == "document":
            result.update(_document(root, pm, tasks, task, args[2]))
        else:
            require(task["status"] in {"closed", "consulted", "reverified"},
                    f"task is {task['status']}. Use --compact session-view for progress. "
                    "Check report only after closed, consulted or reverified")
            require(session_flow._valid(root, pm, tasks, task),
                    "final evidence is no longer current. Use session-view to inspect required rechecks")
            if task["status"] == "closed":
                session_integration.require_current(root, pm, tasks, task)
        return result


def managed_launch_event(event):
    """Recognize only Harness launch attempts, not ordinary shell commands."""
    tool, args = event.get("tool_name"), event.get("tool_input")
    if not isinstance(args, dict):
        return False
    if tool == "Agent":
        return any(isinstance(value, str) and re.search(r"\bxy-[0-9a-f]{32}\b", value)
                   for value in (args.get("description"), args.get("prompt")))
    command = args.get("command")
    return (tool == "Bash" and isinstance(command, str)
            and "xy-harness" in command
            and ("session-start" in command or "session-integrate" in command))


def observe_claude_launch(root, cwd, pm, entry, record, event):
    """Capture shared reservation evidence. The host executes and authorizes tools."""
    tool, args = event["tool_name"], event["tool_input"]
    if tool == "Bash":
        try:
            words, payload = harness_cli.claude_invocation(args["command"])
        except ValueError:
            # The actual executable validates its arguments and cannot reserve
            # a shared launch without a verified pending start observation.
            return
        prefix = ["/bin/bash", "-p", str(entry / "plugins/xy-harness"), "write",
                  "--session-data", str(record), "--pm-id", pm]
        if words[:len(prefix)] != prefix or payload is None:
            return
        tail = words[len(prefix):]
        if tail[:1] == ["--compact"]:
            tail = tail[1:]
        if ((tail == ["session-start"] or tail == ["session-integrate"] and payload.get("phase") == "start")
                and not {"isolated_workspace", "codex_resume"} & payload.keys()):
            from lib.harness.dispatch import session_claude_guard
            session_claude_guard.before_start(root, pm, event)
        return
    # Only a current reserved shared launch needs a pre-execution observation.
    # Native selection, lifecycle, and all ordinary Agent calls remain with Claude.
    with session_flow._plan(root, pm, write=False) as (state, _):
        for job in session_integration.jobs(state["tasks"]):
            if job["status"] != "starting":
                continue
            binding = job["binding"]
            if binding.get("reuse") or not binding.get("shared_workspace"):
                continue
            marker = binding["marker"]
            if marker not in (args.get("description"),) and args.get("prompt") != session_native.prompt(marker, binding["kind"]):
                continue
            expected = dict(binding["profile"]["native_arguments"], prompt=session_native.prompt(marker, binding["kind"]))
            actual = {key: value for key, value in args.items() if key not in {"description", "run_in_background"}}
            if "cwd" in actual:
                expected["cwd"] = binding["workspace"]
            require(actual == expected and cwd == root, "shared Claude launch does not match the reserved role")
            require(not state.get("recover_guard") and session_flow.execution_current(root, pm, state, job),
                    "stale managed launch dependencies")
            from lib.harness.dispatch import session_claude_guard
            session_claude_guard.launch(root, pm, binding, event.get("tool_use_id"), args, issue=True)
            return
