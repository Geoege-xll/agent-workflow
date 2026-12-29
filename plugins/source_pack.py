#!/usr/bin/env python3
"""插件内源包的资源／原有 helper 入口；不安装、不登记，也不派发 Agent。"""

from __future__ import annotations

import argparse
import errno
from collections.abc import Callable
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import runpy
import stat
import sys


if sys.version_info < (3, 11):
    raise SystemExit("Python >= 3.11 is required; invoke this entry with the packaged lib/python_runtime.sh")


# 入口仅信任自身物理位置。宿主传入的环境变量不能把本次调用重定向到另一个
# 插件缓存；在 helper 子上下文中重新设置它，供共用精确内置资源读取器使用。
ROOT = Path(__file__).resolve().parents[1]
# 仅供已核验的固定入口跨 exec 转交 SessionStart 的原始物理位置，不从参数或环境选包。
SESSION_ENTRY = ROOT
SESSION_GENERATION = None
PLAYWRIGHT_COMMAND = "xy-playwright"
CENTRAL_ENV = (
    "AGENT_WORKFLOW_RUNTIME_BINDING", "AGENT_WORKFLOW_PROJECT_ROOT",
    "AGENT_WORKFLOW_CONFIG_PATH", "AGENT_WORKFLOW_CORE_ROOT",
)
HELPERS = frozenset({
    "lib/documents/context_read.py",
    "lib/documents/knowledge.py",
    "lib/documents/validate_prototype_workspace.py",
    # 同一个反馈 CLI 提供显式项目的 prepare-delivery/open/status/stop 与离线 prepare/validate。
    # prepare-delivery 仅准备受管文件入口；open 验证准备后登记已允许源并启动本机受限服务，
    # 二者均不接受网页任意 root/argv/file；
    # 白名单不授予项目写权限、HTML patch 批准或系统自启动权限。
    "lib/prototype/feedback_cli.py",
    "lib/validate_project_docs.py",
    "lib/project/validate_project_config.py", "lib/project/ensure_project_id.py",
    "lib/delivery/native_usage.py", "lib/hosts/capabilities.py", "lib/project/project_profile_cli.py",
    "plugins/project_context.py",
})

PROTOTYPE_TEMPLATE_SOURCES = ("templates/prototype/page.html", "templates/prototype/prototype.css")


def _file(relative: str, root: Path = ROOT) -> Path:
    """只接受规范的包内路径；禁止软链、父目录跳转和跨源包读取。"""
    path = PurePosixPath(relative)
    if (not path.parts or path.is_absolute() or path.as_posix() != relative
            or ".." in path.parts or "\\" in relative):
        raise ValueError("resource must be a canonical plugin-relative path")
    candidate = root / relative
    for parent in (candidate, *candidate.parents):
        if parent == root:
            break
        if parent.is_symlink():
            raise ValueError("plugin resources must not use symlinks")
    if not candidate.is_file():
        raise ValueError("packaged resource is missing")
    return candidate


