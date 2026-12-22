"""普通 Full 的中间检查点。批次只缩小本轮受审范围，不改变请求闭包和最终验收条件。"""

from __future__ import annotations

import copy
import subprocess

from lib.harness.task_graph.model import TaskGraphError


def reviewers(graph, parent):
    """批次是原图的只读任务。综合 QA 保留原 ID，由反向引用定位独立批次。"""
    return [task for task in graph.get("tasks", []) if task.get("qa_batch_parent") == parent["id"]]


def completed(task):
    return bool(task.get("qa_batch_parent") and task["state"] == "DECLARED"
                and task.get("qa_batch_receipts") and "qa_batch" not in task)


def require_current(graph, parent, root, record_path, pm_id):
    """综合交接和签回均回读同一 PM 每批最后的原生结果，过期结论须原批复验。"""
    results = []
    frozen = parent.get("qa_batch")
    for task in reviewers(graph, parent):
        # 追加工作把已签收的综合包降为批次。新组没有进入旧包，不能让旧组等它；
        # 旧包原先引用的前置批次仍须有效。真正的综合验收始终检查所有子节点。
        checkpoint = task.get("qa_batch") or task["qa_batch_receipts"][-1]["checkpoint"]
        if frozen and not set(checkpoint["writer_ids"]).intersection(frozen["writer_ids"]):
            continue
        if (not completed(task) or task["qa_batch_receipts"][-1]["identity"]["pm_id"] != pm_id
                or not current(graph, task, task["qa_batch_receipts"][-1], root=root, record_path=record_path)):
            raise TaskGraphError(f"batch requires current independent QA: {task['id']}")
        results.append(task["qa_batch_receipts"][-1])
    return results


def _identity(parent, checkpoint):
    from lib.harness.qa.foundation import _json_digest
    return "qa-batch-" + _json_digest([parent["request_id"], parent["id"], checkpoint])[:32]


def failed_parent_scope(parent):
    """失败父批保留原闭包，只让原有子批先行复审。冻结前仍须核实私有 FAIL 和返工。"""
    if (parent.get("state") == "FAILED" and parent.get("qa_failed_pack_fingerprint")
            and parent.get("agent_ref") and not parent.get("agent_retired") and not parent.get("qa_batch_parent")):
        return set(parent.get("qa_batch", {}).get("writer_ids", []))
    return set()


def reviewer_for(graph, parent, checkpoint, *, root, record_path):
    """复用同闭包原领取。新批次从综合 QA 继承只读合同和门禁，绝不继承身份或结果。"""
    from lib.harness.dispatch.continuation import new_responsibility_alias
    from lib.harness.task_graph.task_intent import RECORD_FIELDS, handoff_task

    key = _identity(parent, checkpoint)
    wanted = set(checkpoint["writer_ids"])
    children = reviewers(graph, parent)
    failed = failed_parent_scope(parent)
    if wanted & failed:
        # 父批曾引用的子批可能与它完全同范围。先恢复原子批，只有其最新回执
        # 有效后才可复审父批。禁止借父批失败拆分、合并、扩展或新建相交的子批。
        child = next((item for item in children if item["id"] == key and item.get("qa_batch_receipts")), None)
        if (not wanted <= failed or any(item is not child and wanted.intersection(
                item.get("qa_batch", {}).get("writer_ids", [])) for item in children)):
            raise TaskGraphError("overlapping QA batches require completion of the original review")
        if child:
            receipt = child["qa_batch_receipts"][-1]
            if not completed(child) or not current(graph, child, receipt, root=root, record_path=record_path):
                return child
            if wanted != failed:
                return None
        if wanted == failed:
            return parent
        raise TaskGraphError("overlapping QA batches require an existing independent Reviewer")

    existing = None
    for task in [parent, *children]:
        frozen = task.get("qa_batch")
        if frozen and wanted.intersection(frozen["writer_ids"]) and frozen != checkpoint:
            raise TaskGraphError("overlapping QA batches require completion of the original review")
        if task is not parent and task["id"] == key or task is parent and frozen == checkpoint:
            existing = task
        if not frozen and task.get("qa_batch_receipts"):
            # 同一独立节点只能复用最后一轮。旧 PASS 不能覆盖更新的失效、返工或 FAIL。
            history = task["qa_batch_receipts"]
            for receipt in reversed(history if task is parent else history[-1:]):
                if wanted <= set(receipt["checkpoint"]["writer_ids"]) and current(
                        graph, task, receipt, root=root, record_path=record_path):
                    return None
    if parent.get("qa_scope_ref") and not parent.get("qa_batch") and parent["state"] in {"QA", "RUNNING"}:
        raise TaskGraphError("cannot add a batch during final review")
    if existing:
        return existing
    if any(task["id"] == key for task in graph["tasks"]):
        raise TaskGraphError("QA batch task identity is already occupied")
    # 分批前置由 selection 取真实闭包，综合节点的后续依赖和锁不会被挂到批次上。
    omitted = RECORD_FIELDS | {"agent_ref", "agent_retired", "handoff_assessment", "request_receipt",
                               "qa_scope_ref", "qa_scope_fingerprint", "qa_review_revision",
                               "qa_projection", "qa_projection_baselines"}
    task = {k: copy.deepcopy(v) for k, v in handoff_task(parent).items() if k not in omitted}
    alias = new_responsibility_alias(parent["module"], "xy-qa")
    suffix = key.removeprefix("qa")
    if len(alias + suffix) > 128:
        alias = new_responsibility_alias(parent["module"], "xy-qa", digest_chars=16)
    task.update(id=key, agent_alias=alias + suffix, qa_batch_parent=parent["id"],
                state="DECLARED", depends_on=[], blocks=[], owned_paths=[], semantic_locks=[])
    return task


