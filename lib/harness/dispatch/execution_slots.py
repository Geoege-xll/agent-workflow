"""已签收 Codex Writer 的执行与写入资格独立于业务交付，恢复前重查当前冲突。"""

from dataclasses import dataclass
import hmac
import os
from pathlib import Path
import re
import time
from types import SimpleNamespace

from lib.delivery import writer_native_receipts as native
from lib.harness.dispatch import admission, admission_cli as dispatch, managed_delivery, native_evidence
from lib.harness.dispatch import pool_storage, resource_ledger, task_delivery
from lib.harness.settlement.closeout import closeout_host
from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError, exclusive_paths


def _receipt_path(index, target):
    # 位置由原任务唯一确定，回执正文另核验领取和实例。旧池没有回执，继续保守计数。
    return index.with_name("execution-" + native_evidence._fingerprint(target) + ".json")


def _seal(index, ref, grant, receipt):
    # 复用同一实例的私有签发依据。与签收正文分开，禁止把执行回执当成签收或交付。
    key = managed_delivery.issuer(task_delivery._file(index, ref).with_suffix(".issued"), grant)
    return managed_delivery.seal(receipt, key)


def _receipt(index, target, ref, *, grant=None):
    raw = pool_storage.read_private_bytes(_receipt_path(index, target))
    if grant is None:
        grant = task_delivery._read(index, ref)
    receipt = _verified_receipt(index, target, ref, grant, raw)
    if grant and "authorization" in grant:
        identity = grant["facts"]["identity"]
        with resource_ledger.connect(Path(identity["project"])) as conn:
            resource_ledger.execution_state(conn, index.parent.name, target,
                identity["claim"]["previous_sha256"], ref, records.digest(raw) if raw is not None else "absent",
                lease_returned=bool(receipt and not receipt["resumed"] and receipt["schema_version"] == 2))
    return receipt


def _verified_receipt(index, target, ref, grant, raw):
    if raw is None:
        return None
    receipt = records.decode(raw)
    if (not isinstance(receipt, dict) or not grant or type(receipt.get("schema_version")) is not int
            or receipt["schema_version"] not in (1, 2)):
        raise TaskGraphError("invalid execution receipt")
    signature = receipt.pop("authorization", None)
    if (not isinstance(signature, str)
            or not hmac.compare_digest(_seal(index, ref, grant, receipt)["authorization"], signature)
            or receipt.get("target") != target or receipt.get("agent_ref") != ref
            or receipt.get("claim") != grant["facts"]["identity"]["claim"]
            or type(receipt.get("resumed")) is not bool):
        raise TaskGraphError("execution receipt differs from the original bound claim")
    return receipt


def require_resumed(index: Path, target: dict, ref: dict, *, grant=None) -> None:
    """持原 PM 池锁，在换发或实例开始新工作前检查；PM 收取既有成果无需恢复执行。"""
    if ref["host"] != "codex":
        return
    try:
        receipt = _receipt(index, target, ref, grant=grant)
    except task_delivery.ERRORS as exc:
        raise TaskGraphError("verify the original execution receipt before resume-execution") from exc
    if receipt is not None and not receipt["resumed"]:
        raise TaskGraphError("the original PM must run resume-execution before further work")


def _binding(root, pm_id, index, claim, task, preparation):
    from lib.harness.dispatch import host_events

    # 创建标记绑定派发时的修订号。后续修订仍须沿用首次绑定，不按日志日期或任务名选取。
    if preparation:
        revisions = [preparation["task_revision"]]
    else:
        revisions = {None, task.get("task_revision"), *(v["revision"] for v in task.get("revision_history", []))}
    matches = []
    for revision in revisions:
        original = {**task, "task_revision": revision}
        marker = host_events._dispatch_marker(root, pm_id, claim, original)
        parent = native_evidence.bound_parent(index, marker)
        if parent is not None:
            matches.append((original, marker, Path(parent)))
    if len(matches) != 1:
        raise TaskGraphError("expected exactly one original Codex creation binding")
    original, marker, parent = matches[0]
    launch = preparation["launch"].get("native_arguments") if preparation else None
    return original, marker, parent, launch


