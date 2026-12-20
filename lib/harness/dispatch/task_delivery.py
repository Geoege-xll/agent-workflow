"""按原领取和当前绑定交付一次完整任务包，供原验收流程复核同一份字节。"""

from contextlib import contextmanager
import errno
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import subprocess
import time

from lib.harness.dispatch import acceptance_slot, admission_cli as dispatch, managed_delivery, pool_index, pool_storage, task_pool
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
    "pm_pool_busy": ("pool_lock", "unchanged", "recheck_original_bound_delivery",
                     "本次未取得 PM 池锁。请等并发操作结束，由原 PM 用 resume-view 核实当前修订和签收状态。"
                     "仅 issued 可由原实例重试签收，read 只恢复已签收包。核查原验证证据，勿自动重跑或重复提交。"),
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
    "already_read": ("acceptance", "read", "recover_accepted_task",
                     "若输出丢失，Codex 原 PM 用 task-refresh --recover-read 交回原实例；Claude 原实例用 "
                     "task-read --recover-read 指定请求、任务、实例及原私有输入。勿重复签收。"),
    "not_read": ("acceptance", "issued", "read_bound_task",
                 "请原 PM 确认交付仍为 issued，由原实例签收当前版本后再验证。"),
    "acceptance_not_committed": ("acceptance", "issued", "retry_bound_delivery",
                                "回读未签收。原 PM 核实 issued 和本次签收槽权限；受限时停止，不扩大权限或自动重试。"),
    "acceptance_unknown": ("acceptance", "unknown", "recheck_original_bound_delivery",
                           "请原 PM 用 resume-view 核实签收。read 仅可只读恢复，确认 issued 后方可由原实例重试。"),
    "invalid_verification": ("verification", "unchanged", "check_verification_command",
                             "请核对验证入口，仅使用 read-standards、run-verification、check-verification 或 compose。"),
}


class DeliveryError(TaskGraphError):
    """签收及验证入口共享的安全诊断。只接受固定原因，不携带输入、凭据或底层异常。"""

    def __init__(self, reason):
        self.reason = reason
        self.stage, self.retained_state, self.next_action, self.recovery = _RECOVERY[reason]
        message = "PM task pool is busy" if reason == "pm_pool_busy" else DENIED
        super().__init__(f"{message} [{reason}]")

    def diagnostic(self):
        return {"status": "blocked", "error": str(self), "reason": self.reason, "stage": self.stage,
                "retained_state": self.retained_state, "next_action": self.next_action, "recovery": self.recovery}


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def _base(index, ref):
    # 只按已核实的 PM 槽和子实例定位，不枚举私有文件，也不按最近时间挑任务。
    return index.with_name("task-delivery-" + records.digest(_encoded(ref)) + ".json")


def _file(index, ref, *, generation=None, historical_claim=None):
    # 新任务在独立的签发槽开始。旧任务的授权和证据仍在原位，活动入口只认当前代。
    base = _base(index, ref)
    if historical_claim is not None:
        locator = task_pool._private_body(base.with_suffix("." + dispatch._sha(historical_claim)))
        generation = records.decode(locator)["generation"] if locator else None
    if generation is None:
        raw = task_pool._private_body(base.with_suffix(".current"))
        if raw is None:
            return base
        generation = records.decode(raw)["generation"]
    if generation == "original":
        return base
    return base.with_name(f"{base.stem}-{dispatch._sha(generation)}.json")


def advance_generation(index, ref, receipt, prior):
    base = _base(index, ref)
    pointer = base.with_suffix(".current")
    raw = task_pool._private_body(pointer)
    generation = records.digest(_encoded(receipt))
    previous = records.decode(raw)["generation"] if raw else "original"
    if previous == generation:
        return
    grant = _read(index, ref)
    if (not grant or not grant["accepted"] or grant["commitment"] != prior["delivery"]
            or grant["facts"]["identity"]["target"] != prior["previous"]):
        raise TaskGraphError("previous native delivery changed")
    archive_acceptance(index, ref, grant)
    # 只保存代次定位，不保留第二份凭据。先存历史定位再原子切换，重入仍须核对原绑定。
    task_pool._save(base.with_suffix("." + dispatch._sha(prior["claim"])), {"generation": previous})
    task_pool._save(pointer, {"generation": generation})


