"""定位和保全登记原件，按实际字节与物理身份核对任务快照。"""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
import unicodedata

from lib.harness.dispatch import admission_cli as dispatch
from lib.harness.task_graph import records
from lib.harness.dispatch.pool_storage import (
    node_identity, read_private_bytes, save_json, state_directory, state_home, store_bytes, sync_directory,
)
from lib.hosts.dispatch_contract import NATIVE_CREATION_HOSTS
from lib.hosts.factory import packaged_host
from lib.hosts.handoff import SCRATCH_ROOT_NAME, SCRATCH_SLOT_RE, project_scratch_base, project_scratch_name
from lib.runtime.platform_fs import directory_lock
from lib.runtime.safe_text import open_file
from lib.harness.task_graph.model import TaskGraphError, exclusive_paths
from lib.harness.dispatch.continuation import active


BUILD_VERIFICATION_PREFIX = "Build verification receipt: "


def _managed_locator(root: Path, path: Path, *, ancestor: bool = False) -> bool:
    agy = root / ".awf/agy-requests"
    if path.is_relative_to(agy):
        rest = path.relative_to(agy).parts
        return ancestor or len(rest) >= 2 and SCRATCH_SLOT_RE.fullmatch(rest[0]) is not None
    project_slot = project_scratch_name(root)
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


def is_temporary_original(root: Path, path: Path, *, ancestor: bool = False) -> bool:
    """核对登记时的受管路径，即使当前 TMPDIR 已变更。"""
    return _managed_locator(root, path, ancestor=ancestor) or (
        _scratch_spelling(path) and _managed_locator(root, _physical_scratch_name(path), ancestor=ancestor))


def _in_temporary_location(path: Path, process_temp: Path) -> bool:
    from lib.harness.settlement.closeout import relative_under

    # Python 只选一个可写目录。其他显式配置和 POSIX 默认目录仍是临时位置。
    candidates = [process_temp, Path("/tmp"), Path("/var/tmp"), Path("/usr/tmp")]
    for key in ("TMPDIR", "TEMP", "TMP"):
        if value := os.environ.get(key):
            candidate = Path(os.path.abspath(value))
            try:
                if candidate != candidate.parent and candidate.is_dir():
                    candidates.append(candidate)
            except OSError:
                # 无法访问的候选不影响 tempfile 已选定的实际目录。
                continue
    if any(relative_under(path, candidate) is not None for candidate in dict.fromkeys(candidates)):
        return True
    if sys.platform == "darwin":
        # macOS 账户临时目录是 /private/var/folders/<分区>/<账户>/T。宿主覆盖
        # TMPDIR 后，该位置仍会被系统回收。只检查原件的祖先，避免枚举账户目录，
        # 并按目录身份处理 /var 别名和不区分大小写的卷。
        folders = Path("/private/var/folders")
        relative = relative_under(path, folders)
        if relative is not None and len(relative.parts) >= 4:
            account_temp = folders.joinpath(*relative.parts[:2], "T")
            return relative_under(path, account_temp) is not None
    return False


def require_registration_source(root: Path, path: Path) -> None:
    """新登记或新增任务成员使用项目原件、非临时原件或受管 scratch 原件。"""
    from lib.harness.settlement.closeout import relative_under

    # 合成项目也可以位于系统临时根。先按目录节点核对显式项目归属，
    # 再用同样的物理比对识别 /tmp 到 /private/tmp 等系统路径别名。
    if relative_under(path, root) is not None:
        return
    base = project_scratch_base(root)
    if not _in_temporary_location(path, base.parent.parent):
        return
    if record_storage(path, root=root) != path:
        return
    # 新原件必须位于当前项目 scratch 的直接请求槽。只模仿槽名称的外部目录
    # 不获得新登记资格，已保全的当前原件仍可通过原登记定位使用。
    physical = _physical_scratch_name(path)
    relative = relative_under(physical, base)
    if (relative is not None and len(relative.parts) >= 2 and SCRATCH_SLOT_RE.fullmatch(relative.parts[0])
            and _managed_locator(root, physical)):
        return
    raise TaskGraphError(f"temporary task original is outside managed scratch: {path}. "
                         f"Use task_graph_cli.py scratch --request-id <id> to obtain a request slot under {base}")