def observe(root, pm_id, index, claim, snap, task, grant, *, require_inventory=False):
    """原 PM 在锁外只读核对已签收实例的最新回合；返回原父段观察及不含正文的证明。"""
    host, _ = closeout_host(pm_id)
    ref = task["agent_ref"]
    facts = grant["facts"]
    thread = facts["thread"]
    if (host != "codex" or ref["host"] != host or not grant["accepted"] or "authorization" not in grant
            or facts["identity"]["claim"] != claim or facts["identity"]["agent_ref"] != ref
            or facts["revision"] != [task.get("task_revision"), task.get("qa_review_revision")]
            or not isinstance(thread, str) or not re.fullmatch(native.CODEX_THREAD_ID, thread)):
        raise TaskGraphError("require the current accepted Codex delivery and original binding")
    return _bound_turn(root, pm_id, index, claim, snap, task, thread, require_inventory=require_inventory)


def _bound_turn(root, pm_id, index, claim, snap, task, thread, *, require_inventory=True):
    """首签未读和已签收共用原生终态证明。分别核验交付，不能用其中一种代替另一种。"""
    from lib.harness.dispatch import delivery_recovery, host_events

    _, owner = closeout_host(pm_id)
    from lib.harness.dispatch import task_pool
    preparation = task_pool.read_writer_preparation(index, claim)
    reuse = (preparation or {}).get("reuse")
    if reuse:
        if reuse["terminal"]["thread"] != thread or reuse["agent_ref"] != task["agent_ref"]:
            raise TaskGraphError("serial dispatch differs from the original Codex child")
        claim = reuse["origin"]["claim"]
        task = {**task, "agent_alias": reuse["origin"]["alias"]}
        preparation = task_pool.read_writer_preparation(index, claim)
    original, marker, parent, launch = _binding(root, pm_id, index, claim, task, preparation)
    if not parent.is_absolute() or ".." in parent.parts or native.codex_rollout_thread(parent) != owner:
        raise TaskGraphError("Codex parent does not match the original PM")
    parents = native_evidence.ParentRollouts(root, owner, parent, host_events._codex_parent_rollouts(owner, parent),
                                            index=index, marker=marker, bound=True, read_only=True)

    def start(number, row):
        payload = row.get("payload")
        activity = payload.get("item") if isinstance(payload, dict) else None
        if (isinstance(activity, dict) and activity.get("type") == "SubAgentActivity"
                and activity.get("kind") == "started" and activity.get("agent_thread_id") == thread):
            return activity.get("id")

    events = parents.events(parent, start, limit=1)
    children = host_events._child_rollouts(thread)
    if len(events) != 1 or len(children) != 1:
        raise TaskGraphError("require one bound Codex start and unique original child rollout")
    args = SimpleNamespace(pm_id=pm_id, agent_id=task["agent_ref"]["agent_id"], native_parent_log=parent,
                           native_call_id=events[0][0], codex_rollout=children[0])
    observed = delivery_recovery._observe(root, owner, args, index, claim, snap, original,
                                           {"thread_id": thread}, launch, parents=parents, require_inventory=require_inventory)
    if reuse and observed[1]["child"]["turn_id"] == reuse["terminal"]["turn"]:
        raise TaskGraphError("previous Codex delivery cannot release the current execution")
    return observed


