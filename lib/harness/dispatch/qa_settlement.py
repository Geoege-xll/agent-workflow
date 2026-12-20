"""Authenticate native Review completion and apply the original QA publication contract."""

import copy
import json
from pathlib import Path
import re
import subprocess

from lib.delivery import qa_native_receipts as native
from lib.delivery.native_handoff import decode_handoff_json
from lib.delivery.qa_handoff_cli import validate_qa_handoff
from lib.delivery.writer_native_receipts import NativeResultPending
from lib.harness.dispatch import admission_cli as dispatch, task_pool
from lib.harness.dispatch.continuation import active
from lib.harness.qa import batches, foundation
from lib.harness.settlement.closeout import closeout_host, evidence_path
from lib.harness.task_graph import cli, records, task_intent
from lib.harness.task_graph.fields import is_within
from lib.harness.task_graph.model import TaskGraphError
from lib.runtime.safe_text import read_file


FULL_FAIL_FIELD = "native_qa_failure_receipts"
FULL_FAIL_FIELDS = {"identity", "proof", "native", "scope_fingerprint", "previous_sha256", "review_revision_after"}
FAIL_PACK_FINGERPRINT = "failed_pack_fingerprint"
SETTLEMENT_ERRORS = (OSError, ValueError, subprocess.SubprocessError)


def _read(root, entries, target):
    path = task_pool._required_name(entries, target["record"])
    if path != target["record"]:
        raise TaskGraphError("QA settlement requires the exact registered original record locator")
    task_pool._verify_persisted_entry(root, path, entries[path])
    snap = task_pool._snapshot(root, path, validate_ready=False)
    task_pool._check_binding(entries[path], snap)
    return snap, task_pool._selected_task(snap, target)


def _identity(root, pm_id, target, task, stage):
    return {"schema_version": 1, "project": str(root), "pm_id": pm_id, **target, "stage": stage,
            "agent_ref": task["agent_ref"], "claim_sha256": task["claim_basis_sha256"],
            "task_revision": task.get("task_revision"), "qa_review_revision": task.get("qa_review_revision")}


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _seal_path(index, identity):
    return index.with_name(f"qa-result-{_key(identity)}.json")


def _key(identity):
    return records.digest(_json(identity).encode("utf-8"))


def _failure_receipts(source):
    receipts = source.get(FULL_FAIL_FIELD, {})
    if not isinstance(receipts, dict):
        raise TaskGraphError("Full native QA FAIL receipts on the original are invalid")
    for key, entry in receipts.items():
        if (not isinstance(entry, dict) or set(entry) != FULL_FAIL_FIELDS
                or not isinstance(entry["identity"], dict) or key != _key(entry["identity"])
                or not isinstance(entry["proof"], dict) or set(entry["proof"]) != foundation.SHA_FIELDS
                or not isinstance(entry["native"], dict)):
            raise TaskGraphError("Full native QA FAIL receipt does not match its original identity and evidence")
        dispatch._sha(entry["scope_fingerprint"])
        dispatch._sha(entry["previous_sha256"])
        if FAIL_PACK_FINGERPRINT not in entry["identity"]:
            raise TaskGraphError("Full native QA FAIL receipt requires its original pack fingerprint")
        dispatch._sha(entry["identity"][FAIL_PACK_FINGERPRINT])
        for reference in entry["proof"].values():
            evidence_path(reference)
    return receipts


def _artifact(reference, root, label):
    path = evidence_path(reference)
    body = read_file(records.record_path(path, root=root))
    if body is None:
        raise NativeResultPending(f"await the original {label} bytes")
    if records.digest(body) != reference["sha256"]:
        raise TaskGraphError(f"{label} fingerprint changed")
    return path, body


def _evidence(proof, root, original, *, settled_review=None):
    pack_path, pack_bytes = _artifact(proof["task_pack"], root, "QA task pack")
    handoff_path, handoff_bytes = _artifact(proof["handoff"], root, "formal QA handoff")
    if (records.same_record(pack_path, handoff_path)
            or any(records.same_record(path, original) for path in (pack_path, handoff_path))):
        raise TaskGraphError("QA settlement requires independent original record, task pack and handoff bytes")
    handoff = decode_handoff_json(handoff_bytes)
    if not isinstance(handoff, dict):
        raise TaskGraphError("QA settlement requires the formal structured handoff")
    if settled_review is None:
        validate_qa_handoff(handoff, pack_bytes)
    else:
        # 只从已核验的退役 PASS 传入原图和身份。回执正文、规则目录或日志本身
        # 均不能选择历史核验路径，在办、重放与发布仍使用实时入口。
        from lib.delivery.qa_handoff_cli import _current_qa_pack, _validate_receipt
        _, snap = settled_review
        builtin_catalog = snap.historical_catalog
        _validate_receipt(handoff, *_current_qa_pack(pack_bytes, builtin_catalog=builtin_catalog),
                          builtin_catalog=builtin_catalog, settled_review=settled_review)
    return records.decode(pack_bytes), handoff


def _payload(source):
    return cli.pack_snapshot(source) if "task" in source else source


