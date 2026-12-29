"""原生 PM 文档修订与前置核验的实际工具回执。"""
import re

from lib.hosts import host_events, pm_inputs
from lib.hosts.dispatch_contract import claude_invocation
from lib.runtime import record_io as records
from lib.runtime.contracts import TaskGraphError, require


def claude_previous_write(root, owner, name, generation, current, before, commands):
    invocations = [claude_invocation(command) for command in commands]
    log = host_events._prepared_parent("claude", owner)
    target = str(root / name)
    pending = {}
    seen = set()
    ready = written = False

    def select(_, row):
        nonlocal before, ready, written
        if not pm_inputs._claude_main(row, owner, root):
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
                        check = claude_invocation(args["command"]) in invocations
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


def codex_previous_add(root, owner, name, current, commands, reply, siblings):
    if not host_events.SESSION_UUID.fullmatch(owner):
        raise TaskGraphError("native lookup requires the original PM session UUID")
    logs = sorted(host_events._child_rollouts(owner))
    if not logs:
        raise host_events.NativeResultPending("await the original PM log")
    target = str(root / name)
    permitted_commands = {("/bin/zsh", "-lc", command) for command in commands}
    ready = patch = None
    written = False
    seen = set()

    def select(number, row):
        nonlocal ready, patch, written
        if number == 0:
            pm_inputs._pm_metadata(row, owner, root)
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
        if kind == "CommandExecution" and isinstance(item.get("command"), list) and tuple(item["command"]) in permitted_commands:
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
