"""在插件和项目中按 UTF-8 读取有界普通文件，拒绝符号链接与特殊节点。"""

from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
import os
from pathlib import Path
import stat

from lib.runtime.contracts import Fault, TaskGraphError


@contextmanager
def open_file(path: Path, *, parent_fd=None):
    """共用安全打开边界；调用者为自己读取的范围设置限额和编码检查。"""
    if parent_fd is None:
        for parent in path.parents:
            if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
                raise ValueError(f"unsafe instruction parent: {parent}")
        name = path
    else:
        if len(path.parts) != 1 or path.name in ("", ".", ".."):
            raise ValueError("descriptor-bound original must be a single file name")
        name = path.name
    try:
        info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        yield None
        return
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f"instruction must be a single-link regular file: {path}")
    # 沿用包内安全读取方式：支持的平台使用内核 no-follow，其余仍核对节点身份。
    descriptor = os.open(
        name,
        os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0),
        dir_fd=parent_fd,
    )
    with os.fdopen(descriptor, "rb") as stream:
        opened = os.fstat(stream.fileno())
        if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
            raise ValueError(f"instruction changed while opening: {path}")
        yield stream
        if parent_fd is not None and not os.path.samestat(
                os.stat(name, dir_fd=parent_fd, follow_symlinks=False), opened):
            raise ValueError(f"instruction changed while reading: {path}")


def read_file(path: Path) -> bytes | None:
    """按原限额读取完整 UTF-8 字节；缺失叶节点返回 None。"""
    with open_file(path) as stream:
        if stream is None:
            return None
        data = stream.read(4 * 1024 * 1024 + 1)
    if len(data) > 4 * 1024 * 1024:
        raise TaskGraphError(f"instruction exceeds safe read size: {path}", code=Fault.SIZE)
    data.decode("utf-8", errors="strict")
    return data


# 每次角色绑定/原生核验独立的只读材料范围。缓存仅保留当前进程本次检查，
# 不替代真实 Skill 首读、宿主命令回执或之后观察的独立核验。
_materials = ContextVar("verified_material_reads", default=None)


@contextmanager
def material_read_scope():
    if _materials.get() is not None:
        yield
        return
    token = _materials.set({})
    try:
        yield
    finally:
        _materials.reset(token)


def _material_stamp(path):
    for parent in path.parents:
        if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
            raise ValueError(f"unsafe material parent: {parent}")
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f"unsafe material original: {path}")
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def read_material(path: Path) -> bytes | None:
    """复用本次核验内同一物理节点的完整字节；调用者继续核对自己批准的摘要。"""
    materials = _materials.get()
    if materials is None:
        return read_file(path)
    stamp = _material_stamp(path)
    if path in materials:
        prior, data = materials[path]
        if stamp != prior:
            raise ValueError(f"material changed during verification: {path}")
        return data
    data = read_file(path)
    if _material_stamp(path) != stamp:
        raise ValueError(f"material changed while reading: {path}")
    # Absence is also a material result for optional Skills and input pins. A
    # newly created source must be observed in a fresh verification scope.
    materials[path] = stamp, data
    return data


def read_material_json(path: Path):
    from lib.runtime.record_io import decode

    data = read_material(path)
    if data is None:
        return None
    materials = _materials.get()
    key = ("json", path)
    if materials is None:
        return decode(data)
    if key not in materials:
        materials[key] = decode(data)
    return deepcopy(materials[key])
