"""PM 私有的持久任务池。占用和业务状态始终从当前权威原件取得。"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
import time
import unicodedata

from lib import dispatch_admission_cli as dispatch
from lib import shared_solution_records as solutions
from lib import task_graph_records as records
from lib.agent_continuation import active, validate_reference
from lib.hosts.dispatch_contract import DEFAULT_DISPATCH, DispatchPolicy, reject_unexpected_marker
from lib.hosts.handoff import HandoffPolicy, SCRATCH_ROOT_NAME, SCRATCH_SLOT_RE, SYSTEM_HANDOFF, project_scratch_base
from lib.platform_fs import directory_lock, user_storage_root
from lib.safe_text import open_file, read_file
from lib.task_graph import TaskGraphError, delivery_complete
from lib.task_sources import validate_task_source


STATE_HOME_ENV = "AWF_TASK_POOL_STATE_HOME"


MAX_RECORDS = 128  # 与跨请求准入的单次显式记录清单上限一致。
MAX_INDEX_BYTES = 4 * 1024 * 1024  # 与安全读取器一致，写入前避免生成自己不能恢复的索引。
LEGACY_EMPTY_MIN_AGE_NS = 300 * 10**9
PM_SLOT_RE = re.compile(r"[0-9a-f]{64}\Z")


class MissingPoolIndex(TaskGraphError):
    """A known PM slot is present, but its registered inventory is unavailable."""


def _text(value, label: str, limit: int) -> str:
    if (not isinstance(value, str) or not value.strip() or len(value) > limit
            or any(unicodedata.category(ch).startswith("C") for ch in value)):
        raise TaskGraphError(f"{label} must contain 1..{limit} printable characters")
    return value


def _node(path: Path) -> list[int]:
    info = path.lstat()
    if not info.st_ino:
        raise TaskGraphError(f"directory identity is unavailable: {path}")
    return [info.st_dev, info.st_ino]


def _private(fd: int) -> None:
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
def _state_directory(path: Path, *, create: bool):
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
                _private(parent)
            elif current == base.parent and (facts.st_uid != os.getuid() or facts.st_mode & 0o022):
                raise TaskGraphError("unsafe task pool state parent")
        yield parent


def _project_pool(root: Path) -> Path:
    base = state_home()
    if base.is_relative_to(root):
        raise TaskGraphError("task pool state must be outside the project")
    return base / "projects" / records.digest(str(root).encode("utf-8"))


@contextmanager
def _legacy_pools(base: Path):
    with ExitStack() as stack:
        parent = stack.enter_context(records._scratch_base_directory(base))
        _private(parent)
        container = stack.enter_context(records._scratch_directory(base.parent))
        _private(container)
        pools = stack.enter_context(records._scratch_directory("task-pools", parent=parent))
        _private(pools)
        yield pools


def _managed_locator(root: Path, path: Path, *, ancestor: bool = False) -> bool:
    agy = root / ".awf/agy-requests"
    if path.is_relative_to(agy):
        rest = path.relative_to(agy).parts
        return ancestor or len(rest) >= 2 and SCRATCH_SLOT_RE.fullmatch(rest[0]) is not None
    project_slot = project_scratch_base(root).name
    parts = path.parts
    for offset in range(1, len(parts) - 1):
        if parts[offset:offset + 2] == (SCRATCH_ROOT_NAME, project_slot):
            rest = parts[offset + 2:]
            return ancestor or len(rest) >= 2 and SCRATCH_SLOT_RE.fullmatch(rest[0]) is not None
    return False


def _scratch_spelling(path: Path) -> bool:
    return any(part.casefold() in {SCRATCH_ROOT_NAME, ".awf"} for part in path.parts)


def _physical_scratch_name(path: Path) -> Path:
    # 文件有时尚未生成（例如共享方案标记）。只采用最近存在父目录的内核名称，
    # 保留缺失后缀原拼写；不推测该目录下两个不存在的名字是别名。
    for current in (path, *path.parents):
        try:
            physical = dispatch.physical_name(current, directory=current != path)
        except FileNotFoundError:
            continue
        return physical / path.relative_to(current)
    raise TaskGraphError(f"physical scratch name is unavailable: {path}")


def _temporary_original(root: Path, path: Path, *, ancestor: bool = False) -> bool:
    """核对真实管理目录；旧索引迁移不要求当前 TMPDIR 与旧路径相同。"""
    return _managed_locator(root, path, ancestor=ancestor) or (
        _scratch_spelling(path) and _managed_locator(root, _physical_scratch_name(path), ancestor=ancestor))


def _original_bucket(path: Path) -> Path | None:
    # 按工作流生成的 ASCII 槽分组。原件键仍使用完整路径字节，不随 Python
    # 使用的 Unicode 版本变化。组内仍要求物理身份匹配，绝不据名称合并现有文件。
    parts = tuple(part.casefold() for part in path.parts)
    for position, part in enumerate(parts[:-2]):
        following = parts[position + 2]
        request = following if SCRATCH_SLOT_RE.fullmatch(following) else "shared"
        if part == SCRATCH_ROOT_NAME:
            match = re.search(r"-([0-9a-f]{12})\Z", parts[position + 1])
            if match is not None:
                return state_home() / "originals" / match[1] / request
        if part == ".awf" and parts[position + 1] == "agy-requests":
            project = dispatch._absolute(str(Path(*path.parts[:position])), directory=True)
            device, inode = _node(project)
            # AGY 同名请求槽可能来自不同克隆。先按实际项目节点隔离，
            # 避免另一个项目的失联原件影响当前项目的别名查询。
            return state_home() / "originals" / "antigravity" / f"{device:x}-{inode:x}" / request
    return None


def _original_slot(bucket: Path, path: Path) -> Path:
    return bucket / records.digest(str(path).encode("utf-8"))


def _private_body(path: Path) -> bytes | None:
    body = read_file(path)
    if body is not None:
        info = path.lstat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise TaskGraphError(f"task pool file must be private: {path}")
    return body


def _original_metadata(slot: Path) -> dict | None:
    try:
        with _state_directory(slot, create=False) as descriptor:
            body = _private_body(slot / "binding.json")
            if body is None:
                raise TaskGraphError(f"missing durable original binding: {slot}")
            binding = records.decode(body)
            dispatch._object(binding, {"source", "physical_source", "source_parent", "source_sha256",
                                       "project", "project_node", "slot_node"}, "durable original binding")
            if not isinstance(binding["source"], str) or not isinstance(binding["physical_source"], str):
                raise TaskGraphError(f"invalid durable original locator: {slot}")
            source = Path(binding["source"])
            if (not source.is_absolute() or str(source) != binding["source"] or ".." in source.parts
                    or _original_bucket(source) != slot.parent or _original_slot(slot.parent, source) != slot
                    or binding["slot_node"] != _node(slot)
                    or os.fstat(descriptor).st_ino != binding["slot_node"][1]):
                raise TaskGraphError(f"durable original source or slot identity changed: {slot}")
            return binding
    except FileNotFoundError:
        # 只将未创建的槽解释为尚未迁移。槽打开后的丢失不允许退回旧文件。
        if os.path.lexists(slot):
            raise
        return None


def _source_node(path: Path) -> tuple[int, int] | None:
    try:
        dispatch._absolute(str(path))
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not info.st_ino:
        raise TaskGraphError(f"unsafe original source: {path}")
    return info.st_dev, info.st_ino


def _file_sha256(path: Path) -> str:
    anchor = Path(path.anchor)
    return records.file_digest(anchor, path.relative_to(anchor).as_posix())


def _original_binding(path: Path, *, root: Path | None = None) -> tuple[Path, dict] | None:
    """用已登记原拼写或仍可核实的同节点别名定位唯一持久原件。"""
    bucket = _original_bucket(path)
    if bucket is None:
        return None
    slot = _original_slot(bucket, path)
    binding = _original_metadata(slot)
    if binding is None:
        try:
            with _state_directory(slot.parent, create=False) as directory:
                names = os.listdir(directory)
        except FileNotFoundError:
            return None
        if not names:
            return None
        node = _source_node(path)
        for name in names:
            if not re.fullmatch(r"[0-9a-f]{64}", name):
                raise TaskGraphError(f"invalid durable original slot: {slot.parent}")
            candidate = slot.parent / name
            other = _original_metadata(candidate)
            if other is None:
                raise TaskGraphError(f"durable original slot disappeared: {candidate}")
            other_source = Path(other["source"])
            other_node = _source_node(other_source)
            if node is None and other_node is None and (
                    unicodedata.normalize("NFD", str(path)).casefold()
                    == unicodedata.normalize("NFD", str(other_source)).casefold()):
                raise TaskGraphError(f"cannot verify missing original alias; use the registered locator: {path}")
            if node is not None and node == other_node:
                if binding is not None:
                    raise TaskGraphError(f"multiple durable authorities for one physical original: {path}")
                slot, binding = candidate, other
        if binding is None:
            return None
    source = Path(binding["source"])
    physical = Path(binding["physical_source"])
    project = dispatch._project_directory(binding["project"])
    if ((root is not None and project != root) or binding["project_node"] != _node(project)
            or not physical.is_absolute() or str(physical) != binding["physical_source"]
            or ".." in physical.parts or not _managed_locator(project, physical, ancestor=True)):
        raise TaskGraphError(f"durable original project or directory identity changed: {path}")
    sha = binding["source_sha256"]
    if sha is not None:
        dispatch._sha(sha)
    if _source_node(source) is not None and (
            _node(source.parent) != binding["source_parent"] or _file_sha256(source) != sha):
        raise TaskGraphError(f"legacy original conflicts with the durable authority: {path}")
    return slot, binding


def record_storage(path: Path, *, root: Path | None = None) -> Path:
    """返回当前文件身份。持久原件缺失时由读取或发布 CAS 明确报错。"""
    resolved = _original_binding(path, root=root)
    if resolved is None:
        return path
    target = resolved[0] / "record"
    try:
        info = target.lstat()
    except FileNotFoundError as exc:
        raise TaskGraphError(f"missing durable registered original: {path}") from exc
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise TaskGraphError(f"unsafe durable registered original: {path}")
    return target


def original_locator(path: Path, *, root: Path | None = None) -> Path:
    """返回经核对的原拼写，供回执和共享方案仍使用登记时的定位。"""
    resolved = _original_binding(path, root=root)
    return Path(resolved[1]["source"]) if resolved is not None else path


def published_record_path(path: Path, *, root: Path | None) -> Path:
    """固定协作发布目的地，阻止旧定位或持久槽被当作新的任意输出。"""
    if is_storage_path(path):
        raise TaskGraphError("publish the registered original using its logical record locator")
    stored = record_storage(path, root=root)
    if stored == path and root is not None and _temporary_original(root, path):
        for index in _inventories(root):
            name = _registered_name(index["records"], str(path))
            if name is not None:
                _verify_persisted_entry(root, name, index["records"][name])
    return stored


def preserve_original(root: Path, path: Path, expected: str, *, initial: bytes | None = None) -> None:
    """持协作锁安装唯一权威。新共享方案标记没有旧文件，其他输入必须匹配实际旧 SHA。"""
    bucket = _original_bucket(path)
    if bucket is None:
        raise TaskGraphError(f"original is outside the managed scratch scope: {path}")
    target = _original_slot(bucket, path)
    # 发布新槽时按重名候选目录串行化。来自两份任务的证据别名也复用同一份原件。
    with (_state_directory(target.parent, create=True) as directory,
          directory_lock(target.parent, "durable-original", blocking=True)):
        stored = record_storage(path, root=root)
        if stored != path:
            if _file_sha256(stored) != expected:
                raise TaskGraphError(f"durable original changed before recovery: {path}")
            return
        physical = _physical_scratch_name(path)
        if not _managed_locator(root, physical, ancestor=True):
            raise TaskGraphError(f"original is outside the managed scratch scope: {path}")
        source_node = _source_node(path)
        source_parent = None
        if source_node is not None:
            source_info = path.lstat()
            parent_info = path.parent.lstat()
            if source_info.st_uid != os.getuid() or parent_info.st_uid != os.getuid() or parent_info.st_mode & 0o022:
                raise TaskGraphError(f"original identity or owner changed before durable recovery: {path}")
            source_parent = _node(path.parent)
        with _state_directory(state_home() / "staging", create=True):
            with tempfile.TemporaryDirectory(prefix="original-", dir=state_home() / "staging") as stage:
                staged = Path(stage)
                record = staged / "record"
                if source_node is None:
                    if initial is None:
                        raise TaskGraphError(f"missing original during durable recovery: {path}")
                    _store_bytes(record, initial)
                else:
                    # 原生退役证据可能是大型二进制。与证据验证相同，安全打开且
                    # 流式复制，核对原记录声明的实际字节摘要，不作文本解码。
                    with open_file(path) as source:
                        if source is None:
                            raise TaskGraphError(f"missing original during durable recovery: {path}")
                        fd = os.open(record, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                        with os.fdopen(fd, "wb") as out:
                            shutil.copyfileobj(source, out)
                            out.flush()
                            os.fsync(out.fileno())
                if (_file_sha256(record) != expected or _source_node(path) != source_node
                        or source_parent is not None and
                        (_node(path.parent) != source_parent or _file_sha256(path) != expected)):
                    raise TaskGraphError(f"original identity or bytes changed during durable recovery: {path}")
                _save(staged / "binding.json", {"source": str(path), "physical_source": str(physical),
                                                 "source_parent": source_parent,
                                                 "source_sha256": expected if source_node is not None else None,
                                                 "project": str(root), "project_node": _node(root),
                                                 "slot_node": _node(staged)})
                _sync_directory(staged)
                os.rename(stage, target.name, dst_dir_fd=directory)
                os.fsync(directory)


def _receipt_references(value):
    if isinstance(value, dict):
        if set(value) == {"path", "sha256"}:
            yield value
        else:
            for child in value.values():
                yield from _receipt_references(child)
    elif isinstance(value, list):
        for child in value:
            yield from _receipt_references(child)


def _record_receipt_sources(payload: dict):
    from lib.task_settlement import SETTLEMENT_PREFIX

    yields = [receipt for receipt in payload.get("native_closeout", {}).values()]
    for task in [payload["task"]] if "task" in payload else payload.get("tasks", []):
        yields.extend(task[field] for field in ("request_receipt", "foundation_receipt") if field in task)
        for item in task.get("acceptance_evidence", []):
            if (task.get("task_type") == "writer" and task.get("state") == "BUILD_VERIFIED"
                    and isinstance(item, str) and item.startswith(BUILD_VERIFICATION_PREFIX)):
                yields.append(records.decode(item[len(BUILD_VERIFICATION_PREFIX):]))
            if task.get("task_type") == "qa" and isinstance(item, str) and item.startswith(records.QA_STANDARDS_SUPPLEMENT_PREFIX):
                yields.append(records.decode(item[len(records.QA_STANDARDS_SUPPLEMENT_PREFIX):]))
            if (task.get("state") == "RESULT_VERIFIED" and task.get("task_type") in {"read_only", "evidence"}
                    and isinstance(item, str) and item.startswith(SETTLEMENT_PREFIX)):
                yields.append(records.decode(item[len(SETTLEMENT_PREFIX):]))
    return {(value["path"], value["sha256"]) for receipt in yields for value in _receipt_references(receipt)}


def preserve_receipts(root: Path, original: Path, after: dict, before: dict | None = None) -> None:
    """只保全现有结算、QA 或退役所需字节引用，保留独立文件和已登记 SHA。"""
    from lib.task_closeout import evidence_path

    previous = _record_receipt_sources(before) if before is not None else set()
    for name, sha in _record_receipt_sources(after) - previous:
        path = evidence_path({"path": name, "sha256": sha})
        if not _temporary_original(root, path):
            continue
        if records.same_record(path, original):
            raise TaskGraphError("recovery receipt must be independent from the original task record")
        preserve_original(root, path, sha)


def _index_scope(root: Path, key: str) -> dict:
    return {"schema_version": 1, "project": str(root), "project_node": _node(root), "pm": key}


def _read_index(file: Path, scope: dict) -> dict | None:
    body = _private_body(file)
    if body is None:
        return None
    data = records.decode(body)
    fields = set(scope) | {"records"}
    if isinstance(data, dict) and "legacy_sha256" in data:
        fields.add("legacy_sha256")
        dispatch._sha(data["legacy_sha256"])
    dispatch._object(data, fields, "task pool index")
    if (type(data["schema_version"]) is not int or any(data[k] != v for k, v in scope.items())
            or not isinstance(data["records"], dict) or len(data["records"]) > MAX_RECORDS):
        raise TaskGraphError("task pool scope, project identity or index format changed")
    for path, entry in data["records"].items():
        if not Path(path).is_absolute() or str(Path(path)) != path or ".." in Path(path).parts:
            raise TaskGraphError("invalid task pool record locator")
        fields = {"parent_node", "kind", "request", "members", "title"}
        if isinstance(entry, dict) and "prototype_claim" in entry:
            fields.add("prototype_claim")
            dispatch._sha(entry["prototype_claim"])
        if isinstance(entry, dict) and "durable" in entry:
            fields.add("durable")
            if type(entry["durable"]) is not bool:
                raise TaskGraphError("invalid durable original status")
        if isinstance(entry, dict) and "claims" in entry:
            fields.add("claims")
            if not isinstance(entry["claims"], dict) or not isinstance(entry.get("members"), dict):
                raise TaskGraphError("invalid durable claim receipts")
            for identifier, receipt in entry["claims"].items():
                if identifier not in entry["members"] or dispatch.claim_target(receipt)["task_id"] != identifier:
                    raise TaskGraphError("invalid durable claim receipt target")
        dispatch._object(entry, fields, "registered record")
        if not isinstance(entry["members"], dict) or not entry["members"]:
            raise TaskGraphError("invalid task pool member bindings")
        for member in entry["members"].values():
            dispatch._object(member, {"request", "role", "alias", "module", "type", "level", "root", "node"},
                             "registered task identity")
            if not isinstance(member["request"], str):
                raise TaskGraphError("invalid task pool request identity")
        if entry["title"] is not None:
            _text(entry["title"], "title", 120)
    return data


def _initialize_index(root: Path, file: Path, pools: int, data: dict) -> bool:
    # 在扫描范围外写好空索引，再一次发布整个 PM 槽。项目登记屏障也保护
    # 旧空槽恢复，防止同名持久槽在复核与移动之间发布。
    pool_dir = file.parent.parent
    with (directory_lock(root, "project-task-pool-inventory"),
          directory_lock(pool_dir, "pm-task-pool-init", blocking=True)):
        try:
            os.stat(file.parent.name, dir_fd=pools, follow_symlinks=False)
        except FileNotFoundError:
            with _state_directory(state_home() / "staging", create=True):
                with tempfile.TemporaryDirectory(prefix="pool-", dir=state_home() / "staging") as staged:
                    _save(Path(staged) / file.name, data)
                    _sync_directory(Path(staged))
                    os.rename(staged, file.parent.name, dst_dir_fd=pools)
                    os.fsync(pools)
            return True
    return False


def _legacy_index(root: Path, key: str) -> Path:
    return project_scratch_base(root) / "task-pools" / key / "index.json"


@contextmanager
def _pm_pool_lock(slot: Path, *, blocking: bool = False, deadline: float | None = None):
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
def _legacy_slot(file: Path, *, lock_deadline: float | None = None):
    with ExitStack() as stack:
        try:
            pools = stack.enter_context(_legacy_pools(file.parent.parent.parent))
            slot = stack.enter_context(records._scratch_directory(file.parent.name, parent=pools))
            _private(slot)
        except FileNotFoundError:
            yield False
            return
        stack.enter_context(_pm_pool_lock(file.parent, deadline=lock_deadline))
        yield True


def _required_index(file: Path, scope: dict, *, legacy: bool = False) -> dict:
    data = _read_index(file, scope)
    if data is None:
        message = f"missing task pool index in existing PM slot; restore {file}"
        if legacy:
            message += (". Only the native Codex PM can preview an abandoned and completely empty legacy slot "
                        "from its managed terminal. With that PM identity, use task_pool_cli.py recover "
                        f"--legacy-empty-slot {file.parent.name} --legacy-empty-preview")
        raise MissingPoolIndex(message)
    return data


def _pool_entry(parent: int, name: str):
    try:
        return os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return None


def _require_no_durable_slot(root: Path, key: str) -> None:
    try:
        with _state_directory(_project_pool(root), create=False) as pools:
            if _pool_entry(pools, key) is not None:
                raise TaskGraphError(f"durable task pool slot already exists for {key}; preserve both inventories")
    except FileNotFoundError:
        pass


def _move_empty_slot(source: int, target: int, key: str) -> None:
    import ctypes

    # 旧进程可能在取得槽锁之前创建同名空目录。独占重命名在内核中拒绝
    # 替换目的节点，避免恢复覆盖其他进程刚创建的空槽。
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        rename, exclusive = getattr(libc, "renameatx_np", None), 0x00000004  # RENAME_EXCL
    elif sys.platform == "linux":
        rename, exclusive = getattr(libc, "renameat2", None), 1  # RENAME_NOREPLACE
    else:
        rename = None
    if rename is None:
        raise TaskGraphError("exclusive legacy slot rename is unavailable on this platform")
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    name = os.fsencode(key)
    if rename(source, name, target, name, exclusive):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), key)


def recover_legacy_empty(root: Path, pm_id: str, key: str, *,
                         expected: str | None = None, restore: bool = False) -> dict:
    """显式隔离一处旧空槽，或在目的地仍为空缺时将同一目录移回。"""
    if not PM_SLOT_RE.fullmatch(key):
        raise TaskGraphError("legacy empty slot must be one lowercase SHA-256 directory name")
    if expected is not None:
        dispatch._sha(expected)
    host, _, native_pm = pm_id.partition(":")
    validate_reference({"host": host, "agent_id": native_pm}, "legacy recovery PM identity")
    validate_task_source({}, root=root)
    base = project_scratch_base(root)
    legacy = base / "task-pools"
    project_node = _node(root)
    project_identity = json.dumps([str(root), project_node]).encode("utf-8")
    project_key = records.digest(project_identity)
    quarantine = base.parent / ("task-pool-quarantine-" + project_key)
    source, target = (quarantine, legacy) if restore else (legacy, quarantine)
    with ExitStack() as stack:
        pools = stack.enter_context(_legacy_pools(base))
        container = stack.enter_context(records._scratch_directory(base.parent))
        _private(container)
        try:
            isolated = stack.enter_context(records._scratch_directory(quarantine.name, parent=container))
            _private(isolated)
        except FileNotFoundError:
            if restore:
                raise TaskGraphError(f"legacy empty slot quarantine is missing: {quarantine}") from None
            isolated = None
        source_parent, target_parent = (isolated, pools) if restore else (pools, isolated)
        if key not in os.listdir(source_parent):
            raise TaskGraphError(f"legacy empty slot does not exist at its exact locator: {source / key}")
        slot = stack.enter_context(records._scratch_directory(key, parent=source_parent))
        _private(slot)
        locked_slot = stack.enter_context(directory_lock(source / key, "pm-task-pool"))
        project = stack.enter_context(directory_lock(root, "project-task-pool-inventory"))
        info = os.fstat(slot)
        entry = _pool_entry(source_parent, key)
        project_info = os.fstat(project)
        if (entry is None or not os.path.samestat(info, entry)
                or not os.path.samestat(info, os.fstat(locked_slot))
                or [project_info.st_dev, project_info.st_ino] != project_node):
            raise TaskGraphError("legacy empty slot or project identity changed")
        if os.listdir(slot):
            raise TaskGraphError(f"legacy slot contains an index or other evidence; recover the original: {source / key}")
        # 刚出现或刚改动的空槽可能还在等旧进程初始化索引。预览和执行均拒绝。
        if not restore and time.time_ns() - info.st_mtime_ns < LEGACY_EMPTY_MIN_AGE_NS:
            raise TaskGraphError(f"legacy slot was modified within the last five minutes: {source / key}")
        _require_no_durable_slot(root, key)
        if target_parent is not None and _pool_entry(target_parent, key) is not None:
            raise TaskGraphError(f"legacy empty slot target already exists: {target / key}")
        plan = {"schema_version": 1, "project": str(root), "project_node": project_node,
                "slot": key, "source": str(source / key), "target": str(target / key),
                "operation": "restore" if restore else "isolate",
                "slot_node": [info.st_dev, info.st_ino], "modified_ns": info.st_mtime_ns,
                "changed_ns": info.st_ctime_ns, "mode": info.st_mode,
                "legacy_parent_node": _node(legacy), "quarantine_container_node": _node(base.parent),
                "quarantine_parent_node": _node(quarantine) if isolated is not None else None,
                "pm_sha256": records.digest(pm_id.encode("utf-8"))}
        fingerprint = records.digest(json.dumps(plan, sort_keys=True).encode("utf-8"))
        result = {**plan, "preview_sha256": fingerprint, "status": "preview"}
        if expected is None:
            return result
        if expected != fingerprint:
            raise TaskGraphError("legacy empty slot preview changed; review a fresh preview")
        created_quarantine = target_parent is None
        if created_quarantine:
            os.mkdir(quarantine.name, 0o700, dir_fd=container)
            target_parent = stack.enter_context(records._scratch_directory(quarantine.name, parent=container))
            _private(target_parent)
        _move_empty_slot(source_parent, target_parent, key)
        try:
            os.fsync(source_parent)
            os.fsync(target_parent)
            if created_quarantine:
                os.fsync(container)
        except OSError as exc:
            # rename 已完成；同步失败时原样留下隔离结果，供 PM 按回执位置核对。
            raise TaskGraphError(f"legacy empty slot moved to {target / key}; directory sync failed: {exc}") from exc
        return {**result, "status": "restored" if restore else "isolated"}


def _verify_legacy_index(legacy: Path, durable: dict) -> None:
    # 旧版进程可能在新槽空白初始化后才登记。两份清单没有共同历史基线，
    # 此时不能择一继续准入，或把另一份活跃占用当空闲。
    observed = _private_body(legacy)
    if "legacy_sha256" not in durable:
        if observed is not None or os.path.lexists(legacy.parent):
            raise TaskGraphError(f"unexpected legacy pool overlap with an initialized durable pool: {legacy}")
    elif observed is not None and records.digest(observed) != durable["legacy_sha256"]:
        raise TaskGraphError(f"legacy pool inventory changed after recovery: {legacy}")


def _recover_legacy_records(root: Path, file: Path, data: dict) -> None:
    """先公布完整登记清单，再逐一验证旧原件。中断与缺失都保留原请求占用。"""
    pending = [(Path(name), entry) for name, entry in data["records"].items()
               if entry.get("durable") is False]
    if not pending:
        return
    with directory_lock(root, "project-task-pool-inventory"):
        updated = False
        for path, entry in pending:
            try:
                # 协作写者均与旧发布路径共享此锁。已迁移一半时持有新权威的锁。
                stored = record_storage(path, root=root)
                with solutions._locked_directories({stored.parent}):
                    snap = _snapshot(root, str(path))
                    _check_binding(entry, snap)
                    solutions.preserve_memberships(root, path, snap.tasks)
                    preserve_receipts(root, path, snap.source)
                    preserve_original(root, path, snap.descriptor["sha256"])
            except (ValueError, OSError):
                # 查询用原定位给出可复核原因。即使一条坏记录也不能在索引中当作空闲。
                continue
            entry["durable"] = True
            updated = True
        if updated:
            _save(file, data)


@contextmanager
def _index(root: Path, pm_id: str, *, create: bool, recover: bool = False, lock_deadline: float | None = None):
    """锁顺序为 PM 槽、旧 PM 槽、项目登记屏障、原件；查询不分配或改写数据。"""
    validate_task_source({}, root=root)
    _text(pm_id, "pm-id", 256)
    if any(ch.isspace() for ch in pm_id):
        raise TaskGraphError("pm-id must be a stable identifier without whitespace")
    key = records.digest(pm_id.encode("utf-8"))
    file = _project_pool(root) / key / "index.json"
    legacy = _legacy_index(root, key)
    scope = _index_scope(root, key)
    empty = {**scope, "records": {}}
    with ExitStack() as stack:
        try:
            slot = stack.enter_context(_state_directory(file.parent, create=False))
        except FileNotFoundError:
            old_exists = stack.enter_context(_legacy_slot(legacy, lock_deadline=lock_deadline))
            original = _required_index(legacy, scope, legacy=True) if old_exists else empty
            if not create and not (recover and old_exists):
                yield legacy, original
                return
            if old_exists:
                original["legacy_sha256"] = records.digest(_private_body(legacy))
                for path, entry in original["records"].items():
                    if _temporary_original(root, Path(path)):
                        entry["durable"] = False
            pools = stack.enter_context(_state_directory(file.parent.parent, create=True))
            new_slot = _initialize_index(root, file, pools, original)
            slot = stack.enter_context(_state_directory(file.parent, create=False))
        else:
            new_slot = False
        stack.enter_context(_pm_pool_lock(file.parent, blocking=new_slot, deadline=lock_deadline))
        data = _required_index(file, scope)
        _verify_legacy_index(legacy, data)
        if recover or create:
            _recover_legacy_records(root, file, data)
        yield file, data


def has_task_pool(root: Path) -> bool:
    """守卫在适配器有改动时仍识别已存在的持久及旧任务池。"""
    base = state_home()
    return (not base.is_relative_to(root) and os.path.lexists(_project_pool(root))
            or os.path.lexists(project_scratch_base(root) / "task-pools"))


@contextmanager
def admission_lock(root: Path):
    """固定同一物理项目的短准入锁，清理请求临时目录不会换锁节点。"""
    lock = _project_pool(root) / ".admission"
    with _state_directory(lock, create=True), directory_lock(lock, "dispatch-admission"):
        yield


def _inventories(root: Path):
    """读取原子索引清单；持久槽覆盖旧槽，其他 PM 的旧登记继续受保护。"""
    durable = {}
    project = _project_pool(root)
    for directory, open_directory in (
        (project, lambda: _state_directory(project, create=False)),
        (project_scratch_base(root) / "task-pools", lambda: _legacy_pools(project_scratch_base(root))),
    ):
        with ExitStack() as stack:
            try:
                pools = stack.enter_context(open_directory())
            except FileNotFoundError:
                continue
            for key in os.listdir(pools):
                if key == ".admission" and directory == project:
                    continue
                if not PM_SLOT_RE.fullmatch(key):
                    raise TaskGraphError("invalid task pool slot")
                file = directory / key / "index.json"
                if directory != project and key in durable:
                    _verify_legacy_index(file, durable[key])
                    continue
                with records._scratch_directory(key, parent=pools) as slot:
                    _private(slot)
                    data = _required_index(file, _index_scope(root, key), legacy=directory != project)
                    if directory == project:
                        _verify_legacy_index(_legacy_index(root, key), data)
                        durable[key] = data
                    yield data


def _registered_inventory(root: Path, *, exclusive_request: tuple[str, str] | None = None) -> dict[Path, set[str]]:
    """读取同一物理项目各 PM 的原件定位及请求归属。"""
    root = dispatch._project_directory(str(root))
    found: dict[Path, set[str]] = {}
    for data in _inventories(root):
        for path, entry in data["records"].items():
            requests = {member["request"] for member in entry["members"].values()}
            if exclusive_request is not None:
                request, owner = exclusive_request
                if request in requests and data["pm"] != owner:
                    raise TaskGraphError("scratch request ownership overlaps another PM pool")
            found.setdefault(Path(path), set()).update(requests)
    return found


def registered_record_paths(root: Path) -> frozenset[Path]:
    return frozenset(_registered_inventory(root))


def may_use_record(root: Path, pm_id: str, path: Path) -> bool:
    """只供原生守卫核对缺失旧定位的归属；没有任何写入许可副作用。"""
    with _index(root, pm_id, create=False) as (_, data):
        return _registered_name(data["records"], str(path)) is not None


def write_observation_receipt(root: Path, pm_id: str, request_id: str, destination: str,
                              body: bytes, *, handoff: HandoffPolicy) -> None:
    """仅为当前 PM 独占登记的请求写入新的观察回执。归属或定位不明确时拒绝发布。"""
    root = dispatch._project_directory(str(root))
    # 沿用登记与归档的锁顺序，把同项目各 PM 的归属核对和回执发布放在同一屏障内。
    # 只依赖已校验索引中的成员，原件缺失时仍可在同一请求槽保全完整诊断。
    with _index(root, pm_id, create=False) as (_, current), directory_lock(root, "project-task-pool-inventory"):
        owners = set()
        reserved = False
        destination_name = unicodedata.normalize("NFD", destination).casefold()
        for index in _inventories(root):
            for name, entry in index["records"].items():
                if any(member["request"] == request_id for member in entry["members"].values()):
                    owners.add(index["pm"])
                # 尚未迁移的旧索引可能只剩定位。保留原拼写和不能排除的缺失别名供恢复使用。
                if unicodedata.normalize("NFD", name).casefold() == destination_name:
                    reserved = True
        if current["pm"] not in owners:
            raise TaskGraphError("observation receipt requires a request registered in this project and PM pool")
        if len(owners) != 1:
            raise TaskGraphError("observation receipt request ownership overlaps another PM pool")
        if reserved:
            raise TaskGraphError("receipt path is reserved by a registered original")
        records.write_scratch_receipt(root, request_id, destination, body, handoff=handoff)


def require_registered_scratch_keeps(target: Path, keep: tuple[str, ...], originals) -> None:
    """物理身份比对补足 macOS 等文件系统上的原件路径别名保护。"""
    from lib.task_closeout import relative_under

    try:
        target.stat()
    except FileNotFoundError:
        return
    kept = {target / relative for relative in keep}
    for original in originals:
        relative = relative_under(original, target)
        if relative is None:
            continue
        if target / relative in kept:
            continue
        try:
            info = original.stat()
        except FileNotFoundError:
            # 缺失原件也仍然依赖已登记的父目录身份，由原 PM 先恢复。
            info = None
        if info is not None and info.st_nlink == 1:
            for preserved in kept:
                try:
                    if os.path.samestat(info, preserved.stat()):
                        break
                except FileNotFoundError:
                    continue
            else:
                raise TaskGraphError("scratch cleanup requires --keep for every registered task original in this request")
        else:
            raise TaskGraphError("scratch cleanup requires --keep for every registered task original in this request")


def _record_directories(root, originals):
    # 项目根的 inode 已作为登记屏障；原件位于项目根时不能再次取得同一把锁。
    directories = {record_storage(path, root=root).parent for path in originals}
    return {directory for directory in directories if not directory.samefile(root)}


@contextmanager
def _cleanup_inventory(root, *, exclusive_request=None):
    """锁住登记集合及原件引用，直至预览或实际删除完成。"""
    # 项目根始终存在，即使任务池尚未创建，也能与首次 register 协调。
    with directory_lock(root, "project-task-pool-inventory"):
        registered = _registered_inventory(root, exclusive_request=exclusive_request)
        with solutions._locked_directories(_record_directories(root, registered)):
            yield registered


def _sync_directory(path: Path) -> None:
    with records._scratch_directory(path) as descriptor:
        os.fsync(descriptor)


def _save(file: Path, data: dict) -> None:
    """持池目录协作锁原子替换完整定位表。异常只移除本次创建的私有临时文件。"""
    body = json.dumps(data, sort_keys=True, ensure_ascii=False).encode("utf-8")
    if len(body) > MAX_INDEX_BYTES:
        raise TaskGraphError("task pool index exceeds its safe read limit; archive terminal records first")
    _store_bytes(file, body)


def _store_bytes(file: Path, body: bytes) -> None:
    fd, name = tempfile.mkstemp(dir=file.parent, prefix=".pool-write-")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(body)
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, file)
        _sync_directory(file.parent)
    finally:
        Path(name).unlink(missing_ok=True)


@dataclass
class Snapshot:
    binding: dict
    descriptor: dict
    tasks: list[dict]
    approved_gates: set[str]
    external_occupancy: bool
    size: int
    source: dict


@dataclass(frozen=True)
class RegisteredTask:
    """一次只读查询从已核对原件提取的任务及其登记执行根。"""

    record: str
    execution_root: Path
    task: dict


def _snapshot(root: Path, path: str, expected: str | None = None, *, validate_ready=True) -> Snapshot:
    """从原件提取本次查询用快照。正规 CAS 会替换文件 inode，不能把它当稳定业务 ID。

    绑定原记录所在目录节点、图/包与请求、原任务成员身份及物理执行根。状态、合同正文、
    证据等只属于本次快照；即便有旧标题可显示，也不能用索引补齐缺失记录的执行事实。
    """
    file = dispatch.record_locator(path, root=root)
    stored = record_storage(file, root=root)
    body = records.read_record(file)
    sha = records.digest(body)
    if expected is not None and sha != dispatch._sha(expected):
        raise TaskGraphError("record fingerprint changed; inspect the current task before issuing another command")
    payload = records.decode(body)
    tasks = dispatch.authoritative_tasks(payload)
    if not tasks:
        raise TaskGraphError("execution pool requires a record with executable tasks")
    # 原 ready 包含完整结构校验，并额外校验图容量和活动资源字段。不能以准入
    # 为跨记录分配临时替换的 capacity 掩盖损坏原图；当前候选仍只由原准入决定。
    if validate_ready:
        dispatch._query(payload, root, "ready", record_path=file)
    else:
        dispatch._query(payload, root, "validate")
    members, roots = {}, {}
    for task in tasks:
        execution = dispatch.execution_root(payload, task, root)
        roots[task["id"]] = str(execution)
        members[task["id"]] = {
            "request": task["request_id"], "role": task["role"], "alias": task["agent_alias"],
            "module": task["module"], "type": task["task_type"], "level": task["workflow_level"],
            "root": str(execution), "node": _node(execution),
        }
    binding = {"parent_node": (_original_binding(file, root=root)[1]["source_parent"]
                               if stored != file else _node(file.parent)),
               "kind": "light" if "task" in payload else "graph",
               "request": payload.get("request_id"), "members": members}
    return Snapshot(binding, {"path": path, "sha256": sha, "execution_roots": roots}, tasks,
                    set(payload.get("approved_gates", [])),
                    bool(payload.get("active_paths") or payload.get("active_semantic_locks")), len(body), payload)


def _check_binding(entry: dict, snap: Snapshot, *, extend: bool = False) -> None:
    if any(entry[field] != snap.binding[field] for field in ("parent_node", "kind", "request")):
        raise TaskGraphError("registered record identity changed; restore the original record")
    old, current = entry["members"], snap.binding["members"]
    if any(current.get(key) != member for key, member in old.items()):
        raise TaskGraphError("registered task identity or execution root changed; restore the original binding")
    if not extend and old.keys() != current.keys():
        raise TaskGraphError("new task members require explicit register with the reviewed record SHA")


def _require_entry(entries: dict, path: str) -> dict:
    if path not in entries:
        raise TaskGraphError("record is not registered in this project and PM pool")
    return entries[path]


def _registered_name(entries: dict, path: str) -> str | None:
    if path in entries:
        return path
    if not entries:
        return None
    try:
        original = dispatch.record_locator(path)
    except FileNotFoundError:
        return None
    return next((name for name in entries if records.same_record(Path(name), original)), None)


def _required_name(entries: dict, path: str) -> str:
    name = _registered_name(entries, path)
    if name is None:
        raise TaskGraphError("record is not registered in this project and PM pool")
    return name


def register(root: Path, pm_id: str, path: str, expected: str, title: str | None, *,
             dispatch_target: dict | None = None, policy: DispatchPolicy = DEFAULT_DISPATCH) -> dict:
    if dispatch_target:
        policy.check_pool_claim()
    if title is not None:
        _text(title, "title", 120)
    path = str(dispatch.record_locator(path, root=root))
    snap = _snapshot(root, path, expected)
    if dispatch_target is not None:
        # 快捷派发只为已取得所需批准的实际目标登记。登记已有记录以供恢复的
        # 入口仍允许待决状态；此处只验证任务归属及本记录批准，准入归完整池负责。
        task = next((item for item in snap.tasks if (item["id"], item["request_id"])
                     == (dispatch_target["task_id"], dispatch_target["request_id"])), None)
        if task is None:
            raise TaskGraphError("dispatch target is not in the selected record")
        # Light 单包可以只提供方案正文。其方案门由原校验器算出，原 JSON 中
        # 未手写门名时也必须核实对应批准，不能先把待决设计登记成可派发委托。
        required = set(task.get("gates", [])) | set(solutions.decision_keys(task).values())
        if required - snap.approved_gates:
            raise TaskGraphError("dispatch target requires current approvals before registration")
    with _index(root, pm_id, create=True) as (file, data), directory_lock(root, "project-task-pool-inventory"):
        entries = data["records"]
        path = _registered_name(entries, path) or path
        if path in entries:
            _check_binding(entries[path], snap, extend=True)
        else:
            if len(entries) >= MAX_RECORDS:
                raise TaskGraphError("task pool reached its record limit; archive terminal records first")
        entry = {**entries.get(path, {}), **snap.binding,
                 "title": title if title is not None else entries.get(path, {}).get("title")}
        # 登记 CAS 与原件发布共用其父目录锁；旧观察在拿锁之前失效时，不发布登记。
        with solutions._locked_directories(_record_directories(root, (Path(path),))):
            if records.digest(records.read_record(Path(path))) != expected:
                raise TaskGraphError("record fingerprint changed during registration")
            if _temporary_original(root, Path(path)):
                solutions.preserve_memberships(root, Path(path), snap.tasks)
                preserve_receipts(root, Path(path), snap.source)
                preserve_original(root, Path(path), expected)
                entry["durable"] = True
            if entries.get(path) != entry:
                entries[path] = entry
                _save(file, data)
        result = {"status": "registered", "record": path, "sha256": expected, "task_count": len(snap.tasks)}
        if entry.get("durable"):
            result["storage_path"] = str(record_storage(Path(path), root=root))
        return result


def _terminal(task: dict) -> bool:
    # FAILED 是失败事实；仍有活跃工作/待停请求时绝不能解除登记。旧 Writer 的 QA
    # 是已移交，显式 QA 的 QA 却仍在审查，二者沿用原图 active 判定。
    return (not active(task) and (task["state"] in {"FAILED", "WITHDRAWN"}
            or delivery_complete(task["task_type"], task["state"])
            or task["task_type"] == "writer" and task["state"] == "QA"))


def _archive_peers(root: Path, entries: dict, target: Snapshot) -> list[Snapshot]:
    """终态副本可能仍是别的待派 Writer 的方案依据。只检查同请求显式登记的原件。

    比对当前正文所属的决定，也检查已有成员关系：目标可能已合法移除自己的决定，
    但另一个任务仍需在领取时提供该原件。全部相关成员终结后，仍可逐份解除索引。
    """
    path = Path(target.descriptor["path"])
    requests = {task["request_id"] for task in target.tasks}
    keys = {key for task in target.tasks for key in solutions.decision_keys(task)}
    peers = []
    for name, entry in entries.items():
        if name == str(path) or not any(member["request"] in requests for member in entry["members"].values()):
            continue
        snap = _snapshot(root, name)
        _check_binding(entry, snap)
        peers.append(snap)
        for task in snap.tasks:
            if _terminal(task):
                continue
            for key in solutions.decision_keys(task):
                if key in keys or any(records.same_record(path, member) for member in solutions.members(Path(name), key)):
                    raise TaskGraphError("another unfinished task still requires this shared solution record")
    return peers


def archive(root: Path, pm_id: str, path: str, expected: str) -> dict:
    from lib.task_closeout import full_qa_blocker
    with _index(root, pm_id, create=False, recover=True) as (file, data), directory_lock(root, "project-task-pool-inventory"):
        path = _required_name(data["records"], path)
        entry = data["records"][path]
        _verify_persisted_entry(root, path, entry)
        snap = _snapshot(root, path, expected)
        _check_binding(entry, snap)
        if snap.external_occupancy or not all(_terminal(task) for task in snap.tasks):
            raise TaskGraphError("only a wholly terminal record without resource occupancy can be archived")
        # 归档只删除本条索引，不改原图、不删工作成果。紧贴发布时重核 SHA，
        # 避免在终态判断之后、有新修订写入时把仍需跟踪的记录丢掉。
        checked = [snap, *_archive_peers(root, data["records"], snap)]
        requests = {task["request_id"] for task in snap.tasks}
        # 只限制本次要解除登记的请求。失败、撤回或未选投影的记录沿用原归档条件。
        for item in checked:
            for task in item.tasks:
                if task["request_id"] in requests and task["state"] == "QA_PASSED" and task.get("qa_projection_baselines"):
                    reason = full_qa_blocker(root, item.source, task, record_path=Path(item.descriptor["path"]))
                    if reason:
                        raise TaskGraphError(reason)
        with solutions._locked_directories(_record_directories(root, (Path(item.descriptor["path"]) for item in checked))):
            for item in checked:
                original = Path(item.descriptor["path"])
                if records.digest(records.read_record(original)) != item.descriptor["sha256"]:
                    raise TaskGraphError("record fingerprint changed during archive")
            del data["records"][path]
            _save(file, data)
        return {"status": "archived", "record": path, "sha256": expected, "task_count": len(snap.tasks)}


def _verify_persisted_entry(root: Path, path: str, entry: dict, *, validate_ready=True) -> None:
    if entry.get("durable") is False:
        _check_binding(entry, _snapshot(root, path, validate_ready=validate_ready))
        raise TaskGraphError(f"registered original recovery is incomplete; recover {path}")
    if entry.get("durable") is True and record_storage(Path(path), root=root) == Path(path):
        raise TaskGraphError(f"missing durable registered original binding: {path}")


def _read_pool(root: Path, entries: dict, *, selected: str | None = None,
               validate_ready=True) -> tuple[list[Snapshot], list[dict]]:
    snapshots, errors = [], []
    total = 0
    for path, entry in entries.items():
        if selected is not None and selected != path:
            continue
        try:
            _verify_persisted_entry(root, path, entry, validate_ready=validate_ready)
            snap = _snapshot(root, path, validate_ready=validate_ready)
            _check_binding(entry, snap)
            total += snap.size
            if total > 16 * 1024 * 1024:
                raise TaskGraphError("aggregate record bodies exceed 16MiB")
            snapshots.append(snap)
        except (ValueError, OSError) as exc:
            # 查询保留其它可读项以及坏记录的原定位。未知资源占用不能算空闲，
            # 领取入口会检查完整 errors，绝不按仅成功读取的子集申请原生资源。
            errors.append({"record": path, "title": entry["title"], "error": str(exc)})
    return snapshots, errors


def registered_tasks(root: Path, pm_id: str) -> tuple[RegisteredTask, ...]:
    """按物理项目和 PM 身份读取可用于授权的原件快照，不分配任务池目录。

    尚无登记时返回空结果。已有 PM 槽缺索引或任一原件无效时直接失败，
    避免将未知占用视为空闲。返回对象只包含本次读取的任务数据，锁在返回前释放。
    """
    with _index(root, pm_id, create=False) as (_, data):
        snapshots, errors = _read_pool(root, data["records"])
        if errors:
            raise TaskGraphError("已登记任务原件需要核对")
        return tuple(
            RegisteredTask(snap.descriptor["path"], Path(snap.descriptor["execution_roots"][task["id"]]), task)
            for snap in snapshots for task in snap.tasks
        )


BUILD_VERIFICATION_PREFIX = "Build verification receipt: "


def _supplement_build_evidence(root, snap, task, files):
    from lib.task_closeout import evidence_path, relative_under, verify_evidence

    references = [records.decode(item[len(BUILD_VERIFICATION_PREFIX):])
                  for item in task["acceptance_evidence"] if item.startswith(BUILD_VERIFICATION_PREFIX)]
    if len(references) != 1:
        raise TaskGraphError("supplemental Writer requires one accepted build verification receipt")
    receipt, = references
    from lib.hosts.handoff import validated_scratch_slot
    slot = SYSTEM_HANDOFF.current_base(root) / validated_scratch_slot(task["request_id"])
    path = evidence_path(receipt)
    if relative_under(path, slot) is None or records.same_record(path, Path(snap.descriptor["path"])):
        raise TaskGraphError("supplemental build receipt must be independent evidence in its request scratch")
    verify_evidence(receipt)
    body = records.read_record(path)
    if records.digest(body) != receipt["sha256"]:
        raise TaskGraphError("supplemental build receipt changed")
    data = records.decode(body)
    identity = {"schema_version": 1, "request_id": task["request_id"], "task_id": task["id"],
                "agent_ref": task["agent_ref"], "revision": task.get("task_revision"),
                "claim_basis_sha256": task["claim_basis_sha256"]}
    if (not isinstance(data, dict) or set(data) != identity.keys() | {"files", "checks"}
            or type(data["schema_version"]) is not int
            or any(data[key] != value for key, value in identity.items())
            or data["revision"] is not None and type(data["revision"]) is not int
            or not isinstance(data["files"], dict) or any(data["files"].get(p) != sha for p, sha in files.items())):
        raise TaskGraphError("supplemental build receipt does not match the accepted Writer and files")
    if task.get("task_revision") is not None and task.get("revision_result", {}).get("source") != str(path):
        raise TaskGraphError("supplemental build receipt must be the current Writer revision result")
    checks = data["checks"]
    required = {item if isinstance(item, str) else item["run"] for item in task["verification_commands"]}
    if not required or not isinstance(checks, list) or len(checks) != len(required):
        raise TaskGraphError("supplemental build receipt requires all registered Writer checks")
    outputs, seen = [], set()
    for check in checks:
        if (not isinstance(check, dict) or set(check) != {"command", "exit_code", "output"}
                or not isinstance(check["command"], str) or check["command"] not in required
                or check["command"] in seen or type(check["exit_code"]) is not int or check["exit_code"] != 0):
            raise TaskGraphError("supplemental build receipt requires successful registered commands")
        output = evidence_path(check["output"])
        if (relative_under(output, slot) is None or records.same_record(output, path)
                or records.same_record(output, Path(snap.descriptor["path"]))
                or any(records.same_record(output, evidence_path(item)) for item in outputs)):
            raise TaskGraphError("supplemental Writer check requires independent output evidence in its request scratch")
        verify_evidence(check["output"])
        outputs.append(check["output"])
        seen.add(check["command"])
    return [receipt, *sorted(outputs, key=lambda item: item["path"])]


def _supplement_standards(source, task, files, reviewed):
    from lib.standard_paths import builtin_source_path
    from lib.task_graph_cli import _paths_overlap

    contract = source["standards_contract"]
    if (not isinstance(reviewed, dict) or task["surface_kind"] != "non_ui"
            or any(contract[key] != reviewed[key] for key in ("root", "index_path", "index_fingerprint"))):
        raise TaskGraphError("supplemental Writer standards must match the reviewed engineering authority")
    leaves = {(builtin_source_path(item["path"]) or item["path"]): item for item in reviewed["leaves"]}
    for doc in task.get("controlled_document_access", {}).get("documents", []):
        if doc["mode"] == "skip" or not doc["rule_ids"]:
            continue
        leaf = leaves.get(builtin_source_path(doc["path"]) or doc["path"])
        if (leaf is None or doc["content_fingerprint"] != leaf["content_fingerprint"]
                or not set(doc["rule_ids"]) <= set(leaf["rule_ids"])):
            raise TaskGraphError("supplemental Writer standards are outside the original review scope")
    for policy in contract["protected_paths"]:
        if any(_paths_overlap(name, policy["path"]) for name in files) and policy not in reviewed["protected_paths"]:
            raise TaskGraphError("supplemental Writer protected path is outside the original review scope")


def registered_qa_supplements(root, qa, changed_paths, *, record_path=None, reviewed_standards=None):
    """原 QA 和精确补充 Writer 必须同属一个物理项目、同请求与同一 PM 索引。"""
    if not changed_paths:
        return []
    from lib.foundation_qa import is_ordinary_reviewer

    root = dispatch._project_directory(str(root))
    if record_path is None:
        raise TaskGraphError("supplemental Writers require the authoritative QA original locator")
    locator = dispatch.record_locator(str(record_path.absolute()), root=root)
    if not is_ordinary_reviewer(qa):
        raise TaskGraphError("supplemental Writers require ordinary Full request QA")
    request = qa["request_id"]
    pools = []
    for data in _inventories(root):
        entries = {path: entry for path, entry in data["records"].items()
                   if any(member["request"] == request for member in entry["members"].values())}
        if entries:
            pools.append(entries)
    if len(pools) != 1:
        raise TaskGraphError("supplemental Writers require one registered PM request in this project")
    snapshots, errors = _read_pool(root, pools[0], validate_ready=False)
    if errors:
        raise TaskGraphError("supplemental Writers require verified registered originals")
    reviewers = [(snap, task) for snap in snapshots for task in snap.tasks
                 if task["request_id"] == request and task["task_type"] == "qa"]
    if len(reviewers) != 1:
        raise TaskGraphError("supplemental Writers require the one registered original Reviewer")
    original, reviewer = reviewers[0]
    identity = ("id", "role", "agent_alias", "module", "workflow_level", "agent_ref", "claim_basis_sha256")
    if (not records.same_record(locator, Path(original.descriptor["path"]))
            or not is_ordinary_reviewer(reviewer) or any(reviewer.get(key) != qa.get(key) for key in identity)
            or original.descriptor["execution_roots"][reviewer["id"]] != str(root)):
        raise TaskGraphError("supplemental Writers require this project's current original Reviewer")
    pending = set(changed_paths)
    results = []
    for snap in snapshots:
        if snap is original:
            continue
        for task in snap.tasks:
            if task["request_id"] != request or task["task_type"] != "writer":
                continue
            owned = set(changed_paths) & set(task["owned_paths"])
            if not owned:
                continue
            if (not owned <= pending or snap.descriptor["execution_roots"][task["id"]] != str(root)
                    or task["state"] != "BUILD_VERIFIED" or active(task) or task.get("withdrawal")
                    or not task.get("agent_ref") or not task.get("claim_basis_sha256")
                    or set(task["gates"]) - snap.approved_gates):
                raise TaskGraphError("supplemental Writer must be independently completed in this project with exact paths")
            _supplement_standards(snap.source, task, owned, reviewed_standards)
            files = {name: records.file_digest(root, name) for name in sorted(owned)}
            proof = _supplement_build_evidence(root, snap, task, files)
            path = snap.descriptor["path"]
            sha = snap.descriptor["sha256"]
            if records.digest(records.read_record(Path(path))) != sha:
                raise TaskGraphError("supplemental Writer original changed during review")
            results.append({"record": {"path": path, "sha256": sha}, "task_id": task["id"],
                            "agent_ref": task["agent_ref"], "revision": task.get("task_revision"),
                            "files": files, "evidence": proof})
            pending.difference_update(owned)
    if pending:
        raise TaskGraphError("frozen QA changed path is outside the reviewed Writer closure")
    return sorted(results, key=lambda row: (row["record"]["path"], row["task_id"]))


def bound_writer(projects: dict[Path, Path], pm_id: str, host: str, native_ids: set[str],
                 cwd: Path) -> RegisteredTask | None:
    """在原任务池中查找宿主已证实的 ID，并复核本次写入所依赖的现行门禁。"""
    from lib.solution_confirmation import decision_gates
    from lib.task_graph_cli import pack_snapshot
    from lib.writer_prerequisites import require_writer

    matches = []
    for project in sorted(projects):
        with _index(project, pm_id, create=False) as (_, data):
            snapshots, errors = _read_pool(project, data["records"])
            if errors:
                raise TaskGraphError("registered task originals require verification")
            for snap in snapshots:
                for task in snap.tasks:
                    ref = task.get("agent_ref")
                    if ref and ref["host"] == host and ref["agent_id"] in native_ids:
                        matches.append((project, snap, task, snapshots))
    if len(matches) != 1:
        return None
    project, snap, task, snapshots = matches[0]
    execution = Path(snap.descriptor["execution_roots"][task["id"]])
    if (task["task_type"] != "writer" or task["role"] == "xy-qa" or task["state"] != "RUNNING"
            or not task.get("claim_basis_sha256") or task.get("agent_retired") or task.get("withdrawal")
            or execution not in projects or projects[execution] != projects[project] or not cwd.is_relative_to(execution)):
        return None
    graph = pack_snapshot(snap.source) if "task" in snap.source else snap.source
    require_writer(graph, task, project)
    decisions = decision_gates(task)
    for peer in snapshots:
        for related in peer.tasks:
            if related["request_id"] != task["request_id"]:
                continue
            for name, gate in decision_gates(related).items():
                if name in decisions and (decisions[name] != gate or gate not in peer.approved_gates):
                    return None
    return RegisteredTask(snap.descriptor["path"], execution, task)


def _closeout_snapshots(root, data):
    snapshots, errors = _read_pool(root, data["records"])
    if errors:
        raise TaskGraphError("closeout requires the registered originals")
    return snapshots


CLAUDE_OBSERVER_FILE = "claude-closeout-observation.json"
CLAUDE_STOP_FILE = "claude-closeout-stop-ticket"
CLAUDE_INBOX = "claude-closeout-inbox.json"
CLAUDE_INBOX_LOCK = "claude-closeout-ingress"
CLAUDE_INBOX_LIMIT = 64
CLAUDE_OBSERVER_LOCK_SECONDS = 2.0


def _claude_observer_state(index):
    body = _private_body(index.with_name(CLAUDE_OBSERVER_FILE))
    if body is None:
        return {"batches": {}}
    data = records.decode(body)
    if not isinstance(data, dict) or not isinstance(data.get("batches"), dict):
        raise TaskGraphError("invalid private Claude observer state")
    return data


def _claude_observation_batches(index):
    return _claude_observer_state(index)["batches"]


def _claude_batch_key(target):
    return records.digest(_claude_projected_event_bytes(target))


def _claude_observation_task(root, data, target, expected=None, *, allow_retired=False):
    key = _required_name(data["records"], target["record"])
    snap = _snapshot(root, key, expected, validate_ready=False)
    _check_binding(data["records"][key], snap)
    task = _selected_task(snap, target)
    if (task.get("agent_retired") and not allow_retired
            or task.get("agent_ref") and task["agent_ref"]["host"] != "claude"):
        raise TaskGraphError("Claude observation requires the current non-retired Claude task")
    return snap, task


def _claude_run(task):
    return [task.get("task_revision"), task.get("claim_basis_sha256")]


def arm_claude_observation(root, pm_id, target, expected):
    """为本物理项目、原 PM 与精确原领取开启一次独立观察。后续 Hook 不读取正文。"""
    import secrets
    from lib.task_closeout import closeout_host
    from lib.hosts.handoff import validated_scratch_slot

    closeout_host(pm_id, "claude")
    target = {**target, "record": str(dispatch.record_locator(target["record"], root=root))}
    with _index(root, pm_id, create=False, recover=True) as (index, data):
        _, task = _claude_observation_task(root, data, target, dispatch._sha(expected))
        if not task.get("agent_ref") and not (task["state"] == "RUNNING" and task.get("claim_basis_sha256")):
            raise TaskGraphError("Claude observation requires a bound task or one current unbound claim")
        slot = validated_scratch_slot(target["request_id"])
        # 明确 arming 只使用该已登记请求的现有私有 scratch，不扩大到别的 PM 或项目。
        with records._scratch_base_directory(SYSTEM_HANDOFF.current_base(root)) as base:
            with records._scratch_directory(slot, parent=base) as folder:
                _private(folder)
                scratch_node = [os.fstat(folder).st_dev, os.fstat(folder).st_ino]
        observer = _claude_observer_state(index)
        batches = observer["batches"]
        key = _claude_batch_key(target)
        previous = batches.get(key)
        run = _claude_run(task)
        if previous is not None and not previous["conflict"] and previous["facts"]["run"] == run:
            facts, _ = _claude_active_facts(root, pm_id, previous, target)
            return {"status": "armed", "batch_id": facts["batch_id"], "target": target}
        batch = secrets.token_hex(16)
        facts = {"batch_id": batch, "target": target, "project": str(root), "project_node": _node(root),
                 "scratch_node": scratch_node, "pm_id": pm_id, "run": run,
                 "after_ingress": _claude_inbox(index.parent)["last"]}
        batches[key] = {"facts": facts, "sequence": 0, "launch": None, "completion": None,
                        "inventory": None, "conflict": False}
        _save(index.with_name(CLAUDE_OBSERVER_FILE), observer)
        return {"status": "armed", "batch_id": batch, "target": target}


def _claude_active_facts(root, pm_id, state, target):
    from lib.hosts.handoff import validated_scratch_slot

    facts = state["facts"]
    if (facts["project"] != str(root) or facts["project_node"] != _node(root)
            or facts["pm_id"] != pm_id or facts["target"] != target):
        raise TaskGraphError("Claude observation batch does not match the current request and PM")
    slot = validated_scratch_slot(target["request_id"])
    base = SYSTEM_HANDOFF.current_base(root)
    with records._scratch_base_directory(base) as parent, records._scratch_directory(slot, parent=parent) as folder:
        _private(folder)
        info = os.fstat(folder)
        if facts["scratch_node"] != [info.st_dev, info.st_ino]:
            raise TaskGraphError("Claude observation scratch identity changed")
    return facts, base / slot


def _claude_projected_event(state, projection):
    state["sequence"] += 1
    facts = state["facts"]
    return {**projection, "observed_ns": time.time_ns(), "sequence": state["sequence"],
            "batch_id": facts["batch_id"], "scope": {key: facts[key] for key in ("project", "pm_id", "target")}}


@contextmanager
def _claude_ingress_lock(slot, *, parent=None, create=False, deadline=None):
    folder = slot / CLAUDE_INBOX_LOCK
    with ExitStack() as stack:
        try:
            descriptor = stack.enter_context(records._scratch_directory(
                folder.name if parent is not None else folder, parent=parent, create=create))
        except FileNotFoundError:
            yield False
            return
        _private(descriptor)
        stack.enter_context(_pm_pool_lock(folder, deadline=deadline))
        yield True


def _claude_inbox(slot):
    body = _private_body(slot / CLAUDE_INBOX)
    if body is None:
        return {"last": 0, "latest_stop": None, "events": []}
    try:
        inbox = records.decode(body)
    except ValueError as exc:
        raise OSError("invalid private Claude observation inbox") from exc
    if (not isinstance(inbox, dict) or set(inbox) != {"last", "latest_stop", "events"}
            or type(inbox["last"]) is not int or not isinstance(inbox["events"], list)):
        raise OSError("invalid private Claude observation inbox")
    return inbox


def _queue_claude_hook(root, pm_id, projection, deadline):
    """先独立落盘窄投影。PM 加锁及领取可稍后完成；同槽只按登记顺序消费。"""
    from secrets import token_hex

    key = records.digest(pm_id.encode("utf-8"))
    slot = _project_pool(root) / key
    with ExitStack() as stack:
        try:
            descriptor = stack.enter_context(_state_directory(slot, create=False))
        except FileNotFoundError:
            legacy = _legacy_index(root, key)
            try:
                pools = stack.enter_context(_legacy_pools(legacy.parent.parent.parent))
                descriptor = stack.enter_context(records._scratch_directory(key, parent=pools))
            except FileNotFoundError:
                return False
            _private(descriptor)
            slot = legacy.parent

        def armed():
            try:
                return os.stat(CLAUDE_OBSERVER_FILE, dir_fd=descriptor, follow_symlinks=False)
            except FileNotFoundError:
                return None

        if armed() is None:
            return False
        with _claude_ingress_lock(slot, parent=descriptor, create=True, deadline=deadline):
            observer = armed()
            if observer is None:
                return False
            if not stat.S_ISREG(observer.st_mode) or observer.st_uid != os.getuid() or observer.st_mode & 0o077:
                raise OSError("invalid private Claude observer")
            inbox = _claude_inbox(slot)
            events = inbox["events"]
            if projection["hook_event_name"] == "Stop":
                # 只有最新一份实际父清单可用；即使启动/完成待办满，也保留这一槽。
                events = [row for row in events if row["projection"]["hook_event_name"] != "Stop"]
                inbox["latest_stop"] = token_hex(16)
                projection = {**projection, "stop_ticket": inbox["latest_stop"]}
            elif sum(row["projection"]["hook_event_name"] != "Stop" for row in events) >= CLAUDE_INBOX_LIMIT:
                raise OSError("private Claude observation inbox is full")
            inbox["last"] = max(inbox["last"], _claude_observer_state(slot / "index.json").get("inbox_cursor", 0)) + 1
            inbox["events"] = [*events, {"number": inbox["last"], "projection": projection}]
            _save(slot / CLAUDE_INBOX, inbox)
            return True


def _current_claude_stop(index, inventory, *, inbox=None):
    ticket = inventory.get("stop_ticket")
    latest = (_claude_inbox(index.parent) if inbox is None else inbox)["latest_stop"]
    if latest is not None:
        return latest == ticket
    return _private_body(index.with_name(CLAUDE_STOP_FILE)) == (ticket.encode("ascii") if ticket else None)


def _claude_completion_agent(event):
    if event.get("hook_event_name") == "SubagentStop":
        return event["agent_id"]
    return event["tool_response"]["agentId"]


def _claude_accepts_background_observation(snapshot, task):
    from lib.task_closeout import FIELD, can_confirm, observations

    receipt = snapshot.source.get(FIELD, {}).get(task["id"])
    return receipt is None or can_confirm(observations(receipt)[-1], {"outcome": "completed"})


def observe_claude(event):
    """Claude 官方 Hook 的窄投影；未开启观察的会话只读无副作用。"""
    from lib.task_closeout import claude_hook_projection

    projection = claude_hook_projection(event)
    if projection is None:
        return
    root = dispatch._project_directory(event["cwd"])
    pm_id = "claude:" + projection["session_id"]
    deadline = time.monotonic() + CLAUDE_OBSERVER_LOCK_SECONDS
    if not _queue_claude_hook(root, pm_id, projection, deadline):
        return
    with _index(root, pm_id, create=False, lock_deadline=deadline) as (index, data):
        _drain_claude_inbox(root, pm_id, index, data, deadline=deadline)


def _drain_claude_inbox(root, pm_id, index, data, *, deadline=None):
    """按持久接收序号应用；一次保存批次和游标，再回收已应用的入口投影。"""
    slot = index.parent
    queued = _claude_inbox(slot)["events"]
    if not queued:
        return
    observer = _claude_observer_state(index)
    if not observer["batches"]:
        return
    cursor = observer.get("inbox_cursor", 0)
    for item in queued:
        number = item["number"]
        if number <= cursor:
            continue
        projection = item["projection"]
        if projection["hook_event_name"] != "Stop" or _current_claude_stop(index, projection):
            _apply_claude_projection(root, pm_id, data, observer["batches"], projection, number)
        observer["inbox_cursor"] = number
    if observer.get("inbox_cursor", 0) > cursor:
        _save(index.with_name(CLAUDE_OBSERVER_FILE), observer)
    with _claude_ingress_lock(slot, deadline=deadline):
        inbox = _claude_inbox(slot)
        inbox["events"] = [row for row in inbox["events"] if row["number"] > observer["inbox_cursor"]]
        _save(slot / CLAUDE_INBOX, inbox)


def _apply_claude_projection(root, pm_id, data, batches, projection, number):
    name = projection["hook_event_name"]
    candidates = []
    for state in batches.values():
        if state["conflict"] or state["facts"].get("after_ingress", 0) >= number:
            continue
        target = state["facts"]["target"]
        try:
            facts, _ = _claude_active_facts(root, pm_id, state, target)
            snap, task = _claude_observation_task(root, data, target, allow_retired=True)
        except (ValueError, OSError):
            continue
        if name == "SubagentStop" and not _claude_accepts_background_observation(snap, task):
            continue
        if _claude_run(task) == facts["run"]:
            candidates.append((state, (task.get("agent_ref") or {}).get("agent_id")))
    if name == "PostToolUse":
        result = projection["tool_response"]
        matched = [state for state, agent in candidates if agent == result["agentId"]]
        if not matched:
            matched = [state for state, agent in candidates if agent is None]
        for state in matched:
            previous = state.get("launch") or state["completion"]
            if (len(matched) == 1 and previous is not None
                    and all(previous.get(key) == value for key, value in projection.items())):
                continue
            state["conflict"] = len(matched) != 1 or previous is not None
            state["inventory"] = None
            state["completion"] = state["launch"] = None
            if not state["conflict"]:
                field = "launch" if result["status"] == "async_launched" else "completion"
                state[field] = _claude_projected_event(state, projection)
    elif name == "SubagentStop":
        agent = projection["agent_id"]
        # 极短的子任务可先停止，发布凭据时仍强制核对原件实际绑定的同一 ID。
        matched = [state for state, bound in candidates if bound in (None, agent) and state["launch"]
                   and state["launch"]["tool_response"]["agentId"] == agent]
        if len(matched) == 1:
            state = matched[0]
            previous = state["completion"]
            if previous is None or previous.get("hook_event_name") == "SubagentStop":
                # 没有原生事件编号，同一子实例的另一次真实 Stop 仍要更晚的父清单。
                # 持久入口的同一条目由游标去重，避免处理中断时重复登记。
                state["completion"] = _claude_projected_event(state, projection)
                state["inventory"] = None
    else:
        for state, agent in candidates:
            previous = state["completion"]
            if (previous is not None and previous.get("after_ingress", 0) < number
                    and (agent is None or _claude_completion_agent(previous) == agent)):
                observed = projection
                if state["launch"] is not None:
                    native = previous.get("native_ref")
                    sha = native["sha256"] if native else records.digest(_claude_projected_event_bytes(previous))
                    observed = {**projection, "completion_sha256": sha,
                                "completion_sequence": previous["sequence"],
                                "completion_observed_ns": previous["observed_ns"]}
                state["inventory"] = _claude_projected_event(state, observed)


def record_claude_notification(root, pm_id, target, reference):
    """登记同一 Agent SDK 已返回的单条后台成功通知，等待此后的原生 Stop。"""
    from lib.task_closeout import (_claude_event, claude_notification_matches, closeout_host,
                                   evidence_path, relative_under)

    _, owner = closeout_host(pm_id, "claude")
    target = {**target, "record": str(dispatch.record_locator(target["record"], root=root))}
    deferred = {"status": "deferred", "reason": "claude_native_observation_unavailable"}
    with _index(root, pm_id, create=False) as (index, data), ExitStack() as locks:
        _drain_claude_inbox(root, pm_id, index, data)
        observer = _claude_observer_state(index)
        batches = observer["batches"]
        state = batches.get(_claude_batch_key(target))
        if state is None or state["conflict"] or state.get("launch") is None:
            return deferred
        facts, folder = _claude_active_facts(root, pm_id, state, target)
        snap, task = _claude_observation_task(root, data, target, allow_retired=True)
        if (_claude_run(task) != facts["run"] or not task.get("agent_ref")
                or not _claude_accepts_background_observation(snap, task)
                or relative_under(evidence_path(reference), folder) is None):
            return deferred
        launch = state["launch"]
        notice = _claude_event(reference)
        use = launch["tool_use_id"]
        if (notice.get("type") != "system" or notice.get("subtype") != "task_notification"
                or notice.get("session_id") != owner or notice.get("tool_use_id") != use):
            return deferred
        previous = state["completion"]
        if previous is not None and previous.get("native_ref") == reference:
            return {"status": "recorded", "batch_id": facts["batch_id"]}
        agent = task["agent_ref"]["agent_id"]
        uuid = notice.get("uuid")
        state["inventory"] = None
        if ((previous is not None and previous.get("hook_event_name") != "SubagentStop")
                or not isinstance(uuid, str) or not uuid.strip()
                or not claude_notification_matches(notice, launch, owner, agent)):
            state["conflict"] = True
            state["completion"] = None
            _save(index.with_name(CLAUDE_OBSERVER_FILE), observer)
            return deferred
        # 通知原字节只存于 PM 已提交的文件，私有批次仅记录独立引用及本次实际接收顺序。
        locks.enter_context(_claude_ingress_lock(index.parent, create=True,
                                                deadline=time.monotonic() + CLAUDE_OBSERVER_LOCK_SECONDS))
        state["completion"] = _claude_projected_event(state, {"native_ref": reference,
            "after_ingress": _claude_inbox(index.parent)["last"], "tool_use_id": use,
            "tool_response": {"agentId": agent, "status": "completed"}})
        _save(index.with_name(CLAUDE_OBSERVER_FILE), observer)
        return {"status": "recorded", "batch_id": facts["batch_id"]}


def _claude_projected_event_bytes(event):
    return (json.dumps(event, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


def _claude_terminal_state(index, target):
    """查凭据与最终结算都只采用已按因果顺序应用的最新证据。"""
    observer = _claude_observer_state(index)
    state = observer["batches"].get(_claude_batch_key(target))
    if (state is None or state["conflict"] or state["completion"] is None or state["inventory"] is None):
        return None
    inbox = _claude_inbox(index.parent)
    if inbox["last"] > observer.get("inbox_cursor", 0) or not _current_claude_stop(index, state["inventory"], inbox=inbox):
        return None
    return state


def claude_observation(root, pm_id, target):
    """发布单次批次的窄证据，重复查看只核对先前写下的相同字节。"""
    from lib.task_closeout import closeout_host

    closeout_host(pm_id, "claude")
    target = {**target, "record": str(dispatch.record_locator(target["record"], root=root))}
    with _index(root, pm_id, create=False) as (index, data):
        _drain_claude_inbox(root, pm_id, index, data)
        state = _claude_terminal_state(index, target)
        if state is None:
            return {"status": "deferred", "reason": "claude_native_observation_unavailable"}
        facts, folder = _claude_active_facts(root, pm_id, state, target)
        _, task = _claude_observation_task(root, data, target, allow_retired=True)
        completion, inventory = state["completion"], state["inventory"]
        if (_claude_run(task) != facts["run"]
                or (task.get("agent_ref") or {}).get("agent_id") != _claude_completion_agent(completion)):
            return {"status": "deferred", "reason": "claude_native_observation_unavailable"}
        # 持同一登记屏障复核请求独属，两个证据文件只创建在限定的槽内。
        with directory_lock(root, "project-task-pool-inventory"):
            _registered_inventory(root, exclusive_request=(target["request_id"], data["pm"]))
            references = {}
            projected = [("completion", completion), ("inventory", inventory)]
            if "native_ref" in completion:
                from lib.task_closeout import _claude_event
                references["completion"] = completion["native_ref"]
                _claude_event(references["completion"])
                projected.pop(0)
            if state["launch"] is not None:
                projected.append(("launch", state["launch"]))
            for name, event in projected:
                path = folder / f"claude-closeout-{facts['batch_id']}-{event['sequence']}-{name}.json"
                body = _claude_projected_event_bytes(event)
                try:
                    records.write_scratch_receipt(root, target["request_id"], str(path), body, handoff=SYSTEM_HANDOFF)
                except FileExistsError:
                    if records.read_record(path) != body:
                        raise TaskGraphError("Claude observation original bytes changed") from None
                references[name] = {"path": str(path), "sha256": records.digest(body)}
        details = {"pm_id": pm_id, "batch_id": facts["batch_id"],
                   "completion_observed_ns": completion["observed_ns"],
                   "inventory_observed_ns": inventory["observed_ns"], "inventory_evidence": references["inventory"]}
        if "launch" in references:
            details["launch_evidence"] = references["launch"]
        return {"status": "observed", "native_evidence": references["completion"], "claude_completion": details}


def _match_claude_batch(root, pm_id, index, target, task, receipt):
    """在原 PM 锁内只接收同一未消费批次的真实最新事件字节。"""
    from lib.task_closeout import CLAUDE_COMPLETION

    state = _claude_terminal_state(index, target)
    details = receipt.get(CLAUDE_COMPLETION, {})
    if (state is None or state["facts"]["batch_id"] != details.get("batch_id")
            or state["facts"]["run"] != _claude_run(task)):
        return None
    _claude_active_facts(root, pm_id, state, target)
    completion = state["completion"]
    evidence = [("completion", receipt["native_evidence"]), ("inventory", details["inventory_evidence"])]
    if "native_ref" in completion:
        from lib.task_closeout import _claude_event
        if completion["native_ref"] != receipt["native_evidence"]:
            return None
        _claude_event(completion["native_ref"])
        evidence.pop(0)
    if state["launch"] is not None:
        if "launch_evidence" not in details:
            return None
        evidence.append(("launch", details["launch_evidence"]))
    elif "launch_evidence" in details:
        return None
    for key, reference in evidence:
        if records.digest(_claude_projected_event_bytes(state[key])) != reference["sha256"]:
            return None
    return state


def supplement_qa_standards(root, pm_id, target, expected, proof, *, installed=None):
    """只允许当前 PM 对本池已登记的 Full 原图补录同一位失败 Reviewer 的条款。"""
    from lib.task_closeout import closeout_host
    from lib.task_graph_cli import publish_task_update

    closeout_host(pm_id, installed)
    path = dispatch.record_locator(target["record"], root=root)
    expected = dispatch._sha(expected)
    with _index(root, pm_id, create=False) as (_, data):
        registered = _required_name(data["records"], str(path))
        snap = _snapshot(root, registered, expected)
        _check_binding(data["records"][registered], snap)
        path = Path(registered)
        if not any(task["id"] == target["task_id"] and task["request_id"] == target["request_id"]
                   and task["task_type"] == "qa" for task in snap.tasks):
            raise TaskGraphError("standards supplement requires the exact registered Reviewer")
        evidence = records.decode(records.read_record(proof))
        if not isinstance(evidence, dict) or set(evidence) != {"task_pack", "handoff"}:
            raise TaskGraphError("standards supplement proof requires the original pack and FAIL handoff references")
        patch = {"supplement_qa_standards": {**evidence, "reviewer_id": target["task_id"]}}
        return publish_task_update(path, root, snap.source, records.read_record(path), expected, patch,
                                   pool_operation=True)


def closeout(root, pm_id, request_id, preservation=None, *, installed=None):
    from lib import task_closeout
    with _index(root, pm_id, create=False) as (_, data):
        return task_closeout.plan(root, pm_id, _closeout_snapshots(root, data), request_id,
                                  preservation, installed=installed)


def finish_closeout(root, pm_id, target, expected, observation, *, installed=None, handoff=SYSTEM_HANDOFF):
    """先登记精确实例的终态，再消费该请求已使用的一次性状态。"""
    result = _record_closeout(root, pm_id, target, expected, observation, installed=installed)
    if result["status"] == "deferred":
        return result
    # 原件已发布。清理是可重试的后续操作，失败也不能要求 PM 重放宿主停止或关闭。
    try:
        result["cleanup"] = _finish_temporary_state(root, pm_id, target["request_id"], installed=installed)
    except (OSError, ValueError) as exc:
        result["cleanup"] = {"status": "deferred", "reason": "temporary_state_unavailable", "error": str(exc)}
    return result


def _record_closeout(root, pm_id, target, expected, observation, *, installed):
    from lib import task_closeout
    from lib.task_graph_cli import publish_task_update

    host, _ = task_closeout.closeout_host(pm_id, installed)
    expected = dispatch._sha(expected)
    receipt = records.decode(records.read_record(observation))
    if not isinstance(receipt, dict) or not isinstance(receipt.get("preservation"), dict):
        raise TaskGraphError("closeout requires a native terminal observation and preservation receipt")
    proof = dispatch.record_locator(receipt["preservation"].get("path"), root=root, allow_storage=True)
    path = dispatch.record_locator(target["record"], root=root)
    with _index(root, pm_id, create=False, recover=True) as (index, data), ExitStack() as locks:
        path = Path(_required_name(data["records"], str(path)))
        target = {**target, "record": str(path)}
        snapshots = _closeout_snapshots(root, data)
        for snap, task in task_closeout.request_tasks(snapshots, target["request_id"]):
            if snap.descriptor["path"] != str(path) or task["id"] != target["task_id"]:
                continue
            recorded = snap.source.get(task_closeout.FIELD, {}).get(task["id"])
            if recorded is not None:
                history = task_closeout.observations(recorded)
                if task["agent_ref"]["host"] != host:
                    raise TaskGraphError("closeout requires the current native host for this exact instance")
                if receipt in history:
                    # 响应丢失后的同一观察不再写原件。清理仍从当前登记和验收重新核对。
                    return {"updated": False, "sha256": snap.descriptor["sha256"],
                            "status": receipt["outcome"], "agent_ref": task["agent_ref"], "agent_retired": True}
                if not task_closeout.can_confirm(history[-1], receipt):
                    raise TaskGraphError("closeout already carries a different terminal observation")
            break
        else:
            raise TaskGraphError("closeout target is no longer eligible at this record SHA")
        plan = task_closeout.plan(root, pm_id, snapshots, target["request_id"], proof, installed=installed)
        matching = [item for item in plan["targets"]
                    if item["record"] == str(path) and item["task_id"] == target["task_id"]]
        if not matching or matching[0]["sha256"] != expected:
            raise TaskGraphError("closeout target is no longer eligible at this record SHA")
        reference = matching[0]["agent_ref"]
        cleared = task_closeout.terminal(receipt, reference, plan["preservation"], pm_id=pm_id)
        if any(records.same_record(task_closeout.evidence_path(item), path) for item in task_closeout.native_sources(receipt)):
            raise TaskGraphError("native closeout evidence must be independent from the task original")
        reason = None
        if receipt["outcome"] == "completed":
            _drain_claude_inbox(root, pm_id, index, data)
            # 串行化入口登记和原件结算。应用后如果又有投影到达，共用复核会拒绝本次结算。
            locks.enter_context(_claude_ingress_lock(index.parent, create=True,
                                                    deadline=time.monotonic() + CLAUDE_OBSERVER_LOCK_SECONDS))
            if "batch_id" not in receipt[task_closeout.CLAUDE_COMPLETION] or _match_claude_batch(
                    root, pm_id, index, target, task, receipt) is None:
                reason = "claude_native_observation_unavailable"
            elif not cleared:
                reason = "claude_background_not_clear"
        elif not task_closeout.codex_terminal_observed(receipt, reference, pm_id=pm_id):
            reason = "native_terminal_unconfirmed"
        if reason:
            # 清理证据未获证或已过期，保留原状态及后续登记机会。
            return {"updated": False, "sha256": expected, "status": "deferred", "agent_ref": reference,
                    "cleanup": {"status": "deferred", "reason": reason}}
        body = records.read_record(path)
        patch = {"tasks": {target["task_id"]: {"set": {"agent_retired": True}}}}
        updated = publish_task_update(path, root, records.decode(body), body, expected, patch,
                                      pool_operation=True, native_closeout=(target["task_id"], receipt))
        return {**updated, "status": receipt["outcome"], "agent_ref": matching[0]["agent_ref"],
                "agent_retired": True}


def _cleanup_originals(registered):
    return [(record_storage(path), records.decode(records.read_record(path))) for path in sorted(registered)]


def cleanup_unregistered(root, request_id, *, remove_all, dry_run, keep, expected, handoff):
    """旧入口继续处理未登记资源；不能代替已登记请求的正式验收及保全。"""
    from lib import task_closeout
    from lib.hosts.handoff import validated_scratch_slot

    if remove_all and request_id is not None:
        raise TaskGraphError("cleanup-scratch accepts either --request-id or --all, not both")
    if not remove_all and request_id is None:
        raise TaskGraphError("cleanup-scratch requires --request-id <id> or --all")
    with _cleanup_inventory(root) as registered:
        if remove_all and registered or any(request_id in requests for requests in registered.values()):
            raise TaskGraphError("registered request scratch cleanup requires its exact --request-id and --pm-id")
        if not remove_all and registered:
            slot = validated_scratch_slot(request_id)
            target = handoff.cleanup_base(root, slot) / slot
            if task_closeout.keep_scratch(target, _cleanup_originals(registered), ()):
                raise TaskGraphError("scratch is referenced by a registered task original")
            require_registered_scratch_keeps(target, (), (record_storage(path) for path in registered))
        return records.cleanup_scratch(root, request_id, remove_all=remove_all, dry_run=dry_run,
                                       keep=keep, expected=expected, handoff=handoff)


def _finish_temporary_state(root, pm_id, request, *, installed):
    """收口只消费生产者登记的临时状态。请求目录中的其他文件不具有删除授权。"""
    from lib import task_closeout

    identity = task_closeout.closeout_host(pm_id, installed)
    with _index(root, pm_id, create=False, recover=True) as (index, data):
        rows = task_closeout.request_tasks(_closeout_snapshots(root, data), request)
        blocker = task_closeout.cleanup_blocker(root, rows, identity, automatic=True)
        if blocker:
            return {"status": "deferred", "reason": blocker}
        confirmed_batches = {}
        if identity[0] == "claude":
            for snap, task in rows:
                if not task.get("agent_ref"):
                    continue
                locator = {"record": snap.descriptor["path"], "request_id": request, "task_id": task["id"]}
                history = task_closeout.observations(snap.source[task_closeout.FIELD][task["id"]])
                # 后续 closed/stopped 加强终态，原已验收的完成批次仍属于这个请求。
                for receipt in history:
                    batch_id = receipt.get(task_closeout.CLAUDE_COMPLETION, {}).get("batch_id")
                    if batch_id:
                        confirmed_batches[_claude_batch_key(locator)] = (batch_id, locator, _claude_run(task))
        skipped = {"status": "skipped", "reason": "no_owned_temporary_state", "removed_files": 0}
        if not confirmed_batches:
            return skipped
        state = _claude_observer_state(index)
        batches = state["batches"]
        remaining = dict(batches)
        for key, (batch_id, locator, run) in confirmed_batches.items():
            batch = batches.get(key)
            facts = batch["facts"] if batch is not None else {}
            if facts.get("batch_id") == batch_id and facts.get("run") == run:
                _claude_active_facts(root, pm_id, batch, locator)
                del remaining[key]
        if len(remaining) == len(batches):
            return skipped
        task_closeout.verify_preservation(rows, pm_id=pm_id)
        observer = index.with_name(CLAUDE_OBSERVER_FILE)
        removed = 0
        if remaining:
            _save(observer, {**state, "batches": remaining})
        else:
            with _claude_ingress_lock(index.parent, create=True, deadline=time.monotonic() + CLAUDE_OBSERVER_LOCK_SECONDS):
                for name in (CLAUDE_INBOX, CLAUDE_STOP_FILE, CLAUDE_OBSERVER_FILE):
                    file = index.with_name(name)
                    if _private_body(file) is not None:
                        file.unlink()
                        removed += 1
                _sync_directory(observer.parent)
        return {"status": "applied", "removed_observation_batches": len(batches) - len(remaining),
                "removed_files": removed}


def cleanup_request(root, pm_id, request_id, *, dry_run, keep, expected, handoff, installed=None):
    """显式快照清理继续核对原件、归属及保全。"""
    from lib import task_closeout
    from lib.hosts.handoff import validated_scratch_slot

    identity = task_closeout.closeout_host(pm_id, installed)
    slot = validated_scratch_slot(request_id)
    target = handoff.cleanup_base(root, slot) / slot
    scope = (request_id, records.digest(pm_id.encode("utf-8")))
    with (_index(root, pm_id, create=False, recover=True) as (_, data),
          _cleanup_inventory(root, exclusive_request=scope) as registered):
        rows = task_closeout.request_tasks(_closeout_snapshots(root, data), request_id)
        blocker = task_closeout.cleanup_blocker(root, rows, identity, automatic=False)
        if blocker == "native_retirement_unrecorded":
            raise TaskGraphError("request cannot be cleaned before accepted instances are retired")
        if blocker:
            raise TaskGraphError("request cannot be cleaned: " + blocker)
        originals = _cleanup_originals(registered)
        selected = {record_storage(Path(snap.descriptor["path"])) for snap, _ in rows}
        # 用已登记定位识别其他请求，即使该原件已有槽外持久权威。
        for locator, (path, source) in zip(sorted(registered), originals, strict=True):
            requests = {task["request_id"] for task in dispatch.authoritative_tasks(source)}
            relative = task_closeout.relative_under(locator, target)
            if (relative is not None and (path not in selected or requests != {request_id})
                    or request_id in requests and path not in selected):
                raise TaskGraphError("scratch request ownership overlaps another registered original")
        kept = task_closeout.keep_scratch(target, originals, records._scratch_keep_paths(keep))
        require_registered_scratch_keeps(target, kept, (path for path, _ in originals))
        return records.cleanup_scratch(root, request_id, dry_run=dry_run, keep=kept,
                                       expected=expected, handoff=handoff)


@contextmanager
def registered_delivery(root: Path, pm_id: str, graph: dict):
    """绑定当前 PM 登记的唯一请求图。交付者只在最终发布时短暂持有同一对池锁和原件锁。"""
    request = graph.get("request_id")
    with _index(root, pm_id, create=False) as (_, data):
        matches = [(path, entry) for path, entry in data["records"].items()
                   if entry["kind"] == "graph" and entry["request"] == request]
        if not isinstance(request, str) or len(matches) != 1:
            raise TaskGraphError("delivery requires this PM's unique registered request graph")
        path, entry = matches[0]
        with records._publication_lock(record_storage(Path(path), root=root)):
            _verify_persisted_entry(root, path, entry)
            snap = _snapshot(root, path)
            _check_binding(entry, snap)
            # 对象字段顺序可以不同；JSON 类型必须相同，不能照 Python 相等规则把 true 当作 1。
            if json.dumps(snap.source, sort_keys=True) != json.dumps(graph, sort_keys=True):
                raise TaskGraphError("delivery graph differs from the current registered original")
            yield snap


def _manifest(root, snapshots, capacity):
    return {"schema_version": 1, "project_root": str(root),
            "records": [snap.descriptor for snap in snapshots], "capacity": capacity}


def check_handoff(root: Path, pm_id: str, original: Path, expected: str) -> None:
    """将本次导出的真实原件与池内冻结的领取版本对应；同字节复制品也不能借用回执。"""
    path = str(dispatch.record_locator(str(original.absolute()), root=root))
    root = dispatch._project_directory(str(root))
    with _index(root, pm_id, create=False) as (_, data):
        path = _required_name(data["records"], path)
        entry = data["records"][path]
        snap = _snapshot(root, path, expected)
        _check_binding(entry, snap)
        if not entry.get("prototype_claim") or entry["prototype_claim"] != snap.tasks[0].get("claim_basis_sha256"):
            raise TaskGraphError("prototype requires its recorded admission in this PM task pool")


def bind(root: Path, pm_id: str, receipt: dict, reference: dict, *,
         policy: DispatchPolicy = DEFAULT_DISPATCH) -> dict:
    """拿到真实宿主回执后把 ID 写回原件，允许同图无关更新及在途撤回。

    池锁串行化同一 PM 的两个绑定，先检索已登记原件中的历史身份，再走原 update
    的 CAS 和首次绑定校验。丢失回包时重试同一绑定保持幂等，不触发宿主创建。
    """
    target = dispatch.claim_target(receipt)
    validate_reference(reference)
    path = str(dispatch.record_locator(target["record"], root=root))
    with _index(root, pm_id, create=False, recover=True) as (_, data):
        _require_entry(data["records"], path)
        snapshots, errors = _read_pool(root, data["records"])
        if errors:
            raise TaskGraphError(f"binding requires every registered original: {errors}")
        selected = None
        for snap in snapshots:
            for task in snap.tasks:
                if (snap.descriptor["path"] == path and task["request_id"] == target["request_id"]
                        and task["id"] == target["task_id"]):
                    selected = task, snap.descriptor["sha256"]
                elif task.get("agent_ref") == reference:
                    raise TaskGraphError("native ID is already bound to another registered task")
        if selected is None:
            raise TaskGraphError("claim target does not identify a registered task")
        task, sha = selected
        reject_unexpected_marker(task, receipt)
        if (task.get("claim_basis_sha256") != receipt["previous_sha256"]
                or task.get("claim_prior_state") != receipt["prior_state"]):
            raise TaskGraphError("binding requires the current task's original claim receipt")
        body = records.read_record(Path(path))
        if records.digest(body) != sha:
            raise TaskGraphError("record changed before binding; inspect the existing native result")
        payload = records.decode(body)
        from lib.task_graph_cli import is_standalone_prototype, publish_task_update
        # 重试已绑定结果也须确认本池的同一领取，禁止未经准入的外来副本借幂等
        # 返回一条成功绑定的假回执。查询池时仍可如实看到外来原件已有的状态。
        if is_standalone_prototype(payload) and data["records"][path].get("prototype_claim") != receipt["previous_sha256"]:
            raise TaskGraphError("binding requires the prototype claim recorded by this PM pool")
        policy.check_binding(root, target, task, receipt, reference,
                             lambda: dispatch.execution_root(payload, task, root))
        if task.get("agent_ref") != reference:
            patch = {"tasks": {task["id"]: {"set": {"agent_ref": reference}}}}
            updated = publish_task_update(Path(path), root, payload, body, sha, patch, pool_operation=True)
            sha = dispatch._sha(updated["sha256"])
        return {"status": "bound", "target": target, "agent_ref": reference, "sha256": sha}


def agy_handoff(root: Path, pm_id: str, receipt: dict) -> dict:
    """Return a complete initial Prompt for the exact registered AGY claim."""
    from lib.hosts.antigravity_dispatch import dispatch_marker, initial_prompt, parent_id
    from lib.task_graph_cli import is_standalone_prototype

    parent = parent_id(pm_id)
    target = dispatch.claim_target(receipt)
    path = target["record"]
    with _index(root, pm_id, create=False) as (_, data):
        entry = _require_entry(data["records"], path)
        snap = _snapshot(root, path)
        _check_binding(entry, snap)
        task = _selected_task(snap, target)
        claim = task.get("antigravity_claim")
        if (task["state"] not in {"RUNNING", "QA"} or "agent_ref" in task
                or task.get("agent_retired") or not claim or claim["parent"] != parent
                or task.get("claim_basis_sha256") != receipt["previous_sha256"]
                or task.get("claim_prior_state") != receipt["prior_state"]):
            raise TaskGraphError("AGY handoff requires the current PM's unbound claim")
        if is_standalone_prototype(snap.source) and entry.get("prototype_claim") != receipt["previous_sha256"]:
            raise TaskGraphError("handoff requires the prototype claim recorded by this PM pool")
        marker = dispatch_marker(root, target, task["claim_basis_sha256"], claim)
        if receipt.get("dispatch_marker") != marker:
            raise TaskGraphError("AGY handoff requires the original dispatch marker")
        prompt = initial_prompt(root, target, marker)
        if records.digest(records.read_record(Path(path))) != snap.descriptor["sha256"]:
            raise TaskGraphError("record changed during AGY handoff")
        return {"target": target, "role": task["role"], "prompt": prompt,
                "sha256": snap.descriptor["sha256"]}


def _selected_task(snapshot: Snapshot, target: dict) -> dict:
    for task in snapshot.tasks:
        if task["id"] == target["task_id"] and task["request_id"] == target["request_id"]:
            return task
    raise TaskGraphError("target does not identify a registered task")


def complete_agy_writer(root: Path, pm_id: str, target: dict, expected: str, agent_id: str, *,
                        revision: int | None, verification_exit_code: int, source: str, evidence: str) -> dict:
    """Commit the PM's explicitly accepted Writer verification via the original update and CAS."""
    from lib.hosts.antigravity_dispatch import parent_id, validate_child_id
    from lib.task_graph_cli import export_current_task_pack, is_standalone_prototype, publish_task_update

    parent = parent_id(pm_id)
    validate_child_id(parent, agent_id)
    if verification_exit_code != 0:
        raise TaskGraphError("Writer completion requires successful verification")
    source = _text(source, "native result reference", 1024)
    evidence = _text(evidence, "accepted verification evidence", 4096)
    reference = {"host": "antigravity", "agent_id": agent_id}
    path = target["record"]
    with _index(root, pm_id, create=False, recover=True) as (_, data):
        path = _required_name(data["records"], path)
        entry = data["records"][path]
        snap = _snapshot(root, path, expected)
        _check_binding(entry, snap)
        task = _selected_task(snap, target)
        if (task["task_type"] != "writer" or task["state"] != "RUNNING" or task.get("agent_retired")
                or task.get("withdrawal") or task.get("agent_ref") != reference
                or task.get("antigravity_claim", {}).get("parent") != parent):
            raise TaskGraphError("completion requires this PM's current running native-bound Writer")
        if task.get("task_revision") != revision or (revision is not None and not task.get("revision_ack")):
            raise TaskGraphError("completion requires the current acknowledged task revision")
        if (is_standalone_prototype(snap.source)
                and entry.get("prototype_claim") != task.get("claim_basis_sha256")):
            raise TaskGraphError("completion requires the prototype claim recorded by this PM pool")
        export_current_task_pack(snap.source, task["id"], root=root)
        if task.get("solution_decisions") and not solutions.filter_ready(Path(path), [task], [task["id"]]):
            raise TaskGraphError("completion requires current shared solution approvals")
        operation = {"set": {"state": "BUILD_VERIFIED"},
                     "append": {"acceptance_evidence": [f"{evidence} | Native result: {source}"]}}
        if revision is not None:
            operation["revision_result"] = {"revision": revision, "agent_ref": reference, "source": source}
        body = records.read_record(Path(path))
        updated = publish_task_update(Path(path), root, snap.source, body, expected,
                                      {"tasks": {task["id"]: operation}}, pool_operation=True)
        current = _snapshot(root, path, updated["sha256"])
        _check_binding(entry, current)
        task = _selected_task(current, target)
        if not updated["updated"] or task["state"] != "BUILD_VERIFIED" or active(task) or task.get("agent_ref") != reference:
            raise TaskGraphError("could not read back Writer completion; inspect the registered original")
        return {"status": "completed", "target": target, "sha256": current.descriptor["sha256"],
                "agent_ref": reference, "state": task["state"], "active": False}


