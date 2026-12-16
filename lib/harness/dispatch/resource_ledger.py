"""项目级活动账本。SQLite 仲裁占用，原件、宿主证明和验收回执仍是各自的证据。"""

from contextlib import contextmanager, closing
import json
import os
from pathlib import Path
import sqlite3
import stat
import time

from lib.harness.dispatch import pool_storage as storage
from lib.harness.dispatch.continuation import active
from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError
from lib.harness.task_graph.request_scope import request_scopes

# 仅提醒复核。休眠、离线、模型长回合都不能撤销原写权限。
REVIEW_SECONDS = 3600
_SCHEMA = """
CREATE TABLE project(identity TEXT PRIMARY KEY);
CREATE TABLE registrations(path TEXT PRIMARY KEY, creator TEXT NOT NULL, owner TEXT NOT NULL,
    sha TEXT NOT NULL, generation INTEGER NOT NULL, disposition TEXT NOT NULL, settled INTEGER NOT NULL);
CREATE INDEX by_owner ON registrations(owner, disposition, settled);
CREATE TABLE requests(request TEXT NOT NULL, path TEXT NOT NULL, PRIMARY KEY(request,path));
CREATE INDEX by_path ON requests(path);
CREATE TABLE executions(path TEXT, task TEXT, request TEXT, kind TEXT, instance TEXT, basis TEXT,
    slot TEXT, observed INTEGER, PRIMARY KEY(path,task));
CREATE INDEX by_request ON executions(request);
CREATE TABLE leases(path TEXT, task TEXT, workspace TEXT, node TEXT, paths TEXT, locks TEXT,
    PRIMARY KEY(path,task));
CREATE TABLE pending(path TEXT PRIMARY KEY, prior TEXT, planned TEXT NOT NULL);
CREATE TABLE events(seq INTEGER PRIMARY KEY, at INTEGER, action TEXT, path TEXT, owner TEXT,
    generation INTEGER, sha TEXT, detail TEXT);
CREATE TABLE assignments(path TEXT PRIMARY KEY, owner TEXT, entry TEXT);
CREATE TABLE excluded(owner TEXT, path TEXT, PRIMARY KEY(owner,path));
CREATE TABLE operations(digest TEXT PRIMARY KEY, actor TEXT, receipt TEXT);
PRAGMA user_version=1;
"""


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _private(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid()
            or info.st_mode & 0o077):
        raise TaskGraphError("unsafe project resource ledger")
    return info.st_dev, info.st_ino


def _identity(root):
    return encode([str(root), storage.node_identity(root)])


def initialize(root):
    """仅在创建第一个 PM 槽的项目锁内执行。不从旧目录推断空占用。"""
    folder = storage.project_pool(root) / ".admission"
    with storage.state_directory(folder, create=True):
        db = folder / "active.sqlite3"
        if os.path.lexists(db):
            with connect(root):
                return
        if any(p.name != ".admission" for p in folder.parent.iterdir()):
            raise TaskGraphError("missing project resource ledger; verify existing pool before activation")
        import tempfile
        fd, name = tempfile.mkstemp(dir=folder)
        os.close(fd)
        try:
            with closing(sqlite3.connect(name)) as conn:
                conn.executescript(_SCHEMA)
                conn.execute("INSERT INTO project VALUES(?)", (_identity(root),))
                conn.commit()
            os.replace(name, db)
            storage.sync_directory(folder)
        finally:
            Path(name).unlink(missing_ok=True)


@contextmanager
def connect(root, *, write=False):
    folder = storage.project_pool(root) / ".admission"
    db = folder / "active.sqlite3"
    with storage.state_directory(folder, create=False):
        node = _private(db)
        for suffix in ("-journal", "-wal", "-shm"):
            sidecar = Path(str(db) + suffix)
            try:
                _private(sidecar)
            except FileNotFoundError:
                pass  # SQLite 在其它事务提交时删除短期日志。
        try:
            mode = "rw" if write else "ro"
            with closing(sqlite3.connect(db.as_uri() + "?mode=" + mode, uri=True, timeout=3)) as conn:
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA trusted_schema=OFF")
                conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                if (_private(db) != node or conn.execute("PRAGMA user_version").fetchone()[0] != 1
                        or [r[0] for r in conn.execute("SELECT identity FROM project")] != [_identity(root)]):
                    raise TaskGraphError("project identity or resource ledger changed")
                yield conn
                if write:
                    conn.commit()
        except sqlite3.Error as exc:
            raise TaskGraphError(f"project resource ledger unavailable: {exc}") from exc


