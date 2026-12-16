"""普通 Full 的中间检查点。批次只缩小本轮受审范围，不改变请求闭包和最终验收条件。"""

from __future__ import annotations

import copy
import subprocess

from lib.harness.task_graph.model import TaskGraphError


def selection(graph, qa, requested):
    """由同请求 Writer 推导完整前置闭包。外部依赖只能随实际使用者进入本轮。"""
    from lib.harness.qa import foundation

    if (not foundation.is_ordinary_reviewer(qa)
            or qa["request_id"] in graph.get("worktree_integrations", {})
            or not isinstance(requested, list) or not requested
            or any(not isinstance(key, str) for key in requested)
            or len(requested) != len(set(requested))):
        raise TaskGraphError("batch_writer_ids requires distinct Writers in an ordinary Full request")
    indexed = {item["id"]: item for item in graph["tasks"]}
    members = {key for key, item in indexed.items() if item["task_type"] == "writer"
               and item["request_id"] == qa["request_id"] and item["workflow_level"] == "Full"}
    if not set(requested) <= members:
        raise TaskGraphError("batch_writer_ids must belong to this request")
    needed = set().union(*(foundation.closure(graph, key) for key in requested))
    if qa["id"] in needed:
        raise TaskGraphError("a QA batch cannot depend on its own Reviewer")
    return {"kind": "batch", "writer_ids": sorted(key for key in needed if indexed[key]["task_type"] == "writer")}


def validate(graph, qa, handoff):
    """任务包只公开检查点，历史回执留在原图，禁止交接包自带验收授权。"""
    from lib.harness.qa import foundation

    if (handoff or not foundation.is_ordinary_reviewer(qa)
            or not isinstance(graph.get("worktree_integrations", {}), dict)
            or qa["request_id"] in graph.get("worktree_integrations", {})):
        raise TaskGraphError("QA batches belong only to ordinary Full originals")
    if "qa_batch" in qa:
        batch = qa["qa_batch"]
        if (not isinstance(batch, dict) or set(batch) != {"kind", "writer_ids"}
                or batch["kind"] not in ("batch", "request") or "qa_scope_ref" not in qa
                or qa.get("request_receipt") or qa["state"] == "QA_PASSED"):
            raise TaskGraphError("invalid frozen QA batch")
        ids = batch["writer_ids"]
        if (not isinstance(ids, list) or any(not isinstance(key, str) for key in ids)
                or not ids or ids != sorted(set(ids))):
            raise TaskGraphError("invalid frozen QA batch Writers")
        local = [item["id"] for item in graph["tasks"]
                 if item["request_id"] == qa["request_id"] and item["id"] in ids]
        if selection(graph, qa, local)["writer_ids"] != ids:
            raise TaskGraphError("frozen QA batch must contain its complete Writer dependencies")
    if "qa_batch_receipts" not in qa:
        return
    history = qa["qa_batch_receipts"]
    if not isinstance(history, list) or not history or not qa.get("agent_ref"):
        raise TaskGraphError("batch receipts require the original Reviewer")
    previous = 0
    for row in history:
        if (not isinstance(row, dict) or set(row) != foundation.SHA_FIELDS | {"identity", "checkpoint", "scope_fingerprint"}
                or not isinstance(row["identity"], dict) or row["identity"].get("agent_ref") != qa["agent_ref"]
                or row["identity"].get("task_id") != qa["id"] or row["identity"].get("request_id") != qa["request_id"]
                or row["identity"].get("stage") != "batch" or not foundation._sha(row["scope_fingerprint"])
                or not isinstance(row["identity"].get("pm_id"), str)
                or not isinstance(row["checkpoint"], dict) or set(row["checkpoint"]) != {"writer_ids", "kind"}
                or row["checkpoint"]["kind"] not in ("batch", "request")
                or not isinstance(row["checkpoint"]["writer_ids"], list) or not row["checkpoint"]["writer_ids"]
                or any(not isinstance(key, str) for key in row["checkpoint"]["writer_ids"])
                or type(row["identity"].get("qa_review_revision")) is not int
                or row["identity"]["qa_review_revision"] <= previous):
            raise TaskGraphError("invalid QA batch receipt or Reviewer revision")
        previous = row["identity"]["qa_review_revision"]
        for field in foundation.SHA_FIELDS:
            foundation._reference(row[field])


