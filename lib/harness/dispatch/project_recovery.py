"""同端当前项目的旧领取。只按账本定位，不冒用原会话，不删除历史。"""

from contextlib import ExitStack, contextmanager
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
import os
import re
import subprocess
import sys
import time
from uuid import UUID

from lib.delivery import writer_native_receipts as native
from lib.harness.dispatch import (
    admission_cli as dispatch, delivery_recovery, execution_slots, host_events, native_evidence, native_reuse,
    pool_index, pool_records, pool_storage, resource_ledger as ledger, state_contract, task_delivery, task_pool,
)
from lib.harness.dispatch.continuation import active
from lib.harness.dispatch.pool_control import _digest
from lib.harness.qa import document_policy
from lib.harness.task_graph import records, shared_solution_records
from lib.harness.task_graph.model import TaskGraphError
from lib.runtime.platform_fs import directory_lock
from lib.runtime.safe_text import open_file, read_file


def _pm_paths(host, owner):
    if host == "claude":
        return [host_events._prepared_parent(host, owner)]
    paths = sorted(host_events._child_rollouts(owner))
    if not paths:
        raise native.NativeResultPending("await the current PM rollout")
    return paths


def _pm_metadata(row, owner, root):
    meta = native.codex_session_metadata(row, owner, root)
    if not meta or isinstance(meta.get("source"), dict) and "subagent" in meta["source"]:
        raise TaskGraphError("require the current project PM rollout")


def _claude_main(row, owner, root):
    return (row.get("sessionId") == owner and row.get("cwd") == str(root)
            and row.get("isSidechain") is False and not row.get("agentId")
            and row.get("uuid") and isinstance(row.get("message"), dict)
            and row["message"].get("role") == row.get("type"))


def _check_actor(root, pm, host):
    # 同项目历史 SessionStart 也可能完整有效，必须另核验当前进程的宿主身份。
    if host not in ("codex", "claude") or not task_pool.current_native_pm(root, pm, host, require_session_env=True):
        raise TaskGraphError("project recovery requires the current native PM")
    return pm.partition(":")[2]


def _identity(root, pm, host):
    """查询和已撤销领取的复核只取身份，绝不返回授权事件。"""
    owner = _check_actor(root, pm, host)

    def identity(_, row):
        if host == "codex":
            _pm_metadata(row, owner, root)
            return True
        if row.get("type") in ("assistant", "user") and _claude_main(row, owner, root):
            return True

    # 只读原生身份前缀。恢复后的新段可以尚无用户输入，正在追加的尾行不参与判断。
    paths = _pm_paths(host, owner)
    for path in paths:
        native_evidence._identity(path.lstat())
        if not host_events._native_events(path, identity, source="child" if host == "codex" else "parent",
                                          stop_after=bool):
            raise TaskGraphError("verified native PM identity required")
    if paths != _pm_paths(host, owner):
        raise TaskGraphError("native PM segments changed during inspection")


@dataclass(frozen=True)
class _InputSegment:
    first: datetime | None
    last: datetime | None
    current: str
    previous: str | None
    latest: str | None
    timestamp: str | None


def _input_segment(root, host, owner, path, stamp, identities):
    # 每段独立解析，回合、镜像和消息内容绝不从另一段补足。
    latest = turn = previous = timestamp = mirror = None
    current = seed = _digest([owner, str(path), stamp[0]])
    first = last = None
    ordered = True

    def boundary(row, identity=None):
        nonlocal first, last, ordered
        if identity:
            key = (row["payload"]["type"], identity)
            if not isinstance(identity, str) or key in identities:
                raise TaskGraphError("ambiguous native PM event identity")
            identities.add(key)
        try:
            moment = datetime.fromisoformat(row.get("timestamp"))
            if moment.utcoffset() is None or last and moment < last:
                ordered = False
            first = first or moment
            last = moment
        except (TypeError, ValueError, OverflowError):
            ordered = False

    def user_event(number, row):
        nonlocal current, previous, timestamp
        timestamp = row.get("timestamp")
        # 只记用户事件序列。工具输出、助手答复或重复读取不产生新的批准。
        previous, current = current, _digest([current, number, row])

    def codex_input(number, row, kind):
        nonlocal mirror
        # 同一回合可同时记录 UserMessage 和兼容事件 user_message。仅相邻、已独立
        # 验证、原文完全一致的异构对复用首条事件身份，迟到的副本不能再消费一次。
        if turn and latest and mirror and mirror[0] != kind and mirror[1] == latest:
            mirror = None
            return
        user_event(number, row)
        mirror = (kind, latest) if turn and isinstance(latest, str) else None

    def observe(number, row):
        nonlocal latest, turn, mirror
        if host == "codex":
            if number == 0:
                _pm_metadata(row, owner, root)
            elif row.get("type") == "session_meta":
                raise TaskGraphError("ambiguous PM identity")
            item = row.get("payload")
            if row.get("type") != "event_msg" or not isinstance(item, dict):
                if row.get("type") == "response_item" and isinstance(item, dict) and item.get("role") != "user":
                    mirror = None
                return
            kind = item.get("type")
            if kind not in ("user_message", "item_started", "item_completed"):
                mirror = None
            if kind == "task_started":
                turn = item.get("turn_id")
                boundary(row, turn)
                latest = None
            elif kind == "user_message":
                boundary(row)
                latest = None
                if (item.get("thread_id", owner) == owner and not item.get("images")
                        and item.get("turn_id", turn) == turn
                        and not any(item.get(k) or row.get(k) for k in ("source", "sender", "agent_id", "origin", "is_meta"))
                        and not item.get("local_images") and not item.get("text_elements")):
                    latest = item.get("message")
                codex_input(number, row, kind)
            elif kind in ("item_started", "item_completed") and isinstance(item.get("item"), dict):
                user = item["item"]
                if user.get("type") != "UserMessage":
                    mirror = None
                    return
                boundary(row, user.get("id") if kind == "item_completed" else None)
                latest = None
                content = user.get("content")
                if (kind == "item_completed" and item.get("thread_id") == owner and user.get("id")
                        and not any(obj.get(k) for obj in (row, item, user) for k in ("source", "sender", "agent_id", "origin", "is_meta"))
                        and item.get("turn_id") and item["turn_id"] == turn
                        and isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict)
                        and content[0].get("type") == "text" and not content[0].get("text_elements")):
                    latest = content[0].get("text")
                if kind == "item_completed":
                    codex_input(number, row, kind)
        elif row.get("type") == "user":
            message = row.get("message", {})
            content = message.get("content")
            if isinstance(content, list) and content and all(
                    isinstance(item, dict) and item.get("type") == "tool_result" for item in content):
                return
            user_event(number, row)
            latest = None
            if (_claude_main(row, owner, root)
                    and not row.get("isMeta") and not row.get("isCompactSummary")
                    and not any(row.get(k) for k in ("sourceToolAssistantUUID", "origin", "source", "isSynthetic"))):
                if isinstance(content, list) and len(content) == 1 and content[0].get("type") == "text":
                    content = content[0].get("text")
                latest = content if isinstance(content, str) else None

    host_events._native_events(path, observe, source="child" if host == "codex" else "parent")
    with open_file(path) as stream:
        if stream is None or not stamp[1]:
            raise TaskGraphError("missing current native PM session")
        stream.seek(-1, 2)
        if stream.read() != b"\n" or native_evidence._stamp(path.lstat()) != stamp:
            raise TaskGraphError("await a stable PM user event")
    if previous is None and first is None and ordered:
        return None
    return _InputSegment(first if ordered else None, last, current,
                         previous if previous != seed else None, latest, timestamp)


def _actor(root, pm, host, expected=None, *, targets=None, detach=False, directives=()):
    """仅采纳当前会话最后一条真实用户输入。工具结果、引用和其它项目没有决定权。"""
    owner = _check_actor(root, pm, host)
    paths = _pm_paths(host, owner)
    stamps = {path: native_evidence._stamp(path.lstat()) for path in paths}
    identities = set()
    segments = [segment for path in paths
                if (segment := _input_segment(root, host, owner, path, stamps[path], identities))]
    if paths != _pm_paths(host, owner) or any(native_evidence._stamp(p.lstat()) != stamps[p] for p in paths):
        raise TaskGraphError("await stable native PM segments")
    # 只有实际含输入或新回合的多段需要跨段排序。日志名、mtime、目录枚举顺序
    # 均不能证明先后。时间范围重叠、缺时区或逆序时不推断用户意图。
    if len(segments) > 1:
        if any(s.first is None for s in segments):
            raise TaskGraphError("ambiguous native PM event order")
        segments.sort(key=lambda s: s.first)
        if any(a.last >= b.first for a, b in zip(segments, segments[1:])):
            raise TaskGraphError("ambiguous native PM event order")
    current = None
    for segment in segments:
        # 保持单段回执兼容。新段第一条输入直接承接上段尾，随后只拼接各段
        # 的事件链摘要，任何历史输入或原件节点变化都会使旧预览失效。
        previous = segment.previous
        if current is not None:
            previous = _digest([current, previous]) if previous else current
        current = segment.current if current is None else _digest([current, segment.current])
    latest = segments[-1].latest if segments else None
    if not isinstance(latest, str) or not latest:
        raise TaskGraphError("current native user confirmation required for this exact scope and snapshot")
    text = latest.removesuffix("\r\n") if latest.endswith("\r\n") else latest.removesuffix("\n")
    direct = text in directives
    # 只兼容释放预览的确认语。直接指令及旧清理、解绑、挂载授权不扩大匹配。
    # 仅比较时去掉首尾空白和一层完整加粗，不改日志原文和防重放身份。
    if expected in ("确认释放", "确认释放并续办") and latest.strip() in (expected, f"**{expected}**"):
        text = expected
    if not direct and expected is not None and text not in (expected if isinstance(expected, tuple) else (expected,)):
        verb, *names = text.split(" ")
        if (not targets or verb != ("强制解绑" if detach else "释放")
                or not all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,255}", name) for name in names)
                or len(set(names)) != len(names) or sorted(names) != sorted(t for _, _, t in targets)):
            raise TaskGraphError("current native user confirmation required for this exact scope and snapshot")
        direct = True
    return dict(current=current, previous=previous, direct=direct, timestamp=segments[-1].timestamp)


