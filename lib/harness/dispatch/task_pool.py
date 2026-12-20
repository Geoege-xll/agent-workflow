"""PM 私有任务池的登记、派发与收口。保留既有 helper 和原件访问入口。"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import secrets
import stat
import time

from lib.harness.dispatch import admission_cli as dispatch
from lib.harness.dispatch import execution_slots, native_reuse
from lib.harness.qa import document_policy
from lib.harness.task_graph import shared_solution_records as solutions
from lib.harness.task_graph import records, task_intent
from lib.harness.dispatch.continuation import active, check_binding as _check_agent_binding, validate_reference
from lib.harness.dispatch.admission import AdmissionDenied, select_candidates
from lib.harness.dispatch.pool_index import (
    MAX_RECORDS, MissingPoolIndex, SharedRequestScratch, _required_index, batch_report_storage, checked_text,
    execution_directory_registered,
    publication_index,
    index_scope as _index_scope, inventories as _inventories,
    locked_cleanup_inventory as _cleanup_inventory, locked_index as _index,
    registered_inventory as _registered_inventory, registered_name as _registered_name, registered_record_paths,
    require_entry as _require_entry, required_name as _required_name,
)
from lib.harness.dispatch.pool_records import (
    BUILD_VERIFICATION_PREFIX, Snapshot, check_binding as _check_binding, is_temporary_original as _temporary_original,
    preserve_original, preserve_receipts as _preserve_record_receipts, read_snapshots as _read_pool,
    record_directories as _record_directories, record_storage, require_registration_source, snapshot as _snapshot,
    snapshots_current, verify_persisted_entry as _verify_persisted_entry,
    occupancy_footprint, occupancy_rows,
)
from lib.harness.dispatch import resource_ledger
from lib.harness.dispatch.pool_storage import (
    STATE_HOME_ENV, admission_lock, is_storage_path,
    node_identity as _node, pm_pool_lock as _pm_pool_lock, project_pool as _project_pool,
    read_private_bytes as _private_body, require_private_directory as _private, save_json as _save,
    state_directory as _state_directory, state_home, sync_directory as _sync_directory,
    store_bytes as _store_bytes,
)
from lib.hosts.dispatch_contract import (
    CODEX_ACK, CODEX_PREPARATION_MARKER, DEFAULT_DISPATCH, NATIVE_CREATION_HOSTS, DispatchPolicy, codex_ack_required,
    reject_unexpected_marker,
)
from lib.hosts.handoff import HandoffPolicy, SYSTEM_HANDOFF
from lib.runtime.platform_fs import directory_lock
from lib.runtime.safe_text import read_file
from lib.harness.task_graph.fields import paths_overlap
from lib.harness.task_graph.request_scope import check_record_scopes, request_scopes
from lib.harness.task_graph.model import VALID_TASK_TYPES, TaskGraphError, delivery_complete


def preserve_receipts(root: Path, original: Path, after: dict, before: dict | None = None) -> None:
    from lib.harness.dispatch.qa_settlement import FULL_FAIL_FIELD, preserve_full_failures

    if FULL_FAIL_FIELD in after or before is not None and FULL_FAIL_FIELD in before:
        preserve_full_failures(root, original, before, after)
    _preserve_record_receipts(root, original, after, before)


def published_record_path(path: Path, *, root: Path | None) -> Path:
    """固定协作发布目的地，阻止旧定位或持久槽被当作新的任意输出。"""
    if is_storage_path(path):
        raise TaskGraphError("publish the registered original using its logical record locator")
    stored = record_storage(path, root=root)
    if stored == path and root is not None and _temporary_original(root, path):
        publication_index(root, path, ())
    return stored


def _read_prebind_pin(pin, path):
    info = pin.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise TaskGraphError("unsafe pre-bind ownership pin")
    saved = records.decode(_private_body(pin))
    if (not isinstance(saved, dict) or set(saved) != {"path", "metadata", "sha256"}
            or not isinstance(saved["metadata"], list) or len(saved["metadata"]) != len(records._scratch_metadata(info))
            or not all(type(number) is int for number in saved["metadata"])
            or saved["path"] != str(path)):
        raise TaskGraphError("pre-bind ownership changed")
    dispatch._sha(saved["sha256"])
    return saved


def write_observation_receipt(root: Path, pm_id: str, request_id: str, destination: str,
                              body: bytes, *, handoff: HandoffPolicy, lock_deadline: float | None = None) -> None:
    """仅为当前 PM 独占登记的请求写入新的观察回执。归属或定位不明确时拒绝发布。"""
    root = dispatch._project_directory(str(root))
    # 沿用登记与归档的锁顺序，把同项目各 PM 的归属核对和回执发布放在同一屏障内。
    # 只依赖已校验索引中的成员，原件缺失时仍可在同一请求槽保全完整诊断。
    # 验证完成后只在发布前等待。两把锁共用调用方的截止时刻，不重跑验证或重放写入。
    with (_index(root, pm_id, create=False, lock_deadline=lock_deadline) as (index, current),
          directory_lock(root, "project-task-pool-inventory", deadline=lock_deadline)):
        if not any(member["request"] == request_id for entry in current["records"].values()
                   for member in entry["members"].values()):
            raise TaskGraphError("observation receipt requires a request registered in this project and PM pool")
        registered = _registered_inventory(root, exclusive_request=(request_id, current["pm"]))
        path = Path(destination)
        pin = None
        if re.fullmatch(r"xyh_[0-9a-f]{32}-pre-bind\.json", path.name):
            from lib.harness.dispatch.host_events import _dispatch_marker
            # view 也通过本入口写正式回执。只有原领取对应的未绑定任务包可标为临时。
            pack = records.decode(body)
            task = pack.get("task") if isinstance(pack, dict) else None
            if (isinstance(task, dict) and task.get("task_type") in VALID_TASK_TYPES
                    and task.get("request_id") == request_id and not task.get("agent_ref")):
                for entry in current["records"].values():
                    claim = entry.get("claims", {}).get(task["id"])
                    if (claim and claim["target"]["request_id"] == request_id
                            and _dispatch_marker(root, pm_id, claim, task) + "-pre-bind.json" == path.name):
                        pin = index.with_name(path.name)
                        if os.path.lexists(pin):
                            # 恢复仅重建原领取的同字节投影。沿用排他发布，已存在的文件
                            # 仍交由原调用者核对，绝不把替换节点重新认领为可清理文件。
                            saved = _read_prebind_pin(pin, path)
                            if saved["sha256"] != records.digest(body):
                                raise TaskGraphError("pre-bind projection differs from the original claim")
                        break
        metadata = records.write_scratch_receipt(root, request_id, destination, body, handoff=handoff,
                                                 registered_paths=registered)
        if pin is not None:
            # 仅保存本次排他创建的文件身份。签名、凭据与正式交付包均不进入这份一次性定位。
            _save(pin, {"path": destination, "metadata": metadata, "sha256": records.digest(body)})


def require_registered_scratch_keeps(target: Path, keep: tuple[str, ...], originals) -> None:
    """物理身份比对补足 macOS 等文件系统上的原件路径别名保护。"""
    from lib.harness.settlement.closeout import relative_under

    try:
        target.stat()
    except FileNotFoundError:
        return
    kept = {target / relative for relative in keep}
    for original in originals:
        relative = relative_under(original, target)
        if relative is None:
            continue
        if target / relative in kept:
            continue
        try:
            info = original.stat()
        except FileNotFoundError:
            # 缺失原件也仍然依赖已登记的父目录身份，由原 PM 先恢复。
            info = None
        if info is not None and info.st_nlink == 1:
            for preserved in kept:
                try:
                    if os.path.samestat(info, preserved.stat()):
                        break
                except FileNotFoundError:
                    continue
            else:
                raise TaskGraphError("scratch cleanup requires --keep for every registered task original in this request")
        else:
            raise TaskGraphError("scratch cleanup requires --keep for every registered task original in this request")


@dataclass(frozen=True)
class RegisteredTask:
    """一次只读查询从已核对原件提取的任务及其登记执行根。"""

    record: str
    execution_root: Path
    task: dict


def _footprint_bound(root, entry):
    if not entry["footprint"]["bounded"]:
        return False
    try:
        for member in entry["members"].values():
            execution = dispatch.physical_name(Path(member["root"]), directory=True)
            if _node(execution) != member["node"]:
                return False
        # 执行根换节点、资源路径出现链接时不能再根据历史文字推断真实冲突边界。
        for task_id, member in entry["members"].items():
            for owned in entry["footprint"]["members"][task_id]["paths"]:
                dispatch._resource_identity(Path(member["root"]) / owned, {})
        for owned in entry["footprint"]["external_paths"]:
            dispatch._resource_identity(root / owned, {})
    except (ValueError, OSError):
        return False
    return True


def _pool_recovery_rows(root, data, *, loaded=None):
    snapshots, errors = _resume_originals(root, data["records"]) if loaded is None else loaded
    by_path = {snap.descriptor["path"]: snap for snap in snapshots}
    by_error = {row["record"]: row["error"] for row in errors}
    for path, entry in sorted(data["records"].items()):
        row = {"pm": data["pm"], "record": path}
        snap = by_path.get(path)
        footprint = entry["footprint"]
        row["tasks"] = occupancy_rows(path, entry, snap)
        if snap is not None:
            if scopes := request_scopes(snap.source):
                row["declared_requests"] = sorted(scopes)
            current = occupancy_footprint(snap)
            row.update(status="readable", sha256=snap.descriptor["sha256"],
                       occupancy_scope="bounded",
                       external_paths=current["external_paths"], external_locks=current["external_locks"])
            row["standards"] = {"status": "verified",
                                "leaves": [{"path": leaf["path"], "sha256": leaf["content_fingerprint"]}
                                           for leaf in (snap.source.get("standards_contract") or {}).get("leaves", [])]}
            index_file = _project_pool(root) / data["pm"] / "index.json"
            retained = {item["target"]["task_id"]: item for item in
                        _codex_retained_sources(index_file, data["records"], [snap])}
            for task, item in zip(snap.tasks, row["tasks"], strict=True):
                if not active(task):
                    continue
                claim = entry.get("claims", {}).get(task["id"])
                item["claim_status"] = (
                    "verified" if claim is not None and claim["previous_sha256"] == task.get("claim_basis_sha256")
                    else "missing" if claim is None else "mismatch")
                if claim is not None:
                    item["claim_sha256"] = claim["previous_sha256"]
                source = retained.get(task["id"], {}).get("source")
                item["source_status"] = "unknown"
                if source is not None:
                    item["source"] = source
                    try:
                        from lib.harness.dispatch import source_identity

                        historical = source_identity.historical(Path(__file__).resolve().parents[3],
                                                               source["root"], "codex", source["manifest_sha256"])
                        item["source_status"] = "proof_verified" if historical else "manifest_verified"
                    except (ValueError, OSError, KeyError, TypeError):
                        item["source_status"] = "unavailable"
        else:
            row["diagnostic"] = by_error[path]
            row["next_action"] = "inspect_original"
            row["standards"] = {"status": "unreadable"}
            row["sha256"] = footprint["sha256"]
            if entry["kind"] == "graph":
                # A settled footprint proves zero occupancy, but cannot identify taskless declarations.
                row["request_scope_unknown"] = True
            if footprint["settled"]:
                row.update(status="settled_unreadable", occupancy_scope="none")
            else:
                bounded = _footprint_bound(root, entry)
                row.update(status="occupancy_unknown", occupancy_scope="bounded" if bounded else "unbounded")
                if bounded:
                    row.update(external_paths=footprint["external_paths"], external_locks=footprint["external_locks"])
        yield row


def recovery_diagnostics(root: Path, pm_id: str | None = None) -> dict:
    """只读核对权威登记，不创建、迁移或更新任何 PM 槽。

    坏槽具名保留阻断，同时继续展示其他可读 PM。返回 PM 字段为槽摘要，
    不返回原生会话正文。
    """
    root = dispatch._project_directory(str(root))
    key = None if pm_id is None else records.digest(checked_text(pm_id, "pm-id", 256).encode("utf-8"))
    blockers, historical_errors, rows, intake = [], [], [], []
    for data in _inventories(root, issues=blockers, pm_key=key):
        intake.extend({"pm": data["pm"], **row} for row in data.get("intake", {}).values())
        for row in _pool_recovery_rows(root, data):
            rows.append(row)
            status = row["status"]
            if status in {"occupancy_unknown", "settled_unreadable"}:
                diagnostic = {field: row[field] for field in
                              ("pm", "record", "diagnostic", "next_action", "occupancy_scope")}
                diagnostic["reason"] = status
                (historical_errors if status == "settled_unreadable" else blockers).append(diagnostic)
    return {"schema_version": 1, "records": rows, "blockers": blockers, "historical_errors": historical_errors,
            "intake": intake}


def _intake_identity(pm_id, message):
    from lib.harness.settlement.closeout import closeout_host

    host, _ = closeout_host(pm_id)
    checked_text(message, "native message reference", 512)
    return host, records.digest(json.dumps([host, message], ensure_ascii=False).encode("utf-8"))


def _existing_intake(root, key, target, disposition):
    """同一项目各 PM 共享消息身份；同一消息不得关联另一处置。"""
    previous = resource_ledger.intake(root, key)
    if previous is None:
        return None
    if previous["target"] != target or previous["disposition"] != disposition:
        raise TaskGraphError("native message already has a different recorded disposition")
    return previous


def _intake_row(host, message, disposition, target, expected, revision):
    return {"host": host, "message": message, "disposition": disposition, "target": target,
            "record_sha256": expected, "revision": revision}


def _append_intake(data, key, row):
    from lib.harness.dispatch.pool_index import _validate_intake

    _validate_intake(key, row)
    intake = data.setdefault("intake", {})
    if len(intake) >= 4096:
        raise TaskGraphError("native-message disposition inventory reached its safe limit")
    intake[key] = row


def record_intake(root, pm_id, target, expected, *, message, disposition):
    """将 PM 已明确处置的原生消息追加关联至现有原件。

    不根据消息正文推导授权，不领取名额、不修订合同。若原件已发布但处置
    回执中断，可从同一登记/修订恢复；已登记消息重复消费不会回滚任务。
    """
    host, key = _intake_identity(pm_id, message)
    if disposition not in {"register", "revise", "status"}:
        raise TaskGraphError("native-message disposition must identify existing registration, revision or status")
    expected = dispatch._sha(expected)
    with _index(root, pm_id, create=False) as (file, data), admission_lock(root):
        previous = _existing_intake(root, key, target, disposition)
        if previous is not None:
            return {"status": "replayed", "disposition": previous}
        entry = _require_entry(data["records"], target["record"])
        _verify_persisted_entry(root, target["record"], entry)
        snap = _snapshot(root, target["record"], expected)
        _check_binding(entry, snap)
        task = _selected_task(snap, target)
        revision = task.get("task_revision")
        if disposition == "revise":
            history = [item for item in task.get("revision_history", []) if item["source"] == message]
            explicit = [item["revision"] for item in history if item.get("change_sha256")]
            if task.get("revision_source") == message and task.get("revision_change_sha256"):
                explicit.append(revision)
            matches = explicit or (([revision] if task.get("revision_source") == message else []) +
                                   [item["revision"] for item in history])
            if len(matches) != 1 or matches[0] is None:
                raise TaskGraphError("revision disposition requires the same original message source in the task")
            revision = matches[0]
        row = _intake_row(host, message, disposition, target, expected, revision)
        # 在原件的发布锁内冻结本次观察的精确版本。
        with records._publication_lock(record_storage(Path(target["record"]), root=root)):
            if records.digest(records.read_record(Path(target["record"]), root=root)) != expected:
                raise TaskGraphError("intake original changed; review the current task disposition")
            _append_intake(data, key, row)
            resource_ledger.record_intake(root, file, data, key, row, lambda: _save(file, data))
        return {"status": "recorded", "disposition": row}


def _foreign_conflicts(root, pm_key, task, snap):
    resource_ledger.check(root, pm_key, task, snap)


def _bounded_projection(root, data, snapshots, errors, capacity, *, executions=None, target=None):
    """在已验证快照之外，只为坏原件增加保守占用，不产生新候选。"""
    from lib.harness.dispatch.admission import RecordView

    if not errors:
        if target is not None:
            _, checked, _ = dispatch._load(_manifest(root, snapshots, capacity))
            result = select_candidates(checked, capacity, executions=executions, target=target, include_reservations=True)
            dispatch._recheck(checked)
            return result
        return (dispatch.admission("view", _manifest(root, snapshots, capacity), executions=executions)
                if snapshots else select_candidates((), capacity))
    if snapshots:
        _, checked, _ = dispatch._load(_manifest(root, snapshots, capacity))
    else:
        checked = ()
    scope, reserves, modes = dispatch._git_identity(root, required=False), [], {}
    for row in _pool_recovery_rows(root, data, loaded=(snapshots, errors)):
        if row.get("request_scope_unknown"):
            return None
        if row["status"] != "occupancy_unknown":
            continue
        if row["occupancy_scope"] != "bounded":
            return None
        tasks, resources = [], {}
        for item in row["tasks"]:
            identifier = item["task_id"]
            # 未知不证明原任务已运行；保守预留可能占用的资源与容量，
            # 投影条目自身绝不获得候选资格。
            tasks.append({"id": identifier, "request_id": item["request_id"], "task_type": item["task_type"],
                          "state": "RUNNING", "owned_paths": item["owned_paths"],
                          "semantic_locks": item["semantic_locks"]})
            resources[identifier] = tuple(dispatch._resource_identity(Path(item["execution_root"]) / path, modes)
                                          for path in item["owned_paths"])
        reserves.append(RecordView(path=row["record"], sha256=row["sha256"], project_root=str(root),
                                   tasks=tuple(tasks), eligible=frozenset(),
                                   semantic_scope=scope, resource_paths=resources,
                                   external_resources=tuple(dispatch._resource_identity(root / path, modes)
                                                            for path in row["external_paths"]),
                                   external_paths=tuple(row["external_paths"]),
                                   external_semantic_locks=tuple(row["external_locks"])))
    try:
        result = select_candidates((*checked, *reserves), capacity, executions=executions, target=target, include_reservations=True)
    except TaskGraphError:
        return None
    unknown_records = {item.path for item in reserves}
    # UNKNOWN 只进入容量/锁上界计算，不把虚拟 RUNNING 投影冒充原任务事实。
    result["waiting"] = [row for row in result["waiting"] if row["record"] not in unknown_records]
    if unknown_records:
        result["unknown_reserved_records"] = sorted(unknown_records)
        result["limitations"] += " Unknown originals reserve conservative capacity and resources; they have no inferred task state."
    dispatch._recheck(checked)
    return result


def _require_current_pm(root, pm_id):
    from lib.hosts.factory import packaged_host

    host = packaged_host()
    if host in NATIVE_CREATION_HOSTS and not current_native_pm(root, pm_id, host):
        raise TaskGraphError("operation requires the current native PM")


def current_sha(root, pm_id, path, request_id, task_id):
    """仅替首次登记或派发读取本次原件版本，身份、目标、批准和登记仍由原入口核对。"""
    _require_current_pm(root, pm_id)
    original = dispatch.record_locator(path, root=root)
    body = records.read_record(original, root=root)
    if request_id is not None or task_id is not None:
        tasks = dispatch.authoritative_tasks(records.decode(body))
        if not isinstance(tasks, list) or sum(
                isinstance(t, dict) and (t.get("request_id"), t.get("id")) == (request_id, task_id)
                for t in tasks) != 1:
            raise TaskGraphError("expected one task in the selected request")
    return records.digest(body)


@contextmanager
def registered_replan(root, pm_id, original, expected, *, preview):
    """持原 PM 锁核对同一登记和领取。预检只读，实际发布复用原图 CAS 与项目租约事务。"""
    from lib.harness.dispatch import task_delivery

    _require_current_pm(root, pm_id)
    path = str(dispatch.record_locator(str(original.absolute()), root=root))
    with _index(root, pm_id, create=False, shared=preview) as (file, data):
        entry = _require_entry(data["records"], path)
        _verify_persisted_entry(root, path, entry)
        snap = _snapshot(root, path, expected, validate_ready=False)
        _check_binding(entry, snap)
        resource_ledger.require_owner(root, data["pm"], snap)
        prior = {t["id"]: t for t in snap.tasks}
        reserved = {}
        frozen = {}

        def check(result, changes):
            for task in result["tasks"]:
                key = task["id"]
                if key not in changes:
                    continue
                old = prior[key]
                if not active(old):
                    continue
                request = old["request_id"]
                target = {"record": path, "request_id": request, "task_id": key}
                claim = _original_claim(data["records"], target, None, action="replan")
                if (claim["previous_sha256"] != old["claim_basis_sha256"]
                        or claim["prior_state"] != old["claim_prior_state"]):
                    raise TaskGraphError("replan requires the accepted original Writer claim")
                if host := old.get("native_creation_host"):
                    # 已归还的执行位先恢复再改约，避免修订使原恢复回执本身失效。
                    execution_slots.require_resumed(file, target, old["agent_ref"])
                    task_delivery.accepted_pack(root, pm_id, file, data, target, old, host)
                if task["owned_paths"] != old["owned_paths"]:
                    document_policy.check(root, data, path, snap.tasks, request, snap.source["standards_contract"])
                    _foreign_conflicts(root, data["pm"], task, snap)
                    reserved[key] = task["owned_paths"]
            if not reserved or preview:
                return
            # 先冻结扩大后的保守上界。异常退出且原件丢失时也不能用较小的旧范围放行竞争写者。
            for key, paths in reserved.items():
                frozen[key] = entry["footprint"]["members"][key]["paths"]
                entry["footprint"]["members"][key]["paths"] = paths
            _save(file, data)

        try:
            yield check
        except Exception:
            if frozen and records.digest(records.read_record(original, root=root)) == expected:
                for key, paths in frozen.items():
                    entry["footprint"]["members"][key]["paths"] = paths
                _save(file, data)
            raise


def register(root: Path, pm_id: str, path: str, expected: str, title: str | None, *,
             dispatch_target: dict | None = None, dispatch_role=None, policy: DispatchPolicy = DEFAULT_DISPATCH,
             message: str | None = None, intake_target: dict | None = None,
             preview_mount: bool = False, confirm_mount: str | None = None) -> dict:
    review = preview_mount or confirm_mount is not None
    if review and (dispatch_target is not None or message is not None or title is not None
                   or preview_mount and confirm_mount is not None):
        raise TaskGraphError("review the legacy mount separately from other registration options")
    if dispatch_target:
        policy.check_pool_claim()
    if title is not None:
        checked_text(title, "title", 120)
    if (message is None) != (intake_target is None):
        raise TaskGraphError("register intake requires an explicit native message and original task target")
    if message is not None:
        dispatch._sha(expected)
        if not isinstance(path, str) or not Path(path).is_absolute() or str(Path(path)) != path or ".." in Path(path).parts:
            raise TaskGraphError("record must have a canonical absolute path")
        intake_target = {**intake_target, "record": path}
        host, intake_key = _intake_identity(pm_id, message)
        previous_intake = _existing_intake(root, intake_key, intake_target, "register")
        if previous_intake is not None:
            return {"status": "replayed", "record": path, "sha256": previous_intake["record_sha256"],
                    "disposition": previous_intake}
    path = str(dispatch.record_locator(path, root=root))
    snap = _snapshot(root, path, expected)
    if intake_target is not None:
        intake_task = _selected_task(snap, intake_target)
        # 消息与新任务关联前先核对已登记的跨 PM 归属。登记只恢复委托，
        # 不把该消息当作领取授权或自动提升门禁。
        _foreign_conflicts(root, records.digest(pm_id.encode("utf-8")), intake_task, snap)
    if dispatch_target is not None:
        # 快捷派发只为已取得所需批准的实际目标登记。登记已有记录以供恢复的
        # 入口仍允许待决状态；此处只验证任务归属及本记录批准，准入归完整池负责。
        task = next((item for item in snap.tasks if (item["id"], item["request_id"])
                     == (dispatch_target["task_id"], dispatch_target["request_id"])), None)
        if task is None:
            raise TaskGraphError("dispatch target is not in the selected record")
        if dispatch_role is not None and task["role"] != dispatch_role:
            raise TaskGraphError("selected native role must match the original task")
        # Light 单包可以只提供方案正文。其方案门由原校验器算出，原 JSON 中
        # 未手写门名时也必须核实对应批准，不能先把待决设计登记成可派发委托。
        required = set(task.get("gates", [])) | set(solutions.decision_keys(task).values())
        if required - snap.approved_gates:
            raise TaskGraphError("dispatch target requires current approvals before registration")
        # 已可发现的跨 PM 冲突，在分配当前槽或保全 scratch 原件之前即拒绝。
        _foreign_conflicts(root, records.digest(pm_id.encode("utf-8")), task, snap)
    with (_index(root, pm_id, create=not review) as (file, data),
          (admission_lock(root) if message is not None else nullcontext()),
          directory_lock(root, "project-task-pool-inventory")):
        if dispatch_target is not None:
            _foreign_conflicts(root, data["pm"], task, snap)
        elif message is None and (snap.binding["kind"] == "graph" or not all(_terminal(t) for t in snap.tasks)):
            _foreign_conflicts(root, data["pm"], None, snap)
        entries = data["records"]
        path = _registered_name(entries, path) or path
        intake = None
        if message is not None:
            intake_target = {**intake_target, "record": path}
            previous_intake = _existing_intake(root, intake_key, intake_target, "register")
            if previous_intake is not None:
                return {"status": "replayed", "record": path, "sha256": previous_intake["record_sha256"],
                        "disposition": previous_intake}
            _foreign_conflicts(root, data["pm"], intake_task, snap)
            intake = _intake_row(host, message, "register", intake_target, expected,
                                 intake_task.get("task_revision"))
        previous = entries.get(path)
        # 只读批次从本 PM 的已登记图派生；初始登记不能自报额外 QA。
        if not previous and any("qa_batch_parent" in task for task in snap.tasks):
            raise TaskGraphError("independent batches require the original registered request Reviewer")
        if previous is not None:
            _check_binding(previous, snap, extend=True)
        elif len(entries) >= MAX_RECORDS:
            raise TaskGraphError("task pool reached its record limit; archive terminal records first")
        entry = {**(previous or {}), **snap.binding, "title": title if title is not None else (previous or {}).get("title")}
        # 登记 CAS 与原件发布共用其父目录锁；旧观察在拿锁之前失效时，不发布登记。
        original = Path(path)
        locked_directories = _record_directories(root, (original,))
        with solutions._locked_directories(locked_directories):
            if records.digest(records.read_record(original, root=root)) != expected:
                raise TaskGraphError("record fingerprint changed during registration")
            require_registration_source(root, original)
            candidates = [] if review else None
            documents = document_policy.register(root, data, path, entry, previous, snap, mount_review=candidates)
            mount = None
            if review:
                from lib.harness.dispatch import project_recovery

                mount = project_recovery.review_mount(root, pm_id, data["pm"], snap, candidates, confirm_mount)
                if preview_mount:
                    return mount
            durable_directories = set()
            if _temporary_original(root, original):
                solutions.preserve_memberships(root, original, snap.tasks)
                preserve_receipts(root, original, snap.source)
                preserve_original(root, original, expected)
                entry["durable"] = True
                durable_directories = _record_directories(root, (original,)) - locked_directories
            # 保全以后协作写者会锁定新的权威目录。锁住它再核对字节，登记和占用
            # 边界才会引用同一份快照；中断或并发更新都不会提交陈旧边界。
            with solutions._locked_directories(durable_directories):
                if (durable_directories or mount) and records.digest(records.read_record(original, root=root)) != expected:
                    raise TaskGraphError("record fingerprint changed during registration")
                entry["footprint"] = occupancy_footprint(snap, settled=_settled_snapshot(root, pm_id, snap))
                if mount:
                    # 用户输入核验可能跨过文件变化。发布前只复核受影响请求，不用现状重建基线。
                    verified = []
                    document_policy.check(root, data, path, snap.tasks, mount["request_id"],
                                          snap.source["standards_contract"], entry=entry, mount_review=verified)
                    if verified != candidates:
                        raise TaskGraphError("mount changed before registration")
                if entries.get(path) != entry or intake is not None:
                    entries[path] = entry
                    if intake is not None:
                        _append_intake(data, intake_key, intake)
                    resource_ledger.register(root, data["pm"], snap, entry["footprint"]["settled"],
                                             index=file, data=data, write=lambda: _save(file, data),
                                             documents=documents, mount=mount,
                                             intake=(intake_key, intake) if intake is not None else None)
                elif mount:
                    # 没有扩员时不重写索引。只在同一账本事务内追加保护。
                    resource_ledger.register(root, data["pm"], snap, entry["footprint"]["settled"], mount=mount)
        result = {"status": "registered", "record": path, "sha256": expected, "task_count": len(snap.tasks)}
        if mount:
            result["mount_protection"] = mount["snapshot"]
        if intake is not None:
            result["disposition"] = intake
        if entry.get("durable"):
            result["storage_path"] = str(record_storage(Path(path), root=root))
        return result


def register_batch_reviewer(root, data, target, expected):
    """原 PM 已持池锁，仅追加刚由同一次冻结创建的只读节点。中断后可凭原 SHA 重新登记。"""
    path = target["record"]
    file = _project_pool(root) / data["pm"] / "index.json"
    with directory_lock(root, "project-task-pool-inventory"):
        snap = _snapshot(root, path, expected, validate_ready=False)
        previous = data["records"][path]
        _check_binding(previous, snap, extend=True)
        if (snap.binding["members"].keys() - previous["members"].keys() != {target["task_id"]}
                or not _selected_task(snap, target).get("qa_batch_parent")):
            raise TaskGraphError("registration requires one new independent batch Reviewer")
        entry = {**previous, **snap.binding, "footprint": occupancy_footprint(snap)}
        with solutions._locked_directories(_record_directories(root, (Path(path),))):
            if records.digest(records.read_record(Path(path), root=root)) != expected:
                raise TaskGraphError("original changed during batch registration")
            data["records"][path] = entry
            resource_ledger.register(root, data["pm"], snap, False, index=file, data=data,
                                     write=lambda: _save(file, data))


def _terminal(task: dict) -> bool:
    from lib.harness.qa.batches import completed
    # FAILED 是失败事实；仍有活跃工作/待停请求时绝不能解除登记。旧 Writer 的 QA
    # 是已移交，显式 QA 的 QA 却仍在审查，二者沿用原图 active 判定。
    return (not active(task) and (task["state"] in {"FAILED", "WITHDRAWN"}
            or completed(task) or delivery_complete(task["task_type"], task["state"])
            or task["task_type"] == "writer" and task["state"] == "QA"))


def _settled_snapshot(root, pm_id, snap):
    """仅在现有验收及原生终态证据核验通过后保存结算事实。"""
    from lib.harness.settlement.closeout import cleanup_blocker, request_tasks

    if snap.external_occupancy or not all(_terminal(task) for task in snap.tasks):
        return False
    identity = tuple(pm_id.split(":", 1))
    if len(identity) != 2:
        return False
    try:
        return all(cleanup_blocker(root, request_tasks([snap], request), identity, automatic=True) is None
                   for request in {task["request_id"] for task in snap.tasks})
    except (ValueError, OSError, KeyError, TypeError):
        return False


def _archive_peers(root: Path, entries: dict, target: Snapshot) -> list[Snapshot]:
    """终态副本可能仍是别的待派 Writer 的方案依据。只检查同请求显式登记的原件。

    比对当前正文所属的决定，也检查已有成员关系：目标可能已合法移除自己的决定，
    但另一个任务仍需在领取时提供该原件。全部相关成员终结后，仍可逐份解除索引。
    """
    path = Path(target.descriptor["path"])
    requests = {task["request_id"] for task in target.tasks}
    keys = {key for task in target.tasks for key in solutions.decision_keys(task)}
    peers = []
    for name, entry in entries.items():
        if name == str(path) or not any(member["request"] in requests for member in entry["members"].values()):
            continue
        snap = _snapshot(root, name)
        _check_binding(entry, snap)
        peers.append(snap)
        for task in snap.tasks:
            if _terminal(task):
                continue
            for key in solutions.decision_keys(task):
                if key in keys or any(records.same_record(path, member) for member in solutions.members(Path(name), key)):
                    raise TaskGraphError("another unfinished task still requires this shared solution record")
    return peers


def archive(root: Path, pm_id: str, path: str, expected: str) -> dict:
    from lib.harness.dispatch.document_projection import required_paths
    from lib.harness.settlement.closeout import full_qa_blocker
    with _index(root, pm_id, create=False) as (file, data), directory_lock(root, "project-task-pool-inventory"):
        path = _required_name(data["records"], path)
        entry = data["records"][path]
        _verify_persisted_entry(root, path, entry)
        snap = _snapshot(root, path, expected)
        _check_binding(entry, snap)
        if snap.external_occupancy or not all(_terminal(task) for task in snap.tasks):
            raise TaskGraphError("only a wholly terminal record without resource occupancy can be archived")
        # 归档只删除本条索引，不改原图、不删工作成果。紧贴发布时重核 SHA，
        # 避免在终态判断之后、有新修订写入时把仍需跟踪的记录丢掉。
        checked = [snap, *_archive_peers(root, data["records"], snap)]
        requests = {task["request_id"] for task in snap.tasks}
        # 只限制本次要解除登记的请求。失败、撤回或未选投影的记录沿用原归档条件。
        for item in checked:
            for task in item.tasks:
                if (task["request_id"] in requests and task["state"] == "QA_PASSED"
                        and (task.get("qa_projection_baselines") or required_paths(root, item.source, task))):
                    reason = full_qa_blocker(root, item.source, task, record_path=Path(item.descriptor["path"]))
                    if reason:
                        raise TaskGraphError(reason)
        for request in requests:
            document_policy.check(root, data, path, snap.tasks, request, snap.source["standards_contract"])
        with solutions._locked_directories(_record_directories(root, (Path(item.descriptor["path"]) for item in checked))):
            for item in checked:
                original = Path(item.descriptor["path"])
                if records.digest(records.read_record(original)) != item.descriptor["sha256"]:
                    raise TaskGraphError("record fingerprint changed during archive")
            del data["records"][path]
            resource_ledger.archive(root, path, expected, file, data, lambda: _save(file, data))
        return {"status": "archived", "record": path, "sha256": expected, "task_count": len(snap.tasks)}


def registered_tasks(root: Path, pm_id: str, *, historical_observation: bool = False) -> tuple[RegisteredTask, ...]:
    """按物理项目和 PM 身份读取可用于授权的原件快照，不分配任务池目录。

    尚无登记时返回空结果。已有 PM 槽缺索引或任一原件无效时直接失败，
    避免将未知占用视为空闲。终态观察仅排除已在本版核销且原件不可读的登记，
    既有占用边界不能代替当前任务及其规则来源校验。授权调用使用默认严格校验。
    """
    with _index(root, pm_id, create=False, shared=True) as (_, data):
        if historical_observation:
            snapshots, errors = _resume_originals(root, data["records"])
            # 原件不可读时，仅可认证的既有终态能排除本次活动。其他未知
            # 错误仍由宿主处理，全部原件的原始诊断在 recovery-diagnostics 保留。
            errors = [error for error in errors if not
                      data["records"][error["record"]]["footprint"]["settled"]]
        else:
            snapshots, errors = _read_pool(root, data["records"])
        if errors:
            if historical_observation:
                raise TaskGraphError(f"已登记任务原件需要核对: {errors}")
            raise TaskGraphError("已登记任务原件需要核对")
        return tuple(
            RegisteredTask(snap.descriptor["path"], Path(snap.descriptor["execution_roots"][task["id"]]), task)
            for snap in snapshots for task in snap.tasks
        )


def _supplement_build_evidence(root, snap, task, files, pm_key):
    from lib.harness.settlement.closeout import evidence_path, relative_under, verify_evidence

    references = [records.decode(item[len(BUILD_VERIFICATION_PREFIX):])
                  for item in task["acceptance_evidence"] if item.startswith(BUILD_VERIFICATION_PREFIX)]
    if references and isinstance(references[-1], dict) and "verification" in references[-1]:
        from lib.harness.dispatch.writer_to_qa import supplemental_evidence

        return supplemental_evidence(root, snap, task, files, references[-1], pm_key)
    if len(references) != 1:
        raise TaskGraphError("supplemental Writer requires one accepted build verification receipt")
    receipt, = references
    from lib.hosts.handoff import validated_scratch_slot
    slot = SYSTEM_HANDOFF.current_base(root) / validated_scratch_slot(task["request_id"])
    path = evidence_path(receipt)
    if relative_under(path, slot) is None or records.same_record(path, Path(snap.descriptor["path"])):
        raise TaskGraphError("supplemental build receipt must be independent evidence in its request scratch")
    verify_evidence(receipt)
    body = records.read_record(path)
    if records.digest(body) != receipt["sha256"]:
        raise TaskGraphError("supplemental build receipt changed")
    data = records.decode(body)
    identity = {"schema_version": 1, "request_id": task["request_id"], "task_id": task["id"],
                "agent_ref": task["agent_ref"], "revision": task.get("task_revision"),
                "claim_basis_sha256": task["claim_basis_sha256"]}
    if (not isinstance(data, dict) or set(data) != identity.keys() | {"files", "checks"}
            or type(data["schema_version"]) is not int
            or any(data[key] != value for key, value in identity.items())
            or data["revision"] is not None and type(data["revision"]) is not int
            or not isinstance(data["files"], dict) or any(data["files"].get(p) != sha for p, sha in files.items())):
        raise TaskGraphError("supplemental build receipt does not match the accepted Writer and files")
    if task.get("task_revision") is not None and task.get("revision_result", {}).get("source") != str(path):
        raise TaskGraphError("supplemental build receipt must be the current Writer revision result")
    checks = data["checks"]
    required = {item if isinstance(item, str) else item["run"] for item in task["verification_commands"]}
    if not required or not isinstance(checks, list) or len(checks) != len(required):
        raise TaskGraphError("supplemental build receipt requires all registered Writer checks")
    outputs, seen = [], set()
    for check in checks:
        if (not isinstance(check, dict) or set(check) != {"command", "exit_code", "output"}
                or not isinstance(check["command"], str) or check["command"] not in required
                or check["command"] in seen or type(check["exit_code"]) is not int or check["exit_code"] != 0):
            raise TaskGraphError("supplemental build receipt requires successful registered commands")
        output = evidence_path(check["output"])
        if (relative_under(output, slot) is None or records.same_record(output, path)
                or records.same_record(output, Path(snap.descriptor["path"]))
                or any(records.same_record(output, evidence_path(item)) for item in outputs)):
            raise TaskGraphError("supplemental Writer check requires independent output evidence in its request scratch")
        verify_evidence(check["output"])
        outputs.append(check["output"])
        seen.add(check["command"])
    return [receipt, *sorted(outputs, key=lambda item: item["path"])]


def _supplement_standards(source, task, files, reviewed):
    from lib.documents.standard_paths import builtin_source_path

    contract = source["standards_contract"]
    if (not isinstance(reviewed, dict) or task["surface_kind"] != "non_ui"
            or any(contract[key] != reviewed[key] for key in ("root", "index_path", "index_fingerprint"))):
        raise TaskGraphError("supplemental Writer standards must match the reviewed engineering authority")
    leaves = {(builtin_source_path(item["path"]) or item["path"]): item for item in reviewed["leaves"]}
    for doc in task.get("controlled_document_access", {}).get("documents", []):
        if doc["mode"] == "skip" or not doc["rule_ids"]:
            continue
        leaf = leaves.get(builtin_source_path(doc["path"]) or doc["path"])
        if (leaf is None or doc["content_fingerprint"] != leaf["content_fingerprint"]
                or not set(doc["rule_ids"]) <= set(leaf["rule_ids"])):
            raise TaskGraphError("supplemental Writer standards are outside the original review scope")
    for policy in contract["protected_paths"]:
        if any(paths_overlap(name, policy["path"]) for name in files) and policy not in reviewed["protected_paths"]:
            raise TaskGraphError("supplemental Writer protected path is outside the original review scope")


@dataclass(frozen=True)
class HistoricalSupplementAuthority:
    """恢复已完成 FAIL 时，由原生交接和原图共同固定的补充原件校验输入。"""

    pm_id: str
    original_sha256: str
    writers: list[dict]
    builtin_catalog: dict


def _historical_supplement_snapshots(root, qa, locator, entries,
                                     authority: HistoricalSupplementAuthority) -> list[Snapshot]:
    from lib.harness.task_graph.cli import _execute

    original = _required_name(entries, str(locator))
    # 从已校验的登记成员确认唯一 Reviewer。只有原生交接包指定的补充原件
    # 可以使用旧规则；同请求其他记录不进入本次证据复核。
    reviewers = {(path, task_id) for path, entry in entries.items() for task_id, member in entry["members"].items()
                 if member["request"] == qa["request_id"] and member["type"] == "qa" and "qa_batch_parent" not in member}
    if reviewers != {(original, qa["id"])}:
        raise TaskGraphError("supplemental Writers require the one registered original Reviewer")
    digests = {original: authority.original_sha256}
    for row in authority.writers:
        path, sha = row["record"]["path"], row["record"]["sha256"]
        member = _require_entry(entries, path)["members"].get(row["task_id"])
        if (path == original or member is None or member["request"] != qa["request_id"]
                or member["type"] != "writer" or digests.get(path, sha) != sha):
            raise TaskGraphError("historical supplemental Writer does not match the registered original")
        digests[path] = sha

    def validate_snapshot(payload, path):
        _execute("validate", payload, root=root, record_path=path, builtin_catalog=authority.builtin_catalog)

    snapshots, total = [], 0
    for path, sha in digests.items():
        entry = entries[path]
        _verify_persisted_entry(root, path, entry)
        snap = _snapshot(root, path, sha, validate_snapshot=validate_snapshot)
        _check_binding(entry, snap)
        total += snap.size
        if total > 16 * 1024 * 1024:
            raise TaskGraphError("aggregate record bodies exceed 16MiB")
        snapshots.append(snap)
    return snapshots


def registered_qa_supplements(root, qa, changed_paths, *, record_path=None, reviewed_standards=None,
                              historical: HistoricalSupplementAuthority | None = None):
    """原 QA 和精确补充 Writer 必须同属一个物理项目、同请求与同一 PM 索引。"""
    if not changed_paths:
        return []
    from lib.harness.qa.foundation import is_ordinary_reviewer

    root = dispatch._project_directory(str(root))
    if record_path is None:
        raise TaskGraphError("supplemental Writers require the authoritative QA original locator")
    locator = dispatch.record_locator(str(record_path.absolute()), root=root)
    if not is_ordinary_reviewer(qa):
        raise TaskGraphError("supplemental Writers require ordinary Full request QA")
    request = qa["request_id"]
    pools = []
    for data in _inventories(root):
        entries = {path: entry for path, entry in data["records"].items()
                   if any(member["request"] == request for member in entry["members"].values())}
        if entries:
            pools.append((data["pm"], entries))
    if len(pools) != 1:
        raise TaskGraphError("supplemental Writers require one registered PM request in this project")
    pm_key, entries = pools[0]
    if historical is None:
        snapshots, errors = _read_pool(root, entries, validate_ready=False)
        if errors:
            raise TaskGraphError("supplemental Writers require verified registered originals")
    else:
        if pm_key != records.digest(historical.pm_id.encode("utf-8")):
            raise TaskGraphError("historical supplemental Writers require the original registered PM pool")
        snapshots = _historical_supplement_snapshots(root, qa, locator, entries, historical)
    reviewers = [(snap, task) for snap in snapshots for task in snap.tasks
                 if task["request_id"] == request and task["task_type"] == "qa" and "qa_batch_parent" not in task]
    if len(reviewers) != 1:
        raise TaskGraphError("supplemental Writers require the one registered original Reviewer")
    original, reviewer = reviewers[0]
    identity = ("id", "role", "agent_alias", "module", "workflow_level", "agent_ref", "claim_basis_sha256")
    if (not records.same_record(locator, Path(original.descriptor["path"]))
            or not is_ordinary_reviewer(reviewer) or any(reviewer.get(key) != qa.get(key) for key in identity)
            or original.descriptor["execution_roots"][reviewer["id"]] != str(root)):
        raise TaskGraphError("supplemental Writers require this project's current original Reviewer")
    pending = set(changed_paths)
    results = []
    for snap in snapshots:
        if snap is original:
            continue
        for task in snap.tasks:
            if task["request_id"] != request or task["task_type"] != "writer":
                continue
            owned = set(changed_paths) & set(task["owned_paths"])
            if not owned:
                continue
            if (not owned <= pending or snap.descriptor["execution_roots"][task["id"]] != str(root)
                    or task["state"] != "BUILD_VERIFIED" or active(task) or task.get("withdrawal")
                    or not task.get("agent_ref") or not task.get("claim_basis_sha256")
                    or set(task["gates"]) - snap.approved_gates):
                raise TaskGraphError("supplemental Writer must be independently completed in this project with exact paths")
            _supplement_standards(snap.source, task, owned, reviewed_standards)
            files = {name: records.file_digest(root, name) for name in sorted(owned)}
            proof = _supplement_build_evidence(root, snap, task, files, pm_key)
            path = snap.descriptor["path"]
            sha = snap.descriptor["sha256"]
            if records.digest(records.read_record(Path(path))) != sha:
                raise TaskGraphError("supplemental Writer original changed during review")
            results.append({"record": {"path": path, "sha256": sha}, "task_id": task["id"],
                            "agent_ref": task["agent_ref"], "revision": task.get("task_revision"),
                            "files": files, "evidence": proof})
            pending.difference_update(owned)
    if pending:
        raise TaskGraphError("frozen QA changed path is outside the reviewed Writer closure")
    return sorted(results, key=lambda row: (row["record"]["path"], row["task_id"]))


def _closeout_snapshots(root, data, request_id):
    snapshots, errors = _request_snapshots(root, data["records"], request_id)
    if errors:
        raise TaskGraphError(f"closeout requires the registered originals for this request: {errors}")
    for snap in snapshots:
        if any(task["request_id"] == request_id for task in snap.tasks):
            document_policy.check(root, data, snap.descriptor["path"], snap.tasks, request_id,
                                  snap.source["standards_contract"])
    return snapshots


def _request_snapshots(root, entries, request_id):
    selected = _request_entries(entries, request_id, include_declarations=True)
    snapshots, errors = _read_pool(root, selected)
    errors.extend(_request_scope_errors(root, entries, snapshots, request_id))
    return snapshots, errors


def _request_scope_errors(root, entries, snapshots, request_id):
    seen, errors = {}, []
    for snap in snapshots:
        declared = request_scopes(snap.source)
        try:
            check_record_scopes(seen, str(root), (request_id for task in snap.tasks if task["request_id"] == request_id),
                                {request_id: declared[request_id]} if request_id in declared else {})
        except TaskGraphError as exc:
            path = snap.descriptor["path"]
            errors.append({"record": path, "title": entries[path]["title"], "error": str(exc)})
    return errors


def _request_entries(entries, request_id, *, include_declarations=False):
    # A Full graph can reserve a request without assigning it a task. Its
    # current original is authoritative, including for older pinned readers.
    return {name: entry for name, entry in entries.items()
            if any(member["request"] == request_id for member in entry["members"].values())
            or (include_declarations and entry["kind"] == "graph")}


def _batch_outcomes(root, rows, request_id, *, historical=None):
    from lib.harness.dispatch.qa_checkpoint import covers_supplements
    from lib.harness.qa.foundation import current_request_receipt
    from lib.harness.settlement.batch_reporting import BatchMember, outcome_from_task
    from lib.harness.task_graph.request_scope import request_scopes

    full = any(task["workflow_level"] == "Full" and task["task_type"] == "writer"
               and request_scopes(snap.source).get(request_id) != "prototype_only" for snap, task in rows)
    qa_required = full or any(task.get("handoff_assessment", {}).get("independent_qa") == "required"
                              for _, task in rows)
    reviewers = [(snap, task) for snap, task in rows if task["task_type"] == "qa" and "qa_batch_parent" not in task]
    qa_acceptance = None
    if len(reviewers) == 1:
        snap, qa = reviewers[0]
        if ((not full or qa["workflow_level"] == "Full")
                and (historical if historical is not None else current_request_receipt(
                    snap.source, qa, root=root, record_path=Path(snap.descriptor["path"])))
                and (historical or not full or covers_supplements(root, rows, snap, qa))):
            qa_acceptance = qa["request_receipt"]
    candidates = {}
    for snap, task in rows:
        path = snap.descriptor["path"]
        identity = records.digest(json.dumps([path, snap.binding["parent_node"], snap.binding["kind"],
                                              snap.binding["request"]]).encode("utf-8"))
        member = BatchMember(identity, task["id"])
        needs_qa = (task["task_type"] == "writer" and (qa_required or bool(reviewers)) or task["task_type"] == "qa")
        outcome = outcome_from_task(member, task, qa_required=needs_qa, qa_acceptance=qa_acceptance if needs_qa else None)
        if outcome is not None:
            candidates[path, task["id"]] = (snap.descriptor["sha256"], outcome)
    return candidates


def _batch_candidates(root, entries, request_id):
    from lib.harness.settlement.closeout import request_tasks

    snapshots, errors = _request_snapshots(root, entries, request_id)
    if errors:
        return {}, errors, snapshots
    return _batch_outcomes(root, request_tasks(snapshots, request_id), request_id), errors, snapshots


def batch_reports(root: Path, pm_id: str, request_id: str, *, installed=None, current_member=None) -> dict:
    """Recover frozen reports and read current candidates for this PM and request."""
    from lib.harness.settlement.closeout import closeout_host

    closeout_host(pm_id, installed)
    with batch_report_storage(root, pm_id, request_id) as (_, entries, scope, reports):
        candidates, errors, _ = _batch_candidates(root, entries, request_id)
        result = {"request_id": request_id, "reports": list(reports.values()), "errors": errors,
                  "candidates": [{"record": path, "task_id": task, "sha256": sha, "kind": outcome.kind}
                                 for (path, task), (sha, outcome) in candidates.items()]}
        if current_member is not None:
            result["current_reports"] = _current_member_reports(scope, reports, candidates, current_member)
        return result


def _current_member_reports(scope, reports, candidates, current_member):
    from lib.harness.settlement.batch_reporting import BatchReport, new_report

    if current_member not in candidates or not reports:
        return []
    member = candidates[current_member][1].member
    observed = {outcome.member: outcome for _, outcome in candidates.values()}
    matches = []
    for item in reports.values():
        report = BatchReport.from_dict(item["report"], scope=scope)
        members = {row.member for row in report.outcomes}
        if member in members and members <= observed.keys():
            current = new_report(scope, members, (observed[entry] for entry in members))
            if current.report_id == report.report_id:
                matches.append({"report_id": report.report_id, "batch_id": report.batch_id, "state": report.state})
    return matches


def _batch_targets(targets, *, root=None):
    if not isinstance(targets, list) or not targets or len(targets) > MAX_RECORDS:
        raise TaskGraphError(f"batch report requires 1..{MAX_RECORDS} exact task targets")
    result = {}
    for target in targets:
        dispatch._object(target, {"record", "task_id", "sha256"}, "batch report target")
        path = target["record"]
        if root is not None:
            path = str(dispatch.record_locator(path, root=root))
        elif (not isinstance(path, str) or not Path(path).is_absolute() or str(Path(path)) != path
                or ".." in Path(path).parts or "\x00" in path):
            raise TaskGraphError("batch report requires the original canonical absolute record path")
        checked_text(target["task_id"], "task-id", 256)
        key = path, target["task_id"]
        if key in result:
            raise TaskGraphError("report requires distinct frozen batch members")
        result[key] = dispatch._sha(target["sha256"])
    return result


def _batch_conflicts(targets, candidates):
    return [{"record": path, "task_id": task, "expected_sha256": sha,
             "current_sha256": candidates[path, task][0] if (path, task) in candidates else None}
            for (path, task), sha in targets.items()
            if (path, task) not in candidates or candidates[path, task][0] != sha]


@contextmanager
def _batch_originals(root, snapshots):
    # 池锁固定登记成员，项目根及原件发布锁共同防止协作 CAS 换版，含直接位于根的原件。
    originals = [Path(snap.descriptor["path"]) for snap in snapshots]
    with directory_lock(root, "project-task-pool-inventory"), solutions._locked_directories(
            _record_directories(root, originals)):
        conflicts = []
        for path, snap in zip(originals, snapshots, strict=True):
            current = records.digest(records.read_record(path, root=root))
            if current != snap.descriptor["sha256"]:
                conflicts.append({"record": str(path), "expected_sha256": snap.descriptor["sha256"],
                                  "current_sha256": current})
        yield conflicts


def _freeze_batch_report(root, file, scope, reports, selected, snapshots):
    from lib.harness.settlement.batch_reporting import new_report

    if file is None:
        raise TaskGraphError("batch report requires a durable PM pool")
    outcomes = [outcome for _, outcome in selected.values()]
    sources = {outcome.member.record_sha256: path for (path, _), (_, outcome) in selected.items()}
    report = new_report(scope, (outcome.member for outcome in outcomes), outcomes)
    # 回执可能刚丢失，也可能遇到原件换版。命中已冻结报告时仍核对本次原件。
    with _batch_originals(root, snapshots) as conflicts:
        if conflicts:
            return None, False, conflicts
        if report.report_id in reports:
            return reports[report.report_id], False, []
        prepared = {"report": report.to_dict(), "sources": sources}
        reports[report.report_id] = prepared
        _save(file, reports)
        return prepared, True, []


def prepare_batch_report(root: Path, pm_id: str, request_id: str, targets: list[dict], *, installed=None) -> dict:
    """Freeze an explicitly selected batch from current registered outcomes, without sending it."""
    from lib.harness.settlement.closeout import closeout_host

    closeout_host(pm_id, installed)
    targets = _batch_targets(targets, root=root)
    with batch_report_storage(root, pm_id, request_id) as (file, entries, scope, reports):
        candidates, errors, snapshots = _batch_candidates(root, entries, request_id)
        if errors:
            raise TaskGraphError(f"batch report requires readable request originals: {errors}")
        if _batch_conflicts(targets, candidates):
            raise TaskGraphError("batch report requires the current registered outcome and original SHA")
        prepared, _, conflicts = _freeze_batch_report(
            root, file, scope, reports, {key: candidates[key] for key in targets}, snapshots)
        if conflicts:
            raise TaskGraphError("original changed while preparing the batch report")
        return prepared


def _batch_report(reports, identifier, scope):
    from lib.harness.settlement.batch_reporting import BatchReport

    value = reports.get(dispatch._sha(identifier))
    if value is None:
        raise TaskGraphError("unknown report in the current PM request")
    return value, BatchReport.from_dict(value["report"], scope=scope)


def _settlement_batch_targets(settlement, request_id):
    """A settlement response supplies the intended member locators for explicit selection."""
    if (not isinstance(settlement, dict) or settlement.get("status") not in ("settled", "replayed")
            or settlement.get("stage") != "request" or settlement.get("verdict") not in ("PASS", "FAIL")
            or settlement.get("batch_errors") != [] or not isinstance(settlement.get("batch_candidates"), list)):
        raise TaskGraphError("batch selection requires a request settlement with eligible candidates")
    anchor = dispatch._object(settlement.get("target"), {"record", "request_id", "task_id"}, "settlement target")
    expected = dispatch._sha(settlement.get("record_sha256"))
    targets = []
    for row in settlement["batch_candidates"]:
        row = dispatch._object(row, {"record", "task_id", "sha256", "kind"}, "settlement batch candidate")
        targets.append({key: row[key] for key in ("record", "task_id", "sha256")})
    selected = _batch_targets(targets)
    anchor_key = anchor["record"], anchor["task_id"]
    if (anchor["request_id"] != request_id or not all(isinstance(key, str) for key in anchor_key)
            or selected.get(anchor_key) != expected):
        raise TaskGraphError("settlement selection must include its current target in the same request")
    # 结算响应仅定位候选。池在冻结前重读原件并重新核对实际结论和 QA 依据。
    return selected


def _batch_report_reference(report, sources, entries, available, errors):
    members = [(sources[row.member.record_sha256], row.member.task_id) for row in report.outcomes]
    if any(entries.get(path, {}).get("members", {}).get(task, {}).get("request") !=
           report.scope.request_id for path, task in members):
        currentness = "historical"
    elif errors:
        currentness = "unverified"
    elif any(available.get(row.member) != row for row in report.outcomes):
        currentness = "superseded"
    else:
        currentness = "current"
    return {"report_id": report.report_id, "batch_id": report.batch_id, "state": report.state,
            "currentness": currentness, "delivery_sha256": report.delivery_sha256}


def _batch_member_facts(report, sources, task_facts):
    result = []
    for row in report.outcomes:
        path = sources[row.member.record_sha256]
        task_id = row.member.task_id
        member = {"record": path, "task_id": task_id, "kind": row.kind, "revision": row.revision,
                  "outcome_sha256": row.outcome_sha256}
        task = task_facts.get((path, task_id))
        if task is not None:
            receipt = task.get("request_receipt") if row.kind == "accepted" else task.get("qa_failure_receipt")
            if receipt and "handoff" in receipt:
                member["handoff"] = receipt["handoff"]
            reason = task.get("withdrawal", {}).get("reason")
            if row.kind == "withdrawn" and isinstance(reason, str):
                member["reason"] = reason[:240]
            # Full Reviewer 可直接继承请求范围。缺少单独目标时仍要能读取已冻结的报告。
            member.update(state=task["state"], goal=task.get("goal", "")[:240])
        result.append(member)
    return result


def _batch_report_progress(report, reference, sources, task_facts, *, created=False, not_sent=False,
                           observation_reason=None):
    from lib.harness.settlement.batch_reporting import CONFIRMED

    current = reference["currentness"] == "current"
    if report.state == CONFIRMED:
        status, reason, action = "confirmed", None, "report_complete"
    elif current and (created or not_sent):
        status, reason, action = "ready", None, "compose_user_report"
    else:
        status, action = "awaiting_delivery", "verify_native_delivery"
        reason = observation_reason or "native_visible_delivery_verifier_unavailable"
        if not current:
            reason = "report_" + reference["currentness"]
    return {"status": status, "reason": reason, "next_action": action, "report": reference,
            "members": _batch_member_facts(report, sources, task_facts if current else {})}


def _concise_batch_observation(scope, result, known_fingerprint):
    from lib.harness.settlement.batch_reporting import observation_fingerprint

    result = {"request_id": scope.request_id, **result}
    fingerprint = observation_fingerprint(scope, result)
    if known_fingerprint == fingerprint:
        result = {key: result[key] for key in ("request_id", "status", "reason", "next_action", "report") if key in result}
        result["unchanged"] = True
    return {**result, "observation_sha256": fingerprint}


def _resume_active(root, pm_id, index_file, entry, task, row):
    """只提示当前原件与原领取一致的入口。未知的创建结果绝不能暗示可以重发。"""
    from lib.harness.dispatch.task_delivery import delivery_progress

    if task["state"] == "STOP_REQUESTED":
        return {"phase": "stopping", "next_action": "verify_native_stop", "missing": ["native_stop"]}
    if task["state"] == "RUNNING" and "pm_exception" in task and "agent_ref" not in task:
        # 只定位原 PM 已获准的临时接手，不能按尚未首绑的领取引导创建新实例。
        if task["pm_exception"]["pm_id"] == pm_id:
            return {"phase": "pm_execution", "next_action": "pm_return", "missing": ["pm_return"]}
        return {"phase": "unresolved", "next_action": "verify_registered_scope", "missing": ["original_pm"]}
    target = {key: row[key] for key in ("record", "request_id", "task_id")}
    claim = entry.get("claims", {}).get(task["id"])
    unknown = {"phase": "unresolved", "next_action": "verify_native_binding", "missing": ["original_claim"]}
    host, _, owner = pm_id.partition(":")
    if (claim is None or claim["target"] != target or claim["previous_sha256"] != task.get("claim_basis_sha256")
            or claim["prior_state"] != task.get("claim_prior_state") or task.get("agent_retired")
            or task.get("native_creation_host", host) != host
            or task.get("native_creation_host") == "codex" and not codex_ack_required(claim)):
        return unknown
    if "agent_ref" not in task:
        if not _matches_claim(root, pm_id, task, claim):
            return unknown
        return {"phase": "issued", "host_event": "creation", "claim_sha256": claim["previous_sha256"],
                "next_action": "read_claim_receipt", "missing": ["native_creation_evidence"]}

    if task["agent_ref"]["host"] != host or task["agent_ref"]["agent_id"] == owner:
        return {**unknown, "missing": ["native_binding"]}
    kind = task["task_type"]
    step = {"phase": "bound", "next_action": "inspect_bound_agent", "missing": ["native_result"]}
    if kind in {"writer", "qa"}:
        step["host_event"] = kind
    elif kind in {"read_only", "evidence"} and task["state"] == "RUNNING":
        step["result_entry"] = "settle-result"
    if host in NATIVE_CREATION_HOSTS:
        delivery, initial = delivery_progress(index_file, target, task)
        step["delivery_status"] = delivery
        if delivery == "issued":
            step.update(next_action="read_bound_task", missing=["task_read"])
            if initial:
                # 未签收仍属占用。只能由原 PM 在最新续派已终结时审查核销，绝不按超时回收。
                step.update(claim_sha256=claim["previous_sha256"], recovery_entry="settle-undelivered",
                            recovery_requires=["original_pm", "latest_followup_completed", "list_agents", "impact_review"])
        elif delivery == "read":
            step["lost_output_action"] = "task-refresh --recover-read" if host == "codex" else "task-read --recover-read"
            evidence = {"writer": "writer_verification", "qa": "qa_handoff"}.get(kind, "native_result")
            step.update(phase="working", missing=[evidence])
            if kind == "writer" and host == "codex" and task.get("native_creation_host") == host:
                step["release_entry"] = "release-execution"
        elif task.get("native_creation_host"):
            step.update(next_action="recheck_original_bound_delivery", missing=["bound_task_delivery"])
    return step


def _resume_tasks(result, root, pm_id, index_file, request_id, entries, snapshots, rows, candidates, *,
                  uncertain_outcomes=(), uncertain_scope=False):
    from lib.harness.dispatch import qa_checkpoint
    from lib.harness.settlement.batch_reporting import recorded_outcome

    for snap in snapshots:
        # 图的 active_* 同时包含池内活动任务本身的锁。仅剩余的外部占用需要另查，
        # 已归还执行名额的 Writer 仍持有原路径和语义锁。
        footprint = occupancy_footprint(snap)
        if footprint["external_paths"] or footprint["external_locks"]:
            result["blockers"].append({"request_id": request_id, "record": snap.descriptor["path"],
                                       "sha256": snap.descriptor["sha256"], "reason": "record_occupancy_unresolved",
                                       "external_paths": footprint["external_paths"],
                                       "external_locks": footprint["external_locks"],
                                       "next_action": "verify_native_occupancy"})

    observed = {}
    for snap, task in rows:
        path, task_id, state = snap.descriptor["path"], task["id"], task["state"]
        row = {"request_id": request_id, "record": path, "task_id": task_id, "sha256": snap.descriptor["sha256"],
               "state": state}
        observed[path, task_id] = row
        row.update({key: task[key] for key in ("agent_ref", "task_revision") if key in task})
        candidate = candidates.get((path, task_id))
        running = active(task)
        entry = entries[path]
        preparation = entry.get("preparations", {}).get(task_id)
        if (path, task_id) in uncertain_outcomes:
            row.update(active=running, phase="unresolved", next_action="verify_registered_scope", missing=["registered_scope"])
            result["in_flight"].append(row)
        elif candidate is not None and candidate[1].kind == "accepted":
            row["outcome_sha256"] = recorded_outcome(candidate[1]).outcome_sha256
            if "request_receipt" in task:
                row["evidence"] = task["request_receipt"]["handoff"]
            row.update(phase="accepted", next_action="inspect_acceptance", missing=[])
            result["accepted"].append(row)
        elif preparation and state in task_intent.PENDING and "agent_ref" not in task and not task.get("agent_retired"):
            if preparation["sha256"] == row["sha256"]:
                row.update(phase="prepared", preparation_id=preparation["preparation_id"],
                           next_action="issue_or_cancel_preparation", missing=["dispatch_decision"])
            else:
                row.update(phase="preparation_stale", next_action="prepare_again", missing=["current_preparation"])
            result["in_flight"].append({**row, "active": False})
        elif state in {"BLOCKED", "FAILED", "QA_PASSED", "RESULT_VERIFIED"}:
            if state in {"QA_PASSED", "RESULT_VERIFIED"}:
                row.update(reason="settlement_evidence_required", next_action="verify_settlement",
                           phase="settlement", missing=["settlement_evidence"])
            else:
                row.update(reason=state.lower(), next_action="inspect_original", phase="blocked", missing=[state.lower()])
            result["blockers"].append(row)
        elif state != "WITHDRAWN":
            if running:
                row.update(_resume_active(root, pm_id, index_file, entry, task, row))
            elif state in {"BUILD_VERIFIED", "QA_SCOPE_READY", "QA"}:
                row.update(phase="settlement", next_action="verify_request_qa", missing=["request_qa"])
            elif state == "READY":
                row.update(phase="admission", next_action="check_admission", missing=["admission"])
            else:
                row.update(phase="pending", next_action="inspect_prerequisites", missing=["prerequisites"])
            row["active"] = running
            result["in_flight"].append(row)
        else:
            row.update(phase="withdrawn", missing=["active_task"], next_action="inspect_original")

    def observation(snap, task):
        path = snap.descriptor["path"]
        current = observed.get((path, task["id"]))
        if current is not None:
            return current
        # 限定请求读取时仍可能有跨请求的前置 Writer。必须沿用其自身的领取和交付，
        # 不得把它改标为当前请求来查询，或把它加入当前请求的待汇报集合。
        if active(task):
            target = {"request_id": task["request_id"], "record": path, "task_id": task["id"]}
            return _resume_active(root, pm_id, index_file, entries[path], task, target)
        return {"phase": "pending", "next_action": "inspect_prerequisites", "missing": ["prerequisites"]}

    checkpoint = qa_checkpoint.project(root, request_id, rows, observation, uncertain=uncertain_scope)
    if checkpoint:
        reviewer = observed.get((checkpoint["record"], checkpoint["task_id"]))
        if reviewer and reviewer["phase"] in {"pending", "admission"}:
            # 未派发的 Reviewer 要先过当前 Writer 和验收范围屏障，不能只给通用准入提示。
            reviewer.update({key: checkpoint[key] for key in ("phase", "next_action", "missing")})
        result["qa_checkpoints"].append(checkpoint)
    return checkpoint


def _resume_reports(result, request_id, entries, scope, reports, file, candidates, errors):
    from lib.harness.settlement.batch_reporting import CONFIRMED, recorded_outcome

    versions = {key: recorded_outcome(outcome) for key, (_, outcome) in candidates.items()}
    available = {version.member: version for version in versions.values()}
    covered = set()
    for identifier in sorted(reports):
        saved, report = _batch_report(reports, identifier, scope)
        reference = _batch_report_reference(report, saved["sources"], entries, available, errors)
        row = {"request_id": request_id, **reference}
        if report.state == CONFIRMED:
            result["confirmed_reports"].append({**row, "phase": "reported", "next_action": "report_complete",
                                                "missing": []})
        else:
            _, attempt = _batch_publication_version(file, report)
            if attempt is not None:
                row["attempt_sha256"] = attempt
            result["pending_reporting"].append({**row, "phase": "reporting", "next_action": "verify_native_delivery",
                                                "missing": ["native_delivery"]})
        # 原汇报冻结的是每个成员的结果版本。另一成员后来变化，不会令同一已汇报
        # 或仍待确认的结果重新进入待冻结列表；新版本则有自己不同的结果摘要。
        covered.update(report.outcomes)
    if not errors:
        for (path, task_id), version in versions.items():
            if version not in covered:
                result["pending_reporting"].append({
                    "request_id": request_id, "record": path, "task_id": task_id,
                    "sha256": candidates[path, task_id][0], "state": "unfrozen", "kind": version.kind,
                    "outcome_sha256": version.outcome_sha256, "next_action": "select_batch",
                    "phase": "reporting", "missing": ["batch_selection"],
                })


def _resume_report_blocker(blockers, locator, diagnostic):
    blockers.append({**locator, "reason": "unreadable_batch_report", "next_action": "read_batch_choices",
                     "diagnostic": str(diagnostic).split("\n", 1)[0][:240]})


def _resume_index_blocker(blockers, locator, diagnostic):
    blockers.append({**locator, "reason": "unreadable_pool_index", "next_action": "verify_registered_scope",
                     "diagnostic": str(diagnostic).split("\n", 1)[0][:240]})


def _resume_originals(root, entries, *, recovery=None):
    try:
        return _read_pool(root, entries, recovery=recovery)
    except RecursionError:
        # 普通批量读取会由解释器在 JSON 嵌套过深时中止。仅在这种情况下逐条定位，
        # 最后仍让同一个批量读取器应用原有累计字节上限和来源验证。
        readable, too_deep = {}, []
        for path, entry in entries.items():
            try:
                _read_pool(root, entries, selected=path, recovery=recovery)
            except RecursionError as exc:
                too_deep.append({"record": path, "error": str(exc)})
            else:
                readable[path] = entry
        snapshots, errors = _read_pool(root, readable, recovery=recovery)
        return snapshots, [*errors, *too_deep]


@contextmanager
def _resume_report_snapshot(root, pm_id, request_id, *, lock_deadline=None):
    with ExitStack() as stack:
        try:
            options = {"lock_deadline": lock_deadline} if lock_deadline is not None else {}
            file, entries, scope, reports = stack.enter_context(batch_report_storage(root, pm_id, request_id, **options))
        except BlockingIOError:
            raise
        except (ValueError, OSError, RecursionError) as exc:
            # 正式汇报读取失败后它已释放槽锁。单独读取现行登记并持原锁校验任务原件，
            # 让读得出的任务可见，同时保留汇报的实际阻断。
            _, index = stack.enter_context(_index(root, pm_id, create=False, lock_deadline=lock_deadline))
            yield index["records"], None, exc
        else:
            yield entries, (file, scope, reports), None


def _resume_request(result, root, pm_id, index_file, request_id, entries, snapshots, errors, *,
                    executions, stop_answer, notice):
    from lib.harness.dispatch import qa_checkpoint
    from lib.harness.qa import acceptance_snapshot
    from lib.harness.settlement.closeout import request_tasks

    blockers = result["blockers"]
    members = {name for name, entry in entries.items() if entry["request"] == request_id
               or any(member["request"] == request_id for member in entry["members"].values())}
    declared = {snap.descriptor["path"] for snap in snapshots if request_id in request_scopes(snap.source)}
    scope_errors = _request_scope_errors(root, entries, snapshots, request_id)
    # Other unreadable Full graphs can prevent a conclusive batch outcome. Only
    # attribute a missing original to the request that actually registered it.
    reported_errors = [error for error in errors if error["record"] in members]
    unknown = [error for error in errors if error["record"] not in members]
    errors = [*errors, *scope_errors]
    for error in [*reported_errors, *scope_errors]:
        blockers.append({"request_id": request_id, "record": error["record"],
                         "reason": "unreadable_original", "next_action": "inspect_original",
                         "diagnostic": error["error"].split("\n", 1)[0][:240]})
    locator = {"request_id": request_id}
    reason = "unreadable_pool_index"
    try:
        # 汇报读取沿用所属 PM 锁。原件能经单独的更新入口换版，即使登记身份未变，
        # 也要在发布锁下复核摘要后再投影任务与汇报；一处换版不影响其他请求。
        deadline = time.monotonic() + 2 if stop_answer is not None else None
        with _resume_report_snapshot(root, pm_id, request_id, lock_deadline=deadline) as (
                current, report_snapshot, report_error):
            if _request_entries(current, request_id, include_declarations=True) != entries:
                blockers.append({**locator, "reason": "registration_changed", "next_action": "retry_resume_view"})
                return
            reason = "originals_changed"
            with _batch_originals(root, snapshots) as conflicts:
                if conflicts:
                    blockers.extend({**locator, **conflict, "reason": reason,
                                     "next_action": "retry_resume_view"} for conflict in conflicts)
                    return
                absent = not members and not declared and report_snapshot is not None and not report_snapshot[2]
                rows = request_tasks(snapshots, request_id)
                # 这里只读解释已退役验收。汇报发布、准入、本请求清理和 QA 重放仍验证实时范围。
                history = (acceptance_snapshot.settled(root, pm_id, index_file, rows)
                           if not reported_errors and not scope_errors else None)
                if history:
                    # 另一请求因版本升级仍需核实新规范。它的实时阻断继续显示在其自身
                    # 记录下，不影响已逐一核对登记成员与冻结范围的历史验收。
                    unknown = [e for e in unknown if "builtin standards fingerprint is stale" not in e["error"]]
                    errors = unknown
                observed = (_batch_outcomes(root, rows, request_id, historical=history)
                            if not reported_errors and not scope_errors else {})
                basis = "settled_snapshot" if history else None
                # 未退役的旧请求仍须先走实时核验。只有当前证书失配且所有登记原件
                # 在同一锁内可读时，才按综合结算顺序解释历史。发布入口不使用此结果。
                if (history is None and not errors and not observed
                        and any(task["state"] == "QA_PASSED" for _, task in rows)
                        and acceptance_snapshot.superseded(root, pm_id, index_file, current, snapshots, rows)):
                    observed = _batch_outcomes(root, rows, request_id, historical=True)
                    basis = "successor_snapshot"
                if unknown and (absent or observed):
                    for error in unknown:
                        blockers.append({**locator, "record": error["record"], "reason": "request_scope_unknown",
                                         "next_action": "inspect_original", "diagnostic": error["error"][:240]})
                if absent:
                    if not unknown:
                        blockers.append({**locator, "reason": "request_not_registered",
                                         "next_action": "verify_registered_scope"})
                    return
                candidates = {} if errors else observed
                related = [snap for snap in snapshots if snap.descriptor["path"] in members | declared]
                checkpoint = _resume_tasks(result, root, pm_id, index_file, request_id, entries, related, rows,
                                           candidates, uncertain_outcomes=observed.keys() - candidates.keys(),
                                           uncertain_scope=bool(errors))
                if checkpoint and basis and checkpoint["phase"] == "qa_passed":
                    checkpoint["acceptance_basis"] = basis
                if checkpoint and (pm_id.startswith("codex:") or notice is not None):
                    try:
                        identity = None
                        if notice is not None and qa_checkpoint.needs_reminder(checkpoint):
                            identity = qa_checkpoint.stop_state(root, index_file, related, checkpoint, executions)
                            notice["requests"][request_id] = identity
                        if pm_id.startswith("codex:"):
                            qa_checkpoint.codex_report(root, index_file, current, related, checkpoint, executions,
                                                       answer=stop_answer, identity=identity)
                    except (OSError, ValueError, RecursionError):
                        # 提醒记录与正式回执相互独立。不可核实就保留提醒，仍投影实际验收与汇报状态。
                        blockers.append({**locator, "reason": "reminder_state_unavailable",
                                         "next_action": "inspect_original"})
                reason = "unreadable_batch_report"
                if report_error is not None:
                    _resume_report_blocker(blockers, locator, report_error)
                else:
                    file, scope, reports = report_snapshot
                    _resume_reports(result, request_id, entries, scope, reports, file, candidates, errors)
    except BlockingIOError:
        blockers.append({**locator, "reason": "pool_scope_busy", "next_action": "retry_resume_view"})
    except (ValueError, OSError, RecursionError) as exc:
        if reason == "unreadable_batch_report":
            _resume_report_blocker(blockers, locator, exc)
        elif reason == "unreadable_pool_index":
            _resume_index_blocker(blockers, locator, exc)
        else:
            blockers.append({**locator, "reason": reason, "diagnostic": str(exc).split("\n", 1)[0][:240],
                             "next_action": "retry_resume_view"})


def resume_view(root: Path, pm_id: str, *, request_id: str | None = None,
                known_fingerprint: str | None = None, installed=None, concise=False) -> dict:
    """Read recovery facts for the owning PM without publishing a receipt or changing the pool."""
    return _resume_view(root, pm_id, request_id=request_id, known_fingerprint=known_fingerprint, installed=installed,
                        concise=concise)


def _execution_step(row, root, pm_id, executions, *, native, after_reclaim=False):
    row["execution_active"] = True
    row.update(executions.get((row["record"], row["task_id"]), {}))
    if row.get("management_revoked"):
        row.update(phase="stopping", next_action="recheck_project_recovery", missing=["native_stop"])
        return
    if not row["execution_active"]:
        row.pop("release_entry", None)
        # 正式返工只有旧版验收封存，尚不能换发或签收新版。
        marked = row.get("delivery_status") == "read" and row.get("writer_verification_sha256")
        row.update(phase="execution_released", next_action="verify_original_writer_result" if marked else "resume_execution")
    if native:
        row.update(execution_slots.recovery_step(root, pm_id, row, after_reclaim=after_reclaim))


def _resume_steps(result, root, pm_id, executions, *, native, concise):
    # 原生终态检查在池锁和原件锁外执行。Stop 只核验检查点，不触发额外的日志遍历。
    flights = {}
    for row in result["in_flight"]:
        key = row["record"], row["task_id"]
        flights[key] = row
        if not row.get("active"):
            continue
        _execution_step(row, root, pm_id, executions, native=native)

    for checkpoint in result["qa_checkpoints"]:
        for writer in checkpoint["writers"]:
            row = flights.get((writer["record"], writer["task_id"]))
            if not row or writer["request_id"] != row["request_id"]:
                continue
            # 已终结未签收时，检查点也不能继续提示原实例读包。跨请求前置项仍保留独立定位。
            if row["phase"] in {"terminal_verified", "terminal_undelivered", "execution_released"}:
                writer.update({k: row[k] for k in ("phase", "next_action", "missing")})
            if concise and (writer["record"], writer["request_id"]) == (checkpoint["record"], checkpoint["request_id"]):
                for field in ("record", "request_id", "state", "agent_ref", "phase", "next_action", "missing"):
                    if writer.get(field) == row.get(field):
                        writer.pop(field, None)


def current_native_pm(root, pm_id, installed, *, require_session_env=False):
    from lib.harness.dispatch import harness_cli
    from lib.hosts.factory import packaged_host

    if installed not in NATIVE_CREATION_HOSTS or packaged_host() != installed:
        return False
    if os.environ.get("CODEX_THREAD_ID" if installed == "codex" else "CLAUDE_CODE_SESSION_ID"):
        harness_cli._identity(installed, pm_id)
        return True
    if installed == "claude" and not require_session_env:
        # Claude 工具可能缺少会话环境；只有该物理项目的原 SessionStart 定位记录可以补足。
        from plugins.source_pack import SESSION_ENTRY, session_data
        try:
            # SessionStart 由固定物理入口发布。执行包可能随同端升级切换，但记录仍须逐字节核验原入口。
            session_data(SESSION_ENTRY, installed, pm_id, root, publish=False)
            harness_cli._identity(installed, pm_id)
            return True
        except (OSError, ValueError):
            pass
    return False


def _resume_view(root, pm_id, *, request_id=None, known_fingerprint=None, installed=None, stop_answer=None,
                 concise=False, notice=None):
    from lib.harness.settlement.closeout import closeout_host

    closeout_host(pm_id, installed)
    if request_id is not None:
        checked_text(request_id, "request-id", 256)
    if known_fingerprint is not None:
        dispatch._sha(known_fingerprint)

    header = {"schema_version": 1, "request_id": request_id}
    if concise:
        header["display"] = "concise"
    result = {"in_flight": [], "accepted": [], "pending_reporting": [], "confirmed_reports": [], "blockers": [],
              "intake": [], "qa_checkpoints": []}
    discover = request_id is None and stop_answer is None and current_native_pm(root, pm_id, installed)
    if request_id is None and stop_answer is None and installed in NATIVE_CREATION_HOSTS:
        result["scope"] = "current_pm"
    pm_key = records.digest(pm_id.encode("utf-8"))
    scope = _index_scope(root, pm_key)
    originals = {}
    try:
        observations = execution_slots.inspect_releases(root, pm_id)
        # 并发 Stop 可共享耗时的原件校验；每个请求仍在原 PM 排他锁下复核并记录。
        # 等待额度只用于实际取锁，不能让前面的原件校验消耗掉后续的取锁时间。
        stopping = stop_answer is not None
        with _index(root, pm_id, create=False, shared=stopping,
                    lock_deadline=time.monotonic() + 2 if stopping else None) as (index_file, index):
            entries = index["records"]
            result["intake"] = [row for row in index.get("intake", {}).values()
                                if request_id is None or row["target"]["request_id"] == request_id]
            selected = entries if request_id is None else _request_entries(entries, request_id, include_declarations=True)
            snapshots, errors = _resume_originals(root, selected, recovery=(pm_id, index_file))
            if notice is not None:
                path = index_file.with_name("qa-stop.json")
                notice.update(index=index, snapshots=snapshots, path=path, prior=_private_body(path), requests={})
            executions = execution_slots.project(index_file, index, snapshots, observations)
            requests = {request_id: selected} if request_id is not None else {}
            if request_id is None:
                # 默认只遍历现行登记。已经退出的请求连同损坏的旧报告都仅按确切 ID 读取，
                # 避免历史文件污染当前阻断和观察摘要，也不改动任何审计原件。
                names = {member["request"] for entry in entries.values() for member in entry["members"].values()}
                names.update(entry["request"] for entry in entries.values() if entry.get("request"))
                for snap in snapshots:
                    names.update(request_scopes(snap.source))
                requests = {name: _request_entries(entries, name, include_declarations=True)
                            for name in names}
    except BlockingIOError:
        result["blockers"].append({"request_id": request_id, "reason": "pool_scope_busy",
                                   "next_action": "retry_resume_view"})
    except (ValueError, OSError, RecursionError) as exc:
        _resume_index_blocker(result["blockers"], {"request_id": request_id}, exc)
    else:
        by_record = {snap.descriptor["path"]: snap for snap in snapshots}
        originals = {path: snap.descriptor["sha256"] for path, snap in by_record.items()}
        unreadable = {error["record"]: error for error in errors}
        for name, entries in sorted(requests.items()):
            _resume_request(result, root, pm_id, index_file, name, entries,
                            [by_record[path] for path in entries if path in by_record],
                            [unreadable[path] for path in entries if path in unreadable],
                            executions=executions, stop_answer=stop_answer, notice=notice)
        _resume_steps(result, root, pm_id, executions, native=not stopping and installed == "codex", concise=concise)
        # 核销会改变同图其它任务的 CAS 基线。逐项操作后按本次范围重读，
        # 不沿用旧指纹，确保即使是幂等重试也能看到下一项的完整参数。
        if any("action_args" in row for row in result["in_flight"]):
            refresh = ["resume-view", "--root", str(root), "--pm-id", pm_id]
            if request_id is not None:
                refresh.extend(["--request-id", request_id])
            if concise:
                refresh.extend(["--display", "concise"])
            result.update(after_each_action="refresh_resume_view", recheck_args=refresh)

    for blocker in result["blockers"]:
        blocker.setdefault("phase", "blocked")
        blocker.setdefault("missing", [blocker["reason"]])
    if discover:
        from lib.harness.dispatch import pool_index
        result["other_pms"] = pool_index.peer_summary(root, pm_key)
    fingerprint = records.digest(json.dumps(["task-pool-resume-view", scope, header, originals, result],
                                            sort_keys=True, separators=(",", ":")).encode("ascii"))
    if known_fingerprint == fingerprint:
        return {**header, "status": "unchanged", "observation_sha256": fingerprint}
    return {**header, "status": "observed", "observation_sha256": fingerprint, **result}


@contextmanager
def _stop_output(root, pm_id, notice, requests):
    """只在 Hook 成功输出后替换当前 PM 的提醒集合。这里不签发报告或验收凭据。"""
    path = notice["path"]
    deadline = time.monotonic() + 2
    with _index(root, pm_id, create=False, lock_deadline=deadline) as (index, data):
        # 输出前复核两个读锁阶段的原件和提示版本。并发 Stop 不得用旧观察覆盖新状态。
        if (path.parent != index.parent or data != notice["index"]
                or not snapshots_current(root, data["records"], notice["snapshots"], deadline=deadline)):
            raise BlockingIOError("Stop observations changed")
        raw = _private_body(path)
        current = dict(notice["requests"][name] for name in requests)
        # 提示缓存损坏不等于首次提示。保留原文件，经两端同一非续行诊断路径报告。
        try:
            previous = records.decode(raw) if raw is not None else {}
        except (ValueError, RecursionError) as exc:
            raise OSError("unreadable QA Stop observation") from exc
        if not isinstance(previous, dict) or any(
                not isinstance(item, str) or not re.fullmatch(r"[0-9a-f]{64}", item)
                for pair in previous.items() for item in pair):
            raise OSError("invalid QA Stop observation")
        if raw != notice["prior"] and current != previous:
            raise BlockingIOError("concurrent Stop changed the observed scope")
        yield [name for name in requests if previous.get(notice["requests"][name][0]) != notice["requests"][name][1]]
        # 写入只有摘要。空集合使恢复、重新打开和再次偏离已验收版本可重新提醒。
        # stdout 已刷出后若缓存不可写，保留下轮重试，不能给宿主再输出第二份 JSON。
        if current != previous:
            try:
                _save(path, current)
            except (OSError, ValueError):
                import sys
                print("xy-workflow: QA Stop reminder state not saved", file=sys.stderr)


def qa_reminder(root: Path, pm_id: str, *, codex_stop=None, entry: Path | None = None, output=None) -> str:
    """返回本 PM 的 Full 核对指引。仅 Codex 主会话 Stop 可记录当前阻断已说明。"""
    from lib.harness.dispatch import qa_checkpoint

    if codex_stop is not None:
        message = codex_stop.get("last_assistant_message")
        answer = "\n" + message.replace("\r\n", "\n") + "\n" if isinstance(message, str) else ""
    # 读取原件与投影检查点分两次取锁。中途换版会跳过该请求的检查点，
    # 不能把不完整视图当作已无待办。只重取一次完整视图，绝不合并两版结果。
    for _ in range(2):
        # 只有实际写出宿主响应的外层 Stop 才参与去重。普通查询、嵌套回合均不消费提醒。
        notice = {} if output is not None and not (codex_stop or {}).get("stop_hook_active") else None
        if notice is not None:
            view = _resume_view(root, pm_id, installed=pm_id.partition(":")[0],
                                stop_answer=answer if codex_stop is not None else "", notice=notice)
        else:
            view = (resume_view(root, pm_id) if codex_stop is None else
                    _resume_view(root, pm_id, installed="codex", stop_answer=answer))
        reasons = {row["reason"] for row in view["blockers"]}
        if codex_stop is not None and "pool_scope_busy" in reasons:
            raise BlockingIOError("Codex Stop observation busy")
        incomplete = reasons & {"registration_changed", "originals_changed", "unreadable_pool_index",
                                "unreadable_original", "request_scope_unknown", "pool_scope_busy", "reminder_state_unavailable"}
        if not incomplete:
            break
    if codex_stop is not None and codex_stop["stop_hook_active"]:
        return ""
    if incomplete:
        # 即便另有可见待办，部分视图也不能覆盖已发集合或绕过去重来强制续行。
        # 宿主只报告本次核验不可用。后续完整视图按原状态判断变化，验收仍查正式原件。
        raise OSError("Stop could not verify the current QA scope")
    pending = {"codex": qa_checkpoint.codex_pending, "claude": qa_checkpoint.claude_pending}.get(
        pm_id.partition(":")[0], qa_checkpoint.needs_reminder)
    requests = [item["request_id"] for item in view["qa_checkpoints"] if pending(item)]
    if notice:
        requests = output.enter_context(_stop_output(root, pm_id, notice, requests))
    if not requests:
        return ""
    # 沿用 SessionStart 已核验的包、项目和 PM。仅单个短名称可进入提示，
    # 否则核查当前 PM 的完整视图，避免任意请求文本成为命令或提示指令。
    arguments = ["resume-view"]
    if len(requests) == 1 and qa_checkpoint.request_name(requests[0]):
        arguments.extend(["--request-id", requests[0]])
    command = " ".join(arguments)
    parallel = ""
    if any(item["request_id"] in requests and item.get("batch_candidates") for item in view["qa_checkpoints"]):
        parallel = ("Check all batch_candidates. Prioritize disjoint approved reviews in parallel within capacity. "
                    "Reuse original reviewers for rechecks and continue unrelated authorized work. ")
    if pm_id.startswith("codex:"):
        return (f"Use SessionStart’s `{command}`. Follow qa_checkpoints.next_action within approval. {parallel}"
                "Respect pauses and withdrawals. Check original evidence once. If unavailable, preserve occupancy, "
                "report the blocker without retrying, and include the current blocker_report or blocker_report_en "
                "on its own line when available. Only verified independent QA proves acceptance.")
    if entry is not None:
        # 实装 Hook 显式传入原固定入口。源码直接检查只提示动作，不猜测安装位置。
        from lib.harness.dispatch.harness_cli import session_command
        # 原项目是身份断言。工具在子目录中执行且缺失 CLAUDE_PROJECT_DIR 时，
        # 应提示回到启动目录，不能悄悄读成子目录的空池。
        command = session_command(entry, "claude", pm_id, "--project", str(root), *arguments)
    return (f"From the original SessionStart project root, check pending Full work with `{command}`. "
            "Do not delegate this check to another agent. If you lack permission or tools, report the blocker directly. "
            f"{parallel}Read qa_checkpoints and the exact original "
            "Writer and Reviewer identities. Verify native results before recording any handoff. Only the current "
            "independent request QA receipt proves acceptance. Stop supplies no evidence or dispatch authority. "
            "Respect pauses and withdrawals. Keep unresolved occupancy and report a blocker without repeated retries.")


def claude_qa_reminder(event, *, project_dir=None, entry: Path | None = None, output=None) -> str:
    """仅在 Claude 父会话的首次空闲 Stop 提示验收，保留后台结果独立的接收和去重。"""
    from lib.harness.settlement.closeout import claude_hook_projection

    if not isinstance(event, dict) or event.get("hook_event_name") != "Stop" or event.get("stop_hook_active") is not False:
        return ""
    projection = claude_hook_projection(event)
    if (not projection or projection["background_tasks"] != "clear" or projection["session_crons"] != "clear"
            or event.get("agent_transcript_path") is not None
            or event.get("agent_type") not in (None, "xy-workflow:pm")):
        return ""
    cwd = dispatch.physical_name(Path(event["cwd"]), directory=True)
    root = dispatch._project_directory(project_dir if project_dir is not None else str(cwd))
    pm_id = "claude:" + projection["session_id"]
    with _index(root, pm_id, create=False, shared=True) as (_, data):
        if not cwd.is_relative_to(root) and not execution_directory_registered(data, cwd):
            return ""
        if not any(member["level"] == "Full" and member["type"] == "writer"
                   for entry in data["records"].values() for member in entry["members"].values()):
            return ""
    return qa_reminder(root, pm_id, entry=entry, output=output)


def advance_batch_report(root: Path, pm_id: str, request_id: str, *, report_id: str | None = None,
                         targets: list[dict] | None = None, selection: str | None = None, settlement: dict | None = None,
                         known_fingerprint: str | None = None, evidence: object = None, verify=None, installed=None) -> dict:
    """Read or prepare one report. Recovery may use a native verifier supplied by host code."""
    from lib.harness.settlement.batch_reporting import VerifiedNotSent
    from lib.harness.settlement.closeout import closeout_host

    closeout_host(pm_id, installed)
    if (sum(value is not None for value in (report_id, targets, selection)) > 1
            or selection not in (None, "all-current", "settled")
            or (settlement is not None) != (selection == "settled")):
        raise TaskGraphError("choose one batch report ID, explicit member list, or member selection policy")
    if known_fingerprint is not None:
        dispatch._sha(known_fingerprint)
    if report_id is not None:
        dispatch._sha(report_id)
    if verify is not None and report_id is None:
        raise TaskGraphError("native delivery verification requires an exact saved report ID")
    if not callable(verify) and (verify is not None or evidence is not None):
        raise TaskGraphError("native delivery evidence requires the owning host verifier")

    selected = (_settlement_batch_targets(settlement, request_id) if selection == "settled"
                else _batch_targets(targets) if targets is not None else None)
    observed = prior_publication = observation_reason = None
    if verify is not None:
        _, observed, prior_publication, observation_reason = _observe_batch_delivery(
            root, pm_id, request_id, report_id, evidence, verify=verify)

    preparing = selected is not None or selection == "all-current"
    with batch_report_storage(root, pm_id, request_id) as (file, entries, scope, reports):
        if report_id is not None and report_id not in reports:
            result = {"status": "blocked", "reason": "unknown_report", "next_action": "read_batch_choices",
                      "report_id": report_id}
        else:
            candidates, errors, snapshots = _batch_candidates(root, entries, request_id)
            result = _advance_batch_snapshot(root, file, entries, scope, reports, candidates, errors, snapshots,
                                             report_id=report_id, selected=selected, preparing=preparing,
                                             not_sent_version=prior_publication if isinstance(observed, VerifiedNotSent) else None,
                                             observation_reason=observation_reason)
        return _concise_batch_observation(scope, result, known_fingerprint)


def _advance_batch_snapshot(root, file, entries, scope, reports, candidates, errors, snapshots, *,
                            report_id, selected, preparing, not_sent_version, observation_reason):
    from lib.harness.settlement.batch_reporting import CONFIRMED, recorded_outcome

    created = False
    if preparing:
        if errors:
            return {"status": "blocked", "reason": "unreadable_originals", "next_action": "recheck_batch_members",
                    "errors": errors}
        if selected is not None:
            conflicts = _batch_conflicts(selected, candidates)
            if conflicts:
                return {"status": "blocked", "reason": "members_changed", "next_action": "recheck_batch_members",
                        "members": conflicts}
            chosen = {key: candidates[key] for key in selected}
        else:
            chosen = candidates
        if chosen:
            saved, created, conflicts = _freeze_batch_report(root, file, scope, reports, chosen, snapshots)
            if conflicts:
                return {"status": "blocked", "reason": "originals_changed", "next_action": "recheck_batch_members",
                        "originals": conflicts}
            report_id = saved["report"]["report_id"]
        else:
            return {"status": "no_candidates", "reason": "await_reportable_results",
                    "next_action": "continue_eligible_work"}

    task_facts = {(snap.descriptor["path"], task["id"]): task
                  for snap in snapshots for task in snap.tasks if task["request_id"] == scope.request_id}
    available = {outcome.member: recorded_outcome(outcome) for _, outcome in candidates.values()}
    if report_id is not None:
        saved, report = _batch_report(reports, report_id, scope)
        reference = _batch_report_reference(report, saved["sources"], entries, available, errors)
        unsent_current = not_sent_version is not None and not_sent_version == _batch_publication_version(file, report)
        if not_sent_version is not None and not unsent_current:
            observation_reason = "report_changed_during_native_observation"
        if unsent_current and reference["currentness"] == "current":
            with _batch_originals(root, snapshots) as conflicts:
                if conflicts:
                    return {"status": "blocked", "reason": "originals_changed", "next_action": "recheck_batch_members",
                            "report": reference, "originals": conflicts}
                return _batch_report_progress(report, reference, saved["sources"], task_facts, not_sent=True)
        result = _batch_report_progress(report, reference, saved["sources"], task_facts, created=created,
                                        observation_reason=observation_reason)
        if reference["currentness"] == "unverified":
            result["errors"] = errors
        return result

    if errors:
        return {"status": "blocked", "reason": "unreadable_originals", "next_action": "recheck_batch_members",
                "errors": errors}
    choices, complete = [], []
    for identifier in sorted(reports):
        saved, report = _batch_report(reports, identifier, scope)
        reference = _batch_report_reference(report, saved["sources"], entries, available, errors)
        facts = _batch_member_facts(report, saved["sources"], {})
        choices.append({**reference, "members": facts})
        if reference["currentness"] == "current" and {row.member for row in report.outcomes} == available.keys():
            complete.append((report, reference, saved["sources"]))
    pending = [choice for choice in choices if choice["state"] != CONFIRMED]
    if len(complete) == 1 and len(pending) <= 1 and (not pending or pending[0]["report_id"] == complete[0][0].report_id):
        return _batch_report_progress(*complete[0], task_facts)
    if not candidates and len(choices) == 1:
        saved, report = _batch_report(reports, choices[0]["report_id"], scope)
        reference = {key: value for key, value in choices[0].items() if key != "members"}
        return _batch_report_progress(report, reference, saved["sources"], task_facts)
    if not candidates and not choices:
        return {"status": "no_candidates", "reason": "await_reportable_results",
                "next_action": "continue_eligible_work"}
    return {"status": "selection_required", "reason": "choose_report_or_members", "next_action": "select_batch",
            "reports": choices, "candidates": [{"record": path, "task_id": task, "sha256": sha, "kind": outcome.kind}
                                               for (path, task), (sha, outcome) in candidates.items()]}


def _batch_attempt_file(file: Path, report_id: str) -> Path:
    return file.with_name(f"batch-report-attempt-{report_id}.json")


def _batch_publication_version(file, report):
    body = _private_body(_batch_attempt_file(file, report.report_id))
    return report.state, records.digest(body) if body is not None else None


def record_batch_attempt(root: Path, pm_id: str, request_id: str, report_id: str, *, installed=None) -> dict:
    """Record an actual attempted publication, retaining unknown delivery."""
    from lib.harness.settlement.batch_reporting import CONFIRMED, mark_attempted
    from lib.harness.settlement.closeout import closeout_host

    closeout_host(pm_id, installed)
    with batch_report_storage(root, pm_id, request_id) as (file, _, scope, reports):
        value, report = _batch_report(reports, report_id, scope)
        if report.state == CONFIRMED:
            return value
        # 每次真实尝试都使之前的未发送观察过期，包括 attempted 到 attempted。
        # 先持久更新独立标记。若随后状态发布失败，仍须重新核对。
        _save(_batch_attempt_file(file, report.report_id), {"generation": os.urandom(32).hex()})
        updated = mark_attempted(report)
        if updated != report:
            value["report"] = updated.to_dict()
            _save(file, reports)
        return value


def reconcile_batch_delivery(root: Path, pm_id: str, request_id: str, report_id: str, evidence: object, *,
                             verify, installed=None) -> dict:
    """Confirm a frozen report only through the owning host's native visible-message verifier."""
    from lib.harness.settlement.closeout import closeout_host

    closeout_host(pm_id, installed)
    value, _, _, _ = _observe_batch_delivery(root, pm_id, request_id, report_id, evidence, verify=verify)
    return value


