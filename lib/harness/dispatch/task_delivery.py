"""按原领取和当前绑定交付一次完整任务包，供原验收流程复核同一份字节。"""

import hmac
import json
import os
from pathlib import Path
import re
import secrets
import subprocess

from lib.harness.dispatch import admission_cli as dispatch, managed_delivery, pool_storage, task_pool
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


# 只有核实原实例、目标和当前版本后才允许返回 issued/read。其余入口只说明本次操作
# 有无写入，不能根据错误推断别人的任务、领取、私有文件或签收情况。
_RECOVERY = {
    "credential_missing": ("credential", "unchanged", "use_private_stdin",
                           "请原实例通过私有 stdin 提交当前交付凭据，勿写入参数或日志。"),
    "credential_unverified": ("credential", "unchanged", "recheck_original_bound_delivery",
                              "请原 PM 核对绑定和当前交付，原实例仅通过私有 stdin 使用对应凭据。"),
    "instance_unverified": ("instance", "unchanged", "recheck_original_bound_delivery",
                            "请原 PM 核对项目、宿主和绑定，回到原实例执行，不得改写线程身份。"),
    "delivery_command_required": ("delivery", "unchanged", "use_delivery_command",
                                   "请原 PM 通过 resume-view 确认 issued，再由原实例原样执行 delivery_command。"),
    "delivery_mismatch": ("delivery", "unchanged", "recheck_original_bound_delivery",
                          "请原 PM 核对当前修订与 resume-view，仅在 issued 时用 task-refresh 取回对应命令。"),
    "delivery_unavailable": ("delivery", "unchanged", "recheck_original_bound_delivery",
                             "请原 PM 核查原绑定、批准、同源插件及留存原包，保留原件和锁，勿手工重建。"),
    "qa_checkpoint_unavailable": ("qa", "unchanged", "recheck_current_qa",
                                  "请原 PM 核查当前审查范围、批准、Writer 验证及对应原件，恢复检查点后再核对签收状态。"),
    "delivery_projection_changed": ("projection", "unchanged", "recheck_current_task_pack",
                                    "请原 PM 核查签发后变化的任务输入及投影版本，保留原件，按正式修订流程处理变更。"),
    "original_pack_unavailable": ("evidence", "unchanged", "restore_original_pack",
                                  "请原 PM 核查签发时的原包位置和字节摘要，仅恢复可信原件，勿根据现图重建。"),
    "revision_changed": ("revision", "unchanged", "refresh_bound_task",
                         "请原 PM 核对修订并用 task-refresh 换发，原实例签收新版本后再验证。"),
    "execution_not_resumed": ("admission", "unchanged", "resume_execution",
                              "请原 PM 核查执行名额并用 resume-execution 重新准入原实例，再继续交付或验证。"),
    "already_read": ("acceptance", "read", "use_accepted_delivery",
                     "保留已签收记录，原实例按已取得的版本验证。若输出丢失，请原 PM 核查，勿重复签收。"),
    "not_read": ("acceptance", "issued", "read_bound_task",
                 "请原 PM 确认交付仍为 issued，由原实例签收当前版本后再验证。"),
    "acceptance_unknown": ("acceptance", "unknown", "recheck_original_bound_delivery",
                           "请原 PM 用 resume-view 核实签收结果，保留 read，仅在确认 issued 时由原实例重试。"),
    "invalid_verification": ("verification", "unchanged", "check_verification_command",
                             "请核对验证入口，仅使用 read-standards、run-verification、check-verification 或 compose。"),
}


class DeliveryError(TaskGraphError):
    """签收及验证入口共享的安全诊断。只接受固定原因，不携带输入、凭据或底层异常。"""

    def __init__(self, reason):
        self.reason = reason
        self.stage, self.retained_state, self.next_action, self.recovery = _RECOVERY[reason]
        super().__init__(f"{DENIED} [{reason}]")

    def diagnostic(self):
        return {"status": "blocked", "error": str(self), "reason": self.reason, "stage": self.stage,
                "retained_state": self.retained_state, "next_action": self.next_action, "recovery": self.recovery}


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


