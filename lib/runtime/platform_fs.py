"""Explicit filesystem backend selection; importing it never changes stdlib os."""

from __future__ import annotations

from contextlib import contextmanager
import errno
import os
from pathlib import Path
import time


class DirectoryLockBusy(BlockingIOError):
    """仅目录 flock 争用；打开目录、临界区及关闭描述符的 I/O 错误保持原样。"""


@contextmanager
def directory_lock(path, purpose="publication", *, blocking=False, shared=False, deadline: float | None = None):
    """Lock a directory exclusively by default. A monotonic deadline bounds acquisition only."""
    import fcntl
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        # 读写共用目录 inode，原件被原子替换时锁仍有效。限时等待只重试取锁，
        # 绝不重放临界区内的操作；未指定期限的既有写者保留原阻塞策略。
        flags = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
        if not blocking or deadline is not None:
            flags |= fcntl.LOCK_NB
        while True:
            try:
                fcntl.flock(descriptor, flags)
                break
            except BlockingIOError as exc:
                if exc.errno not in (errno.EAGAIN, errno.EWOULDBLOCK):
                    raise
                remaining = 0 if deadline is None else deadline - time.monotonic()
                if remaining <= 0:
                    raise DirectoryLockBusy(*exc.args) from exc
                time.sleep(min(0.025, remaining))
        yield descriptor
    finally:
        os.close(descriptor)


def publish_exclusive(source: Path, target: Path) -> None:
    """Publish a temporary regular file without replacing a concurrent target."""
    os.link(source, target, follow_symlinks=False)
    os.unlink(source)


def user_storage_root(home: Path | None = None) -> Path:
    """只读定位当前包的数据根。正式双端缺少可信根时拒绝，显式 home 仍按独立组件合同解析。"""
    if home is None:
        # 实体包中的原型、模板、文档和会话存储必须共用本端的官方根。宿主只取自
        # 当前物理包清单，不能由变量排列、任务参数或调用者所在的项目推断。
        from lib.hosts.dispatch_contract import NATIVE_CREATION_HOSTS
        from lib.hosts.factory import packaged_host

        host = packaged_host()
        if host in NATIVE_CREATION_HOSTS:
            from plugins.runtime_store import plugin_data_root

            try:
                return plugin_data_root(host)
            except RuntimeError as exc:
                raise ValueError(str(exc)) from exc
        if os.name == "posix":
            import pwd

            home = Path(pwd.getpwuid(os.getuid()).pw_dir)
        else:
            home = Path.home()
    else:
        home = Path(home)
    if not home.is_absolute() or ".." in home.parts:
        raise ValueError("user storage requires an absolute home directory")
    return home / ".xy-workflow"
