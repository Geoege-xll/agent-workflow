"""Codex 受管签发。私有首签、当前状态与固定命令共同绑定同一原生子会话。"""

import hmac
import json
from pathlib import Path
import re
import shlex
import tomllib

from lib.harness.dispatch import pool_storage
from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError
from lib.runtime.safe_text import read_file


CONTEXT = "plugins/codex/native-agent-context.md"
PINS = {"__XY_RUNTIME_SHA256__": "lib/python_runtime.sh", "__XY_ENTRY_SHA256__": "plugins/codex_worker.py"}
ERROR = "invalid original managed delivery"


def pinned_context(context, resources):
    """角色投影和实际命令共用固定前缀。路径、版本和任务由私有领取原件另行核验。"""
    text = context
    for placeholder, relative in PINS.items():
        if text.count(placeholder) != 1:
            raise TaskGraphError(ERROR)
        text = text.replace(placeholder, resources[relative])
    return text


def recovery_digest(grant):
    """用已验签的完整 read 回执派生只读命令摘要，原签收命令不能用作取回凭证。"""
    if not grant.get("accepted") or not grant.get("authorization"):
        raise TaskGraphError(ERROR)
    return records.digest(json.dumps(["recover-read-v1", grant], sort_keys=True, separators=(",", ":")).encode())


def command(pm_id, grant, *, recover_read=False):
    """只传公开定位字段和当前版本指纹。子线程环境及签收授权不能由命令提供。"""
    identity = grant["facts"]["identity"]
    target = identity["target"]
    role = identity["role"]
    from lib.harness.dispatch import source_identity, task_delivery

    # 命令指向本次已验证的读取器。签发承诺仍只绑定原领取，重取不得重签原任务。
    source = source_identity.reader(task_delivery.PACKAGE)
    root = Path(source["source_root"])
    # 签发时冻结的数据根随原命令传给没有 Hook 环境的 Shell。恢复仍用原签发事实，
    # 不允许从另一套任务池或调用者指定的临时目录生成同一命令。
    data_root = grant["facts"]["plugin_data"]
    if data_root != str(pool_storage.state_home().parent):
        raise TaskGraphError(ERROR)
    body = read_file(root / "sources.json")
    if not body or records.digest(body) != source["source_sha256"]:
        raise TaskGraphError(ERROR)
    digests = records.decode(body)["payload_sha256"]

    def checked(relative):
        value = read_file(root / relative)
        if not value or records.digest(value) != digests[relative]:
            raise TaskGraphError(ERROR)
        return value.decode("utf-8")

    text = pinned_context(checked(CONTEXT), digests).replace("__XY_WORKFLOW_CODEX_ROLE__", role)
    if role != "default":
        template = tomllib.loads(checked(f"native-agent-templates/codex/{role}.toml"))
        if template["name"] != role or template["developer_instructions"] != text:
            raise TaskGraphError(ERROR)
    prefix, = re.findall(r"^```text\n([^\n]+)\n```$", text, re.MULTILINE)
    args = [str(root), "--project", identity["project"], "--pm-id", pm_id, "--request-id", target["request_id"],
            "--task-id", target["task_id"], "--agent-id", identity["agent_ref"]["agent_id"],
            "--plugin-data", data_root,
            "--delivery-sha256", recovery_digest(grant) if recover_read else grant["commitment"]]
    return {"delivery_command": prefix + " " + shlex.join(args),
            "delivery_status": "read" if recover_read else "issued",
            "next_action": "recover_accepted_task" if recover_read else "read_bound_task"}


def _signed(key, grant):
    # 授权覆盖整个版本及未读/已读状态。只改 accepted、thread、版本、包或承诺均不能伪造签收。
    body = json.dumps(grant, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return hmac.digest(key.encode("ascii"), body, "sha256").hex()


def preparing(marker):
    """只有显式的首签准备态可以续写。已提交、旧协议或不确定状态绝不推断为未取包。"""
    raw = pool_storage.read_private_bytes(marker)
    state = records.decode(raw) if raw else None
    if isinstance(state, dict) and state.get("preparing") is True:
        fields = {"schema_version", "key", "initial", "preparing"}
        if set(state) not in (fields, fields | {"acceptance_slot"}) or state["schema_version"] != 2:
            raise TaskGraphError(ERROR)
        return state
    return None


def publish_first(file, grant, key, preparation):
    """持池锁完成首签。只有最后一次原子替换授权真正签收或核销。"""
    marker = file.with_suffix(".issued")
    authority = {"schema_version": 2, "key": key, "initial": grant["commitment"]}
    pending = {**authority, "preparing": True}
    if "acceptance_slot" in grant["facts"]:
        pending["acceptance_slot"] = grant["facts"]["acceptance_slot"]
    if preparation is None:
        pool_storage.save_json(marker, pending)
    elif preparation != pending:
        raise TaskGraphError(ERROR)
    # 只能继续原子准备绑定的完全相同版本；已落盘的授予内容有任何差异都不得覆盖。
    body = pool_storage.read_private_bytes(file)
    if body is None:
        pool_storage.save_json(file, grant)
        body = pool_storage.read_private_bytes(file)
    if not body or records.decode(body) != grant:
        raise TaskGraphError(ERROR)
    pool_storage.save_json(marker, authority)


def issuer(marker, grant, *, first=False):
    """调用者持原池锁。只有完整、未被替换的私有首签和当前交付同时有效才可继续。"""
    raw = pool_storage.read_private_bytes(marker)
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
