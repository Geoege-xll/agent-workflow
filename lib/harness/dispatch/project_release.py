"""当前项目显式释放。健康原件沿用 project-recovery，损坏原件只撤销账本授权。"""

from contextlib import ExitStack
from pathlib import Path

from lib.harness.dispatch import (
    admission_cli, pool_index, pool_records, pool_storage, project_recovery as recovery,
    resource_ledger as ledger, state_contract, task_delivery, task_pool,
)
from lib.harness.dispatch.continuation import active
from lib.harness.dispatch.pool_control import _digest
from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError


def _inventory(conn, request, owner):
    # SQL 参数只缩小当前物理项目内的登记。无原 PM 会话时仍以账本中的任务和租约为准。
    return [dict(row) for row in conn.execute("""
        SELECT r.*, q.request, (SELECT COUNT(*) FROM requests WHERE path=r.path) AS members
        FROM registrations r JOIN requests q USING(path)
        WHERE disposition='registered' AND settled=0 AND (? IS NULL OR owner=?)
            AND (? IS NULL OR request=?) ORDER BY q.request,r.path""", (owner, owner, request, request))]


def _resources(conn, path):
    return {table: [dict(r) for r in conn.execute(f"SELECT * FROM {table} WHERE path=? ORDER BY task", (path,))]
            for table in ("executions", "leases")}


def _boot(root, lease):
    workspace = Path(lease["workspace"])
    try:
        if workspace.resolve(strict=True) == workspace and pool_storage.node_identity(workspace) == records.decode(lease["node"]):
            return recovery._boot_identity(root, workspace)
    except (OSError, ValueError):
        pass
    return None


def _isolated_review(root, host, row, selected):
    """隔离期间只按原登记和原签收复核。文件丢失、时间和用户自报都不能解除保护。"""
    path, owner, detail = row["path"], row["owner"], row["detail"]
    proofs = {}
    for lease in row["resources"]["leases"]:
        name = lease["task"]
        if selected and name != selected:
            continue
        prior = detail["boot"].get(name)
        current = _boot(root, lease)
        if prior and current and current != prior:
            proofs[name] = current
            continue
        try:
            slot = pool_storage.project_pool(root) / admission_cli._sha(owner)
            with pool_storage.state_directory(slot, create=False), pool_storage.pm_pool_lock(slot, shared=True):
                index = slot / "index.json"
                body = pool_storage.read_private_bytes(slot / ("recovery-index-" + detail["index_sha"] + ".json"))
                if not body or records.digest(body) != detail["index_sha"]:
                    continue
                data = pool_index._decode_index(body, pool_index.index_scope(root, owner), selected={path})
                entry = data["records"][path]
                pool_records.verify_persisted_entry(root, path, entry)
                snap = pool_records.snapshot(root, path, row["sha"], validate_snapshot=state_contract._validate_record)
                pool_records.check_binding(entry, snap)
                task, = [t for t in snap.tasks if t["id"] == name]
                proof = recovery._candidate(root, host, index, data, snap, task, None, detach=True, historical=True)
                if proof["reason"] in {"terminal", "unbound", "unissued", "unread"}:
                    proofs[name] = _digest(proof)
        except task_delivery.ERRORS:
            continue
    return proofs


def _revisit(root, host, row, selected, recheck):
    proofs = _isolated_review(root, host, row, selected)
    if proofs != row["proofs"]:
        raise TaskGraphError("isolation evidence changed")
    if proofs:
        recheck()
        with ledger.connect(root, write=True) as conn:
            path = row["path"]
            if ledger.isolated(conn, path) != row["detail"]:
                raise TaskGraphError("isolation generation changed")
            for name in proofs:
                conn.execute("DELETE FROM leases WHERE path=? AND task=?", (path, name))
            conn.execute("UPDATE registrations SET generation=generation+1 WHERE path=?", (path,))
            ledger._event(conn, "isolate", path, dict(row["detail"], protected=row["protected"], verified=proofs))


