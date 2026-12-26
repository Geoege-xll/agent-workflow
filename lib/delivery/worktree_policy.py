"""Worktree 配置与集成门禁：纯校验，不创建目录、不操作 Git 或派发 Agent。

文件写入仍由现有 owned_paths/semantic_locks 管理。目录隔离不会解除业务归属，
也不会让各分支的 BUILD_VERIFIED 自动变成集成 QA 就绪。
"""

from __future__ import annotations

import re
from typing import Any


class WorktreePolicyError(ValueError):
    """配置、隔离身份或集成证据不完整。"""


DEFAULTS = {"mode": "auto", "merge": "confirm", "target_branch": "auto"}


def settings(lines: list[str]) -> dict[str, str]:
    """读取有意保持扁平的可选配置；缺省确认合并，拼错键不能静默开启自动模式。"""
    result = dict(DEFAULTS)
    active = False
    seen: set[str] = set()
    sections = 0
    for raw in lines:
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if not raw[0].isspace():
            active = re.fullmatch(r"parallel_worktrees:\s*(?:#.*)?", raw) is not None
            if raw.startswith("parallel_worktrees:") and not active:
                raise WorktreePolicyError("parallel_worktrees must be a block mapping")
            sections += int(active)
            continue
        if not active:
            continue
        match = re.fullmatch(r"  ([a-z_]+):\s*([^#]*?)(?:\s+#.*)?", raw)
        if not match:
            raise WorktreePolicyError("parallel_worktrees supports only flat scalar settings")
        key, value = match.groups()
        value = value.strip()
        # 不把损坏的 YAML 引号静默剥除为 auto，避免配置拼写错误意外改变交付策略。
        if value[:1] in {"\"", "'"}:
            if len(value) < 2 or value[-1] != value[0] or value[0] in value[1:-1]:
                raise WorktreePolicyError("parallel_worktrees scalar has malformed quotes")
            value = value[1:-1]
        elif any(quote in value for quote in ("\"", "'")):
            raise WorktreePolicyError("parallel_worktrees scalar has malformed quotes")
        if key not in DEFAULTS or key in seen:
            raise WorktreePolicyError(f"unsupported or duplicate parallel_worktrees key: {key}")
        seen.add(key)
        result[key] = value
    if sections > 1:
        raise WorktreePolicyError("duplicate parallel_worktrees section")
    if result["mode"] not in {"auto", "off"}:
        raise WorktreePolicyError("parallel_worktrees.mode must be auto or off")
    if result["merge"] not in {"confirm", "auto"}:
        raise WorktreePolicyError("parallel_worktrees.merge must be confirm or auto")
    if not result["target_branch"] or any(c.isspace() for c in result["target_branch"]):
        raise WorktreePolicyError("parallel_worktrees.target_branch must be auto or an exact local branch")
    return result
