"""PM document evidence and Claude managed launch observation.

The native host owns ordinary tools. A successful check never replaces
session-bind, native tool permission or session-close.
"""
import os
import re
import shlex

from lib.harness.dispatch import (
    document_projection, harness_cli, host_events, native_evidence, session_flow, session_integration,
    session_native,
)
from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError, require


def _previous_write(root, pm, task, name, generation, current, entry):
    """Allow corrections only with this generation's preflight and linked native Write receipts."""
    from plugins import source_pack

    owner = pm.partition(":")[2]
    log = host_events._prepared_parent("claude", owner)
    target = str(root / name)
    entry = entry or source_pack.SESSION_ENTRY
    record = source_pack.session_data(entry, "claude", pm, root, publish=False)
    command = shlex.join(["/bin/bash", "-p", str(entry / "plugins/xy-harness"), "read",
                          "--session-data", str(record), "--pm-id", pm,
                          "session-pm-check", "document", task["id"], name])
    pending = {}
    seen = set()
    before = task["document_baseline"][name]
    ready = written = False

    def select(_, row):
        nonlocal before, ready, written
        if not native_evidence._claude_main(row, owner, root):
            return
        blocks = row["message"].get("content")
        if not isinstance(blocks, list):
            return
        for block in blocks:
            if row["type"] == "assistant" and block.get("type") == "tool_use":
                args = block.get("input", {})
                check = False
                if block.get("name") == "Bash" and isinstance(args.get("command"), str):
                    try:
                        check = harness_cli.claude_invocation(args["command"]) == harness_cli.claude_invocation(command)
                    except ValueError:
                        pass
                write = ready and block.get("name") == "Write" and args.get("file_path") == target
                if check or write:
                    cid = block["id"]
                    require(cid and cid not in seen, "ambiguous PM document tool")
                    seen.add(cid)
                    pending[cid] = row["uuid"], check, args.get("content")
                    return "call"
            if row["type"] == "user" and block.get("type") == "tool_result" and block.get("tool_use_id") in seen:
                cid = block["tool_use_id"]
                require(cid in pending, "duplicate PM document result")
                uuid, check, content = pending.pop(cid)
                require((row.get("sourceToolAssistantUUID") or row.get("parentUuid")) == uuid,
                        "wrong PM document result")
                if block.get("is_error") is not False:
                    return "error"
                result = row.get("toolUseResult", {})
                if check:
                    reply = records.decode(result["stdout"])
                    ready = (reply.get("document_generation") == generation and reply.get("path") == name
                             and reply.get("before") == before)
                else:
                    require(ready and result.get("filePath") == target and isinstance(content, str)
                            and result.get("content") == content, "unverified PM document write")
                    original = result["originalFile"]
                    require((None if original is None else records.digest(original.encode())) == before,
                            "intervening document change")
                    before = records.digest(content.encode())
                    ready, written = False, True
                return "result"

    host_events._native_events(log, select, limit=1024)
    return written and before == current


def _codex_add_patch(raw, item, target, current, siblings):
    """Match a single literal Add, optionally accompanied by a projected index update."""
    prefix, suffix = "text(await tools.apply_patch(", "));"
    if not raw.startswith(prefix) or not raw.endswith(suffix):
        return False
    patch = records.decode(raw[len(prefix):-len(suffix)])
    changes = item["changes"]
    added = changes[target]
    if (not isinstance(patch, str) or not isinstance(added, dict) or added.get("type") != "add"
            or set(added) != {"type", "content"} or item.get("stderr") != ""
            or item.get("status") != "completed"):
        return False
    content = added["content"]
    if (not isinstance(content, str) or not content.endswith("\n")
            or records.digest(content.encode()) != current):
        return False
    lines = ["*** Begin Patch", "*** Add File: " + target]
    lines.extend("+" + line for line in content[:-1].split("\n"))
    output = "Success. Updated the following files:\nA " + target + "\n"
    for path, update in changes.items():
        if path == target:
            continue
        if (path not in siblings or update.get("type") != "update" or update.get("move_path") is not None
                or set(update) != {"type", "unified_diff", "move_path"}):
            return False
        diff = update["unified_diff"].splitlines()
        if (not diff or not re.fullmatch(r"@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@", diff[0])
                or not all(line.startswith((" ", "+")) for line in diff[1:])):
            return False
        lines.extend(["*** Update File: " + path, "@@", *diff[1:]])
        output += "M " + path + "\n"
    return item.get("stdout") == output and patch == "\n".join([*lines, "*** End Patch"])


