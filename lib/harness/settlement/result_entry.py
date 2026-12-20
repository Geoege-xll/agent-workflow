"""Settle a registered read-only or evidence result under its original PM."""

import json
from pathlib import Path
import subprocess

from lib.harness.dispatch import admission_cli as dispatch, task_delivery, task_pool
from lib.harness.dispatch.continuation import active
from lib.harness.settlement.closeout import closeout_host, evidence_path
from lib.harness.settlement.result import SETTLEMENT_PREFIX, validate_result
from lib.harness.task_graph import cli, records, task_intent
from lib.harness.task_graph.model import TaskGraphError


# 登记时的 scratch 文件可能仍是领取前的版本。恢复和提交都由池解析当前原件，
# 不让调用方按定位路径另算摘要，也不暴露持久存储的物理位置。
RECORD_GUIDANCE = (
    "target.record is a registered locator only. record_sha256 comes from the pool's current original. "
    "Never hash the locator file, look for private storage or inspect plugin source to settle."
)


def _locate(root, entries, request_id, task_id, record):
    # 只用索引中的成员关系定位，随后只读这一份原件。不同 Light 原件可以重名，
    # 歧义时要求原有逻辑定位，不能猜最近记录或扫描其他任务的文件。
    matches = [path for path, entry in entries.items()
               if entry["members"].get(task_id, {}).get("request") == request_id
               and (record is None or path == record)]
    if not matches:
        raise TaskGraphError("no matching task registered under this project, PM, request and task ID")
    if len(matches) != 1:
        raise TaskGraphError("ambiguous task ID: supply --record with the registered logical locator")
    path = matches[0]
    target = {"record": path, "request_id": request_id, "task_id": task_id}
    task_pool._verify_persisted_entry(root, path, entries[path])
    snap = task_pool._snapshot(root, path, validate_ready=False)
    task_pool._check_binding(entries[path], snap)
    return target, snap, task_pool._selected_task(snap, target)


def _path(value):
    if not isinstance(value, str) or not Path(value).is_absolute() or str(Path(value)) != value or ".." in Path(value).parts:
        raise TaskGraphError("supply a canonical absolute evidence path")
    return Path(value)


def _pack(task, target, receipt, path, sha):
    if receipt is not None:
        if path is not None or sha is not None:
            raise TaskGraphError("use either --export-receipt or --task-pack and --task-pack-sha256")
        exported = records.decode(records.read_record(_path(receipt)))
        if not isinstance(exported, dict) or exported.get("target") != target:
            raise TaskGraphError("export receipt requires this exact original, request and task")
        pack = exported.get("task_pack")
        path = str(evidence_path(pack))
        sha = pack["sha256"]
        if exported.get("sha256") != sha:
            raise TaskGraphError("export receipt pack fingerprints differ")
    if task.get("task_revision") is not None:
        acknowledged = task.get("revision_ack", {}).get("delivery_source")
        if not acknowledged or path is not None and path != acknowledged:
            raise TaskGraphError("current revision requires the exact pack acknowledged by the bound instance")
        path = acknowledged
    if sha is not None:
        dispatch._sha(sha)
    if path is None or sha is None:
        return None
    pack = {"path": path, "sha256": sha}
    if records.same_record(evidence_path(pack), Path(target["record"])):
        raise TaskGraphError("the accepted task pack must be independent of the registered original")
    return pack


def _proof(task, target, pack, completion, results, checks, retire):
    def reference(name):
        path = _path(name)
        if any(records.same_record(path, Path(item)) for item in (target["record"], pack["path"])):
            raise TaskGraphError("native result and logs must be independent of the record and task pack")
        return {"path": name, "sha256": records.digest(records.read_record(path))}

    verification = []
    for command, (code, log) in zip(task.get("verification_commands", []), checks, strict=True):
        exit_code = int(code)
        row = {"command": command, "exit_code": exit_code, "evidence": reference(log)}
        if isinstance(command, dict):
            from lib.harness.dispatch.writer_to_qa import EXPECTED_EXIT

            # 冻结了数字退出码时不能把其它失败解释成预期失败。文字预期仍由原 PM 对照原日志判断。
            numeric = EXPECTED_EXIT.fullmatch(command["expected"].strip())
            if numeric and int(numeric[1]) != exit_code:
                raise TaskGraphError("check exit differs from the frozen expected exit")
            row.update(command=command["run"], expected=command["expected"])
        verification.append(row)
    ref = task["agent_ref"]
    return {"schema_version": 1, "agent_ref": ref, "task_pack": pack,
            "completion": {"state": "completed", "agent_ref": ref, "task_pack_sha256": pack["sha256"],
                           "evidence": reference(completion)},
            "result": {"task_pack_sha256": pack["sha256"], "evidence": [reference(item) for item in results]},
            "verification": verification, "retire": retire}


