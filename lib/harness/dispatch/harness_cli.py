"""固定宿主入口的 PM 命令适配。业务准入、凭据、锁和原件仍归原 CLI 所有。"""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shlex
import stat
import sys
from uuid import RFC_4122, UUID


READ = frozenset({"permissions", "source"})
WRITE = frozenset({"prepare-permissions"})
SESSION_READ = frozenset({"session-view", "session-parallel", "session-pm-check"})


def _registered_project(data, contexts):
    """A SessionStart locator is a veto only, never proof of an execution grant."""
    directory = data / "sessions"
    if not os.path.lexists(directory):
        return False
    if not data.is_absolute() or directory.resolve(strict=True) != directory:
        raise ValueError("unsafe SessionStart directory")
    info = directory.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("unsafe SessionStart directory")
    nodes = {(info.st_dev, info.st_ino)
             for path in contexts for info in (entry.stat() for entry in (path, *path.parents))}
    for file in directory.iterdir():
        if file.suffix != ".json":
            continue
        with os.fdopen(os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 65536
                    or info.st_uid != os.getuid() or info.st_mode & 0o077):
                raise ValueError("unsafe SessionStart record")
            body = stream.read(65537)
        if file.name != sha256(body).hexdigest() + ".json":
            raise ValueError("changed SessionStart record")
        try:
            value = json.loads(body)
            version, host, pm, _, identities = value[:5]
            _, (project, device, inode), storage = identities
            if ((version, len(value)) not in {(1, 5), (2, 6)} or host not in {"codex", "claude"} or not pm.startswith(host + ":")
                    or version == 2 and (not isinstance(value[5], str) or not re.fullmatch(r"[0-9a-f]{32}", value[5]))
                    or not Path(project).is_absolute() or storage[0] != str(data)):
                raise ValueError("invalid SessionStart binding")
        except (IndexError, TypeError, AttributeError) as exc:
            raise ValueError("invalid SessionStart record") from exc
        if any(path.is_relative_to(project) for path in contexts) or (device, inode) in nodes:
            return True
    return False


def managed_invocation(project=None):
    """Do not grant operator privileges for an omitted or malformed session locator."""
    if any(name in os.environ for name in ("CODEX_THREAD_ID", "CLAUDE_CODE_SESSION_ID",
                                           "CLAUDE_PROJECT_DIR", "CLAUDECODE")):
        return True
    contexts = {Path.cwd()}
    if project is not None:
        contexts.add(Path(project).resolve(strict=True))
    return any(_registered_project(Path(os.environ[name]), contexts)
               for name in ("PLUGIN_DATA", "CLAUDE_PLUGIN_DATA") if os.environ.get(name))


def pm_source_command(project, args):
    """Only inspection and package templates via the PM's SessionStart locator.

    Bootstrap calls this from the verified source bytes before runtime selection.
    Keep this predicate independent of local imports. The invoked command still
    verifies the package, full arguments, project and actual host permissions.
    """
    if not args:
        return False
    if args[0] in {"resource", "dispatch-preferences", "document-resources", "prototype-templates"}:
        return True
    if args[0] == "selected-skills":
        return (args[1:2] == ["read"] or args[1:] in (["check"], ["shared-reference", "locate"])
                or args[1:2] == ["query"] and len(args) >= 4)
    if args[0] == "apple-skills":
        return len(args) >= 2 and args[1] in {"read", "check"}
    if args[0] == "xy-web-guidance":
        query = args[2:] if args[1:2] == ["--"] else args[1:]
        return bool(query) and query[0] in {"search", "retrieve", "list"}
    if args[:3] != ["helper", "--project", str(project)] or len(args) < 4:
        return False
    for index, arg in enumerate(args[4:], start=4):
        option, equal, value = arg.partition("=")
        if option.startswith("--") and any(k.startswith(option) for k in ("--project", "--root")):
            if option != "--root" or (value if equal else next(iter(args[index+1:]), None)) != str(project):
                return False
    if args[3] in {"lib/documents/context_read.py", "lib/project/validate_project_config.py",
                   "lib/validate_project_docs.py"}:
        return True
    if len(args) == 4:
        return False
    return args[4] in {
        "lib/documents/knowledge.py": {"memory-screen"},
        "plugins/project_context.py": {"inspect"},
    }.get(args[3], ())


