"""Scoped read-only Git helpers for C+ session repository snapshots and patch checks."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import os
from pathlib import Path
import re
import subprocess
from time import monotonic
from typing import Any


class DeliveryError(ValueError):
    """Git inspection or repository boundary error."""


_LOCAL_OBJECTS_ONLY = ContextVar("worktree_git_local_objects_only", default=False)
_REVISION_RE = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")


@contextmanager
def local_objects_only():
    """Restrict read-only Git subprocesses to local object storage."""
    token = _LOCAL_OBJECTS_ONLY.set(True)
    try:
        yield
    finally:
        _LOCAL_OBJECTS_ONLY.reset(token)


def git(repo: Path, *arguments: str, allowed: tuple[int, ...] = (0,), stdin: bytes | None = None,
        deadline: float | None = None) -> bytes:
    """Invoke git with explicit cwd and sanitized GIT_* environment."""
    environment = dict(os.environ)
    for key in tuple(environment):
        if key.startswith("GIT_") and key not in {"GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"}:
            environment.pop(key)
    environment["GIT_OPTIONAL_LOCKS"] = "0"
    if _LOCAL_OBJECTS_ONLY.get():
        environment.update(GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="")
    timeout: float = 45
    if deadline is not None:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise DeliveryError(f"Git deadline expired before git {arguments[0]}")
        timeout = min(timeout, remaining)
    result = subprocess.run(["git", "--literal-pathspecs", "-C", str(repo), *arguments],
                            env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            input=stdin, check=False, timeout=timeout)
    if result.returncode not in allowed:
        raise DeliveryError(result.stderr.decode("utf-8", errors="replace").strip()
                            or f"git {arguments[0]} failed ({result.returncode})")
    return result.stdout


def repository(path: Path, *, deadline: float | None = None) -> Path:
    """Require path to identify an exact Git repository/worktree root."""
    root = path.resolve(strict=True)
    actual = Path(git(root, "rev-parse", "--show-toplevel", deadline=deadline).decode().strip()).resolve(strict=True)
    if not root.samefile(actual):
        raise DeliveryError("--repo must identify the exact repository/worktree root")
    return root


def private_dir(repo: Path, *, deadline: float | None = None) -> Path:
    """Return the absolute checkout-specific Git directory."""
    return Path(git(repo, "rev-parse", "--absolute-git-dir", deadline=deadline).decode().strip()).resolve(strict=True)


def object_id(repo: Path, value: str) -> str:
    if not isinstance(value, str) or not _REVISION_RE.fullmatch(value):
        raise DeliveryError("revision must be a full lowercase Git commit ID")
    actual = git(repo, "rev-parse", "--verify", f"{value}^{{commit}}").decode().strip()
    if actual != value:
        raise DeliveryError("revision must be the exact commit ID, not an alias")
    return actual


def ancestor(repo: Path, base: str, tip: str) -> None:
    git(repo, "merge-base", "--is-ancestor", base, tip)


def diff_bytes(repo: Path, *revisions: str) -> bytes:
    """Deterministic binary diff bytes without external diff drivers or renames."""
    return git(repo, "diff", "--binary", "--full-index", "--no-renames", "--no-ext-diff",
               "--no-textconv", *revisions, "--")


def scope(repo: Path, base: str, tip: str) -> dict[str, Any]:
    """Deterministic diff fingerprint and changed path list between two exact commits."""
    object_id(repo, base)
    object_id(repo, tip)
    ancestor(repo, base, tip)
    patch = diff_bytes(repo, base, tip)
    paths = git(repo, "diff", "--name-only", "--no-renames", "-z", base, tip, "--").split(b"\0")
    return {"path": ".", "base_revision": base, "head_revision": tip,
            "diff_fingerprint": hashlib.sha256(patch).hexdigest(),
            "changed_paths": sorted(os.fsdecode(path) for path in paths if path)}
