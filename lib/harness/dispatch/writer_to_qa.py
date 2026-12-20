"""Advance a registered Writer's verified delivery to the existing QA boundary."""

import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from lib.delivery import writer_native_receipts as native
from lib.delivery.review_target import compare_target
from lib.delivery.worktree_cli import common_dir, git, head, local_objects_only, object_id, repository
from lib.delivery.worktree_cli import scope as integration_scope
from lib.harness.dispatch import admission_cli as dispatch, task_pool
from lib.harness.dispatch.continuation import active
from lib.harness.qa import applicable_standards, batches, foundation, verification_inputs, writer_outcome
from lib.harness.settlement.closeout import closeout_host, evidence_path, relative_under, verify_evidence
from lib.harness.settlement.result import _evidence, _implementation_contract, _object
from lib.harness.task_graph import cli, records, shared_solution_records as solutions, task_intent
from lib.harness.task_graph.fields import safe_relative_path
from lib.harness.task_graph.model import TaskGraphError
from lib.hosts.factory import handoff_policy
from lib.hosts.handoff import validated_scratch_slot
from lib.runtime.platform_fs import directory_lock


BUILD_PREFIX = task_pool.BUILD_VERIFICATION_PREFIX
STAGE_ERRORS = (OSError, ValueError, subprocess.SubprocessError)
EXPECTED_EXIT = re.compile(r"(?:exit(?: code)?|退出(?:码)?)\s*[:=]?\s*([0-9]+)\Z", re.IGNORECASE)