def _json(relative: str) -> dict:
    value = json.loads(_file(relative).read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("package metadata must be a JSON object")
    return value


def _canonical_manifest_files(source: dict) -> dict:
    if not isinstance(source, dict) or set(source) != {"schema_version", "files"} or source["schema_version"] != 1:
        raise ValueError("unsupported workflow-sources contract")
    if not isinstance(source["files"], dict) or not source["files"]:
        raise ValueError("workflow-sources files must be a nonempty object")
    return source["files"]


def _package_bootstrap_bytes(relative: str, root: Path = ROOT) -> bytes:
    """读固定发行清单或代码与资源，返回可直接核验摘要的同一次打开的字节。"""
    # 此处不能依赖尚未校验的 selected_skills.read_regular。沿用包路径边界，
    # 在同一打开文件上拒绝软硬链接、特殊节点和超额内容，避免预检触发挂起或外部读取。
    budget = 16 * 1024 * 1024
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(_file(relative, root), flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("package bootstrap source must be a single-link regular file: " + relative)
        if info.st_size > budget:
            raise ValueError("package bootstrap source exceeds read budget: " + relative)
        body = stream.read(budget + 1)
        if len(body) > budget:
            raise ValueError("package bootstrap source exceeds read budget: " + relative)
        return body


def _selected_read_verifier(*extra_sources: str) -> Callable[[str, str], None]:
    """先验证会执行的读取与身份来源，再返回供本页核对锁和目标的摘要校验器。"""

    def unique_object(pairs: list[tuple[str, object]]) -> dict:
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate package provenance key: " + key)
            result[key] = value
        return result

    source = json.loads(_package_bootstrap_bytes("workflow-sources.json"), object_pairs_hook=unique_object)
    metadata = json.loads(_package_bootstrap_bytes("sources.json"), object_pairs_hook=unique_object)
    workflow_files = _canonical_manifest_files(source)
    if (not isinstance(metadata, dict) or type(metadata.get("schema_version")) is not int
            or metadata["schema_version"] != 1 or metadata.get("product") != "workflow-core"
            or metadata.get("host") not in ("codex", "claude", "antigravity")
            or any(not isinstance(metadata.get(key), dict) for key in ("source_files", "payload_sha256"))):
        raise ValueError("unsupported selected skill package provenance")

    def verify_digest(relative: str, digest: str) -> None:
        # 必须同时出现在原样来源、来源记录和实际载荷。缺项也视为来源不匹配，
        # 锁与正文校验从读取器传回同一批字节的摘要，避免再次打开文件或混入替换版本。
        if any(records.get(relative) != digest for records in
               (workflow_files, metadata["source_files"], metadata["payload_sha256"])):
            raise ValueError("selected skill package source digest mismatch: " + relative)

    # 包初始化与身份声明也是实际导入闭包的一部分。必须在第一次导入产品模块或
    # 读取器之前核验，避免篡改的别名模块将合法的 xy-impeccable 解析为另一篇合法正文。
    for relative in ("plugins/source_pack.py", "lib/__init__.py", "lib/skills/__init__.py",
                     "lib/skills/selected_skills.py", "lib/skills/role_skills.py", "product/__init__.py",
                     "product/command_identity.py", "product/command_identity.json", *extra_sources):
        verify_digest(relative, hashlib.sha256(_package_bootstrap_bytes(relative)).hexdigest())
    from product.command_identity import load_identity
    if metadata.get("plugin_name") != load_identity(ROOT)["plugin_name"]:
        raise ValueError("unsupported selected skill package provenance")
    return verify_digest


def verify(*, anchored_metadata: dict | None = None) -> dict:
    """每次独立调用核对原样来源和装配结果；摘要只证明字节，不授予业务权限。"""
    source = _json("workflow-sources.json")
    metadata = _json("sources.json") if anchored_metadata is None else anchored_metadata
    payload = metadata.get("payload_sha256")
    if not isinstance(payload, dict):
        raise ValueError("unsupported package payload provenance")
    # 两份清单有大量交集。同次调用逐项比对声明，按路径只读一遍；不跨命令
    # 缓存结果。第三方载荷由下面的 snapshot 同时验证闭包、权限、摘要与版本。
    canonical = _canonical_manifest_files(source)
    vendor = {}
    for relative, expected in (payload | canonical).items():
        if relative in payload and payload[relative] != expected:
            raise ValueError("package payload digest mismatch: " + relative)
        if relative.startswith("third_party/selected-skills/"):
            vendor[relative] = expected
            continue
        if hashlib.sha256(_file(relative).read_bytes()).hexdigest() != expected:
            if relative not in canonical:
                raise ValueError("package payload digest mismatch: " + relative)
            raise ValueError("canonical source digest mismatch: " + relative)
    # 发行摘要不能代替外部依赖闭包：额外文件、链接与错误声明同样拒绝。
    if anchored_metadata is None:
        sys.path.insert(0, str(ROOT))
    from lib.hosts.factory import packaged_host
    from lib.skills.selected_skills import snapshot
    from product.command_identity import load_identity
    if metadata.get("plugin_name") != load_identity(ROOT)["plugin_name"]:
        raise ValueError("unsupported plugin package identity")
    packaged_host(ROOT, provenance=metadata)
    lock, _ = snapshot(ROOT)
    for name, item in lock["dependencies"].items():
        for path, record in item["files"].items():
            relative = "third_party/selected-skills/" + name + "/" + path
            if vendor.pop(relative, None) != record["sha256"]:
                raise ValueError("package payload digest mismatch: " + relative)
    if vendor:
        raise ValueError("unexpected selected skill payload")
    return metadata


class _AnchoredWorkerImports:
    """Load package modules from verified source bytes, without Python cache or path fallback."""

    namespaces = frozenset({"lib", "plugins", "product"})

    def __init__(self, metadata):
        manifest = _package_bootstrap_bytes("workflow-sources.json")
        payload = metadata["payload_sha256"]
        if hashlib.sha256(manifest).hexdigest() != payload.get("workflow-sources.json"):
            raise ValueError("Codex worker source manifest digest mismatch")
        canonical = _canonical_manifest_files(json.loads(manifest))
        self.digests = {relative: digest for relative, digest in canonical.items()
                        if metadata["source_files"].get(relative) == payload.get(relative) == digest}

    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".", 1)[0] not in self.namespaces:
            return None
        base = fullname.replace(".", "/")
        for relative, is_package in ((base + "/__init__.py", True), (base + ".py", False)):
            if relative in self.digests:
                return importlib.util.spec_from_file_location(fullname, ROOT / relative, loader=self,
                    submodule_search_locations=[] if is_package else None)
        raise ImportError("Codex worker attempted an unverified package import: " + fullname)

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        relative = Path(module.__file__).relative_to(ROOT).as_posix()
        body = _package_bootstrap_bytes(relative)
        if hashlib.sha256(body).hexdigest() != self.digests[relative]:
            raise ImportError("Codex worker package import digest mismatch: " + relative)
        exec(compile(body, module.__file__, "exec", dont_inherit=True), module.__dict__)


def _execution_context(project: Path | None) -> Path | None:
    """共享原有项目与旧中央拒绝边界；只读偏好也不能绕过当前物理源包。"""
    if any(name in os.environ for name in CENTRAL_ENV):
        raise ValueError("central bridge environment cannot be mixed with plugin source-pack execution")
    supplied = os.environ.get("AGENT_WORKFLOW_PLUGIN_ROOT")
    if supplied is not None and Path(supplied).resolve() != ROOT:
        raise ValueError("plugin root environment conflicts with this physical installation")
    if project is None:
        return None
    # 在 resolve 前检查所有祖先；否则祖先软链会被规范化抹去，使唯一 reader
    # 看见另一物理项目路径并错误命中该项目偏好，削弱既有物理目录边界。
    if (not project.is_absolute() or ".." in project.parts
            or any(node.is_symlink() for node in (project, *project.parents))):
        raise ValueError("project must be an existing physical absolute directory")
    project = project.resolve(strict=True)
    if not project.is_dir() or project == ROOT or ROOT in project.parents:
        raise ValueError("workflow project must be outside the installed plugin")
    marker = project / ".agent-workflow/runtime.json"
    if marker.exists() or marker.is_symlink():
        raise ValueError("central project tasks must stay with their original pinned runtime")
    return project


def _dispatch_preferences(args) -> int:
    """只选择固定同源入口，不解析或重写偏好，且不加载服务、启动器或安装器。"""
    # 已安装包必须完整验证摘要；源码开发只使用自身物理根中的唯一纯合同。任何
    # 元数据残缺仍进入 verify 并拒绝，不能借删除一份元数据退回源码模式。
    if any((ROOT / name).exists() or (ROOT / name).is_symlink()
           for name in ("workflow-sources.json", "sources.json")):
        verify()
        entry = _file("plugins/dispatch_preferences.py")
    else:
        from product.command_identity import load_identity
        load_identity(ROOT)
        entry = _file("native_config/preference_contract.py")
    project = _execution_context(args.project)
    arguments = ["--host", args.host, "--agent", args.agent]
    if project is not None:
        arguments.extend(("--project", str(project)))
    if args.home is not None:
        arguments.extend(("--home", str(args.home)))
    # run_path 不导入 native_config/__init__，避免源码模式碰巧加载服务依赖；
    # reader 本身的 main 返回固定八字段或脱敏失败，保持原始退出码与语义。
    sys.dont_write_bytecode = True
    return runpy.run_path(str(entry))["main"](arguments)


def _shared_resource_provenance(metadata: dict) -> tuple[str, Callable[[str], str]]:
    source_files = metadata["source_files"]
    payload = metadata["payload_sha256"]
    manifest = _package_bootstrap_bytes("workflow-sources.json")
    if (not isinstance(source_files, dict)
            or payload.get("workflow-sources.json") != hashlib.sha256(manifest).hexdigest()):
        raise ValueError("shared resource package provenance is missing or inconsistent")
    canonical = _canonical_manifest_files(json.loads(manifest))

    def source_digest(relative: str) -> str:
        digest = canonical.get(relative)
        if digest is None or source_files.get(relative) != digest or payload.get(relative) != digest:
            raise ValueError("shared resource package source digest mismatch: " + relative)
        return digest

    from product.release_channels import VERSION_SOURCE, version_from_bytes
    version_bytes = _package_bootstrap_bytes(VERSION_SOURCE)
    if hashlib.sha256(version_bytes).hexdigest() != source_digest(VERSION_SOURCE):
        raise ValueError("shared resource package version digest mismatch")
    version = version_from_bytes(version_bytes)
    if metadata["plugin_version"] != version:
        raise ValueError("shared resource package version mismatch")
    return version, source_digest


def _read_shared_document_rule(logical_path: str, metadata: dict) -> tuple[Path, bytes] | None:
    from lib.documents.prototype_templates import DOCUMENT_RESOURCE_GROUPS, read_document_rule

    rules = DOCUMENT_RESOURCE_GROUPS["standards"]
    if logical_path not in rules:
        return None
    # helper 已校验当前物理包的原样来源和发行载荷。续页用三份清单中的固定摘要
    # 定位同版本槽，只打开共享组内选中的规则正文作为分页来源。
    version, source_digest = _shared_resource_provenance(metadata)
    return read_document_rule(logical_path, version, {relative: source_digest(relative) for relative in rules})


def _shared_resources(command: str, *, provision: bool, group: str | None = None) -> int:
    _execution_context(None)
    sys.dont_write_bytecode = True
    metadata = verify()
    version, source_digest = _shared_resource_provenance(metadata)

    def source_bytes(relative: str) -> bytes:
        # 发布使用本次即读即验的字节，不能从项目、历史槽或其他宿主包取备用资源。
        body = _package_bootstrap_bytes(relative)
        if hashlib.sha256(body).hexdigest() != source_digest(relative):
            raise ValueError("shared resource package source digest mismatch: " + relative)
        return body

    source_bytes("lib/documents/prototype_templates.py")
    from lib.documents.prototype_templates import DOCUMENT_RESOURCE_GROUPS, resolve_resources

    receipt = {"plugin_root": str(ROOT), "host": metadata["host"], "plugin_version": version}
    if command == "prototype-templates":
        templates = {PurePosixPath(path).name: source_bytes(path) for path in PROTOTYPE_TEMPLATE_SOURCES}
        result = resolve_resources("templates", "prototype", version, templates, provision=provision)
        receipt.update(pair_sha256=result.pop("sha256"), **result)
    else:
        # 只准备本阶段显式选择的一组；兼容不指定组时聚合定位或准备原有两组。
        selected = {group: DOCUMENT_RESOURCE_GROUPS[group]} if group is not None else DOCUMENT_RESOURCE_GROUPS
        groups = {
            namespace: {PurePosixPath(path).name: source_bytes(path) for path in relatives}
            for namespace, relatives in selected.items()
        }
        results = {
            namespace: resolve_resources(namespace, "docs", version, assets, provision=False)
            for namespace, assets in groups.items()
        }
        for namespace, relatives in selected.items():
            result = results[namespace]
            if provision and result["status"] != "ready":
                result = resolve_resources(namespace, "docs", version, groups[namespace], provision=True)
                results[namespace] = result
            paths = result.setdefault("assets", {})
            for relative in relatives:
                asset = paths.setdefault(PurePosixPath(relative).name, {"sha256": source_digest(relative)})
                asset.update(logical_path=relative, source_path=str(ROOT / relative))
        receipt.update(status="ready" if all(result["status"] == "ready" for result in results.values())
                       else "not_provisioned", **results)
    print(json.dumps(receipt))
    return 0


def _runtime_store(manifest: dict) -> dict:
    relative = "plugins/runtime_store.py"
    body = _package_bootstrap_bytes(relative)
    if hashlib.sha256(body).hexdigest() != manifest["payload_sha256"].get(relative):
        raise ValueError("runtime resolver digest mismatch")
    # 在核对过的同一份字节上求值，避免先导入宿主缓存的 plugins 包或旁路 pyc。
    filename = str(ROOT / relative)
    namespace = {"__name__": "runtime_store", "__file__": filename}
    exec(compile(body, filename, "exec"), namespace)
    return namespace


def _session_binding(entry: Path, host: str, pm_id: str, project: Path, data: Path,
                     generation: str | None = None) -> tuple[Path, bytes]:
    # 只绑定宿主实际加载的固定入口物理路径以及项目/数据目录节点。插件原地更新会改变
    # entry 目录 inode 与 sources.json 摘要，代码完整性由每次执行的 verify() 独立核验，
    # 不再因原地升级打断进行中的会话。摘要仅用于定位和一致性核对，不作为授权凭据。
    identities = []
    for index, path in enumerate((entry, project, data)):
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or path.resolve(strict=True) != path:
            raise ValueError("SessionStart requires physical directories")
        identities.append([str(path)] if index == 0 else [str(path), info.st_dev, info.st_ino])
    _package_bootstrap_bytes("sources.json", entry)
    value = [1 if generation is None else 2, host, pm_id, "plugin", identities]
    if generation is not None:
        value.append(generation)
    body = json.dumps(value, separators=(",", ":")).encode()
    return data / "sessions" / (hashlib.sha256(body).hexdigest() + ".json"), body


def _publish_session_record(path: Path, expected: bytes) -> None:
    """Atomically write an owner-only SessionStart locator without external imports."""
    import secrets
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(6)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(tmp, flags, 0o600)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(expected)
        except BaseException:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise
        os.replace(tmp, path)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
    if _read_session(path) != expected:
        raise ValueError("SessionStart record changed")


def _session_directory(data: Path, project: Path, entry: Path, *, create: bool) -> None:
    if (data.is_relative_to(project) or project.is_relative_to(data)
            or data.is_relative_to(entry) or entry.is_relative_to(data)
            or any(ord(c) < 32 for c in str(data))):
        raise ValueError("SessionStart project mismatch: data directory must be separate from the project and plugin")
    folder = data / "sessions"
    if create and not folder.exists():
        if not data.exists():
            data.mkdir(mode=0o700, parents=True, exist_ok=True)
        folder.mkdir(mode=0o700, exist_ok=True)
    info = folder.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("unsafe SessionStart directory")


def _read_session(path: Path) -> bytes:
    # 不能让用户提供的目标是链接、FIFO 或共享文件。权限与内容必须来自同一描述符。
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_size > 65536):
            raise ValueError("unsafe SessionStart record")
        return stream.read(65537)