def validate_reviewer(graph, task):
    """公开图即使被手改，批次也不能充当综合 QA、依赖节点或切换受审闭包。"""
    from lib.harness.qa.foundation import is_ordinary_reviewer
    parent = next((item for item in graph["tasks"] if item["id"] == task["qa_batch_parent"]), None)
    checkpoint = task.get("qa_batch")
    if completed(task):
        checkpoint = task["qa_batch_receipts"][-1]["checkpoint"]
    if (not parent or not is_ordinary_reviewer(parent) or "qa_batch_parent" in parent
            or parent["request_id"] != task["request_id"] or parent["module"] != task["module"]
            or task.get("role") != "xy-qa" or parent.get("role") != "xy-qa"
            or task["gates"] != parent["gates"] or task.get("audit_surfaces") != parent.get("audit_surfaces")
            or task["owned_paths"] or task["blocks"] or task["depends_on"] or task["semantic_locks"]
            or task["state"] in {"QA_PASSED", "BUILD_VERIFIED", "QA_SCOPE_READY"}
            or {"request_receipt", "qa_projection", "qa_projection_baselines"} & task.keys()
            or not checkpoint or checkpoint["kind"] != "batch" or task["id"] != _identity(parent, checkpoint)
            or any(row["checkpoint"] != checkpoint for row in task.get("qa_batch_receipts", []))):
        raise TaskGraphError("independent batch requires its original request Reviewer and exact frozen checkpoint")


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
    if any(indexed[key]["task_type"] == "qa" and indexed[key]["request_id"] == qa["request_id"] for key in needed):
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
        if "qa_batch_parent" in qa:
            validate_reviewer(graph, qa)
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
    if "qa_batch_parent" in qa:
        validate_reviewer(graph, qa)


def reviewed_writers(graph, qa, *, builtin_catalog=None):
    from lib.harness.qa import foundation

    if completed(qa):
        ids = set(qa["qa_batch_receipts"][-1]["checkpoint"]["writer_ids"])
    elif "qa_batch" not in qa:
        return foundation.request_writers(graph, qa, builtin_catalog=builtin_catalog)
    else:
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
    from lib.harness.dispatch import qa_settlement, historical_evidence, writer_to_qa
    from lib.harness.qa import foundation
    from lib.harness.task_graph import cli, records

    identity = receipt["identity"]
    proof = {key: receipt[key] for key in foundation.SHA_FIELDS}
    try:
        pm_id = identity["pm_id"]
        index = historical_evidence._project_pool(root) / records.digest(pm_id.encode()) / "index.json"
        seal = qa_settlement._read_seal(index, identity)
        if (seal["verdict"] != "PASS" or seal["proof"] != proof
                or seal["scope_fingerprint"] != receipt["scope_fingerprint"]):
            return False
        pack, handoff = qa_settlement._evidence(proof, root, record_path)
        prior = pack["task"]
        candidate = copy.deepcopy(graph)
        reviewer = next(item for item in candidate["tasks"] if item["id"] == qa["id"])
        for field in ("request_receipt", "qa_projection", "qa_projection_baselines", "agent_retired"):
            reviewer.pop(field, None)
        for field in ("qa_scope_ref", "qa_scope_fingerprint", "qa_review_revision", "state", "qa_projection_baselines"):
            if field in prior:
                reviewer[field] = prior[field]
        reviewer["qa_batch"] = receipt["checkpoint"]
        target = {"request_id": qa["request_id"], "task_id": qa["id"], "record": str(record_path)}
        if (identity != qa_settlement._identity(root, pm_id, target, reviewer, "batch")
                or not qa_settlement._native_pass(seal, target, root, pm_id, reviewer)
                or handoff["audit_result"] != "PASS" or pack["qa_checkpoint"] != receipt["checkpoint"]
                or not cli._execute("qa-ready", {**candidate, "request_id": qa["request_id"]},
                                    root=root, reviewer_id=qa["id"])["qa_ready"]):
            return False
        actual = cli.export_task_pack(candidate, qa["id"], root=root, require_current_qa=True, record_path=record_path)
        if actual != pack:
            return False
        writer_to_qa.verify_batch_writers(root, record_path, pm_id, reviewer, prior["qa_scope_ref"],
                                          reviewed_writers(graph, reviewer))
        return True
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError):
        return False


