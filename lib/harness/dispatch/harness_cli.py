"""固定宿主入口的 PM 命令适配。业务准入、凭据、锁和原件仍归原 CLI 所有。"""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import shlex
import sys
from uuid import RFC_4122, UUID


READ = frozenset({"permissions", "source"})
WRITE = frozenset({"prepare-permissions"})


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


def _compact_handoff(action, result, *, native_events=False):
    """Project the verified reply for the PM without mutating the saved binding."""
    if action == "session-view":
        # Scheduling only. Keep every task and blocker, never feed this projection
        # back into authorization, handoff, recovery or receipt verification.
        rows = []
        for task in result["tasks"]:
            row = dict(task)
            if "binding" in task:
                binding = task["binding"]
                row["binding"] = {key: binding[key] for key in
                                  ("kind", "marker", "agent", "thread", "workspace", "reuse") if key in binding}
                row["binding"]["role"] = binding["profile"]["role"]
            rows.append(row)
        return dict(result, tasks=rows, compact=True)
    if action == "session-start":
        profile = {k: v for k, v in result["profile"].items() if k != "resources"}
        reply = dict(result, profile=profile)
        if native_events and "app_server_turn" in reply:
            # The resident client submits the complete turn verbatim. CLI
            # resumes are a different transport and would duplicate the launch.
            reply.pop("cli_arguments", None)
            reply.pop("prompt", None)
            # The resident turn already carries the exact spawn arguments.
            # Retain the effective settings, provenance and Skill requirements.
            profile.pop("native_arguments", None)
            for key in ("external_skills", "skill_commands", "optional_unavailable"):
                if not profile.get(key):
                    profile.pop(key, None)
        return reply
    # Inline activation already contains the full role. In file mode the child
    # must read it from the verified sibling file before using any other tool.
    instructions = {k: v for k, v in result["instructions"].items() if k != "role_text"}
    reply = dict(result, instructions=instructions)
    if instructions.get("activation_file"):
        reply.pop("activation")
    return reply


def main(project: Path, metadata: dict, mode: str, argv: list[str]) -> int:
    """由 source_pack 校验实体和项目后调用。保留原命令的 stdin、输出和退出码。"""
    parser = argparse.ArgumentParser(prog=f"xy-harness {mode}", allow_abbrev=False)
    parser.add_argument("--project", action="append", default=[], help="assert the current physical project")
    parser.add_argument("--pm-id", action="append", default=[], help="current PM from SessionStart")
    parser.add_argument("--native-events", action="store_true",
                        help="resident Codex client awaits child completions for session-start or session-parallel")
    parser.add_argument("--compact", action="store_true", help="reduce output for session-view, session-start or session-bind")
    from lib.harness.dispatch import session_flow
    actions = READ | {"session-view", "session-parallel"} if mode == "read" else WRITE | {"session-" + a for a in session_flow.ACTIONS}
    parser.add_argument("action", choices=sorted(actions))
    parser.add_argument("arguments", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if args.compact and args.action not in {"session-view", "session-start", "session-bind"}:
        raise ValueError("compact output is only available for session-view, session-start and session-bind")
    if args.project not in ([], [str(project)]) or len(args.pm_id) > 1:
        raise ValueError("project mismatch or repeated Harness identity")
    host = metadata["host"]
    if args.native_events and (host != "codex" or args.action not in {"session-start", "session-parallel"}):
        raise ValueError("native completion events require Codex session-start or session-parallel")
    pm_id = _identity(host, next(iter(args.pm_id), None))
    if args.action.startswith("session-"):
        from lib.harness.dispatch import native_evidence
        from lib.harness.task_graph import records
        if args.arguments and args.action != "session-parallel":
            raise ValueError("session commands use only JSON stdin for writes")
        native_evidence._check_actor(project, pm_id, host)
        if args.action == "session-parallel":
            result = session_flow.parallel_turn(project, pm_id, args.arguments, native_events=args.native_events)
        elif mode == "read":
            result = session_flow.view(project, pm_id)
        else:
            raw = sys.stdin.buffer.read(1048577)
            if len(raw) > 1048576:
                raise ValueError("session payload exceeds 1 MiB")
            try:
                payload = records.decode(raw)
                if args.action == "session-bind":
                    if not isinstance(payload, dict) or "_compact_claude_bind" in payload or "_compact_codex_bind" in payload:
                        raise ValueError("expected a binding object without internal options")
                    if args.compact and host in ("claude", "codex"):
                        payload[f"_compact_{host}_bind"] = True
                if args.native_events:
                    if not isinstance(payload, dict) or "native_events" in payload:
                        raise ValueError("expected one object with no duplicate event option")
                    payload["native_events"] = True
                result = session_flow.change(project, pm_id, args.action.removeprefix("session-"), payload)
            except (KeyError, TypeError, AttributeError) as exc:
                raise ValueError("invalid session data or missing native evidence") from exc
        if args.compact:
            result = _compact_handoff(args.action, result, native_events=args.native_events)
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
