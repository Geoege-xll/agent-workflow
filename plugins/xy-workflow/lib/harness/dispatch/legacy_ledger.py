"""Read-only validation of pre-C+ protection and historical evidence."""
from contextlib import contextmanager, closing
import json
import os
from pathlib import Path
import sqlite3
import stat

from lib.harness.dispatch import private_storage as storage
from lib.harness.dispatch.state_contract import LEDGER_VERSION
from lib.harness.dispatch.continuation import active
from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError, exclusive_paths
from lib.harness.task_graph.request_scope import request_scopes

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


@contextmanager
def connect(root, *, preflight=True):
    with _connection(storage.legacy_project_dir(root) / ".admission", preflight=preflight) as conn:
        if [r[0] for r in conn.execute("SELECT identity FROM project")] != [_identity(root)]:
            raise TaskGraphError("project identity or resource ledger changed")
        yield conn


@contextmanager
def _connection(folder, *, preflight=True):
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
            mode = "ro"
            with closing(sqlite3.connect(db.as_uri() + "?mode=" + mode, uri=True, timeout=3)) as conn:
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA trusted_schema=OFF")
                conn.execute("BEGIN")
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                if version != LEDGER_VERSION:
                    raise TaskGraphError(f"unsupported resource ledger version {version}")
                if _private(db) != node:
                    raise TaskGraphError("project identity or resource ledger changed")
                yield conn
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
            if (not root.is_absolute() or storage.legacy_project_dir(root) != project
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
    project = storage.legacy_project_dir(root)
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


def _renewal_key(path, sha):
    return "renewed:" + records.digest(encode([path, sha]).encode())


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


def recheck_key(path, task):
    binding = [path, task["id"], task["request_id"], task["agent_ref"], task["claim_basis_sha256"],
               task["task_revision"], task["revision_source"]]
    return "recheck:" + records.digest(encode(binding).encode())


def registered_recheck(root, index, path, task):
    if not task.get("revision_source", "").startswith("Recheck original delivery: "):
        return False
    with connect(root) as conn:
        return bool(conn.execute("SELECT 1 FROM operations WHERE digest=? AND actor=?",
                                 (recheck_key(str(path), task), index.parent.name)).fetchone())


@contextmanager
def publication(root, logical, stored, before, body, *, export=False, recovery=None, recheck=False):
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
    if row is not None:
        raise TaskGraphError("historical records are immutable, start a new approved session task")
    yield


def recover_slot(root, slot, *, shared):
    # 已持该 PM 的锁。只在上一次进程未完成时读对应的索引/回执，不读取其它任务原件。
    if not available(root):
        return
    with connect(root) as conn:
        pending = [(row["path"], plan) for row in conn.execute("SELECT path,planned FROM pending")
                   if "sidecar" in (plan := json.loads(row["planned"])) and plan["owner"] == slot.name]
    if pending:
        raise TaskGraphError("unfinished historical publication, preserve the original files")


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
