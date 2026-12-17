"""宿主插件数据目录内的独立运行时。只从显式授权的候选摘要激活，不从项目或搜索路径加载代码。"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
from functools import cache
import hashlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import stat
import sys
import tempfile
import zipfile

HOSTS = ("codex", "claude")
MANIFEST = "candidate-manifest.json"
CONTRACT = "lib/harness/dispatch/state_contract.py"
SHA = re.compile("[0-9a-f]{64}")


def _require(ok, message):
    if not ok:
        raise RuntimeError(message)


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
    _require(valid and path.resolve(strict=True) == path, "需要无链接的物理路径")
    if private:
        _require(info.st_uid == os.getuid() and not info.st_mode & 0o022, "运行时所有者或权限错误")


def _read(path, *, private=True):
    _physical(path, private=private)
    return path.read_bytes()


def plugin_data_root(host: str) -> Path:
    """按已核验的包身份只读解析官方数据目录。配置缺失或路径不安全时抛 RuntimeError。"""
    _require(host in HOSTS, "未知运行时宿主")
    # Codex 可同时投影兼容变量，不根据变量存在顺序、HOME 或任务池覆盖值猜测宿主。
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
    _require(SHA.fullmatch(pin) and _digest(body) == pin, "候选清单与可信摘要不符")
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
    _require(_digest(raw) == manifest["runtime_sources_sha256"][host], "运行时来源索引已变化")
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
            _require(name in payload and _digest(_read(path)) == payload[name], "运行时文件校验失败：" + name)
            found.add(name)
    _require(found == payload.keys() and _host(root, sources) == host
             and _read(root / "product/PLUGIN_VERSION") == (version + "\n").encode(), "运行时身份或文件集合错误")


def _unpack(raw, root):
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        for item in archive.infolist():
            name = item.filename
            relative = Path(name)
            mode = item.external_attr >> 16
            _require(not relative.is_absolute() and ".." not in relative.parts and relative.as_posix() == name
                     and "\\" not in name and item.orig_filename == name
                     and mode in (stat.S_IFREG | 0o644, stat.S_IFREG | 0o755), "归档路径或文件类型错误")
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            # 独占创建也拒绝大小写不敏感文件系统上的别名碰撞。
            with path.open("xb") as stream:
                stream.write(archive.read(item))
            path.chmod(mode & 0o777)


def _state(store, host):
    pointer = store / "active.json"
    if not _exists(pointer):
        _require(not _exists(store / "initialized"), "已接入的运行时缺少活动指针")
        return None
    value = _object(_read(pointer))
    history = value["retained"]
    _require(set(value) == {"host", "active", "previous", "retained", "entries"} and value["host"] == host
             and isinstance(history, list) and all(SHA.fullmatch(pin) for pin in history)
             and isinstance(value["entries"], dict) and value["active"] in history
             and (value["previous"] is None or value["previous"] in history), "运行时指针无效")
    return value


def _installed(store, pin, host):
    _require(SHA.fullmatch(pin), "运行时摘要无效")
    directory = store / pin
    _physical(directory, directory=True, private=True)
    manifest, _ = _parse_manifest(_read(directory / MANIFEST), pin, host)
    _verify(directory / host, manifest, host)
    return manifest["versions"]["workflow"]


def _publish(store, pin, old, entries, host):
    # 原子替换只提交本端。旧目录永久按摘要保留，已进入旧包的命令不跟随切换。
    previous = old["active"] if old else None
    if previous == pin:
        previous = old["previous"]
    history = old["retained"] if old else []
    value = {"host": host, "active": pin, "previous": previous, "entries": entries,
             "retained": sorted(set(history) | {pin})}
    with tempfile.TemporaryDirectory(dir=store) as tmp:
        pointer = Path(tmp) / "active.json"
        with pointer.open("x") as stream:
            json.dump(value, stream)
            stream.flush()
            os.fsync(stream.fileno())
        marker = store / "initialized"
        if not _exists(marker):
            marker.touch(exist_ok=False)
        _physical(marker, private=True)
        os.replace(pointer, store / "active.json")
    return value


@contextmanager
def _upgrade_guard(store, directory, old, entries, host, *, candidate=None, origins=None):
    # 此入口可能是单独分发的脚本，禁止从当前工程、调用者的 PYTHONPATH 或旧安装导入。
    # 只执行按本宿主摘要核验后的候选协议。旧共享运行时不能作为本端回滚目标。
    root = directory / host
    _require((root / CONTRACT).is_file(), "候选缺少支持的任务池状态协议")
    contract = runpy.run_path(str(root / CONTRACT))
    _require(type(contract["STATE_VERSION"]) is int and contract["STATE_VERSION"] == 1
             and contract.get("HOST_SCOPED") is True, "不支持的任务池状态协议")
    pool = store.parent / "task-pools"
    if not _exists(pool):
        yield {"state_version": contract["STATE_VERSION"], "registrations": 0}
        return
    reader = runpy.run_path(str(root / "plugins/source_pack.py"))["_AnchoredWorkerImports"]
    _require(not reader.namespaces.intersection(sys.modules), "任务池预检须使用独立的运行时入口")
    loader = reader(_object(_read(root / "sources.json")))
    prior = {key: os.environ.get(key) for key in
             ("AWF_TASK_POOL_STATE_HOME", "AGENT_WORKFLOW_PLUGIN_ROOT", "AGENT_WORKFLOW_PROJECT_ROOT")}
    state = {**(old or {"retained": []}), "entries": entries}

    @cache
    def verify_source(package, source_host, sha):
        _require(source_host == host, "任务原始宿主与当前宿主不符")
        if origins is not None:
            origins.add((str(package), sha))
        # 首次接入前可能已从本端固定入口领取。池中自报的路径和摘要不足以建立信任，
        # 未登记入口须逐文件匹配本次显式固定的候选；后续切换只允许已登记实体。
        if old is None and str(package) not in entries:
            _require(candidate and package.is_absolute() and not package.is_relative_to(store)
                     and candidate["runtime_sources_sha256"][host] == sha,
                     "原固定入口未经登记且不匹配首次接入的受信清单")
            _verify(package, candidate, host)
            entries[str(package)] = {"host": host, "sha256": sha}
            return
        _verify_reference(store, state, package, host, sha)

    sys.meta_path.insert(0, loader)
    try:
        os.environ.pop("AWF_TASK_POOL_STATE_HOME", None)
        os.environ["AGENT_WORKFLOW_PLUGIN_ROOT"] = str(root)
        os.environ.pop("AGENT_WORKFLOW_PROJECT_ROOT", None)
        with contract["upgrade_guard"](verify_source, expected_home=pool) as summary:
            yield summary
    finally:
        sys.meta_path.remove(loader)
        for key, value in prior.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _entry_identity(requested):
    # 已安装入口以自己的适配器、原生清单和摘要为准，不能用命令行改成对端。
    # 独立源码工具没有宿主标记，必须显式给出宿主，且不能替固定入口登记。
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


def _activate(store, old, path, pin, identity, *, preview=False):
    host, entry, sha = identity
    _require(path.name == MANIFEST, "需要原始候选清单")
    body = _read(path, private=False)
    manifest, row = _parse_manifest(body, pin, host)
    if old and old["active"] != pin:
        # 新指针会把当前实体作为回滚目标。空池或仅有更早的领取时，池预检不会核验它。
        _installed(store, old["active"], host)
    entries = dict(old["entries"]) if old else {}
    if entry is not None and not entry.is_relative_to(store):
        entries[str(entry)] = {"host": host, "sha256": sha}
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
        with _upgrade_guard(store, staged, old, entries, host, candidate=manifest) as summary:
            if preview:
                return {**summary, "status": "compatible", "candidate": pin,
                        "active": old["active"] if old else None}
            if not _exists(target):
                staged.rename(target)
            return _publish(store, pin, old, entries, host)


def resolve_runtime(root: Path) -> Path:
    """只读解析物理插件根，未激活返回原根。已激活但验证失败抛 RuntimeError。"""
    try:
        _physical(root, directory=True)
        sources = _object(_read(root / "sources.json", private=False))
        host = _host(root, sources)
        store = _store(host)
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


def verify_retained(root: Path, host: str, sha256: str) -> None:
    """仅供已领取任务复核原根与来源摘要，不选择新版本。失败时抛 RuntimeError。"""
    try:
        store = _store(host)
        state = _state(store, host)
        _verify_reference(store, state, root, host, sha256)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise RuntimeError("无法验证原任务运行时") from exc


def _verify_reference(store, state, root, host, sha256):
    _require(state and host in HOSTS and root.is_absolute() and SHA.fullmatch(sha256),
             "原任务运行时引用无效")
    if root.is_relative_to(store):
        _require(root.parent.parent == store and root.name == host and root.parent.name in state["retained"],
                 "原运行时未曾激活")
        _installed(store, root.parent.name, host)
    else:
        _require(state["entries"].get(str(root)) == {"host": host, "sha256": sha256},
                 "原固定入口未经登记")
        sources = _object(_read(root / "sources.json"))
        _verify(root, {"versions": {"workflow": sources["plugin_version"]},
                       "runtime_sources_sha256": {host: sha256}}, host)
    _require(_digest(_read(root / "sources.json")) == sha256, "原任务来源摘要错误")


def run_hook(root: Path, script: str) -> None:
    """固定入口只选择一次运行时，向选中的 Hook 保留安装根和原始参数。"""
    _require(script in ("session_start.py", "result_closeout.py"), "未知宿主 Hook")
    selected = resolve_runtime(root)
    sys.path.insert(0, str(selected))
    try:
        runpy.run_path(str(selected / "hooks" / script), init_globals={"ENTRY": root},
                       run_name="__runtime_hook__")
    finally:
        sys.path.pop(0)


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

    return {"installed": installed, "active": build(state["active"]) if state else installed,
            "previous": build(state["previous"]) if state else None,
            "retained": state["retained"] if state else []}


def _change(args, identity):
    host = identity[0]
    store = _store(host, create=args.command == "activate")
    if args.command == "inspect" and not _exists(store):
        return _inspect(identity, store, None)
    if args.command == "preflight" and not _exists(store):
        return _activate(store, None, args.manifest.absolute(), args.sha256, identity, preview=True)
    # 锁定实体目录而非可替换的指针文件，避免并发写入者各锁不同 inode。
    fd = os.open(store, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        old = _state(store, host)
        if args.command == "inspect":
            return _inspect(identity, store, old)
        if args.command in ("activate", "preflight"):
            return _activate(store, old, args.manifest.absolute(), args.sha256, identity,
                             preview=args.command == "preflight")
        _require(old and old["previous"], "没有可回滚的运行时")
        expected = getattr(args, "expect_revision", None)
        preview = args.command == "preview-rollback"
        if preview or expected is not None:
            view = _inspect(identity, store, old)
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
            return _publish(store, old["previous"], old, old["entries"], host)
    finally:
        os.close(fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("activate", "preflight", "status", "rollback", "inspect", "preview-rollback"):
        command = commands.add_parser(name)
        command.add_argument("--host", choices=HOSTS, help="独立源码工具必填，安装入口只能使用本端")
        if name == "rollback":
            command.add_argument("--expect-revision")
        if name in ("activate", "preflight"):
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
            result = {**state, "version": _installed(store, state["active"], host)} if state else {"active": None}
        else:
            result = _change(args, identity)
        print(json.dumps(result if args.command in ("preflight", "inspect", "preview-rollback") else
                         {key: val for key, val in result.items() if key in ("active", "previous", "version")}))
        return 0
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError,
            ImportError, SyntaxError, zipfile.BadZipFile) as exc:
        print("运行时操作失败：" + str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
