"""持久任务池的私有目录、协作锁与原子文件发布。"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
import errno
from functools import cache
import json
import os
from pathlib import Path
import sys
import tempfile
import unicodedata

from lib.harness.task_graph import records
from lib.hosts.dispatch_contract import NATIVE_CREATION_HOSTS
from lib.hosts.factory import packaged_host
from lib.hosts.handoff import project_scratch_name
from lib.runtime.platform_fs import directory_lock, user_storage_root
from lib.runtime.safe_text import read_file
from lib.harness.task_graph.model import TaskGraphError


STATE_HOME_ENV = "AWF_TASK_POOL_STATE_HOME"
MAX_INDEX_BYTES = 4 * 1024 * 1024  # 与安全读取器一致，写入前避免生成自己不能恢复的索引。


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
        raise TaskGraphError(f"task pool volume UUID unavailable (errno {ctypes.get_errno()})")
    size, uuid = struct.unpack("=I16s", buf.raw)
    if size != len(buf) or not any(uuid):
        raise TaskGraphError("task pool requires a nonempty physical volume UUID")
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
        raise TaskGraphError("task pool requires a private directory owned by the current user")


def _storage() -> tuple[Path, bool]:
    """返回物理池根和是否只能使用已预建的测试目录。解析过程不创建目录。"""
    # 正式包忽略历史覆盖项，也不能让它改变首次准备目录的行为。
    # 只有源码演练和暂未切换的 AGY 可以显式指定预先建立的私有目录。
    override = os.environ.get(STATE_HOME_ENV)
    if override is not None and packaged_host() not in NATIVE_CREATION_HOSTS:
        base = Path(override)
        if not base.is_absolute() or str(base) != override or ".." in base.parts:
            raise TaskGraphError("task pool state override requires a physical absolute directory")
        return base, True
    try:
        return user_storage_root() / "task-pools", False
    except ValueError as exc:
        raise TaskGraphError(str(exc)) from exc


def state_home() -> Path:
    """只读定位当前包的持久任务池，缺少对应宿主根或路径不安全时拒绝。"""
    return _storage()[0]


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
    base, preexisting = _storage()
    if not path.is_relative_to(base) or ".." in path.parts:
        raise TaskGraphError("task pool state path escapes its configured root")
    with ExitStack() as stack:
        parent = stack.enter_context(records._scratch_directory(base.anchor))
        current = Path(base.anchor)
        for part in path.parts[1:]:
            current /= part
            may_create = create and (not preexisting or current != base and current.is_relative_to(base))
            # 已准备的祖先和 Git 协调锁只需读权限。受限宿主会先拒绝 mkdir，
            # 即使目录已存在也不会返回 EEXIST。只在确实缺失时沿同一父 FD 创建，
            # 并让原 openat 的禁链检查处理并发创建。权限错误不能触发写入重试。
            try:
                parent = stack.enter_context(records._scratch_directory(part, parent=parent))
            except FileNotFoundError:
                if not may_create:
                    raise
                try:
                    parent = stack.enter_context(records._scratch_directory(part, parent=parent, create=True))
                except PermissionError as exc:
                    raise PermissionError(exc.errno, exc.strerror, str(current)) from exc
            facts = os.fstat(parent)
            if current.is_relative_to(base):
                require_private_directory(parent)
            elif current == base.parent and (facts.st_uid != os.getuid() or facts.st_mode & 0o022):
                raise TaskGraphError("unsafe task pool state parent")
        yield parent


def project_pool(root: Path) -> Path:
    base = state_home()
    if base.is_relative_to(root) or (root.is_relative_to(base.parent) and packaged_host() in NATIVE_CREATION_HOSTS):
        raise TaskGraphError("task pool state must be outside the project")
    return base / "projects" / records.digest(str(root).encode("utf-8"))


def permission_plan(root: Path) -> dict:
    """只读计算 Codex 和 Claude 的持久写入范围。ready 仅说明目录已备齐，不推断宿主批准。

    项目按登记入口核准物理身份。覆盖根必须已存在，任何不安全节点直接拒绝。
    不调用会探写临时目录的 gettempdir，也不读取原件、创建账本或尝试发布。
    """
    from lib.harness.dispatch import admission_cli as dispatch

    root = dispatch._project_directory(str(root))
    if is_storage_path(root):
        raise TaskGraphError("project must be outside task pool storage")
    project = project_pool(root)
    base, preexisting = _storage()
    if preexisting:
        with state_directory(base, create=False):
            pass
    # 沿用系统 scratch 的历史分桶名，既不重签原件，也不将所有项目的 originals 开放。
    originals = base / "originals" / project_scratch_name(root).rsplit("-", 1)[1]
    # Git worktree 共用准入锁。只需事先准备对应的空 .admission，日常 flock
    # 使用只读描述符，不向调用方授予同一仓库其它项目池或协调目录的写权限。
    scope = Path(dispatch._git_identity(root, required=False))
    locks = list(dict.fromkeys([project / ".admission", project_pool(scope) / ".admission"]))
    missing = []
    for directory in [*locks, originals]:
        try:
            with state_directory(directory, create=False):
                pass
        except FileNotFoundError:
            missing.append(str(directory))
    return {"project": str(root), "writable_roots": [str(project), str(originals)],
            "lock_directories": list(map(str, locks)), "missing_directories": missing, "ready": not missing}


def prepare_permissions(root: Path) -> dict:
    """显式准备私有目录并回读计划。拒写时以 TaskGraphError 返回原计划，保留已建目录。"""
    plan = permission_plan(root)
    try:
        for directory in plan["missing_directories"]:
            with state_directory(Path(directory), create=True):
                pass
    except OSError as exc:
        if not isinstance(exc, PermissionError) and exc.errno != errno.EROFS:
            raise
        # 首次 mkdir 被拒的节点可能是多个项目共用的祖先，绝不能把它当作授权范围。
        # 仅在安全预检成功后返回原计划。可能已有部分目录建成，交由原入口只读复核，
        # 不重放写入，也不把预检的目录状态当成当前状态或宿主授权。
        raise TaskGraphError(json.dumps({
            "reason": "task_pool_permission_denied", "errno": exc.errno,
            "permission_plan": plan,
            "next_action": "目录准备被拒。请在原项目用 SessionStart 的 read permissions 只读复核当前状态"
                           "（Claude 在 read 后保留原 --pm-id）。上方为准备前计划。仅为本项目的 writable_roots"
                           " 申请写权限，共享锁目录只需预先存在，不要授权共享父目录。",
        }, ensure_ascii=False)) from exc
    return permission_plan(root)


def document_path(root: Path, digest: str) -> Path:
    """基线保存在项目私有目录，按登记时封存的完整文件摘要寻址。"""
    from lib.harness.dispatch.admission_cli import _sha

    return project_pool(root) / ".admission" / f"document-baseline-{_sha(digest)}.json"


def read_private_bytes(path: Path) -> bytes | None:
    body = read_file(path)
    if body is not None:
        info = path.lstat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise TaskGraphError(f"task pool file must be private: {path}")
    return body


def pm_pool_lock(slot: Path, *, blocking: bool = False, deadline: float | None = None, shared: bool = False):
    """PM 登记写入默认排他，明确的只读查询可在同一目录锁内并行。"""
    return directory_lock(slot, "pm-task-pool", blocking=blocking, deadline=deadline, shared=shared)


@contextmanager
def admission_lock(root: Path):
    """固定同一物理项目的短准入锁，清理请求临时目录不会换锁节点。"""
    lock = project_pool(root) / ".admission"
    with state_directory(lock, create=True), directory_lock(lock, "dispatch-admission"):
        yield


def sync_directory(path: Path) -> None:
    with records._scratch_directory(path) as descriptor:
        os.fsync(descriptor)


def json_body(data: dict) -> bytes:
    """持池目录协作锁原子替换完整定位表。异常只移除本次创建的私有临时文件。"""
    body = json.dumps(data, sort_keys=True, ensure_ascii=False).encode("utf-8")
    if len(body) > MAX_INDEX_BYTES:
        raise TaskGraphError("task pool index exceeds its safe read limit; archive terminal records first")
    return body


def save_json(file: Path, data: dict) -> None:
    store_bytes(file, json_body(data))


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
