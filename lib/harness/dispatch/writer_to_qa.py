"""Advance a registered Writer's verified delivery to the existing QA boundary."""

import json
from pathlib import Path
import re
import subprocess

from lib.delivery.worktree_cli import head
from lib.delivery.worktree_cli import scope as integration_scope
from lib.harness.dispatch import historical_evidence
from lib.harness.qa import applicable_standards, foundation, verification_inputs, writer_outcome
from lib.harness.settlement.closeout import closeout_host, evidence_path, relative_under, verify_evidence
from lib.harness.settlement.result import _evidence, _implementation_contract, _object
from lib.harness.task_graph import cli, records, shared_solution_records as solutions
from lib.harness.task_graph.fields import safe_relative_path
from lib.harness.task_graph.model import TaskGraphError
from lib.hosts.factory import handoff_policy
from lib.hosts.handoff import validated_scratch_slot


BUILD_PREFIX = historical_evidence.BUILD_VERIFICATION_PREFIX
STAGE_ERRORS = (OSError, ValueError, subprocess.SubprocessError)
EXPECTED_EXIT = re.compile(r"(?:exit(?: code)?|退出(?:码)?)\s*[:=]?\s*([0-9]+)\Z", re.IGNORECASE)


def _encoded(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")


def _reference(path, body):
    return {"path": str(path), "sha256": records.digest(body)}


def _read(root, entries, target):
    key = historical_evidence._required_name(entries, target["record"])
    if key != target["record"]:
        raise TaskGraphError("use the exact registered original record locator")
    historical_evidence._verify_persisted_entry(root, key, entries[key])
    snap = historical_evidence._snapshot(root, key, validate_ready=False)
    historical_evidence._check_binding(entries[key], snap)
    return snap, historical_evidence._selected_task(snap, target)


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
        index = historical_evidence._project_pool(root) / records.digest(identity["pm_id"].encode()) / "index.json"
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
    from lib.harness.dispatch.task_admission import _digest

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


def _seal_path(index, identity):
    return index.with_name(f"writer-delivery-{records.digest(_encoded(identity))}.json")


def _read_seal(index, identity):
    content = historical_evidence._private_body(_seal_path(index, identity))
    if content is None:
        raise TaskGraphError("current BUILD_VERIFIED lacks this registered Writer completion receipt")
    seal = _object(records.decode(content), {"identity", "entry", "verification", "previous_sha256", "writer_sha256"},
                   "registered Writer completion")
    if seal["identity"] != identity:
        raise TaskGraphError("registered Writer completion differs from the current bound delivery")
    return seal


def _publication_binding(root, inventory, target, task):
    entries = inventory["records"]
    claim = historical_evidence._original_claim(entries, target, None, action="Writer completion")
    if claim["previous_sha256"] != task["claim_basis_sha256"] or claim["prior_state"] != task["claim_prior_state"]:
        raise TaskGraphError("Writer completion requires the original claim and current bound identity")
    snap, bound = _read(root, entries, target)
    if bound != task:
        raise TaskGraphError("Writer completion differs from the current bound task")
    return historical_evidence._project_pool(root) / inventory["pm"] / "index.json", snap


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
    for inventory in historical_evidence._inventories(root, issues=issues):
        name = historical_evidence._registered_name(inventory["records"], target["record"])
        if name is not None:
            index, snap = _publication_binding(root, inventory, {**target, "record": name}, task)
            if task_delivery._read(index, task["agent_ref"]) is not None:
                return False
            if supplement is not None:
                # 独立补充 Writer 只提交原验证文件引用。先复核登记与未签发状态，
                # 再按原补充协议校验身份、版本、文件和命令，不能只认可引用的形状。
                files = {path: records.file_digest(root, path) for path in task["owned_paths"]}
                historical_evidence._supplement_build_evidence(root, snap, supplement, files, inventory["pm"])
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
        inventory = next(historical_evidence._inventories(root, pm_key=records.digest(pm.encode())), None)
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
    seal = _read_seal(historical_evidence._project_pool(root) / pm_key / "index.json", identity)
    recorded = BUILD_PREFIX + _encoded(entry).decode("utf-8").rstrip("\n")
    if seal["entry"] != recorded:
        raise TaskGraphError("supplemental Writer verification lacks its original registered completion")
    host, _ = closeout_host(pm_id)
    proof = _verification(root, original, snap, task, identity, verification, handoff_policy(host), replay=True)
    if any(not proof["files"].get(name) or proof["files"][name][0] != sha for name, sha in files.items()):
        raise TaskGraphError("supplemental Writer verification differs from the reviewed file bytes")
    return [verification, proof["task_pack"], *(row["output"] for row in proof["checks"])]


def _verify_scope_files(scope, writer, files):
    foundation._frozen_scope_paths(scope)
    # 只有仓库差异能证明代码变更。另列的受审输入不能算作文件交付。
    paths = (name for repo in scope["repositories"] for name in repo["changed_paths"])
    affected = {name for name in paths if any(Path(name).is_relative_to(owner) for owner in writer["owned_paths"])}
    if affected != set(files):
        raise TaskGraphError("exact QA scope differs from the affected paths in this Writer's verified delivery")


def verify_batch_writers(root, original, pm_id, qa, scope, writers):
    """复用原 Writer 私有交付。批次及其最终验收不能只核对触发 writer-to-qa 的作者。"""
    inventory = next(historical_evidence._inventories(root, pm_key=records.digest(pm_id.encode())), None)
    if inventory is None:
        raise TaskGraphError("batch requires the original registered PM")
    snap = historical_evidence._snapshot(root, str(original), validate_ready=False)
    if str(original) not in inventory["records"]:
        raise TaskGraphError("batch requires the original registered record")
    historical_evidence._check_binding(inventory["records"][str(original)], snap)
    index = historical_evidence._project_pool(root) / inventory["pm"] / "index.json"
    for writer in writers:
        target = {"record": str(original), "request_id": writer["request_id"], "task_id": writer["id"]}
        claim = historical_evidence._original_claim(inventory["records"], target, None, action="batch review")
        if (writer["state"] != "BUILD_VERIFIED" or not writer.get("agent_ref")
                or writer["agent_ref"] == qa.get("agent_ref")
                or writer.get("claim_basis_sha256") != claim["previous_sha256"]
                or writer.get("claim_prior_state") != claim["prior_state"]
                or historical_evidence._selected_task(snap, target) != writer):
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
    with historical_evidence._index(root, pm_id, create=False) as (_, data):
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