def session_command(entry: Path, host: str, pm_id: str, *arguments: str,
                    session_project: Path | None = None) -> str:
    """SessionStart 发布定位记录，后续只读命令沿用原项目。"""
    from lib.hosts.factory import packaged_host
    from plugins.source_pack import session_data

    launcher = "plugins/xy-harness"
    manifest = json.loads((entry / "sources.json").read_bytes())
    resources = ("lib/python_runtime.sh", "plugins/source_pack.py", launcher,
                 "hooks/session_start.py", "lib/harness/dispatch/harness_cli.py")
    packaged_host(entry, expected=host, provenance=manifest, resources=resources)
    if session_project is None and (len(arguments) < 2 or arguments[0] != "--project"):
        raise ValueError("Read command requires the original SessionStart project")
    project = session_project or Path(arguments[1])
    record = session_data(entry, host, pm_id, project, publish=session_project is not None)
    command = ["/bin/bash", "-p", str(entry / launcher), "read", "--session-data", str(record)]
    if host == "codex" and session_project is not None and arguments == ("session-view",):
        command.append("--compact")
    if host == "claude":
        command.extend(("--pm-id", pm_id))
    return shlex.join([*command, *arguments])


def _identity(host: str, asserted: str | None) -> str:
    # Codex 原 PM 必须是调用进程所在原生线程。Claude 的 Bash 工具未必带会话
    # 变量，此时只接收 SessionStart 明示的 PM。标识仅用于定位，不能代替原生回执。
    native = os.environ.get("CODEX_THREAD_ID" if host == "codex" else "CLAUDE_CODE_SESSION_ID")
    if host == "claude" and native is None and asserted:
        native = asserted.partition(":")[2]
    if not native:
        raise ValueError("current native PM identity required from SessionStart")
    parsed = UUID(native)
    pm_id = host + ":" + native
    if parsed.variant != RFC_4122 or str(parsed) != native or asserted not in (None, pm_id):
        raise ValueError("PM identity differs from the native session")
    return pm_id


def _compact_status(row):
    """Keep the same dispatch identity on task and joint-review status rows."""
    if "binding" not in row:
        return row
    binding = row["binding"]
    identity = {key: binding[key] for key in
                ("kind", "marker", "agent", "thread", "workspace", "reuse") if key in binding}
    return dict(row, binding=dict(identity, role=binding["profile"]["role"]))


def _compact_handoff(action, result, *, native_events=False, launch_transport="both"):
    """Project the verified reply for the PM without mutating the saved binding."""
    if action == "session-retry":
        # The designer receives the verified changes once, at bind.
        reply = dict(result)
        if feedback := reply.pop("rectifications", None):
            reply.update(review_id=feedback["review"]["review_id"], change_count=len(feedback["changes"]))
        return reply
    if action == "session-view":
        # Scheduling only. Keep every task and blocker, never feed this projection
        # back into authorization, handoff, recovery or receipt verification.
        joints = {task["id"]: task["integration"] for task in result["tasks"] if "integration" in task}
        rows = []
        for task in result["tasks"]:
            row = _compact_status(task)
            if "integration" in task:
                # Keep the roster and reviewer once on the lead, regardless of row order.
                # Every member retains its own status, retry action and receipt digest.
                job = task["integration"]
                lead = job.get("lead")
                if lead != task["id"] and job == joints.get(lead):
                    summary = {k: v for k, v in job.items() if k not in {"members", "binding"}}
                else:
                    summary = _compact_status(job)
                row = dict(row, integration=summary)
            rows.append(row)
        return dict(result, tasks=rows, compact=True)
    if action == "session-deliver":
        return _launch_transport(dict(result), launch_transport)
    if action == "session-start":
        profile = {k: v for k, v in result["profile"].items() if k != "resources"}
        reply = dict(result, profile=profile)
        if native_events and "app_server_turn" in reply:
            # The resident client submits the complete turn verbatim. CLI
            # resumes are a different transport and would duplicate the launch.
            reply.pop("cli_arguments", None)
            if _duplicate_cli_prompt(reply):
                reply.pop("cli_prompt")
            reply.pop("prompt", None)
            # The resident turn already carries the exact spawn arguments.
            # Retain the effective settings, provenance and Skill requirements.
            profile.pop("native_arguments", None)
            for key in ("external_skills", "skill_commands", "optional_unavailable"):
                if not profile.get(key):
                    profile.pop(key, None)
        return _launch_transport(reply, launch_transport)
    # Inline activation already contains the full role. In file mode the child
    # must read it from the verified private file before using any other tool.
    instructions = {k: v for k, v in result["instructions"].items() if k != "role_text"}
    reply = dict(result, instructions=instructions)
    if instructions.get("activation_file"):
        reply.pop("activation")
    return _launch_transport(reply, launch_transport)