@dataclass(frozen=True)
class _OriginalGroup:
    # 系统 scratch 记录生成的项目摘要，项目内 AGY scratch 记录项目目录。
    project: str | Path
    request: str

    def bucket(self) -> Path:
        base = state_home() / "originals"
        if isinstance(self.project, Path):
            project = dispatch._absolute(str(self.project), directory=True)
            device, inode = node_identity(project)
            return base / "antigravity" / f"{device:x}-{inode:x}" / self.request
        return base / self.project / self.request


def _original_groups(path: Path, *, owner: Path | None = None) -> tuple[_OriginalGroup, ...]:
    # 发布只选择保全项目自己的管理目录。无项目参数的读取由登记元数据
    # 核实归属，可能使用内层子项目桶，也可能使用父项目的外层桶。
    parts = tuple(part.casefold() for part in path.parts)
    owner_slot = project_scratch_name(owner).casefold() if owner is not None else None
    groups = []
    for position, part in enumerate(parts[:-2]):
        following = parts[position + 2]
        request = following if SCRATCH_SLOT_RE.fullmatch(following) else "shared"
        if part == SCRATCH_ROOT_NAME:
            match = re.search(r"-([0-9a-f]{12})\Z", parts[position + 1])
            if match is not None and (owner_slot is None or parts[position + 1] == owner_slot):
                groups.append(_OriginalGroup(match[1], request))
        elif part == ".awf" and parts[position + 1] == "agy-requests":
            project = Path(*path.parts[:position])
            if owner is None or project == owner:
                groups.append(_OriginalGroup(project, request))
    return tuple(dict.fromkeys(reversed(groups)))


def _available_buckets(groups):
    # 父项目的证据可能包含已清除的 AGY 目录名。只跳过缺失的定位候选，
    # 仍传播权限、链接及私有状态损坏错误；保全项目的实际身份另由绑定校验。
    for group in groups:
        try:
            bucket = group.bucket()
        except FileNotFoundError:
            continue
        yield bucket


def _original_slot(bucket: Path, path: Path) -> Path:
    return bucket / records.digest(str(path).encode("utf-8"))


def _original_metadata(slot: Path) -> dict | None:
    try:
        with state_directory(slot, create=False) as descriptor:
            body = read_private_bytes(slot / "binding.json")
            if body is None:
                raise TaskGraphError(f"missing durable original binding: {slot}")
            binding = records.decode(body)
            dispatch._object(binding, {"source", "physical_source", "source_parent", "source_sha256",
                                       "project", "project_node", "slot_node"}, "durable original binding")
            if not isinstance(binding["source"], str) or not isinstance(binding["physical_source"], str):
                raise TaskGraphError(f"invalid durable original locator: {slot}")
            source = Path(binding["source"])
            if (not source.is_absolute() or str(source) != binding["source"] or ".." in source.parts
                    or _original_slot(slot.parent, source) != slot
                    or binding["slot_node"] != node_identity(slot)
                    or node_identity(descriptor) != binding["slot_node"]):
                raise TaskGraphError(f"durable original source or slot identity changed: {slot}")
            return binding
    except FileNotFoundError:
        # 尚未发布的槽没有持久原件，槽打开后的丢失必须报错。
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


def _same_alias_group(group: _OriginalGroup, other: dict) -> bool:
    # 先只读持久元数据判别归属，再触碰候选原路径。
    # AGY 使用登记时的物理项目节点，保留同一项目不同大小写拼写的别名。
    logical = _original_groups(Path(other["source"]))
    if logical and logical[0] == group:
        return True
    physical = _original_groups(Path(other["physical_source"]))
    if not physical or physical[0].request != group.request:
        return False
    candidate = physical[0]
    if candidate == group:
        return True
    if isinstance(candidate.project, Path) and isinstance(group.project, Path):
        try:
            if str(candidate.project) == other["project"]:
                return other["project_node"] == node_identity(group.project)
            return dispatch.physical_name(group.project, directory=True) == candidate.project
        except FileNotFoundError:
            # 内层目录已消失时，只将可能的同拼写别名交给后续缺失别名检查。
            return (unicodedata.normalize("NFD", str(candidate.project)).casefold()
                    == unicodedata.normalize("NFD", str(group.project)).casefold())
    return False


