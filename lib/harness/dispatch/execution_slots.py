"""核验历史 Codex Writer 的执行回执，供升级时确认旧写入状态。"""

import hmac
import json
from pathlib import Path

from lib.harness.dispatch import legacy_ledger, managed_delivery, private_storage
from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError


def _receipt_path(index, target):
    # 位置由原任务唯一确定，回执正文另核验领取和实例。旧池没有回执，继续保守计数。
    encoded = json.dumps(target, sort_keys=True, separators=(",", ":")).encode()
    return index.with_name("execution-" + records.digest(encoded) + ".json")


def verify(index, target, ref, grant, marker, *, detached=None):
    """Use the same historical issuance as the grant. Never reopen the current slot."""
    raw = private_storage.read_private_bytes(_receipt_path(index, target))
    receipt = _verified_receipt(marker, target, ref, grant, raw)
    if not grant or "authorization" not in grant:
        if detached is not None:
            raise TaskGraphError("missing detached execution authorization")
        return receipt
    identity = grant["facts"]["identity"]
    args = (index.parent.name, target, identity["claim"]["previous_sha256"], ref,
            records.digest(raw) if raw is not None else "absent")
    if detached is not None:
        legacy_ledger.detached_execution(detached, *args)
    else:
        with legacy_ledger.connect(Path(identity["project"])) as conn:
            returned = bool(receipt and not receipt["resumed"] and receipt["schema_version"] == 2)
            legacy_ledger.execution_state(conn, *args, lease_returned=returned)
    return receipt


def _verified_receipt(marker, target, ref, grant, raw):
    if raw is None:
        return None
    receipt = records.decode(raw)
    if (not isinstance(receipt, dict) or not grant or type(receipt.get("schema_version")) is not int
            or receipt["schema_version"] not in (1, 2)):
        raise TaskGraphError("invalid execution receipt")
    signature = receipt.pop("authorization", None)
    key = managed_delivery.issuer(marker, grant)
    if (not isinstance(signature, str)
            or not hmac.compare_digest(managed_delivery.seal(receipt, key)["authorization"], signature)
            or receipt.get("target") != target or receipt.get("agent_ref") != ref
            or receipt.get("claim") != grant["facts"]["identity"]["claim"]
            or type(receipt.get("resumed")) is not bool):
        raise TaskGraphError("execution receipt differs from the original bound claim")
    return receipt
