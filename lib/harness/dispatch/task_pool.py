"""PM 私有任务池的登记、派发与收口。保留既有 helper 和原件访问入口。"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import stat
import time
import unicodedata

from lib.harness.dispatch import admission_cli as dispatch
from lib.harness.task_graph import shared_solution_records as solutions
from lib.harness.task_graph import records
from lib.harness.dispatch.continuation import active, check_binding as _check_agent_binding, validate_reference
from lib.harness.dispatch.admission import select_candidates
from lib.harness.dispatch.pool_index import (
    MAX_RECORDS, MissingPoolIndex, _required_index, batch_report_storage, checked_text,
    execution_directory_registered,
    index_scope as _index_scope, inventories as _inventories, legacy_index as _legacy_index,
    locked_cleanup_inventory as _cleanup_inventory, locked_index as _index, recover_legacy_empty,
    registered_inventory as _registered_inventory, registered_name as _registered_name, registered_record_paths,
    require_entry as _require_entry, required_name as _required_name,
)
from lib.harness.dispatch.pool_records import (
    BUILD_VERIFICATION_PREFIX, Snapshot, check_binding as _check_binding, is_temporary_original as _temporary_original,
    preserve_original, preserve_receipts, read_snapshots as _read_pool,
    record_directories as _record_directories, record_storage, require_registration_source, snapshot as _snapshot,
    verify_persisted_entry as _verify_persisted_entry,
)
from lib.harness.dispatch.pool_storage import (
    STATE_HOME_ENV, admission_lock, is_storage_path, legacy_pools_directory as _legacy_pools,
    node_identity as _node, pm_pool_lock as _pm_pool_lock, project_pool as _project_pool,
    read_private_bytes as _private_body, require_private_directory as _private, save_json as _save,
    state_directory as _state_directory, state_home, sync_directory as _sync_directory,
)
from lib.hosts.dispatch_contract import DEFAULT_DISPATCH, DispatchPolicy, reject_unexpected_marker
from lib.hosts.handoff import HandoffPolicy, SYSTEM_HANDOFF
from lib.runtime.platform_fs import directory_lock
from lib.harness.task_graph.fields import paths_overlap
from lib.harness.task_graph.model import TaskGraphError, delivery_complete


def published_record_path(path: Path, *, root: Path | None) -> Path:
    """固定协作发布目的地，阻止旧定位或持久槽被当作新的任意输出。"""
    if is_storage_path(path):
        raise TaskGraphError("publish the registered original using its logical record locator")
    stored = record_storage(path, root=root)
    if stored == path and root is not None and _temporary_original(root, path):
        for index in _inventories(root):
            name = _registered_name(index["records"], str(path))
            if name is not None:
                _verify_persisted_entry(root, name, index["records"][name])
    return stored


def write_observation_receipt(root: Path, pm_id: str, request_id: str, destination: str,
                              body: bytes, *, handoff: HandoffPolicy) -> None:
    """仅为当前 PM 独占登记的请求写入新的观察回执。归属或定位不明确时拒绝发布。"""
    root = dispatch._project_directory(str(root))
    # 沿用登记与归档的锁顺序，把同项目各 PM 的归属核对和回执发布放在同一屏障内。
    # 只依赖已校验索引中的成员，原件缺失时仍可在同一请求槽保全完整诊断。
    with _index(root, pm_id, create=False) as (_, current), directory_lock(root, "project-task-pool-inventory"):
        owners = set()
        reserved = False
        destination_name = unicodedata.normalize("NFD", destination).casefold()
        for index in _inventories(root):
            for name, entry in index["records"].items():
                if any(member["request"] == request_id for member in entry["members"].values()):
                    owners.add(index["pm"])
                # 尚未迁移的旧索引可能只剩定位。保留原拼写和不能排除的缺失别名供恢复使用。
                if unicodedata.normalize("NFD", name).casefold() == destination_name:
                    reserved = True
        if current["pm"] not in owners:
            raise TaskGraphError("observation receipt requires a request registered in this project and PM pool")
        if len(owners) != 1:
            raise TaskGraphError("observation receipt request ownership overlaps another PM pool")
        if reserved:
            raise TaskGraphError("receipt path is reserved by a registered original")
        records.write_scratch_receipt(root, request_id, destination, body, handoff=handoff)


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


def register(root: Path, pm_id: str, path: str, expected: str, title: str | None, *,
             dispatch_target: dict | None = None, policy: DispatchPolicy = DEFAULT_DISPATCH) -> dict:
    if dispatch_target:
        policy.check_pool_claim()
    if title is not None:
        checked_text(title, "title", 120)
    path = str(dispatch.record_locator(path, root=root))
    snap = _snapshot(root, path, expected)
    if dispatch_target is not None:
        # 快捷派发只为已取得所需批准的实际目标登记。登记已有记录以供恢复的
        # 入口仍允许待决状态；此处只验证任务归属及本记录批准，准入归完整池负责。
        task = next((item for item in snap.tasks if (item["id"], item["request_id"])
                     == (dispatch_target["task_id"], dispatch_target["request_id"])), None)
        if task is None:
            raise TaskGraphError("dispatch target is not in the selected record")
        # Light 单包可以只提供方案正文。其方案门由原校验器算出，原 JSON 中
        # 未手写门名时也必须核实对应批准，不能先把待决设计登记成可派发委托。
        required = set(task.get("gates", [])) | set(solutions.decision_keys(task).values())
        if required - snap.approved_gates:
            raise TaskGraphError("dispatch target requires current approvals before registration")
    with _index(root, pm_id, create=True) as (file, data), directory_lock(root, "project-task-pool-inventory"):
        entries = data["records"]
        path = _registered_name(entries, path) or path
        previous = entries.get(path)
        if previous is not None:
            _check_binding(previous, snap, extend=True)
        elif len(entries) >= MAX_RECORDS:
            raise TaskGraphError("task pool reached its record limit; archive terminal records first")
        entry = {**(previous or {}), **snap.binding, "title": title if title is not None else (previous or {}).get("title")}
        # 登记 CAS 与原件发布共用其父目录锁；旧观察在拿锁之前失效时，不发布登记。
        with solutions._locked_directories(_record_directories(root, (Path(path),))):
            if records.digest(records.read_record(Path(path))) != expected:
                raise TaskGraphError("record fingerprint changed during registration")
            if previous is None or previous["members"].keys() != snap.binding["members"].keys():
                require_registration_source(root, Path(path))
            if _temporary_original(root, Path(path)):
                solutions.preserve_memberships(root, Path(path), snap.tasks)
                preserve_receipts(root, Path(path), snap.source)
                preserve_original(root, Path(path), expected)
                entry["durable"] = True
            if entries.get(path) != entry:
                entries[path] = entry
                _save(file, data)
        result = {"status": "registered", "record": path, "sha256": expected, "task_count": len(snap.tasks)}
        if entry.get("durable"):
            result["storage_path"] = str(record_storage(Path(path), root=root))
        return result


def _terminal(task: dict) -> bool:
    # FAILED 是失败事实；仍有活跃工作/待停请求时绝不能解除登记。旧 Writer 的 QA
    # 是已移交，显式 QA 的 QA 却仍在审查，二者沿用原图 active 判定。
    return (not active(task) and (task["state"] in {"FAILED", "WITHDRAWN"}
            or delivery_complete(task["task_type"], task["state"])
            or task["task_type"] == "writer" and task["state"] == "QA"))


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
    from lib.harness.settlement.closeout import full_qa_blocker
    with _index(root, pm_id, create=False, recover=True) as (file, data), directory_lock(root, "project-task-pool-inventory"):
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
                if task["request_id"] in requests and task["state"] == "QA_PASSED" and task.get("qa_projection_baselines"):
                    reason = full_qa_blocker(root, item.source, task, record_path=Path(item.descriptor["path"]))
                    if reason:
                        raise TaskGraphError(reason)
        with solutions._locked_directories(_record_directories(root, (Path(item.descriptor["path"]) for item in checked))):
            for item in checked:
                original = Path(item.descriptor["path"])
                if records.digest(records.read_record(original)) != item.descriptor["sha256"]:
                    raise TaskGraphError("record fingerprint changed during archive")
            del data["records"][path]
            _save(file, data)
        return {"status": "archived", "record": path, "sha256": expected, "task_count": len(snap.tasks)}


def registered_tasks(root: Path, pm_id: str, *, historical_observation: bool = False) -> tuple[RegisteredTask, ...]:
    """按物理项目和 PM 身份读取可用于授权的原件快照，不分配任务池目录。

    尚无登记时返回空结果。已有 PM 槽缺索引或任一原件无效时直接失败，
    避免将未知占用视为空闲。终态观察可单独容忍已认证的旧登记，以便继续核对
    当前任务；旧记录仍属于其历史版本，不出现在可行动结果内。授权调用使用默认严格校验。
    """
    with _index(root, pm_id, create=False) as (_, data):
        snapshots, errors = _read_pool(root, data["records"], registered_history=historical_observation)
        if errors:
            if historical_observation:
                raise TaskGraphError(f"已登记任务原件需要核对: {errors}")
            raise TaskGraphError("已登记任务原件需要核对")
        return tuple(
            RegisteredTask(snap.descriptor["path"], Path(snap.descriptor["execution_roots"][task["id"]]), task)
            for snap in snapshots if not snap.historical for task in snap.tasks
        )


def _supplement_build_evidence(root, snap, task, files):
    from lib.harness.settlement.closeout import evidence_path, relative_under, verify_evidence

    references = [records.decode(item[len(BUILD_VERIFICATION_PREFIX):])
                  for item in task["acceptance_evidence"] if item.startswith(BUILD_VERIFICATION_PREFIX)]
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
                 if member["request"] == qa["request_id"] and member["type"] == "qa"}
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
        _verify_persisted_entry(root, path, entry, validate_ready=False)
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
                 if task["request_id"] == request and task["task_type"] == "qa"]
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
            proof = _supplement_build_evidence(root, snap, task, files)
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


def _closeout_snapshots(root, data):
    snapshots, errors = _read_pool(root, data["records"])
    if errors:
        raise TaskGraphError("closeout requires the registered originals")
    return snapshots


def _batch_candidates(root, entries, request_id):
    from lib.harness.qa.foundation import current_request_receipt
    from lib.harness.settlement.batch_reporting import BatchMember, outcome_from_task
    from lib.harness.settlement.closeout import request_tasks
    from lib.harness.task_graph.request_scope import request_scopes

    selected = {name: entry for name, entry in entries.items()
                if any(member["request"] == request_id for member in entry["members"].values())}
    snapshots, errors = _read_pool(root, selected, registered_history=True)
    rows = request_tasks(snapshots, request_id)
    full = any(task["workflow_level"] == "Full" and task["task_type"] == "writer"
               and request_scopes(snap.source).get(request_id) != "prototype_only" for snap, task in rows)
    qa_required = full or any(task.get("handoff_assessment", {}).get("independent_qa") == "required"
                              for _, task in rows)
    reviewers = [(snap, task) for snap, task in rows if task["task_type"] == "qa"]
    qa_acceptance = None
    if len(reviewers) == 1:
        snap, qa = reviewers[0]
        if (not snap.historical and (not full or qa["workflow_level"] == "Full")
                and current_request_receipt(snap.source, qa, root=root, record_path=Path(snap.descriptor["path"]))):
            qa_acceptance = qa["request_receipt"]
    candidates = {}
    for snap, task in rows:
        if snap.historical:
            continue
        path = snap.descriptor["path"]
        identity = records.digest(json.dumps([path, snap.binding["parent_node"], snap.binding["kind"],
                                              snap.binding["request"]]).encode("utf-8"))
        member = BatchMember(identity, task["id"])
        needs_qa = (task["task_type"] == "writer" and (qa_required or bool(reviewers)) or task["task_type"] == "qa")
        outcome = outcome_from_task(member, task, qa_required=needs_qa, qa_acceptance=qa_acceptance if needs_qa else None)
        if outcome is not None:
            candidates[path, task["id"]] = (snap.descriptor["sha256"], outcome)
    return candidates, errors, snapshots


def batch_reports(root: Path, pm_id: str, request_id: str, *, installed=None) -> dict:
    """Recover frozen reports and read current candidates for this PM and request."""
    from lib.harness.settlement.closeout import closeout_host

    closeout_host(pm_id, installed)
    with batch_report_storage(root, pm_id, request_id) as (_, entries, _, reports):
        candidates, errors, _ = _batch_candidates(root, entries, request_id)
        return {"request_id": request_id, "reports": list(reports.values()), "errors": errors,
                "candidates": [{"record": path, "task_id": task, "sha256": sha, "kind": outcome.kind}
                               for (path, task), (sha, outcome) in candidates.items()]}


def prepare_batch_report(root: Path, pm_id: str, request_id: str, targets: list[dict], *, installed=None) -> dict:
    """Freeze an explicitly selected batch from current registered outcomes, without sending it."""
    from lib.harness.settlement.batch_reporting import new_report
    from lib.harness.settlement.closeout import closeout_host

    closeout_host(pm_id, installed)
    if not isinstance(targets, list) or not targets or len(targets) > MAX_RECORDS:
        raise TaskGraphError(f"batch report requires 1..{MAX_RECORDS} exact task targets")
    with batch_report_storage(root, pm_id, request_id, prepare=True) as (file, entries, scope, reports):
        candidates, errors, snapshots = _batch_candidates(root, entries, request_id)
        if errors:
            raise TaskGraphError(f"batch report requires readable request originals: {errors}")
        outcomes, sources = [], {}
        for target in targets:
            dispatch._object(target, {"record", "task_id", "sha256"}, "batch report target")
            path = str(dispatch.record_locator(target["record"], root=root))
            checked_text(target["task_id"], "task-id", 256)
            selected = candidates.get((path, target["task_id"]))
            if selected is None or selected[0] != dispatch._sha(target["sha256"]):
                raise TaskGraphError("batch report requires the current registered outcome and original SHA")
            outcome = selected[1]
            outcomes.append(outcome)
            sources[outcome.member.record_sha256] = path
        report = new_report(scope, (outcome.member for outcome in outcomes), outcomes)
        if report.report_id in reports:
            return reports[report.report_id]
        if file is None:
            raise TaskGraphError("batch report requires a durable PM pool")
        # 在原件发布锁内再次核对整个相关请求，防止冻结已被新修订替换的结果。
        originals = [Path(snap.descriptor["path"]) for snap in snapshots]
        with solutions._locked_directories(_record_directories(root, originals)):
            for path, snap in zip(originals, snapshots, strict=True):
                if records.digest(records.read_record(path, root=root)) != snap.descriptor["sha256"]:
                    raise TaskGraphError("original changed while preparing the batch report")
            prepared = {"report": report.to_dict(), "sources": sources}
            reports[report.report_id] = prepared
            _save(file, reports)
        return prepared


def _batch_report(reports, identifier, scope):
    from lib.harness.settlement.batch_reporting import BatchReport

    value = reports.get(dispatch._sha(identifier))
    if value is None:
        raise TaskGraphError("unknown report in the current PM request")
    return value, BatchReport.from_dict(value["report"], scope=scope)


def record_batch_attempt(root: Path, pm_id: str, request_id: str, report_id: str, *, installed=None) -> dict:
    """Record an actual attempted publication, retaining unknown delivery."""
    from lib.harness.settlement.batch_reporting import mark_attempted
    from lib.harness.settlement.closeout import closeout_host

    closeout_host(pm_id, installed)
    with batch_report_storage(root, pm_id, request_id) as (file, _, scope, reports):
        value, report = _batch_report(reports, report_id, scope)
        updated = mark_attempted(report)
        if updated != report:
            value["report"] = updated.to_dict()
            _save(file, reports)
        return value


def reconcile_batch_delivery(root: Path, pm_id: str, request_id: str, report_id: str, evidence: object, *,
                             verify, installed=None) -> dict:
    """Confirm a frozen report only through the owning host's native visible-message verifier."""
    from lib.harness.settlement.batch_reporting import CONFIRMED, reconcile_delivery
    from lib.harness.settlement.closeout import closeout_host

    closeout_host(pm_id, installed)
    with batch_report_storage(root, pm_id, request_id) as (_, _, scope, reports):
        value, report = _batch_report(reports, report_id, scope)
    # 宿主验证可能读取外部凭据。释放池锁后核对，再在锁内写回且保留更早的正式确认。
    observed = reconcile_delivery(report, evidence, verify=verify)
    if observed == report:
        return value
    with batch_report_storage(root, pm_id, request_id) as (file, _, scope, reports):
        value, current = _batch_report(reports, report_id, scope)
        if current.state != CONFIRMED:
            value["report"] = observed.to_dict()
            _save(file, reports)
        return value


