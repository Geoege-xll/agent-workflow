"""Validate physical workspace identities, paths and graph snapshots."""

from __future__ import annotations

import copy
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
from lib.harness.dispatch import admission as admission_rules
from lib.runtime.task_sources import PLUGIN_ENV, PROJECT_ENV, project_root, validate_task_source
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
        from lib.harness.dispatch.private_storage import is_storage_path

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
    for part in path.parts[1:]:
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


def _query(payload: dict, root: Path, command: str, *, record_path: Path | None = None, reviewer_id=None) -> dict:
    from lib.delivery.worktree_policy import WorktreePolicyError
    from lib.harness.task_graph.cli import _execute

    # 只读查询与 CLI 共用同一入口。仍逐次核对项目和实际 helper 来源，传入独立
    # 快照，避免池锁内为每个任务启动解释器。写操作的 CAS 和发布锁不经过这里。
    if command not in {"validate", "ready", "qa-ready"} or reviewer_id is not None and command != "qa-ready":
        raise TaskGraphError("invalid read-only admission query")
    _invocation(payload, root, [command])
    original = None
    if record_path is not None and command in {"ready", "qa-ready"}:
        original = record_locator(str(record_path), root=root)
        body = records.read_record(original, root=root)
        authoritative = records.decode(body)
        if command == "qa-ready":
            # 调度从同一权威图逐请求检查 QA。定位原件后只允许选中的请求 ID 变化。
            authoritative["request_id"] = payload.get("request_id")
        if json.dumps(authoritative, sort_keys=True) != json.dumps(payload, sort_keys=True):
            raise TaskGraphError("readiness snapshot differs from the authoritative record")
    try:
        result = _execute(command, copy.deepcopy(payload), root=root, record_path=original, reviewer_id=reviewer_id)
    except (ValueError, OSError, WorktreePolicyError) as exc:
        detail = json.dumps({"error": str(exc)}, ensure_ascii=False)
        raise TaskGraphError(f"record helper rejected input (exit 2): {detail}") from exc
    if original is not None and records.read_record(original, root=root) != body:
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
