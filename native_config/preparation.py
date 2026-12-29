"""显式插件来源的静态校验与内部补缺计划，不执行插件内任何代码。"""

from __future__ import annotations

from dataclasses import dataclass
import copy
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import tomllib

from product.release_channels import VERSION_SOURCE, version_from_bytes

from . import codecs, storage
from .preference_contract import compatible_codex_bootstrap
from .activation import IDENTITY, PLUGIN_NAME
from .transport import service_version
from .contracts import ConfigError, ConflictError, absolute_path, unique_json

INDEX = "native-agent-templates/codex/index.json"
_CODEX_MANIFEST = Path(".codex-plugin/plugin.json")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_CREATED_HEADER = "# 由显式选择的 xy-workflow 插件候选创建；后续修改由用户维护。\n"
_MANAGED_PROJECTION = "codex-managed-role-bootstrap-v1"
_MANAGED_HEADER = "Codex managed role bootstrap v1: "
_MANAGED_ROLE_PLACEHOLDER = "__XY_WORKFLOW_CODEX_ROLE__"
_PROJECT_ROLE_PATH_BUDGET = 8 * 1024


def _template_bytes(fields):
    """按固定顺序序列化允许写入的三个原生字段。"""
    return ("\n".join(key + " = " + json.dumps(fields[key], ensure_ascii=False)
                      for key in ("name", "description", "developer_instructions")) + "\n").encode()


def _hash(body):
    return hashlib.sha256(body).hexdigest()


def _relative(root, value):
    """来源清单仅授权根内规范相对文件；实际读取仍由 storage no-follow 校验。"""
    if (not isinstance(value, str) or not value or len(value) > 4096 or "\\" in value
            or PurePosixPath(value).is_absolute() or PurePosixPath(value).as_posix() != value
            or any(part in {"", ".", ".."} for part in value.split("/"))):
        raise ConfigError("准备来源包含不安全资源路径")
    return root / value


@dataclass(frozen=True)
class Candidate:
    id: str
    name: str
    body: bytes


@dataclass(frozen=True)
class Source:
    revision: str
    candidates: tuple[Candidate, ...]
    version: str
    package_sha256: str


