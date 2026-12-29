"""共享原件解码、摘要和物理文件指纹。"""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import stat
from typing import Any

from lib.runtime.contracts import Fault, TaskGraphError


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
            raise TaskGraphError(f"duplicate JSON key: {key}", code=Fault.CORRUPT)
        result[key] = value
    return result


def decode(body: bytes | str) -> Any:
    """Decode UTF-8 JSON with duplicate-key rejection."""
    text = body.decode("utf-8") if isinstance(body, bytes) else body
    return json.loads(text, object_pairs_hook=_unique_object)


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
        if parent is None:
            from lib.runtime.platform_fs import directory_path_binding
            verify = directory_path_binding(Path(name).absolute(), descriptor)
        else:
            def verify():
                if not os.path.samestat(os.stat(name, dir_fd=parent, follow_symlinks=False), os.fstat(descriptor)):
                    raise TaskGraphError("scratch directory moved or replaced", code=Fault.CHANGED)
        verify()
        yield descriptor
        verify()
    finally:
        os.close(descriptor)


def _scoped_content(root: Path, relative: str) -> list | None:
    """Read an explicit file digest and executable bit without following symlinks."""
    target = root / relative
    if root.is_symlink() or any(parent.is_symlink() for parent in target.parents if parent.is_relative_to(root)):
        raise TaskGraphError("request QA content root and parents must be physical directories")
    if target.is_symlink():
        raise TaskGraphError("request QA content must not use symlinks")
    if target.is_dir() or not target.exists():
        return None
    return [file_digest(root, relative), target.lstat().st_mode & 0o111]


def session_payload(raw):
    if len(raw) > 1048576:
        raise TaskGraphError("session payload exceeds 1 MiB", code=Fault.SIZE)
    value = decode(raw)
    json.dumps(value, allow_nan=False)  # Reject NaN, infinities and overflowing exponents.
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object for this session action")
    return value