def _binding_in_bucket(path: Path, bucket: Path, group: _OriginalGroup) -> tuple[Path, dict] | None:
    slot = _original_slot(bucket, path)
    binding = _original_metadata(slot)
    if binding is None:
        try:
            with state_directory(slot.parent, create=False) as directory:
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
            if not _same_alias_group(group, other):
                continue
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
    return slot, binding


def _original_binding(path: Path, *, root: Path | None = None) -> tuple[Path, dict] | None:
    """用已登记原拼写或仍可核实的同节点别名定位唯一持久原件。"""
    groups = _original_groups(path)
    if not groups:
        return None
    match = None
    for bucket in dict.fromkeys(_available_buckets(groups)):
        found = _binding_in_bucket(path, bucket, groups[0])
        if found is not None:
            if match is not None:
                raise TaskGraphError(f"multiple durable authorities for one physical original: {path}")
            match = found
    if match is None:
        return None
    slot, binding = match
    source = Path(binding["source"])
    # 嵌套项目中外层临时目录只能存放外层项目自己的原件。目录节点相同
    # 不能证明旧桶仍有权交付内层项目的任务，必须与源项目的发布位置相同。
    project = dispatch._project_directory(binding["project"])
    physical = Path(binding["physical_source"])
    owned = _original_groups(physical, owner=project)
    if not owned or slot.parent != owned[0].bucket():
        raise TaskGraphError(f"durable original source or slot identity changed: {slot}")
    if ((root is not None and project != root) or binding["project_node"] != node_identity(project)
            or not physical.is_absolute() or str(physical) != binding["physical_source"]
            or ".." in physical.parts or not _managed_locator(project, physical, ancestor=True)):
        raise TaskGraphError(f"durable original project or directory identity changed: {path}")
    sha = binding["source_sha256"]
    if sha is not None:
        dispatch._sha(sha)
    if _source_node(source) is not None and (
            node_identity(source.parent) != binding["source_parent"] or _file_sha256(source) != sha):
        raise TaskGraphError(f"scratch original conflicts with the durable authority: {path}")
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