def _parking(root, host, request):
    # 使用与 PM 身份不同的散列域。没有合法 HOST:UUID 能以恢复槽名义派发。
    return _digest(["parked", host, ledger._identity(root), request])


class _Unverified(TaskGraphError):
    """固定诊断阶段，底层异常可能含有私有路径或原生日志。"""


@contextmanager
def _checking(reason):
    try:
        yield
    except _Unverified:
        raise
    except delivery_recovery.TerminalEvidenceError as exc:
        raise _Unverified(exc.reason) from exc
    except task_delivery.ERRORS as exc:
        raise _Unverified(reason) from exc


def _orphan_terminal(root, index, marker, parent, owner, snap, task, grant, receipt):
    # 只供显式撤销，绝不签发执行回执。父会话的消失不证明停写。独立核对私有
    # 首绑锚、已验签的原交付与唯一子线程的完整握手、续派序列和最新完成回合。
    # 仍有其他父段、已消费回合没有严格后继或子线程受中断时，不能降级到此分支。
    anchor = native_evidence._read(native_evidence._binding_anchor(index, marker))
    scope = dict(version=1, owner=owner, root=str(root), node=pool_storage.node_identity(root),
                 marker=marker, parent=str(parent))
    if (anchor["binding"] != scope or str(parent) not in anchor["prefixes"]
            or host_events._child_rollouts(owner)):
        raise TaskGraphError("ambiguous original parent segments")
    dispatch._sha(anchor["evidence"])
    thread = grant["facts"]["thread"]
    if not isinstance(thread, str) or not host_events.SESSION_UUID.fullmatch(thread):
        raise TaskGraphError("missing signed child thread")
    children = host_events.recovery_rollouts(thread)
    if len(children) != 1:
        raise _Unverified("child_rollout_ambiguous" if children else "child_rollout_missing")
    path, = children
    host_events._unique_codex_rollout(path, thread, recovery=True)
    digest = host_events._rollout_digest(path).hex()
    workspace = Path(snap.descriptor["execution_roots"][task["id"]])
    agent = task["agent_ref"]["agent_id"]
    expected = host_events._codex_launch_fields(task["agent_alias"], marker)["startup_acknowledgment"]
    with _checking("child_startup_unverified"):
        startup = host_events._codex_handshake(root, workspace, owner, task["role"], agent, path, thread,
            expected, parents=None, parent=parent, call_id=None, call_sha=None, require_ack=True, bound_replay=True)
    with _checking("child_completion_unverified"):
        _, child, events = delivery_recovery._child(path, owner, agent, workspace, startup, expected, recovery=True)
    if (child["source_sha256"] != digest or host_events._rollout_digest(path).hex() != digest
            or host_events._child_rollouts(owner)):
        raise TaskGraphError("native evidence changed")
    host_events._unique_codex_rollout(path, thread, recovery=True)
    if receipt:
        execution_slots.require_successor(receipt, child["turn_id"], [sha for _, sha in events])
    return _digest([anchor, grant["commitment"], startup, child, events])


def _uuid_terminal(root, index, marker, parent, owner, snap, task, claim, grant):
    # Codex v1 仅有线程 UUID。先用原锚复验派发和首轮，再交叉核对原生子线程与
    # 父会话最后一次 wait。send_input 的返回可以指向上一次答复，不能充当终态。
    thread = grant["facts"]["thread"]
    if thread != task["agent_ref"]["agent_id"] or not host_events.SESSION_UUID.fullmatch(thread):
        raise TaskGraphError("wrong Codex UUID delivery")
    workspace = Path(snap.descriptor["execution_roots"][task["id"]])
    launch = task_pool.read_writer_preparation(index, claim)["launch"]["native_arguments"]
    fields = host_events._codex_launch_fields(task["agent_alias"], marker, launch)
    parents = host_events._observe_parents(root, owner, parent, None, index=index, marker=marker,
                                           bound=True, read_only=True)
    agent, refused, creation = host_events._native_creation_proof(
        root, "codex", owner, parent, None, marker, task["role"], execution_root=workspace,
        prepared_arguments=launch, codex_fields=fields, bound_agent=thread, require_ack=True,
        parents=parents, allow_refresh=False, infer_agent=thread)
    parents.binding(creation)
    path, = host_events._child_rollouts(thread)
    digest = host_events._rollout_digest(path).hex()
    final, proof = native.codex_completed_turn(path, owner, thread, workspace)
    if (agent != thread or refused or not final or final.startswith("## Native startup")
            or str(path) != creation["startup"]["source"] or proof["turn_id"] == creation["startup"]["turn_id"]):
        raise TaskGraphError("missing bound Codex UUID followup")
    native_reuse._uuid_wait(owner, thread, {"answer": records.digest(final.encode())})
    parents.check_complete(host_events._codex_parent_rollouts(owner, parent))
    host_events._unique_codex_rollout(path, thread)
    if host_events._rollout_digest(path).hex() != digest:
        raise TaskGraphError("child changed during observation")
    return _digest([creation, proof, digest, grant["commitment"]])


def _detached_receipt(conn, index, target, ref, claim, grant):
    raw = pool_storage.read_private_bytes(execution_slots._receipt_path(index, target))
    ledger.detached_execution(conn, index.parent.name, target, claim["previous_sha256"], ref,
                              records.digest(raw) if raw is not None else "absent")
    return execution_slots._verified_receipt(index, target, ref, grant, raw)


def _terminal(root, index, data, snap, task, claim, grant, host, auto, preparation, *, detached=False):
    ref = task["agent_ref"]
    target = claim["target"]
    if host == "claude":
        state = task_pool._claude_observer_state(index)["batches"][task_pool._claude_batch_key(target)]
        pm = state["facts"]["pm_id"]
    else:
        with _checking("parent_binding_unverified"):
            # 原生绑定属于首次派发的修订；只读诊断也不能按当前版本猜测创建标记。
            original = {**task, "task_revision": preparation.get("task_revision")}
            marker = host_events._slot_marker(root, data["pm"], claim, original)
            parent = native_evidence.bound_parent(index, marker)
            if not parent:
                raise _Unverified("missing_parent_binding")
            pm = "codex:" + native.codex_rollout_thread(Path(parent))
    if records.digest(pm.encode()) != data["pm"]:
        raise _Unverified("original_pm_mismatch")
    if not detached:
        with _checking("accepted_pack_unverified"):
            task_delivery._verified(root, pm, index, data, target, ref, host, grant)
    if host == "claude":
        with _checking("claude_delivery_unverified"):
            state, event, facts, _ = task_pool._claude_delivery_event(root, pm, index, data, target, task,
                                                                     read_only=True)
        with _checking("claude_terminal_unverified"):
            proof = native_reuse._claude_final(pm.partition(":")[2], ref["agent_id"],
                                               Path(snap.descriptor["execution_roots"][task["id"]]))
        return _digest([proof, event, facts])
    with _checking("execution_receipt_unverified"):
        if detached:
            with ledger.connect(root) as conn:
                receipt = _detached_receipt(conn, index, target, ref, claim, grant)
        else:
            receipt = execution_slots._receipt(index, target, ref, grant=grant)
    if detached:
        with _checking("child_lookup_unverified"):
            children = host_events.recovery_rollouts(grant["facts"]["thread"])
            if len(children) != 1:
                raise _Unverified("child_rollout_missing" if not children else "child_rollout_ambiguous")
    try:
        Path(parent).lstat()
    except FileNotFoundError:
        if receipt and not receipt["resumed"]:
            raise _Unverified("missing_parent_for_execution_receipt")
        with _checking("orphan_terminal_unverified"):
            return _orphan_terminal(root, index, marker, Path(parent), pm.partition(":")[2], snap, task, grant, receipt)
    if host_events.SESSION_UUID.fullmatch(ref["agent_id"]):
        if receipt:
            raise _Unverified("unexpected_uuid_execution_receipt")
        with _checking("uuid_terminal_unverified"):
            return _uuid_terminal(root, index, marker, Path(parent), pm.partition(":")[2], snap, task, claim, grant)
    # 隔离后无活动领取，沿用刚核实的原交付及撤销前执行记录。禁止在复查中
    # 重新登记或归还执行位；只有真实后继回合才能覆盖已恢复的旧回执。
    with _checking("bound_turn_unverified"):
        observed = execution_slots.observe_terminal(root, pm, index, claim, snap, task, grant, receipt)
    if not detached and receipt is None and auto is not None:
        # 资源随核实终态归还；原任务和管理归属仍须单独授权才撤销。
        with _checking("execution_release_unverified"):
            execution_slots._save(index, grant, observed.receipt, snap.descriptor["sha256"], observed)
        auto.append(dict(target, reason="resources_returned"))
    elif receipt is not None and receipt != observed.receipt:
        with _checking("execution_resumed_or_changed"):
            execution_slots.require_successor(receipt, observed.receipt["turn_id"],
                                              observed.proof["terminal"]["child_events_sha256"])
    with _checking("terminal_evidence_changed"):
        observed.recheck()
    return observed.receipt["execution_sha256"]


