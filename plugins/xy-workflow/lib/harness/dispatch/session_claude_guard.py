"""Observe Claude managed shared launches without duplicating host tool permissions."""
import os
from pathlib import Path
import sys

from lib.harness.dispatch import host_events, native_evidence, private_storage, session_native
from lib.harness.task_graph.model import require
from lib.harness.task_graph import records


def _hash(value):
    return records.digest(private_storage.json_body(value))


def _receipt(root, pm, kind, key, value, *, issue=False):
    from lib.harness.dispatch.session_flow import location
    path = location(root, pm) / ("pretool-" + _hash([kind, key]))
    body = _hash([str(root), private_storage.node_identity(root), pm, kind, key, value]).encode()
    if not issue:
        require(private_storage.read_private_bytes(path) == body, "missing or mismatched Claude PreToolUse: " + kind)
        return
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        require(False, "replayed Claude PreToolUse: " + kind)
    with os.fdopen(fd, "wb") as out:
        out.write(body)
        out.flush()
        os.fsync(out.fileno())
    private_storage.sync_directory(path.parent)


def _id(value):
    require(session_native.claude_tool_id(value), "missing Claude native tool ID")
    return value


def before_start(root, pm, event):
    """Record a verified foreground Harness session-start launch observation."""
    from lib.harness.dispatch.session_flow import _plan
    require(event["cwd"] == str(root), "shared Claude must start in the physical project")
    with _plan(root, pm, write=False) as (state, _):
        require(state["tasks"] and not state.get("recover_guard"), "no stable task to launch")
        _receipt(root, pm, "start", _id(event.get("tool_use_id")), event["tool_input"], issue=True)


def prototype_prefix(root):
    """An isolated, bytecode-free interpreter and this verified package only."""
    from lib.hosts import factory
    name = "lib/documents/validate_prototype_workspace.py"
    script = factory.ROOT / name
    python = Path(sys.executable).resolve(strict=True)
    require(factory.packaged_host(expected="claude", resources=(name,)) == "claude"
            and script.resolve(strict=True) == script and script.stat().st_nlink == 1
            and not script.is_relative_to(root) and not python.is_relative_to(root)
            and python.is_file() and os.access(python, os.X_OK),
            "cannot establish a trusted read-only Claude prototype validator outside the project")
    command = [str(python), "-ISB", "-X", "utf8", str(script), "."]
    if os.environ.get("CLAUDE_PLUGIN_DATA"):
        from plugins.runtime_store import plugin_data_root
        data = plugin_data_root("claude")
        require(not data.is_relative_to(root) and not root.is_relative_to(data),
                "Claude plugin data must be outside the project")
        return ["/usr/bin/env", "CLAUDE_PLUGIN_DATA=" + str(data), *command]
    return command


def reserve(root, pm, binding, data):
    owner = pm.partition(":")[2]
    pending = {}
    seen = set()

    def select(_, row):
        if not native_evidence._claude_main(row, owner, root):
            return
        blocks = row["message"].get("content")
        if not isinstance(blocks, list):
            return
        for block in blocks:
            if row["type"] == "assistant" and block.get("type") == "tool_use":
                cid = block.get("id")
                require(cid not in seen, "ambiguous Claude PM tool ID")
                seen.add(cid)
                if block.get("name") == "Bash":
                    pending[cid] = block["input"]
            elif row["type"] == "user" and block.get("type") == "tool_result":
                pending.pop(block.get("tool_use_id"), None)

    parent = host_events._prepared_parent("claude", owner)
    host_events._native_events(parent, select)
    candidates = []
    action = "session-integrate" if data.get("phase") == "start" else "session-start"
    from lib.harness.dispatch.harness_cli import claude_invocation
    for cid, args in pending.items():
        try:
            words, payload = claude_invocation(args["command"])
        except (ValueError, TypeError, KeyError):
            continue
        if words[-1:] == [action] and payload is not None and _hash(payload) == _hash(data):
            candidates.append((cid, args))
    require(len(candidates) == 1,
            "expected one pending shared Claude start with native PreToolUse "
            "(run the exact single SessionStart xy-harness Bash command alone without echo/&&/;/heredoc wrappers)")
    cid, args = candidates[0]
    _receipt(root, pm, "start", _id(cid), args)
    _receipt(root, pm, "reservation", cid, binding["marker"], issue=True)
    binding["claude_start"] = cid


def launch(root, pm, binding, cid, args, *, issue=False):
    marker = binding["marker"]
    _receipt(root, pm, "reservation", binding["claude_start"], marker)
    _receipt(root, pm, "Agent", marker, [_id(cid), args], issue=issue)
