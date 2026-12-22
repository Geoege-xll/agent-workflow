"""Read sealed delivery evidence for historical validation and upgrade checks."""
import hmac
import json
import os
from pathlib import Path
import re
import subprocess

from lib.harness.dispatch import acceptance_slot, admission_cli as dispatch, managed_delivery, private_storage, source_identity, historical_evidence
from lib.harness.settlement.closeout import evidence_path
from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError
from lib.hosts.factory import packaged_host
from lib.hosts.handoff import validated_scratch_slot


PACKAGE = Path(__file__).resolve().parents[3]
DENIED = "bound delivery unavailable: check the original binding, credential and current task with the PM"
ERRORS = (OSError, ValueError, TypeError, KeyError, RecursionError, subprocess.SubprocessError)


class DeliveryError(TaskGraphError):
    """Historical evidence is missing or inconsistent."""


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def _file(index, ref, *, historical_claim=None):
    """只从历史定位记录读取代次，不允许调用者选择任意签发槽。"""
    base = index.with_name("task-delivery-" + records.digest(_encoded(ref)) + ".json")
    generation = None
    if historical_claim is not None:
        locator = historical_evidence._private_body(base.with_suffix("." + dispatch._sha(historical_claim)))
        generation = records.decode(locator)["generation"] if locator else None
    if generation is None:
        raw = historical_evidence._private_body(base.with_suffix(".current"))
        if raw is None:
            return base
        generation = records.decode(raw)["generation"]
    if generation == "original":
        return base
    return base.with_name(f"{base.stem}-{dispatch._sha(generation)}.json")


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


def _read(index, ref, *, historical_claim=None):
    return _read_original(_file(index, ref, historical_claim=historical_claim), ref)


def _read_original(path, ref):
    raw = historical_evidence._private_body(path)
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
        if grant["facts"].get("plugin_data") != str(private_storage.state_home().parent):
            raise TaskGraphError(DENIED)
    digest = dispatch._sha(grant["commitment"])
    credential = None
    if managed:
        # 兼容读取只认原有私有首签。
        if grant["facts"]["identity"]["agent_ref"] != ref:
            raise TaskGraphError(DENIED)
        credential = managed_delivery.issuer(path.with_suffix(".issued"), grant)
    elif ref["host"] == "codex" and (grant["facts"]["thread"] is not None
                                    or grant["facts"]["identity"]["source"]["source_sha256"]):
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


def claim_source(index, target, claim, task, installed, *, issued=None):
    """只用池内原领取、准备证明及原授权确定来源。跨代只读历史证明，不导入旧包。"""
    if task.get("native_creation_host") != installed or packaged_host() != installed:
        raise TaskGraphError(DENIED)
    if installed is None:
        return {"source_root": str(PACKAGE), "source_sha256": None, "plugin_version": None}
    if os.environ.get("AGENT_WORKFLOW_PLUGIN_ROOT") != str(PACKAGE):
        raise TaskGraphError(DENIED)
    preparation = historical_evidence.read_writer_preparation(index, claim)
    if installed == "codex":
        body = historical_evidence._private_body(historical_evidence._codex_worker_receipt(index, target))
        if not body or not historical_evidence.codex_ack_required(claim):
            raise TaskGraphError(DENIED)
        seal = records.decode(body)
        root, sha = seal["source"]["root"], dispatch._sha(seal["source"]["manifest_sha256"])
    elif preparation is not None:
        launch = preparation["launch"]
        root, sha = launch["package"], dispatch._sha(launch["sources_sha256"])
    else:
        package, sha = historical_evidence.read_claude_source(index, claim, task["role"])
        root = str(package)
    if preparation is not None:
        launch = preparation["launch"]
        if (launch["host"], launch["role"], launch["package"], launch["sources_sha256"]) != (
                installed, task["role"], root, sha):
            raise TaskGraphError(DENIED)
    historical = source_identity.historical(PACKAGE, root, installed, sha)
    if installed == "codex":
        from plugins.source_pack import codex_worker_source

        source = historical or codex_worker_source(PACKAGE)
        if (not source or source["manifest_sha256"] != sha or type(seal.get("schema_version")) is not int
                or seal != {"schema_version": 1, "claim": claim, "role": task["role"], "source": source}):
            raise TaskGraphError(DENIED)
    original = ({"source_root": root, "source_sha256": sha, "plugin_version": historical["version"]}
                if historical else source_identity.reader(PACKAGE))
    if issued is not None and original != issued:
        raise TaskGraphError(DENIED)
    return original


def _pack_ref(root, identity, pack, *, expected):
    """验证历史任务包的原始位置和字节，不创建或补写旧签发记录。"""
    body = (json.dumps(pack, ensure_ascii=False, indent=2) + "\n").encode()
    sha = records.digest(body)
    key = records.digest(_encoded([identity, sha]))
    name = f"bound-task-{key}.json"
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


def _accepted(grant, proof, credential):
    receipt = {"facts": grant["facts"], "commitment": grant["commitment"], "accepted": proof}
    return managed_delivery.seal(receipt, credential) if "authorization" in grant else receipt