def _observe_batch_delivery(root, pm_id, request_id, report_id, evidence, *, verify):
    from lib.harness.settlement.batch_reporting import CONFIRMED, VerifiedDelivery, confirmed_delivery, observe_delivery

    with batch_report_storage(root, pm_id, request_id) as (file, _, scope, reports):
        value, report = _batch_report(reports, report_id, scope)
        if report.state == CONFIRMED or verify is None:
            return value, None, None, None
        prior_publication = _batch_publication_version(file, report)
    # 宿主验证可能读取外部凭据。释放池锁后核对，再在锁内写回且保留更早的正式确认。
    observed, reason = observe_delivery(report, evidence, verify=verify)
    if not isinstance(observed, VerifiedDelivery):
        return value, observed, prior_publication, reason
    with batch_report_storage(root, pm_id, request_id) as (file, _, scope, reports):
        value, current = _batch_report(reports, report_id, scope)
        if current.state != CONFIRMED:
            value["report"] = confirmed_delivery(current, observed).to_dict()
            _save(file, reports)
        return value, observed, prior_publication, reason


CLAUDE_OBSERVER_FILE = "claude-closeout-observation.json"
CLAUDE_STOP_FILE = "claude-closeout-stop-ticket"
CLAUDE_INBOX = "claude-closeout-inbox.json"
CLAUDE_INBOX_LOCK = "claude-closeout-ingress"
CLAUDE_INBOX_LIMIT = 64
CLAUDE_OBSERVER_LOCK_SECONDS = 2.0


