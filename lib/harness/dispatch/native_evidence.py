"""宿主身份和普通登记时的原文来源。显式引用无需读取会话内容。"""
import os

from lib.hosts import pm_inputs
from lib.hosts.pm_inputs import verify_pm_session
from lib.runtime.contracts import Fault, TaskGraphError


def _check_actor(root, pm, host):
    # 同项目历史 SessionStart 也可能完整有效，必须另核验当前进程的宿主身份。
    from lib.harness.dispatch.harness_cli import _identity
    from lib.hosts.factory import packaged_host
    if (host not in ("codex", "claude") or packaged_host() != host
            or not os.environ.get("CODEX_THREAD_ID" if host == "codex" else "CLAUDE_CODE_SESSION_ID")
            or _identity(host, pm) != pm):
        raise TaskGraphError("session requires the current native PM")
    return pm.partition(":")[2]


def _actor(root, pm, host):
    owner = _check_actor(root, pm, host)
    latest, event = pm_inputs.latest_input(root, host, owner)
    if not isinstance(latest, str) or not latest.strip() or not event.get("current"):
        raise TaskGraphError("missing trusted native PM user input")
    return dict(event, actor=pm, direct=True, input=latest)


def ordinary_decision(root, pm, scope):
    """Only an explicit PM authorize operation can use this shorthand."""
    try:
        event = _actor(root, pm, pm.partition(":")[0])
    except (OSError, ValueError) as exc:
        raise TaskGraphError("no verified user text available; supply an explicit decision with source and quote or reference",
                             code=Fault.AUTHORIZATION) from exc
    return dict(source=pm + "#" + event["current"], quote=event["input"],
                scope=scope, outcome="approve", kind="ordinary")
