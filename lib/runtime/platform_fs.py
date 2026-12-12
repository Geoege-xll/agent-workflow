"""Explicit filesystem backend selection; importing it never changes stdlib os."""

from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import time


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
            except BlockingIOError:
                if deadline is None:
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise
                time.sleep(min(0.025, remaining))
        yield descriptor
    finally:
        os.close(descriptor)


def publish_exclusive(source: Path, target: Path) -> None:
    """Publish a temporary regular file without replacing a concurrent target."""
    os.link(source, target, follow_symlinks=False)
    os.unlink(source)

def user_storage_root(home: Path | None = None) -> Path:
    """定位当前运行用户的统一数据根，测试可显式提供隔离 home。此函数不读写数据目录。"""
    if home is None:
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