def view(root: Path, pm_id: str, *, path: str | None, query: str | None, capacity: dict | None) -> dict:
    with _index(root, pm_id, create=False) as (_, data):
        entries = data["records"]
        if path:
            path = _required_name(entries, path)
        # 带容量时即使筛了单条也对完整池计算。筛选只影响返回的任务行，不能从
        # 资源占用中漏掉另一个原图或同一请求的其他成员。
        snapshots, errors = _read_pool(root, entries, selected=path if capacity is None else None)
        words = query.casefold().split() if query else []
        rows = []
        for snap in snapshots:
            location = snap.descriptor["path"]
            if path and location != path:
                continue
            title = entries[location]["title"]
            for task in snap.tasks:
                fields = [title or "", task.get("goal", ""), task["request_id"], task["id"], task["agent_alias"]]
                if not all(word in " ".join(fields).casefold() for word in words):
                    continue
                row = {"record": location, "request_id": task["request_id"], "task_id": task["id"],
                       "title": title, "goal": task.get("goal"), "agent_alias": task["agent_alias"],
                       "sha256": snap.descriptor["sha256"], "state": task["state"], "active": active(task)}
                if entries[location].get("durable"):
                    row["storage_path"] = str(record_storage(Path(location), root=root))
                row.update({k: task[k] for k in ("agent_ref", "task_revision", "agent_retired") if k in task})
                if "task_revision" in task:
                    # 自然语言进度应区分“已登记修改”和“原实例已确认新版本”。
                    # 仅返回本次校验过的原件事实，索引不保存送达正文或回报副本。
                    row["revision_acknowledged"] = "revision_ack" in task
                    row["revision_result_recorded"] = "revision_result" in task
                rows.append(row)
        result = {"schema_version": 1, "tasks": rows, "errors": errors, "registered_records": len(entries)}
        if capacity is not None:
            if errors:
                result["admission"] = None
            elif snapshots:
                result["admission"] = dispatch.admission("view", _manifest(root, snapshots, capacity))
            else:
                result["admission"] = dispatch.select_candidates((), capacity)
        return result


