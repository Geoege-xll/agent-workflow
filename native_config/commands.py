"""维护启动器使用的安全 JSON 命令；鉴权材料只进入浏览器与私有链接文件。"""

from __future__ import annotations

import hashlib
import html
import importlib.util
import os
import re
from pathlib import Path, PurePosixPath
import secrets
import stat
import sys

from .console.lifecycle import (configuration_identity, open_console, open_local_browser,
                                public_console_result, runtime_state)
from .transport import PROTOCOL_VERSION, ROOT, parse_json, service_version, validate_location

CLI_PROTOCOL = 1
PRODUCT = "native-agent-config"
REQUIRED_FILES = {"native_config/VERSION", "native_config/cli.py", "native_config/commands.py",
                  "native_config/server.py", "native_config/service.py", "native_config/preparation.py",
                  "native_config/transport.py", "native_config/console/__init__.py",
                  "native_config/console/lifecycle.py", "native_config/console/browser_sessions.py",
                  "native_config/web/index.html",
                  "native_config/web/console.js", "native_config/web/console.css",
                  "native_config/web/connection.js", "native_config/web/native-definitions.js",
                  "templates/prototype/tool-theme.css", "templates/prototype/solid-glass-LICENSE.txt",
                  "scripts/agent_config.py", "scripts/agent_config.sh", "scripts/python_runtime.sh"}


class _PreparationFailed(Exception):
    """自动补齐失败的安全回执已写入命令结果。"""


def _diagnostic(code, message, severity="error"):
    """诊断文字来自固定模板，绝不拼入异常、连接正文或配置正文。"""
    return {"code": code, "severity": severity, "message": message}


def _regular_file(root, relative, *, limit=16 * 1048576):
    """只读取本组件内有界普通文件；来源检查不借软链读取组件外文件。"""
    path = root / relative
    for part in (path, *path.parents):
        if part == root:
            break
        if part.is_symlink():
            raise ValueError("组件来源包含符号链接")
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError("组件文件类型或大小无效")
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            body = stream.read(limit + 1)
        if len(body) > limit:
            raise ValueError("组件文件超限")
        return body
    finally:
        os.close(descriptor)


def _component(action):
    """doctor 核对发行 BUILD；源码树诚实标明开发来源，不能冒充已校验发行包。"""
    component = {"product": PRODUCT, "version": None, "cli_protocol": CLI_PROTOCOL,
                 "service_protocol": PROTOCOL_VERSION, "root": str(ROOT), "integrity": "unchecked",
                 "source": "unknown"}
    diagnostics = []
    try:
        component["version"] = service_version()
        for relative in REQUIRED_FILES:
            _regular_file(ROOT, relative)
        if sys.version_info < (3, 11) or importlib.util.find_spec("tomllib") is None:
            raise ValueError("运行依赖缺失")
        manifest = ROOT / "BUILD.json"
        if not manifest.exists() and not manifest.is_symlink():
            if not (ROOT / "packaging/build_agent_config.py").is_file():
                raise ValueError("组件缺少来源清单")
            component.update(source="development_source", integrity="development_source")
            diagnostics.append(_diagnostic("development_source", "当前运行开发源码；未提供发行 BUILD 完整性证明。", "info"))
        else:
            component["source"] = "release"
            if action == "doctor":
                record = parse_json(_regular_file(ROOT, "BUILD.json", limit=65536))
                if (not isinstance(record, dict) or record.get("name") != PRODUCT
                        or record.get("version") != component["version"]
                        or record.get("third_party_dependencies") != []
                        or not isinstance(record.get("files"), dict)
                        or not REQUIRED_FILES <= set(record["files"]) or len(record["files"]) > 256):
                    raise ValueError("组件来源清单无效")
                total = 0
                for relative, digest in record["files"].items():
                    if (not isinstance(relative, str) or not relative or "\\" in relative
                            or PurePosixPath(relative).is_absolute() or ".." in PurePosixPath(relative).parts
                            or PurePosixPath(relative).as_posix() != relative
                            or not isinstance(digest, str) or len(digest) != 64):
                        raise ValueError("组件来源路径或摘要无效")
                    body = _regular_file(ROOT, relative)
                    total += len(body)
                    if total > 32 * 1048576 or hashlib.sha256(body).hexdigest() != digest:
                        raise ValueError("组件摘要不匹配")
                # 发行目录的实际闭包必须等于 BUILD；忽略 Python 可再生字节码，
                # 其余未登记文件不能被错误地报告为完整来源。
                actual = set()
                for path in ROOT.rglob("*"):
                    if "__pycache__" in path.parts:
                        continue
                    if path.is_symlink():
                        raise ValueError("发行目录包含符号链接")
                    if path.is_file():
                        actual.add(path.relative_to(ROOT).as_posix())
                        if len(actual) > 257:
                            raise ValueError("发行目录文件超限")
                if actual != set(record["files"]) | {"BUILD.json"}:
                    raise ValueError("组件来源闭包不匹配")
                component["integrity"] = "verified"
            else:
                component["integrity"] = "not_checked"
        if action == "doctor":
            diagnostics.append(_diagnostic("dependencies_available", "Python 3.11+ 标准库依赖可用；未运行宿主命令。", "info"))
    except (OSError, ValueError, UnicodeError):
        component["integrity"] = "invalid"
        diagnostics.append(_diagnostic("invalid_component", "独立组件的版本、文件、依赖或发行来源校验失败。"))
    return component, diagnostics


