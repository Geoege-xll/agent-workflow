"""显式原记录的跨请求准入入口；不扫描会话、不创建 Agent、不维护持久资源表。

v1 输入：schema_version=1、project_root、records、capacity。records 每项严格包含
path、sha256、execution_roots（精确 task-id→实际绝对执行根）。Full 必须提供权威图，
Light 提供原单包。view 零写；claim/release 仅在项目 scratch 的短协作锁内读写原记录。
RUNNING 表示已领取；受管宿主通过原 PM 任务池校验创建证据并绑定 agent_ref。
没有原生幂等键时本入口不承诺 exactly-once。未知结果必须核实，不能自动重试或释放。
单一 PM 必须显式提供完整活动记录并刷新原生容量；共用互斥锁不能发现另一个 PM
省略的记录，不能据此宣称跨 PM/跨会话全局调度。Git common-dir 只作锁域身份，
锁目录始终分配在既有系统 scratch，不向 .git 写入新状态。
"""

from __future__ import annotations

import argparse
import copy
from collections import Counter
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from typing import Any
import unicodedata

from lib.harness.task_graph import records
from lib.harness.dispatch.continuation import active
from lib.harness.dispatch import admission as admission_rules
from lib.harness.qa.foundation import project_qa_read_only
from lib.hosts.dispatch_contract import DEFAULT_DISPATCH, DispatchPolicy, codex_ack_required
from lib.runtime.task_sources import PLUGIN_ENV, PROJECT_ENV, project_root, validate_task_source
from lib.harness.task_graph.request_scope import check_record_scopes, request_scopes
from lib.harness.task_graph import shared_solution_records
from lib.harness.task_graph.model import TaskGraphError


_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


def _object(value: Any, fields: set[str], label: str) -> dict:
    if not isinstance(value, dict) or set(value) != fields:
        raise TaskGraphError(f"{label} requires exactly {', '.join(sorted(fields))}")
    return value


def _same_directory(left: Path, right: Path) -> bool:
    """现有目录按原生节点身份比较，不能依赖路径的词法大小写折叠。

    根已由 _absolute 核实存在并拒绝链接；再次 no-follow 取得实际身份，既允许
    同目录的名称别名，也不会把敏感父目录内仅大小写不同的两个目录判作同根。
    """
    first, second = left.lstat(), right.lstat()
    if not first.st_ino or not second.st_ino:
        raise TaskGraphError("filesystem did not provide a reliable directory identity")
    return (stat.S_ISDIR(first.st_mode) and stat.S_ISDIR(second.st_mode)
            and not (getattr(first, "st_file_attributes", 0) & 0x400)
            and not (getattr(second, "st_file_attributes", 0) & 0x400)
            and (first.st_dev, first.st_ino) == (second.st_dev, second.st_ino))


def _absolute(value: Any, *, directory: bool = False) -> Path:
    """显式物理身份不能借软链或 .. 把新执行根伪装成原根。"""
    if not isinstance(value, str) or not value or "\x00" in value:
        raise TaskGraphError("path must be a canonical absolute path")
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        raise TaskGraphError("path must be a canonical existing absolute path")
    # resolve 与路径相等都不能作为链接或物理身份的证明，逐级检查真实节点。
    # 或物理身份的证明。逐级拒绝链接/重解析点，再核对真实节点，避免敏感目录
    # 内的不同大小写根因词法相等而绕过绑定；同一真实目录的名称别名仍可使用。
    for component in (path, *path.parents):
        info = component.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise TaskGraphError("path must not traverse symlinks or reparse points")
    if not path.samefile(path.resolve(strict=True)):
        raise TaskGraphError("path physical identity changed during resolution")
    if directory and not path.is_dir():
        raise TaskGraphError("root must be an existing directory")
    return path


def record_locator(value: Any, *, root: Path | None = None, allow_storage: bool = False) -> Path:
    """定位回执使用的原名称，同时核验当前权威物理文件。"""
    if not isinstance(value, str) or not value or "\x00" in value:
        raise TaskGraphError("record must have a canonical absolute path")
    logical = Path(value)
    if not logical.is_absolute() or str(logical) != value or ".." in logical.parts:
        raise TaskGraphError("record must have a canonical absolute path")
    if not allow_storage:
        from lib.harness.dispatch.task_pool import is_storage_path

        if is_storage_path(logical):
            raise TaskGraphError("use the original registered record locator, not its storage path")
    _absolute(str(records.record_path(logical, root=root)))
    return logical


