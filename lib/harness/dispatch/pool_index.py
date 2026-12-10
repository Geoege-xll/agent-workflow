"""PM 登记索引的锁定事务、跨池清单和旧槽恢复。"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import unicodedata

from lib.harness.dispatch import admission_cli as dispatch
from lib.harness.task_graph import shared_solution_records as solutions
from lib.harness.task_graph import records
from lib.harness.dispatch.continuation import validate_reference
from lib.harness.dispatch.pool_records import (
    check_binding, is_temporary_original, preserve_original, preserve_receipts, record_directories,
    record_storage, snapshot,
)
from lib.harness.dispatch.pool_storage import (
    legacy_pools_directory, locked_legacy_slot, node_identity, pm_pool_lock, project_pool, read_private_bytes,
    require_private_directory, save_json, state_directory, state_home, sync_directory,
)
from lib.hosts.handoff import project_scratch_base
from lib.runtime.platform_fs import directory_lock
from lib.harness.task_graph.model import TaskGraphError
from lib.harness.task_graph.fields import safe_relative_path
from lib.runtime.task_sources import validate_task_source


MAX_RECORDS = 128  # 与跨请求准入的单次显式记录清单上限一致。
LEGACY_EMPTY_MIN_AGE_NS = 300 * 10**9
PM_SLOT_RE = re.compile(r"[0-9a-f]{64}\Z")


class MissingPoolIndex(TaskGraphError):
    """A known PM slot is present, but its registered inventory is unavailable."""


def checked_text(value, label: str, limit: int) -> str:
    if (not isinstance(value, str) or not value.strip() or len(value) > limit
            or any(unicodedata.category(ch).startswith("C") for ch in value)):
        raise TaskGraphError(f"{label} must contain 1..{limit} printable characters")
    return value


def index_scope(root: Path, key: str) -> dict:
    return {"schema_version": 1, "project": str(root), "project_node": node_identity(root), "pm": key}


def _read_index(file: Path, scope: dict) -> dict | None:
    body = read_private_bytes(file)
    if body is None:
        return None
    data = records.decode(body)
    fields = set(scope) | {"records"}
    if isinstance(data, dict) and "legacy_sha256" in data:
        fields.add("legacy_sha256")
        dispatch._sha(data["legacy_sha256"])
    if isinstance(data, dict) and "intake" in data:
        fields.add("intake")
        if not isinstance(data["intake"], dict) or len(data["intake"]) > 4096:
            raise TaskGraphError("invalid native-message disposition inventory")
        for key, row in data["intake"].items():
            _validate_intake(key, row)
    dispatch._object(data, fields, "task pool index")
    if (type(data["schema_version"]) is not int or any(data[k] != v for k, v in scope.items())
            or not isinstance(data["records"], dict) or len(data["records"]) > MAX_RECORDS):
        raise TaskGraphError("task pool scope, project identity or index format changed")
    for path, entry in data["records"].items():
        if not Path(path).is_absolute() or str(Path(path)) != path or ".." in Path(path).parts:
            raise TaskGraphError("invalid task pool record locator")
        fields = {"parent_node", "kind", "request", "members", "title"}
        if isinstance(entry, dict) and "prototype_claim" in entry:
            fields.add("prototype_claim")
            dispatch._sha(entry["prototype_claim"])
        if isinstance(entry, dict) and "durable" in entry:
            fields.add("durable")
            if type(entry["durable"]) is not bool:
                raise TaskGraphError("invalid durable original status")
        if isinstance(entry, dict) and "claims" in entry:
            fields.add("claims")
            if not isinstance(entry["claims"], dict) or not isinstance(entry.get("members"), dict):
                raise TaskGraphError("invalid durable claim receipts")
            for identifier, receipt in entry["claims"].items():
                if identifier not in entry["members"] or dispatch.claim_target(receipt)["task_id"] != identifier:
                    raise TaskGraphError("invalid durable claim receipt target")
        if isinstance(entry, dict) and "footprint" in entry:
            fields.add("footprint")
            validate_footprint(entry["footprint"], entry.get("members"))
        dispatch._object(entry, fields, "registered record")
        if not isinstance(entry["members"], dict) or not entry["members"]:
            raise TaskGraphError("invalid task pool member bindings")
        for member in entry["members"].values():
            dispatch._object(member, {"request", "role", "alias", "module", "type", "level", "root", "node"},
                             "registered task identity")
            if not isinstance(member["request"], str):
                raise TaskGraphError("invalid task pool request identity")
        if entry["title"] is not None:
            checked_text(entry["title"], "title", 120)
    return data


def _validate_intake(key, row):
    dispatch._sha(key)
    dispatch._object(row, {"host", "message", "disposition", "target", "record_sha256", "revision"},
                     "native-message disposition")
    for field in ("host", "message"):
        checked_text(row[field], field, 512)
    if key != records.digest(json.dumps([row["host"], row["message"]],
                                        ensure_ascii=False).encode("utf-8")):
        raise TaskGraphError("native-message disposition identity changed")
    dispatch._object(row["target"], {"record", "request_id", "task_id"}, "disposition target")
    if any(not isinstance(value, str) or not value for value in row["target"].values()):
        raise TaskGraphError("invalid disposition target")
    dispatch._sha(row["record_sha256"])
    if row["disposition"] not in {"register", "revise", "status"} or (
            row["revision"] is not None and (type(row["revision"]) is not int or row["revision"] < 1)):
        raise TaskGraphError("invalid native-message disposition or revision")


def validate_footprint(value, members):
    """登记派生的私有占用上界，不能代替原任务记录。"""
    dispatch._object(value, {"sha256", "members", "external_paths", "external_locks", "settled", "bounded"},
                     "registered occupancy footprint")
    dispatch._sha(value["sha256"])
    if (not isinstance(members, dict) or not isinstance(value["members"], dict)
            or set(value["members"]) != set(members) or type(value["settled"]) is not bool
            or type(value["bounded"]) is not bool):
        raise TaskGraphError("invalid registered occupancy footprint membership")
    for item in [value, *value["members"].values()]:
        if item is not value:
            dispatch._object(item, {"paths", "locks"}, "registered task footprint")
        paths = item["external_paths" if item is value else "paths"]
        locks = item["external_locks" if item is value else "locks"]
        if not isinstance(paths, list) or not isinstance(locks, list):
            raise TaskGraphError("invalid registered occupancy footprint lists")
        for path in paths:
            safe_relative_path(path, "registered occupancy path")
        for lock in locks:
            checked_text(lock, "registered semantic lock", 512)


def _initialize_index(root: Path, file: Path, pools: int, data: dict) -> bool:
    # 在扫描范围外写好空索引，再一次发布整个 PM 槽。项目登记屏障也保护
    # 旧空槽恢复，防止同名持久槽在复核与移动之间发布。
    pool_dir = file.parent.parent
    with (directory_lock(root, "project-task-pool-inventory"),
          directory_lock(pool_dir, "pm-task-pool-init", blocking=True)):
        try:
            os.stat(file.parent.name, dir_fd=pools, follow_symlinks=False)
        except FileNotFoundError:
            with state_directory(state_home() / "staging", create=True):
                with tempfile.TemporaryDirectory(prefix="pool-", dir=state_home() / "staging") as staged:
                    save_json(Path(staged) / file.name, data)
                    sync_directory(Path(staged))
                    os.rename(staged, file.parent.name, dst_dir_fd=pools)
                    os.fsync(pools)
            return True
    return False


def legacy_index(root: Path, key: str) -> Path:
    return project_scratch_base(root, allow_missing_temp=True) / "task-pools" / key / "index.json"


def _required_index(file: Path, scope: dict, *, legacy: bool = False) -> dict:
    data = _read_index(file, scope)
    if data is None:
        message = f"missing task pool index in existing PM slot; restore {file}"
        if legacy:
            message += (". Only the native Codex PM can preview an abandoned and completely empty legacy slot "
                        "from its managed terminal. With that PM identity, use task_pool_cli.py recover "
                        f"--legacy-empty-slot {file.parent.name} --legacy-empty-preview")
        raise MissingPoolIndex(message)
    return data


def execution_directory_registered(data: dict, cwd: Path) -> bool:
    """核对工作目录所属的登记执行根及物理节点，不把其它 Git 工作树视为已登记。"""
    for entry in data["records"].values():
        for member in entry["members"].values():
            path = Path(member["root"])
            if not cwd.is_relative_to(path):
                continue
            try:
                physical = dispatch.physical_name(path, directory=True)
                if node_identity(physical) == member["node"]:
                    return True
            except (ValueError, OSError):
                continue
    return False


def _pool_entry(parent: int, name: str):
    try:
        return os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return None


def _require_no_durable_slot(root: Path, key: str) -> None:
    try:
        with state_directory(project_pool(root), create=False) as pools:
            if _pool_entry(pools, key) is not None:
                raise TaskGraphError(f"durable task pool slot already exists for {key}; preserve both inventories")
    except FileNotFoundError:
        pass


def _move_empty_slot(source: int, target: int, key: str) -> None:
    import ctypes

    # 旧进程可能在取得槽锁之前创建同名空目录。独占重命名在内核中拒绝
    # 替换目的节点，避免恢复覆盖其他进程刚创建的空槽。
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        rename, exclusive = getattr(libc, "renameatx_np", None), 0x00000004  # RENAME_EXCL
    elif sys.platform == "linux":
        rename, exclusive = getattr(libc, "renameat2", None), 1  # RENAME_NOREPLACE
    else:
        rename = None
    if rename is None:
        raise TaskGraphError("exclusive legacy slot rename is unavailable on this platform")
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    name = os.fsencode(key)
    if rename(source, name, target, name, exclusive):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), key)


def recover_legacy_empty(root: Path, pm_id: str, key: str, *,
                         expected: str | None = None, restore: bool = False) -> dict:
    """显式隔离一处旧空槽，或在目的地仍为空缺时将同一目录移回。"""
    if not PM_SLOT_RE.fullmatch(key):
        raise TaskGraphError("legacy empty slot must be one lowercase SHA-256 directory name")
    if expected is not None:
        dispatch._sha(expected)
    host, _, native_pm = pm_id.partition(":")
    validate_reference({"host": host, "agent_id": native_pm}, "legacy recovery PM identity")
    validate_task_source({}, root=root)
    base = project_scratch_base(root)
    legacy = base / "task-pools"
    project_node = node_identity(root)
    project_identity = json.dumps([str(root), project_node]).encode("utf-8")
    project_key = records.digest(project_identity)
    quarantine = base.parent / ("task-pool-quarantine-" + project_key)
    source, target = (quarantine, legacy) if restore else (legacy, quarantine)
    with ExitStack() as stack:
        pools = stack.enter_context(legacy_pools_directory(base))
        container = stack.enter_context(records._scratch_directory(base.parent))
        require_private_directory(container)
        try:
            isolated = stack.enter_context(records._scratch_directory(quarantine.name, parent=container))
            require_private_directory(isolated)
        except FileNotFoundError:
            if restore:
                raise TaskGraphError(f"legacy empty slot quarantine is missing: {quarantine}") from None
            isolated = None
        source_parent, target_parent = (isolated, pools) if restore else (pools, isolated)
        if key not in os.listdir(source_parent):
            raise TaskGraphError(f"legacy empty slot does not exist at its exact locator: {source / key}")
        slot = stack.enter_context(records._scratch_directory(key, parent=source_parent))
        require_private_directory(slot)
        locked_slot = stack.enter_context(directory_lock(source / key, "pm-task-pool"))
        project = stack.enter_context(directory_lock(root, "project-task-pool-inventory"))
        info = os.fstat(slot)
        entry = _pool_entry(source_parent, key)
        project_info = os.fstat(project)
        if (entry is None or not os.path.samestat(info, entry)
                or not os.path.samestat(info, os.fstat(locked_slot))
                or [project_info.st_dev, project_info.st_ino] != project_node):
            raise TaskGraphError("legacy empty slot or project identity changed")
        if os.listdir(slot):
            raise TaskGraphError(f"legacy slot contains an index or other evidence; recover the original: {source / key}")
        # 刚出现或刚改动的空槽可能还在等旧进程初始化索引。预览和执行均拒绝。
        if not restore and time.time_ns() - info.st_mtime_ns < LEGACY_EMPTY_MIN_AGE_NS:
            raise TaskGraphError(f"legacy slot was modified within the last five minutes: {source / key}")
        _require_no_durable_slot(root, key)
        if target_parent is not None and _pool_entry(target_parent, key) is not None:
            raise TaskGraphError(f"legacy empty slot target already exists: {target / key}")
        plan = {"schema_version": 1, "project": str(root), "project_node": project_node,
                "slot": key, "source": str(source / key), "target": str(target / key),
                "operation": "restore" if restore else "isolate",
                "slot_node": [info.st_dev, info.st_ino], "modified_ns": info.st_mtime_ns,
                "changed_ns": info.st_ctime_ns, "mode": info.st_mode,
                "legacy_parent_node": node_identity(legacy), "quarantine_container_node": node_identity(base.parent),
                "quarantine_parent_node": node_identity(quarantine) if isolated is not None else None,
                "pm_sha256": records.digest(pm_id.encode("utf-8"))}
        fingerprint = records.digest(json.dumps(plan, sort_keys=True).encode("utf-8"))
        result = {**plan, "preview_sha256": fingerprint, "status": "preview"}
        if expected is None:
            return result
        if expected != fingerprint:
            raise TaskGraphError("legacy empty slot preview changed; review a fresh preview")
        created_quarantine = target_parent is None
        if created_quarantine:
            os.mkdir(quarantine.name, 0o700, dir_fd=container)
            target_parent = stack.enter_context(records._scratch_directory(quarantine.name, parent=container))
            require_private_directory(target_parent)
        _move_empty_slot(source_parent, target_parent, key)
        try:
            os.fsync(source_parent)
            os.fsync(target_parent)
            if created_quarantine:
                os.fsync(container)
        except OSError as exc:
            # rename 已完成；同步失败时原样留下隔离结果，供 PM 按回执位置核对。
            raise TaskGraphError(f"legacy empty slot moved to {target / key}; directory sync failed: {exc}") from exc
        return {**result, "status": "restored" if restore else "isolated"}


def _verify_legacy_index(legacy: Path, durable: dict) -> None:
    # 旧版进程可能在新槽空白初始化后才登记。两份清单没有共同历史基线，
    # 此时不能择一继续准入，或把另一份活跃占用当空闲。
    observed = read_private_bytes(legacy)
    if "legacy_sha256" not in durable:
        if observed is not None or os.path.lexists(legacy.parent):
            raise TaskGraphError(f"unexpected legacy pool overlap with an initialized durable pool: {legacy}")
    elif observed is not None and records.digest(observed) != durable["legacy_sha256"]:
        raise TaskGraphError(f"legacy pool inventory changed after recovery: {legacy}")


def _recover_legacy_records(root: Path, file: Path, data: dict) -> None:
    """先公布完整登记清单，再逐一验证旧原件。中断与缺失都保留原请求占用。"""
    pending = [(Path(name), entry) for name, entry in data["records"].items()
               if entry.get("durable") is False]
    if not pending:
        return
    with directory_lock(root, "project-task-pool-inventory"):
        updated = False
        for path, entry in pending:
            try:
                # 协作写者均与旧发布路径共享此锁。已迁移一半时持有新权威的锁。
                stored = record_storage(path, root=root)
                with solutions._locked_directories({stored.parent}):
                    snap = snapshot(root, str(path), registered_history=True)
                    check_binding(entry, snap)
                    solutions.preserve_memberships(root, path, snap.tasks)
                    preserve_receipts(root, path, snap.source)
                    preserve_original(root, path, snap.descriptor["sha256"])
            except (ValueError, OSError):
                # 查询用原定位给出可复核原因。即使一条坏记录也不能在索引中当作空闲。
                continue
            entry["durable"] = True
            updated = True
        if updated:
            save_json(file, data)


@contextmanager
def locked_index(root: Path, pm_id: str, *, create: bool, recover: bool = False, lock_deadline: float | None = None):
    """锁顺序为 PM 槽、旧 PM 槽、项目登记屏障、原件；查询不分配或改写数据。"""
    validate_task_source({}, root=root)
    checked_text(pm_id, "pm-id", 256)
    if any(ch.isspace() for ch in pm_id):
        raise TaskGraphError("pm-id must be a stable identifier without whitespace")
    key = records.digest(pm_id.encode("utf-8"))
    file = project_pool(root) / key / "index.json"
    legacy = legacy_index(root, key)
    scope = index_scope(root, key)
    empty = {**scope, "records": {}}
    with ExitStack() as stack:
        try:
            slot = stack.enter_context(state_directory(file.parent, create=False))
        except FileNotFoundError:
            old_exists = stack.enter_context(locked_legacy_slot(legacy, lock_deadline=lock_deadline))
            original = _required_index(legacy, scope, legacy=True) if old_exists else empty
            if not create and not (recover and old_exists):
                yield legacy, original
                return
            if old_exists:
                original["legacy_sha256"] = records.digest(read_private_bytes(legacy))
                for path, entry in original["records"].items():
                    if is_temporary_original(root, Path(path)):
                        entry["durable"] = False
            pools = stack.enter_context(state_directory(file.parent.parent, create=True))
            new_slot = _initialize_index(root, file, pools, original)
            slot = stack.enter_context(state_directory(file.parent, create=False))
        else:
            new_slot = False
        stack.enter_context(pm_pool_lock(file.parent, blocking=new_slot, deadline=lock_deadline))
        data = _required_index(file, scope)
        _verify_legacy_index(legacy, data)
        if recover or create:
            _recover_legacy_records(root, file, data)
        yield file, data


@contextmanager
def batch_report_storage(root: Path, pm_id: str, request_id: str, *, prepare: bool = False):
    """Read the request's private report sidecar under the existing PM lock."""
    from lib.harness.settlement.batch_reporting import BatchReport, ReportScope

    checked_text(request_id, "request-id", 256)
    with locked_index(root, pm_id, create=False, recover=prepare) as (index_file, index):
        identity = records.digest(json.dumps([index["project"], index["project_node"]]).encode("utf-8"))
        scope = ReportScope(identity, index["pm"], request_id)
        key = records.digest(request_id.encode("utf-8"))
        file = index_file.with_name(f"batch-reports-{key}.json")
        # 汇报只使用已加锁的持久槽。老版本仍可读原索引，当前 PM 首次准备汇报时
        # 才复用既有的槽迁移入口，且不改写旧索引格式。
        durable = index_file.is_relative_to(project_pool(root))
        body = read_private_bytes(file) if durable else None
        reports = records.decode(body) if body is not None else {}
        if not isinstance(reports, dict):
            raise TaskGraphError("invalid private batch reports")
        for identifier, value in reports.items():
            dispatch._object(value, {"report", "sources"}, "private batch report")
            report = BatchReport.from_dict(value["report"], scope=scope)
            expected = {outcome.member.record_sha256 for outcome in report.outcomes}
            sources = value["sources"]
            if report.report_id != identifier or not isinstance(sources, dict) or set(sources) != expected:
                raise TaskGraphError("invalid private batch report identity or sources")
            for locator in sources.values():
                # 已归档原件可能不再位于原路径，仅按存档定位读取，不访问该路径。
                if (not isinstance(locator, str) or not Path(locator).is_absolute()
                        or str(Path(locator)) != locator or ".." in Path(locator).parts):
                    raise TaskGraphError("invalid private batch report original locator")
        yield file if durable else None, index["records"], scope, reports


