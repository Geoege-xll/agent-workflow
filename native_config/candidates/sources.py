"""核对操作者固定的七份归档，仅交付内存中已核验的宿主文件。"""

from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path, PurePosixPath
import re
import stat
import unicodedata
import zipfile

from product.command_identity import load_identity
from product.release_channels import VERSION_SOURCE, version_from_bytes

from ..contracts import ConfigError, HOSTS, json_bytes, unique_json
from ..storage import directory, project_identity, read

IDENTITY = load_identity(Path(__file__).resolve().parents[2])
NAME = IDENTITY["plugin_name"]
MARKET = IDENTITY["marketplaces"]["local"]
LOCAL_ID = NAME + "@" + MARKET
STABLE_ID = NAME + "@" + IDENTITY["marketplaces"]["stable"]
MANIFESTS = {host: "." + host + "-plugin/plugin.json" for host in HOSTS}
MARKETS = {"codex": ".agents/plugins/marketplace.json", "claude": ".claude-plugin/marketplace.json"}
HOOK_FILE = "hooks/hooks.json"
ANTIGRAVITY_HOOK_FILE = "hooks.json"
RETIRED_HOOK_FILES = {
    "codex": ("hooks/write_guard.py", "hooks/guard_command.py", "hooks/native_event.py"),
    "claude": (),
    "antigravity": ("hooks/write_guard.py", "hooks/guard_command.py"),
}
LIMIT = 128 * 1024 * 1024

# 独立组件只核对固定的原生 Hook 合同。实际声明由打包测试与宿主归档核对。
_CLAUDE_START_SCRIPT = "hooks/session_start.py"
_CLAUDE_LAUNCHER = 'bash "${CLAUDE_PLUGIN_ROOT}/lib/python_runtime.sh"'
_CLAUDE_ENTRY = {"type": "command", "command": _CLAUDE_LAUNCHER + ' -I -B -X utf8 '
                 '"${CLAUDE_PLUGIN_ROOT}/' + _CLAUDE_START_SCRIPT + '"'}
_CLAUDE_OBSERVE = {"type": "command", "command": _CLAUDE_ENTRY["command"] + " observe-claude"}
_CLAUDE_LEGACY_HOOKS = {"hooks": {
    "SessionStart": [{"matcher": "^(startup|resume|clear|compact|fork)$", "hooks": [_CLAUDE_ENTRY]}],
    "PreToolUse": [{"hooks": [_CLAUDE_ENTRY]}],
    "PostToolUse": [
        {"matcher": "^ExitPlanMode$", "hooks": [_CLAUDE_ENTRY]},
        {"matcher": "^(Agent|Task)$", "hooks": [_CLAUDE_OBSERVE]},
    ],
    "SubagentStop": [{"hooks": [_CLAUDE_OBSERVE]}],
    "Stop": [{"hooks": [{"type": "command", "command": _CLAUDE_ENTRY["command"] + " quiet-stop", "timeout": 2}]}],
}}
# 保留已冻结旧版的只读预览，不能把旧 Stop 动作混入新版候选。
_CLAUDE_PRIOR_HOOKS = {"hooks": {**_CLAUDE_LEGACY_HOOKS["hooks"], "Stop": [{"hooks": [_CLAUDE_OBSERVE]}]}}
# 旧归档只允许独立观察命令，不能与当前入口混用或免除当前脚本的冻结校验。
_ARCHIVED_OBSERVE = {"type": "command", "command": _CLAUDE_LAUNCHER + ' -B -X utf8 '
                     '"${CLAUDE_PLUGIN_ROOT}/lib/task_pool_cli.py" observe-claude'}