def _failed_review(root, pm_id, index, target, snap, task):
    """返工会使 Reviewer 轮次变化。用保留的失败范围、原包和实例定位这次已发布的 FAIL。"""
    from lib.harness.dispatch import qa_settlement as qa
    from lib.harness.qa import foundation

    matches = []
    for reviewer in snap.tasks:
        if (reviewer["state"] != "FAILED" or not foundation.is_full_reviewer(reviewer)
                or reviewer["request_id"] != task["request_id"] or reviewer.get("agent_retired")
                or not reviewer.get("agent_ref") or reviewer["agent_ref"] == task["agent_ref"]):
            continue
        identity = qa._identity(root, pm_id, {**target, "task_id": reviewer["id"]}, reviewer, qa._review_stage(reviewer))
        for failure in qa._failure_deliveries(snap.source, identity, reviewer.get("qa_result_scope")):
            ref = failure["proof"]["handoff"]
            if (failure["identity"][qa.FAIL_PACK_FINGERPRINT] == reviewer.get("qa_failed_pack_fingerprint")
                    and task["revision_source"].startswith(f"QA rework evidence: {ref['path']}@{ref['sha256']} ")):
                matches.append(failure)
    if len(matches) != 1:
        raise TaskGraphError("resume requires the current independent QA failure for this rework")
    failure, = matches
    body = pool_storage.read_private_bytes(qa._seal_path(index, failure["identity"]))
    seal = records.decode(body) if body else None
    if (not isinstance(seal, dict) or seal.get("full_fail_receipt") != failure or seal.get("verdict") != "FAIL"):
        raise TaskGraphError("resume requires the registered QA failure seal")
    pack, handoff = qa._evidence(failure["proof"], root, Path(target["record"]))
    if handoff["audit_result"] != "FAIL" or task["id"] not in pack["qa_checkpoint"]["writer_ids"]:
        raise TaskGraphError("the failed QA did not review this Writer")


def _rework(root, pm_id, index, data, target, snap, task, grant):
    """只衔接已验收的上一轮与正式 QA 返工。新版仍须重新准入后换发、签收。"""
    from lib.harness.dispatch import writer_to_qa as writer

    facts = grant["facts"]
    revision, review = facts["revision"]
    receipt = _receipt(index, target, task["agent_ref"], grant=grant)
    if (not receipt or receipt["resumed"] or receipt["delivery"] != grant["commitment"]
            or not grant["accepted"] or task["workflow_level"] != "Full" or review is not None
            or task.get("task_revision") != (revision or 0) + 1
            or {"revision_ack", "revision_result", "revision_change_sha256"} & task.keys()):
        raise TaskGraphError("resume requires an unconsumed execution receipt for the prior verified revision")
    identity, _, _ = task_delivery._project(root, pm_id, index, data, target, task["agent_ref"], "codex")
    if identity != facts["identity"] or facts["complete"] != facts["formal"]:
        raise TaskGraphError("rework requires the original approved Writer binding")
    pack = records.decode(records.read_record(Path(facts["formal"]["path"]), root=root))
    task_delivery._pack_ref(root, identity, pack, expected=facts["complete"])
    previous = writer._delivery_identity(root, pm_id, target, {**task, "task_revision": revision})
    seal = writer._read_seal(index, previous)
    evidence = task["acceptance_evidence"]
    if (not isinstance(seal["entry"], str) or not seal["entry"].startswith(writer.BUILD_PREFIX)
            or seal["entry"] not in evidence
            or task["revision_source"] not in evidence[evidence.index(seal["entry"]) + 1:]):
        raise TaskGraphError("resume requires the published Writer completion followed by QA rework")
    entry = records.decode(seal["entry"][len(writer.BUILD_PREFIX):])
    if (entry["task_pack"] != facts["formal"] or entry["verification"] != seal["verification"]
            or entry["native_result"]["turn_id"] != receipt["turn_id"]):
        raise TaskGraphError("rework differs from the released Writer delivery or terminal turn")
    _failed_review(root, pm_id, index, target, snap, task)
    return pack["task"], entry["native_result"]


def _running_writer(root, data, target, expected):
    from lib.harness.dispatch import host_events, task_pool

    claim = task_pool._original_claim(data["records"], target, None, action="Writer execution")
    _, snap, task = host_events._creation_task(root, target, claim["previous_sha256"], data)
    if expected is not None and snap.descriptor["sha256"] != dispatch._sha(expected):
        raise TaskGraphError("original changed; inspect the current Writer before changing its execution slot")
    if (task["task_type"] != "writer" or task["state"] != "RUNNING" or task.get("agent_retired")
            or task.get("native_creation_host") != "codex" or not task_pool.codex_ack_required(claim)
            or task.get("agent_ref", {}).get("host") != "codex"):
        raise TaskGraphError("execution requires a running Writer with its original Codex binding")
    return claim, snap, task