def _current_pack(root, original, source, task, *, accepted_files=None):
    if foundation.is_light_reviewer(task):
        pack = cli.export_current_task_pack(source, task["id"], root=root, record_path=original)
        return pack, task.get("qa_scope_fingerprint")
    return cli.task_pack_with_review_scope(source, task["id"], root=root, record_path=original,
                                           require_current_qa=True, accepted_files=accepted_files)


def _check_delivery(root, original, source, task, pack, handoff, proof, *, accepted_files=None):
    current, scope = _current_pack(root, original, source, task, accepted_files=accepted_files)
    if current != pack:
        raise TaskGraphError("QA task pack differs from the current bound Reviewer, review revision, approvals or scope")
    if task.get("qa_batch") or task.get("qa_batch_receipts") or batches.reviewers(source, task):
        if handoff["review_method"]["scope_ref"] != task["qa_scope_ref"]:
            raise TaskGraphError("batch review differs from the complete PM-frozen scope")
    if task.get("task_revision") is not None and task.get("revision_ack", {}).get("delivery_source") != proof["task_pack"]["path"]:
        raise TaskGraphError("current QA revision requires acknowledgment of the exact delivered task pack")
    payload = _payload(source)
    task_intent.check_delivery(payload, task)
    if not set(task["gates"]) <= set(pack["approved_gates"]):
        raise TaskGraphError("QA settlement requires current applicable approvals")
    if foundation.is_full_reviewer(task):
        candidate = {**source, "request_id": task["request_id"]}
        if not cli._execute("qa-ready", candidate, root=root, reviewer_id=task["id"])["qa_ready"]:
            raise TaskGraphError("current QA checkpoint requires its applicable approvals and Writer verification")
        if task["request_id"] in source.get("worktree_integrations", {}) and pack["qa_checkpoint"]["kind"] == "request":
            foundation._validate_integration(source, task, handoff, root=root)
    return scope


def verify_batch_publication(root, original, previous, prior, task, after_sha):
    """持原件锁复核新批次，阻止复制报告、直接写 PASS 或把前批范围替换成新一轮。"""
    from lib.harness.dispatch.writer_to_qa import verify_batch_writers

    before = prior.get("qa_batch_receipts", [])
    after = task.get("qa_batch_receipts", [])
    if before == after:
        if task.get("request_receipt") and not prior.get("request_receipt"):
            children = batches.reviewers(previous, prior)
            history = before or (children[0].get("qa_batch_receipts") if children else None)
            if not history:
                raise TaskGraphError("request requires its independent batch receipts before acceptance")
            pm = history[-1]["identity"]["pm_id"]
            batches.require_current(previous, prior, root, original, pm)
            verify_batch_writers(root, original, pm, prior, prior["qa_scope_ref"],
                                 foundation.request_writers(previous, prior))
        return
    if not after or after[:-1] != before or not prior.get("qa_batch") or task["state"] != "DECLARED":
        raise TaskGraphError("batch receipts must append one current independent result")
    receipt = after[-1]
    identity = receipt["identity"]
    pm_id = identity["pm_id"]
    target = {"request_id": prior["request_id"], "task_id": prior["id"], "record": str(original)}
    if identity != _identity(root, pm_id, target, prior, "batch") or prior["qa_batch"] != receipt["checkpoint"]:
        raise TaskGraphError("batch requires the original Reviewer and checkpoint")
    seal = _read_seal(task_pool._project_pool(root) / records.digest(pm_id.encode()) / "index.json", identity)
    proof = {key: receipt[key] for key in foundation.SHA_FIELDS}
    if (seal["verdict"] != "PASS" or seal["proof"] != proof or seal["published_sha256"] != after_sha
            or seal["previous_sha256"] != records.digest(records.read_record(original, root=root))):
        raise TaskGraphError("batch PASS requires this registered native QA settlement")
    pack, handoff = _evidence(proof, root, original)
    scope = _check_delivery(root, original, previous, prior, pack, handoff, proof)
    if handoff["audit_result"] != "PASS" or scope != receipt["scope_fingerprint"] or scope != seal["scope_fingerprint"]:
        raise TaskGraphError("batch evidence changed during acceptance")
    foundation._check_project_reading(root, pack, handoff)
    verify_batch_writers(root, original, pm_id, prior, prior["qa_scope_ref"], batches.reviewed_writers(previous, prior))


def _read_native(root, pm_id, index, data, target, snap, task, host, handoff, proof, codex_rollout, agy_inbox):
    expected = {"verdict": handoff["audit_result"], "sha256": proof["handoff"]["sha256"]}
    if host == "codex":
        workspace = Path(snap.descriptor["execution_roots"][task["id"]])
        return native.codex_result(codex_rollout, pm_id.partition(":")[2], task["agent_ref"]["agent_id"], workspace, expected)
    if host == "claude":
        return task_pool.claude_qa_completion(root, pm_id, index, data, target, task, expected)
    from lib.hosts.antigravity_pool import qa_completion

    return qa_completion(root, Path(target["record"]), pm_id, task, agy_inbox, expected)


def _review_stage(task):
    if task.get("qa_batch") or (task["state"] == "DECLARED" and task.get("qa_batch_receipts")
                                and "qa_scope_ref" not in task):
        return "batch"
    if task["state"] == "DECLARED" and task.get("foundation_receipt"):
        return "foundation"
    return "foundation" if task.get("foundation_task_id") and not task.get("foundation_receipt") else "request"


