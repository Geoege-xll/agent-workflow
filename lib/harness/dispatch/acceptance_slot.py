"""原 PM 在本请求系统临时区预留一次性签收槽。只传递证明，不接受路径参数或任务正文。"""

from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import secrets
import stat

from lib.harness.dispatch import admission_cli, pool_storage
from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError
from lib.hosts.handoff import SCRATCH_ROOT_NAME, validated_scratch_slot


ERROR = "original acceptance slot unavailable"
RESOURCE = "lib/harness/dispatch/acceptance_slot.py"


class MissingSlot(TaskGraphError):
    """仅在首次定位时确认缺失。打开之后节点消失仍是冲突，不能作为缺失降级。"""


def supported(source):
    # 同版本的旧在办任务必须由原包读取。只按已核实的签发来源判断能力，不看当前安装版本。
    if not source.get("source_sha256"):
        return False
    from lib.runtime.safe_text import read_file

    body = read_file(Path(source["source_root"]) / "sources.json")
    if not body or records.digest(body) != source["source_sha256"]:
        raise TaskGraphError(ERROR)
    return RESOURCE in records.decode(body)["payload_sha256"]


@contextmanager
def _directory(facts):
    # 从已签发的完整包定位推导原槽，避免恢复时 TMPDIR 变化将写入引到另一处。
    path = Path(facts["complete"]["path"]).parent
    request = facts["identity"]["target"]["request_id"]
    if (not path.is_absolute() or ".." in path.parts or path.parent.parent.name != SCRATCH_ROOT_NAME
            or path.name != validated_scratch_slot(request)):
        raise TaskGraphError(ERROR)
    with records._scratch_base_directory(path.parent) as base, records._scratch_directory(path.name, parent=base) as fd:
        pool_storage.require_private_directory(fd)
        yield fd


def _name(slot):
    return ".accept-" + admission_cli._sha(slot["nonce"])


def _check(info, slot):
    if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
            or info.st_uid != os.getuid() or [info.st_dev, info.st_ino] != slot["node"]):
        raise TaskGraphError(ERROR)
    # 空文件必须仍为首发节点且 ctime 未变。只承认完整写入后 ctime 前进的证明；
    # 粗粒度卷上同一时钟刻度内的写入不得交付，截短或删槽也绝不恢复成未读。
    if not ((info.st_size == 0 and info.st_ctime_ns == slot["created"])
            or (info.st_size == 64 and info.st_ctime_ns > slot["created"])):
        raise TaskGraphError(ERROR)


def reserve(root, facts):
    request = facts["identity"]["target"]["request_id"]
    path = records.scratch_workspace(root, request)["scratch_dir"]
    if Path(path) != Path(facts["complete"]["path"]).parent:
        raise TaskGraphError(ERROR)
    slot = {"nonce": secrets.token_hex(32)}
    with _directory(facts) as parent:
        name = _name(slot)
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
        try:
            info = os.fstat(fd)
            slot.update(node=[info.st_dev, info.st_ino], created=info.st_ctime_ns)
            _check(info, slot)
            os.fsync(fd)
            os.fsync(parent)
        finally:
            os.close(fd)
    return slot


def proof(facts, *, append=None):
    """在已有池锁内回读原槽；写入只允许原实例在验完当前授权后调用，不创建或替换文件。"""
    slot = facts["acceptance_slot"]
    if (set(slot) != {"nonce", "node", "created"} or not isinstance(slot["node"], list)
            or len(slot["node"]) != 2 or any(type(n) is not int for n in slot["node"])
            or type(slot["created"]) is not int):
        raise TaskGraphError(ERROR)
    name = _name(slot)
    flags = os.O_RDONLY if append is None else os.O_RDWR | os.O_APPEND
    with ExitStack() as stack:
        try:
            parent = stack.enter_context(_directory(facts))
            info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError as exc:
            raise MissingSlot(ERROR) from exc
        _check(info, slot)
        fd = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        try:
            info = os.fstat(fd)
            _check(info, slot)
            if append is not None:
                if info.st_size or os.write(fd, admission_cli._sha(append).encode("ascii")) != 64:
                    raise TaskGraphError(ERROR)
                os.fsync(fd)
                info = os.fstat(fd)
                _check(info, slot)
            body = os.pread(fd, 65, 0)
            current = os.stat(name, dir_fd=parent, follow_symlinks=False)
            _check(current, slot)
            if len(body) != info.st_size or current.st_ctime_ns != info.st_ctime_ns:
                raise TaskGraphError(ERROR)
            return admission_cli._sha(body.decode("ascii")) if body else None
        finally:
            os.close(fd)


def discard(facts):
    # 仅在持久回执已提交或签发明确未发布后清理。异常残留交原请求的受控 scratch 清理。
    slot = facts["acceptance_slot"]
    try:
        with _directory(facts) as parent:
            name = _name(slot)
            _check(os.stat(name, dir_fd=parent, follow_symlinks=False), slot)
            os.unlink(name, dir_fd=parent)
    except (OSError, ValueError, KeyError, TypeError):
        return
