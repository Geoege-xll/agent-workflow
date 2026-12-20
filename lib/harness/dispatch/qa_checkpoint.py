"""从 PM 已核验的 Full 原件和只读恢复行定位当前独立验收的缺项。"""

from __future__ import annotations

import json
from pathlib import Path
import re

from lib.harness.dispatch import pool_storage
from lib.harness.qa import batches, foundation
from lib.harness.task_graph import cli, records
from lib.harness.task_graph.model import TaskGraphError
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


def batch_progress(root, snap, qa, *, pending, observation=None):
    """Writer 交接与恢复视图共享建议；既有验收必须按当前原件重验后才去重。"""
    progress = {}
    children = batches.reviewers(snap.source, qa)
    if qa["state"] == "QA_PASSED":
        return progress
    reviews = []
    for task in [qa, *children]:
        item = {"task_id": task["id"], "agent_ref": task.get("agent_ref")}
        # 一个独立节点只展示当前一轮。旧版综合节点可保留多个不同范围的签收记录。
        history = task.get("qa_batch_receipts", [])
        if task is not qa:
            history = [] if task.get("qa_batch") else history[-1:]
        for receipt in history:
            valid = batches.current(snap.source, task, receipt, root=root, record_path=Path(snap.descriptor["path"]))
            reviews.append({**item, "writer_ids": receipt["checkpoint"]["writer_ids"], "handoff": receipt["handoff"],
                            "status": "passed" if valid else "recheck_required"})
        if task.get("qa_batch"):
            row = {**item, "state": task["state"], "writer_ids": task["qa_batch"]["writer_ids"],
                   "status": "failed" if task["state"] == "FAILED" else "pending"}
            if observation:
                row.update(_pending(task, observation(snap, task)))
                # 冻结仅确定范围。首领必须再核对容量；返工仍受原身份和交付检查约束。
                if not task.get("withdrawal") and not task.get("agent_retired"):
                    if row["phase"] in {"pending", "admission"} and not task.get("agent_ref"):
                        row.update(_step("qa_dispatch_pending", "check_qa_admission", "independent_qa"))
                    elif row["phase"] == "blocked" and batches.rework_frozen(task) and task.get("agent_ref"):
                        row.update(_step("qa_dispatch_pending", "inspect_original_reviewer", "independent_qa"))
            reviews.append(row)
    if reviews:
        progress["batch_reviews"] = reviews
    if (qa["state"] in {"DECLARED", "READY", "FAILED"} or qa.get("qa_batch")) and not qa.get("withdrawal"):
        choices = batches.candidates(snap.source, qa, reviews, root=root)
        # 只剩一个可直接交综合验收的组时沿用原入口。已有组仍待核验、失败或过期时，
        # 即使所有 Writer 均已就绪，也要让最后一个独立组立即可派。
        if choices and (pending or len(choices) > 1 or any(row["status"] != "passed" for row in reviews)):
            progress["batch_candidates"] = choices
            progress["next_action"] = "provide_exact_batch_scope"
    return progress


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
    reviewers = [(snap, task) for snap, task in rows if task["task_type"] == "qa" and "qa_batch_parent" not in task]
    selected = len(reviewers) == 1 and foundation.is_full_reviewer(reviewers[0][1])
    kind = "request"
    if selected:
        snap, qa = reviewers[0]
        # 最终验收已由恢复读取器核实。历史 Foundation 的工作树可能早已变化，
        # 不应在展示已结算请求时重新挑出第一阶段，漏掉真正交付的功能 Writer。
        if qa["state"] == "QA_PASSED" and (snap.historical_catalog or observation(snap, qa)["phase"] == "accepted"):
            reviewed = foundation.request_writers(snap.source, qa, builtin_catalog=snap.historical_catalog)
            checkpoint = {"kind": "request", "writer_ids": [w["id"] for w in reviewed]}
        else:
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
    result.update(batch_progress(root, snap, qa, pending=bool(pending), observation=observation))
    row = observation(snap, qa)
    if qa["state"] == "QA_PASSED":
        # accepted 只来自批次读取器重验当前请求的独立回执。历史状态、PM 测试、
        # 独立阶段通过以及同一图里其他请求的凭证都不能作为当前请求的终态。
        if row["phase"] == "accepted" and not pending:
            from lib.harness.dispatch.document_projection import pending as pending_documents
            missing = pending_documents(root, snap.source, qa)
            if missing:
                return {**result, **_step("documents_pending", "record_qa_projection", "qa_projection"),
                        "pending_documents": sorted(missing), "evidence": row["evidence"]}
            return {**result, **_step("qa_passed", "inspect_acceptance"), "evidence": row["evidence"]}
        return {**result, **_step("qa_receipt_invalid", "verify_settlement", "current_request_qa_receipt")}
    if result.get("batch_candidates"):
        phase = "writers_pending" if pending else "batch_ready"
        return {**result, **_step(phase, result["next_action"], "qa_scope_ref", *(["writer_verification"] if pending else []))}
    if qa["state"] == "FAILED":
        return {**result, **_step("qa_failed", "inspect_original_reviewer", "rework_and_rereview")}
    if qa.get("withdrawal") or qa.get("agent_retired") or qa["state"] in {"BLOCKED", "WITHDRAWN"}:
        return {**result, **_step("qa_unavailable", "inspect_original_reviewer", "original_reviewer")}
    if row.get("active"):
        return {**result, **_pending(qa, row)}
    if pending:
        return {**result, **_step("writers_pending", "inspect_pending_writers", "writer_verification")}
    if any(review["status"] != "passed" and review["task_id"] != qa["id"]
           for review in result.get("batch_reviews", [])):
        return {**result, **_step("qa_blocked", "inspect_original_reviewer", "current_batch_reviews")}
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
    if checkpoint["phase"] in {"writers_pending", "reviewer_required"} and not checkpoint.get("batch_candidates"):
        # 两端均保留暂停、撤回的占用。仍有其他可推进的 Writer 或批次时不能一并静默。
        writers = checkpoint["writers"]
        if any(item["state"] in {"BLOCKED", "STOP_REQUESTED", "WITHDRAWN"} for item in writers) and all(
                item["phase"] == "build_verified" or item["state"] in {"BLOCKED", "STOP_REQUESTED", "WITHDRAWN"}
                for item in writers):
            return False
    return (checkpoint["state"] in {"QA", "RUNNING", "FAILED", "QA_PASSED"}
            or any(writer["state"] in {"RUNNING", "BUILD_VERIFIED", "QA_SCOPE_READY", "QA"}
                   for writer in checkpoint["writers"]))