def _proof(credential, facts):
    if not isinstance(credential, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", credential):
        raise TaskGraphError(DENIED)
    return hmac.digest(credential.encode("ascii"), _encoded(facts), "sha256").hex()


def _commitment(proof, facts):
    # 签发时仅冻结证明的摘要。领取方持有的随机凭据才能生成原证明，
    # PM 验收无需持有明文凭据，也不能把某个布尔值改为真来伪造已领取。
    return records.digest(_encoded([dispatch._sha(proof), facts]))


class MissingAcceptance(TaskGraphError):
    """原签发仍在，但签收结果未知。仅升级预检可以继续核查其余证据。"""

    def __init__(self, grant):
        super().__init__("original acceptance slot missing; preserve occupancy and original delivery")
        self.grant = grant


def _read(index, ref, credential=None, *, first=False, historical_claim=None):
    path = _file(index, ref, historical_claim=historical_claim)
    raw = task_pool._private_body(path)
    if raw is None:
        return None
    grant = records.decode(raw)
    fields = {"facts", "commitment", "accepted"}
    # 观察者可能来自另一个包。按签发来源区分受管回执与源码演练的历史回执，
    # 观察者的宿主不改变原回执含义。执行时 _project 仍须核对实际物理包。
    managed = ref["host"] == "codex" and "authorization" in grant
    if managed:
        fields.add("authorization")
    # 新协议签收尚未归档时，旧读取器必须因未知字段拒绝，不能将临时已签收误判为未读。
    pending = "acceptance_slot" in grant["facts"] and grant["accepted"] is None
    if pending:
        fields.add("pending_acceptance")
        if grant.get("pending_acceptance") is not True:
            raise TaskGraphError(DENIED)
    dispatch._object(grant, fields, "delivery receipt")
    if not isinstance(grant["facts"], dict):
        raise TaskGraphError(DENIED)
    # 目录也是本次签发事实，和原包、线程、修订一起受签发证明保护。复制整份
    # 私有授权也不能换一个数据根继续签收、恢复或提交验证。源码演练没有实体包。
    if managed or grant["facts"]["identity"]["source"]["source_sha256"]:
        if grant["facts"].get("plugin_data") != str(pool_storage.state_home().parent):
            raise TaskGraphError(DENIED)
    digest = dispatch._sha(grant["commitment"])
    if managed:
        # 私有首签是签发权威。不可改由调用者提供任意 stdin，也不可把受管回执
        # 变成源码或其他宿主的公开取包接口。状态观察、签收、验收与核销均验同一证明。
        if credential is not None or grant["facts"]["identity"]["agent_ref"] != ref:
            raise TaskGraphError(DENIED)
        credential = managed_delivery.issuer(path.with_suffix(".issued"), grant, first=first)
    elif first or (ref["host"] == "codex" and
                   (grant["facts"]["thread"] is not None or grant["facts"]["identity"]["source"]["source_sha256"])):
        raise TaskGraphError(DENIED)
    proofs = [] if grant["accepted"] is None else [grant["accepted"]]
    if credential is not None:
        proofs.append(_proof(credential, grant["facts"]))
    for proof in proofs:
        if not hmac.compare_digest(_commitment(proof, grant["facts"]), digest):
            raise TaskGraphError(DENIED)
    if pending:
        # 必须先验私有首签和可用的凭据承诺。预检只隔离确证缺失的槽；
        # 现存槽的替换、签名错误、读写冲突及其他异常仍阻断切换。
        try:
            proof = acceptance_slot.proof(grant["facts"])
        except acceptance_slot.MissingSlot as exc:
            raise MissingAcceptance(grant) from exc
        if proof is not None:
            if not hmac.compare_digest(_commitment(proof, grant["facts"]), digest):
                raise TaskGraphError(DENIED)
            grant = _accepted(grant, proof, credential)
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
        grant = _read(index, task["agent_ref"], historical_claim=task.get("claim_basis_sha256"))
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
                                    root=root, record_path=original, reviewer_id=task_id)["qa_ready"]:
                    raise TaskGraphError(DENIED)
                pack = standalone
        except ERRORS:
            # 仅在原领取、绑定和物理包均已核对后区分 QA 输入失效。不得返回私有路径或底层错误。
            if installed is None:
                raise
            raise DeliveryError("qa_checkpoint_unavailable") from None
    else:
        pack = standalone = cli.export_current_task_pack(snap.source, task_id, root=root, record_path=original)
    # Full 非 QA 的 export_task_pack 返回前已原样校验结果；Light 和 QA 还可能替换
    # 任务或合并证据，必须校验最终投影。这里只复用同一锁内本次导出的校验。
    if task["task_type"] == "qa" or "task" in snap.source:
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
        if installed in {"codex", "claude"} and previous["accepted"] is not None:
            raise DeliveryError("already_read")
    else:
        complete = _pack_ref(root, identity, pack, retain=True)
        formal = complete if standalone == pack else _pack_ref(root, identity, standalone, retain=True)
    facts = {"identity": identity, "thread": thread, "complete": complete, "formal": formal,
             "revision": revision}
    if installed in {"codex", "claude"}:
        facts["plugin_data"] = str(pool_storage.state_home().parent)
    if pack["task"].get("task_type") == "writer":
        from lib.harness.qa import writer_outcome

        # 签发时的操作基线与版本一并受原签名保护，同一修订重发沿用原有事实。
        writer_outcome.capture_baseline(root, pack["task"], facts, previous)
    marker = _file(index, ref).with_suffix(".issued")
    managed = installed == "codex"
    if previous and "acceptance_slot" in previous["facts"] and previous["facts"]["revision"] == revision:
        facts["acceptance_slot"] = previous["facts"]["acceptance_slot"]
        if installed == "claude":
            # 已在 refresh 校验私有输入。只确认同一授权，不回显或轮换凭据，不预留第二个槽。
            if facts != previous["facts"]:
                raise TaskGraphError(DENIED)
            return {"delivery_status": "issued", "next_action": "read_bound_task"}
    if managed:
        if previous:
            previous_facts = previous["facts"]
            if previous_facts["revision"] == facts["revision"]:
                # 预检失败、发送中断或首签回执丢失时重取同一条命令，不重复签发。
                # 已签收后即使 stdout 丢失也不回退，必须保留 read 事实和原占用。
                if previous_facts != {**facts, "sequence": previous_facts["sequence"]}:
                    raise TaskGraphError(DENIED)
                return managed_delivery.command(pm_id, previous)
            credential = managed_delivery.issuer(marker, previous)
            facts["sequence"] = previous_facts["sequence"] + 1
        else:
            credential = preparation["key"] if preparation else secrets.token_urlsafe(32)
            facts["sequence"] = 0
    else:
        credential = secrets.token_urlsafe(32)
    if preparation:
        if "acceptance_slot" in preparation:
            facts["acceptance_slot"] = preparation["acceptance_slot"]
            if acceptance_slot.proof(facts) is not None:
                raise TaskGraphError(DENIED)
    elif (installed in {"codex", "claude"} and (not previous or previous["facts"]["revision"] != revision)
          and acceptance_slot.supported(identity["source"])):
        facts["acceptance_slot"] = acceptance_slot.reserve(root, facts)
    grant = {"facts": facts, "commitment": _commitment(_proof(credential, facts), facts), "accepted": None}
    if "acceptance_slot" in facts:
        grant["pending_acceptance"] = True
    path = _file(index, ref)
    try:
        if managed:
            grant = managed_delivery.seal(grant, credential)
            # 先生成并核对完整命令，再保存私有授权。首签与授权两者缺一均拒绝取包或核销。
            result = managed_delivery.command(pm_id, grant)
        if managed and previous is None:
            managed_delivery.publish_first(path, grant, credential, preparation)
        else:
            task_pool._save(path, grant)
    except ERRORS:
        # 仅回收明确未发布的本次空槽。已发布、准备态和状态不明都留给原请求恢复。
        if "acceptance_slot" in facts and not preparation:
            raw = task_pool._private_body(path)
            if ((not raw or records.decode(raw) == previous)
                    and (previous or task_pool._private_body(marker) is None)):
                acceptance_slot.discard(facts)
        raise
    if _read(index, ref, None if managed else credential) != grant:
        raise TaskGraphError(DENIED)
    if previous and "acceptance_slot" in previous["facts"]:
        acceptance_slot.discard(previous["facts"])
    if managed:
        return result
    if previous is None:
        # 先提交并回读交付证明，再记录首签。提交前中断可重试，提交后结果不明时保持占用。
        # 标记只用于拒绝重放，不存凭据，也不能替代原证明授权读取、换发或结算。
        task_pool._save(marker, {"schema_version": 1})
    return {"delivery_credential": credential, "next_action": "read_bound_task"}


