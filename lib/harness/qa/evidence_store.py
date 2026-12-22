"""按原 PM 和请求封存运行引用。只读查询不执行命令，也不作验收判定。"""

from contextlib import nullcontext
import os
from pathlib import Path
import re

from lib.harness.dispatch import legacy_index, historical_evidence
from lib.harness.settlement.closeout import closeout_host, evidence_path, verify_evidence
from lib.harness.settlement.result import _evidence
from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError
from lib.hosts.handoff import validated_scratch_slot


ARTIFACT_DIR = "AWF_VERIFICATION_ARTIFACT_DIR"
_LEAF = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}")
_RUN = re.compile(r"verification-run-[0-9a-f]{32}\.json")


def validate_names(names):
    """产物只接受有限个独立叶名。大小写不敏感的卷上也不能重复选择一个文件。"""
    if (len(names) > 32 or any(not _LEAF.fullmatch(name) for name in names)
            or len({name.casefold() for name in names}) != len(names)):
        raise TaskGraphError("verification artifacts require distinct simple file names")


def capture(root, directory, node, names, *, lock_deadline):
    """只接收本次命令在新目录生成的普通文件。整批产物共用取锁期限，超时不发布。"""
    from lib.harness.dispatch.private_storage import node_identity

    # 保留已打开的目录身份，拒绝命令换目录、链接和特殊节点。沿用原件流式复制和
    # 双端摘要复核，产物不经过 JSON 读取器，也不解释其内容。
    if directory.is_symlink() or node_identity(directory) != node:
        raise TaskGraphError("verification artifact directory changed")
    refs = []
    for name in names:
        path = directory / name
        sha = records.file_digest(directory.parent, path.relative_to(directory.parent).as_posix())
        historical_evidence.preserve_original(root, path, sha, lock_deadline=lock_deadline)
        refs.append({"path": str(path), "sha256": sha})
    if node_identity(directory) != node:
        raise TaskGraphError("verification artifact directory changed during capture")
    return refs


def _prefix(request):
    return "verification-" + validated_scratch_slot(request) + "-"


def seal(root, pm_id, request, ref):
    """沿用 PM 私有签发槽。所有原件保全成功后才发布唯一引用，失败不产生可用记录。"""
    with legacy_index.delivery_index(root, pm_id, shared=False) as (index, current):
        if not any(member["request"] == request for entry in current["records"].values()
                   for member in entry["members"].values()):
            raise TaskGraphError("verification run requires the original registered request")
        historical_evidence._save(index.with_name(_prefix(request) + ref["sha256"] + ".json"), ref)


def _retained(root, ref):
    path = evidence_path(ref)
    stored = records.record_path(path, root=root)
    if stored == path:
        raise TaskGraphError("verification requires the durable registered original")
    return str(stored)


def read_capture(root, pm_id, request, ref, *, checkpoint=nullcontext):
    """复核已封存的原始字节。允许查看失败或过期的执行，是否可复用另由当前任务判定。"""
    with checkpoint("evidence"):
        path = evidence_path(ref)
        if path.parent.name != validated_scratch_slot(request) or not _RUN.fullmatch(path.name):
            raise TaskGraphError("verification run requires its original request locator")
        slot = historical_evidence._project_pool(root) / records.digest(pm_id.encode())
        body = historical_evidence._private_body(slot / (_prefix(request) + ref["sha256"] + ".json"))
        if body is None:
            # 旧回执仅按原摘要复核，不修改历史任务，也不把它们登记为本次尝试。
            body = historical_evidence._private_body(slot / ("verification-run-" + ref["sha256"] + ".json"))
        if body is None or records.decode(body) != ref:
            raise TaskGraphError("verification run is missing its original capture receipt")
        _retained(root, ref)
        data = records.decode(_evidence(ref, records.read_record, "original verification run"))
        owner = data["snapshot"]["identity"]
        if (data["schema_version"] != 1 or owner["project"] != str(root)
                or owner["pm_id"] != pm_id or owner["request_id"] != request):
            raise TaskGraphError("verification run belongs to another project, PM, request or schema")
    with checkpoint("log"):
        result = data["result"]
        output = result["output"]
        if evidence_path(output) != path.with_suffix(".log"):
            raise TaskGraphError("verification run log differs from its original capture")
        try:
            _retained(root, output)
            verify_evidence(output)
            artifacts = result.get("artifacts", [])
            validate_names([evidence_path(item).name for item in artifacts])
            for item in artifacts:
                if evidence_path(item).parent != path.with_suffix(".artifacts"):
                    raise TaskGraphError("verification artifact belongs to another run")
                _retained(root, item)
                verify_evidence(item)
        except (OSError, ValueError) as exc:
            raise TaskGraphError("verification log or artifact fingerprint could not be rechecked") from exc
    return data


def view(root, pm_id, request, *, task_id=None, sha=None, installed=None):
    """按请求列出历史尝试。指定运行摘要时才展开原始路径和持久文件位置。"""
    closeout_host(pm_id, installed)
    prefix = _prefix(request)
    if sha is not None and not re.fullmatch("[0-9a-f]{64}", sha):
        raise TaskGraphError("expected an exact verification run SHA-256")
    # 在原 PM 的共享锁下只取本请求已原子发布的签发引用。大文件复核不占用派发锁。
    with legacy_index.delivery_index(root, pm_id, shared=True) as (index, _):
        names = [prefix + sha + ".json"] if sha else [
            name for name in os.listdir(index.parent) if name.startswith(prefix)]
        refs = []
        for name in names:
            body = historical_evidence._private_body(index.with_name(name))
            if body is None:
                raise TaskGraphError("verification capture is unavailable for this request")
            ref = records.decode(body)
            evidence_path(ref)
            if name != prefix + ref["sha256"] + ".json":
                raise TaskGraphError("verification capture identity changed")
            refs.append(ref)
    attempts = []
    for ref in refs:
        data = read_capture(root, pm_id, request, ref)
        owner = data["snapshot"]["identity"]
        if task_id is not None and task_id != owner["task_id"]:
            continue
        result = data["result"]
        artifacts = result.get("artifacts", [])
        row = {"task_id": owner["task_id"], "task_revision": owner["task_revision"],
               "captured_at": data["captured_at"], "evidence_sha256": ref["sha256"],
               "status": "stale" if data["review"] is not None else result["status"],
               "exit_code": result["exit_code"], "artifact_count": len(artifacts)}
        if sha:
            row.update(evidence=ref, output=result["output"], artifacts=artifacts,
                       retained={item["path"]: _retained(root, item)
                                 for item in (ref, result["output"], *artifacts)})
        attempts.append(row)
    if not attempts:
        raise TaskGraphError("no sealed verification captures for this selection")
    attempts.sort(key=lambda row: (row["captured_at"], row["evidence_sha256"]))
    return {"status": "observed", "request_id": request, "attempts": attempts}
