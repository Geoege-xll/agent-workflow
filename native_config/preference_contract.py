"""调用偏好的唯一只读合同，可原样投影到插件；仅依赖 Python 标准库。

本模块不导入配置服务、安装器或宿主运行器。读取结果只是派发前的逻辑偏好，
由调用方按实际原生工具能力映射；任何结果都不证明运行中的 Agent 已采用参数。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys

HOSTS = ("codex", "claude", "antigravity")
MAX_BYTES = 1024 * 1024
MAX_RECORDS = 512
FIELDS = ("model", "effort")
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/+@\[\]-]{0,199}\Z")
EFFORT_ID = re.compile(r"[a-z][a-z0-9_]{0,31}\Z")


# 已提交 v1 引导的来源证据：d50ab7d5 和 806fd63a 规范源码的 Runtime／Entry 摘要，
# 后者也是实际 0.4.51 安装模板的投影。摘要仅用于验证，执行入口仍是当前实体。
_LEGACY_RUNTIME = "8edda77f7ead4c3da1dd350703e66261aaca1b61be91c4be9cff2449f21a73a8"
_LEGACY_ENTRIES = {
    "bd2305cff520bcd3162a11f07abdae49cde1d44ca7844329e698ced9dcbdba9e": True,
    "227ac1a8f9e65bcb5e4525ffccea212848123f86eee73dd6a837f709f36e7811": False,
}
_BOOTSTRAP_SUFFIX = re.compile(r"Runtime SHA-256 ([0-9a-f]{64})\nEntry SHA-256 ([0-9a-f]{64})\n$")


def compatible_codex_bootstrap(actual, expected):
    """Recognize the exact current contract or a proven historical v1 variant."""
    if not isinstance(actual, str) or not isinstance(expected, str) or not expected:
        return False
    if actual == expected:
        return True
    old, new = _BOOTSTRAP_SUFFIX.search(actual), _BOOTSTRAP_SUFFIX.search(expected)
    if not old or not new or old[1] != _LEGACY_RUNTIME or old[2] not in _LEGACY_ENTRIES:
        return False
    canonical = expected[:new.start()]
    if _LEGACY_ENTRIES[old[2]]:
        canonical = canonical.replace(
            "independent instance and leave the reviewed workspace unchanged. When the binding requires\n"
            "audit surfaces, begin a successful response directly with the SKILL_EVIDENCE JSON object\n"
            "specified in the activation.",
            "independent instance and leave the reviewed workspace unchanged. Report findings before final\n"
            "acknowledgment. When the binding requires audit surfaces, prefix a successful review with\n"
            "the SKILL_EVIDENCE JSON object specified in the activation.",
        )
    return actual[:old.start()] == canonical

class PreferenceError(ValueError):
    """合同拒绝；诊断不包含配置正文或凭据。"""
    code = "invalid_request"


def _absolute(raw):
    if not isinstance(raw, (str, Path)) or not str(raw) or len(str(raw)) > 4096:
        raise PreferenceError("偏好路径必须是有界绝对路径")
    path = Path(raw)
    if not path.is_absolute() or ".." in path.parts or any(ord(c) < 32 for c in str(path)):
        raise PreferenceError("偏好路径必须是无跳转绝对路径")
    return path


def host_root(host, home=None, environment=None):
    """显式 home 优先作为隔离边界；生产读取尊重宿主用户配置根。"""
    if host not in HOSTS:
        raise PreferenceError("未知平台")
    env = os.environ if environment is None else environment
    base = _absolute(home if home is not None else Path.home())
    suffix = {"codex": ".codex", "claude": ".claude", "antigravity": ".gemini/config"}[host]
    variable = {"codex": "CODEX_HOME", "claude": "CLAUDE_CONFIG_DIR"}.get(host)
    if home is None and variable and env.get(variable):
        return _absolute(Path(env[variable]).expanduser())
    return base / suffix


def preference_path(host, home=None, environment=None):
    return host_root(host, home, environment) / "native-agent-config" / "dispatch-preferences.json"


def _open_directory(path):
    """逐级 no-follow 并持有所有祖先，防止链接与父路径替换逃逸。"""
    path = _absolute(path)
    descriptors, links = [], []
    # 祖先句柄仅用于相对查找、固定身份与复查。支持 O_SEARCH 时只申请穿越权限，
    # 避免沙箱把访问已授权子目录误判为读取祖先目录。末级仍要求原有目录读取权限；
    # 部分 macOS Python 3.11 构建未导出 O_SEARCH。Darwin 的 sys/fcntl.h
    # 固定将它定义为 O_EXEC（0x40000000）与 O_DIRECTORY 的组合。
    # 其余平台若未提供 O_SEARCH，继续按原方式打开。所有层级仍禁止跟随符号链接。
    directory_flags = os.O_DIRECTORY | os.O_NOFOLLOW
    search_flag = getattr(os, "O_SEARCH", None)
    if search_flag is None:
        search_flag = 0x40000000 if sys.platform == "darwin" else os.O_RDONLY
    ancestor_flags = directory_flags | search_flag
    target_flags = directory_flags | os.O_RDONLY
    try:
        parts = path.parts[1:]
        descriptors.append(os.open(path.anchor, ancestor_flags if parts else target_flags))
        for depth, name in enumerate(parts, start=1):
            parent = descriptors[-1]
            try:
                before = os.stat(name, dir_fd=parent, follow_symlinks=False)
            except FileNotFoundError:
                _check_links(links)
                raise
            if not stat.S_ISDIR(before.st_mode):
                raise PreferenceError("偏好父路径不能是链接或特殊节点")
            child = os.open(name, target_flags if depth == len(parts) else ancestor_flags, dir_fd=parent)
            descriptors.append(child)
            after = os.fstat(child)
            if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino):
                raise PreferenceError("偏好父路径在读取时变化")
            links.append((parent, name, (after.st_dev, after.st_ino)))
        return descriptors, links
    except BaseException:
        for fd in reversed(descriptors):
            os.close(fd)
        raise


def _check_links(links):
    for parent, name, identity in links:
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if not stat.S_ISDIR(info.st_mode) or (info.st_dev, info.st_ino) != identity:
            raise PreferenceError("偏好父路径在读取时变化")


def project_key(project):
    path = _absolute(project)
    descriptors = []
    try:
        descriptors, links = _open_directory(path)
        _check_links(links)
        return str(path)
    except OSError as exc:
        raise PreferenceError("项目必须是已存在且无链接的物理绝对目录") from exc
    finally:
        for fd in reversed(descriptors):
            os.close(fd)


def read_bytes(path):
    """缺失返回 None；损坏、硬链接、特殊文件、变化或危险目录均明确失败。"""
    path = _absolute(path)
    descriptors = []
    try:
        try:
            descriptors, links = _open_directory(path.parent)
        except FileNotFoundError:
            return None
        parent = descriptors[-1]
        try:
            info = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            _check_links(links)
            return None
        identity = lambda value: (value.st_dev, value.st_ino, value.st_mode, value.st_nlink,
                                  value.st_size, value.st_mtime_ns, value.st_ctime_ns)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_BYTES:
            raise PreferenceError("偏好必须是有界单链接普通文件")
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as stream:
            if identity(os.fstat(stream.fileno())) != identity(info):
                raise PreferenceError("偏好在打开时变化")
            body = stream.read(MAX_BYTES + 1)
            if len(body) > MAX_BYTES or identity(os.fstat(stream.fileno())) != identity(info):
                raise PreferenceError("偏好在读取时变化")
        if identity(os.stat(path.name, dir_fd=parent, follow_symlinks=False)) != identity(info):
            raise PreferenceError("偏好在读取时变化")
        _check_links(links)
        return body
    except OSError as exc:
        raise PreferenceError("偏好无法安全读取") from exc
    finally:
        for fd in reversed(descriptors):
            os.close(fd)


def target_name(value):
    # 调用身份允许插件命名空间（冒号），不把 opaque 清单 ID 或显示名称当主键。
    if not isinstance(value, str) or not 1 <= len(value) <= 200 or value == "*" or any(
            not c.isprintable() or c.isspace() for c in value):
        raise PreferenceError("Agent 必须使用有界原生调用身份")
    return value


def validate_values(host, values, *, edits=False):
    if host not in HOSTS or not isinstance(values, dict) or set(values) - set(FIELDS):
        raise PreferenceError("偏好只接受 model / effort")
    checked = {}
    for field, value in values.items():
        if value is None and edits:
            checked[field] = None
            continue
        if not isinstance(value, str) or not (MODEL_ID if field == "model" else EFFORT_ID).fullmatch(value):
            raise PreferenceError("偏好字段必须是安全单行标识或编辑 null")
        if field == "model" and host == "claude" and value not in {"sonnet", "opus", "haiku", "fable", "inherit"}:
            raise PreferenceError("Claude 调用模型仅接受官方别名；完整 ID 请编辑原生定义")
        if field == "effort" and host == "claude" and value not in {"low", "medium", "high", "xhigh", "max"}:
            raise PreferenceError("Claude 推理档位无效")
        if host == "antigravity" and (field == "effort" or value not in {"inherit", "flash", "pro"}):
            raise PreferenceError("Antigravity 子代理仅证实 inherit / flash / pro，无独立 effort")
        checked[field] = value
    return checked


def empty_document(host):
    if host not in HOSTS:
        raise PreferenceError("未知平台")
    return {"schema_version": 1, "host": host, "defaults": {}, "agents": {}, "projects": {}}


def parse_document(body, host):
    if body is None:
        return empty_document(host)
    if not isinstance(body, bytes) or len(body) > MAX_BYTES:
        raise PreferenceError("偏好文件超过容量限制")
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise PreferenceError("偏好包含重复字段")
            result[key] = value
        return result
    def invalid(_):
        raise PreferenceError("偏好包含非有限数字")
    try:
        data = json.loads(body.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid)
        if (not isinstance(data, dict) or set(data) != {"schema_version", "host", "defaults", "agents", "projects"}
                or type(data["schema_version"]) is not int or data["schema_version"] != 1 or data["host"] != host):
            raise PreferenceError("偏好版本、宿主或字段无效")
        data["defaults"] = validate_values(host, data["defaults"])
        count = 0
        def agents(value):
            nonlocal count
            if not isinstance(value, dict):
                raise PreferenceError("Agent 偏好必须为对象")
            count += len(value)
            if count > MAX_RECORDS:
                raise PreferenceError("偏好记录超过容量限制")
            return {target_name(key): validate_values(host, row) for key, row in value.items()}
        data["agents"] = agents(data["agents"])
        if not isinstance(data["projects"], dict) or len(data["projects"]) > MAX_RECORDS:
            raise PreferenceError("项目偏好超过容量限制")
        for key, row in data["projects"].items():
            # 已存项目可以暂时离线，但键本身必须已是规范的物理绝对路径形状。
            if str(_absolute(key)) != key or not isinstance(row, dict) or set(row) != {"defaults", "agents"}:
                raise PreferenceError("项目偏好格式无效")
            row["defaults"] = validate_values(host, row["defaults"])
            row["agents"] = agents(row["agents"])
        return data
    except PreferenceError:
        raise
    except (ValueError, RecursionError) as exc:
        # Python's JSON decoder can also reject oversized integers with a plain ValueError.
        raise PreferenceError("偏好 JSON 格式无效") from exc


def project_preferences(document, agent, project=None):
    """逐字段继承，未配置字段保持缺失；sources 始终说明最终逻辑来源。"""
    if agent != "*":
        target_name(agent)
    preferences, sources = {}, {field: "host_default" for field in FIELDS}
    layers = [("user_default", document["defaults"]), ("user_agent", document["agents"].get(agent, {}))]
    if project is not None:
        selected = document["projects"].get(str(project), {"defaults": {}, "agents": {}})
        layers.extend((("project_default", selected["defaults"]), ("project_agent", selected["agents"].get(agent, {}))))
    for source, values in layers:
        for field, value in values.items():
            preferences[field], sources[field] = value, source
    return {"schema_version": 1, "host": document["host"], "agent": agent,
            "status": "configured" if preferences else "unconfigured", "configured": bool(preferences),
            "preferences": preferences, "sources": sources, "runtime_verified": False}


def resolve_preferences(host, agent, project=None, home=None, environment=None):
    if agent != "*":
        target_name(agent)
    key = project_key(project) if project is not None else None
    body = read_bytes(preference_path(host, home, environment))
    return project_preferences(parse_document(body, host), agent, key)


def feedback_path(host, agent, project, home=None, environment=None):
    """A single summary per project and role, isolated from editable preferences."""
    key = project_key(project)
    fingerprint = hashlib.sha256(json.dumps(
        [host, target_name(agent), key], ensure_ascii=False).encode()).hexdigest()
    directory = host_root(host, home, environment) / "xy-workflow-feedback"
    if directory.is_relative_to(key) or Path(key).is_relative_to(directory):
        raise PreferenceError("反馈目录与项目重叠")
    return directory / (fingerprint + ".json")


_SKILL_FEEDBACK_FIELDS = {"skill_groups", "skill_sources", "supplemental_read",
                          "skill_commands", "skill_commands_verified"}


def _skill_names(items, *, legacy=False):
    pattern = r"xy-[a-z0-9-]{1,64}" if legacy else r"[a-z0-9][a-z0-9-]{0,63}"
    if (not isinstance(items, list) or len(items) > 32
            or not all(isinstance(v, str) and re.fullmatch(pattern, v) for v in items)
            or len(set(items)) != len(items)):
        raise PreferenceError("运行反馈 Skill 无效")
    return set(items)


def _check_skill_feedback(row, skills, read):
    groups = row["skill_groups"]
    keys = ("default", "required", "conditional", "supplemental")
    if not isinstance(groups, dict) or set(groups) != set(keys):
        raise PreferenceError("运行反馈 Skill 分类无效")
    selected = set()
    for key in keys:
        group = _skill_names(groups[key])
        if group & selected:
            raise PreferenceError("重复的 Skill 分类")
        selected.update(group)
    extra = _skill_names(row["supplemental_read"])
    if selected != skills or skills & extra:
        raise PreferenceError("运行反馈 Skill 预选与追加不一致")
    unavailable = _skill_names(row.get("optional_unavailable", []))
    if unavailable & skills or len(unavailable | skills) > 32:
        raise PreferenceError("运行反馈 Skill 不可用项无效")
    if "missing_skill" in row and (row["reason"] != "skill_missing" or row["missing_skill"] not in row["skills"]):
        raise PreferenceError("运行反馈 Skill 缺失项无效")
    sources = row["skill_sources"]
    allowed = ("unknown",) if row["reason"] == "skill_missing" else ("builtin", "external")
    if (not isinstance(sources, dict) or set(sources) != skills | extra
            or any(source not in allowed for source in sources.values())):
        raise PreferenceError("运行反馈 Skill 来源无效")
    expected = _skill_names(row["skill_commands"])
    verified = _skill_names(row["skill_commands_verified"])
    if (not expected <= skills or not verified <= expected & read
            or row["status"] == "verified" and expected != verified):
        raise PreferenceError("运行反馈 Skill 命令核验不一致")


def validate_feedback(row):
    fields = {"mode", "model", "effort", "requested_model", "requested_effort", "skills",
              "skills_read", "role_verified", "timestamp", "status", "reason"}
    if (not isinstance(row, dict) or (set(row) != fields and
            set(row) - {"optional_unavailable", "missing_skill"} != fields | _SKILL_FEEDBACK_FIELDS)
            or row["mode"] not in ("named", "injected")
            or type(row["timestamp"]) is not int or not 0 < row["timestamp"] < 10**11
            or type(row["role_verified"]) is not bool
            or row["status"] not in ("requested", "verified", "blocked", "unverified")
            or row["reason"] not in ("requested", "awaiting_result", "verified", "capability",
                                     "binding", "evidence", "abandoned", "stopped", "review_failed",
                                     "role_definition", "skill_missing")):
        raise PreferenceError("运行反馈格式无效")
    for field, pattern in (("model", MODEL_ID), ("effort", EFFORT_ID)):
        for value in (row[field], row["requested_" + field]):
            if value is not None and (not isinstance(value, str) or not pattern.fullmatch(value)):
                raise PreferenceError("运行反馈字段无效")
    legacy = "skill_groups" not in row
    if row["reason"] == "skill_missing" and (legacy or row["status"] != "blocked"
            or row["role_verified"] or row["skills_read"] or row["supplemental_read"]
            or any(row[key] is not None for key in ("model", "effort", "requested_model", "requested_effort"))):
        raise PreferenceError("派发前阻断记录不应包含运行观测")
    skills = _skill_names(row["skills"], legacy=legacy)
    read = _skill_names(row["skills_read"], legacy=legacy)
    if not read <= skills:
        raise PreferenceError("未知 Skill")
    if not legacy:
        _check_skill_feedback(row, skills, read)
    if row["status"] == "verified" and not (
            row["reason"] == "verified" and row["role_verified"] and row["model"] and row["effort"]
            and skills and read == skills):
        raise PreferenceError("运行反馈缺少证据")
    return row


def model_matches(host, requested, observed):
    """Only versioned members of the requested Claude family count as aliases."""
    return (requested is None or requested == observed or
            (host == "claude" and requested in ("sonnet", "opus", "haiku", "fable")
             and isinstance(observed, str)
             and bool(re.fullmatch(r"claude-" + requested + r"-[0-9]+(?:[.-][0-9]+)*", observed))))


def read_feedback(host, agent, project=None, home=None, environment=None):
    """Display only. Never used for dispatch, authorization or acceptance."""
    if project is None or agent == "*":
        return None
    path = feedback_path(host, agent, project, home, environment)
    raw = read_bytes(path)
    if raw is None:
        return None
    try:
        row = validate_feedback(json.loads(raw))
        if row["status"] == "verified":
            requested = row["requested_model"]
            if (row["requested_effort"] not in (None, row["effort"])
                    or not model_matches(host, requested, row["model"])):
                raise PreferenceError("反馈中请求参数与运行值不一致")
        if raw != json.dumps(row, sort_keys=True).encode():
            raise PreferenceError("反馈不是完整的规范记录")
        return row
    except (RecursionError, UnicodeError, json.JSONDecodeError) as exc:
        raise PreferenceError("反馈无法读取") from exc


def main(argv=None):
    parser = argparse.ArgumentParser(description="只读解析派发偏好；不启动服务、不安装组件、不调用模型")
    parser.add_argument("--host", required=True, choices=HOSTS)
    parser.add_argument("--agent", required=True)
    parser.add_argument("--project")
    parser.add_argument("--home", type=Path)
    args = parser.parse_args(argv)
    try:
        result = resolve_preferences(args.host, args.agent, args.project, args.home)
    except (ValueError, OSError):
        print(json.dumps({"error": {"code": "invalid_preferences", "message": "派发偏好损坏或无法安全读取，请修复后重试"}}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
