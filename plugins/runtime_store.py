"""宿主插件数据目录内的独立运行时。只从显式授权的候选摘要激活，不从项目或搜索路径加载代码。"""
from __future__ import annotations

import argparse
import ast
from contextlib import ExitStack, contextmanager
import fcntl
from functools import cache
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import runpy
import stat
import subprocess
import sys
import tempfile
import zipfile

HOSTS = ("codex", "claude")
MANIFEST = "candidate-manifest.json"
SHA = re.compile("[0-9a-f]{64}")


class RuntimeFault(RuntimeError):
    """Machine-readable runtime failure, compatible with callers catching RuntimeError."""

    def __init__(self, message, code):
        super().__init__(message)
        self.code = code


def _require(ok, message, *, code="contract_invalid"):
    if not ok:
        raise RuntimeFault(message, code)


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _object(data):
    def unique(pairs):
        value = dict(pairs)
        _require(len(value) == len(pairs), "JSON 含重复字段")
        return value

    value = json.loads(data, object_pairs_hook=unique)
    _require(isinstance(value, dict), "运行时记录必须是对象")
    return value


def _exists(path):
    # 权限拒绝、I/O 错误和悬空链接都不能视为首次使用，否则可能跳过在办保护或活动指针。
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def _physical(path, *, directory=False, private=False):
    info = path.lstat()
    valid = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    _require(valid and path.resolve(strict=True) == path, "需要无链接的物理路径", code="original_changed")
    if private:
        _require(info.st_uid == os.getuid() and not info.st_mode & 0o022, "运行时所有者或权限错误", code="permission_denied")


def _read(path, *, private=True):
    _physical(path, private=private)
    return path.read_bytes()


def plugin_data_root(host: str) -> Path:
    """按已核验的包身份只读解析官方数据目录。配置缺失或路径不安全时抛 RuntimeError。"""
    _require(host in HOSTS, "未知运行时宿主")
    # Codex 可同时投影兼容变量，不根据变量存在顺序、HOME 或历史记录覆盖值猜测宿主。
    key = "PLUGIN_DATA" if host == "codex" else "CLAUDE_PLUGIN_DATA"
    raw = os.environ.get(key)
    _require(raw, f"缺少宿主插件数据目录 {key}")
    base = Path(raw)
    _require(base.is_absolute() and str(base) == raw and ".." not in base.parts
             and base != Path(base.anchor) and base != Path.home()
             and ".xy-workflow" not in (part.casefold() for part in base.parts),
             f"{key} 必须指向独立的物理绝对目录")
    try:
        # 首次读取允许目录尚未创建，但已有祖先必须是真实目录，含悬空链接也拒绝。
        for directory in (*reversed(base.parents), base):
            if not _exists(directory):
                break
            _physical(directory, directory=True, private=directory == base)
            if directory == base.parent:
                info = directory.lstat()
                _require(not info.st_mode & 0o022 or info.st_mode & stat.S_ISVTX,
                         f"{key} 的父目录可被其他用户写入")
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"无法验证宿主插件数据目录 {key}") from exc
    return base



def cache_data_root(root: Path, name: str) -> Path | None:
    """Derive the sibling data namespace from a native cache entry, never from a default market."""
    package = root.parent
    market = package.parent
    plugins = market.parent.parent
    if package.name != name or market.parent.name != "cache" or plugins.name != "plugins":
        return None
    return plugins / "data" / f"{name}-{market.name}"


def check_entry_data(root: Path, host: str, data: Path) -> None:
    """A host cache entry cannot use another marketplace's data locator.

    Independent expanded candidates have no marketplace identity and keep
    the explicit data-root contract. Native cache paths have a stable market
    component even when the host changes the version directory.
    """
    expected = cache_data_root(Path(root), "xy-workflow")
    if expected is not None:
        _require(data == expected, "native SessionStart locator belongs to a different marketplace",
                 code="original_changed")


def _store(host, *, create=False):
    base = plugin_data_root(host)
    store = base / "runtime"
    if create:
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
        _physical(base, directory=True, private=True)
        store.mkdir(mode=0o700, exist_ok=True)
    if _exists(store):
        _physical(store, directory=True, private=True)
    return store


def _parse_manifest(body, pin, host):
    _require(SHA.fullmatch(pin) and _digest(body) == pin, "候选清单与可信摘要不符", code="original_invalid")
    manifest = _object(body)
    source = manifest["source"]
    version = manifest["versions"]["workflow"]
    _require(type(manifest["schema_version"]) is int and manifest["schema_version"] == 1
             and manifest["status"] == "BUILD_VERIFIED" and manifest["runtime_verified"] is False
             and type(source["dirty"]) is bool and re.fullmatch("[0-9a-f]{40}", source["revision"])
             and SHA.fullmatch(source["tree_sha256"]), "候选构建状态或来源无效")
    _require(re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}(?:-alpha\.[1-9][0-9]*)?", version)
             and manifest["channel"] == ("alpha" if "-alpha." in version else "stable")
             and manifest["versions"]["native-config"] == version
             and manifest["version_sources"] == dict.fromkeys(("workflow", "native-config"), "product/PLUGIN_VERSION"),
             "候选版本或渠道无效")
    # 整份清单仍由外部摘要固定。只选择本宿主唯一的标准路径，不解包或探测其它宿主。
    relative = f"workflow/xy-workflow-{host}-{version}.zip"
    rows = [row for row in manifest["artifacts"]
            if row.get("path") == relative or (row.get("host") == host and row.get("kind") == "plugin")]
    _require(len(rows) == 1 and rows[0]["path"] == relative and rows[0]["host"] == host
             and rows[0]["product"] == "workflow" and rows[0]["kind"] == "plugin"
             and rows[0]["version"] == version and SHA.fullmatch(rows[0]["sha256"])
             and SHA.fullmatch(manifest["runtime_sources_sha256"][host]), "本端候选归档身份错误")
    return manifest, rows[0]


def _host(root, sources):
    host = sources["host"]
    _require(host in HOSTS and sources["product"] == "workflow-core"
             and sources["plugin_name"] == "xy-workflow" and type(sources["schema_version"]) is int
             and sources["schema_version"] == 1, "运行时宿主身份错误")
    native = f".{host}-plugin/plugin.json"
    adapter = _object(_read(root / "plugins/host-adapter.json", private=False))
    plugin = _object(_read(root / native, private=False))
    _require(type(adapter["schema_version"]) is int and adapter == {
        "schema_version": 1, "host": host, "manifest_target": native,
    } and plugin["name"] == sources["plugin_name"] and plugin["version"] == sources["plugin_version"]
        and not any(_exists(root / name) for name in
                    ("plugin.json", ".antigravity-plugin/plugin.json", ".codex-plugin/plugin.json",
                     ".claude-plugin/plugin.json") if name != native), "宿主清单不一致")
    return host