def physical_name(path: Path, *, directory: bool = False) -> Path:
    """核对实际节点，并在 macOS 读取路径原名，供项目及临时原件边界验证。"""
    path = _absolute(str(path), directory=directory)
    if sys.platform != "darwin":
        return path
    import fcntl
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    if directory:
        flags |= os.O_DIRECTORY
    fd = os.open(path, flags)
    try:
        name = fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024)).split(b"\0", 1)[0]
        canonical = _absolute(os.fsdecode(name), directory=directory)
        if not os.path.samestat(os.fstat(fd), canonical.lstat()):
            raise TaskGraphError("path changed during canonical name lookup")
        return canonical
    finally:
        os.close(fd)


def _project_directory(value: Any) -> Path:
    """复用原项目根守卫，并补实际环境根身份检查，防止词法折叠跳过跨根拒绝。"""
    root = _absolute(value, directory=True)
    project_root(root)
    supplied = os.environ.get(PROJECT_ENV)
    if supplied is not None and not _same_directory(root, _absolute(supplied, directory=True)):
        raise TaskGraphError("explicit project root differs from the bridge physical project")
    # 项目 scratch、池及非 Git 准入锁使用同一物理项目名称。
    return physical_name(root, directory=True) if sys.platform == "darwin" else root


def _sha(value: Any) -> str:
    if not isinstance(value, str) or not _DIGEST.fullmatch(value):
        raise TaskGraphError("sha256 must be a lowercase byte SHA256")
    return value


def _git_identity(root: Path, *, required: bool = True) -> str:
    """核实 worktree 归属；普通非 Git 项目仍以物理根作协调身份。

    协调域允许项目根位于仓库内，执行 worktree 则必须精确为其 Git 顶层。
    清除可覆盖 -C 语义的 GIT_* 环境，不能由调用者环境把其他仓库当成本项目。
    """
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    has_marker = any((parent / ".git").exists() or (parent / ".git").is_symlink()
                     for parent in (root, *root.parents))
    try:
        result = subprocess.run(["git", "-C", str(root), "rev-parse", "--path-format=absolute",
                                 "--show-toplevel", "--git-common-dir"],
                                env=environment, capture_output=True, text=True, timeout=10, check=False)
    except FileNotFoundError as exc:
        if not required and not has_marker:
            return str(root)
        raise TaskGraphError("Git is required to verify the project coordination identity") from exc
    rows = result.stdout.splitlines()
    if result.returncode and not required and not has_marker:
        return str(root)
    if result.returncode or len(rows) != 2 or (required and not _same_directory(Path(rows[0]), root)):
        raise TaskGraphError("execution root must be a verified Git worktree root")
    return str(Path(rows[1]).resolve(strict=True))


def _directory_case_sensitive(directory: Path) -> bool | None:
    """只读核实目录的名称比较规则；未知不能自动当作大小写敏感。

    Darwin SDK 的 sys/unistd.h 将 _PC_CASE_SENSITIVE 定义为 11；Python 未
    暴露该名字，但原生 pathconf 接受相同整数。其他后端用目录内实际 ASCII
    名称及其换大小写查找来核实当前目录，兼容逐目录大小写规则。空目录、
    无可判定名称或权限不足返回未知，后续不存在资源保守锁住最近存在目录。
    不创建探针文件，因此 view 仍然零写；结果只在本次 _load 内按节点身份复用。
    """
    if sys.platform == "darwin":
        try:
            value = os.pathconf(directory, 11)
            if value in (0, 1):
                return bool(value)
        except (OSError, ValueError):
            pass
    try:
        with os.scandir(directory) as entries:
            for position, entry in enumerate(entries):
                if position >= 128:
                    break
                if not entry.name.isascii() or not any(character.isalpha() for character in entry.name):
                    continue
                before = entry.stat(follow_symlinks=False)
                if stat.S_ISLNK(before.st_mode) or getattr(before, "st_file_attributes", 0) & 0x400:
                    continue
                try:
                    alias = (directory / entry.name.swapcase()).lstat()
                except FileNotFoundError:
                    return True
                return (before.st_dev, before.st_ino) != (alias.st_dev, alias.st_ino)
    except OSError:
        pass
    return None