def _read(index, ref, credential=None, *, first=False):
    raw = task_pool._private_body(_file(index, ref))
    if raw is None:
        return None
    grant = records.decode(raw)
    fields = {"facts", "commitment", "accepted"}
    # 观察者可能来自另一个包。按签发来源区分受管回执与源码演练的历史回执，
    # 观察者的宿主不改变原回执含义。执行时 _project 仍须核对实际物理包。
    managed = ref["host"] == "codex" and "authorization" in grant
    if managed:
        fields.add("authorization")
    dispatch._object(grant, fields, "delivery receipt")
    if not isinstance(grant["facts"], dict):
        raise TaskGraphError(DENIED)
    digest = dispatch._sha(grant["commitment"])
    if managed:
        # 私有首签是签发权威。不可改由调用者提供任意 stdin，也不可把受管回执
        # 变成源码或其他宿主的公开取包接口。状态观察、签收、验收与核销均验同一证明。
        if credential is not None or grant["facts"]["identity"]["agent_ref"] != ref:
            raise TaskGraphError(DENIED)
        credential = managed_delivery.issuer(_file(index, ref).with_suffix(".issued"), grant, first=first)
    elif first or (ref["host"] == "codex" and
                   (grant["facts"]["thread"] is not None or grant["facts"]["identity"]["source"]["source_sha256"])):
        raise TaskGraphError(DENIED)
    proofs = [] if grant["accepted"] is None else [grant["accepted"]]
    if credential is not None:
        proofs.append(_proof(credential, grant["facts"]))
    for proof in proofs:
        if not hmac.compare_digest(_commitment(proof, grant["facts"]), digest):
            raise TaskGraphError(DENIED)
    return grant


def unread_grant(index, ref):
    """核销方持原池锁，且仍须按当前原件、原绑定和原生证据重新验真。"""
    try:
        grant = _read(index, ref, first=True)
        if grant is None or grant["accepted"] is not None:
            raise TaskGraphError(DENIED)
        return grant
    except ERRORS:
        raise TaskGraphError(DENIED) from None


def delivery_status(index, target, task):
    """只返回当前版本的交付状态。"""
    return delivery_progress(index, target, task)[0]


def delivery_progress(index, target, task) -> tuple[str, bool]:
    """同一次读取返回当前状态和是否为受管 Codex 首签，仅供恢复提示，核销仍须重新验权。"""
    try:
        grant = _read(index, task["agent_ref"])
        facts = grant["facts"]
        identity = facts["identity"]
        if (identity["target"] == target and identity["agent_ref"] == task["agent_ref"]
                and (task.get("native_creation_host") != "codex" or "authorization" in grant)
                and identity["claim"]["previous_sha256"] == task["claim_basis_sha256"]
                and facts["revision"] == [task.get("task_revision"), task.get("qa_review_revision")]):
            # _read 已由 issuer 核实序号为零与私有首签承诺一致。同版重取沿用原序号。
            initial = task.get("native_creation_host") == "codex" and facts["sequence"] == 0
            return ("read" if grant["accepted"] else "issued"), initial
    except ERRORS:
        return "unavailable", False
    return "unavailable", False