def preserve_original(root: Path, path: Path, expected: str, *, initial: bytes | None = None,
                      lock_deadline: float | None = None) -> None:
    """持协作锁安装唯一权威。新共享方案标记没有旧文件，其他输入必须匹配实际旧 SHA。

    lock_deadline 是单调时钟的绝对截止时间，仅限制等待桶锁，超时抛出 DirectoryLockBusy。
    默认阻塞等待，取得锁后始终完成原件校验和发布流程。
    """
    physical = _physical_scratch_name(path)
    groups = _original_groups(physical, owner=root)
    if not groups:
        raise TaskGraphError(f"original is outside the managed scratch scope: {path}")
    target = _original_slot(groups[0].bucket(), path)
    # 发布新槽时按重名候选目录串行化。来自两份任务的证据别名也复用同一份原件。
    with (state_directory(target.parent, create=True) as directory,
          directory_lock(target.parent, "durable-original", blocking=True, deadline=lock_deadline)):
        stored = record_storage(path, root=root)
        if stored != path:
            if _file_sha256(stored) != expected:
                raise TaskGraphError(f"durable original changed before recovery: {path}")
            return
        if physical != _physical_scratch_name(path) or not _managed_locator(root, physical, ancestor=True):
            raise TaskGraphError(f"original is outside the managed scratch scope: {path}")
        source_node = _source_node(path)
        source_parent = None
        if source_node is not None:
            source_info = path.lstat()
            parent_info = path.parent.lstat()
            if source_info.st_uid != os.getuid() or parent_info.st_uid != os.getuid() or parent_info.st_mode & 0o022:
                raise TaskGraphError(f"original identity or owner changed before durable recovery: {path}")
            source_parent = node_identity(path.parent)
        # 请求桶内只允许已发布的 64 位槽。项目桶位于扫描范围外，且保证临时原件
        # 与目标同一项目授权范围，发布时仍使用上面锁定的请求目录描述符。
        staging = target.parent.parent
        with state_directory(staging, create=False):
            with tempfile.TemporaryDirectory(prefix="original-", dir=staging) as stage:
                staged = Path(stage)
                record = staged / "record"
                if source_node is None:
                    if initial is None:
                        raise TaskGraphError(f"missing original during durable recovery: {path}")
                    store_bytes(record, initial)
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
                        (node_identity(path.parent) != source_parent or _file_sha256(path) != expected)):
                    raise TaskGraphError(f"original identity or bytes changed during durable recovery: {path}")
                save_json(staged / "binding.json", {"source": str(path), "physical_source": str(physical),
                                                 "source_parent": source_parent,
                                                 "source_sha256": expected if source_node is not None else None,
                                                 "project": str(root), "project_node": node_identity(root),
                                                 "slot_node": node_identity(staged)})
                sync_directory(staged)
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
    from lib.harness.settlement.result import SETTLEMENT_PREFIX

    yields = [receipt for receipt in payload.get("native_closeout", {}).values()]
    for task in [payload["task"]] if "task" in payload else payload.get("tasks", []):
        yields.extend(task[field] for field in ("request_receipt", "foundation_receipt", "qa_failure_receipt") if field in task)
        yields.extend(task.get("qa_batch_receipts", ()))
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
    from lib.harness.settlement.closeout import evidence_path

    previous = _record_receipt_sources(before) if before is not None else set()
    for name, sha in _record_receipt_sources(after) - previous:
        path = evidence_path({"path": name, "sha256": sha})
        if not is_temporary_original(root, path):
            continue
        if records.same_record(path, original):
            raise TaskGraphError("recovery receipt must be independent from the original task record")
        preserve_original(root, path, sha)


def record_directories(root, originals):
    # 项目根的 inode 已作为登记屏障；原件位于项目根时不能再次取得同一把锁。
    directories = {record_storage(path, root=root).parent for path in originals}
    return {directory for directory in directories if not directory.samefile(root)}


@dataclass
class Snapshot:
    binding: dict
    descriptor: dict
    tasks: list[dict]
    approved_gates: set[str]
    external_occupancy: bool
    size: int
    source: dict
    historical_catalog: dict | None = None