def issue_bound(root, pm_id, result, *, installed, reuse=None):
    """仅从本次核验过的原生创建结果签发。纯状态回读、绑定重放均不能换取凭据。"""
    if result.get("status") != "bound" or pm_id.startswith("antigravity:"):
        return result
    creation = result.get("native_creation_evidence")
    if installed is not None and not creation and not reuse:
        return result
    try:
        _, owner = closeout_host(pm_id, installed)
        thread = None
        if installed == "codex":
            if os.environ.get("CODEX_THREAD_ID") != owner:
                raise TaskGraphError(DENIED)
            thread = reuse["terminal"]["thread"] if reuse else creation["startup"]["thread_id"]
            if not thread or thread == owner:
                raise TaskGraphError(DENIED)
        ref = result["agent_ref"]
        with pool_index.delivery_index(root, pm_id, shared=False) as (index, data):
            if reuse:
                claim = task_pool._original_claim(data["records"], result["target"], None, action="reuse")
                if task_pool.read_writer_preparation(index, claim).get("reuse") != reuse or ref != reuse["agent_ref"]:
                    raise TaskGraphError(DENIED)
                advance_generation(index, ref, claim, reuse)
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
    except pool_index.PMIndexBusy:
        # 绑定已完成，取锁失败不能覆盖原 bound 回执，亦不能显示为签发成功。
        detail = DeliveryError("pm_pool_busy").diagnostic()
        return {**result, "delivery_status": "blocked", "retained_state": "bound",
                **{field: detail[field] for field in ("reason", "stage", "next_action", "recovery")}}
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


