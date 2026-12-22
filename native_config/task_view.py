"""仅在已核验的本端包内查询指定物理项目。控制台不持有 PM 身份或派发权限。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys


def _result(host, status, message):
    return dict(host=host, status=status, message=message, tasks=[], qa=[], blockers=[], pending=0)


def task_view(host: str, project: Path | None, plugin: Path | None) -> dict:
    if host not in ("codex", "claude") or not project or not project.is_absolute() or not plugin:
        return _result(host if host in ("codex", "claude") else "", "unavailable", "请选择本端插件和项目")
    from .version_view import trusted_active

    try:
        package, data = trusted_active(host, project, plugin)
        key = "PLUGIN_DATA" if host == "codex" else "CLAUDE_PLUGIN_DATA"
        # 不继承用户身份、凭据、其他端环境或源码保护记录覆盖。-I 排除当前工程导入。
        env = {key: str(data), "AGENT_WORKFLOW_PLUGIN_ROOT": str(package), "PATH": os.defpath,
               "PYTHONNOUSERSITE": "1", "GIT_OPTIONAL_LOCKS": "0", "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_CONFIG_GLOBAL": os.devnull}
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-S", str(package / "plugins/task_view.py"), host, str(project)],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=env, cwd=package, timeout=30, check=True)
        return json.loads(result.stdout)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        return _result(host, "unavailable", "本端插件、项目或保护记录无法核验，请在原 PM 会话检查")