def available(root):
    project = storage.project_pool(root)
    if os.path.lexists(project / ".admission/active.sqlite3"):
        return True
    if os.path.lexists(project):
        with storage.state_directory(project, create=False) as fd:
            if any(name != ".admission" for name in os.listdir(fd)):
                raise TaskGraphError("missing project resource ledger; verify existing pool before activation")
    return False


def _project(root, payload, sha):
    from lib.harness.dispatch import admission_cli as dispatch

    tasks = dispatch.authoritative_tasks(payload)
    requests = set(request_scopes(payload))
    held, running = [], []
    for task in tasks:
        requests.add(task["request_id"])
        if not active(task):
            continue
        workspace = dispatch.execution_root(payload, task, root)
        running.append([task["id"], task["request_id"], task["task_type"],
                        task.get("agent_ref"), task.get("claim_basis_sha256")])
        if task.get("owned_paths") or task.get("semantic_locks"):
            held.append([task["id"], str(workspace), storage.node_identity(workspace),
                         task.get("owned_paths", []), task.get("semantic_locks", [])])
    paths = sorted(set(payload.get("active_paths", [])) - {p for row in held for p in row[3]})
    locks = sorted(set(payload.get("active_semantic_locks", [])) - {k for row in held for k in row[4]})
    if paths or locks:
        held.append(["", str(root), storage.node_identity(root), paths, locks])
    return dict(sha=sha, requests=sorted(requests), executions=running, leases=held)


def _overlap(root, wanted, held):
    from lib.harness.dispatch import admission_cli as dispatch

    modes = {}
    def resources(row):
        _, directory, node, names, _ = row
        directory = Path(directory)
        if directory.resolve(strict=True) != directory or storage.node_identity(directory) != node:
            raise TaskGraphError("active execution directory identity changed")
        return [dispatch._resource_identity(directory / name, modes) for name in names]
    for row in wanted:
        if not row[3] and not row[4]:
            continue
        files = resources(row)
        for other in held:
            if set(row[4]).intersection(other[4]) or (files and other[3] and any(
                    left.overlaps(right) for right in resources(other) for left in files)):
                return True
    return False


def _check(conn, root, owner, path, requests, wanted):
    # 不读取其它 PM 的原件、历史 QA、角色或规范。请求去重也覆盖无任务的范围声明。
    for request in requests:
        hit = conn.execute("""SELECT r.path FROM requests q JOIN registrations r ON r.path=q.path
                              WHERE q.request=? AND r.owner<>? LIMIT 1""", (request, owner)).fetchone()
        if hit:
            raise TaskGraphError(f"request ownership overlaps another PM pool: {hit[0]}")
    for row in conn.execute("SELECT path, planned FROM pending"):
        plan = json.loads(row["planned"])
        if row["path"] == path:
            raise TaskGraphError("interrupted publication; reconcile original before continuing")
        if set(requests).intersection(plan["requests"]) or _overlap(root, wanted, plan["leases"]):
            raise TaskGraphError("pending original publication overlaps request or resources")
    if any(p[3] or p[4] for p in wanted):
        for row in conn.execute("SELECT * FROM leases WHERE path<>?", (path,)):
            other = [row["task"], row["workspace"], json.loads(row["node"]),
                     json.loads(row["paths"]), json.loads(row["locks"])]
            if _overlap(root, wanted, [other]):
                raise TaskGraphError(f"cross-PM task occupancy conflict: {row['path']}")


def check(root, owner, task, snap):
    if not available(root):
        return
    requests = set(request_scopes(snap.source)) | {t["request_id"] for t in snap.tasks}
    wanted = []
    if task:
        workspace = snap.descriptor["execution_roots"][task["id"]]
        wanted.append([task["id"], workspace, storage.node_identity(Path(workspace)),
                       task.get("owned_paths", []), task.get("semantic_locks", [])])
    with connect(root) as conn:
        _check(conn, root, owner, snap.descriptor["path"], requests, wanted)


def _event(conn, action, path, detail=None):
    conn.execute("""INSERT INTO events(at,action,path,owner,generation,sha,detail)
                    SELECT ?,?,path,owner,generation,sha,? FROM registrations WHERE path=?""",
                 (int(time.time()), action, encode(detail), path))


