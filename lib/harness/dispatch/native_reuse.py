"""在原 PM 的领取锁内为新任务保留已验收的同职责原生实例。"""

import os
import stat
from pathlib import Path

from lib.delivery import writer_native_receipts as native
from lib.harness.dispatch import task_delivery
from lib.harness.dispatch.continuation import active
from lib.harness.settlement import closeout
from lib.harness.qa import batches
from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError, delivery_complete


def reservation(index, data, snap, task):
    from lib.harness.dispatch import task_pool

    path = snap.descriptor["path"]
    claim = data["records"][path].get("claims", {}).get(task["id"])
    if not claim or claim["previous_sha256"] != task.get("claim_basis_sha256"):
        return None
    preparation = task_pool.read_writer_preparation(index, claim)
    return preparation and preparation.get("reuse")


def _claude_final(owner, agent, workspace):
    """只读系统账户中已绑定子实例的末条原生答复。SDK 通知摘要或 PM 提供的文件不能代替它。"""
    from lib.harness.dispatch import host_events
    from lib.runtime.safe_text import open_file

    parent = host_events._prepared_parent("claude", owner)
    if Path(agent).name != agent or agent in {".", ".."}:
        raise TaskGraphError("invalid Claude child identity")
    child = parent.parent / owner / "subagents" / f"agent-{agent}.jsonl"
    with open_file(child) as stream:
        if stream is None:
            raise TaskGraphError("missing Claude child log")
        before = os.fstat(stream.fileno())
        if before.st_uid != os.getuid() or stat.S_IMODE(before.st_mode) & 0o022:
            raise TaskGraphError("untrusted Claude child log")
        stream.seek(max(0, before.st_size - native.MAX_LINE))
        tail = stream.read(native.MAX_LINE)
        after = child.lstat()
        if (not tail.endswith(b"\n") or (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
                != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)):
            raise TaskGraphError("await a stable Claude child result")
    row = records.decode(tail.splitlines()[-1])
    message = row["message"]
    if (row["type"] != "assistant" or row["agentId"] != agent or row["sessionId"] != owner
            or row["isSidechain"] is not True or row["cwd"] != str(workspace)
            or message["role"] != "assistant" or message["stop_reason"] != "end_turn"):
        raise TaskGraphError("await the bound Claude child completion")
    text, = [item["text"] for item in message["content"] if item["type"] == "text"]
    if not text or text.strip() == "READY" or not row["uuid"]:
        raise TaskGraphError("require a substantive Claude delivery")
    return {"event": records.digest(text.encode()), "turn": row["uuid"]}


def _uuid_wait(owner, thread, terminal):
    """v1 的 send_input 回包可含上轮结果。只采纳本次派发之后的同实例 wait。"""
    from lib.harness.dispatch import codex_v1, host_events

    parent = host_events._prepared_parent("codex", owner)
    completed = None
    def inspect(number, row):
        nonlocal completed
        item = codex_v1.activity(row)
        if thread not in item.get("receiver_thread_ids", []):
            return
        completed = None
        if item.get("tool") == "wait" and item.get("status") == "completed" and item.get("sender_thread_id") == owner:
            state = item["agents_states"].get(thread)
            if isinstance(state, dict):
                completed = state.get("completed")

    host_events._native_events(parent, inspect)
    if not completed or records.digest(completed.encode()) != terminal["answer"]:
        raise TaskGraphError("require the latest bound Codex wait result")


def result_terminal(pm_id, workspace, ref, grant, evidence):
    from lib.harness.dispatch import host_events

    owner = pm_id.partition(":")[2]
    if ref["host"] == "claude":
        proof = _claude_final(owner, ref["agent_id"], workspace)
        if proof["event"] == evidence["sha256"]:
            return proof
    else:
        thread = grant["facts"]["thread"]
        path, = host_events._child_rollouts(thread)
        text, latest = native.codex_completed_turn(path, owner, ref["agent_id"], workspace)
        if (text and not text.startswith("## Native startup") and latest["turn_id"]
                and evidence["sha256"] in {latest["event_sha256"], records.digest(text.encode())}):
            return {"thread": thread, "turn": latest["turn_id"], "event": latest["event_sha256"],
                    "answer": records.digest(text.encode())}
    raise TaskGraphError("require the exact latest native result of this delivery")