def snapshot(root: Path, path: str, expected: str | None = None, *, validate_ready=True,
             validate_snapshot=None) -> Snapshot:
    """从原件提取本次查询用快照。正规 CAS 会替换文件 inode，不能把它当稳定业务 ID。

    绑定原记录所在目录节点、图/包与请求、原任务成员身份及物理执行根。状态、合同正文、
    证据等只属于本次快照；即便有旧标题可显示，也不能用索引补齐缺失记录的执行事实。
    历史 QA 的池锁内读取可提供校验器，以解码的原件和逻辑定位为参数，校验失败时抛出异常。
    """
    file = dispatch.record_locator(path, root=root)
    stored = record_storage(file, root=root)
    body = records.read_record(file, root=root)
    sha = records.digest(body)
    if expected is not None and sha != dispatch._sha(expected):
        raise TaskGraphError("record fingerprint changed; inspect the current task before issuing another command")
    payload = records.decode(body)
    tasks = dispatch.authoritative_tasks(payload)
    if not tasks:
        raise TaskGraphError("execution pool requires a record with executable tasks")
    # 原 ready 包含完整结构校验，并额外校验图容量和活动资源字段。不能以准入
    # 为跨记录分配临时替换的 capacity 掩盖损坏原图；当前候选仍只由原准入决定。
    if validate_snapshot is not None:
        validate_snapshot(payload, file)
        if record_storage(file, root=root) != stored or records.read_record(file, root=root) != body:
            raise TaskGraphError("record changed during historical validation")
    elif validate_ready:
        dispatch._query(payload, root, "ready", record_path=file)
    else:
        dispatch._query(payload, root, "validate")
    host = packaged_host()
    members, roots = {}, {}
    for task in tasks:
        # 显式原件可能仍挂在另一端执行。分池后不能查对端账本，在首次建槽前从
        # 已按 CAS 核验的原件检查领取与绑定。未绑定的领取和正在审查的 QA 也占用，
        # 已结束的历史记录则仍可按原合同核验，不能据此推断当前执行归属。
        if host in NATIVE_CREATION_HOSTS and active(task) and (
                "antigravity_claim" in task or task.get("native_creation_host", host) != host
                or "agent_ref" in task and task["agent_ref"]["host"] != host):
            raise TaskGraphError("active task belongs to another native host; "
                                 "registration requires the PM identity of the current native host and its own task")
        if (task["role"] == "default" and task.get("native_creation_host") != "codex"
                and (task["state"] in ("RUNNING", "STOP_REQUESTED") or "agent_ref" in task)):
            raise TaskGraphError("active or bound Codex default requires its verified Codex claim")
        execution = dispatch.execution_root(payload, task, root)
        roots[task["id"]] = str(execution)
        members[task["id"]] = {
            "request": task["request_id"], "role": task["role"], "alias": task["agent_alias"],
            "module": task["module"], "type": task["task_type"], "level": task["workflow_level"],
            "root": str(execution), "node": node_identity(execution),
            **({"qa_batch_parent": task["qa_batch_parent"]} if "qa_batch_parent" in task else {}),
        }
    binding = {"parent_node": (_original_binding(file, root=root)[1]["source_parent"]
                               if stored != file else node_identity(file.parent)),
               "kind": "light" if "task" in payload else "graph",
               "request": payload.get("request_id"), "members": members}
    return Snapshot(binding, {"path": path, "sha256": sha, "execution_roots": roots}, tasks,
                    set(payload.get("approved_gates", [])),
                    bool(payload.get("active_paths") or payload.get("active_semantic_locks")), len(body), payload)


def check_binding(entry: dict, snap: Snapshot, *, extend: bool = False) -> None:
    if any(entry[field] != snap.binding[field] for field in ("parent_node", "kind", "request")):
        raise TaskGraphError("registered record identity changed; restore the original record")
    old, current = entry["members"], snap.binding["members"]
    if any(current.get(key) != member for key, member in old.items()):
        raise TaskGraphError("registered task identity or execution root changed; restore the original binding")
    if not extend and old.keys() != current.keys():
        raise TaskGraphError("new task members require explicit register with the reviewed record SHA")


def occupancy_footprint(snap: Snapshot, *, settled: bool = False) -> dict:
    """只保存已核实登记的冲突边界，不复制或推测当前状态。

    新成员必须显式登记，池领取时再次冻结当前合同。原件存在未经过正式领取
    的活动任务时不能证明占用上界，坏原件只保留阻断而不授予候选资格。
    """
    return {
        "sha256": snap.descriptor["sha256"],
        "members": {task["id"]: {"paths": task.get("owned_paths", []), "locks": task.get("semantic_locks", [])}
                    for task in snap.tasks},
        "external_paths": sorted(set(snap.source.get("active_paths", ())) -
                                 {path for task in snap.tasks if active(task) for path in exclusive_paths(task)}),
        "external_locks": sorted(set(snap.source.get("active_semantic_locks", ())) -
                                 {lock for task in snap.tasks if active(task) for lock in task.get("semantic_locks", [])}),
        "settled": settled,
        "bounded": all(not active(task) or "claim_basis_sha256" in task for task in snap.tasks),
    }


