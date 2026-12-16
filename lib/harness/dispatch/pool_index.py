"""PM 持久登记索引的锁定事务与项目清单。"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import re
import tempfile
import unicodedata

from lib.harness.dispatch import admission_cli as dispatch
from lib.harness.task_graph import shared_solution_records as solutions
from lib.harness.task_graph import records
from lib.harness.dispatch.pool_records import record_directories
from lib.harness.dispatch.pool_storage import (
    node_identity, pm_pool_lock, project_pool, read_private_bytes,
    require_private_directory, save_json, state_directory, state_home, sync_directory,
)
from lib.hosts.dispatch_contract import NATIVE_CREATION_HOSTS
from lib.runtime.platform_fs import directory_lock
from lib.harness.task_graph.model import TaskGraphError
from lib.harness.task_graph.fields import safe_relative_path
from lib.runtime.task_sources import validate_task_source


MAX_RECORDS = 128  # 与跨请求准入的单次显式记录清单上限一致。
PM_SLOT_RE = re.compile(r"[0-9a-f]{64}\Z")


class MissingPoolIndex(TaskGraphError):
    """A known PM slot is present, but its registered inventory is unavailable."""


class SharedRequestScratch(TaskGraphError):
    """多个 PM 登记了同名请求，任何一方都不能独占该暂存目录。"""


def checked_text(value, label: str, limit: int) -> str:
    if (not isinstance(value, str) or not value.strip() or len(value) > limit
            or any(unicodedata.category(ch).startswith("C") for ch in value)):
        raise TaskGraphError(f"{label} must contain 1..{limit} printable characters")
    return value


def index_scope(root: Path, key: str) -> dict:
    return {"schema_version": 1, "project": str(root), "project_node": node_identity(root), "pm": key}


def _decode_index(body: bytes, scope: dict) -> dict:
    data = records.decode(body)
    fields = set(scope) | {"records"}
    if isinstance(data, dict) and "intake" in data:
        fields.add("intake")
        if not isinstance(data["intake"], dict) or len(data["intake"]) > 4096:
            raise TaskGraphError("invalid native-message disposition inventory")
        for key, row in data["intake"].items():
            _validate_intake(key, row)
    dispatch._object(data, fields, "task pool index")
    node = data["project_node"]
    if (scope["project_node"][0] >= 1 << 128 and isinstance(node, list) and len(node) == 2
            and type(node[0]) is int and 0 <= node[0] < 1 << 64
            and all(data[k] == scope[k] for k in ("project", "pm"))):
        raise TaskGraphError("task pool has no verified volume UUID; original records and occupancy retained")
    if (type(data["schema_version"]) is not int or any(data[k] != v for k, v in scope.items())
            or not isinstance(data["records"], dict) or len(data["records"]) > MAX_RECORDS):
        raise TaskGraphError("task pool scope, project identity or index format changed")
    for path, entry in data["records"].items():
        if not Path(path).is_absolute() or str(Path(path)) != path or ".." in Path(path).parts:
            raise TaskGraphError("invalid task pool record locator")
        fields = {"parent_node", "kind", "request", "members", "title", "footprint"}
        if isinstance(entry, dict) and "prototype_claim" in entry:
            fields.add("prototype_claim")
            dispatch._sha(entry["prototype_claim"])
        if isinstance(entry, dict) and "durable" in entry:
            fields.add("durable")
            if entry["durable"] is not True:
                raise TaskGraphError("invalid durable original status")
        if isinstance(entry, dict) and "claims" in entry:
            fields.add("claims")
            if not isinstance(entry["claims"], dict) or not isinstance(entry.get("members"), dict):
                raise TaskGraphError("invalid durable claim receipts")
            for identifier, receipt in entry["claims"].items():
                if identifier not in entry["members"] or dispatch.claim_target(receipt)["task_id"] != identifier:
                    raise TaskGraphError("invalid durable claim receipt target")
        if isinstance(entry, dict) and "preparations" in entry:
            fields.add("preparations")
            pending = entry["preparations"]
            if not isinstance(pending, dict) or not pending or not isinstance(entry.get("members"), dict):
                raise TaskGraphError("invalid claim preparations")
            for identifier, preparation in pending.items():
                dispatch._object(preparation, {"preparation_id", "sha256", "native_creation_host"},
                                 "claim preparation")
                dispatch._sha(preparation["preparation_id"])
                dispatch._sha(preparation["sha256"])
                if (identifier not in entry["members"]
                        or preparation["native_creation_host"] not in (None, *NATIVE_CREATION_HOSTS)):
                    raise TaskGraphError("invalid claim preparation target or host")
        dispatch._object(entry, fields, "registered record")
        validate_footprint(entry["footprint"], entry["members"])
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
        from lib.harness.dispatch import resource_ledger
        resource_ledger.initialize(root)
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


def _required_index(file: Path, scope: dict) -> dict:
    body = read_private_bytes(file)
    if body is None:
        raise MissingPoolIndex(f"missing task pool index in existing PM slot; restore {file}")
    from lib.harness.dispatch import resource_ledger
    data = _decode_index(body, scope)
    resource_ledger.assignments(Path(scope["project"]), data)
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


@contextmanager
def locked_index(root: Path, pm_id: str, *, create: bool, lock_deadline: float | None = None,
                 shared: bool = False):
    """Read or initialize the single durable PM slot under its existing lock."""
    if create and shared:
        raise TaskGraphError("shared reads cannot initialize a PM slot")
    validate_task_source({}, root=root)
    checked_text(pm_id, "pm-id", 256)
    if any(ch.isspace() for ch in pm_id):
        raise TaskGraphError("pm-id must be a stable identifier without whitespace")
    key = records.digest(pm_id.encode("utf-8"))
    file = project_pool(root) / key / "index.json"
    scope = index_scope(root, key)
    with ExitStack() as stack:
        try:
            stack.enter_context(state_directory(file.parent, create=False))
        except FileNotFoundError:
            empty = {**scope, "records": {}}
            if not create:
                yield file, empty
                return
            pools = stack.enter_context(state_directory(file.parent.parent, create=True))
            new_slot = _initialize_index(root, file, pools, empty)
            stack.enter_context(state_directory(file.parent, create=False))
        else:
            new_slot = False
        stack.enter_context(pm_pool_lock(file.parent, blocking=new_slot, deadline=lock_deadline, shared=shared))
        from lib.harness.dispatch import resource_ledger
        resource_ledger.recover_slot(root, file.parent, shared=shared)
        yield file, _required_index(file, scope)


@contextmanager
def batch_report_storage(root: Path, pm_id: str, request_id: str, *, lock_deadline: float | None = None):
    """Read the request's private report sidecar under the existing PM lock."""
    from lib.harness.settlement.batch_reporting import BatchReport, ReportScope

    checked_text(request_id, "request-id", 256)
    with locked_index(root, pm_id, create=False, lock_deadline=lock_deadline) as (index_file, index):
        identity = records.digest(json.dumps([index["project"], index["project_node"]]).encode("utf-8"))
        scope = ReportScope(identity, index["pm"], request_id)
        key = records.digest(request_id.encode("utf-8"))
        file = index_file.with_name(f"batch-reports-{key}.json")
        # 汇报只使用已加锁的持久槽；空池观察不会分配汇报位置。
        slot_exists = index_file.parent.is_dir()
        body = read_private_bytes(file) if slot_exists else None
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
        yield file if slot_exists else None, index["records"], scope, reports


def inventories(root: Path, *, issues: list | None = None, pm_key: str | None = None):
    """Read the atomically published indexes for this physical project."""
    project = project_pool(root)
    with ExitStack() as stack:
        try:
            pools = stack.enter_context(state_directory(project, create=False))
        except FileNotFoundError:
            return
        except (ValueError, OSError) as exc:
            if issues is None:
                raise
            issues.append({"record": str(project), "reason": "unreadable_pool_index",
                           "diagnostic": str(exc), "next_action": "verify_registered_scope"})
            return
        for key in sorted(os.listdir(pools)):
            if key == ".admission" or (pm_key is not None and key != pm_key):
                continue
            file = project / key / "index.json"
            try:
                if not PM_SLOT_RE.fullmatch(key):
                    raise TaskGraphError("invalid task pool slot")
                with records._scratch_directory(key, parent=pools) as slot:
                    require_private_directory(slot)
                    data = _required_index(file, index_scope(root, key))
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
                    raise SharedRequestScratch("scratch request ownership overlaps another PM pool")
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
