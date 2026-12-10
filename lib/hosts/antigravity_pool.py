"""AGY 父会话使用已登记原件完成原生任务交接及验证回写。"""

from pathlib import Path
import re
import subprocess

from lib.harness.dispatch import admission_cli as dispatch
from lib.harness.task_graph import shared_solution_records as solutions
from lib.harness.task_graph import records
from lib.harness.dispatch import task_pool
from lib.harness.dispatch.continuation import active
from lib.harness.settlement.closeout import evidence_path, verify_evidence
from lib.hosts import antigravity_dispatch as native, antigravity_progress as progress
from lib.hosts.antigravity_dispatch import (
    AntigravityDispatch, dispatch_marker, initial_prompt, parent_id, publish_reference, validate_child_id,
)
from lib.hosts.antigravity_handoff import ANTIGRAVITY_HANDOFF
from lib.hosts.dispatch_contract import AGY_NATIVE_HANDOFF_PROMPT, AGY_TASK_PACK_REFERENCE
from lib.hosts.handoff import validated_scratch_slot
from lib.harness.task_graph.model import TaskGraphError


def handoff(root: Path, pm_id: str, receipt: dict) -> dict:
    """Publish and return the initial Prompt for the exact registered AGY claim."""
    parent = parent_id(pm_id)
    target = dispatch.claim_target(receipt)
    path = target["record"]
    with task_pool.registered_task_reader(root, pm_id, target) as read:
        snap, task = read()
        if snap.descriptor["path"] != path:
            raise TaskGraphError("AGY handoff requires the original registered claim locator")
        claim = task.get("antigravity_claim")
        if (task["state"] not in {"RUNNING", "QA"} or "agent_ref" in task
                or task.get("agent_retired") or not claim or claim["parent"] != parent
                or task.get("claim_basis_sha256") != receipt["previous_sha256"]
                or task.get("claim_prior_state") != receipt["prior_state"]):
            raise TaskGraphError("AGY handoff requires the current PM's unbound claim")
        marker = dispatch_marker(root, target, task["claim_basis_sha256"], claim)
        if receipt.get("dispatch_marker") != marker:
            raise TaskGraphError("AGY handoff requires the original dispatch marker")
        uses_reference = claim.get("prompt_format") == AGY_TASK_PACK_REFERENCE
        if uses_reference:
            workspace = dispatch.execution_root(snap.source, task, root)
            prompt = publish_reference(root, workspace, target, snap.source, task, marker)
        else:
            prompt = initial_prompt(root, target, marker)
        if records.digest(records.read_record(Path(path))) != snap.descriptor["sha256"]:
            raise TaskGraphError("record changed during AGY handoff")
        result = {"target": target, "role": task["role"], "prompt": prompt,
                  "sha256": snap.descriptor["sha256"]}
        if uses_reference:
            result["native_prompt"] = AGY_NATIVE_HANDOFF_PROMPT
        return result


def _verified_writer_receipt(root: Path, original: Path, parent: str, task: dict, source: str, evidence: str) -> str:
    if _native_writer_result(root, original, parent, task, source, legacy=not evidence.startswith("@")) is None:
        # Preserve the attestation contract for Writers started by an older candidate.
        return evidence
    path = Path(evidence[1:]) if evidence.startswith("@") else Path()
    slot = ANTIGRAVITY_HANDOFF.current_base(root) / validated_scratch_slot(task["request_id"])
    if not path.is_relative_to(slot) or ".." in path.parts:
        raise TaskGraphError("Writer completion requires @<verification.json> in its request scratch")
    body = records.read_record(path)
    receipt = records.decode(body)
    identity = {key: task.get(key) for key in ("request_id", "agent_ref", "claim_basis_sha256", "task_revision")}
    identity.update(schema_version=1, task_id=task["id"])
    if (not isinstance(receipt, dict) or set(receipt) != identity.keys() | {"summary", "verification"}
            or type(receipt.get("schema_version")) is not int
            or type(receipt.get("task_revision")) is not type(task.get("task_revision"))
            or any(receipt.get(key) != value for key, value in identity.items())):
        raise TaskGraphError("verification receipt differs from the original Writer claim or revision")
    summary = task_pool.checked_text(receipt["summary"], "accepted verification summary", 1024)
    commands = task.get("verification_commands", [])
    verification = receipt["verification"]
    if not isinstance(verification, list) or len(verification) != len(commands):
        raise TaskGraphError("Writer verification must cover every current command exactly once")
    for command, observed in zip(commands, verification):
        structured = isinstance(command, dict)
        expected_fields = {"command", "exit_code", "evidence"} | ({"expected"} if structured else set())
        if (not isinstance(observed, dict) or set(observed) != expected_fields
                or observed.get("command") != (command["run"] if structured else command)
                or type(observed.get("exit_code")) is not int
                or (observed["expected"] != command["expected"] if structured else observed["exit_code"] != 0)):
            raise TaskGraphError("Writer verification command or outcome differs from the current plan")
        log = evidence_path(observed["evidence"])
        if not log.is_relative_to(slot) or records.same_record(log, path) or records.same_record(log, original):
            raise TaskGraphError("Writer verification requires an independent log in its request scratch")
        verify_evidence(observed["evidence"])
    return f"{summary} | Verification: {path} SHA-256 {records.digest(body)}"