def _encoded(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")


def _reference(path, body):
    return {"path": str(path), "sha256": records.digest(body)}


def _read(root, entries, target):
    key = task_pool._required_name(entries, target["record"])
    if key != target["record"]:
        raise TaskGraphError("use the exact registered original record locator")
    task_pool._verify_persisted_entry(root, key, entries[key])
    snap = task_pool._snapshot(root, key, validate_ready=False)
    task_pool._check_binding(entries[key], snap)
    return snap, task_pool._selected_task(snap, target)


def _delivery_identity(root, pm_id, target, task):
    return {"schema_version": 1, "project": str(root), "pm_id": pm_id, **target,
            "agent_ref": task["agent_ref"], "claim_basis_sha256": task["claim_basis_sha256"],
            "task_revision": task.get("task_revision")}


def verification_identity(receipt):
    """Only claim fields locate a delivery. The seal separately pins the complete receipt digest."""
    keys = ("schema_version", "project", "pm_id", "record", "request_id", "task_id",
            "agent_ref", "claim_basis_sha256", "task_revision")
    if not receipt.keys() >= set(keys):
        raise TaskGraphError("Writer verification lacks its original claim identity")
    return {key: receipt[key] for key in keys}


def _accepted_pack(root, original, snap, task, accepted, *, replay):
    cli._execute("validate", accepted, root=root)
    current = cli.export_current_task_pack(snap.source, task["id"], root=root, record_path=original)
    sent = accepted["task"]
    if (sent["state"] != "RUNNING" or sent.get("agent_ref") != task["agent_ref"]
            or _implementation_contract(sent) != _implementation_contract(current["task"])
            or {key: value for key, value in accepted.items() if key != "task"}
            != {key: value for key, value in current.items() if key != "task"}):
        raise TaskGraphError("accepted Writer pack differs from the current approvals, task scope or bound identity")
    if not replay and sent["acceptance_evidence"] != current["task"]["acceptance_evidence"]:
        raise TaskGraphError("accepted Writer pack differs from the current verification contract")


def _file_fingerprints(files, execution, owners):
    if not isinstance(files, dict):
        raise TaskGraphError("Writer verification files must map exact project paths to their fingerprint and mode")
    for name, expected in files.items():
        if (safe_relative_path(name, "Writer verification file") != name
                or not any(Path(name).is_relative_to(owner) for owner in owners)):
            raise TaskGraphError(f"Writer verification file is outside its ownership: {name}")
        if expected != foundation._scoped_content(execution, name):
            raise TaskGraphError(f"Writer verification file changed: {name}")


def _failed_run(root, authority, pack_ref, check, files):
    from lib.harness.qa import verification_evidence

    _, identity, _, _, _ = authority
    ref = check["run_evidence"]
    data = verification_evidence._read_run(root, identity["pm_id"], identity["request_id"], ref)
    if (data["snapshot"]["identity"] != identity or data["task_pack"] != pack_ref
            or data["result"]["status"] != "failed"
            or data["result"]["check"] != {key: value for key, value in check.items() if key != "run_evidence"}):
        raise TaskGraphError("failed Writer check does not match the original verification run")
    current = verification_evidence._compare_snapshot(root, authority, data,
                                                        data["snapshot"]["environment"]["environment_sha256"])
    if any(current["scope"]["files"].get(name) != content for name, content in files.items()):
        raise TaskGraphError("failed Writer verification run does not cover the delivered bytes")


def _verification(root, original, snap, task, identity, reference, handoff, *, replay, allow_failure=False):
    workspace = Path(snap.descriptor["execution_roots"][task["id"]])
    slot = handoff.current_base(root) / validated_scratch_slot(task["request_id"])
    visited = [original]

    def independent_path(ref, label):
        path = evidence_path(ref)
        if relative_under(path, slot) is None or any(records.same_record(path, other) for other in visited):
            raise TaskGraphError(f"{label} requires independent original bytes in the request scratch")
        visited.append(path)
        return path

    def read(ref, label):
        independent_path(ref, label)
        return _evidence(ref, records.read_record, label)

    data = _object(records.decode(read(reference, "Writer verification")),
                   identity.keys() | {"task_pack", "files", "checks"}, "Writer verification", optional={"outcome", "self_review"})
    if (any(data[key] != value for key, value in identity.items()) or type(data["schema_version"]) is not int
            or type(data["task_revision"]) is not type(task.get("task_revision"))):
        raise TaskGraphError("Writer verification differs from the original PM, project, claim or revision")
    pack_path = evidence_path(data["task_pack"])
    if task.get("task_revision") is not None and (
            task.get("revision_ack", {}).get("delivery_source") != str(pack_path)):
        raise TaskGraphError("current revision requires the bound Writer's acknowledgment of this exact delivered pack")
    pack = records.decode(read(data["task_pack"], "accepted Writer task pack"))
    _accepted_pack(root, original, snap, task, pack, replay=replay)
    _file_fingerprints(data["files"], workspace, task["owned_paths"])
    if "outcome" in data:
        writer_outcome.validate(data["outcome"])
        if data["files"]:
            raise TaskGraphError("non-file outcome cannot replace a changed-file delivery")
    checks, commands = data["checks"], task["verification_commands"]
    if not isinstance(checks, list) or not checks or len(checks) != len(commands):
        raise TaskGraphError("Writer verification must cover each current command exactly once")
    failures, runs = [], {}
    for plan, observed in zip(commands, checks):
        structured = isinstance(plan, dict)
        fields = {"command", "exit_code", "output"}
        if structured:
            fields.add("expected")
            if plan.get("inputs"):
                fields.add("inputs")
        if isinstance(observed, dict) and "run_evidence" in observed:
            fields.add("run_evidence")
        _object(observed, fields, "Writer verification check")
        explicit = EXPECTED_EXIT.fullmatch(plan["expected"].strip()) if structured else None
        expected_exit = int(explicit[1]) if explicit else 0
        if (observed["command"] != (plan["run"] if structured else plan) or type(observed["exit_code"]) is not int
                or (structured and observed["expected"] != plan["expected"])):
            raise TaskGraphError("Writer verification command or exit outcome differs from the current plan")
        failed = observed["exit_code"] != expected_exit
        if failed:
            if not allow_failure:
                raise TaskGraphError("Writer verification command or exit outcome differs from the current plan")
            failures.append({"command": observed["command"], "exit_code": observed["exit_code"],
                             "expected_exit_code": expected_exit, "output": observed["output"]})
        output = independent_path(observed["output"], "Writer verification output")
        if "run_evidence" in observed:
            from lib.harness.qa import verification_evidence

            # _read_run checks the sealed log. Both result paths compare the exact
            # check and re-snapshot the live inputs, so do not read either twice.
            independent_path(observed["run_evidence"], "Writer verification run")
            authority = pack, identity, workspace, snap, task
            if failed:
                _failed_run(root, authority, data["task_pack"], observed, data["files"])
            else:
                ref = observed["run_evidence"]
                runs[ref["sha256"]] = verification_evidence.writer_check(
                    root, ref, authority, data["task_pack"], observed, data["files"])
        else:
            if "inputs" in observed and (not isinstance(observed["inputs"], dict)
                    or set(observed["inputs"]) != set(plan["inputs"])
                    or not records.fingerprints(workspace, observed["inputs"], [])["matched"]):
                raise TaskGraphError("Writer verification command inputs changed")
            verify_evidence(observed["output"])
            if records.record_path(output).stat().st_size == 0:
                raise TaskGraphError("Writer verification output must contain the original non-empty log")
    unresolved = []
    if not failures:
        index = task_pool._project_pool(root) / records.digest(identity["pm_id"].encode()) / "index.json"
        if "outcome" in data:
            writer_outcome.verify_delivery(root, index, workspace, task, data)
        else:
            verification_inputs.verify_writer_scope(workspace, task, data["files"], checks)
            unresolved = writer_outcome.verify_changes(index, workspace, task, identity, data, accepted=pack["task"])
            if unresolved and replay:
                check_history(_read_seal(index, identity), reference, data, unresolved=unresolved)
                unresolved = []
        from lib.harness.qa.acceptance import writer_review
        writer_review(pack, data, runs)
        if not replay:
            from lib.documents.project_reading import verify
            verify(root, pack, data["self_review"])
    return {"verification": reference, "task_pack": data["task_pack"], "files": data["files"], "checks": checks,
            **({"historical_paths": unresolved} if unresolved else {}),
            **({"outcome": data["outcome"]} if "outcome" in data else {}),
            **({"failures": failures} if failures else {})}


def check_history(seal, reference, data, *, unresolved=None):
    """按私有封存复核授权和原证据，返回收口应保全的路径，不用今天的工作树倒推历史。"""
    from lib.harness.dispatch.pool_control import _digest

    entry = records.decode(seal["entry"].removeprefix(BUILD_PREFIX))
    history = entry.get("historical_review", {}).copy()
    digest = history.pop("snapshot", None)
    if (not history.pop("user_event", None) or _digest(history) != digest
            or history.get("identity_sha256") != _digest(seal["identity"])
            or history.get("record_sha256") != seal["previous_sha256"]
            or not history.get("historical_paths")
            or unresolved is not None and history["historical_paths"] != unresolved
            or history.get("delivered_paths") != sorted(data["files"])
            or history.get("verification_sha256") != _digest(reference)
            or history.get("pack_sha256") != data["task_pack"]["sha256"]):
        raise TaskGraphError("historical Writer review differs from its original authorization")
    return [verify_evidence(proof) for proof in (history["scope"], *history["diffs"].values())]


def _native(root, pm_id, index, data, target, task, workspace, host, verification, codex_rollout, agy_inbox):
    if host == "codex":
        return native.codex_result(codex_rollout, pm_id.partition(":")[2], task["agent_ref"]["agent_id"],
                                   workspace, verification["sha256"])
    if host == "claude":
        return task_pool.claude_writer_completion(root, pm_id, index, data, target, task, verification["sha256"])
    from lib.hosts.antigravity_pool import writer_completion

    return writer_completion(root, Path(target["record"]), pm_id, task, agy_inbox, verification["sha256"])


def _seal_path(index, identity):
    return index.with_name(f"writer-delivery-{records.digest(_encoded(identity))}.json")


def _read_seal(index, identity):
    content = task_pool._private_body(_seal_path(index, identity))
    if content is None:
        raise TaskGraphError("current BUILD_VERIFIED lacks this registered Writer completion receipt")
    seal = _object(records.decode(content), {"identity", "entry", "verification", "previous_sha256", "writer_sha256"},
                   "registered Writer completion")
    if seal["identity"] != identity:
        raise TaskGraphError("registered Writer completion differs from the current bound delivery")
    return seal


def _publication_binding(root, inventory, target, task):
    entries = inventory["records"]
    claim = task_pool._original_claim(entries, target, None, action="Writer completion")
    if claim["previous_sha256"] != task["claim_basis_sha256"] or claim["prior_state"] != task["claim_prior_state"]:
        raise TaskGraphError("Writer completion requires the original claim and current bound identity")
    snap, bound = _read(root, entries, target)
    if bound != task:
        raise TaskGraphError("Writer completion differs from the current bound task")
    return task_pool._project_pool(root) / inventory["pm"] / "index.json", snap


def _direct_update_allowed(root, target, task, *, supplement):
    """无共享回执的源码直绑与 AGY 独立结算，不能替代受管双端的原生交付。"""
    from lib.harness.dispatch import task_delivery

    if task.get("native_creation_host") or verification_inputs.requires_writer_handoff(task):
        return False
    if "antigravity_claim" in task:
        return supplement is None and task["agent_ref"]["host"] == "antigravity"
    # 源码模式的原领取没有 PM 标识。只在此分支查找原件，复核领取并排除已签发
    # 的交付凭据。索引损坏且不能确认原件时，不能据此推断它是未受管任务。
    issues = []
    for inventory in task_pool._inventories(root, issues=issues):
        name = task_pool._registered_name(inventory["records"], target["record"])
        if name is not None:
            index, snap = _publication_binding(root, inventory, {**target, "record": name}, task)
            if task_delivery._read(index, task["agent_ref"]) is not None:
                return False
            if supplement is not None:
                # 独立补充 Writer 只提交原验证文件引用。先复核登记与未签发状态，
                # 再按原补充协议校验身份、版本、文件和命令，不能只认可引用的形状。
                files = {path: records.file_digest(root, path) for path in task["owned_paths"]}
                task_pool._supplement_build_evidence(root, snap, supplement, files, inventory["pm"])
            return True
    return supplement is None and not issues


def verify_publication(root, original, previous, current, before_sha, after_sha):
    """受管 Writer 的正式晋级只能消费同一原件 CAS 前准备的私有收据。"""
    prior = previous["tasks"] if "tasks" in previous else [previous["task"]]
    updated = {row["id"]: row for row in (current["tasks"] if "tasks" in current else [current["task"]])}
    for task in prior:
        if (task["task_type"] != "writer" or task["state"] != "BUILD_VERIFIED"
                or updated.get(task["id"], {}).get("state") != "BUILD_VERIFIED"):
            continue
        # 允许补记普通证据。不能另附一行伪造的代码收据来遮住已封存的无变更结论。
        old, new = ([item for item in row.get("acceptance_evidence", []) if item.startswith(BUILD_PREFIX)]
                    for row in (task, updated[task["id"]]))
        if old != new and any("historical_review" in records.decode(item[len(BUILD_PREFIX):]) for item in old):
            raise TaskGraphError("historical Writer review requires a new verified delivery")
        if old != new and writer_outcome.review_rows([task, updated[task["id"]]]):
            raise TaskGraphError("sealed Writer outcomes require a new verified delivery")
    completing = [task for task in prior if task["task_type"] == "writer" and task.get("surface_kind") != "design_ui"
                  and "claim_basis_sha256" in task and task["state"] != updated[task["id"]]["state"]
                  and updated[task["id"]]["state"] in {"BUILD_VERIFIED", "QA_SCOPE_READY", "QA"}]
    for task in completing:
        target = {"record": str(original), "request_id": task["request_id"], "task_id": task["id"]}
        entries = [item for item in updated[task["id"]]["acceptance_evidence"]
                   if item.startswith(BUILD_PREFIX) and item not in task["acceptance_evidence"]]
        entry = records.decode(entries[0][len(BUILD_PREFIX):]) if len(entries) == 1 else None
        if task.get("agent_ref") and (not entries or isinstance(entry, dict) and set(entry) == {"path", "sha256"}):
            supplement = updated[task["id"]] if entries else None
            if _direct_update_allowed(root, target, task, supplement=supplement):
                continue
        if not task.get("agent_ref") or len(entries) != 1:
            raise TaskGraphError("registered Writer completion requires writer-to-qa")
        if not isinstance(entry, dict) or "verification" not in entry:
            raise TaskGraphError("writer-to-qa requires the original Writer verification")
        host = task["agent_ref"]["host"]
        slot = handoff_policy(host).current_base(root) / validated_scratch_slot(task["request_id"])
        if relative_under(evidence_path(entry["verification"]), slot) is None:
            raise TaskGraphError("writer-to-qa requires the original request scratch")
        receipt = records.decode(_evidence(entry["verification"], records.read_record, "Writer verification"))
        pm = receipt.get("pm_id") if isinstance(receipt, dict) else None
        if not isinstance(pm, str) or closeout_host(pm)[0] != host:
            raise TaskGraphError("Writer verification belongs to another PM")
        # 验证文件中的 PM 只用于定向读取候选索引。发布锁内不能反向获取池锁；
        # 仍须核对原登记、原领取和 CAS 前封存的同一实例、修订、证据及前后像。
        inventory = next(task_pool._inventories(root, pm_key=records.digest(pm.encode())), None)
        if inventory is None:
            raise TaskGraphError("writer-to-qa requires the original PM index")
        index, snap = _publication_binding(root, inventory, target, task)
        seal = _read_seal(index, _delivery_identity(root, pm, target, task))
        if (seal["previous_sha256"], seal["writer_sha256"], seal["entry"], seal["verification"]) != (
                before_sha, after_sha, entries[0], entry["verification"]):
            raise TaskGraphError("writer-to-qa completion differs from the current registered Writer update")
        if "outcome" in entry:
            writer_outcome.check_baseline(index, root, task, receipt["task_pack"])
        else:
            execution = Path(snap.descriptor["execution_roots"][task["id"]])
            _file_fingerprints(receipt["files"], execution, task["owned_paths"])
            unresolved = writer_outcome.verify_changes(index, execution, task, seal["identity"], receipt)
            if unresolved:
                check_history(seal, entry["verification"], receipt, unresolved=unresolved)


def _failure_path(index, identity):
    return index.with_name(f"writer-failure-{records.digest(_encoded(identity))}.json")


def _read_failure(index, identity):
    raw = task_pool._private_body(_failure_path(index, identity))
    if raw is None:
        return None
    receipt = _object(records.decode(raw), {"identity", "verification", "native"}, "native Writer failure")
    if receipt["identity"] != identity:
        raise TaskGraphError("Writer failure receipt differs from the current revision or binding")
    evidence_path(receipt["verification"])
    return receipt


def _record_failure(root, original, snap, index, identity, verification, native_result):
    with solutions._locked_directories(task_pool._record_directories(root, (original,))):
        if records.digest(records.read_record(original, root=root)) != snap.descriptor["sha256"]:
            raise TaskGraphError("original changed before Writer failure could be recorded")
        task_pool._save(_failure_path(index, identity), {"identity": identity, "verification": verification,
                                                       "native": native_result})


def supplemental_evidence(root, snap, task, files, entry, pm_key):
    """Use shared Writer completion in existing supplemented Full QA review."""
    verification = entry["verification"]
    original = Path(snap.descriptor["path"])
    data = records.decode(_evidence(verification, records.read_record, "supplemental Writer verification"))
    pm_id = data.get("pm_id") if isinstance(data, dict) else None
    if not isinstance(pm_id, str) or records.digest(pm_id.encode("utf-8")) != pm_key:
        raise TaskGraphError("supplemental Writer verification belongs to another PM")
    target = {"record": str(original), "request_id": task["request_id"], "task_id": task["id"]}
    identity = _delivery_identity(root, pm_id, target, task)
    seal = _read_seal(task_pool._project_pool(root) / pm_key / "index.json", identity)
    recorded = BUILD_PREFIX + _encoded(entry).decode("utf-8").rstrip("\n")
    if seal["entry"] != recorded:
        raise TaskGraphError("supplemental Writer verification lacks its original registered completion")
    host, _ = closeout_host(pm_id)
    proof = _verification(root, original, snap, task, identity, verification, handoff_policy(host), replay=True)
    if any(not proof["files"].get(name) or proof["files"][name][0] != sha for name, sha in files.items()):
        raise TaskGraphError("supplemental Writer verification differs from the reviewed file bytes")
    return [verification, proof["task_pack"], *(row["output"] for row in proof["checks"])]


def _update(root, snap, task, operation, *, prepare=None):
    original = Path(snap.descriptor["path"])
    body = records.read_record(original, root=root)
    return cli.publish_task_update(original, root, snap.source, body, snap.descriptor["sha256"],
                                   {"tasks": {task["id"]: operation}}, pool_operation=True, prepare=prepare)


def _qa_task(root, entries, writer_snap, writer):
    request = writer["request_id"]
    light = writer["workflow_level"] == "Light"
    candidates = [(name, task_id) for name, entry in entries.items() for task_id, member in entry["members"].items()
                  if member["request"] == request and member["type"] == "qa" and "qa_batch_parent" not in member]
    if light:
        assessment = writer.get("handoff_assessment", {}).get("independent_qa")
        if assessment is None:
            return None, None, "light_assessment_required"
        if assessment == "not_required":
            outcome = "light_assessment_conflicts_with_registered_reviewer" if candidates else "light_qa_not_required"
            return None, None, outcome
    if len(candidates) != 1:
        return None, None, "unique_registered_reviewer_required"
    name, task_id = candidates[0]
    target = {"record": name, "task_id": task_id, "request_id": request}
    snap, qa = _read(root, entries, target)
    if qa["role"] != "xy-qa" or qa["workflow_level"] != writer["workflow_level"] or qa.get("agent_ref") == writer["agent_ref"]:
        raise TaskGraphError("QA requires the original independent Reviewer at the current workflow level")
    if not light and name != writer_snap.descriptor["path"] and not qa.get("agent_ref"):
        return None, None, "supplemental_writer_requires_bound_original_reviewer"
    return snap, qa, None


def _verify_scope_files(scope, writer, files):
    foundation._frozen_scope_paths(scope)
    # 只有仓库差异能证明代码变更。另列的受审输入不能算作文件交付。
    paths = (name for repo in scope["repositories"] for name in repo["changed_paths"])
    affected = {name for name in paths if any(Path(name).is_relative_to(owner) for owner in writer["owned_paths"])}
    if affected != set(files):
        raise TaskGraphError("exact QA scope differs from the affected paths in this Writer's verified delivery")


def verify_batch_writers(root, original, pm_id, qa, scope, writers):
    """复用原 Writer 私有交付。批次及其最终验收不能只核对触发 writer-to-qa 的作者。"""
    inventory = next(task_pool._inventories(root, pm_key=records.digest(pm_id.encode())), None)
    if inventory is None:
        raise TaskGraphError("batch requires the original registered PM")
    snap = task_pool._snapshot(root, str(original), validate_ready=False)
    if str(original) not in inventory["records"]:
        raise TaskGraphError("batch requires the original registered record")
    task_pool._check_binding(inventory["records"][str(original)], snap)
    index = task_pool._project_pool(root) / inventory["pm"] / "index.json"
    for writer in writers:
        target = {"record": str(original), "request_id": writer["request_id"], "task_id": writer["id"]}
        claim = task_pool._original_claim(inventory["records"], target, None, action="batch review")
        if (writer["state"] != "BUILD_VERIFIED" or not writer.get("agent_ref")
                or writer["agent_ref"] == qa.get("agent_ref")
                or writer.get("claim_basis_sha256") != claim["previous_sha256"]
                or writer.get("claim_prior_state") != claim["prior_state"]
                or task_pool._selected_task(snap, target) != writer):
            raise TaskGraphError("batch requires the original verified Writer and independent Reviewer")
        if writer.get("solution_decisions") and not solutions.filter_ready(original, [writer], [writer["id"]]):
            raise TaskGraphError("batch requires current shared solution approval")
        identity = _delivery_identity(root, pm_id, target, writer)
        seal = _read_seal(index, identity)
        if seal["entry"] not in writer["acceptance_evidence"]:
            raise TaskGraphError("batch lacks the registered Writer completion")
        evidence = _verification(root, original, snap, writer, identity, seal["verification"],
                                 handoff_policy(writer["agent_ref"]["host"]), replay=True)
        _verify_scope_files(scope, writer, evidence["files"])


def _verify_patch_baseline(location, repo, body, scratch):
    try:
        base = object_id(location, repo["base_revision"])
        object_id(location, repo["head_revision"])
        with records._scratch_directory(scratch) as folder:
            task_pool._private(folder)
        # 临时索引只读取原仓库对象，将已批准的基线装入私有请求目录。实际工作区、
        # 原索引和对象库不会被修改，项目写入 hook 也无需为临时索引执行。
        with TemporaryDirectory(prefix="qa-baseline-", dir=scratch) as raw:
            admin = Path(raw)
            (admin / "commondir").write_text(str(common_dir(location)) + "\n", encoding="utf-8")
            (admin / "HEAD").write_text(base + "\n", encoding="utf-8")
            isolated = (f"--git-dir={admin}", f"--work-tree={location}", "-c", f"core.hooksPath={os.devnull}")
            git(location, *isolated, "read-tree", base)
            git(location, *isolated, "apply", "--cached", "--check", "-", stdin=body)
    except STAGE_ERRORS as exc:
        raise TaskGraphError(f"QA diff before-image cannot be verified from the pinned Git baseline: {repo['path']}") from exc


@local_objects_only()
def _scope_operation(root, desired, planned, scratch):
    """Verify each proposed patch before passing the original freeze its unchanged operand."""
    diffs = planned.get("diffs", {})
    if (not isinstance(diffs, dict) or set(diffs) - {repo["path"] for repo in desired["repositories"]}
            or "scope_ref" in planned and set(planned) - {"scope_ref", "diffs", "projection_paths", "batch_writer_ids"}):
        raise TaskGraphError("QA scope diff evidence must identify its exact repository")
    for repo in desired["repositories"]:
        name = repo["path"]
        if name in diffs:
            body = _evidence(diffs[name], records.read_record, "exact QA diff")
            location = root / name
            if (records.digest(body) != repo["diff_fingerprint"] or location.resolve(strict=True) != location
                    or repository(location) != location):
                raise TaskGraphError(f"QA diff bytes or repository differ from the proposed scope: {name}")
            paths = [(Path(name) / item).as_posix() for item in verification_inputs.patch_paths(location, body)]
            if sorted(paths) != sorted(repo["changed_paths"]):
                raise TaskGraphError(f"QA diff paths differ from the proposed scope: {name}")
            try:
                git(location, "apply", "--reverse", "--check", "-", stdin=body)
            except ValueError as exc:
                raise TaskGraphError(f"QA diff after-image differs from the current repository: {name}") from exc
            _verify_patch_baseline(location, repo, body, scratch)
        else:
            target = {"repository": name, "kind": "uncommitted"}
            if repo["base_revision"] != repo["head_revision"]:
                target.update(kind="commit-range", base_revision=repo["base_revision"], head_revision=repo["head_revision"])
            candidate = {"qa_scope_ref": {"repositories": [repo]}, "qa_scope_fingerprint": repo["diff_fingerprint"]}
            compared = compare_target(candidate, {}, target, root)
            if compared["status"] != "match":
                raise TaskGraphError(f"exact QA diff evidence is required for {name}: {compared['reason']}")
    if "batch_writer_ids" in planned:
        if "projection_paths" in planned:
            raise TaskGraphError("document projection requires the final request review")
        return {"scope_ref": desired, "batch_writer_ids": planned["batch_writer_ids"]}
    return {"scope_ref": desired, "projection_paths": planned["projection_paths"]} if "projection_paths" in planned else desired


def _freeze_scope(root, data, snap, qa, target, desired, planned, ceiling, handoff):
    if not ceiling:
        raise TaskGraphError("record fingerprint changed; recheck before freezing the current QA scope")
    scratch = handoff.current_base(root) / validated_scratch_slot(target["request_id"])
    update = _scope_operation(root, desired, planned, scratch)
    if qa["id"] not in snap.binding["members"]:
        # 新节点和受审范围在同一 SHA 下发布，绝不留下一个可领取但无冻结的批次。
        # 只有持锁核实过原 Writer、PM 与批准的入口能派生节点。登记中断时新成员
        # 会被原 check_binding 拒绝，重新登记当前原件前不能领取。
        original = Path(target["record"])
        graph = {**snap.source, "tasks": [*snap.tasks, {**qa, "qa_scope_ref": desired, "qa_batch": batches.selection(
            snap.source, qa, planned["batch_writer_ids"])}]}
        before = cli.publish_task_update(original, root, graph, records.read_record(original, root=root),
                                         snap.descriptor["sha256"], {"tasks": {qa["id"]: {"freeze_qa_scope": update}}},
                                         pool_operation=True)
        task_pool.register_batch_reviewer(root, data, target, before["sha256"])
    else:
        before = _update(root, snap, qa, {"freeze_qa_scope": update})
    snap, qa = _read(root, data["records"], target)
    if snap.descriptor["sha256"] != before["sha256"]:
        raise TaskGraphError("QA original changed after freeze; inspect the current original")
    return snap, qa


def _qa_pack(root, snap, qa, writer_snap):
    original = Path(snap.descriptor["path"])
    if qa["workflow_level"] == "Light":
        args = cli._parser().parse_args(["task", "--root", str(root), "--input", str(original),
                                        "--source", writer_snap.descriptor["path"]])
        return cli._record_command(args)
    return cli.export_task_pack(snap.source, qa["id"], root=root, record_path=original, require_current_qa=True)


def _light_writer_targets(entries, qa):
    return [{"record": name, "request_id": qa["request_id"], "task_id": task_id}
            for name, entry in entries.items() for task_id, member in entry["members"].items()
            if member["request"] == qa["request_id"] and member["type"] == "writer" and member["level"] == "Light"]


def _light_writer(root, entries, qa):
    candidates = _light_writer_targets(entries, qa)
    if len(candidates) != 1:
        raise TaskGraphError("requires the one registered same-request Light Writer original")
    return _read(root, entries, candidates[0])


def _standards_writers(root, entries, snap, pack, checkpoint, additional=()):
    writers = [item for item in snap.source.get("tasks", []) if item["id"] in checkpoint["writer_ids"]]
    writers.extend(item for item in additional if item["id"] not in {writer["id"] for writer in writers})
    for item in pack.get("qa_supplemental_writers", []):
        target = {"record": item["record"]["path"], "request_id": pack["task"]["request_id"],
                  "task_id": item["task_id"]}
        _, supplement = _read(root, entries, target)
        writers.append(supplement)
    return writers


def _standards_paths(snap, pack, checkpoint, files=None):
    qa = pack["task"]
    if qa.get("qa_scope_ref"):
        return None
    if checkpoint["kind"] == "foundation":
        return files if len(checkpoint["writer_ids"]) == 1 else None
    integration = snap.source.get("worktree_integrations", {}).get(qa["request_id"])
    if integration and integration["head_revision"]:
        repo = Path(integration["root"])
        if head(repo) != integration["head_revision"]:
            raise TaskGraphError("current integration HEAD differs from the approved verification target")
        return integration_scope(repo, integration["target_base"], integration["head_revision"])["changed_paths"]
    return None


def preflight_standards(root, pm_id, original, pack, explicit):
    """Read registered mappings without claiming a prospective Reviewer."""
    task = pack["task"]
    target = {"record": str(original), "request_id": task["request_id"], "task_id": task["id"]}
    with task_pool._index(root, pm_id, create=False) as (_, data):
        entries = data["records"]
        snap, qa = _read(root, entries, target)
        additional = []
        writer_snap = snap
        if qa["workflow_level"] == "Light":
            writer_snap, writer = _light_writer(root, entries, qa)
            additional.append(writer)
            checkpoint = {"kind": "light", "writer_ids": [writer["id"]]}
        else:
            checkpoint = foundation.checkpoint(snap.source, qa, root=root)
        if _qa_pack(root, snap, qa, writer_snap) != pack:
            raise TaskGraphError("prospective QA pack differs from its current registered scope or approvals")
        writers = _standards_writers(root, entries, snap, pack, checkpoint, additional)
        return applicable_standards.prepare(root, pack, writers=writers,
                                            changed_paths=_standards_paths(snap, pack, checkpoint), explicit=explicit)


def _qa_phase(root, pm_id, entries, writer_snap, writer, *, scope, wanted, capacity, handoff, ceiling, files,
              observe_host_event=False):
    from lib.harness.dispatch.qa_checkpoint import batch_progress

    snap, qa, wait = _qa_task(root, entries["records"], writer_snap, writer)
    if wait:
        if wait == "light_qa_not_required":
            return {"status": "not_required", "next_action": "continue_light_delivery",
                    "assessment": writer["handoff_assessment"]}
        return {"status": "waiting", "reason": wait, "next_action": "resolve_current_qa_input"}

    def observed(result):
        if observe_host_event:
            result["run"] = task_pool.host_event_basis(snap, qa)
        return result

    original = Path(snap.descriptor["path"])
    target = {"record": str(original), "task_id": qa["id"], "request_id": qa["request_id"]}
    light = qa["workflow_level"] == "Light"
    integrated = []
    if qa["state"] == "QA_PASSED" and foundation.current_request_receipt(snap.source, qa, root=root, record_path=original):
        return observed({"status": "accepted", "target": target, "next_action": "continue_existing_closeout"})
    planned, desired = None, None
    if scope is not None:
        planned = records.decode(_evidence(scope, records.read_record, "exact QA scope"))
        desired = planned.get("scope_ref", planned) if isinstance(planned, dict) else planned
    explicit_batch = isinstance(planned, dict) and "batch_writer_ids" in planned
    if qa.get("withdrawal") or qa.get("agent_retired") and not (qa.get("qa_batch") and explicit_batch):
        return observed({"status": "waiting", "reason": "reviewer_unavailable", "next_action": "inspect_original_reviewer"})
    if explicit_batch:
        checkpoint = batches.selection(snap.source, qa, planned["batch_writer_ids"])
        if writer["id"] not in checkpoint["writer_ids"] or original != Path(writer_snap.descriptor["path"]):
            raise TaskGraphError("batch requires the triggering Writer in this original graph")
        if qa["state"] == "FAILED" and set(qa.get("qa_batch", {}).get("writer_ids", [])).intersection(checkpoint["writer_ids"]):
            # 父批继续保留原领取。只对有原生失败、同一作者返工的范围放行原子批复验，
            # 不能只凭公开图的 FAILED 字段把父批当作已释放。
            from lib.harness.dispatch.qa_settlement import require_review_rework
            require_review_rework(root, pm_id, target, snap.source, qa, batches.reviewed_writers(snap.source, qa))
        selected = batches.reviewer_for(snap.source, qa, checkpoint, root=root, record_path=original)
        if selected is None:
            return observed({"status": "waiting", "reason": "batch_already_reviewed",
                             "next_action": "continue_request_review",
                             **batch_progress(root, snap, qa, pending=False)})
        if selected is qa:
            # 显式选择降级父批也要在冻结前检查相交子批，不能等到签回时才发现死锁。
            integrated = batches.require_current(snap.source, qa, root, original, pm_id)
        qa = selected
        target["task_id"] = qa["id"]
        if qa.get("agent_retired") or qa.get("withdrawal"):
            raise TaskGraphError("batch requires its original available Reviewer")
        if active(qa) and (qa.get("qa_batch") != checkpoint or qa.get("qa_scope_ref") != desired):
            raise TaskGraphError("cannot replace an active QA batch")
    elif not light:
        if qa.get("qa_batch") and writer["id"] not in qa["qa_batch"]["writer_ids"]:
            return observed({"status": "waiting", "reason": "qa_batch_in_review", "next_action": "continue_original_reviewer",
                             **batch_progress(root, snap, qa, pending=True)})
        if not cli._execute("qa-ready", {**snap.source, "request_id": qa["request_id"]}, root=root,
                            record_path=original)["qa_ready"]:
            return observed({"status": "waiting", "reason": "writer_or_integration_barrier",
                             "next_action": "await_current_checkpoint", **batch_progress(root, snap, qa, pending=True)})
        checkpoint = foundation.checkpoint(snap.source, qa, root=root)
        if (scope is None and not qa.get("qa_scope_ref")) or qa["state"] == "FAILED":
            progress = batch_progress(root, snap, qa, pending=False)
            if progress.get("batch_candidates"):
                return observed({"status": "waiting", "reason": "qa_scope_required", **progress})
        integrated = batches.require_current(snap.source, qa, root, original, pm_id)
    else:
        checkpoint = {"kind": "light", "writer_ids": [writer["id"]]}
    needs_scope = light or (foundation.is_ordinary_reviewer(qa)
                            and qa["request_id"] not in snap.source.get("worktree_integrations", {}))
    writers = [writer] if light else [item for item in snap.tasks if item["id"] in checkpoint["writer_ids"]]
    outcomes = writer_outcome.review_rows(writers)
    if scope is not None:
        if checkpoint["kind"] == "foundation" or qa["request_id"] in snap.source.get("worktree_integrations", {}):
            raise TaskGraphError("current Foundation or isolated checkpoint supplies its own QA scope")
    elif outcomes and len(outcomes) == len(writers) and needs_scope and not qa.get("qa_scope_ref"):
        # 仅有非文件结论时无 Git 补丁可提交，仍用原 CAS 冻结全部真实验证，等待独立 QA。
        planned = desired = {"repositories": []}
    if planned is not None or scope is not None:
        if not isinstance(desired, dict):
            raise TaskGraphError("exact QA scope must identify the reviewed repositories")
        if desired.get("writer_outcomes", outcomes) != outcomes:
            raise TaskGraphError("QA scope differs from current verified Writer outcomes")
        if outcomes:
            desired = {**desired, "writer_outcomes": outcomes}
        _verify_scope_files(desired, writer, files)
        writer_outcome.require_cumulative_scope(desired, writers,
                                                frozen=qa.get("qa_scope_ref") if qa["state"] == "FAILED" else None)
        if checkpoint["kind"] == "batch" or qa.get("qa_batch_receipts") or batches.reviewers(snap.source, qa):
            verify_batch_writers(root, original, pm_id, qa, desired, writers)
        replacing = explicit_batch and (qa.get("qa_batch") != checkpoint or qa.get("qa_scope_ref") != desired)
        # 正式综合 FAIL 后先复验失效的子批，再核对整个新差异。降级后的原综合包
        # 只能用显式批次选择器按原闭包复审，不能借普通冻结清掉 qa_batch。
        if (qa["state"] == "FAILED" and foundation.is_ordinary_reviewer(qa) and checkpoint["kind"] == "request"
                and qa.get("qa_scope_ref") != desired and (integrated or qa.get("qa_batch_receipts")
                    or any(writer_outcome.historical_delivery(item) for item in writers))):
            from lib.harness.dispatch.qa_settlement import require_review_rework
            require_review_rework(root, pm_id, target, snap.source, qa, writers)
            replacing = True
        if not qa.get("qa_scope_ref") or replacing:
            snap, qa = _freeze_scope(root, entries, snap, qa, target, desired, planned, ceiling, handoff)
        if qa.get("qa_scope_ref") != desired:
            raise TaskGraphError("supplied QA scope differs from the existing freeze; verify the changed scope first")
    if needs_scope and not qa.get("qa_scope_ref"):
        return observed({"status": "waiting", "reason": "qa_scope_required", "next_action": "provide_exact_review_scope"})
    if needs_scope:
        _verify_scope_files(qa["qa_scope_ref"], writer, files)
    try:
        pack = _qa_pack(root, snap, qa, writer_snap)
    except TaskGraphError as exc:
        if planned is None or str(exc) != "PM-frozen QA scope is stale; freeze the current Writer scope before review":
            raise
        # 规范补派可改变审查指纹而不改变已验证文件。只有显式提供同一准确差异及当前
        # CAS 时才复用原冻结操作，Light FAIL 或不同范围仍由既有复审入口处理。
        snap, qa = _freeze_scope(root, entries, snap, qa, target, desired, planned, ceiling, handoff)
        pack = _qa_pack(root, snap, qa, writer_snap)
    if not set(qa["gates"]) <= set(pack["approved_gates"]):
        raise TaskGraphError("current Reviewer approvals are required")
    explicit = records.decode(_evidence(wanted, records.read_record, "applicable QA standards")) if wanted else None
    writers = _standards_writers(root, entries["records"], snap, pack, checkpoint, [writer])
    paths = _standards_paths(snap, pack, checkpoint, files)
    standards = applicable_standards.prepare(root, pack, writers=writers, changed_paths=paths,
                                             explicit=explicit)
    if standards["status"] != "matched":
        return observed({"status": "waiting", "reason": "qa_standards_input_required",
                         "next_action": standards["next_action"], "standards": standards})
    if snap.descriptor["path"] == writer_snap.descriptor["path"]:
        writer_snap = snap
    result = _publish_pack(root, entries, writer_snap, snap, qa, target, pack, checkpoint, capacity, handoff)
    if explicit_batch:
        # 用冻结后的原件重新排除已占用闭包。当前批次的准入或续办指令保持原义，
        # 其他候选可立即按最新 SHA 分别冻结，不必等待本批审完。
        parent_id = qa.get("qa_batch_parent", qa["id"])
        parent = next(item for item in snap.tasks if item["id"] == parent_id)
        progress = batch_progress(root, snap, parent, pending=False)
        if progress.get("batch_candidates"):
            result.update(batch_candidates=progress["batch_candidates"], parallel_next_action=progress["next_action"])
    if integrated and checkpoint["kind"] == "request":
        # 综合 QA 仍接收完整的交付清单与范围；仅附经本次原件复核的批次证据供复用。
        # 不修改历史任务包协议，也不允许外部提供的复用清单替代签回时重新核验。
        result["batch_reviews"] = [
            {"task_id": receipt["identity"]["task_id"], "agent_ref": receipt["identity"]["agent_ref"],
             "writer_ids": receipt["checkpoint"]["writer_ids"], "handoff": receipt["handoff"], "status": "passed"}
            for receipt in integrated]
    if wanted is None:
        result["standards"] = standards
    return observed(result)


def _publish_pack(root, entries, writer_snap, snap, qa, target, pack, checkpoint, capacity, handoff):
    body = _encoded(pack)
    key = records.digest(_encoded(target))
    folder = handoff.current_base(root) / validated_scratch_slot(qa["request_id"])
    path = folder / f"prospective-qa-{key}-{records.digest(body)}.json"
    for current in (writer_snap, snap):
        original = Path(current.descriptor["path"])
        if records.digest(records.read_record(original, root=root)) != current.descriptor["sha256"]:
            raise TaskGraphError("original changed before prospective QA export")
    with directory_lock(root, "project-task-pool-inventory"):
        registered = task_pool._registered_inventory(root, exclusive_request=(qa["request_id"], entries["pm"]))
        try:
            records.write_scratch_receipt(root, qa["request_id"], str(path), body, handoff=handoff, registered_paths=registered)
        except FileExistsError:
            if records.read_record(path) != body:
                raise TaskGraphError("prospective QA pack bytes changed") from None
        for current in (writer_snap, snap):
            original = Path(current.descriptor["path"])
            if records.digest(records.read_record(original, root=root)) != current.descriptor["sha256"]:
                raise TaskGraphError("original changed during prospective QA export")
    reasons = []
    if qa.get("agent_ref"):
        action = "continue_original_reviewer"
    elif active(qa):
        action = "bind_original_reviewer_claim"
    elif capacity is None:
        action, reasons = "await_claim_conditions", ["host_capacity_unknown"]
    else:
        snapshots, errors = task_pool._read_pool(root, entries["records"])
        if errors:
            action, reasons = "await_claim_conditions", ["registered_occupancy_unresolved"]
        else:
            try:
                result = task_pool._bounded_projection(root, entries, snapshots, [], capacity, target=target)
            except STAGE_ERRORS as exc:
                action, reasons = "await_claim_conditions", [f"admission: {exc}"]
            else:
                action = "claim_reviewer" if target in result["candidates"] else "await_claim_conditions"
                reasons = next((row["reasons"] for row in result["waiting"]
                                if all(row[k] == v for k, v in target.items())), [])
    return {"status": "ready", "target": target, "checkpoint": checkpoint, "next_action": action,
            "claim_blockers": reasons, "record_sha256": snap.descriptor["sha256"], "pack": _reference(path, body)}


@local_objects_only()
def _history_scope(root, task, scope, evidence, handoff):
    """按仓库复核累计差异和当前实物。历史提交范围不能冒充已变化的工作区。"""
    if scope is None:
        raise TaskGraphError("historical Writer review requires the exact cumulative --scope")
    planned = records.decode(_evidence(scope, records.read_record, "historical QA scope"))
    desired = planned.get("scope_ref", planned) if isinstance(planned, dict) else planned
    _verify_scope_files(desired, task, evidence["files"])
    scratch = handoff.current_base(root) / validated_scratch_slot(task["request_id"])
    _scope_operation(root, desired, planned, scratch)
    for repo in desired["repositories"]:
        location = root / repo["path"]
        selected = set(repo["changed_paths"]) & evidence["files"].keys()
        for directory in {(root / name).parent for name in selected}:
            if writer_outcome.repository_root(root, directory) != location:
                raise TaskGraphError("historical Writer path belongs to a different repository")
        if selected and repo["path"] not in planned.get("diffs", {}) and repo["base_revision"] != repo["head_revision"]:
            paths = [(root / name).relative_to(location).as_posix() for name in sorted(selected)]
            # 对提交区间额外核对当前工作区。Git diff 会漏掉删除后又出现的未跟踪同名文件。
            if (git(location, "--literal-pathspecs", "diff", "--no-ext-diff", "--no-textconv", "--name-only",
                    "-z", repo["head_revision"], "--", *paths)
                    or git(location, "--literal-pathspecs", "ls-files", "--others", "-z", "--", *paths)):
                raise TaskGraphError("historical Writer commit differs from the current worktree")
    return desired["repositories"], planned.get("diffs", {})


def advance(root, pm_id, target, expected, *, verification=None, codex_rollout=None, agy_inbox=None,
            scope=None, standards=None, capacity=None, installed=None, observe_host_event=False,
            preview_history=False, apply_history=False):
    """Resume at the last committed boundary; never claim, bind or accept a Reviewer."""
    host, _ = closeout_host(pm_id, installed)
    expected = dispatch._sha(expected)
    if codex_rollout is not None and host != "codex" or agy_inbox is not None and host != "antigravity":
        raise TaskGraphError("native result argument does not match the current host")
    target = {**target, "record": str(dispatch.record_locator(target["record"], root=root))}
    original = Path(target["record"])
    handoff = handoff_policy(host)
    with task_pool._index(root, pm_id, create=False) as (index, data):
        entries = data["records"]
        snap, task = _read(root, entries, target)
        response = {"target": target, "writer": {"state": task["state"], "active": active(task), "sha256": snap.descriptor["sha256"]}}
        if observe_host_event:
            response["run"] = task_pool.host_event_basis(snap, task)
        phase = "writer"
        try:
            if (task["task_type"] != "writer" or task["workflow_level"] not in {"Light", "Full"}
                    or cli.is_standalone_prototype(snap.source) or task.get("surface_kind") == "design_ui"
                    or task.get("withdrawal") or task["state"] not in {"RUNNING", "BUILD_VERIFIED"}
                    or task.get("agent_ref", {}).get("host") != host):
                raise TaskGraphError("requires the current original native-bound implementation Writer")
            claim = task_pool._original_claim(entries, target, None, action="Writer completion")
            if claim["previous_sha256"] != task.get("claim_basis_sha256") or claim["prior_state"] != task.get("claim_prior_state"):
                raise TaskGraphError("Writer completion requires the original claim and current bound identity")
            payload = cli.pack_snapshot(snap.source) if "task" in snap.source else snap.source
            task_intent.check_delivery(payload, task)
            if (not set(task["gates"]) <= snap.approved_gates or task.get("solution_decisions")
                    and not solutions.filter_ready(original, [task], [task["id"]])):
                raise TaskGraphError("Writer completion requires current applicable approvals")
            identity = _delivery_identity(root, pm_id, target, task)
            replay = task["state"] == "BUILD_VERIFIED"
            reviewing = preview_history or apply_history
            if reviewing and (replay or observe_host_event or preview_history and apply_history):
                raise TaskGraphError("historical review requires one explicit pending Writer handoff")
            failure = _read_failure(index, identity) if observe_host_event and not replay else None
            ceiling = expected == snap.descriptor["sha256"]
            if replay:
                # 正式原件已回写且含同一条证据，才允许使用先前核验的宿主结果恢复。
                # 旧 SHA 只能重放本次已提交结果，不能覆盖后来的原件或授权。
                sealed = _read_seal(index, identity)
                if sealed["entry"] not in task["acceptance_evidence"]:
                    raise TaskGraphError("current BUILD_VERIFIED lacks this registered Writer completion receipt")
                if verification is not None and verification != sealed["verification"]:
                    raise TaskGraphError("different verification was already accepted for this Writer delivery")
                if not ceiling and expected != sealed["previous_sha256"] and expected != sealed["writer_sha256"]:
                    raise TaskGraphError("record fingerprint changed; inspect the registered original")
                ceiling |= snap.descriptor["sha256"] == sealed["writer_sha256"]
                verification = sealed["verification"]
                if host == "claude":
                    task_pool.check_claude_delivery_replay(root, pm_id, index, data, target, task, "writer", verification["sha256"])
                elif observe_host_event and (codex_rollout is not None or agy_inbox is not None):
                    execution = Path(snap.descriptor["execution_roots"][task["id"]])
                    _native(root, pm_id, index, data, target, task, execution, host, verification, codex_rollout, agy_inbox)
                response["writer"].update(evidence=verification, registered=True)
                phase = "qa"
            else:
                if not ceiling:
                    raise TaskGraphError("record fingerprint changed; inspect the registered original")
                if task.get("agent_retired"):
                    raise TaskGraphError("await this active Writer's original verification receipt")
                if verification is None:
                    if failure is None:
                        raise native.NativeResultPending("await this active Writer's original verification receipt")
                    verification = failure["verification"]
            evidence = _verification(root, original, snap, task, identity, verification, handoff, replay=replay,
                                     allow_failure=observe_host_event and not replay)
            if reviewing and not evidence.get("historical_paths"):
                raise TaskGraphError("no unresolved historical paths; use the ordinary Writer handoff")
            if "outcome" in evidence:
                response["writer"]["outcome"] = evidence["outcome"]["kind"]
            if not replay:
                from lib.harness.dispatch.task_delivery import accepted_pack

                delivered = accepted_pack(root, pm_id, index, data, target, task, installed, archive=True)
                if delivered is not None and evidence["task_pack"] != delivered:
                    raise TaskGraphError("Writer verification requires the exact task-read delivery")
                execution = Path(snap.descriptor["execution_roots"][task["id"]])
                same_failure = failure is not None and failure["verification"] == verification
                if same_failure and codex_rollout is None and agy_inbox is None:
                    if host == "claude":
                        task_pool.check_claude_delivery_replay(root, pm_id, index, data, target, task, "writer",
                                                               verification["sha256"])
                    native_result = failure["native"]
                else:
                    native_result = _native(root, pm_id, index, data, target, task, execution, host, verification,
                                            codex_rollout, agy_inbox)
                if failure is not None and not same_failure:
                    run_field = {"codex": "turn_id", "claude": "batch_id", "antigravity": "source"}[host]
                    if failure["native"].get(run_field) == native_result.get(run_field):
                        raise TaskGraphError("current native Writer run conflicts with its recorded verification failure")
                if failures := evidence.get("failures"):
                    if not same_failure:
                        _record_failure(root, original, snap, index, identity, verification, native_result)
                    else:
                        native_result = failure["native"]
                    response["writer"].update(status="failed", reason="writer_verification_failed", failures=failures,
                                              evidence=verification, native=native_result, next_action="review_writer_failure")
                    return {**response, "record_sha256": snap.descriptor["sha256"]}
                if evidence.get("historical_paths"):
                    from lib.harness.dispatch import project_recovery
                    from lib.harness.dispatch.pool_control import _digest

                    _, reviewer, wait = _qa_task(root, entries, snap, task)
                    if wait or not foundation.is_ordinary_reviewer(reviewer):
                        raise TaskGraphError("historical review requires the original independent Full Reviewer")
                    if not reviewing:
                        response["writer"].update(
                            status="blocked", next_action="preview_historical_writer_delivery",
                            historical_paths=evidence["historical_paths"],
                            reason="Unproven pre-registration changes in a revised ordinary Full Writer. "
                                   "Original Codex or Claude PM: retain all files, reuse the verified handoff via "
                                   "writer-to-qa --preview-history --scope PATH --scope-sha256 SHA. "
                                   "Include every repository and untracked file. Independent QA remains mandatory.")
                        return {**response, "record_sha256": expected}
                    repositories, diffs = _history_scope(root, task, scope, evidence, handoff)
                    decision = project_recovery.review_history(root, pm_id, host, data["pm"], dict(
                        identity_sha256=_digest(identity), record_sha256=expected, verification_sha256=_digest(verification),
                        pack_sha256=evidence["task_pack"]["sha256"],
                        historical_paths=evidence.pop("historical_paths"), delivered_paths=sorted(evidence["files"]),
                        scope=scope, repositories=repositories, diffs=diffs, reviewer=reviewer["id"]), apply=apply_history)
                    if preview_history:
                        return {**response, **decision, "record_sha256": expected}
                    evidence["historical_review"] = decision
                entry = BUILD_PREFIX + _encoded({**evidence, "native_result": native_result}).decode("utf-8").rstrip("\n")
                operation = {"set": {"state": "BUILD_VERIFIED"}, "append": {"acceptance_evidence": [entry]}}
                if task.get("task_revision") is not None:
                    operation["revision_result"] = {"revision": task["task_revision"], "agent_ref": task["agent_ref"],
                                                    "source": verification["path"]}

                def prepare(new_sha):
                    # 私有准备回执先于原件 CAS。原件若未更新，此准备不构成结算。
                    task_pool._save(_seal_path(index, identity), {"identity": identity, "entry": entry,
                        "verification": verification, "previous_sha256": expected, "writer_sha256": new_sha})

                updated = _update(root, snap, task, operation, prepare=prepare)
                snap, task = _read(root, entries, target)
                if (not updated["updated"] or snap.descriptor["sha256"] != updated["sha256"]
                        or task["state"] != "BUILD_VERIFIED" or entry not in task["acceptance_evidence"]):
                    raise TaskGraphError("Writer completion requires readback of the committed original")
                response["writer"].update(registered=True, state=task["state"], active=active(task),
                                          sha256=snap.descriptor["sha256"], evidence=verification)
                phase = "qa"
            response["qa"] = _qa_phase(root, pm_id, data, snap, task, scope=scope, wanted=standards,
                                       capacity=capacity, handoff=handoff, ceiling=ceiling, files=evidence["files"],
                                       observe_host_event=observe_host_event)
        except STAGE_ERRORS as exc:
            waiting = not observe_host_event or isinstance(exc, native.NativeResultPending)
            response.setdefault(phase, {}).update(status="waiting" if waiting else "blocked", reason=str(exc),
                                                  next_action="recheck_current_" + phase + "_evidence")
        current_sha = records.digest(records.read_record(original, root=root))
        if current_sha != response["writer"]["sha256"]:
            current, observed = _read(root, entries, target)
            current_sha = current.descriptor["sha256"]
            response["writer"].update(state=observed["state"], active=active(observed), sha256=current_sha)
            if observed["state"] != "BUILD_VERIFIED":
                response["writer"].pop("registered", None)
                response["writer"].pop("evidence", None)
        qa = response.get("qa", {})
        if (qa.get("status") == "ready" and qa["target"]["record"] == target["record"]
                and qa["record_sha256"] != current_sha):
            response["qa"] = {"status": "waiting", "reason": "original_changed_after_qa_export",
                              "next_action": "recheck_current_qa_evidence"}
        response["record_sha256"] = current_sha
        return response