def claim_source(index, target, claim, task, installed, *, issued=None):
    """只用池内原领取、准备证明及原授权确定来源。跨代只读旧字节，不导入旧包。"""
    if task.get("native_creation_host") != installed or packaged_host() != installed:
        raise TaskGraphError(DENIED)
    if installed is None:
        return {"source_root": str(PACKAGE), "source_sha256": None, "plugin_version": None}
    manifest = read_file(PACKAGE / "sources.json")
    if manifest is None or os.environ.get("AGENT_WORKFLOW_PLUGIN_ROOT") != str(PACKAGE):
        raise TaskGraphError(DENIED)
    package, sha = PACKAGE, records.digest(manifest)
    preparation = task_pool.read_writer_preparation(index, claim)
    if preparation is not None:
        launch = preparation["launch"]
        if launch["host"] != installed or launch["role"] != task["role"]:
            raise TaskGraphError(DENIED)
        package, sha = Path(launch["package"]), dispatch._sha(launch["sources_sha256"])
    elif installed == "claude":
        package, sha = task_pool.read_claude_source(index, claim, task["role"])
    elif issued is not None:
        package, sha = Path(issued["source_root"]), dispatch._sha(issued["source_sha256"])
    if installed == "codex":
        body = task_pool._private_body(task_pool._codex_worker_receipt(index, target))
        if not body or not task_pool.codex_ack_required(claim):
            raise TaskGraphError(DENIED)
        seal = records.decode(body)
        if preparation is None and issued is None:
            package, sha = Path(seal["source"]["root"]), dispatch._sha(seal["source"]["manifest_sha256"])
    if package != PACKAGE:
        from plugins.runtime_store import verify_retained

        # 单凭另一目录下内部自洽的 sources.json 不能取得签发权或成为读取器。
        try:
            verify_retained(PACKAGE, installed, records.digest(manifest))
            verify_retained(package, installed, sha)
        except RuntimeError as exc:
            raise TaskGraphError(DENIED) from exc
        manifest = read_file(package / "sources.json")
    if manifest is None or records.digest(manifest) != sha:
        raise TaskGraphError(DENIED)
    metadata = records.decode(manifest)
    if installed == "codex":
        from plugins.source_pack import codex_worker_source

        source = codex_worker_source(package)
        if (not source or source["manifest_sha256"] != sha or type(seal.get("schema_version")) is not int
                or seal != {"schema_version": 1, "claim": claim, "role": task["role"], "source": source}):
            raise TaskGraphError(DENIED)
    return {"source_root": str(package), "source_sha256": sha, "plugin_version": metadata["plugin_version"]}


def _project(root, pm_id, index, data, target, ref, installed, *, observed_run=None, issued=None):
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
    source = claim_source(index, target, claim, task, installed, issued=issued)
    if task["task_type"] == "qa":
        from lib.harness.dispatch.qa_settlement import _current_pack
        from lib.harness.qa import foundation, verification_evidence

        # Light 验证使用继承 Writer 批准的完整包，正式交接仍用独立 QA 原包。
        try:
            standalone, _ = _current_pack(root, original, snap.source, task)
            if foundation.is_light_reviewer(task):
                pack = verification_evidence._sourced_light_pack(root, entries, snap, task)
            else:
                if not cli._execute("qa-ready", {**snap.source, "request_id": target["request_id"]},
                                    root=root, record_path=original)["qa_ready"]:
                    raise TaskGraphError(DENIED)
                pack = standalone
        except ERRORS:
            # 仅在原领取、绑定和物理包均已核对后区分 QA 输入失效。不得返回私有路径或底层错误。
            if installed is None:
                raise
            raise DeliveryError("qa_checkpoint_unavailable") from None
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
        if expected["sha256"] != sha:
            raise DeliveryError("delivery_projection_changed")
        if path.name != name or path.parent.name != validated_scratch_slot(identity["target"]["request_id"]):
            raise TaskGraphError(DENIED)
    if records.record_path(path, root=root) == path or records.read_record(path, root=root) != body:
        raise TaskGraphError(DENIED)
    return {"path": str(path), "sha256": sha}


