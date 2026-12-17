#!/usr/bin/env python3
"""插件薄入口：校验独立组件后只调用其安全命令，绝不导入配置核心。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

# -I 保证不受当前项目或 PYTHONPATH 注入；组件仓从启动器自身物理目录导入，
# 共用路径入口从组件仓已验证的物理包根导入。
sys.path.insert(0, str(Path(__file__).resolve().parent))
from component_store import (ComponentError, PRODUCT, descriptor, installed,
                             physical, prepare, private_directory, storage_parent)
from lib.runtime.platform_fs import user_storage_root
from product.release_channels import VERSION_SOURCE, version_from_bytes

BUILTIN_ROLE_NAME = re.compile(r"xy-[a-z][a-z0-9-]{0,63}")


class InputError(Exception):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse 默认会回显用户传入的敏感文本；公共诊断仅返回固定错误代码。
        raise InputError("invalid_arguments")


def arguments(argv):
    parser = Parser(description="原生 Agent 配置组件安全入口", allow_abbrev=False)
    parser.add_argument("action", nargs="?", choices=("open", "status", "doctor", "rebind"), default="open")
    location_arguments(parser)
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--artifact", type=Path)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)
    if args.action != "open" and (args.prepare or args.artifact is not None or args.no_browser):
        raise InputError("invalid_arguments")
    if args.artifact is not None and not args.prepare:
        raise InputError("preparation_confirmation_required")
    if args.action == "rebind" and args.host != "codex":
        raise InputError("invalid_arguments")
    check_locations(args, args.artifact)
    return args


def location_arguments(parser):
    parser.add_argument("--host", required=True, choices=("codex", "claude", "antigravity"))
    parser.add_argument("--project", type=Path)
    parser.add_argument("--home", type=Path)


def check_locations(args, artifact=None):
    for path in (args.project, args.home, artifact):
        if path is not None and (not path.is_absolute() or ".." in path.parts):
            raise InputError("absolute_path_required")
    if args.project is not None and not args.project.is_dir():
        raise InputError("project_unavailable")


def packaged_descriptor(source):
    """运行时再核对同一物理插件的版本，拒绝单独替换的组件描述。"""
    data = descriptor(source / "plugins/maintenance/component.json")
    try:
        version = version_from_bytes(physical(source / VERSION_SOURCE).read_bytes())
    except (OSError, ValueError):
        raise ComponentError("invalid_descriptor") from None
    if data["version"] != version:
        raise ComponentError("invalid_descriptor")
    return data


def _codex_mcp_location(source, version):
    """Codex 本地市场的 stdio 进程可能没有 Hook 环境。只认当前已启用的物理缓存。"""
    import tomllib
    from plugins import runtime_store
    from product.command_identity import load_identity

    try:
        identity = load_identity(source)
        name, market = identity["plugin_name"], identity["marketplaces"]["local"]
        profile = source.parents[4]
        plugins = profile / "plugins"
        data = plugins / "data" / f"{name}-{market}"
        if (source != plugins / "cache" / market / name / version
                or os.environ.get("CODEX_HOME", str(profile)) != str(profile)
                or os.environ.get("PLUGIN_ROOT", str(source)) != str(source)
                or os.environ.get("PLUGIN_DATA", str(data)) != str(data)):
            raise ValueError
        for folder in (profile, plugins, plugins / "cache", source.parent.parent,
                       source.parent, plugins / "data", data):
            runtime_store._physical(folder, directory=True, private=True)

        def read(path):
            runtime_store._physical(path, private=True)
            if path.stat().st_size > 4 * 1024 * 1024:
                raise ValueError
            return path.read_bytes()

        config = tomllib.loads(read(profile / "config.toml").decode())
        entry = config["marketplaces"][market]
        if entry["source_type"] != "local" or config["plugins"][f"{name}@{market}"]["enabled"] is not True:
            raise ValueError
        origin = storage_parent(Path(entry["source"]))
        index = runtime_store._object(read(origin / ".agents/plugins/marketplace.json"))
        plugin, = [item for item in index["plugins"] if item["name"] == name]
        if (index["name"] != market or plugin["source"] != {"source": "local", "path": "./plugins/" + name}
                or origin.is_relative_to(plugins)):
            raise ValueError
        # 比对市场来源和物理缓存的完整载荷。仅相同版本或相同目录名不能证明来源一致。
        pin = hashlib.sha256(read(origin / "plugins" / name / "sources.json")).hexdigest()
        runtime_store._verify(source, {"versions": {"workflow": version},
                                       "runtime_sources_sha256": {"codex": pin}}, "codex")
        return data, {"CODEX_HOME": str(profile), "PLUGIN_DATA": str(data)}
    except (ValueError, KeyError, TypeError, IndexError, RuntimeError, OSError, RecursionError):
        raise ComponentError("unverified_codex_mcp_location") from None


def launch_mcp(argv):
    """只读核对实体插件和已准备组件，然后用相同进程启动 stdio。"""
    from lib.harness.task_graph.model import TaskGraphError
    from lib.hosts.factory import packaged_host

    parser = Parser(prog="xy-config mcp", add_help=False, allow_abbrev=False)
    location_arguments(parser)
    try:
        args = parser.parse_args(argv)
        check_locations(args)
        if sys.platform not in {"darwin", "linux"}:
            raise ComponentError("platform_paused")
        source = Path(__file__).resolve().parents[2]
        packaged_host(source, expected=args.host, resources=("plugins/maintenance/component.json",))
        data = packaged_descriptor(source)
        environment = {}
        if args.host == "codex" and args.home is None and "PLUGIN_DATA" not in os.environ:
            physical(Path(__file__).absolute())
            storage_root, environment = _codex_mcp_location(source, data["version"])
        else:
            storage_root = storage_parent(user_storage_root(args.home))
        root = storage_root / "components" / PRODUCT
        target = installed(root, data)
        if target is None:
            print("Native model settings: preparation_required. Prepare the matching component through the "
                  "explicit xy-config browser action.", file=sys.stderr)
            return 2
        # 直接复用已核验的解释器和组件入口。退出与取消由同一 stdio 进程负责，
        # 不捕获协议字节，也不建立浏览器服务、准备目录或选取当前工作目录为项目。
        command = [sys.executable, "-I", "-B", "-X", "utf8", str(target / "scripts/agent_config.py"),
                   "mcp", "--plugin-ui", "--host", args.host, "--preparation-source", str(source)]
        if args.host == "claude" and args.project is None and os.environ.get("CLAUDE_PROJECT_DIR"):
            candidate = Path(os.environ["CLAUDE_PROJECT_DIR"])
            if candidate.is_absolute() and candidate.is_dir() and candidate.resolve() == candidate and candidate != source:
                args.project = candidate
        for flag, value in (("--project", args.project), ("--home", args.home)):
            if value is not None:
                command.extend((flag, str(value)))
        os.execve(sys.executable, command, {**os.environ, **environment})
    except (InputError, ComponentError) as error:
        code = str(error)
    except (TaskGraphError, ValueError):
        code = "invalid_plugin_source"
    except OSError:
        code = "component_command_failed"
    print(f"Native model settings: {code}.", file=sys.stderr)
    return 1


def receipt(args, data, code, state="unavailable"):
    return {"schema_version": 1, "action": getattr(args, "action", "open"), "state": state, "code": code,
            "component": {"product": PRODUCT, "version": data.get("version"), "cli_protocol": 1, "service_protocol": 2},
            "service": {"state": "unknown"}, "location": {"host": getattr(args, "host", None),
                "scope": "project" if getattr(args, "project", None) else "global",
                "project": str(args.project) if getattr(args, "project", None) else None},
            "browser": {"state": "not_requested"}, "console_url": None, "launch_file": None,
            "diagnostics": [code]}


def project_definition_paths(value, project):
    """只投影明确项目或其祖先下的原生角色路径。"""
    if project is None or not isinstance(value, list) or not 1 <= len(value) <= 512:
        raise ValueError
    for entry in value:
        if (not isinstance(entry, str) or not 1 <= len(entry) <= 4096
                or any(ord(char) < 32 or ord(char) == 127 for char in entry)):
            raise ValueError
        path = Path(entry)
        if (not path.is_absolute() or str(path) != entry or ".." in path.parts
                or path.parent.parts[-2:] != (".codex", "agents") or not path.name.endswith(".toml")
                or not project.is_relative_to(path.parents[2])):
            raise ValueError
    return value


def project_definition_omission(value, project):
    if project is None or type(value) is not int or not 1 <= value <= 512:
        raise ValueError
    return value


def role_upgrade_inspection(value, project, version):
    reasons = {"missing_definition", "ambiguous_definition", "project_definition", "unmanaged_definition",
               "read_only_definition", "current_definition", "unknown_managed_template"}
    if (not isinstance(value, dict) or value.get("package_version") != version
            or not re.fullmatch(r"[0-9a-f]{64}", value.get("package_sha256", ""))
            or value.get("runtime_verified") is not False
            or not isinstance(value.get("definitions"), list) or len(value["definitions"]) > 64):
        raise ValueError
    definitions = []
    for row in value["definitions"]:
        if (not isinstance(row, dict) or not BUILTIN_ROLE_NAME.fullmatch(row.get("role", ""))
                or row.get("reason") not in reasons):
            raise ValueError
        definition = {"role": row["role"], "reason": row["reason"]}
        if "project_definitions" in row:
            definition["project_definitions"] = project_definition_paths(row["project_definitions"], project)
        if "project_definitions_omitted" in row:
            definition["project_definitions_omitted"] = project_definition_omission(
                row["project_definitions_omitted"], project)
        definitions.append(definition)
    return {"package_version": value["package_version"], "package_sha256": value["package_sha256"],
            "definitions": definitions, "runtime_verified": False}


def safe_response(raw, args, data):
    """只接受 P1 安全回执的固定结构；旧 console token URL 或任意异常输出一概不透传。"""
    try:
        value = json.loads(raw)
        expected = receipt(args, data, "")
        if (not isinstance(value, dict) or value.get("schema_version") != 1 or value.get("action") != args.action
                or not isinstance(value.get("service"), dict) or not isinstance(value.get("browser"), dict)
                or not isinstance(value.get("diagnostics"), list)
                or value.get("component", {}).get("product") != PRODUCT
                or value["component"].get("version") != data["version"]
                or value["component"].get("cli_protocol") != 1 or value["component"].get("service_protocol") != 2
                or value.get("location") != expected["location"]):
            raise ValueError
        # 后端自身保证字段脱敏；本层仍对整个回执拒绝 token/URL 片段，防旧接口误接入。
        if any(marker in raw.lower() for marker in ("#token", "token=", "bearer ")):
            raise ValueError
        url = value.get("console_url")
        if url is not None:
            from urllib.parse import urlsplit
            parsed = urlsplit(url)
            if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or parsed.username
                    or parsed.password or parsed.query or parsed.fragment or parsed.path != "/"):
                raise ValueError
        if args.action != "open" and value.get("launch_file") is not None:
            raise ValueError
        response = {key: value.get(key) for key in expected}
        if "native_preparation" in value:
            # 只投影已知计数及当前项目的同名角色诊断。
            preparation = value["native_preparation"]
            if not isinstance(preparation, dict) or type(preparation.get("supported")) is not bool:
                raise ValueError
            safe = {"supported": preparation["supported"]}
            if "status" in preparation:
                if preparation["status"] not in {"created", "unchanged", "failed"}:
                    raise ValueError
                safe["status"] = preparation["status"]
            if "runtime_verified" in preparation:
                if preparation["runtime_verified"] is not False:
                    raise ValueError
                safe["runtime_verified"] = False
            for key in ("created", "preserved"):
                if key in preparation:
                    if type(preparation[key]) is not int or preparation[key] < 0:
                        raise ValueError
                    safe[key] = preparation[key]
            for key, validate in (("project_role_conflicts", project_definition_paths),
                                  ("project_role_conflicts_omitted", project_definition_omission)):
                if key not in preparation:
                    continue
                conflicts = preparation[key]
                if (args.host != "codex" or not isinstance(conflicts, dict) or len(conflicts) > 64
                        or any(not BUILTIN_ROLE_NAME.fullmatch(role) for role in conflicts)):
                    raise ValueError
                safe[key] = {role: validate(item, args.project) for role, item in conflicts.items()}
            response["native_preparation"] = safe
        if "native_rebind" in value:
            summary = value["native_rebind"]
            if (args.action != "rebind" or not isinstance(summary, dict)
                    or set(summary) != {"status", "inspection"} or summary["status"] != "checked"):
                raise ValueError
            inspection = role_upgrade_inspection(summary["inspection"], args.project, data["version"])
            response["native_rebind"] = {"status": "checked", "inspection": inspection}
        if "native_role_upgrade" in value:
            if args.action != "doctor" or args.host != "codex":
                raise ValueError
            response["native_role_upgrade"] = role_upgrade_inspection(value["native_role_upgrade"], args.project, data["version"])
        return response
    except (ValueError, TypeError, KeyError, AttributeError):
        raise ComponentError("invalid_component_response") from None


def read_task_recovery(args):
    """只从启动器自身经宿主校验的完整包读取显式项目的各 PM 登记。"""
    from lib.hosts.factory import packaged_host

    source = Path(__file__).resolve().parents[2]
    packaged_host(source, expected=args.host, resources=("plugins/source_pack.py",))
    from plugins import source_pack

    if source_pack.ROOT != source:
        raise ValueError("different physical plugin source")
    source_pack.verify()
    project = source_pack._execution_context(args.project)
    # 复用 helper 的物理项目与内置规范读取上下文。任务池不需要虚构当前 PM 身份，
    # 也不信任配置组件回传的 preparation-source 或 task_recovery。
    key = "AGENT_WORKFLOW_PLUGIN_ROOT"
    previous = os.environ.get(key)
    os.environ[key] = str(source)
    try:
        from lib.harness.dispatch.task_pool import recovery_diagnostics

        return recovery_diagnostics(project)
    finally:
        if previous is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = previous


def task_recovery(args):
    """诊断失败也保留明确阻断；不把原始异常或意外回执当作安全输出。"""
    keys = ("records", "blockers", "historical_errors", "intake")
    try:
        value = read_task_recovery(args)
        if (not isinstance(value, dict) or set(value) != {"schema_version", *keys}
                or type(value["schema_version"]) is not int or value["schema_version"] != 1
                or any(not isinstance(value[key], list) or any(not isinstance(row, dict) for row in value[key])
                       for key in keys)):
            raise ValueError
        raw = json.dumps(value, ensure_ascii=False, allow_nan=False).lower()
        if any(marker in raw for marker in ("#token", "token=", "bearer ")):
            raise ValueError
        return value
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ImportError, RecursionError):
        return {"schema_version": 1, **{key: [] for key in keys}, "blockers": [
            {"reason": "task_recovery_unavailable", "next_action": "verify_current_plugin_and_registered_scope"}]}


def run(argv, *, component_root=None, descriptor_path=None, invoke=subprocess.run):
    """显式 --home 隔离用户根；测试也可只注入组件根来覆盖原有局部入口。"""
    args, data = None, {}
    recovery = None

    def finish(value, code):
        if recovery is not None:
            value["task_recovery"] = recovery
            if recovery["historical_errors"]:
                value["diagnostics"].append("task_recovery_historical_errors")
            if recovery["blockers"]:
                value["diagnostics"].append("task_recovery_blocked")
                if code == 0:
                    value["code"] = "task_recovery_blocked"
                    code = 1
        return value, code

    try:
        args = arguments(argv)
        if sys.platform not in {"darwin", "linux"}:
            raise ComponentError("platform_paused")
        if (__name__ == "__main__" and args.host == "codex" and args.home is None
                and "PLUGIN_DATA" not in os.environ):
            # 独立 CLI 进程中的浏览器与诊断入口复用 stdio 的本地市场校验。
            physical(Path(__file__).absolute())
            source = Path(__file__).resolve().parents[2]
            _, environment = _codex_mcp_location(source, packaged_descriptor(source)["version"])
            os.environ.update(environment)
        if args.project is not None and args.action in {"doctor", "rebind"}:
            recovery = task_recovery(args)
        source = Path(__file__).resolve().parents[2]
        data = descriptor(descriptor_path) if descriptor_path is not None else packaged_descriptor(source)
        if component_root is not None:
            root = physical(Path(component_root))
            state_root = root / "state"
        else:
            storage_root = storage_parent(user_storage_root(args.home))
            root = storage_root / "components" / PRODUCT
            state_root = storage_root / "state" / PRODUCT
        target = installed(root, data)
        if target is None and not args.prepare:
            value = receipt(args, data, "preparation_required", "preparation_required")
            return finish(value, 2)
        if target is None:
            target = prepare(root, data, args.artifact)

        # 物理来源固定在启动器自身；同源、宿主、组件版本共用一个状态槽。
        # 旧服务连接、锁与凭据不复制。显式 open 由独立组件在新槽正常握手。
        # 组件内部会 resolve --data-dir，此处先拒绝已有链接，防止错误接回旧槽。
        source_identity = "source-" + hashlib.sha256(str(source).encode("utf-8")).hexdigest()
        state = physical(state_root / args.host / data["version"] / source_identity, private=True)
        if args.action == "open":
            # 已发行组件只收紧 console 子目录。插件先惰性创建私有状态槽，
            # 避免独立组件的 parents=True 产生下次启动无法重新认证的上级目录。
            private_directory(state)
        # 原生定义、派发偏好和写入 CAS 仍使用唯一实际宿主配置根。
        command = ["bash", str(target / "scripts/agent_config.sh"), args.action, "--host", args.host,
                   "--data-dir", str(state), "--preparation-source", str(source)]
        for flag, value in (("--project", args.project), ("--home", args.home)):
            if value is not None:
                command.extend((flag, str(value)))
        if args.no_browser:
            command.append("--no-browser")
        # 固定 argv、不使用 shell=True；空格和以破折号开头的项目名均作为单个绝对路径。
        result = invoke(command, capture_output=True, text=True, timeout=40)
        if len(result.stdout) > 64 * 1024:
            raise ComponentError("invalid_component_response")
        value = safe_response(result.stdout, args, data)
        if result.returncode not in {0, 1, 2, 3}:
            raise ComponentError("component_command_failed")
        # exit3 是浏览器失败但服务仍 ready，完整保留私有打开入口，绝不重启或终止服务。
        return finish(value, result.returncode)
    except InputError as error:
        return finish(receipt(args, data, str(error)), 2)
    except ComponentError as error:
        return finish(receipt(args, data, str(error)), 1)
    except ValueError:
        return finish(receipt(args, data, "invalid_plugin_source"), 1)
    except (OSError, subprocess.TimeoutExpired):
        return finish(receipt(args, data, "component_command_failed"), 1)


def main():
    if sys.argv[1:2] == ["mcp"]:
        return launch_mcp(sys.argv[2:])
    report, code = run(sys.argv[1:])
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
