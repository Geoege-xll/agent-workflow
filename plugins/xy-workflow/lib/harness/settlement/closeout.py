"""Project post-acceptance actions from existing authoritative task records."""

from pathlib import Path
import os
import re

from lib.harness.task_graph import records
from lib.harness.dispatch.continuation import HOSTS, validate_reference
from lib.harness.qa.foundation import current_request_receipt
from lib.harness.task_graph.request_scope import request_scopes
from lib.harness.task_graph.model import TaskGraphError, delivery_complete
from lib.harness.settlement.result import _evidence, _object


FIELD = "native_closeout"
CONFIRMATION = "confirmation"
CLAUDE_COMPLETION = "claude_completion"


def request_tasks(snapshots, request_id):
    return sorted(
        ((snap, task) for snap in snapshots for task in snap.tasks if task["request_id"] == request_id),
        key=lambda item: (item[0].descriptor["path"], item[1]["id"]),
    )


def full_qa_blocker(root, graph, qa, *, record_path=None):
    if qa["workflow_level"] != "Full" or not current_request_receipt(graph, qa, root=root, record_path=record_path):
        return "current_request_qa_receipt_required"
    # 原 QA 可先通过。收口和归档都须等冻结时选定的原文档完成有效投影。
    from lib.harness.dispatch.document_projection import pending
    if pending(root, graph, qa):
        return "required_plan_projection_pending"
    return None


def _work_blocker(rows):
    from lib.harness.qa.batches import completed
    if not rows:
        return "request_not_registered"
    if any(snap.external_occupancy for snap, _ in rows):
        return "record_occupancy_unresolved"
    if any(not completed(task) and not delivery_complete(task["task_type"], task["state"])
           and not (task["state"] == "WITHDRAWN" and not task.get("agent_ref")) for _, task in rows):
        return "request_contains_unaccepted_work"
    return None


def accepted(root, rows):
    blocked = _work_blocker(rows)
    if blocked:
        return blocked
    reviewers = [(snap, task) for snap, task in rows if task["task_type"] == "qa" and "qa_batch_parent" not in task]
    full = any(task["workflow_level"] == "Full" and task["task_type"] == "writer"
               and request_scopes(snap.source).get(task["request_id"]) != "prototype_only"
               for snap, task in rows)
    required = full or any(task.get("handoff_assessment", {}).get("independent_qa") == "required"
                           for _, task in rows)
    if required or reviewers:
        if len(reviewers) != 1:
            return "unique_request_qa_required"
        graph, qa = reviewers[0]
        if qa["state"] != "QA_PASSED" or not qa.get("agent_ref"):
            return "unique_request_qa_required"
        path = getattr(graph, "descriptor", {}).get("path")
        record_path = Path(path) if path else None
        if full or qa["workflow_level"] == "Full":
            return full_qa_blocker(root, graph.source, qa, record_path=record_path)
        if not current_request_receipt(graph.source, qa, root=root, record_path=record_path):
            return "current_request_qa_receipt_required"
    return None


def closeout_host(pm_id, installed=None):
    host, sep, native = pm_id.partition(":")
    if not sep or host not in HOSTS or installed is not None and host != installed:
        raise TaskGraphError("closeout requires the PM identity of the current native host")
    validate_reference({"host": host, "agent_id": native})
    return host, native