def _current(root, pm_id, index, data, target, expected=None, *, for_resume=False):
    claim, snap, task = _running_writer(root, data, target, expected)
    # 与交付复核同一路径，门禁、来源、当前版本和实际留存包缺一不可，不采信任务自报状态。
    grant = task_delivery._read(index, task["agent_ref"])
    prior = None
    if for_resume and grant and grant["facts"]["revision"][0] != task.get("task_revision"):
        prior = _rework(root, pm_id, index, data, target, snap, task, grant)
    else:
        task_delivery.accepted_pack(root, pm_id, index, data, target, task, "codex")
    return claim, snap, task, grant, prior


@dataclass(frozen=True)
class _Observation:
    receipt: dict
    record_sha: str
    parents: native_evidence.ParentRollouts
    proof: dict
    verification_sha: str | None
    child_stamp: tuple

    def recheck(self):
        from lib.harness.dispatch import host_events

        child = self.proof["child"]
        path = Path(child["source"])
        host_events._unique_codex_rollout(path, child["thread_id"])
        if native_evidence._stamp(path.lstat()) != self.child_stamp:
            raise TaskGraphError("bound child changed after its completed turn")
        self.parents.binding(self.proof["creation"])
        self.parents.check_complete(host_events._codex_parent_rollouts(
            self.receipt["owner"], Path(self.proof["creation"]["path"])))


def _observe_release(root, pm_id, index, claim, snap, task, grant, prior):
    # 正在暂停的旧回执只能按原签名范围复核，不能仅靠升级把旧保护改成已归还。
    raw = pool_storage.read_private_bytes(_receipt_path(index, claim["target"]))
    previous = _verified_receipt(index, claim["target"], task["agent_ref"], grant, raw)
    return observe_terminal(root, pm_id, index, claim, snap, task, grant, previous, prior=prior)


def observe_terminal(root, pm_id, index, claim, snap, task, grant, previous, *, prior=None):
    """只读核对已签收绑定和最新停写证据。previous 必须来自调用方已验签的执行记录。"""
    # 活动执行与撤销后隔离使用各自的账本证明。只共享原生观察，不重新签发或保存回执。
    held = bool(previous and not previous["resumed"] and previous["schema_version"] == 1)
    parents, proof, marker = observe(root, pm_id, index, claim, snap, prior[0] if prior else task, grant,
                                     require_inventory=held)
    if prior and any(proof["child"][field] != prior[1][field] for field in ("source", "turn_id", "event_sha256")):
        raise TaskGraphError("the original accepted Writer terminal evidence changed")
    events = proof["terminal"]["child_events_sha256"]
    receipt = {"schema_version": 1 if held else 2, "owner": pm_id.partition(":")[2], "claim": claim, "target": claim["target"],
               "agent_ref": task["agent_ref"], "revision": grant["facts"]["revision"],
               "delivery": grant["commitment"], "turn_id": proof["child"]["turn_id"],
               "events": len(events), "events_sha256": native_evidence._fingerprint(events),
               "execution_sha256": native_evidence._fingerprint([grant["commitment"], proof]), "resumed": False}
    # 同一次观察内重查唯一性、物理文件和时间戳。完整摘要在锁外只复核一次，
    # 后续发布与准入无需反复读取整段子会话；任何追加或原地改写均须重新观察。
    from lib.harness.dispatch import host_events
    path = Path(proof["child"]["source"])
    stamp = native_evidence._stamp(path.lstat())
    if host_events._rollout_digest(path).hex() != proof["child"]["source_sha256"]:
        raise TaskGraphError("bound child changed during observation")
    return _Observation(receipt, snap.descriptor["sha256"], parents, proof, marker, stamp)