def load(root: Path) -> Source:
    """静态、有界地核对双摘要；摘要只证明字节一致，信任来自显式启动来源。

    不扫描宿主缓存，不导入源包 verifier。清单全部校验路径/摘要形状，实际
    字节核对只覆盖本业务消费的候选与其规范源闭包，不加载无关 CLI 运行时。
    读取复用已有单链接、有界、目录链 no-follow 快照，并进入来源 CAS。
    """
    root = absolute_path(root)
    identity = storage.project_identity(root)
    nodes, digests, total = {}, {}, 0

    def read(relative):
        nonlocal total
        if relative not in nodes:
            node = storage.read(_relative(root, relative))
            if node.body is None:
                raise ConfigError("准备来源资源不完整")
            total += len(node.body)
            if len(nodes) >= 8192 or total > 128 * 1048576:
                raise ConfigError("准备来源超过读取容量")
            nodes[relative] = node
            digests[relative] = _hash(node.body)
        return nodes[relative].body

    metadata = unique_json(read("sources.json"))
    canonical = unique_json(read("workflow-sources.json"))
    if (not isinstance(metadata, dict) or type(metadata.get("schema_version")) is not int or metadata.get("schema_version") != 1
            or metadata.get("plugin_name") != PLUGIN_NAME or metadata.get("product") != "workflow-core"
            or metadata.get("host") != "codex" or not isinstance(metadata.get("plugin_version"), str)
            or metadata["plugin_version"] != service_version()
            or version_from_bytes(read(VERSION_SOURCE)) != metadata["plugin_version"]
            or not isinstance(canonical, dict) or set(canonical) != {"schema_version", "files"}
            or type(canonical["schema_version"]) is not int or canonical["schema_version"] != 1):
        raise ConfigError("准备来源身份无效")
    payload = metadata.get("payload_sha256")
    sources = canonical["files"]
    manifest_path = _CODEX_MANIFEST.as_posix()
    if (not isinstance(payload, dict) or not isinstance(sources, dict) or not sources
            or not {INDEX, "workflow-sources.json", manifest_path} <= set(payload)
            or "sources.json" in payload or len(payload) + len(sources) > 8192):
        raise ConfigError("准备来源摘要清单无效")
    for mapping in (payload, sources):
        for relative, expected in mapping.items():
            _relative(root, relative)
            if not isinstance(expected, str) or not _DIGEST.fullmatch(expected):
                raise ConfigError("准备来源摘要清单无效")
    # 规范源必须同时被发行摘要覆盖，禁止两份清单各自声明互不相关的正文。
    if any(payload.get(relative) != expected for relative, expected in sources.items()):
        raise ConfigError("准备来源双摘要不一致")
    if digests["workflow-sources.json"] != payload["workflow-sources.json"]:
        raise ConfigError("准备来源规范清单摘要不一致")
    manifest = unique_json(read(manifest_path))
    if (not isinstance(manifest, dict) or manifest.get("name") != PLUGIN_NAME
            or manifest.get("version") != metadata["plugin_version"]):
        raise ConfigError("准备来源插件身份不一致")
    index = unique_json(read(INDEX))
    if (not isinstance(index, dict) or set(index) != {"schema_version", "product", "host", "version", "templates"}
            or type(index["schema_version"]) is not int or index["schema_version"] != 1 or index["product"] != PLUGIN_NAME or index["host"] != "codex"
            or index["version"] != metadata["plugin_version"] or not isinstance(index["templates"], list)
            or len(index["templates"]) != len(IDENTITY["managed_roles"])):
        raise ConfigError("准备候选索引无效")
    candidates, names = [], set()
    source_id = "source_" + _hash(str(root).encode())
    projections = metadata.get("projections")
    source_files = metadata.get("source_files")
    if not isinstance(projections, dict) or not isinstance(source_files, dict):
        raise ConfigError("准备来源缺少规范投影关系")
    identity_path = "product/command_identity.json"
    if unique_json(read(identity_path)) != IDENTITY:
        raise ConfigError("准备来源命令身份不一致")
    for relative in (VERSION_SOURCE, identity_path):
        if sources.get(relative) != digests[relative] or source_files.get(relative) != digests[relative]:
            raise ConfigError("准备来源版本或身份双摘要不一致")
    dependencies = ("product/ROLES.yaml", "platforms/codex/WORKER_CONSTRAINTS.md", "plugins/codex/native-agent-context.md")
    # 配置组件只做静态检查。启动器使用的两份原件也纳入准备事务，不能执行包内代码生成预期值。
    context = read(dependencies[2]).decode("utf-8")
    for placeholder, relative in (("__XY_RUNTIME_SHA256__", "lib/python_runtime.sh"),
                                  ("__XY_ENTRY_SHA256__", "plugins/source_pack.py")):
        actual = _hash(read(relative))
        if context.count(placeholder) != 1 or sources.get(relative) != actual or source_files.get(relative) != actual:
            raise ConfigError("准备候选引导资源与摘要不匹配")
        context = context.replace(placeholder, actual)
    for entry in index["templates"]:
        if (not isinstance(entry, dict) or set(entry) != {"name", "description", "path", "sha256"}
                or entry["name"] not in IDENTITY["managed_roles"]
                or not isinstance(entry["description"], str) or not 1 <= len(entry["description"]) <= 2048
                or entry["name"] in names or entry["path"] != "native-agent-templates/codex/" + entry["name"] + ".toml"
                or payload.get(entry["path"]) != entry["sha256"]):
            raise ConfigError("准备候选条目无效")
        body = read(entry["path"])
        projection = projections.get(entry["path"])
        role_source = "roles/" + entry["name"] + ".md"
        if (not isinstance(projection, dict) or projection.get("source") != role_source
                or projection.get("transform") != _MANAGED_PROJECTION
                or projection.get("adapter") != dependencies[2]
                or projection.get("source_sha256") != sources.get(role_source)
                or projection.get("projection_sha256") != entry["sha256"]
                or projection.get("dependencies") != {name: sources.get(name) for name in dependencies}):
            raise ConfigError("准备候选规范投影关系无效")
        for relative in (role_source, *dependencies):
            expected = sources.get(relative)
            read(relative)
            if expected is None or source_files.get(relative) != expected or digests[relative] != expected:
                raise ConfigError("准备候选规范源双摘要不匹配")
        try:
            document = tomllib.loads(body.decode("utf-8"))
        except (ValueError, UnicodeError) as exc:
            raise ConfigError("准备候选 TOML 无效") from exc
        if (set(document) != {"name", "description", "developer_instructions"}
                or document["name"] != entry["name"] or document["description"] != entry["description"]
                or not isinstance(document["developer_instructions"], str)):
            raise ConfigError("准备模板只能声明原生身份与正文，不允许模型或权限默认")
        instructions = document["developer_instructions"]
        expected = context.replace(_MANAGED_ROLE_PLACEHOLDER, entry["name"])
        if (not instructions.startswith(_MANAGED_HEADER + entry["name"] + "\n")
                or "__XY_WORKFLOW_PLUGIN_ROOT__" in instructions or instructions != expected):
            raise ConfigError("准备模板引导身份无效")
        rendered = _CREATED_HEADER.encode() + _template_bytes(document)
        codecs.parse("codex", rendered)
        names.add(entry["name"])
        candidates.append(Candidate("candidate_" + _hash((source_id + "\0" + entry["name"]).encode()),
                                    entry["name"], rendered))
    index_projection = projections.get(INDEX)
    if (not isinstance(index_projection, dict) or index_projection.get("source") != "product/ROLES.yaml"
            or index_projection.get("transform") != "codex-native-template-index-v1"
            or index_projection.get("source_sha256") != sources.get("product/ROLES.yaml")
            or index_projection.get("projection_sha256") != payload[INDEX]
            or index_projection.get("dependencies") != {entry["path"]: entry["sha256"] for entry in index["templates"]}):
        raise ConfigError("准备索引规范投影关系无效")
    # 所有实际消费的文件都须被发行摘要覆盖。无关运行时仅验证清单形状，
    # 此能力不宣称验证整个插件运行时或发行发布者身份。
    ordered_nodes = sorted(nodes.items())
    if any(payload.get(relative) != digest for relative, digest in digests.items() if relative != "sources.json"):
        raise ConfigError("准备来源消费闭包摘要不匹配")
    # 逐项重读关闭“先验证旧文件、随后读取新索引”的窗口；下次 guard 同样重做。
    for relative, node in nodes.items():
        if storage.read(root / relative) != node:
            raise ConflictError("准备来源在读取期间变化")
    revision = _hash(repr((identity, [(relative, node.revision()) for relative, node in ordered_nodes])).encode())
    return Source(revision, tuple(candidates), index["version"], digests["sources.json"])