_CLAUDE_OBSERVER_EVENTS = {
    "PostToolUse": [{"matcher": "^(Agent|Task)$", "hooks": [_ARCHIVED_OBSERVE]}],
    "SubagentStop": [{"hooks": [_ARCHIVED_OBSERVE]}],
    "Stop": [{"hooks": [_ARCHIVED_OBSERVE]}],
}
_CLAUDE_ARCHIVED_HOOKS = (
    {"hooks": _CLAUDE_OBSERVER_EVENTS},
    {"hooks": {event: groups for event, groups in _CLAUDE_OBSERVER_EVENTS.items() if event != "SubagentStop"}},
)
_CLAUDE_PRE_044_HOOKS = {"hooks": {
    **{name: _CLAUDE_LEGACY_HOOKS["hooks"][name] for name in ("SessionStart", "PreToolUse")},
    "PostToolUse": [{"matcher": "^ExitPlanMode$", "hooks": [_CLAUDE_ENTRY]}],
    "Stop": _CLAUDE_LEGACY_HOOKS["hooks"]["Stop"],
}}
_CLAUDE_CURRENT_HOOKS = {"hooks": {
    "SessionStart": _CLAUDE_LEGACY_HOOKS["hooks"]["SessionStart"],
    "UserPromptSubmit": [{"hooks": [_CLAUDE_ENTRY]}],
    "PostToolUse": _CLAUDE_PRE_044_HOOKS["hooks"]["PostToolUse"],
    "Stop": _CLAUDE_LEGACY_HOOKS["hooks"]["Stop"],
}}
# 0.4.52 起工具权限归 Claude。五事件声明仅用于预览冻结的旧候选。
_CLAUDE_PRE_0452_HOOKS = {"hooks": {
    **_CLAUDE_CURRENT_HOOKS["hooks"],
    "PreToolUse": [{"matcher": "^(Agent|Bash|Write|Edit|MultiEdit|NotebookEdit|mcp__.*)$", "hooks": [_CLAUDE_ENTRY]}],
}}
HOOK_EVENTS = {"codex": ("SessionStart", "Stop"), "claude": tuple(_CLAUDE_CURRENT_HOOKS["hooks"]), "antigravity": ()}

_ANTIGRAVITY_DISPATCH_SCRIPT = "hooks/native_dispatch.py"
_ANTIGRAVITY_PROGRESS_SCRIPT = "hooks/native_progress.py"
_ANTIGRAVITY_LAUNCHER = "bash ./lib/python_runtime.sh -I -B -X utf8 ./"
_ANTIGRAVITY_PROGRESS = {"type": "command", "command": _ANTIGRAVITY_LAUNCHER + _ANTIGRAVITY_PROGRESS_SCRIPT,
                         "timeout": 10}
_ANTIGRAVITY_DISPATCH = {"type": "command", "command": _ANTIGRAVITY_LAUNCHER + _ANTIGRAVITY_DISPATCH_SCRIPT,
                         "timeout": 20}
# 新版本在 PreToolUse 核对受管生命周期。旧归档保留各自原声明，未经核验的组合仍拒绝。
_ANTIGRAVITY_HOOK_SHAPES = (
    (".*", ("PreInvocation", "Stop")),
    ("^invoke_subagent$", ("PreInvocation", "Stop")),
    ("^invoke_subagent$", ("PreInvocation", "PostInvocation")),
    ("^invoke_subagent$", ("PreInvocation", "PostInvocation", "Stop")),
)
_ANTIGRAVITY_ALLOWED_DECLARATIONS = tuple(
    json_bytes({"xy-workflow-native-handoff": {"PreToolUse": [
                    {"matcher": matcher, "hooks": [_ANTIGRAVITY_DISPATCH]},
                ]},
                "xy-workflow-native-progress": {event: [_ANTIGRAVITY_PROGRESS] for event in events}})
    for matcher, events in _ANTIGRAVITY_HOOK_SHAPES
)
_ANTIGRAVITY_HOOK_FILES = {ANTIGRAVITY_HOOK_FILE, _ANTIGRAVITY_DISPATCH_SCRIPT, _ANTIGRAVITY_PROGRESS_SCRIPT}


def digest(body):
    return hashlib.sha256(body).hexdigest()