def _execution_key(path, task, basis, instance):
    return "execution:" + records.digest(encode([path, task, basis, instance]).encode())


def _last_execution(conn, key):
    row = conn.execute("SELECT receipt FROM operations WHERE digest=?", (key,)).fetchone()
    return json.loads(row[0]) if row else None


def _apply(conn, path, plan, *, settled=False):
    now = int(time.time())
    conn.execute("""UPDATE registrations SET sha=?, generation=generation+1, settled=?
                    WHERE path=?""", (plan["sha"], int(settled), path))
    conn.execute("DELETE FROM requests WHERE path=?", (path,))
    conn.executemany("INSERT INTO requests VALUES(?,?)", [(r, path) for r in plan["requests"]])
    conn.execute("DELETE FROM leases WHERE path=?", (path,))
    conn.executemany("INSERT INTO leases VALUES(?,?,?,?,?,?)", [
        (path, task, ws, encode(node), encode(names), encode(locks))
        for task, ws, node, names, locks in plan["leases"]])
    prior = {r["task"]: r for r in conn.execute("SELECT * FROM executions WHERE path=?", (path,))}
    conn.execute("DELETE FROM executions WHERE path=?", (path,))
    for task, request, kind, instance, basis in plan["executions"]:
        old = prior.get(task)
        same = old and old["basis"] == basis and old["instance"] == encode(instance)
        slot = old["slot"] if same else ("bound" if instance else "reserved")
        if instance and not same:
            # Full 返工重新激活原实例，不能复用它已消费的终态。
            latest = _last_execution(conn, _execution_key(path, task, basis, instance))
            if latest:
                slot = latest["slot"]
        conn.execute("INSERT INTO executions VALUES(?,?,?,?,?,?,?,?)",
                     (path, task, request, kind, encode(instance), basis, slot, old["observed"] if same else now))
    _event(conn, "settled" if settled else "publish", path)


def _sidecar_sha(file):
    raw = storage.read_private_bytes(file)
    return records.digest(raw) if raw is not None else "absent"


def _stage(conn, path, file, value, plan):
    # 与 save_json 使用同一份序列化，禁止拿到新代次却仍使用旧 PM 回执。
    if plan.get("intake"):
        key = plan["intake"][0]
        if _intake(conn, key):
            raise TaskGraphError("native message already has a disposition")
    body = storage.json_body(value)
    plan.update(sidecar=file.name, owner=file.parent.name, desired=records.digest(body))
    conn.execute("INSERT INTO pending VALUES(?,?,?)", (path, _sidecar_sha(file), encode(plan)))


def _complete(root, path, file, write):
    try:
        write()
    finally:
        with connect(root, write=True) as conn:
            finish(conn, path, _sidecar_sha(file), sidecar=True)


def _registered(conn, path, plan):
    owner = plan["owner"]
    conn.execute("DELETE FROM excluded WHERE path=? AND owner=?", (path, owner))
    conn.execute("""INSERT INTO registrations VALUES(?,?,?,?,0,'registered',0)
                    ON CONFLICT(path) DO UPDATE SET disposition='registered'""",
                 (path, owner, owner, plan["sha"]))
    _apply(conn, path, plan, settled=plan["settled"])


def _canonical(file):
    from lib.harness.dispatch.admission_cli import physical_name
    if physical_name(file) != file:
        raise TaskGraphError("use the physical spelling of the registered original")


def require_owner(root, owner, snap):
    with connect(root) as conn:
        if not conn.execute("""SELECT 1 FROM registrations WHERE owner=? AND path=? AND sha=?
                AND disposition='registered' AND settled=0""",
                (owner, snap.descriptor["path"], snap.descriptor["sha256"])).fetchone():
            raise TaskGraphError("claim requires the current registered original and owner")