def reviewed_writers(graph, qa, *, builtin_catalog=None):
    from lib.harness.qa import foundation

    if "qa_batch" not in qa:
        return foundation.request_writers(graph, qa, builtin_catalog=builtin_catalog)
    ids = set(qa["qa_batch"]["writer_ids"])
    return sorted((item for item in graph["tasks"] if item["id"] in ids), key=lambda item: item["id"])


def preserve_review(graph, request):
    """完整审查已冻结后追加工作，保留原包字节；该次 PASS 只能作为批次。"""
    from lib.harness.qa import foundation

    for qa in graph["tasks"]:
        if (qa["request_id"] == request and foundation.is_ordinary_reviewer(qa)
                and qa.get("qa_scope_fingerprint") and "qa_batch" not in qa
                and qa["state"] in {"RUNNING", "QA", "DECLARED", "READY"}):
            qa["qa_batch"] = foundation.checkpoint(graph, qa)


def current(graph, qa, receipt, *, root, record_path):
    """对照当前权威恢复当时的受审投影，轮次与文件范围只从受保护的原包读取。"""
    from lib.harness.dispatch import qa_settlement, task_pool, writer_to_qa
    from lib.harness.qa import foundation
    from lib.harness.task_graph import cli, records

    identity = receipt["identity"]
    proof = {key: receipt[key] for key in foundation.SHA_FIELDS}
    try:
        pm_id = identity["pm_id"]
        index = task_pool._project_pool(root) / records.digest(pm_id.encode()) / "index.json"
        seal = qa_settlement._read_seal(index, identity)
        if (seal["verdict"] != "PASS" or seal["proof"] != proof
                or seal["scope_fingerprint"] != receipt["scope_fingerprint"]):
            return False
        pack, handoff = qa_settlement._evidence(proof, root, record_path)
        prior = pack["task"]
        candidate = copy.deepcopy(graph)
        reviewer = next(item for item in candidate["tasks"] if item["id"] == qa["id"])
        for field in ("request_receipt", "qa_projection", "qa_projection_baselines"):
            reviewer.pop(field, None)
        for field in ("qa_scope_ref", "qa_scope_fingerprint", "qa_review_revision", "state", "qa_projection_baselines"):
            if field in prior:
                reviewer[field] = prior[field]
        reviewer["qa_batch"] = receipt["checkpoint"]
        target = {"request_id": qa["request_id"], "task_id": qa["id"], "record": str(record_path)}
        if (identity != qa_settlement._identity(root, pm_id, target, reviewer, "batch")
                or not qa_settlement._native_pass(seal, target, root, pm_id, reviewer)
                or handoff["audit_result"] != "PASS" or pack["qa_checkpoint"] != receipt["checkpoint"]
                or not cli._execute("qa-ready", {**candidate, "request_id": qa["request_id"]}, root=root)["qa_ready"]):
            return False
        actual = cli.export_task_pack(candidate, qa["id"], root=root, require_current_qa=True, record_path=record_path)
        if actual != pack:
            return False
        writer_to_qa.verify_batch_writers(root, record_path, pm_id, reviewer, prior["qa_scope_ref"],
                                          reviewed_writers(graph, reviewer))
        return True
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError):
        return False


def candidates(graph, qa, reviewed, *, root):
    """只提示有实际自查交付的组。候选不授予领取、冻结或验收权限。"""
    from lib.harness.dispatch.writer_to_qa import BUILD_PREFIX
    from lib.harness.qa import foundation
    from lib.harness.task_graph.writer_prerequisites import writer_blockers

    if (not foundation.is_ordinary_reviewer(qa) or qa.get("qa_batch")
            or qa["request_id"] in graph.get("worktree_integrations", {})
            or set(qa["gates"]) - set(graph.get("approved_gates", []))):
        return []
    passed = {key for row in reviewed if row["status"] == "passed" for key in row["writer_ids"]}
    eligible = {task["id"] for task in graph["tasks"] if task["task_type"] == "writer"
                and task["state"] == "BUILD_VERIFIED" and task.get("agent_ref") and task.get("claim_basis_sha256")
                and any(value.startswith(BUILD_PREFIX) for value in task["acceptance_evidence"])
                and not writer_blockers(graph, task, root, review_request=qa["request_id"])}
    results = []
    for task in graph["tasks"]:
        if task["request_id"] == qa["request_id"] and task["id"] in eligible - passed:
            checkpoint = selection(graph, qa, [task["id"]])
            if set(checkpoint["writer_ids"]) <= eligible:
                results.append({"batch_writer_ids": [task["id"]], "writer_ids": checkpoint["writer_ids"]})
    return results