def session_data(entry: Path, host: str, pm_id: str, project: Path, *, publish: bool) -> Path:
    """受信任 SessionStart 发布定位记录。Stop 只复用记录，不准备运行时或任务池。"""
    from lib.harness.dispatch.private_storage import store_bytes

    resolver = _runtime_store(json.loads(_package_bootstrap_bytes("sources.json")))
    data = resolver["plugin_data_root"](host)
    resolver["check_entry_data"](entry, host, data)
    _session_directory(data, project, entry, create=publish)
    if publish and host == "codex":
        # A sandbox grant can create the exact session leaf only if its parent exists.
        # The trusted hook prepares no PM plan, guard or project file.
        parent = data / "workflows"
        if not os.path.lexists(parent):
            parent.mkdir(mode=0o700, exist_ok=True)
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("unsafe workflow directory")
    path, expected = _session_binding(entry, host, pm_id, project, data)
    try:
        actual = _read_session(path)
    except FileNotFoundError:
        if not publish:
            raise
        # 同一 PM 的并发恢复生成完全相同的内容，用原有私有原子发布，重复事件只读。
        store_bytes(path, expected)
        actual = _read_session(path)
    if actual != expected:
        raise ValueError("SessionStart record changed")
    from lib.harness.dispatch import session_storage
    if session_storage.namespace(data, host) is not None:
        entry_sha = hashlib.sha256(_package_bootstrap_bytes("sources.json", entry)).hexdigest()
        generation = (session_storage.register(data, project, pm_id, entry, entry_sha) if publish else
                      session_storage.active_generation(data, project, pm_id, entry, entry_sha))
        if generation is None:
            raise ValueError("resume through current native SessionStart")
        path, body = _session_binding(entry, host, pm_id, project, data, generation)
        try:
            actual = _read_session(path)
        except FileNotFoundError:
            if not publish:
                raise
            store_bytes(path, body)
            actual = _read_session(path)
        if actual != body:
            raise ValueError("native SessionStart generation record changed")
    return path


