"""Physical node observation and descriptor-bound maintenance operations."""

from contextlib import ExitStack, contextmanager
import ctypes
import errno
import hashlib
import os
from pathlib import Path
import stat
import sys

from lib.runtime.contracts import Fault, require
from lib.runtime.platform_fs import directory_path_binding, rename_no_replace


def physical(path, *, private=True):
    require(path.is_absolute() and ".." not in path.parts, "invalid maintenance path")
    for node in (path, *path.parents):
        info = node.lstat()
        require(not stat.S_ISLNK(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400,
                "linked maintenance path", code=Fault.CHANGED)
    info = path.lstat()
    require(info.st_uid == os.getuid() and (stat.S_ISDIR(info.st_mode) or
            stat.S_ISREG(info.st_mode) and info.st_nlink == 1), "unknown maintenance ownership")
    require(not private or not info.st_mode & 0o022, "unsafe maintenance ownership", code=Fault.PERMISSION)
    return info


def stamp(info):
    return [info.st_dev, info.st_ino, info.st_uid, info.st_gid, info.st_mode, info.st_nlink,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def _directory_identity(fd):
    info = os.fstat(fd)
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
            and not info.st_mode & 0o022 and not getattr(info, "st_flags", 0)
            and not _extended_acl(fd), "unowned, linked or protected maintenance directory", code=Fault.PERMISSION)
    # 权限批次可先给授权父目录添加 owner-write；其余身份与权限必须精确不变。
    return [info.st_dev, info.st_ino, info.st_uid, info.st_gid, info.st_mode & ~stat.S_IWUSR]


@contextmanager
def directory(root_fd, root, parts, expected=None, *, authority=None):
    """Retain and recheck every parent descriptor and its actual path linkage."""
    descriptors = [os.dup(root_fd)]
    try:
        for part in parts:
            require(part not in ("", ".", "..") and "/" not in part, "invalid maintenance node")
            descriptors.append(os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptors[-1]))
        verify_root = directory_path_binding(root, descriptors[0])
        identities = [_directory_identity(fd) for fd in descriptors]
        require(expected is None or identities == expected, "maintenance parent chain changed", code=Fault.CHANGED)

        def verify():
            if authority is not None:
                authority()
            verify_root()
            require(os.path.samestat(physical(root), os.fstat(descriptors[0])),
                    "maintenance root moved", code=Fault.CHANGED)
            for index, part in enumerate(parts):
                require(os.path.samestat(os.stat(part, dir_fd=descriptors[index], follow_symlinks=False),
                                         os.fstat(descriptors[index + 1])),
                        "maintenance parent moved or replaced", code=Fault.CHANGED)
            require([_directory_identity(fd) for fd in descriptors] == identities,
                    "maintenance parent permissions or identity changed", code=Fault.CHANGED)

        verify()
        yield descriptors[-1], identities, verify
        verify()
    finally:
        for fd in reversed(descriptors):
            os.close(fd)


def _parent_chain(root, parts):
    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        with directory(root_fd, root, parts) as (_, identities, verify):
            verify()
            return identities
    finally:
        os.close(root_fd)


def _relative(root, path):
    relative = Path(path).relative_to(root)
    require(relative.parts and ".." not in relative.parts, "maintenance target crosses root")
    return relative


def file_row(root, path, *, effect, recovery):
    info = physical(path)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        before = stamp(os.fstat(stream.fileno()))
        require(before == stamp(info) and stat.S_ISREG(info.st_mode), "maintenance target changed", code=Fault.CHANGED)
        sha = hashlib.file_digest(stream, "sha256").hexdigest()
        require(stamp(os.fstat(stream.fileno())) == before == stamp(path.lstat()),
                "maintenance target changed", code=Fault.CHANGED)
    return {"path": str(path), "relative": _relative(root, path).as_posix(), "stamp": before,
            "sha256": sha, "size": info.st_size, "effect": effect, "recovery": recovery,
            "parents": _parent_chain(root, _relative(root, path).parts[:-1])}