def _matches_claim(root: Path, pm_id: str, task: dict, receipt: dict) -> bool:
    if (not active(task) or task.get("agent_ref") or task.get("agent_retired")
            or task.get("claim_basis_sha256") != receipt["previous_sha256"]
            or task.get("claim_prior_state") != receipt["prior_state"]):
        return False
    reject_unexpected_marker(task, receipt)
    claim = task.get("antigravity_claim")
    if claim is not None:
        from lib.hosts.antigravity_dispatch import dispatch_marker

        return ("antigravity:" + claim["parent"] == pm_id
                and receipt.get("dispatch_marker") == dispatch_marker(root, receipt["target"],
                                                                       receipt["previous_sha256"], claim))
    return True


def recover(root: Path, pm_id: str, receipt: dict | None = None) -> dict:
    """显式迁移已有登记，返回现有查询的完整诊断，不会领取或启动宿主任务。"""
    with _index(root, pm_id, create=False, recover=True) as (file, data):
        snapshots, errors = _read_pool(root, data["records"])
        if receipt is not None and not errors:
            target = dispatch.claim_target(receipt)
            entry = _require_entry(data["records"], target["record"])
            snap = next(snap for snap in snapshots if snap.descriptor["path"] == target["record"])
            task = _selected_task(snap, target)
            if not _matches_claim(root, pm_id, task, receipt):
                raise TaskGraphError("legacy receipt does not match the current unbound claim")
            claims = entry.setdefault("claims", {})
            previous = claims.get(task["id"])
            if previous is not None and previous != receipt:
                raise TaskGraphError("legacy receipt conflicts with the preserved original claim")
            if previous is None:
                claims[task["id"]] = receipt
                _save(file, data)
        status = "blocked" if errors else "recovered" if file.is_file() else "absent"
        return {"status": status, "registered_records": len(data["records"]), "errors": errors}


