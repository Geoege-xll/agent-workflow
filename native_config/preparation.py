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

from . import codecs, storage
from .activation import Activation, IDENTITY
from .contracts import ConfigError, ConflictError, MAX_BATCH, absolute_path, unique_json

INDEX = "native-agent-templates/codex/index.json"
PLACEHOLDER = "__XY_WORKFLOW_PLUGIN_ROOT__"
_CODEX_MANIFEST = Path(".codex-plugin/plugin.json")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_CREATED_HEADER = "# 由显式选择的 xy-workflow 插件候选创建；后续修改由用户维护。\n"
_LEGACY_PROJECTION = "codex-native-template-v1"
_MANAGED_PROJECTION = "codex-managed-role-bootstrap-v1"
_MANAGED_HEADER = "Codex managed role bootstrap v1: "
_MANAGED_ROLE_PLACEHOLDER = "__XY_WORKFLOW_CODEX_ROLE__"
_VERSION = re.compile(r"\d+\.\d+\.\d+(?:-[A-Za-z0-9.-]+)?\Z")
_PROJECT_ROLE_PATH_BUDGET = 8 * 1024
# 已发行 Codex 包 native-agent-templates/codex/index.json 中的原始模板 SHA。
# 旧缓存已回收时仍能独立认证原生文件中的完整三个受管字段；不能使用文件
# 自述的“准备时规范来源摘要”代替这张由新组件发行物固定的表。
_RELEASE_TEMPLATES = {
    "3.0.6": {
        "xy-android": "f74e9efe5b836a537d3d68e60388665b3554daa32f6c4cb7a40703892f4c39a4",
        "xy-apple": "f5932a5e71df801fafc90baea6d50b1e77b26c17762626c79ab0c78ec911e314",
        "xy-backend": "030ea00b974c5688e2124ba9925d3935122ff72f1aeba736671cf6e827fe2856",
        "xy-desktop": "d93b2164a97b031a874a354f12b8a3662d121486d5b1863c5b5351e2ac0a8c53",
        "xy-qa": "409ce8facf795d98e39b7b6276d2e685bc6f87ab5b88c50688e8d9b43c2771a1",
        "xy-uiux": "3d92c180c97b40d10c138fe7fc401be4636bab85aff8cc886123774f4485be20",
        "xy-web": "9c5d56c7b2b673da922af7b3401223f627f89a8356509824dfbbb4b322428fdb",
    },
    "3.1.5": {
        "xy-android": "91a5d02f6a59cf189ff8f84947c99e776bbefa52645f37d81a6f2a2799bdc01f",
        "xy-apple": "8592a7d6ef9cc32398351e1c2430252c11c5f7e334ae5014a7358592be43ee53",
        "xy-backend": "a9b27690e57f4b4302718497d80e0febce3b3ded5059ddc9e6e98dae72bafb01",
        "xy-desktop": "0a725af7262dd8b657d40c3e67c849af212cace12dff33f54e165ebc95757407",
        "xy-qa": "6b93115f111f9863d06ee1a9b2e2bbbbbe6ca6ffc9fc31c9532fc95dea5366f8",
        "xy-uiux": "8235cd486489b1dde4f1ebc5162d342a783802cb51a6e54dff11e23226bb38e0",
        "xy-web": "f80ca6afe08aca009ca2ac9214d6af8f9859708e4a291f1cac58225aadc88d27",
    },
}
_LOCAL_316_TEMPLATES = {
    # Codex local-only R12 (81e0b1d, archive a012b741…) and dd58ab9 (archive 8cf71fce…).
    # Verified against each retained candidate manifest, ZIP, template index and template bytes.
    "xy-android": ("beb16860abccab1db992616af6eb5875ead9e6cf78f67775e5c289a0a4e61696",
                   "c9d33f510f764aa242769b0cca06f4c1e170afdc4a23127d8a5cd367bdf3ab7c"),
    "xy-apple": ("1bbc7cb83bf8c97bbdee3861f4c882bd7ac125bd076cfe069e1bb91cbea7ab0e",
                 "7a8b76b49fafa746621a0c592962a69e38a0380c00f83eb0a26237760baf5205"),
    "xy-backend": ("d817b5bf831d757fa8f26192ae610758ca0d3900d449e35e8544654330c8ab85",
                   "31bb0dc7c16f17dc457d61196ebaff4006ed003121b29d83665001f84e74113d"),
    "xy-desktop": ("7be5203021b00cefd7b90ab50417a901d91a6dc2c92d66adddfe8014d0cea143",
                   "0722f0b7c91b76acc3a2618c0b38d74fd47e917de8858099329faa930971da30"),
    "xy-qa": ("3c95328f1c430982d30457646af3f76fc22391fa6978298395abd186f055457e",
              "044df7686c962c35c6b3f914da5491d953b28f7d2d651c8faebe29e1e71f4cf7"),
    "xy-uiux": ("6e910050cd9cf7cf027fbdf1f0f190a9054ea9886a60a594617be2e91eacb3ca",
                "4b4d85443871804365df54ff43f0907980792751a22fb52fe853fca18adba4b7"),
    "xy-web": ("eaac0ed2d5872fe3b5733ec46ac8959bd975242b6013a73271ae2ef8b0b28119",
               "8336f460ec101e7b45defa862ebd2a0893be5224958daeedc551b8aab29752db"),
}


