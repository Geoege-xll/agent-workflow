"""私有物理节点、文件原件及原子发布的共享 Runtime 能力。"""

from __future__ import annotations

from functools import cache
import json
import os
import secrets
from pathlib import Path
import stat
import sys
import tempfile

from lib.runtime import record_io as records
from lib.runtime.safe_text import read_file
from lib.runtime.task_sources import PROJECT_ENV, project_root
from lib.runtime.contracts import Fault, TaskGraphError, require
from lib.runtime.platform_fs import rename_exchange, rename_no_replace


MAX_INDEX_BYTES = 4 * 1024 * 1024  # 与安全读取器一致，写入前避免生成自己不能恢复的索引。


def _same_directory(left: Path, right: Path) -> bool:
    first, second = left.lstat(), right.lstat()
    if not first.st_ino or not second.st_ino:
        raise TaskGraphError("filesystem did not provide a reliable directory identity")
    return (stat.S_ISDIR(first.st_mode) and stat.S_ISDIR(second.st_mode)
            and not (getattr(first, "st_file_attributes", 0) & 0x400)
            and not (getattr(second, "st_file_attributes", 0) & 0x400)
            and (first.st_dev, first.st_ino) == (second.st_dev, second.st_ino))


def _absolute(value: object, *, directory: bool = False) -> Path:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise TaskGraphError("path must be a canonical absolute path")
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        raise TaskGraphError("path must be a canonical existing absolute path")
    for component in (path, *path.parents):
        info = component.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise TaskGraphError("path must not traverse symlinks or reparse points")
    if not path.samefile(path.resolve(strict=True)):
        raise TaskGraphError("path physical identity changed during resolution")
    if directory and not path.is_dir():
        raise TaskGraphError("root must be an existing directory")
    return path


def physical_name(path: Path, *, directory: bool = False) -> Path:
    """核对实际节点，并在 macOS 读取路径原名，供项目及临时原件边界验证。"""
    path = _absolute(str(path), directory=directory)
    if sys.platform != "darwin":
        return path
    import fcntl
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    if directory:
        flags |= os.O_DIRECTORY
    fd = os.open(path, flags)
    try:
        name = fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024)).split(b"\0", 1)[0]
        canonical = _absolute(os.fsdecode(name), directory=directory)
        if not os.path.samestat(os.fstat(fd), canonical.lstat()):
            raise TaskGraphError("path changed during canonical name lookup")
        return canonical
    finally:
        os.close(fd)


def _project_directory(value: object) -> Path:
    """复用原项目根守卫，并补实际环境根身份检查，防止词法折叠跳过跨根拒绝。"""
    root = _absolute(value, directory=True)
    project_root(root)
    supplied = os.environ.get(PROJECT_ENV)
    if supplied is not None and not _same_directory(root, _absolute(supplied, directory=True)):
        raise TaskGraphError("explicit project root differs from the bridge physical project")
    return physical_name(root, directory=True) if sys.platform == "darwin" else root


@cache
def _fgetattrlist():
    # 只缓存系统函数。设备号可以复用，不能作为卷标识的缓存键。
    import ctypes

    read = ctypes.CDLL(None, use_errno=True).fgetattrlist
    read.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_ulong)
    read.restype = ctypes.c_int
    return read


def _volume_uuid(fd: int) -> int:
    """Darwin ATTR_VOL_UUID。仅用已打开的同一节点，不解析挂载点或调用外部命令。"""
    import ctypes
    import struct

    # <sys/attr.h>: attrlist, ATTR_BIT_MAP_COUNT=5, ATTR_VOL_INFO | ATTR_VOL_UUID.
    attrs = struct.pack("=HHIIIII", 5, 0, 0, 0x80040000, 0, 0, 0)
    buf = ctypes.create_string_buffer(20)  # uint32_t length + uuid_t
    if _fgetattrlist()(fd, attrs, buf, len(buf), 0):
        raise TaskGraphError(f"private storage volume UUID unavailable (errno {ctypes.get_errno()})")
    size, uuid = struct.unpack("=I16s", buf.raw)
    if size != len(buf) or not any(uuid):
        raise TaskGraphError("private storage requires a nonempty physical volume UUID")
    # 高位区分卷 UUID 与普通设备编号，保持节点二元组可比较且可用于目录键。
    return (1 << 128) | int.from_bytes(uuid, "big")