def _verify(root, manifest, host):
    _physical(root, directory=True, private=True)
    raw = _read(root / "sources.json")
    _require(_digest(raw) == manifest["runtime_sources_sha256"][host], "运行时来源索引已变化", code="original_changed")
    sources = _object(raw)
    version = manifest["versions"]["workflow"]
    payload = sources["payload_sha256"]
    _require(sources["plugin_version"] == version and isinstance(payload, dict)
             and {"plugins/runtime_store.py", "plugins/source_pack.py", "lib/python_runtime.sh",
                  "workflow-sources.json", "product/PLUGIN_VERSION"} <= payload.keys(), "运行时载荷不完整")
    # 不只检查声明项，未声明的模块和字节码也可能抢先被解释器加载。
    found = set()
    for path in root.rglob("*"):
        if path.is_dir():
            _physical(path, directory=True, private=True)
        elif path.name != "sources.json" or path.parent != root:
            name = path.relative_to(root).as_posix()
            _require(name in payload and _digest(_read(path)) == payload[name], "运行时文件校验失败：" + name, code="original_invalid")
            found.add(name)
    _require(found == payload.keys() and _host(root, sources) == host
             and _read(root / "product/PLUGIN_VERSION") == (version + "\n").encode(), "运行时身份或文件集合错误")


def _unpack(raw, root, *, write_entry=None):
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        for item in archive.infolist():
            name = item.filename
            relative = Path(name)
            mode = item.external_attr >> 16
            _require(not relative.is_absolute() and ".." not in relative.parts and relative.as_posix() == name
                     and "\\" not in name and item.orig_filename == name
                     and mode in (stat.S_IFREG | 0o644, stat.S_IFREG | 0o755), "归档路径或文件类型错误")
            if write_entry is not None:
                write_entry(relative, archive.read(item), mode & 0o777)
                continue
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            # 独占创建也拒绝大小写不敏感文件系统上的别名碰撞。
            with path.open("xb") as stream:
                stream.write(archive.read(item))
            path.chmod(mode & 0o777)


def _state(store, host):
    pointer = store / "active.json"
    if not _exists(pointer):
        _require(not _exists(store / "initialized"), "已接入的运行时缺少活动指针", code="original_missing")
        return None
    value = _object(_read(pointer))
    history = value["retained"]
    _require(set(value) == {"host", "active", "previous", "retained", "entries"} and value["host"] == host
             and isinstance(history, list) and all(SHA.fullmatch(pin) for pin in history)
             and isinstance(value["entries"], dict) and value["active"] in history
             and (value["previous"] is None or value["previous"] in history), "运行时指针无效", code="original_invalid")
    return value


def _installed(store, pin, host):
    return _installed_manifest(store, pin, host)["versions"]["workflow"]


def _installed_manifest(store, pin, host):
    _require(SHA.fullmatch(pin), "运行时摘要无效")
    directory = store / pin
    _physical(directory, directory=True, private=True)
    manifest, _ = _parse_manifest(_read(directory / MANIFEST), pin, host)
    _verify(directory / host, manifest, host)
    return manifest


def _publish(store, pin, old, entries, host, *, bound=None):
    # 切换本身绝不清理。旧目录保留到升级确认、备份及引用复核都通过为止。
    previous = old["active"] if old else None
    if previous == pin:
        previous = old["previous"]
    history = old["retained"] if old else []
    value = {"host": host, "active": pin, "previous": previous, "entries": entries,
             "retained": sorted(set(history) | {pin})}
    return _write_pointer(store, value, bound=bound)


def _write_pointer(store, value, *, bound=None):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from lib.runtime.private_files import store_bytes_at
    from lib.runtime.platform_fs import directory_path_binding
    from lib.maintenance.filesystem import exists_at
    with ExitStack() as stack:
        if bound is None:
            fd = os.open(store, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            stack.callback(os.close, fd)
            verify = directory_path_binding(store, fd)
        else:
            fd, verify = bound
        verify()
        if exists_at(fd, "initialized"):
            info = os.stat("initialized", dir_fd=fd, follow_symlinks=False)
            _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid()
                     and not info.st_mode & 0o022, "运行时初始化原件已变化")
        store_bytes_at(fd, "active.json", json.dumps(value).encode(), verify, replace=True, rollback_publication=True)
        if not exists_at(fd, "initialized"):
            store_bytes_at(fd, "initialized", b"", verify, rollback_publication=True)
        verify()
    return value