def _impact(root, host, row, resources, selected, pending):
    path, owner, request = row["path"], row["owner"], row["request"]
    if pending or (row["members"] != 1 and "requests" not in row):
        return dict(action="blocked", reason="pending_publication" if pending else "shared_record")
    parked = owner == recovery._parking(root, host, request)
    blocked = []
    safe = set()
    try:
        with pool_index._locked_slot(root, owner, shared=True) as (index, data):
            item, snap = recovery._inspect(root, host, row, index, data, blocked, None,
                selected={selected} if selected else None, detach=True, release=True)
            preparations = data["records"][path].get("preparations", {})
            safe = {t["task_id"] for t in item["tasks"] if t["reason"] in {"unbound", "read_only"}}
            if selected and not any(t["id"] == selected for t in snap.tasks):
                return None
            partial = bool(selected and len(snap.tasks) > 1)
            if parked:
                return dict(action="parked", item=item, partial=partial)
            # 只处理当前签发。已提交独立结果、旧版 QA FAIL 等不允许直接更换原签收身份。
            history = [dict(task_id=t["id"], state=t["state"]) for t in snap.tasks if
                       not active(t) and not recovery._movable(t)]
            if not item["tasks"] and any(b.get("management_revoked") for b in blocked):
                return dict(action="blocked", reason="recheck_project_recovery",
                            protected=[b["task_id"] for b in blocked if b.get("management_revoked")])
            if not blocked and (selected or not history):
                fenced = False
                if selected and not item["tasks"]:
                    with ledger.connect(root) as conn:
                        fenced = ledger.fenced(conn, owner, path, selected, item["baseline"])
                # prepare-only 不改原件或账本。私有索引变更与直令同秒时也退回精确预览。
                return dict(action="release", item=item, partial=partial, history=history, fenced=fenced,
                            preparations=sorted(preparations), intent_at=int(index.stat().st_ctime) if preparations else 0)
            reason = blocked[0]["reason"] if blocked else "historical_binding"
    except pool_index.PMIndexBusy:
        return dict(action="blocked", reason="pm_busy")
    except task_delivery.ERRORS as exc:
        reason = str(exc) if isinstance(exc, recovery._Unverified) else "unavailable_or_changed"
        history = []
    if selected or parked:
        return dict(action="blocked", reason=reason)
    # 原件损坏、旧签收缺失等情况下不修复、不重签原件。只读角色无写权限。
    # 未绑定 Writer 也可能由 PM 持有特许，不把 reserved 或 released 当作停写。
    writers = {e["task"] for e in resources["executions"] if e["kind"] not in ("qa", "read_only", "evidence")}
    protected = sorted(l["task"] for l in resources["leases"] if not l["task"] or l["task"] in writers - safe)
    index = pool_storage.project_pool(root) / admission_cli._sha(owner) / "index.json"
    original = pool_storage.read_private_bytes(index) if index.parent.exists() else None
    return dict(action="isolate", reason=reason, protected=protected, history=history,
                index_sha=records.digest(original) if original is not None else None,
                intent_at=int(index.stat().st_ctime) if original is not None else 0)


def _snapshot(root, host, request, owner, selected):
    with ledger.connect(root) as conn:
        rows = _inventory(conn, request, owner)
        # 完整授权按原件处理一次。只有业务请求持有文档基线，讨论项不生成新授权。
        if not request:
            grouped = {}
            for row in rows:
                path = row["path"]
                first = grouped.setdefault(path, row)
                if row["members"] > 1:
                    first.setdefault("requests", []).append(row["request"])
            rows = list(grouped.values())
            for row in rows:
                if "requests" in row and ledger._has_baselines(conn):
                    bound = [r[0] for r in conn.execute(
                        "SELECT request FROM registration_baselines WHERE path=?", (row["path"],))]
                    if len(bound) == 1 and bound[0] in row["requests"]:
                        row["request"] = bound[0]
        resources = {r["path"]: _resources(conn, r["path"]) for r in rows}
        pending = [dict(r) for r in conn.execute("SELECT * FROM pending ORDER BY path")]
        isolated = []
        for r in conn.execute("""SELECT * FROM registrations WHERE disposition='abandoned'
                AND (? IS NULL OR owner=?) AND path IN (SELECT path FROM leases) ORDER BY path""", (owner, owner)):
            detail = ledger.isolated(conn, r["path"])
            if detail and (not request or detail["request"] == request) and (not selected or selected in detail["protected"]):
                isolated.append(dict(r, request=detail["request"], detail=detail, action="recheck",
                                     resources=_resources(conn, r["path"])))
    plan = []
    for row in rows:
        path = row["path"]
        impact = _impact(root, host, row, resources[path], selected, any(p["path"] == path for p in pending))
        if impact is not None:
            if selected and impact["action"] in ("release", "parked") and len(rows) > 1:
                impact["partial"] = True
            plan.append(dict(row, resources=resources[path], **impact))
    for row in isolated:
        row["proofs"] = _isolated_review(root, host, row, selected)
        row["protected"] = sorted(set(row["detail"]["protected"]) - row["proofs"].keys())
        plan.append(row)
    if selected and len(plan) != 1:
        raise TaskGraphError("task release requires exactly one registered task")
    return plan, pending