def inventories(root: Path, *, issues: list | None = None, pm_key: str | None = None):
    """读取原子索引清单；持久槽覆盖旧槽，其他 PM 的旧登记继续受保护。"""
    durable = {}
    project = project_pool(root)
    scratch = project_scratch_base(root, allow_missing_temp=True)
    legacy = scratch / "task-pools"
    for directory, open_directory in (
        (project, lambda: state_directory(project, create=False)),
        (legacy, lambda: legacy_pools_directory(scratch)),
    ):
        with ExitStack() as stack:
            try:
                pools = stack.enter_context(open_directory())
            except FileNotFoundError:
                continue
            except (ValueError, OSError) as exc:
                if issues is None:
                    raise
                issues.append({"record": str(directory), "reason": "unreadable_pool_index",
                               "diagnostic": str(exc), "next_action": "verify_registered_scope"})
                continue
            for key in sorted(os.listdir(pools)):
                if key == ".admission" and directory == project:
                    continue
                if pm_key is not None and key != pm_key:
                    continue
                file = directory / key / "index.json"
                if not PM_SLOT_RE.fullmatch(key):
                    if issues is None:
                        raise TaskGraphError("invalid task pool slot")
                    issues.append({"record": str(file), "reason": "unreadable_pool_index",
                                   "diagnostic": "invalid task pool slot", "next_action": "verify_registered_scope"})
                    continue
                try:
                    if directory != project and key in durable:
                        _verify_legacy_index(file, durable[key])
                        continue
                    with records._scratch_directory(key, parent=pools) as slot:
                        require_private_directory(slot)
                        data = _required_index(file, index_scope(root, key), legacy=directory != project)
                        if directory == project:
                            _verify_legacy_index(legacy / key / "index.json", data)
                            durable[key] = data
                except (ValueError, OSError, RecursionError) as exc:
                    if issues is None:
                        raise
                    issues.append({"pm": key, "record": str(file), "reason": "unreadable_pool_index",
                                   "diagnostic": str(exc), "next_action": "verify_registered_scope"})
                    continue
                yield data