_BLOCKERS = {
    "documents_pending": ("独立 QA 已通过，请核验并登记尚未回填的原文档。",
                          "Independent QA passed. Verify and record the pending document updates."),
    "writers_pending": ("实施交付尚未核实，独立 QA 暂时无法完成。",
                        "Independent QA is waiting for verified implementation results."),
    "binding_pending": ("审核人尚未完成绑定，独立 QA 暂时无法开始。",
                        "Independent QA is waiting for the reviewer binding."),
    "task_read_pending": ("审核任务包尚未签收，独立 QA 暂时无法完成。",
                          "Independent QA is blocked because the reviewer has not accepted the task package."),
    "qa_scope_required": ("审核范围尚未确定，独立 QA 暂时无法开始。",
                          "Independent QA is waiting for the exact review scope."),
    "qa_dispatch_pending": ("审核任务尚未交给审核人，独立 QA 暂时无法完成。",
                            "Independent QA is waiting for the reviewer handoff."),
    "qa_receipt_pending": ("尚未核实独立 QA 的结果和验收凭据。",
                           "The independent QA result and acceptance evidence are still unverified."),
    "qa_receipt_invalid": ("原验收凭据无法证明当前版本已通过独立 QA。",
                           "The earlier QA receipt does not establish acceptance of the current version."),
    "qa_failed": ("独立 QA 未通过，仍需处理审核意见并复核。",
                  "Independent QA failed and the findings still need correction and review."),
}