CLAUDE_OBSERVER_FILE = "claude-closeout-observation.json"
CLAUDE_STOP_FILE = "claude-closeout-stop-ticket"
CLAUDE_INBOX = "claude-closeout-inbox.json"
CLAUDE_INBOX_LOCK = "claude-closeout-ingress"
CLAUDE_INBOX_LIMIT = 64
CLAUDE_OBSERVER_LOCK_SECONDS = 2.0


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
    snap = _snapshot(root, key, expected, validate_ready=False)
    _check_binding(data["records"][key], snap)
    task = _selected_task(snap, target)
    if (task.get("agent_retired") and not allow_retired
            or task.get("agent_ref") and task["agent_ref"]["host"] != "claude"):
        raise TaskGraphError("Claude observation requires the current non-retired Claude task")
    return snap, task


def _claude_run(task):
    return [task.get("task_revision"), task.get("claim_basis_sha256")]


def arm_claude_observation(root, pm_id, target, expected):
    """为本物理项目、原 PM 与精确原领取开启一次独立观察。后续 Hook 不读取正文。"""
    import secrets
    from lib.harness.settlement.closeout import closeout_host
    from lib.hosts.handoff import validated_scratch_slot

    closeout_host(pm_id, "claude")
    target = {**target, "record": str(dispatch.record_locator(target["record"], root=root))}
    with _index(root, pm_id, create=False, recover=True) as (index, data):
        _, task = _claude_observation_task(root, data, target, dispatch._sha(expected))
        if not task.get("agent_ref") and not (task["state"] == "RUNNING" and task.get("claim_basis_sha256")):
            raise TaskGraphError("Claude observation requires a bound task or one current unbound claim")
        slot = validated_scratch_slot(target["request_id"])
        # 明确 arming 只使用该已登记请求的现有私有 scratch，不扩大到别的 PM 或项目。
        with records._scratch_base_directory(SYSTEM_HANDOFF.current_base(root)) as base:
            with records._scratch_directory(slot, parent=base) as folder:
                _private(folder)
                scratch_node = [os.fstat(folder).st_dev, os.fstat(folder).st_ino]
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
        info = os.fstat(folder)
        if facts["scratch_node"] != [info.st_dev, info.st_ino]:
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
            legacy = _legacy_index(root, key)
            try:
                pools = stack.enter_context(_legacy_pools(legacy.parent.parent.parent))
                descriptor = stack.enter_context(records._scratch_directory(key, parent=pools))
            except FileNotFoundError:
                return None
            _private(descriptor)
            slot = legacy.parent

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


