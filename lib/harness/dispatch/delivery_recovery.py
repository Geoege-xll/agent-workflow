"""原 Codex PM 审查首次交接失败的原生终态，在原任务上一次性撤回。"""

import os
from pathlib import Path
import re
import time

from lib.delivery import writer_native_receipts as native
from lib.harness.dispatch import admission_cli as dispatch, host_events, task_delivery, task_pool
from lib.harness.dispatch.continuation import validate_reference
from lib.harness.dispatch.native_evidence import ParentAdvanced
from lib.harness.settlement.closeout import closeout_host
from lib.harness.task_graph import cli, records
from lib.harness.task_graph.model import TaskGraphError


class TerminalEvidenceError(TaskGraphError):
    """只向当前 PM 返回固定错误码，不包含消息、日志路径或子线程标识。"""

    def __init__(self, reason, detail):
        self.reason = reason
        super().__init__(f"{reason}: {detail}")


def add_arguments(parser):
    """与任务池共用 --root 和 --pm-id。确认必须重交相同的原件和影响审查。"""
    for name in ("record", "request-id", "task-id", "agent-id"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--claim-sha256", required=True, help="原领取的 previous_sha256")
    parser.add_argument("--expect-sha256", required=True, help="原池当前 record_sha256")
    parser.add_argument("--native-parent-log", type=Path, required=True, help="原 PM spawn_agent 所在原始日志")
    parser.add_argument("--native-call-id", required=True, help="原 spawn_agent 调用 ID")
    parser.add_argument("--codex-rollout", type=Path, required=True, help="已绑定子线程的完整原始日志")
    parser.add_argument("--impact-review", type=Path, required=True, help="原 PM 对最新已结束续派的影响审查 JSON")
    parser.add_argument("--impact-sha256", required=True, help="影响审查的字节 SHA-256")
    parser.add_argument("--confirm-sha256", help="核对预览后传回 confirm_sha256，提交前再次验真")


def _child(path, owner, agent, workspace, startup, acknowledgment, *, recovery=False, completed=None, peers=None):
    thread = startup["thread_id"]
    if str(path) != startup["source"]:
        raise TaskGraphError("undelivered review requires the original bound child rollout")
    host_events._unique_codex_rollout(path, thread, recovery=recovery)
    digest = host_events._rollout_digest(path).hex()
    final, proof = native.codex_completed_turn(path, owner, agent, workspace, recovery=recovery)
    if not final or final == acknowledgment or proof["turn_id"] == startup["turn_id"]:
        raise TaskGraphError("a startup acknowledgment cannot establish a terminal followup")

    # 首轮已由原生首绑完整校验。此处核对后续各轮的顺序与投递类型，不能把首轮 ACK、
    # 工具退出码（包括 127）或一条孤立的完成消息解释为最后一次交接已结束。
    turn = None
    seen = set()
    messages = set()
    received = answered = False
    deliveries = 0

    def project(number, row):
        nonlocal turn, received, answered, deliveries
        if number and row.get("type") == "session_meta":
            raise TaskGraphError("unexpected second Codex child identity")
        item = row.get("payload")
        if not isinstance(item, dict):
            return None
        kind = item.get("type")
        if row.get("type") == "event_msg":
            if item.get("thread_id", thread) != thread:
                raise TaskGraphError("child activity belongs to a different Codex thread")
            if kind == "task_started":
                new = item.get("turn_id")
                if (turn is not None or not isinstance(new, str) or not re.fullmatch(native.CODEX_THREAD_ID, new)
                        or new in seen or not seen and new != startup["turn_id"]):
                    raise TaskGraphError("ambiguous Codex child turn sequence")
                seen.add(new)
                turn, received, answered = new, False, False
            elif kind == "turn_aborted":
                raise TaskGraphError("interrupted Codex delivery requires original native review")
            elif kind == "task_complete":
                if not turn or item.get("turn_id") != turn or not received or not answered:
                    raise TaskGraphError("Codex completion lacks its corresponding delivery turn")
                if completed is not None and isinstance(item.get("last_agent_message"), str):
                    completed.add(records.digest(item["last_agent_message"].encode()))
                turn = None
                return ("completed", item["turn_id"])
        elif row.get("type") == "response_item":
            if kind == "agent_message":
                if not turn or answered:
                    raise TaskGraphError("Codex child received a later or unpaired message")
                try:
                    mode = host_events._codex_delivery(item, agent, followup=len(seen) > 1,
                                                       allow_peer=peers is not None and len(seen) > 1)
                except TaskGraphError as exc:
                    raise TerminalEvidenceError("message_route_mismatch", "invalid native Codex delivery") from exc
                metadata = item.get("internal_chat_message_metadata_passthrough", {})
                if not isinstance(metadata, dict) or metadata.get("turn_id", turn) != turn:
                    raise TerminalEvidenceError("message_turn_mismatch", "Codex message belongs to a different turn")
                deliveries += 1
                if deliveries > 1024:
                    raise TerminalEvidenceError("message_limit", "Codex deliveries exceed observation limit")
                identifier = item.get("id")
                if identifier is not None:
                    if not isinstance(identifier, str) or not identifier or identifier in messages:
                        reason = "duplicate_new_task" if mode == "delivery" else "duplicate_message"
                        raise TerminalEvidenceError(reason, "require distinct native Codex deliveries")
                    messages.add(identifier)
                # 同级通知只在已绑定子线程的有效续派轮内核对。保留来源供原父段核实，
                # 不占用父端调用、不唤醒实例，也不能替代本轮至少一次正式续派。
                if mode == "peer":
                    if metadata.get("turn_id") != turn:
                        raise TerminalEvidenceError("message_turn_mismatch", "peer message requires its native turn")
                    peers.setdefault(turn, set()).add(item["author"])
                    return None
                if mode == "delivery":
                    # 无父段时无法对多次续派逐项举证。首轮和孤儿分支仍严格限制一次。
                    if received and (len(seen) == 1 or recovery):
                        raise TerminalEvidenceError("duplicate_new_task", "missing independent parent dispatch proof")
                    received = True
                elif len(seen) == 1 and not received:
                    raise TaskGraphError("Codex startup requires its original NEW_TASK delivery")
                if len(seen) > 1:
                    if mode == "delivery":
                        return ("followup_task", None)
                    return ("send_message", metadata.get("turn_id") if not received else None)
            elif kind == "message" and item.get("role") == "assistant" and item.get("phase") == "final_answer":
                if turn and not received:
                    raise TerminalEvidenceError("missing_new_task", "MESSAGE cannot authorize a Codex followup")
                if not turn or answered:
                    raise TaskGraphError("ambiguous Codex child final answer")
                answered = True
            elif turn is None and seen:
                raise TaskGraphError("Codex child has later activity without a completed turn")
        return None

    events = host_events._native_events(path, project, source="child", limit=1024)
    if (turn is not None or len(seen) < 2 or not events
            or events[-1] != (("completed", proof["turn_id"]), proof["event_sha256"])):
        raise TaskGraphError("verify the latest bound Codex followup before reviewing its impact")
    return final, {**proof, "source_sha256": digest, "thread_id": thread}, events


def _inventory(output, agent, thread, final, *, completed=None):
    result = records.decode(output.encode()) if isinstance(output, str) else None
    rows = result.get("agents") if isinstance(result, dict) else None
    if (not isinstance(rows, list) or not all(isinstance(row, dict) and isinstance(row.get("agent_name"), str)
                                              for row in rows)
            or sum(row["agent_name"] == "/root" for row in rows) != 1):
        raise TaskGraphError("terminal review requires the original PM's full list_agents result")
    selected = [row for row in rows if row["agent_name"] == agent or row.get("agent_thread_id") == thread]
    # 已签收且父子终态完整时，列表缺席不推翻完成事件。仍在运行、身份冲突或
    # 无法识别的状态均不能忽略。未签收的撤回仍须逐字核对完整列表和答复。
    if completed is not None and not selected:
        return
    if (len(selected) != 1 or selected[0]["agent_name"] != agent or selected[0].get("agent_thread_id", thread) != thread
            or not isinstance(status := selected[0].get("agent_status"), dict)
            or set(status) != {"completed"} or not isinstance(status["completed"], str)
            or status["completed"] != final and (completed is None or records.digest(status["completed"].encode()) not in completed)):
        raise TerminalEvidenceError("inventory_mismatch", "list_agents must confirm the exact child's latest completed answer")


def _terminal(parents, owner, agent, creation, final, events, *, completed=None, peers):
    """只保留原生事件的摘要。PM 的其它工具、兄弟任务与新增日志不属于确认内容。"""
    thread, spawn = creation["startup"]["thread_id"], creation["call_id"]
    short = agent.rsplit("/", 1)[-1]
    completions = {"subagent-completed-" + turn for (kind, turn), _ in events if kind == "completed"}
    # 复用同一次原父日志投影，仅关注收件线程实际收到的同级作者。
    authors = set().union(*peers.values())
    siblings = {}
    contacts = {}
    finished = set()
    seen = set()
    started = False
    position = queued = 0
    require_inventory = completed is None
    inventory = None

    def project(number, row):
        nonlocal started, position, queued, inventory
        item = row.get("payload")
        if not isinstance(item, dict):
            return None
        if row.get("type") == "event_msg" and item.get("type") == "item_completed":
            activity = item.get("item")
            if not isinstance(activity, dict) or activity.get("type") != "SubAgentActivity":
                return None
            key = activity.get("id")
            author = activity.get("agent_path")
            if activity.get("kind") == "started" and isinstance(author, str) and author in authors:
                sibling = activity.get("agent_thread_id")
                if (item.get("thread_id") != owner or not isinstance(sibling, str)
                        or not host_events.SESSION_UUID.fullmatch(sibling) or sibling in (thread, owner)
                        or author in siblings or sibling in siblings.values()
                        or not isinstance(key, str) or not host_events.CALL_ID.fullmatch(key)):
                    raise TerminalEvidenceError("peer_source_mismatch", "ambiguous Codex peer start")
                siblings[author] = sibling
            seen.add(key)
            if (activity.get("agent_path") != agent and activity.get("agent_thread_id") != thread
                    and key != spawn and key not in contacts and key not in finished and key not in completions):
                return None
            if item.get("thread_id") != owner or activity.get("agent_thread_id") != thread or activity.get("agent_path") != agent:
                raise TaskGraphError("terminal activity belongs to another Codex parent or child")
            kind = activity.get("kind")
            if (kind, key) == ("started", spawn) and not started:
                started = True
                return None
            if kind == "completed" and started and position < len(events) and not contacts:
                (method, turn), _ = events[position]
                if method == kind and key == "subagent-completed-" + turn:
                    if turn in peers and not peers[turn].issubset(siblings):
                        raise TerminalEvidenceError("peer_source_mismatch", "missing Codex sibling start before completion")
                    position += 1 + queued
                    queued = 0
                    return (kind, turn)
            if kind == "interacted" and contacts.get(key) in ("followup_task", "send_message"):
                contacts[key] = "interacted"
                return (kind, key)
            raise TerminalEvidenceError("parent_activity_mismatch", "unexpected or later activity for the bound Codex child")
        if row.get("type") != "response_item":
            return None
        key = item.get("call_id")
        duplicate = key in seen
        if isinstance(key, str):
            seen.add(key)
        if key in finished:
            raise TaskGraphError("duplicate result for an original Codex contact")
        if key in contacts:
            finished.add(key)
            if item.get("type") != "function_call_output":
                raise TaskGraphError("ambiguous Codex contact result")
            method = contacts.pop(key)
            if method == "list_agents":
                _inventory(item.get("output"), agent, thread, final, completed=completed)
                if require_inventory and inventory is None:
                    inventory = key
                    return ("inventory_result", key)
                return None
            if method != "interacted" or item.get("output") != "":
                raise TerminalEvidenceError("contact_result_mismatch", "Codex followup lacks its unique interaction and empty result")
            if events[position][0][0] == "completed":
                queued += 1
            else:
                position += 1
            return ("result", key)
        if (item.get("type"), item.get("namespace")) != ("function_call", "collaboration"):
            return None
        method = item.get("name")
        args = host_events._collaboration_arguments(item)
        if method == "spawn_agent" and args.get("task_name") == short and key != spawn:
            raise TaskGraphError("another Codex creation reused the bound child name")
        if args.get("target") in (agent, short, thread):
            # 父 PM 在看到上一轮完成前可能已发送消息。仅允许越过相邻的一次非首轮
            # 完成，且必须是下一轮有 turn_id 的 NEW_TASK 前缀，逐条核对互动和结果。
            match = position
            if (method == "send_message" and 0 < position < len(events)
                    and events[position][0][0] == "completed"):
                match += 1 + queued
                if match >= len(events) or events[match][0][0] != method or not events[match][0][1]:
                    raise TerminalEvidenceError("unmatched_queued_message", "verify the adjacent Codex turn and queued MESSAGE")
            if (not started or contacts or match >= len(events) or events[match][0][0] != method
                    or method not in ("followup_task", "send_message") or set(args) != {"target", "message"}
                    or not isinstance(args["message"], str) or not args["message"].strip()):
                raise TerminalEvidenceError("parent_contact_mismatch", "unmatched or later parent dispatch to the bound Codex child")
        elif method != "list_agents" or args or position != len(events):
            return None
        if not isinstance(key, str) or not host_events.CALL_ID.fullmatch(key) or duplicate:
            raise TerminalEvidenceError("duplicate_contact", "Codex contact lacks a unique native call ID")
        contacts[key] = method
        if method != "list_agents" or require_inventory and inventory is None:
            return (method, key)
        return None

    observed = [[str(path), kind, key, sha] for path in parents.paths
                for (kind, key), sha in parents.events(path, project, limit=4096)]
    if position != len(events) or contacts or require_inventory and not inventory:
        raise TerminalEvidenceError("incomplete_terminal_evidence", "verify every Codex followup and run list_agents after the latest completion")
    return {"inventory_call_id": inventory, "parent_events": observed,
            "child_events_sha256": [sha for _, sha in events]}


def _unread(root, pm_id, index, data, claim, task, ref):
    grant = task_delivery.unread_grant(index, ref)
    target = claim["target"]
    # 视图的 issued 只是提示。持锁查首签原证明、投递的原始字节、修订号与原生来源，
    # 既不接收调用者提供的授权，也不把刷新过的当前未签收包当成首次未签收。
    task_delivery._verified(root, pm_id, index, data, target, ref, "codex", grant)
    facts = grant["facts"]
    if (facts["revision"] != [task.get("task_revision"), task.get("qa_review_revision")]
            or task.get("revision_ack") or task.get("revision_result")):
        raise TaskGraphError("undelivered review requires the unchanged first delivery")
    source = host_events._original_startup_source(index, claim, task)
    return ({"thread_id": facts["thread"], "pack_sha256": facts["complete"]["sha256"],
             "revision": facts["revision"], "source_sha256": facts["identity"]["source"]["source_sha256"],
             "grant_sha256": records.digest(grant["commitment"].encode())},
            source.get("preparation", {}).get("launch", {}).get("native_arguments"))


def _observe(root, owner, args, index, claim, snap, task, delivery, launch, *, parents=None, require_inventory=True):
    marker = host_events._dispatch_marker(root, args.pm_id, claim, task)
    fields = host_events._codex_launch_fields(task["agent_alias"], marker, launch)
    workspace = Path(snap.descriptor["execution_roots"][task["id"]])
    path = args.native_parent_log
    if parents is None:
        parents = host_events._observe_parents(root, owner, path, args.native_call_id,
                                               index=index, marker=marker, bound=True, read_only=True)
    else:
        parents.refresh(host_events._codex_parent_rollouts(owner, path))
    # 父会话在自身工具执行中仍会追加。只在锁外重做有限的只读观察；原绑定固定的
    # 前缀、所有分段的同一调用唯一性和后续接触始终必须重新成立。
    for attempt in range(3):
        try:
            agent, refused, creation = host_events._native_creation_proof(
                root, "codex", owner, path, args.native_call_id, marker, task["role"], execution_root=workspace,
                prepared_arguments=launch, codex_fields=fields, bound_agent=args.agent_id, require_ack=True,
                parents=parents, allow_refresh=False)
            if refused or agent != args.agent_id or creation["startup"]["thread_id"] != delivery["thread_id"]:
                raise TaskGraphError("Codex creation does not match the original bound delivery")
            parents.binding(creation)
            completed = None if require_inventory else set()
            peers = {}
            final, child, events = _child(args.codex_rollout, owner, agent, workspace, creation["startup"],
                                           fields["startup_acknowledgment"], completed=completed, peers=peers)
            terminal = _terminal(parents, owner, agent, creation, final, events, completed=completed, peers=peers)
            parents.check_complete(host_events._codex_parent_rollouts(owner, path))
            # 标记仅供恢复时选择核验成果或续办，不改变既有证明摘要，也不代表验收通过。
            proof = {"creation": creation, "child": child, "terminal": terminal}
            return parents, proof, native.verification_marker(final)
        except ParentAdvanced:
            if attempt == 2:
                raise
            parents.refresh(host_events._codex_parent_rollouts(owner, path))


def _impact(args, claim, child):
    return host_events._manual_impact(args.impact_review, args.impact_sha256, args.pm_id,
                                      claim["target"], claim["previous_sha256"], child)


def _archive(index, digest):
    return index.with_name("codex-undelivered-" + dispatch._sha(digest) + ".json")


def _readback(index, args, claim, task, current):
    confirmation = task.get("withdrawal", {}).get("confirmation", {})
    if (task["state"] != "WITHDRAWN" or confirmation.get("outcome") != "bound_undelivered"
            or confirmation["evidence_sha256"] != args.confirm_sha256):
        raise TaskGraphError("undelivered replay requires the exact confirmed withdrawal")
    body = task_pool._private_body(_archive(index, args.confirm_sha256))
    evidence = records.decode(body) if body else None
    if (not isinstance(evidence, dict) or task_pool.startup_evidence_sha(evidence) != args.confirm_sha256
            or evidence["claim"] != claim or evidence["agent_ref"] != task["agent_ref"]
            or evidence["pm_id"] != args.pm_id or evidence["original_record_sha256"] != args.expect_sha256
            or evidence["creation"]["path"] != str(args.native_parent_log)
            or evidence["creation"]["call_id"] != args.native_call_id
            or evidence["child"]["source"] != str(args.codex_rollout)
            or evidence["impact_review"]["path"] != str(args.impact_review)
            or evidence["impact_review"]["sha256"] != args.impact_sha256):
        raise TaskGraphError("undelivered replay differs from the original retained evidence")
    return {"status": "withdrawn", "state": "WITHDRAWN", "outcome": "bound_undelivered", "active": False,
            "target": claim["target"], "agent_ref": task["agent_ref"], "record_sha256": current,
            "evidence_sha256": args.confirm_sha256, "next_action": "check_admission"}


def _settle(root, args, installed):
    host, owner = closeout_host(args.pm_id, installed)
    if installed != "codex" or host != "codex" or os.environ.get("CODEX_THREAD_ID") != owner:
        raise TaskGraphError("undelivered review must run in the original native Codex PM")
    target = {"record": str(dispatch.record_locator(args.record, root=root)),
              "request_id": args.request_id, "task_id": args.task_id}
    ref = validate_reference({"host": "codex", "agent_id": args.agent_id})
    expected, basis = dispatch._sha(args.expect_sha256), dispatch._sha(args.claim_sha256)
    if args.confirm_sha256 is not None:
        dispatch._sha(args.confirm_sha256)

    def snapshot(index, data):
        claim, snap, task = host_events._creation_task(root, target, basis, data)
        if (task.get("agent_ref") != ref or task.get("native_creation_host") != "codex"
                or not task_pool.codex_ack_required(claim) or os.environ.get("CODEX_THREAD_ID") != owner):
            raise TaskGraphError("require the original PM, claim and durable Codex binding")
        current = snap.descriptor["sha256"]
        if task["state"] == "WITHDRAWN":
            return _readback(index, args, claim, task, current), None
        if current != expected:
            raise TaskGraphError("original record changed; review current SHA and delivery again")
        delivery, launch = _unread(root, args.pm_id, index, data, claim, task, ref)
        return None, (claim, snap, task, delivery, launch)

    with task_pool._index(root, args.pm_id, create=False) as (index, data):
        replay, original = snapshot(index, data)
        if replay is not None:
            return replay
        claim, snap, task, delivery, launch = original
    parents, proof, _ = _observe(root, owner, args, index, claim, snap, task, delivery, launch)
    review = _impact(args, claim, proof["child"])
    evidence = {"schema_version": 1, "pm_id": args.pm_id, "original_record_sha256": expected,
                "claim": claim, "agent_ref": ref, "delivery": delivery, **proof, "impact_review": review}
    digest = task_pool.startup_evidence_sha(evidence)
    if args.confirm_sha256 is not None and args.confirm_sha256 != digest:
        raise TaskGraphError("confirmation does not match the current undelivered preview")

    def check_observation():
        child = proof["child"]
        host_events._unique_codex_rollout(args.codex_rollout, child["thread_id"])
        if (host_events._rollout_digest(args.codex_rollout).hex() != child["source_sha256"]
                or _impact(args, claim, child) != review):
            raise TaskGraphError("undelivered child or impact changed during review")
        parents.binding(proof["creation"])
        try:
            parents.check_complete(host_events._codex_parent_rollouts(owner, args.native_parent_log))
        except ParentAdvanced:
            # PM 本身的工具回执可能刚刚追加。复核绑定前缀和新增事件，仅接受同一组证据。
            _, refreshed, _ = _observe(root, owner, args, index, claim, snap, task, delivery, launch, parents=parents)
            if refreshed != proof:
                raise TaskGraphError("Codex terminal evidence changed during publication")

    # 读取任务和核销走同一 PM 池锁。锁外观察之后先检查同一领取及未签收的原始授权，
    # 再一次性发布撤回和退役。只保留了证据、CAS 未生效时仍按当前原件和签收状态处理。
    deadline = time.monotonic() + host_events.LOCK_SECONDS
    with task_pool._index(root, args.pm_id, create=False, lock_deadline=deadline) as (index, data):
        replay, current = snapshot(index, data)
        if replay is not None:
            return replay
        current_claim, _, current_task, current_delivery, current_launch = current
        if (current_claim, current_task, current_delivery, current_launch) != (claim, task, delivery, launch):
            raise TaskGraphError("original Codex claim or delivery changed during review")
        check_observation()
        if args.confirm_sha256 is None:
            return {"status": "review_ready", "active": True, "confirm_sha256": digest,
                    "evidence": evidence, "next_action": "review_impact_before_withdrawal"}

        def prepare(_sha):
            path = _archive(index, digest)
            saved = task_pool._private_body(path)
            if saved is None:
                task_pool._save(path, evidence)
                saved = task_pool._private_body(path)
            if not saved or records.decode(saved) != evidence:
                raise TaskGraphError("conflicting retained Codex delivery evidence")
            check_observation()

        withdrawal = {"agent_ref": ref, "previous_sha256": basis,
                      "outcome": "bound_undelivered", "evidence_sha256": digest}
        patch = {"tasks": {task["id"]: {"release_claim": withdrawal}}}
        path = Path(target["record"])
        with task_pool.admission_lock(root):
            try:
                cli.publish_task_update(path, root, snap.source, records.read_record(path, root=root), expected,
                                        patch, pool_operation=True, prepare=prepare)
            except (OSError, ValueError):
                # 原件可能已替换而应答丢失。只承认同一证据下已经发布的撤回。
                replay, _ = snapshot(index, data)
                if replay is None:
                    raise
                return replay
        replay, _ = snapshot(index, data)
        if replay is None:
            raise TaskGraphError("undelivered withdrawal is missing from the original record")
        return replay


def settle(root, args, *, installed):
    """预览或确认原 PM 的未签收核销。证据或当前身份不确定时抛 TaskGraphError，保留占用。"""
    try:
        return _settle(root, args, installed)
    except TaskGraphError:
        raise
    except (KeyError, TypeError, AttributeError, RecursionError, ValueError) as exc:
        raise TaskGraphError("invalid original Codex delivery evidence; inspect the current binding") from exc
