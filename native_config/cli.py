"""独立原生配置入口：网页优先，脚本查询与可选 stdio MCP 共用同一核心。"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

from .contracts import HOSTS
from .console.lifecycle import open_console, public_console_result, run_console
from .transport import service_version, validate_location


def default_data_dir(home=None):
    """状态及恢复文件独立保存；不创建工作流安装、绑定或官方宿主配置。"""
    base = Path.home() if home is None else home
    if sys.platform == "darwin":
        return base / "Library" / "Application Support" / "NativeAgentConfig"
    data_home = base / ".local" / "share"
    if home is None:
        data_home = Path(os.environ.get("XDG_DATA_HOME", data_home))
    return data_home / "native-agent-config"


def serve(data_dir, host="codex", project=None, *, home=None, preparation_source=None, port=0, idle_timeout=1800):
    """只在 serve 入口装配 HTTP、核心服务和控制台生命周期。"""
    from .server import ConsoleServer
    from .service import ModelService

    def create_server():
        service = ModelService(data_dir=Path(data_dir), home=home, preparation_source=preparation_source)
        return ConsoleServer(service, port=port)

    return run_console(data_dir, host, project, create_server=create_server, idle_timeout=idle_timeout)


def candidate_parser(commands):
    group = commands.add_parser("candidate", help="只读核验候选或验证组件自建临时目录的登记与恢复")
    actions = group.add_subparsers(dest="candidate_action", required=True)
    for kind in ("preview", "observe", "trial-create", "trial-register", "trial-restore", "trial-close"):
        action = actions.add_parser(kind, allow_abbrev=False)
        if kind in ("preview", "observe", "trial-create"):
            action.add_argument("--candidate-dir", type=Path, required=True)
            action.add_argument("--manifest-sha256", required=True)
            for host in HOSTS:
                action.add_argument("--" + host + "-project", type=Path, required=True)
        if kind in ("trial-register", "trial-restore", "trial-close"):
            action.add_argument("--transaction", required=True)
        if kind == "observe":
            action.add_argument("--claude-home", type=Path, required=True, help="供官方只读列表查询使用的明确用户根")
        if kind not in ("preview", "observe"):
            action.add_argument("--confirm", required=True, help="上一阶段返回的预览或事务摘要")



def parser():
    result = argparse.ArgumentParser(description="独立三平台原生 Agent 配置服务（Python 3.11+）")
    commands = result.add_subparsers(dest="command", required=True)
    candidate_parser(commands)
    for command in ("console", "serve", "list", "resolve", "mcp", "open", "status", "doctor", "rebind"):
        sub = commands.add_parser(command)
        sub.add_argument("--data-dir", type=Path, default=None)
        sub.add_argument("--host", choices=HOSTS, default="codex")
        sub.add_argument("--project", default=None)
        sub.add_argument("--home", type=Path, default=None, help="明确选择原生配置根；测试请使用临时目录")
        sub.add_argument("--preparation-source", type=Path, default=None, help="显式绑定当前插件的物理准备来源；省略时不提供准备能力")
        if command in {"console", "open"}:
            sub.add_argument("--no-browser", action="store_true")
        elif command == "rebind":
            sub.add_argument("--confirm", metavar="预览摘要", help="确认应用同一来源、项目及文件快照的重绑预览")
        elif command == "serve":
            sub.add_argument("--port", type=int, default=0)
            sub.add_argument("--idle-timeout", type=int, default=1800)
        elif command == "list":
            sub.add_argument("--scope", choices=("global", "project"), default=None)
        elif command == "resolve":
            sub.add_argument("--role", required=True, help="list 返回的 opaque Agent ID")
        elif command == "mcp":
            sub.add_argument("--plugin-ui", action="store_true", help="使用官方插件模型设置界面")
    return result


def main(argv=None):
    argument_parser = parser()
    args = argument_parser.parse_args(argv)
    if args.command == "candidate":
        from .candidates.maintenance import execute as candidate_command
        result, code = candidate_command(args)
        print(json.dumps(result, ensure_ascii=False), flush=True)
        return code
    if args.command in {"open", "status", "doctor", "rebind"}:
        from .commands import execute
        result, exit_code = execute(args.command, args.data_dir or default_data_dir(), args.host,
                                    args.project, home=args.home, preparation_source=args.preparation_source,
                                    no_browser=getattr(args, "no_browser", False),
                                    confirm=getattr(args, "confirm", None))
        print(json.dumps(result, ensure_ascii=False), flush=True)
        return exit_code
    try:
        validate_location(args.host, args.project)
        service_version()
        # 不改环境变量；显式 home 仅作为当前业务实例参数，由子进程固定参数传递。
        home = args.home.expanduser().absolute() if args.home is not None else None
        private_home = home if args.command == "mcp" and args.plugin_ui else None
        data_dir = (args.data_dir or default_data_dir(private_home)).expanduser().resolve()
        if args.command == "console":
            print(json.dumps(open_console(data_dir, args.host, args.project,
                                          home=home, preparation_source=args.preparation_source, open_browser=not args.no_browser), ensure_ascii=False), flush=True)
            return 0
        if args.command == "serve":
            if not 0 <= args.port <= 65535 or not 0 <= args.idle_timeout <= 86400:
                argument_parser.error("端口须为0至65535，空闲秒数须为0至86400")
            return serve(data_dir, args.host, args.project, home=home, preparation_source=args.preparation_source, port=args.port, idle_timeout=args.idle_timeout)
        from .service import ModelService
        service = ModelService(data_dir=data_dir, home=home, preparation_source=args.preparation_source)
        if args.command == "list":
            scope = args.scope or ("project" if args.project else "global")
            print(json.dumps(service.context(args.host, scope=scope, project=args.project), ensure_ascii=False), flush=True)
            return 0
        if args.command == "resolve":
            print(json.dumps(service.resolve_subagent(args.host, args.role, project=args.project), ensure_ascii=False), flush=True)
            return 0
        from .mcp import run_stdio
        return run_stdio(service, data_dir=data_dir, host=args.host, project=args.project, home=home,
                         plugin_ui=args.plugin_ui)
    except (ValueError, OSError):
        # 不把异常中的项目路径、令牌、原配置或堆栈写到宿主诊断日志。
        print("原生配置服务请求失败：请检查完整配置服务包、参数、权限及现有服务版本；版本文件不可缺失。", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