def _claude_accepts_background_observation(snapshot, task):
    from lib.harness.settlement.closeout import FIELD, can_confirm, observations

    receipt = snapshot.source.get(FIELD, {}).get(task["id"])
    return receipt is None or can_confirm(observations(receipt)[-1], {"outcome": "completed"})


def observe_claude(event, *, project_dir=None):
    """处理 Claude Hook 窄投影，返回本次父 Stop 可提醒核验的已绑定结果。"""
    from lib.harness.settlement.closeout import claude_hook_projection

    projection = claude_hook_projection(event)
    if projection is None:
        return
    cwd = dispatch.physical_name(Path(event["cwd"]), directory=True)
    root = dispatch._project_directory(project_dir if project_dir is not None else str(cwd))
    pm_id = "claude:" + projection["session_id"]
    deadline = time.monotonic() + CLAUDE_OBSERVER_LOCK_SECONDS
    queued = _queue_claude_hook(root, pm_id, {**projection, "cwd": event["cwd"]}, deadline, cwd=cwd)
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
        if (state["conflict"] or state.get("recovery_offered") or not all((launch, completion, inventory))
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
        if state["conflict"] or state["facts"].get("after_ingress", 0) >= number:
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
        if _claude_run(task) == facts["run"]:
            candidates.append((state, (task.get("agent_ref") or {}).get("agent_id")))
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
                state[field] = _claude_projected_event(state, projection)
    elif name == "SubagentStop":
        agent = projection["agent_id"]
        # 极短的子任务可先停止，发布凭据时仍强制核对原件实际绑定的同一 ID。
        matched = [state for state, bound in candidates if bound in (None, agent) and state["launch"]
                   and state["launch"]["tool_response"]["agentId"] == agent]
        if len(matched) == 1:
            state = matched[0]
            previous = state["completion"]
            if previous is None or previous.get("hook_event_name") == "SubagentStop":
                # 没有原生事件编号，同一子实例的另一次真实 Stop 仍要更晚的父清单。
                # 持久入口的同一条目由游标去重，避免处理中断时重复登记。
                state["completion"] = _claude_projected_event(state, projection)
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
            "tool_response": {"agentId": agent, "status": "completed"}})
        _save(index.with_name(CLAUDE_OBSERVER_FILE), observer)
        return {"status": "recorded", "batch_id": facts["batch_id"]}


