"""请求交接的路径合同以及所有宿主共用的系统临时根。"""

import hashlib
import os
from pathlib import Path
import re
import tempfile

from lib.harness.task_graph.model import TaskGraphError


# 使用独立容器完成命名升级：旧版原始 ID 也可能恰好长得像哈希名，不能靠正则区分归属。
# 旧 agent-workflow-scratch 容器整体留待原任务或人工核对，不参与新版分配和清理。
SCRATCH_ROOT_NAME = "agent-workflow-request-scratch"
SCRATCH_SLOT_RE = re.compile(r"request-[0-9a-f]{64}\Z")


def project_scratch_name(root: Path) -> str:
    """按物理项目和已核验的实体包确定目录名，不依赖当前临时目录。"""
    from lib.hosts.dispatch_contract import NATIVE_CREATION_HOSTS
    from lib.hosts.factory import packaged_host

    if root.is_symlink():
        raise TaskGraphError(f"scratch project root must not be a symlink: {root}")
    resolved = root.resolve(strict=True)
    if not resolved.is_dir():
        raise TaskGraphError(f"scratch project root must be an existing directory: {root}")
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", resolved.name).strip("-._") or "project"
    project_hash = hashlib.sha256(str(resolved).encode("utf-8")).hexdigest()[:12]
    # 两端可同时处理同一项目的同名请求。只信任实体包，不让环境变量或 PM 参数
    # 改变交接位置。源码和 AGY 沿用原名，权限规划与原件分桶继续读取末尾的项目摘要。
    host = packaged_host()
    prefix = f"{host}-" if host in NATIVE_CREATION_HOSTS else ""
    return f"{prefix}{slug[:48]}-{project_hash}"


def project_scratch_base(root: Path, *, allow_missing_temp: bool = False) -> Path:
    """分配使用现有临时根，原件查询可以定位已经清理的临时路径。"""
    name = project_scratch_name(root)
    try:
        configured_temp = Path(tempfile.gettempdir())
    except FileNotFoundError:
        # CPython probes candidates by writing a file. A read-only worker can
        # locate a POSIX scratch directory even when every such probe is denied.
        if not allow_missing_temp or os.name != "posix":
            raise
        candidates = [os.environ.get(key) for key in ("TMPDIR", "TEMP", "TMP")]
        candidates.extend(("/tmp", "/var/tmp", "/usr/tmp", os.getcwd()))
        roots = list(dict.fromkeys(Path(item).resolve() for item in candidates if item))
        matches = []
        for candidate in roots:
            base = candidate / SCRATCH_ROOT_NAME / name
            try:
                base.lstat()
            except (FileNotFoundError, NotADirectoryError):
                continue
            matches.append(candidate)
        if len(matches) > 1:
            raise TaskGraphError("ambiguous existing project scratch roots in read-only verification")
        configured_temp = matches[0] if matches else roots[0]
    try:
        temp_root = configured_temp.resolve(strict=True)
    except FileNotFoundError:
        if not allow_missing_temp:
            raise
        temp_root = configured_temp.resolve(strict=False)
    container = temp_root / SCRATCH_ROOT_NAME
    if container.is_symlink():
        raise TaskGraphError(f"scratch container must not be a symlink: {container}")
    base = container / name
    if base.is_symlink():
        raise TaskGraphError(f"project scratch root must not be a symlink: {base}")
    return base


def validated_scratch_slot(request_id: str | None) -> str:
    """逻辑 ID 沿用任务图的非空字符串合同，磁盘名称只使用其完整字节摘要。"""
    logical_id = "shared" if request_id is None else request_id
    if not isinstance(logical_id, str) or not logical_id.strip():
        raise TaskGraphError(f"invalid scratch request_id: {request_id!r}")
    # 不把用户 ID 当路径片段；中文、斜杠、设备保留名及长 ID 均可安全映射。
    # 摘要保留大小写差异，避免 macOS/Windows 上两个逻辑请求共用同一目录。
    return "request-" + hashlib.sha256(logical_id.encode("utf-8")).hexdigest()


class HandoffPolicy:
    """选择交接目录；创建、校验、清理和摘要仍由任务记录模块负责。"""

    workspace_ignore = False

    def current_base(self, root: Path) -> Path:
        return project_scratch_base(root)

    def cleanup_base(self, root: Path, slot: str | None) -> Path:
        return self.current_base(root)


SYSTEM_HANDOFF = HandoffPolicy()