def _verify_file(fd, name, item, *, moved=False):
    expected = item["stamp"]
    accepted = (lambda value: value[:-1] == expected[:-1]) if moved else (lambda value: value == expected)
    with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb") as stream:
        actual = os.fstat(stream.fileno())
        require(stat.S_ISREG(actual.st_mode) and actual.st_nlink == 1 and accepted(stamp(actual))
                and hashlib.file_digest(stream, "sha256").hexdigest() == item["sha256"]
                and stamp(os.fstat(stream.fileno())) == stamp(actual)
                and stamp(os.stat(name, dir_fd=fd, follow_symlinks=False)) == stamp(actual),
                "maintenance file changed", code=Fault.CHANGED)
        return actual


def mkdir_at(parent, name, verify, *, existing=False):
    require(name == Path(name).name and name not in ("", ".", ".."), "invalid maintenance directory name")
    verify()
    try:
        os.mkdir(name, mode=0o700, dir_fd=parent)
    except FileExistsError:
        if not existing:
            raise
    verify()
    os.fsync(parent)
    verify()


def write_new_file(root_fd, root, parts, body, mode, authority):
    """解包只创建新原件，每个写入目录沿同一物理父链绑定。"""
    with ExitStack() as stack:
        fd, _, verify = stack.enter_context(directory(root_fd, root, (), authority=authority))
        for index, part in enumerate(parts[:-1]):
            mkdir_at(fd, part, verify, existing=True)
            fd, _, verify = stack.enter_context(directory(root_fd, root, parts[:index + 1], authority=verify))
        verify()
        descriptor = os.open(parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode, dir_fd=fd)
        with os.fdopen(descriptor, "wb") as stream:
            verify()
            stream.write(body)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
            require(os.path.samestat(os.stat(parts[-1], dir_fd=fd, follow_symlinks=False), os.fstat(stream.fileno())),
                    "runtime stage file changed", code=Fault.CHANGED)
            verify()
        os.fsync(fd)
        verify()


def exists_at(fd, name):
    """只观察已绑定目录中的叶节点，悬空链接也视为存在。"""
    try:
        os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def original_present(root_fd, root, item, *, authority=None):
    relative = _relative(root, item["path"])
    require(relative.as_posix() == item["relative"] and item.get("parents"),
            "missing or changed original parent identity", code=Fault.CHANGED)
    with directory(root_fd, root, relative.parts[:-1], item["parents"], authority=authority) as (parent, _, verify):
        present = exists_at(parent, relative.name)
        if present:
            _verify_file(parent, relative.name, item, moved=True)
        verify()
        return present


def remove_file(root_fd, root, item, quarantine_fd, name, *, verify_quarantine, authority=None):
    relative = _relative(root, item["path"])
    require(relative.as_posix() == item["relative"], "maintenance file path changed", code=Fault.CHANGED)
    require(isinstance(item.get("parents"), list) and item["parents"],
            "missing original parent identity; preserve recovery object", code=Fault.CHANGED)
    with directory(root_fd, root, relative.parts[:-1], item["parents"], authority=authority) as (parent, _, verify):
        _verify_file(parent, relative.name, item)
        verify()
        verify_quarantine()
        # Moving into a privately owned quarantine prevents a concurrent
        # replacement at the original path from being unlinked. If the move
        # itself raced, the quarantined object is preserved for inspection.
        rename_no_replace(relative.name, name, parent, quarantine_fd)
        os.fsync(parent)
        os.fsync(quarantine_fd)
        try:
            verify()
            verify_quarantine()
            _verify_file(quarantine_fd, name, item, moved=True)
            verify()
            verify_quarantine()
        except (OSError, ValueError):
            # 如果原父目录刚被移出授权根，尽量将刚才移走的同一原件无覆盖归还
            # 到仍持有的父描述符；若新文件占用原名，保留隔离原件供人工恢复。
            try:
                _verify_file(quarantine_fd, name, item, moved=True)
                rename_no_replace(name, relative.name, quarantine_fd, parent)
                os.fsync(parent)
                os.fsync(quarantine_fd)
            except (OSError, ValueError):
                pass
            raise
        os.unlink(name, dir_fd=quarantine_fd)
        os.fsync(quarantine_fd)
        verify()
        verify_quarantine()