def _claude_projected_event_bytes(event):
    return (json.dumps(event, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


def _claude_terminal_state(index, target):
    """查凭据与最终结算都只采用已按因果顺序应用的最新证据。"""
    observer = _claude_observer_state(index)
    state = observer["batches"].get(_claude_batch_key(target))
    if (state is None or state["conflict"] or state["completion"] is None or state["inventory"] is None):
        return None
    inbox = _claude_inbox(index.parent)
    if inbox["last"] > observer.get("inbox_cursor", 0) or not _current_claude_stop(index, state["inventory"], inbox=inbox):
        return None
    return state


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
            _registered_inventory(root, exclusive_request=(target["request_id"], data["pm"]))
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
                path = folder / f"claude-closeout-{facts['batch_id']}-{event['sequence']}-{name}.json"
                body = _claude_projected_event_bytes(event)
                try:
                    records.write_scratch_receipt(root, target["request_id"], str(path), body, handoff=SYSTEM_HANDOFF)
                except FileExistsError:
                    if records.read_record(path) != body:
                        raise TaskGraphError("Claude observation original bytes changed") from None
                references[name] = {"path": str(path), "sha256": records.digest(body)}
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
        return task_closeout.plan(root, pm_id, _closeout_snapshots(root, data), request_id,
                                  preservation, installed=installed)


def finish_closeout(root, pm_id, target, expected, observation, *, installed=None, handoff=SYSTEM_HANDOFF):
    """先登记精确实例的终态，再消费该请求已使用的一次性状态。"""
    result = _record_closeout(root, pm_id, target, expected, observation, installed=installed)
    if result["status"] == "deferred":
        return result
    # 原件已发布。清理是可重试的后续操作，失败也不能要求 PM 重放宿主停止或关闭。
    try:
        result["cleanup"] = _finish_temporary_state(root, pm_id, target["request_id"], installed=installed)
    except (OSError, ValueError) as exc:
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
    with _index(root, pm_id, create=False, recover=True) as (index, data), ExitStack() as locks:
        path = Path(_required_name(data["records"], str(path)))
        target = {**target, "record": str(path)}
        snapshots = _closeout_snapshots(root, data)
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
        body = records.read_record(path)
        patch = {"tasks": {target["task_id"]: {"set": {"agent_retired": True}}}}
        updated = publish_task_update(path, root, records.decode(body), body, expected, patch,
                                      pool_operation=True, native_closeout=(target["task_id"], receipt))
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


def _finish_temporary_state(root, pm_id, request, *, installed):
    """收口只消费生产者登记的临时状态。请求目录中的其他文件不具有删除授权。"""
    from lib.harness.settlement import closeout as task_closeout

    identity = task_closeout.closeout_host(pm_id, installed)
    with _index(root, pm_id, create=False, recover=True) as (index, data):
        rows = task_closeout.request_tasks(_closeout_snapshots(root, data), request)
        blocker = task_closeout.cleanup_blocker(root, rows, identity, automatic=True)
        if blocker:
            return {"status": "deferred", "reason": blocker}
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
    with (_index(root, pm_id, create=False, recover=True) as (_, data),
          _cleanup_inventory(root, exclusive_request=scope) as registered):
        rows = task_closeout.request_tasks(_closeout_snapshots(root, data), request_id)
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


def _historical_records(snapshots):
    return frozenset((snap.descriptor["path"], snap.descriptor["sha256"]) for snap in snapshots if snap.historical)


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
         policy: DispatchPolicy = DEFAULT_DISPATCH) -> dict:
    """拿到真实宿主回执后把 ID 写回原件，允许同图无关更新及在途撤回。

    池锁串行化同一 PM 的两个绑定，先检索已登记原件中的历史身份，再走原 update
    的 CAS 和首次绑定校验。丢失回包时重试同一绑定保持幂等，不触发宿主创建。
    """
    _, result = _bind_claim(root, pm_id, dispatch.claim_target(receipt), reference, policy, receipt)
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


def _bind_claim(root, pm_id, target, reference, policy, receipt):
    from lib.harness.settlement.closeout import closeout_host

    validate_reference(reference)
    host, native_pm = closeout_host(pm_id)
    if reference["host"] != host or reference["agent_id"] == native_pm:
        raise TaskGraphError("binding requires a distinct native child of the current PM host")
    path = str(dispatch.record_locator(target["record"], root=root))
    with _index(root, pm_id, create=False, recover=True) as (_, data):
        if receipt is None:
            # 查池可使用同一物理原件的别名，原领取和宿主标记始终使用登记时的拼写。
            path = _required_name(data["records"], path)
            target = {**target, "record": path}
        receipt = _original_claim(data["records"], target, receipt, action="binding")
        snapshots, errors = _read_pool(root, data["records"], registered_history=True)
        if errors:
            raise TaskGraphError(f"binding requires every registered original: {errors}")
        selected = None
        for snap in snapshots:
            for task in snap.tasks:
                if (snap.descriptor["path"] == path and task["request_id"] == target["request_id"]
                        and task["id"] == target["task_id"]):
                    if snap.historical:
                        raise TaskGraphError("registered historical standards only support original readback and occupancy")
                    selected = task, snap.descriptor["sha256"]
                elif task.get("agent_ref") == reference:
                    raise TaskGraphError("native ID is already bound to another registered task")
        if selected is None:
            raise TaskGraphError("claim target does not identify a registered task")
        task, sha = selected
        before = sha
        reject_unexpected_marker(task, receipt)
        if (task.get("claim_basis_sha256") != receipt["previous_sha256"]
                or task.get("claim_prior_state") != receipt["prior_state"]):
            raise TaskGraphError("binding requires the current task's original claim receipt")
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
        policy.check_binding(root, target, task, receipt, reference,
                             lambda: dispatch.execution_root(payload, task, root))
        if task.get("agent_ref") != reference:
            patch = {"tasks": {task["id"]: {"set": {"agent_ref": reference}}}}
            updated = publish_task_update(Path(path), root, payload, body, sha, patch, pool_operation=True)
            sha = dispatch._sha(updated["sha256"])
        return before, {"status": "bound", "target": target, "agent_ref": reference, "sha256": sha}


@contextmanager
def registered_task_reader(root: Path, pm_id: str, target: dict, *, recover: bool = False,
                           validate_snapshot: Callable[[dict, Path], None] | None = None):
    """锁定本 PM 的登记并按 SHA 读取原件，历史恢复可传入等价的原件校验。"""
    from lib.harness.task_graph.cli import is_standalone_prototype

    with _index(root, pm_id, create=False, recover=recover) as (_, data):
        path = _required_name(data["records"], target["record"])
        entry = data["records"][path]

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
                if member["request"] == target["request_id"]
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


def view(root: Path, pm_id: str, *, path: str | None, query: str | None, capacity: dict | None) -> dict:
    with _index(root, pm_id, create=False) as (_, data):
        entries = data["records"]
        if path:
            path = _required_name(entries, path)
        # 带容量时即使筛了单条也对完整池计算。筛选只影响返回的任务行，不能从
        # 资源占用中漏掉另一个原图或同一请求的其他成员。
        snapshots, errors = _read_pool(root, entries, selected=path if capacity is None else None,
                                       registered_history=True)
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
                       "sha256": snap.descriptor["sha256"], "state": task["state"], "active": active(task)}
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
        if capacity is not None:
            if errors:
                result["admission"] = None
            elif snapshots:
                result["admission"] = dispatch.admission("view", _manifest(root, snapshots, capacity),
                                                         historical_records=_historical_records(snapshots))
            else:
                result["admission"] = select_candidates((), capacity)
        return result