def _claude_tool_entries(data):
    # 本 PM 的受管首绑必须有本池领取回执。只排除已核销的历史，或没有领取、
    # 未知活动和外部占用的登记。哪怕角色不同，也不能绕过其它在途原件的异常。
    return {path: entry for path, entry in data["records"].items()
            if not entry["footprint"]["settled"] and (
                entry.get("claims") or not entry["footprint"]["bounded"]
                or entry["footprint"]["external_paths"] or entry["footprint"]["external_locks"])}


def claude_tool_status(root: Path, pm_id: str, reference: dict, role: str, cwd: Path) -> str:
    """只读核对 Claude 子实例。仅 active 可继续宿主权限判定，异常或未知状态均须拒绝。"""
    validate_reference(reference)
    if (reference["host"] != "claude" or not pm_id.startswith("claude:")
            or reference["agent_id"] == pm_id.partition(":")[2]):
        return "no_match"
    deadline = time.monotonic() + CLAUDE_OBSERVER_LOCK_SECONDS
    with _index(root, pm_id, create=False, shared=True, lock_deadline=deadline) as (_, data):
        entries = _claude_tool_entries(data)
        if not any(entry["members"][key]["role"] == role
                   for entry in entries.values() for key in entry.get("claims", {})):
            return "no_match"

    # 原 ready 校验可能调用同包子进程。校验期间不阻塞撤回和结算；只在放行前
    # 重取同一 PM 共享锁，核对候选集合和每份原件字节，版本变化时不沿用旧判断。
    snapshots, errors = _read_pool(root, entries)
    if errors:
        raise TaskGraphError("Claude authorization requires valid registered originals")
    matches = [(snap, task) for snap in snapshots for task in snap.tasks if task.get("agent_ref") == reference]
    if not matches:
        return "no_match"
    if len(matches) > 1:
        matches = [(snap, task) for snap, task in matches if active(task)]
        if not matches:
            return "inactive"
    if len(matches) != 1:
        raise TaskGraphError("Claude native binding is ambiguous")
    snap, task = matches[0]
    execution = Path(snap.descriptor["execution_roots"][task["id"]])
    if task["role"] != role or not cwd.is_relative_to(execution):
        return "no_match"
    if not active(task) or task["state"] == "STOP_REQUESTED" or task.get("agent_retired"):
        return "inactive"
    target = {"record": snap.descriptor["path"], "request_id": task["request_id"], "task_id": task["id"]}
    claim = _original_claim(entries, target, None, action="Claude authorization")
    if (task.get("native_creation_host") != "claude" or task.get("claim_basis_sha256") != claim["previous_sha256"]
            or task.get("claim_prior_state") != claim["prior_state"]):
        raise TaskGraphError("Claude authorization requires the current native claim")
    with _index(root, pm_id, create=False, shared=True, lock_deadline=deadline) as (_, current):
        if (_claude_tool_entries(current) != entries
                or _node(execution) != snap.binding["members"][task["id"]]["node"]
                or not snapshots_current(root, entries, snapshots, deadline=deadline)):
            return "busy"
        return "active"


