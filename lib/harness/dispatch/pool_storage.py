"""持久任务池的私有目录、协作锁与原子文件发布。"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import tempfile
import time
import unicodedata

from lib.harness.task_graph import records
from lib.runtime.platform_fs import directory_lock, user_storage_root
from lib.runtime.safe_text import read_file
from lib.harness.task_graph.model import TaskGraphError


STATE_HOME_ENV = "AWF_TASK_POOL_STATE_HOME"
MAX_INDEX_BYTES = 4 * 1024 * 1024  # 与安全读取器一致，写入前避免生成自己不能恢复的索引。


def node_identity(path: Path) -> list[int]:
    info = path.lstat()
    if not info.st_ino:
        raise TaskGraphError(f"directory identity is unavailable: {path}")
    return [info.st_dev, info.st_ino]


def require_private_directory(fd: int) -> None:
    info = os.fstat(fd)
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise TaskGraphError("task pool requires a private directory owned by the current user")


def state_home() -> Path:
    """三端采用同一用户级目录。隔离执行可由启动环境选定已创建的专用私有根。"""
    override = os.environ.get(STATE_HOME_ENV)
    if override is not None:
        base = Path(override)
        if not base.is_absolute() or str(base) != override or ".." in base.parts:
            raise TaskGraphError("task pool state override requires a physical absolute directory")
        return base
    return user_storage_root() / "task-pools"


def is_storage_path(path: Path) -> bool:
    """检查持久根的真实祖先节点，阻止用 APFS 别名直写存储文件。"""
    base = state_home()
    if path.is_relative_to(base):
        return True
    if len(path.parts) < len(base.parts):
        return False
    ancestor = Path(*path.parts[:len(base.parts)])
    if unicodedata.normalize("NFD", str(ancestor)).casefold() != unicodedata.normalize("NFD", str(base)).casefold():
        return False
    try:
        return os.path.samestat(ancestor.lstat(), base.lstat())
    except FileNotFoundError:
        return False


@contextmanager
def state_directory(path: Path, *, create: bool):
    """逐层固定父目录；目录树不接受符号链接、共享写入或不匹配的覆盖根。"""
    base = state_home()
    if not path.is_relative_to(base) or ".." in base.parts:
        raise TaskGraphError("task pool state path escapes its configured root")
    with ExitStack() as stack:
        parent = stack.enter_context(records._scratch_directory(base.anchor))
        current = Path(base.anchor)
        for part in path.parts[1:]:
            current /= part
            may_create = create and (STATE_HOME_ENV not in os.environ or current != base and current.is_relative_to(base))
            parent = stack.enter_context(records._scratch_directory(part, parent=parent, create=may_create))
            facts = os.fstat(parent)
            if current.is_relative_to(base):
                require_private_directory(parent)
            elif current == base.parent and (facts.st_uid != os.getuid() or facts.st_mode & 0o022):
                raise TaskGraphError("unsafe task pool state parent")
        yield parent


def project_pool(root: Path) -> Path:
    base = state_home()
    if base.is_relative_to(root):
        raise TaskGraphError("task pool state must be outside the project")
    return base / "projects" / records.digest(str(root).encode("utf-8"))


@contextmanager
def legacy_pools_directory(base: Path):
    with ExitStack() as stack:
        parent = stack.enter_context(records._scratch_base_directory(base))
        require_private_directory(parent)
        container = stack.enter_context(records._scratch_directory(base.parent))
        require_private_directory(container)
        pools = stack.enter_context(records._scratch_directory("task-pools", parent=parent))
        require_private_directory(pools)
        yield pools


def read_private_bytes(path: Path) -> bytes | None:
    body = read_file(path)
    if body is not None:
        info = path.lstat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise TaskGraphError(f"task pool file must be private: {path}")
    return body


@contextmanager
def pm_pool_lock(slot: Path, *, blocking: bool = False, deadline: float | None = None):
    """仅原生观察等待短时竞争；期限只包围加锁。"""
    with ExitStack() as stack:
        while True:
            try:
                stack.enter_context(directory_lock(slot, "pm-task-pool", blocking=blocking))
                break
            except BlockingIOError:
                if deadline is None:
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise
                time.sleep(min(0.025, remaining))
        yield


@contextmanager
def locked_legacy_slot(file: Path, *, lock_deadline: float | None = None):
    with ExitStack() as stack:
        try:
            pools = stack.enter_context(legacy_pools_directory(file.parent.parent.parent))
            slot = stack.enter_context(records._scratch_directory(file.parent.name, parent=pools))
            require_private_directory(slot)
        except FileNotFoundError:
            yield False
            return
        stack.enter_context(pm_pool_lock(file.parent, deadline=lock_deadline))
        yield True


@contextmanager
def admission_lock(root: Path):
    """固定同一物理项目的短准入锁，清理请求临时目录不会换锁节点。"""
    lock = project_pool(root) / ".admission"
    with state_directory(lock, create=True), directory_lock(lock, "dispatch-admission"):
        yield


def sync_directory(path: Path) -> None:
    with records._scratch_directory(path) as descriptor:
        os.fsync(descriptor)


def save_json(file: Path, data: dict) -> None:
    """持池目录协作锁原子替换完整定位表。异常只移除本次创建的私有临时文件。"""
    body = json.dumps(data, sort_keys=True, ensure_ascii=False).encode("utf-8")
    if len(body) > MAX_INDEX_BYTES:
        raise TaskGraphError("task pool index exceeds its safe read limit; archive terminal records first")
    store_bytes(file, body)


def store_bytes(file: Path, body: bytes) -> None:
    fd, name = tempfile.mkstemp(dir=file.parent, prefix=".pool-write-")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(body)
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, file)
        sync_directory(file.parent)
    finally:
        Path(name).unlink(missing_ok=True)