def _require_resumed(index, target, ref, installed, *, grant=None):
    # 只在已核对本次交付身份且持有原池锁时检查。PM 验收已完成成果仍走 accepted_pack。
    if installed == "codex":
        from lib.harness.dispatch import execution_slots

        try:
            execution_slots.require_resumed(index, target, ref, grant=grant)
        except TaskGraphError:
            raise DeliveryError("execution_not_resumed") from None


def _return_to_revision(root, pm_id, index, data, ref, request_id, task_id, credential, installed):
    """仅显式换发可回到同图旧任务。验明原凭据、修订和唯一执行权后切换，禁止用旧签收直接工作。"""
    current = _read(index, ref)
    if not current:
        raise TaskGraphError(DENIED)
    identity = current["facts"]["identity"]
    target = identity["target"]
    if (target["request_id"], target["task_id"]) == (request_id, task_id):
        return
    if not current["accepted"] or request_id != target["request_id"]:
        raise TaskGraphError(DENIED)
    from lib.harness.dispatch.continuation import active
    from lib.harness.qa import batches
    from lib.harness.task_graph.model import delivery_complete
    from lib.harness.dispatch import native_reuse

    snap = task_pool._snapshot(root, target["record"], validate_ready=False)
    rows = [row for row in snap.tasks if row.get("agent_ref") == ref]
    wanted, = [row for row in rows if active(row)]
    if (wanted["id"] != task_id or wanted.get("agent_retired") or wanted["request_id"] != request_id
            or any(row.get("agent_retired") or row is not wanted and not (
                delivery_complete(row["task_type"], row["state"]) or batches.completed(row)) for row in rows)):
        raise TaskGraphError(DENIED)
    prior = task_pool._selected_task(snap, target)
    if not native_reuse._terminal(root, pm_id, index, data, target, prior, current,
                                  Path(snap.descriptor["execution_roots"][prior["id"]])):
        raise TaskGraphError(DENIED)
    previous = _read(index, ref, credential, historical_claim=wanted["claim_basis_sha256"])
    facts = previous["facts"]
    approved, _, _ = _project(root, pm_id, index, data, {**target, "task_id": task_id}, ref, installed)
    if (not previous["accepted"] or facts["identity"] != approved or facts["thread"] != current["facts"]["thread"]
            or facts["revision"] == [wanted.get("task_revision"), wanted.get("qa_review_revision")]):
        raise TaskGraphError(DENIED)
    base = _base(index, ref)
    locator = records.decode(task_pool._private_body(base.with_suffix("." + wanted["claim_basis_sha256"])))
    pointer = base.with_suffix(".current")
    task_pool._save(base.with_suffix("." + identity["claim"]["previous_sha256"]),
                    records.decode(task_pool._private_body(pointer)))
    task_pool._save(pointer, locator)