def _private_launch_file(data_dir, authenticated_url):
    """在已由 open 建立的 0700 目录写 0600 链接，鉴权片段不进入公共回执。"""
    directory = data_dir / "console"
    path = directory / ("launch-" + secrets.token_hex(12) + ".html")
    # 不自动跳转：浏览器直接打开原认证 URL；失败时用户可点本地文件内的链接。
    # CSP 禁止脚本和外部资源，no-referrer 防止片段以外的信息被外链泄漏。
    body = ('<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; base-uri \'none\'">'
            '<meta name="referrer" content="no-referrer"><title>原生配置控制台</title>'
            '<p><a rel="noreferrer" href="' + html.escape(authenticated_url, quote=True) + '">'
            '打开本机原生 Agent 配置控制台</a></p></html>')
    # 用目录描述符固定私有父目录，再以 dir_fd 创建文件。若另一个进程在
    # 服务握手后把 console 路径换成软链，不能把认证链接写到替代目录中。
    directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory_fd)
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("私有链接目录权限无效")
        descriptor = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             0o600, dir_fd=directory_fd)
        try:
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8", closefd=False) as stream:
                stream.write(body)
                stream.flush()
                os.fsync(stream.fileno())
        except BaseException:
            os.unlink(path.name, dir_fd=directory_fd)
            raise
        finally:
            os.close(descriptor)
    finally:
        os.close(directory_fd)
    return str(path)


