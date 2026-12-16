"""有审批摘要的请求级维护。不得从实例消失、时间经过或用户提供的终态字符串推断释放。"""

from contextlib import ExitStack
from copy import copy
import json
import os
from pathlib import Path

from lib.harness.dispatch import execution_slots, pool_index, pool_records, resource_ledger as ledger, task_delivery
from lib.runtime.platform_fs import directory_lock
from lib.harness.dispatch.continuation import active
from lib.harness.settlement.closeout import closeout_host
from lib.harness.task_graph import records, shared_solution_records
from lib.harness.task_graph.model import TaskGraphError


def arguments(sub, common):
    query = sub.add_parser("inspect", parents=[common], help="只读查看活动执行、租约和未完成发布")
    query.add_argument("--request-id")
    for name in ("takeover", "abandon"):
        command = sub.add_parser(name, parents=[common], help="先预览请求所有原件，再带同一摘要确认")
        command.add_argument("--request-id", required=True)
        command.add_argument("--from-pm-id", required=name == "takeover")
        command.add_argument("--reason", required=True)
        command.add_argument("--confirm-sha256")


def _digest(data):
    return records.digest(ledger.encode(data).encode())


def _paths(conn, request, owner):
    rows = list(conn.execute("""SELECT r.* FROM requests q JOIN registrations r USING(path)
        WHERE q.request=? ORDER BY path""", (request,)))
    if not rows or any(row["owner"] != owner or row["disposition"] != "registered" for row in rows):
        raise TaskGraphError("request has no unique registered owner")
    for row in rows:
        path = row["path"]
        if row["settled"] or conn.execute("SELECT 1 FROM requests WHERE path=? AND request<>?",
                                          (path, request)).fetchone():
            raise TaskGraphError("settled or shared request requires its own original review")
        if conn.execute("SELECT 1 FROM pending WHERE path=?", (path,)).fetchone():
            raise TaskGraphError("recover the pending publication first")
    return [dict(r) for r in rows]


def _impact(root, rows, source, index, action, observations):
    result, proofs = [], []
    for row in rows:
        path = row["path"]
        entry = pool_index.require_entry(source["records"], path)
        pool_records.verify_persisted_entry(root, path, entry)
        snap = pool_records.snapshot(root, path, row["sha"])
        pool_records.check_binding(entry, snap)
        footprint = pool_records.occupancy_footprint(snap)
        if footprint["external_paths"] or footprint["external_locks"] or entry.get("preparations"):
            raise TaskGraphError("resolve external occupancy and preparations first")
        if action == "takeover" and (entry.get("claims") or entry.get("prototype_claim")):
            raise TaskGraphError("native claims cannot be transferred to a different PM")
        impact = []
        for task in snap.tasks:
            name = task["id"]
            item = {"task": name, "state": task["state"], "paths": task.get("owned_paths", []),
                    "locks": task.get("semantic_locks", []), "agent": task.get("agent_ref")}
            if active(task):
                proof = observations.get((path, name))
                if (action != "abandon" or not proof or proof.record_sha != row["sha"]
                        or proof.receipt["claim"] != entry.get("claims", {}).get(name)
                        or proof.receipt["resumed"]):
                    raise TaskGraphError("active execution requires verified original terminal release")
                # 观察在 PM 锁外完成。续派可不改任务原件，必须在锁内比对最新签名回执。
                ref = task["agent_ref"]
                grant = task_delivery._read(index, ref)
                if (execution_slots._receipt(index, proof.receipt["target"], ref) != proof.receipt
                        or not grant or not grant["accepted"] or grant["commitment"] != proof.receipt["delivery"]):
                    raise TaskGraphError("execution resumed or delivery changed during maintenance")
                item["terminal_sha256"] = proof.receipt["execution_sha256"]
                proofs.append(proof)
            elif task.get("agent_ref") and (action == "takeover" or not task.get("agent_retired")):
                raise TaskGraphError("close the original native instance before maintenance")
            impact.append(item)
        result.append({"record": path, "sha256": row["sha"], "generation": row["generation"],
                       "entry_sha256": _digest(entry), "tasks": impact})
    return result, proofs


