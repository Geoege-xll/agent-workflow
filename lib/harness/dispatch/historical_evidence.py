"""Verify historical claims and preserve sealed evidence for standalone graph consumers."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import stat

from lib.harness.dispatch import admission_cli as dispatch
from lib.harness.qa import document_policy
from lib.harness.task_graph import records
from lib.harness.dispatch.continuation import active
from lib.harness.dispatch.legacy_index import publication_index, index_scope as _index_scope, inventories as _inventories, locked_cleanup_inventory as _cleanup_inventory, locked_index as _index, registered_inventory as _registered_inventory, registered_name as _registered_name, require_entry as _require_entry, required_name as _required_name
from lib.harness.dispatch.legacy_records import BUILD_VERIFICATION_PREFIX, Snapshot, check_binding as _check_binding, is_temporary_original as _temporary_original, preserve_original, preserve_receipts as _preserve_record_receipts, read_snapshots as _read_pool, record_storage, snapshot as _snapshot, verify_persisted_entry as _verify_persisted_entry
from lib.harness.dispatch.private_storage import is_storage_path, legacy_project_dir as _project_pool, read_private_bytes as _private_body, save_json as _save
from lib.hosts.dispatch_contract import CODEX_PREPARATION_MARKER, codex_ack_required
from lib.hosts.handoff import HandoffPolicy, SYSTEM_HANDOFF
from lib.runtime.platform_fs import directory_lock
from lib.runtime.safe_text import read_file
from lib.harness.task_graph.fields import paths_overlap
from lib.harness.task_graph.request_scope import check_record_scopes, request_scopes
from lib.harness.task_graph.model import VALID_TASK_TYPES, TaskGraphError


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


def _dispatch_marker(root, pm_id, receipt, task):
    """Match the historical pre-bind filename without exposing claims to the session reader."""
    scope = _index_scope(root, records.digest(pm_id.encode("utf-8")))
    body = json.dumps([scope, receipt, task["role"], task.get("task_revision")], sort_keys=True).encode("ascii")
    return "xyh_" + records.digest(body)[:32]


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
    if (not isinstance(reviewed, dict)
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


def _supplement_surface(source, task, review_source):
    if task["surface_kind"] == "non_ui":
        return
    change = task.get("ui_change", {})
    fingerprint = source.get("requirements_fingerprint")
    decision = change.get("prototype_decision") or {}
    authorized_direct_ui = (
        change.get("route") in {"UI-Patch", "UI-Page", "UI-Flow"}
        and change.get("design_delta") == "changed"
        and change.get("prototype_policy") == "waived_by_user"
        and decision.get("source") == "requirements_confirmation_user_choice"
        and decision.get("selected_policy") == "waived_by_user"
        and decision.get("requirement_fingerprint") == fingerprint
        and decision.get("affected_surfaces") == change.get("affected_surfaces")
        and source.get("ui_contract") == review_source.get("ui_contract")
    )
    if (task["surface_kind"] != "production_ui"
            or not (change.get("route") == "UI-Conformance" or authorized_direct_ui)
            or task["gates"] != ["requirements_approved"]
            or "requirements_approved" not in review_source.get("approved_gates", [])
            or not fingerprint or fingerprint != review_source.get("requirements_fingerprint")
            or "ui_contract" in review_source and source["ui_contract"] != review_source["ui_contract"]
            or any(ref["kind"] == "prototype_contract" for ref in change["design_authority_refs"])):
        raise TaskGraphError("supplemental production UI requires the same approved conformance or direct development")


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
    from lib.harness.qa.foundation import _claimed_scope_export, is_ordinary_reviewer
    from lib.harness.dispatch.document_projection import required_paths
    from lib.harness.qa.writer_outcome import require_cumulative_scope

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
    if _claimed_scope_export(qa):
        target = {"record": original.descriptor["path"], "request_id": request, "task_id": reviewer["id"]}
        claim = _original_claim(entries, target, None, action="pre-bind supplemental review pack")
        if (claim["previous_sha256"] != reviewer.get("claim_basis_sha256")
                or claim["prior_state"] != reviewer.get("claim_prior_state")
                or claim["claimed_sha256"] != original.descriptor["sha256"]):
            raise TaskGraphError("pre-bind supplemental review requires its original registered claim")
    pending = set(changed_paths)
    results = []
    # 原件若来自历史接受路径，已用其固定规则目录完成校验。
    # 只读取该已验证的任务快照，避免以当前规则目录重新解释历史任务。
    review_only = not any(task["request_id"] == request and task["task_type"] == "writer"
                          for task in original.tasks)
    for snap in snapshots:
        if snap is original:
            continue
        for task in snap.tasks:
            if task["request_id"] != request or task["task_type"] != "writer":
                continue
            owned = set(changed_paths) & set(task["owned_paths"])
            if not owned:
                if review_only:
                    raise TaskGraphError("review-only Full QA must include every registered Writer delivery")
                continue
            if (not owned <= pending or snap.descriptor["execution_roots"][task["id"]] != str(root)
                    or task["state"] != "BUILD_VERIFIED" or active(task) or task.get("withdrawal")
                    or not task.get("agent_ref") or not task.get("claim_basis_sha256")
                    or set(task["gates"]) - snap.approved_gates):
                raise TaskGraphError("supplemental Writer must be independently completed in this project with exact paths")
            _supplement_surface(snap.source, task, original.source)
            _supplement_standards(snap.source, task, owned, reviewed_standards)
            files = {name: records.file_digest(root, name) for name in sorted(owned)}
            proof = _supplement_build_evidence(root, snap, task, files, pm_key)
            if review_only:
                # 综合审查原件不含 Writer 节点时，全量范围只能由各个已封存原件证明。
                # 只覆盖部分交付的补丁即使逐行可应用，也不能用于签发综合 QA。
                receipt = proof[0]
                body = records.read_record(Path(receipt["path"]))
                if records.digest(body) != receipt["sha256"] or set(records.decode(body)["files"]) != owned:
                    raise TaskGraphError("review-only Full QA requires the complete verified Writer delivery")
                require_cumulative_scope(qa["qa_scope_ref"], [task])
                required = required_paths(root, {"tasks": [task]}, qa)
                baselines = qa.get("qa_projection_baselines", {})
                if required - baselines.keys():
                    raise TaskGraphError("review-only Full QA projection_paths must include every required document")
                if (baselines and task["controlled_document_access"]["adapter"]
                        != reviewer.get("controlled_document_access", {}).get("adapter")):
                    raise TaskGraphError("review-only Full QA requires one reviewed project adapter")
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


def registered_reviewer_for_supplement(root, writer_original, writer, reviewer_id):
    """Find the original same-PM Reviewer of a registered supplemental Writer."""
    request_id = writer["request_id"]
    original = str(dispatch.record_locator(str(writer_original), root=root))
    scopes = [entries for data in _inventories(root)
              if (entries := _request_entries(data["records"], request_id))]
    if len(scopes) != 1 or original not in scopes[0]:
        raise TaskGraphError("supplemental Writer rework requires the original registered PM request")
    entries = scopes[0]
    _verify_persisted_entry(root, original, entries[original])
    target = {"record": original, "request_id": request_id, "task_id": writer["id"]}
    writer_claim = _original_claim(entries, target, None, action="supplemental Writer rework")
    if (writer_claim["previous_sha256"] != writer.get("claim_basis_sha256")
            or writer_claim["prior_state"] != writer.get("claim_prior_state")):
        raise TaskGraphError("supplemental Writer rework requires this Writer's original claim")
    reviewers = [(path, task_id) for path, entry in entries.items()
                 for task_id, member in entry["members"].items()
                 if member["request"] == request_id and member["type"] == "qa" and "qa_batch_parent" not in member]
    if len(reviewers) != 1 or reviewers[0][1] != reviewer_id or reviewers[0][0] == original:
        raise TaskGraphError("supplemental Writer rework requires the one independent Reviewer original")
    path, _ = reviewers[0]
    _verify_persisted_entry(root, path, entries[path])
    reviewer = _snapshot(root, path, validate_ready=False)
    _check_binding(entries[path], reviewer)
    return reviewer.source, Path(path)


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


CLAUDE_OBSERVER_FILE = "claude-closeout-observation.json"
CLAUDE_STOP_FILE = "claude-closeout-stop-ticket"
CLAUDE_INBOX = "claude-closeout-inbox.json"
CLAUDE_INBOX_LOCK = "claude-closeout-ingress"
CLAUDE_INBOX_LIMIT = 64
CLAUDE_OBSERVER_LOCK_SECONDS = 2.0


def _claude_completion_agent(event):
    if event.get("hook_event_name") == "SubagentStop":
        return event["agent_id"]
    return event["tool_response"]["agentId"]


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


def _selected_task(snapshot: Snapshot, target: dict) -> dict:
    for task in snapshot.tasks:
        if task["id"] == target["task_id"] and task["request_id"] == target["request_id"]:
            return task
    raise TaskGraphError("target does not identify a registered task")


def _codex_worker_receipt(index, target):
    identity = [target[key] for key in ("record", "request_id", "task_id")]
    key = records.digest(json.dumps(identity, ensure_ascii=False, separators=(",", ":")).encode())
    return index.with_name("codex-worker-" + key + ".json")


WRITER_PREPARATION_MARKER = "writer-preparation-v1:"


def _claude_source_path(index, claim):
    # 用本次完整原领取回执寻址，隔离同目标的不同轮次，不改变对外领取和释放协议。
    key = records.digest(json.dumps(claim, sort_keys=True, ensure_ascii=False).encode())
    return index.with_name(f"claude-source-{key}.json")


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


def _writer_preparation_path(index, sha):
    return index.with_name(f"writer-preparation-{sha}.json")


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
