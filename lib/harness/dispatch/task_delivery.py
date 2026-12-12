"""按原领取和当前绑定交付一次完整任务包，供原验收流程复核同一份字节。"""

import hmac
import json
import os
from pathlib import Path
import re
import secrets
import subprocess

from lib.harness.dispatch import admission_cli as dispatch, task_pool
from lib.harness.dispatch.continuation import validate_reference
from lib.harness.settlement.closeout import closeout_host, evidence_path
from lib.harness.task_graph import cli, records, shared_solution_records as solutions
from lib.harness.task_graph.model import TaskGraphError
from lib.hosts.factory import handoff_policy, packaged_host
from lib.hosts.handoff import validated_scratch_slot
from lib.runtime.safe_text import read_file


PACKAGE = Path(__file__).resolve().parents[3]
DENIED = "bound delivery unavailable: check the original binding, credential and current task with the PM"
ERRORS = (OSError, ValueError, TypeError, KeyError, RecursionError, subprocess.SubprocessError)


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def _file(index, ref):
    # 只按已核实的 PM 槽和子实例定位，不枚举私有文件，也不按最近时间挑任务。
    return index.with_name("task-delivery-" + records.digest(_encoded(ref)) + ".json")


def _proof(credential, facts):
    if not isinstance(credential, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", credential):
        raise TaskGraphError(DENIED)
    return hmac.digest(credential.encode("ascii"), _encoded(facts), "sha256").hex()


def _commitment(proof, facts):
    # 签发时仅冻结证明的摘要。领取方持有的随机凭据才能生成原证明，
    # PM 验收无需持有明文凭据，也不能把某个布尔值改为真来伪造已领取。
    return records.digest(_encoded([dispatch._sha(proof), facts]))


def _read(index, ref, credential=None):
    raw = task_pool._private_body(_file(index, ref))
    if raw is None:
        return None
    grant = records.decode(raw)
    dispatch._object(grant, {"facts", "commitment", "accepted"}, "delivery receipt")
    if not isinstance(grant["facts"], dict):
        raise TaskGraphError(DENIED)
    digest = dispatch._sha(grant["commitment"])
    proofs = [] if grant["accepted"] is None else [grant["accepted"]]
    if credential is not None:
        proofs.append(_proof(credential, grant["facts"]))
    for proof in proofs:
        if not hmac.compare_digest(_commitment(proof, grant["facts"]), digest):
            raise TaskGraphError(DENIED)
    return grant


def delivery_status(index, target, task):
    """恢复视图仅提示当前版本交付进度，不返回凭据或以此代替领取、验收时的重新核验。"""
    try:
        grant = _read(index, task["agent_ref"])
        facts = grant["facts"]
        identity = facts["identity"]
        if (identity["target"] == target and identity["agent_ref"] == task["agent_ref"]
                and identity["claim"]["previous_sha256"] == task["claim_basis_sha256"]
                and facts["revision"] == [task.get("task_revision"), task.get("qa_review_revision")]):
            return "read" if grant["accepted"] else "issued"
    except ERRORS:
        return "unavailable"
    return "unavailable"


def _source(index, target, claim, task, installed):
    """两端校验原包。源码演练不能替代受管领取，也不能读取它的交付。"""
    if task.get("native_creation_host") != installed or packaged_host() != installed:
        raise TaskGraphError(DENIED)
    if installed is None:
        return {"source_root": str(PACKAGE), "source_sha256": None, "plugin_version": None}
    manifest = read_file(PACKAGE / "sources.json")
    if manifest is None or os.environ.get("AGENT_WORKFLOW_PLUGIN_ROOT") != str(PACKAGE):
        raise TaskGraphError(DENIED)
    sha = records.digest(manifest)
    if installed == "codex":
        from plugins.source_pack import codex_worker_source

        body = task_pool._private_body(task_pool._codex_worker_receipt(index, target))
        source = codex_worker_source()
        if (not source or source["manifest_sha256"] != sha or not task_pool.codex_ack_required(claim)
                or not body or records.decode(body) != {"schema_version": 1, "claim": claim,
                                                        "role": task["role"], "source": source}):
            raise TaskGraphError(DENIED)
    preparation = task_pool.read_writer_preparation(index, claim)
    if preparation is not None:
        launch = preparation["launch"]
        if (launch["package"] != str(PACKAGE) or launch["sources_sha256"] != sha
                or launch["host"] != installed or launch["role"] != task["role"]):
            raise TaskGraphError(DENIED)
    return {"source_root": str(PACKAGE), "source_sha256": sha, "plugin_version": records.decode(manifest)["plugin_version"]}


def _project(root, pm_id, index, data, target, ref, installed, *, observed_run=None):
    """持原池锁，核对原件、原领取和权限后仅投影本实例。不同任务同名时拒绝推测。"""
    host, owner = closeout_host(pm_id, installed)
    if host not in {"codex", "claude"} or ref["host"] != host or ref["agent_id"] == owner:
        raise TaskGraphError(DENIED)
    entries = data["records"]
    record, task_id = target["record"], target["task_id"]
    if [name for name, entry in entries.items()
            if entry["members"].get(task_id, {}).get("request") == target["request_id"]] != [record]:
        raise TaskGraphError(DENIED)
    claim = task_pool._original_claim(entries, target, None, action="bound delivery")
    task_pool._verify_persisted_entry(root, record, entries[record])
    snap = task_pool._snapshot(root, record, validate_ready=False)
    task_pool._check_binding(entries[record], snap)
    task = task_pool._selected_task(snap, target)
    # 原生观察与首签分两次持锁。重新核对同一领取、实例、修订和门禁，避免对观察之后
    # 已改变的任务签发凭据；同图中其他任务的正常推进不影响本次签发。
    if observed_run is not None and task_pool.host_event_basis(snap, task) != observed_run:
        raise TaskGraphError(DENIED)
    original = Path(record)
    if (claim["status"] != "claimed" or task.get("agent_ref") != ref or task.get("agent_retired")
            or task.get("withdrawal") or task["state"] not in {"RUNNING", "QA"}
            or task["state"] == "QA" and task["task_type"] != "qa"
            or task.get("claim_basis_sha256") != claim["previous_sha256"]
            or task.get("claim_prior_state") != claim["prior_state"]
            or set(task.get("gates", ())) - snap.approved_gates
            or task.get("solution_decisions") and not solutions.filter_ready(original, [task], [task_id])):
        raise TaskGraphError(DENIED)
    source = _source(index, target, claim, task, installed)
    if task["task_type"] == "qa":
        from lib.harness.dispatch.qa_settlement import _current_pack
        from lib.harness.qa import foundation, verification_evidence

        # Light 验证使用继承 Writer 批准的完整包，正式交接仍用独立 QA 原包。
        standalone, _ = _current_pack(root, original, snap.source, task)
        if foundation.is_light_reviewer(task):
            pack = verification_evidence._sourced_light_pack(root, entries, snap, task)
        else:
            if not cli._execute("qa-ready", {**snap.source, "request_id": target["request_id"]},
                                root=root, record_path=original)["qa_ready"]:
                raise TaskGraphError(DENIED)
            pack = standalone
    else:
        pack = standalone = cli.export_current_task_pack(snap.source, task_id, root=root, record_path=original)
    cli._execute("validate", pack, root=root)
    identity = {**task_pool._index_scope(root, data["pm"]), "target": target, "agent_ref": ref,
                "claim": claim, "role": task["role"], "source": source}
    if records.digest(records.read_record(original, root=root)) != snap.descriptor["sha256"]:
        raise TaskGraphError(DENIED)
    return identity, pack, standalone


def _pack_ref(root, identity, pack, *, retain=False, expected=None):
    # 逻辑名称仅供已有验证、发布与保全链使用。原包直接在用户私有持久槽发布，
    # 从未要求临时目录内有副本。读回时沿原定位验真，禁止按现图重造丢失的证据。
    body = (json.dumps(pack, ensure_ascii=False, indent=2) + "\n").encode()
    sha = records.digest(body)
    key = records.digest(_encoded([identity, sha]))
    name = f"bound-task-{key}.json"
    if retain:
        base = handoff_policy(identity["agent_ref"]["host"]).current_base(root)
        path = base / validated_scratch_slot(identity["target"]["request_id"]) / name
        task_pool.preserve_original(root, path, sha, initial=body)
    else:
        path = evidence_path(expected)
        if (expected["sha256"] != sha or path.name != name
                or path.parent.name != validated_scratch_slot(identity["target"]["request_id"])):
            raise TaskGraphError(DENIED)
    if records.record_path(path, root=root) == path or records.read_record(path, root=root) != body:
        raise TaskGraphError(DENIED)
    return {"path": str(path), "sha256": sha}


def _issue(root, pm_id, index, data, target, ref, installed, thread, previous, *, observed_run=None):
    identity, pack, standalone = _project(root, pm_id, index, data, target, ref, installed, observed_run=observed_run)
    if previous and (previous["facts"]["identity"] != identity or previous["facts"]["thread"] != thread):
        raise TaskGraphError(DENIED)
    complete = _pack_ref(root, identity, pack, retain=True)
    formal = complete if standalone == pack else _pack_ref(root, identity, standalone, retain=True)
    facts = {"identity": identity, "thread": thread, "complete": complete, "formal": formal,
             "revision": [pack["task"].get("task_revision"), pack["task"].get("qa_review_revision")]}
    credential = secrets.token_urlsafe(32)
    grant = {"facts": facts, "commitment": _commitment(_proof(credential, facts), facts), "accepted": None}
    task_pool._save(_file(index, ref), grant)
    if _read(index, ref, credential) != grant:
        raise TaskGraphError(DENIED)
    if previous is None:
        # 先提交并回读交付证明，再记录首签。提交前中断可重试，提交后结果不明时保持占用。
        # 标记只用于拒绝重放，不存凭据，也不能替代原证明授权读取、换发或结算。
        task_pool._save(_file(index, ref).with_suffix(".issued"), {"schema_version": 1})
    return {"delivery_credential": credential, "next_action": "read_bound_task"}


def issue_bound(root, pm_id, result, *, installed):
    """仅从本次核验过的原生创建结果签发。纯状态回读、绑定重放均不能换取凭据。"""
    if result.get("status") != "bound" or pm_id.startswith("antigravity:"):
        return result
    creation = result.get("native_creation_evidence")
    if installed is not None and not creation:
        return result
    try:
        _, owner = closeout_host(pm_id, installed)
        thread = None
        if installed == "codex":
            if os.environ.get("CODEX_THREAD_ID", owner) != owner:
                raise TaskGraphError(DENIED)
            thread = creation["startup"]["thread_id"]
        ref = result["agent_ref"]
        with task_pool._index(root, pm_id, create=False) as (index, data):
            previous = _read(index, ref)
            if previous is not None:
                if result.get("event") == "creation":
                    return {**result, "delivery_status": "already_issued",
                            "next_action": "recheck_original_bound_delivery"}
                return result
            # 修订会改变交付包路径。即使当前版本尚无留存包，丢失既有证明也不得重新首签。
            if task_pool._private_body(_file(index, ref).with_suffix(".issued")) is not None:
                raise TaskGraphError(DENIED)
            observed = result["run"] if result.get("event") == "creation" else None
            extra = _issue(root, pm_id, index, data, result["target"], ref, installed, thread, previous,
                           observed_run=observed)
        return {**result, **extra}
    except ERRORS:
        # 此处绑定已经提交。失败时保持占用，不允许重派或把凭据写进通用诊断。
        return {**result, "delivery_status": "blocked", "next_action": "recheck_original_bound_delivery"}


def refresh(root, pm_id, agent_id, request_id, task_id, credential, *, installed):
    """同一领取下重新交付，旧凭据原子失效。不得仅凭可见 ID 取得修订内容。"""
    try:
        host, owner = closeout_host(pm_id, installed)
        ref = validate_reference({"host": host, "agent_id": agent_id})
        if not credential or installed == "codex" and os.environ.get("CODEX_THREAD_ID", owner) != owner:
            raise TaskGraphError(DENIED)
        with task_pool._index(root, pm_id, create=False) as (index, data):
            previous = _read(index, ref, credential)
            target = previous["facts"]["identity"]["target"]
            if (request_id, task_id) != (target["request_id"], target["task_id"]):
                raise TaskGraphError(DENIED)
            return {"status": "bound", **_issue(root, pm_id, index, data, target, ref, installed,
                                                previous["facts"]["thread"], previous)}
    except ERRORS:
        raise TaskGraphError(DENIED) from None


def acknowledge(root, pm_id, agent_id, request_id, task_id, credential, revision, source, *, installed):
    """仅原 PM 观察到同实例确认后，绑定该次真实领取的包定位，沿原 ack_revision CAS 登记。"""
    try:
        host, _ = closeout_host(pm_id, installed)
        ref = validate_reference({"host": host, "agent_id": agent_id})
        with task_pool._index(root, pm_id, create=False) as (index, data):
            if not credential:
                raise TaskGraphError(DENIED)
            grant = _read(index, ref, credential)
            target = grant["facts"]["identity"]["target"]
            if (request_id, task_id) != (target["request_id"], target["task_id"]):
                raise TaskGraphError(DENIED)
            original = Path(target["record"])
            body = records.read_record(original, root=root)
            snap = task_pool._snapshot(root, str(original), records.digest(body), validate_ready=False)
            task = task_pool._selected_task(snap, target)
            pack = accepted_pack(root, pm_id, index, data, target, task, installed)
            ack = {"revision": revision, "agent_ref": ref, "ack_source": source, "delivery_source": pack["path"]}
            update = cli.publish_task_update(original, root, snap.source, body, snap.descriptor["sha256"],
                                             {"tasks": {task_id: {"ack_revision": ack}}}, pool_operation=True)
            if records.digest(records.read_record(original, root=root)) != update["sha256"]:
                raise TaskGraphError(DENIED)
            return {"status": "acknowledged", "revision": revision, "record_sha256": update["sha256"]}
    except ERRORS:
        raise TaskGraphError(DENIED) from None


def _verified(root, pm_id, index, data, target, ref, installed, grant):
    facts = grant["facts"]
    identity, pack, standalone = _project(root, pm_id, index, data, target, ref, installed)
    if facts["identity"] != identity:
        raise TaskGraphError(DENIED)
    _pack_ref(root, identity, pack, expected=facts["complete"])
    if facts["formal"] != facts["complete"] or standalone != pack:
        _pack_ref(root, identity, standalone, expected=facts["formal"])
    return pack


def accepted_pack(root, pm_id, index, data, target, task, installed):
    """原 PM 持锁验收时解析当前交付。已签发但未读取或已过期时不降级到手工包。"""
    ref = task["agent_ref"]
    try:
        grant = _read(index, ref)
        if grant is None:
            # 受管任务丢失凭据记录不是改用手工包的授权。源码未受管入口与 AGY
            # 保持各自的原生协议，不能用它们替代受管双端的领取证明。
            if task.get("native_creation_host") in {"codex", "claude"}:
                raise TaskGraphError(DENIED)
            return None
        _, owner = closeout_host(pm_id, installed)
        if (not grant["accepted"] or installed == "codex" and os.environ.get("CODEX_THREAD_ID", owner) != owner):
            raise TaskGraphError(DENIED)
        _verified(root, pm_id, index, data, target, ref, installed, grant)
        return grant["facts"]["formal"]
    except ERRORS:
        raise TaskGraphError(DENIED) from None


def read_task(root, pm_id, agent_id, request_id, task_id, credential, *, installed, role=None, verification=None):
    """凭一次交付凭据读取完整任务。验证入口仅可复用原实例已取过的同版本引用。"""
    try:
        root = dispatch._project_directory(str(root))
        host, _ = closeout_host(pm_id, installed)
        ref = validate_reference({"host": host, "agent_id": agent_id})
        if not credential or (request_id is None) != (task_id is None):
            raise TaskGraphError(DENIED)
        with task_pool._index(root, pm_id, create=False) as (index, data):
            grant = _read(index, ref, credential)
            facts = grant["facts"]
            identity = facts["identity"]
            target = identity["target"]
            if (request_id is not None and (request_id, task_id) != (target["request_id"], target["task_id"])
                    or role is not None and role != identity["role"]
                    or installed == "codex" and os.environ.get("CODEX_THREAD_ID", facts["thread"]) != facts["thread"]
                    or (grant["accepted"] is not None) != (verification is not None)):
                raise TaskGraphError(DENIED)
            pack = _verified(root, pm_id, index, data, target, ref, installed, grant)
            if verification is not None:
                if verification not in {"compose", "run-verification", "check-verification"}:
                    raise TaskGraphError(DENIED)
                return Path(target["record"]), facts["formal" if verification == "compose" else "complete"]
            accepted = {**grant, "accepted": _proof(credential, facts)}
            task_pool._save(_file(index, ref), accepted)
            if _read(index, ref, credential) != accepted:
                raise TaskGraphError(DENIED)
            return {"status": "verified", "agent_ref": ref, "role": identity["role"], **identity["source"],
                    "task_pack": pack, "pack_sha256": facts["complete"]["sha256"],
                    "settlement_pack_sha256": facts["formal"]["sha256"],
                    "request_id": target["request_id"], "task_id": target["task_id"]}
    except ERRORS:
        # 未获授权的调用方连任务是否存在也不应知道，不回显输入、原件定位或底层错误。
        raise TaskGraphError(DENIED) from None