def maintain(root, args, installed):
    if args.command == "inspect":
        return ledger.inspect(root, args.request_id)
    action = args.command
    if action not in ("takeover", "abandon"):
        raise TaskGraphError("invalid maintenance action")
    actor, origin = args.pm_id, args.from_pm_id or args.pm_id
    host, native = closeout_host(actor, installed)
    closeout_host(origin)
    if host != "codex" or os.environ.get("CODEX_THREAD_ID") != native:
        raise TaskGraphError("maintenance requires the current native Codex PM thread")
    if action == "takeover" and actor == origin:
        raise TaskGraphError("takeover requires a different PM")
    reason = pool_index.checked_text(args.reason, "reason", 1024)
    request = pool_index.checked_text(args.request_id, "request-id", 256)
    owner, current = (records.digest(v.encode()) for v in (origin, actor))
    destination = current if action == "takeover" else None
    scope = dict(action=action, project=str(root), owner=owner, actor=current, request=request, reason=reason)
    confirm = args.confirm_sha256
    if confirm:
        with ledger.connect(root) as conn:
            previous = conn.execute("SELECT receipt FROM operations WHERE digest=? AND actor=?",
                                    (confirm, current)).fetchone()
            if previous:
                result = json.loads(previous[0])
                if result["scope"] != scope:
                    raise TaskGraphError("confirmation scope changed")
                return result
        if destination:
            # 不允许无效确认先创建新 PM 槽。获取写锁后仍重新核对完整预览。
            query = copy(args)
            query.confirm_sha256 = None
            if maintain(root, query, installed)["confirm_sha256"] != confirm:
                raise TaskGraphError("maintenance confirmation is stale; inspect current impact")
    observations = execution_slots.inspect_releases(root, origin) if actor == origin else {}
    with ExitStack() as stack:
        slots, files = {}, {}
        for pm in sorted({actor, origin}):
            files[pm], slots[pm] = stack.enter_context(pool_index.locked_index(
                root, pm, create=bool(confirm and destination and pm == actor), shared=not confirm))
        stack.enter_context(directory_lock(root, "project-task-pool-inventory", shared=not confirm))
        source = slots[origin]
        with ledger.connect(root) as conn:
            rows = _paths(conn, request, owner)
        if destination and (len(slots[actor]["records"]) + len(rows) > pool_index.MAX_RECORDS
                            or any(row["path"] in slots[actor]["records"] for row in rows)):
            raise TaskGraphError("destination inventory is full or already contains this request")
        originals = [Path(row["path"]) for row in rows]
        stack.enter_context(shared_solution_records._locked_directories(pool_records.record_directories(root, originals)))
        impact, proofs = _impact(root, rows, source, files[origin], action, observations)
        preview = {"scope": scope, "records": impact, "qa_accepted": False}
        digest = _digest(preview)
        if not confirm:
            return {**preview, "status": "preview", "confirm_sha256": digest}
        if digest != confirm:
            raise TaskGraphError("maintenance confirmation is stale; inspect current impact")
        if destination:
            # 回转时先落盘当前经过排除的视图，防止旧条目遮蔽更新后的接管内容。
            from lib.harness.dispatch import pool_storage
            pool_storage.save_json(files[actor], slots[actor])
        receipt = {**preview, "status": "transferred" if destination else "abandoned", "confirmed_sha256": digest}
        with ledger.connect(root, write=True) as conn:
            if _paths(conn, request, owner) != rows:
                raise TaskGraphError("resource generation changed during maintenance")
            for proof in proofs:
                receipt_data = proof.receipt
                target = receipt_data["target"]
                if not conn.execute("""SELECT 1 FROM executions WHERE path=? AND task=? AND slot='released'
                        AND basis=? AND instance=?""", (target["record"], target["task_id"],
                        receipt_data["claim"]["previous_sha256"], ledger.encode(receipt_data["agent_ref"]))).fetchone():
                    raise TaskGraphError("terminal execution reservation changed")
                proof.recheck()
            for row in rows:
                path = row["path"]
                if records.digest(records.read_record(Path(path), root=root)) != row["sha"]:
                    raise TaskGraphError("original changed during maintenance")
                if not destination:
                    conn.execute("DELETE FROM leases WHERE path=?", (path,))
                    conn.execute("DELETE FROM executions WHERE path=?", (path,))
                    conn.execute("DELETE FROM requests WHERE path=?", (path,))
                conn.execute("""UPDATE registrations SET owner=?, disposition=?, generation=generation+1
                                WHERE path=?""", (destination or owner, "registered" if destination else "abandoned", path))
                entry = source["records"][path]
                conn.execute("INSERT OR IGNORE INTO excluded VALUES(?,?)", (owner, path))
                if destination:
                    conn.execute("DELETE FROM excluded WHERE owner=? AND path=?", (destination, path))
                conn.execute("INSERT OR REPLACE INTO assignments VALUES(?,?,?)",
                             (path, destination, ledger.encode(entry) if destination else None))
                ledger._event(conn, action, path, {"approval": digest, "from": owner, "actor": current})
            conn.execute("INSERT INTO operations VALUES(?,?,?)", (digest, current, ledger.encode(receipt)))
        return receipt