def _candidate(root, host, index, data, snap, task, auto, *, evidence=None, detach=False, historical=False):
    path, name = snap.descriptor["path"], task["id"]
    target = dict(record=path, request_id=task["request_id"], task_id=name)
    if task["state"] != "RUNNING" or task["task_type"] != "writer":
        raise _Unverified("not_running_writer")
    if task.get("agent_retired"):
        raise _Unverified("retired_agent")
    if task.get("native_creation_host") != host:
        raise _Unverified("creation_host_mismatch")
    if task.get("pm_exception"):
        raise _Unverified("pm_exception")
    # 修订回执绑定原 agent_ref。仅显式解绑可将历史完整保存在前像，切断实时授权。
    revised = bool(task.get("revision_history") or task.get("revision_ack"))
    if evidence is not None:
        evidence.update(revision_history=bool(task.get("revision_history")),
                        revision_ack=bool(task.get("revision_ack")),
                        predecessor=bool(task.get("native_predecessor")))
    with _checking("original_claim_unverified"):
        claim = task_pool._original_claim(data["records"], target, None, action="project recovery")
        if (task.get("claim_basis_sha256") != claim["previous_sha256"]
                or task.get("claim_prior_state") != claim["prior_state"]):
            raise _Unverified("claim_basis_mismatch")
    with _checking("preparation_unverified"):
        proof = task_pool.read_writer_preparation(index, claim)
        if not proof:
            raise _Unverified("preparation_missing")
        if evidence is not None:
            evidence["reuse"] = bool(proof.get("reuse"))
        if proof.get("reuse") or task.get("native_predecessor"):
            raise _Unverified("reused_writer" if proof.get("reuse") else "native_predecessor")
        if proof["launch"]["host"] != host or proof["launch"]["role"] != task["role"]:
            raise _Unverified("preparation_identity_mismatch")
        changed = not host_events._prepared_revision(proof, task)
        if evidence is not None:
            evidence["prepared_revision_changed"] = changed
        check_revision = (not detach and evidence is None) or not task.get("agent_ref")
        if changed and check_revision:
            raise _Unverified("preparation_revision_mismatch")
        if revised and check_revision:
            raise _Unverified("revised_writer")
    with _checking("original_source_unverified"):
        source = task_delivery.claim_source(index, target, claim, task, host)
    item = dict(task_id=name, paths=task.get("owned_paths", []), locks=task.get("semantic_locks", []),
                claim_sha256=_digest(claim), prior_state=claim["prior_state"])
    ref = task.get("agent_ref")
    if not ref:
        with _checking("launch_permit_unverified"):
            pending = task_pool._writer_preparation_path(index, task_pool._writer_preparation_sha(claim))
            body = pool_storage.read_private_bytes(pending.with_suffix(".pending"))
        # 早期 v1 的私有准备正文没有一次性启动许可。原领取 marker 固定整份正文摘要，
        # claim_source 另核验原包和角色。只接收确切旧字段和未绑定占用，绝不把新版
        # 已登记的许可丢失当成旧版，也不能据此自动认定尚未启动。
        if set(proof) == {"schema_version", "claim", "task_revision", "launch"} and body is None:
            return dict(item, reason="unbound", legacy_preparation=True)
        with _checking("launch_permit_unverified"):
            permit = dispatch._sha(proof.get("pending_launch_sha256"))
        if body and records.digest(body) == permit:
            return dict(item, reason="unissued")
        if body != b"":
            raise _Unverified("launch_permit_unverified")
        # 即使原生启动已发生，也从未有任务绑定。只撤销该领取，不宣称子进程已结束。
        return dict(item, reason="unbound")
    with _checking("original_grant_unverified"):
        grant = task_delivery._read(index, ref, historical_claim=claim["previous_sha256"] if historical else None)
        facts = grant["facts"]
        identity = facts["identity"]
        if any(identity[k] != v for k, v in pool_index.index_scope(root, data["pm"]).items()):
            raise _Unverified("delivery_scope_mismatch")
        if identity["source"] != source:
            raise _Unverified("delivery_source_mismatch")
        if identity["target"] != target or identity["claim"] != claim:
            raise _Unverified("delivery_claim_mismatch")
        if identity["agent_ref"] != ref or identity["role"] != task["role"]:
            raise _Unverified("delivery_agent_mismatch")
        if host == "codex" and "authorization" not in grant:
            raise _Unverified("unsigned_delivery")
        if evidence is not None:
            evidence["delivery"] = "read" if grant["accepted"] else "issued"
            if host == "codex":
                # 仅用原签发方签名且项目、来源、领取和实例均匹配的线程定位。
                # 旧修订也可报告段数状态，但不能拿旧回合证明当前版本已完成。
                evidence["initial_delivery"] = facts["sequence"] == 0
                thread = facts["thread"]
                if not isinstance(thread, str) or not host_events.SESSION_UUID.fullmatch(thread):
                    raise _Unverified("invalid_signed_thread")
                with _checking("child_lookup_unverified"):
                    children = host_events.recovery_rollouts(thread)
                evidence["child"] = "unique" if len(children) == 1 else "ambiguous" if children else "missing"
        if facts["revision"] != [task.get("task_revision"), None]:
            raise _Unverified("delivery_revision_mismatch")
        refreshed = (detach or evidence is not None) and changed and grant["accepted"]
        if host == "codex" and facts["sequence"] != 0 and not refreshed:
            raise _Unverified("not_initial_delivery")
        if evidence and grant["accepted"] and host == "codex" and evidence["child"] != "unique":
            raise _Unverified("child_rollout_" + evidence["child"])
    item.update(delivery=grant["commitment"])
    if (changed or revised) and not detach:
        if evidence is not None and grant["accepted"]:
            with _checking("terminal_unverified"):
                _terminal(root, index, data, snap, task, claim, grant, host, None, proof)
            evidence["terminal_verified"] = True
        raise _Unverified("revised_writer" if revised else "preparation_revision_mismatch")
    if historical:
        # 只核对原签发两份包、实例与修订。兄弟的 QA 和追加需求会改变今天的导出，
        # 不能用重导结果替换历史证据，也不能拿这条分支给任何实例重新授权。
        with _checking("original_pack_unverified"):
            state_contract._check_packs(root, facts)
    elif grant["accepted"] is None:
        # 未签收时按完整原件验签发包。即使宿主日志失联，原件、来源、
        # 私有签收、实例与当前修订仍须完全匹配。这里绝不向旧实例返回历史包。
        from lib.harness.task_graph.cli import export_current_task_pack
        with _checking("unread_pack_unverified"):
            pack = export_current_task_pack(snap.source, name, root=root, record_path=Path(path))
            task_delivery._retained_packs(root, identity, pack, pack, facts)
    if grant["accepted"] is None:
        if host == "codex":
            with _checking("unread_grant_unverified"):
                task_delivery.unread_grant(index, ref)
        elif "acceptance_slot" not in facts:
            raise _Unverified("acceptance_slot_missing")
        return dict(item, reason="unread")
    try:
        with _checking("terminal_unverified"):
            terminal = _terminal(root, index, data, snap, task, claim, grant, host, auto, proof, detached=historical)
    except _Unverified as exc:
        if not detach or str(exc) == "accepted_pack_unverified":
            raise
        return dict(item, reason="stop_unverified", detail=str(exc))
    return dict(item, reason="terminal", terminal_sha256=terminal)


def _detach_task(task, before, hold):
    # 原件前像完整留存；旧实例的签收与结果不可移植到新实例。业务修订号、
    # 修订来源、旧需求和 QA 依据保留，重新领取必须产生自己的签收与验收。
    for field in ("agent_ref", "revision_ack", "revision_result"):
        task.pop(field, None)
    for revision in task.get("revision_history", []):
        revision.pop("ack", None)
        revision.pop("result", None)
    if hold:
        # 旧版本也认识 STOP_REQUESTED。既不允许交付或再次绑定，也不将占用
        # 误报为已释放；恢复时只依据本次封存的原件和当前原生终态。
        task.update(state="STOP_REQUESTED", withdrawal=dict(prior_state="RUNNING", reason="detach:" + before))
    else:
        task.pop("withdrawal", None)
        # 旧来源和签发标记只留在封存前像。保留领取基线防止 CAS 重放；新归属
        # 没有原 PM 的签发权，不可在升级核验时从新槽查找旧包。
        task.pop("native_creation_host", None)
        task.pop("writer_projection", None)
        task["state"] = task["claim_prior_state"]