def _operation(task, stage, verdict, proof):
    if verdict == "PASS":
        operation = {"accept_" + stage: proof}
    elif foundation.is_light_reviewer(task):
        operation = {"record_qa_fail": proof}
    else:
        operation = {"set": {"state": "FAILED"}}
    if task.get("task_revision") is not None:
        operation["revision_result"] = {"revision": task["task_revision"], "agent_ref": task["agent_ref"],
                                        "source": f"{proof['handoff']['path']}@{proof['handoff']['sha256']}"}
    return operation


def _current_receipt(root, original, source, task, seal, pack):
    proof, stage, verdict = seal["proof"], seal["identity"]["stage"], seal["verdict"]
    if verdict == "PASS":
        if stage == "batch":
            receipt = task["qa_batch_receipts"][-1]
            return (task["state"] == "DECLARED" and receipt["identity"] == seal["identity"]
                    and batches.current(source, task, receipt, root=root, record_path=original))
        if stage == "foundation":
            receipt = task.get("foundation_receipt")
            valid = task["state"] == "DECLARED" and foundation.valid_receipt(source, task, root=root)
        else:
            receipt = task.get("request_receipt")
            valid = task["state"] == "QA_PASSED" and foundation.current_request_receipt(source, task, root=root, record_path=original)
        return valid and all(receipt.get(key) == ref for key, ref in proof.items())
    if task["state"] != "FAILED" or task.get("qa_result_scope") != seal["scope_fingerprint"]:
        return False
    if foundation.is_light_reviewer(task):
        _, scope = foundation.light_review_evidence(_payload(source), task, proof, root=root,
                                                   record_path=original, verdict="FAIL", replay=True)
        return scope == seal["scope_fingerprint"] and task.get("qa_failure_receipt") == proof
    if (task.get("qa_failed_pack_fingerprint") != foundation._json_digest(pack)
            or source.get(FULL_FAIL_FIELD, {}).get(_key(seal["identity"])) != seal["full_fail_receipt"]
            or seal["full_fail_receipt"]["review_revision_after"] != task.get("qa_review_revision")):
        return False
    _, scope = _current_pack(root, original, source, task)
    return scope == seal["scope_fingerprint"]


def _failure_deliveries(source, identity, scope):
    delivery_fields = {"qa_review_revision", FAIL_PACK_FINGERPRINT}
    stable = {key: value for key, value in identity.items() if key not in delivery_fields}
    for receipt in _failure_receipts(source).values():
        prior = {key: value for key, value in receipt["identity"].items() if key not in delivery_fields}
        if prior == stable and receipt["scope_fingerprint"] == scope:
            yield receipt


def _failed_identity(source, identity, task):
    # Foundation 的返工可能改变实际检查点而不递增 Reviewer 轮次。先用已发布的范围
    # 和失败包摘要定位本轮，再取当时的领取身份及结算后的轮次，不猜测递增规则。
    matches = [receipt["identity"] for receipt in _failure_deliveries(source, identity, task.get("qa_result_scope"))
               if receipt["review_revision_after"] == task.get("qa_review_revision")
               and receipt["identity"][FAIL_PACK_FINGERPRINT] == task.get("qa_failed_pack_fingerprint")]
    if len(matches) != 1:
        raise TaskGraphError("current Full FAIL has no unique native receipt on the original")
    return matches[0]


def _read_seal(index, identity):
    body = task_pool._private_body(_seal_path(index, identity))
    if body is None:
        raise TaskGraphError("current QA state has no shared settlement for this native Review delivery")
    seal = records.decode(body)
    if seal.get("identity") != identity:
        raise TaskGraphError("QA settlement differs from the current bound checkpoint or review revision")
    return seal


def _claude_pass(proof, owner, agent, scope, expected):
    from lib.harness.settlement import closeout

    required = {"batch_id", "sequence", "completion"}
    if (set(proof) not in (required, required | {"launch"}, required | {"launch", "notification"})
            or not re.fullmatch(r"[0-9a-f]{32}", proof["batch_id"])
            or type(proof["sequence"]) is not int or proof["sequence"] < 1):
        return False
    completed = closeout._claude_event(proof["completion"])
    if (completed["scope"] != scope or completed["batch_id"] != proof["batch_id"]
            or completed["sequence"] != proof["sequence"] or completed["qa_handoff"] != expected
            or task_pool._claude_completion_agent(completed) != agent):
        return False
    if "launch" not in proof:
        return (closeout._claude_agent_event(completed, owner, agent, "completed")
                or completed.get("hook_event_name") == "SubagentStop" and completed.get("session_id") == owner
                and completed.get("agent_id") == agent)
    launch = closeout._claude_event(proof["launch"])
    if (launch["scope"] != scope or launch["batch_id"] != proof["batch_id"]
            or not 0 < launch["sequence"] < completed["sequence"]
            or not closeout._claude_agent_event(launch, owner, agent, "async_launched")):
        return False
    if "notification" in proof:
        return (completed["native_ref"] == proof["notification"] and closeout.claude_notification_matches(
            closeout._claude_event(proof["notification"]), launch, owner, agent))
    return completed["hook_event_name"] == "SubagentStop" and completed["session_id"] == owner


