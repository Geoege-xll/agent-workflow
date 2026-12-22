"""Authenticate native Review completion and apply the original QA publication contract."""

import json
from pathlib import Path
import re
import subprocess

from lib.delivery import qa_native_receipts as native
from lib.delivery.native_handoff import decode_handoff_json
from lib.delivery.qa_handoff_cli import validate_qa_handoff
from lib.delivery.writer_native_receipts import NativeResultPending
from lib.harness.dispatch import admission_cli as dispatch, historical_evidence
from lib.harness.qa import batches, foundation
from lib.harness.settlement.closeout import closeout_host, evidence_path
from lib.harness.task_graph import cli, records, task_intent
from lib.harness.task_graph.model import TaskGraphError
from lib.runtime.safe_text import read_file


FULL_FAIL_FIELD = "native_qa_failure_receipts"
FULL_FAIL_FIELDS = {"identity", "proof", "native", "scope_fingerprint", "previous_sha256", "review_revision_after"}
FAIL_PACK_FINGERPRINT = "failed_pack_fingerprint"
SETTLEMENT_ERRORS = (OSError, ValueError, subprocess.SubprocessError)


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
        if not cli._execute("qa-ready", candidate, root=root, record_path=original,
                            reviewer_id=task["id"])["qa_ready"]:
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
    seal = _read_seal(historical_evidence._project_pool(root) / records.digest(pm_id.encode()) / "index.json", identity)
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


def _review_stage(task):
    if task.get("qa_batch") or (task["state"] == "DECLARED" and task.get("qa_batch_receipts")
                                and "qa_scope_ref" not in task):
        return "batch"
    if task["state"] == "DECLARED" and task.get("foundation_receipt"):
        return "foundation"
    return "foundation" if task.get("foundation_task_id") and not task.get("foundation_receipt") else "request"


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
    body = historical_evidence._private_body(_seal_path(index, identity))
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
            or historical_evidence._claude_completion_agent(completed) != agent):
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
    index = historical_evidence._project_pool(root) / pm_key / "index.json"
    raw = historical_evidence._private_body(_seal_path(index, identity))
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
        if historical_evidence._temporary_original(root, path):
            historical_evidence.preserve_original(root, path, ref["sha256"])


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
    index = historical_evidence._project_pool(root) / records.digest(pm.encode()) / "index.json"
    raw = historical_evidence._private_body(_seal_path(index, identity))
    seal = records.decode(raw) if raw is not None else {}
    if (seal.get("identity") != identity or seal.get("verdict") != "FAIL" or seal.get("proof") != proof
            or seal.get("full_fail_receipt") != matches[0]):
        raise TaskGraphError("outcome rework requires the original native QA failure receipt")