def _isolate(root, row, approval, recheck):
    # 索引本身可能丢失或不可解析，仍获取原槽排他锁，防止与已在途的取包交错。
    # 槽不存在时 ledger.registered_owners 仍阻止普通入口按空槽重建。
    path, owner = row["path"], row["owner"]
    slot = pool_storage.project_pool(root) / admission_cli._sha(owner)
    with ExitStack() as stack:
        try:
            stack.enter_context(pool_storage.state_directory(slot, create=False))
        except FileNotFoundError:
            pass
        else:
            stack.enter_context(pool_storage.pm_pool_lock(slot))
        original = pool_storage.read_private_bytes(slot / "index.json") if slot.exists() else None
        index_sha = records.digest(original) if original is not None else None
        if index_sha != row["index_sha"]:
            raise TaskGraphError("isolation index changed")
        if original is not None:
            backup = slot / ("recovery-index-" + index_sha + ".json")
            if pool_storage.read_private_bytes(backup) is None:
                pool_storage.store_bytes(backup, original)
            if pool_storage.read_private_bytes(backup) != original:
                raise TaskGraphError("isolation index preimage changed")
        boots = {r["task"]: _boot(root, r) for r in row["resources"]["leases"] if r["task"] in row["protected"]}
        recheck()
        with ledger.connect(root, write=True) as conn:
            current = next((r for r in _inventory(conn, row["request"], owner) if r["path"] == path), None)
            if (not current or any(row[k] != v for k, v in current.items())
                    or conn.execute("SELECT 1 FROM pending WHERE path=?", (path,)).fetchone()
                    or _resources(conn, path) != row["resources"]):
                raise TaskGraphError("stale project release")
            for lease in row["resources"]["leases"]:
                if lease["task"] not in row["protected"]:
                    conn.execute("DELETE FROM leases WHERE path=? AND task=?", (path, lease["task"]))
            conn.execute("DELETE FROM executions WHERE path=?", (path,))
            conn.execute("DELETE FROM requests WHERE path=?", (path,))
            conn.execute("""UPDATE registrations SET disposition='abandoned',generation=generation+1
                            WHERE path=?""", (path,))
            ledger._event(conn, "isolate", path, dict(approval=approval, request=row["request"],
                protected=row["protected"], boot=boots, resources=row["resources"], reason=row["reason"],
                index_sha=index_sha, history=row["history"]))


def _summary(row):
    result = dict(request_id=row["request"], owner_sha256=row["owner"], locator=_digest(row["path"])[:12],
                  sha256=row["sha"], action=row["action"], history=row.get("history", []),
                  preparations=row.get("preparations", []), protected=row.get("protected", []))
    if "reason" in row:
        result["reason"] = row["reason"]
    if "requests" in row:
        result["request_ids"] = row["requests"]
    if row.get("partial"):
        result["partial_scope"] = True
    if row.get("reason") == "request_transfer_requires_full_scope":
        result["next_action"] = "authorize_request_release_continue"
    elif row.get("fenced"):
        result["next_action"] = "confirm_task_readmission"
    tasks = {t["task_id"]: t["reason"] for t in row.get("item", {}).get("tasks", [])}
    leases = {r["task"]: r for r in row["resources"]["leases"]}
    result["tasks"] = []
    for entry in row["resources"]["executions"]:
        name = entry["task"]
        lease = leases.get(name)
        result["tasks"].append(dict(task_id=name, kind=entry["kind"], slot=entry["slot"],
            reason=tasks.get(name, row.get("reason", "unchanged")),
            file_protection=name in result["protected"] or tasks.get(name) == "stop_unverified",
            paths=len(records.decode(lease["paths"])) if lease else 0,
            locks=len(records.decode(lease["locks"])) if lease else 0))
    return result