def _bound_data(host: str, raw: str, resolver: dict) -> Path:
    # 不能覆盖宿主的现有值。定位不代表授权，后续还要核验会话记录或签发证明。
    key = "PLUGIN_DATA" if host == "codex" else "CLAUDE_PLUGIN_DATA"
    if os.environ.setdefault(key, raw) != raw:
        raise ValueError("conflicting native plugin data")
    return resolver["plugin_data_root"](host)


def _restore_session(argv: list[str]) -> list[str]:
    global SESSION_GENERATION
    SESSION_GENERATION = None
    # Hook 变量未必进入普通工具 Shell。只在固定位置接收完整定位记录，不接收任意数据根。
    # 运行时切换和 helper 在同一次进程树内继承校验结果，不改用户环境或宿主配置。
    offset = 2 if argv[:1] == ["harness"] else 0
    if argv[offset:offset+1] != ["--session-data"]:
        return argv
    arguments = argv[offset+1:]
    if len(arguments) < 2 or "--session-data" in arguments[1:]:
        raise ValueError("expected one SessionStart record and action")
    raw, *tail = arguments
    path = Path(raw)
    if (not path.is_absolute() or str(path) != raw or path.parent.name != "sessions"
            or ".." in path.parts or len(path.name) != 69 or not path.name.endswith(".json")
            or any(c not in "0123456789abcdef" for c in path.stem)):
        raise ValueError("invalid SessionStart record path")
    metadata = json.loads(_package_bootstrap_bytes("sources.json"))
    host = metadata["host"]
    resolver = _runtime_store(metadata)
    data = path.parent.parent
    resolver["check_entry_data"](ROOT, host, data)
    _bound_data(host, str(data), resolver)
    cwd = _execution_context(Path.cwd())
    from types import ModuleType
    harness = ModuleType("harness_cli")
    harness.__file__ = str(ROOT / "lib/harness/dispatch/harness_cli.py")
    _AnchoredWorkerImports(metadata).exec_module(harness)

    def _tail_pm_id() -> str | None:
        for i, item in enumerate(tail):
            if item == "--pm-id" and i + 1 < len(tail):
                return tail[i + 1]
            if item.startswith("--pm-id="):
                return item.partition("=")[2]
        return None

    def _ensure_codex_workflows() -> None:
        if host != "codex":
            return
        parent = data / "workflows"
        if not os.path.lexists(parent):
            parent.mkdir(mode=0o700, exist_ok=True)
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("unsafe workflow directory")

    is_read_only = argv[:2] == ["harness", "read"] or argv[:1] != ["harness"]
    generation = None

    def _try_rebind_record(project_dir: Path, target_pm: str, failure: str) -> Path | None:
        # Only a missing locator needs the native PM reader. Load it after package verification.
        verify()
        from lib.harness.dispatch.native_evidence import verify_pm_session
        if not verify_pm_session(host, target_pm.partition(":")[2], project_dir):
            raise ValueError(failure) from None
        # Read-only commands in Codex's default sandbox cannot write outside the workspace.
        # Allow verified in-memory continuation on read-only commands when disk write hits EPERM/EACCES/EROFS.
        import errno
        try:
            _session_directory(data, project_dir, ROOT, create=True)
            _ensure_codex_workflows()
            target_path, target_body = _session_binding(ROOT, host, target_pm, project_dir, data, generation)
            _publish_session_record(target_path, target_body)
            return target_path
        except OSError as exc:
            if is_read_only and exc.errno in {errno.EPERM, errno.EACCES, errno.EROFS}:
                return None
            raise

    missing_record = False
    try:
        body = _read_session(path)
    except FileNotFoundError:
        missing_record = True
        body = b""

    restored_claude_project = False
    if missing_record:
        if host == "codex":
            native_tid = os.environ.get("CODEX_THREAD_ID")
            pm_id = ("codex:" + native_tid) if native_tid else ""
        else:
            native_sid = os.environ.get("CLAUDE_CODE_SESSION_ID")
            pm_id = ("claude:" + native_sid) if native_sid else (_tail_pm_id() or "")
        if not pm_id:
            raise ValueError("SessionStart record missing; resume the original PM with SessionStart enabled.")
        project = (_execution_context(Path(os.environ["CLAUDE_PROJECT_DIR"]))
                   if host == "claude" and "CLAUDE_PROJECT_DIR" in os.environ else cwd)
        if not cwd.is_relative_to(project):
            raise ValueError("SessionStart project mismatch")
        pm_id = harness._identity(host, pm_id)
        current = _try_rebind_record(project, pm_id,
                                     "SessionStart record missing; resume the original PM with SessionStart enabled.")
        stale = current is not None
    else:
        payload = json.loads(body)
        if (not isinstance(payload, list) or len(payload) not in (5, 6)
                or payload[0] != (1 if len(payload) == 5 else 2)):
            raise ValueError("invalid SessionStart record")
        if len(payload) == 6:
            generation = payload[5]
            if not isinstance(generation, str) or len(generation) != 32 or any(c not in "0123456789abcdef" for c in generation):
                raise ValueError("invalid native SessionStart generation")
        pm_id = payload[2]
        if not isinstance(pm_id, str):
            raise ValueError("invalid SessionStart PM")
        if host == "claude" and "CLAUDE_PROJECT_DIR" in os.environ:
            project = _execution_context(Path(os.environ["CLAUDE_PROJECT_DIR"]))
        elif (host == "claude" and isinstance(payload[4], list) and len(payload[4]) == 3
              and isinstance(payload[4][1], list) and payload[4][1] and isinstance(payload[4][1][0], str)):
            # Claude's persistent Bash may have cd'd into a project subdirectory without
            # propagating CLAUDE_PROJECT_DIR; allow resolving back to the bound project root
            # only when the physical cwd stays strictly inside it.
            candidate = _execution_context(Path(payload[4][1][0]))
            if cwd.is_relative_to(candidate):
                project = candidate
                restored_claude_project = True
            else:
                project = cwd
        else:
            project = cwd
        if not cwd.is_relative_to(project):
            raise ValueError("SessionStart project mismatch")
        _session_directory(data, project, ROOT, create=False)
        current, expected = _session_binding(ROOT, host, pm_id, project, data, generation)
        stale = (path, body) != (current, expected)
        if stale:
            identities = payload[4]
            now = json.loads(expected)
            same_binding = (
                hashlib.sha256(body).hexdigest() == path.stem and payload[:3] == now[:3]
                and isinstance(identities, list) and identities[1:] == now[4][1:]
                and isinstance(identities[0], list) and bool(identities[0]) and isinstance(identities[0][0], str)
            )
            if not same_binding:
                raise ValueError("SessionStart source, record or project mismatch")
            # Legacy binding (pre-decoupled manifest/inode) or cross-version plugin upgrade:
            # verify current native PM identity + transcript, then seamlessly refresh locator.
            harness._identity(host, pm_id)
            try:
                if _read_session(current) != expected:
                    raise ValueError("SessionStart record changed")
            except FileNotFoundError:
                current = _try_rebind_record(
                    project, pm_id, "SessionStart source changed. Resume the original PM with SessionStart enabled.")
                stale = current is not None
        else:
            harness._identity(host, pm_id)
    if not is_read_only:
        verify()
        from lib.harness.dispatch import session_storage
        if session_storage.namespace(data, host) is not None:
            entry_sha = hashlib.sha256(_package_bootstrap_bytes("sources.json", ROOT)).hexdigest()
            if not generation or session_storage.active_generation(data, project, pm_id, ROOT, entry_sha) != generation:
                raise ValueError("native PM locator is read-only; resume through current SessionStart")
    SESSION_GENERATION = generation
    if restored_claude_project:
        os.environ.setdefault("CLAUDE_PROJECT_DIR", str(project))
    if stale:
        print(f"Use the current SessionStart locator for subsequent commands: {current}", file=sys.stderr)
    # PM 工具还有独立参数解析器。拒绝它们的范围缩写和重复覆盖，防止二次解析越界。
    for i, item in enumerate(tail):
        name, equal, value = item.partition("=")
        if name.startswith("--a") and "--all-pms".startswith(name):
            raise ValueError("SessionStart requires the original PM")
        if not name.startswith("--") or name == "--":
            continue
        for option, expected in (("--pm-id", pm_id), ("--project", str(project)), ("--root", str(project))):
            if option.startswith(name) and (name != option or
                    (value if equal else tail[i+1] if i+1 < len(tail) else None) != expected):
                raise ValueError("SessionStart PM identity or project mismatch")
    return [*argv[:offset], *tail]