def _claude_observer_state(index):
    body = _private_body(index.with_name(CLAUDE_OBSERVER_FILE))
    if body is None:
        return {"batches": {}}
    data = records.decode(body)
    if not isinstance(data, dict) or not isinstance(data.get("batches"), dict):
        raise TaskGraphError("invalid private Claude observer state")
    return data


def _claude_observation_batches(index):
    return _claude_observer_state(index)["batches"]


def _claude_batch_key(target):
    return records.digest(_claude_projected_event_bytes(target))


def _claude_observation_task(root, data, target, expected=None, *, allow_retired=False):
    key = _required_name(data["records"], target["record"])
    _verify_persisted_entry(root, key, data["records"][key])
    snap = _snapshot(root, key, expected, validate_ready=False)
    _check_binding(data["records"][key], snap)
    task = _selected_task(snap, target)
    if (task.get("agent_retired") and not allow_retired
            or task.get("agent_ref") and task["agent_ref"]["host"] != "claude"):
        raise TaskGraphError("Claude observation requires the current non-retired Claude task")
    return snap, task


def _claude_run(task):
    run = [task.get("task_revision"), task.get("claim_basis_sha256")]
    if task["task_type"] == "qa":
        if "foundation_receipt" in task:
            run.append(task["foundation_receipt"]["handoff"]["sha256"])
        if "qa_review_revision" in task:
            run.append(task["qa_review_revision"])
    return run


