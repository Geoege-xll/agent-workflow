"""Safe JSON decoding, SHA-256 digests, file fingerprints, and nofollow directory access."""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from typing import Any

from lib.harness.task_graph.model import TaskGraphError
from lib.runtime.plugin_resources import PLUGIN_ENV, builtin_source_path, read_builtin_source
from lib.runtime.safe_text import read_file
from lib.runtime.task_sources import project_root, validate_task_source


def digest(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def json_digest(value: Any) -> str:
    """Session and QA receipts use compact, sorted UTF-8 without ASCII escaping."""
    return digest(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode())


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject duplicate JSON keys so a later key cannot silently shadow an earlier one."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise TaskGraphError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def decode(body: bytes | str) -> Any:
    """Decode UTF-8 JSON with duplicate-key rejection."""
    text = body.decode("utf-8") if isinstance(body, bytes) else body
    return json.loads(text, object_pairs_hook=_unique_object)


def read_record(path: Path, *, root: Path | None = None) -> bytes:
    body = read_file(path.absolute())
    if body is None:
        raise TaskGraphError(f"missing record: {path}")
    return body


def _object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TaskGraphError(f"{label} must be an object")
    return value


def _relative_file(root: Path, relative: str) -> Path:
    """Fingerprint only explicitly listed regular files inside root."""
    if (not isinstance(relative, str) or not relative or "\\" in relative
            or Path(relative).is_absolute() or Path(relative).as_posix() != relative
            or ".." in Path(relative).parts):
        raise TaskGraphError(f"fingerprint path must be a normalized root-relative file: {relative!r}")
    path = root / relative
    for parent in path.parents:
        if parent == root:
            break
        if parent.is_symlink():
            raise TaskGraphError(f"fingerprint parent is a symlink: {parent}")
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise TaskGraphError(f"fingerprint target must be a single-link regular file: {path}")
    return path


def file_digest(root: Path, relative: str) -> str:
    path = _relative_file(root, relative)
    info = path.stat()
    hasher = hashlib.sha256()
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(descriptor, "rb") as stream:
        opened = os.fstat(stream.fileno())
        if (opened.st_dev, opened.st_ino, opened.st_nlink) != (info.st_dev, info.st_ino, 1):
            raise TaskGraphError(f"fingerprint target changed while opening: {path}")
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    current = path.lstat()
    if (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_mode, 1) != (
            current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns, current.st_mode, current.st_nlink):
        raise TaskGraphError(f"fingerprint target changed while reading: {path}")
    return hasher.hexdigest()


def document_digest(root: Path, relative: str) -> str:
    """Controlled documents may read the pinned built-in source; ordinary files stay project-scoped."""
    validate_task_source({}, root=root)
    if relative.startswith(".agent-workflow/"):
        raise TaskGraphError("obsolete .agent-workflow document source")
    if builtin_source_path(relative) is not None and PLUGIN_ENV in os.environ:
        return digest(read_builtin_source(relative))
    return file_digest(root, relative)


def fingerprints(root: Path, manifest: Any, selected: list[str]) -> dict[str, Any]:
    root = project_root(root)
    if selected:
        document = _object(manifest, "fingerprint receipt")
        manifest = {}
        for field in selected:
            for path, expected in _object(document.get(field), f"receipt.{field}").items():
                if path in manifest and manifest[path] != expected:
                    raise TaskGraphError(f"conflicting expected fingerprints: {path}")
                manifest[path] = expected
    if not isinstance(manifest, (list, dict)) or not manifest:
        raise TaskGraphError("fingerprint input must be a non-empty path array or expected SHA-256 map")
    if isinstance(manifest, dict) and any(
            not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value)
            for value in manifest.values()):
        raise TaskGraphError("expected fingerprints must be lowercase SHA-256 values")
    values = {name: file_digest(root, name) for name in manifest}
    changed = [name for name, value in values.items() if isinstance(manifest, dict) and manifest[name] != value]
    result = {"matched": not changed, "checked": len(values), "changed": changed}
    if isinstance(manifest, list):
        result["fingerprints"] = values
    return result


@contextmanager
def _scratch_directory(name, *, parent: int | None = None, create: bool = False):
    """Open or create a directory without following symlinks."""
    nofollow = getattr(os, "O_NOFOLLOW_ANY", os.O_NOFOLLOW) if parent is None else os.O_NOFOLLOW
    flags = os.O_RDONLY | os.O_DIRECTORY | nofollow | getattr(os, "O_CLOEXEC", 0)
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
        except FileExistsError:
            pass
    descriptor = os.open(name, flags, dir_fd=parent)
    try:
        yield descriptor
    finally:
        os.close(descriptor)