def archive_bytes(path):
    # 归档比普通配置大；复用逐段 no-follow 的目录句柄，按实际读取大小再次限界。
    with directory(path.parent) as parent:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(path.name, flags, dir_fd=parent.fd), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > LIMIT:
                raise ConfigError("候选归档必须是有界单链接普通文件")
            body = stream.read(LIMIT + 1)
            after = os.fstat(stream.fileno())
            if len(body) != info.st_size or len(body) > LIMIT or info.st_ctime_ns != after.st_ctime_ns:
                raise ConfigError("读取候选归档期间字节发生变化")
            return body


def members(body):
    result = {}
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        entries = archive.infolist()
        if len(entries) > 8192 or sum(item.file_size for item in entries) > 2 * LIMIT:
            raise ConfigError("候选 ZIP 展开超过容量限制")
        seen = set()
        for item in entries:
            name = item.orig_filename
            path = PurePosixPath(name)
            mode = item.external_attr >> 16
            key = unicodedata.normalize("NFC", name).casefold()
            if (not path.parts or path.is_absolute() or name != path.as_posix() or "\\" in name
                    or ":" in name or any(ord(c) < 32 for c in name)
                    or any(p.casefold() in {".git", ".."} for p in path.parts)
                    or key in seen or item.flag_bits & 1 or item.compress_type not in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED)
                    or stat.S_IFMT(mode) != stat.S_IFREG or stat.S_IMODE(mode) not in (0o644, 0o755)):
                raise ConfigError("候选 ZIP 路径、节点或权限无效")
            seen.add(key)
            result[name] = (archive.read(item), stat.S_IMODE(mode))
    if any(unicodedata.normalize("NFC", str(p)).casefold() in seen for key in result for p in PurePosixPath(key).parents):
        raise ConfigError("候选归档文件与目录冲突")
    return result


def market_entry(host):
    if host == "claude":
        return {"name": NAME, "source": "./plugins/" + NAME}
    return {"name": NAME, "source": {"source": "local", "path": "./plugins/" + NAME},
            "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
            "category": "Productivity"}


def antigravity_hooks_match(body: bytes) -> bool:
    """对照独立组件允许的声明合同，拒绝非法 JSON，忽略合法的键顺序和空白差异。"""
    return json_bytes(unique_json(body)) in _ANTIGRAVITY_ALLOWED_DECLARATIONS