def _retained_packs(root, identity, pack, standalone, facts):
    """签收、同版重取与验收共用原签发定位，完整包与正式包各自按原字节复核。"""
    try:
        complete = _pack_ref(root, identity, pack, expected=facts["complete"])
        formal = complete
        if facts["formal"] != facts["complete"] or standalone != pack:
            formal = _pack_ref(root, identity, standalone, expected=facts["formal"])
        return complete, formal
    except ERRORS as exc:
        if not identity["source"].get("source_sha256"):
            raise TaskGraphError(DENIED) from None
        if isinstance(exc, DeliveryError):
            raise
        raise DeliveryError("original_pack_unavailable") from None


def _issue(root, pm_id, index, data, target, ref, installed, thread, previous, *,
           observed_run=None, preparation=None):
    identity, pack, standalone = _project(root, pm_id, index, data, target, ref, installed, observed_run=observed_run,
                                          issued=previous["facts"]["identity"]["source"] if previous else None)
    if previous and (previous["facts"]["identity"] != identity or previous["facts"]["thread"] != thread):
        raise TaskGraphError(DENIED)
    revision = [pack["task"].get("task_revision"), pack["task"].get("qa_review_revision")]
    # 同版刷新不是新签发。先查原件，避免在发现输入漂移前写入新副本或自动补回丢失的包。
    if previous and previous["facts"]["revision"] == revision:
        complete, formal = _retained_packs(root, identity, pack, standalone, previous["facts"])
    else:
        complete = _pack_ref(root, identity, pack, retain=True)
        formal = complete if standalone == pack else _pack_ref(root, identity, standalone, retain=True)
    facts = {"identity": identity, "thread": thread, "complete": complete, "formal": formal,
             "revision": revision}
    if pack["task"].get("task_type") == "writer":
        from lib.harness.qa import writer_outcome

        # 签发时的操作基线与版本一并受原签名保护，同一修订重发沿用原有事实。
        writer_outcome.capture_baseline(root, pack["task"], facts, previous)
    marker = _file(index, ref).with_suffix(".issued")
    managed = installed == "codex"
    if managed:
        if previous:
            previous_facts = previous["facts"]
            if previous_facts["revision"] == facts["revision"]:
                # 预检失败、发送中断或首签回执丢失时重取同一条命令，不重复签发。
                # 已签收后即使 stdout 丢失也不回退，必须保留 read 事实和原占用。
                if previous["accepted"] or previous_facts != {**facts, "sequence": previous_facts["sequence"]}:
                    raise TaskGraphError(DENIED)
                return managed_delivery.command(pm_id, previous)
            credential = managed_delivery.issuer(marker, previous)
            facts["sequence"] = previous_facts["sequence"] + 1
        else:
            credential = preparation["key"] if preparation else secrets.token_urlsafe(32)
            facts["sequence"] = 0
    else:
        credential = secrets.token_urlsafe(32)
    grant = {"facts": facts, "commitment": _commitment(_proof(credential, facts), facts), "accepted": None}
    if managed:
        grant = managed_delivery.seal(grant, credential)
        # 先生成并核对完整命令，再保存私有授权。首签与授权两者缺一均拒绝取包或核销。
        result = managed_delivery.command(pm_id, grant)
    if managed and previous is None:
        managed_delivery.publish_first(_file(index, ref), grant, credential, preparation)
    else:
        task_pool._save(_file(index, ref), grant)
    if _read(index, ref, None if managed else credential) != grant:
        raise TaskGraphError(DENIED)
    if managed:
        return result
    if previous is None:
        # 先提交并回读交付证明，再记录首签。提交前中断可重试，提交后结果不明时保持占用。
        # 标记只用于拒绝重放，不存凭据，也不能替代原证明授权读取、换发或结算。
        task_pool._save(marker, {"schema_version": 1})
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
            if os.environ.get("CODEX_THREAD_ID") != owner:
                raise TaskGraphError(DENIED)
            thread = creation["startup"]["thread_id"]
            if not thread or thread == owner:
                raise TaskGraphError(DENIED)
        ref = result["agent_ref"]
        with task_pool._index(root, pm_id, create=False) as (index, data):
            marker = _file(index, ref).with_suffix(".issued")
            pending = managed_delivery.preparing(marker) if installed == "codex" else None
            previous = _read(index, ref) if pending is None else None
            if previous is not None:
                if result.get("event") == "creation":
                    return {**result, "delivery_status": "already_issued",
                            "next_action": "recheck_original_bound_delivery"}
                return result
            # 修订会改变交付包路径。即使当前版本尚无留存包，丢失既有证明也不得重新首签。
            if pending is None and task_pool._private_body(marker) is not None:
                raise TaskGraphError(DENIED)
            observed = result["run"] if result.get("event") == "creation" else None
            extra = _issue(root, pm_id, index, data, result["target"], ref, installed, thread, previous,
                           observed_run=observed, preparation=pending)
        return {**result, **extra}
    except ERRORS:
        # 此处绑定已经提交。失败时保持占用，不允许重派或把凭据写进通用诊断。
        return {**result, "delivery_status": "blocked", "next_action": "recheck_original_bound_delivery"}