def inspect_releases(root, pm_id, *, include_active=False, failures=None):
    """先取私有回执指向的已签收版本，再锁外核对原生日志。任何缺口都不减占用。"""
    from lib.harness.dispatch import task_pool
    from lib.harness.dispatch.delivery_recovery import TerminalEvidenceError

    if not can_reclaim(pm_id, "codex"):
        return {}
    pending = []
    with task_pool._index(root, pm_id, create=False, shared=True) as (index, data):
        # 仅自动回收入口需要观察尚无归还回执的实例。索引里的历史领取不触发宿主扫描。
        writers = resource_ledger.bound_writers(root, data["pm"]) if data["records"] else set()
        for path, name in sorted(writers):
            claim = data["records"].get(path, {}).get("claims", {}).get(name)
            if not claim:
                continue
            target = claim["target"]
            try:
                if not include_active and not _receipt_path(index, target).is_file():
                    continue
                current = _current(root, pm_id, index, data, target, for_resume=True)
                receipt = _receipt(index, target, current[2]["agent_ref"], grant=current[3])
                if include_active or receipt and not receipt["resumed"]:
                    pending.append((current, receipt))
            except task_delivery.ERRORS:
                continue
    observations = {}
    for current, receipt in pending:
        try:
            observation = _observe_release(root, pm_id, index, *current)
            if observation.receipt == receipt or include_active and (not receipt or receipt["resumed"]):
                target = observation.receipt["target"]
                observations[target["record"], target["task_id"]] = observation
        except TerminalEvidenceError as exc:
            if failures is not None:
                descriptor = current[1].descriptor
                failures[descriptor["path"], current[2]["id"], descriptor["sha256"]] = exc.reason
        except task_delivery.ERRORS:
            continue
    return observations


def _pending(receipt, grant, execution):
    """准入到实际派发之间先预留宿主名额。新轮启动后由宿主剩余量体现，不重复扣减。"""
    from lib.harness.dispatch import host_events

    thread = grant["facts"]["thread"]
    children = host_events._child_rollouts(thread)
    if len(children) != 1:
        return True
    previous = False

    def project(number, row):
        nonlocal previous
        if not number and not native._codex_child_metadata(row, thread, receipt["owner"],
                                                          receipt["agent_ref"]["agent_id"], execution):
            raise TaskGraphError("resumed child metadata changed")
        item = row.get("payload")
        if row.get("type") == "event_msg" and isinstance(item, dict):
            if item.get("type") == "task_complete" and item.get("turn_id") == receipt["turn_id"]:
                previous = True
            if (previous and item.get("type") == "task_started" and item.get("turn_id") != receipt["turn_id"]
                    and isinstance(item.get("turn_id"), str) and re.fullmatch(native.CODEX_THREAD_ID, item["turn_id"])):
                return True

    return not host_events._native_events(children[0], project, source="child", stop_after=bool)


def project(index, data, snapshots, observations):
    """持池锁以当前原件和私有回执复核锁外观察，仅将有效的执行例外交给准入。"""
    from lib.harness.dispatch import native_reuse
    result = {key: {"native_history": True, "execution_active": False}
              for key in native_reuse.history(index, data, snapshots)}
    for snap in snapshots:
        path = snap.descriptor["path"]
        for task in snap.tasks:
            if task["state"] == "STOP_REQUESTED" and task.get("withdrawal", {}).get("reason", "").startswith("detach:"):
                with resource_ledger.connect(Path(data["project"])) as conn:
                    if resource_ledger.revoked(conn, data["pm"], path, task, snap.descriptor["sha256"]):
                        result[path, task["id"]] = dict(execution_active=False, management_revoked=True,
                                                       file_protection=True)
                continue
            if (task["state"] != "RUNNING" or task["task_type"] != "writer"
                    or task.get("native_creation_host") != "codex" or not task.get("agent_ref")):
                continue
            key = path, task["id"]
            target = {"record": path, "request_id": task["request_id"], "task_id": task["id"]}
            try:
                grant = task_delivery._read(index, task["agent_ref"])
                receipt = _receipt(index, target, task["agent_ref"], grant=grant)
                if not receipt:
                    continue
                if receipt["resumed"]:
                    result[key] = {"execution_active": True, "execution_pending": True}
                    execution = Path(snap.descriptor["execution_roots"][task["id"]])
                    if not _pending(receipt, grant, execution):
                        result.pop(key)
                    continue
                observation = observations.get(key)
                if (observation and observation.receipt == receipt and observation.record_sha == snap.descriptor["sha256"]
                        and receipt["claim"] == data["records"][path].get("claims", {}).get(task["id"])
                        and grant["accepted"] and grant["commitment"] == receipt["delivery"]):
                    observation.recheck()
                    result[key] = _released_fields(receipt)
                    if observation.verification_sha:
                        result[key]["writer_verification_sha256"] = observation.verification_sha
            except task_delivery.ERRORS:
                # 观察失败不是终态。实际归还/恢复入口会返回精确错误；视图继续保留资源。
                result[key] = {"execution_active": True, "execution_pending": True}
                continue
    return result


