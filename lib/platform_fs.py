"""Explicit filesystem backend selection; importing it never changes stdlib os."""

from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path

@contextmanager
def directory_lock(path, purpose="publication", *, blocking=False):
    import fcntl
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        flags = fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB)
        fcntl.flock(descriptor, flags)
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
