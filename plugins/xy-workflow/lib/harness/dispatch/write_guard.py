"""Shared advisory write sets. No queue, assignments, receipts, or time-based stealing.

Host adapters must isolate writers that cannot be checked before landing a batch.
Only the coordinator that verified stop may release a generation.
"""
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import sqlite3
import stat
import subprocess
import tempfile
import time

from lib.harness.dispatch import admission_cli, private_storage
from lib.harness.task_graph.fields import safe_relative_path
from lib.harness.task_graph.model import TaskGraphError
from lib.runtime.platform_fs import directory_lock


def storage_root():
    # Neither HOME nor the plugin data root is shared reliably across hosts.
    return Path(pwd.getpwuid(os.getuid()).pw_dir) / ".xy-workflow-guards"


def _require(condition, message):
    if not condition:
        raise TaskGraphError(message)


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _legacy(root):
    """Read-only veto. An old launcher outside this protocol must be quiesced first."""
    from plugins.runtime_store import plugin_data_root
    for host, key in (("codex", "PLUGIN_DATA"), ("claude", "CLAUDE_PLUGIN_DATA")):
        if not os.environ.get(key):
            continue
        base = plugin_data_root(host)
        folder = base / "task-pools/projects" / hashlib.sha256(str(root).encode()).hexdigest()
        db = folder / ".admission/active.sqlite3"
        for directory in (folder.parent.parent, folder.parent, folder, db.parent):
            if not os.path.lexists(directory):
                break
            _require(stat.S_ISDIR(directory.lstat().st_mode), "unsafe legacy guard path")
        else:
            info = db.lstat()
            _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid()
                     and not info.st_mode & 0o077, "unsafe legacy ledger")
            for suffix in ("-journal", "-wal", "-shm"):
                _require(not os.path.lexists(str(db) + suffix), "pending legacy transaction")
            with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
                conn.execute("PRAGMA trusted_schema=OFF")
                conn.execute("BEGIN")
                tables = ["pending", "leases", "executions"]
                if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='isolated_leases'").fetchone():
                    tables.append("isolated_leases")
                for table in tables:
                    _require(not conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone(),
                             "legacy workspace may still be writable, verify stop or isolate")
        if os.path.lexists(folder):
            _require(os.path.lexists(db), "missing legacy guard ledger")


def _snapshot(root, names):
    """Capture actual files including untracked bytes, directory contents and index entries."""
    result = {}
    def visit(path):
        try:
            info = path.lstat()
        except FileNotFoundError:
            result[str(path)] = None
            return
        stamp = (info.st_dev, info.st_ino, info.st_mode, info.st_ctime_ns)
        if stat.S_ISDIR(info.st_mode):
            result[str(path)] = stamp
            for child in path.iterdir():
                visit(child)
        else:
            _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "unsafe write target")
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as source:
                _require(os.path.samestat(info, os.fstat(source.fileno())), "write target replaced")
                result[str(path)] = (*stamp, hashlib.file_digest(source, "sha256").hexdigest())
        _require(path.lstat().st_ctime_ns == info.st_ctime_ns, "target changed during capture")

    modes = {}
    for name in names:
        admission_cli._resource_identity(root / name, modes)
        visit(root / name)
    if names and any(os.path.lexists(p / ".git") for p in (root, *root.parents)):
        index = subprocess.run(["git", "--literal-pathspecs", "-C", str(root), "ls-files", "-sz", "--", *names],
                               env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
                               timeout=10, capture_output=True, check=True)
        result["index"] = hashlib.sha256(index.stdout).hexdigest()
    return _digest(result)


def prepare_directory():
    """Coordinate first use with a downgrade that observed no arbiter yet."""
    base = storage_root()
    if not os.path.lexists(base):
        with directory_lock(base.parent, shared=True, deadline=time.monotonic()+5):
            base.mkdir(mode=0o700, exist_ok=True)