def checked_hooks(host, plugin):
    """返回预览所需的已核验宿主 Hook 声明。"""
    if set(RETIRED_HOOK_FILES[host]).intersection(plugin):
        raise ConfigError(host + " 候选含已撤下的 Hook 资源")
    # macOS 的不区分大小写卷会让不同拼写落到宿主的相同发现位置。
    resources = {name for name in plugin if name.casefold() == ANTIGRAVITY_HOOK_FILE
                 or name.casefold().startswith("hooks/")}
    if host == "antigravity":
        if not resources:
            return {}  # 继续支持操作者固定的无 Hook 老候选。
        if resources - _ANTIGRAVITY_HOOK_FILES:
            raise ConfigError(host + " 候选含未声明的 Hook 资源")
        if resources != _ANTIGRAVITY_HOOK_FILES:
            raise ConfigError(host + " 缺少冻结的宿主 Hook 文件")
        declaration = plugin[ANTIGRAVITY_HOOK_FILE]
        if not antigravity_hooks_match(declaration[0]):
            raise ConfigError(host + " 声明的 Hook 事件或动作不匹配")
        return {ANTIGRAVITY_HOOK_FILE: declaration}
    if HOOK_FILE not in plugin:
        raise ConfigError(host + " 缺少冻结的宿主 Hook 声明")
    declaration = unique_json(plugin[HOOK_FILE][0])
    if host == "claude":
        # load 已核对稳定版三段版本和归档内的版本原件。规范化 JSON 保留整数与浮点的区别。
        version = (tuple(map(int, version_from_bytes(plugin[VERSION_SOURCE][0]).split(".")))
                   if VERSION_SOURCE in plugin else ())
        prior = bool(version and version < (0, 4, 1))
        pre_044 = bool(version and version < (0, 4, 4))
        pre_0452 = bool(version and version < (0, 4, 52))
        declared = json_bytes(declaration)
        if (declared == json_bytes(_CLAUDE_CURRENT_HOOKS)
                or pre_0452 and declared == json_bytes(_CLAUDE_PRE_0452_HOOKS)
                or pre_044 and declared == json_bytes(_CLAUDE_PRE_044_HOOKS)
                or prior and declaration in (_CLAUDE_PRIOR_HOOKS, _CLAUDE_LEGACY_HOOKS)):
            expected_resources = {HOOK_FILE, _CLAUDE_START_SCRIPT}
        elif prior and declaration in _CLAUDE_ARCHIVED_HOOKS:
            expected_resources = {HOOK_FILE}
        else:
            raise ConfigError(host + " 声明的 Hook 事件或动作不匹配")
        if resources - expected_resources:
            raise ConfigError(host + " 候选含未声明的 Hook 资源")
        if resources != expected_resources:
            raise ConfigError(host + " 缺少冻结的宿主 Hook 文件")
        return {HOOK_FILE: plugin[HOOK_FILE]}
    events = declaration.get("hooks") if isinstance(declaration, dict) else None
    if not isinstance(events, dict) or set(events) != set(HOOK_EVENTS[host]):
        raise ConfigError(host + " 声明的 Hook 事件不匹配")
    # Codex 在预览中核验事件范围，登记器会比对仓库中的完整声明。
    for groups in events.values():
        if not isinstance(groups, list) or len(groups) != 1 or not isinstance(groups[0], dict):
            raise ConfigError(host + " 宿主 Hook 声明必须有唯一动作组")
        group = groups[0]
        actions = group.get("hooks")
        if not isinstance(actions, list) or len(actions) != 1 or not isinstance(actions[0], dict):
            raise ConfigError(host + " 宿主 Hook 声明必须有唯一观察动作")
    return {HOOK_FILE: plugin[HOOK_FILE]}


def validate_host(host, version, plugin, local):
    prefix = ("" if host == "antigravity" else "plugins/") + NAME + "/"
    expected = {prefix + path for path in plugin}
    if host in MARKETS:
        expected.add(MARKETS[host])
        market = {"name": MARKET, "plugins": [market_entry(host)]}
        if host == "claude":
            market["owner"] = {"name": "Agent Workflow"}
        if unique_json(local[MARKETS[host]][0]) != market:
            raise ConfigError(host + " 本地市场索引无效")
    if set(local) != expected or any(local[prefix + path][0] != value[0] for path, value in plugin.items()):
        raise ConfigError(host + " 本地源与主插件 ZIP 字节不符")
    native = unique_json(plugin[MANIFESTS[host]][0])
    source = unique_json(plugin["sources.json"][0])
    if (native["name"] != NAME or native["version"] != version
            or source.get("plugin_name") != NAME or source.get("plugin_version") != version
            or source.get("host") != host or source.get("product") != "workflow-core"
            or type(source.get("schema_version")) is not int or source["schema_version"] != 1
            or source.get("payload_sha256") != {key: digest(value[0]) for key, value in plugin.items()
                                                if key != "sources.json"}):
        raise ConfigError(host + " 宿主身份、版本或嵌套载荷闭包不符")
    return plugin