def register(root, owner, snap, settled, *, index=None, data=None, write=None, intake=None):
    path = snap.descriptor["path"]
    plan = _project(root, snap.source, snap.descriptor["sha256"])
    plan.update(action="register", owner=owner, settled=settled)
    if intake:
        plan["intake"] = intake
    if data is not None and not data["records"][path].get("durable"):
        _canonical(Path(path))
    with connect(root, write=True) as conn:
        row = conn.execute("SELECT * FROM registrations WHERE path=?", (path,)).fetchone()
        if row and (row["owner"] != owner or row["disposition"] == "abandoned"):
            raise TaskGraphError("request ownership overlaps another PM pool or abandoned original")
        # 仅已结算单包可作为清理时需要保护的只读引用。引用不取得另一 PM 的请求归属。
        if settled and snap.binding["kind"] != "graph" and not plan["leases"] and not plan["executions"]:
            plan["requests"] = [request for request in plan["requests"] if not conn.execute(
                """SELECT 1 FROM requests JOIN registrations USING(path)
                   WHERE request=? AND owner<>?""", (request, owner)).fetchone()]
        _check(conn, root, owner, path, plan["requests"], plan["leases"])
        if row and row["sha"] != plan["sha"] and conn.execute(
                "SELECT 1 FROM executions WHERE path=?", (path,)).fetchone():
            raise TaskGraphError("active record changed outside the registered publication")
        if write is None:
            if not row or row["sha"] != plan["sha"] or row["settled"] != settled:
                _registered(conn, path, plan)
            return
        _stage(conn, path, index, data, plan)
    _complete(root, path, index, write)


def _require_idle(conn, path):
    if conn.execute("""SELECT 1 FROM leases WHERE path=? UNION ALL
                       SELECT 1 FROM executions WHERE path=? LIMIT 1""", (path, path)).fetchone():
        raise TaskGraphError("cannot archive active resource leases or executions")


def archive(root, path, sha, index, data, write):
    with connect(root, write=True) as conn:
        _require_idle(conn, path)
        if not conn.execute("SELECT 1 FROM registrations WHERE path=? AND sha=? AND owner=?",
                            (path, sha, index.parent.name)).fetchone():
            raise TaskGraphError("archive requires current registered original")
        _stage(conn, path, index, data, dict(action="archive", sha=sha, requests=[], leases=[]))
    _complete(root, path, index, write)


def finish(conn, path, current, *, sidecar=False):
    row = conn.execute("SELECT * FROM pending WHERE path=?", (path,)).fetchone()
    if not row:
        return
    plan = json.loads(row["planned"])
    if sidecar != ("sidecar" in plan):
        raise TaskGraphError("pending task registration must be reconciled first")
    if current == plan.get("desired", plan["sha"]):
        if plan.get("intake"):
            key, disposition = plan["intake"]
            conn.execute("INSERT INTO operations VALUES(?,?,?)",
                         ("intake:" + key, plan["owner"], encode(disposition)))
        if not sidecar:
            _apply(conn, path, plan)
        elif plan["action"] == "register":
            _registered(conn, path, plan)
        elif plan["action"] == "intake":
            _event(conn, "intake", path, plan["intake"][0])
        elif plan["action"] == "archive":
            _event(conn, "archive", path)
            for table in ("requests", "assignments", "registrations"):
                conn.execute(f"DELETE FROM {table} WHERE path=?", (path,))
        elif plan["action"] == "execution":
            conn.execute("INSERT OR REPLACE INTO operations VALUES(?,?,?)",
                         (plan["key"], plan["owner"], encode({"slot": plan["slot"], "digest": current})))
            conn.execute("UPDATE executions SET slot=?, observed=? WHERE path=? AND task=?",
                         (plan["slot"], int(time.time()), path, plan["task"]))
            conn.execute("UPDATE registrations SET generation=generation+1 WHERE path=?", (path,))
            _event(conn, plan["slot"], path, {"task": plan["task"], "proof": plan["proof"]})
        else:
            raise TaskGraphError("unknown publication action")
    elif current != row["prior"]:
        raise TaskGraphError("interrupted publication does not match either original digest")
    else:
        _event(conn, "publication_cancelled", path)
    conn.execute("DELETE FROM pending WHERE path=?", (path,))