def _native_inbox_result(root, original, parent, task, source, *, legacy=False, current_review=False):
    from lib.delivery.writer_native_receipts import NativeResultPending

    agent = task["agent_ref"]["agent_id"]
    starts = [(brain, message[1]) for brain in native._brain_roots()
              if (message := native.first_native_message(brain / agent)) and message[0] == parent
              and native.bound_start_project(message[1]) in (".", str(root))]
    if not starts and legacy:
        return None
    if not starts:
        raise NativeResultPending("await the bound child's native startup transcript")
    if len(starts) != 1:
        raise TaskGraphError("completion requires its unique bound-start native transcript")
    inbox = re.fullmatch(rf"native-inbox:{agent}/(0|[1-9][0-9]{{0,9}})", source)
    if inbox is None:
        raise TaskGraphError("completion requires the current native result from this bound child")
    brain, startup = starts[0]
    trace, step_index = brain / parent / native._FULL_LOG, int(inbox[1])
    result = progress.writer_result(
        trace, step_index,
        lambda stream, size: native.writer_creation_anchor(stream, size, root, original, brain, parent, task, startup),
    )
    if result is None:
        raise NativeResultPending("AGY native receipt is unverified: require its unique native creation and a complete "
                                  "creation-to-result interval for this claim; retain the current task until evidence changes")
    if result[0] != agent or not progress._matches_result_scope(result[1], task):
        raise TaskGraphError("completion requires the current native result from this bound child")
    if current_review:
        steps = progress._full_trace(trace)
        if not steps or not any(step["step_index"] == step_index and progress._worker_message(step) == result for step in steps):
            raise NativeResultPending("await a current native Inbox snapshot containing the Review result")
        for step in steps:
            if step["step_index"] <= step_index:
                continue
            newer = progress._worker_message(step)
            if progress._user_input(step) or newer and newer[0] == agent and newer != result:
                raise TaskGraphError("the AGY Review Inbox result has been superseded; recheck current native evidence")
    return result[1]


def _native_writer_result(root, original, parent, task, source, *, legacy=False):
    result = _native_inbox_result(root, original, parent, task, source, legacy=legacy)
    if result is not None and result.partition("\n")[0].rstrip() != "## Build-verify":
        raise TaskGraphError("Writer completion requires the current native result from this bound child")
    return result


def qa_completion(root, original, pm_id, task, source, expected):
    from lib.delivery.qa_native_receipts import handoff_marker, require_marker
    from lib.delivery.writer_native_receipts import NativeResultPending

    parent = parent_id(pm_id)
    validate_child_id(parent, task["agent_ref"]["agent_id"])
    if task.get("antigravity_claim", {}).get("parent") != parent:
        raise TaskGraphError("QA completion requires this AGY PM's original bound child")
    if not source:
        raise NativeResultPending("await this AGY Reviewer's exact native Inbox result")
    result = _native_inbox_result(root, original, parent, task, source, current_review=True)
    require_marker(handoff_marker(result), expected)
    return {"source": source, "event_sha256": records.digest(result.encode("utf-8"))}


def writer_completion(root, original, pm_id, task, source, verification_sha):
    """The shared path always requires current native Inbox and verification bytes."""
    from lib.delivery.writer_native_receipts import verification_marker

    parent = parent_id(pm_id)
    child = task["agent_ref"]["agent_id"]
    validate_child_id(parent, child)
    if task.get("antigravity_claim", {}).get("parent") != parent or not source:
        raise TaskGraphError("await this AGY Writer's exact native Inbox result")
    result = _native_writer_result(root, original, parent, task, source)
    if verification_marker(result) != verification_sha:
        raise TaskGraphError("AGY Inbox result does not identify this Writer verification receipt")
    return {"source": source, "event_sha256": records.digest(result.encode("utf-8"))}