def _boot_identity(root, workspace):
    """只认可本机 Darwin 数据卷和系统内核启动代次，跨卷、远程或未知来源拒绝。"""
    import pwd

    if sys.platform != "darwin":
        return None
    volume = pool_storage.node_identity(Path("/System/Volumes/Data"))[0]
    locations = (Path(pwd.getpwuid(os.getuid()).pw_dir), root, workspace, pool_storage.project_pool(root))
    if any(pool_storage.node_identity(p)[0] != volume for p in locations):
        return None
    # 不从环境查找程序，不接受外部参数、时间或 PM 提供的值。仅保存域分离摘要。
    try:
        value = subprocess.run(["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"], env={},
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               timeout=2, check=True).stdout.decode("ascii").strip()
        session = UUID(value)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return _digest(["darwin-boot", volume, str(session)]) if session.version == 4 else None


def _boot(root, lease):
    workspace = Path(lease["workspace"])
    try:
        if (workspace.resolve(strict=True) == workspace
                and pool_storage.node_identity(workspace) == records.decode(lease["node"])):
            return _boot_identity(root, workspace)
    except (OSError, ValueError):
        pass
    return None


def _isolated_rows(conn, request, owner=None, selected=None):
    """已撤销管理权后，按原登记和仍存在的租约定位，不依赖已删除的执行位。"""
    for row in conn.execute("""SELECT * FROM registrations WHERE disposition='abandoned'
            AND (? IS NULL OR owner=?) AND path IN (SELECT path FROM leases) ORDER BY path""", (owner, owner)):
        detail = ledger.isolated(conn, row["path"])
        if not detail or request and detail["request"] != request:
            continue
        if selected and selected not in detail["protected"]:
            continue
        leases = [r for r in detail["resources"]["leases"] if r["task"] in detail["protected"]]
        yield dict(row, request=detail["request"], detail=detail, action="recheck",
                   history=detail["history"], resources=dict(executions=[], leases=leases))


def _isolated_review(root, host, row, selected):
    """只读一次封存索引和原件。每份租约分别举证，私有异常只返回固定阶段。"""
    path, owner, detail = row["path"], row["owner"], row["detail"]
    decisions = {}
    pending = []
    for lease in row["resources"]["leases"]:
        name = lease["task"]
        if selected and name not in selected:
            continue
        prior = detail["boot"].get(name)
        current = _boot(root, lease)
        if prior and current and current != prior:
            decisions[name] = dict(reason="kernel_restart_verified", proof=current)
        else:
            pending.append(name)
    if not pending:
        return decisions
    try:
        slot = pool_storage.project_pool(root) / dispatch._sha(owner)
        with pool_storage.state_directory(slot, create=False), pool_storage.pm_pool_lock(slot, shared=True):
            with _checking("isolation_index_unverified"):
                sha = dispatch._sha(detail["index_sha"])
                body = pool_storage.read_private_bytes(slot / ("recovery-index-" + sha + ".json"))
                if not body or records.digest(body) != sha:
                    raise _Unverified("isolation_index_unverified")
                data = pool_index._decode_index(body, pool_index.index_scope(root, owner), selected={path})
                entry = pool_index.require_entry(data["records"], path)
                pool_records.verify_persisted_entry(root, path, entry)
            with _checking("original_record_unverified"):
                snap = pool_records.snapshot(root, path, row["sha"], validate_snapshot=state_contract._validate_record)
                pool_records.check_binding(entry, snap)
                tasks = {t["id"]: t for t in snap.tasks}
            for name in pending:
                try:
                    with _checking("claim_evidence_malformed"):
                        proof = _candidate(root, host, slot / "index.json", data, snap, tasks[name], None,
                                           detach=True, historical=True)
                    if proof["reason"] in {"terminal", "unbound", "unissued", "unread"}:
                        decisions[name] = dict(reason=proof["reason"], proof=_digest(proof))
                    else:
                        decisions[name] = dict(reason="stop_unverified", detail=proof.get("detail", proof["reason"]))
                except _Unverified as exc:
                    decisions[name] = dict(reason="stop_unverified", detail=str(exc))
    except task_delivery.ERRORS as exc:
        reason = str(exc) if isinstance(exc, _Unverified) else "isolation_slot_unverified"
        for name in pending:
            decisions[name] = dict(reason="stop_unverified", detail=reason)
    return decisions


def _review_leases(root, host, row, selected):
    decisions = _isolated_review(root, host, row, selected)
    proofs = {name: item["proof"] for name, item in decisions.items() if "proof" in item}
    row.update(decisions=decisions, proofs=proofs, protected=sorted(set(row["detail"]["protected"]) - proofs.keys()))


def _revisit(root, host, row, recheck):
    # 已确认撤销的原范围内只收回本次有正面证据的租约。检查代次与完整前像，
    # 不能以同名新任务、并发复核或已失效的预览重放解除保护。
    proofs = row["proofs"]
    if not proofs:
        return
    recheck()
    if _isolated_review(root, host, row, row.get("selected")) != row["decisions"]:
        raise TaskGraphError("isolation evidence changed")
    path = row["path"]
    with ledger.connect(root, write=True) as conn:
        if (ledger.isolated(conn, path) != row["detail"] or not conn.execute(
                "SELECT 1 FROM registrations WHERE path=? AND generation=? AND owner=? AND sha=?",
                (path, row["generation"], row["owner"], row["sha"])).fetchone()):
            raise TaskGraphError("isolation generation changed")
        for name in proofs:
            if conn.execute("DELETE FROM leases WHERE path=? AND task=?", (path, name)).rowcount != 1:
                raise TaskGraphError("isolation lease changed")
        conn.execute("UPDATE registrations SET generation=generation+1 WHERE path=?", (path,))
        ledger._event(conn, "isolate", path, dict(row["detail"], protected=row["protected"], verified=proofs))


def _task_summary(name, lease, decision, row):
    # 计划可能在跨 PM 移交或批量合并时被阻断。未执行的释放判断不能覆盖实际租约。
    blocked = row["action"] == "blocked"
    reason = row["reason"] if blocked else decision.get("reason", row.get("reason", "unchanged"))
    result = dict(task_id=name, reason=reason,
                  file_protection=(lease is not None if blocked else
                                   name in row.get("protected", []) or reason == "stop_unverified"),
                  paths=len(records.decode(lease["paths"])) if lease else 0,
                  locks=len(records.decode(lease["locks"])) if lease else 0)
    if decision.get("detail"):
        result["detail"] = decision["detail"]
    return result


def _isolated_target(root, host, target, *, recheck=None):
    owner, request, name = target
    with ledger.connect(root, preflight=True) as conn:
        found = list(_isolated_rows(conn, request, owner, name))
        if not found:
            return None
        if len(found) != 1 or conn.execute("""SELECT 1 FROM registrations JOIN executions USING(path)
                WHERE owner=? AND request=? AND task=? AND disposition='registered'""", target).fetchone():
            raise TaskGraphError("ambiguous recovery target")
    row, = found
    row["selected"] = [name]
    _review_leases(root, host, row, row["selected"])
    lease, = [r for r in row["resources"]["leases"] if r["task"] == name]
    task = _task_summary(name, lease, row["decisions"][name], row)
    task.update(management_revoked=True, file_protection=True)
    result = dict(records=[], automatic=[], retained=[], qa_accepted=False)
    if not row["proofs"]:
        result["retained"].append(dict(task, request_id=request, next_action="verify_isolation"))
        return dict(result, status="blocked")
    summary = dict(request_id=request, sha256=row["sha"], tasks=[task])
    if recheck is None:
        return dict(result, status="eligible", records=[summary])
    _revisit(root, host, row, recheck)
    task["file_protection"] = False
    return dict(result, status="cleaned", automatic=[summary])


def _isolation(root, owner, snap, task, before, *, arm):
    # 只能在核验原封存撤销及旧签收后建立观察点。与旧版 reserved 投影共存，
    # 不能将更早的任意一次启动、另一领取或其他项目上的重启用于证明本次隔离。
    path, name, request = snap.descriptor["path"], task["id"], task["request_id"]
    workspace = Path(snap.descriptor["execution_roots"][name])
    current = _boot_identity(root, workspace)
    if not current:
        return None, "kernel_identity_unavailable"
    with ledger.connect(root, write=arm) as conn:
        if not ledger.revoked(conn, owner, path, task, snap.descriptor["sha256"]):
            raise _Unverified("missing_detachment_fence")
        baseline = ledger.bound_document(conn, owner, path, request)
        key = "stop:" + _digest([ledger._identity(root), owner, path, name, request, before, baseline,
                                pool_storage.node_identity(workspace)])
        if arm:
            conn.execute("INSERT OR IGNORE INTO operations VALUES(?,?,?)", (key, owner, ledger.encode(current)))
        row = conn.execute("SELECT receipt FROM operations WHERE digest=? AND actor=?", (key, owner)).fetchone()
        if not row:
            return None, "recheck_project_recovery"
        first = dispatch._sha(records.decode(row[0]))
        if current == first:
            return None, "await_verified_kernel_restart"
        return _digest([key, first, current]), "kernel_restart_verified"