@contextmanager
def _check_shared_guards(folder):
    """An older runtime cannot see active C+ protection. Hold the arbiter through pointer publication."""
    if not _exists(folder):
        # Match write_guard.prepare_directory. Preflight must not create a storage root.
        parent = os.open(folder.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(parent, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if not _exists(folder):
                yield
                return
        finally:
            os.close(parent)
    _physical(folder, directory=True, private=True)
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _require(os.path.samestat(os.fstat(fd), folder.lstat()), "共享保护目录已变化")
        record = folder / "active.json"
        if _exists(record):
            value = _object(_read(record))
            _require(value.get("guards") == [] and value.get("checksum") == _digest(b"[]"),
                     "目标版本无法识别当前共享保护，核实停写后再切换")
        else:
            _require(not _exists(folder / "initialized"), "共享保护记录缺失")
        yield
    finally:
        os.close(fd)


def _plan_runtime():
    # 独立维护脚本也从自己的已验证包加载同一私有存储与共享保护模块。
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    try:
        from lib.harness.dispatch import private_storage, write_guard
        return private_storage, write_guard
    finally:
        sys.path.pop(0)


def workflow_runtime_origins(plan):
    """Read a plan's runtime source index and its historical completeness flag."""
    origin_rows = plan.get("runtime_origins", {})
    _require(isinstance(origin_rows, dict) and all(isinstance(path, str) and Path(path).is_absolute()
             and isinstance(sha, str) and SHA.fullmatch(sha) for path, sha in origin_rows.items()),
             "会话运行时来源索引无效")
    # 缺少完整性声明的非空旧历史不能证明没有其他运行时来源，归属项目无关。
    legacy = bool(plan["tasks"] or plan.get("history")) and plan.get("runtime_origins_complete") is not True
    return origin_rows, legacy


def _check_workflows_base(data, *, target=None, host=None, seen=None, account_data=None):
    """Consult only current private plans, including joint jobs. Never infer exit from age."""
    read_plan = _plan_runtime()[0].read_plan
    supports_objects = target is None or (target / "lib/harness/dispatch/plan_objects.py").is_file()
    parent = data / "workflows"
    seen = set() if seen is None else seen
    references = set()
    legacy_sources = False
    if not _exists(parent):
        return references, legacy_sources
    _physical(parent, directory=True, private=True)
    for folder in parent.iterdir():
        if not SHA.fullmatch(folder.name):
            _require(account_data is None, "未知原生会话目录", code="original_invalid")
            continue
        _physical(folder, directory=True, private=True)
        _require(folder.name not in seen, "发现冲突会话原件；须先核实唯一历史", code="original_changed")
        seen.add(folder.name)
        path = folder / "plan.json"
        try:
            plan = read_plan(path, supports_objects=supports_objects)
        except (OSError, ValueError) as exc:
            raise RuntimeError(f"会话计划无法核实或目标版本不兼容: {exc}") from exc
        if plan is None:
            if account_data is not None:
                from lib.harness.dispatch import session_storage
                _require(data.name == session_storage.STABLE and
                         session_storage.registered_identity(account_data, host, folder) is not None
                         and not any(folder.iterdir()), "原生会话原件缺失", code="original_missing")
            continue
        _require(isinstance(plan, dict) and not plan.get("recover_guard") and isinstance(plan.get("tasks"), dict),
                 "会话保护未恢复或计划无法核实")
        identity = plan.get("identity")
        _require(isinstance(identity, list) and len(identity) == 3 and isinstance(identity[0], str)
                 and Path(identity[0]).is_absolute() and isinstance(identity[1], list) and len(identity[1]) == 2
                 and all(type(node) is int for node in identity[1]) and isinstance(identity[2], str)
                 and identity[2].partition(":")[0] in HOSTS and identity[2].partition(":")[2]
                 and (host is None or identity[2].startswith(host + ":"))
                 and folder.name == _digest(json.dumps([identity[0], identity[2]], sort_keys=True,
                                                       ensure_ascii=False).encode()), "会话计划归属不匹配")
        if account_data is not None:
            from lib.harness.dispatch import session_storage
            _require(session_storage.locate(account_data, Path(identity[0]), identity[2]) == folder,
                     "原生会话定位冲突", code="original_changed")
        origin_rows, incomplete = workflow_runtime_origins(plan)
        references.update(origin_rows.items())
        legacy_sources |= incomplete
        for task in plan["tasks"].values():
            _require(isinstance(task, dict), "会话任务无法核实")
            for job in (task, task.get("integration")):
                if job is None:
                    continue
                _require(isinstance(job, dict) and isinstance(job.get("status"), str), "会话任务无法核实")
                _require(not job.get("guard") and job["status"] in {"queued", "paused", "failed", "cancelled",
                          "awaiting_preparation", "awaiting_visual", "accepted", "closed", "consulted",
                          "reverified", "abandoned"},
                         "存在在途派发、写入或审核，或状态无法核实；请在原会话核实停写后再切换或清理", code="resource_busy")
    return references, legacy_sources


def _check_workflows(data, *, target=None, host=None):
    """Inventory every original history in this native account exactly once."""
    _plan_runtime()
    from lib.harness.dispatch import session_storage
    parent = session_storage.namespace(data, host)
    if parent and target is not None and _exists(parent / session_storage.STABLE):
        # 候选代码须明确声明能读取已发布的定位记录格式。只解析已验包内的声明，
        # 不加载其他运行时，也不按市场或插件版本推断存储能力。
        path = target / "lib/harness/dispatch/session_storage.py"
        compatible = False
        if path.is_file():
            source = ast.parse(_read(path, private=False))
            compatible = any(isinstance(node, ast.Assign) and len(node.targets) == 1
                             and isinstance(node.targets[0], ast.Name) and node.targets[0].id == "LOCATION_FORMAT"
                             and isinstance(node.value, ast.Constant) and node.value.value == session_storage.LOCATION_FORMAT
                             for node in source.body)
        _require(compatible, "目标运行时无法识别原生会话定位；保留原历史并使用兼容版本", code="runtime_incompatible")
    seen, references, legacy = set(), set(), False
    for base in session_storage.roots(data, host):
        refs, incomplete = _check_workflows_base(base, target=target, host=host, seen=seen,
                                                 account_data=data if parent is not None else None)
        references.update(refs)
        legacy |= incomplete
    return references, legacy


@contextmanager
def _upgrade_guard(store, directory, old, entries, host, *, candidate=None, origins=None, cleanup=False):
    root = directory / host
    _require((root / "lib/harness/dispatch/session_flow.py").is_file(), "候选缺少支持的 C+ 会话运行时")
    # A first preview must not create the data root. Activation repeats the check.
    with ExitStack() as stack:
        _plan_runtime()
        from lib.harness.dispatch import session_storage
        parent = session_storage.namespace(store.parent, host)
        if parent is not None:
            fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            stack.callback(os.close, fd)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if parent is not None or _exists(store.parent):
            for base in session_storage.roots(store.parent, host):
                if _exists(base):
                    fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                    stack.callback(os.close, fd)
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            references, legacy = _check_workflows(store.parent, target=root, host=host)
            # 来源引用与任务忙闲分开：历史可以保留旧实体，但不会阻止同格式的安全切换。
            # 旧计划没有逐份来源索引时保全现有已登记旧版本。缺少独立来源依据则拒绝清理。
            available = dict(old or {}, entries=entries, retained=(old or {}).get("retained", []))
            verified = set()
            if legacy and old:
                for pin in old["retained"]:
                    manifest = _installed_manifest(store, pin, host)
                    verified.add((str(store / pin / host), manifest["runtime_sources_sha256"][host]))
                references.update(verified)
            for path, sha in references - verified:
                original = Path(path)
                base = session_storage.origin_base(store.parent, host, original)
                if base is not None and base != store.parent:
                    if original.is_relative_to(base / "runtime"):
                        old_store = base / "runtime"
                        _verify_reference(old_store, _state(old_store, host), original, host, sha)
                    else:
                        _fixed_source(original, host, sha)
                else:
                    _verify_reference(store, available, original, host, sha)
            if origins is not None:
                origins.update(references)
        if not (root / "lib/harness/dispatch/plan_objects.py").is_file():
            # 旧目标不能依赖新计划定位未登记的共享保护。沿用原仲裁器的排他锁直至切换结束。
            guard_root = _plan_runtime()[1].storage_root()
            stack.enter_context(_check_shared_guards(guard_root))
        yield {"state_version": 1, "registrations": 0}


def _entry_identity(requested):
    # 已安装入口以自己的适配器、原生清单和摘要为准，不能用命令行改成对端。
    # 独立源码工具没有宿主标记，必须显式给出宿主。原固定入口另按独立摘要核准。
    script = Path(__file__).absolute()
    entry = script.parents[1]
    markers = ("sources.json", "workflow-sources.json", "plugins/host-adapter.json",
               ".codex-plugin/plugin.json", ".claude-plugin/plugin.json")
    if not any(_exists(entry / name) for name in markers):
        _require(requested in HOSTS, "独立运行时工具需要 --host")
        return requested, None, None
    raw = _read(entry / "sources.json")
    sources = _object(raw)
    host = _host(entry, sources)
    _require(requested in (None, host), "不能跨宿主操作运行时")
    _require(sources["payload_sha256"]["plugins/runtime_store.py"] == _digest(_read(script)),
             "固定入口摘要不符")
    return host, entry, _digest(raw)


def _activate(store, old, path, pin, identity, *, preview=False, roots=(), digests=(), backup=None, bound=None):
    host, entry, sha = identity
    _require(path.name == MANIFEST, "需要原始候选清单")
    body = _read(path, private=False)
    manifest, row = _parse_manifest(body, pin, host)
    if old and old["active"] != pin:
        # 新指针会把当前实体作为回滚目标。空池或仅有更早的领取时，池预检不会核验它。
        _installed(store, old["active"], host)
    entries = dict(old["entries"]) if old else {}
    _require(len(roots) == len(digests) and len(set(roots)) == len(roots), "旧入口与独立摘要须逐一对应")
    for root, digest in zip(roots, digests):
        _require(root.is_absolute() and not root.is_relative_to(store) and SHA.fullmatch(digest),
                 "旧入口物理路径或摘要无效")
        _fixed_source(root, host, digest)
        entries[str(root)] = {"host": host, "sha256": digest}
    if entry is not None and not entry.is_relative_to(store):
        entries[str(entry)] = {"host": host, "sha256": sha}
    _require("cleanup:" + pin not in entries, "请先完成该版本的中断清理")
    target = store / pin
    with tempfile.TemporaryDirectory(dir=None if preview else store) as tmp:
        staged = Path(tmp).resolve() / pin
        staged.mkdir()
        (staged / MANIFEST).write_bytes(body)
        raw = _read(path.parent / row["path"], private=False)
        _require(_digest(raw) == row["sha256"], "候选 ZIP 与清单不符")
        _unpack(raw, staged / host)
        _installed(staged.parent, pin, host)
        if _exists(target):
            _installed(store, pin, host)
        origins = set()
        with ExitStack() as stack:
            summary = stack.enter_context(_upgrade_guard(
                store, staged, old, entries, host, candidate=manifest, origins=origins,
                cleanup=backup is not None))
            previous = old["active"] if old else None
            if previous == pin:
                previous = old["previous"]
            future = {"active": pin, "previous": previous, "entries": entries,
                      "retained": sorted(set(old["retained"] if old else []) | {pin}), "host": host}
            if backup:
                _backup(store, backup, future)
            keep, candidates = _cleanup_plan(store, future, identity, origins, stack,
                                             backup.backup_sha256 if backup else None,
                                             isolated_leases=summary.get("isolated_leases", 0))
            cleanup = _cleanup_details(store, host, candidates)
            nodes = sorted((str(path), stamp) for _, _, _, stamps in candidates.values()
                           for path, stamp in stamps.items())
            revision = _digest(json.dumps([str(store), old, future, summary, sorted(origins), keep, nodes, cleanup,
                                           _stamp(store / "active.json") if old else None],
                                          sort_keys=True).encode())
            if preview:
                current = None
                if old:
                    active = old["active"]
                    current = {"path": str(store / active / host), "version": _installed(store, active, host),
                               "sha256": active}
                elif entry:
                    current = _inspect(identity, store, old)["installed"]
                return {**summary, "status": "compatible", "candidate": pin,
                        "version": manifest["versions"]["workflow"], "source": manifest["source"],
                        "active": old["active"] if old else None, "current": current,
                        "revision": revision, "references": sorted(origins), "keep": keep, "remove": sorted(candidates),
                        "cleanup": cleanup}
            if backup:
                _require(backup.expect_revision == revision, "升级预检已失效，请重新核对清理范围")
                _require(not any(candidate[3] for candidate in candidates.values()) or
                         getattr(backup, "_approved_cleanup", None) == revision, "运行时清理需要实际用户确认",
                         code="authorization_required")
            if not _exists(target):
                from lib.maintenance import filesystem
                from lib.runtime.platform_fs import directory_path_binding
                with ExitStack() as publication:
                    source_fd = os.open(staged.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                    publication.callback(os.close, source_fd)
                    verify_source = directory_path_binding(staged.parent, source_fd)
                    if bound is None:
                        target_fd = os.open(store, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                        publication.callback(os.close, target_fd)
                        verify_target = directory_path_binding(store, target_fd)
                    else:
                        target_fd, verify_target = bound
                    filesystem.publish_directory(source_fd, staged.name, target_fd, target.name, verify_source, verify_target)
            _installed(store, pin, host)
            state = _publish(store, pin, old, entries, host, bound=bound)
            if candidates:
                try:
                    _repair_cleanup_permissions(store, cleanup, candidates)
                    state = _collect(store, state, entries, keep, candidates, bound=bound)
                except (OSError, RuntimeError, ValueError):
                    return {**_state(store, host), "cleanup_deferred": sorted(candidates)}
            return {**state, "removed": sorted(candidates)}


def resolve_runtime(root: Path) -> Path:
    """只读解析物理插件根，未激活返回原根。已激活但验证失败抛 RuntimeError。"""
    try:
        _physical(root, directory=True)
        sources = _object(_read(root / "sources.json", private=False))
        host = _host(root, sources)
        store = _store(host)
        check_entry_data(root, host, store.parent)
        state = _state(store, host)
        if not state:
            _require(not root.is_relative_to(store), "未激活的运行时不能作为固定入口")
            return root
        pin = state["active"]
        if root.is_relative_to(store):
            _require(root.parent.parent == store and root.name == host and root.parent.name in state["retained"],
                     "运行时物理根错误")
        _installed(store, pin, host)
        return store / pin / host
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise RuntimeError("无法验证运行时来源或活动指针") from exc


def _proof_key(root, sha):
    # entries 原键均为物理绝对路径，保留独立命名空间以兼容旧入口的指针读取协议。
    return "origin:" + _digest(os.fsencode(root) + b"\0" + sha.encode())


def _seal(host, proof):
    data = json.dumps([host, proof], sort_keys=True).encode()
    return {"host": host, "proof": proof, "checksum": _digest(data)}


def _fixed_source(root, host, sha):
    sources = _object(_read(root / "sources.json"))
    _verify(root, {"versions": {"workflow": sources["plugin_version"]},
                   "runtime_sources_sha256": {host: sha}}, host)


def verify_retained(root: Path, host: str, sha256: str) -> str:
    """只读返回原领取的版本号。证据不完整时抛 RuntimeError，不授予执行权。"""
    return retained_source(root, host, sha256)["version"]


def retained_source(root: Path, host: str, sha256: str) -> dict:
    """仅供已领取任务复核原根与来源摘要，不选择新版本。失败时抛 RuntimeError。"""
    try:
        _require(SHA.fullmatch(sha256), "原任务运行时引用无效")
        store = _store(host)
        state = _state(store, host)
        return _verify_reference(store, state, root, host, sha256)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise RuntimeError("无法验证原任务运行时") from exc


def verify_retained_package(root: Path, host: str, *, active: Path) -> Path:
    """核对激活回放使用的实体旧根。仅当前数据根的活动实体可以复核原件。"""
    try:
        store = _store(host)
        state = _state(store, host)
        private_storage, _ = _plan_runtime()
        offline = private_storage.offline_origin(host, store.parent, active, root)
        if offline:
            _require(root.is_absolute() and root.resolve() == root and SHA.fullmatch(offline), "原任务运行时引用无效")
            if _exists(root):
                # Present but changed origins must never be concealed by a copy.
                _fixed_source(root, host, offline)
                return root
            # The exact independent source bytes and the original plan's
            # recorded path together permit read-only receipt reconstruction.
            # No new execution or launch may use the missing path.
            _fixed_source(active, host, offline)
            return active
        # 原领取计划在其物理锁内核对了项目、PM、对象所有权和来源摘要。跨安装时
        # 仅允许该已绑定摘要指向同一宿主账户内原缓存或已登记运行时，不能以原件路径
        # 重新选择执行入口，亦不能以任意路径上的 sources.json 自证来源。
        from lib.harness.dispatch import session_storage
        pinned = private_storage.plan_origin(host, store.parent, active, root)
        base = session_storage.origin_base(store.parent, host, root) if pinned else None
        if base and root != active and (base != store.parent or state is None):
            _require(SHA.fullmatch(pinned), "原任务运行时引用无效")
            if root.is_relative_to(base / "runtime"):
                old_store = base / "runtime"
                _verify_reference(old_store, _state(old_store, host), root, host, pinned)
                # Archived proof alone cannot supply the original activation bytes.
                _fixed_source(root, host, pinned)
            else:
                _fixed_source(root, host, pinned)
            return root
        _require(state and active == store / state["active"] / host and root != active,
                 "原任务核验入口或活动指针无效")
        _installed(store, state["active"], host)
        # 激活回放要重新读取实际原件，不能只依赖已归档的来源证明。独立摘要由
        # 当前数据根的候选清单或固定入口登记取得，绝不由激活文本中的路径自证。
        _verify_reference(store, state, root, host, None)
        return root
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise RuntimeError("无法验证原任务运行时") from exc


def maintenance_plan_compatible(store, state, host, package):
    """Verify the active reader's pinned plan capability without importing it."""
    from product.release_channels import compare_versions
    root = store / state["active"]
    manifest, _ = _parse_manifest(_read(root / MANIFEST), state["active"], host)
    source = _read(root / host / "sources.json")
    _require(_digest(source) == manifest["runtime_sources_sha256"][host], "原运行时来源索引不符", code="original_changed")
    metadata = _object(source)
    maintenance = _object(_read(package / "sources.json"))
    return (metadata["host"] == host and maintenance["host"] == host and
            "lib/harness/dispatch/plan_objects.py" in metadata["payload_sha256"] and
            compare_versions(metadata["plugin_version"], maintenance["plugin_version"]) <= 0)


def _verify_reference(store, state, root, host, sha256):
    _require(state and host in HOSTS and root.is_absolute() and
             (sha256 is None or SHA.fullmatch(sha256)), "原任务运行时引用无效")
    key = _proof_key(root, sha256) if sha256 is not None else None
    resources = ("workflow-sources.json", "plugins/source_pack.py",
                 "lib/python_runtime.sh") if host == "codex" else ()
    if key is not None and key in state["entries"]:
        row = state["entries"][key]
        proof = row["proof"]
        _require(row == _seal(host, proof) and set(proof) == {"root", "manifest_sha256", "version", "resources"}
                 and proof["root"] == str(root) and proof["manifest_sha256"] == sha256
                 and isinstance(proof["version"], str) and proof["version"]
                 and set(proof["resources"]) == set(resources)
                 and all(SHA.fullmatch(proof["resources"][name]) for name in resources), "原任务来源证明错误")
        return proof
    if root.is_relative_to(store):
        _require(root.parent.parent == store and root.name == host and root.parent.name in state["retained"],
                 "原运行时未曾激活")
        manifest = _installed_manifest(store, root.parent.name, host)
        expected = manifest["runtime_sources_sha256"][host]
    else:
        entry = state["entries"].get(str(root))
        _require(isinstance(entry, dict) and set(entry) == {"host", "sha256"}
                 and entry["host"] == host and SHA.fullmatch(entry["sha256"]), "原固定入口未经登记")
        expected = entry["sha256"]
    _require(sha256 is None or sha256 == expected, "原任务来源摘要错误")
    sha256 = expected
    if not root.is_relative_to(store):
        _fixed_source(root, host, sha256)
    body = _read(root / "sources.json")
    _require(_digest(body) == sha256, "原任务来源摘要错误")
    sources = _object(body)
    return {"root": str(root), "version": sources["plugin_version"], "manifest_sha256": sha256,
            "resources": {name: sources["payload_sha256"][name] for name in resources}}


def run_hook(root: Path, script: str) -> None:
    """固定入口只选择一次运行时，向选中的 Hook 保留安装根和原始参数。"""
    _require(script in ("session_start.py", "result_closeout.py"), "未知宿主 Hook")
    selected = resolve_runtime(root)
    fd = os.open(selected, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        sys.path.insert(0, str(selected))
        try:
            runpy.run_path(str(selected / "hooks" / script), init_globals={"ENTRY": root},
                           run_name="__runtime_hook__")
        finally:
            sys.path.pop(0)
    finally:
        os.close(fd)


def _pending_cleanup(state):
    return sorted(key.removeprefix("cleanup:") for key in state["entries"]
                  if key.startswith("cleanup:") and SHA.fullmatch(key.removeprefix("cleanup:")))


def _inspect(identity, store, state):
    host, root, sha = identity
    _require(root and not root.is_relative_to(store), "需要本端固定入口")
    version = _object(_read(root / "sources.json"))["plugin_version"]
    _verify(root, {"versions": {"workflow": version}, "runtime_sources_sha256": {host: sha}}, host)
    installed = {"path": str(root), "version": version, "sha256": sha}

    def build(pin):
        if not pin:
            return None
        return {"path": str(store / pin / host), "version": _installed(store, pin, host), "sha256": pin}

    # 上一代是可选回滚目标。它缺失或损坏时仍可核验生效实体，实际回滚单独严格校验。
    try:
        previous = build(state["previous"]) if state else None
    except (RuntimeError, OSError, ValueError, KeyError, TypeError, AttributeError):
        previous = None
    return {"installed": installed, "active": build(state["active"]) if state else installed,
            "previous": previous,
            "retained": state["retained"] if state else [],
            "pending_cleanup": _pending_cleanup(state) if state else []}


def _backup(store, args, state):
    # 双端共用一份离线回退归档。外部提供的是原候选清单摘要，不能只信 ZIP 内的校验文件。
    path = args.backup.absolute()
    pin = args.backup_sha256
    _require(not path.is_relative_to(store.parent) and pin != state["active"]
             and (state["previous"] in (None, pin) or "cleanup:" + pin in state["entries"]), "需提供独立的上一代回退包")
    _physical(path, private=True)
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        _require(len(names) == len(set(names)), "回退归档含重复文件")
        body = archive.read(MANIFEST)
        for host in HOSTS:
            manifest, _ = _parse_manifest(body, pin, host)
        for row in manifest["artifacts"]:
            info = archive.getinfo(row["path"])
            _require(stat.S_IFMT(info.external_attr >> 16) in (0, stat.S_IFREG), "回退归档类型错误")
            with archive.open(info) as stream:
                _require(hashlib.file_digest(stream, "sha256").hexdigest() == row["sha256"],
                         "回退归档摘要不符")


def _process_output(*command):
    # 只核对本用户进程。禁止将参数、工作目录、环境及工具诊断写入回执或错误输出。
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, timeout=10, env={"LC_ALL": "C"})
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError("无法核对在用进程") from None
    _require(not result.returncode and result.stdout and not result.stderr, "进程信息不完整")
    return result.stdout


def _working_directories():
    if sys.platform == "darwin":
        raw = _process_output("/usr/sbin/lsof", "-nP", "-a", "-u", str(os.getuid()), "-d", "cwd", "-Fpn0")
        result = {}
        for field in raw.split(b"\0"):
            field = field.lstrip(b"\n")
            if field.startswith(b"p"):
                pid = int(field[1:])
            elif field.startswith(b"n"):
                _require(field.startswith(b"n/"), "工作目录未知")
                result[pid] = Path(os.fsdecode(field[1:]))
    elif sys.platform.startswith("linux"):
        result = {}
        for pid in Path("/proc").iterdir():
            try:
                if pid.name.isdecimal() and pid.stat().st_uid == os.getuid():
                    result[int(pid.name)] = (pid / "cwd").readlink()
            except FileNotFoundError:
                continue  # 进程已退出
    else:
        raise RuntimeError("当前平台无法核对工作目录")
    _require(result.get(os.getpid()) == Path.cwd(), "工作目录清单不完整")
    return result


def _check_idle(directory):
    # 部分既有 Worker 在业务锁前未持有包锁。独占锁之外还要排除直接脚本、
    # cwd 引导以及切换到业务目录后已不能反推原根的相对调用。未知归属时保留。
    paths = _working_directories()
    if any(cwd.is_relative_to(directory) for cwd in paths.values()):
        raise BlockingIOError
    raw = _process_output("/bin/ps", "-ww", "-U", str(os.getuid()), "-o", "pid=,args=")
    seen = False
    for row in raw.splitlines():
        fields = row.split(None, 1)
        _require(len(fields) == 2 and fields[0].isdigit(), "进程参数未知")
        if int(fields[0]) == os.getpid():
            seen = True
            continue
        args = fields[1]
        # 仅匹配 Python 的脚本位置。验证器也可能把相对文件名作为 --changed-path 值传入。
        relative = re.match(rb"(?i)^(?:.*?/)?python[0-9.]*\s+(?:(?:-[XW]\s+\S+|-[a-z]+)\s+)*"
                            rb"(?!/)[^\s]*(?:source_pack|codex_worker|runtime_store)\.py(?:\s|$)", args)
        if os.fsencode(directory) in args or b" codex-worker --role " in args or relative:
            raise BlockingIOError
    _require(seen, "进程清单不完整")


def _removable(store, pin, host, stack):
    # 仅允许删除本端完整、逐字节验证过的载荷。拒绝未知文件、额外空目录和挂载内容。
    _require(host in HOSTS and SHA.fullmatch(pin), "清理范围必须属于本端已登记运行时")
    directory = store / pin
    root = directory / host
    _physical(directory, directory=True, private=True)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    stack.callback(os.close, fd)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    _check_idle(directory)
    _installed(store, pin, host)
    files = {root / name for name in _object(_read(root / "sources.json"))["payload_sha256"]}
    files.update({directory / MANIFEST, root / "sources.json"})
    directories = {parent for path in files for parent in path.parents if parent.is_relative_to(directory)}
    device = store.stat().st_dev
    for folder in directories:
        _physical(folder, directory=True, private=True)
        _require(folder.stat().st_dev == device and all(
            child in files or child in directories for child in folder.iterdir()), "运行时包含未知内容")
    _require(os.path.samestat(os.fstat(fd), root.stat()), "运行时目录已替换")
    # 绑定本次预览到实际节点，防止同名替换后删除未核准的另一份目录。
    stamps = {path: _stamp(path) for path in files | directories}
    return directory, files, directories, stamps


def _stamp(path):
    info = path.lstat()
    return info.st_dev, info.st_ino, info.st_ctime_ns


def _remove(directory, files, directories, stamps):
    from lib.maintenance import filesystem
    from lib.runtime.platform_fs import directory_path_binding
    store = directory.parent
    root_fd = os.open(store, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        verify_store = directory_path_binding(store, root_fd)
        _require(all(_stamp(path) == stamp for path, stamp in stamps.items()), "清理范围已变化")
        # Bind every approved parent before removing anything. Reopen from the
        # original store for each operation; an fwalk descriptor can outlive
        # the directory's membership in that store.
        chains = {}
        with filesystem.directory(root_fd, store, ()) as (_, identities, verify):
            verify()
            chains[store] = identities
        for folder in sorted(directories, key=lambda path: len(path.parts)):
            verify_store()
            with filesystem.directory(root_fd, store, folder.relative_to(store).parts) as (_, identities, verify):
                _require(identities[:-1] == chains[folder.parent]
                         and tuple(identities[-1][:2]) == stamps[folder][:2], "清理目录已变化")
                verify()
                chains[folder] = identities
        for path in sorted(files):
            verify_store()
            row = filesystem.file_row(store, path, effect="runtime-cleanup", recovery="backup")
            _require([row["stamp"][0], row["stamp"][1], row["stamp"][-1]] == list(stamps[path])
                     and row["parents"] == chains[path.parent], "清理范围已变化")
            pending = re.fullmatch(r"\.xy-cleanup-([a-f0-9]{64})-[a-f0-9]{16}", path.name)
            original = pending[1] if pending else _digest(path.relative_to(directory).as_posix().encode())
            quarantine = ".xy-cleanup-" + original + "-" + secrets.token_hex(8)
            with filesystem.directory(root_fd, store, path.parent.relative_to(store).parts,
                                      chains[path.parent]) as (parent, _, verify):
                verify()
                filesystem.remove_file(root_fd, store, row, parent, quarantine,
                                       verify_quarantine=verify, authority=verify_store)
                verify()
        for path in sorted(directories, key=lambda path: (-len(path.parts), str(path))):
            verify_store()
            if path == directory:
                pending = re.fullmatch(r"\.xy-cleanup-root-([a-f0-9]{64})-[a-f0-9]{16}", path.name)
                original = pending[1] if pending else path.name
                quarantine = ".xy-cleanup-root-" + original + "-" + secrets.token_hex(8)
            else:
                pending = re.fullmatch(r"\.xy-cleanup-([a-f0-9]{64})-[a-f0-9]{16}", path.name)
                original = pending[1] if pending else _digest(path.relative_to(directory).as_posix().encode())
                quarantine = ".xy-cleanup-" + original + "-" + secrets.token_hex(8)
            filesystem.remove_directory(root_fd, store, path, chains[path][-1], chains[path.parent], quarantine)
            verify_store()
    finally:
        os.close(root_fd)


def _cleanup_receipt(host, candidate):
    directory, files, directories, stamps = candidate
    nodes = {}
    for path, stamp in stamps.items():
        _require(_stamp(path) == stamp, "清理范围已变化")
        name = path.relative_to(directory).as_posix()
        if path in files:
            nodes[name] = [*stamp, _digest(_read(path))]
        else:
            _require(path in directories, "未知清理节点")
            nodes[name] = list(stamp[:2])
    return _seal(host, {"pin": directory.name, "nodes": nodes})


def _cleanup_details(store, host, candidates):
    # The runtime owner has already verified candidate backup, file closure and
    # process inactivity. Permission repair is limited to those exact dirs.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from lib.maintenance.filesystem import permission_row
    rows = []
    for pin, (directory, files, directories, stamps) in candidates.items():
        members = []
        for path in sorted(files | directories):
            _require(_stamp(path) == stamps[path], "清理范围已变化")
            members.append({"path": str(path), "size": path.lstat().st_size if path in files else 0})
        permissions = [row for path in sorted(directories) if (row := permission_row(store, path)) is not None]
        rows.append({"path": str(directory), "pin": pin, "size": sum(member["size"] for member in members),
                     "count": len(members), "members": members,
                     "permission_repairs": permissions, "effect": "清除已备份旧运行时",
                     "recovery": "可由已核验独立回退归档恢复"})
    return {"host": host, "root": str(store), "operation": "runtime-cleanup", "objects": rows,
            "count": sum(row["count"] for row in rows),
            "bytes": sum(row["size"] for row in rows)}


def _repair_cleanup_permissions(store, details, candidates):
    from lib.maintenance.filesystem import repair_permission
    descriptor = os.open(store, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for row in details["objects"]:
            candidate = candidates[row["pin"]]
            for change in row["permission_repairs"]:
                path = Path(change["path"])
                _require(path in candidate[2] and _stamp(path) == candidate[3][path],
                         "清理权限范围已变化", code="original_changed")
                repair_permission(descriptor, store, change)
                candidate[3][path] = _stamp(path)
    finally:
        os.close(descriptor)


def _approve_cleanup(args, identity):
    """Obtain a native user decision outside the publication locks, then recheck."""
    from copy import copy
    preview_args = copy(args)
    preview_args.command = "preview-cleanup" if args.command == "verify-upgrade" else "preflight"
    plan = _change(preview_args, identity)
    _require(args.expect_revision == plan["revision"], "升级清理预览已失效")
    if plan.get("cleanup", {}).get("count"):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from lib.maintenance.authorization import approve_desktop
        approve_desktop(plan["cleanup"])
        args._approved_cleanup = plan["revision"]


def _remaining(store, pin, host, receipt, stack):
    _require(host in HOSTS and SHA.fullmatch(pin), "清理记录路径无效")
    proof = receipt["proof"]
    _require(receipt == _seal(host, proof) and proof["pin"] == pin, "清理记录已变化")
    directory = store / pin
    files, directories, stamps = set(), set(), {}
    retired = [path for path in store.iterdir() if re.fullmatch(r"\.xy-cleanup-root-" + pin + r"-[a-f0-9]{16}", path.name)]
    _require(len(retired) <= 1 and not (retired and _exists(directory)), "清理根目录存在竞争节点")
    if not _exists(directory):
        if retired:
            directory = retired[0]
            _physical(directory, directory=True, private=True)
            stamp = _stamp(directory)
            _require(list(stamp[:2]) == proof["nodes"]["."] and not any(directory.iterdir()), "隔离清理根已被替换")
            _check_idle(directory)
            return directory, files, {directory}, {directory: stamp}
        return directory, files, directories, stamps
    _physical(directory, directory=True, private=True)
    root = directory / host
    if _exists(root):
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _require(os.path.samestat(os.fstat(fd), root.lstat()), "运行时目录已替换")
    _check_idle(directory)
    # 只枚举现存节点。日记中的路径从不拼接成删除目标。目录 ctime 随删除子项改变。
    pending = [directory]
    quarantine_origins = {_digest(name.encode()): name for name in proof["nodes"]}
    observed = set()
    while pending:
        path = pending.pop()
        name = path.relative_to(directory).as_posix()
        quarantined = re.fullmatch(r"\.xy-cleanup-([a-f0-9]{64})-[a-f0-9]{16}", path.name)
        original = name if name in proof["nodes"] else quarantine_origins.get(quarantined[1]) if quarantined else None
        _require(original in proof["nodes"] and original not in observed, "清理记录存在未知或重复节点")
        observed.add(original)
        saved = proof["nodes"][original]
        stamp = _stamp(path)
        _require(stamp[0] == store.stat().st_dev, "清理范围跨设备")
        if len(saved) == 2:
            _physical(path, directory=True, private=True)
            _require(list(stamp[:2]) == saved, "清理目录已替换")
            if quarantined and original != name:
                _require(Path(original).parent == Path(name).parent and not any(path.iterdir()), "隔离清理目录已被替换")
            directories.add(path)
            pending.extend(path.iterdir())
        else:
            same = [*stamp, _digest(_read(path))] == saved
            if quarantined and original != name:
                _require(Path(original).parent == Path(name).parent, "隔离清理节点跨目录")
                same = list(stamp[:2]) == saved[:2] and _digest(_read(path)) == saved[-1]
            _require(same, "清理文件已修改")
            files.add(path)
        stamps[path] = stamp
    return directory, files, directories, stamps


def _cleanup_plan(store, state, identity, origins, stack, backed_up, *, isolated_leases=0):
    host, entry, _ = identity
    keep = {state["active"]: "active"}
    candidates = {}
    referenced = {Path(path) for path, _ in origins}
    pins = set(state["retained"]) - keep.keys()
    if backed_up and "cleanup:" + backed_up in state["entries"] and backed_up != state["active"]:
        pins.add(backed_up)
    for pin in sorted(pins):
        directory = store / pin
        root = directory / host
        if (entry and entry.is_relative_to(directory) or str(root) in state["entries"]
                or any(path.is_relative_to(directory) for path in referenced)):
            keep[pin] = "referenced"
        elif isolated_leases:
            # 已脱离登记的隔离占用仍可写，无法归属到单个旧版本。续清同样等待停写。
            keep[pin] = "isolated_leases"
        elif pin != backed_up:
            keep[pin] = "backup_required"
        else:
            try:
                key = "cleanup:" + pin
                if key in state["entries"]:
                    candidates[pin] = _remaining(store, pin, host, state["entries"][key], stack)
                else:
                    candidates[pin] = _removable(store, pin, host, stack)
            except BlockingIOError:
                keep[pin] = "in_use"
            except (OSError, ValueError, KeyError, RuntimeError, AttributeError, TypeError):
                keep[pin] = "unverified"
    return keep, candidates


def _collect(store, state, entries, keep, candidates, *, bound=None):
    # 撤销寻址与保全清单一次发布。两次指针发布和实际清查使用同一物理存储身份。
    from lib.maintenance import filesystem
    from lib.runtime.platform_fs import directory_path_binding
    with ExitStack() as stack:
        if bound is None:
            fd = os.open(store, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            stack.callback(os.close, fd)
            verify = directory_path_binding(store, fd)
        else:
            fd, verify = bound
        verify()
        pending = dict(entries)
        for pin, candidate in candidates.items():
            verify()
            _check_idle(candidate[0])
            key = "cleanup:" + pin
            if key not in pending:
                pending[key] = _cleanup_receipt(state["host"], candidate)
        previous = state["previous"]
        updated = _write_pointer(store, {**state, "retained": sorted(set(state["retained"]) & keep.keys()),
                                         "entries": pending, "previous": previous if previous in keep else None}, bound=(fd, verify))
        if not candidates:
            return updated
        completed = dict(pending)
        for pin, candidate in candidates.items():
            verify()
            if candidate[3]:
                _remove(*candidate)
            verify()
            _require(not filesystem.exists_at(fd, candidate[0].name) and not filesystem.exists_at(fd, pin), "清理目录仍存在")
            del completed["cleanup:" + pin]
        return _write_pointer(store, {**updated, "entries": completed}, bound=(fd, verify))


def _verify_upgrade(args, identity, store, state, *, bound=None):
    host, entry, _ = identity
    _require(state and state["active"] == args.sha256, "待确认的生效摘要不匹配")
    _installed(store, args.sha256, host)
    _backup(store, args, state)
    entries = dict(state["entries"])
    origins = set()
    with ExitStack() as stack:
        summary = stack.enter_context(_upgrade_guard(
            store, store / args.sha256, state, entries, host, origins=origins, cleanup=True))
        keep, candidates = _cleanup_plan(store, state, identity, origins, stack, args.backup_sha256,
                                         isolated_leases=summary.get("isolated_leases", 0))
        stamp = (store / "active.json").lstat()
        plan = {**summary, "active": args.sha256, "backup": args.backup_sha256,
                "keep": keep, "remove": sorted(candidates), "references": sorted(origins),
                "cleanup": _cleanup_details(store, host, candidates)}
        nodes = sorted((str(path), stamp_value) for _, _, _, stamps in candidates.values()
                       for path, stamp_value in stamps.items())
        revision = _digest(json.dumps([str(store), state, plan, sorted(origins), nodes, stamp.st_dev,
                                       stamp.st_ino, stamp.st_ctime_ns], sort_keys=True).encode())
        if args.command == "preview-cleanup":
            return {**plan, "status": "preview", "revision": revision}
        _require(args.expect_revision == revision, "升级清理预览已失效", code="original_changed")
        _require(not any(candidate[3] for candidate in candidates.values()) or
                 getattr(args, "_approved_cleanup", None) == revision, "运行时清理需要实际用户确认",
                 code="authorization_required")
        if candidates or entries != state["entries"]:
            _repair_cleanup_permissions(store, plan["cleanup"], candidates)
            _collect(store, state, entries, keep, candidates, bound=bound)
        return {**plan, "status": "verified"}


def _change(args, identity):
    host = identity[0]
    backup = None
    if args.command in ("activate", "preflight"):
        _require(bool(args.backup) == bool(args.backup_sha256), "回退归档和摘要须同时提供")
        backup = args if args.backup else None
    store = _store(host, create=args.command == "activate")
    if args.command == "inspect" and not _exists(store):
        return _inspect(identity, store, None)
    if args.command == "preflight" and not _exists(store):
        return _activate(store, None, args.manifest.absolute(), args.sha256, identity, preview=True,
                         roots=args.origin_root, digests=args.origin_sha256, backup=backup)
    # 锁定实体目录而非可替换的指针文件，避免并发写入者各锁不同 inode。
    fd = os.open(store, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from lib.runtime.platform_fs import directory_path_binding
        verify = directory_path_binding(store, fd)
        verify()
        bound = fd, verify
        old = _state(store, host)
        if args.command == "inspect":
            return _inspect(identity, store, old)
        if args.command in ("preview-cleanup", "verify-upgrade"):
            return _verify_upgrade(args, identity, store, old, bound=bound)
        if args.command in ("activate", "preflight"):
            return _activate(store, old, args.manifest.absolute(), args.sha256, identity,
                             preview=args.command == "preflight", roots=args.origin_root, digests=args.origin_sha256, backup=backup, bound=bound)
        _require(old and old["previous"], "没有可回滚的运行时")
        expected = getattr(args, "expect_revision", None)
        preview = args.command == "preview-rollback"
        if preview or expected is not None:
            view = _inspect(identity, store, old)
            _require(view["previous"], "回滚目标缺失或损坏")
        else:
            _installed(store, old["previous"], host)
        origins = set()
        with _upgrade_guard(store, store / old["previous"], old, old["entries"], host, origins=origins) as summary:
            if preview or expected is not None:
                # 与发布共用同一把锁。即使中间切换后又切回原摘要，也必须重新预览。
                stamp = (store / "active.json").lstat()
                revision = _digest(json.dumps([old, view, summary, sorted(origins), stamp.st_dev, stamp.st_ino,
                                               stamp.st_ctime_ns], sort_keys=True).encode())
                if preview:
                    retained = sum(path != view["previous"]["path"] for path, _ in origins)
                    return {**view, **summary, "revision": revision, "other_origins": retained}
                _require(expected == revision, "回滚预览已失效")
            return _publish(store, old["previous"], old, old["entries"], host, bound=bound)
    finally:
        os.close(fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("activate", "preflight", "status", "rollback", "inspect", "preview-rollback",
                 "preview-cleanup", "verify-upgrade"):
        command = commands.add_parser(name)
        command.add_argument("--host", choices=HOSTS, help="独立源码工具必填，安装入口只能使用本端")
        if name == "rollback":
            command.add_argument("--expect-revision")
        if name in ("preview-cleanup", "verify-upgrade"):
            command.add_argument("--sha256", required=True, help="已验证生效的候选清单 SHA-256")
            command.add_argument("--backup", type=Path, required=True, help="独立双端回退归档 ZIP")
            command.add_argument("--backup-sha256", required=True, help="回退包内原候选清单 SHA-256")
            if name == "verify-upgrade":
                command.add_argument("--expect-revision", required=True, help="确认升级并按预览自动清理")
        if name in ("activate", "preflight"):
            if name == "activate":
                command.add_argument("--expect-revision", help="附带回退归档时使用本次预检摘要")
            command.add_argument("--backup", type=Path, help="同时核验并自动回收已备份的旧运行时")
            command.add_argument("--backup-sha256")
            command.add_argument("--origin-root", action="append", type=Path, default=[], help="已核准的原固定入口")
            command.add_argument("--origin-sha256", action="append", default=[], help="对应原入口的独立 sources.json 摘要")
            command.add_argument("--manifest", type=Path, required=True)
            command.add_argument("--sha256", required=True, help="独立可信记录提供的候选清单 SHA-256")
    commands.add_parser("resolve").add_argument("--root", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "resolve":
            _entry_identity(_host(args.root, _object(_read(args.root / "sources.json", private=False))))
            print(resolve_runtime(args.root))
            return 0
        identity = _entry_identity(args.host)
        host = identity[0]
        if args.command == "status":
            store = _store(host)
            state = _state(store, host)
            result = ({"active": state["active"], "previous": state["previous"],
                       "pending_cleanup": _pending_cleanup(state), "version": _installed(store, state["active"], host)}
                      if state else {"active": None})
        else:
            if args.command == "verify-upgrade" or args.command == "activate" and args.backup:
                _approve_cleanup(args, identity)
            result = _change(args, identity)
        print(json.dumps(result if args.command in ("preflight", "inspect", "preview-rollback",
                                                   "preview-cleanup", "verify-upgrade") else
                         {key: val for key, val in result.items() if key in ("active", "previous", "version", "removed", "cleanup_deferred", "pending_cleanup")}))
        return 0
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError,
            ImportError, SyntaxError, zipfile.BadZipFile) as exc:
        print("运行时操作失败：" + str(exc), file=sys.stderr)
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from lib.runtime.contracts import fault_details
        print(json.dumps({"error": fault_details(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