def complete_writer(root: Path, pm_id: str, target: dict, expected: str, agent_id: str, *,
                    revision: int | None, verification_exit_code: int, source: str, evidence: str) -> dict:
    """Commit the PM's explicitly accepted Writer verification via the original update and CAS."""
    from lib.harness.task_graph.cli import export_current_task_pack, publish_task_update

    parent = parent_id(pm_id)
    validate_child_id(parent, agent_id)
    if verification_exit_code != 0:
        raise TaskGraphError("Writer completion requires successful verification")
    source = task_pool.checked_text(source, "native result reference", 1024)
    evidence = task_pool.checked_text(evidence, "accepted verification evidence", 4096)
    reference = {"host": "antigravity", "agent_id": agent_id}
    with task_pool.registered_task_reader(root, pm_id, target, recover=True) as read:
        snap, task = read(expected)
        path = Path(snap.descriptor["path"])
        if (task["task_type"] != "writer" or task["state"] != "RUNNING" or task.get("agent_retired")
                or task.get("withdrawal") or task.get("agent_ref") != reference
                or task.get("antigravity_claim", {}).get("parent") != parent):
            raise TaskGraphError("completion requires this PM's current running native-bound Writer")
        if task.get("task_revision") != revision or (revision is not None and not task.get("revision_ack")):
            raise TaskGraphError("completion requires the current acknowledged task revision")
        export_current_task_pack(snap.source, task["id"], root=root)
        if task.get("solution_decisions") and not solutions.filter_ready(path, [task], [task["id"]]):
            raise TaskGraphError("completion requires current shared solution approvals")
        evidence = _verified_writer_receipt(root, path, parent, task, source, evidence)
        operation = {"set": {"state": "BUILD_VERIFIED"},
                     "append": {"acceptance_evidence": [f"{evidence} | Native result: {source}"]}}
        if revision is not None:
            operation["revision_result"] = {"revision": revision, "agent_ref": reference, "source": source}
        body = records.read_record(path)
        updated = publish_task_update(path, root, snap.source, body, expected,
                                      {"tasks": {task["id"]: operation}}, pool_operation=True)
        current, task = read(updated["sha256"])
        if not updated["updated"] or task["state"] != "BUILD_VERIFIED" or active(task) or task.get("agent_ref") != reference:
            raise TaskGraphError("could not read back Writer completion; inspect the registered original")
        return {"status": "completed", "target": target, "sha256": current.descriptor["sha256"],
                "agent_ref": reference, "state": task["state"], "active": False}


def advance(root: Path, pm_id: str, record: str, request_id: str, *, bind_task_id: str | None,
            agent_id: str | None, task_id: str | None, expected: str | None,
            capacity: dict | None, register: bool, title: str | None) -> dict:
    """绑定已有原生结果，和／或为同一原件的指定下一项领取并生成可直接派发的 Prompt。"""
    policy = AntigravityDispatch(pm_id)
    policy.check_pool_claim()
    if (bind_task_id is None) != (agent_id is None) or (not bind_task_id and not task_id):
        raise TaskGraphError("supply a task to claim or both --bind-task-id and its native --agent-id")
    if task_id and (expected is None or capacity is None):
        raise TaskGraphError("claiming a task requires --expect-sha256 and all three fresh capacity flags")
    if not task_id and (expected is not None or capacity is not None):
        raise TaskGraphError("binding alone takes no claim fingerprint or capacity flags")
    if title is not None and not register or register and (not task_id or bind_task_id):
        raise TaskGraphError("--register and its optional --title apply only to the initial claim")
    if task_id and task_id == bind_task_id:
        raise TaskGraphError("the next task must differ from the task being bound")

    scope = {"record": record, "request_id": request_id}
    result = {}
    if bind_task_id:
        before, bound = task_pool.bind_registered_claim(
            root, pm_id, {**scope, "task_id": bind_task_id}, {"host": "antigravity", "agent_id": agent_id},
            policy=policy,
        )
        result["bound"] = bound
        if not task_id:
            return result
        # 先保存已经证实的原生身份。只把调用者核过的绑定前 SHA 推进到本次绑定结果；
        # 并行修订或上次已成功但回包丢失，都不授权自动接受陌生版本并继续领取。
        if before != expected:
            return {**result, "error": "record fingerprint changed before binding; review it before the next claim"}
        expected = bound["sha256"]

    target = {**scope, "task_id": task_id}
    try:
        if register:
            task_pool.register(root, pm_id, record, expected, title, dispatch_target=target, policy=policy)
        receipt = task_pool.operate(root, pm_id, "claim", capacity, target=target, expected=expected, policy=policy)
        result["claim"] = receipt
        result["handoff"] = handoff(root, pm_id, receipt)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        # 每次写入独立持久化。错误输出给出已知成功的步骤；若某次发布结果未知，PM
        # 还能按原件和池内回执恢复。失败不撤销绑定或占用，也不尝试创建或释放实例。
        result["error"] = str(exc)
    return result