def _preimage(index, snap, task, before, *, hold, legacy=True):
    name = task["id"]
    body = pool_storage.read_private_bytes(index.with_name("recovery-" + before + ".json"))
    if not body or records.digest(body) != before:
        raise _Unverified("missing_detachment_original")
    source = records.decode(body)
    tasks = dispatch.authoritative_tasks(source)
    original, = [t for t in tasks if t["id"] == name]
    expected = deepcopy(original)
    _detach_task(expected, before, hold)
    if not hold and legacy:
        # 旧包释放时留下这两项。只从封存前像还原，不能采信当前任务自报的来源。
        for key in ("native_creation_host", "writer_projection"):
            if key in original:
                expected[key] = original[key]
    if expected != task:
        raise _Unverified("detachment_changed")
    history = replace(snap, source=source, tasks=tasks, descriptor=dict(snap.descriptor, sha256=before))
    return history, original


def _review(root, host, index, data, snap, task, auto, *, evidence=None, detach=False, release=False):
    # 全范围撤销时，即使缺少历史来源，已核对原件与同代执行账本的未绑定任务
    # 也未获得工作包。独立只读角色不授予写权。带 PM 特许或历史验收的不可降级。
    if (release and task.get("claim_prior_state") and not task.get("pm_exception")
            and not task.get("native_predecessor") and not task.get("withdrawal")
            and not task.get("qa_failure_receipt") and not task.get("qa_batch")
            and (not task.get("agent_ref") or task["task_type"] != "writer")):
        return dict(task_id=task["id"], reason="unbound" if not task.get("agent_ref") else "read_only",
                    paths=task.get("owned_paths", []), locks=task.get("semantic_locks", []))
    reason = task.get("withdrawal", {}).get("reason", "")
    if task["state"] != "STOP_REQUESTED" or not reason.startswith("detach:"):
        return _candidate(root, host, index, data, snap, task, auto, evidence=evidence, detach=detach)
    path, name = snap.descriptor["path"], task["id"]
    with _checking("detachment_unverified"):
        before = dispatch._sha(reason.removeprefix("detach:"))
        with ledger.connect(root) as conn:
            baseline = ledger.bound_document(conn, data["pm"], path, task["request_id"])
            if not ledger.detached(conn, data["pm"], path, name, baseline, before):
                raise _Unverified("missing_detachment_fence")
        history, original = _preimage(index, snap, task, before, hold=True)
        proof = _candidate(root, host, index, data, history, original, None, detach=True, historical=True)
        if evidence is not None and proof.get("detail"):
            evidence["terminal_detail"] = proof["detail"]
        if proof.get("detail") == "child_rollout_missing" and host == "codex":
            isolation, action = _isolation(root, data["pm"], snap, task, before, arm=False)
            if isolation:
                return dict(proof, reason="detached_terminal", original=before,
                            terminal_sha256=isolation, detail=action)
            if evidence is not None:
                evidence["isolation"] = action
        if proof["reason"] != "terminal":
            raise _Unverified("stop_unverified")
        return dict(proof, reason="detached_terminal", original=before)


def _rows(root, actor, request):
    with ledger.connect(root) as conn:
        return [dict(row) for row in conn.execute("""
            SELECT r.*,q.request FROM registrations r JOIN requests q USING(path)
            WHERE (? IS NULL OR owner<>?) AND disposition='registered' AND settled=0 AND (? IS NULL OR request=?)
            ORDER BY owner,path,request""", (actor, actor, request, request))]


def ledger_revoked(root, data, snap, task):
    with ledger.connect(root) as conn:
        return ledger.revoked(conn, data["pm"], snap.descriptor["path"], task, snap.descriptor["sha256"])


def _inspect(root, host, row, index, data, retained, auto, *, selected=None, readonly=False, detach=False,
             release=False):
    path, request = row["path"], row["request"]
    with _checking("record_index_unverified"):
        entry = pool_index.require_entry(data["records"], path)
        pool_records.verify_persisted_entry(root, path, entry)
    with _checking("original_record_unverified"):
        snap = pool_records.snapshot(root, path, row["sha"])
        pool_records.check_binding(entry, snap)
    with ledger.connect(root) as conn:
        with _checking("ledger_projection_unverified"):
            ledger.check_projection(conn, root, snap)
        if conn.execute("SELECT 1 FROM pending WHERE path=?", (path,)).fetchone():
            raise _Unverified("pending_publication")
        neighbors = [r[0] for r in conn.execute("SELECT request FROM requests WHERE path=? AND request<>?",
                                                 (path, request))]
        if neighbors and (not release or any(t["request_id"] != request for t in snap.tasks)
                          or any(snap.source.get("request_scope", {}).get(r) != "discussion_only" for r in neighbors)):
            raise _Unverified("shared_record")
        with _checking("document_baseline_unverified"):
            binding = ledger.bound_document(conn, row["owner"], path, request)
            ledger.confirm_document(conn, root, row["owner"], path, request, binding)
    footprint = pool_records.occupancy_footprint(snap)
    if not footprint["bounded"] or footprint["external_paths"] or footprint["external_locks"]:
        raise _Unverified("external_occupancy")
    if not release and (entry.get("prototype_claim") or entry.get("preparations")):
        raise _Unverified("other_preparations")
    items = []
    for task in snap.tasks:
        if not active(task) or selected is not None and task["id"] not in selected:
            continue
        evidence = {} if readonly else None
        try:
            items.append(_review(root, host, index, data, snap, task, auto, evidence=evidence, detach=detach,
                                 release=release))
        except task_delivery.ERRORS as exc:
            reason = str(exc) if isinstance(exc, _Unverified) else "claim_evidence_malformed"
            blocked = dict(request_id=request, task_id=task["id"], reason=reason)
            if task.get("withdrawal", {}).get("reason", "").startswith("detach:") and ledger_revoked(root, data, snap, task):
                blocked.update(management_revoked=True, file_protection=True, next_action="recheck_project_recovery")
            if evidence:
                blocked["evidence"] = evidence
            retained.append(blocked)
    result = dict(record=path, request_id=request, owner=row["owner"], generation=row["generation"],
                  sha256=row["sha"], entry_sha256=_digest(entry), tasks=items, baseline=binding)
    return result, snap


def _scan(root, host, actor, request, auto=None, *, targets=None, readonly=False, detach=False):
    result, retained = [], []
    for row in _rows(root, actor, request):
        selected = {t for o, r, t in targets if (o, r) == (row["owner"], row["request"])} if targets else None
        if selected == set() or row["owner"] == _parking(root, host, row["request"]):
            continue
        try:
            with pool_index._locked_slot(root, row["owner"], shared=readonly or bool(targets)) as (index, data):
                item, _ = _inspect(root, host, row, index, data, retained, auto,
                                   selected=selected, readonly=readonly, detach=detach)
                if item["tasks"]:
                    result.append(item)
        except task_delivery.ERRORS as exc:
            reason = str(exc) if isinstance(exc, _Unverified) else "unavailable_or_changed"
            retained.append(dict(request_id=row["request"], reason=reason))
    if targets:
        found = [(row["owner"], row["request_id"], t["task_id"]) for row in result for t in row["tasks"]]
        if len(found) != len(set(found)):
            raise TaskGraphError("ambiguous recovery target")
        for _, req, name in sorted(set(targets) - set(found)):
            if not any(b["request_id"] == req and b.get("task_id") == name for b in retained):
                retained.append(dict(request_id=req, task_id=name, reason="no_matching_active_claim"))
    return result, retained


def _store(index, data, path, entry):
    if path in data["records"] or len(data["records"]) >= pool_index.MAX_RECORDS:
        raise TaskGraphError("destination already contains this record or is full")
    data["records"][path] = {k: v for k, v in entry.items() if k in
                             ("parent_node", "kind", "request", "members", "title", "footprint", "durable")}
    pool_storage.save_json(index, data)
    if pool_storage.read_private_bytes(index) != pool_storage.json_body(data):
        raise TaskGraphError("destination index changed")
    return _digest(data["records"][path])


def _transfer_identity(item):
    return tuple(item[k] for k in ("owner", "generation", "sha256", "entry_sha256", "baseline"))


def _movable(task):
    # 已退役且已有最终结论的身份只保留在历史原件。失败、批次 QA、待返工或待验收
    # Writer 仍依赖旧 PM 的签名和原实例，不能冒充其身份完成对账。
    return not active(task) and (not task.get("agent_ref") or
        task.get("agent_retired") and task["state"] in ("WITHDRAWN", "RESULT_VERIFIED", "QA_PASSED"))


def _preserve_generation(index, target, *, retire=False):
    # 同一 PM 再领取会复用任务级文件名。先保留原签发来源和执行回执，归属撤销
    # 成功后才退出旧执行槽。原 Agent 的签收、任务原包和密封凭据均保留在原位。
    execution = execution_slots._receipt_path(index, target)
    for file in (task_pool._codex_worker_receipt(index, target), execution):
        body = pool_storage.read_private_bytes(file)
        if body is None:
            continue
        backup = file.with_suffix("." + records.digest(body))
        if pool_storage.read_private_bytes(backup) is None:
            pool_storage.store_bytes(backup, body)
        if pool_storage.read_private_bytes(backup) != body:
            raise TaskGraphError("recovery receipt archive changed")
        if retire and file == execution:
            file.unlink()
            pool_storage.sync_directory(file.parent)


