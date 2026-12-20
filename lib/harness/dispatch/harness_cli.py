"""固定宿主入口的 PM 命令适配。业务准入、凭据、锁和原件仍归原 CLI 所有。"""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import shlex
from uuid import RFC_4122, UUID


READ = frozenset({
    "permissions", "source", "resume-view", "view", "status", "inspect", "evidence-view",
    "recovery-diagnostics", "inspect-recovery", "claim-receipt", "batch-reports", "closeout", "codex-role-preflight",
    "preflight-qa-projection",
})
# 按动作可能发生的写入分组。recover 可归还执行名额，batch-report 可发布批次，
# claude-observation 可写出证据。它们即使本次只预览，也不放入只读入口。
WRITE = frozenset({
    "project-recovery", "prepare-permissions", "record-intake", "register", "prepare-agent", "prepare-writer",
    "claim", "cancel-preparation", "host-event", "task-refresh", "task-ack", "recover",
    "writer-to-qa", "settle-result", "settle-qa-result", "supplement-qa-standards",
    "release-execution", "resume-execution", "settle-undelivered", "arm-claude-observation",
    "claude-observation", "record-claude-notification", "prepare-batch-report", "batch-report",
    "record-batch-attempt", "finish-closeout", "archive", "view", "status",
})


def session_command(entry: Path, host: str, pm_id: str, *arguments: str,
                    session_project: Path | None = None) -> str:
    """SessionStart 发布定位记录，Stop 沿用原项目，均只生成只读命令。"""
    from lib.hosts.factory import packaged_host
    from plugins.source_pack import session_data

    launcher = "plugins/xy-harness"
    manifest = json.loads((entry / "sources.json").read_bytes())
    resources = ("lib/python_runtime.sh", "plugins/source_pack.py", launcher,
                 "hooks/session_start.py", "lib/harness/dispatch/harness_cli.py")
    packaged_host(entry, expected=host, provenance=manifest, resources=resources)
    if session_project is None and (len(arguments) < 2 or arguments[0] != "--project"):
        raise ValueError("Stop requires the original SessionStart project")
    project = session_project or Path(arguments[1])
    record = session_data(entry, host, pm_id, project, publish=session_project is not None)
    command = ["/bin/bash", "-p", str(entry / launcher), "read", "--session-data", str(record)]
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


def _pool_arguments(mode: str, action: str, arguments: list[str]) -> list[str]:
    # 下游 argparse 支持 --ro、--pm= 等缩写。拒绝所有身份参数前缀，禁止
    # 通过第二次解析覆盖上面的断言。其它参数仍只交给原动作解析，绝不经 Shell。
    reserved = ("--root", "--pm-id", "--project", "--all-pms")
    if mode == "read" and action in ("status", "view"):
        # 旧 CLI 的短视图要求 --receipt 并写入临时目录，保留给 write。
        reserved += ("--receipt",)
    for item in arguments:
        flag = item.partition("=")[0]
        if flag.startswith("--") and any(name.startswith(flag) for name in reserved):
            raise ValueError("scope override or disallowed option for this Harness action")
    if action == "host-event" and (not arguments or arguments[0] not in ("creation", "writer", "qa")):
        raise ValueError("host-event requires creation, writer or qa")
    return [action, *arguments]


def main(project: Path, metadata: dict, mode: str, argv: list[str]) -> int:
    """由 source_pack 校验实体和项目后调用。保留原命令的 stdin、输出和退出码。"""
    parser = argparse.ArgumentParser(prog=f"xy-harness {mode}", allow_abbrev=False)
    parser.add_argument("--project", action="append", default=[], help="assert the current physical project")
    parser.add_argument("--pm-id", action="append", default=[], help="current PM from SessionStart")
    parser.add_argument("action", choices=sorted({"read": READ, "write": WRITE}[mode]))
    parser.add_argument("arguments", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if args.project not in ([], [str(project)]) or len(args.pm_id) > 1:
        raise ValueError("project mismatch or repeated Harness identity")
    host = metadata["host"]
    pm_id = _identity(host, next(iter(args.pm_id), None))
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
            from lib.harness.dispatch import pool_storage

            inspect = pool_storage.permission_plan if args.action == "permissions" else pool_storage.prepare_permissions
            result = inspect(project)
        print(json.dumps(result, ensure_ascii=False))
        return 0

    from lib.harness.dispatch import pool_cli

    arguments = _pool_arguments(mode, args.action, args.arguments)
    return pool_cli.main([*arguments, "--root", str(project), "--pm-id", pm_id])