def _pm_authority(installed, owner, credential):
    # Codex 的换发和修订确认只接受原生 PM 环境，其余入口仍以原有私有凭据验权。
    if installed == "codex":
        if credential is not None or os.environ.get("CODEX_THREAD_ID") != owner:
            raise TaskGraphError(DENIED)
    elif not credential:
        raise TaskGraphError(DENIED)


def _require_resumed(index, target, ref, installed):
    # 只在已核对本次交付身份且持有原池锁时检查。PM 验收已完成成果仍走 accepted_pack。
    if installed == "codex":
        from lib.harness.dispatch import execution_slots

        try:
            execution_slots.require_resumed(index, target, ref)
        except TaskGraphError:
            raise DeliveryError("execution_not_resumed") from None


def refresh(root, pm_id, agent_id, request_id, task_id, credential, *, installed):
    """同一领取下重新交付，旧凭据原子失效。不得仅凭可见 ID 取得修订内容。"""
    try:
        host, owner = closeout_host(pm_id, installed)
        ref = validate_reference({"host": host, "agent_id": agent_id})
        _pm_authority(installed, owner, credential)
        with task_pool._index(root, pm_id, create=False) as (index, data):
            previous = _read(index, ref, credential)
            target = previous["facts"]["identity"]["target"]
            if (request_id, task_id) != (target["request_id"], target["task_id"]):
                raise TaskGraphError(DENIED)
            _require_resumed(index, target, ref, installed)
            issued = _issue(root, pm_id, index, data, target, ref, installed, previous["facts"]["thread"], previous)
            if installed == "codex":
                issued.update(agent_ref=ref, target=target)
            return {"status": "bound", **issued}
    except DeliveryError:
        raise
    except ERRORS:
        raise TaskGraphError(DENIED) from None


def acknowledge(root, pm_id, agent_id, request_id, task_id, credential, revision, source, *, installed):
    """仅原 PM 观察到同实例确认后，绑定该次真实领取的包定位，沿原 ack_revision CAS 登记。"""
    try:
        host, owner = closeout_host(pm_id, installed)
        ref = validate_reference({"host": host, "agent_id": agent_id})
        _pm_authority(installed, owner, credential)
        with task_pool._index(root, pm_id, create=False) as (index, data):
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
    identity, pack, standalone = _project(root, pm_id, index, data, target, ref, installed,
                                           issued=facts["identity"]["source"])
    if facts["identity"] != identity:
        raise TaskGraphError(DENIED)
    if facts["revision"] != [pack["task"].get("task_revision"), pack["task"].get("qa_review_revision")]:
        raise DeliveryError("revision_changed")
    _retained_packs(root, identity, pack, standalone, facts)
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
        if (not grant["accepted"] or installed == "codex" and os.environ.get("CODEX_THREAD_ID") != owner):
            raise TaskGraphError(DENIED)
        _verified(root, pm_id, index, data, target, ref, installed, grant)
        return grant["facts"]["formal"]
    except DeliveryError:
        raise
    except ERRORS:
        raise TaskGraphError(DENIED) from None