def publish_directory(source_fd, source_name, destination_fd, destination_name, verify_source, verify_destination):
    """无覆盖发布已核验的实体目录；任何一端搬移时仅逆转本次同一节点的移动。"""
    target = os.open(source_name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=source_fd)
    try:
        identity = _directory_identity(target)
        def verify_node(parent, name):
            require(os.path.samestat(os.stat(name, dir_fd=parent, follow_symlinks=False), os.fstat(target))
                    and _directory_identity(target) == identity, "runtime publication directory changed", code=Fault.CHANGED)
        verify_node(source_fd, source_name)
        verify_source()
        verify_destination()
        rename_no_replace(source_name, destination_name, source_fd, destination_fd)
        try:
            os.fsync(source_fd)
            os.fsync(destination_fd)
            verify_node(destination_fd, destination_name)
            verify_source()
            verify_destination()
        except (OSError, ValueError):
            try:
                verify_node(destination_fd, destination_name)
                rename_no_replace(destination_name, source_name, destination_fd, source_fd)
                os.fsync(source_fd)
                os.fsync(destination_fd)
            except (OSError, ValueError):
                pass
            raise
    finally:
        os.close(target)


def remove_directory(root_fd, root, path, expected_identity, parents, quarantine):
    """Remove an approved empty directory via exclusive, reversible isolation."""
    relative = _relative(root, path)
    with directory(root_fd, root, relative.parts[:-1], parents) as (parent, _, verify):
        target = os.open(relative.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        try:
            identity = _directory_identity(target)
            require(identity == expected_identity and not os.listdir(target),
                    "cleanup directory changed or contains new entries", code=Fault.CHANGED)

            def verify_node(name):
                require(_directory_identity(target) == identity
                        and os.path.samestat(os.stat(name, dir_fd=parent, follow_symlinks=False), os.fstat(target))
                        and not os.listdir(target), "cleanup directory replaced or populated", code=Fault.CHANGED)

            verify_node(relative.name)
            verify()
            rename_no_replace(relative.name, quarantine, parent, parent)
            try:
                os.fsync(parent)
                verify_node(quarantine)
                verify()
            except (OSError, ValueError):
                # Restore only our exact moved directory; a newly occupied
                # original name or a competing quarantine node is preserved.
                try:
                    require(os.path.samestat(os.stat(quarantine, dir_fd=parent, follow_symlinks=False), os.fstat(target)),
                            "cleanup isolation changed", code=Fault.CHANGED)
                    rename_no_replace(quarantine, relative.name, parent, parent)
                    os.fsync(parent)
                except (OSError, ValueError):
                    pass
                raise
            os.rmdir(quarantine, dir_fd=parent)
            os.fsync(parent)
            verify()
        finally:
            os.close(target)


def restore_file(root_fd, root, item, quarantine_fd, name, *, verify_quarantine, authority=None):
    relative = _relative(root, item["path"])
    require(relative.as_posix() == item["relative"], "maintenance file path changed", code=Fault.CHANGED)
    require(isinstance(item.get("parents"), list) and item["parents"],
            "missing original parent identity; preserve recovery object", code=Fault.CHANGED)
    with directory(root_fd, root, relative.parts[:-1], item["parents"], authority=authority) as (parent, _, verify):
        verify_quarantine()
        try:
            existing = os.stat(relative.name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            existing = None
        if existing is not None:
            # A previous recovery may have published the identical hard link
            # but stopped before removing its private quarantine name.
            saved = os.stat(name, dir_fd=quarantine_fd, follow_symlinks=False)
            expected = item["stamp"]
            actual = stamp(saved)
            require(os.path.samestat(existing, saved) and saved.st_nlink == 2
                    and stat.S_ISREG(saved.st_mode) and actual[:5] == expected[:5]
                    and actual[6:-1] == expected[6:-1], "restore target is already occupied", code=Fault.CHANGED)
            with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=quarantine_fd), "rb") as stream:
                require(stamp(os.fstat(stream.fileno())) == actual
                        and hashlib.file_digest(stream, "sha256").hexdigest() == item["sha256"]
                        and stamp(os.fstat(stream.fileno())) == actual,
                        "restore target changed", code=Fault.CHANGED)
            verify()
            verify_quarantine()
            os.unlink(name, dir_fd=quarantine_fd)
            os.fsync(quarantine_fd)
            verify()
            verify_quarantine()
            return
        original = _verify_file(quarantine_fd, name, item, moved=True)
        verify()
        verify_quarantine()
        require(stamp(os.stat(name, dir_fd=quarantine_fd, follow_symlinks=False)) == stamp(original),
                "restore source changed", code=Fault.CHANGED)
        os.link(name, relative.name, src_dir_fd=quarantine_fd, dst_dir_fd=parent, follow_symlinks=False)
        try:
            os.fsync(parent)
            verify()
            verify_quarantine()
            restored = os.stat(name, dir_fd=quarantine_fd, follow_symlinks=False)
            require(os.path.samestat(os.stat(relative.name, dir_fd=parent, follow_symlinks=False), original)
                    and os.path.samestat(restored, original) and restored.st_nlink == 2
                    and stamp(restored)[:5] == stamp(original)[:5]
                    and stamp(restored)[6:-1] == stamp(original)[6:-1],
                    "restored link changed", code=Fault.CHANGED)
            verify()
            verify_quarantine()
        except (OSError, ValueError):
            # Undo only the link this invocation created, never a replacement
            # at the destination or the original recovery object.
            try:
                if (os.path.samestat(os.stat(name, dir_fd=quarantine_fd, follow_symlinks=False), original)
                        and os.path.samestat(os.stat(relative.name, dir_fd=parent, follow_symlinks=False), original)):
                    os.unlink(relative.name, dir_fd=parent)
                    os.fsync(parent)
            except OSError:
                pass
            raise
        os.unlink(name, dir_fd=quarantine_fd)
        os.fsync(quarantine_fd)
        verify()
        verify_quarantine()