def _pending(root, row, name, recheck, *, readmit=False):
    # 只操作本次选中任务。发布后中断也须核对旧领取封存及其同代撤销，不能复活原实例。
    path, owner, baseline = row["path"], row["owner"], row["item"]["baseline"]
    with pool_index._locked_slot(root, owner) as (index, data):
        entry = data["records"][path]
        if _digest(entry) != row["item"]["entry_sha256"]:
            raise TaskGraphError("claim preparation changed")
        snap = pool_records.snapshot(root, path, row["sha"])
        with task_pool._batch_originals(root, [snap]) as conflicts:
            if conflicts:
                raise TaskGraphError("preparation record changed")
            recheck()
            if not readmit:
                task_pool._consume_preparation(entry, name)
                pool_storage.save_json(index, data)
                return
            task, = [t for t in snap.tasks if t["id"] == name]
            with ledger.connect(root, write=True) as conn:
                ledger.confirm_document(conn, root, owner, path, row["request"], baseline)
                original, before = ledger.released_preimage(conn, owner, path, task)
                if (original != owner or not ledger.fenced(conn, owner, path, name, baseline)
                        or not conn.execute("""SELECT 1 FROM registrations WHERE path=? AND owner=? AND sha=?
                            AND generation=? AND disposition='registered' AND settled=0
                            AND NOT EXISTS(SELECT 1 FROM pending WHERE path=?)""",
                            (path, owner, row["sha"], row["generation"], path)).fetchone()):
                    raise TaskGraphError("released claim changed")
                recovery._preimage(index, snap, task, before, hold=False, legacy=False)
                recovery._preserve_generation(index, dict(record=path, request_id=row["request"], task_id=name),
                                              retire=True)
                ledger.readmit(conn, owner, path, name, baseline)
                ledger._event(conn, "readmit", path, {"task": name, "before": before})


def _apply(root, host, actor, args, plan, approval, recheck):
    retained, continued, released = [], [], []
    for request in dict.fromkeys(r["request"] for r in plan):
        group = [r for r in plan if r["request"] == request]
        ready = {}
        parking = recovery._parking(root, host, request)
        for row in group:
            path = row["path"]
            summary = _summary(row)
            if row["action"] == "recheck":
                _revisit(root, host, row, args.task_id, recheck)
                if row["protected"]:
                    retained.append(dict(summary, management_revoked=True, file_protection=True,
                                         next_action="verify_isolation"))
                if row["proofs"]:
                    released.append(dict(summary, released_tasks=sorted(row["proofs"]),
                                         next_action="review_original_then_register_new_record"))
                continue
            if row["action"] == "blocked":
                retained.append(summary)
                continue
            if row["action"] == "isolate":
                _isolate(root, row, approval, recheck)
                summary.update(management_revoked=True, next_action="review_original_then_register_new_record",
                               protected=row["protected"])
                if row["protected"]:
                    retained.append(dict(summary, file_protection=True, next_action="verify_isolation"))
                released.append(summary)
                continue
            if row["action"] == "parked":
                ready[path] = recovery._transfer_identity(row["item"])
                continue
            item = row["item"]
            same = args.task_id and args.mode == "release-continue" and row["owner"] == actor
            if item["tasks"]:
                published = recovery._publish(root, host, actor, item,
                    dict(approval, reassign=bool(same), partial=row["partial"]), recheck)
                summary["sha256"] = published["sha256"]
                for t in item["tasks"]:
                    if t["reason"] == "stop_unverified":
                        retained.append(dict(request_id=request, task_id=t["task_id"], reason=t["reason"],
                            file_protection=True, management_revoked=True, next_action="recheck_project_recovery"))
                if same and not any(t["reason"] == "stop_unverified" for t in item["tasks"]):
                    continued.append(dict(request_id=request, record=path, sha256=published["sha256"],
                                          next_action="prepare-agent"))
                if same or row["partial"] or any(t["reason"] == "stop_unverified" for t in item["tasks"]):
                    released.append(summary)
                    continue
                if published["parked"]:
                    row["owner"] = parking
                item = published
            elif args.task_id:
                if same and row["fenced"]:
                    _pending(root, row, args.task_id, recheck, readmit=True)
                    continued.append(dict(request_id=request, record=path, sha256=row["sha"],
                                          next_action="prepare-agent"))
                elif args.task_id in row["preparations"]:
                    _pending(root, row, args.task_id, recheck)
                    released.append(dict(summary, next_action="check_admission"))
                elif not (row["fenced"] and args.mode == "release-continue"):
                    retained.append(dict(summary, reason="no_active_claim"))
                else:
                    ready[path] = recovery._transfer_identity(item)
                continue
            released.append(summary)
            ready[path] = recovery._transfer_identity(item)
        if not ready:
            continue
        if any(r["path"] not in ready and r["action"] not in ("recheck", "isolate") for r in group):
            retained.append(dict(request_id=request, reason="unresolved_request_siblings",
                                 next_action="recheck_project_recovery"))
            continue
        # 只有本次已复核的整份登记可移交。续办不复制旧索引中的准备、凭据和 PM 授权。
        if any(r["owner"] != parking for r in group if r["path"] in ready):
            moved = recovery._continue(root, host, parking, request, approved=ready, recheck=recheck)
            ready = {item["record"]: recovery._transfer_identity(item) for item in moved}
        if args.mode == "release-continue":
            continued.extend(dict(request_id=request, record=t["record"], sha256=t["sha256"],
                                  next_action="resume-view") for t in recovery._continue(
                                      root, host, actor, request, approved=ready, recheck=recheck))
    status = "continued" if continued else "released"
    if retained:
        status = "partial" if released or continued else "blocked"
    return dict(status=status, records=released, retained=retained, continued=continued, qa_accepted=False)