def _duplicate_cli_prompt(reply):
    # The child's initial prompt alone cannot replace the parent's spawn or follow-up.
    prompt = reply.get("cli_prompt")
    turn = reply.get("app_server_turn")
    return (isinstance(prompt, str) and bool(prompt) and isinstance(turn, dict)
            and turn.get("input") == [{"type": "text", "text": prompt}])


def _launch_transport(reply, transport):
    if transport == "cli" and reply.get("cli_arguments") and _duplicate_cli_prompt(reply):
        reply.pop("app_server_turn", None)
    elif transport == "app-server" and _duplicate_cli_prompt(reply):
        reply.pop("cli_prompt")
        reply.pop("cli_arguments", None)
    return reply


def session_payload(raw):
    from lib.runtime.record_io import session_payload as decode_payload
    return decode_payload(raw)


def claude_invocation(command):
    from lib.hosts.dispatch_contract import claude_invocation as parse_invocation
    return parse_invocation(command)


def _historical_read(project, pm, args):
    from lib.delivery.archive_equivalence import archive_evidence
    from lib.harness.dispatch import session_flow, session_pm
    from lib.harness.qa.acceptance_retention import historical_evidence, historical_locator, locator_from_receipt
    from lib.runtime.contracts import require

    mappings = args.archive_equivalence
    reference = None
    if args.archive_equivalence_from_receipt:
        task, original = args.archive_equivalence_from_receipt[0]
        if original == "-":
            raw = sys.stdin.buffer.read(1048577)
        else:
            from lib.runtime.safe_text import material_read_scope, read_material
            path = Path(original)
            require(path.is_absolute() and str(path) == original and ".." not in path.parts,
                    "historical archive receipt requires a physical absolute file path")
            with material_read_scope():
                raw = read_material(path)
            require(raw is not None, "missing historical archive receipt")
        receipt = session_payload(raw)
        locator = locator_from_receipt(project, pm, task, receipt)
        reference = (task, locator["revision"])
        mappings = locator["mappings"]
    proofs = [archive_evidence(project, target, archive) for target, archive in mappings]
    with historical_evidence(proofs, task_reference=reference) as observations:
        if args.action == "session-view":
            result = session_flow.view(project, pm, recheck=True)
            rows = result["tasks"]
        else:
            result = session_pm.check(project, pm, args.arguments, recheck=True)
            rows = [result]
        if reference is not None:
            require(any((row["id"], row["revision"]) == reference for row in rows),
                    "historical archive locator task revision changed")
        for row in rows:
            if row["status"] == "closed" and row["id"] in observations:
                used = observations[row["id"]]
                row["historical_archive_equivalence"] = used
                # 回执只携带已实际使用的定位参数；下一次调用仍校验原计划和全部原件。
                row["historical_archive_locator"] = historical_locator(project, pm, row["id"], row["revision"],
                    [[proof["path"], proof["archive"]] for proof in used])
        return result