def registered_inventory(root: Path, *, exclusive_request: tuple[str, str] | None = None) -> dict[Path, set[str]]:
    """读取同一物理项目各 PM 的原件定位及请求归属。"""
    root = dispatch._project_directory(str(root))
    found: dict[Path, set[str]] = {}
    for data in inventories(root):
        for path, entry in data["records"].items():
            requests = {member["request"] for member in entry["members"].values()}
            if exclusive_request is not None:
                request, owner = exclusive_request
                if request in requests and data["pm"] != owner:
                    raise TaskGraphError("scratch request ownership overlaps another PM pool")
            found.setdefault(Path(path), set()).update(requests)
    return found


def registered_record_paths(root: Path) -> frozenset[Path]:
    return frozenset(registered_inventory(root))


def require_entry(entries: dict, path: str) -> dict:
    if path not in entries:
        raise TaskGraphError("record is not registered in this project and PM pool")
    return entries[path]


def registered_name(entries: dict, path: str) -> str | None:
    if path in entries:
        return path
    if not entries:
        return None
    try:
        original = dispatch.record_locator(path)
    except FileNotFoundError:
        return None
    return next((name for name in entries if records.same_record(Path(name), original)), None)


def required_name(entries: dict, path: str) -> str:
    name = registered_name(entries, path)
    if name is None:
        raise TaskGraphError("record is not registered in this project and PM pool")
    return name


@contextmanager
def locked_cleanup_inventory(root, *, exclusive_request=None):
    """锁住登记集合及原件引用，直至预览或实际删除完成。"""
    # 项目根始终存在，即使任务池尚未创建，也能与首次 register 协调。
    with directory_lock(root, "project-task-pool-inventory"):
        registered = registered_inventory(root, exclusive_request=exclusive_request)
        with solutions._locked_directories(record_directories(root, registered)):
            yield registered
