"""Codex 受管签发。私有首签、当前状态与固定命令共同绑定同一原生子会话。"""

import hmac
import json
import re

from lib.harness.dispatch import private_storage
from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError


CONTEXT = "plugins/codex/native-agent-context.md"
PINS = {"__XY_RUNTIME_SHA256__": "lib/python_runtime.sh", "__XY_ENTRY_SHA256__": "plugins/codex_worker.py"}
SESSION_BOOTSTRAP = {
    CONTEXT: "d32eafd7bd2c58b04d7f03621b6dcd63cd1d81e642edc81ef422594abb3665d6",
    "lib/python_runtime.sh": "8edda77f7ead4c3da1dd350703e66261aaca1b61be91c4be9cff2449f21a73a8",
    "plugins/codex_worker.py": "6ff147e88f91c6e708c21388f6110bf69580a0545c030c4f02319b2163aa261c",
}
ERROR = "invalid original managed delivery"


def pinned_context(context, resources):
    """Keep both fixed entry hashes and require the current C+ bootstrap body."""
    if records.digest(context.encode()) != SESSION_BOOTSTRAP[CONTEXT]:
        raise TaskGraphError("unexpected C+ bootstrap")
    for placeholder, relative in PINS.items():
        if context.count(placeholder) != 1 or resources.get(relative) != SESSION_BOOTSTRAP[relative]:
            raise TaskGraphError("incompatible Codex entry")
        context = context.replace(placeholder, resources[relative])
    return context


def _signed(key, grant):
    # 授权覆盖整个版本及未读/已读状态。只改 accepted、thread、版本、包或承诺均不能伪造签收。
    body = json.dumps(grant, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return hmac.digest(key.encode("ascii"), body, "sha256").hex()


def issuer(marker, grant, *, first=False):
    """调用者持原池锁。只有完整、未被替换的私有首签和当前交付同时有效才可继续。"""
    raw = private_storage.read_private_bytes(marker)
    authority = records.decode(raw) if raw else None
    if (not isinstance(authority, dict) or set(authority) != {"schema_version", "key", "initial"}
            or authority["schema_version"] != 2 or not re.fullmatch(r"[A-Za-z0-9_-]{43}", authority["key"])
            or not re.fullmatch(r"[0-9a-f]{64}", authority["initial"])):
        raise TaskGraphError(ERROR)
    current = dict(grant)
    auth = current.pop("authorization", None)
    initial = current["commitment"] == authority["initial"]
    if (not isinstance(auth, str) or not hmac.compare_digest(auth, _signed(authority["key"], current))
            or initial != (current["facts"]["sequence"] == 0) or first and not initial):
        raise TaskGraphError(ERROR)
    return authority["key"]


def seal(grant, key):
    """使用该绑定独有的私有密钥，绝不把密钥放入投影、参数或诊断。"""
    return {**grant, "authorization": _signed(key, grant)}