def refresh(root, pm_id, agent_id, request_id, task_id, credential, *, installed, recover_read=False):
    """原 PM 换发修订，或只读恢复已签收的 Codex 命令。可见 ID 不能授权恢复。"""
    try:
        host, owner = closeout_host(pm_id, installed)
        ref = validate_reference({"host": host, "agent_id": agent_id})
        _pm_authority(installed, owner, credential)
        with pool_index.delivery_index(root, pm_id, shared=recover_read) as (index, data):
            if not recover_read and _base(index, ref).with_suffix(".current").exists():
                _return_to_revision(root, pm_id, index, data, ref, request_id, task_id, credential, installed)
            previous = _read(index, ref, credential)
            target = previous["facts"]["identity"]["target"]
            if (request_id, task_id) != (target["request_id"], target["task_id"]):
                raise TaskGraphError(DENIED)
            _require_resumed(index, target, ref, installed)
            if recover_read:
                if installed != "codex" or "authorization" not in previous:
                    raise TaskGraphError(DENIED)
                _verified(root, pm_id, index, data, target, ref, installed, previous)
                if previous["accepted"] is None:
                    raise DeliveryError("not_read")
                return {"status": "bound", "agent_ref": ref, "target": target,
                        **managed_delivery.command(pm_id, previous, recover_read=True)}
            issued = _issue(root, pm_id, index, data, target, ref, installed, previous["facts"]["thread"], previous)
            if installed == "codex":
                issued.update(agent_ref=ref, target=target)
            return {"status": "bound", **issued}
    except pool_index.PMIndexBusy:
        raise DeliveryError("pm_pool_busy") from None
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
        with pool_index.delivery_index(root, pm_id, shared=False) as (index, data):
            grant = _read(index, ref, credential)
            target = grant["facts"]["identity"]["target"]
            if (request_id, task_id) != (target["request_id"], target["task_id"]):
                raise TaskGraphError(DENIED)
            original = Path(target["record"])
            body = records.read_record(original, root=root)
            snap = task_pool._snapshot(root, str(original), records.digest(body), validate_ready=False)
            task = task_pool._selected_task(snap, target)
            pack = accepted_pack(root, pm_id, index, data, target, task, installed, archive=True)
            ack = {"revision": revision, "agent_ref": ref, "ack_source": source, "delivery_source": pack["path"]}
            update = cli.publish_task_update(original, root, snap.source, body, snap.descriptor["sha256"],
                                             {"tasks": {task_id: {"ack_revision": ack}}}, pool_operation=True)
            if records.digest(records.read_record(original, root=root)) != update["sha256"]:
                raise TaskGraphError(DENIED)
            return {"status": "acknowledged", "revision": revision, "record_sha256": update["sha256"]}
    except pool_index.PMIndexBusy:
        raise DeliveryError("pm_pool_busy") from None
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


def accepted_pack(root, pm_id, index, data, target, task, installed, *, archive=False):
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
        if archive:
            archive_acceptance(index, ref, grant)
        return grant["facts"]["formal"]
    except DeliveryError:
        raise
    except ERRORS:
        raise TaskGraphError(DENIED) from None


def _accepted(grant, proof, credential):
    receipt = {"facts": grant["facts"], "commitment": grant["commitment"], "accepted": proof}
    return managed_delivery.seal(receipt, credential) if "authorization" in grant else receipt


def archive_acceptance(index, ref, grant):
    """仅原 PM 在已验权的交接、结算或执行归还写入口持排他锁调用。"""
    if "acceptance_slot" not in grant["facts"]:
        return
    if not grant["accepted"] or _read(index, ref) != grant:
        raise TaskGraphError(DENIED)
    path = _file(index, ref)
    if records.decode(task_pool._private_body(path)) != grant:
        task_pool._save(path, grant)
        if records.decode(task_pool._private_body(path)) != grant or _read(index, ref) != grant:
            raise TaskGraphError(DENIED)
    # 即使先前 replace 后同步失败，重试也必须确认目录已同步，才可移除证明。
    pool_storage.sync_directory(path.parent)
    acceptance_slot.discard(grant["facts"])