def _released_fields(receipt):
    return {"execution_active": False, "file_protection": receipt["schema_version"] != 2,
            "execution_sha256": receipt["execution_sha256"],
            "execution_turn_id": receipt["turn_id"], "resume_entry": "resume-execution"}


def recheck(executions, observations):
    """在领取/恢复发布前排除锁外观察后的原生日志追加。"""
    for key, fields in executions.items():
        if not fields.get("native_history") and not fields.get("management_revoked") and not fields["execution_active"]:
            observations[key].recheck()


def _save(index, grant, receipt, expected, observed, *, resume_lease=None):
    from lib.harness.dispatch import task_pool

    target, ref = receipt["target"], receipt["agent_ref"]
    original = Path(target["record"])
    root = Path(grant["facts"]["identity"]["project"])
    # 一次原子替换既发布恢复占用，也消费旧轮次；没有“已给续派许可、尚未扣名额”的窗口。
    with records._publication_lock(task_pool.record_storage(original, root=root)):
        if records.digest(records.read_record(original, root=root)) != expected:
            raise TaskGraphError("Writer changed before execution publication")
        observed.recheck()
        task_delivery.archive_acceptance(index, ref, grant)
        resource_ledger.execution(root, _receipt_path(index, target), target, receipt, expected,
                                  _seal(index, ref, grant, receipt), resume_lease=resume_lease)
        if _receipt(index, target, ref, grant=grant) != receipt:
            raise TaskGraphError("check the retained execution receipt in resume-view")


def require_successor(prior, turn, events):
    """已恢复的回合只能由严格延长已验签事件序列的新完成回合结算。"""
    if (not prior["resumed"] or prior["turn_id"] == turn
            or len(events) <= prior["events"]
            or native_evidence._fingerprint(events[:prior["events"]]) != prior["events_sha256"]):
        raise TaskGraphError("require a new completed turn after resume-execution")


def _release_grant(root, pm_id, index, data, observed):
    """原 PM 持锁复核锁外观察。已经归还返回 None，否则返回本轮仍有效的签收证明。"""
    receipt = observed.receipt
    target = receipt["target"]
    claim, _, task, grant, _ = _current(root, pm_id, index, data, target, observed.record_sha)
    if (claim != receipt["claim"] or grant["commitment"] != receipt["delivery"]
            or task["agent_ref"] != receipt["agent_ref"]):
        raise TaskGraphError("Codex binding or delivery changed during terminal observation")
    prior = _receipt(index, target, task["agent_ref"], grant=grant)
    if prior == receipt:
        return None
    if prior:
        require_successor(prior, receipt["turn_id"], observed.proof["terminal"]["child_events_sha256"])
    return grant


def can_reclaim(pm_id, installed):
    return (installed == "codex" and pm_id.startswith("codex:")
            and os.environ.get("CODEX_THREAD_ID") == pm_id.partition(":")[2])


def reclaim(root, pm_id, index, data, observations, *, installed, exclude=None):
    """仅在原 PM 的写入入口持排他池锁调用。观察不完整时保留占用，发布故障必须上报。"""
    if not can_reclaim(pm_id, installed):
        return
    for observed in observations.values():
        receipt = observed.receipt
        if receipt["target"] == exclude:
            continue
        try:
            grant = _release_grant(root, pm_id, index, data, observed)
            if grant is None:
                continue
            observed.recheck()
        except task_delivery.ERRORS:
            # 旧原件、续派或更新后的交付不能借用先前回合。其余独立任务仍可继续。
            continue
        _save(index, grant, receipt, observed.record_sha, observed)