def _terminal(root, pm_id, index, data, target, task, grant, workspace):
    from lib.harness.dispatch import host_events, qa_settlement, task_pool, writer_to_qa
    from lib.harness.settlement.result import SETTLEMENT_PREFIX

    ref = task["agent_ref"]
    if task["task_type"] == "writer":
        seal = writer_to_qa._read_seal(index, writer_to_qa._delivery_identity(root, pm_id, target, task))
        if seal["entry"] not in task["acceptance_evidence"]:
            return None
        proof = records.decode(seal["entry"].removeprefix(writer_to_qa.BUILD_PREFIX).encode())["native_result"]
    elif batches.completed(task):
        receipt = task["qa_batch_receipts"][-1]
        proof = qa_settlement._read_seal(index, receipt["identity"])["native"]
    elif task["task_type"] == "qa":
        proof = qa_settlement.retired_seal(root, pm_id, index, Path(target["record"]), task)["native"]
    else:
        result = records.decode(task["acceptance_evidence"][-1].removeprefix(SETTLEMENT_PREFIX).encode())
        if result["task_pack"] != grant["facts"]["formal"] or result["agent_ref"] != ref:
            return None
        return result_terminal(pm_id, workspace, ref, grant, result["completion"]["evidence"])

    if ref["host"] == "claude":
        state, event, facts, _ = task_pool._claude_delivery_event(root, pm_id, index, data, target, task)
        if proof and (facts["batch_id"] != proof["batch_id"] or event["sequence"] != proof["sequence"]):
            return None
        if state["launch"] and not task_pool._claude_terminal_state(index, target):
            return None
        return {"batch": facts["batch_id"], "sequence": event["sequence"]}
    thread = grant["facts"]["thread"]
    if "authorization" not in grant or not thread:
        return None
    path, = host_events._child_rollouts(thread)
    text, latest = native.codex_completed_turn(path, pm_id.partition(":")[2], ref["agent_id"], workspace)
    if not text or text.startswith("## Native startup") or proof and proof != latest:
        return None
    return {"thread": thread, "turn": latest["turn_id"], "event": latest["event_sha256"],
            "answer": records.digest(text.encode())}


def choose(root, pm_id, index, data, snapshots, selected, task, launch):
    """原件、原签收和原生最新终态三者同时成立才可续派。没有空闲证据则保留正常新建。"""
    from lib.harness.dispatch import task_pool

    host, _ = closeout.closeout_host(pm_id)
    if host not in {"codex", "claude"}:
        return None
    workspace = Path(selected.descriptor["execution_roots"][task["id"]])
    tails = {}
    # 已返工的原领取可以是当前授权，却不再是历史尾端。只沿已核验的私有链追加。
    list(history(index, data, snapshots, tails=tails))
    busy, candidates = set(), []
    for snap in snapshots:
        for old in snap.tasks:
            if snap.descriptor["path"] == selected.descriptor["path"] and task["id"] == old["id"]:
                continue
            ref = old.get("agent_ref")
            if not ref:
                if active(old) and (reserved := reservation(index, data, snap, old)):
                    busy.add(reserved["agent_ref"]["agent_id"])
                continue
            if (not (delivery_complete(old["task_type"], old["state"]) or batches.completed(old))
                    or old.get("agent_retired") or old.get("withdrawal")):
                busy.add(ref["agent_id"])
                continue
            if (bool(old.get("qa_batch_parent")) == bool(task.get("qa_batch_parent"))
                    and ref["host"] == old.get("native_creation_host") == host
                    and old["task_type"] == task["task_type"] and old["role"] == task["role"]
                    and Path(snap.descriptor["execution_roots"][old["id"]]) == workspace):
                candidates.append((snap, old, ref))

    for snap, old, ref in candidates:
        if ref["agent_id"] in busy:
            continue
        path = snap.descriptor["path"]
        target = {"record": path, "request_id": old["request_id"], "task_id": old["id"]}
        try:
            grant = task_delivery._read(index, ref)
            if not grant or not grant["accepted"]:
                continue
            facts = grant["facts"]
            identity = facts["identity"]
            if identity["target"] != target:
                continue
            claim = task_pool._original_claim(data["records"], target, None, action="reuse")
            prepared = task_pool.read_writer_preparation(index, claim)
            batch = batches.completed(old)
            if batch and not batches.current(snap.source, old, old["qa_batch_receipts"][-1], root=root, record_path=Path(path)):
                continue
            same_request = task["request_id"] == old["request_id"] and path == selected.descriptor["path"]
            if (not prepared or launch is not None and prepared["launch"] != launch
                    or not batch and facts["revision"] != [old.get("task_revision"), old.get("qa_review_revision")]
                    or claim["previous_sha256"] != old["claim_basis_sha256"]
                    or identity != {**task_pool._index_scope(root, data["pm"]), "target": target,
                                    "claim": claim, "agent_ref": ref, "role": old["role"],
                                    "source": task_delivery.claim_source(index, target, claim, old, host)}
                    or not same_request and closeout.accepted(root, closeout.request_tasks(snapshots, old["request_id"]))):
                continue
            # 同一原件只验一次；Light 等完整包与正式包不同仍逐份核验。
            packs = [facts["complete"]]
            if facts["formal"] != packs[0]:
                packs.append(facts["formal"])
            for pack in packs:
                if records.digest(records.read_record(closeout.evidence_path(pack))) != pack["sha256"]:
                    raise TaskGraphError("accepted original pack changed")
            terminal = _terminal(root, pm_id, index, data, target, old, grant, workspace)
            if terminal:
                # 首次创建的物理依据始终指向同一实例。后续任务另持领取与签名，不承接启动许可。
                origin = (prepared.get("reuse") or {}).get("origin") or {
                    "claim": claim, "alias": old["agent_alias"]}
                if host == "codex" and ref["agent_id"].startswith("/"):
                    from lib.harness.dispatch import execution_slots
                    execution_slots.observe(root, pm_id, index, claim, snap, old, grant)
                elif host == "codex":
                    _uuid_wait(pm_id.partition(":")[2], ref["agent_id"], terminal)
                prior = {"origin": origin, "agent_ref": ref, "previous": target, "delivery": grant["commitment"],
                         "terminal": terminal, "claim": claim["previous_sha256"]}
                tail = tails.get((host, ref["agent_id"]))
                if tail and tail["previous"] != target:
                    prior["history_tail"] = tail
                return prior
        except (IndexError, AttributeError, *task_delivery.ERRORS):
            # 候选不可验证不影响无关实例。已预约的绑定会比对完整预约，不会转为创建。
            continue
    return None