def _native_pass(seal, target, root, pm_id, qa):
    from lib.delivery.writer_native_receipts import codex_rollout_thread

    host, owner = closeout_host(pm_id)
    agent = qa["agent_ref"]["agent_id"]
    proof = seal["native"]
    if not isinstance(proof, dict) or qa["agent_ref"]["host"] != host or agent == owner:
        return False
    if "native_sha256" in seal and seal["native_sha256"] != foundation._json_digest(proof):
        return False
    if host == "claude":
        scope = {"target": target, "project": str(root), "pm_id": pm_id}
        expected = {"verdict": "PASS", "sha256": seal["proof"]["handoff"]["sha256"]}
        return _claude_pass(proof, owner, agent, scope, expected)
    if not foundation._sha(proof.get("event_sha256")) or not isinstance(proof.get("source"), str):
        return False
    if host == "codex":
        if (set(proof) != {"source", "turn_id", "event_sha256"} or not isinstance(proof["turn_id"], str)
                or not proof["turn_id"].strip()):
            return False
        thread = codex_rollout_thread(Path(proof["source"]))
        return bool(thread and thread != owner and (agent.startswith("/") or agent == thread))
    return (host == "antigravity" and set(proof) == {"source", "event_sha256"}
            and re.fullmatch(rf"native-inbox:{re.escape(agent)}/(0|[1-9][0-9]{{0,9}})", proof["source"]))


def retired_seal(root, pm_id, index, original, qa):
    """核对原 PM 的私有结算、原生终态和原件的独立回执引用，不读取当前工作树。"""
    target = {"record": str(original), "request_id": qa["request_id"], "task_id": qa["id"]}
    seal = _read_seal(index, _identity(root, pm_id, target, qa, "request"))
    receipt = qa["request_receipt"]
    if (seal["verdict"] != "PASS" or seal["proof"] != {key: receipt[key] for key in foundation.SHA_FIELDS}
            or seal["scope_fingerprint"] != qa.get("qa_scope_fingerprint", seal["scope_fingerprint"])
            or not _native_pass(seal, target, root, pm_id, qa)):
        raise TaskGraphError("retired QA differs from its original PASS")
    return seal


def settled_pass(root, pm_id, index, original, qa, snap):
    """只读复核已发布的请求级 PASS 和原始证明，供历史视图核对；不重放当前结算。"""
    seal = retired_seal(root, pm_id, index, original, qa)
    if qa["agent_ref"]["host"] == "codex" and "native_sha256" not in seal:
        # 旧版未独立封存 native 摘要。优先核对退役时保全的原始完成行，避免在每次
        # Stop 扫描会话全文。若旧观察只记录关闭，则只能回到原始绑定日志验证。
        from lib.harness.settlement import closeout
        proof = seal["native"]
        # 尚未退役的旧请求没有关闭观察，必须重新核对原生完成行和原绑定。
        saved = snap.source[closeout.FIELD][qa["id"]]["native_evidence"] if qa.get("agent_retired") else None
        expected = {"verdict": "PASS", "sha256": seal["proof"]["handoff"]["sha256"]}
        if saved and saved["sha256"] == proof["event_sha256"]:
            event = records.decode(_artifact(saved, root, "QA terminal event")[1])
            if (event["type"] != "event_msg" or event["payload"]["type"] != "task_complete"
                    or event["payload"]["turn_id"] != proof["turn_id"]):
                raise TaskGraphError("retired Codex QA terminal turn changed")
            native.require_marker(native.handoff_marker(event["payload"]["last_agent_message"]), expected)
        elif native.codex_result(Path(proof["source"]), pm_id.partition(":")[2],
                                 qa["agent_ref"]["agent_id"], root, expected) != proof:
            raise TaskGraphError("retired Codex QA event changed")
    pack, handoff = _evidence(seal["proof"], root, original, settled_review=(seal["identity"], snap))
    if (handoff["audit_result"] != "PASS" or "qa_scope_ref" in qa
            and handoff["review_method"]["scope_ref"] != qa["qa_scope_ref"]):
        raise TaskGraphError("retired QA scope differs from its original handoff")
    return seal, pack


def _replay(root, original, snap, task, index, identity, expected, supplied):
    if task["state"] == "FAILED" and foundation.is_full_reviewer(task):
        identity = _failed_identity(snap.source, identity, task)
    seal = _read_seal(index, identity)
    if expected not in {snap.descriptor["sha256"], seal["previous_sha256"], seal["published_sha256"]}:
        raise TaskGraphError("record fingerprint changed; inspect the registered original before retrying QA settlement")
    if any(ref is not None and ref != seal["proof"][key] for key, ref in supplied.items()):
        raise TaskGraphError("a different QA pack or handoff was already published for this Review delivery")
    pack, handoff = _evidence(seal["proof"], root, original)
    if not _current_receipt(root, original, snap.source, task, seal, pack):
        raise TaskGraphError("published QA receipt is no longer valid for the current scope, approvals or Reviewer")
    return seal, pack, handoff