def archive_pending(root, pm_id, index, data, tasks, installed):
    """原 PM 的 Stop 或恢复写入口持排他锁调用。仅保全已签收证明，不推断任何终态。"""
    archived = deferred = 0
    for task in tasks:
        ref = task.get("agent_ref")
        if (not ref or task.get("native_creation_host") != installed or task.get("agent_retired")
                or task.get("withdrawal") or task["state"] not in ("RUNNING", "QA")):
            continue
        try:
            path = _file(index, ref)
            raw = task_pool._private_body(path)
            if not raw or not records.decode(raw).get("pending_acceptance"):
                continue
            grant = _read(index, ref)
            if not grant["accepted"]:
                continue
            # 当前授权必须能经原签发、绑定、门禁、修订和持久双原包完整复核。
            # Claude 不保存明文凭据，验已签证明的承诺后仍须保留原始防重放标记。
            target = grant["facts"]["identity"]["target"]
            if (target["task_id"], target["request_id"]) != (task["id"], task["request_id"]):
                raise TaskGraphError(DENIED)
            if installed == "claude":
                marker = records.decode(task_pool._private_body(path.with_suffix(".issued")))
                if marker != {"schema_version": 1} or type(marker["schema_version"]) is not int:
                    raise TaskGraphError(DENIED)
            _verified(root, pm_id, index, data, target, ref, installed, grant)
            archive_acceptance(index, ref, grant)
            archived += 1
        except (*ERRORS, AttributeError, RuntimeError):
            # 逐任务隔离。既不重新签发，也不让单个历史异常掩盖其他结果和 QA 提示。
            deferred += 1
    return {"archived": archived, "deferred": deferred}


def _commit_acceptance(index, ref, grant, credential):
    """持锁只写一次。以完整私有回执区分未提交、已提交及无法确认三种结果。"""
    path = _file(index, ref)
    key = managed_delivery.issuer(path.with_suffix(".issued"), grant) if "authorization" in grant else credential
    accepted = _accepted(grant, _proof(key, grant["facts"]), key)
    # 优先直接发布既有格式的完整私有回执。只在明确拒写且回读仍为同一未读授权时，
    # 使用原 PM 预留的沙箱槽。其他写入错误不能触发第二条提交路径。
    try:
        task_pool._save(path, accepted)
    except ERRORS as exc:
        # replace 后同步失败也可能已经提交。必须复核整份授权并补同步，不能覆盖不同回执。
        observed = _read(index, ref, credential)
        if observed == grant:
            if ("acceptance_slot" not in grant["facts"] or
                    not (isinstance(exc, PermissionError) or isinstance(exc, OSError) and exc.errno == errno.EROFS)):
                raise DeliveryError("acceptance_not_committed") from None
            try:
                acceptance_slot.proof(grant["facts"], append=accepted["accepted"])
            except ERRORS:
                if _read(index, ref, credential) == grant:
                    raise DeliveryError("acceptance_not_committed") from None
                raise DeliveryError("acceptance_unknown") from None
            if _read(index, ref, credential) != accepted:
                raise DeliveryError("acceptance_unknown")
            return
        if observed != accepted:
            raise DeliveryError("acceptance_unknown") from None
        pool_storage.sync_directory(path.parent)
    if _read(index, ref, credential) != accepted:
        raise DeliveryError("acceptance_unknown")
    if "acceptance_slot" in grant["facts"]:
        acceptance_slot.discard(grant["facts"])


@contextmanager
def _locked_grant(root, pm_id, ref, credential, *, managed, read_only):
    # 验证和 Claude 显式恢复只读。Codex 初签与恢复共用命令格式，先在共享锁内
    # 查原回执；只有未签收才可能写。释放共享锁后按同一截止时间取排他锁，
    # 重新读取登记和授权，绝不升级锁或沿用旧快照。完整任务核验只执行一次。
    deadline = time.monotonic() + pool_index.DELIVERY_LOCK_SECONDS
    modes = (True, False) if managed and not read_only else (read_only,)
    for shared in modes:
        with pool_index.delivery_index(root, pm_id, shared=shared, deadline=deadline) as (index, data):
            grant = _read(index, ref, credential)
            if shared and not read_only and grant is not None and grant["accepted"] is None:
                continue
            yield index, data, grant
            return


