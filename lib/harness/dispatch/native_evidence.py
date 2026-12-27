"""当前用户决定与提案指纹匹配。原件解析由宿主适配层负责。"""
import os

from lib.hosts import pm_inputs
from lib.hosts.pm_inputs import verify_pm_session
from lib.hosts.native_questions import Answer
from lib.runtime.record_io import json_digest as _digest
from lib.runtime.contracts import TaskGraphError
from lib.harness.dispatch.session_authorization_question import DecisionMismatch


def _check_actor(root, pm, host):
    # 同项目历史 SessionStart 也可能完整有效，必须另核验当前进程的宿主身份。
    from lib.harness.dispatch.harness_cli import _identity
    from lib.hosts.factory import packaged_host
    if (host not in ("codex", "claude") or packaged_host() != host
            or not os.environ.get("CODEX_THREAD_ID" if host == "codex" else "CLAUDE_CODE_SESSION_ID")
            or _identity(host, pm) != pm):
        raise TaskGraphError("session requires the current native PM")
    return pm.partition(":")[2]


def _actor(root, pm, host, expected=None, *, question=None, output_file=None, include_history=False):
    """仅采纳当前会话真实原生人类输入（或原生弹窗选择）。工具结果、子代理和其它项目没有决定权。"""
    owner = _check_actor(root, pm, host)
    latest, event = pm_inputs.latest_input(root, host, owner)
    event["actor"] = pm
    if not include_history:
        event.pop("input_history", None)
    if isinstance(latest, Answer):
        if expected is not None and (not question or latest.question != _digest(question)
                                     or latest.label != question["options"][0]["label"]):
            raise DecisionMismatch("native question was declined, unlinked or belongs to a different proposal")
        return dict(event, direct=False, question=latest.question, call_id=latest.call_id, selection=latest.label,
                    **({"question_original": question} if question is not None else {}))
    if not isinstance(latest, str) or not latest:
        hint = ("; Claude SDK/print prompts cannot authorize work. Use the original interactive user request"
                if host == "claude" else "")
        raise TaskGraphError("missing trusted native PM user input; verify the session and original event" + hint)
    event.update(direct=True, input=latest)
    if output_file and not os.path.lexists(root / output_file):
        event["new_file"] = output_file
    return event