def _publish(root, host, actor, item, approval, recheck, *, continuing=False):
    path, request, owner = item["record"], item["request_id"], item["owner"]
    parking = _parking(root, host, request)
    with ExitStack() as stack:
        slots = {key: stack.enter_context(pool_index._locked_slot(root, key, create=key == parking))
                 for key in sorted((owner, parking))}
        # 项目根本身若是原件目录，由 publish 持同一 inode 的排他锁，避免重复上锁。
        if pool_records.record_storage(Path(path), root=root).parent != root:
            stack.enter_context(directory_lock(root, "project-task-pool-inventory"))
        index, data = slots[owner]
        release = bool(approval and approval.get("release"))
        rows = _rows(root, None if release or owner == actor else actor, request)
        row, = [r for r in rows if r["path"] == path and r["owner"] == owner]
        selected = {t["task_id"] for t in item["tasks"]}
        detach = continuing or bool(approval and approval.get("detach"))
        current, snap = _inspect(root, host, row, index, data, [], None, selected=selected, detach=detach,
                                 release=release)
        if approval is None:
            allowed = {"unissued", "detached_terminal"}
            if continuing:
                allowed.add("terminal")
            current["tasks"] = [t for t in current["tasks"] if t["reason"] in allowed]
        if current != item:
            raise TaskGraphError("stale project recovery snapshot")
        payload = deepcopy(snap.source)
        tasks = dispatch.authoritative_tasks(payload)
        held = {t["task_id"] for t in item["tasks"] if t["reason"] == "stop_unverified"}
        for task in tasks:
            if task["id"] in selected:
                _detach_task(task, item["sha256"], task["id"] in held)
        if continuing and not all(_movable(task) for task in tasks):
            raise TaskGraphError("unresolved original binding")
        if "tasks" in payload:
            records._update_active_locks(snap.source, payload, root, Path(path))
        dispatch._query(payload, root, "ready")
        body = pool_storage.json_body(payload)
        before = records.read_record(Path(path), root=root)
        if records.digest(before) != item["sha256"]:
            raise TaskGraphError("recovery original changed")
        # 原领取、实例回执和源包均留在原槽。另保留完整前像，绝不在目标槽复制授权。
        backup = index.with_name("recovery-" + item["sha256"] + ".json")
        if pool_storage.read_private_bytes(backup) is None:
            pool_storage.store_bytes(backup, before)
        if pool_storage.read_private_bytes(backup) != before:
            raise TaskGraphError("recovery preimage changed")
        if release:
            for name in selected - held:
                _preserve_generation(index, dict(record=path, request_id=request, task_id=name))
        destination, entry_sha = owner, item["entry_sha256"]
        # 仅完成先前的停写复核时，不因最后一名写者已停止而顺带停放待派兄弟。
        rechecking = (approval is None and not continuing and len(selected) < len(tasks)
                      and any(t["reason"] == "detached_terminal" for t in item["tasks"]))
        if (len(rows) == 1 and all(_movable(t) for t in tasks)
                and not rechecking and not (release and (approval.get("reassign") or approval.get("partial")))):
            destination = parking
            entry_sha = _store(*slots[parking], path, data["records"][path])
        plan = dict(owner=owner, destination=destination, generation=row["generation"], actor=actor,
                    tasks=sorted(selected), held=sorted(held), baseline=item["baseline"], before=item["sha256"], approval=approval,
                    operation="recovery:" + _digest([actor, item, approval]))

        def final_check():
            # 仍在原槽锁内。原生日志可由宿主独立追加，替换前再校验，不在 SQLite 写事务里等宿主。
            for task in snap.tasks:
                if task["id"] in selected and _review(
                        root, host, index, data, snap, task, None, detach=detach, release=release) not in item["tasks"]:
                    raise TaskGraphError("delivery or terminal evidence changed")
            recheck()

        records.publish(Path(path), body, row["sha"], root=root, task_update={},
                        recheck_pm_approval=final_check, recovery=plan)
        if release and approval.get("reassign"):
            for name in selected - held:
                _preserve_generation(index, dict(record=path, request_id=request, task_id=name), retire=True)
            with ledger.connect(root, write=True) as conn:
                for name in selected - held:
                    ledger.readmit(conn, owner, path, name, item["baseline"])
        result = dict(item, sha256=records.digest(body), parked=destination == parking)
        if release:
            result.update(owner=destination, generation=row["generation"] + 1, entry_sha256=entry_sha)
        return result


def _continue(root, host, actor, request, *, preflight=False, approved=None, recheck=None):
    # 一个请求可以有多个原件。在办兄弟使整个请求暂留原 PM，清理不移交它的权限。
    # 最后一个兄弟完成后，按原封锁记录复核每一份原件，并在同一事务切换归属。
    rows = _rows(root, actor, request)
    if approved is not None and {r["path"] for r in rows} != approved.keys():
        raise TaskGraphError("continuation requires the exact released request")
    owners = {r["owner"] for r in rows}
    if len(owners) != 1:
        raise TaskGraphError("request is not available for continuation")
    owner, = owners
    with ExitStack() as stack:
        slots = {key: stack.enter_context(pool_index._locked_slot(
                     root, key, create=key == actor and not preflight, shared=preflight))
                 for key in sorted((actor, owner))}
        paths = [Path(r["path"]) for r in rows]
        stack.enter_context(shared_solution_records._locked_directories(
            {root, *pool_records.record_directories(root, paths)}))
        if rows != _rows(root, actor, request):
            raise TaskGraphError("recovery scope changed")
        source = slots[owner][1]
        destination = slots[actor][1]["records"]
        if len(destination) + len(rows) > pool_index.MAX_RECORDS or any(r["path"] in destination for r in rows):
            raise TaskGraphError("destination already contains this record or is full")
        result = []
        for row in rows:
            path = row["path"]
            item, snap = _inspect(root, host, row, *slots[owner], [], None, selected=set(), release=approved is not None)
            if approved is not None and _transfer_identity(item) != approved[path]:
                raise TaskGraphError("continuation source or preparation changed")
            # 预检模拟撤销全部活动领取，未完成 QA 等仍需原绑定的兄弟不可移交。
            tasks = deepcopy(snap.tasks) if preflight else snap.tasks
            if preflight:
                for task in tasks:
                    if active(task):
                        _detach_task(task, row["sha"], False)
            if not all(_movable(t) for t in tasks):
                if preflight:
                    return False
                raise TaskGraphError("unresolved original binding")
            with ledger.connect(root) as conn:
                if approved is None and any(ledger.fenced(conn, actor, path, t["id"], item["baseline"]) for t in snap.tasks):
                    raise TaskGraphError("original PM cannot reclaim a recovered task")
                # 无活动绑定且所有原件均可移交时直接变更项目登记。原 PM 只在历史
                # creator 与事件中保留，旧索引在 assignments 按账本过滤后无权操作。
            if document_policy.check(root, source, path, snap.tasks, request,
                                     snap.source["standards_contract"]) != item["baseline"]:
                raise TaskGraphError("document baseline changed")
            result.append(item)
        if preflight:
            return True
        for item in result:
            path = item["record"]
            if approved is not None:
                with ledger.connect(root) as conn:
                    for name in source["records"][path]["members"]:
                        if ledger.fenced(conn, actor, path, name, item["baseline"]):
                            _preserve_generation(slots[actor][0], dict(record=path, request_id=request,
                                                                      task_id=name), retire=True)
            entry_sha = _store(*slots[actor], path, source["records"][path])
            if approved is not None:
                item["entry_sha256"] = entry_sha
        if recheck:
            recheck()
        with ledger.connect(root, write=True) as conn:
            for item in result:
                path = item["record"]
                ledger.confirm_document(conn, root, owner, path, request, item["baseline"])
                if (records.digest(records.read_record(Path(path), root=root)) != item["sha256"]
                        or conn.execute("SELECT 1 FROM pending WHERE path=?", (path,)).fetchone()
                        or conn.execute("""UPDATE registrations SET owner=?,generation=generation+1
                            WHERE path=? AND generation=? AND sha=? AND owner=? AND disposition='registered'""",
                            (actor, path, item["generation"], item["sha256"], owner)).rowcount != 1):
                    raise TaskGraphError("parked record changed")
                ledger._event(conn, "continue", path, {"from": owner, "actor": actor})
                if approved is not None:
                    for name in source["records"][path]["members"]:
                        ledger.readmit(conn, actor, path, name, item["baseline"])
                    item.update(owner=actor, generation=item["generation"] + 1)
        return result


def _released(root, host, actor):
    rows = _rows(root, actor, None)
    result = []
    with ledger.connect(root) as conn:
        for row in rows:
            request, owner, path = row["request"], row["owner"], row["path"]
            parked = owner == _parking(root, host, request)
            if not parked and not conn.execute(
                    "SELECT 1 FROM events WHERE path=? AND owner=? AND action='project-recovery'",
                    (path, owner)).fetchone():
                continue
            result.append(dict(request_id=request, locator=records.digest(path.encode())[:12],
                               status="parked" if parked else "check_siblings"))
    return result


def _instruction_time(event):
    # 原生直令明确列出全部任务时无需往返预览。仅可选择在指令之前已登记且
    # 当时到现在没有任何变动的唯一活动领取。同秒无可靠顺序时退回精确预览。
    try:
        instant = datetime.fromisoformat(event["timestamp"])
        if instant.utcoffset() is None or instant.timestamp() > time.time():
            raise ValueError
        second = int(instant.timestamp())
    except (ValueError, TypeError, OverflowError, OSError) as exc:
        raise TaskGraphError("direct recovery requires a verified native timestamp; preview first") from exc
    return second