def arm_claude_observation(root, pm_id, target, expected):
    """为本物理项目、原 PM 与精确原领取开启一次独立观察。后续 Hook 不读取正文。"""
    import secrets
    from lib.harness.settlement.closeout import closeout_host
    from lib.hosts.handoff import validated_scratch_slot

    closeout_host(pm_id, "claude")
    target = {**target, "record": str(dispatch.record_locator(target["record"], root=root))}
    with _index(root, pm_id, create=False) as (index, data):
        current_snap, task = _claude_observation_task(root, data, target, dispatch._sha(expected))
        if not task.get("agent_ref") and not (task["state"] == "RUNNING" and task.get("claim_basis_sha256")):
            raise TaskGraphError("Claude observation requires a bound task or one current unbound claim")
        slot = validated_scratch_slot(target["request_id"])
        # 明确 arming 只使用该已登记请求的现有私有 scratch，不扩大到别的 PM 或项目。
        with records._scratch_base_directory(SYSTEM_HANDOFF.current_base(root)) as base:
            with records._scratch_directory(slot, parent=base) as folder:
                _private(folder)
                scratch_node = _node(folder)
        observer = _claude_observer_state(index)
        batches = observer["batches"]
        key = _claude_batch_key(target)
        previous = batches.get(key)
        run = _claude_run(task)
        if previous is not None and not previous["conflict"] and previous["facts"]["run"] == run:
            facts, _ = _claude_active_facts(root, pm_id, previous, target)
            return {"status": "armed", "batch_id": facts["batch_id"], "target": target}
        batch = secrets.token_hex(16)
        facts = {"batch_id": batch, "target": target, "project": str(root), "project_node": _node(root),
                 "scratch_node": scratch_node, "pm_id": pm_id, "run": run,
                 "after_ingress": _claude_inbox(index.parent)["last"]}
        if task.get("agent_ref") and native_reuse.reservation(index, data, current_snap, task):
            facts["resumed_agent"] = task["agent_ref"]["agent_id"]
        batches[key] = {"facts": facts, "sequence": 0, "launch": None, "completion": None,
                        "inventory": None, "conflict": False}
        _save(index.with_name(CLAUDE_OBSERVER_FILE), observer)
        return {"status": "armed", "batch_id": batch, "target": target}


def _claude_active_facts(root, pm_id, state, target):
    from lib.hosts.handoff import validated_scratch_slot

    facts = state["facts"]
    if (facts["project"] != str(root) or facts["project_node"] != _node(root)
            or facts["pm_id"] != pm_id or facts["target"] != target):
        raise TaskGraphError("Claude observation batch does not match the current request and PM")
    slot = validated_scratch_slot(target["request_id"])
    base = SYSTEM_HANDOFF.current_base(root)
    with records._scratch_base_directory(base) as parent, records._scratch_directory(slot, parent=parent) as folder:
        _private(folder)
        if facts["scratch_node"] != _node(folder):
            raise TaskGraphError("Claude observation scratch identity changed")
    return facts, base / slot


def _claude_projected_event(state, projection):
    state["sequence"] += 1
    facts = state["facts"]
    return {**projection, "observed_ns": time.time_ns(), "sequence": state["sequence"],
            "batch_id": facts["batch_id"], "scope": {key: facts[key] for key in ("project", "pm_id", "target")}}


@contextmanager
def _claude_ingress_lock(slot, *, parent=None, create=False, deadline=None):
    folder = slot / CLAUDE_INBOX_LOCK
    with ExitStack() as stack:
        try:
            descriptor = stack.enter_context(records._scratch_directory(
                folder.name if parent is not None else folder, parent=parent, create=create))
        except FileNotFoundError:
            yield False
            return
        _private(descriptor)
        stack.enter_context(_pm_pool_lock(folder, deadline=deadline))
        yield True


def _claude_inbox(slot):
    body = _private_body(slot / CLAUDE_INBOX)
    if body is None:
        return {"last": 0, "latest_stop": None, "events": []}
    try:
        inbox = records.decode(body)
    except ValueError as exc:
        raise OSError("invalid private Claude observation inbox") from exc
    if (not isinstance(inbox, dict) or set(inbox) != {"last", "latest_stop", "events"}
            or type(inbox["last"]) is not int or not isinstance(inbox["events"], list)):
        raise OSError("invalid private Claude observation inbox")
    return inbox


def _queue_claude_hook(root, pm_id, projection, deadline, *, cwd=None):
    """先独立落盘窄投影。PM 加锁及领取可稍后完成；同槽只按登记顺序消费。"""
    from secrets import token_hex

    key = records.digest(pm_id.encode("utf-8"))
    slot = _project_pool(root) / key
    with ExitStack() as stack:
        try:
            descriptor = stack.enter_context(_state_directory(slot, create=False))
        except FileNotFoundError:
            return None

        def armed():
            try:
                return os.stat(CLAUDE_OBSERVER_FILE, dir_fd=descriptor, follow_symlinks=False)
            except FileNotFoundError:
                return None

        if armed() is None:
            return None
        if cwd is not None and not cwd.is_relative_to(root):
            # 入口必须能在 PM 锁暂忙时落盘，只读已经原子发布的登记索引。
            index = _required_index(slot / "index.json", _index_scope(root, key))
            if not execution_directory_registered(index, cwd):
                return None
        with _claude_ingress_lock(slot, parent=descriptor, create=True, deadline=deadline):
            observer = armed()
            if observer is None:
                return None
            if not stat.S_ISREG(observer.st_mode) or observer.st_uid != os.getuid() or observer.st_mode & 0o077:
                raise OSError("invalid private Claude observer")
            inbox = _claude_inbox(slot)
            events = inbox["events"]
            if projection["hook_event_name"] == "Stop":
                # 只有最新一份实际父清单可用；即使启动/完成待办满，也保留这一槽。
                events = [row for row in events if row["projection"]["hook_event_name"] != "Stop"]
                inbox["latest_stop"] = token_hex(16)
                projection = {**projection, "stop_ticket": inbox["latest_stop"]}
            elif sum(row["projection"]["hook_event_name"] != "Stop" for row in events) >= CLAUDE_INBOX_LIMIT:
                raise OSError("private Claude observation inbox is full")
            inbox["last"] = max(inbox["last"], _claude_observer_state(slot / "index.json").get("inbox_cursor", 0)) + 1
            inbox["events"] = [*events, {"number": inbox["last"], "projection": projection}]
            _save(slot / CLAUDE_INBOX, inbox)
            return projection


def _current_claude_stop(index, inventory, *, inbox=None):
    ticket = inventory.get("stop_ticket")
    latest = (_claude_inbox(index.parent) if inbox is None else inbox)["latest_stop"]
    if latest is not None:
        return latest == ticket
    return _private_body(index.with_name(CLAUDE_STOP_FILE)) == (ticket.encode("ascii") if ticket else None)


def _claude_completion_agent(event):
    if event.get("hook_event_name") == "SubagentStop":
        return event["agent_id"]
    return event["tool_response"]["agentId"]


def _claude_result_markers(event):
    return {key: event[key] for key in ("writer_verification_sha256", "qa_handoff") if key in event}


def _claude_accepts_background_observation(snapshot, task):
    from lib.harness.settlement.closeout import FIELD, can_confirm, observations

    receipt = snapshot.source.get(FIELD, {}).get(task["id"])
    return receipt is None or can_confirm(observations(receipt)[-1], {"outcome": "completed"})


def archive_stop_acceptances(root, pm_id, *, cwd, agent=None, snapshots=None):
    """仅供已验证的宿主 Stop 入口使用。查询、签收恢复和升级预检不能写回。"""
    from lib.harness.dispatch import task_delivery

    host, _, owner = pm_id.partition(":")
    native = "CODEX_THREAD_ID" if host == "codex" else "CLAUDE_CODE_SESSION_ID"
    if os.environ.get(native, owner) != owner or task_delivery.packaged_host() != host:
        return
    # Stop 事件仅定位当前 PM。独占锁内还要逐个重新核实原始授权，不能从事件正文推断签收。
    with _index(root, pm_id, create=False) as (index, data):
        if not cwd.is_relative_to(root) and not execution_directory_registered(data, cwd):
            return
        if snapshots is None:
            records_now, _ = _read_pool(root, data["records"], validate_ready=False)
            tasks = (task for snap in records_now for task in snap.tasks)
        else:
            tasks = (item.task for item in snapshots)
        task_delivery.archive_pending(root, pm_id, index, data, (
            task for task in tasks if agent is None or task.get("agent_ref", {}).get("agent_id") == agent
        ), host)


def observe_claude(event, *, project_dir=None):
    """处理 Claude Hook 窄投影，返回本次父 Stop 可提醒核验的已绑定结果。"""
    from lib.harness.settlement.closeout import claude_hook_projection

    projection = claude_hook_projection(event)
    if projection is None:
        return
    from lib.delivery.qa_native_receipts import handoff_marker
    from lib.delivery.writer_native_receipts import claude_marker

    for key, parser in (("writer_verification_sha256", claude_marker),
                        ("qa_handoff", lambda body: claude_marker(body, handoff_marker))):
        if (marker := parser(event)) is not None:
            projection[key] = marker
    cwd = dispatch.physical_name(Path(event["cwd"]), directory=True)
    root = dispatch._project_directory(project_dir if project_dir is not None else str(cwd))
    pm_id = "claude:" + projection["session_id"]
    deadline = time.monotonic() + CLAUDE_OBSERVER_LOCK_SECONDS
    queued = _queue_claude_hook(root, pm_id, {**projection, "cwd": event["cwd"]}, deadline, cwd=cwd)
    if projection["hook_event_name"] in ("Stop", "SubagentStop"):
        # 没有启用后台观察的同步任务也需要归档。锁冲突保留原证明，留给父 Stop 或恢复入口。
        try:
            archive_stop_acceptances(root, pm_id, cwd=cwd, agent=projection.get("agent_id"))
        except BlockingIOError:
            pass
    if queued is None:
        return
    with _index(root, pm_id, create=False, lock_deadline=deadline) as (index, data):
        _drain_claude_inbox(root, pm_id, index, data, deadline=deadline)
        if (queued["hook_event_name"] == "Stop" and event.get("stop_hook_active") is False
                and queued["background_tasks"] == queued["session_crons"] == "clear"):
            return _claude_pending_background_results(root, pm_id, index, data, queued, deadline)


def _claude_pending_background_results(root, pm_id, index, data, stop, deadline):
    from lib.harness.settlement.closeout import _claude_event, claude_notification_matches

    observer = _claude_observer_state(index)
    pending = []
    for state in observer["batches"].values():
        launch, completion, inventory = (state.get(field) for field in ("launch", "completion", "inventory"))
        if (state["conflict"] or state.get("delivery_conflict") or state.get("recovery_offered") or not all((launch, completion, inventory))
                or inventory.get("stop_ticket") != stop["stop_ticket"]):
            continue
        target = state["facts"]["target"]
        try:
            facts, _ = _claude_active_facts(root, pm_id, state, target)
            snap, task = _claude_observation_task(root, data, target)
            agent = (task.get("agent_ref") or {}).get("agent_id")
            if (not agent or not task.get("claim_basis_sha256") or _claude_run(task) != facts["run"]
                    or not active(task) or task.get("withdrawal") or task["state"] == "STOP_REQUESTED"
                    or launch["tool_response"]["agentId"] != agent or _claude_completion_agent(completion) != agent
                    or not _claude_accepts_background_observation(snap, task)):
                continue
            native = completion.get("native_ref")
            if native and not claude_notification_matches(_claude_event(native), launch, stop["session_id"], agent):
                continue
        except (OSError, ValueError):
            continue
        pending.append({**target, "agent_id": agent})
        state["recovery_offered"] = True
    if not pending:
        return

    # 保留同批次的单次提醒。写回前在原项目和 PM 锁内复核刚刚登记的父 Stop，
    # 一旦有更新事件就留给后续观察。这里只提供核验提示，不消费原生凭据或结算任务。
    with _claude_ingress_lock(index.parent, deadline=deadline):
        inbox = _claude_inbox(index.parent)
        if inbox["last"] == observer.get("inbox_cursor") and _current_claude_stop(index, stop, inbox=inbox):
            _save(index.with_name(CLAUDE_OBSERVER_FILE), observer)
            return pending


def _drain_claude_inbox(root, pm_id, index, data, *, deadline=None):
    """按持久接收序号应用；一次保存批次和游标，再回收已应用的入口投影。"""
    slot = index.parent
    queued = _claude_inbox(slot)["events"]
    if not queued:
        return
    observer = _claude_observer_state(index)
    if not observer["batches"]:
        return
    cursor = observer.get("inbox_cursor", 0)
    for item in queued:
        number = item["number"]
        if number <= cursor:
            continue
        projection = item["projection"]
        if projection["hook_event_name"] != "Stop" or _current_claude_stop(index, projection):
            _apply_claude_projection(root, pm_id, data, observer["batches"], projection, number)
        observer["inbox_cursor"] = number
    if observer.get("inbox_cursor", 0) > cursor:
        _save(index.with_name(CLAUDE_OBSERVER_FILE), observer)
    with _claude_ingress_lock(slot, deadline=deadline):
        inbox = _claude_inbox(slot)
        inbox["events"] = [row for row in inbox["events"] if row["number"] > observer["inbox_cursor"]]
        _save(slot / CLAUDE_INBOX, inbox)


def _apply_claude_projection(root, pm_id, data, batches, projection, number):
    name = projection["hook_event_name"]
    cwd = Path(projection.get("cwd", root))
    if not cwd.is_relative_to(root):
        try:
            cwd = dispatch.physical_name(cwd, directory=True)
        except (ValueError, OSError):
            return
        if not execution_directory_registered(data, cwd):
            return
    candidates = []
    for state in batches.values():
        if state["conflict"] or state.get("delivery_conflict") or state["facts"].get("after_ingress", 0) >= number:
            continue
        target = state["facts"]["target"]
        try:
            facts, _ = _claude_active_facts(root, pm_id, state, target)
            snap, task = _claude_observation_task(root, data, target, allow_retired=True)
        except (ValueError, OSError):
            continue
        if name == "SubagentStop" and not _claude_accepts_background_observation(snap, task):
            continue
        if (name == "SubagentStop" and not cwd.is_relative_to(root)
                and not cwd.is_relative_to(Path(snap.descriptor["execution_roots"][task["id"]]))):
            continue
        if (name == "SubagentStop" and facts.get("resumed_agent") and not active(task)):
            continue
        if _claude_run(task) == facts["run"]:
            candidates.append((state, (task.get("agent_ref") or {}).get("agent_id")))
    # SendMessage 不会生成第二次 Agent 调用。仅将同一身份的新 Stop 投给本次
    # 预约后另行开启的批次，历史批次保留原终态，不能复写为本次结果。
    resumed = {state["facts"]["resumed_agent"]: state for state, bound in candidates
               if state["facts"].get("resumed_agent") == bound and bound}
    if name == "SubagentStop" and (state := resumed.get(projection["agent_id"])):
        previous = state["completion"]
        if previous and _claude_result_markers(previous) != _claude_result_markers(projection):
            state["conflict"] = True
        elif not previous:
            state["completion"] = _claude_projected_event(state, projection)
        state["inventory"] = None
        return
    if name == "PostToolUse":
        result = projection["tool_response"]
        matched = [state for state, agent in candidates if agent == result["agentId"]]
        if not matched:
            matched = [state for state, agent in candidates if agent is None]
        for state in matched:
            previous = state.get("launch") or state["completion"]
            if (len(matched) == 1 and previous is not None
                    and all(previous.get(key) == value for key, value in projection.items())):
                continue
            state["conflict"] = len(matched) != 1 or previous is not None
            state["inventory"] = None
            state["completion"] = state["launch"] = None
            if not state["conflict"]:
                field = "launch" if result["status"] == "async_launched" else "completion"
                event = projection
                stop = state.pop("writer_stop", None)
                if field == "completion" and stop and stop["agent_id"] == result["agentId"]:
                    markers = _claude_result_markers(stop)
                    if any(key in event and event[key] != value for key, value in markers.items()):
                        state["delivery_conflict"] = [stop, _claude_projected_event(state, event)]
                        continue
                    event = {**event, **markers}
                state[field] = _claude_projected_event(state, event)
    elif name == "SubagentStop":
        agent = projection["agent_id"]
        # 极短的子任务可先停止，发布凭据时仍强制核对原件实际绑定的同一 ID。
        matched = [state for state, bound in candidates if bound in (None, agent) and state["launch"]
                   and state["launch"]["tool_response"]["agentId"] == agent]
        if len(matched) == 1:
            state = matched[0]
            previous = state["completion"]
            markers = _claude_result_markers(projection)
            if previous is not None:
                previous_markers = _claude_result_markers(previous)
                if any(key in previous_markers and previous_markers[key] != value for key, value in markers.items()):
                    # 同一已关联批次的两条终态均保留。后到的回执不能覆盖先前的已核实标志，
                    # Writer、QA 与关闭均读取同一冲突事实，待原 PM 通过实际的新批次核对。
                    state["delivery_conflict"] = [previous, _claude_projected_event(state, projection)]
                    return
                if previous_markers and (not markers or markers == previous_markers):
                    if not markers:
                        state["inventory"] = None
                    return
            if previous is None or previous.get("hook_event_name") == "SubagentStop":
                # 没有原生事件编号，同一子实例的另一次真实 Stop 仍要更晚的父清单。
                # 持久入口的同一条目由游标去重，避免处理中断时重复登记。
                state["completion"] = _claude_projected_event(state, projection)
                state["inventory"] = None
        elif not matched and (markers := _claude_result_markers(projection)):
            foreground = [(state, bound) for state, bound in candidates if bound in (None, agent) and state["launch"] is None
                          and (state["completion"] is None or _claude_completion_agent(state["completion"]) == agent)]
            if len(foreground) == 1:
                state, bound = foreground[0]
                previous = state["completion"] or state.get("writer_stop")
                if previous and previous.get("agent_id", agent) == agent and any(
                        key in previous and previous[key] != value for key, value in markers.items()):
                    state["delivery_conflict"] = [previous, _claude_projected_event(state, projection)]
                    return
                if state["completion"] is None:
                    state["writer_stop"] = {"agent_id": agent, **markers}
                elif bound == agent and not _claude_result_markers(previous):
                    # 前台 Agent 首轮只返回 READY。绑定后 SendMessage 续办没有第二次
                    # Agent 返回，结果来自同批次、同一已绑定实例的 SubagentStop。
                    # 保留原调用身份，重新排序完成事件，首轮父 Stop 不能证明续办已结束。
                    state["completion"] = _claude_projected_event(state, {**previous, **markers})
                    state["inventory"] = None
    else:
        for state, agent in candidates:
            previous = state["completion"]
            if (previous is not None and previous.get("after_ingress", 0) < number
                    and (agent is None or _claude_completion_agent(previous) == agent)):
                observed = projection
                if state["launch"] is not None:
                    native = previous.get("native_ref")
                    sha = native["sha256"] if native else records.digest(_claude_projected_event_bytes(previous))
                    observed = {**projection, "completion_sha256": sha,
                                "completion_sequence": previous["sequence"],
                                "completion_observed_ns": previous["observed_ns"]}
                state["inventory"] = _claude_projected_event(state, observed)


def record_claude_notification(root, pm_id, target, reference):
    """登记同一 Agent SDK 已返回的单条后台成功通知，等待此后的原生 Stop。"""
    from lib.harness.settlement.closeout import (_claude_event, claude_notification_matches, closeout_host,
                                   evidence_path, relative_under)

    _, owner = closeout_host(pm_id, "claude")
    target = {**target, "record": str(dispatch.record_locator(target["record"], root=root))}
    deferred = {"status": "deferred", "reason": "claude_native_observation_unavailable"}
    with _index(root, pm_id, create=False) as (index, data), ExitStack() as locks:
        _drain_claude_inbox(root, pm_id, index, data)
        observer = _claude_observer_state(index)
        batches = observer["batches"]
        state = batches.get(_claude_batch_key(target))
        if state is None or state["conflict"] or state.get("launch") is None:
            return deferred
        facts, folder = _claude_active_facts(root, pm_id, state, target)
        snap, task = _claude_observation_task(root, data, target, allow_retired=True)
        if (_claude_run(task) != facts["run"] or not task.get("agent_ref")
                or not _claude_accepts_background_observation(snap, task)
                or relative_under(evidence_path(reference), folder) is None):
            return deferred
        launch = state["launch"]
        notice = _claude_event(reference)
        use = launch["tool_use_id"]
        if (notice.get("type") != "system" or notice.get("subtype") != "task_notification"
                or notice.get("session_id") != owner or notice.get("tool_use_id") != use):
            return deferred
        previous = state["completion"]
        if previous is not None and previous.get("native_ref") == reference:
            return {"status": "recorded", "batch_id": facts["batch_id"]}
        agent = task["agent_ref"]["agent_id"]
        uuid = notice.get("uuid")
        state["inventory"] = None
        if ((previous is not None and previous.get("hook_event_name") != "SubagentStop")
                or not isinstance(uuid, str) or not uuid.strip()
                or not claude_notification_matches(notice, launch, owner, agent)):
            state["conflict"] = True
            state["completion"] = None
            _save(index.with_name(CLAUDE_OBSERVER_FILE), observer)
            return deferred
        # 通知原字节只存于 PM 已提交的文件，私有批次仅记录独立引用及本次实际接收顺序。
        locks.enter_context(_claude_ingress_lock(index.parent, create=True,
                                                deadline=time.monotonic() + CLAUDE_OBSERVER_LOCK_SECONDS))
        state["completion"] = _claude_projected_event(state, {"native_ref": reference,
            "after_ingress": _claude_inbox(index.parent)["last"], "tool_use_id": use,
            "tool_response": {"agentId": agent, "status": "completed"},
            **_claude_result_markers(previous or {})})
        _save(index.with_name(CLAUDE_OBSERVER_FILE), observer)
        return {"status": "recorded", "batch_id": facts["batch_id"]}