def _resource_identity(path: Path, directory_modes: dict[tuple[int, int], bool | None]) -> admission_rules.ResourceIdentity:
    """在文件边界投影真实节点和名称语义，覆盖不存在叶及不存在中间目录。

    每级现有节点都保留 dev/inode 锚点，不能只比较叶或 resolve 的保留大小写
    字符串。现有父目录内的名称按已核实规则转换，敏感目录保留大小写。只给
    第一个不存在分量使用其已证父规则，并保守占住该分量的未来子树，不假定
    新目录会继承规则。首个不存在名称为非 ASCII 或父规则未知时，扩大为最近
    现有目录锁。现有名称采用保守 NFD，实际节点仍由 inode 证明。
    """
    current = Path(path.anchor)
    root_info = current.lstat()
    nodes = [(0, (root_info.st_dev, root_info.st_ino))]
    names: list[str] = []
    parts = path.parts[1:]
    for position, part in enumerate(parts):
        parent_node = nodes[-1][1]
        if parent_node not in directory_modes:
            directory_modes[parent_node] = _directory_case_sensitive(current)
        sensitive = directory_modes[parent_node]
        child = current / part
        try:
            info = child.lstat()
        except FileNotFoundError:
            if sensitive is not None and part.isascii():
                # 只有第一个不存在分量位于已核实的父目录内，后续目录的规则
                # 尚不存在且不保证继承（未来目录可能具有不同名称规则）。
                # 保留这一分量后即占住其整个未来子树，不再猜 Foo/foo 是否独立。
                name = unicodedata.normalize("NFD", part)
                names.append(name if sensitive else name.casefold())
            # 名称规则未知时不追加剩余段，当前实际目录空后缀即保守子树锁。
            break
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise TaskGraphError("resource path must not traverse symlinks or reparse points")
        name = unicodedata.normalize("NFD", part)
        names.append(name if sensitive else name.casefold())
        nodes.append((len(names), (info.st_dev, info.st_ino)))
        current = child
    return admission_rules.ResourceIdentity(tuple((node, tuple(names[offset:])) for offset, node in nodes))


def _invocation(payload: dict, root: Path, arguments: list[str]) -> tuple[list[str], dict[str, str]]:
    """只运行当前物理同包的记录 helper；不进入旧桥、manager 或跨 pin 回退。

    先拒绝中央记录及上下文，再复用 validate_task_source 的统一记录守卫。插件声明
    只能匹配本模块所属物理根；环境变量不能选择别的插件/源码仓。现有子进程
    继续独立验证完整任务合同和CAS，不把本次资源投影当成批准或原生启动证据。
    """
    central = ("AGENT_WORKFLOW_RUNTIME_BINDING", PROJECT_ENV,
               "AGENT_WORKFLOW_CONFIG_PATH", "AGENT_WORKFLOW_CORE_ROOT")
    marker = root / ".agent-workflow/runtime.json"
    if ("runtime_binding" in payload or any(name in os.environ for name in central)
            or marker.exists() or marker.is_symlink()):
        raise TaskGraphError("3.0 admission only accepts current plugin/source-pack records without runtime_binding")
    validate_task_source(payload, root=root)
    core = Path(__file__).resolve(strict=True).parents[3]
    helper = core / "lib/task_graph_cli.py"
    entries = ("lib/task_graph_cli.py", "lib/harness/task_graph/cli.py")
    if PLUGIN_ENV in os.environ:
        from lib.runtime.plugin_resources import verify_helper_sources
        verify_helper_sources(core, *entries)
    else:
        if any(path.is_symlink() for path in (helper, helper.parent, core)):
            raise TaskGraphError("record helper must be a physical file in the same source pack")
        for relative in entries:
            records.read_record(core / relative)
    command = [sys.executable, "-B", "-X", "utf8", str(helper), *arguments]
    return command, dict(os.environ, PYTHONDONTWRITEBYTECODE="1")


def _helper(payload: dict, root: Path, arguments: list[str], body: bytes) -> dict:
    command, environment = _invocation(payload, root, arguments)
    try:
        result = subprocess.run(command, input=body, capture_output=True, cwd=root,
                                env=environment, timeout=120, check=False)
    except subprocess.TimeoutExpired as exc:
        # update 可能已发布；不得根据超时推断没有副作用，更不能自动补发或释放。
        raise TaskGraphError("record helper timed out; inspect original record before any retry or release") from exc
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise TaskGraphError(f"record helper rejected input (exit {result.returncode}): {detail}")
    value = records.decode(result.stdout)
    if not isinstance(value, dict):
        raise TaskGraphError("record helper returned a non-object result")
    return value