def _direct(root, actor, targets, rows, event, digest):
    second = _instruction_time(event)
    key = "direct:" + _digest([actor, event["current"]])
    with ledger.connect(root, write=True) as conn:
        if conn.execute("SELECT 1 FROM pending LIMIT 1").fetchone():
            raise TaskGraphError("pending publication prevents direct recovery")
        for owner, request, name in targets:
            active_rows = conn.execute("""SELECT owner,request,path,generation,sha FROM executions
                JOIN registrations USING(path) WHERE task=? AND settled=0 AND disposition='registered'""",
                (name,)).fetchall()
            expected = [r for r in rows if r["owner"] == owner and r["request_id"] == request
                        and any(t["task_id"] == name for t in r["tasks"])]
            if len(active_rows) != 1 or len(expected) != 1:
                raise TaskGraphError("direct recovery requires unique active task IDs")
            item = expected[0]
            if tuple(active_rows[0]) != (owner, request, item["record"], item["generation"], item["sha256"]):
                raise TaskGraphError("direct recovery scope changed")
            last = conn.execute("SELECT MAX(at) FROM events WHERE path=?", (item["record"],)).fetchone()[0]
            if last is None or last >= second:
                raise TaskGraphError("direct recovery requires a newer native instruction; preview first")
        if conn.execute("INSERT OR IGNORE INTO operations VALUES(?,?,?)",
                        (key, actor, ledger.encode(digest))).rowcount != 1:
            raise TaskGraphError("direct recovery instruction already used")


def _authorization(root, actor, digest, event, apply, *, conflict=None):
    # 每个项目内每位 PM 只保留最后一次预览的摘要。原生事件必须严格后于
    # 该预览，前缀和日志节点都不变；相同文本的历史输入不能授权新范围。
    key = "preview:" + actor
    conflict = conflict or ("conflicting previews: wait for a new native user request, then preview one plan "
                "(combine selected releases with --targets) before asking for confirmation")
    with ledger.connect(root, write=not apply) as conn:
        row = conn.execute("SELECT receipt FROM operations WHERE digest=? AND actor=?", (key, actor)).fetchone()
        prior = records.decode(row["receipt"]) if row else None
        if row and (not isinstance(prior, list) or len(prior) != 2):
            raise TaskGraphError("invalid recovery preview receipt")
        if apply:
            if not prior or prior[1] != event["previous"]:
                raise TaskGraphError("missing fresh native user confirmation: preview once and confirm in the next input")
            if prior[0] is None:
                raise TaskGraphError(conflict)
            if prior[0] != digest:
                raise TaskGraphError("scope or snapshot changed: verify the original selection or preview again")
            return
        if prior and prior[1] == event["current"] and prior[0] != digest:
            digest = None
        conn.execute("INSERT OR REPLACE INTO operations VALUES(?,?,?)",
                     (key, actor, ledger.encode([digest, event["current"]])))
    # 必须先提交作废标记再报错，否则事务回滚会使第一份预览仍能被同一句话批准。
    if digest is None:
        raise TaskGraphError(conflict)


def review_history(root, pm, host, actor, scope, *, apply):
    """只允许原 PM 将这一版历史疑点交独立 QA，不授权重新取证或代替 QA 通过。"""
    message = "确认历史差异送审"
    event = _actor(root, pm, host, message if apply else None)
    digest = _digest(scope)
    # 原生用户只确认短语。由同一原 PM 的预览槽核对整组证据，不能用第二份预览替换第一份。
    _authorization(root, actor, digest, event, apply, conflict=(
        "conflicting previews: all choices invalidated; wait for a new native input, then run "
        "writer-to-qa --preview-history for one Writer and finish --apply-history before previewing another"))
    if not apply:
        return dict(status="preview", user_message=message, qa_accepted=False, apply_flag="--apply-history",
                    historical_paths=scope["historical_paths"], delivered_paths=scope["delivered_paths"],
                    repositories=scope["repositories"], next_action="confirm_one_writer_before_another_preview")
    if _actor(root, pm, host, message) != event:
        raise TaskGraphError("native confirmation changed before publication")
    return dict(scope, snapshot=digest, user_event=event["current"])


def review_mount(root, pm, actor, snap, candidates, confirmation):
    """只在原 PM 的登记锁和原件 CAS 内调用。复用项目恢复的原生输入及相邻事件校验。"""
    from lib.hosts.factory import packaged_host

    if len(candidates) != 1:
        raise TaskGraphError("mount recovery requires exactly one unproven legacy link")
    host = packaged_host()
    message = "确认恢复原型挂载保护"
    apply = confirmation is not None
    event = _actor(root, pm, host, message if apply else None)
    with ledger.connect(root) as conn:
        row = conn.execute("""SELECT generation FROM registrations
            WHERE path=? AND creator=? AND owner=? AND sha=? AND settled=0 AND disposition='registered'
            AND NOT EXISTS(SELECT 1 FROM pending WHERE path=?)""",
            (snap.descriptor["path"], actor, actor, snap.descriptor["sha256"], snap.descriptor["path"])).fetchone()
    if not row:
        raise TaskGraphError("mount recovery requires the active original registration and PM")
    scope = dict(candidates[0], actor=actor, generation=row["generation"], record=snap.descriptor["path"],
                 sha256=snap.descriptor["sha256"])
    digest = _digest(scope)
    if apply and digest != confirmation:
        raise TaskGraphError("stale mount recovery confirmation")
    _authorization(root, actor, digest, event, apply)
    if not apply:
        return dict(status="preview", request_id=scope["request_id"], workspace=scope["workspace"],
                    mount=scope["mount"], target_sha256=scope["link"]["target_sha256"],
                    confirm_sha256=digest, user_message=message, qa_accepted=False)
    if _actor(root, pm, host, message) != event:
        raise TaskGraphError("native confirmation changed before publication")
    return dict(scope, snapshot=digest, user_event=event["current"])


def _selection(args):
    """单选和批量只解析一次。清理必须限定三元组，释放另允许按整个请求选择。"""
    fields = {"owner_sha256", "request_id", "task_id"}
    if args.targets is None:
        entries = [{key: getattr(args, key) for key in fields if getattr(args, key) is not None}]
    else:
        if any(getattr(args, key) is not None for key in fields):
            raise TaskGraphError("targets cannot be combined with other selectors")
        body = read_file(dispatch._absolute(args.targets))
        entries = records.decode(body) if body else None
        if not isinstance(entries, list) or not entries:
            raise TaskGraphError("targets requires a nonempty array")
    for row in entries:
        if not isinstance(row, dict) or "request_id" not in row or row.keys() - fields:
            raise TaskGraphError("invalid recovery target")
        request = pool_index.checked_text(row["request_id"], "request-id", 256)
        owner = dispatch._sha(row["owner_sha256"]) if "owner_sha256" in row else None
        task = pool_index.checked_text(row["task_id"], "task-id", 256) if "task_id" in row else None
        yield owner, request, task


def _targets(args):
    if getattr(args, "targets", None) is None:
        return None
    if args.mode not in ("cleanup", "detach"):
        raise TaskGraphError("targets requires cleanup or detach")
    selected = set()
    for key in _selection(args):
        if None in key:
            raise TaskGraphError("target requires owner-sha256, request-id and task-id")
        if key in selected:
            raise TaskGraphError("duplicate recovery target")
        selected.add(key)
    return sorted(selected)


def _inspect_target(root, args, host, actor, request, targets):
    """只读和已授权复核走同一定位。只有 recheck 可结算选中的已撤销任务。"""
    def recheck():
        _identity(root, args.pm_id, host)

    readonly = args.mode == "inspect"
    isolated = _isolated_target(root, host, targets[0], recheck=None if readonly else recheck)
    if isolated:
        return isolated
    with ledger.connect(root, preflight=True):
        rows, retained = _scan(root, host, None, request, targets=targets, readonly=True)
    if readonly:
        return dict(status="eligible" if rows and not retained else "blocked", retained=retained,
                    records=[dict(request_id=r["request_id"], sha256=r["sha256"],
                                  tasks=[dict(task_id=t["task_id"], reason=t["reason"],
                                              paths=len(t["paths"]), locks=len(t["locks"])) for t in r["tasks"]])
                             for r in rows], automatic=[], qa_accepted=False)
    automatic = []
    if rows:
        item, = rows
        proof, = item["tasks"]
        if proof["reason"] != "detached_terminal":
            raise TaskGraphError("recheck requires a prior verified detachment")
        automatic.append(_publish(root, host, actor, item, None, recheck))
    elif len(retained) == 1 and retained[0].get("evidence", {}).get("terminal_detail") == "child_rollout_missing":
        # 仅精确写入口建立观察点；只读检查绝不写入。持原槽锁再次核对撤销与登记。
        owner, _, name = targets[0]
        with pool_index._locked_slot(root, owner) as (index, data):
            row, = [row for row in _rows(root, None, request) if row["owner"] == owner and
                    name in data["records"][row["path"]]["members"]]
            blocked = []
            _, snap = _inspect(root, host, row, index, data, blocked, None, selected={name}, readonly=True)
            if blocked != retained:
                raise TaskGraphError("detachment observation changed")
            task, = [t for t in snap.tasks if t["id"] == name]
            before = dispatch._sha(task["withdrawal"]["reason"].removeprefix("detach:"))
            _, action = _isolation(root, owner, snap, task, before, arm=True)
            retained[0]["evidence"]["isolation"] = action
    return dict(status="cleaned" if automatic else "blocked", records=[], retained=retained,
                automatic=automatic, qa_accepted=False)