def _extended_acl(fd):
    if sys.platform == "darwin":
        libc = ctypes.CDLL(None, use_errno=True)
        libc.acl_get_fd_np.argtypes = (ctypes.c_int, ctypes.c_int)
        libc.acl_get_fd_np.restype = ctypes.c_void_p
        libc.acl_free.argtypes = (ctypes.c_void_p,)
        ctypes.set_errno(0)
        acl = libc.acl_get_fd_np(fd, 0x100)  # ACL_TYPE_EXTENDED
        if not acl:
            return ctypes.get_errno() != errno.ENOENT
        libc.acl_free(acl)
        return True  # Any extended ACL is left to its owner.
    if sys.platform == "linux":
        return any(name in {"system.posix_acl_access", "system.posix_acl_default"} for name in os.listxattr(fd))
    return True


def permission_row(root, path):
    info = physical(path)
    require(stat.S_ISDIR(info.st_mode), "only verified storage directories require write access")
    current = stat.S_IMODE(info.st_mode)
    desired = current | stat.S_IWUSR
    if current == desired:
        return None
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        require(stamp(os.fstat(fd)) == stamp(info) and not getattr(info, "st_flags", 0) and not current & 0o7000
                and not _extended_acl(fd) and current & 0o500 == 0o500,
                "protected or inaccessible node requires owner review", code=Fault.PERMISSION)
        return {"path": str(path), "relative": path.relative_to(root).as_posix(), "stamp": stamp(info),
                "size": 0, "mode": desired, "effect": f"{current:04o} → {desired:04o}",
                "recovery": "可按原权限恢复",
                "parents": _parent_chain(root, path.relative_to(root).parts)}
    finally:
        os.close(fd)


def repair_permission(root_fd, root, item):
    path = Path(item["path"])
    relative = path.relative_to(root)
    require(relative.as_posix() == item["relative"], "permission scope changed", code=Fault.CHANGED)
    require(isinstance(item.get("parents"), list) and item["parents"],
            "missing original parent identity; re-preview permissions", code=Fault.CHANGED)
    with directory(root_fd, root, relative.parts, item["parents"]) as (fd, _, verify):
        info = os.fstat(fd)
        require(stamp(info) == item["stamp"] and not getattr(info, "st_flags", 0) and not info.st_mode & 0o7000
                and not _extended_acl(fd) and item["mode"] == stat.S_IMODE(info.st_mode) | stat.S_IWUSR,
                "permission target changed or is protected", code=Fault.CHANGED)
        verify()
        os.fchmod(fd, item["mode"])
        try:
            verify()
            require(stat.S_IMODE(os.fstat(fd).st_mode) == item["mode"], "permission repair not observed", code=Fault.PERMISSION)
        except (OSError, ValueError):
            # 只还原本次添加的权限；其他权限/ACL并发变化仍由用户检查。
            if stat.S_IMODE(os.fstat(fd).st_mode) == item["mode"] and not _extended_acl(fd):
                os.fchmod(fd, stat.S_IMODE(info.st_mode))
            raise