def capture(root):
    """无来源与危险/残缺来源均不授予准备能力；错误由调用方统一诊断。"""
    if root is None:
        return None
    try:
        return load(root)
    except (ValueError, OSError, TypeError, RecursionError):
        return None


def unavailable_diagnostic(root):
    """区分正常的其他宿主入口与损坏来源；仅检查显式根，绝不寻找替代缓存。"""
    try:
        node = storage.read(absolute_path(root) / "sources.json")
        metadata = unique_json(node.body) if node.body is not None else None
        if (isinstance(metadata, dict) and metadata.get("schema_version") == 1
                and metadata.get("plugin_name") == PLUGIN_NAME and metadata.get("product") == "workflow-core"
                and metadata.get("host") in {"claude", "antigravity"}):
            return {"code": "native_preparation_source_host_unsupported",
                    "message": "当前插件入口未提供 Codex 原生候选；需要准备时请从 Codex 插件入口重新打开。已有原生定义仍可编辑。",
                    "runtime_verified": False}
    except (ValueError, OSError, TypeError, RecursionError):
        pass
    return {"code": "native_preparation_source_unavailable",
            "message": "显式插件准备来源缺失、损坏或无法安全验证；请从完整 Codex 插件重新打开。已有原生定义仍可编辑。",
            "runtime_verified": False}


def _require_complete(source, state):
    """补缺与核验共享同一清单完整性门槛，未知项目定义不能被当作空缺。"""
    if (state.host != "codex" or state.scope not in {"global", "project"}
            or (state.scope == "project") != (state.project is not None)):
        raise ConfigError("当前来源不支持用户级原生定义维护")
    _require_inventory(source, state.inventory)


def _require_inventory(source, found):
    if source is None:
        raise ConfigError("当前来源不支持用户级原生定义维护")
    if not found.complete or any(row.get("code") in {"invalid_agent", "unsupported_format", "agent_missing"}
                                 for row in found.diagnostics):
        raise ConfigError("原生定义清单无法安全读取")


def project_role_conflicts(source, found):
    """按固定回执预算列出同名项目路径及每个角色省略的条数。"""
    builtins = {item.name for item in source.candidates}
    conflicts = {}
    for agent in found.agents:
        if agent.origin == "project" and agent.document.name in builtins:
            conflicts.setdefault(agent.document.name, []).append(str(agent.path))
    paths_by_role, omitted_by_role = {}, {}
    remaining = _PROJECT_ROLE_PATH_BUDGET
    for name, paths in sorted(conflicts.items()):
        for path in sorted(paths):
            # 按转义后的字符数计费，给公开回执中的其他结构和诊断留空间。
            cost = len(json.dumps(path)) + 2
            if cost > remaining:
                omitted_by_role[name] = omitted_by_role.get(name, 0) + 1
                continue
            paths_by_role.setdefault(name, []).append(path)
            remaining -= cost
    return paths_by_role, omitted_by_role


