"""有审批摘要的请求级维护。不得从实例消失、时间经过或用户提供的终态字符串推断释放。"""

from contextlib import ExitStack
from copy import copy
import os
from pathlib import Path

from lib.harness.dispatch import (
    admission_cli, execution_slots, pool_index, pool_records, pool_storage, resource_ledger as ledger, task_delivery,
)
from lib.harness.qa import document_policy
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


def _paths(conn, request, owner, action):
    rows = [dict(row) for row in conn.execute("""SELECT r.* FROM requests q JOIN registrations r USING(path)
        WHERE q.request=? ORDER BY path""", (request,))]
    if not rows or any(row["owner"] != owner or row["disposition"] != "registered" for row in rows):
        raise TaskGraphError("request has no unique registered owner")
    for row in rows:
        path = row["path"]
        if row["settled"] or conn.execute("SELECT 1 FROM requests WHERE path=? AND request<>?",
                                          (path, request)).fetchone():
            raise TaskGraphError("settled or shared request requires its own original review")
        if conn.execute("SELECT 1 FROM pending WHERE path=?", (path,)).fetchone():
            raise TaskGraphError("recover the pending publication first")
        if action == "takeover":
            ledger.require_idle(conn, path)
        # 同名原件归档后重登会重置代次。基线摘要包含每次登记独有的随机标识，
        # 两种维护操作都在预览和提交事务中绑定它。退役无需打开外部文档文件。
        row["document_binding"] = ledger.bound_document(conn, owner, path, request)
    return rows


def _impact(root, rows, source, index, action, observations, request):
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
        if {task["request_id"] for task in snap.tasks} != {request}:
            raise TaskGraphError("shared request requires its own original review")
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
        item = {"record": path, "sha256": row["sha"], "generation": row["generation"],
                "entry_sha256": _digest(entry), "tasks": impact, "document_binding": row["document_binding"]}
        if action == "takeover":
            # 预览和确认重新核对同一登记前像及工作区，缺证时不能借接管重采。
            checked = document_policy.check(
                root, source, path, snap.tasks, request, snap.source["standards_contract"])
            if checked != row["document_binding"]:
                raise TaskGraphError("document baseline changed during maintenance")
        result.append(item)
    return result, proofs


def _replay(conn, root, raw, scope, digest):
    # 旧确认只能取回仍属本次移交的结果。回转、归档或同名原件重新登记均需新预览。
    result = records.decode(raw)
    transfer = scope["action"] == "takeover"
    if (not isinstance(result, dict) or result.get("scope") != scope
            or result.get("confirmed_sha256") != digest
            or result.get("status") != ("transferred" if transfer else "abandoned")
            or _digest({k: v for k, v in result.items() if k not in ("status", "confirmed_sha256")}) != digest):
        raise TaskGraphError("confirmation scope changed")
    for item in result["records"]:
        path = item["record"]
        if not conn.execute("""SELECT 1 FROM registrations WHERE path=? AND owner=? AND generation=?
                AND disposition=? AND sha=?""", (path, scope["actor"] if transfer else scope["owner"],
                item["generation"] + 1, "registered" if transfer else "abandoned", item["sha256"])).fetchone():
            raise TaskGraphError("maintenance confirmation is stale; inspect current impact")
        if transfer:
            ledger.confirm_document(conn, root, scope["actor"], path, scope["request"], item.get("document_binding"))
        elif ledger.bound_document(conn, scope["owner"], path, scope["request"],
                                   disposition="abandoned") != item.get("document_binding"):
            raise TaskGraphError("maintenance confirmation is stale; inspect current impact")
    return result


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
        admission_cli._sha(confirm)
        with ledger.connect(root) as conn:
            previous = conn.execute("SELECT receipt FROM operations WHERE digest=? AND actor=?",
                                    (confirm, current)).fetchone()
            if previous:
                return _replay(conn, root, previous[0], scope, confirm)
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
            rows = _paths(conn, request, owner, action)
        if destination and (len(slots[actor]["records"]) + len(rows) > pool_index.MAX_RECORDS
                            or any(row["path"] in slots[actor]["records"] for row in rows)):
            raise TaskGraphError("destination inventory is full or already contains this request")
        originals = [Path(row["path"]) for row in rows]
        stack.enter_context(shared_solution_records._locked_directories(pool_records.record_directories(root, originals)))
        impact, proofs = _impact(root, rows, source, files[origin], action, observations, request)
        preview = {"scope": scope, "records": impact, "qa_accepted": False}
        digest = _digest(preview)
        if not confirm:
            return {**preview, "status": "preview", "confirm_sha256": digest}
        if digest != confirm:
            raise TaskGraphError("maintenance confirmation is stale; inspect current impact")
        if destination:
            # 仅传递原件定位与登记边界，不能把旧 PM 的消息、准备、领取或回执当成新授权。
            # 先持久化完整目标索引，账本原子切换前其新增条目不可见。回转按本次原件覆盖旧副本。
            for row in rows:
                path = row["path"]
                entry = source["records"][path]
                slots[actor]["records"][path] = {key: entry[key] for key in
                    ("parent_node", "kind", "request", "members", "title", "footprint", "durable") if key in entry}
            pool_storage.save_json(files[actor], slots[actor])
            if pool_storage.read_private_bytes(files[actor]) != pool_storage.json_body(slots[actor]):
                raise TaskGraphError("destination index changed during maintenance")
        receipt = {**preview, "status": "transferred" if destination else "abandoned", "confirmed_sha256": digest}
        with ledger.connect(root, write=True) as conn:
            if _paths(conn, request, owner, action) != rows:
                raise TaskGraphError("resource generation changed during maintenance")
            for proof in proofs:
                receipt_data = proof.receipt
                target = receipt_data["target"]
                if not conn.execute("""SELECT 1 FROM executions WHERE path=? AND task=? AND slot='released'
                        AND basis=? AND instance=?""", (target["record"], target["task_id"],
                        receipt_data["claim"]["previous_sha256"], ledger.encode(receipt_data["agent_ref"]))).fetchone():
                    raise TaskGraphError("terminal execution reservation changed")
                proof.recheck()
            for row, item in zip(rows, impact, strict=True):
                path = row["path"]
                if records.digest(records.read_record(Path(path), root=root)) != row["sha"]:
                    raise TaskGraphError("original changed during maintenance")
                if destination:
                    ledger.confirm_document(conn, root, owner, path, request, item["document_binding"])
                else:
                    conn.execute("DELETE FROM leases WHERE path=?", (path,))
                    conn.execute("DELETE FROM executions WHERE path=?", (path,))
                    conn.execute("DELETE FROM requests WHERE path=?", (path,))
                conn.execute("""UPDATE registrations SET owner=?, disposition=?, generation=generation+1
                                WHERE path=?""", (destination or owner, "registered" if destination else "abandoned", path))
                ledger._event(conn, action, path, {"approval": digest, "from": owner, "actor": current})
            conn.execute("INSERT INTO operations VALUES(?,?,?)", (digest, current, ledger.encode(receipt)))
        return receipt