def occupancy_rows(path, entry, snap=None):
    """只从已校验原件投影状态、实例身份；坏原件仅可展示原有登记边界。"""
    footprint = entry["footprint"]
    if snap is None:
        return [
            {"request_id": member["request"], "task_id": identifier, "role": member["role"],
             "task_type": member["type"], "execution_root": member["root"],
             "owned_paths": footprint["members"][identifier]["paths"],
             "semantic_locks": footprint["members"][identifier]["locks"]}
            for identifier, member in sorted(entry["members"].items())
        ]
    return [
        {"request_id": task["request_id"], "task_id": task["id"], "role": task["role"],
         "task_type": task["task_type"], "state": task["state"], "active": active(task),
         "owned_paths": task.get("owned_paths", []), "semantic_locks": task.get("semantic_locks", []),
         "execution_root": snap.descriptor["execution_roots"][task["id"]],
         **{key: task[key] for key in ("agent_ref", "task_revision", "agent_retired") if key in task}}
        for task in snap.tasks
    ]


def verify_persisted_entry(root: Path, path: str, entry: dict) -> None:
    original = Path(path)
    if entry.get("durable") is True:
        if record_storage(original, root=root) == original:
            raise TaskGraphError(f"missing durable registered original binding: {path}")
        return
    # 非受管临时路径既不能通过旧索引授权，也不能借新建同名文件重新取得占用。
    if is_temporary_original(root, original):
        raise TaskGraphError(f"missing durable registered original binding: {path}")
    require_registration_source(root, original)


def read_snapshots(root: Path, entries: dict, *, selected: str | None = None,
                   validate_ready=True, recovery=None) -> tuple[list[Snapshot], list[dict]]:
    snapshots, errors = [], []
    total = 0
    for path, entry in entries.items():
        if selected is not None and selected != path:
            continue
        try:
            verify_persisted_entry(root, path, entry)
            try:
                snap = snapshot(root, path, validate_ready=validate_ready)
            except ValueError as exc:
                # 只有恢复视图持有原 PM 的历史读取上下文。其他读取者、在办图或
                # 其他类型的校验失败全部保留原错误，不能把旧规则带进派发或结算。
                if recovery is None or "builtin standards fingerprint is stale" not in str(exc):
                    raise
                from lib.harness.qa.acceptance_snapshot import retired_catalog
                def validate_original(source, original):
                    nonlocal catalog
                    catalog = retired_catalog(root, *recovery, entry, source, original)

                catalog = None
                try:
                    snap = snapshot(root, path, validate_snapshot=validate_original)
                except (ValueError, OSError, AttributeError, TypeError, KeyError, StopIteration):
                    raise exc
                snap.historical_catalog = catalog
            check_binding(entry, snap)
            total += snap.size
            if total > 16 * 1024 * 1024:
                raise TaskGraphError("aggregate record bodies exceed 16MiB")
            snapshots.append(snap)
        except (ValueError, OSError) as exc:
            # 查询保留其它可读项以及坏记录的原定位。未知资源占用不能算空闲，
            # 领取入口会检查完整 errors，绝不按仅成功读取的子集申请原生资源。
            errors.append({"record": path, "title": entry["title"], "error": str(exc)})
    return snapshots, errors


def snapshots_current(root: Path, entries: dict, snapshots: list[Snapshot], *, deadline: float) -> bool:
    """持共享 PM 锁的读者在同一发布边界复核授权所依据的全部原件。"""
    # 通用 update 只持原件发布目录的排他锁。按发布者的物理节点顺序共享加锁，
    # 包含原件直接位于项目根的情形，且同目录多条登记只锁一次。
    directories = {}
    for snap in snapshots:
        parent = record_storage(Path(snap.descriptor["path"]), root=root).parent
        directories[tuple(node_identity(parent))] = parent
    with ExitStack() as locks:
        for node, directory in sorted(directories.items()):
            fd = locks.enter_context(directory_lock(directory, shared=True, deadline=deadline))
            if tuple(node_identity(fd)) != node:
                return False
        for snap in snapshots:
            name = snap.descriptor["path"]
            verify_persisted_entry(root, name, entries[name])
            original = Path(name)
            stored = record_storage(original, root=root)
            if (tuple(node_identity(stored.parent)) not in directories
                    or records.digest(records.read_record(original, root=root)) != snap.descriptor["sha256"]):
                return False
        return True