def _shared_user_role_directory(found):
    # Codex 清单先记录用户 agents 目录，再按顺序记录当前项目的各级 agents 目录。
    user, *projects = found.directories
    return any(user[0] == project[0] or (len(user) == len(project) == 4 and user[1:3] == project[1:3])
               for project in projects)


def inspect_definitions(source, found, host_root):
    """核验当前来源的托管字段，逐项报告用户和项目定义冲突。"""
    _require_inventory(source, found)
    project_conflicts, omitted = project_role_conflicts(source, found)
    shared_directory = _shared_user_role_directory(found)
    by_name = {}
    for agent in found.agents:
        if agent.origin == "user":
            by_name.setdefault(agent.document.name, []).append(agent)
    roles = []
    for item in source.candidates:
        agents = by_name.get(item.name, [])
        row = {"role": item.name, "reason": "missing_definition"}
        if item.name in project_conflicts:
            row["project_definitions"] = project_conflicts[item.name]
        if item.name in omitted:
            row["project_definitions_omitted"] = omitted[item.name]
        roles.append(row)
        if shared_directory and agents:
            row["reason"] = "project_definition"
            continue
        if len(agents) != 1:
            if agents:
                row["reason"] = "ambiguous_definition"
            continue
        agent = agents[0]
        if (agent.path != host_root / "agents" / (item.name + ".toml")
                or not agent.document.text.startswith(_CREATED_HEADER)):
            row["reason"] = "unmanaged_definition"
            continue
        if not agent.snapshot.identity[2] & 0o200:
            row["reason"] = "read_only_definition"
            continue
        current = tomllib.loads(agent.document.text)
        target = tomllib.loads(item.body.decode())
        matches = all(current.get(key) == value for key, value in target.items())
        compatible = (all(current.get(key) == target.get(key) for key in ("name", "description"))
                      and compatible_codex_bootstrap(current.get("developer_instructions"),
                                                     target.get("developer_instructions")))
        row["reason"] = ("current_definition" if matches else "compatible_managed_template" if compatible
                         else "unknown_managed_template")
    return roles


def missing_plan(source, state, host_root):
    """维护 open 只补齐缺失的用户级内置角色。

    名称与正文以显式已验证的规范投影索引为准，不另维护第二份角色名表。
    计划仍使用 storage.Write 与后续服务 guard，不提供客户端候选选择、目标路径
    或任意正文入口。未能完整读取清单时失败关闭，防止误判同名定义不存在。
    """
    _require_complete(source, state)
    parent = host_root / "agents"
    parent_stamp = storage.directory_stamp(parent)
    existing_names = {agent.document.name for agent in state.inventory.agents if agent.origin == "user"}
    writes = []
    for item in source.candidates:
        path = parent / (item.name + ".toml")
        # 已占用的用户路径及同名用户定义都受保护。
        if storage.read(path).body is not None or item.name in existing_names:
            continue
        writes.append(storage.Write(item.id, path, storage.Snapshot(), item.body, parent_stamp))
    if writes and _shared_user_role_directory(state.inventory):
        raise ConfigError("用户与项目共用原生角色目录，请从用户范围补齐")
    return tuple(writes)


def inventory_revision(found, created):
    """仅归一化 storage 已排他创建且仍为空的目录，其余清单前像完整保留。

    此函数只在首个文件发布前由 guard 调用。发现任何并发文件、其他来源或
    不同 inode 时均保持新 revision，让现有 CAS 拒绝；不能整体跳过 inventory。
    """
    adjusted = copy.copy(found)
    adjusted.directories = []
    for entry in found.directories:
        expected = created.get(Path(entry[0]))
        if expected is not None and len(entry) == 4 and tuple(entry[1:3]) == expected and not entry[3]:
            adjusted.directories.append((entry[0], None))
        else:
            adjusted.directories.append(entry)
    return adjusted.revision()


def directory_stamp_before_own_creation(path, stamp, previous, created):
    """只还原本事务已排他创建目录的缺失前像，保留项目与所有非自有目录身份。

    项目范围的启停快照也会记录用户配置根，首次创建用户目录会改变该继承
    来源的目录链。不能整体忽略继承来源；只允许 storage 交付的同 inode、
    同用户且仍为私有 0700 目录与旧 missing 边界匹配，其余变化保持 CAS 拒绝。
    """
    if len(stamp) != len(previous):
        return stamp
    cursor = Path(path.anchor)
    adjusted = []
    for current, before in zip(stamp, previous):
        cursor /= current[0]
        expected = created.get(cursor)
        if (before == (current[0], None) and len(current) == 5 and expected == tuple(current[1:3])
                and stat.S_IMODE(current[3]) == 0o700 and current[4] == os.getuid()):
            adjusted.append(before)
        else:
            adjusted.append(current)
    return tuple(adjusted)