def _query(payload: dict, root: Path, command: str, *, record_path: Path | None = None) -> dict:
    if record_path is None or command != "ready":
        result = _helper(payload, root, [command], json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    else:
        # 只有原件快照可以携带其定位重验 QA 回执。修改容量或任务角色后的
        # 内存投影继续经 stdin，不把它们当成当前物理原件。
        original = record_locator(str(record_path), root=root)
        body = records.read_record(original, root=root)
        if json.dumps(records.decode(body), sort_keys=True) != json.dumps(payload, sort_keys=True):
            raise TaskGraphError("ready snapshot differs from the authoritative record")
        result = _helper(payload, root, [command, "--input", str(original)], b"")
        if records.read_record(original, root=root) != body:
            raise TaskGraphError("record changed during ready query")
    # 版本已验证不代表任意 helper 输出都满足当前协议；未知/旧能力失败关闭，
    # 不能把随意的 {validated:true} 或缺失结果当成原校验器提供的正向证据。
    if command == "validate" and result != {"status": "valid"}:
        raise TaskGraphError("source-pack validator does not implement the required validation result")
    if command == "ready" and (set(result) != {"ready"} or not isinstance(result["ready"], list)
                                or any(not isinstance(item, str) for item in result["ready"])):
        raise TaskGraphError("source-pack validator returned an invalid ready result")
    if command == "qa-ready" and (set(result) != {"qa_ready", "request_id"}
                                   or type(result["qa_ready"]) is not bool
                                   or result["request_id"] != payload.get("request_id")):
        raise TaskGraphError("source-pack validator returned an invalid QA barrier result")
    return result


def validate_registered_history(payload: dict, root: Path, path: Path, *, ready: bool = True) -> bool:
    """池锁内只读重验旧原件，不产生任何候选资格或公开的旧规则输入。"""
    from lib.harness.task_graph.cli import _execute
    from lib.harness.task_graph.standards import registered_builtin_history

    catalog = registered_builtin_history(payload)
    if catalog is None:
        return False
    command = "ready" if ready else "validate"
    # 保留普通 helper 的来源和上下文守卫。历史规则只在当前进程传给
    # 同一校验器，既不经环境/JSON 输入，也不作为原件状态更新的参数。
    _invocation(payload, root, [command])
    _execute(command, payload, root=root, record_path=path, builtin_catalog=catalog)
    return True


def authoritative_tasks(payload: dict) -> Any:
    """Full 的执行权威在整张图，Light 的执行权威在原单包；池与显式清单共用识别边界。"""
    if not isinstance(payload, dict):
        raise TaskGraphError("authoritative record must be a JSON object")
    if "task" in payload:
        if not isinstance(payload["task"], dict) or payload["task"].get("workflow_level") != "Light":
            raise TaskGraphError("Full handoff packs cannot replace an authoritative graph")
        return [payload["task"]]
    # 完整任务字段由原 helper 拒绝或接受；调用者在校验成功之后才遍历成员。
    return payload.get("tasks")


def execution_root(payload: dict, task: dict, root: Path) -> Path:
    """Writer 使用本任务的工作树，QA 使用原请求集成树，普通任务属于当前项目根。"""
    integration = (payload.get("worktree_integrations", {}).get(task["request_id"])
                   if task["task_type"] == "qa" else None)
    binding = integration or task.get("execution_workspace")
    expected = _absolute(binding["root"], directory=True) if binding else root
    # 同一个目录名称不足以证明工作树归属。池登记、查看和显式准入都核对 Git 公共根。
    if (not _same_directory(expected, root)
            and not _same_directory(Path(_git_identity(expected)), Path(_git_identity(root)))):
        raise TaskGraphError("execution worktree does not belong to the actual project")
    return expected


def _load(
    manifest: dict, *, historical_records: frozenset[tuple[str, str]] = frozenset(),
) -> tuple[Path, tuple[admission_rules.RecordView, ...], dict[str, dict]]:
    """安全读全部指定 SHA 后，逐记录调用原 validate/ready/qa-ready；不接受验证旗标。"""
    _object(manifest, {"schema_version", "project_root", "records", "capacity"}, "admission manifest")
    if type(manifest["schema_version"]) is not int or manifest["schema_version"] != 1:
        raise TaskGraphError("admission schema_version must be integer 1")
    root = _project_directory(manifest["project_root"])
    semantic_scope = _git_identity(root, required=False)
    descriptors = manifest["records"]
    if not isinstance(descriptors, list) or not descriptors or len(descriptors) > 128:
        raise TaskGraphError("records must contain 1..128 explicit authoritative records")
    views, sources, identities = [], {}, set()
    directory_modes: dict[tuple[int, int], bool | None] = {}
    total = 0
    for descriptor in descriptors:
        _object(descriptor, {"path", "sha256", "execution_roots"}, "record descriptor")
        path = record_locator(descriptor["path"], root=root)
        stored = records.record_path(path, root=root)
        source_stat = stored.lstat()
        source_node = (source_stat.st_dev, source_stat.st_ino)
        identity = str(path)
        if identity in sources or source_node in identities:
            raise TaskGraphError("duplicate authoritative record source")
        identities.add(source_node)
        body = records.read_record(path, root=root)
        total += len(body)
        if total > 16 * 1024 * 1024:
            raise TaskGraphError("aggregate record bodies exceed 16MiB")
        if records.digest(body) != _sha(descriptor["sha256"]):
            raise TaskGraphError(f"record fingerprint changed: {path}")
        payload = records.decode(body)
        tasks = authoritative_tasks(payload)
        # 原 ready 与 validate 共用完整 schema/资源/规范/图/worktree 校验入口；
        # 先在当前物理同包内完成真实 ready，再投影物理执行根，避免额外启动一轮
        # 重复 validate。结果仅用于本快照候选，不能代替后续 SHA 重读或原 update。
        # capacity 属于本次全局投影；坏 tasks 仍交原校验器拒绝，不在此先遍历它。
        candidate = copy.deepcopy(payload)
        if "task" not in candidate:
            candidate["capacity"] = len(tasks) if isinstance(tasks, list) else 0
        historical = (identity, descriptor["sha256"]) in historical_records
        if historical:
            # 池仅传刚查验的原件定位和 SHA。持锁重读再验历史来源和原结构，
            # 保留占用与批准事实；历史合同不授予任何新领取资格。
            try:
                verified = validate_registered_history(payload, root, path)
            except (OSError, ValueError) as exc:
                raise TaskGraphError(f"registered historical original {path}: {exc}") from exc
            if not verified:
                raise TaskGraphError(f"registered historical standards changed during admission: {path}")
            eligible = set()
        else:
            eligible = set(_query(candidate, root, "ready")["ready"])
        # 原 ready 已核实任务合同；本层只核实聚合所需的实际执行位置，绝不把
        # manifest.execution_roots 变成换根授权，也不接受调用者自报 validated。
        roots = descriptor["execution_roots"]
        if not isinstance(roots, dict) or set(roots) != {task["id"] for task in tasks}:
            raise TaskGraphError("execution_roots must exactly cover authoritative task IDs")
        # 已登记成员即使被误漏也不能让另一成员的旧批准恢复候选资格。就绪只过滤用到
        # 该决定的任务；明确的 claim 仍在持锁登记时要求提交完整清单。
        eligible = set(shared_solution_records.filter_ready(path, tasks, eligible))
        checked_roots = {}
        resource_paths = {}
        for task in tasks:
            execution = _absolute(roots[task["id"]], directory=True)
            expected = execution_root(payload, task, root)
            if not _same_directory(execution, expected):
                raise TaskGraphError("execution root differs from original task binding")
            checked_roots[task["id"]] = str(execution)
            resource_paths[task["id"]] = tuple(_resource_identity(execution / owned, directory_modes)
                                                for owned in task.get("owned_paths", ()))
        for task in tasks:
            if historical or task["task_type"] != "qa" or task["state"] not in {"DECLARED", "BLOCKED", "READY"}:
                continue
            if "task" not in payload:
                qa_input = copy.deepcopy(payload)
                qa_input["request_id"] = task["request_id"]
                if not _query(qa_input, root, "qa-ready")["qa_ready"]:
                    continue
            qa_candidate = copy.deepcopy(candidate)
            selected = (qa_candidate["task"] if "task" in qa_candidate else next(
                item for item in qa_candidate["tasks"] if item["id"] == task["id"]))
            # 与原 update 的 QA 准入完全同义：仅临时作为 read_only 复用门禁/锁，
            # 发布仍使用原 QA 合同，由原 update 再做一次 request QA barrier。
            project_qa_read_only(selected)
            if "task" in qa_candidate:
                # 只有临时就绪投影去掉QA专属包元数据；原QA包、正式claim和唯一
                # Reviewer的完整reviewed_ui_changes仍由原记录helper验证并保留。
                qa_candidate.pop("reviewed_ui_changes", None)
                qa_candidate.pop("reviewed_solution_decisions", None)
                qa_candidate.pop("reviewed_business_confirmations", None)
                qa_candidate.pop("qa_document_base", None)
                qa_candidate.pop("qa_checkpoint", None)
                qa_candidate.pop("qa_checkpoint_fingerprint", None)
            if task["id"] in _query(qa_candidate, root, "ready")["ready"]:
                eligible.add(task["id"])
        known_paths = {item for task in tasks if active(task) for item in task.get("owned_paths", ())}
        known_locks = {item for task in tasks if active(task) for item in task.get("semantic_locks", ())}
        external_paths = tuple(set(payload.get("active_paths", ())) - known_paths)
        views.append(admission_rules.RecordView(
            path=identity, sha256=descriptor["sha256"], project_root=str(root), tasks=tuple(tasks),
            execution_roots=checked_roots, eligible=frozenset(eligible),
            semantic_scope=semantic_scope, request_scopes=request_scopes(payload),
            approved_gates=frozenset(payload.get("approved_gates", [])), external_paths=external_paths,
            external_semantic_locks=tuple(set(payload.get("active_semantic_locks", ())) - known_locks),
            resource_paths=resource_paths,
            external_resources=tuple(_resource_identity(root / owned, directory_modes) for owned in external_paths),
        ))
        sources[identity] = payload
    return root, tuple(views), sources


@contextmanager
def _project_lock(root: Path):
    """沿用 Git 协调域；仅持锁执行机械准入，不在临界区等待宿主操作或模型。"""
    from lib.harness.dispatch.task_pool import admission_lock

    scope = Path(_git_identity(root, required=False))
    with admission_lock(scope):
        yield str(scope)


def _recheck(views: tuple[admission_rules.RecordView, ...]) -> None:
    for record in views:
        if records.digest(records.read_record(Path(record.path))) != record.sha256:
            raise TaskGraphError("record fingerprint changed during admission; no claim may be retried blindly")


def claim_target(receipt: dict) -> dict:
    """绑定或释放只能引用真实领取协议的目标和版本；宿主返回的 ID 另行核对。"""
    fields = {"schema_version", "status", "target", "prior_state", "previous_sha256", "claimed_sha256"}
    if isinstance(receipt, dict) and "dispatch_marker" in receipt:
        fields.add("dispatch_marker")
    _object(receipt, fields, "claim receipt")
    if type(receipt["schema_version"]) is not int or receipt["schema_version"] != 1 or receipt["status"] != "claimed":
        raise TaskGraphError("operation requires a v1 claimed receipt")
    _sha(receipt["previous_sha256"])
    _sha(receipt["claimed_sha256"])
    if not isinstance(receipt["prior_state"], str) or receipt["prior_state"] not in {"DECLARED", "BLOCKED", "READY"}:
        raise TaskGraphError("claim receipt has invalid prior_state")
    target = _object(receipt["target"], {"record", "request_id", "task_id"}, "target")
    if any(not isinstance(value, str) or not value.strip() for value in target.values()):
        raise TaskGraphError("claim receipt requires a record locator, request ID and task ID")
    return target


def _check_release_members(views, request_id):
    """Check request ownership and duplicate identities affecting the original release."""
    scopes, reviewers, agents, relevant_agents = {}, [], Counter(), set()
    for view in views:
        scope = view.semantic_scope or view.project_root
        tasks = [task for task in view.tasks if task["request_id"] == request_id]
        declared = view.request_scopes or {}
        check_record_scopes(scopes, scope, (request_id for _ in tasks),
                            {request_id: declared[request_id]} if request_id in declared else {})
        reviewers.extend((scope, request_id) for task in tasks if task["task_type"] == "qa")
        for task in view.tasks:
            if ref := task.get("agent_ref"):
                identity = (ref["host"], ref["agent_id"])
                if task["request_id"] == request_id:
                    relevant_agents.add(identity)
                agents[identity] += 1
    if len(reviewers) != len(set(reviewers)):
        raise TaskGraphError("one QA task per request is required across authoritative records")
    if any(agents[identity] > 1 for identity in relevant_agents):
        raise TaskGraphError("agent_ref is shared across authoritative records, including history")


def admission(command: str, manifest: dict, target: dict | None = None,
              receipt: dict | None = None, outcome: str | None = None, *, freeze_prototype=None,
              prepare_claim=None, policy: DispatchPolicy = DEFAULT_DISPATCH,
              historical_records: frozenset[tuple[str, str]] = frozenset(),
              pool_operation: bool = False, check_observation=None,
              startup_recovery_sha=None, prepare_release=None, terminal_withdrawal=False) -> dict:
    """执行 view/claim/release；错误抛 TaskGraphError，CLI 映射为 JSON stderr/退出2。

    claim 成功返回的 receipt 只关联原字节和原任务，不是宿主启动凭据。release 要求
    PM 明确确认 definitely_not_created；unknown 原样保留。释放后重复事件因原 SHA
    或 RUNNING 前提不符而拒绝。非协作手工编辑应暂停；原 CAS 不承诺跨文件事务。
    pool_operation 仅由持有池锁且已验证原回执的调用方传入；check_observation
    在准入锁内用同一快照复核本轮新原生创建结果。
    """
    _object(manifest, {"schema_version", "project_root", "records", "capacity"}, "admission manifest")
    if command not in {"view", "claim", "release", "bind-solutions"}:
        raise TaskGraphError("unknown admission command")
    if command == "view":
        if target is not None or receipt is not None or outcome is not None:
            raise TaskGraphError("view accepts only manifest")
        _, views, _ = _load(manifest, historical_records=historical_records)
        result = admission_rules.select_candidates(views, manifest["capacity"])
        _recheck(views)
        return result
    root = _project_directory(manifest.get("project_root"))
    with _project_lock(root) as locked_scope:
        _, views, sources = _load(manifest, historical_records=historical_records)
        if any(not _same_directory(Path(view.semantic_scope), Path(locked_scope)) for view in views):
            raise TaskGraphError("project Git coordination identity changed during admission")
        if command == "bind-solutions":
            if any(value is not None for value in (target, receipt, outcome)):
                raise TaskGraphError("bind-solutions accepts only manifest")
            _recheck(views)
            count = shared_solution_records.bind(views)
            return {"schema_version": 1, "status": "bound", "changed_decisions": count}
        if command == "release":
            if target is not None or outcome not in {"definitely_not_created", "unknown", "created_unbound_terminal"}:
                raise TaskGraphError("release requires receipt and explicit native creation outcome")
            if outcome == "created_unbound_terminal" and (
                    not pool_operation or check_observation is None or prepare_release is None):
                raise TaskGraphError("terminal startup recovery requires the registered native observation")
            target = claim_target(receipt)
            _check_release_members(views, target["request_id"])
        elif receipt is not None or outcome is not None:
            raise TaskGraphError("claim accepts only target")
        _object(target, {"record", "request_id", "task_id"}, "target")
        matches = [(view, task) for view in views for task in view.tasks if view.task_key(task) == target]
        if len(matches) != 1:
            raise TaskGraphError("target must identify exactly one authoritative task")
        view, task = matches[0]
        if (view.path, view.sha256) in historical_records:
            raise TaskGraphError("registered historical standards only support original readback and occupancy")
        from lib.harness.task_graph.cli import is_standalone_prototype, publish_task_update
        prototype_claim = command == "claim" and is_standalone_prototype(sources[view.path])
        if command == "claim":
            policy.check_pool_claim()
            projection = admission_rules.select_candidates(views, manifest["capacity"])
            if task.get("role") == "default" and policy.native_creation_host != "codex":
                raise TaskGraphError("default dispatch requires the verified Codex package")
            if (policy.native_creation_host or task.get("native_creation_host")) and prepare_claim is None:
                raise TaskGraphError("native creation claim requires the current PM task pool")
            if prototype_claim and freeze_prototype is None:
                raise TaskGraphError("standalone prototype claim requires the registered PM task pool")
            if target not in projection["candidates"]:
                raise TaskGraphError("target is not an admitted spawn candidate")
            policy.check_claim_target(root, sources[view.path], task, record_path=Path(view.path))
            # 旧 Light/Full 的首个共享领取会原子登记当前事项的显式成员。发布仍只改目标，
            # 登记之后，旧 update/task 也会看见相同成员，即使它们没有收到 manifest。
            shared_solution_records.bind(views, selected=shared_solution_records.decision_keys(task))
            state = "RUNNING"
        else:
            # 同图中别的任务可先行变更。新领取绑定本任务领取前的 SHA 和原待派状态，
            # 旧版无此绑定时仍须核对领取整图 SHA；旧撤回已将被撤回的 SHA 保存在原件中。
            admission_rules.validate_capacity(manifest["capacity"])
            stopping = task["state"] == "STOP_REQUESTED"
            if outcome != "unknown" and not pool_operation and (policy.native_creation_host or task.get("native_creation_host")):
                raise TaskGraphError("confirmed native release requires the current PM task pool")
            observed_receipt = receipt
            if (outcome == "unknown" and task.get("native_creation_host") == "codex"
                    and "antigravity_claim" not in task and codex_ack_required(receipt)):
                observed_receipt = {key: value for key, value in receipt.items() if key != "dispatch_marker"}
            verified_pool_release = policy.check_release(root, target, task, observed_receipt)
            if "claim_basis_sha256" in task:
                matching = (task["claim_basis_sha256"] == receipt["previous_sha256"]
                            and task.get("claim_prior_state") == receipt["prior_state"])
            else:
                previous = task.get("withdrawal", {}).get("claimed_sha256") if stopping else view.sha256
                matching = previous == receipt["claimed_sha256"]
            if (not matching or task["state"] not in {"RUNNING", "STOP_REQUESTED"}
                    or "agent_ref" in task or task.get("agent_retired")):
                raise TaskGraphError("release requires unchanged, unbound, non-retired RUNNING claim or its matching stop request")
            if outcome == "created_unbound_terminal" and ((stopping and not terminal_withdrawal) or task.get("native_creation_host") != "codex"
                    or "claim_basis_sha256" not in task):
                raise TaskGraphError("terminal startup recovery requires the original unbound RUNNING Codex Writer")
            if outcome == "unknown":
                _recheck(views)
                return {"schema_version": 1, "status": "retained", "target": target,
                        "sha256": view.sha256, "reason": "native_creation_unknown; verify before further action"}
            if policy.native_creation_host or task.get("native_creation_host"):
                if task.get("native_creation_host") and check_observation is None:
                    raise TaskGraphError("current managed claim requires verified native noncreation via host-event creation")
                verified_pool_release = True
            if check_observation is not None:
                check_observation(task)
            state = "WITHDRAWN" if stopping or terminal_withdrawal else receipt["prior_state"]
        _recheck(views)
        if command == "claim":
            claim_fields, receipt_fields = policy.claim_fields(root, target, view.sha256)
            operation = {"claim": {"previous_sha256": view.sha256, **claim_fields}}
        elif state == "WITHDRAWN" and not terminal_withdrawal:
            version = "previous_sha256" if "claim_basis_sha256" in task else "claimed_sha256"
            operation = {"confirm_uncreated": {version: receipt[version], "outcome": outcome}}
        elif "claim_basis_sha256" in task:
            operation = {"release_claim": {"previous_sha256": receipt["previous_sha256"],
                                           "prior_state": receipt["prior_state"], "outcome": outcome}}
            if outcome == "created_unbound_terminal":
                operation["release_claim"]["evidence_sha256"] = _sha(startup_recovery_sha)
                if terminal_withdrawal:
                    operation["release_claim"]["withdraw_after_terminal_review"] = True
        else:
            operation = {"set": {"state": state}}
        patch = {"tasks": {task["id"]: operation}}
        # 宿主只决定是否已为本次操作提供池内证据，核心仍持有准入锁、
        # 原件 CAS 和发布路径。旧记录无此证据时继续使用公开 helper。
        publish_in_pool = bool(claim_fields) if command == "claim" else verified_pool_release
        def claim_receipt(claimed_sha):
            return {"schema_version": 1, "status": "claimed", "target": target,
                    "prior_state": task["state"], "previous_sha256": view.sha256,
                    "claimed_sha256": claimed_sha, **receipt_fields}

        if prototype_claim or publish_in_pool or command == "claim" and prepare_claim is not None:
            if prototype_claim:
                freeze_prototype(view.path, view.sha256)
            source = Path(view.path)
            body = records.read_record(source)
            prepare = ((lambda sha: prepare_claim(claim_receipt(sha)))
                       if command == "claim" and prepare_claim is not None else None)
            if outcome == "created_unbound_terminal":
                prepare = lambda sha: prepare_release({"schema_version": 1, "status": "released", "target": target,
                                                       "sha256": sha, "state": state})
            updated = publish_task_update(source, root, sources[view.path], body, view.sha256, patch,
                                          pool_operation=prototype_claim or publish_in_pool, prepare=prepare)
        else:
            updated = _helper(sources[view.path], root,
                              ["update", "--input", view.path, "--root", str(root), "--patch", "-",
                               "--expect-sha256", view.sha256],
                              json.dumps(patch, ensure_ascii=False).encode("utf-8"))
        if set(updated) != {"updated", "sha256"} or updated.get("updated") is not True:
            raise TaskGraphError("record helper did not publish the state transition; inspect original record")
        _sha(updated["sha256"])
        if command == "claim":
            return claim_receipt(updated["sha256"])
        return {"schema_version": 1, "status": "released", "target": target,
                "sha256": updated["sha256"], "state": state}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("view", "claim", "release", "bind-solutions"))
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--record")
    parser.add_argument("--request-id")
    parser.add_argument("--task-id")
    parser.add_argument("--receipt", type=Path)
    parser.add_argument("--outcome", choices=("definitely_not_created", "unknown"))
    args = parser.parse_args(argv)
    try:
        manifest = records.decode(records.read_record(args.input))
        supplied_target = (args.record, args.request_id, args.task_id)
        if any(value is not None for value in supplied_target) and not all(supplied_target):
            raise TaskGraphError("target requires --record/--request-id/--task-id together")
        target = dict(zip(("record", "request_id", "task_id"), supplied_target)) if all(supplied_target) else None
        receipt = records.decode(records.read_record(args.receipt)) if args.receipt else None
        from lib.hosts.factory import dispatch_policy
        result = admission(args.command, manifest, target, receipt, args.outcome, policy=dispatch_policy())
    except (ValueError, OSError, UnicodeError, subprocess.SubprocessError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