def _release(root, pm_id, target, expected, *, preview=False, expected_turn=None):
    from lib.harness.dispatch import host_events, task_pool

    with task_pool._index(root, pm_id, create=False, shared=preview) as (index, data):
        current = _current(root, pm_id, index, data, target, expected)
    observed = _observe_release(root, pm_id, index, *current)
    receipt = observed.receipt
    # 同一原件可在不改变图摘要的情况下归还、恢复并完成新一轮。
    # 恢复视图生成的旧参数只对应当时核验的回合，不能隐式归还下一轮。
    if expected_turn is not None and expected_turn != receipt["turn_id"]:
        raise TaskGraphError("Writer turn changed; refresh resume-view before release-execution")
    deadline = time.monotonic() + host_events.LOCK_SECONDS
    with task_pool._index(root, pm_id, create=False, shared=preview, lock_deadline=deadline) as (index, data):
        grant = _release_grant(root, pm_id, index, data, observed)
        observed.recheck()
        if grant is not None:
            if preview:
                return receipt["turn_id"]
            _save(index, grant, receipt, expected, observed)
        elif preview:
            raise TaskGraphError("execution already released; refresh resume-view")
    return {"status": "execution_released",
            "next_action": "verify_original_writer_result" if observed.verification_sha else "resume_execution",
            **_released_fields(receipt)}


def recovery_step(root, pm_id, row, *, after_reclaim=False):
    """原 PM 恢复和只读视图共用动作。返回参数而非命令文本，执行时仍走完整复验。"""
    from lib.harness.dispatch import delivery_recovery, task_pool

    if (not can_reclaim(pm_id, "codex") or row.get("host_event") != "writer" or row.get("execution_pending")):
        return {}
    target = {key: row[key] for key in ("record", "request_id", "task_id")}
    expected = row["sha256"]
    args = ["--root", str(root), "--pm-id", pm_id, "--record", row["record"],
            "--request-id", row["request_id"], "--task-id", row["task_id"], "--expect-sha256", expected]
    if not row["execution_active"]:
        # 正常答复仍须走独立的 Writer 验收。没有验收标记或已进入正式返工时，
        # 仅发放原实例的恢复参数，不能沿用上次容量，更不能替 PM 发起续派。
        if row["next_action"] == "verify_original_writer_result":
            return {"result_entry": "writer-to-qa"}
        return {"resume_args": ["resume-execution", *args, "--execution-sha256", row["execution_sha256"]],
                "required_flags": ["--host-available-subagents"],
                "missing": ["fresh_capacity"]}
    missing = ["latest_completed_turn"]
    if row.get("recovery_entry") == "settle-undelivered":
        missing.append("list_agents")
    unknown = {"next_action": "inspect_bound_agent", "missing": missing,
               "recheck_args": ["recover", "--root", str(root), "--pm-id", pm_id]}
    try:
        if row.get("release_entry") == "release-execution":
            # 本次恢复已查过签收和日志。不得再扫一遍把另一个回合的证据拼接到旧观察上。
            if after_reclaim:
                return unknown
            turn = _release(root, pm_id, target, expected, preview=True)
            return {"phase": "terminal_verified", "next_action": "release_execution", "execution_turn_id": turn,
                    "action_args": ["release-execution", *args, "--expect-turn-id", turn]}
        if row.get("recovery_entry") != "settle-undelivered":
            return {}
        with task_pool._index(root, pm_id, create=False, shared=True) as (index, data):
            claim, snap, task = _running_writer(root, data, target, expected)
            ref = task["agent_ref"]
            delivery, _ = delivery_recovery._unread(root, pm_id, index, data, claim, task, ref)
        # 首轮 ACK 不证明续派已结束。核销入口另需 PM 的影响审查，且必须先预览再确认。
        _, proof, _ = _bound_turn(root, pm_id, index, claim, snap, task, delivery["thread_id"])
        with task_pool._index(root, pm_id, create=False, shared=True) as (index, data):
            current, _, writer = _running_writer(root, data, target, expected)
            if current != claim or delivery_recovery._unread(root, pm_id, index, data, current, writer, ref)[0] != delivery:
                raise TaskGraphError("first delivery changed during observation")
        child, creation = proof["child"], proof["creation"]
        basis = claim["previous_sha256"]
        return {"phase": "terminal_undelivered", "next_action": "review_undelivered",
                "missing": ["impact_review", "preview_confirmation"], "execution_turn_id": child["turn_id"],
                "child_sha256": child["source_sha256"],
                "action_args": ["settle-undelivered", *args, "--agent-id", ref["agent_id"], "--claim-sha256", basis,
                                "--native-parent-log", creation["path"], "--native-call-id", creation["call_id"],
                                "--codex-rollout", child["source"]],
                "required_flags": ["--impact-review", "--impact-sha256"]}
    except delivery_recovery.TerminalEvidenceError as exc:
        return {**unknown, "terminal_blocker": exc.reason}
    except task_delivery.ERRORS:
        # 宿主列表未列出、活动不完整、修订已变或交付证明损坏都不能推断实例已退出。
        return unknown