def _claude_projected_event_bytes(event):
    return (json.dumps(event, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


def _write_claude_evidence(root, target, folder, batch, kind, name, event, registered):
    path = folder / f"claude-{kind}-{batch}-{event['sequence']}-{name}.json"
    body = _claude_projected_event_bytes(event)
    try:
        records.write_scratch_receipt(root, target["request_id"], str(path), body, handoff=SYSTEM_HANDOFF,
                                      registered_paths=registered)
    except FileExistsError:
        if records.read_record(path) != body:
            raise TaskGraphError("Claude observation original bytes changed") from None
    return {"path": str(path), "sha256": records.digest(body)}


def _claude_terminal_state(index, target):
    """查凭据与最终结算都只采用已按因果顺序应用的最新证据。"""
    observer = _claude_observer_state(index)
    state = observer["batches"].get(_claude_batch_key(target))
    if (state is None or state["conflict"] or state.get("delivery_conflict")
            or state["completion"] is None or state["inventory"] is None):
        return None
    inbox = _claude_inbox(index.parent)
    if inbox["last"] > observer.get("inbox_cursor", 0) or not _current_claude_stop(index, state["inventory"], inbox=inbox):
        return None
    return state


def claude_writer_completion(root, pm_id, index, data, target, task, verification_sha):
    """Read the current armed Writer delivery without consuming native closeout."""
    return _claude_delivery_completion(root, pm_id, index, data, target, task, "writer", verification_sha)


def claude_qa_completion(root, pm_id, index, data, target, task, expected):
    """Read the current armed Review delivery without consuming native closeout."""
    return _claude_delivery_completion(root, pm_id, index, data, target, task, "qa", expected)


def _claude_delivery_event(root, pm_id, index, data, target, task, *, read_only=False):
    from lib.delivery.writer_native_receipts import NativeResultPending
    from lib.harness.settlement.closeout import _claude_event, claude_notification_matches

    # 维护者不能替旧 PM 消费或持久化收件箱。未对账的事件由下方游标守卫保留。
    if not read_only:
        _drain_claude_inbox(root, pm_id, index, data)
    observer = _claude_observer_state(index)
    state = observer["batches"].get(_claude_batch_key(target))
    current = state is not None and state["facts"]["run"] == _claude_run(task)
    if current and (state["conflict"] or state.get("delivery_conflict")):
        raise TaskGraphError("conflicting native completion observations in the current Claude batch")
    completion = state["completion"] if current else None
    if (completion is None
            or _claude_completion_agent(completion) != task["agent_ref"]["agent_id"]
            or _claude_inbox(index.parent)["last"] > observer.get("inbox_cursor", 0)):
        raise NativeResultPending("await the current armed Claude foreground result or linked background completion")
    facts, folder = _claude_active_facts(root, pm_id, state, target)
    if "native_ref" in completion:
        if not claude_notification_matches(_claude_event(completion["native_ref"]), state["launch"],
                                           pm_id.partition(":")[2], task["agent_ref"]["agent_id"]):
            raise TaskGraphError("Claude notification no longer matches its native launch")
    return state, completion, facts, folder


def _check_claude_delivery_marker(completion, kind, expected):
    from lib.delivery.qa_native_receipts import require_marker
    from lib.delivery.writer_native_receipts import NativeResultPending

    if kind == "qa":
        require_marker(completion.get("qa_handoff"), expected)
    else:
        marker = completion.get("writer_verification_sha256")
        if marker is None:
            raise NativeResultPending("await this Writer verification in the armed Claude completion")
        if marker != expected:
            raise TaskGraphError("native Claude completion identifies a different Writer verification")


def check_claude_delivery_replay(root, pm_id, index, data, target, task, kind, expected):
    """Detect a contradictory current native fact without republishing observed evidence."""
    from lib.delivery.writer_native_receipts import NativeResultPending

    try:
        _, completion, _, _ = _claude_delivery_event(root, pm_id, index, data, target, task)
        _check_claude_delivery_marker(completion, kind, expected)
    except NativeResultPending:
        # 已消费的旧批次或尚未完成的新观察不撤销原件上已发布的结果；只有当前批次的
        # 明确冲突继续阻断。这样会话重开可读回回执，同时不会用不完整消息覆盖终态。
        return


def _claude_delivery_completion(root, pm_id, index, data, target, task, kind, expected):
    state, completion, facts, folder = _claude_delivery_event(root, pm_id, index, data, target, task)
    _check_claude_delivery_marker(completion, kind, expected)
    # 复用观察回执的物理目录和字节合同，只留本轮窄投影，后续 Stop 或重新 arming
    # 不需要复读原始对话，也不影响这次 Writer 结果证据的回读。
    references = {}
    with directory_lock(root, "project-task-pool-inventory"):
        registered = _registered_inventory(root, exclusive_request=(target["request_id"], data["pm"]))
        for field in ("launch", "completion"):
            if (event := state.get(field)) is not None:
                references[field] = _write_claude_evidence(root, target, folder, facts["batch_id"], kind, field, event, registered)
    return {"batch_id": facts["batch_id"], "sequence": completion["sequence"],
            **references,
            **({"notification": completion["native_ref"]} if "native_ref" in completion else {})}


def claude_observation(root, pm_id, target):
    """发布单次批次的窄证据，重复查看只核对先前写下的相同字节。"""
    from lib.harness.settlement.closeout import closeout_host

    closeout_host(pm_id, "claude")
    target = {**target, "record": str(dispatch.record_locator(target["record"], root=root))}
    with _index(root, pm_id, create=False) as (index, data):
        _drain_claude_inbox(root, pm_id, index, data)
        state = _claude_terminal_state(index, target)
        if state is None:
            return {"status": "deferred", "reason": "claude_native_observation_unavailable"}
        facts, folder = _claude_active_facts(root, pm_id, state, target)
        _, task = _claude_observation_task(root, data, target, allow_retired=True)
        completion, inventory = state["completion"], state["inventory"]
        if (_claude_run(task) != facts["run"]
                or (task.get("agent_ref") or {}).get("agent_id") != _claude_completion_agent(completion)):
            return {"status": "deferred", "reason": "claude_native_observation_unavailable"}
        # 持同一登记屏障复核请求独属，两个证据文件只创建在限定的槽内。
        with directory_lock(root, "project-task-pool-inventory"):
            registered = _registered_inventory(root, exclusive_request=(target["request_id"], data["pm"]))
            references = {}
            projected = [("completion", completion), ("inventory", inventory)]
            if "native_ref" in completion:
                from lib.harness.settlement.closeout import _claude_event
                references["completion"] = completion["native_ref"]
                _claude_event(references["completion"])
                projected.pop(0)
            if state["launch"] is not None:
                projected.append(("launch", state["launch"]))
            for name, event in projected:
                references[name] = _write_claude_evidence(root, target, folder, facts["batch_id"], "closeout", name, event, registered)
        details = {"pm_id": pm_id, "batch_id": facts["batch_id"],
                   "completion_observed_ns": completion["observed_ns"],
                   "inventory_observed_ns": inventory["observed_ns"], "inventory_evidence": references["inventory"]}
        if "launch" in references:
            details["launch_evidence"] = references["launch"]
        return {"status": "observed", "native_evidence": references["completion"], "claude_completion": details}


def _match_claude_batch(root, pm_id, index, target, task, receipt):
    """在原 PM 锁内只接收同一未消费批次的真实最新事件字节。"""
    from lib.harness.settlement.closeout import CLAUDE_COMPLETION

    state = _claude_terminal_state(index, target)
    details = receipt.get(CLAUDE_COMPLETION, {})
    if (state is None or state["facts"]["batch_id"] != details.get("batch_id")
            or state["facts"]["run"] != _claude_run(task)):
        return None
    _claude_active_facts(root, pm_id, state, target)
    completion = state["completion"]
    evidence = [("completion", receipt["native_evidence"]), ("inventory", details["inventory_evidence"])]
    if "native_ref" in completion:
        from lib.harness.settlement.closeout import _claude_event
        if completion["native_ref"] != receipt["native_evidence"]:
            return None
        _claude_event(completion["native_ref"])
        evidence.pop(0)
    if state["launch"] is not None:
        if "launch_evidence" not in details:
            return None
        evidence.append(("launch", details["launch_evidence"]))
    elif "launch_evidence" in details:
        return None
    for key, reference in evidence:
        if records.digest(_claude_projected_event_bytes(state[key])) != reference["sha256"]:
            return None
    return state


def supplement_qa_standards(root, pm_id, target, expected, proof, *, installed=None):
    """只允许当前 PM 对本池登记的原件补录同一位失败 Reviewer 的条款。"""
    from lib.harness.settlement.closeout import closeout_host
    from lib.harness.task_graph.cli import publish_task_update

    closeout_host(pm_id, installed)
    path = dispatch.record_locator(target["record"], root=root)
    expected = dispatch._sha(expected)
    with _index(root, pm_id, create=False) as (_, data):
        registered = _required_name(data["records"], str(path))
        snap = _snapshot(root, registered, expected)
        _check_binding(data["records"][registered], snap)
        path = Path(registered)
        task = next((task for task in snap.tasks if task["id"] == target["task_id"]
                     and task["request_id"] == target["request_id"] and task["task_type"] == "qa"), None)
        if task is None:
            raise TaskGraphError("standards supplement requires the exact registered Reviewer")
        if task["workflow_level"] == "Light":
            # 另一 PM 可登记同一原件用于观察。只有保存了这次实际准入的池才可补录。
            claim = _original_claim(data["records"], {**target, "record": registered}, None,
                                    action="Light QA standards supplement")
            if (task.get("claim_basis_sha256") != claim["previous_sha256"]
                    or task.get("claim_prior_state") != claim["prior_state"]):
                raise TaskGraphError("standards supplement requires the original PM's current Light QA claim")
        evidence = records.decode(records.read_record(proof))
        if not isinstance(evidence, dict) or set(evidence) != {"task_pack", "handoff"}:
            raise TaskGraphError("standards supplement proof requires the original pack and FAIL handoff references")
        patch = {"supplement_qa_standards": {**evidence, "reviewer_id": target["task_id"]}}
        return publish_task_update(path, root, snap.source, records.read_record(path), expected, patch,
                                   pool_operation=True)


def closeout(root, pm_id, request_id, preservation=None, *, installed=None):
    from lib.harness.settlement import closeout as task_closeout
    with _index(root, pm_id, create=False) as (_, data):
        return task_closeout.plan(root, pm_id, _closeout_snapshots(root, data, request_id), request_id,
                                  preservation, installed=installed)


def finish_closeout(root, pm_id, target, expected, observation, *, installed=None, handoff=SYSTEM_HANDOFF):
    """先登记精确实例的终态，再消费该请求已使用的一次性状态。"""
    result = _record_closeout(root, pm_id, target, expected, observation, installed=installed)
    if result["status"] == "deferred":
        return result
    # 原件已发布。清理是可重试的后续操作，失败也不能要求 PM 重放宿主停止或关闭。
    try:
        result["cleanup"] = _finish_temporary_state(root, pm_id, target["request_id"], installed=installed,
                                                     handoff=handoff)
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
        result["cleanup"] = {"status": "deferred", "reason": "temporary_state_unavailable", "error": str(exc)}
    return result


def _record_closeout(root, pm_id, target, expected, observation, *, installed):
    from lib.harness.settlement import closeout as task_closeout
    from lib.harness.task_graph.cli import publish_task_update

    host, _ = task_closeout.closeout_host(pm_id, installed)
    expected = dispatch._sha(expected)
    receipt = records.decode(records.read_record(observation))
    if not isinstance(receipt, dict) or not isinstance(receipt.get("preservation"), dict):
        raise TaskGraphError("closeout requires a native terminal observation and preservation receipt")
    proof = dispatch.record_locator(receipt["preservation"].get("path"), root=root, allow_storage=True)
    path = dispatch.record_locator(target["record"], root=root)
    with _index(root, pm_id, create=False) as (index, data), ExitStack() as locks:
        path = Path(_required_name(data["records"], str(path)))
        target = {**target, "record": str(path)}
        snapshots = _closeout_snapshots(root, data, target["request_id"])
        for snap, task in task_closeout.request_tasks(snapshots, target["request_id"]):
            if snap.descriptor["path"] != str(path) or task["id"] != target["task_id"]:
                continue
            recorded = snap.source.get(task_closeout.FIELD, {}).get(task["id"])
            if recorded is not None:
                history = task_closeout.observations(recorded)
                if task["agent_ref"]["host"] != host:
                    raise TaskGraphError("closeout requires the current native host for this exact instance")
                if receipt in history:
                    # 响应丢失后的同一观察不再写原件。清理仍从当前登记和验收重新核对。
                    if _settled_snapshot(root, pm_id, snap):
                        entry = data["records"][str(path)]
                        footprint = occupancy_footprint(snap, settled=True)
                        if entry.get("footprint") != footprint:
                            entry["footprint"] = footprint
                            _save(index, data)
                        resource_ledger.settle(root, str(path), snap.descriptor["sha256"])
                    return {"updated": False, "sha256": snap.descriptor["sha256"],
                            "status": receipt["outcome"], "agent_ref": task["agent_ref"], "agent_retired": True}
                if not task_closeout.can_confirm(history[-1], receipt):
                    raise TaskGraphError("closeout already carries a different terminal observation")
            break
        else:
            raise TaskGraphError("closeout target is no longer eligible at this record SHA")
        plan = task_closeout.plan(root, pm_id, snapshots, target["request_id"], proof, installed=installed)
        matching = [item for item in plan["targets"]
                    if item["record"] == str(path) and item["task_id"] == target["task_id"]]
        if not matching or matching[0]["sha256"] != expected:
            raise TaskGraphError("closeout target is no longer eligible at this record SHA")
        reference = matching[0]["agent_ref"]
        cleared = task_closeout.terminal(receipt, reference, plan["preservation"], pm_id=pm_id)
        if any(records.same_record(task_closeout.evidence_path(item), path) for item in task_closeout.native_sources(receipt)):
            raise TaskGraphError("native closeout evidence must be independent from the task original")
        reason = None
        if receipt["outcome"] == "completed":
            _drain_claude_inbox(root, pm_id, index, data)
            # 串行化入口登记和原件结算。应用后如果又有投影到达，共用复核会拒绝本次结算。
            locks.enter_context(_claude_ingress_lock(index.parent, create=True,
                                                    deadline=time.monotonic() + CLAUDE_OBSERVER_LOCK_SECONDS))
            if "batch_id" not in receipt[task_closeout.CLAUDE_COMPLETION] or _match_claude_batch(
                    root, pm_id, index, target, task, receipt) is None:
                reason = "claude_native_observation_unavailable"
            elif not cleared:
                reason = "claude_background_not_clear"
        elif not task_closeout.codex_terminal_observed(receipt, reference, pm_id=pm_id):
            reason = "native_terminal_unconfirmed"
        if reason:
            # 清理证据未获证或已过期，保留原状态及后续登记机会。
            return {"updated": False, "sha256": expected, "status": "deferred", "agent_ref": reference,
                    "cleanup": {"status": "deferred", "reason": reason}}
        # 独立设计交付不经过 Writer→QA。原 PM 核实终态后、退役与清理之前归档当前设计签收。
        if task.get("surface_kind") == "design_ui" and installed in {"codex", "claude"}:
            from lib.harness.dispatch import task_delivery
            grant = task_delivery._read(index, reference)
            if grant and "acceptance_slot" in grant["facts"]:
                facts = grant["facts"]
                claim = _original_claim(data["records"], target, None, action="design closeout")
                if (facts["identity"]["target"] != target or facts["identity"]["claim"] != claim
                        or facts["identity"]["agent_ref"] != reference or facts["identity"]["role"] != task["role"]
                        or facts["revision"] != [task.get("task_revision"), task.get("qa_review_revision")]
                        or installed == "codex" and os.environ.get("CODEX_THREAD_ID") != pm_id.partition(":")[2]):
                    raise TaskGraphError("design acceptance differs from the original binding")
                task_delivery.archive_acceptance(index, reference, grant)
        body = records.read_record(path)
        patch = {"tasks": {target["task_id"]: {"set": {"agent_retired": True}}}}
        updated = publish_task_update(path, root, records.decode(body), body, expected, patch,
                                      pool_operation=True, native_closeout=(target["task_id"], receipt))
        current = _snapshot(root, str(path), updated["sha256"])
        _check_binding(data["records"][str(path)], current)
        if _settled_snapshot(root, pm_id, current):
            data["records"][str(path)]["footprint"] = occupancy_footprint(current, settled=True)
            _save(index, data)
            resource_ledger.settle(root, str(path), updated["sha256"])
        return {**updated, "status": receipt["outcome"], "agent_ref": matching[0]["agent_ref"],
                "agent_retired": True}


def _cleanup_originals(registered):
    return [(record_storage(path), records.decode(records.read_record(path))) for path in sorted(registered)]


def cleanup_unregistered(root, request_id, *, remove_all, dry_run, keep, expected, handoff):
    """旧入口继续处理未登记资源；不能代替已登记请求的正式验收及保全。"""
    from lib.harness.settlement import closeout as task_closeout
    from lib.hosts.handoff import validated_scratch_slot

    if remove_all and request_id is not None:
        raise TaskGraphError("cleanup-scratch accepts either --request-id or --all, not both")
    if not remove_all and request_id is None:
        raise TaskGraphError("cleanup-scratch requires --request-id <id> or --all")
    with _cleanup_inventory(root) as registered:
        if remove_all and registered or any(request_id in requests for requests in registered.values()):
            raise TaskGraphError("registered request scratch cleanup requires its exact --request-id and --pm-id")
        if not remove_all and registered:
            slot = validated_scratch_slot(request_id)
            target = handoff.cleanup_base(root, slot) / slot
            if task_closeout.keep_scratch(target, _cleanup_originals(registered), ()):
                raise TaskGraphError("scratch is referenced by a registered task original")
            require_registered_scratch_keeps(target, (), (record_storage(path) for path in registered))
        return records.cleanup_scratch(root, request_id, remove_all=remove_all, dry_run=dry_run,
                                       keep=keep, expected=expected, handoff=handoff)


def _completed_child(index, data, owner, snap, task, receipt, observed):
    """没有 close 工具时只认已签收线程最后一轮的原始 task_complete 行。"""
    from lib.delivery import writer_native_receipts as native
    from lib.harness.dispatch import host_events, task_delivery

    ref = task["agent_ref"]
    grant = task_delivery._read(index, ref, historical_claim=task.get("claim_basis_sha256"))
    if not grant or "authorization" not in grant or not grant["accepted"]:
        return False
    facts = grant["facts"]
    identity = facts["identity"]
    target = {"record": snap.descriptor["path"], "request_id": task["request_id"], "task_id": task["id"]}
    claim = _original_claim(data["records"], target, None, action="closeout")
    if (ref["host"] != "codex" or not task.get("agent_retired")
            or identity["target"] != target or identity["claim"] != claim
            or any(identity[key] != data[key] for key in ("project", "project_node", "pm"))
            or not re.fullmatch(native.CODEX_THREAD_ID, facts["thread"])
            or facts["revision"] != [task.get("task_revision"), task.get("qa_review_revision")]):
        return False
    thread = facts["thread"]
    children = host_events._child_rollouts(thread)
    if len(children) != 1:
        return False
    path, = children
    observed[thread] = (path, records._scratch_metadata(path.lstat()))
    workspace = Path(snap.descriptor["execution_roots"][task["id"]])
    final, proof = native.codex_completed_turn(path, owner, ref["agent_id"], workspace)
    return (bool(final) and not final.startswith("## Native startup")
            and proof["event_sha256"] == receipt["native_evidence"]["sha256"])


def _verified_cursor_peers(root, pm_id, index, data, request, snapshots, completed):
    """相邻请求均已核验时返回其任务，否则保留共享游标。退役不会释放线程容量，不能用 settled 位替代当前终态核验。"""
    from lib.harness.settlement import closeout as task_closeout

    entries = data["records"]
    if any(entry.get("preparations") for entry in entries.values()):
        return None
    siblings = {member["request"] for entry in entries.values() for member in entry["members"].values()}
    # 当前请求已锁定并核对含声明的全部 Full 原件。只补读尚未覆盖的相邻单包，
    # 避免为每个历史请求重复校验整池，或把后续版本文档当作它的交付改动。
    known = {snap.descriptor["path"] for snap in snapshots}
    others, errors = _read_pool(root, {p: e for p, e in entries.items() if p not in known}, validate_ready=False)
    if errors:
        raise TaskGraphError(f"cannot verify parent cursor users: {errors}")
    snapshots = [*snapshots, *others]
    peers = []
    for other in sorted(siblings - {request}):
        if _request_scope_errors(root, entries, snapshots, other):
            return None
        rows = task_closeout.request_tasks(snapshots, other)
        if task_closeout.parent_cursor_blocker(root, pm_id, index, rows, completed):
            return None
        # 核对历史登记及封存字节，不向相邻请求授予当前工作区的任何写权限。
        for original in {snap.descriptor["path"] for snap, _ in rows}:
            document_policy._baseline(root, data, original, entries[original], other)
        task_closeout.verify_preservation(rows, pm_id=pm_id)
        peers.extend(rows)
    return peers


def _closeout_markers(root, pm_id, index, data, rows):
    """临时交接与游标锚都按首次派发修订定位，后续修订不能另认领同名文件。"""
    from lib.harness.dispatch import host_events

    for snap, task in rows:
        claim = data["records"][snap.descriptor["path"]].get("claims", {}).get(task["id"])
        if not claim or not task.get("agent_ref"):
            continue
        preparation = read_writer_preparation(index, claim)
        initial = {**task, "task_revision": preparation["task_revision"]} if preparation else task
        yield host_events._dispatch_marker(root, pm_id, claim, initial)


def _prebind_candidates(root, index, request, markers, handoff, locks):
    from lib.hosts.handoff import validated_scratch_slot

    folder = handoff.current_base(root) / validated_scratch_slot(request)
    pool = locks.enter_context(_state_directory(index.parent, create=False))
    pending = []
    for marker in markers:
        pin = index.with_name(marker + "-pre-bind.json")
        if os.path.lexists(pin):
            stamp = records._scratch_metadata(pin.lstat())
            path = folder / pin.name
            saved = _read_prebind_pin(pin, path)
            if os.path.lexists(path):
                base = locks.enter_context(records._scratch_base_directory(folder.parent))
                slot = locks.enter_context(records._scratch_directory(folder.name, parent=base))
                _private(slot)
                if record_storage(path, root=root) != path or records.digest(_private_body(path)) != saved["sha256"]:
                    raise TaskGraphError("pre-bind file changed or became a durable original")
                pending.append((slot, path, tuple(saved["metadata"])))
            pending.append((pool, pin, stamp))
    return pending


def _cursor_candidates(root, owner, index, markers, locks):
    from lib.harness.dispatch import native_evidence

    cache = index.parent / "codex-parent"
    scan = locks.enter_context(_state_directory(cache, create=False))
    locks.enter_context(directory_lock(cache, "codex-parent-scan", deadline=time.monotonic() + 2))
    pending = []
    for marker in markers:
        anchor = native_evidence._read(native_evidence._binding_anchor(index, marker))
        if not anchor:
            continue
        scope = {"version": 1, "owner": owner, "root": str(root), "node": _node(root)}
        parent = native_evidence.bound_parent(index, marker)
        if anchor["binding"] != {**scope, "marker": marker, "parent": parent} or parent not in anchor["prefixes"]:
            raise TaskGraphError("Codex scan binding scope changed")
        for source, prefix in anchor["prefixes"].items():
            path = cache / ("cursor-" + native_evidence._fingerprint(source) + ".json")
            if not os.path.lexists(path):
                continue
            stamp = records._scratch_metadata(path.lstat())
            cursor = native_evidence._read(path)
            if (not cursor or set(cursor) != {"scope", "sha256", "locations", "end"}
                    or cursor["scope"] != {**scope, "path": source, "file": prefix["file"]}
                    or type(cursor["end"]) is not int or cursor["end"] < prefix["end"]
                    or not isinstance(cursor["locations"], list)
                    or any(type(pos) is not int or not 0 <= pos < cursor["end"] for pos in cursor["locations"])
                    or cursor["end"] == prefix["end"] and cursor["sha256"] != prefix["sha256"]
                    or cursor["locations"] and native_evidence._fingerprint(
                        cursor["locations"][:prefix["count"]]) != prefix["locations_sha256"]
                    or not re.fullmatch("[0-9a-f]{64}", str(cursor["sha256"]))):
                raise TaskGraphError("unverified Codex parent scan cache")
            pending.append((scan, path, stamp))
    return list(dict.fromkeys(pending))


def _check_temporary(candidate):
    directory, path, stamp = candidate
    info = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or not os.path.samestat(os.fstat(directory), path.parent.lstat())):
        raise TaskGraphError("unsafe temporary file")
    records._check_scratch_entry(info, stamp, path.name, {})


def _finish_temporary_state(root, pm_id, request, *, installed, handoff):
    """原件结算后独立重试。锁顺序与手工清理一致，先完整预检再逐项核对节点。"""
    from lib.harness.dispatch import host_events
    from lib.harness.settlement import closeout as task_closeout

    identity = task_closeout.closeout_host(pm_id, installed)
    removed = 0
    with _index(root, pm_id, create=False) as (index, data), ExitStack() as locks:
        try:
            registered = locks.enter_context(_cleanup_inventory(root, exclusive_request=(request, data["pm"])))
        except SharedRequestScratch:
            # 收尾已登记，跨 PM 同名槽没有可独占处置的内容。损坏或锁冲突仍走 deferred。
            return {"status": "skipped", "reason": "shared_request_scratch", "removed_files": 0}
        snapshots = _closeout_snapshots(root, data, request)
        rows = task_closeout.request_tasks(snapshots, request)
        observed = {}

        def completed(snap, task, receipt):
            return _completed_child(index, data, identity[1], snap, task, receipt, observed)

        blocker = task_closeout.cleanup_blocker(root, rows, identity, automatic=True, completed_turn=completed)
        if blocker:
            return {"status": "deferred", "reason": blocker}

        def remove_group(pending):
            nonlocal removed
            if not pending:
                return None
            # 既核对本请求验收链，也保留其他已登记原件中的显式引用及保全清单。
            names = {path.name.casefold() for _, path, _ in pending}
            for original, source in _cleanup_originals(registered):
                for text in task_closeout._preserved_references(source, original):
                    if any(name in text.casefold() for name in names):
                        return {"status": "deferred", "reason": "temporary_state_referenced", "removed_files": removed}
            for candidate in pending:
                _check_temporary(candidate)
            task_closeout.verify_preservation(rows, pm_id=pm_id)
            for thread, (child, stamp) in observed.items():
                if host_events._child_rollouts(thread) != [child] or records._scratch_metadata(child.lstat()) != stamp:
                    raise TaskGraphError("Codex child changed during closeout")
            for candidate in pending:
                directory, path, _ = candidate
                _check_temporary(candidate)
                os.unlink(path.name, dir_fd=directory)
                removed += 1
                os.fsync(directory)
            return None

        try:
            # 两组各自完整预检。本请求交接副本不依赖相邻实例的终态、验收或游标，
            # 但任何登记原件和保全清单都可能引用它们，故仍在原锁内逐组复核。
            markers = tuple(_closeout_markers(root, pm_id, index, data, rows))
            blocked = remove_group(_prebind_candidates(root, index, request, markers, handoff, locks))
            if blocked:
                return blocked
            if identity[0] == "codex" and os.path.lexists(index.parent / "codex-parent"):
                # 最后结算的请求可能没有自己的游标，或已经换到另一父段。
                # 仅复用本次锁内逐一核验过的首次派发锚，绝不按目录通配清除。
                peers = _verified_cursor_peers(root, pm_id, index, data, request, snapshots, completed)
                if peers is not None:
                    anchors = (*markers, *_closeout_markers(root, pm_id, index, data, peers))
                    blocked = remove_group(_cursor_candidates(root, identity[1], index, anchors, locks))
                    if blocked:
                        return blocked
            result = _consume_claude_batches(root, pm_id, index, request, rows, identity)
        except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
            return {"status": "deferred", "reason": "temporary_state_unavailable",
                    "removed_files": removed, "error": str(exc)}
        if removed:
            result = {"status": "applied", "removed_files": removed + result["removed_files"],
                      "removed_observation_batches": result.get("removed_observation_batches", 0)}
        return result


def _consume_claude_batches(root, pm_id, index, request, rows, identity):
    from lib.harness.settlement import closeout as task_closeout

    confirmed_batches = {}
    if identity[0] == "claude":
        for snap, task in rows:
            if not task.get("agent_ref"):
                continue
            locator = {"record": snap.descriptor["path"], "request_id": request, "task_id": task["id"]}
            history = task_closeout.observations(snap.source[task_closeout.FIELD][task["id"]])
            # 后续 closed/stopped 加强终态，原已验收的完成批次仍属于这个请求。
            for receipt in history:
                batch_id = receipt.get(task_closeout.CLAUDE_COMPLETION, {}).get("batch_id")
                if batch_id:
                    confirmed_batches[_claude_batch_key(locator)] = (batch_id, locator, _claude_run(task))
    skipped = {"status": "skipped", "reason": "no_owned_temporary_state", "removed_files": 0}
    if not confirmed_batches:
        return skipped
    state = _claude_observer_state(index)
    batches = state["batches"]
    remaining = dict(batches)
    for key, (batch_id, locator, run) in confirmed_batches.items():
        batch = batches.get(key)
        facts = batch["facts"] if batch is not None else {}
        if facts.get("batch_id") == batch_id and facts.get("run") == run:
            _claude_active_facts(root, pm_id, batch, locator)
            del remaining[key]
    if len(remaining) == len(batches):
        return skipped
    task_closeout.verify_preservation(rows, pm_id=pm_id)
    observer = index.with_name(CLAUDE_OBSERVER_FILE)
    removed = 0
    if remaining:
        _save(observer, {**state, "batches": remaining})
    else:
        with _claude_ingress_lock(index.parent, create=True, deadline=time.monotonic() + CLAUDE_OBSERVER_LOCK_SECONDS):
            inbox = _claude_inbox(index.parent)
            if inbox["events"] or inbox["last"] > state.get("inbox_cursor", 0):
                raise TaskGraphError("Claude observation advanced during closeout")
            for name in (CLAUDE_INBOX, CLAUDE_STOP_FILE, CLAUDE_OBSERVER_FILE):
                file = index.with_name(name)
                if _private_body(file) is not None:
                    file.unlink()
                    removed += 1
            _sync_directory(observer.parent)
    return {"status": "applied", "removed_observation_batches": len(batches) - len(remaining),
            "removed_files": removed}


def cleanup_request(root, pm_id, request_id, *, dry_run, keep, expected, handoff, installed=None):
    """显式快照清理继续核对原件、归属及保全。"""
    from lib.harness.settlement import closeout as task_closeout
    from lib.hosts.handoff import validated_scratch_slot

    identity = task_closeout.closeout_host(pm_id, installed)
    slot = validated_scratch_slot(request_id)
    target = handoff.cleanup_base(root, slot) / slot
    scope = (request_id, records.digest(pm_id.encode("utf-8")))
    with (_index(root, pm_id, create=False) as (_, data),
          _cleanup_inventory(root, exclusive_request=scope) as registered):
        rows = task_closeout.request_tasks(_closeout_snapshots(root, data, request_id), request_id)
        blocker = task_closeout.cleanup_blocker(root, rows, identity, automatic=False)
        if blocker == "native_retirement_unrecorded":
            raise TaskGraphError("request cannot be cleaned before accepted instances are retired")
        if blocker:
            raise TaskGraphError("request cannot be cleaned: " + blocker)
        originals = _cleanup_originals(registered)
        selected = {record_storage(Path(snap.descriptor["path"])) for snap, _ in rows}
        # 用已登记定位识别其他请求，即使该原件已有槽外持久权威。
        for locator, (path, source) in zip(sorted(registered), originals, strict=True):
            requests = {task["request_id"] for task in dispatch.authoritative_tasks(source)}
            relative = task_closeout.relative_under(locator, target)
            if (relative is not None and (path not in selected or requests != {request_id})
                    or request_id in requests and path not in selected):
                raise TaskGraphError("scratch request ownership overlaps another registered original")
        kept = task_closeout.keep_scratch(target, originals, records._scratch_keep_paths(keep))
        require_registered_scratch_keeps(target, kept, (path for path, _ in originals))
        return records.cleanup_scratch(root, request_id, dry_run=dry_run, keep=kept,
                                       expected=expected, handoff=handoff)


@contextmanager
def registered_delivery(root: Path, pm_id: str, graph: dict):
    """绑定当前 PM 登记的唯一请求图。交付者只在最终发布时短暂持有同一对池锁和原件锁。"""
    request = graph.get("request_id")
    with _index(root, pm_id, create=False) as (_, data):
        matches = [(path, entry) for path, entry in data["records"].items()
                   if entry["kind"] == "graph" and entry["request"] == request]
        if not isinstance(request, str) or len(matches) != 1:
            raise TaskGraphError("delivery requires this PM's unique registered request graph")
        path, entry = matches[0]
        with records._publication_lock(record_storage(Path(path), root=root)):
            _verify_persisted_entry(root, path, entry)
            snap = _snapshot(root, path)
            _check_binding(entry, snap)
            # 对象字段顺序可以不同；JSON 类型必须相同，不能照 Python 相等规则把 true 当作 1。
            if json.dumps(snap.source, sort_keys=True) != json.dumps(graph, sort_keys=True):
                raise TaskGraphError("delivery graph differs from the current registered original")
            yield snap


def _manifest(root, snapshots, capacity):
    return {"schema_version": 1, "project_root": str(root),
            "records": [snap.descriptor for snap in snapshots], "capacity": capacity}



def check_handoff(root: Path, pm_id: str, original: Path, expected: str) -> None:
    """将本次导出的真实原件与池内冻结的领取版本对应；同字节复制品也不能借用回执。"""
    path = str(dispatch.record_locator(str(original.absolute()), root=root))
    root = dispatch._project_directory(str(root))
    with _index(root, pm_id, create=False) as (_, data):
        path = _required_name(data["records"], path)
        entry = data["records"][path]
        snap = _snapshot(root, path, expected)
        _check_binding(entry, snap)
        if not entry.get("prototype_claim") or entry["prototype_claim"] != snap.tasks[0].get("claim_basis_sha256"):
            raise TaskGraphError("prototype requires its recorded admission in this PM task pool")


def bind(root: Path, pm_id: str, receipt: dict, reference: dict, *,
         policy: DispatchPolicy = DEFAULT_DISPATCH, lock_deadline: float | None = None,
         check_observation=None) -> dict:
    """拿到真实宿主回执后把 ID 写回原件，允许同图无关更新及在途撤回。

    池锁串行化同一 PM 的两个绑定，先检索已登记原件中的历史身份，再走原 update
    的 CAS 和首次绑定校验。丢失回包时重试同一绑定保持幂等，不触发宿主创建。
    """
    _, result = _bind_claim(root, pm_id, dispatch.claim_target(receipt), reference, policy, receipt,
                            lock_deadline=lock_deadline, check_observation=check_observation)
    return result


def bind_registered_claim(root: Path, pm_id: str, target: dict, reference: dict, *,
                          policy: DispatchPolicy) -> tuple[str, dict]:
    """从当前 PM 持久索引取同一目标的原领取回执。返回绑定前 SHA 与正式绑定结果。"""
    return _bind_claim(root, pm_id, target, reference, policy, receipt=None)


def _original_claim(entries, target, supplied, *, action):
    entry = _require_entry(entries, target["record"])
    original = entry.get("claims", {}).get(target["task_id"])
    if original is None or dispatch.claim_target(original) != target:
        raise TaskGraphError(f"{action} requires the original claim receipt stored for this target")
    if supplied is not None and supplied.get("dispatch_marker") != original.get("dispatch_marker"):
        raise TaskGraphError(f"{action} requires the original claim receipt and its dispatch marker")
    if supplied is not None and supplied != original:
        raise TaskGraphError(f"{action} requires the original claim receipt stored for this target")
    return original


def _bind_claim(root, pm_id, target, reference, policy, receipt, *, lock_deadline=None, check_observation=None, reuse=None):
    from lib.harness.settlement.closeout import closeout_host

    validate_reference(reference)
    host, native_pm = closeout_host(pm_id)
    if reference["host"] != host or reference["agent_id"] == native_pm:
        raise TaskGraphError("binding requires a distinct native child of the current PM host")
    path = str(dispatch.record_locator(target["record"], root=root))
    with _index(root, pm_id, create=False, lock_deadline=lock_deadline) as (index, data):
        if receipt is None:
            # 查池可使用同一物理原件的别名，原领取和宿主标记始终使用登记时的拼写。
            path = _required_name(data["records"], path)
            target = {**target, "record": path}
        receipt = _original_claim(data["records"], target, receipt, action="binding")
        snapshots, errors = _read_pool(root, data["records"])
        if errors and any(row["status"] == "occupancy_unknown" and row["occupancy_scope"] == "unbounded"
                          for row in _pool_recovery_rows(root, data, loaded=(snapshots, errors))):
            raise TaskGraphError(f"binding requires every registered original: {errors}")
        selected = None
        prepared = read_writer_preparation(index, receipt)
        if (prepared or {}).get("reuse") != reuse or reuse and reuse["agent_ref"] != reference:
            raise TaskGraphError("reserved native instance requires prepare-agent recovery")
        for snap in snapshots:
            for task in snap.tasks:
                if (snap.descriptor["path"] == path and task["request_id"] == target["request_id"]
                        and task["id"] == target["task_id"]):
                    selected = task, snap.descriptor["sha256"]
                    if reuse and not task.get("agent_ref"):
                        if (errors or native_reuse.choose(root, pm_id, index, data, snapshots, snap, task,
                                                         prepared["launch"]) != reuse):
                            raise TaskGraphError("reserved native completion changed; inspect the original")
                elif task.get("agent_ref") == reference and (not reuse or active(task)):
                    raise TaskGraphError("native ID is already bound to another registered task")
        if selected is None:
            raise TaskGraphError("claim target does not identify a registered task")
        task, sha = selected
        before = sha
        policy.require_current_claim(task, receipt)
        native_receipt = _host_claim_receipt(task, receipt)
        reject_unexpected_marker(task, native_receipt)
        if (task.get("claim_basis_sha256") != receipt["previous_sha256"]
                or task.get("claim_prior_state") != receipt["prior_state"]):
            raise TaskGraphError("binding requires the current task's original claim receipt")
        # 领取原件中的宿主字段由实体包在准入 CAS 写入。仅持有读取到的当前回执或
        # 提供一个可用的子 ID 不构成首次绑定证明；同一领取和已提交绑定仍可回读。
        if creation_host := task.get("native_creation_host"):
            if creation_host != host:
                raise TaskGraphError("current managed claim requires its original native host")
            if task.get("agent_ref") is None and check_observation is None and not reuse:
                raise TaskGraphError("current managed claim requires verified native creation via host-event creation")
        if check_observation is not None:
            check_observation(task)
        read_writer_preparation(index, receipt)
        _check_agent_binding(task, reference)
        body = records.read_record(Path(path))
        if records.digest(body) != sha:
            raise TaskGraphError("record changed before binding; inspect the existing native result")
        payload = records.decode(body)
        from lib.harness.task_graph.cli import is_standalone_prototype, publish_task_update
        # 重试已绑定结果也须确认本池的同一领取，禁止未经准入的外来副本借幂等
        # 返回一条成功绑定的假回执。查询池时仍可如实看到外来原件已有的状态。
        if is_standalone_prototype(payload) and data["records"][path].get("prototype_claim") != receipt["previous_sha256"]:
            raise TaskGraphError("binding requires the prototype claim recorded by this PM pool")
        policy.check_binding(root, target, task, native_receipt, reference,
                             lambda: dispatch.execution_root(payload, task, root))
        if task.get("agent_ref") != reference:
            patch = {"tasks": {task["id"]: {"set": {"agent_ref": reference}}}}
            edge = reuse.get("history_tail", reuse) if reuse else None
            predecessor = edge["claim"] if edge and edge["previous"]["record"] == path else None
            updated = publish_task_update(Path(path), root, payload, body, sha, patch, pool_operation=True,
                                          native_predecessor=predecessor)
            sha = dispatch._sha(updated["sha256"])
        return before, {"status": "bound", "target": target, "agent_ref": reference, "sha256": sha}


@contextmanager
def registered_task_reader(root: Path, pm_id: str, target: dict, *, recover: bool = False,
                           validate_snapshot: Callable[[dict, Path], None] | None = None):
    """锁定本 PM 的登记并按 SHA 读取原件，历史恢复可传入等价的原件校验。"""
    from lib.harness.task_graph.cli import is_standalone_prototype

    with _index(root, pm_id, create=False) as (_, data):
        path = _required_name(data["records"], target["record"])
        entry = data["records"][path]
        if recover:
            _verify_persisted_entry(root, path, entry)

        def read(expected=None):
            snap = (_snapshot(root, path, expected) if validate_snapshot is None
                    else _snapshot(root, path, expected, validate_snapshot=validate_snapshot))
            _check_binding(entry, snap)
            task = _selected_task(snap, target)
            if is_standalone_prototype(snap.source) and (
                not entry.get("prototype_claim") or entry["prototype_claim"] != task.get("claim_basis_sha256")
            ):
                raise TaskGraphError("operation requires the prototype claim recorded by this PM pool")
            return snap, task

        yield read


def preflight_qa_projection(root: Path, pm_id: str, target: dict, expected: str, document: str,
                            reviewed: dict, after_image: dict, *, installed=None) -> dict:
    """Check the current registered Full QA original without modifying it or the project."""
    from lib.harness.qa.projection import preflight_projection
    from lib.harness.settlement.closeout import closeout_host

    closeout_host(pm_id, installed)  # Matches the owner's host namespace, not the shell caller's identity.
    with registered_task_reader(root, pm_id, target) as read:
        snap, qa = read(expected)
        original = Path(snap.descriptor["path"])
        if str(original) != target["record"] or snap.descriptor["execution_roots"][qa["id"]] != str(root):
            raise TaskGraphError("QA projection preflight requires the exact registered single-tree original")
        with records._publication_lock(record_storage(original, root=root)):
            owner = records.digest(pm_id.encode("utf-8"))
            members = [
                (index["pm"], name, task_id, member["type"])
                for index in _inventories(root)
                for name, entry in index["records"].items()
                for task_id, member in entry["members"].items()
                if member["request"] == target["request_id"] and "qa_batch_parent" not in member
            ]
            reviewers = [(name, task_id) for _, name, task_id, kind in members if kind == "qa"]
            if {pm for pm, *_ in members} != {owner} or reviewers != [(str(original), qa["id"])]:
                raise TaskGraphError("QA projection preflight requires one original Reviewer in the registered PM pool")
            if records.digest(records.read_record(original, root=root)) != expected:
                raise TaskGraphError("record fingerprint changed during QA projection preflight")
            operation = preflight_projection(snap.source, qa, root, original, document, reviewed, after_image)
            if records.digest(records.read_record(original, root=root)) != expected:
                raise TaskGraphError("record fingerprint changed during QA projection preflight")
    return {"status": "validated", "record": {"path": str(original), "sha256": expected},
            "document": {"path": document, "sha256": reviewed["sha256"]}, "after_image": after_image,
            "patch": {"tasks": {qa["id"]: {"record_qa_projection": operation}}}}


def _selected_task(snapshot: Snapshot, target: dict) -> dict:
    for task in snapshot.tasks:
        if task["id"] == target["task_id"] and task["request_id"] == target["request_id"]:
            return task
    raise TaskGraphError("target does not identify a registered task")


def _registration_errors(root, unregistered):
    for path, entry in unregistered.items():
        if entry is None:
            yield {"record": path, "title": None, "error": "missing registered original in current PM index"}
            continue
        reason = "missing project registration for indexed original"
        try:
            _verify_persisted_entry(root, path, entry)
        except (ValueError, OSError) as invalid:
            reason = str(invalid)
        yield {"record": path, "title": entry["title"], "error": reason}


def view(root: Path, pm_id: str, *, path: str | None, query: str | None, capacity: dict | None) -> dict:
    try:
        observations = execution_slots.inspect_releases(root, pm_id)
    except resource_ledger.MissingRegistration:
        # 缺失登记时没有可信的归还观察。只读视图仍逐项列明，不能缩减未知占用。
        observations = {}
    unregistered = {}
    with _index(root, pm_id, create=False, shared=True, unregistered=unregistered) as (index, data):
        entries = data["records"]
        if path and path not in unregistered:
            path = _required_name(entries, path)
        # 带容量时即使筛了单条也对完整池计算。筛选只影响返回的任务行，不能从
        # 资源占用中漏掉另一个原图或同一请求的其他成员。
        snapshots, errors = _read_pool(root, entries, selected=path if capacity is None else None)
        errors.extend(_registration_errors(root, unregistered))
        executions = execution_slots.project(index, data, snapshots, observations)
        words = query.casefold().split() if query else []
        rows = []
        for snap in snapshots:
            location = snap.descriptor["path"]
            if path and location != path:
                continue
            title = entries[location]["title"]
            for task in snap.tasks:
                fields = [title or "", task.get("goal", ""), task["request_id"], task["id"], task["agent_alias"]]
                if not all(word in " ".join(fields).casefold() for word in words):
                    continue
                row = {"record": location, "request_id": task["request_id"], "task_id": task["id"],
                       "title": title, "goal": task.get("goal"), "agent_alias": task["agent_alias"],
                       "sha256": snap.descriptor["sha256"], "state": task["state"], "active": active(task),
                       "execution_active": active(task), **executions.get((location, task["id"]), {})}
                if entries[location].get("durable"):
                    row["storage_path"] = str(record_storage(Path(location), root=root))
                row.update({k: task[k] for k in ("agent_ref", "task_revision", "agent_retired") if k in task})
                if "task_revision" in task:
                    # 自然语言进度应区分“已登记修改”和“原实例已确认新版本”。
                    # 仅返回本次校验过的原件事实，索引不保存送达正文或回报副本。
                    row["revision_acknowledged"] = "revision_ack" in task
                    row["revision_result_recorded"] = "revision_result" in task
                rows.append(row)
        result = {"schema_version": 1, "tasks": rows, "errors": errors, "registered_records": len(entries)}
        if pm_id.startswith("codex:") and path is None and query is None:
            retained = _codex_retained_sources(index, entries, snapshots)
            result["codex_source_retention"] = {"status": "blocked" if errors or retained else "clear",
                                               "active_claims": retained}
        if capacity is not None and unregistered:
            result["admission"] = None
        elif capacity is not None:
            projection = _bounded_projection(root, {**data, "records": entries}, snapshots, errors, capacity, executions=executions)
            # 无法证明任何独立候选时保持原有阻断输出，诊断仍逐一列出坏原件。
            result["admission"] = (None if errors and projection is not None and not projection["candidates"]
                                   and any(row["status"] == "occupancy_unknown" for row in
                                           _pool_recovery_rows(root, data, loaded=(snapshots, errors)))
                                   else projection)
        return result


def _matches_claim(root: Path, pm_id: str, task: dict, receipt: dict) -> bool:
    if (not active(task) or task.get("agent_ref") or task.get("agent_retired")
            or task.get("claim_basis_sha256") != receipt["previous_sha256"]
            or task.get("claim_prior_state") != receipt["prior_state"]):
        return False
    reject_unexpected_marker(task, _host_claim_receipt(task, receipt))
    claim = task.get("antigravity_claim")
    if claim is not None:
        from lib.hosts.antigravity_dispatch import dispatch_marker

        return ("antigravity:" + claim["parent"] == pm_id
                and receipt.get("dispatch_marker") == dispatch_marker(root, receipt["target"],
                                                                       receipt["previous_sha256"], claim))
    return True


def recover(root: Path, pm_id: str, *, installed=None) -> dict:
    """Refresh the observations of originals registered in the durable PM slot."""
    resource_ledger.reconcile(root)
    native = execution_slots.can_reclaim(pm_id, installed)
    failures = {}
    observations = execution_slots.inspect_releases(root, pm_id, include_active=True, failures=failures) if native else {}
    writers = []
    with _index(root, pm_id, create=False) as (file, data):
        snapshots, errors = _read_pool(root, data["records"])
        acceptance = None
        if native or (installed == "claude" and pm_id == "claude:" + os.environ.get("CLAUDE_CODE_SESSION_ID", "")):
            from lib.harness.dispatch import task_delivery

            acceptance = task_delivery.archive_pending(root, pm_id, file, data,
                (task for snap in snapshots for task in snap.tasks), installed)
        if native:
            execution_slots.reclaim(root, pm_id, file, data, observations, installed=installed)
            executions = execution_slots.project(file, data, snapshots, observations)
        # 仅原 PM 显式恢复时更新已核验原件的观察。查询历史绝不写入，
        # 未知条目维持原登记边界。
        changed = False
        for snap in snapshots:
            entry = data["records"][snap.descriptor["path"]]
            footprint = occupancy_footprint(snap, settled=_settled_snapshot(root, pm_id, snap))
            if footprint["settled"]:
                resource_ledger.settle(root, snap.descriptor["path"], snap.descriptor["sha256"])
            if entry.get("footprint") != footprint:
                entry["footprint"] = footprint
                changed = True
            if native:
                for task in snap.tasks:
                    if task["task_type"] == "writer" and task["state"] == "RUNNING" and task.get("agent_ref"):
                        row = {"record": snap.descriptor["path"], "request_id": task["request_id"],
                               "task_id": task["id"], "sha256": snap.descriptor["sha256"], "active": True,
                               "state": task["state"], "agent_ref": task["agent_ref"]}
                        row.update(_resume_active(root, pm_id, file, entry, task, row))
                        writers.append(row)
        if changed:
            _save(file, data)
        status = "blocked" if errors else "recovered" if file.is_file() else "absent"
        result = {"status": status, "registered_records": len(data["records"]), "errors": errors}
        if acceptance and any(acceptance.values()):
            result["acceptance"] = acceptance
    if native:
        # 复用只读视图的动作判定，未签收的原生终态也在池锁外核对，绝不自动核销。
        for row in writers:
            _execution_step(row, root, pm_id, executions, native=True, after_reclaim=True)
            blocker = failures.get((row["record"], row["task_id"], row["sha256"]))
            if blocker and row["next_action"] == "inspect_bound_agent":
                row["terminal_blocker"] = blocker
        result["execution_recovery"] = writers
    return result


def _host_release_path(index, target):
    key = records.digest(json.dumps(target, sort_keys=True).encode("ascii"))
    return index.with_name(f"host-creation-release-{key}.json")


def host_event_basis(snap, task):
    gates = set(task["gates"]) | set(solutions.decision_keys(task).values())
    fields = ("agent_ref", "claim_basis_sha256", "task_revision", "qa_review_revision", "qa_scope_fingerprint",
              "agent_retired")
    return {"required_gates": sorted(gates), "approved_gates": sorted(gates & snap.approved_gates),
            **{key: task[key] for key in fields if key in task}}


def _host_release(index, receipt):
    raw = _private_body(_host_release_path(index, receipt["target"]))
    if raw is None:
        return None
    state = records.decode(raw)
    dispatch._object(state, {"claim", "release"}, "native creation release")
    if state["claim"] != receipt:
        return None
    result = dispatch._object(state["release"], {"schema_version", "status", "target", "state", "sha256"},
                              "native creation release result")
    dispatch._sha(result["sha256"])
    if (result["schema_version"] != 1 or result["status"] != "released" or result["target"] != receipt["target"]
            or result["state"] not in {receipt["prior_state"], "WITHDRAWN"}):
        raise TaskGraphError("native creation release receipt differs from the original claim")
    return result


def _startup_recovery_path(index, receipt, evidence_sha):
    # 一个领取也可能在准备后、CAS 前失去原版本。每个实际证据版本独立保留；
    # 只有原件历史中的证据 SHA 指向已发布终态，未发布的旧准备不会阻断随后新 CAS。
    key = records.digest(json.dumps([receipt["target"], receipt["previous_sha256"], dispatch._sha(evidence_sha)],
                                    sort_keys=True).encode("ascii"))
    return index.with_name(f"codex-startup-recovery-{key}.json")


def startup_evidence_sha(evidence):
    return records.digest(json.dumps(evidence, sort_keys=True, ensure_ascii=False).encode("utf-8"))


def startup_recovery_readback(index, receipt, task):
    history = next((item for item in task_intent.startup_recovery_history(task)
                    if item["claim_sha256"] == receipt["previous_sha256"]), None)
    if history is None:
        return None
    raw = _private_body(_startup_recovery_path(index, receipt, history["evidence_sha256"]))
    if raw is None:
        raise TaskGraphError("published startup recovery is missing its original immutable evidence")
    result = dispatch._object(records.decode(raw), {"schema_version", "claim", "before_sha256", "evidence", "release"},
                              "Codex startup recovery")
    release = dispatch._object(result["release"], {"schema_version", "status", "target", "sha256", "state"},
                               "Codex startup recovery release")
    dispatch._sha(result["before_sha256"])
    dispatch._sha(release["sha256"])
    if (result["schema_version"] != 1 or result["claim"] != receipt or not isinstance(result["evidence"], dict)
            or startup_evidence_sha(result["evidence"]) != history["evidence_sha256"]
            or result["evidence"].get("original_record_sha256") != result["before_sha256"]
            or release["schema_version"] != 1 or release["status"] != "released"
            or release["target"] != receipt["target"]
            or release["state"] != ("WITHDRAWN" if "impact_review" in result["evidence"] else receipt["prior_state"])):
        raise TaskGraphError("published startup recovery differs from the original attempt")
    return result


def claim_receipt(root: Path, pm_id: str, target: dict) -> dict:
    """重取当前未绑定领取的原回执；磁盘准备项必须与已发布任务的领取身份吻合。"""
    path = target["record"]
    with _index(root, pm_id, create=False) as (_, data):
        path = _required_name(data["records"], path)
        target = {**target, "record": path}
        entry = data["records"][path]
        _verify_persisted_entry(root, path, entry)
        snap = _snapshot(root, path)
        _check_binding(entry, snap)
        task = _selected_task(snap, target)
        receipt = entry.get("claims", {}).get(target["task_id"])
        if (receipt is None or dispatch.claim_target(receipt) != target
                or not _matches_claim(root, pm_id, task, receipt)):
            raise TaskGraphError("current unbound claim has no recoverable original receipt")
        return receipt


def _codex_worker_source(pm_id):
    # 仅正式同源 helper 的 Codex 领取生成引导依据。源码调用和旧宿主不补写历史声明。
    package = Path(__file__).resolve().parents[3]
    if not pm_id.startswith("codex:") or os.environ.get("AGENT_WORKFLOW_PLUGIN_ROOT") != str(package):
        return None
    from plugins.source_pack import codex_worker_source

    return codex_worker_source()


def _codex_worker_receipt(index, target):
    identity = [target[key] for key in ("record", "request_id", "task_id")]
    key = records.digest(json.dumps(identity, ensure_ascii=False, separators=(",", ":")).encode())
    return index.with_name("codex-worker-" + key + ".json")


WRITER_PREPARATION_MARKER = "writer-preparation-v1:"


def _claude_source_path(index, claim):
    # 用本次完整原领取回执寻址，隔离同目标的不同轮次，不改变对外领取和释放协议。
    key = records.digest(json.dumps(claim, sort_keys=True, ensure_ascii=False).encode())
    return index.with_name(f"claude-source-{key}.json")


def _seal_claude_source(index, claim, role):
    # 分步领取没有 Writer preparation。先持久化来源证明，再发布领取回执，
    # 防止首次绑定前切换运行时后误用新包。单有私有证明不能取代原件的领取 CAS。
    package = Path(__file__).resolve().parents[3]
    manifest = read_file(package / "sources.json")
    if manifest is None or os.environ.get("AGENT_WORKFLOW_PLUGIN_ROOT") != str(package):
        raise TaskGraphError("Claude claim requires the verified package helper")
    proof = {"claim": claim, "role": role, "package": str(package), "sources_sha256": records.digest(manifest)}
    _store_bytes(_claude_source_path(index, claim), json.dumps(proof, ensure_ascii=False, sort_keys=True).encode())


def read_claude_source(index, claim, role):
    """只读取本次 Claude 分步领取冻结的物理来源。缺失或不符均拒绝绑定和签收。"""
    body = _private_body(_claude_source_path(index, claim))
    if not body:
        raise TaskGraphError("original Claude source proof is missing")
    proof = dispatch._object(records.decode(body), {"claim", "role", "package", "sources_sha256"},
                             "Claude claim source")
    if proof["role"] != role or proof["claim"] != claim:
        raise TaskGraphError("Claude source proof differs from the original claim")
    return Path(proof["package"]), dispatch._sha(proof["sources_sha256"])


def _writer_preparation_sha(claim):
    marker = claim.get("dispatch_marker")
    if isinstance(marker, str):
        for prefix in (WRITER_PREPARATION_MARKER, CODEX_PREPARATION_MARKER):
            if marker.startswith(prefix):
                return dispatch._sha(marker[len(prefix):])
    return None


def _host_claim_receipt(task, claim):
    if claim.get("dispatch_marker") == CODEX_ACK:
        if task.get("native_creation_host") != "codex":
            raise TaskGraphError("Codex startup protocol requires its original Codex claim")
        return {name: value for name, value in claim.items() if name != "dispatch_marker"}
    if _writer_preparation_sha(claim) is None:
        return claim
    if (task.get("native_creation_host") not in {"codex", "claude"}
            or "antigravity_claim" in task):
        raise TaskGraphError("Agent preparation marker requires its managed native claim")
    # 宿主派发层只接收 AGY 标记。完整领取与证明另行逐字段核对。
    return {name: value for name, value in claim.items() if name != "dispatch_marker"}


def _writer_preparation_path(index, sha):
    return index.with_name(f"writer-preparation-{sha}.json")


def consume_launch_permit(root, index, claim, snap, proof):
    """原 PM 排他池锁内，只有当前准备的未消费原件能首次发出启动许可。"""
    digest = proof.get("pending_launch_sha256")
    path = _writer_preparation_path(index, _writer_preparation_sha(claim)).with_suffix(".pending")
    pending = _private_body(path) if digest else None
    if not pending or records.digest(pending) != digest:
        # 旧版没有此证明。丢失、已消费或被替换也不能证明尚未调用宿主。
        raise TaskGraphError("launch already issued or unissued proof unavailable; verify original native call")
    original = Path(claim["target"]["record"])
    with records._publication_lock(record_storage(original, root=root)):
        if records.digest(records.read_record(original, root=root)) != snap.descriptor["sha256"]:
            raise TaskGraphError("original changed before launch authorization")
        # 必须在返回许可之前持久消费。即使回包丢失，之后也只能核对原生调用。
        _store_bytes(path, b"")


def read_writer_preparation(index, claim):
    sha = _writer_preparation_sha(claim)
    if sha is None:
        return None
    body = _private_body(_writer_preparation_path(index, sha))
    if body is None or records.digest(body) != sha:
        raise TaskGraphError("original Writer preparation proof is missing or its pinned SHA-256 changed")
    proof = records.decode(body)
    unstamped = {name: value for name, value in claim.items() if name != "dispatch_marker"}
    if (not isinstance(proof, dict) or type(proof.get("schema_version")) is not int
            or proof["schema_version"] != 1 or proof.get("claim") != unstamped
            or not isinstance(proof.get("launch"), dict)):
        raise TaskGraphError("invalid private Writer preparation for the original claim")
    return proof


def _codex_retained_sources(index, entries, snapshots):
    retained = []
    for snap in snapshots:
        path = snap.descriptor["path"]
        for task in snap.tasks:
            if not active(task) or task.get("agent_retired"):
                continue
            target = {"record": path, "request_id": task["request_id"], "task_id": task["id"]}
            row = {"target": target, "agent_ref": task.get("agent_ref"), "reason": "original_source_unknown"}
            claim = entries[path].get("claims", {}).get(task["id"])
            try:
                data = _private_body(_codex_worker_receipt(index, target)) if claim is not None else None
                seal = records.decode(data) if data is not None else None
                if (isinstance(seal, dict) and seal.get("schema_version") == 1 and seal.get("claim") == claim
                        and seal.get("role") == task["role"] and task.get("claim_basis_sha256") == claim["previous_sha256"]):
                    source = seal["source"]
                    row.update(reason="retain_original_source",
                               source={key: source[key] for key in ("root", "version", "manifest_sha256")})
            except (OSError, ValueError, KeyError, TypeError):
                pass  # Unknown or unreadable proof still blocks the cleanup preflight.
            retained.append(row)
    return retained


def check_codex_worker_handoff(root, pm_id, target, claim_sha, role, reference, pack_path, pack_sha, source,
                               writer_record=None, *, original_source=None):
    """只读核验当前绑定；显式双锚仅为仍保留原来源的具名 Codex Writer 使用。"""
    from lib.harness.task_graph.cli import _execute, _parser, _record_command, export_current_task_pack

    validate_reference(reference)
    dispatch._sha(claim_sha)
    dispatch._sha(pack_sha)
    if not pm_id.startswith("codex:") or reference["host"] != "codex":
        raise TaskGraphError("managed role handoff requires a Codex PM and native child")
    if original_source is not None:
        original_root, original_sha = original_source
        dispatch._sha(original_sha)
        if (not isinstance(original_root, str) or not original_root or writer_record is not None
                or original_root == source["root"] or original_sha == source["manifest_sha256"]):
            raise TaskGraphError("retained Writer verification requires separate original and current reader anchors")
    with _index(root, pm_id, create=False) as (index, data):
        claim = _original_claim(data["records"], target, None, action="managed role handoff")
        body = _private_body(_codex_worker_receipt(index, target))
        if body is None or claim["previous_sha256"] != claim_sha:
            raise TaskGraphError("managed role source does not match the original claim")
        if original_source is None and records.decode(body) != {
                "schema_version": 1, "claim": claim, "role": role, "source": source}:
            raise TaskGraphError("managed role source does not match the original claim")
        path = target["record"]
        snap = _snapshot(root, path)
        _check_binding(data["records"][path], snap)
        task = _selected_task(snap, target)
        if (task.get("native_creation_host") != "codex" or not codex_ack_required(claim)
                or task.get("role") != role or task.get("state") not in {"RUNNING", "QA"} or task.get("agent_retired")
                or task.get("agent_ref") != reference or task.get("claim_basis_sha256") != claim_sha
                or task.get("claim_prior_state") != claim["prior_state"]):
            raise TaskGraphError("managed role work requires the current original and bound native child")
        retained_source = None
        if original_source is not None:
            if (task.get("task_type") != "writer" or task.get("native_creation_host") != "codex"
                    or task["state"] != "RUNNING" or task.get("withdrawal")):
                raise TaskGraphError("retained source requires a current active originally bound Codex Writer")
            # 原 source seal 和 Writer preparation 均必须属于同一原领取；仅在真实原绑定
            # 完成后检查旧根与摘要，不用现读器重封印，也不改写私有池或当前原件。
            from lib.harness.dispatch.host_events import verify_retained_codex_writer_source
            retained_source = verify_retained_codex_writer_source(index, claim, role, original_source)

        body = records.read_record(pack_path)
        if records.digest(body) != pack_sha:
            raise TaskGraphError("managed role pack digest mismatch")
        delivered = records.decode(body)
        _execute("validate", delivered, root=root)
        if writer_record is not None:
            # Light QA can inherit the original Writer's current approvals in the existing --source export.
            writer_path = str(writer_record)
            writer_entry = _require_entry(data["records"], writer_path)
            _check_binding(writer_entry, _snapshot(root, writer_path))
            arguments = _parser().parse_args(["task", "--root", str(root), "--input", path,
                                               "--source", writer_path])
            expected = _record_command(arguments)
        else:
            expected = export_current_task_pack(snap.source, task["id"], root=root, record_path=Path(path))
        if delivered != expected:
            raise TaskGraphError("managed role pack does not match the current authoritative task")
        if records.digest(records.read_record(Path(path), root=root)) != snap.descriptor["sha256"]:
            raise TaskGraphError("original task changed during managed role handoff verification")
    original = retained_source if retained_source is not None else source
    result = {"status": "verified", "target": target, "agent_ref": reference,
            "record_sha256": snap.descriptor["sha256"], "pack_sha256": pack_sha,
            "source_root": original["root"], "source_sha256": original["manifest_sha256"], "plugin_version": original["version"]}
    if retained_source is not None:
        result.update(reader_source_root=source["root"],
                      reader_source_sha256=source["manifest_sha256"], reader_plugin_version=source["version"])
    return result


def _check_preparation_host(pm_id, policy):
    from lib.harness.settlement.closeout import closeout_host

    host, _ = closeout_host(pm_id, policy.native_creation_host)
    if host not in NATIVE_CREATION_HOSTS:
        raise TaskGraphError("claim preparation requires a Codex or Claude PM")


def _require_preparation(entry, task, expected, preparation_id, policy):
    prepared = entry.get("preparations", {}).get(task["id"])
    if (prepared is None or prepared["preparation_id"] != dispatch._sha(preparation_id)
            or prepared["sha256"] != expected or prepared["native_creation_host"] != policy.native_creation_host
            or task["state"] not in task_intent.PENDING or "agent_ref" in task or task.get("agent_retired")):
        raise TaskGraphError("operation requires this PM's current unissued preparation and original fingerprint")


def _consume_preparation(entry, identifier):
    del entry["preparations"][identifier]
    if not entry["preparations"]:
        del entry["preparations"]


def _prepare_only(root, file, data, snap, task, target, policy):
    # 只在原 PM 私有槽记录一次性意向。未领取、不预留名额，不生成领取回执、
    # 原生参数或启动标志。再次准备同一版本可恢复丢失的答复；换版后旧 ID 作废。
    entry = data["records"][target["record"]]
    pending = entry.setdefault("preparations", {})
    previous = pending.get(task["id"])
    sha = snap.descriptor["sha256"]
    if previous is not None and previous["native_creation_host"] != policy.native_creation_host:
        raise TaskGraphError("claim preparation requires its original native host")
    if task["role"] == "default" and policy.native_creation_host != "codex":
        raise TaskGraphError("default dispatch requires the verified Codex package")
    policy.check_claim_target(root, snap.source, task, record_path=Path(target["record"]))
    with _batch_originals(root, [snap]) as conflicts:
        if conflicts:
            raise TaskGraphError("record fingerprint changed during claim preparation")
        if previous is None or previous["sha256"] != sha:
            resource_ledger.register(root, data["pm"], snap, False)
            pending[task["id"]] = {"sha256": sha, "native_creation_host": policy.native_creation_host,
                                   "preparation_id": secrets.token_hex(32)}
            _save(file, data)
    return {"status": "prepared", "target": target, "sha256": sha, "active": False,
            "preparation_id": pending[task["id"]]["preparation_id"], "next_action": "issue_or_cancel_preparation"}


def cancel_preparation(root: Path, pm_id: str, target: dict, expected: str, preparation_id: str) -> dict:
    """原 PM 按当前原件 SHA 和准备 ID 取消未发放意向。缺证或已发放时拒绝，不执行 release。"""
    from lib.hosts.factory import dispatch_policy

    policy = dispatch_policy(pm_id)
    _check_preparation_host(pm_id, policy)
    policy.check_pool_claim()
    with _index(root, pm_id, create=False) as (file, data):
        path = _required_name(data["records"], target["record"])
        target = {**target, "record": path}
        entry = data["records"][path]
        _verify_persisted_entry(root, path, entry)
        snap = _snapshot(root, path, expected)
        _check_binding(entry, snap)
        task = _selected_task(snap, target)
        _require_preparation(entry, task, expected, preparation_id, policy)
        # 与发放共用 PM 锁；其他协作入口可独立更新原件，故还须持发布锁复核版本。
        with _batch_originals(root, [snap]) as conflicts:
            if conflicts:
                raise TaskGraphError("record fingerprint changed during preparation cancellation")
            _consume_preparation(entry, task["id"])
            _save(file, data)
    return {"status": "cancelled", "target": target, "sha256": expected, "active": False,
            "next_action": "check_admission"}


def operate(root: Path, pm_id: str, command: str, capacity: dict, *, target: dict | None = None,
            expected: str | None = None, receipt: dict | None = None, outcome: str | None = None,
            policy: DispatchPolicy = DEFAULT_DISPATCH, retain_host_release: bool = False,
            lock_deadline: float | None = None, check_observation=None,
            writer_launch: dict | None = None, startup_recovery: dict | None = None,
            prepare_only: bool = False, preparation_id: str | None = None) -> dict:
    """准备只登记意向。指定准备发放须再次通过完整准入和原件 CAS，冲突一律拒绝。"""
    if prepare_only or preparation_id is not None:
        if (command != "claim" or not target or writer_launch is not None
                or prepare_only and preparation_id is not None or receipt is not None or outcome is not None):
            raise TaskGraphError("claim requires a target and at most one preparation operation")
        _check_preparation_host(pm_id, policy)
    if command == "claim":
        policy.check_pool_claim()
        resource_ledger.reconcile(root)
    codex_source = _codex_worker_source(pm_id) if command == "claim" else None
    automatic = command == "claim" and execution_slots.can_reclaim(pm_id, policy.native_creation_host)
    observations = execution_slots.inspect_releases(root, pm_id, include_active=automatic) if command == "claim" else {}
    with _index(root, pm_id, create=False, lock_deadline=lock_deadline) as (file, data):
        entries = data["records"]
        if not entries:
            raise TaskGraphError("no registered records in this project and PM pool")
        if command == "release":
            # 仅持有调用方提供的 SHA 不能归还登记名额。
            release_target = dispatch.claim_target(receipt)
            _original_claim(entries, release_target, receipt, action="release")
            # 释放只归还原领取。由已锁索引的成员关系确定同请求完整原件集，
            # 不让无关历史的可读性或当前可用容量决定能否归还。
            entries = _request_entries(entries, release_target["request_id"], include_declarations=True)
        if target:
            target = {**target, "record": _required_name(entries, target["record"])}
        if command == "claim":
            entries = resource_ledger.for_admission(root, data, target)
        snapshots, errors = _read_pool(root, entries)
        if automatic:
            # 领取与 prepare-writer 共用准入路径。先核对调用者给出的目标及容量，
            # 再从本池的有效占用中归还已结束的名额。新领取仍须通过完整仲裁和 CAS。
            select_candidates((), capacity)
            selected = next((snap for snap in snapshots if target and snap.descriptor["path"] == target["record"]), None)
            if selected and selected.descriptor["sha256"] == dispatch._sha(expected):
                _selected_task(selected, target)
                execution_slots.reclaim(root, pm_id, file, data, observations, installed=policy.native_creation_host)
        executions = (execution_slots.project(file, data, snapshots, observations) if command == "claim" else
                      {key: {"native_history": True} for key in native_reuse.history(file, data, snapshots)})
        if errors or prepare_only:
            if command == "release":
                raise TaskGraphError(f"release requires the registered originals for this request: {errors}")
            projection = _bounded_projection(root, {**data, "records": entries}, snapshots, errors, capacity,
                                             executions=executions, target=target)
            if command != "claim" or projection is None or target not in projection["candidates"]:
                if not errors:
                    raise AdmissionDenied(projection, target)
                raise TaskGraphError(f"pool admission requires every registered original or a verified independent scope: {errors}")
        reuse = None
        native_receipt = receipt
        startup = command == "release" and outcome == "created_unbound_terminal"
        startup_sha = None
        terminal_withdrawal = False
        prepare_release = None
        if command == "release" and (outcome in {"definitely_not_created", "created_unbound_terminal"}
                                     or codex_ack_required(receipt) or _writer_preparation_sha(receipt) is not None):
            selected = receipt["target"]
            snap = next((snap for snap in snapshots if snap.descriptor["path"] == selected["record"]), None)
            if snap is None:
                raise TaskGraphError("native release requires the current original claim")
            task = _selected_task(snap, selected)
            policy.require_current_claim(task, receipt)
            native_receipt = _host_claim_receipt(task, receipt)
            if startup:
                if (not pm_id.startswith("codex:") or check_observation is None or startup_recovery is None
                        or not (codex_ack_required(receipt) or _writer_preparation_sha(receipt) is not None)
                        or dispatch._sha(expected) != snap.descriptor["sha256"]):
                    raise TaskGraphError("startup recovery requires the exact current original CAS and verified native evidence")
                if startup_recovery_readback(file, receipt, task) is not None:
                    raise TaskGraphError("startup recovery has already been published")
                # 原证据先于原件 CAS 持久保留，只有原件中的历史确认发布；中断后可安全
                # 回读同一证据，绝不能把仅写入的准备项解释为释放或覆写旧尝试。
                startup_sha = startup_evidence_sha(startup_recovery)
                terminal_withdrawal = "impact_review" in startup_recovery

                def prepare_release(result):
                    archive = {"schema_version": 1, "claim": receipt, "before_sha256": expected,
                               "evidence": startup_recovery, "release": result}
                    path = _startup_recovery_path(file, receipt, startup_sha)
                    body = json.dumps(archive, sort_keys=True, ensure_ascii=False).encode("utf-8")
                    existing = _private_body(path)
                    if existing is None:
                        _store_bytes(path, body)
                    elif existing != body:
                        raise TaskGraphError("startup recovery conflicts with retained original attempt evidence")

            if creation_host := task.get("native_creation_host"):
                if creation_host != pm_id.partition(":")[0]:
                    raise TaskGraphError("current managed claim requires its original native host")
                if outcome == "definitely_not_created" and check_observation is None:
                    raise TaskGraphError("current managed claim requires verified native noncreation via host-event creation")
            if outcome in {"definitely_not_created", "created_unbound_terminal"} and _writer_preparation_sha(receipt) is not None:
                observe_release = check_observation

                def check_prepared_release(current):
                    observe_release(current)
                    read_writer_preparation(file, receipt)

                check_observation = check_prepared_release
        if target:
            selected_snapshot = next((snap for snap in snapshots if snap.descriptor["path"] == target["record"]), None)
            if selected_snapshot is None:
                raise TaskGraphError("target original is unreadable")
            actual = selected_snapshot.descriptor["sha256"]
            if dispatch._sha(expected) != actual:
                raise TaskGraphError("target fingerprint changed; review the new record before another claim")
            if command == "claim":
                task = _selected_task(selected_snapshot, target)
                entry = entries[target["record"]]
                with resource_ledger.connect(root) as conn:
                    baseline = resource_ledger.bound_document(conn, data["pm"], target["record"], task["request_id"])
                    if resource_ledger.fenced(conn, data["pm"], target["record"], task["id"], baseline):
                        raise TaskGraphError("recovered task requires a new PM through project-recovery")
                document_policy.check(root, data, target["record"], selected_snapshot.tasks, task["request_id"],
                                      selected_snapshot.source["standards_contract"])
                if preparation_id is not None:
                    _require_preparation(entry, task, actual, preparation_id, policy)
                elif not prepare_only and task["id"] in entry.get("preparations", {}):
                    raise TaskGraphError("existing preparation requires --preparation-id or cancel-preparation")
                if policy.native_creation_host == "codex":
                    from lib.harness.dispatch.host_events import require_codex_dispatch_role

                    execution = Path(selected_snapshot.descriptor["execution_roots"][task["id"]])
                    role_source = require_codex_dispatch_role(root, pm_id, task["role"], execution=execution)
                    if writer_launch is not None and role_source["definition_sha256"] != writer_launch.get(
                            "role_definition_sha256"):
                        raise TaskGraphError("Codex user role changed after Writer preparation")
                # 新领取可能覆盖当前目标的原 source seal 和 claim；必须先证实旧终态已
                # 连同原回执持久保留。不存在该历史的普通领取仍沿用原准入路径。
                if any(item["claim_sha256"] == task.get("claim_basis_sha256")
                       for item in task_intent.startup_recovery_history(task)):
                    old = _original_claim(entries, target, None, action="reclaim recovered startup")
                    if startup_recovery_readback(file, old, task) is None:
                        raise TaskGraphError("new claim requires the preserved original startup recovery")
                _foreign_conflicts(root, data["pm"], task, selected_snapshot)
                if policy.native_creation_host in {"codex", "claude"} and not errors and not prepare_only:
                    reuse = native_reuse.choose(root, pm_id, file, data, snapshots, selected_snapshot, task, writer_launch)
                    if reuse and writer_launch is None:
                        raise TaskGraphError("compatible native instance requires prepare-agent")
                if prepare_only:
                    execution_slots.recheck(executions, observations)
                    return _prepare_only(root, file, data, selected_snapshot, task, target, policy)
        # 池锁阻止并发登记/归档改变清单，准入锁内再次加载每项刚读到的 SHA，
        # 并用原 update CAS 发布唯一目标。未知或冲突不自动刷新用户指令后重试。
        def freeze_prototype(path, previous_sha):
            # 在全池仲裁通过后、原件 CAS 之前冻结领取基线。先存定位依据，后发
            # RUNNING：中途失败的原件仍待派，单有这条摘要不能导出、绑定或释放名额。
            # 一旦原件已发布，恢复时则能同时核对同一 PM、同一路径与相同基线。
            entries[path]["prototype_claim"] = previous_sha
            _save(file, data)

        def prepare_claim(prepared):
            selected = prepared["target"]
            # 此刻准入已持 Git/项目共享领取锁。在发布原件领取 CAS 前最后复核
            # 其他 PM 的占用，避免并行领取使用旧观察。
            snap = next(snap for snap in snapshots if snap.descriptor["path"] == selected["record"])
            task = _selected_task(snap, selected)
            resource_ledger.require_owner(root, data["pm"], snap)
            _foreign_conflicts(root, data["pm"], task, snap)
            execution_slots.recheck(executions, observations)
            if writer_launch is not None:
                if (task["role"] != writer_launch["role"]
                        or policy.native_creation_host != writer_launch["host"]):
                    raise TaskGraphError("Agent preparation does not match the admitted original role")
                # 先发布确切证明，再把其摘要写入同一个原领取回执。若丢失单独证明，
                # 已发布的原领取仍能区分准备入口，不能退回旧分步规则。CAS 前中断也未授权创建。
                # 导出前中断时，未发证明能与已返回但回包丢失的启动区分。一次性随机值
                # 只写在本次私有准备中，池内原领取固定其摘要，不能用已知参数重建。
                pending = secrets.token_hex(32).encode("ascii")
                proof = {"schema_version": 1, "claim": prepared, "task_revision": task.get("task_revision"),
                         "launch": writer_launch, "pending_launch_sha256": records.digest(pending)}
                if reuse:
                    proof["reuse"] = reuse
                if task.get("qa_review_revision") is not None:
                    proof["qa_review_revision"] = task["qa_review_revision"]
                body = json.dumps(proof, ensure_ascii=False, sort_keys=True).encode("utf-8")
                proof_sha = records.digest(body)
                preparation = _writer_preparation_path(file, proof_sha)
                _store_bytes(preparation, body)
                if not reuse:
                    _store_bytes(preparation.with_suffix(".pending"), pending)
                prefix = CODEX_PREPARATION_MARKER if writer_launch["host"] == "codex" else WRITER_PREPARATION_MARKER
                prepared = {**prepared, "dispatch_marker": prefix + proof_sha}
            elif policy.native_creation_host == "codex":
                prepared = {**prepared, "dispatch_marker": CODEX_ACK}
            elif policy.native_creation_host == "claude":
                from lib.hosts.factory import packaged_host

                if packaged_host() == "claude":
                    _seal_claude_source(file, prepared, task["role"])
            if codex_source is not None:
                # 先持久化来源，再写入原领取并发布原件。单有准备写入不授予启动；
                # 一旦失败，校验仍要求当前索引、原件和真实绑定同时相符。
                _save(_codex_worker_receipt(file, selected), {"schema_version": 1, "claim": prepared,
                                                               "role": task["role"], "source": codex_source})
            entry = entries[selected["record"]]
            if preparation_id is not None:
                # 一次索引发布同时消费准备和持久化原回执。即使原件 CAS 或响应中断，
                # 旧 ID 也不能取消或重放；创建参数仍只可凭已发布的原件领取取得。
                _consume_preparation(entry, selected["task_id"])
            entry.setdefault("claims", {})[selected["task_id"]] = prepared
            # 冻结本次领取前的原合同。后续扩大在办边界须经原 PM 重排并同步更新占用上界。
            entry["footprint"] = occupancy_footprint(snap)
            _save(file, data)

        result = dispatch.admission(command, _manifest(root, snapshots, capacity), target, native_receipt, outcome,
                                    freeze_prototype=freeze_prototype, prepare_claim=prepare_claim, policy=policy, pool_operation=True,
                                    check_observation=check_observation, startup_recovery_sha=startup_sha,
                                    prepare_release=prepare_release, terminal_withdrawal=terminal_withdrawal,
                                    executions=executions)
        if retain_host_release and result.get("status") == "released":
            _save(_host_release_path(file, receipt["target"]), {"claim": receipt, "release": result})
        if result.get("status") == "claimed" and (writer_launch is not None or policy.native_creation_host == "codex"):
            selected = result["target"]
            return entries[selected["record"]]["claims"][selected["task_id"]]
        return result