def evidence_path(item):
    if (not isinstance(item, dict) or set(item) != {"path", "sha256"}
            or not isinstance(item["path"], str) or not isinstance(item["sha256"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", item["sha256"])):
        raise TaskGraphError("evidence requires an exact path and lowercase byte SHA256")
    path = Path(item["path"])
    if not path.is_absolute() or str(path) != item["path"] or ".." in path.parts:
        raise TaskGraphError("evidence requires a canonical absolute path")
    return path


def verify_evidence(item):
    """交付物可为较大的二进制文件，复用原记录按物理路径流式计算的指纹。"""
    path = evidence_path(item)
    stored = records.record_path(path)
    anchor = Path(stored.anchor)
    if records.file_digest(anchor, stored.relative_to(anchor).as_posix()) != item["sha256"]:
        raise TaskGraphError("evidence fingerprint changed")
    return path


def relative_under(path, directory):
    """按祖先目录的物理身份判定归属，返回相对拼写供后续快照逐项核对。"""
    if path.parts[:len(directory.parts)] == directory.parts:
        return path.relative_to(directory)
    try:
        scope = directory.stat()
    except FileNotFoundError:
        return None
    # /var 和 /private/var 的层数不同。仅比对祖先身份，保留槽内的原相对名称，
    # 让下游快照继续拒绝链接；不能 resolve 整个叶路径后跳过槽内的链接检查。
    for ancestor in (path, *path.parents):
        try:
            if os.path.samestat(scope, ancestor.stat()):
                return path.relative_to(ancestor)
        except (FileNotFoundError, NotADirectoryError):
            continue
    return None


def _manifest_items(body):
    value = records.decode(body)
    if not isinstance(value, list) or not value or len(value) > 128:
        raise TaskGraphError("preservation requires a non-empty array of exact evidence references")
    return value


def preservation(path, rows):
    """仅检查 PM 指定的原字节证据；预览不复制产物，也不查询宿主。"""
    body = records.read_record(path)
    isolated = {Path(snap.descriptor["execution_roots"][task["id"]])
                for snap, task in rows if task.get("execution_workspace")}
    originals = {Path(snap.descriptor["path"]) for snap, _ in rows}
    for item in _manifest_items(body):
        proof = verify_evidence(item)
        if any(relative_under(proof, root) is not None for root in isolated):
            raise TaskGraphError("preserved evidence must be outside disposable execution worktrees")
        if any(records.same_record(proof, original) for original in originals):
            raise TaskGraphError("preservation cannot use the mutable original task record as evidence")
    return {"path": str(path), "sha256": records.digest(body)}


def preserve_manifest_items(root, original, previous, current):
    """仅在新增退役观察时保全清单引用。预览、历史查询和重放不重建丢失的原件。"""
    from lib.harness.dispatch.legacy_records import preserve_original
    from lib.hosts.handoff import project_scratch_base, validated_scratch_slot

    tasks = [current["task"]] if "task" in current else current["tasks"]
    pending = {}
    for task in tasks:
        key = task["id"]
        receipt = current.get(FIELD, {}).get(key)
        if not receipt or receipt == previous.get(FIELD, {}).get(key):
            continue
        # 只接受本次发布已经核实的终态观察，不递归复制任意 JSON 中的路径。
        proof = observations(receipt)[-1]["preservation"]
        body = records.read_record(evidence_path(proof), root=root)
        if records.digest(body) != proof["sha256"]:
            raise TaskGraphError("preservation receipt changed before retirement")
        slot = project_scratch_base(root) / validated_scratch_slot(task["request_id"])
        for item in _manifest_items(body):
            path = verify_evidence(item)
            if not path.is_relative_to(slot):
                # 外部证据继续使用原定位，不把其他请求或项目的材料纳入本次持久槽。
                continue
            if path.resolve() != path or records.same_record(path, original):
                raise TaskGraphError("preservation requires independent physical evidence")
            pending[path] = item["sha256"]
    # 所有清单项先核对，再走现有的摘要、物理节点和私有槽 CAS。失败不能发布退役。
    for path, sha in pending.items():
        preserve_original(root, path, sha)


def validate_metadata(payload, tasks):
    """终态记录属于原件运行元数据，不进入 Writer/Reviewer 的已审任务字段。"""
    receipts = payload.get(FIELD)
    if not isinstance(receipts, dict) or not receipts:
        raise TaskGraphError("native closeout metadata must contain original task receipts")
    indexed = {task.get("id"): task for task in tasks}
    for identifier, receipt in receipts.items():
        task = indexed.get(identifier)
        if task is None or task.get("agent_retired") is not True or not task.get("agent_ref"):
            raise TaskGraphError("native closeout metadata requires its exact retired original task")
        history = observations(receipt)
        for observation in history:
            terminal_shape(observation, task["agent_ref"])
        if any(not can_confirm(previous, current) for previous, current in zip(history, history[1:])):
            raise TaskGraphError("native confirmation must strengthen an earlier observation")


def observations(receipt):
    # 首次退役和后续可核实的终态确认均由原件的 native_closeout 记录；只追加，不覆盖。
    history = []
    while isinstance(receipt, dict) and CONFIRMATION in receipt:
        if len(history) == 2:
            raise TaskGraphError("native closeout has too many confirmation steps")
        history.append({key: value for key, value in receipt.items() if key != CONFIRMATION})
        receipt = receipt[CONFIRMATION]
    return (*history, receipt)


def can_confirm(previous, current):
    prior = previous.get("outcome")
    outcome = current.get("outcome")
    return (prior == "retired" and outcome in ("stopped", "closed", "completed")
            or prior == "completed" and outcome in ("stopped", "closed"))


def append_confirmation(previous, receipt):
    history = observations(previous)
    if not can_confirm(history[-1], receipt):
        raise TaskGraphError("native closeout metadata for this original task already exists")
    for observed in reversed(history):
        receipt = {**observed, CONFIRMATION: receipt}
    return receipt


def retired(snapshot, task, *, pm_id):
    receipt = snapshot.source.get(FIELD, {}).get(task["id"])
    if receipt is None:
        return False
    for observation in observations(receipt):
        if not terminal(observation, task["agent_ref"], observation["preservation"], pm_id=pm_id):
            return False
        _evidence(observation["preservation"], records.read_record, "preservation receipt")
    return True


def cleanup_blocker(root, rows, identity, *, automatic, completed_turn=None):
    blocked = accepted(root, rows)
    if blocked:
        return blocked
    return _native_blocker(rows, identity, automatic=automatic, completed_turn=completed_turn)


def parent_cursor_blocker(root, pm_id, index, rows, completed_turn):
    """仅供锁内判断相邻请求是否还需共享游标。不能用历史验收授权本请求收口。"""
    from lib.harness.qa import acceptance_snapshot

    if any(task["task_type"] == "qa" and "qa_batch_parent" not in task for _, task in rows):
        # 已退役图复核冻结的交付和独立验收。没有可验证快照时保留游标，
        # 不能拿今天的源码、文档或索引中的 settled 标记替代历史证据。
        blocked = _work_blocker(rows)
        if blocked or acceptance_snapshot.settled(root, pm_id, index, rows) is not True:
            return blocked or "historical_acceptance_unconfirmed"
    else:
        blocked = accepted(root, rows)
        if blocked:
            return blocked
    return _native_blocker(rows, closeout_host(pm_id), automatic=True, completed_turn=completed_turn)


def _native_blocker(rows, identity, *, automatic, completed_turn):
    instances = [(snap, task) for snap, task in rows if task.get("agent_ref")]
    references = {(task["agent_ref"]["host"], task["agent_ref"]["agent_id"]) for _, task in instances}
    if len(references) != len(instances) or identity in references:
        return "ambiguous_native_identity"
    if not automatic:
        # 现有手工预览由 PM 另外确认无活跃使用，沿用已登记退役观察及 --keep 合同。
        pm_id = ":".join(identity)
        return None if all(retired(snap, task, pm_id=pm_id) for snap, task in instances) else "native_retirement_unrecorded"
    # 自动清理没有额外的现场确认；仅退役不能证明原实例已停止写入。
    for snap, task in instances:
        receipt = snap.source.get(FIELD, {}).get(task["id"])
        if receipt is None:
            return "native_terminal_unconfirmed"
        terminal_receipt = observations(receipt)[-1]
        if terminal_receipt["outcome"] == "retired":
            # 完成回合仅允许收回已退役实例的临时数据，不等同于宿主关闭或容量释放。
            if identity[0] != "codex" or not completed_turn or not completed_turn(snap, task, terminal_receipt):
                return "native_terminal_unconfirmed"
        elif not codex_terminal_observed(terminal_receipt, task["agent_ref"], pm_id=":".join(identity)):
            return "native_terminal_unconfirmed"
        if terminal_receipt["outcome"] == "completed" and "batch_id" not in terminal_receipt[CLAUDE_COMPLETION]:
            return "claude_native_observation_unavailable"
    return None


def verify_preservation(rows, *, pm_id):
    """预览完成后重新核对保全与实际终态字节，避免用已变化的证据开始删除。"""
    verified = set()
    for snap, task in rows:
        if not task.get("agent_ref"):
            continue
        receipt = snap.source[FIELD][task["id"]]
        for observation in observations(receipt):
            proof = observation["preservation"]
            if not terminal(observation, task["agent_ref"], proof, pm_id=pm_id):
                raise TaskGraphError("Claude background clearance is no longer verified")
            key = (proof["path"], proof["sha256"])
            if key not in verified:
                if preservation(evidence_path(proof), rows) != proof:
                    raise TaskGraphError("preservation receipt changed")
                verified.add(key)


def plan(root, pm_id, snapshots, request_id, proof, *, installed=None):
    host, owner = closeout_host(pm_id, installed)
    rows = request_tasks(snapshots, request_id)
    blocked = accepted(root, rows)
    references = [task["agent_ref"] for _, task in rows if task.get("agent_ref")]
    keys = {(ref["host"], ref["agent_id"]) for ref in references}
    if len(keys) != len(references) or (host, owner) in keys:
        blocked = "ambiguous_native_identity"
    targets = []
    if not blocked:
        for snap, task in rows:
            ref = task.get("agent_ref")
            if not ref:
                continue
            recorded = snap.source.get(FIELD, {}).get(task["id"])
            prior = observations(recorded)[-1]["outcome"] if recorded is not None else None
            if retired(snap, task, pm_id=pm_id) and (proof is None or prior not in ("retired", "completed")):
                continue
            if ref["host"] != host:
                blocked = "foreign_native_identity"
                break
            target = {
                "record": snap.descriptor["path"], "sha256": snap.descriptor["sha256"],
                "task_id": task["id"], "agent_ref": ref,
                "execution_root": snap.descriptor["execution_roots"][task["id"]],
            }
            if prior is not None:
                target["recorded_outcome"] = prior
            targets.append(target)
    if targets and proof is None:
        blocked = blocked or "preservation_required"
    saved = preservation(proof, rows) if not blocked and proof is not None else None
    return {"request_id": request_id, "status": "blocked" if blocked else "ready",
            "reason": blocked, "targets": [] if blocked else targets, "preservation": saved}


def native_sources(receipt):
    sources = [receipt["native_evidence"]]
    if "codex_agent_evidence" in receipt:
        sources.append(receipt["codex_agent_evidence"])
    if receipt.get("outcome") == "completed":
        details = receipt[CLAUDE_COMPLETION]
        sources.append(details["inventory_evidence"])
        if "launch_evidence" in details:
            sources.append(details["launch_evidence"])
        if "task_panel" in details:
            sources.append(details["task_panel"]["cron_evidence"])
    return sources


def terminal_shape(receipt, reference):
    if not isinstance(receipt, dict):
        raise TaskGraphError("terminal observation must bind the exact native ID and preservation receipt")
    fields = {"schema_version", "agent_ref", "outcome", "native_evidence", "preservation"}
    if receipt.get("outcome") == "completed":
        fields.add(CLAUDE_COMPLETION)
    if ("codex_agent_evidence" in receipt and reference["host"] == "codex"
            and receipt.get("outcome") in ("closed", "stopped")
            and re.fullmatch(r"/root(?:/[a-zA-Z0-9_.-]+)+", reference["agent_id"])):
        fields.add("codex_agent_evidence")
        evidence_path(receipt["codex_agent_evidence"])
    if (set(receipt) != fields or type(receipt["schema_version"]) is not int or receipt["schema_version"] != 1
            or receipt["agent_ref"] != reference
            or receipt["outcome"] not in ("closed", "stopped", "retired", "completed")):
        raise TaskGraphError("terminal observation must bind the exact native ID and preservation receipt")
    validate_reference(receipt["agent_ref"])
    evidence_path(receipt["native_evidence"])
    evidence_path(receipt["preservation"])
    if receipt["outcome"] != "completed":
        return
    details = receipt[CLAUDE_COMPLETION]
    required = {"pm_id", "completion_observed_ns", "inventory_observed_ns", "inventory_evidence"}
    if (reference["host"] != "claude" or not isinstance(details, dict)
            or not required <= set(details) <= required | {"launch_evidence", "task_panel", "batch_id"}
            or not isinstance(details["pm_id"], str)):
        raise TaskGraphError("normal completion requires an exact Claude PM and native background inventory")
    _, owner = closeout_host(details["pm_id"], "claude")
    completed, inventoried = details["completion_observed_ns"], details["inventory_observed_ns"]
    if (owner == reference["agent_id"] or type(completed) is not int or type(inventoried) is not int
            or not 0 < completed < inventoried):
        raise TaskGraphError("Claude background inventory must follow the exact subagent completion")
    if "batch_id" in details and (not isinstance(details["batch_id"], str)
            or re.fullmatch(r"[0-9a-f]{32}", details["batch_id"]) is None
            or "task_panel" in details):
        raise TaskGraphError("Claude native observer batch must be an independent exact run")
    if "task_panel" in details:
        panel = details["task_panel"]
        if (not isinstance(panel, dict) or set(panel) != {"complete", "background_tasks", "cron_evidence"}
                or type(panel["complete"]) is not bool or not isinstance(panel["background_tasks"], list)):
            raise TaskGraphError("Claude task panel requires an explicit background coverage observation")
    for source in native_sources(receipt):
        evidence_path(source)


def _claude_event(source):
    event = records.decode(_evidence(source, records.read_record, "Claude native observation"))
    if not isinstance(event, dict):
        raise TaskGraphError("Claude native observation must preserve an original event object")
    return event


def _claude_agent_event(event, owner, agent, status):
    result = event.get("tool_response")
    return (event.get("hook_event_name") == "PostToolUse" and event.get("tool_name") in ("Agent", "Task")
            and event.get("session_id") == owner and event.get("agent_id") is None
            and isinstance(result, dict) and result.get("agentId") == agent and result.get("status") == status)


def claude_hook_projection(event):
    """仅投影已公开的原生事件身份和清单状态，绝不复制提示、回复、命令或转录。"""
    if (not isinstance(event, dict)
            or not isinstance(event.get("session_id"), str) or not isinstance(event.get("cwd"), str)):
        return None
    owner = event["session_id"]
    validate_reference({"host": "claude", "agent_id": owner})
    name = event.get("hook_event_name")
    selected = {"hook_event_name": name, "session_id": owner}
    if name == "SubagentStop":
        agent = event.get("agent_id")
        parent_log, child_log = event.get("transcript_path"), event.get("agent_transcript_path")
        if (not isinstance(agent, str) or agent == owner
                or not isinstance(parent_log, str) or not isinstance(child_log, str)):
            return None
        validate_reference({"host": "claude", "agent_id": agent})
        parent, child = Path(parent_log), Path(child_log)
        if (not parent.is_absolute() or ".." in parent.parts or parent.name != f"{owner}.jsonl"
                or child != parent.parent / owner / "subagents" / f"agent-{agent}.jsonl"):
            return None
        # 两个数组属于父会话。原样区分未知、占用和空，不保留任务内容。
        def occupancy(field):
            value = event.get(field)
            return "unknown" if not isinstance(value, list) else "occupied" if value else "clear"

        return {**selected, "agent_id": agent, "background_tasks": occupancy("background_tasks"),
                "session_crons": occupancy("session_crons")}
    if event.get("agent_id") is not None:
        return None
    if name == "PostToolUse":
        result, use = event.get("tool_response"), event.get("tool_use_id")
        if (event.get("tool_name") not in ("Agent", "Task") or not isinstance(result, dict)
                or not isinstance(use, str) or not 0 < len(use) <= 256 or not use.strip()
                or result.get("status") not in ("completed", "async_launched")):
            return None
        validate_reference({"host": "claude", "agent_id": result.get("agentId")})
        return {**selected, "tool_name": event["tool_name"], "tool_use_id": use,
                "tool_response": {"status": result["status"], "agentId": result["agentId"]}}
    return None


def claude_notification_matches(notice, launch, owner, agent):
    """按 SDK 的工具调用关联成功通知，后台 task_id 不作为子实例 ID。"""
    use = launch.get("tool_use_id")
    task = notice.get("task_id")
    return (_claude_agent_event(launch, owner, agent, "async_launched")
            and notice.get("session_id") == owner
            and notice.get("type") == "system" and notice.get("subtype") == "task_notification"
            and notice.get("status") == "completed" and notice.get("reason") is None
            and isinstance(task, str) and bool(task.strip())
            and isinstance(use, str) and bool(use.strip()) and notice.get("tool_use_id") == use)


def _claude_projected_completion(receipt, reference, owner):
    details = receipt[CLAUDE_COMPLETION]
    finished = _claude_event(receipt["native_evidence"])
    inventory = _claude_event(details["inventory_evidence"])
    agent = reference["agent_id"]
    if "launch_evidence" in details:
        event = _claude_event(details["launch_evidence"])
        left = inventory.get("completion_sequence")
        completed = inventory.get("completion_observed_ns")
        launched = event.get("sequence")
        if finished.get("hook_event_name") == "SubagentStop":
            # 子实例的 Stop 仍可能被其他 Hook 延续，必须再核对父会话的清单。
            match = (_claude_agent_event(event, owner, agent, "async_launched")
                     and finished.get("session_id") == owner and finished.get("agent_id") == agent
                     and finished.get("batch_id") == event.get("batch_id")
                     and finished.get("scope") == event.get("scope")
                     and finished.get("sequence") == left and finished.get("observed_ns") == completed)
        else:
            match = claude_notification_matches(finished, event, owner, agent)
        linked = (match and inventory.get("completion_sha256") == receipt["native_evidence"]["sha256"]
                  and type(launched) is int and type(left) is int and 0 < launched < left
                  and type(event.get("observed_ns")) is int and type(completed) is int
                  and event["observed_ns"] < completed)
    else:
        event, left, completed = finished, finished.get("sequence"), finished.get("observed_ns")
        linked = _claude_agent_event(finished, owner, agent, "completed")
    right = inventory.get("sequence")
    # 历史父清单继续按原合同复核。新清单必须来自另一实例，且该实例已有
    # 同一父会话的前台完成事件。原任务的完成证明和顺序仍由上面的独立链条决定。
    witness = inventory.get("agent_id")
    parent_inventory = (inventory.get("hook_event_name") == "Stop" and witness is None
                        or inventory.get("hook_event_name") == "SubagentStop" and isinstance(witness, str)
                        and witness not in ("", agent, owner)
                        and _claude_agent_event(inventory.get("witness_return", {}), owner, witness, "completed"))
    return (linked and inventory.get("session_id") == owner and parent_inventory
            and event.get("batch_id") == inventory.get("batch_id") == details["batch_id"]
            and isinstance(event.get("scope"), dict) and event["scope"] == inventory.get("scope")
            and event["scope"].get("pm_id") == details["pm_id"]
            and type(left) is int and type(right) is int and 0 < left < right
            and completed == details["completion_observed_ns"]
            and inventory.get("observed_ns") == details["inventory_observed_ns"]
            and inventory.get("background_tasks") == "clear" and inventory.get("session_crons") == "clear")


def _codex_agent_thread(receipt, agent_id, pm_id):
    if not agent_id.startswith("/"):
        return agent_id
    alias = receipt.get("codex_agent_evidence")
    if alias is None or pm_id is None:
        return None
    _, parent = closeout_host(pm_id, "codex")
    if records.same_record(evidence_path(alias), evidence_path(receipt["native_evidence"])):
        return None
    entry = records.decode(_evidence(alias, records.read_record, "Codex original child session metadata"))
    if not isinstance(entry, dict) or entry.get("type") != "session_meta" or not isinstance(entry.get("payload"), dict):
        return None
    metadata = entry["payload"]
    source = metadata.get("source")
    subagent = source.get("subagent") if isinstance(source, dict) else None
    spawn = subagent.get("thread_spawn") if isinstance(subagent, dict) else None
    if (not isinstance(spawn, dict) or spawn.get("parent_thread_id") != parent
            or type(spawn.get("depth")) is not int or spawn["depth"] != 1
            or spawn.get("agent_path") != agent_id or metadata.get("agent_path") != agent_id):
        return None
    child = validate_reference({"host": "codex", "agent_id": metadata.get("id")})["agent_id"]
    return child if child != parent and not child.startswith("/") else None


def codex_terminal_observed(receipt, reference, *, pm_id=None):
    """只承认同一线程的 App Server 卸载事件，或以 interrupted 结束的同线程原生执行。"""
    if reference["host"] != "codex" or receipt["outcome"] not in ("closed", "stopped"):
        return True
    try:
        agent_id = _codex_agent_thread(receipt, reference["agent_id"], pm_id)
        event = records.decode(_evidence(receipt["native_evidence"], records.read_record, "Codex original terminal event"))
    except (ValueError, OSError):
        return False
    if (not agent_id or not isinstance(event, dict) or "id" in event
            or not isinstance(event.get("params"), dict) or event["params"].get("threadId") != agent_id):
        return False
    if receipt["outcome"] == "closed":
        return event.get("method") == "thread/closed"
    turn = event["params"].get("turn")
    return (event.get("method") == "turn/completed" and isinstance(turn, dict)
            and isinstance(turn.get("id"), str) and bool(turn["id"].strip()) and turn.get("status") == "interrupted")


def _claude_panel_completion(body, owner, agent):
    """交互 PM 核实当前原生结果。允许明确的 Agent 结果或包含精确 ID 的面板完成文本。"""
    try:
        event = records.decode(body)
    except ValueError:
        # 用一个完整的原生行绑定 Actor 标签、精确 ID 和紧随该 ID 的成功状态。
        # 其他行的完成、同一行中的其他实例以及 "not completed" 都不构成成功。
        row = (rf"[ \t]*(?i:(?:sub)?agent(?:[ \t]*id)?)[ \t]*[:=]?[ \t]+{re.escape(agent)}"
               r"[ \t]+(?i:done|completed)[.!]?[ \t]*")
        return any(re.fullmatch(row, line) for line in body.decode("utf-8").splitlines())
    if not isinstance(event, dict):
        return False
    if "hook_event_name" in event:
        return _claude_agent_event(event, owner, agent, "completed")
    return (event.get("status") == "completed" and event.get("agentId") == agent
            and event.get("session_id", owner) == owner)


def _claude_panel_clear(details, owner):
    # /tasks 文本没有稳定序列化格式。PM 必须现场核实面板确有全量覆盖；
    # 业务 TaskList JSON、转录或仅看见面板没有某一行都不等于后台已清空。
    panel = details["task_panel"]
    pane = _evidence(details["inventory_evidence"], records.read_record, "Claude /tasks observation")
    try:
        records.decode(pane)
    except ValueError:
        if not pane.decode("utf-8").strip():
            return False
    else:
        return False
    if not panel["complete"] or panel["background_tasks"]:
        return False
    cron = _claude_event(panel["cron_evidence"])
    if "hook_event_name" in cron:
        if (cron.get("hook_event_name") != "PostToolUse" or cron.get("tool_name") != "CronList"
                or cron.get("session_id") != owner or cron.get("agent_id") is not None):
            return False
        cron = cron.get("tool_response")
    return isinstance(cron, dict) and cron.get("jobs") == []


def _claude_completion_clear(receipt, reference, pm_id):
    details = receipt[CLAUDE_COMPLETION]
    if pm_id is not None and details["pm_id"] != pm_id:
        raise TaskGraphError("Claude completion belongs to a different native PM")
    _, owner = closeout_host(details["pm_id"], "claude")
    sources = native_sources(receipt)
    paths = [evidence_path(source) for source in sources]
    if (len({source["sha256"] for source in sources}) != len(sources)
            or any(records.same_record(left, right) for index, left in enumerate(paths)
                   for right in paths[index + 1:])):
        raise TaskGraphError("Claude completion and inventory require independent original evidence")

    if "batch_id" in details:
        return _claude_projected_completion(receipt, reference, owner)
    agent = reference["agent_id"]
    if "launch_evidence" in details:
        finished = _claude_event(receipt["native_evidence"])
        # 通知中的 task_id 是后台任务 ID；用同一父会话、Agent 发起和 tool_use_id 关联。
        launch = _claude_event(details["launch_evidence"])
        success = claude_notification_matches(finished, launch, owner, agent)
    elif "task_panel" in details:
        body = _evidence(receipt["native_evidence"], records.read_record, "Claude native completion")
        success = _claude_panel_completion(body, owner, agent)
    else:
        success = _claude_agent_event(_claude_event(receipt["native_evidence"]), owner, agent, "completed")
    if not success:
        raise TaskGraphError("Claude completion requires the exact native Agent result or linked completion notification")
    if "task_panel" in details:
        return _claude_panel_clear(details, owner)

    inventory = _claude_event(details["inventory_evidence"])
    if inventory.get("session_id") != owner:
        raise TaskGraphError("Claude background inventory belongs to a different native PM")
    # Stop 的两个数组只有注册表可用时才同时出现；缺字段或存在任一可能仍占用的条目时保留现场。
    return (inventory.get("hook_event_name") == "Stop" and inventory.get("agent_id") is None
            and inventory.get("background_tasks") == [] and inventory.get("session_crons") == [])


def terminal(receipt, reference, proof, *, pm_id=None):
    """匹配 PM 核对过的原生回执。Claude 正常完成另核对该会话的后台清单。"""
    terminal_shape(receipt, reference)
    if receipt["preservation"] != proof:
        raise TaskGraphError("terminal observation must bind the exact preservation receipt")
    if receipt["outcome"] == "completed":
        return _claude_completion_clear(receipt, reference, pm_id)
    verify_evidence(receipt["native_evidence"])
    return True


def _references(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from _references(item)
    elif isinstance(value, list):
        for item in value:
            yield from _references(item)
    elif isinstance(value, str):
        yield value


def _build_references(value, original):
    """沿用签发时封存的交付，清理时不能用当前工作树重算历史版本的验证结果。"""
    from lib.harness.dispatch import legacy_records, historical_evidence, writer_to_qa
    from lib.harness.qa import evidence_store

    build = records.decode(value[len(historical_evidence.BUILD_VERIFICATION_PREFIX):])
    if not isinstance(build, dict) or "verification" not in build:
        data = records.decode(_evidence(build, records.read_record, "supplemental Writer build receipt"))
        if isinstance(data, dict) and "outcome" in data:
            raise TaskGraphError("unexpected supplemental Writer outcome")
        yield evidence_path(build)
    else:
        fields = {"task_pack", "files", "checks"}
        _object(build, fields | {"verification", "native_result"}, "Writer build receipt",
                optional={"outcome", "historical_review"})
        proof = build["verification"]
        data = records.decode(_evidence(proof, records.read_record, "Writer verification"))
        if not isinstance(data, dict) or not all(isinstance(data.get(key), str) for key in ("project", "pm_id", "record")):
            raise TaskGraphError("Writer verification lacks its registered identity")
        # 非文件结果属于封存的交付内容，不参与身份摘要。任一侧有该字段，两侧就必须同时保留原值。
        if "outcome" in build or "outcome" in data:
            fields.add("outcome")
        identity = writer_to_qa.verification_identity(data)
        root, pm_id = Path(identity["project"]), identity["pm_id"]
        index = historical_evidence._project_pool(root) / records.digest(pm_id.encode()) / "index.json"
        seal = writer_to_qa._read_seal(index, identity)
        if (seal["entry"] != value or seal["verification"] != proof
                or not records.same_record(Path(identity["record"]), original)
                or any(key not in build or key not in data or build[key] != data[key] for key in fields)):
            raise TaskGraphError("Writer build receipt differs from its registered delivery")
        yield evidence_path(proof)
        yield verify_evidence(build["task_pack"])
        for reference in legacy_records._receipt_references(build["native_result"]):
            yield verify_evidence(reference)
        # 历史授权与原生终态分开封存，保留用户核对过的范围及各仓库原补丁。
        if "historical_review" in build:
            yield from writer_to_qa.check_history(seal, proof, data)
    if not isinstance(data, dict) or not isinstance(data.get("checks"), list) or not data["checks"]:
        raise TaskGraphError("Writer build receipt requires original checks")
    for check in data["checks"]:
        if not isinstance(check, dict) or "output" not in check:
            raise TaskGraphError("Writer build receipt requires original output")
        yield verify_evidence(check["output"])
        if "run_evidence" in check:
            if "verification" not in build:
                raise TaskGraphError("unexpected supplemental Writer run evidence")
            yield verify_evidence(check["run_evidence"])
            # 复核同一交付原件的外部产物。产物已由任务池独立保全，不把临时目录
            # 加入保留清单，也不因工作树后来变化重新执行或授权历史命令。
            capture = evidence_store.read_capture(root, pm_id, identity["request_id"], check["run_evidence"])
            if (capture["snapshot"]["identity"] != identity or capture["result"]["output"] != check["output"]
                    or capture["review"] is not None or capture["result"]["status"] != "passed"):
                raise TaskGraphError("Writer verification differs from the sealed capture")


def _preserved_references(source, original):
    from lib.harness.dispatch.historical_evidence import BUILD_VERIFICATION_PREFIX

    receipts = [observation for receipt in source.get(FIELD, {}).values() for observation in observations(receipt)]
    texts = []
    durable_only = set()
    for value in _references(source):
        if value.startswith(BUILD_VERIFICATION_PREFIX):
            seen = set()
            for path in _build_references(value, original):
                stored = records.record_path(path)
                info = stored.stat()
                node = (info.st_dev, info.st_ino)
                if node in seen or stored == original:
                    raise TaskGraphError("Writer build evidence requires independent originals")
                seen.add(node)
                if stored != path and not path.exists():
                    durable_only.add(str(path))
                else:
                    texts.append(str(path))
        else:
            texts.append(value)
    for receipt in receipts:
        proof = receipt["preservation"]
        stored = _evidence(proof, records.read_record, "preservation receipt")
        texts.extend(source["path"] for source in native_sources(receipt))
        texts.append(proof["path"])
        texts.extend(str(verify_evidence(item)) for item in records.decode(stored))
    return [item for item in texts if item not in durable_only]


def _text_scratch_paths(text, slot, target):
    """枚举同一文本的各个定位。先识别槽名，再由实际目录确认该绝对路径的起点。"""
    locations = []
    previous = 0
    for marker in slot.finditer(text):
        # 一个未加引号的路径可以包含空格；先取最长真实目录，避免把另一目录
        # 的路径后缀当作本槽。相邻的命令参数、反引号或括号可以各自开始新定位。
        roots = re.finditer(r"(?<![\w./-])/", text[previous:marker.end()])
        for root in roots:
            start = previous + root.start()
            location = Path(text[start:marker.end() - 1])
            if location.is_dir():
                locations.append((start, marker.end(), location))
                break
        else:
            raise TaskGraphError("cannot prove a referenced scratch path is preserved")
        previous = marker.end()
    for index, (start, end, location) in enumerate(locations):
        if relative_under(location, target) != Path("."):
            continue
        limit = locations[index + 1][0] if index + 1 < len(locations) else len(text)
        suffix = text[end:limit]
        # 独立值和带引号的值可包含空格及标点。普通文字的终止符沿用已有合同；
        # 多个未加引号的定位之间可能夹有说明，按真实文件判断其结束位置。
        quote = text[start - 1] if start else ""
        quoted = quote in ('"', "'", "`")
        if quoted:
            suffix = suffix.partition(quote)[0]
        elif not (start == 0 and limit == len(text) and Path(text).is_file()):
            suffix = re.split(r'[\n\r"\x27\x60<>;)#]', suffix, maxsplit=1)[0].rstrip()
        candidate = Path(suffix)
        if not (target / candidate).is_file():
            if quoted or limit == len(text):
                raise TaskGraphError("cannot prove a referenced scratch path is preserved")
            matches = {Path(suffix[:separator.start()]) for separator in re.finditer(r"[\s,|，；、]+", suffix)
                       if (target / suffix[:separator.start()]).is_file()}
            if len(matches) != 1:
                raise TaskGraphError("cannot prove a referenced scratch path is preserved")
            candidate, = matches
        yield candidate.as_posix()


def keep_scratch(target, originals, keeps):
    """保留全部登记原件和能从原记录解析的显式证据定位；模糊路径拒绝清理。"""
    keep = set(keeps)
    if not target.exists():
        # 原生退役与已保全的引用由上游复核。没有待清理目录时，不再解析
        # 指向已清理临时位置的文本来推断要保留哪些文件。
        return tuple(sorted(keep))
    slot = re.compile("/" + re.escape(target.name) + "/", re.IGNORECASE)
    for path, source in originals:
        relative = relative_under(path, target)
        if relative is not None:
            keep.add(relative.as_posix())
        for item in _preserved_references(source, path):
            keep.update(_text_scratch_paths(item, slot, target))
    return tuple(sorted(keep))
