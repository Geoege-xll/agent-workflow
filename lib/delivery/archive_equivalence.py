"""Business adapter for a caller-selected authoritative ZIP and its expanded tree.

Harness compares only the returned file evidence against the original freeze.
The archive's role and the decision to retire the copy belong to its owner.
"""
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import stat
import zipfile

from lib.runtime.record_io import _scoped_content
from lib.runtime.scope_fields import _scope_path, conservative_path_key, safe_relative_path
from lib.runtime.contracts import TaskGraphError, require


@dataclass(frozen=True)
class ArchiveEvidence:
    target: str
    archive: str
    fingerprint: list
    files: dict


def archive_evidence(root, target, archive):
    try:
        return _archive_evidence(root, target, archive)
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError) as exc:
        raise TaskGraphError("invalid or unsupported authoritative archive") from exc


def _archive_evidence(root, target, archive):
    target = safe_relative_path(target, "expanded tree")
    archive = safe_relative_path(archive, "authoritative archive")
    path = _scope_path(root, archive)
    _scope_path(root, target)
    fingerprint = _scoped_content(root, archive)
    require(fingerprint is not None, "missing authoritative archive")
    files, names = {}, set()
    # 摘要与实际读取的物理归档必须绑定，拒绝链接、替换、重名、越界及非普通成员。
    # 文件逐个流式计算，不能使用 ZIP 的 CRC 或调用者自报的摘要代替冻结哈希。
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        before = os.fstat(stream.fileno())
        require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1, "unsafe archive original")
        hasher = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
        require([hasher.hexdigest(), before.st_mode & 0o111] == fingerprint, "archive changed while opening")
        stream.seek(0)
        with zipfile.ZipFile(stream) as contents:
            for member in contents.infolist():
                require(member.orig_filename == member.filename, "ambiguous archive member name")
                relative = safe_relative_path(member.filename, "archive member")
                name = (Path(target) / relative).as_posix()
                alias = conservative_path_key(name)
                require(alias not in names and all(part.casefold() != ".git" for part in Path(relative).parts),
                        "ambiguous or protected archive member")
                names.add(alias)
                mode = member.external_attr >> 16
                if member.is_dir():
                    require(stat.S_ISDIR(mode), "unsafe archive directory")
                    continue
                require(stat.S_ISREG(mode) and not mode & 0o7000, "archive member is not an ordinary file")
                hasher = hashlib.sha256()
                with contents.open(member) as source:
                    for chunk in iter(lambda: source.read(1024 * 1024), b""):
                        hasher.update(chunk)
                files[name] = [hasher.hexdigest(), mode & 0o111]
        after = os.fstat(stream.fileno())
        require(os.path.samestat(before, after) and before.st_ctime_ns == after.st_ctime_ns
                and os.path.samestat(after, path.lstat()), "archive changed during verification")
    require(_scoped_content(root, archive) == fingerprint, "archive changed during verification")
    require(files and not any(parent.as_posix() in files for name in files for parent in Path(name).parents),
            "archive tree is empty or contains a file ancestor")
    return ArchiveEvidence(target, archive, fingerprint, files)