def node_identity(path: Path | int) -> list[int]:
    """持久凭据按物理卷和 inode 绑定。一次打开内的竞争检测仍用原始 stat。"""
    if isinstance(path, int):
        info = os.fstat(path)
    elif sys.platform == "darwin":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            return node_identity(fd)
        finally:
            os.close(fd)
    else:
        info = path.lstat()
    if not info.st_ino:
        raise TaskGraphError(f"directory identity is unavailable: {path}")
    volume = _volume_uuid(path) if sys.platform == "darwin" else info.st_dev
    return [volume, info.st_ino]


def require_private_directory(fd: int) -> None:
    info = os.fstat(fd)
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise TaskGraphError("private storage requires a private directory owned by the current user")


def _require_private_file(path: Path, info: os.stat_result) -> None:
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise TaskGraphError(f"private storage file must be private: {path}")


def read_private_bytes(path: Path) -> bytes | None:
    body = read_file(path)
    if body is not None:
        _require_private_file(path, path.lstat())
    return body


def sync_directory(path: Path) -> None:
    with records._scratch_directory(path) as descriptor:
        os.fsync(descriptor)


def json_body(data: dict) -> bytes:
    """持池目录协作锁原子替换完整定位表。异常只移除本次创建的私有临时文件。"""
    body = json.dumps(data, sort_keys=True, ensure_ascii=False).encode("utf-8")
    if len(body) > MAX_INDEX_BYTES:
        raise TaskGraphError("private record exceeds its safe read limit", code=Fault.SIZE)
    return body


def save_json(file: Path, data: dict) -> None:
    store_bytes(file, json_body(data))


def store_bytes(file: Path, body: bytes) -> None:
    fd, name = tempfile.mkstemp(dir=file.parent, prefix=".private-write-")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(body)
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, file)
        sync_directory(file.parent)
    finally:
        Path(name).unlink(missing_ok=True)


def save_json_at(fd: int, name: str, data: dict, verify, *, rollback_publication=False) -> None:
    """独占发布已绑定私有目录中的记录，不能用重新解析的名义路径写入。"""
    store_bytes_at(fd, name, json_body(data), verify, rollback_publication=rollback_publication)


def store_bytes_at(fd: int, name: str, body: bytes, verify, *, replace=False, rollback_publication=False) -> None:
    """按打开的目录发布；已有指针以原子交换保留旧节点直至核验完成。"""
    require(name == Path(name).name and name not in ("", ".", ".."), "invalid private record name")
    previous = None
    verify()
    if replace:
        try:
            previous = os.stat(name, dir_fd=fd, follow_symlinks=False)
            require(stat.S_ISREG(previous.st_mode) and previous.st_nlink == 1 and previous.st_uid == os.getuid(),
                    "private record target changed", code=Fault.CHANGED)
        except FileNotFoundError:
            pass
    temporary = ".private-write-" + secrets.token_hex(16)
    published = False
    verify()
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    identity = os.fstat(descriptor)

    def remove_own(leaf):
        # 仅补偿这次创建的节点；即使目录搬走也不追删替代原件。
        try:
            if os.path.samestat(os.stat(leaf, dir_fd=fd, follow_symlinks=False), identity):
                os.unlink(leaf, dir_fd=fd)
                os.fsync(fd)
        except OSError:
            pass

    try:
        with os.fdopen(descriptor, "wb") as out:
            verify()
            out.write(body)
            out.flush()
            os.fsync(out.fileno())
            verify()
        require(os.path.samestat(os.stat(temporary, dir_fd=fd, follow_symlinks=False), identity),
                "private record staging changed", code=Fault.CHANGED)
        if previous is None:
            rename_no_replace(temporary, name, fd, fd)
        else:
            rename_exchange(temporary, name, fd, fd)
        published = True
        os.fsync(fd)
        require(os.path.samestat(os.stat(name, dir_fd=fd, follow_symlinks=False), identity),
                "private record publication changed", code=Fault.CHANGED)
        if previous is not None:
            require(os.path.samestat(os.stat(temporary, dir_fd=fd, follow_symlinks=False), previous),
                    "private record original changed", code=Fault.CHANGED)
        verify()
        if previous is not None:
            # 旧指针仍在暂存名，只有全部核验成功后才删除。
            os.unlink(temporary, dir_fd=fd)
            os.fsync(fd)
            verify()
    except BaseException:
        if published and previous is not None:
            try:
                if os.path.samestat(os.stat(name, dir_fd=fd, follow_symlinks=False), identity):
                    rename_exchange(temporary, name, fd, fd)
                    remove_own(temporary)
            except OSError:
                pass  # 保留能追溯的旧、新指针，避免覆盖竞争节点。
        elif published and rollback_publication:
            remove_own(name)
        raise
    finally:
        if not published:
            remove_own(temporary)
