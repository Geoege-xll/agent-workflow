"""schema 2 记录中通用的标量、列表与项目内路径检查。"""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path, PurePosixPath
from typing import Any

from lib.runtime.contracts import TaskGraphError


SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
AUTHORITY_ID_RE = re.compile(r"[a-z0-9][a-z0-9._-]*\Z")
SOLUTION_GATE_RE = re.compile(r"solution_approved:[a-z0-9][a-z0-9._-]*@[0-9a-f]{64}\Z")
EXCEPTIONAL_GATE_RE = re.compile(r"exceptional:[a-z0-9][a-z0-9._-]*\Z")


def string_list(value: Any, label: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise TaskGraphError(f"{label} must be an array of strings")
    return tuple(value)


def safe_relative_path(value: Any, label: str) -> str:
    """返回规范化项目相对路径，并拒绝绝对路径、反斜杠和目录穿越。"""

    if not isinstance(value, str) or not value.strip():
        raise TaskGraphError(f"{label} must be a non-empty project-relative path")
    if "\\" in value:
        raise TaskGraphError(f"{label} must use forward slashes")
    normalized = value.rstrip("/")
    path = PurePosixPath(normalized)
    if path.is_absolute() or not normalized or any(part in {"", ".", ".."} for part in path.parts):
        raise TaskGraphError(f"{label} must be a normalized project-relative path")
    if normalized != path.as_posix():
        raise TaskGraphError(f"{label} must be a normalized project-relative path")
    return path.as_posix()


def paths_overlap(left: str, right: str) -> bool:
    """按路径段判断相等或祖先/后代关系，避免字符串前缀误判。"""

    left_parts = PurePosixPath(left).parts
    right_parts = PurePosixPath(right).parts
    shorter = min(len(left_parts), len(right_parts))
    return left_parts[:shorter] == right_parts[:shorter]


def conservative_path_key(path: str | Path) -> str:
    """生成保护检查用的大小写及 Unicode 等价键，不用它授权或替代冻结文件名。"""

    return unicodedata.normalize("NFD", unicodedata.normalize("NFD", str(path)).casefold())


def conservative_paths_overlap(left: str | Path, right: str | Path) -> bool:
    """保守识别不同路径拼写可能指向同一节点或其祖先/后代的风险。"""

    return paths_overlap(conservative_path_key(left), conservative_path_key(right))


def is_within(path: str, boundary: str) -> bool:
    """判断路径是否等于边界或位于边界之下；该检查有方向，不能用对称交叠替代。"""

    path_parts = PurePosixPath(path).parts
    boundary_parts = PurePosixPath(boundary).parts
    return len(path_parts) >= len(boundary_parts) and (
        path_parts[: len(boundary_parts)] == boundary_parts
    )


def nonempty_string(value: Any, label: str) -> str:
    """读取去除首尾空白的必填字符串，避免空理由伪装成有效合同。"""

    if not isinstance(value, str) or not value.strip():
        raise TaskGraphError(f"{label} must be a non-empty string")
    return value.strip()


def _scope_path(root: Path, name: str) -> Path:
    """列举目录前先逐段拒绝链接与 .git 元数据。"""
    path = root
    for part in Path(safe_relative_path(name, "verification scope")).parts:
        if part.casefold() == ".git":
            raise TaskGraphError("verification scope must not include Git metadata")
        path /= part
        if path.is_symlink():
            raise TaskGraphError("verification scope must not use symlinks")
    return path