@contextmanager
def _transaction(root, *, read=False):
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
                 "unsafe shared guard location")
        with directory_lock(base, shared=read, deadline=time.monotonic()+10) as fd:
            _require(os.path.samestat(os.fstat(fd), info), "guard directory replaced")
            file = base / "active.json"
            rows = []
            if os.path.lexists(file):
                s = file.lstat()
                _require(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and s.st_uid == os.getuid()
                         and not s.st_mode & 0o077, "unsafe guard data")
                data = json.loads(file.read_bytes())
                rows = data["guards"]
                _require(isinstance(rows, list) and data["checksum"] == _digest(rows), "damaged write guards")
            elif os.path.lexists(base / "initialized"):
                raise TaskGraphError("missing write guards")
            yield root, rows
            if not read:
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
    except (OSError, RuntimeError, TypeError, KeyError, ValueError, sqlite3.Error, subprocess.SubprocessError) as exc:
        if isinstance(exc, TaskGraphError):
            raise
        raise TaskGraphError(f"shared write guard unavailable: {exc}") from exc


def _matches(root, row):
    same = row["node"] == private_storage.node_identity(root)
    _require(same or row["root"] != str(root), "workspace replaced under guard")
    return same


def _conflicts(root, rows, paths, locks):
    owners = []
    modes = {}
    wanted = [admission_cli._resource_identity(root / p, modes) for p in paths]
    for row in rows:
        same = _matches(root, row)
        other = root if same else Path(row["root"])
        if not (root.is_relative_to(other) or other.is_relative_to(root)):
            continue
        _require(private_storage.node_identity(other) == row["node"], "protected directory changed")
        held = [admission_cli._resource_identity(other / p, modes) for p in row["paths"]]
        if set(locks).intersection(row["locks"]) or any(a.overlaps(b) for a in wanted for b in held):
            owners.append(row["owner"])
    return owners


def conflicts(root, paths, locks=()):
    """A readiness hint only. Acquisition repeats this check under the exclusive lock."""
    with _transaction(root, read=True) as (root, rows):
        return _conflicts(root, rows, paths, locks)


def acquire(root, owner, paths, locks=(), *, token=None):
    _require(isinstance(owner, str) and owner.strip() and isinstance(paths, (list, tuple))
             and isinstance(locks, (list, tuple)) and (paths or locks)
             and all(isinstance(s, str) and s.strip() for s in locks), "invalid write guard request")
    paths = sorted({safe_relative_path(p, "guard path") for p in paths})
    _require(all(".git" not in (x.casefold() for x in Path(p).parts) and "*" not in p for p in paths),
             "guard requires concrete paths outside Git metadata")
    with _transaction(root) as (root, rows):
        _legacy(root)
        _require(not _conflicts(root, rows, paths, locks), "write guard conflict")
        if token is None:
            token = secrets.token_hex(32)
        _require(isinstance(token, str) and re.fullmatch("[0-9a-f]{64}", token)
                 and all(row["generation"] != _digest(token) for row in rows),
                 "invalid or duplicate write guard generation")
        rows.append(dict(root=str(root), node=private_storage.node_identity(root), owner=owner,
                         generation=_digest(token), paths=paths, locks=sorted(set(locks)),
                         baseline=_snapshot(root, paths)))
        return token


def _find(root, rows, owner, token):
    for row in rows:
        if _matches(root, row) and row["owner"] == owner and row["generation"] == _digest(token):
            return row
    raise TaskGraphError("unknown or stale write guard generation")


def held(root, owner, token):
    """Check live ownership after writes, without requiring the pre-write baseline."""
    with _transaction(root, read=True) as (root, rows):
        _find(root, rows, owner, token)
        _legacy(root)
        return True


def check(root, owner, token):
    with _transaction(root, read=True) as (root, rows):
        row = _find(root, rows, owner, token)
        _legacy(root)
        _require(_snapshot(root, row["paths"]) == row["baseline"], "write guard baseline changed")


def release(root, owner, token, *, stopped):
    _require(stopped is True, "verified stop or isolation required")
    with _transaction(root) as (root, rows):
        rows.remove(_find(root, rows, owner, token))


def view(root):
    with _transaction(root, read=True) as (root, rows):
        return [{key: row[key] for key in ("owner", "paths", "locks", "generation")}
                for row in rows if _matches(root, row)]