def _submit_args(root, pm_id, target, proof, expected, confirmation, *, delivered):
    # 只返回分隔好的 argv。路径和原生 ID 可能含空格或 shell 字符，不能拼接或执行命令文本。
    args = ["settle-result", "--root", str(root), "--pm-id", pm_id, "--request-id", target["request_id"],
            "--task-id", target["task_id"], "--record", target["record"], "--expect-sha256", expected,
            "--agent-id", proof["agent_ref"]["agent_id"], "--completion", proof["completion"]["evidence"]["path"]]
    if not delivered:
        args.extend(["--task-pack", proof["task_pack"]["path"], "--task-pack-sha256", proof["task_pack"]["sha256"]])
    for item in proof["result"]["evidence"]:
        args.extend(["--result", item["path"]])
    for check in proof["verification"]:
        args.extend(["--check", str(check["exit_code"]), check["evidence"]["path"]])
    if proof["retire"]:
        args.append("--retire")
    return [*args, "--confirm-sha256", confirmation]


def reviewed_arguments(args, body):
    """只从原 PM 明确接受的预览提取固定字段，不执行或重新解析输入中的命令。"""
    try:
        preview = records.decode(body)
        target = preview["target"]
        if (len(body.encode()) > 4 * 1024 * 1024 or preview["status"] != "preview"
                or target["request_id"] != args.request_id or target["task_id"] != args.task_id):
            raise ValueError
        args.record = target["record"]
        args.agent_id = preview["agent_ref"]["agent_id"]
        args.expect_sha256 = dispatch._sha(preview["record_sha256"])
        args.confirm_sha256 = dispatch._sha(preview["confirm_sha256"])
        args.completion = str(evidence_path(preview["completion"]))
        args.result = [str(evidence_path(ref)) for ref in preview["results"]]
        args.check = [[str(row["exit_code"]), str(evidence_path(row["evidence"]))] for row in preview["verification"]]
        args.retire = preview["retire"]
        args.reviewed = preview
    except (ValueError, KeyError, TypeError, RecursionError):
        raise TaskGraphError("accept only an intact registered delivery preview for this request and task") from None


def _replay(payload, task):
    # 回执保存在既有 acceptance_evidence 中。仅观察已发表回执，不复写或把旧 CAS 当作新请求。
    receipts = [item for item in task["acceptance_evidence"] if item.startswith(SETTLEMENT_PREFIX)]
    if len(receipts) != 1:
        raise TaskGraphError("expected a unique original result receipt")
    proof = records.decode(receipts[0][len(SETTLEMENT_PREFIX):])
    validate_result(payload, task, proof, read=records.read_record, decode=records.decode)
    return proof


