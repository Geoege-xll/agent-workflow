"""PM 持久登记索引的锁定事务与项目清单。"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import re
import tempfile
import time
import unicodedata

from lib.harness.dispatch import admission_cli as dispatch
from lib.harness.dispatch.state_contract import INDEX_VERSION
from lib.harness.task_graph import shared_solution_records as solutions
from lib.harness.task_graph import records
from lib.harness.dispatch.pool_records import record_directories
from lib.harness.dispatch.pool_storage import (
    node_identity, pm_pool_lock, project_pool, read_private_bytes,
    require_private_directory, save_json, state_directory, sync_directory,
)
from lib.hosts.dispatch_contract import NATIVE_CREATION_HOSTS
from lib.hosts.factory import packaged_host
from lib.runtime.platform_fs import DirectoryLockBusy, directory_lock
from lib.harness.task_graph.model import TaskGraphError
from lib.harness.task_graph.fields import safe_relative_path
from lib.runtime.task_sources import validate_task_source


MAX_RECORDS = 128  # 与跨请求准入的单次显式记录清单上限一致。
PM_SLOT_RE = re.compile(r"[0-9a-f]{64}\Z")
DELIVERY_LOCK_SECONDS = 2.0


class PMIndexBusy(BlockingIOError):
    """仅在进入 PM 槽锁之前遇到争用，不能据此推断领取或签收状态。"""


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
    return {"schema_version": INDEX_VERSION, "project": str(root), "project_node": node_identity(root), "pm": key}


def _decode_index(body: bytes, scope: dict, *, selected=None) -> dict:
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
    if selected is not None:
        data["records"] = {path: data["records"][path] for path in selected if path in data["records"]}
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
            fields = {"request", "role", "alias", "module", "type", "level", "root", "node"}
            if isinstance(member, dict) and "qa_batch_parent" in member:
                parent = member["qa_batch_parent"]
                reviewer = entry["members"].get(parent) if isinstance(parent, str) else None
                if (member.get("type") != "qa" or not isinstance(reviewer, dict)
                        or reviewer.get("type") != "qa" or "qa_batch_parent" in reviewer
                        or member.get("request") != reviewer.get("request")):
                    raise TaskGraphError("invalid registered batch Reviewer parent")
                fields.add("qa_batch_parent")
            dispatch._object(member, fields,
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
    with (directory_lock(pool_dir.parent, "runtime-upgrade", shared=True),
          directory_lock(root, "project-task-pool-inventory"),
          directory_lock(pool_dir, "pm-task-pool-init", blocking=True)):
        from lib.harness.dispatch import resource_ledger
        resource_ledger.initialize(root)
        try:
            os.stat(file.parent.name, dir_fd=pools, follow_symlinks=False)
        except FileNotFoundError:
            # 项目扫描只跳过 .admission，临时索引必须在该私有目录内完成，
            # 以免并发读取看到半成品，也无需授权全局 staging。
            staging = pool_dir / ".admission"
            with state_directory(staging, create=False):
                with tempfile.TemporaryDirectory(prefix="pool-", dir=staging) as staged:
                    save_json(Path(staged) / file.name, data)
                    sync_directory(Path(staged))
                    os.rename(staged, file.parent.name, dst_dir_fd=pools)
                    os.fsync(pools)
            return True
    return False


@contextmanager
def upgrade_index(root, key, paths):
    """共享锁内只解码本次在办登记。不得借用带自动恢复的写入口。"""
    if not PM_SLOT_RE.fullmatch(key):
        raise TaskGraphError("invalid registered PM slot")
    slot = project_pool(root) / key
    with state_directory(slot, create=False), pm_pool_lock(slot, shared=True):
        file = slot / "index.json"
        raw = read_private_bytes(file)
        if raw is None:
            raise MissingPoolIndex("missing task pool index for active registration")
        data = _decode_index(raw, index_scope(root, key), selected=paths)
        if paths != data["records"].keys():
            raise MissingPoolIndex("missing registered original in current PM index")
        yield file, data


def _required_index(file: Path, scope: dict, *, unregistered=None) -> dict:
    body = read_private_bytes(file)
    from lib.harness.dispatch import resource_ledger
    try:
        if body is None:
            raise MissingPoolIndex(f"missing task pool index in existing PM slot; restore {file}")
        data = _decode_index(body, scope)
    except (ValueError, TypeError, KeyError, RecursionError):
        # 仅在全部原件已退出且坏索引恰为授权隔离时保存的字节时，才能继续使用本槽。
        # 隔离后索引再发生破坏、仍有登记或未提交操作，都不能推断为空。
        with resource_ledger.connect(Path(scope["project"])) as conn:
            if (conn.execute("SELECT 1 FROM registrations WHERE owner=? AND disposition='registered'",
                             (scope["pm"],)).fetchone() or conn.execute("SELECT 1 FROM pending").fetchone()):
                raise
            sha = records.digest(body) if body is not None else None
            latest = conn.execute("SELECT path FROM events WHERE action='isolate' AND owner=? ORDER BY seq DESC",
                                  (scope["pm"],)).fetchone()
            detail = latest and resource_ledger.isolated(conn, latest["path"])
            if (not detail or detail["index_sha"] != sha or body is not None
                    and read_private_bytes(file.with_name("recovery-index-" + sha + ".json")) != body):
                raise
            data = {**scope, "records": {}}
    resource_ledger.assignments(Path(scope["project"]), data, unregistered=unregistered)
    return data


def publication_index(root: Path, original: Path, requests) -> dict | None:
    """原件发布已有目录锁。按物理定位和账本归属读一份原子索引，避免反向获取 PM 锁。"""
    from lib.harness.dispatch import pool_records, resource_ledger

    if not resource_ledger.available(root):
        return None
    if pool_records.original_locator(original, root=root) != original:
        raise TaskGraphError("use the registered original spelling for publication")
    if pool_records.record_storage(original, root=root) == original and os.path.lexists(original):
        resource_ledger.require_canonical(original)
    key = resource_ledger.publication_owner(root, str(original), requests)
    if key is None:
        return None
    if not PM_SLOT_RE.fullmatch(key):
        raise TaskGraphError("invalid registered PM slot")
    slot = project_pool(root) / key
    with state_directory(slot, create=False):
        index = _required_index(slot / "index.json", index_scope(root, key))
    entry = require_entry(index["records"], str(original))
    pool_records.verify_persisted_entry(root, str(original), entry)
    return index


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
                 shared: bool = False, unregistered=None):
    """Read or initialize the single durable PM slot under its existing lock."""
    if create and shared:
        raise TaskGraphError("shared reads cannot initialize a PM slot")
    if unregistered is not None and not shared:
        raise TaskGraphError("partial registration diagnostics require a shared read")
    validate_task_source({}, root=root)
    checked_text(pm_id, "pm-id", 256)
    if any(ch.isspace() for ch in pm_id):
        raise TaskGraphError("pm-id must be a stable identifier without whitespace")
    # 领取、恢复、签收及 QA 共用此入口。在创建任何槽位或恢复事务前，
    # 核对 PM 属于物理包的宿主，不能用另一端的身份访问本端账本。
    host = packaged_host()
    if host in NATIVE_CREATION_HOSTS:
        from lib.harness.settlement.closeout import closeout_host

        closeout_host(pm_id, host)
    key = records.digest(pm_id.encode("utf-8"))
    with _locked_slot(root, key, create=create, lock_deadline=lock_deadline, shared=shared,
                      unregistered=unregistered) as locked:
        yield locked


@contextmanager
def _locked_slot(root, key, *, create=False, lock_deadline=None, shared=False, unregistered=None):
    """维护入口只能用账本中已核实的物理键。键只定位存储，不代表原 PM 授权。"""
    if not PM_SLOT_RE.fullmatch(key) or create and shared:
        raise TaskGraphError("invalid project pool slot")
    file = project_pool(root) / key / "index.json"
    scope = index_scope(root, key)
    from lib.harness.dispatch import resource_ledger
    with ExitStack() as stack:
        try:
            stack.enter_context(state_directory(file.parent, create=False))
        except FileNotFoundError:
            if resource_ledger.registered_owners(root, key):
                raise MissingPoolIndex(f"missing task pool index for registered PM; restore {file}")
            empty = {**scope, "records": {}}
            if not create:
                yield file, empty
                return
            pools = stack.enter_context(state_directory(file.parent.parent, create=True))
            new_slot = _initialize_index(root, file, pools, empty)
            stack.enter_context(state_directory(file.parent, create=False))
        else:
            new_slot = False
        # 只标记原 PM 槽 flock 的争用。索引、账本、其他目录锁或业务操作的失败不能
        # 据此重放；其它调用方仍可按 BlockingIOError 处理既有的非阻塞操作。
        try:
            stack.enter_context(pm_pool_lock(file.parent, blocking=new_slot, deadline=lock_deadline, shared=shared))
        except DirectoryLockBusy as exc:
            raise PMIndexBusy(*exc.args) from exc
        resource_ledger.recover_slot(root, file.parent, shared=shared)
        yield file, _required_index(file, scope, unregistered=unregistered)


def delivery_index(root: Path, pm_id: str, *, shared: bool, deadline: float | None = None):
    """在单调时限内取得既有登记锁。共享查询不恢复未完成的写入，超时抛出 PMIndexBusy。"""
    return locked_index(root, pm_id, create=False, shared=shared,
                        lock_deadline=time.monotonic() + DELIVERY_LOCK_SECONDS if deadline is None else deadline)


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
    from lib.harness.dispatch import resource_ledger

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
        for key in sorted(set(os.listdir(pools)) | resource_ledger.registered_owners(root, pm_key)):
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


def _peer_topics(root, task, budget):
    """只接受登记的受管主题。不得从目标、会话、报告或命令文本中猜路径。"""
    from lib.documents.plan_documents import parse_plan
    from lib.documents.safe_documents import snapshot
    from lib.documents.validate_project_docs import project_docs_layout
    from lib.harness.qa.projection import projection_kind

    access = task.get("controlled_document_access", {})
    adapter = access.get("adapter")
    if adapter not in ("project.yaml", ".awf/project.yaml") or not budget:
        return
    try:
        _, docs = project_docs_layout(root, Path(adapter))
    except (ValueError, OSError):
        return
    candidates = task.get("controlled_document_projection", {}).get("affected_features", [])
    for name in (*candidates, *(entry["path"] for entry in access.get("documents", []) if entry["mode"] != "skip")):
        if not budget:
            break
        if (len(name) > 160 or not re.fullmatch(r"(?:[\w-][\w.-]*/)+[\w-][\w.-]*\.md", name)
                or projection_kind(name, docs) != "plan"):
            continue
        budget.pop()
        try:
            body, _ = snapshot(root / name)
            parse_plan(body.decode(), name, required=True, selected=True)
        except (ValueError, OSError, RecursionError):
            continue
        yield name


def _peer_rows(root, owner, snapshots, budget):
    """仅投影登记事实。不同请求的审批、文档决定和失败不能相互抵消。"""
    from lib.harness.dispatch.continuation import active
    from lib.harness.qa import projection
    from lib.harness.task_graph.request_scope import request_scopes

    rows = {}
    for snap in snapshots:
        groups = {request: [] for request in request_scopes(snap.source)}
        for task in snap.tasks:
            groups.setdefault(task["request_id"], []).append(task)
        for request, tasks in groups.items():
            row = rows.setdefault(request, dict(
                pm=owner[:12], request=records.digest(request.encode())[:12], tasks=0, active=0,
                requirements_confirmed=False, topics=[], revisions=0, revisions_acknowledged=0,
                qa_failed=0, rework=0, documents_assessed=0, documents_required=0,
                documents_pending=0, projection_records=0))
            projected = set()
            for task in tasks:
                if task["task_type"] == "qa" and task.get("qa_projection"):
                    projection.validate_shape(task)
                    projected.update(doc["path"] for doc in task["qa_projection"]["documents"])
            row["projection_records"] += len(projected)
            for task in tasks:
                row["tasks"] += 1
                row["active"] += int(active(task))
                if "requirements_approved" in task.get("gates", ()):
                    if "requirements_approved" in snap.source.get("approved_gates", ()):
                        row["requirements_confirmed"] = True
                        for name in _peer_topics(root, task, budget):
                            if name not in row["topics"]:
                                row["topics"].append(name)
                row["revisions"] += task.get("task_revision", 0)
                row["revisions_acknowledged"] += int(bool(task.get("revision_ack"))) + sum(
                    bool(item.get("ack")) for item in task.get("revision_history", ()))
                if task["task_type"] == "qa":
                    row["qa_failed"] += int(task["state"] == "FAILED")
                if task["task_type"] != "writer":
                    continue
                if task.get("revision_source", "").startswith("QA rework evidence: ") and not task.get("revision_result"):
                    row["rework"] += 1
                if task["workflow_level"] != "Full":
                    continue
                decision = task.get("controlled_document_projection")
                if decision is None:
                    row["documents_pending"] += 1
                    continue
                from lib.harness.dispatch import document_projection
                adapter = task.get("controlled_document_access", {}).get("adapter")
                names = document_projection.paths(root, adapter, decision)
                row["documents_assessed"] += 1
                row["documents_required"] += int(bool(names))
                row["documents_pending"] += int(not names.issubset(projected))
    return list(rows.values())


def peer_summary(root: Path, current: str) -> dict:
    """按账本定位有限数量的原件。只读原件及身份，不展开报告、凭据、文档和宿主日志。"""
    from lib.harness.dispatch import pool_records, resource_ledger

    result = dict(status="observed", read_only=True, next_action="return_to_original_pm",
                  requests=[], truncated=False)
    limit = 16
    budget = list(range(limit))
    try:
        if not resource_ledger.available(root):
            return result
        # 仅使用此物理项目的有效登记。原件摘要和 owner 同一代读取，不枚举历史和其他项目。
        with resource_ledger.connect(root, preflight=True) as conn:
            registrations = conn.execute("""
                SELECT owner,path,sha FROM registrations
                WHERE owner<>? AND disposition='registered'
                ORDER BY settled,owner,path LIMIT ?""", (current, limit + 1)).fetchall()
            if conn.execute("SELECT 1 FROM pending LIMIT 1").fetchone():
                result["status"] = "partial"
            result["truncated"] = len(registrations) > limit
            owners = {}
            for owner, path, sha in registrations[:limit]:
                if not PM_SLOT_RE.fullmatch(owner) or conn.execute(
                        "SELECT 1 FROM pending WHERE path=?", (path,)).fetchone():
                    result["status"] = "partial"
                    continue
                owners.setdefault(owner, {})[path] = sha
            for owner, selected in owners.items():
                try:
                    slot = project_pool(root) / owner
                    with state_directory(slot, create=False):
                        body = read_private_bytes(slot / "index.json")
                        if body is None:
                            raise MissingPoolIndex("missing peer index")
                        index = _decode_index(body, index_scope(root, owner), selected=selected)
                    entries = index["records"]
                    if entries.keys() != selected.keys():
                        result["status"] = "partial"
                    snapshots, errors = pool_records.read_snapshots(root, entries, validate_ready=False)
                    if errors:
                        result["status"] = "partial"
                    verified = []
                    for snap in snapshots:
                        if snap.descriptor["sha256"] != selected[snap.descriptor["path"]]:
                            result["status"] = "partial"
                            continue
                        resource_ledger.check_projection(conn, root, snap)
                        verified.append(snap)
                    result["requests"].extend(_peer_rows(root, owner, verified, budget))
                except (ValueError, OSError, RecursionError, KeyError, TypeError):
                    result["status"] = "partial"
            if len(result["requests"]) > limit:
                result["truncated"] = True
                del result["requests"][limit:]
    except (ValueError, OSError, RecursionError, TypeError):
        result.update(status="unavailable", requests=[])
    return result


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