def run(root, args, host):
    """先按当前原生 PM 的事件预览，核对用户授权及完整影响后才释放。"""
    request, owner, selected = args.request_id, args.owner_sha256, args.task_id
    if (args.targets is not None or args.confirm_sha256 is not None or args.all_project == (request is not None)
            or args.all_project and (owner is not None or selected is not None)):
        raise TaskGraphError("choose --all-project or --request-id [--task-id] [--owner-sha256]")
    if request is not None:
        pool_index.checked_text(request, "request-id", 256)
    if owner is not None:
        admission_cli._sha(owner)
    if selected is not None:
        pool_index.checked_text(selected, "task-id", 256)
    actor = records.digest(args.pm_id.encode())
    continuing = args.mode == "release-continue"
    message = "确认释放并续办" if continuing else "确认释放"
    direct = ("全部释放并继续", "全部释放并续办") if continuing else ("全部释放",)

    def observe():
        return recovery._actor(root, args.pm_id, host, message if args.apply else None,
                               directives=direct if args.all_project and args.apply else ())

    event = observe()
    if not ledger.available(root):
        if args.apply:
            raise TaskGraphError("no release snapshot")
        return dict(status="empty", records=[], retained=[], continued=[], qa_accepted=False)
    ledger.reconcile(root)
    plan, pending = _snapshot(root, host, request, owner, selected)
    if selected and continuing:
        for row in plan:
            if row.get("partial") and row["owner"] != actor:
                row.update(action="blocked", reason="request_transfer_requires_full_scope")
    if not continuing:
        plan = [row for row in plan if row["action"] != "parked"]
    if not plan:
        if args.apply:
            raise TaskGraphError("stale or already applied release")
        return dict(status="blocked" if pending else "empty", records=[], continued=[], qa_accepted=False,
                    retained=[dict(reason="pending_publication")] if pending else [])
    digest = _digest([ledger._identity(root), host, actor, args.mode, request, owner, selected, plan, pending])
    # 唯一的无额外用户确认分支：本人指定一项、已核实原生最新终态、仅原任务重新准入。
    automatic = (not args.apply and continuing and selected and len(plan) == 1 and plan[0]["owner"] == actor
                 and [t["reason"] for t in plan[0].get("item", {}).get("tasks", [])] == ["terminal"])
    if not automatic:
        if event["direct"]:
            second = recovery._instruction_time(event)
        else:
            recovery._authorization(root, actor, digest, event, args.apply)
        if not args.apply:
            return dict(status="preview", user_message=message, confirm_sha256=digest, qa_accepted=False,
                        records=[_summary(r) for r in plan], retained=[], continued=[])

    def recheck():
        if observe() != event:
            raise TaskGraphError("native confirmation changed before publication")
        if not automatic and not event["direct"]:
            recovery._authorization(root, actor, digest, event, True)

    recheck()
    with ledger.connect(root, write=True) as conn:
        if event["direct"]:
            latest = conn.execute("SELECT MAX(at) FROM events").fetchone()[0]
            if latest is None or latest >= second or pending or any(r.get("intent_at", 0) >= second for r in plan):
                raise TaskGraphError("direct recovery requires a newer native instruction; preview first")
        if not automatic:
            key = "direct:" + _digest([actor, event["current"]])
            if conn.execute("INSERT OR IGNORE INTO operations VALUES(?,?,?)",
                            (key, actor, ledger.encode(digest))).rowcount != 1:
                raise TaskGraphError("release instruction already used")
    approval = dict(snapshot=digest, user_event=event["current"], release=True, detach=True)
    return _apply(root, host, actor, args, plan, approval, recheck)