def _persist_result(root, original, snap, task, index, identity, proof, pack, handoff, scope, native_proof,
                    accepted_files):
    expected = snap.descriptor["sha256"]
    verdict, stage = handoff["audit_result"], identity["stage"]
    full_failure = None
    if verdict == "FAIL" and foundation.is_full_reviewer(task):
        # 用原图失败状态采用的规范包摘要标识实际交付。不同的 Foundation 检查点可以
        # 使用同一 Reviewer 轮次，改写 JSON 空白也不能将已结算的包变成新的审查。
        failed_pack = foundation._json_digest(pack)
        if any(receipt["identity"][FAIL_PACK_FINGERPRINT] == failed_pack
               for receipt in _failure_deliveries(snap.source, identity, scope)):
            raise TaskGraphError("Full QA FAIL already published for this task pack; recheck the current review scope")
        identity = {**identity, FAIL_PACK_FINGERPRINT: failed_pack}
        full_failure = {"identity": identity, "proof": proof, "native": native_proof,
                        "scope_fingerprint": scope, "previous_sha256": expected}
    operation = _operation(task, stage, verdict, proof)
    if stage == "batch" and verdict == "PASS":
        operation["accept_batch"] = {**proof, "identity": identity, "checkpoint": task["qa_batch"],
                                     "scope_fingerprint": scope}
    seal = {"identity": identity, "proof": proof, "native": native_proof, "verdict": verdict,
            "scope_fingerprint": scope, "previous_sha256": expected, "full_fail_receipt": full_failure}
    if verdict == "PASS" and stage == "batch":
        seal["native_sha256"] = foundation._json_digest(native_proof)
    if (verdict == "PASS" and stage == "request" and foundation.is_full_reviewer(task)
            and task["request_id"] not in snap.source.get("worktree_integrations", {})):
        from lib.harness.qa.acceptance_snapshot import frozen_standards
        seal["accepted_files"] = accepted_files
        seal["accepted_standards"] = frozen_standards(snap.source)
        seal["native_sha256"] = foundation._json_digest(native_proof)

    def prepare(new_sha):
        # 封存先于原图 CAS。仅有准备回执不能证明结算，丢失响应后须匹配原图当前收据；
        # 同包已发布的 Full FAIL 在此之前拒绝，后续检查点亦不会覆盖它的私有封存。
        seal["published_sha256"] = new_sha
        for ref in (native_proof.get("launch"), native_proof.get("completion"), native_proof.get("notification")):
            if ref is not None and task_pool._temporary_original(root, evidence_path(ref)):
                task_pool.preserve_original(root, evidence_path(ref), ref["sha256"])
        task_pool._save(_seal_path(index, identity), seal)

    body = records.read_record(original, root=root)
    if records.digest(body) != expected:
        raise TaskGraphError("record fingerprint changed before QA publication; recheck the registered original")
    patch = {"tasks": {task["id"]: operation}}
    if full_failure is None:
        result = cli.publish_task_update(original, root, snap.source, body, expected, patch,
                                         pool_operation=True, prepare=prepare)
    else:
        # 沿用 Full 失败操作生成返工所需的范围和包摘要。原生收据在图根随失败状态
        # 一次替换，避开 Reviewer 受审输入；写入失败保留原图和已发布的历史收据。
        newer = records.update(snap.source, patch, root, lambda command, graph: cli._execute(
            command, graph, root=root, record_path=original), record_sha=expected, original_path=original)
        settled = next(row for row in newer["tasks"] if row["id"] == task["id"])
        full_failure["review_revision_after"] = settled.get("qa_review_revision")
        newer[FULL_FAIL_FIELD] = {**_failure_receipts(snap.source), _key(identity): full_failure}
        new_body = _graph_bytes(newer)
        new_sha = records.digest(new_body)
        prepare(new_sha)
        changed = records.publish(original, new_body, expected, root=root, task_update=patch)
        result = {"updated": changed, "sha256": new_sha}
    return result, seal


