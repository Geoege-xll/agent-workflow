"""项目级活动账本。SQLite 仲裁占用，原件、宿主证明和验收回执仍是各自的证据。"""

from contextlib import contextmanager, closing
import json
import os
from pathlib import Path
import sqlite3
import stat
import time

from lib.harness.dispatch import pool_storage as storage
from lib.harness.dispatch.state_contract import LEDGER_VERSION
from lib.harness.dispatch.continuation import active
from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError, exclusive_paths
from lib.harness.task_graph.request_scope import request_scopes

# 仅提醒复核。休眠、离线、模型长回合都不能撤销原写权限。
REVIEW_SECONDS = 3600
_BASELINES = """CREATE TABLE IF NOT EXISTS registration_baselines(
    path TEXT NOT NULL, request TEXT NOT NULL, original_sha256 TEXT NOT NULL,
    sha256 TEXT NOT NULL UNIQUE, PRIMARY KEY(path, request))"""
_SCHEMA = f"""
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
{_BASELINES};
CREATE TABLE operations(digest TEXT PRIMARY KEY, actor TEXT, receipt TEXT);
PRAGMA user_version={LEDGER_VERSION};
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
def connect(root, *, write=False, preflight=False):
    with _connection(storage.project_pool(root) / ".admission", write=write, preflight=preflight) as conn:
        if [r[0] for r in conn.execute("SELECT identity FROM project")] != [_identity(root)]:
            raise TaskGraphError("project identity or resource ledger changed")
        yield conn


@contextmanager
def _connection(folder, *, write=False, preflight=False):
    db = folder / "active.sqlite3"
    with storage.state_directory(folder, create=False):
        node = _private(db)
        if preflight:
            # SQLite 打开 WAL 文件时，即使 mode=ro 也可能创建 -shm。先核对文件头中
            # 读写格式均为回滚日志，再进入 SQLite 的同一只读事务。
            with db.open("rb") as stream:
                if stream.read(20)[18:20] != b"\x01\x01":
                    raise TaskGraphError("unsupported resource ledger journal format")
        for suffix in ("-journal", "-wal", "-shm"):
            sidecar = Path(str(db) + suffix)
            try:
                _private(sidecar)
            except FileNotFoundError:
                pass  # SQLite 在其它事务提交时删除短期日志。
            else:
                if preflight:
                    raise TaskGraphError("resource ledger journal present; finish or recover publication first")
        try:
            mode = "rw" if write else "ro"
            with closing(sqlite3.connect(db.as_uri() + "?mode=" + mode, uri=True, timeout=3)) as conn:
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA trusted_schema=OFF")
                conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                if version != LEDGER_VERSION:
                    raise TaskGraphError(f"unsupported resource ledger version {version}")
                if _private(db) != node:
                    raise TaskGraphError("project identity or resource ledger changed")
                yield conn
                if write:
                    conn.commit()
        except sqlite3.Error as exc:
            raise TaskGraphError(f"project resource ledger unavailable: {exc}") from exc


@contextmanager
def upgrade_inventory(project, *, summary=None):
    """按物理池反查在办登记。保持只读事务至指针发布，绝不重放中断的发布。"""
    # Git 工作树准入以 common dir 单独加锁。它只有空的 .admission，没有 PM 槽。
    # 任何索引、残留基线或日志都不能按此例外跳过缺失的账本。
    if os.listdir(project) == [".admission"]:
        with storage.state_directory(project / ".admission", create=False) as directory:
            if not os.listdir(directory):
                yield None, None, []
                return
    with _connection(project / ".admission", preflight=True) as conn:
        if conn.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
            raise TaskGraphError("unsupported resource ledger journal mode")
        pending = conn.execute("SELECT path FROM pending LIMIT 1").fetchone()
        if pending:
            raise TaskGraphError(f"pending publication for {pending[0]}; recover the original PM pool first")
        if conn.execute("""SELECT 1 FROM registrations WHERE disposition NOT IN ('registered','abandoned')
                        OR settled NOT IN (0,1) LIMIT 1""").fetchone():
            raise TaskGraphError("invalid registration state")
        if conn.execute("""SELECT 1 FROM requests LEFT JOIN registrations USING(path)
                WHERE disposition IS NULL OR disposition!='registered' LIMIT 1""").fetchone():
            raise TaskGraphError("missing original registration for a request")
        for table in ("executions", "leases"):
            for orphan in conn.execute(f"""SELECT path,disposition FROM {table} LEFT JOIN registrations USING(path)
                    WHERE disposition IS NULL OR disposition!='registered' OR settled!=0"""):
                if table != "leases" or not isolated(conn, orphan["path"]):
                    raise TaskGraphError(f"orphan active {table} require recovery")
                # 隔离记录允许切换，但来源无法从活跃登记枚举。清理须保守保留全部历史实体。
                if summary is not None:
                    summary["isolated_leases"] = summary.get("isolated_leases", 0) + 1
        rows = conn.execute("""SELECT path,owner,sha FROM registrations
                     WHERE disposition='registered' AND settled=0 ORDER BY owner,path""").fetchall()
        # 历史项目可能已离线或被移走。没有在办登记时不访问其工作树、原件、基线或实体。
        root = None
        if rows:
            from lib.harness.dispatch.admission_cli import physical_name
            identity, = conn.execute("SELECT identity FROM project").fetchall()
            name, _ = records.decode(identity[0])
            root = Path(name)
            if (not root.is_absolute() or storage.project_pool(root) != project
                    or physical_name(root, directory=True) != root or identity[0] != _identity(root)):
                raise TaskGraphError("project identity or resource ledger changed")
        yield root, conn, rows


def check_projection(conn, root, snap, *, summary=None):
    """当前原件的资源投影必须与同一代登记完全相符。仅凭执行槽状态不能证明已归还租约。"""
    path = snap.descriptor["path"]
    plan = _project(root, snap.source, snap.descriptor["sha256"], conn, path)
    requests = sorted(row[0] for row in conn.execute("SELECT request FROM requests WHERE path=?", (path,)))
    leases = {row["task"]: [row["workspace"], row["node"], row["paths"], row["locks"]]
              for row in conn.execute("SELECT * FROM leases WHERE path=?", (path,))}
    actual = {row["task"]: row for row in conn.execute("SELECT * FROM executions WHERE path=?", (path,))}
    if (requests != plan["requests"] or len(actual) != len(plan["executions"])
            or leases != {task: [ws, encode(node), encode(paths), encode(locks)]
                          for task, ws, node, paths, locks in plan["leases"]}):
        raise TaskGraphError("active requests, leases or executions differ from the original")
    for task, request, kind, instance, basis in plan["executions"]:
        row = actual.get(task)
        if (not row or row["request"] != request or row["kind"] != kind
                or row["instance"] != encode(instance) or row["basis"] != basis
                or row["slot"] not in (("bound", "released", "resumed") if instance else ("reserved",))
                or row["slot"] in ("released", "resumed") and (kind != "writer" or instance["host"] != "codex")):
            raise TaskGraphError(f"execution {task} differs from the original")
    if summary is not None:
        summary["leases"] += len(leases)
        summary["occupied_executions"] += sum(row["slot"] != "released" for row in actual.values())
    return {task: row["slot"] for task, row in actual.items()}


def available(root):
    project = storage.project_pool(root)
    if os.path.lexists(project / ".admission/active.sqlite3"):
        return True
    if os.path.lexists(project):
        with storage.state_directory(project, create=False) as fd:
            if any(name != ".admission" for name in os.listdir(fd)):
                raise TaskGraphError("missing project resource ledger; verify existing pool before activation")
    return False


def leased_paths(conn, path, task):
    """同一领取的排他路径，保留老版已经生效的保护直到首次退出。"""
    paths = exclusive_paths(task)
    if conn is not None and not paths and task.get("owned_paths"):
        # 老版本确实为只读角色建立了排他租约。只对同一在办领取保留旧投影，
        # 直到它正式结束；不得在预检中忽略缺失、被替换或扩大范围的保护。
        previous = conn.execute("""SELECT paths FROM leases JOIN executions USING(path,task)
            WHERE path=? AND task=? AND basis IS ? AND kind=?""",
            (str(path), task["id"], task.get("claim_basis_sha256"), task["task_type"])).fetchone()
        if previous and previous[0] != "[]":
            paths = task["owned_paths"]
            if previous[0] != encode(paths):
                raise TaskGraphError("legacy read-only lease changed")
    return paths


def _project(root, payload, sha, conn=None, path=None):
    from lib.harness.dispatch import admission_cli as dispatch

    tasks = dispatch.authoritative_tasks(payload)
    requests = set(request_scopes(payload))
    held, running, paused = [], [], set()
    for task in tasks:
        requests.add(task["request_id"])
        if not active(task):
            continue
        workspace = dispatch.execution_root(payload, task, root)
        running.append([task["id"], task["request_id"], task["task_type"],
                        task.get("agent_ref"), task.get("claim_basis_sha256")])
        # 任务仍在办。只有同一领取、同一实例的已提交归还才可从写入投影中剔除；
        # 旧执行回执没有此事实，继续保护。先算外部占用再剔除，避免重建匿名租约。
        if conn is not None and task.get("agent_ref") and task["task_type"] == "writer":
            key = _execution_key(path, task["id"], task.get("claim_basis_sha256"), task["agent_ref"])
            if (_last_execution(conn, key) or {}).get("lease_returned"):
                paused.add(task["id"])
        paths = leased_paths(conn, path, task)
        if paths or task.get("semantic_locks"):
            held.append([task["id"], str(workspace), storage.node_identity(workspace),
                         paths, task.get("semantic_locks", [])])
    paths = sorted(set(payload.get("active_paths", [])) - {p for row in held for p in row[3]})
    locks = sorted(set(payload.get("active_semantic_locks", [])) - {k for row in held for k in row[4]})
    if paths or locks:
        held.append(["", str(root), storage.node_identity(root), paths, locks])
    return dict(sha=sha, requests=sorted(requests), executions=running, leases=[row for row in held if row[0] not in paused])


def _overlap(wanted, held):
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


def _check(conn, owner, path, requests, wanted, *, include_current=False):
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
        if set(requests).intersection(plan["requests"]) or _overlap(wanted, plan["leases"]):
            raise TaskGraphError("pending original publication overlaps request or resources")
    if any(p[3] or p[4] for p in wanted):
        for row in conn.execute("SELECT * FROM leases WHERE path<>? OR ?", (path, include_current)):
            other = [row["task"], row["workspace"], json.loads(row["node"]),
                     json.loads(row["paths"]), json.loads(row["locks"])]
            if _overlap(wanted, [other]):
                raise TaskGraphError(f"cross-PM task occupancy conflict: {row['path']}")


def check(root, owner, task, snap):
    if not available(root):
        return
    requests = set(request_scopes(snap.source)) | {t["request_id"] for t in snap.tasks}
    wanted = []
    if task:
        workspace = snap.descriptor["execution_roots"][task["id"]]
        wanted.append([task["id"], workspace, storage.node_identity(Path(workspace)),
                       exclusive_paths(task), task.get("semantic_locks", [])])
    with connect(root) as conn:
        _check(conn, owner, snap.descriptor["path"], requests, wanted)


def _event(conn, action, path, detail=None):
    conn.execute("""INSERT INTO events(at,action,path,owner,generation,sha,detail)
                    SELECT ?,?,path,owner,generation,sha,? FROM registrations WHERE path=?""",
                 (int(time.time()), action, encode(detail), path))


def publication_order(root, owner, snap):
    """在当前登记代内定位原件 CAS。顺序只说明发布先后，证明内容由各自交付方核验。"""
    path = snap.descriptor["path"]
    with connect(root) as conn:
        registration = conn.execute("""SELECT generation FROM registrations
            WHERE path=? AND owner=? AND creator=? AND sha=? AND disposition='registered'
            AND NOT EXISTS(SELECT 1 FROM pending WHERE path=?)""",
            (path, owner, owner, snap.descriptor["sha256"], path)).fetchone()
        if not registration:
            raise TaskGraphError("unverified publication registration")
        # 归档后路径可重用。仅接收本登记连续、同一所有者的代次，绝不依赖时间戳。
        # 归还执行名额也会递增代次，保留它的原件摘要作为下次 CAS 的前像。
        previous, generation = None, 0
        order = {}
        for row in conn.execute("""SELECT seq,action,owner,generation,sha FROM events WHERE path=?
                AND seq>(SELECT COALESCE(MAX(seq),0) FROM events WHERE path=? AND action='archive')
                ORDER BY seq""", (path, path)):
            if row["owner"] != owner or row["generation"] not in (generation, generation + 1):
                raise TaskGraphError("ambiguous publication generation")
            if row["generation"] == generation:
                if previous != row["sha"] or row["action"] not in ("intake", "settled", "publication_cancelled"):
                    raise TaskGraphError("conflicting publication digest")
                continue
            if (row["action"] not in ("publish", "settled", "released", "resumed")
                    or row["action"] in ("released", "resumed") and previous != row["sha"]):
                raise TaskGraphError("unexpected publication transition")
            if row["action"] == "publish" and previous and previous != row["sha"]:
                key = previous, row["sha"]
                order[key] = row["seq"] if key not in order else None
            previous, generation = row["sha"], row["generation"]
        if generation != registration["generation"] or previous != snap.descriptor["sha256"]:
            raise TaskGraphError("incomplete publication history")
        return order


def _fence(path, task, owner, baseline):
    # 绑定含随机登记标识的原始文档基线，不把同路径、同名的新请求视作旧领取。
    return "fence:" + records.digest(encode([path, task, owner, baseline]).encode())


def fenced(conn, owner, path, task, baseline):
    key = _fence(path, task, owner, baseline)
    return conn.execute("""SELECT 1 FROM operations WHERE digest=? AND NOT EXISTS
        (SELECT 1 FROM operations restored WHERE restored.digest=? AND restored.actor=?
         AND restored.receipt=operations.receipt)""", (key, "readmit:" + key, owner)).fetchone() is not None


def readmit(conn, owner, path, task, baseline):
    # 只解除本次撤销对 PM 新领取的限制。旧实例签收与原领取不复活，下一次撤销
    # 写入不同 operation 即自动失效。老包仍会保守拒绝，不会把新授权给旧实例。
    key = _fence(path, task, owner, baseline)
    conn.execute("""INSERT OR REPLACE INTO operations SELECT ?,actor,receipt FROM operations
                    WHERE digest=? AND actor=?""", ("readmit:" + key, key, owner))


def released_preimage(conn, owner, path, task):
    """旧包移交不复制领取。按本次登记最后一次释放事件定位原槽，核对防重放回执。"""
    from lib.harness.dispatch.admission_cli import _sha

    name = task["id"]
    baseline = bound_document(conn, owner, path, task["request_id"])
    for event in conn.execute("""SELECT * FROM events WHERE action='project-recovery'
                                 AND path=? ORDER BY seq DESC""", (path,)):
        plan = records.decode(event["detail"])
        if name not in plan["tasks"]:
            continue
        original = _sha(plan["owner"])
        fence = conn.execute("SELECT receipt FROM operations WHERE digest=? AND actor=?",
                             (_fence(path, name, original, baseline), original)).fetchone()
        receipt = conn.execute("SELECT receipt FROM operations WHERE digest=? AND actor=?",
                               (plan["operation"], plan["actor"])).fetchone()
        if (plan["baseline"] == baseline and name not in plan["held"]
                and event["owner"] == plan["destination"] and event["generation"] == plan["generation"] + 1
                and fence and records.decode(fence["receipt"]) == plan["operation"]
                and receipt and records.decode(receipt["receipt"]) == dict(plan, after=event["sha"])):
            return original, _sha(plan["before"])
        break
    raise TaskGraphError("missing verified release for original claim")


def detached(conn, owner, path, task, baseline, before):
    """只接受本次登记封存时写入的强制解绑回执，任务正文不能自行声明停写。"""
    fence = conn.execute("SELECT receipt FROM operations WHERE digest=? AND actor=?",
                         (_fence(path, task, owner, baseline), owner)).fetchone()
    row = fence and conn.execute("SELECT receipt FROM operations WHERE digest=?",
                                 (records.decode(fence["receipt"]),)).fetchone()
    if not row:
        return False
    receipt = records.decode(row["receipt"])
    return (receipt["before"] == before and receipt["owner"] == owner and receipt["baseline"] == baseline
            and task in receipt.get("held", []) and receipt["approval"]["detach"] is True)


def revoked(conn, owner, path, task, sha):
    """旧版解绑仍有 reserved 行。只读派生调度占用，不迁移旧账或更改文件租约。"""
    reason = task.get("withdrawal", {}).get("reason", "")
    if (task["state"] != "STOP_REQUESTED" or task.get("agent_ref") or task["task_type"] != "writer"
            or not reason.startswith("detach:")):
        return False
    name, request = task["id"], task["request_id"]
    if not conn.execute("""SELECT 1 FROM executions JOIN registrations USING(path)
            WHERE path=? AND owner=? AND task=? AND request=? AND sha=? AND basis=? AND instance='null'
              AND slot='reserved' AND disposition='registered' AND settled=0""",
            (path, owner, name, request, sha, task.get("claim_basis_sha256"))).fetchone():
        return False
    return detached(conn, owner, path, name, bound_document(conn, owner, path, request),
                    reason.removeprefix("detach:"))


def _execution_key(path, task, basis, instance):
    return "execution:" + records.digest(encode([path, task, basis, instance]).encode())


def _last_execution(conn, key):
    row = conn.execute("SELECT receipt FROM operations WHERE digest=?", (key,)).fetchone()
    if row is None:
        return None
    from lib.harness.dispatch import admission_cli as dispatch

    operation = records.decode(row[0])
    fields = {"slot", "digest"}
    if isinstance(operation, dict) and "lease_returned" in operation:
        if operation["lease_returned"] is not True or operation.get("slot") != "released":
            raise TaskGraphError("invalid lease return")
        fields.add("lease_returned")
    dispatch._object(operation, fields, "execution operation")
    if operation["slot"] not in ("released", "resumed"):
        raise TaskGraphError("invalid execution operation state")
    dispatch._sha(operation["digest"])
    return operation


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
            finish(conn, path, _sidecar_sha(file), sidecar=True, root=root)


def _registered(conn, path, plan):
    owner = plan["owner"]
    conn.execute("""INSERT INTO registrations VALUES(?,?,?,?,0,'registered',0)
                    ON CONFLICT(path) DO UPDATE SET disposition='registered'""",
                 (path, owner, owner, plan["sha"]))
    # 索引的原子替换与登记凭证共用 pending。恢复时只提交原计划中的摘要，不重读工作树建基线。
    if plan.get("documents"):
        # 在首次有凭证的新登记事务内创建独立表。旧请求不回填，也不更改其占用。
        conn.execute(_BASELINES)
        conn.executemany("INSERT INTO registration_baselines VALUES(?,?,?,?)",
                         [(path, request, plan["sha"], digest) for request, digest in plan["documents"].items()])
    if mount := plan.get("mount"):
        # 登记索引和新增保护共用 pending，索引落盘后中断也只提交已审定的这份后像。
        conn.execute("INSERT INTO operations VALUES(?,?,?)", (mount["key"], owner, encode(mount)))
    _apply(conn, path, plan, settled=plan["settled"])


def mount_key(binding, workspace):
    return "mount:" + records.digest(encode([binding, str(workspace)]).encode())


def protected_mount(root, key):
    """只按不可复用的原始登记和工作区读取补充保护，随原登记移交，不以现状补写。"""
    from lib.harness.dispatch.admission_cli import _sha

    with connect(root) as conn:
        row = conn.execute("SELECT actor,receipt FROM operations WHERE digest=?", (key,)).fetchone()
    if not row:
        return None
    receipt = records.decode(row["receipt"])
    link = receipt.get("link") if isinstance(receipt, dict) else None
    node = link.get("node") if isinstance(link, dict) else None
    if (not isinstance(receipt, dict) or receipt.get("key") != key or receipt.get("actor") != row["actor"]
            or not isinstance(node, list) or len(node) != 7 or not all(type(v) is int for v in node)
            or not stat.S_ISLNK(node[2]) or node[3] != 1):
        raise TaskGraphError("invalid mount recovery receipt")
    _sha(link.get("target_sha256"))
    _sha(receipt.pop("user_event", None))
    if _sha(receipt.pop("snapshot", None)) != records.digest(encode(receipt).encode()):
        raise TaskGraphError("mount recovery scope changed")
    return link


def _has_baselines(conn):
    return conn.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='registration_baselines'").fetchone()


def bound_document(conn, owner, path, request, *, disposition="registered"):
    """按原件、请求、所有者及登记状态读取凭证。退役状态只用于核验原回执。"""
    from lib.harness.dispatch.admission_cli import _sha

    row = _has_baselines(conn) and conn.execute("""SELECT b.original_sha256,b.sha256
        FROM registration_baselines b JOIN registrations r USING(path)
        WHERE path=? AND request=? AND owner=? AND disposition=?""",
        (path, request, owner, disposition)).fetchone()
    if not row:
        raise TaskGraphError("missing document baseline registration; restore the original PM pool evidence")
    return {key: _sha(value) for key, value in dict(row).items()}


def confirm_document(conn, root, owner, path, request, expected):
    """移交提交与回执重放都核对预览绑定的登记和基线文件。"""
    binding = bound_document(conn, owner, path, request)
    digest = binding["sha256"]
    if binding != expected or _sidecar_sha(storage.document_path(root, digest)) != digest:
        raise TaskGraphError("document baseline changed during maintenance")


def publication_owner(root, path, requests):
    """发布锁内定位唯一登记。独立图仍可更新，但不能用同请求的副本跳过原件检查。"""
    with connect(root) as conn:
        row = conn.execute("SELECT owner,disposition FROM registrations WHERE path=?", (path,)).fetchone()
        if row and row["disposition"] == "registered":
            return row["owner"]
        if row or any(conn.execute("SELECT 1 FROM requests WHERE request=?", (name,)).fetchone()
                      for name in requests):
            raise TaskGraphError("delivery requires the registered original for this request")
    return None


def require_canonical(file):
    from lib.harness.dispatch.admission_cli import physical_name
    if physical_name(file) != file:
        raise TaskGraphError("use the physical spelling of the registered original")


def require_owner(root, owner, snap):
    with connect(root) as conn:
        if not conn.execute("""SELECT 1 FROM registrations WHERE owner=? AND path=? AND sha=?
                AND disposition='registered' AND settled=0""",
                (owner, snap.descriptor["path"], snap.descriptor["sha256"])).fetchone():
            raise TaskGraphError("claim requires the current registered original and owner")


def register(root, owner, snap, settled, *, index=None, data=None, write=None, intake=None, documents=None,
             mount=None):
    path = snap.descriptor["path"]
    if data is not None and not data["records"][path].get("durable"):
        require_canonical(Path(path))
    with connect(root, write=True) as conn:
        plan = _project(root, snap.source, snap.descriptor["sha256"], conn, path)
        plan.update(action="register", owner=owner, settled=settled)
        if intake:
            plan["intake"] = intake
        if documents:
            plan["documents"] = {request: records.digest(raw) for request, raw in documents.items()}
        row = conn.execute("SELECT * FROM registrations WHERE path=?", (path,)).fetchone()
        if row and (row["owner"] != owner or row["disposition"] == "abandoned"):
            raise TaskGraphError("request ownership overlaps another PM pool or abandoned original")
        if mount:
            if (not row or row["creator"] != owner or row["settled"] or settled
                    or row["generation"] != mount["generation"] or row["sha"] != plan["sha"]
                    or conn.execute("SELECT 1 FROM operations WHERE digest=?", (mount["key"],)).fetchone()):
                raise TaskGraphError("stale or already applied mount recovery")
            confirm_document(conn, root, owner, path, mount["request_id"], mount["baseline"])
            plan["mount"] = mount
        # 准备、追加批次和重复登记都不能为已登记的请求补签基线。
        if not row and not documents:
            raise TaskGraphError("new registration requires document baseline evidence")
        has_baselines = _has_baselines(conn)
        for request in {task["request_id"] for task in snap.tasks}:
            existing = has_baselines and conn.execute(
                "SELECT 1 FROM registration_baselines WHERE path=? AND request=?", (path, request)).fetchone()
            if request in (documents or {}):
                if existing or (row and conn.execute("SELECT 1 FROM requests WHERE path=? AND request=?",
                                                     (path, request)).fetchone()):
                    raise TaskGraphError("cannot replace the original document baseline")
            elif not existing:
                raise TaskGraphError("missing document baseline registration; restore the original PM pool evidence")
        # 仅已结算单包可作为清理时需要保护的只读引用。引用不取得另一 PM 的请求归属。
        if settled and snap.binding["kind"] != "graph" and not plan["leases"] and not plan["executions"]:
            plan["requests"] = [request for request in plan["requests"] if not conn.execute(
                """SELECT 1 FROM requests JOIN registrations USING(path)
                   WHERE request=? AND owner<>?""", (request, owner)).fetchone()]
        _check(conn, owner, path, plan["requests"], plan["leases"])
        if row and row["sha"] != plan["sha"] and conn.execute(
                "SELECT 1 FROM executions WHERE path=?", (path,)).fetchone():
            raise TaskGraphError("active record changed outside the registered publication")
        if write is None:
            if mount or not row or row["sha"] != plan["sha"] or row["settled"] != settled:
                _registered(conn, path, plan)
            return
        _stage(conn, path, index, data, plan)

    def publish():
        # 只有已预留的登记才写一次基线。索引最后落盘，崩溃恢复用它判断提交方向。
        for request, body in (documents or {}).items():
            file = storage.document_path(root, plan["documents"][request])
            with storage.state_directory(file.parent, create=False):
                if os.path.lexists(file):
                    raise TaskGraphError("document registration already exists")
                storage.store_bytes(file, body)
        write()

    _complete(root, path, index, publish)


def require_idle(conn, path):
    if conn.execute("""SELECT 1 FROM leases WHERE path=? UNION ALL
                       SELECT 1 FROM executions WHERE path=? LIMIT 1""", (path, path)).fetchone():
        raise TaskGraphError("active resource leases or executions prevent this operation")


def archive(root, path, sha, index, data, write):
    with connect(root, write=True) as conn:
        require_idle(conn, path)
        if not conn.execute("SELECT 1 FROM registrations WHERE path=? AND sha=? AND owner=?",
                            (path, sha, index.parent.name)).fetchone():
            raise TaskGraphError("archive requires current registered original")
        _stage(conn, path, index, data, dict(action="archive", sha=sha, requests=[], leases=[]))
    _complete(root, path, index, write)


def finish(conn, path, current, *, sidecar=False, root=None):
    row = conn.execute("SELECT * FROM pending WHERE path=?", (path,)).fetchone()
    if not row:
        return
    plan = json.loads(row["planned"])
    if sidecar != ("sidecar" in plan):
        raise TaskGraphError("pending task registration must be reconciled first")
    if sidecar and plan["action"] == "register":
        for digest in plan.get("documents", {}).values():
            document = storage.document_path(root, digest)
            observed = _sidecar_sha(document)
            if current == plan["desired"] and observed != digest:
                raise TaskGraphError("pending registration requires the original document baseline")
            if current != plan["desired"] and current == row["prior"] and observed == digest:
                # 登记未发布，且仍是此次随机登记标识对应的文件。不得清理已绑定的历史证据。
                if not _has_baselines(conn) or not conn.execute(
                        "SELECT 1 FROM registration_baselines WHERE sha256=?", (digest,)).fetchone():
                    document.unlink()
                    storage.sync_directory(document.parent)
    if current == plan.get("desired", plan["sha"]):
        if plan.get("intake"):
            key, disposition = plan["intake"]
            conn.execute("INSERT INTO operations VALUES(?,?,?)",
                         ("intake:" + key, plan["owner"], encode(disposition)))
        if not sidecar:
            _apply(conn, path, plan)
            if recovery := plan.get("recovery"):
                # 新槽已落盘且旧原件留存。归属、原件代次、释放租约和防重回执同一事务提交。
                # 若原子替换后进程中断，reconcile 仅按原件前后两个摘要完成或取消本次恢复。
                conn.execute("UPDATE registrations SET owner=? WHERE path=?", (recovery["destination"], path))
                conn.execute("INSERT INTO operations VALUES(?,?,?)",
                             (recovery["operation"], recovery["actor"], encode({**recovery, "after": current})))
                for task in recovery["tasks"]:
                    conn.execute("INSERT OR REPLACE INTO operations VALUES(?,?,?)",
                                 (_fence(path, task, recovery["owner"], recovery["baseline"]),
                                  recovery["owner"], encode(recovery["operation"])))
                _event(conn, "project-recovery", path, recovery)
        elif plan["action"] == "register":
            _registered(conn, path, plan)
        elif plan["action"] == "intake":
            _event(conn, "intake", path, plan["intake"][0])
        elif plan["action"] == "archive":
            # 归档事件继续定位原始基线，不把历史文件带入同路径以后的新登记。
            archived = []
            if _has_baselines(conn):
                archived = [dict(row) for row in conn.execute("""SELECT request,original_sha256,sha256
                    FROM registration_baselines WHERE path=? ORDER BY request""", (path,))]
                conn.execute("DELETE FROM registration_baselines WHERE path=?", (path,))
            _event(conn, "archive", path, {"document_baselines": archived})
            for table in ("requests", "registrations"):
                conn.execute(f"DELETE FROM {table} WHERE path=?", (path,))
        elif plan["action"] == "execution":
            operation = {"slot": plan["slot"], "digest": current}
            # 与执行名额同一提交点。侧车尚未发布时旧租约仍在，恢复中断也只消费一次。
            if plan.get("lease_returned"):
                conn.execute("DELETE FROM leases WHERE path=? AND task=?", (path, plan["task"]))
                operation["lease_returned"] = True
            for task, workspace, node, names, locks in plan["leases"]:
                conn.execute("INSERT INTO leases VALUES(?,?,?,?,?,?)",
                             (path, task, workspace, encode(node), encode(names), encode(locks)))
            conn.execute("INSERT OR REPLACE INTO operations VALUES(?,?,?)",
                         (plan["key"], plan["owner"], encode(operation)))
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
def publication(root, logical, stored, before, body, *, export=False, recovery=None):
    """调用方持原件目录锁。在外部原子替换两侧同时保护旧占用和新占用。"""
    if root is None or not available(root):
        yield
        return
    if stored == logical and before is not None:
        require_canonical(logical)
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
    with connect(root, write=True) as conn:
        finish(conn, path, prior)
        plan = _project(root, records.decode(body), records.digest(body), conn, path)
        actual = conn.execute("SELECT * FROM registrations WHERE path=?", (path,)).fetchone()
        if actual["sha"] != prior or actual["disposition"] != "registered" or actual["owner"] != row["owner"]:
            raise TaskGraphError("resource generation changed; inspect original before publication")
        # 已经撤销的原领取不能借旧 PM 的 confirm_stop 或普通任务更新解锁。
        # 同图兄弟照常推进。仅通过恢复入口复核最新终态后释放对应任务。
        if b"detach:" in before:
            from lib.harness.dispatch.admission_cli import authoritative_tasks
            updated = {t["id"]: t for t in authoritative_tasks(records.decode(body))}
            for t in authoritative_tasks(records.decode(before)):
                if (t.get("withdrawal", {}).get("reason", "").startswith("detach:")
                        and t != updated.get(t["id"]) and (not recovery or t["id"] not in recovery["tasks"])
                        and fenced(conn, actual["owner"], path, t["id"],
                                   bound_document(conn, actual["owner"], path, t["request_id"]))):
                    raise TaskGraphError("detached writer requires verified project recovery")
        if recovery:
            if (recovery["owner"] != actual["owner"] or recovery["generation"] != actual["generation"]
                    or actual["settled"] or recovery["before"] != prior):
                raise TaskGraphError("stale recovery authority")
            plan["recovery"] = recovery
        _check(conn, row["owner"], path, plan["requests"], plan["leases"])
        conn.execute("INSERT INTO pending VALUES(?,?,?)", (path, prior, encode(plan)))
    try:
        yield
    finally:
        current = records.digest(records.read_record(stored))
        with connect(root, write=True) as conn:
            finish(conn, path, current)


def settle(root, path, sha):
    with connect(root, write=True) as conn:
        require_idle(conn, path)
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
            finish(conn, path, _sidecar_sha(file), sidecar=True, root=root)


def reconcile(root, *, requests=None):
    """崩溃恢复仅访问未提交的发布，目录锁排除仍在替换的进程。"""
    from lib.harness.dispatch.pool_records import record_storage

    if not available(root):
        return
    with connect(root) as conn:
        # 定向释放只恢复目标登记与同请求尚未完成的新登记。其余未决发布继续参与占用冲突检查。
        pending = []
        for row in conn.execute("SELECT * FROM pending"):
            plan = json.loads(row["planned"])
            if (requests is None or requests.intersection(plan["requests"]) or
                    any(r[0] in requests for r in conn.execute("SELECT request FROM requests WHERE path=?", (row["path"],)))):
                pending.append((row["path"], plan))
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


def isolated(conn, path):
    """只认本代撤销事件和仍与前像逐字一致的保留租约。不得用于授权或重新领取。"""
    event = conn.execute("""SELECT e.detail FROM registrations r JOIN events e
        USING(path,owner,generation,sha) WHERE path=? AND r.disposition='abandoned'
        AND r.settled=0 AND e.action='isolate'""", (path,)).fetchone()
    if not event:
        return None
    detail = records.decode(event["detail"])
    held = [dict(r) for r in conn.execute("SELECT * FROM leases WHERE path=? ORDER BY task", (path,))]
    if (held != [r for r in detail["resources"]["leases"] if r["task"] in detail["protected"]]
            or not detail["approval"]["release"]):
        raise TaskGraphError("isolation lease evidence changed")
    return detail


def detached_execution(conn, owner, target, basis, instance, digest):
    # 仅复查已解绑的原执行历史。活跃实例的读、写、恢复仍须 execution_state
    # 核验实时绑定，绝不能以这个保留名额重新取得执行权限。
    path, task = target["record"], target["task_id"]
    latest = _last_execution(conn, _execution_key(path, task, basis, instance))
    row = conn.execute("""SELECT slot FROM executions JOIN registrations USING(path)
        WHERE path=? AND task=? AND basis=? AND instance=? AND owner=? AND disposition='registered'""",
        (path, task, basis, encode(None), owner)).fetchone()
    if not row and (detail := isolated(conn, path)) and task in detail["protected"]:
        row = next((r for r in detail["resources"]["executions"] if r["task"] == task
                    and r["basis"] == basis and r["instance"] == encode(instance)
                    and r["slot"] == (latest["slot"] if latest else "bound")), None)
    elif row and row["slot"] != "reserved":
        raise TaskGraphError("original detached execution changed")
    if not row or digest != (latest["digest"] if latest else "absent"):
        raise TaskGraphError("original detached execution changed")


def execution_state(conn, owner, target, basis, instance, digest, *, sha=None, lease_returned=None):
    path, task = target["record"], target["task_id"]
    key = _execution_key(path, task, basis, instance)
    latest = _last_execution(conn, key)
    row = conn.execute("""SELECT slot,sha FROM executions JOIN registrations USING(path)
        WHERE path=? AND task=? AND basis=? AND instance=? AND owner=? AND disposition='registered'""",
        (path, task, basis, encode(instance), owner)).fetchone()
    if (not row or (sha and row["sha"] != sha)
            or row["slot"] != (latest["slot"] if latest else "bound")
            or lease_returned is not None and lease_returned != (latest or {}).get("lease_returned", False)
            or digest != (latest["digest"] if latest else "absent")):
        raise TaskGraphError("execution does not match the registered generation and receipt")
    return key, row["slot"]


def execution(root, file, target, receipt, sha, sealed, *, resume_lease=None):
    """已验证的回执与 SQL 代次同步提交。恢复计划在同一写事务内仲裁并预留租约。"""
    path = target["record"]
    slot = "resumed" if receipt["resumed"] else "released"
    with connect(root, write=True) as conn:
        key, prior = execution_state(conn, file.parent.name, target, receipt["claim"]["previous_sha256"],
                                     receipt["agent_ref"], _sidecar_sha(file), sha=sha)
        if (slot == "resumed") != (prior == "released"):
            raise TaskGraphError("execution transition requires the previous signed turn")
        leases = []
        if slot == "resumed" and _last_execution(conn, key).get("lease_returned"):
            if not resume_lease or resume_lease[0] != target["task_id"]:
                raise TaskGraphError("resume requires the current Writer resources")
            if resume_lease[3] or resume_lease[4]:
                leases.append(resume_lease)
        # 跨 PM 和同 PM 都必须先预占。pending 与实际租约由同一事务交替保护，
        # 即使原件不变也不能让其他领取插入到冲突检查和续派之间。
        _check(conn, file.parent.name, path, (), leases, include_current=True)
        _stage(conn, path, file, sealed, dict(action="execution", task=target["task_id"], sha=sha,
                slot=slot, key=key, proof=receipt["execution_sha256"], requests=[], leases=leases,
                lease_returned=slot == "released" and receipt["schema_version"] == 2))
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
            if request and table == "executions":
                query += " WHERE t.path IN (SELECT path FROM requests WHERE request=?)"
                params = (request,)
            for row in conn.execute(query, params):
                item = dict(row)
                if table == "executions":
                    item["instance"] = json.loads(item["instance"])
                    if item["slot"] == "reserved" and conn.execute(
                            "SELECT 1 FROM events WHERE path=? AND action='project-recovery' LIMIT 1",
                            (item["path"],)).fetchone():
                        from lib.harness.dispatch.admission_cli import authoritative_tasks
                        raw = records.read_record(Path(item["path"]), root=root)
                        tasks = authoritative_tasks(records.decode(raw))
                        if any(t["id"] == item["task"] and revoked(
                                conn, item["owner"], item["path"], t, records.digest(raw)) for t in tasks):
                            continue
                    item["review_due"] = item["slot"] != "released" and time.time() - item["observed"] >= REVIEW_SECONDS
                elif table == "leases":
                    detail = isolated(conn, item["path"])
                    if detail:
                        if request and detail["request"] != request:
                            continue
                        item.update(request_id=detail["request"], management_revoked=True,
                                    next_action="verify_isolation")
                    elif request and not conn.execute("SELECT 1 FROM requests WHERE path=? AND request=?",
                                                      (item["path"], request)).fetchone():
                        continue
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


def registered_owners(root, key=None):
    """仅从账本发现应存在的 PM 槽，缺失目录不能降级为空池。"""
    if not available(root):
        return set()
    with connect(root) as conn:
        query = "SELECT DISTINCT owner FROM registrations WHERE disposition='registered'"
        owners = {row[0] for row in conn.execute(query + (" AND owner=?" if key else ""), (key,) if key else ())}
        for row in conn.execute("SELECT planned FROM pending"):
            plan = json.loads(row[0])
            if "sidecar" in plan and (key is None or plan["owner"] == key):
                owners.add(plan["owner"])
        return owners


class MissingRegistration(TaskGraphError):
    """索引有定位，但既无当前登记也无归档证据，禁止用于授权。"""


def assignments(root, data, *, unregistered=None):
    """索引只持有本 PM 的定位与执行凭证。归属只认账本，不能从旧索引或历史移交补造。"""
    entries = data["records"]
    with connect(root) as conn:
        expected = {row[0] for row in conn.execute(
            "SELECT path FROM registrations WHERE owner=? AND disposition='registered'", (data["pm"],))}
        for path in sorted(expected - entries.keys()):
            if unregistered is None:
                raise MissingRegistration(f"missing registered original in current PM index: {path}")
            unregistered[path] = None
        # 接管先完整落盘目标索引。提交前该项无权使用，提交后源索引的旧项失效。
        # 归档后双方都不再拥有它。没有登记或归档事实时不把丢失的登记静默当成历史。
        for path in sorted(entries.keys() - expected):
            if not conn.execute("SELECT 1 FROM registrations WHERE path=?", (path,)).fetchone() and not conn.execute(
                    "SELECT 1 FROM events WHERE path=? AND action='archive' LIMIT 1", (path,)).fetchone():
                if unregistered is None:
                    raise MissingRegistration(f"missing project registration for indexed original: {path}")
                unregistered[path] = entries[path]
            del entries[path]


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