def _matches_claim(root: Path, pm_id: str, task: dict, receipt: dict) -> bool:
    if (not active(task) or task.get("agent_ref") or task.get("agent_retired")
            or task.get("claim_basis_sha256") != receipt["previous_sha256"]
            or task.get("claim_prior_state") != receipt["prior_state"]):
        return False
    reject_unexpected_marker(task, receipt)
    claim = task.get("antigravity_claim")
    if claim is not None:
        from lib.hosts.antigravity_dispatch import dispatch_marker

        return ("antigravity:" + claim["parent"] == pm_id
                and receipt.get("dispatch_marker") == dispatch_marker(root, receipt["target"],
                                                                       receipt["previous_sha256"], claim))
    return True


def recover(root: Path, pm_id: str, receipt: dict | None = None) -> dict:
    """显式迁移已有登记，返回现有查询的完整诊断，不会领取或启动宿主任务。"""
    with _index(root, pm_id, create=False, recover=True) as (file, data):
        snapshots, errors = _read_pool(root, data["records"], registered_history=True)
        if receipt is not None and not errors:
            target = dispatch.claim_target(receipt)
            entry = _require_entry(data["records"], target["record"])
            snap = next(snap for snap in snapshots if snap.descriptor["path"] == target["record"])
            if snap.historical:
                raise TaskGraphError("registered historical standards only support original readback and occupancy")
            task = _selected_task(snap, target)
            if not _matches_claim(root, pm_id, task, receipt):
                raise TaskGraphError("legacy receipt does not match the current unbound claim")
            claims = entry.setdefault("claims", {})
            previous = claims.get(task["id"])
            if previous is not None and previous != receipt:
                raise TaskGraphError("legacy receipt conflicts with the preserved original claim")
            if previous is None:
                claims[task["id"]] = receipt
                _save(file, data)
        status = "blocked" if errors else "recovered" if file.is_file() else "absent"
        return {"status": status, "registered_records": len(data["records"]), "errors": errors}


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


