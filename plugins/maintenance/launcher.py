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
from component_store import (ComponentError, PRODUCT, descriptor, installed, installations,
                             physical, prepare, private_directory, storage_parent)
from lib.runtime.platform_fs import user_storage_root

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
    parser.add_argument("--confirm", metavar="预览摘要")
    args = parser.parse_args(argv)
    if args.action != "open" and (args.prepare or args.artifact is not None or args.no_browser):
        raise InputError("invalid_arguments")
    if args.artifact is not None and not args.prepare:
        raise InputError("preparation_confirmation_required")
    if (args.action == "rebind" and args.host != "codex") or (args.confirm is not None and
            (args.action != "rebind" or not re.fullmatch(r"[0-9a-f]{64}", args.confirm))):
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
        data = descriptor(source / "plugins/maintenance/component.json")
        storage_root = storage_parent(user_storage_root(args.home))
        root = storage_root / "components" / PRODUCT
        legacy_root = storage_root.parent / ".local/share/agent-workflow/components" / PRODUCT
        target, _ = installations(root, legacy_root, data)
        if target is None:
            print("Native model settings: preparation_required. Prepare the matching component through the "
                  "explicit xy-config browser action.", file=sys.stderr)
            return 2
        # 直接复用已核验的解释器和组件入口。退出与取消由同一 stdio 进程负责，
        # 不捕获协议字节，也不建立浏览器服务、准备目录或选取当前工作目录为项目。
        command = [sys.executable, "-I", "-B", "-X", "utf8", str(target / "scripts/agent_config.py"),
                   "mcp", "--plugin-ui", "--host", args.host]
        for flag, value in (("--project", args.project), ("--home", args.home)):
            if value is not None:
                command.extend((flag, str(value)))
        os.execv(sys.executable, command)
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


def role_upgrade_inspection(value, project):
    version = r"[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?"
    reasons = {"missing_definition", "ambiguous_definition", "project_definition", "unmanaged_definition",
               "read_only_definition", "current_definition", "untrusted_origin", "unknown_managed_template",
               "definition_format_unsupported", "rebind_available"}
    if (not isinstance(value, dict) or not re.fullmatch(version, value.get("package_version", ""))
            or not re.fullmatch(r"[0-9a-f]{64}", value.get("package_sha256", ""))
            or value.get("runtime_verified") is not False
            or not isinstance(value.get("definitions"), list) or len(value["definitions"]) > 64):
        raise ValueError
    definitions = []
    for row in value["definitions"]:
        if (not isinstance(row, dict) or not BUILTIN_ROLE_NAME.fullmatch(row.get("role", ""))
                or row.get("reason") not in reasons or ("previous_version" in row
                and not re.fullmatch(version, row["previous_version"])) or ("previous_source" in row
                and row["previous_source"] not in {"same_path", "present", "missing", "unreadable"})):
            raise ValueError
        definition = {key: row[key] for key in ("role", "reason", "previous_version", "previous_source") if key in row}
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
            for key in ("created", "preserved", "project_provided"):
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
                    or summary.get("status") not in ({"preview"} if args.confirm is None else {"applied", "unchanged"})
                    or not isinstance(summary.get("revision"), str) or not re.fullmatch(r"[0-9a-f]{64}", summary["revision"])
                    or not isinstance(summary.get("roles"), list) or len(summary["roles"]) > 64
                    or any(not isinstance(role, str) or not BUILTIN_ROLE_NAME.fullmatch(role)
                           for role in summary["roles"])):
                raise ValueError
            response["native_rebind"] = {key: summary[key] for key in ("status", "revision", "roles")}
            if "inspection" in summary:
                response["native_rebind"]["inspection"] = role_upgrade_inspection(summary["inspection"], args.project)
        if "native_role_upgrade" in value:
            if args.action != "doctor" or args.host != "codex":
                raise ValueError
            response["native_role_upgrade"] = role_upgrade_inspection(value["native_role_upgrade"], args.project)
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
        # 无项目、非预检动作或已确认写入的 rebind 不扫描任务历史；预检不依赖组件安装。
        if args.project is not None and (args.action == "doctor" or (args.action == "rebind" and args.confirm is None)):
            recovery = task_recovery(args)
        data = descriptor(descriptor_path or Path(__file__).resolve().with_name("component.json"))
        legacy_root = legacy_target = None
        if component_root is not None:
            root = physical(Path(component_root))
            state_root = root / "state"
            target = installed(root, data)
        else:
            storage_root = storage_parent(user_storage_root(args.home))
            root = storage_root / "components" / PRODUCT
            state_root = storage_root / "state" / PRODUCT
            legacy_root = storage_root.parent / ".local/share/agent-workflow/components" / PRODUCT
            target, legacy_target = installations(root, legacy_root, data)

        use_legacy = target is None and legacy_target is not None and args.action in {"status", "doctor"}
        if use_legacy:
            # 查询可运行经固定发行验证的旧载荷，但始终查询候选自身状态槽。
            target = legacy_target
        if target is None and not args.prepare:
            value = receipt(args, data, "preparation_required", "preparation_required")
            if legacy_target is not None:
                value["diagnostics"].append("legacy_inventory_migration_available")
            return finish(value, 2)
        if target is None:
            target = prepare(root, data, args.artifact, legacy_root=legacy_root)

        # 物理来源固定在启动器自身；同源、宿主、组件版本共用一个状态槽。
        # 旧服务连接、锁与凭据不复制。显式 open 由独立组件在新槽正常握手。
        # 组件内部会 resolve --data-dir，此处先拒绝已有链接，防止错误接回旧槽。
        source = Path(__file__).resolve().parents[2]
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
        if args.confirm is not None:
            command.extend(("--confirm", args.confirm))
        # 固定 argv、不使用 shell=True；空格和以破折号开头的项目名均作为单个绝对路径。
        result = invoke(command, capture_output=True, text=True, timeout=40)
        if len(result.stdout) > 64 * 1024:
            raise ComponentError("invalid_component_response")
        value = safe_response(result.stdout, args, data)
        if use_legacy:
            value["diagnostics"].append("legacy_inventory_migration_available")
        if result.returncode not in {0, 1, 2, 3}:
            raise ComponentError("component_command_failed")
        # exit3 是浏览器失败但服务仍 ready，完整保留私有打开入口，绝不重启或终止服务。
        return finish(value, result.returncode)
    except InputError as error:
        return finish(receipt(args, data, str(error)), 2)
    except ComponentError as error:
        return finish(receipt(args, data, str(error)), 1)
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