@contextmanager
def publication(root, logical, stored, before, body, *, export=False):
    """调用方持原件目录锁。在外部原子替换两侧同时保护旧占用和新占用。"""
    if root is None or not available(root):
        yield
        return
    if stored == logical and before is not None:
        _canonical(logical)
    path = str(logical)
    with connect(root) as conn:
        row = conn.execute("SELECT * FROM registrations WHERE path=?", (path,)).fetchone()
        if row is None and conn.execute("SELECT 1 FROM pending WHERE path=?", (path,)).fetchone():
            raise TaskGraphError("pending registration must be reconciled before publication")
    if row is None:
        yield
        return
    if export:
        raise TaskGraphError("task export cannot replace a registered original")
    if not before or row["disposition"] != "registered":
        raise TaskGraphError("retired task original cannot be published")
    prior = records.digest(before)
    plan = _project(root, records.decode(body), records.digest(body))
    with connect(root, write=True) as conn:
        finish(conn, path, prior)
        actual = conn.execute("SELECT * FROM registrations WHERE path=?", (path,)).fetchone()
        if actual["sha"] != prior or actual["disposition"] != "registered" or actual["owner"] != row["owner"]:
            raise TaskGraphError("resource generation changed; inspect original before publication")
        _check(conn, root, row["owner"], path, plan["requests"], plan["leases"])
        conn.execute("INSERT INTO pending VALUES(?,?,?)", (path, prior, encode(plan)))
    try:
        yield
    finally:
        current = records.digest(records.read_record(stored))
        with connect(root, write=True) as conn:
            finish(conn, path, current)


def settle(root, path, sha):
    with connect(root, write=True) as conn:
        _require_idle(conn, path)
        row = conn.execute("""SELECT settled FROM registrations WHERE path=? AND sha=?
                              AND disposition='registered'""", (path, sha)).fetchone()
        if not row:
            raise TaskGraphError("settlement requires current registered original")
        if not row["settled"]:
            conn.execute("UPDATE registrations SET settled=1 WHERE path=?", (path,))
            _event(conn, "settled", path)


def recover_slot(root, slot, *, shared):
    # 已持该 PM 的锁。只在上一次进程未完成时读对应的索引/回执，不读取其它任务原件。
    if not available(root):
        return
    with connect(root) as conn:
        pending = [(row["path"], plan) for row in conn.execute("SELECT path,planned FROM pending")
                   if "sidecar" in (plan := json.loads(row["planned"])) and plan["owner"] == slot.name]
    for path, plan in pending:
        if shared:
            raise TaskGraphError("unfinished PM publication; run recover before delivery")
        file = slot / plan["sidecar"]
        if file.parent != slot or file.name != plan["sidecar"]:
            raise TaskGraphError("invalid pending sidecar path")
        with connect(root, write=True) as conn:
            finish(conn, path, _sidecar_sha(file), sidecar=True)


def reconcile(root):
    """崩溃恢复仅访问未提交的发布，目录锁排除仍在替换的进程。"""
    from lib.harness.dispatch.pool_records import record_storage

    if not available(root):
        return
    with connect(root) as conn:
        pending = [(row["path"], json.loads(row["planned"])) for row in conn.execute("SELECT * FROM pending")]
    for path, plan in pending:
        try:
            if "sidecar" in plan:
                slot = storage.project_pool(root) / plan["owner"]
                if slot.parent != storage.project_pool(root) or len(slot.name) != 64:
                    raise TaskGraphError("invalid pending PM")
                with storage.state_directory(slot, create=False), storage.pm_pool_lock(slot):
                    recover_slot(root, slot, shared=False)
                continue
            file = record_storage(Path(path), root=root)
            with records._publication_lock(file):
                if file != record_storage(Path(path), root=root):
                    continue
                sha = records.digest(records.read_record(file))
                with connect(root, write=True) as conn:
                    finish(conn, path, sha)
        except (ValueError, OSError):
            # 两个可能状态仍同时占用，不能把文件丢失当作旧版或新版提交成功。
            continue


def for_admission(root, data, target):
    """以已结算标记跳过历史。相关请求的声明和 QA 同组原件仍须完整读取。"""
    entries = data["records"]
    if not entries or not target:
        return entries
    with connect(root) as conn:
        closed = {r[0] for r in conn.execute("""SELECT path FROM registrations
            WHERE owner=? AND disposition='registered' AND settled=1
            AND path NOT IN (SELECT path FROM requests WHERE request=?)
            AND path NOT IN (SELECT path FROM pending)""", (data["pm"], target["request_id"]))}
    return {p: e for p, e in entries.items() if p not in closed or p == target["record"]}


def bound_writers(root, owner):
    """仅缩小观察范围。执行名额的变更仍须在发布锁内复核原领取、原件和签名回执。"""
    with connect(root) as conn:
        return {(row["path"], row["task"]) for row in conn.execute("""
            SELECT path, task FROM executions JOIN registrations USING(path)
            WHERE owner=? AND disposition='registered' AND kind='writer'
              AND slot IN ('bound','resumed','released')""", (owner,))}


