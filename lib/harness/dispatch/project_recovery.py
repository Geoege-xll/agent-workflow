"""同端当前项目的旧领取。只按账本定位，不冒用原会话，不删除历史。"""

from copy import deepcopy
from dataclasses import replace

from lib.harness.dispatch import admission_cli as dispatch, private_storage
from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError


class _Unverified(TaskGraphError):
    """固定诊断阶段，底层异常可能含有私有路径或原生日志。"""


def _detach_task(task, before, hold):
    # 原件前像完整留存；旧实例的签收与结果不可移植到新实例。业务修订号、
    # 修订来源、旧需求和 QA 依据保留，重新领取必须产生自己的签收与验收。
    for field in ("agent_ref", "revision_ack", "revision_result"):
        task.pop(field, None)
    for revision in task.get("revision_history", []):
        revision.pop("ack", None)
        revision.pop("result", None)
    if hold:
        # 旧版本也认识 STOP_REQUESTED。既不允许交付或再次绑定，也不将占用
        # 误报为已释放；恢复时只依据本次封存的原件和当前原生终态。
        task.update(state="STOP_REQUESTED", withdrawal=dict(prior_state="RUNNING", reason="detach:" + before))
    else:
        task.pop("withdrawal", None)
        # 旧来源和签发标记只留在封存前像。保留领取基线防止 CAS 重放；新归属
        # 没有原 PM 的签发权，不可在升级核验时从新槽查找旧包。
        task.pop("native_creation_host", None)
        task.pop("writer_projection", None)
        task["state"] = task["claim_prior_state"]


def _preimage(index, snap, task, before, *, hold, legacy=True):
    name = task["id"]
    body = private_storage.read_private_bytes(index.with_name("recovery-" + before + ".json"))
    if not body or records.digest(body) != before:
        raise _Unverified("missing_detachment_original")
    source = records.decode(body)
    tasks = dispatch.authoritative_tasks(source)
    original, = [t for t in tasks if t["id"] == name]
    expected = deepcopy(original)
    _detach_task(expected, before, hold)
    if not hold and legacy:
        # 旧包释放时留下这两项。只从封存前像还原，不能采信当前任务自报的来源。
        for key in ("native_creation_host", "writer_projection"):
            if key in original:
                expected[key] = original[key]
    if expected != task:
        raise _Unverified("detachment_changed")
    history = replace(snap, source=source, tasks=tasks, descriptor=dict(snap.descriptor, sha256=before))
    return history, original