def _discover(root, actor, request):
    """只读定位。只返回当前项目可核验的任务标识和状态，绝不导出原件或消息。"""
    result, retained, history = [], [], []
    if ledger.available(root):
        with ledger.connect(root, preflight=True) as conn:
            # 已撤销的历史不重新进入 QA／退出调度。保留失败与返工定位，以供当前 PM
            # 核对原审批、验收与正式新登记，不导出历史原件或执行资料。
            for row in conn.execute("""SELECT path,owner,sha FROM registrations
                    WHERE disposition='abandoned' ORDER BY path"""):
                detail = ledger.isolated(conn, row["path"])
                if detail and (not request or request == detail["request"]):
                    history.append(dict(owner_sha256=row["owner"], request_id=detail["request"],
                        locator=_digest(row["path"])[:12], sha256=row["sha"], history=detail["history"],
                        management_revoked=True, protected=detail["protected"], state="RELEASED",
                        next_action="verify_isolation" if detail["protected"] else "review_original_then_register_new_record"))
            for row in _rows(root, actor, request):
                scope = dict(owner_sha256=row["owner"], request_id=row["request"])
                try:
                    with pool_index._locked_slot(root, row["owner"], shared=True) as (index, data):
                        # 发现只需原件与登记一致。不得读取其他 PM 的私有对话或替它结算。
                        item, snap = _inspect(root, None, row, index, data, [], None, selected=set())
                        tasks = []
                        # 活动任务可以已归还执行位和租约。只投影实际账本，不能按声明路径猜测。
                        protected = {r[0] for r in conn.execute("SELECT task FROM leases WHERE path=?", (row["path"],))}
                        for task in snap.tasks:
                            revoked = ledger.revoked(conn, row["owner"], row["path"], task, row["sha"])
                            tasks.append(dict(task_id=task["id"], state=task["state"], kind=task["task_type"],
                                              revision=task.get("task_revision", 0), management_revoked=revoked,
                                              file_protection=task["id"] in protected))
                        result.append(dict(scope, sha256=item["sha256"], tasks=tasks,
                                           next_action="continue" if all(map(_movable, snap.tasks)) else "inspect"))
                except task_delivery.ERRORS as exc:
                    retained.append(dict(scope, reason=str(exc) if isinstance(exc, _Unverified) else "unavailable_or_changed"))
    return dict(status="blocked" if retained else "observed", records=result, retained=retained,
                released=history, qa_accepted=False)


def run(root, args, host):
    request, confirm = args.request_id, args.confirm_sha256
    apply = getattr(args, "apply", False) or confirm is not None
    detach = args.mode == "detach"
    message = ("确认授权本项目强制解绑所列旧领取" if detach else
               f"确认已停写，授权本项目{'清理并续办' if args.mode == 'continue' else '清理'}所列旧领取")
    actor = records.digest(args.pm_id.encode())
    targets = _targets(args)
    if request is not None:
        pool_index.checked_text(request, "request-id", 256)
    owner, task = args.owner_sha256, args.task_id
    if getattr(args, "discover", False):
        if args.mode != "inspect" or owner or task or apply:
            raise TaskGraphError("discovery accepts only an optional request-id")
        _identity(root, args.pm_id, host)
        return _discover(root, actor, request)
    recheck_only = args.mode == "recheck"
    if owner is not None or task is not None or args.mode == "inspect" or recheck_only:
        if not owner or not task or not request or args.mode == "continue":
            raise TaskGraphError("targeted recovery requires owner-sha256, request-id and task-id together")
        dispatch._sha(owner)
        pool_index.checked_text(task, "task-id", 256)
        targets = [(owner, request, task)]
        if (args.mode == "inspect" or recheck_only) and apply:
            raise TaskGraphError("inspection cannot apply confirmation")
    if detach and not targets:
        raise TaskGraphError("forced detachment requires exact recovery targets")
    if args.mode == "continue" and not request:
        raise TaskGraphError("continuation requires one request-id")
    if confirm is not None:
        dispatch._sha(confirm)
    expected = (message, "确认解绑" if detach else "确认释放") if args.mode != "continue" else (message,)
    if recheck_only or args.mode == "inspect":
        _identity(root, args.pm_id, host)
    else:
        event = _actor(root, args.pm_id, host, expected if apply else None, targets=targets, detach=detach)
    if not ledger.available(root):
        if apply or args.mode == "continue":
            raise TaskGraphError("no registered recovery snapshot")
        retained = [dict(request_id=r, task_id=t, reason="no_matching_active_claim") for _, r, t in targets or ()]
        return dict(status="blocked" if retained else "cleaned", records=[], automatic=[],
                    retained=retained, qa_accepted=False)
    # 精确选择不替其它领取完成中断事务，也不自动归还兄弟的名额。
    if not targets:
        ledger.reconcile(root)
    if recheck_only or args.mode == "inspect":
        return _inspect_target(root, args, host, actor, request, targets)
    scope = dict(project=ledger._identity(root), host=host, actor=actor, request=request, mode=args.mode,
                 targets=targets)
    automatic = []
    if args.mode == "continue" and not _continue(root, host, actor, request, preflight=True):
        return dict(status="blocked", records=[], automatic=[], qa_accepted=False,
                    retained=[dict(request_id=request, reason="unresolved_original_binding")])
    if args.mode == "continue" and not apply:
        # 只有指定请求的全部活动领取已有可复查终态或未签发，才可直接交接。
        # 不把未知、未绑定或已发未读降级为闲置；不将旧实例权限、成果或 QA 转给新 PM。
        candidates, blocked = _scan(root, host, actor, request, detach=True)
        if blocked:
            return dict(status="blocked", records=[], automatic=[], qa_accepted=False, retained=blocked)
        if candidates and all(t["reason"] in {"terminal", "detached_terminal", "unissued"}
                              for row in candidates for t in row["tasks"]):
            for item in candidates:
                automatic.append(_publish(root, host, actor, item, None,
                                          lambda: _actor(root, args.pm_id, host), continuing=True))
            return dict(status="continued", records=_continue(root, host, actor, request), automatic=automatic,
                        retained=[], qa_accepted=False)
    auto = automatic if not apply and not targets and args.mode != "continue" else None
    rows, retained = _scan(root, host, actor, request, auto, targets=targets, detach=detach)
    if args.mode == "continue" and retained:
        return dict(status="blocked", records=[], automatic=[], retained=retained, qa_accepted=False)
    if not apply and args.mode != "continue":
        for item in rows:
            # 先前已授权的解绑，在本次正面验证终态后完成剩余释放。精确模式从不
            # 自动处理未选中的同图兄弟，也不提前取消首次预览中的启动许可。
            eligible = [t for t in item["tasks"] if t["reason"] == "detached_terminal"
                        or not targets and t["reason"] == "unissued"]
            if eligible:
                automatic.append(_publish(root, host, actor, dict(item, tasks=eligible), None,
                                          lambda: _actor(root, args.pm_id, host)))
        if automatic:
            rows, retained = _scan(root, host, actor, request, targets=targets, detach=detach)
            completed = {(r["request_id"], t["task_id"]) for r in automatic if "tasks" in r for t in r["tasks"]}
            retained = [r for r in retained if (r["request_id"], r.get("task_id")) not in completed]
    result = dict(records=rows, automatic=automatic, retained=retained, qa_accepted=False)
    if rows:
        digest = _digest([scope, rows, retained])
        if confirm is not None and confirm != digest:
            raise TaskGraphError("stale project recovery confirmation")
        if event["direct"]:
            if retained:
                raise TaskGraphError("direct recovery requires every selected task to be verified")
            _direct(root, actor, targets, rows, event, digest)
        else:
            _authorization(root, actor, digest, event, apply)
        if not apply:
            return dict(result, status="preview", user_message=message, confirm_sha256=digest,
                        released=[] if targets else _released(root, host, actor))
        approval = dict(snapshot=digest, user_event=event["current"], detach=detach)

        def recheck():
            if _actor(root, args.pm_id, host, expected, targets=targets, detach=detach) != event:
                raise TaskGraphError("native confirmation changed before publication")
            if not event["direct"]:
                _authorization(root, actor, digest, event, True)

        result["records"] = [_publish(root, host, actor, item, approval, recheck) for item in rows]
        for row in rows:
            for t in row["tasks"]:
                if t["reason"] == "stop_unverified":
                    retained.append(dict(request_id=row["request_id"], task_id=t["task_id"],
                                         reason=t["reason"], detail=t["detail"], management_revoked=True,
                                         file_protection=True, next_action="recheck_project_recovery"))
    elif apply:
        raise TaskGraphError("stale or already applied recovery confirmation")
    if args.mode == "continue" and not retained:
        result["records"] = _continue(root, host, actor, request)
        return dict(result, status="continued")
    status = "cleaned"
    if retained:
        status = "partial" if rows or automatic else "blocked"
    return dict(result, status=status, released=[] if targets else _released(root, host, actor))
