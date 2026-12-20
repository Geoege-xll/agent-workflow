"""跨请求的临时资源投影；原记录中的 Task.state 始终是唯一状态权威。

这里只接收 CLI 已经通过各自固定核心校验的快照，既不读取文件，也不调用宿主。
候选是一次确定性的建议：每选中一项即占用本轮名额与资源，避免同批候选互撞。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from lib.harness.dispatch.continuation import active
from lib.harness.task_graph.request_scope import check_record_scopes
from lib.harness.task_graph.solution_confirmation import decision_gates
from lib.harness.task_graph.model import TaskGraphError, exclusive_paths


RESERVATION_LIMIT = 8


class AdmissionDenied(TaskGraphError):
    """携带本次目标仲裁的只读依据，避免拒绝后重查把其它候选的预留算到当前目标。"""

    def __init__(self, projection, target):
        super().__init__("target is not an admitted spawn candidate")
        self.details = {}
        if projection:
            for row in projection["waiting"]:
                if all(row[key] == value for key, value in target.items()):
                    self.details["admission_reasons"] = row["reasons"]
                    if "thread_capacity" in row["reasons"] or "writer_capacity" in row["reasons"]:
                        self.details["capacity_snapshot"] = projection["capacity_snapshot"]
                    break


@dataclass(frozen=True)
class ResourceIdentity:
    """实际存在的每级节点身份，及从该节点到资源的名称语义后缀。

    文件系统读取只在 CLI 完成。同一 inode 的不同名称/硬链接共享空后缀；
    不存在路径以实际目录为锚点，仍能和该目录及其后代比较资源前缀。
    """

    anchors: tuple[tuple[tuple[int, int], tuple[str, ...]], ...]

    def overlaps(self, other: ResourceIdentity) -> bool:
        for left_node, left_suffix in self.anchors:
            for right_node, right_suffix in other.anchors:
                if left_node == right_node:
                    common = min(len(left_suffix), len(right_suffix))
                    if left_suffix[:common] == right_suffix[:common]:
                        return True
        return False


@dataclass(frozen=True)
class RecordView:
    """一次读取的原记录及其局部就绪结果；不是可由 JSON 自报的验证凭据。"""

    path: str
    sha256: str
    project_root: str
    tasks: tuple[dict[str, Any], ...]
    eligible: frozenset[str]
    semantic_scope: str | None = None
    external_paths: tuple[str, ...] = ()
    external_semantic_locks: tuple[str, ...] = ()
    resource_paths: dict[str, tuple[ResourceIdentity, ...]] | None = None
    external_resources: tuple[ResourceIdentity, ...] | None = None
    request_scopes: dict[str, str] | None = None
    approved_gates: frozenset[str] = frozenset()

    def task_key(self, task: dict[str, Any]) -> dict[str, str]:
        """任务 ID 只在原记录内唯一，跨请求输出必须保留来源和 request_id。"""
        return {"record": self.path, "request_id": task["request_id"], "task_id": task["id"]}

    def owned_resources(self, task: dict[str, Any]) -> tuple[ResourceIdentity, ...]:
        if not exclusive_paths(task):
            return ()
        if self.resource_paths is None or task["id"] not in self.resource_paths:
            # 词法路径无法证明真实文件系统的名称等价，缺少资源投影就拒绝派发。
            raise TaskGraphError("resource identities must be projected by the admission file boundary")
        return self.resource_paths[task["id"]]


def validate_capacity(capacity: dict[str, int]) -> None:
    expected = {"configured_subagents", "configured_writers", "host_available_subagents"}
    if not isinstance(capacity, dict) or "host_available_subagents" not in capacity or set(capacity) - expected:
        raise TaskGraphError("capacity requires host_available_subagents and optional configured_subagents/configured_writers")
    for name, value in capacity.items():
        minimum = 0 if name == "host_available_subagents" else 1
        if type(value) is not int or value < minimum:
            raise TaskGraphError(f"{name} must be integer >= {minimum}")


def available_slots(capacity, threads, writers, unbound_claims, pending_resumes):
    """新领取及原实例恢复共用一次宿主观察；未绑定和已准入待续派都要先预留宿主名额。"""
    available = capacity["host_available_subagents"] - unbound_claims - pending_resumes
    if "configured_subagents" in capacity:
        available = min(available, capacity["configured_subagents"] - threads)
    # 未单独限制 Writer 时只受真实可用线程约束，不引入隐含的额外上限。
    writer_slots = capacity["configured_writers"] - writers if "configured_writers" in capacity else available
    return max(0, available), max(0, writer_slots)


def select_candidates(records: tuple[RecordView, ...], capacity: dict[str, int], *,
                      executions=None, target=None, include_reservations=False) -> dict[str, Any]:
    """投影共享线程、Writer、真实执行路径与项目级语义锁，逐项解释等待。

    本轮输入的 host_available_subagents 是 PM 的原生宿主观察，不能由记录证明。
    即使退役或尚未绑定，RUNNING 仍占资源；退役不证明底层实例已经停止。
    Writer 上限只约束 Writer，不能阻止有线程名额的只读/QA 工作。
    """
    validate_capacity(capacity)
    reservations = []
    paths: list[ResourceIdentity] = []
    locks: set[tuple[str, str]] = set()
    threads = writers = unbound_claims = pending_resumes = 0
    references: set[tuple[str, str]] = set()
    reviewers: dict[tuple[str, str], dict[str, str]] = {}
    delivery_scopes: dict[tuple[str, str], str | None] = {}
    versions: dict[tuple[str, str, str], set[str]] = {}
    pending_decisions = set()
    decisions_by_task = {}
    for record in records:
        scope = record.semantic_scope or record.project_root
        check_record_scopes(delivery_scopes, scope, (task["request_id"] for task in record.tasks),
                            record.request_scopes or {})
        if record.external_paths and record.external_resources is None:
            raise TaskGraphError("external resource identities must be projected by the admission file boundary")
        paths.extend(record.external_resources or ())
        locks.update((scope, item) for item in record.external_semantic_locks)
        for task in record.tasks:
            # 多个独立 Light 包或 Full 图共享项目时，同一请求的同一决定仍只有一份
            # 当前正文。其他流程用不同决定 ID，不因邻居待确认就失去候选资格。
            required = set()
            for identifier, gate in decision_gates(task).items():
                key = (scope, task["request_id"], identifier)
                required.add(key)
                versions.setdefault(key, set()).add(gate)
                if gate not in record.approved_gates:
                    pending_decisions.add(key)
            decisions_by_task[record.path, task["id"]] = required
            if task["task_type"] == "qa" and "qa_batch_parent" not in task:
                # 单图校验之外，Light包或拆分的权威记录也必须共享同一个请求
                # Reviewer。scope来自CLI核实的物理Git共同目录（非Git项目为
                # 实际项目根），不能用执行worktree字符串或全局request_id合并。
                # 历史节点仍占其请求归属；不按活动状态选另一人，也不持久化账本。
                request = (scope, task["request_id"])
                if request in reviewers:
                    raise TaskGraphError(f"one QA task per request is required across authoritative records: "
                                         f"{task['request_id']} ({reviewers[request]}, {record.task_key(task)})")
                reviewers[request] = record.task_key(task)
            reference = task.get("agent_ref")
            if reference is not None and not (executions or {}).get((record.path, task["id"]), {}).get("native_history"):
                identity = (reference["host"], reference["agent_id"])
                if identity in references:
                    raise TaskGraphError("agent_ref is shared across authoritative records, including history")
                references.add(identity)
            if active(task):
                # 只有池内核过原件的已签收 Writer 可归还计算名额。原件仍 RUNNING，
                # 实例及交付约束仍有效。仅明确归还的路径和语义锁可由其他任务取得。
                slot = (executions or {}).get((record.path, task["id"]), {})
                if slot.get("execution_active", True):
                    threads += 1
                    writers += task["task_type"] == "writer"
                    unbound_claims += "agent_ref" not in task
                    pending_resumes += slot.get("execution_pending", False)
                    # 显式清单没有私有 PM 范围，只统计总数。原 PM 的池也只在采集时
                    # 保留前几项定位，后续领取仍全部参与仲裁，不让长会话放大返回内容。
                    if (include_reservations and target is not None and len(reservations) < RESERVATION_LIMIT
                            and ("agent_ref" not in task or slot.get("execution_pending"))):
                        reservations.append({"request_id": task["request_id"], "task_id": task["id"],
                                             "kind": "unbound" if "agent_ref" not in task else "pending_resume"})
                if slot.get("file_protection", True):
                    paths.extend(record.owned_resources(task))
                    locks.update((scope, item) for item in task.get("semantic_locks", ()))
    # 宿主“剩余”已经扣除了已创建实例，却还看不见未绑定的领取。将领取再次
    # 视作项目槽位之外的宿主预留，防止同一原生空槽被连续 claim 重复使用。
    # 宿主创建成功但绑定失败时仍保留这份预留，直到 PM 核实并补绑定/明确释放。
    thread_slots, writer_slots = available_slots(capacity, threads, writers, unbound_claims, pending_resumes)
    observed_slots = {"thread_capacity": thread_slots, "writer_capacity": writer_slots}
    conflicting = {key for key, gates in versions.items() if len(gates) > 1}
    candidates, waiting = [], []
    for record in sorted(records, key=lambda value: value.path):
        for task in sorted(record.tasks, key=lambda value: (value["request_id"], value["id"])):
            key = record.task_key(task)
            # view 生成一组可并行的建议。明确领取只计算该目标；上面已核对全池真实
            # 占用、锁、身份及批准，未被领取的邻居不能提前扣除名额或取得写锁。
            if target is not None and key != target:
                continue
            reasons = []
            if task.get("agent_retired"):
                reasons.append("agent_retired")
            if "agent_ref" in task:
                reasons.append("already_bound")
            if task["state"] not in {"DECLARED", "BLOCKED", "READY"}:
                reasons.append("task_not_pending")
            if task["id"] not in record.eligible:
                reasons.append("record_gates_dependencies_locks_or_qa")
            # 独立记录各自 CAS；单个副本撤回后，所有声明相同决定的待派任务都须等
            # 当前清单各权威一致。仅比较此任务的门，不连带阻塞其他请求或无关工作。
            required = decisions_by_task[record.path, task["id"]]
            if required & conflicting:
                reasons.append("solution_content_conflict")
            if required & pending_decisions:
                reasons.append("solution_approval_pending")
            owned = record.owned_resources(task)
            semantic = {(record.semantic_scope or record.project_root, item) for item in task.get("semantic_locks", ())}
            if any(candidate.overlaps(held) for candidate in owned for held in paths):
                reasons.append("path_conflict")
            if semantic & locks:
                reasons.append("semantic_lock_conflict")
            if not thread_slots:
                reasons.append("thread_capacity")
            if task["task_type"] == "writer" and "configured_writers" in capacity and not writer_slots:
                reasons.append("writer_capacity")
            if reasons:
                projected = [reason for reason in reasons if observed_slots.get(reason)]
                waiting.append({**key, "reasons": reasons, **({"projected_reasons": projected} if projected else {})})
                continue
            candidates.append(key)
            paths.extend(owned)
            locks.update(semantic)
            thread_slots -= 1
            if task["task_type"] == "writer" or "configured_writers" not in capacity:
                writer_slots -= 1
    return {"schema_version": 1, "candidates": candidates, "waiting": waiting,
            "active_subagents": threads, "active_writers": writers,
            "unbound_claims": unbound_claims, "pending_resumes": pending_resumes,
            **({"capacity_snapshot": {**capacity, "active_subagents": threads, "active_writers": writers,
                                      "unbound_claims": unbound_claims, "pending_resumes": pending_resumes,
                                      "remaining_subagent_slots": observed_slots["thread_capacity"],
                                      "remaining_writer_slots": observed_slots["writer_capacity"],
                                      "reservations_omitted": unbound_claims + pending_resumes - len(reservations),
                                      "reservations_truncated": unbound_claims + pending_resumes > len(reservations),
                                      "reservations": reservations}} if target is not None else {}),
            "remaining_subagent_slots": thread_slots, "remaining_writer_slots": writer_slots,
            "limitations": "One PM must provide the complete explicit active-record inventory and fresh native capacity. Shared locks cannot discover omitted records or guarantee independent-PM scheduling. RUNNING means claimed, not proof of a started native agent."}
