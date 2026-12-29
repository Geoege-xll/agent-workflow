"""Cross-host exclusive resources. Legacy paths have no ownership semantics."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import stat
import tempfile
import time

from lib.harness.dispatch import private_storage
from lib.harness.task_graph.model import TaskGraphError, exclusive_locks
from lib.runtime.platform_fs import directory_lock
from lib.runtime.contracts import Fault


def storage_root():
    # Neither HOME nor the plugin data root is shared reliably across hosts.
    return Path(pwd.getpwuid(os.getuid()).pw_dir) / ".xy-workflow-guards"


def _require(condition, message, *, code=Fault.CONTRACT):
    if not condition:
        raise TaskGraphError(message, code=code)


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def prepare_directory():
    """Coordinate first use with a downgrade that observed no arbiter yet."""
    base = storage_root()
    if not os.path.lexists(base):
        with directory_lock(base.parent, shared=True, deadline=time.monotonic()+5):
            base.mkdir(mode=0o700, exist_ok=True)


@contextmanager
def _transaction(root, *, read=False, skip_unchanged=False):
    try:
        root = Path(root).resolve(strict=True)
        base = storage_root()
        _require(root.is_dir() and not base.is_relative_to(root) and not root.is_relative_to(base),
                 "invalid guard workspace")
        _require(base.resolve() == base, "unsafe shared guard location")
        if not read:
            prepare_directory()
        try:
            info = base.lstat()
        except FileNotFoundError:
            if read:
                yield root, []
                return
            raise
        _require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077,
                 "unsafe shared guard location", code=Fault.PERMISSION)
        with directory_lock(base, shared=read, deadline=time.monotonic()+10) as fd:
            _require(os.path.samestat(os.fstat(fd), info), "guard directory replaced")
            file = base / "active.json"
            rows = []
            if os.path.lexists(file):
                s = file.lstat()
                _require(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and s.st_uid == os.getuid()
                         and not s.st_mode & 0o077, "unsafe guard data", code=Fault.PERMISSION)
                data = json.loads(file.read_bytes())
                rows = data["guards"]
                _require(isinstance(rows, list) and data["checksum"] == _digest(rows), "damaged write guards", code=Fault.CORRUPT)
            elif os.path.lexists(base / "initialized"):
                raise TaskGraphError("missing write guards", code=Fault.MISSING)
            before = _digest(rows) if skip_unchanged else None
            yield root, rows
            if not read and (not skip_unchanged or before != _digest(rows)):
                with tempfile.TemporaryDirectory(dir=base) as tmp:
                    out = Path(tmp) / "guards"
                    with os.fdopen(os.open(out, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as stream:
                        json.dump(dict(guards=rows, checksum=_digest(rows)), stream)
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.replace(out, file)
                    if not os.path.lexists(base / "initialized"):
                        (base / "initialized").touch(mode=0o600, exist_ok=False)
                    os.fsync(fd)
    except (OSError, RuntimeError, TypeError, KeyError, ValueError) as exc:
        if isinstance(exc, TaskGraphError):
            raise
        raise TaskGraphError(f"shared write guard unavailable: {exc}") from exc


def _matches(root, row):
    same = row["node"] == private_storage.node_identity(root)
    _require(same or row["root"] != str(root), "workspace replaced under guard")
    return same


def _related_after_move(root, node):
    """Resolve relocated project boundaries only for a matching exclusive key."""
    def fail(error):
        raise error

    if any(private_storage.node_identity(parent) == node for parent in root.parents):
        return True
    return any(os.lstat(folder).st_ino == node[1] and private_storage.node_identity(Path(folder)) == node
               for folder, _, _ in os.walk(root, onerror=fail))


def _conflicts(root, rows, locks):
    owners = []
    requested = set(locks)
    for row in rows:
        if not requested.intersection(exclusive_locks(row["locks"])):
            continue
        same = _matches(root, row)
        other = root if same else Path(row["root"])
        related = same or root.is_relative_to(other) or other.is_relative_to(root)
        if not same:
            try:
                intact = private_storage.node_identity(other) == row["node"]
            except FileNotFoundError:
                intact = False
            if not intact:
                # DDL applies across the project, including a relocated nested
                # checkout. A missing sibling alone does not establish overlap.
                related = related or _related_after_move(root, row["node"])
        if related:
            owners.append(row["owner"])
    return owners


def conflicts(root, locks):
    requested = exclusive_locks(locks)
    if not requested:
        return []
    with _transaction(root, read=True) as (root, rows):
        return _conflicts(root, rows, requested)


def acquire(root, owner, locks, *, token=None):
    requested = exclusive_locks(locks)
    _require(isinstance(owner, str) and owner.strip() and requested
             and all(isinstance(s, str) and s.strip() for s in requested), "invalid resource request")
    with _transaction(root) as (root, rows):
        _require(not _conflicts(root, rows, requested), "write guard conflict", code=Fault.BUSY)
        if token is None:
            token = secrets.token_hex(32)
        _require(isinstance(token, str) and re.fullmatch("[0-9a-f]{64}", token)
                 and all(row["generation"] != _digest(token) for row in rows),
                 "invalid or duplicate write guard generation")
        rows.append(dict(root=str(root), node=private_storage.node_identity(root), owner=owner,
                         generation=_digest(token), paths=[], locks=requested))
        return token


def _find(root, rows, owner, token, locks=None):
    for row in rows:
        if row["owner"] == owner and row["generation"] == _digest(token) and exclusive_locks(row["locks"]) and _matches(root, row):
            if locks is not None:
                _require(exclusive_locks(row["locks"]) == exclusive_locks(locks),
                         "resource locks changed; stop and relaunch the instance")
            return row
    raise TaskGraphError("unknown or stale write guard generation", code=Fault.CHANGED)


def held(root, owner, token, *, locks=None):
    with _transaction(root, read=True) as (root, rows):
        _find(root, rows, owner, token, locks)
        return True


def release(root, owner, token, *, stopped, locks=None, recheck=None, settled_ok=False):
    _require(stopped is True, "verified stop or isolation required", code=Fault.PENDING)
    with _transaction(root, skip_unchanged=settled_ok) as (root, rows):
        if settled_ok:
            # 只用于已提交的保护结算恢复。另一代可能已取得同一资源；
            # 原代不存在时事务已结算，绝不能使用新代的凭据释放资源。
            generation = _digest(token)
            matches = [row for row in rows if row["generation"] == generation]
            _require(len(matches) <= 1, "duplicate recovery guard generation", code=Fault.CORRUPT)
            if not matches:
                return
            _require(matches[0]["owner"] == owner, "recovery guard owner changed", code=Fault.CHANGED)
        row = _find(root, rows, owner, token, locks)
        if recheck:
            recheck(row)
        rows.remove(row)


def view(root):
    with _transaction(root, read=True) as (root, rows):
        return [dict(owner=row["owner"], generation=row["generation"], locks=locks)
                for row in rows if (locks := exclusive_locks(row["locks"])) and _matches(root, row)]