def history(index, data, snapshots, *, tails=None):
    """只有池内原领取所固定的前驱可作为历史重复引用。普通清单仍禁止重复身份。"""
    grouped = {}
    for snap in snapshots:
        for task in snap.tasks:
            if ref := task.get("agent_ref"):
                grouped.setdefault((ref["host"], ref["agent_id"]), []).append((snap, task))
    for identity, rows in grouped.items():
        if len(rows) < 2:
            continue
        linked = {}
        members = {}
        for snap, task in rows:
            key = snap.descriptor["path"], task["id"]
            members[key] = task
            prior = reservation(index, data, snap, task)
            if not prior:
                continue
            edge = prior.get("history_tail", prior)
            predecessor = edge["previous"]
            old = predecessor["record"], predecessor["task_id"]
            if prior["agent_ref"] != task["agent_ref"] or old in linked:
                raise TaskGraphError("duplicate native reuse successor")
            linked[old] = key, edge["claim"]
        # 每一条历史边都须有被原领取固定的私有准备文件。返工可唤醒链中较早
        # 的任务，故不能总把最后派发者当作执行者。至多一个成员能持有当前执行权。
        roots = members.keys() - {key for key, _ in linked.values()}
        if len(roots) != 1:
            raise TaskGraphError("agent_ref is shared across authoritative records, including history")
        key, = roots
        history_keys = set()
        for _ in range(len(rows) - 1):
            if key not in linked or linked[key][1] != members[key].get("claim_basis_sha256"):
                raise TaskGraphError("native reuse requires the original serial claim chain")
            history_keys.add(key)
            key = linked[key][0]
        if len(history_keys) != len(rows) - 1 or key in history_keys:
            raise TaskGraphError("invalid native reuse history")
        unfinished = [member for member, task in members.items()
                      if not delivery_complete(task["task_type"], task["state"]) and not batches.completed(task)]
        if len(unfinished) > 1:
            raise TaskGraphError("native instance has more than one unfinished binding")
        if tails is not None:
            tails[identity] = {"previous": {"record": key[0], "task_id": key[1],
                                             "request_id": members[key]["request_id"]},
                               "claim": members[key]["claim_basis_sha256"]}
        yield from members.keys() - {unfinished[0] if unfinished else key}


def deliver(root, pm_id, receipt, policy, prior):
    from lib.harness.dispatch import task_pool

    ref = prior["agent_ref"]
    host = ref["host"]
    if not task_pool.current_native_pm(root, pm_id, host):
        raise TaskGraphError("reuse requires the original native PM")
    target = receipt["target"]
    _, result = task_pool._bind_claim(root, pm_id, target, ref, policy, receipt, reuse=prior)
    # 复用跳过了创建分支的 _pack。新请求仍需要独立的原始交接目录，
    # 必须在 Claude arming 及两端私有交付前通过原宿主策略建立。
    from lib.hosts.factory import handoff_policy
    records.scratch_workspace(root, target["request_id"], handoff=handoff_policy(host))
    if host == "claude":
        task_pool.arm_claude_observation(root, pm_id, target, result["sha256"])
    # 只能在原件 CAS 提交后切换授权。不复制凭据，丢失输出只允许回查原交付。
    issued = task_delivery.issue_bound(root, pm_id, result, installed=host, reuse=prior)
    if "delivery_command" in issued or "delivery_credential" in issued:
        issued["next_action"] = ("SendMessage" if host == "claude" else
                                 "followup_task" if ref["agent_id"].startswith("/") else "send_input")
    else:
        issued.setdefault("next_action", "recheck_original_bound_delivery")
    return {**issued, "reuse": True, "record_sha256": result["sha256"]}