def read_task(root, pm_id, agent_id, request_id, task_id, credential, *, installed, role=None,
              verification=None, delivery_sha256=None):
    """签收一次完整任务，验证仅复用原实例已签收的同版引用。失败抛出 DeliveryError。"""
    managed = installed == "codex"
    if verification is not None and verification not in ("compose", "run-verification", "check-verification", "read-standards"):
        raise DeliveryError("invalid_verification")
    if not managed and not credential:
        raise DeliveryError("credential_missing")
    if managed and (credential is not None or not request_id or not task_id
                    or verification is None and (not role or not delivery_sha256)):
        raise DeliveryError("delivery_command_required")
    # 凭据或线程未核实时，不区分不存在、无权限以及损坏的私有记录。
    reason = "instance_unverified" if managed else "credential_unverified"
    try:
        root = dispatch._project_directory(str(root))
        host, _ = closeout_host(pm_id, installed)
        ref = validate_reference({"host": host, "agent_id": agent_id})
        if (request_id is None) != (task_id is None):
            raise DeliveryError(reason)
        with task_pool._index(root, pm_id, create=False) as (index, data):
            grant = _read(index, ref, credential)
            if grant is None:
                raise DeliveryError(reason)
            facts = grant["facts"]
            identity = facts["identity"]
            target = identity["target"]
            if (identity["agent_ref"] != ref
                    or request_id is not None and (request_id, task_id) != (target["request_id"], target["task_id"])
                    or role is not None and role != identity["role"]
                    or managed and (not facts["thread"] or os.environ.get("CODEX_THREAD_ID") != facts["thread"])):
                raise DeliveryError(reason)
            if managed and verification is None and delivery_sha256 != grant["commitment"]:
                raise DeliveryError("delivery_mismatch")
            # 源码演练保留原有统一拒绝边界。实体包已核对绑定后才区分原件和修订错误。
            if installed is not None:
                reason = "delivery_unavailable"
            _require_resumed(index, target, ref, installed)
            pack = _verified(root, pm_id, index, data, target, ref, installed, grant)
            if verification is not None:
                if grant["accepted"] is None:
                    raise DeliveryError("not_read")
                return Path(target["record"]), facts["formal" if verification == "compose" else "complete"]
            if grant["accepted"] is not None:
                raise DeliveryError("already_read")
            if managed:
                key = managed_delivery.issuer(_file(index, ref).with_suffix(".issued"), grant)
                accepted = managed_delivery.seal({"facts": facts, "commitment": grant["commitment"],
                                                    "accepted": _proof(key, facts)}, key)
            else:
                accepted = {**grant, "accepted": _proof(credential, facts)}
            # 只在本次持锁调用中恢复已提交的签收。绝不重放命令、换发或重写领取。
            reason = "acceptance_unknown"
            path = _file(index, ref)
            try:
                task_pool._save(path, accepted)
            except OSError:
                # replace 之后目录同步可能失败。先核对完整授权、原版本和签收证明，
                # 再补一次目录同步。同步或最终回读失败仍保留未知状态。
                if _read(index, ref, credential) != accepted:
                    raise TaskGraphError(DENIED)
                pool_storage.sync_directory(path.parent)
            if _read(index, ref, credential) != accepted:
                raise TaskGraphError(DENIED)
            return {"status": "verified", "agent_ref": ref, "role": identity["role"], **identity["source"],
                    "task_pack": pack, "pack_sha256": facts["complete"]["sha256"],
                    "settlement_pack_sha256": facts["formal"]["sha256"],
                    "request_id": target["request_id"], "task_id": target["task_id"]}
    except DeliveryError:
        raise
    except ERRORS:
        raise DeliveryError(reason) from None
