"""核对当前宿主 PM 身份。业务授权由 PM 显式登记。"""
import os

from lib.hosts.pm_inputs import verify_pm_session
from lib.runtime.contracts import TaskGraphError


def _check_actor(root, pm, host):
    # 同项目历史 SessionStart 也可能完整有效，必须另核验当前进程的宿主身份。
    from lib.harness.dispatch.harness_cli import _identity
    from lib.hosts.factory import packaged_host
    if (host not in ("codex", "claude") or packaged_host() != host
            or not os.environ.get("CODEX_THREAD_ID" if host == "codex" else "CLAUDE_CODE_SESSION_ID")
            or _identity(host, pm) != pm):
        raise TaskGraphError("session requires the current native PM")
    return pm.partition(":")[2]