def run_hook(script: str) -> None:
    """由固定宿主 Hook 调用，入口名称与目标运行时都由已核验的模块检查。"""
    manifest = json.loads(_package_bootstrap_bytes("sources.json"))
    _runtime_store(manifest)["run_hook"](ROOT, script)


def _resolve_runtime() -> Path:
    """固定入口只加载清单内的路由器。源码和未接入的 AGY 保留自身入口。"""
    if not (ROOT / "sources.json").exists() and not (ROOT / "sources.json").is_symlink():
        return ROOT
    manifest = json.loads(_package_bootstrap_bytes("sources.json"))
    if manifest["host"] == "antigravity":
        return ROOT
    return _runtime_store(manifest)["resolve_runtime"](ROOT)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] in (["codex-worker"], ["--worker-data"]):
        # 拒绝从普通入口自选来源，也不能回显私有参数。
        return 2
    try:
        argv = _restore_session(argv)
        current = _resolve_runtime()
        if current != ROOT:
            _execution_context(None)
            os.environ.pop("AGENT_WORKFLOW_PLUGIN_ROOT", None)
            # 每条命令只选一次。清空旧解释器模块缓存，原样保留私有 stdin 和退出码。
            bootstrap = (
                "import sys; sys.path.insert(0,sys.argv[1]); "
                "from plugins import source_pack as entry; "
                "entry.SESSION_ENTRY = entry.Path(sys.argv[2]); "
                "entry.SESSION_GENERATION = sys.argv[3] or None; "
                "raise SystemExit(entry._dispatch(sys.argv[4:]))"
            )
            os.execv(sys.executable, [sys.executable, "-ISB", "-X", "utf8", "-X",
                                     "pycache_prefix=/dev/null", "-c", bootstrap,
                                     str(current), str(ROOT), SESSION_GENERATION or "", *argv])
    except (RuntimeError, ValueError, OSError, KeyError, TypeError, ImportError, RecursionError) as exc:
        _report_failure(exc)
        return 2
    return _dispatch(argv)