def _graph_bytes(graph):
    return (json.dumps(graph, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def preserve_full_failures(root, original, before, after):
    """Validate a new Full native FAIL receipt under the existing original publication lock."""
    previous = _failure_receipts(before) if before is not None else {}
    current = _failure_receipts(after)
    if previous == current:
        return
    if before is None:
        # Fresh registrations only preserve the graph that was actually published; they confer no native result.
        return
    if (not previous.keys() <= current.keys() or any(current[key] != value for key, value in previous.items())
            or len(current.keys() - previous.keys()) != 1):
        raise TaskGraphError("published Full native QA FAIL receipts are append-only")
    key, = current.keys() - previous.keys()
    entry = current[key]
    identity = entry["identity"]
    pm_id = identity.get("pm_id")
    if not isinstance(pm_id, str):
        raise TaskGraphError("Full native QA FAIL receipt has an invalid original Review identity")
    pm_key = records.digest(pm_id.encode("utf-8"))
    index = task_pool._project_pool(root) / pm_key / "index.json"
    raw = task_pool._private_body(_seal_path(index, identity))
    seal = records.decode(raw) if raw is not None else None
    if (not isinstance(seal, dict) or seal.get("full_fail_receipt") != entry
            or seal.get("published_sha256") != records.digest(_graph_bytes(after))):
        raise TaskGraphError("Full native QA FAIL receipt requires this registered PM's verified publication")
    old = next((task for task in before["tasks"] if task["id"] == identity["task_id"]), None)
    new = next((task for task in after["tasks"] if task["id"] == identity["task_id"]), None)
    if old is None or new is None or records.digest(records.read_record(original, root=root)) != entry["previous_sha256"]:
        raise TaskGraphError("Full native QA FAIL no longer matches its pre-publication original")
    proof = entry["proof"]
    pack, handoff = _evidence(proof, root, original)
    scope = _check_delivery(root, original, before, old, pack, handoff, proof)
    if old.get("qa_batch") or old.get("qa_batch_receipts") or batches.reviewers(before, old):
        from lib.harness.dispatch.writer_to_qa import verify_batch_writers
        batches.require_current(before, old, root, original, pm_id)
        verify_batch_writers(root, original, pm_id, old, old["qa_scope_ref"], batches.reviewed_writers(before, old))
    pack_fingerprint = foundation._json_digest(pack)
    if (handoff["audit_result"] != "FAIL" or new["state"] != "FAILED" or new.get("qa_result_scope") != scope
            or new.get("qa_review_revision") != entry["review_revision_after"]
            or scope != entry["scope_fingerprint"] or new.get("qa_failed_pack_fingerprint") != pack_fingerprint
            or identity.get(FAIL_PACK_FINGERPRINT, pack_fingerprint) != pack_fingerprint):
        raise TaskGraphError("Full native QA FAIL must publish the exact original pack, scope and failed Reviewer")
    for ref in proof.values():
        path = evidence_path(ref)
        if task_pool._temporary_original(root, path):
            task_pool.preserve_original(root, path, ref["sha256"])


def _reworked_writers(writers, failure):
    ref = failure["proof"]["handoff"]
    prefix = f"QA rework evidence: {ref['path']}@{ref['sha256']} "
    for writer in writers:
        # 若子批复验再次退回同一作者，当前修订来源已经变成子批 FAIL。
        # 原父批返工必须仍能追溯到同一实例已交付的历史修订，不能只凭修订号推断。
        if (writer.get("revision_result") and
                (writer["revision_source"].startswith(prefix) or any(
                    row.get("result") and row["source"].startswith(prefix)
                    for row in writer.get("revision_history", [])))):
            yield writer


def has_reworked_writer(source, qa):
    """仅供候选提示，不能替代冻结时的原生身份、私有封存和文件验证。"""
    writers = batches.reviewed_writers(source, qa)
    return any(row["identity"]["task_id"] == qa["id"]
               and row["identity"][FAIL_PACK_FINGERPRINT] == qa.get("qa_failed_pack_fingerprint")
               and any(_reworked_writers(writers, row)) for row in _failure_receipts(source).values())


def require_review_rework(root, pm_id, target, source, qa, writers):
    """重新冻结综合或降级审查前，核对原生 FAIL 和该轮实际返工的原作者。"""
    if (qa["state"] != "FAILED" or not qa.get("agent_ref") or not qa.get("claim_basis_sha256")
            or qa.get("agent_retired") or qa.get("withdrawal") or not qa.get("qa_failed_pack_fingerprint")):
        raise TaskGraphError("changed review requires the original bound failed Reviewer")
    identity = _identity(root, pm_id, target, qa, _review_stage(qa))
    # Writer 返工和子批签回均会递增综合审查轮次。按原领取、失败包摘要和受审指纹
    # 找回对应的历史轮次，不能以当前轮次查旧回执，也不能仅凭 FAILED 状态换包。
    failures = [row for row in _failure_deliveries(source, identity, qa.get("qa_result_scope"))
                if row["identity"][FAIL_PACK_FINGERPRINT] == qa["qa_failed_pack_fingerprint"]]
    if len(failures) != 1:
        raise TaskGraphError("changed review requires a unique native FAIL for this Reviewer")
    failure, = failures
    index = task_pool._project_pool(root) / records.digest(pm_id.encode()) / "index.json"
    seal = _read_seal(index, failure["identity"])
    if seal["verdict"] != "FAIL" or seal["full_fail_receipt"] != failure or seal["proof"] != failure["proof"]:
        raise TaskGraphError("changed review requires the original native FAIL seal")
    pack, report = _evidence(failure["proof"], root, Path(target["record"]))
    if report["audit_result"] != "FAIL" or foundation._json_digest(pack) != qa["qa_failed_pack_fingerprint"]:
        raise TaskGraphError("changed review differs from the original failed pack")
    authors = {row["writer_id"]: row["agent_ref"] for row in pack["acceptance_targets"]}
    if not any(writer["agent_ref"] == authors.get(writer["id"]) for writer in _reworked_writers(writers, failure)):
        raise TaskGraphError("changed review requires verified Writer rework for this native FAIL")


def verify_outcome_failure(source, qa, operation, root, original):
    """无文件定位时必须回到已结算的原生 FAIL，禁止另造同包 FAIL 选择其他作者。"""
    proof = {key: operation[key] for key in foundation.SHA_FIELDS}
    matches = [row for row in _failure_receipts(source).values() if row["proof"] == proof]
    if len(matches) != 1 or root is None or original is None:
        raise TaskGraphError("outcome rework requires the current registered native QA failure")
    pm = matches[0]["identity"].get("pm_id")
    if not isinstance(pm, str):
        raise TaskGraphError("outcome rework requires the original PM")
    target = {"record": str(original), "request_id": qa["request_id"], "task_id": qa["id"]}
    identity = _failed_identity(source, _identity(root, pm, target, qa, _review_stage(qa)), qa)
    index = task_pool._project_pool(root) / records.digest(pm.encode()) / "index.json"
    raw = task_pool._private_body(_seal_path(index, identity))
    seal = records.decode(raw) if raw is not None else {}
    if (seal.get("identity") != identity or seal.get("verdict") != "FAIL" or seal.get("proof") != proof
            or seal.get("full_fail_receipt") != matches[0]):
        raise TaskGraphError("outcome rework requires the original native QA failure receipt")


def _writer_rework(root, original, source, qa, proof, pack, handoff):
    if "qa_checkpoint" not in pack:
        return []
    paths = foundation._frozen_scope_paths(handoff["review_method"]["scope_ref"])
    findings = handoff.get("review_details", {}).get("findings", [])
    checks = handoff["standards_policy_coverage"]["rule_checks"]
    writers = [writer for writer in source["tasks"] if writer["id"] in pack["qa_checkpoint"]["writer_ids"]]
    outcomes = foundation._pathless_outcomes(pack)
    reviewed = [(writer, path) for writer in writers
                for path in paths if any(is_within(path, owned) for owned in writer["owned_paths"])]
    reviewed.extend((writer, None) for writer in writers if writer["id"] in outcomes)

    def candidates():
        # 先在全部作者中定位阻断发现。若原件校验失败，保留给 PM 核查，不能改派给同一规则下的其他作者。
        matched = False
        for index, finding in enumerate(findings):
            for writer, path in reviewed:
                if foundation._finding_matches_writer(source, pack, finding, writer, path, paths):
                    matched = True
                    yield writer, path, {"finding_index": index}
        if matched:
            return
        for check in checks:
            if check["severity"] != "hard" or check["disposition"] != "fail":
                continue
            affected = set(check["affected_paths"])
            targets = [(writer, path) for writer, path in reviewed if path in affected]
            if len({writer["id"] for writer, _ in targets}) == 1:
                for writer, path in targets:
                    yield writer, path, {"rule_id": check["rule_id"]}

    for writer, path, issue in candidates():
        operation = {**proof, "reviewer_id": qa["id"], **issue}
        if path is None:
            operation["affected_outcome"] = {"task_id": writer["id"], "verification": outcomes[writer["id"]]["verification"]}
        else:
            operation["affected_path"] = path
        try:
            foundation.return_writer_for_rework(source, copy.deepcopy(writer), operation, root=root, record_path=original)
        except SETTLEMENT_ERRORS:
            continue
        return [{"task_id": writer["id"], "rework_from_qa": operation}]
    return []


def _omitted_rules(pack, handoff):
    selected = {rule for leaf in pack["standards_contract"]["leaves"] for rule in leaf["rule_ids"]}
    return sorted({check["rule_id"] for check in handoff["standards_policy_coverage"]["rule_checks"]
                   if check["rule_id"] not in selected and check["disposition"] != "not_applicable"})


def _reports(root, pm_id, target, result, installed):
    member = target["record"], target["task_id"]
    try:
        report = task_pool.batch_reports(root, pm_id, target["request_id"], installed=installed, current_member=member)
    except SETTLEMENT_ERRORS as exc:
        report = {"current_reports": [], "candidates": [], "errors": [{"error": str(exc)}]}
    if result["verdict"] == "PASS":
        candidates = [row for row in report["candidates"] if row["kind"] == "accepted"]
        if report["errors"] or not any((row["record"], row["task_id"]) == member for row in candidates):
            result["next_action"] = "recheck_batch_candidates"
        else:
            result["next_action"] = "recover_batch_report" if report["current_reports"] else "prepare_batch_report"
    else:
        candidates = [row for row in report["candidates"]
                      if (row["record"], row["task_id"]) == member and row["kind"] == "failed"]
    return {**result, "batch_candidates": candidates, "batch_reports": report["current_reports"],
            "batch_errors": report["errors"]}


def settle(root, pm_id, target, expected, *, task_pack=None, handoff=None, codex_rollout=None, agy_inbox=None,
           installed=None, observe_host_event=False):
    """Read or publish through the original PM slot, releasing its lock before report discovery."""
    root = dispatch._project_directory(str(root))
    host, owner = closeout_host(pm_id, installed)
    expected = dispatch._sha(expected)
    if codex_rollout is not None and host != "codex" or agy_inbox is not None and host != "antigravity":
        raise TaskGraphError("native evidence option does not match the current PM host")
    supplied = {"task_pack": task_pack, "handoff": handoff}
    with task_pool._index(root, pm_id, create=False) as (index, data):
        entries = data["records"]
        snap, task = _read(root, entries, target)
        original = Path(target["record"])
        result = {"target": target, "record_sha256": snap.descriptor["sha256"], "state": task["state"],
                  "active": active(task), "agent_ref": task.get("agent_ref")}
        if observe_host_event:
            result["run"] = task_pool.host_event_basis(snap, task)
        try:
            claim = task_pool._original_claim(entries, target, None, action="QA settlement")
            if (not (foundation.is_light_reviewer(task) or foundation.is_full_reviewer(task)) or task.get("withdrawal")
                    or task.get("agent_ref", {}).get("host") != host or task["agent_ref"]["agent_id"] == owner
                    or claim["previous_sha256"] != task.get("claim_basis_sha256")
                    or claim["prior_state"] != task.get("claim_prior_state")):
                raise TaskGraphError("QA settlement requires this PM's original claim and distinctly bound Reviewer")
            stage = _review_stage(task)
            identity = _identity(root, pm_id, target, task, stage)
            replay = task["state"] not in {"QA", "RUNNING"}
            if replay:
                seal, pack, receipt = _replay(root, original, snap, task, index, identity, expected, supplied)
                if host == "claude":
                    marker = {"verdict": seal["verdict"], "sha256": seal["proof"]["handoff"]["sha256"]}
                    task_pool.check_claude_delivery_replay(root, pm_id, index, data, target, task, "qa", marker)
                elif observe_host_event and (codex_rollout is not None or agy_inbox is not None):
                    _read_native(root, pm_id, index, data, target, snap, task, host, receipt, seal["proof"], codex_rollout, agy_inbox)
            else:
                if expected != snap.descriptor["sha256"]:
                    raise TaskGraphError("record fingerprint changed; inspect the registered original before settling QA")
                if task.get("agent_retired"):
                    raise TaskGraphError("QA settlement requires its original active Reviewer")
                from lib.harness.dispatch.task_delivery import DeliveryError, accepted_pack

                try:
                    delivered = accepted_pack(root, pm_id, index, data, target, task, installed, archive=True)
                except DeliveryError as exc:
                    # 原 PM 在签收后遇到相同输入或原件问题时，沿用签收的脱敏恢复建议。
                    return {**result, **exc.diagnostic()}
                if delivered is None and host in {"codex", "claude"} and (
                        stage == "batch" or task.get("qa_batch_receipts") or batches.reviewers(snap.source, task)):
                    raise TaskGraphError("batch review requires the original Reviewer's signed delivery")
                if delivered is not None:
                    if task_pack is not None and task_pack != delivered:
                        raise TaskGraphError("QA requires the exact task-read delivery")
                    supplied["task_pack"] = delivered
                if any(reference is None for reference in supplied.values()):
                    raise NativeResultPending("await the current QA task pack and formal handoff byte references")
                pack, receipt = _evidence(supplied, root, original)
                batches.require_current(snap.source, task, root, original, pm_id)
                accepted_files = {}
                scope = _check_delivery(root, original, snap.source, task, pack, receipt, supplied,
                                        accepted_files=accepted_files)
                delivered_stage = task["qa_batch"]["kind"] if "qa_batch" in task else stage
                if pack.get("qa_checkpoint", {}).get("kind", "request") != delivered_stage:
                    raise TaskGraphError("the current QA checkpoint changed; recheck the bound Reviewer task pack")
                native_proof = _read_native(root, pm_id, index, data, target, snap, task, host, receipt, supplied,
                                           codex_rollout, agy_inbox)
                updated, seal = _persist_result(root, original, snap, task, index, identity, supplied, pack, receipt,
                                                scope, native_proof, accepted_files)
                snap, task = _read(root, entries, target)
                if (not updated["updated"] or snap.descriptor["sha256"] != seal["published_sha256"]
                        or not _current_receipt(root, original, snap.source, task, seal, pack)):
                    raise TaskGraphError("QA publication requires readback of the exact original receipt")
            if observe_host_event:
                result["run"] = task_pool.host_event_basis(snap, task)
            result.update(status="replayed" if replay else "settled", record_sha256=snap.descriptor["sha256"],
                          state=task["state"], active=active(task), stage=stage, verdict=seal["verdict"],
                          scope_fingerprint=seal["scope_fingerprint"], evidence={**seal["proof"], "native": seal["native"]})
            if seal["verdict"] == "FAIL":
                rework = _writer_rework(root, original, snap.source, task, seal["proof"], pack, receipt)
                omitted = _omitted_rules(pack, receipt)
                if rework:
                    result.update(next_action="review_writer_rework", rework=rework)
                elif omitted:
                    result.update(next_action="review_qa_standards_supplement", omitted_rule_ids=omitted)
                else:
                    result["next_action"] = "review_qa_failure"
            elif stage == "foundation":
                return {**result, "next_action": "continue_foundation"}
            elif stage == "batch":
                return {**result, "writer_ids": pack["qa_checkpoint"]["writer_ids"],
                        "next_action": "continue_request_review"}
        except NativeResultPending as exc:
            return {**result, "status": "waiting", "reason": str(exc), "next_action": "await_current_qa_evidence"}
        except SETTLEMENT_ERRORS as exc:
            return {**result, "status": "blocked", "reason": str(exc), "next_action": "recheck_registered_qa"}
    return _reports(root, pm_id, target, result, installed)