def execute(action, data_dir, host="codex", project=None, *, home=None, preparation_source=None,
            no_browser=False, confirm=None):
    """返回安全回执及退出码：0 正常，1 服务/组件失败，2 参数错误，3 浏览器失败。"""
    component, diagnostics = _component(action)
    result = {"schema_version": 1, "action": action, "state": "error", "code": "invalid_component",
              "component": component, "service": {"state": "unknown", "reused": False},
              "location": {"host": host, "scope": "project" if project is not None else "global", "project": project},
              "browser": {"state": "not_requested", "opened": False}, "console_url": None,
              "launch_file": None, "diagnostics": diagnostics}
    if component["integrity"] == "invalid":
        return result, 1
    try:
        validate_location(host, project)
        data_dir = Path(data_dir).expanduser().resolve()
        home = Path(home).expanduser().absolute() if home is not None else None
        from .service import ModelService
        service = ModelService(data_dir, home=home, preparation_source=preparation_source)
        identity = configuration_identity(service)
        if preparation_source is not None:
            # status/doctor 仍纯读取；来源坏包不能因“服务已启动”被报告成可准备。
            # 保持既有原生编辑入口可用，同时用固定诊断诚实披露准备能力不可用。
            from .preparation import capture, unavailable_diagnostic
            prepared = capture(service.preparation_source) if host == "codex" else None
            supported = prepared is not None
            result["native_preparation"] = {"supported": supported}
            if host == "codex" and not supported:
                diagnostic = unavailable_diagnostic(service.preparation_source)
                result["diagnostics"].append(_diagnostic(diagnostic["code"], diagnostic["message"], "warning"))
        if project is not None and not Path(project).is_dir():
            result["diagnostics"].append(_diagnostic("project_unavailable", "指定项目目录当前不可用。", "warning"))
        if action == "rebind":
            if host != "codex" or preparation_source is None or (confirm is not None and
                    (not isinstance(confirm, str) or not re.fullmatch(r"[0-9a-f]{64}", confirm))):
                raise ValueError("重绑需要 Codex 来源及有效预览摘要")
            if not supported:
                result.update(state="error", code="native_preparation_source_unavailable")
                return result, 1
            # 此命令只操作受管原生定义，无需启动控制台、浏览器或创建连接记录。
            from .contracts import ConflictError
            try:
                summary = service.rebind_builtins(project, confirm)
            except (OSError, ValueError) as exc:
                conflict = isinstance(exc, ConflictError)
                code = "native_rebind_conflict" if conflict else "native_rebind_failed"
                result.update(state="error", code=code)
                result["diagnostics"].append(_diagnostic(code, "重绑未完成，请核对实际定义并重新预览。"))
                return result, 1
            # 旧组件的内部检查使用完整消费闭包摘要绑定角色；对外预检统一
            # 输出可与正式任务池 retained source 对照的精确 sources.json 摘要。
            # 只有独立读取的来源闭包与实际角色观察一致时才能转换，不猜测来源。
            inspection = summary.get("inspection")
            if inspection is not None:
                if inspection["package_sha256"] != prepared.provenance_sha256:
                    prepared = capture(service.preparation_source)
                if prepared is not None and inspection["package_sha256"] == prepared.provenance_sha256:
                    inspection["package_sha256"] = prepared.package_sha256
                else:
                    summary.pop("inspection")
                    result["diagnostics"].append(_diagnostic("native_role_inventory_unavailable",
                        "候选来源在重绑观察期间变化；角色诊断不可用，请重新预览。", "warning"))
            result.update(state=summary["status"], code="native_rebind_" + summary["status"], native_rebind=summary)
            return result, 0
        preference_issue = None
        if action == "doctor":
            # 单独检查偏好文件，不调用 discover/context/catalog 或宿主版本探测。
            from . import preferences
            root = service.host_roots[host]
            result["diagnostics"].append(_diagnostic("configuration_scope", "已选择项目级原生定义范围。" if project else "已选择用户级原生定义范围。", "info"))
            if not root.is_dir():
                result["diagnostics"].append(_diagnostic("host_root_missing", "所选宿主的用户配置目录尚不存在。", "info"))
            try:
                preferred = preferences.capture(host, root, project, allow_malformed=True)
                if preferred.document is None:
                    preference_issue = preferences.diagnostic(preferred.path)
            except (OSError, ValueError):
                preference_issue = preferences.diagnostic(preferences.source_path(root), unreadable=True)
            if preference_issue is not None:
                result["diagnostics"].append(preference_issue)
            if host == "codex" and preparation_source is not None and supported:
                try:
                    inspection = service.inspect_builtin_rebind(prepared, project)
                    if inspection["package_sha256"] != prepared.provenance_sha256:
                        raise ValueError("当前角色来源和检查不一致")
                    inspection["package_sha256"] = prepared.package_sha256
                    result["native_role_upgrade"] = inspection
                except (OSError, ValueError):
                    result["diagnostics"].append(_diagnostic("native_role_inventory_unavailable",
                        "无法安全核对所选范围的完整原生角色清单。", "warning"))
    except (OSError, ValueError, TypeError):
        result.update(state="error", code="invalid_arguments")
        result["diagnostics"].append(_diagnostic("invalid_arguments", "宿主或配置范围参数无效；项目须为绝对路径。"))
        return result, 2
    state, connection = runtime_state(data_dir, component["version"], identity, probe=action != "open")
    result.update(state=state, code=state)
    result["service"]["state"] = "incompatible_service" if state == "older_record" else state
    if action != "open":
        if connection is not None:
            result["console_url"] = f"http://127.0.0.1:{connection['port']}/"
            result["service"].update(protocol_version=connection["protocol_version"], version=connection["service_version"])
        if state not in {"ready", "stopped"}:
            result["diagnostics"].append(_diagnostic(state, "现有连接记录未通过安全复用校验；只读检查未改动记录或服务。"))
        if preference_issue is not None:
            result.update(state="error", code=preference_issue["code"])
            return result, 1
        return result, 0 if state in {"ready", "stopped"} else 1
    if state not in {"ready", "recorded", "stopped", "unreachable", "older_record"}:
        result["diagnostics"].append(_diagnostic(state, "现有连接记录或服务不兼容；未终止旧服务。"))
        return result, 1
    def prepare_native():
        # 维护 open 是唯一自动补齐边界。先完成用户级创建和实际回读，再启动或
        # 复用控制台；status/doctor 以及 HTTP GET 永远不会走入该写入路径。
        # 同一宿主的并发 open 由现有 storage CAS 拒绝竞态，不自动重试或重装。
        from .contracts import ConflictError
        try:
            if not supported:
                result.update(state="error", code="native_preparation_source_unavailable")
                result["native_preparation"].update(status="failed", runtime_verified=False)
                raise _PreparationFailed()
            result["native_preparation"].update(service.prepare_missing_builtins(project=project))
        except (OSError, ValueError, TypeError, RecursionError) as exc:
            if isinstance(exc, ConflictError):
                code, message = "native_preparation_conflict", "用户级原生定义补齐遇到并发变化，已安全拒绝；请检查实际文件后重新打开。"
            elif isinstance(exc, PermissionError):
                code, message = "native_preparation_permission_denied", "用户级原生定义补齐因目录权限不足被拒绝；请检查配置目录权限和实际文件后重新打开。"
            else:
                code, message = "native_preparation_failed", "用户级原生定义无法安全补齐或回读；请检查来源、目录权限和实际文件。"
            result.update(state="error", code=code)
            result["native_preparation"].update(status="failed", runtime_verified=False)
            result["diagnostics"].append(_diagnostic(code, message +
                "可能已有部分缺失定义被创建，现有定义未被覆盖；本次未启动或复用控制台，也未自动重试。"))
            raise _PreparationFailed() from exc
    try:
        options = {}
        if host == "codex" and preparation_source is not None:
            if state == "older_record":
                # 认领旧记录时先在启动锁和同目录服务锁内核验归属，再允许补齐。
                # 活动旧实例或校验失败都应在产生原生定义副作用前拒绝。
                options["before_open"] = prepare_native
            else:
                prepare_native()
        opened = open_console(data_dir, host, project, home=home, preparation_source=preparation_source,
                              open_browser=False, **options)
        public = public_console_result(opened)
        result.update(state="ready", code="ready", console_url=public["url"])
        result["service"].update(state="ready", reused=public["reused"],
                                  protocol_version=public["protocol_version"], version=public["service_version"])
    except _PreparationFailed:
        return result, 1
    except (OSError, ValueError) as exc:
        # 公共诊断只使用已知错误类型及固定提示，不拼接原异常正文。
        code = getattr(exc, "code", "startup_failed")
        if code not in {"launch_timeout", "startup_failed", "handshake_failed", "service_busy", "incompatible_service", "configuration_conflict"}:
            code = "startup_failed"
        if state == "older_record" and code == "incompatible_service":
            result.update(state=code, code=code)
            result["diagnostics"].append(_diagnostic(code, "现有连接记录或服务不兼容；未终止旧服务。"))
            return result, 1
        result.update(state="error", code=code)
        result["service"]["state"] = "error"
        result["diagnostics"].append(_diagnostic(code, "控制台启动或复用失败；未终止既有服务。"))
        return result, 1
    try:
        result["launch_file"] = _private_launch_file(data_dir, opened["url"])
    except (OSError, ValueError):
        result["code"] = "launch_file_failed"
        result["diagnostics"].append(_diagnostic("launch_file_failed", "服务已就绪，但无法创建私有打开文件；可修复状态目录权限后重试。"))
        return result, 1
    if not no_browser:
        browser_opened = open_local_browser(opened["url"])
        result["browser"] = {"state": "opened" if browser_opened else "failed", "opened": browser_opened}
        if not browser_opened:
            result["code"] = "browser_failed"
            result["diagnostics"].append(_diagnostic("browser_failed", "浏览器未能打开；服务保留就绪，可打开私有 HTML 文件。", "warning"))
            return result, 3
    return result, 0