def _qa_guidance(root, pm_id, facts, task, installed):
    """只投影本次签收已核实的公开定位字段。命令仍须逐次通过原实例和原包校验。"""
    identity = facts["identity"]
    package = Path(identity["source"]["source_root"])
    prefix = ["bash", str(package / "lib/python_runtime.sh"), "-B", "-X", "utf8"]
    helper = "lib/delivery/qa_handoff_cli.py"
    if installed in {"codex", "claude"}:
        prefix.extend([str(package / "plugins/source_pack.py"), "--worker-data", facts["plugin_data"],
                       "helper", "--project", str(root), helper])
    else:
        prefix.append(str(package / helper))
    binding = ["--pm-id", pm_id, "--agent-id", identity["agent_ref"]["agent_id"],
               "--request-id", task["request_id"], "--task-id", task["id"]]

    def command(action, *options):
        return shlex.join([*prefix, action, *binding, *options])

    # 只建议同一请求临时区中的文件名，不创建文件或授予写权限。Light 使用独立正式包
    # 的摘要；判定省略 task_pack_sha256 时，compose 会从已签收的正式原件补齐。
    formal = facts["formal"]
    decisions = Path(formal["path"]).with_name(f"qa-decisions-{formal['sha256']}.json")
    return {
        "transport": ("Same Codex instance, no stdin." if installed == "codex" else
                      "Same instance, original credential on private stdin only for every command."),
        "read_standards": command("read-standards"),
        "check_writer": command("check-verification", "--writer-evidence", "--summary"),
        "reuse": "Omit --summary for commands and log references. For matched, review coverage, exits, logs, "
                 "environment and implicit dependencies. Reuse valid evidence without rerunning. Decide independently.",
        "supplement": ("Only for a gap or mandatory check, use the same binding with run-verification "
                       "--check-command and one exact read-only task.verification_commands entry. No Writer flags."
                       if task.get("verification_commands") else
                       "No QA commands registered. Do not use run-verification. Return gaps to PM."),
        "decision_format": "platforms/shared/skills/xy-qa-review/references/inputs.md#bound-reviewer-decisions",
        "decision_file": str(decisions),
        "compose": command("compose", "--input", str(decisions)),
        "handoff": "Use only authorized handoff locations. Keep original stdout and SHA-256 on exit 0. "
                   "Read audit_result. FAIL requires a blocking finding. Return rejection diagnostics to PM.",
    }


def read_task(root, pm_id, agent_id, request_id, task_id, credential, *, installed, role=None,
              verification=None, delivery_sha256=None, recover_read=False):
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
        if recover_read and (installed != "claude" or not request_id or not task_id or verification is not None):
            raise DeliveryError(reason)
        root = dispatch._project_directory(str(root))
        host, _ = closeout_host(pm_id, installed)
        ref = validate_reference({"host": host, "agent_id": agent_id})
        if (request_id is None) != (task_id is None):
            raise DeliveryError(reason)
        with _locked_grant(root, pm_id, ref, credential, managed=managed,
                           read_only=verification is not None or recover_read) as (index, data, grant):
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
                # 原 PM 只给原子线程签收回执的域分离摘要。普通命令重放仍拒绝。
                if grant["accepted"] is None or delivery_sha256 != managed_delivery.recovery_digest(grant):
                    raise DeliveryError("delivery_mismatch")
                recover_read = True
            # 源码演练保留原有统一拒绝边界。实体包已核对绑定后才区分原件和修订错误。
            if installed is not None:
                reason = "delivery_unavailable"
            _require_resumed(index, target, ref, installed, grant=grant)
            pack = _verified(root, pm_id, index, data, target, ref, installed, grant)
            if verification is not None:
                if grant["accepted"] is None:
                    raise DeliveryError("not_read")
                return Path(target["record"]), facts["formal" if verification == "compose" else "complete"]
            guidance = {}
            if identity["role"] == "xy-qa" and pack["task"]["task_type"] == "qa":
                guidance["qa_guidance"] = _qa_guidance(root, pm_id, facts, pack["task"], installed)
            if recover_read:
                if grant["accepted"] is None:
                    raise DeliveryError("not_read")
            else:
                if grant["accepted"] is not None:
                    raise DeliveryError("already_read")
                reason = "acceptance_unknown"
                _commit_acceptance(index, ref, grant, credential)
            return {"status": "verified", "agent_ref": ref, "role": identity["role"], **identity["source"], **guidance,
                    **({"plugin_data": facts["plugin_data"]} if installed in {"codex", "claude"} else {}),
                    **({"recovered": True} if recover_read else {}),
                    "task_pack": pack, "pack_sha256": facts["complete"]["sha256"],
                    "settlement_pack_sha256": facts["formal"]["sha256"],
                    "request_id": target["request_id"], "task_id": target["task_id"]}
    except pool_index.PMIndexBusy:
        raise DeliveryError("pm_pool_busy") from None
    except DeliveryError:
        raise
    except ERRORS:
        raise DeliveryError(reason) from None