def operate(root: Path, pm_id: str, command: str, capacity: dict, *, target: dict | None = None,
            expected: str | None = None, receipt: dict | None = None, outcome: str | None = None,
            policy: DispatchPolicy = DEFAULT_DISPATCH) -> dict:
    if command == "claim":
        policy.check_pool_claim()
    with _index(root, pm_id, create=False, recover=True) as (file, data):
        entries = data["records"]
        if not entries:
            raise TaskGraphError("no registered records in this project and PM pool")
        if command == "release":
            # 仅持有调用方提供的 SHA 不能归还登记名额。
            _original_claim(entries, dispatch.claim_target(receipt), receipt, action="release")
        if target:
            target = {**target, "record": _required_name(entries, target["record"])}
        snapshots, errors = _read_pool(root, entries, registered_history=True)
        if errors:
            raise TaskGraphError(f"pool admission requires every registered original: {errors}")
        if target:
            actual = next(snap.descriptor["sha256"] for snap in snapshots if snap.descriptor["path"] == target["record"])
            if dispatch._sha(expected) != actual:
                raise TaskGraphError("target fingerprint changed; review the new record before another claim")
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
            entries[selected["record"]].setdefault("claims", {})[selected["task_id"]] = prepared
            _save(file, data)

        return dispatch.admission(command, _manifest(root, snapshots, capacity), target, receipt, outcome,
                                  freeze_prototype=freeze_prototype, prepare_claim=prepare_claim, policy=policy,
                                  historical_records=_historical_records(snapshots))