def _codex_previous_add(root, pm, task, name, generation, current, entry):
    """Only native completions establish success. Never evaluate exec input or trust tool output."""
    from plugins import source_pack

    decision = task["controlled_document_projection"]
    if (decision["change_type"] != "added" or name not in task.get("reviewed_plans", {})
            or name not in task.get("drafts", {}) or task["document_baseline"][name] is not None
            or task["drafts"] != task["approval"]["scope"].get("drafts")):
        return False
    owner = pm.partition(":")[2]
    if not host_events.SESSION_UUID.fullmatch(owner):
        raise TaskGraphError("native lookup requires the original PM session UUID")
    logs = sorted(host_events._child_rollouts(owner))
    if not logs:
        raise host_events.NativeResultPending("await the original PM log")
    entry = entry or source_pack.SESSION_ENTRY
    record = source_pack.session_data(entry, "codex", pm, root, publish=False)
    command = shlex.join(["/bin/bash", "-p", str(entry / "plugins/xy-harness"), "read",
                          "--session-data", str(record), "session-pm-check", "document", task["id"], name])
    reply = dict(id=task["id"], revision=task["revision"], status="documenting", path=name,
                 before=None, document_generation=generation)
    target = str(root / name)
    layout, _ = document_projection._scope(root, task.get("adapter", "project.yaml"), decision)
    siblings = {str(root / layout["project"])} if decision["project_index_update"] == "required" else set()
    ready = patch = None
    written = False
    seen = set()

    def select(number, row):
        nonlocal ready, patch, written
        if number == 0:
            native_evidence._pm_metadata(row, owner, root)
            return "origin"
        require(row.get("type") != "session_meta", "ambiguous PM identity")
        payload = row.get("payload")
        if row.get("type") == "token_usage_record":
            return
        previous, patch = patch, None
        if not isinstance(payload, dict):
            return
        if row.get("type") == "response_item" and payload.get("type") == "custom_tool_call":
            if ready and not written and payload.get("name") == "exec" and payload.get("status") == "completed":
                patch = payload["input"].strip()
                return "call"
            return
        if row.get("type") != "event_msg" or payload.get("type") != "item_completed":
            return
        item = payload["item"]
        kind = item.get("type")
        if kind == "CommandExecution" and item.get("command") == ["/bin/zsh", "-lc", command]:
            if (item.get("cwd") not in (str(root), root.as_uri()) or item.get("source") != "unified_exec_startup"
                    or item.get("status") != "completed" or type(item.get("exit_code")) is not int
                    or item["exit_code"] != 0):
                return
            result = records.decode(item["aggregated_output"])
            if result != reply or type(result["revision"]) is not int:
                return
            require(not ready and not written, "ambiguous Codex document check")
            ready = payload["turn_id"], payload["completed_at_ms"]
        elif kind == "FileChange" and target in item["changes"]:
            require(ready and not written and previous and payload["turn_id"] == ready[0]
                    and payload["started_at_ms"] >= ready[1]
                    and _codex_add_patch(previous, item, target, current, siblings),
                    "unverified Codex document addition")
            written = True
        else:
            return
        require(payload.get("thread_id") == owner and host_events.SESSION_UUID.fullmatch(payload["turn_id"])
                and type(payload["started_at_ms"]) is int and type(payload["completed_at_ms"]) is int
                and 0 < payload["started_at_ms"] <= payload["completed_at_ms"]
                and isinstance(item["id"], str) and item["id"] and item["id"] not in seen,
                "wrong Codex document receipt")
        seen.add(item["id"])
        return kind

    try:
        for log in logs:
            patch = None
            host_events._native_events(log, select, limit=1024)
    except (KeyError, TypeError, AttributeError, ValueError, RecursionError):
        return False
    if not written or records.file_digest(root, name) != current:
        return False
    return True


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