def _report_failure(error):
    print("[ERROR] " + str(error), file=sys.stderr)
    contracts = sys.modules.get("lib.runtime.contracts")
    if contracts is not None:
        diagnosis = contracts.fault_details(error)
    elif isinstance(error, OSError) and error.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
        diagnosis = {"code": "permission_denied", "next_action": "doctor_permissions", "errno": error.errno}
    elif isinstance(error, BlockingIOError):
        diagnosis = {"code": "resource_busy", "next_action": "verify_original_process_stop"}
    else:
        # A failed bootstrap cannot import unverified package code merely to
        # classify itself. The verified independent entry can diagnose it.
        diagnosis = {"code": "original_invalid", "next_action": "preserve_and_inspect_original"}
    print(json.dumps({"error": diagnosis}, ensure_ascii=False), file=sys.stderr)


def _dispatch(argv: list[str]) -> int:
    # 在进入业务命令、可能生成新领取前钉住当前物理包。旧入口跨 exec 也会经过这里。
    # 清理拿不到独占锁时保留该包，切换活动指针本身不受影响。
    if SESSION_ENTRY == ROOT:
        return _run_command(argv)
    import fcntl
    try:
        fd = os.open(ROOT, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            if not os.path.samestat(os.fstat(fd), ROOT.stat()):
                raise ValueError("运行时已切换，请从固定入口重试")
            return _run_command(argv)
        finally:
            os.close(fd)
    except (OSError, ValueError) as exc:
        _report_failure(exc)
        return 2


def _run_command(argv: list[str]) -> int:
    sys.path.insert(0, str(ROOT))
    try:
        if argv and argv[0] in ("prototype-templates", "document-resources"):
            command, *arguments = argv
            if arguments[:1] not in (["locate"], ["provision"]):
                raise ValueError(command + " requires exactly locate or provision")
            group = None
            if command == "document-resources" and arguments[1:] in (["templates"], ["standards"]):
                group = arguments[1]
            elif len(arguments) != 1:
                raise ValueError(command + " requires exactly locate or provision"
                                 + (" and may select templates or standards" if command == "document-resources" else ""))
            return _shared_resources(command, provision=arguments[0] == "provision", group=group)
        # 本命令无需从未经验证的身份模块解析 Playwright 命令名。先绑定分页实际
        # 使用的来源，其他子命令继续走原有解析和全量验证入口。
        if argv[:2] in (["selected-skills", "read"], ["selected-skills", "query"]):
            # 普通分段读取不依赖辅助查询；只有执行 query 才先核对专题适配器。
            extra_sources = ("lib/skills/ui_ux_pro_max.py",) if argv[1] == "query" else ()
            verify_source = _selected_read_verifier(*extra_sources)
            from lib.skills.selected_skills import main as selected_main
            return selected_main(argv[1:], root=ROOT, verify_source=verify_source)
    except (ValueError, OSError, KeyError) as exc:
        _report_failure(exc)
        return 2
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    resource = commands.add_parser("resource", help="locate a verified packaged resource")
    resource.add_argument("path")
    commands.add_parser("prototype-templates", help="locate or provision the verified official HTML/CSS pair")
    commands.add_parser("document-resources", help="locate or provision verified Markdown templates or standards")
    selected = commands.add_parser("selected-skills", help="check, diagnose, read or query the bundled selected resources")
    selected.add_argument("arguments", nargs=argparse.REMAINDER)
    playwright = commands.add_parser(PLAYWRIGHT_COMMAND, help="run the fixed bundled Playwright CLI; doctor reports readiness")
    playwright.add_argument("arguments", nargs=argparse.REMAINDER)
    web = commands.add_parser("xy-web-guidance", help="query the fixed official local modern Web package")
    web.add_argument("arguments", nargs=argparse.REMAINDER)
    apple = commands.add_parser("apple-skills", help="check/read local Xcode original SwiftUI guidance without launching Xcode")
    apple.add_argument("arguments", nargs=argparse.REMAINDER)
    helper = commands.add_parser("helper", allow_abbrev=False, help="execute an original packaged workflow helper")
    helper.add_argument("--project", required=True, type=Path)
    helper.add_argument("path", choices=sorted(HELPERS))
    helper.add_argument("arguments", nargs=argparse.REMAINDER)
    harness = commands.add_parser("harness", help="run a packaged PM action for the current native session")
    harness.add_argument("mode", choices=("read", "write"))
    harness.add_argument("arguments", nargs=argparse.REMAINDER)
    preferences = commands.add_parser("dispatch-preferences", help="read logical native dispatch preferences without starting a service")
    preferences.add_argument("--host", choices=("codex", "claude", "antigravity"), required=True)
    preferences.add_argument("--agent", required=True)
    preferences.add_argument("--project", type=Path)
    preferences.add_argument("--home", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "dispatch-preferences":
            return _dispatch_preferences(args)
        if args.command == "harness":
            # 短入口也必须核对模块来源。拒绝额外同名包、字节码和搜索路径覆盖；
            # 仍只由上面的固定入口选择一次活动运行时。
            metadata = _json("sources.json")
            reader = _AnchoredWorkerImports(metadata)
            # 派发偏好是唯一重命名的 Python 投影，不能给所有派生资源开放导入。
            target = "plugins/dispatch_preferences.py"
            source = "native_config/preference_contract.py"
            digest = metadata["source_files"][source]
            if (metadata["payload_sha256"][target] != digest or metadata["projections"][target] != {
                    "source": source, "transform": "identity", "source_sha256": digest, "projection_sha256": digest}):
                raise ValueError("invalid dispatch preference projection")
            reader.digests[target] = digest
            sys.meta_path.insert(0, reader)
            verify(anchored_metadata=metadata)
        else:
            metadata = verify()
        # Native workers inherit host permissions. A thread variable or another PM's
        # locator cannot identify the current process as the dedicated coordinator.
        if (metadata["host"] == "antigravity" and args.command in
                {PLAYWRIGHT_COMMAND, "helper", "selected-skills", "apple-skills", "xy-web-guidance"}):
            from lib.harness.dispatch import harness_cli
            if harness_cli.managed_invocation(getattr(args, "project", None)):
                cwd = Path.cwd()
                project = Path(os.environ.get("CLAUDE_PROJECT_DIR", cwd))
                if (not cwd.is_relative_to(project) or getattr(args, "project", project) != project
                        or not harness_cli.pm_source_command(project, argv)):
                    raise ValueError("managed session cannot execute this command. Use an approved inspection command.")
        if args.command == "selected-skills":
            from lib.skills.selected_skills import main as selected_main
            return selected_main(args.arguments, root=ROOT)
        if args.command == "xy-web-guidance":
            from lib.skills.modern_web_runtime import run as web_run
            return web_run(args.arguments, root=ROOT)
        if args.command == "apple-skills":
            from lib.skills.apple_guidance import main as apple_main
            return apple_main(args.arguments)
        if args.command == PLAYWRIGHT_COMMAND:
            from lib.skills.playwright_runtime import run as playwright_run
            return playwright_run(args.arguments, root=ROOT)
        if args.command == "resource":
            relative = args.path
            if relative not in _json("workflow-sources.json")["files"]:
                raise ValueError("resource is not an original packaged source")
            path = _file(relative)
            print(json.dumps({"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                              "plugin_version": metadata["plugin_version"], "runtime_verified": False}))
            return 0
        if args.command == "harness":
            # 固定启动器不能指定 helper、活动实体或执行目录。Codex 以实际 cwd 为准，
            # Claude 的工具可以在项目的子目录执行，仍绑定 SessionStart 的物理项目。
            host = metadata["host"]
            if host not in ("codex", "claude"):
                raise ValueError("Harness requires the installed Codex or Claude package")
            cwd = Path.cwd()
            project = _execution_context(Path(os.environ.get("CLAUDE_PROJECT_DIR", cwd))
                                         if host == "claude" else cwd)
            if not cwd.is_relative_to(project):
                raise ValueError("Harness working directory is outside the native project")
        else:
            project = _execution_context(args.project)
        # 不改变旧中央变量或猜测 HOME。项目 cwd、插件根和当前参数在这一次进程
        # 内同时确定；原 CLI 自己继续校验 Task Pack、门禁、规范和写入授权。
        os.environ["AGENT_WORKFLOW_PLUGIN_ROOT"] = str(ROOT)
        os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
        sys.dont_write_bytecode = True
        os.chdir(project)
        sys.path.insert(0, str(ROOT))
        if args.command == "harness":
            from lib.harness.dispatch.harness_cli import main as harness_main
            from lib.harness.dispatch import session_storage
            with session_storage.invocation(SESSION_GENERATION):
                return harness_main(project, metadata, args.mode, args.arguments)
        sys.argv = [str(_file(args.path)), *args.arguments]
        if args.path == "lib/documents/context_read.py":
            from lib.documents.context_read import main as context_read
            return context_read(shared_rule_reader=lambda logical: _read_shared_document_rule(logical, metadata))
        # 以原包名运行，保留lib内部相对导入。run_path不会像真正脚本进程那样
        # 加入脚本目录，容易误入旧平铺import分支；模块入口保持原有包语义。
        runpy.run_module(args.path[:-3].replace("/", "."), run_name="__main__", alter_sys=True)
        return 0
    except (ValueError, OSError, KeyError, ImportError) as exc:
        _report_failure(exc)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