def _resume(root, pm_id, target, expected, execution_sha, capacity):
    from lib.harness.dispatch import host_events, task_pool

    admission.validate_capacity(capacity)
    dispatch._sha(execution_sha)
    observations = inspect_releases(root, pm_id, include_active=True)
    deadline = time.monotonic() + host_events.LOCK_SECONDS
    # 与 claim 完全相同的池锁 -> 项目准入锁顺序。先核原领取及已归还轮次，再查整个池，
    # 同批未领取候选只是建议，不抢占原实例这次真正的准入。
    with (task_pool._index(root, pm_id, create=False, lock_deadline=deadline) as (index, data),
          dispatch._project_lock(root)):
        _, snap, task, grant, prior = _current(root, pm_id, index, data, target, expected, for_resume=True)
        reclaim(root, pm_id, index, data, observations, installed="codex", exclude=target)
        snapshots, errors = task_pool._read_pool(root, data["records"])
        executions = project(index, data, snapshots, observations)
        key = target["record"], target["task_id"]
        if executions.get(key, {}).get("execution_sha256") != execution_sha:
            raise TaskGraphError("resume requires the latest unconsumed execution receipt in resume-view")
        projection = task_pool._bounded_projection(root, data, snapshots, errors, capacity, executions=executions)
        if projection is None or not all(admission.available_slots(
                capacity, projection["active_subagents"], projection["active_writers"],
                projection["unbound_claims"], projection["pending_resumes"])):
            raise TaskGraphError("no execution capacity; keep the Writer paused and recheck admission")
        # 按本轮原件重建资格，返工不能从旧回执恢复路径。SQL 事务负责冲突检查与预占。
        workspace = snap.descriptor["execution_roots"][task["id"]]
        lease = [task["id"], workspace, pool_storage.node_identity(Path(workspace)),
                 exclusive_paths(task), task.get("semantic_locks", [])]
        recheck(executions, observations)
        _save(index, grant, {**observations[key].receipt, "resumed": True}, expected, observations[key],
              resume_lease=lease)
    return {"status": "execution_resumed", "execution_active": True, "execution_pending": True,
            "next_action": "refresh_bound_task" if prior else "followup_task", "agent_ref": task["agent_ref"]}


def change(root, pm_id, target, expected, *, installed, execution_sha=None, capacity=None, expected_turn=None):
    """原 PM 归还名额或持上一轮回执重新准入。原任务、路径锁及验收状态均不变。"""
    host, owner = closeout_host(pm_id, installed)
    if installed != "codex" or host != "codex" or os.environ.get("CODEX_THREAD_ID") != owner:
        raise TaskGraphError("execution changes require the original native Codex PM")
    target = {**target, "record": str(dispatch.record_locator(target["record"], root=root))}
    try:
        if execution_sha is None and capacity is None:
            result = _release(root, pm_id, target, expected, expected_turn=expected_turn)
        else:
            result = _resume(root, pm_id, target, expected, execution_sha, capacity)
    except (TypeError, KeyError, RecursionError) as exc:
        raise TaskGraphError("check the original claim, delivery and Codex terminal evidence") from exc
    return {"target": target, "record_sha256": expected, "state": "RUNNING", "active": True, **result}