def execution_state(conn, owner, target, basis, instance, digest, *, sha=None):
    path, task = target["record"], target["task_id"]
    key = _execution_key(path, task, basis, instance)
    latest = _last_execution(conn, key)
    row = conn.execute("""SELECT slot,sha FROM executions JOIN registrations USING(path)
        WHERE path=? AND task=? AND basis=? AND instance=? AND owner=? AND disposition='registered'""",
        (path, task, basis, encode(instance), owner)).fetchone()
    if (not row or (sha and row["sha"] != sha)
            or row["slot"] != (latest["slot"] if latest else "bound")
            or digest != (latest["digest"] if latest else "absent")):
        raise TaskGraphError("execution does not match the registered generation and receipt")
    return key, row["slot"]


def execution(root, file, target, receipt, sha, sealed):
    """已验证的回执与 SQL 代次同步提交。归还执行名额不会解除文件租约。"""
    path = target["record"]
    slot = "resumed" if receipt["resumed"] else "released"
    with connect(root, write=True) as conn:
        key, prior = execution_state(conn, file.parent.name, target, receipt["claim"]["previous_sha256"],
                                     receipt["agent_ref"], _sidecar_sha(file), sha=sha)
        if (slot == "resumed") != (prior == "released"):
            raise TaskGraphError("execution transition requires the previous signed turn")
        _stage(conn, path, file, sealed, dict(action="execution", task=target["task_id"], sha=sha,
                slot=slot, key=key, proof=receipt["execution_sha256"], requests=[], leases=[]))
    _complete(root, path, file, lambda: storage.save_json(file, sealed))


def inspect(root, request=None):
    """只读查询。超时提示必须核实原生证据，永不据此释放。"""
    result = {"status": "observed", "executions": [], "leases": [], "pending": []}
    if not available(root):
        return result
    with connect(root) as conn:
        for table in ("executions", "leases", "pending"):
            query = f"""SELECT t.*,r.owner,r.generation FROM {table} t LEFT JOIN registrations r USING(path)"""
            params = ()
            if request and table != "pending":
                query += " WHERE t.path IN (SELECT path FROM requests WHERE request=?)"
                params = (request,)
            for row in conn.execute(query, params):
                item = dict(row)
                if table == "executions":
                    item["instance"] = json.loads(item["instance"])
                    item["review_due"] = item["slot"] != "released" and time.time() - item["observed"] >= REVIEW_SECONDS
                elif table == "leases":
                    for name in ("paths", "locks", "node"):
                        item[name] = json.loads(item[name])
                else:
                    # 首次登记尚无 requests 行。提交前旧归属和计划归属都受保护，
                    # 与 _check 使用同一事务视图，不读取原件或泄露计划内容。
                    plan = json.loads(item.pop("planned"))
                    if request and request not in plan["requests"] and not conn.execute(
                            "SELECT 1 FROM requests WHERE request=? AND path=?", (request, item["path"])).fetchone():
                        continue
                    item["expected_sha256"] = plan["sha"]
                result[table].append(item)
    return result


def assignments(root, data):
    """归属变动由单次 SQLite 提交发布。原 PM 的历史凭证不能恢复其执行权。"""
    if not available(root):
        return
    with connect(root) as conn:
        for row in conn.execute("SELECT path FROM excluded WHERE owner=?", (data["pm"],)):
            data["records"].pop(row["path"], None)
        for row in conn.execute("SELECT path,entry FROM assignments WHERE owner=?", (data["pm"],)):
            data["records"].setdefault(row["path"], records.decode(row["entry"]))


def _intake(conn, key):
    row = conn.execute("SELECT receipt FROM operations WHERE digest=?", ("intake:" + key,)).fetchone()
    if row:
        return json.loads(row[0])
    for pending in conn.execute("SELECT planned FROM pending"):
        item = json.loads(pending[0]).get("intake")
        if item and item[0] == key:
            raise TaskGraphError("native disposition publication pending; run recover")


def intake(root, key):
    if available(root):
        with connect(root) as conn:
            return _intake(conn, key)


def record_intake(root, file, data, key, row, write):
    path = row["target"]["record"]
    with connect(root, write=True) as conn:
        _stage(conn, path, file, data, dict(action="intake", intake=[key, row], sha=row["record_sha256"],
                                             requests=[], leases=[]))
    _complete(root, path, file, write)