def settle(root, pm_id, request_id, task_id, *, record=None, agent_id=None, expected=None, receipt=None,
           task_pack=None, pack_sha=None, completion=None, results=(), checks=(), retire=False, confirm=None,
           installed=None, reviewed=None):
    """Preview one result, or publish after explicit PM review of the exact original and evidence.

    The returned submit_args are argv for task_pool_cli.py. Only a matching confirmation can write.
    Lookup without evidence recovers an already published result. A blocked result retains the last
    observed occupancy, or null when the original could not be established.
    """
    facts = {"active": None, "target": {"request_id": request_id, "task_id": task_id}}
    try:
        host, owner = closeout_host(pm_id, installed)
        with task_pool._index(root, pm_id, create=False, shared=confirm is None) as (index, data):
            target, snap, task = _locate(root, data["records"], request_id, task_id, record)
            sha = snap.descriptor["sha256"]
            ref = task.get("agent_ref")
            facts.update(target=target, state=task["state"], active=active(task), record_sha256=sha,
                         record_guidance=RECORD_GUIDANCE, agent_ref=ref, task_revision=task.get("task_revision"))
            if task["task_type"] not in {"read_only", "evidence"}:
                raise TaskGraphError("only read_only/evidence: use writer-to-qa or settle-qa-result for implementation")
            claim = task_pool._original_claim(data["records"], target, None, action="result settlement")
            if (not ref or ref["host"] != host or ref["agent_id"] == owner or task.get("withdrawal")
                    or task.get("native_creation_host", host) != host
                    or task.get("claim_basis_sha256") != claim["previous_sha256"]
                    or task.get("claim_prior_state") != claim["prior_state"]):
                raise TaskGraphError("requires this PM's original claim and distinct, bound, non-withdrawn child")
            if agent_id is not None and agent_id != ref["agent_id"]:
                raise TaskGraphError("--agent-id differs from the original bound child")
            if expected is not None and dispatch._sha(expected) != sha:
                raise TaskGraphError("record fingerprint mismatch: repeat the preview by request and task IDs "
                                     "without --expect-sha256 and review the current delivery")
            payload = cli.pack_snapshot(snap.source) if "task" in snap.source else snap.source
            if task["state"] == "RESULT_VERIFIED":
                if any(item is not None for item in (confirm, receipt, task_pack, pack_sha, completion)) or results or checks or retire:
                    raise TaskGraphError("already settled: recover with the registered request and task IDs only")
                proof = _replay(payload, task)
                return {**facts, "status": "replayed", "task_pack": proof["task_pack"], "next_action": "resume_dispatch"}
            if task["state"] != "RUNNING" or task.get("agent_retired"):
                raise TaskGraphError("requires the active RUNNING result task")
            task_intent.check_delivery(payload, task)
            delivered = task_delivery.accepted_pack(root, pm_id, index, data, target, task, installed, archive=confirm is not None)
            if delivered:
                if any(item is not None for item in (receipt, task_pack, pack_sha)):
                    raise TaskGraphError("task-read delivery is already pinned; omit all manual task pack options")
                task_pack, pack_sha = delivered["path"], delivered["sha256"]
            pack = _pack(task, target, receipt, task_pack, pack_sha)
            commands = task.get("verification_commands", [])
            if len(checks) > len(commands):
                raise TaskGraphError("extra --check: supply exactly one per declared command")
            missing = []
            if pack is None:
                missing.append("--export-receipt FILE or --task-pack PATH --task-pack-sha256 SHA")
            if completion is None:
                missing.append("--completion EVENT")
            if not results:
                missing.append("--result FILE")
            if len(checks) < len(commands):
                missing.append("--check EXIT LOG for each remaining command in order")
            if missing:
                if confirm is not None:
                    raise TaskGraphError("confirmation requires a complete preview: " + ", ".join(missing))
                return {**facts, "status": "waiting", "missing": missing, "remaining_commands": commands[len(checks):],
                        "next_action": "supply_current_delivery_and_evidence"}

            proof = _proof(task, target, pack, completion, results, checks, retire)
            if installed in {"codex", "claude"} and delivered:
                from lib.harness.dispatch import native_reuse
                prior = native_reuse.reservation(index, data, snap, task)
                if prior:
                    grant = task_delivery._read(index, ref)
                    workspace = Path(snap.descriptor["execution_roots"][task["id"]])
                    event = native_reuse.result_terminal(pm_id, workspace, ref, grant, proof["completion"]["evidence"])
                    if event["turn"] == prior["terminal"]["turn"]:
                        raise TaskGraphError("previous native turn cannot settle a new delivery")
            operation = {"settle": proof}
            if task.get("task_revision") is not None:
                operation["revision_result"] = {"revision": task["task_revision"], "agent_ref": ref, "source": results[0]}
            # 确认摘要覆盖完整操作、原件版本、实例及每份证据的原字节摘要。不持锁等待 PM，
            # 提交重新取证并比对同一摘要，最终仍通过原发布锁内的证据复核与 CAS。
            review = {"project": str(root), "pm_id": pm_id, "target": target, "record_sha256": sha,
                      "claim": claim, "operation": operation}
            digest = records.digest(json.dumps(review, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode())
            original = Path(target["record"])
            if confirm is None or reviewed is not None:
                validate_result(payload, task, proof, read=records.read_record, decode=records.decode)
                if records.digest(records.read_record(original, root=root)) != sha:
                    raise TaskGraphError("record changed during preview")
                preview = {**facts, "status": "preview", "task_pack": pack, "confirm_sha256": digest,
                        "completion_sha256": proof["completion"]["evidence"]["sha256"],
                        "result_sha256": [item["sha256"] for item in proof["result"]["evidence"]],
                        "verification": proof["verification"], "next_action": "verify_native_completion_and_result_then_submit",
                        "submission": "Original PM: verify the bound child's actual completion and current result "
                                      "against the accepted pack and evidence. On acceptance pass submit_args "
                                      "unchanged as separate arguments to the same lib/task_pool_cli.py helper.",
                        "submit_args": _submit_args(root, pm_id, target, proof, sha, digest, delivered=bool(delivered))}
                if delivered:
                    preview.update(completion=proof["completion"]["evidence"], results=proof["result"]["evidence"],
                                   retire=retire, submission="Original PM: review the actual completion and results, "
                                   "then use --accept-preview with this complete preview on stdin.")
                if confirm is None:
                    return preview
                if not delivered or reviewed != preview:
                    raise TaskGraphError("reviewed preview changed; inspect the current delivery and evidence again")
            if expected is None or agent_id is None or dispatch._sha(confirm) != digest:
                raise TaskGraphError("use the exact submit_args from a current PM-reviewed preview; evidence or inputs changed")
            body = records.read_record(original, root=root)
            updated = cli.publish_task_update(original, root, snap.source, body, expected,
                                             {"tasks": {task_id: operation}}, pool_operation=True)
            if not updated["updated"] or records.digest(records.read_record(original, root=root)) != updated["sha256"]:
                facts["active"] = None
                raise TaskGraphError("publication readback changed: recover by request and task ID")
            return {**facts, "status": "settled", "state": "RESULT_VERIFIED", "active": False, "task_pack": pack,
                    "record_sha256": updated["sha256"], "next_action": "resume_dispatch"}
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        return {**facts, "status": "blocked", "reason": str(exc), "next_action": "recheck_registered_result"}