def load(root, pin):
    project_identity(root)
    raw = read(root / "candidate-manifest.json").body
    if raw is None or not re.fullmatch("[0-9a-f]{64}", pin) or digest(raw) != pin:
        raise ConfigError("候选清单 SHA-256 与操作者选择不符")
    manifest = unique_json(raw)
    versions = manifest["versions"]
    source = manifest["source"]
    if (type(manifest["schema_version"]) is not int or manifest["schema_version"] != 1
            or manifest["status"] != "BUILD_VERIFIED" or manifest["runtime_verified"] is not False
            or set(versions) != {"native-config", "workflow"} or manifest["channel"] != "stable"
            or versions["native-config"] != versions["workflow"]
            or manifest.get("version_sources") != {"native-config": VERSION_SOURCE, "workflow": VERSION_SOURCE}
            or not all(isinstance(v, str) and re.fullmatch(r"(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2}", v)
                       for v in versions.values())
            or type(source["dirty"]) is not bool or not re.fullmatch("[0-9a-f]{40}", source["revision"])
            or not re.fullmatch("[0-9a-f]{64}", source["tree_sha256"])):
        raise ConfigError("冻结清单的版本、来源或构建状态无效")
    version = versions["workflow"]
    expected = {}
    for host in HOSTS:
        for kind, suffix in (("plugin", ""), ("local-source", "-local-source")):
            filename = f"workflow/{IDENTITY['artifact_prefix']}-{host}-{version}{suffix}.zip"
            expected[filename] = (host, kind, "workflow", version)
    component = versions["native-config"]
    expected[f"native/native-agent-config-{component}.zip"] = (None, "standalone", "native-config", component)
    rows = manifest["artifacts"]
    if not isinstance(rows, list) or len(rows) != 7 or {row["path"] for row in rows} != set(expected):
        raise ConfigError("候选必须列明三个宿主和独立组件的七个固定归档")
    indexed = {}
    for row in rows:
        name = row["path"]
        host, kind, product, ver = expected[name]
        if (row.get("host"), row["kind"], row["product"], row["version"]) != (host, kind, product, ver):
            raise ConfigError("归档宿主、种类或版本不一致")
        indexed[host, kind] = row
    def checked(host, kind):
        row = indexed[host, kind]
        body = archive_bytes(root / row["path"])
        if digest(body) != row["sha256"]:
            raise ConfigError((host or "native-config") + " 归档 SHA-256 不符")
        return members(body)
    native = checked(None, "standalone")
    build = unique_json(native["BUILD.json"][0])
    if (version_from_bytes(native[VERSION_SOURCE][0]) != component
            or build.get("name") != "native-agent-config" or build.get("version") != component
            or build.get("files") != {name: digest(entry[0]) for name, entry in native.items() if name != "BUILD.json"}
            or unique_json(native["product/command_identity.json"][0]) != IDENTITY):
        raise ConfigError("独立组件身份、版本或载荷闭包不符")
    native_version = native[VERSION_SOURCE][0]
    del native
    result = {}
    for host in HOSTS:
        plugin = checked(host, "plugin")
        validate_host(host, version, plugin, checked(host, "local-source"))
        if plugin[VERSION_SOURCE][0] != native_version:
            raise ConfigError(host + " 插件版本源与独立组件不一致")
        raw = plugin["plugins/maintenance/component.json"][0]
        declaration = unique_json(raw)
        artifact = declaration["artifact"]
        expected_sha = indexed[None, "standalone"]["sha256"]
        if (declaration["product"] != "native-agent-config" or declaration["version"] != component
                or declaration["channel"] != "stable" or artifact["name"] != f"native-agent-config-{component}.zip"
                or declaration["release_status"] not in ("published", "unpublished")
                or any(type(declaration[k]) is not int or declaration[k] != v for k, v in
                       (("schema_version", 1), ("cli_protocol", 1), ("service_protocol", 2)))
                or artifact["sha256"] not in ("", expected_sha)
                or (declaration["release_status"] == "published" and not artifact["sha256"])
                or manifest["maintenance_component"] != {"version": component, "release_status": declaration["release_status"],
                    "descriptor_sha256": digest(raw), "artifact_sha256": artifact["sha256"],
                    "artifact_matches_candidate": bool(artifact["sha256"])}):
            raise ConfigError(host + " 维护组件与冻结清单不一致")
        # 预览只需声明；逐端释放其他已校验的 ZIP 正文，避免三端载荷同时驻留。
        result[host] = {MANIFESTS[host]: plugin[MANIFESTS[host]], **checked_hooks(host, plugin)}
    return result, manifest