def _digest(value):
    return records.digest(json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii"))


def claude_pending(checkpoint):
    """仅在原领取仍待首绑时静默。其他批次的可派范围、待核实结果和异常仍须提醒。"""
    if not needs_reminder(checkpoint):
        return False
    reviews = [row for row in checkpoint.get("batch_reviews", []) if row["status"] != "passed"]
    if checkpoint.get("batch_candidates") or any(
            row["status"] != "pending" or row.get("phase") != "binding_pending" for row in reviews):
        return True
    writers = checkpoint["writers"]
    if checkpoint["phase"] == "binding_pending":
        return any(row["phase"] not in {"binding_pending", "build_verified"} for row in writers)
    if checkpoint["phase"] == "qa_blocked" and checkpoint.get("missing") == ["current_batch_reviews"]:
        return not reviews or any(row["phase"] != "build_verified" for row in writers)
    if checkpoint["phase"] in {"writers_pending", "reviewer_required"} and writers:
        return not all(row["phase"] == "binding_pending" for row in writers)
    return True


def codex_pending(checkpoint):
    """保留未验收占用，只有暂停或撤回的前置任务未完成时不要求 PM 续行。"""
    return needs_reminder(checkpoint) and not checkpoint.get("blocker_reported")


def request_name(request):
    """限制在提示和报告行中可直显的请求名，避免把路径、摘要或参数带给用户。"""
    if re.fullmatch(r"[\w][\w-]{0,47}", request) and not re.fullmatch(r"[0-9a-fA-F-]{16,}", request):
        return request
    return None


def _report_lines(checkpoint, entries, number):
    request = checkpoint["request_id"]
    # 请求 ID 可含任意标点、路径或长摘要。只有简短名称可出现在用户答复中，
    # 其他请求使用本 PM 登记顺序号。单请求查询也从完整登记计算，避免与 Stop 错位。
    if request_name(request):
        zh, en = f"请求「{request}」", f"Request “{request}”"
    else:
        names = sorted({member["request"] for entry in entries.values() for member in entry["members"].values()})
        ordinal = names.index(request) + 1
        zh, en = f"第 {ordinal} 项请求", f"Request {ordinal}"
    if number > 1:
        zh, en = f"{zh}（第 {number} 次更新）", f"{en} (update {number})"
    if checkpoint.get("batch_candidates"):
        reason, detail = ("独立 QA 尚未完成，已有可并行核验的候选批次。",
                          "Independent QA is incomplete. Check eligible batches for parallel review.")
    else:
        reason, detail = _BLOCKERS.get(checkpoint["phase"], (
            "独立 QA 尚未完成，仍需核对审核前提。", "Independent QA is waiting for the review prerequisites."))
    return f"{zh}，{reason}", f"{en} — {detail}"


def _report_state(root, scope, snapshots, checkpoint, executions):
    """复用当前阶段选出的审核人和 Writer，按各自原件核对实际采用的批准与来源。"""
    selected = {(row["record"], row["task_id"]) for row in [checkpoint, *checkpoint["writers"]]}
    # 与正式审查合同一样忽略下游反向边和调度建议。提醒还必须保留原领取、绑定、
    # 交付、修订和执行状态，不能直接拿验收范围指纹替代。只处理锁内已核验的快照。
    scheduling = {"blocks", "handoff_assessment"}
    if checkpoint["kind"] == "request":
        scheduling.add("semantic_locks")
    facts = {}
    for snap in snapshots:
        path = snap.descriptor["path"]
        tasks = {}
        gates = set()
        for task in snap.tasks:
            key = (path, task["id"])
            if key in selected:
                contract = {k: v for k, v in task.items() if k not in scheduling}
                contract["gates"] = sorted(task["gates"])
                gates.update(task["gates"])
                tasks[task["id"]] = [contract, executions.get(key)]
        if tasks:
            # 已批准但尚无来源的门保留为 null，首次补入来源和撤回批准都可区分。
            sources = snap.source.get("solution_approval_sources", {})
            approvals = {gate: sources.get(gate) for gate in gates & snap.approved_gates}
            integration = snap.source.get("worktree_integrations", {}).get(checkpoint["request_id"])
            facts[path] = {"tasks": tasks, "approvals": approvals, "integration": integration,
                           "requirements": snap.source.get("requirements_fingerprint")}
            # 验收原件不变也可能连续出现不同的未审内容。只重取已冻结的物理文件，
            # 包括删除和可执行位；不能按 owned_paths 扫描整个业务目录。
            if checkpoint["phase"] == "qa_receipt_invalid" and not integration:
                reviewer = tasks.get(checkpoint["task_id"])
                if reviewer and "qa_scope_ref" in reviewer[0]:
                    paths = foundation._frozen_scope_paths(reviewer[0]["qa_scope_ref"])
                    facts[path]["current"] = {p: foundation._scoped_content(root, p) for p in paths}
            if any(task.get("surface_kind") in {"production_ui", "design_ui"} for task, _ in tasks.values()):
                facts[path]["ui_contract"] = snap.source.get("ui_contract")
    # 原件摘要、任务数组顺序和由 Writer 行派生的待办列表不代表审核输入发生改变。
    status = {k: v for k, v in checkpoint.items() if k not in {"sha256", "pending_writer_ids"}}
    status["writers"] = sorted(checkpoint["writers"], key=lambda row: (row["record"], row["task_id"]))
    return _digest([scope, status, facts])


def _scope(root, index_file, checkpoint):
    return _digest([str(root), pool_storage.node_identity(root), index_file.parent.name, checkpoint["request_id"]])


def stop_state(root, index_file, snapshots, checkpoint, executions):
    scope = _scope(root, index_file, checkpoint)
    return scope, _report_state(root, scope, snapshots, checkpoint, executions)


def codex_report(root, index_file, entries, snapshots, checkpoint, executions, *, answer=None, identity=None):
    """持原 PM 槽和原件锁投影报告行。仅当 Stop 观察到完整报告行时记录去重依据。"""
    pending = codex_pending(checkpoint)
    if not pending and (answer is None or checkpoint["phase"] == "unresolved"):
        return
    scope, state = identity or (stop_state(root, index_file, snapshots, checkpoint, executions)
                                if pending else (_scope(root, index_file, checkpoint), None))
    file = index_file.with_name(f"codex-qa-report-{scope}.json")
    raw = pool_storage.read_private_bytes(file)
    previous = records.decode(raw) if raw is not None else None
    if raw is not None and (not isinstance(previous, dict) or set(previous) != {"state", "number"}
                            or type(previous["number"]) is not int or not 0 < previous["number"] < 2**63
                            or not isinstance(previous["state"], str)
                            or not re.fullmatch(r"[a-f0-9]{64}", previous["state"])):
        raise TaskGraphError("invalid Codex reminder state")
    reported = previous is not None and previous["state"] == state
    if previous and not reported and answer is not None:
        # 同一阻断消失后可能原样再现。保留原报告序号，但不能让旧报告覆盖重开的工作。
        # 仅 Stop 可使旧状态失效，查询不写入，也不把本次提示计为新报告。
        inactive = _digest(["inactive", scope, previous["number"]])
        if previous["state"] != inactive:
            pool_storage.save_json(file, {**previous, "state": inactive})
    if not pending:
        return
    # 重新进入相同阶段也可能已换版。给新阻断使用下一次更新编号，旧行原样重放
    # 不能压下新证据。只读查询、普通摘要、发出提示都不消费这个编号。
    number = previous["number"] + int(not reported) if previous else 1
    zh, en = _report_lines(checkpoint, entries, number)
    matched = answer is not None and any(f"\n{line}\n" in answer for line in (zh, en))
    checkpoint.update(blocker_report=zh, blocker_report_en=en, blocker_reported=reported or matched)
    if not reported and matched:
        # 这里只证明本 PM 在 Stop 时给出了当前阻断说明。既不保留正文，也不写入
        # 正式汇报、验收或任务原件，不能用它认定用户已收件或核销占用。
        pool_storage.save_json(file, {"state": state, "number": number})
