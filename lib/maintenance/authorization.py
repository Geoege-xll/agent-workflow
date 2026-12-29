"""Host-native and desktop user decisions for one concrete maintenance plan."""

import json
import subprocess
import sys

from lib.hosts.native_questions import Answer
from lib.hosts.pm_inputs import latest_input
from lib.runtime.contracts import Fault, require, TaskGraphError
from lib.runtime.record_io import json_digest
from lib.skills.confirmation_questions import _host_question


APPROVE = "批准本次维护"
DECLINE = "暂不执行"


def summary(plan):
    return (f"宿主 {plan['host']}\n数据根 {plan['root']}\n"
            f"操作 {plan['operation']} · {len(plan['objects'])} 项 · {plan['bytes']} 字节")


def describe(item):
    count = f" · {item['count']} 个节点" if "count" in item else ""
    description = f"{json.dumps(item['path'], ensure_ascii=False)} · {item['size']} 字节{count} · {item['effect']} · {item['recovery']}"
    for repair in item.get("permission_repairs", []):
        description += "\n    " + describe(repair)
    return description


def native_question(plan, nonce):
    details = "\n".join([summary(plan), *(describe(item) for item in plan['objects'])])
    return _host_question(plan["host"], nonce, plan["revision"], "确认维护", details, APPROVE,
                          "仅执行上述当前方案", "保留全部对象", version=2)


def observe_native(question, project, pm):
    host, _, owner = pm.partition(":")
    latest, event = latest_input(project, host, owner)
    require(isinstance(latest, Answer) and latest.question == json_digest(question)
            and latest.label == APPROVE and event.get("current"),
            "require the matching native user choice for this maintenance plan", code=Fault.AUTHORIZATION)
    return event["current"]


def _desktop_dialog(message):
    if sys.platform == "darwin":
        # Use the fixed OS dialog program. The data is argv, never AppleScript source.
        script = ('on run argv\n'
                  'set answer to display dialog (item 1 of argv) with title "xy-workflow" '
                  'buttons {"暂不执行", "批准本次维护"} default button "暂不执行" cancel button "暂不执行"\n'
                  'return button returned of answer\nend run')
        command = ["/usr/bin/osascript", "-e", script, message]
    elif sys.platform == "linux":
        command = ["/usr/bin/zenity", "--question", "--title=xy-workflow", "--text=" + message,
                   "--ok-label=" + APPROVE, "--cancel-label=" + DECLINE, "--no-markup"]
    else:
        raise TaskGraphError("native desktop confirmation unavailable", code=Fault.AUTHORIZATION)
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True,
                                timeout=180, check=False, text=True)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise TaskGraphError("native desktop confirmation unavailable", code=Fault.AUTHORIZATION) from exc
    require(result.returncode == 0 and (sys.platform != "darwin" or result.stdout.strip() == APPROVE),
            "maintenance not approved", code=Fault.AUTHORIZATION)


def approve_desktop(plan):
    """Each object is shown via the actual user's native dialog before any change."""
    rows = plan["objects"]
    for begin in range(0, len(rows), 8):
        body = "\n".join([summary(plan), f"第 {begin + 1}–{min(begin + 8, len(rows))} 项",
                          *(describe(item) for item in rows[begin:begin + 8])])
        _desktop_dialog(body)
    _desktop_dialog(summary(plan) + "\n是否执行以上完整方案？")
