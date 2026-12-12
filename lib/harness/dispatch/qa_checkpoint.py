"""从 PM 已核验的 Full 原件和只读恢复行定位当前独立验收的缺项。"""

from __future__ import annotations

from pathlib import Path

from lib.harness.qa import foundation
from lib.harness.task_graph import cli, records
from lib.harness.task_graph.request_scope import request_scopes


def _step(phase, action, *missing):
    return {"phase": phase, "next_action": action, "missing": list(missing)}


def covers_supplements(root, rows, original, qa) -> bool:
    """在已通过当前回执核验后，核对同请求跨原件的 Writer 是否全部纳入原审查包。"""
    # current_request_receipt 会逐一重验原包中列出的补充证据。另一个原件若在验收后
    # 才登记、路径又不属于该次冻结差异，不能从相同 request_id 继承这次 PASS。
    external = {(snap.descriptor["path"], snap.descriptor["sha256"], task["id"])
                for snap, task in rows if snap is not original and task["task_type"] == "writer"}
    if not external:
        return True
    proof = qa["request_receipt"]["task_pack"]
    try:
        body = records.read_record(Path(proof["path"]), root=root)
        if records.digest(body) != proof["sha256"]:
            return False
        return external == {(item["record"]["path"], item["record"]["sha256"], item["task_id"])
                            for item in records.decode(body).get("qa_supplemental_writers", [])}
    except (OSError, ValueError):
        return False


def _pending(task, row):
    # 领取、绑定、取包和原生终态是四种不同事实。沿用恢复视图核对过的原领取和
    # 交付状态。即使已经取包，也只能提示核对原实例，不能推断已完成或允许重派。
    if row.get("phase") == "issued":
        return _step("binding_pending", "read_claim_receipt", "native_binding")
    if row.get("delivery_status") == "issued":
        return _step("task_read_pending", "read_bound_task", "task_read")
    if row.get("phase") in {"working", "bound"} and row["next_action"] == "inspect_bound_agent":
        if task["task_type"] == "qa":
            return _step("qa_receipt_pending", "verify_original_qa_result", "native_result", "qa_handoff")
        return _step("writer_verification_pending", "verify_original_writer_result",
                     "native_result", "writer_verification")
    return {key: row[key] for key in ("phase", "next_action", "missing")}


def _writer(snap, task, observation):
    row = {"record": snap.descriptor["path"], "request_id": task["request_id"],
           "task_id": task["id"], "state": task["state"]}
    if task.get("agent_ref"):
        row["agent_ref"] = task["agent_ref"]
    if task["state"] == "BUILD_VERIFIED" and not task.get("withdrawal"):
        return {**row, **_step("build_verified", "inspect_writer_verification")}
    return {**row, **_pending(task, observation(snap, task))}


def project(root: Path, request_id: str, rows, observation, *, uncertain: bool) -> dict | None:
    """按同一请求及其依赖闭包返回一个只读检查点，非实施请求返回 None。

    rows 来自持锁核验的请求快照。observation 复用当前 PM 的恢复判断，跨请求前置项
    也必须按其自身原件和领取身份核验。这里只给出下一步核对入口，不执行准入或结算。
    """
    writers = [(snap, task) for snap, task in rows
               if task["workflow_level"] == "Full" and task["task_type"] == "writer"
               and request_scopes(snap.source).get(request_id) != "prototype_only"]
    if not writers:
        return None
    reviewers = [(snap, task) for snap, task in rows if task["task_type"] == "qa"]
    selected = len(reviewers) == 1 and foundation.is_full_reviewer(reviewers[0][1])
    kind = "request"
    if selected:
        snap, qa = reviewers[0]
        checkpoint = foundation.checkpoint(snap.source, qa, root=root)
        kind = checkpoint["kind"]
        ids = set(checkpoint["writer_ids"])
        # 阶段检查点只审已选的前置任务。最终审查还要保留本请求其他登记原件中的
        # 补充 Writer，不能仅凭其同名任务 ID 或另一批次的 PASS 判定已覆盖。
        writers = [(snap, task) for task in snap.tasks if task["id"] in ids] + [
            (source, task) for source, task in writers if source is not snap and kind == "request"]
    else:
        snap, qa = writers[0][0], {}
    items = [_writer(source, task, observation) for source, task in writers]
    pending = [item["task_id"] for item in items if item["phase"] != "build_verified"]
    result = {"record": snap.descriptor["path"], "sha256": snap.descriptor["sha256"],
              "request_id": request_id, "task_id": qa.get("id"),
              "state": qa.get("state"), "kind": kind, "writers": items, "pending_writer_ids": pending}
    if qa.get("agent_ref"):
        result["agent_ref"] = qa["agent_ref"]
    if uncertain:
        return {**result, **_step("unresolved", "verify_registered_scope", "registered_scope")}
    if not selected:
        return {**result, **_step("reviewer_required", "verify_registered_scope", "unique_request_qa")}
    row = observation(snap, qa)
    if qa["state"] == "QA_PASSED":
        # accepted 只来自批次读取器重验当前请求的独立回执。历史状态、PM 测试、
        # 独立阶段通过以及同一图里其他请求的凭证都不能作为当前请求的终态。
        if row["phase"] == "accepted" and not pending:
            return {**result, **_step("qa_passed", "inspect_acceptance"), "evidence": row["evidence"]}
        return {**result, **_step("qa_receipt_invalid", "verify_settlement", "current_request_qa_receipt")}
    if qa["state"] == "FAILED":
        return {**result, **_step("qa_failed", "inspect_original_reviewer", "rework_and_rereview")}
    if qa.get("withdrawal") or qa.get("agent_retired") or qa["state"] in {"BLOCKED", "WITHDRAWN"}:
        return {**result, **_step("qa_unavailable", "inspect_original_reviewer", "original_reviewer")}
    if row.get("active"):
        return {**result, **_pending(qa, row)}
    if pending:
        return {**result, **_step("writers_pending", "inspect_pending_writers", "writer_verification")}
    ready = cli._execute("qa-ready", {**snap.source, "request_id": request_id}, root=root,
                         record_path=Path(snap.descriptor["path"]))
    if not ready["qa_ready"]:
        return {**result, **_step("qa_blocked", "await_current_checkpoint", "writer_or_integration_barrier")}
    if (foundation.is_ordinary_reviewer(qa) and request_id not in snap.source.get("worktree_integrations", {})
            and not (qa.get("qa_scope_ref") and qa.get("qa_scope_fingerprint"))):
        return {**result, **_step("qa_scope_required", "provide_exact_review_scope", "qa_scope_ref")}
    if row["phase"] in {"prepared", "preparation_stale"}:
        return {**result, **_pending(qa, row)}
    action = "inspect_original_reviewer" if qa.get("agent_ref") else "check_qa_admission"
    return {**result, **_step("qa_dispatch_pending", action, "independent_qa")}


def needs_reminder(checkpoint: dict) -> bool:
    """只提醒已有实施进展且尚待核验的 Full 任务，不因单纯声明、暂停或撤回续行。"""
    if checkpoint["phase"] in {"qa_passed", "qa_unavailable", "stopping", "unresolved"}:
        return False
    return (checkpoint["state"] in {"QA", "RUNNING", "FAILED", "QA_PASSED"}
            or any(writer["state"] in {"RUNNING", "BUILD_VERIFIED", "QA_SCOPE_READY", "QA"}
                   for writer in checkpoint["writers"]))