def claim_receipt(root: Path, pm_id: str, target: dict) -> dict:
    """重取当前未绑定领取的原回执；磁盘准备项必须与已发布任务的领取身份吻合。"""
    path = target["record"]
    with _index(root, pm_id, create=False) as (_, data):
        path = _required_name(data["records"], path)
        target = {**target, "record": path}
        entry = data["records"][path]
        _verify_persisted_entry(root, path, entry)
        snap = _snapshot(root, path)
        _check_binding(entry, snap)
        task = _selected_task(snap, target)
        receipt = entry.get("claims", {}).get(target["task_id"])
        if (receipt is None or dispatch.claim_target(receipt) != target
                or not _matches_claim(root, pm_id, task, receipt)):
            raise TaskGraphError("current unbound claim has no recoverable original receipt")
        return receipt


def operate(root: Path, pm_id: str, command: str, capacity: dict, *, target: dict | None = None,
            expected: str | None = None, receipt: dict | None = None, outcome: str | None = None,
            policy: DispatchPolicy = DEFAULT_DISPATCH) -> dict:
    if command == "claim":
        policy.check_pool_claim()
    with _index(root, pm_id, create=False, recover=True) as (file, data):
        entries = data["records"]
        if not entries:
            raise TaskGraphError("no registered records in this project and PM pool")
        if target:
            target = {**target, "record": _required_name(entries, target["record"])}
        snapshots, errors = _read_pool(root, entries)
        if errors:
            raise TaskGraphError(f"pool admission requires every registered original: {errors}")
        if target:
            actual = next(snap.descriptor["sha256"] for snap in snapshots if snap.descriptor["path"] == target["record"])
            if dispatch._sha(expected) != actual:
                raise TaskGraphError("target fingerprint changed; review the new record before another claim")
        # 池锁阻止并发登记/归档改变清单，准入锁内再次加载每项刚读到的 SHA，
        # 并用原 update CAS 发布唯一目标。未知或冲突不自动刷新用户指令后重试。
        def freeze_prototype(path, previous_sha):
            # 在全池仲裁通过后、原件 CAS 之前冻结领取基线。先存定位依据，后发
            # RUNNING：中途失败的原件仍待派，单有这条摘要不能导出、绑定或释放名额。
            # 一旦原件已发布，恢复时则能同时核对同一 PM、同一路径与相同基线。
            entries[path]["prototype_claim"] = previous_sha
            _save(file, data)

        def prepare_claim(prepared):
            selected = prepared["target"]
            entries[selected["record"]].setdefault("claims", {})[selected["task_id"]] = prepared
            _save(file, data)

        return dispatch.admission(command, _manifest(root, snapshots, capacity), target, receipt, outcome,
                                  freeze_prototype=freeze_prototype, prepare_claim=prepare_claim, policy=policy)