def rework_frozen(task):
    """重冻后到原审核人续办前仍保留 FAILED；新指纹只用于调度去重，不证明验收。"""
    return bool(task["state"] == "FAILED" and task.get("qa_result_scope")
                and task.get("qa_scope_fingerprint") and task["qa_scope_fingerprint"] != task["qa_result_scope"])


def candidates(graph, qa, reviewed, *, root):
    """只提示有实际自查交付的组。候选不授予领取、冻结或验收权限。"""
    from lib.harness.dispatch.qa_settlement import has_reworked_writer
    from lib.harness.dispatch.writer_to_qa import BUILD_PREFIX
    from lib.harness.qa import foundation
    from lib.harness.task_graph.writer_prerequisites import writer_blockers

    final = qa.get("qa_scope_ref") and not qa.get("qa_batch")
    if (not foundation.is_ordinary_reviewer(qa) or qa.get("qa_batch_parent")
            or final and qa.get("state") != "FAILED"
            or qa["request_id"] in graph.get("worktree_integrations", {})
            or set(qa["gates"]) - set(graph.get("approved_gates", []))):
        return []
    passed = {key for row in reviewed if row["status"] == "passed" for key in row["writer_ids"]}
    frozen = set(qa.get("qa_batch", {}).get("writer_ids", []))
    failed = failed_parent_scope(qa)
    children = reviewers(graph, qa)
    busy = {key for item in children for key in item.get("qa_batch", {}).get("writer_ids", [])}
    eligible = {task["id"] for task in graph["tasks"] if task["task_type"] == "writer"
                and task["state"] == "BUILD_VERIFIED" and task.get("agent_ref") and task.get("claim_basis_sha256")
                and any(value.startswith(BUILD_PREFIX) for value in task["acceptance_evidence"])
                and not writer_blockers(graph, task, root, review_request=qa["request_id"])}
    local = {task["id"] for task in graph["tasks"] if task["request_id"] == qa["request_id"]}
    results = []
    # FAIL 保留冻结闭包和原审核人，不能把返工后的 Writer 当新组分出去。
    # 仅在原失败回执对应的修订已交付后提示原组复验，冻结时仍要验证私有封存。
    for child in children:
        if (child["state"] != "FAILED" or rework_frozen(child) or not child.get("agent_ref") or child.get("agent_retired")
                or child.get("withdrawal") or not child.get("qa_failed_pack_fingerprint")):
            continue
        ids = set(child["qa_batch"]["writer_ids"])
        if (ids <= eligible and (ids.isdisjoint(frozen) or ids <= failed)
                and has_reworked_writer(graph, child)):
            results.append({"batch_writer_ids": sorted(local & ids), "writer_ids": sorted(ids)})
    # 过期的整组必须按原闭包复审，不能与后来就绪的下游合并成另一个身份。
    for row in reviewed:
        if row["status"] != "recheck_required" or row["task_id"] == qa["id"]:
            continue
        ids = set(row["writer_ids"])
        if ids <= eligible - busy and (ids.isdisjoint(frozen) or ids <= failed):
            results.append({"batch_writer_ids": sorted(local & ids), "writer_ids": sorted(ids)})
        busy.update(ids)
    if final:
        return results
    # 只有原子批复验可以进入失败父批的冻结区域。即使其余子批已通过，
    # 真正的父批复审仍须等待与它相交的每一组，并以原闭包整体重新提交。
    if failed and not rework_frozen(qa) and failed <= eligible - busy and has_reworked_writer(graph, qa):
        results.append({"batch_writer_ids": sorted(local & failed), "writer_ids": sorted(failed)})
    busy.update(frozen)

    # 从每个就绪的本地 Writer 出发合并相交闭包。一个新 Writer 可能同时依赖
    # 两个已有组，应把两组一起合并，不能只保留第一个匹配或按任务数组顺序抢占。
    groups = []
    available = eligible - busy
    for key in sorted((local & available) - passed):
        ids = set(selection(graph, qa, [key])["writer_ids"])
        if not ids <= available:
            continue
        selectors = {key}
        remaining = []
        for previous, closure in groups:
            if ids.isdisjoint(closure):
                remaining.append((previous, closure))
            else:
                selectors.update(previous)
                ids.update(closure)
        groups = [*remaining, (selectors, ids)]
    results.extend({"batch_writer_ids": sorted(keys), "writer_ids": sorted(ids)} for keys, ids in groups)
    return sorted(results, key=lambda row: row["batch_writer_ids"])
