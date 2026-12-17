"""仅在已核验的本端包内查询指定物理项目。控制台不持有 PM 身份或派发权限。"""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import re
import sys


def _result(host, status, message):
    return dict(host=host, status=status, message=message, tasks=[], qa=[], blockers=[], pending=0)


def _label(value):
    # 任务标识来自项目，不能将任意自由文本、路径、密钥或超长字符串透传给浏览器。
    if (re.fullmatch(r"[\w.-]{1,64}", value)
            and not re.search(r"(?i)token|secret|password|api[_-]?key|^sk-|^gh[pousr]_|^AKIA|^eyJ", value)
            and not re.search(r"[A-Za-z0-9_]{28,}", value)):
        return value
    return "ID-" + sha256(value.encode()).hexdigest()[:12]


def _qa(root, snap, task, key, owner):
    from lib.harness.qa import batches, foundation

    source = snap.source
    path = Path(snap.descriptor["path"])
    history = task.get("qa_batch_receipts", [])
    checkpoint = task.get("qa_batch")
    light = task["workflow_level"] == "Light"
    batch = bool(checkpoint or task.get("qa_batch_parent"))
    failures = [r for r in source.get("native_qa_failure_receipts", {}).values()
                if r["identity"]["task_id"] == task["id"]]
    state = task["state"]
    if batch:
        scope = (checkpoint or history[-1]["checkpoint"])["writer_ids"]
        if batches.completed(task):
            receipt = history[-1]
            current = (sha256(receipt["identity"]["pm_id"].encode()).hexdigest() == owner
                       and batches.current(source, task, receipt, root=root, record_path=path))
            state = "批次已通过" if current else "批次待复核"
    else:
        scope = [] if light else [w["id"] for w in foundation.request_writers(source, task)]
        if state == "QA_PASSED":
            current = foundation.current_request_receipt(source, task, root=root, record_path=path)
            state = "验收已通过" if current else "验收待复核"
    return dict(key, kind="batch" if batch else "light" if light else "final", state=state,
                scope=[_label(identifier) for identifier in scope],
                evidence=len(history) + int(bool(task.get("request_receipt"))) + len(failures),
                rework=len(failures))


def _guidance(task, graph, execution, review_due):
    from lib.harness.task_graph.model import SATISFIED_DEPENDENCY_STATES

    state = task["state"]
    if state == "FAILED":
        return "验收未通过" if task["task_type"] == "qa" else "任务失败", "由原 PM 核对失败回执与原作者返工范围"
    if state == "STOP_REQUESTED":
        return "尚未确认停止", "由原 PM 核实宿主终态，保留占用"
    if execution == "released":
        return "", "由原 PM 核验本轮交付或恢复原实例"
    if review_due or execution == "reserved":
        return "待核对原生状态" if review_due else "", "由原 PM 检查原领取与绑定，勿重复创建"
    if state in {"DECLARED", "BLOCKED", "READY"} and not task.get("qa_batch_receipts"):
        if set(task.get("gates", ())) - set(graph.get("approved_gates", ())):
            return "等待确认", "由原 PM 核实当前批准范围"
        ready = {t["id"] for t in graph.get("tasks", ()) if t["state"] in SATISFIED_DEPENDENCY_STATES}
        if set(task.get("depends_on", ())) - ready:
            return "等待前置任务", "由原 PM 核对前置交付"
        if state == "BLOCKED":
            return "任务受阻", "由原 PM 检查当前准入条件"
    return "", ""


def _project(host, root):
    from lib.harness.dispatch import admission_cli, pool_index, pool_records, pool_storage, resource_ledger

    root = admission_cli._project_directory(str(root))
    result = _result(host, "empty", "本项目暂无登记任务")
    if not resource_ledger.available(root):
        return result
    issues = []
    # 复用升级预检的只读打开方式，拒绝可能创建共享内存的 WAL 及未完成日志。
    # 读取索引和核对最终登记时分别使用短事务，避免验证原件期间阻止 PM 发布。
    folder = pool_storage.project_pool(root) / ".admission"
    with resource_ledger._connection(folder, preflight=True):
        pools = list(pool_index.inventories(root, issues=issues))
    loaded = []
    for pool in pools:
        pm = pool["pm"][:12]
        snapshots, errors = pool_records.read_snapshots(root, pool["records"])
        if errors:
            result["blockers"].append(f"PM {pm} 有 {len(errors)} 份原件待核对，占用未知")
        loaded.append((pool["pm"], snapshots))
    # inspect 复核项目物理身份。缺失或中断的登记不能推断为无占用。
    verified = []
    with resource_ledger._connection(folder, preflight=True) as conn:
        ledger = resource_ledger.inspect(root)
        result["pending"] = len(ledger["pending"])
        pending = {r["path"] for r in ledger["pending"]}
        if pending:
            result["blockers"].append("登记发布未完成，请原 PM 核对并恢复")
        due = {(r["path"], r["task"]) for r in ledger["executions"] if r["review_due"]}
        for owner, snapshots in loaded:
            pm = owner[:12]
            for snap in snapshots:
                path = snap.descriptor["path"]
                row = conn.execute("SELECT owner,sha FROM registrations WHERE path=? AND disposition='registered'",
                                   (path,)).fetchone()
                if path in pending or not row or tuple(row) != (owner, snap.descriptor["sha256"]):
                    result["blockers"].append(f"PM {pm} 的登记与原件待核对")
                    continue
                slots = resource_ledger.check_projection(conn, root, snap)
                verified.append((owner, snap, slots))
    for owner, snap, slots in verified:
        pm = owner[:12]
        path = snap.descriptor["path"]
        if snap.external_occupancy:
            result["blockers"].append(f"PM {pm} 有未归入任务的资源占用")
        for task in snap.tasks:
            key = dict(pm=pm, request_id=_label(task["request_id"]), task_id=_label(task["id"]))
            slot = slots.get(task["id"])
            execution = {None: "无执行占用", "reserved": "已预留", "bound": "已绑定",
                         "resumed": "已恢复", "released": "已归还名额"}[slot]
            blocker, action = _guidance(task, snap.source, slot, (path, task["id"]) in due)
            if task["task_type"] == "qa":
                review = _qa(root, snap, task, key, owner)
                result["qa"].append(review)
                if review["state"].endswith("待复核"):
                    blocker, action = review["state"], "由原 PM 核对范围及原始证据"
            result["tasks"].append(dict(
                key, role=_label(task["role"]), state=task["state"], execution=execution,
                paths=len(task.get("owned_paths", [])) if slot else 0,
                locks=len(task.get("semantic_locks", [])) if slot else 0,
                blocker=blocker, next_action=action))
    if issues:
        result["blockers"].append(f"{len(issues)} 个 PM 登记不可读，请原 PM 核对任务池")
    if result["blockers"]:
        result.update(status="blocked", message="部分状态无法核实，请在原 PM 会话检查")
    elif result["tasks"]:
        result.update(status="ok", message="仅显示本项目登记状态，恢复与返工请回到原 PM 会话")
    return result


if __name__ == "__main__":
    _, platform, project_root = sys.argv
    package_root = str(Path(__file__).resolve().parents[1])
    sys.path.insert(0, package_root)
    from lib.hosts.factory import packaged_host

    if packaged_host() != platform or platform not in ("codex", "claude"):
        raise SystemExit(2)
    print(json.dumps(_project(platform, Path(project_root))))
