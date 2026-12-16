"""用户级双宿主运行时。只从显式授权的候选摘要激活，不从项目或搜索路径加载代码。"""
from __future__ import annotations

import argparse
import fcntl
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


def _physical(path, *, directory=False, private=False):
    info = path.lstat()
    valid = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    _require(valid and path.resolve(strict=True) == path, "需要无链接的物理路径")
    if private:
        _require(info.st_uid == os.getuid() and not info.st_mode & 0o022, "运行时所有者或权限错误")


def _read(path, *, private=True):
    _physical(path, private=private)
    return path.read_bytes()


def _store(create=False):
    home = Path.home()
    _require(home.is_absolute(), "需要绝对用户目录")
    _physical(home, directory=True, private=True)
    base = home / ".xy-workflow"
    store = base / "runtime"
    for path in (base, store):
        if create:
            path.mkdir(mode=0o700, exist_ok=True)
        elif not os.path.lexists(path):
            break
        _physical(path, directory=True, private=True)
    return store


def _parse_manifest(body, pin):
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
    _require(set(manifest["runtime_sources_sha256"]) == set(HOSTS), "缺少双端来源")
    for host in HOSTS:
        relative = f"workflow/xy-workflow-{host}-{version}.zip"
        rows = [row for row in manifest["artifacts"]
                if row["path"] == relative or (row.get("host") == host and row["kind"] == "plugin")]
        _require(len(rows) == 1 and rows[0]["path"] == relative and rows[0]["host"] == host
                 and rows[0]["product"] == "workflow" and rows[0]["kind"] == "plugin"
                 and rows[0]["version"] == version and SHA.fullmatch(rows[0]["sha256"])
                 and SHA.fullmatch(manifest["runtime_sources_sha256"][host]), "双端候选归档身份错误")
    return manifest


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
        and not any(os.path.lexists(root / name) for name in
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


def _state(store, *, repairing=False):
    pointer = store / "active.json"
    if not os.path.lexists(pointer):
        _require(repairing or not os.path.lexists(store / "initialized"), "已接入的运行时缺少活动指针")
        return None
    value = _object(_read(pointer))
    history = value["retained"]
    _require(set(value) == {"active", "previous", "retained", "entries"}
             and isinstance(history, list) and all(SHA.fullmatch(pin) for pin in history)
             and isinstance(value["entries"], dict) and value["active"] in history
             and (value["previous"] is None or value["previous"] in history), "运行时指针无效")
    return value


def _installed(store, pin, hosts=HOSTS):
    _require(SHA.fullmatch(pin), "运行时摘要无效")
    directory = store / pin
    _physical(directory, directory=True, private=True)
    manifest = _parse_manifest(_read(directory / MANIFEST), pin)
    for host in hosts:
        _verify(directory / host, manifest, host)
    return manifest["versions"]["workflow"]


def _publish(store, pin, old, entries):
    # 同一个原子替换提交双端。旧目录永久按摘要保留，已进入旧包的命令不跟随切换。
    previous = old["active"] if old else None
    if previous == pin:
        previous = old["previous"]
    history = old["retained"] if old else []
    value = {"active": pin, "previous": previous, "entries": entries,
             "retained": sorted(set(history) | {pin})}
    with tempfile.TemporaryDirectory(dir=store) as tmp:
        pointer = Path(tmp) / "active.json"
        with pointer.open("x") as stream:
            json.dump(value, stream)
            stream.flush()
            os.fsync(stream.fileno())
        marker = store / "initialized"
        if not os.path.lexists(marker):
            marker.touch(exist_ok=False)
        _physical(marker, private=True)
        os.replace(pointer, store / "active.json")
    return value


def _activate(store, old, path, pin):
    _require(path.name == MANIFEST, "需要原始候选清单")
    body = _read(path, private=False)
    manifest = _parse_manifest(body, pin)
    entries = old["entries"] if old else {}
    # 只有用户明确执行激活的安装包可登记，绝不搜索其它缓存或接受项目传入的入口。
    entry = Path(__file__).absolute().parents[1]
    if not entry.is_relative_to(store) and os.path.lexists(entry / "sources.json"):
        raw = _read(entry / "sources.json")
        sources = _object(raw)
        host = _host(entry, sources)
        _require(sources["payload_sha256"]["plugins/runtime_store.py"] == _digest(_read(Path(__file__).absolute())),
                 "固定入口摘要不符")
        entries[str(entry)] = {"host": host, "sha256": _digest(raw)}
    target = store / pin
    with tempfile.TemporaryDirectory(dir=store) as tmp:
        staged = Path(tmp) / pin
        staged.mkdir()
        (staged / MANIFEST).write_bytes(body)
        for row in manifest["artifacts"]:
            if row["kind"] == "plugin" and row["host"] in HOSTS:
                raw = _read(path.parent / row["path"], private=False)
                _require(_digest(raw) == row["sha256"], "候选 ZIP 与清单不符")
                _unpack(raw, staged / row["host"])
        _installed(Path(tmp), pin)
        if os.path.lexists(target):
            _installed(store, pin)
        else:
            staged.rename(target)
    return _publish(store, pin, old, entries)


def resolve_runtime(root: Path) -> Path:
    """只读解析物理插件根，未激活返回原根。已激活但验证失败抛 RuntimeError。"""
    try:
        store = _store()
        state = _state(store)
        if not state:
            return root
        _physical(root, directory=True)
        sources = _object(_read(root / "sources.json", private=False))
        host = _host(root, sources)
        pin = state["active"]
        if root.is_relative_to(store):
            _require(root.parent.parent == store and root.name == host and root.parent.name in state["retained"],
                     "运行时物理根错误")
        _installed(store, pin, (host,))
        return store / pin / host
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise RuntimeError("无法验证运行时来源或活动指针") from exc


def verify_retained(root: Path, host: str, sha256: str) -> None:
    """仅供已领取任务复核原根与来源摘要，不选择新版本。失败时抛 RuntimeError。"""
    try:
        store = _store()
        state = _state(store)
        _require(state and host in HOSTS and _digest(_read(root / "sources.json")) == sha256,
                 "原任务来源摘要错误")
        if root.is_relative_to(store):
            _require(root.parent.parent == store and root.name == host and root.parent.name in state["retained"],
                     "原运行时未曾激活")
            _installed(store, root.parent.name, (host,))
        else:
            _require(state["entries"].get(str(root)) == {"host": host, "sha256": sha256},
                     "原固定入口未经登记")
            sources = _object(_read(root / "sources.json"))
            _verify(root, {"versions": {"workflow": sources["plugin_version"]},
                           "runtime_sources_sha256": {host: sha256}}, host)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise RuntimeError("无法验证原任务运行时") from exc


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


def _change(args):
    store = _store(create=args.command == "activate")
    # 锁定实体目录而非可替换的指针文件，避免并发写入者各锁不同 inode。
    fd = os.open(store, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        old = _state(store, repairing=args.command == "activate")
        if args.command == "activate":
            return _activate(store, old, args.manifest.absolute(), args.sha256)
        _require(old and old["previous"], "没有可回滚的运行时")
        _installed(store, old["previous"])
        return _publish(store, old["previous"], old, old["entries"])
    finally:
        os.close(fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    activate = commands.add_parser("activate")
    activate.add_argument("--manifest", type=Path, required=True)
    activate.add_argument("--sha256", required=True, help="独立可信记录提供的候选清单 SHA-256")
    commands.add_parser("rollback")
    commands.add_parser("status")
    commands.add_parser("resolve").add_argument("--root", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "resolve":
            print(resolve_runtime(args.root))
            return 0
        if args.command == "status":
            store = _store()
            state = _state(store)
            result = {**state, "version": _installed(store, state["active"])} if state else {"active": None}
        else:
            result = _change(args)
        print(json.dumps({key: val for key, val in result.items() if key in ("active", "previous", "version")}))
        return 0
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError, zipfile.BadZipFile) as exc:
        print("运行时操作失败：" + str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