def main(project: Path, metadata: dict, mode: str, argv: list[str]) -> int:
    """由 source_pack 校验实体和项目后调用。保留原命令的 stdin、输出和退出码。"""
    parser = argparse.ArgumentParser(prog=f"xy-harness {mode}", allow_abbrev=False)
    parser.add_argument("--project", action="append", default=[], help="assert the current physical project")
    parser.add_argument("--pm-id", action="append", default=[], help="current PM from SessionStart")
    parser.add_argument("--native-events", action="store_true",
                        help="resident Codex client awaits child completions for session-start or session-parallel")
    parser.add_argument("--compact", action="store_true", help="reduce session-view/start/bind/retry or session-integrate start/bind output (Claude also accepts final delivery)")
    parser.add_argument("--archive-equivalence", action="append", nargs=2, default=[],
                        metavar=("EXPANDED_TREE", "FROZEN_ZIP"), help="verify an explicitly mapped historical copy on read")
    parser.add_argument("--archive-equivalence-from-receipt", action="append", nargs=2, default=[],
                        metavar=("TASK", "RECEIPT"), help="reuse exact mappings from an existing JSON receipt (absolute file or - for stdin)")
    parser.add_argument("--launch-transport", choices=("both", "cli", "app-server"), default="both",
                        help="compact Codex dispatch: select one complete launch transport when available")
    from lib.harness.dispatch import session_flow
    actions = READ | SESSION_READ if mode == "read" else WRITE | {"session-" + a for a in session_flow.ACTIONS}
    parser.add_argument("action", choices=sorted(actions))
    parser.add_argument("arguments", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if (args.archive_equivalence or args.archive_equivalence_from_receipt) and not (mode == "read" and (args.action == "session-view" or
            args.action == "session-pm-check" and args.arguments[:1] == ["report"])):
        raise ValueError("archive equivalence is restricted to historical view and report")
    if args.archive_equivalence_from_receipt and (args.archive_equivalence or len(args.archive_equivalence_from_receipt) != 1
            or args.action == "session-pm-check" and args.arguments != ["report", args.archive_equivalence_from_receipt[0][0]]):
        raise ValueError("select one historical archive locator and its original report task")
    compact_actions = {"session-view", "session-start", "session-bind", "session-integrate",
                       "session-deliver", "session-retry"}
    args.compact = args.compact and args.action in compact_actions
    if args.project not in ([], [str(project)]) or len(args.pm_id) > 1:
        raise ValueError("project mismatch or repeated Harness identity")
    host = metadata["host"]
    if args.launch_transport != "both" and (host != "codex"
            or args.action not in {"session-start", "session-bind", "session-integrate", "session-deliver"} or args.native_events):
        raise ValueError("CLI launch transport requires compact Codex dispatch without native events")
    if args.launch_transport != "both":
        args.compact = True
    if args.native_events and (host != "codex" or args.action not in {"session-start", "session-parallel"}):
        raise ValueError("native completion events require Codex session-start or session-parallel")
    pm_id = _identity(host, next(iter(args.pm_id), None))
    if args.action.startswith("session-"):
        compact_action = args.action
        native_events = args.native_events
        from lib.harness.dispatch import native_evidence
        inline = mode == "write" and host == "claude" and len(args.arguments) == 1
        if args.arguments and not inline and args.action not in {"session-parallel", "session-pm-check"}:
            raise ValueError("expected one JSON argument for Claude session writes or JSON on stdin")
        native_evidence._check_actor(project, pm_id, host)
        if args.archive_equivalence or args.archive_equivalence_from_receipt:
            result = _historical_read(project, pm_id, args)
        elif args.action == "session-pm-check":
            from lib.harness.dispatch import session_pm
            result = session_pm.check(project, pm_id, args.arguments)
        elif args.action == "session-parallel":
            result = session_flow.parallel_turn(project, pm_id, args.arguments, native_events=args.native_events)
        elif mode == "read":
            result = session_flow.view(project, pm_id)
        else:
            raw = args.arguments[0].encode() if inline else sys.stdin.buffer.read(1048577)
            try:
                payload = session_payload(raw)
                if (args.launch_transport != "both" and isinstance(payload, dict)
                        and payload.get("native_events", False) is not False):
                    raise ValueError("CLI launch transport requires compact Codex dispatch without native events")
                if args.action == "session-integrate" and args.compact:
                    if not isinstance(payload, dict) or payload.get("phase") not in {"start", "bind"}:
                        raise ValueError("compact integration requires phase start or bind")
                if args.action == "session-integrate" and isinstance(payload, dict) and payload.get("phase") in {"start", "bind"}:
                    compact_action = "session-" + payload["phase"]
                if args.action == "session-deliver" and args.compact and host != "claude":
                    raise ValueError("compact delivery requires Claude final delivery")
                if compact_action == "session-bind":
                    if not isinstance(payload, dict) or "_compact_claude_bind" in payload or "_compact_codex_bind" in payload:
                        raise ValueError("expected a binding object without internal options")
                    if args.compact and host in ("claude", "codex"):
                        payload[f"_compact_{host}_bind"] = True
                if args.native_events:
                    if not isinstance(payload, dict) or "native_events" in payload:
                        raise ValueError("expected one object with no duplicate event option")
                    payload["native_events"] = True
                result = session_flow.change(project, pm_id, args.action.removeprefix("session-"), payload)
                if host == "codex" and compact_action == "session-start":
                    # A validated JSON event request uses the same resident transport as the flag.
                    native_events = payload.get("native_events") is True
            except (KeyError, TypeError, AttributeError) as exc:
                raise ValueError("invalid session data or missing native evidence") from exc
        if args.compact:
            result = _compact_handoff(compact_action, result, native_events=native_events,
                                      launch_transport=args.launch_transport)
        print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
        return 0
    if args.action in {"source", "permissions", "prepare-permissions"}:
        if args.arguments:
            raise ValueError("this Harness action takes no additional arguments")
        if args.action == "source":
            manifest = Path(__file__).resolve().parents[3] / "sources.json"
            body = manifest.read_bytes()
            if json.loads(body) != metadata:
                raise ValueError("active package manifest changed")
            result = {"host": host, "plugin_version": metadata["plugin_version"],
                      "sources_sha256": sha256(body).hexdigest()}
        else:
            result = session_flow.permissions(project, pm_id, prepare=args.action == "prepare-permissions")
        print(json.dumps(result, ensure_ascii=False))
        return 0
    raise ValueError("unsupported Harness action")