def _template_bytes(fields):
    """重现发行投影器的字段顺序及 TOML 字符串转义，用于比较完整旧模板。"""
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
    template_sha256: str


@dataclass(frozen=True)
class Source:
    root: Path
    id: str
    revision: str
    candidates: tuple[Candidate, ...]
    version: str
    manifest_sha256: str
    provenance_sha256: str
    package_sha256: str


@dataclass(frozen=True)
class RegisteredLocalRebind:
    stable_family: Path
    revision: str

    def allows(self, old_root: Path) -> bool:
        return old_root.parent == self.stable_family and old_root.name in {"3.1.4", "3.1.5"}


def _released_template(version, role):
    # Official Codex releases 5f84e6e6023248cff8e09835e50d890cffbf4792
    # (3.1.4) and 64c9361 (3.1.5) carry identical native TOML template blobs.
    return _RELEASE_TEMPLATES.get("3.1.5" if version == "3.1.4" else version, {}).get(role)


def load(root: Path) -> Source:
    """静态、有界地核对双摘要；摘要只证明字节一致，信任来自显式启动来源。

    不扫描宿主缓存，不导入源包 verifier。清单全部校验路径/摘要形状，实际
    字节核对只覆盖本业务消费的候选与其规范源闭包，不加载无关 CLI 运行时。
    读取复用已有单链接、有界、目录链 no-follow 快照，并进入来源 CAS。
    """
    root = absolute_path(root)
    identity = storage.project_identity(root)
    nodes, total = {}, 0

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
        return nodes[relative].body

    metadata = unique_json(read("sources.json"))
    canonical = unique_json(read("workflow-sources.json"))
    if (not isinstance(metadata, dict) or type(metadata.get("schema_version")) is not int or metadata.get("schema_version") != 1
            or metadata.get("plugin_name") != "xy-workflow" or metadata.get("product") != "workflow-core"
            or metadata.get("host") != "codex" or not isinstance(metadata.get("plugin_version"), str)
            or not _VERSION.fullmatch(metadata["plugin_version"])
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
    if _hash(read("workflow-sources.json")) != payload["workflow-sources.json"]:
        raise ConfigError("准备来源规范清单摘要不一致")
    manifest = unique_json(read(manifest_path))
    if (not isinstance(manifest, dict) or manifest.get("name") != "xy-workflow"
            or manifest.get("version") != metadata["plugin_version"]):
        raise ConfigError("准备来源插件身份不一致")
    index = unique_json(read(INDEX))
    if (not isinstance(index, dict) or set(index) != {"schema_version", "product", "host", "version", "templates"}
            or type(index["schema_version"]) is not int or index["schema_version"] != 1 or index["product"] != "xy-workflow" or index["host"] != "codex"
            or index["version"] != metadata["plugin_version"] or not isinstance(index["templates"], list)
            or not 1 <= len(index["templates"]) <= MAX_BATCH):
        raise ConfigError("准备候选索引无效")
    candidates, names, paths = [], set(), set()
    source_id = "source_" + _hash(str(root).encode())
    projections = metadata.get("projections")
    source_files = metadata.get("source_files")
    if not isinstance(projections, dict) or not isinstance(source_files, dict):
        raise ConfigError("准备来源缺少规范投影关系")
    dependencies = ("product/ROLES.yaml", "platforms/codex/WORKER_CONSTRAINTS.md", "plugins/codex/native-agent-context.md")
    for entry in index["templates"]:
        if (not isinstance(entry, dict) or set(entry) != {"name", "description", "path", "sha256"}
                or not isinstance(entry["name"], str) or not re.fullmatch(r"xy-[a-z][a-z0-9-]{0,63}", entry["name"])
                or not isinstance(entry["description"], str) or not 1 <= len(entry["description"]) <= 2048
                or entry["name"] in names or not isinstance(entry["path"], str) or entry["path"] in paths
                or not entry["path"].startswith("native-agent-templates/codex/")
                or not entry["path"].endswith(".toml") or payload.get(entry["path"]) != entry["sha256"]):
            raise ConfigError("准备候选条目无效")
        body = read(entry["path"])
        projection = projections.get(entry["path"])
        role_source = "roles/" + entry["name"] + ".md"
        if (not isinstance(projection, dict) or projection.get("source") != role_source
                or projection.get("transform") not in (_LEGACY_PROJECTION, _MANAGED_PROJECTION)
                or projection.get("adapter") != dependencies[2]
                or projection.get("source_sha256") != sources.get(role_source)
                or projection.get("projection_sha256") != entry["sha256"]
                or projection.get("dependencies") != {name: sources.get(name) for name in dependencies}):
            raise ConfigError("准备候选规范投影关系无效")
        for relative in (role_source, *dependencies):
            expected = sources.get(relative)
            if expected is None or source_files.get(relative) != expected or _hash(read(relative)) != expected:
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
        if projection["transform"] == _LEGACY_PROJECTION and PLACEHOLDER in instructions:
            # 旧投影先解析再替换路径，随后安全序列化。
            document["developer_instructions"] = instructions.replace(PLACEHOLDER, str(root))
        elif (projection["transform"] != _MANAGED_PROJECTION or PLACEHOLDER in instructions
              or not instructions.startswith(_MANAGED_HEADER + entry["name"] + "\n")
              # 无路径引导是同一规范正文的固定角色投影；不能仅凭同名首行
              # 或自报摘要，就把另一段未授权正文当成正确的实际候选。
              or instructions != read(dependencies[2]).decode("utf-8").replace(_MANAGED_ROLE_PLACEHOLDER, entry["name"])):
            raise ConfigError("准备模板引导身份无效")
        rendered = _CREATED_HEADER.encode() + _template_bytes(document)
        codecs.parse("codex", rendered)
        names.add(entry["name"])
        paths.add(entry["path"])
        candidates.append(Candidate("candidate_" + _hash((source_id + "\0" + entry["name"]).encode()),
                                    entry["name"], rendered, entry["sha256"]))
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
    closure = [(relative, _hash(node.body)) for relative, node in ordered_nodes]
    if any(payload.get(relative) != digest for relative, digest in closure if relative != "sources.json"):
        raise ConfigError("准备来源消费闭包摘要不匹配")
    # 逐项重读关闭“先验证旧文件、随后读取新索引”的窗口；下次 guard 同样重做。
    for relative, node in nodes.items():
        if storage.read(root / relative) != node:
            raise ConflictError("准备来源在读取期间变化")
    revision = _hash(repr((identity, [(relative, node.revision()) for relative, node in ordered_nodes])).encode())
    # 物理修订用于 CAS。市场来源与缓存分别安装在不同目录，配对时使用
    # 不含路径前缀、inode 和时间戳的发行描述及已核验消费文件摘要。
    provenance = _hash(repr(closure).encode())
    return Source(root, source_id, revision, tuple(candidates), index["version"], payload[manifest_path], provenance,
                  _hash(nodes["sources.json"].body))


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
                and metadata.get("plugin_name") == "xy-workflow" and metadata.get("product") == "workflow-core"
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
    """补缺与重绑共享同一清单完整性门槛，未知项目定义不能被当作空缺。"""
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


def registered_local_rebind(source: Source | None, activation: Activation,
                            host_root: Path) -> RegisteredLocalRebind | None:
    """核验可信正式旧版到已登记本地候选的授权和来源修订。"""
    name = IDENTITY["plugin_name"]
    markets = IDENTITY["marketplaces"]
    cache = host_root / "plugins/cache"
    if (source is None or tuple(map(int, source.version.split("-", 1)[0].split("."))) < (3, 1, 6)
            or source.root != cache / markets["local"] / name / source.version):
        return None
    if (activation.public["plugin_id"] != name + "@" + markets["local"]
            or activation.public["effective_state"] != "enabled"):
        return None
    # 启停快照已从唯一登记声明解析插件位置。沿该快照确定的根静态读取
    # 与显式缓存相同的消费闭包；同版本插件声明相同仍可能对应不同发行载荷。
    manifests = [(path, snapshot) for path, snapshot in activation.snapshots.items()
                 if path.parts[-2:] == _CODEX_MANIFEST.parts]
    if len(manifests) != 1:
        return None
    path, snapshot = manifests[0]
    if snapshot.body is None or _hash(snapshot.body) != source.manifest_sha256:
        return None
    registered = capture(path.parent.parent)
    if registered is None or registered.provenance_sha256 != source.provenance_sha256:
        return None
    return RegisteredLocalRebind(cache / markets["stable"] / name, registered.revision)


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


def rebind_plan(source, found, host_root, *, registered_local: RegisteredLocalRebind | None = None):
    """挑选唯一用户定义并给出逐角色诊断；旧路径只作为数据。"""
    _require_inventory(source, found)
    local_root = host_root / "plugins/cache" / IDENTITY["marketplaces"]["local"] / IDENTITY["plugin_name"]
    project_conflicts, omitted = project_role_conflicts(source, found)
    shared_directory = _shared_user_role_directory(found)
    by_name = {}
    for agent in found.agents:
        if agent.origin == "user":
            by_name.setdefault(agent.document.name, []).append(agent)
    writes, roles, registered_local_used = [], [], None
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
        old = tomllib.loads(agent.document.text)
        target = tomllib.loads(item.body.decode())
        if all(old[key] == value for key, value in target.items()):
            row["reason"] = "current_definition"
            continue
        instructions = old["developer_instructions"]
        match = re.search(r"(?m)^资源绝对根是：([^\r\n]+)$", instructions)
        if match is None:
            row["reason"] = "unknown_managed_template"
            continue
        # 旧根必须是当前安装同族的版本目录或已核对迁移路径。仅还原模板约定的
        # 这一个位置，避免把用户加在正文里的同名路径一并替换后错误认证为原版。
        old_root = Path(match[1])
        same_family = old_root.parent == source.root.parent
        if (not old_root.is_absolute() or ".." in old_root.parts or str(old_root) != match[1]
                or not _VERSION.fullmatch(old_root.name)):
            row["reason"] = "untrusted_origin"
            continue
        row["previous_version"] = old_root.name
        if not same_family and (registered_local is None or not registered_local.allows(old_root)):
            row["reason"] = "untrusted_origin"
            continue
        if old_root == source.root:
            row["previous_source"] = "same_path"
        else:
            try:
                stamp = storage.directory_stamp(old_root)
                row["previous_source"] = "missing" if stamp[-1][1] is None else "present"
            except (OSError, ValueError):
                row["previous_source"] = "unreadable"
        normalized = {**old, "developer_instructions": instructions[:match.start(1)] + PLACEHOLDER + instructions[match.end(1):]}
        digest = _hash(_template_bytes(normalized))
        released_digest = _released_template(old_root.name, item.name)
        local_history = (same_family and old_root == local_root / "3.1.6"
                         and digest in _LOCAL_316_TEMPLATES.get(item.name, ()))
        if digest != released_digest and not local_history and not (same_family and digest == item.template_sha256):
            row["reason"] = "unknown_managed_template"
            continue
        after = codecs.patch_prepared_fields(agent.document, old, target)
        if after is None:
            row["reason"] = "definition_format_unsupported"
            continue
        row["reason"] = "rebind_available"
        writes.append(storage.Write(item.name, agent.path, agent.snapshot, after,
                                    storage.directory_stamp(agent.path.parent)))
        if not same_family:
            registered_local_used = registered_local
    return tuple(writes), registered_local_used, roles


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
