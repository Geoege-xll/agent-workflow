"""原任务上的撤回、停止观察和修订回执。所有操作仅由原记录的 update/CAS 发布。"""

from __future__ import annotations

import copy
import hashlib
import json
import re

from lib.harness.dispatch.continuation import active, validate_reference
from lib.hosts.dispatch_contract import NATIVE_CREATION_HOSTS, validate_claim, validate_child_id
from lib.harness.task_graph.model import TaskGraphError, WITHDRAWAL_STATES, delivery_complete
from lib.harness.qa.verification_inputs import validate_command

PENDING = {"DECLARED", "READY", "BLOCKED"}
CONTROL_OPS = {"claim", "release_claim", "withdraw", "confirm_stop", "confirm_uncreated", "revise", "ack_revision"}
REVISION_FIELDS = {"controlled_document_projection", "goal", "input_contracts", "output_contracts", "acceptance_evidence", "verification_commands"}
CLAIM_FIELDS = {"claim_basis_sha256", "claim_prior_state", "antigravity_claim", "native_creation_host",
                "writer_projection", "native_predecessor"}
RECORD_FIELDS = CLAIM_FIELDS | {"pm_exception", "pm_return_sha256",
                                "withdrawal", "task_revision", "revision_source", "revision_ack", "revision_result",
                                "revision_history", "revision_change_sha256",
                                "qa_result_scope", "qa_failed_pack_fingerprint", "qa_failure_receipt"}
STARTUP_RECOVERY_PREFIX = "Codex startup recovery receipt: "
ROLE_RECOVERY_PREFIX = "Codex role startup recovery receipt: "
RECOVERY_PREFIXES = (STARTUP_RECOVERY_PREFIX, ROLE_RECOVERY_PREFIX)


def _fields(value, names, label):
    if not isinstance(value, dict) or set(value) != names:
        raise TaskGraphError(f"{label} requires exactly {', '.join(sorted(names))}")
    return value


def _source(value, label):
    # 来源可以是宿主事件、对话定位或当前工作区证据。helper 只能验证绑定和输入，
    # 真实投递、停止、用户批准和回执内容必须由 PM 从实际宿主观察后登记。
    if not isinstance(value, str) or not value.strip():
        raise TaskGraphError(f"{label} requires a non-empty evidence reference")


def _same_agent(task, value):
    if validate_reference(value) != task.get("agent_ref"):
        raise TaskGraphError("operation requires the original bound agent_ref")


def _receipt(task, value, sources):
    _fields(value, {"revision", "agent_ref", *sources}, "revision receipt")
    if type(value["revision"]) is not int or value["revision"] != task.get("task_revision"):
        raise TaskGraphError("receipt must identify the current task revision")
    _same_agent(task, value["agent_ref"])
    for field in sources:
        _source(value[field], field)


def _confirmed_stop(task, value):
    _fields(value, {"agent_ref", "observed_state", "source"}, "confirm_stop")
    _same_agent(task, value["agent_ref"])
    if value["observed_state"] != "stopped":
        raise TaskGraphError("only confirmed native stopped releases a withdrawal")
    _source(value["source"], "confirm_stop.source")


def _confirmed_uncreated(task, value):
    basis = task.get("claim_basis_sha256")
    _fields(value, {"previous_sha256", "outcome"}, "confirm_uncreated")
    if (task.get("agent_ref") or value["outcome"] != "definitely_not_created"
            or not isinstance(basis, str) or value["previous_sha256"] != basis):
        raise TaskGraphError("uncreated confirmation must match the original unbound claim")


def _confirmed_undelivered(task, value):
    _fields(value, {"agent_ref", "previous_sha256", "outcome", "evidence_sha256"}, "undelivered confirmation")
    _same_agent(task, value["agent_ref"])
    if (task.get("native_creation_host") != "codex" or value["outcome"] != "bound_undelivered"
            or not task.get("claim_basis_sha256") or value["previous_sha256"] != task["claim_basis_sha256"]
            or not isinstance(value["evidence_sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", value["evidence_sha256"])):
        raise TaskGraphError("undelivered withdrawal requires the bound Codex claim and its terminal evidence")


def _validate_creation_host(host):
    if host not in NATIVE_CREATION_HOSTS:
        raise TaskGraphError("native_creation_host requires codex or claude")


def _startup_markers(values):
    if not isinstance(values, list):
        return []
    return [item for item in values if isinstance(item, str) and item.startswith(RECOVERY_PREFIXES)]


def startup_recovery_history(task):
    """识别原件内可由既有 schema 2 包读取的正式恢复引用；不将普通验收文案当作证据。"""
    history, seen = [], set()
    for marker in _startup_markers(task.get("acceptance_evidence")):
        prefix = STARTUP_RECOVERY_PREFIX if task.get("task_type") == "writer" else ROLE_RECOVERY_PREFIX
        try:
            item = json.loads(marker.removeprefix(prefix))
        except json.JSONDecodeError as exc:
            raise TaskGraphError("invalid Codex startup recovery evidence") from exc
        _fields(item, {"claim_sha256", "evidence_sha256"}, "startup recovery history entry")
        if (any(not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value) for value in item.values())
                or item["claim_sha256"] in seen or marker != _startup_marker(item, prefix)):
            raise TaskGraphError("invalid or duplicate Codex startup recovery evidence")
        seen.add(item["claim_sha256"])
        history.append(item)
    return history


def _startup_marker(item, prefix=STARTUP_RECOVERY_PREFIX):
    return prefix + json.dumps(item, sort_keys=True, separators=(",", ":"))


def _protect_startup_history(task, fields, additions=None):
    # 业务 append/revise 可更新验收文本，但不得签发或删除恢复证据。
    # 正式标记只由受持池 CAS 保护的 release_claim 写入，归档还须按其摘要独立验证。
    current = _startup_markers(task.get("acceptance_evidence"))
    if (("acceptance_evidence" in fields and _startup_markers(fields["acceptance_evidence"]) != current)
            or isinstance(additions, dict) and _startup_markers(additions.get("acceptance_evidence"))):
        raise TaskGraphError("startup recovery history may only be published by its registered native recovery CAS")


def validate_intent(task):
    """只读校验任务意图及产生各状态的原始依据。"""
    if CLAIM_FIELDS.intersection(task):
        if (not isinstance(task.get("claim_basis_sha256"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", task["claim_basis_sha256"])
                or not isinstance(task.get("claim_prior_state"), str) or task["claim_prior_state"] not in PENDING):
            raise TaskGraphError("claim basis requires the original CAS SHA256 and pending state")
        if "antigravity_claim" in task:
            validate_claim(task["antigravity_claim"])
            if "agent_ref" in task:
                # 从磁盘恢复也不得把主会话、角色别名或其它宿主的引用报告成已绑定。
                ref = validate_reference(task["agent_ref"])
                if ref["host"] != "antigravity":
                    raise TaskGraphError("AGY claim requires an AGY agent_ref")
                validate_child_id(task["antigravity_claim"]["parent"], ref["agent_id"])
        if "native_creation_host" in task:
            host = task["native_creation_host"]
            _validate_creation_host(host)
            if "antigravity_claim" in task:
                raise TaskGraphError("a claim can have only one native creation host")
            if "agent_ref" in task and validate_reference(task["agent_ref"])["host"] != host:
                raise TaskGraphError("agent_ref requires the original native creation host")
        if "native_predecessor" in task and (
                not task.get("native_creation_host") or not task.get("agent_ref")
                or not isinstance(task["native_predecessor"], str)
                or not re.fullmatch(r"[0-9a-f]{64}", task["native_predecessor"])):
            raise TaskGraphError("native predecessor requires an original managed binding")
        if "writer_projection" in task and (task["writer_projection"] != "forward_dependencies"
                or "native_creation_host" not in task or task["task_type"] != "writer"
                or task.get("workflow_level") != "Full"):
            raise TaskGraphError("Writer projection requires a managed Full Writer claim")
    history = startup_recovery_history(task)
    if "pm_exception" in task or "pm_return_sha256" in task:
        _validate_legacy_exception(task, history)
    if any(item["claim_sha256"] == task.get("claim_basis_sha256") for item in history) and (
            task["state"] not in PENDING | {"WITHDRAWN"} or task.get("agent_ref") or task.get("agent_retired")):
        raise TaskGraphError("recovered Codex startup claim cannot become active or bound again")
    if "withdrawal" in task or task["state"] in WITHDRAWAL_STATES:
        withdrawal = task.get("withdrawal")
        if not isinstance(withdrawal, dict) or task["state"] not in WITHDRAWAL_STATES:
            raise TaskGraphError("withdrawal must belong to a STOP_REQUESTED or WITHDRAWN task")
        prior = withdrawal.get("prior_state")
        if not isinstance(prior, str) or prior not in PENDING | {"RUNNING", "QA", "FAILED"}:
            raise TaskGraphError("withdrawal requires the prior task state")
        allowed = {"prior_state", "reason", "confirmation"}
        if set(withdrawal) - allowed:
            raise TaskGraphError("unsupported withdrawal evidence")
        _source(withdrawal.get("reason"), "withdrawal reason")
        confirmed = "confirmation" in withdrawal
        if confirmed:
            if task["state"] != "WITHDRAWN":
                raise TaskGraphError("stop confirmation must finish withdrawal")
            if isinstance(withdrawal["confirmation"], dict) and withdrawal["confirmation"].get("outcome") == "bound_undelivered":
                _confirmed_undelivered(task, withdrawal["confirmation"])
                if prior not in {"RUNNING", "QA"} or not task.get("agent_retired"):
                    raise TaskGraphError("undelivered withdrawal requires retirement of the original active binding")
            elif "agent_ref" in task:
                _confirmed_stop(task, withdrawal["confirmation"])
            elif isinstance(withdrawal["confirmation"], dict) and withdrawal["confirmation"].get("outcome") == "created_unbound_terminal":
                confirmation = withdrawal["confirmation"]
                _fields(confirmation, {"outcome", "previous_sha256", "evidence_sha256"}, "terminal withdrawal")
                if (task.get("native_creation_host") != "codex" or task.get("agent_retired")
                        or task.get("claim_basis_sha256") != confirmation["previous_sha256"]
                        or {"claim_sha256": confirmation["previous_sha256"], "evidence_sha256": confirmation["evidence_sha256"]} not in history):
                    raise TaskGraphError("terminal withdrawal requires archived original Codex claim evidence")
            else:
                _confirmed_uncreated(task, withdrawal["confirmation"])
        elif task["state"] == "WITHDRAWN" and (prior not in PENDING | {"FAILED"} or "agent_ref" in task):
            raise TaskGraphError("running or previously bound withdrawal requires stop confirmation")
    if "qa_failed_pack_fingerprint" in task and (
            not isinstance(task["qa_failed_pack_fingerprint"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", task["qa_failed_pack_fingerprint"])
            or "qa_result_scope" not in task or not task.get("agent_ref")):
        raise TaskGraphError("QA failure must bind its original task pack, scope and Reviewer")
    if "qa_result_scope" in task:
        if (task.get("task_type") != "qa"
                or not isinstance(task["qa_result_scope"], str) or not re.fullmatch(r"[0-9a-f]{64}", task["qa_result_scope"])
                or (task.get("workflow_level") == "Light" and "qa_failure_receipt" not in task)
                or (task.get("workflow_level") == "Full"
                    and not ({"revision_result", "qa_failed_pack_fingerprint"} & task.keys()))):
            raise TaskGraphError("qa_result_scope requires an evidence-bound QA result")
    if not ({"task_revision", "revision_source", "revision_ack", "revision_result",
             "revision_history", "revision_change_sha256"} & task.keys()):
        return
    if type(task.get("task_revision")) is not int or task["task_revision"] < 1:
        raise TaskGraphError("task_revision must be a positive integer")
    _source(task.get("revision_source"), "revision_source")
    if "revision_change_sha256" in task and not (isinstance(task["revision_change_sha256"], str)
            and re.fullmatch(r"[0-9a-f]{64}", task["revision_change_sha256"])):
        raise TaskGraphError("revision change must identify the original amendment")
    if "revision_history" in task:
        history = task["revision_history"]
        if not isinstance(history, list) or not history:
            raise TaskGraphError("revision history requires prior revisions")
        previous = 0
        for item in history:
            if (not isinstance(item, dict) or set(item) - {"revision", "source", "change_sha256", "ack", "result"}
                    or type(item.get("revision")) is not int
                    or not previous < item["revision"] < task["task_revision"]):
                raise TaskGraphError("invalid prior task revision history")
            previous = item["revision"]
            _source(item.get("source"), "prior revision source")
            if "change_sha256" in item and not (isinstance(item["change_sha256"], str)
                    and re.fullmatch(r"[0-9a-f]{64}", item["change_sha256"])):
                raise TaskGraphError("invalid prior revision amendment fingerprint")
            old = {**task, "task_revision": previous}
            if "ack" in item:
                _receipt(old, item["ack"], {"delivery_source", "ack_source"})
            if "result" in item:
                if "ack" not in item:
                    raise TaskGraphError("prior revision result requires its original acknowledgment")
                _receipt(old, item["result"], {"source"})
    # 当前任务声称交付时必有本轮结果和同实例确认。这样即使单独读取某个
    # 修订过的 Light 包，也不会把手填成功态解释成就绪依赖或可归档结果。
    if delivery_complete(task["task_type"], task["state"]) and "revision_result" not in task:
        raise TaskGraphError("revised completion requires the current revision result")
    if "revision_ack" in task:
        _receipt(task, task["revision_ack"], {"delivery_source", "ack_source"})
    if "revision_result" in task:
        _receipt(task, task["revision_result"], {"source"})
        if "revision_ack" not in task:
            raise TaskGraphError("revision_result requires original instance acknowledgment")


def check_delivery(graph, task):
    """阻断本项及其依赖已撤回后的所有交接，包括原本没有 Writer 门的只读任务。"""
    from lib.harness.qa.foundation import closure
    if "pm_exception" in task:
        raise TaskGraphError("return the PM exception before professional dispatch")
    if "task_revision" in task and set(task.get("gates", [])) - set(graph.get("approved_gates", [])):
        raise TaskGraphError("revised task requires its current approvals before delivery")
    if not any(item.get("state") in WITHDRAWAL_STATES for item in graph["tasks"]):
        return
    # Full 交接包不带兄弟任务；实际导出及准入始终从权威图调用。
    selected = closure(graph, task["id"]) if task.get("depends_on") else {task["id"]}
    if task["task_type"] == "qa" and task.get("workflow_level") == "Full":
        if task.get("qa_batch"):
            for key in task["qa_batch"]["writer_ids"]:
                selected.update(closure(graph, key))
        elif task.get("foundation_task_id") and not task.get("foundation_receipt"):
            selected.update(closure(graph, task["foundation_task_id"]))
        else:
            # 最终 QA 涵盖该请求及其跨请求前置交付。一个已撤回的证据项即便
            # 没有写路径，也不能在 qa-ready 被拒后又从直接导包入口进入审查。
            for member in graph["tasks"]:
                if member["request_id"] == task["request_id"]:
                    selected.update(closure(graph, member["id"]))
    for item in graph["tasks"]:
        if item["id"] in selected and item["state"] in WITHDRAWAL_STATES:
            raise TaskGraphError(f"delivery blocked by withdrawal of {item['id']}")


def validate_writer_handoff(task):
    """新拆出的 Writer 和原单包导出使用相同的自足交付合同。"""
    _source(task.get("goal"), "self-contained task.goal")
    for field in ("input_contracts", "output_contracts", "acceptance_evidence", "verification_commands"):
        if not isinstance(task.get(field), list) or not task[field]:
            raise TaskGraphError(f"self-contained task requires non-empty {field}")
        if field != "verification_commands":
            for item in task[field]:
                _source(item, f"task.{field}")


def record_revision(task, source):
    """同任务修订替换本轮回执。调用方先保留需要追溯的原始交付依据。"""
    if "task_revision" in task:
        previous = {"revision": task["task_revision"], "source": task["revision_source"]}
        for field, key in (("revision_ack", "ack"), ("revision_result", "result"),
                           ("revision_change_sha256", "change_sha256")):
            if field in task:
                previous[key] = copy.deepcopy(task[field])
        task.setdefault("revision_history", []).append(previous)
    task["task_revision"] = task.get("task_revision", 0) + 1
    task["revision_source"] = source
    task.pop("revision_change_sha256", None)
    task.pop("revision_ack", None)
    task.pop("revision_result", None)
    task.pop("qa_result_scope", None)
    if "qa_failure_receipt" in task:
        task.pop("qa_failure_receipt")
        task.pop("qa_failed_pack_fingerprint")


def apply_control(task, name, value, *, record_sha):
    """仅返回原任务的增量事实，不发送宿主消息，不触碰代码和现有构建产物。"""
    state = task["state"]
    if name == "claim":
        authority = ({"antigravity_claim", "native_creation_host"} & value.keys()
                     if isinstance(value, dict) else set())
        _fields(value, {"previous_sha256", *authority}, "claim")
        if len(authority) > 1:
            raise TaskGraphError("a claim can have only one native creation host")
        if (state not in PENDING or "agent_ref" in task or task.get("agent_retired")
                or not record_sha or value["previous_sha256"] != record_sha):
            raise TaskGraphError("claim requires the current pending task and original record CAS")
        # 回执上的 previous_sha256 属于这次领取。即使同图 B 有新进展仍能核对 A；
        # 释放后保留基线，使重新领取的原件不同，过期 release 不能核销新领取。
        task.update(state="RUNNING", claim_basis_sha256=record_sha, claim_prior_state=state)
        # 旧轮标记与原领取一起失效。新准入只记录本轮的宿主依据。
        task.pop("antigravity_claim", None)
        task.pop("native_creation_host", None)
        task.pop("writer_projection", None)
        if "antigravity_claim" in authority:
            validate_claim(value["antigravity_claim"])
            task["antigravity_claim"] = value["antigravity_claim"].copy()
        if "native_creation_host" in authority:
            _validate_creation_host(value["native_creation_host"])
            task["native_creation_host"] = value["native_creation_host"]
            if task["task_type"] == "writer" and task.get("workflow_level") == "Full":
                # 自本次领取起固定交接投影。旧签发包仍按原字节复核，不能在验收时
                # 因读取器升级而删掉旧包中的反向依赖，也不改变 AGY 的原始提示词。
                task["writer_projection"] = "forward_dependencies"
        return
    if name == "release_claim":
        if isinstance(value, dict) and value.get("outcome") == "bound_undelivered":
            # 复用池独占的 release_claim，公开 update 不能凭自填的终态发布。
            # 子回合完成只证明这次交接结束，不能登记为宿主已杀进程，也不产生交付结果。
            _confirmed_undelivered(task, value)
            if not active(task) or task.get("agent_retired") or "withdrawal" in task:
                raise TaskGraphError("undelivered recovery requires the active original Codex binding")
            apply_control(task, "withdraw", {"reason": "Original PM reviewed terminal undelivered Codex task"},
                          record_sha=record_sha)
            task["withdrawal"]["confirmation"] = copy.deepcopy(value)
            task.update(state="WITHDRAWN", agent_retired=True)
            return
        startup = isinstance(value, dict) and value.get("outcome") == "created_unbound_terminal"
        manual = startup and "withdraw_after_terminal_review" in value
        _fields(value, {"previous_sha256", "outcome", "prior_state"} | ({"evidence_sha256"} if startup else set())
                | ({"withdraw_after_terminal_review"} if manual else set()), "release_claim")
        if (manual and value["withdraw_after_terminal_review"] is not True
                or state not in ({"RUNNING", "STOP_REQUESTED"} if manual else {"RUNNING"})
                or value["prior_state"] != task.get("claim_prior_state")
                or task.get("agent_retired") or "claim_basis_sha256" not in task):
            raise TaskGraphError("release_claim requires the original unbound RUNNING claim")
        if startup:
            # 使用既有受池保护的 release_claim 原子操作；仅这条路径保留真实已创建的历史，
            # 绝不将它标记为 definitely_not_created 或授予旧实例业务绑定。
            proof = value["evidence_sha256"]
            if (task.get("native_creation_host") != "codex"
                    or task.get("agent_ref") or value["previous_sha256"] != task["claim_basis_sha256"]
                    or not isinstance(proof, str) or not re.fullmatch(r"[0-9a-f]{64}", proof)):
                raise TaskGraphError("startup recovery requires the original unbound Codex claim")
            task.setdefault("acceptance_evidence", []).append(_startup_marker(
                {"claim_sha256": value["previous_sha256"], "evidence_sha256": proof},
                STARTUP_RECOVERY_PREFIX if task["task_type"] == "writer" else ROLE_RECOVERY_PREFIX))
        else:
            _confirmed_uncreated(task, {key: value[key] for key in ("previous_sha256", "outcome")})
        if manual:
            withdrawal = task.setdefault("withdrawal", {"prior_state": state, "reason": "Original PM reviewed native terminal startup"})
            withdrawal["confirmation"] = {key: value[key] for key in ("outcome", "previous_sha256", "evidence_sha256")}
            task["state"] = "WITHDRAWN"
        else:
            task["state"] = value["prior_state"]
        return
    if name in {"confirm_stop", "confirm_uncreated"}:
        if state != "STOP_REQUESTED":
            raise TaskGraphError("stop confirmation requires STOP_REQUESTED")
        if name == "confirm_stop":
            _confirmed_stop(task, value)
        else:
            _confirmed_uncreated(task, value)
        task["withdrawal"]["confirmation"] = copy.deepcopy(value)
        task["state"] = "WITHDRAWN"
        return
    if state in WITHDRAWAL_STATES or state not in PENDING | {"FAILED"} and not active(task):
        raise TaskGraphError("withdrawn or delivered task is closed; a changed request needs a new task")
    if name == "withdraw":
        _fields(value, {"reason"}, "withdraw")
        _source(value["reason"], "withdraw.reason")
        # 领取已经占槽，即便创建超时或绑定失败也不能直接撤销。保留此刻原记录
        # SHA 供已有 release 对照 claim 回执；绑定过的实例必须取得同一 ID 的停止观察。
        task["withdrawal"] = {"reason": value["reason"], "prior_state": state}
        task["state"] = "STOP_REQUESTED" if active(task) or "agent_ref" in task else "WITHDRAWN"
        return
    if task.get("agent_retired") or state == "FAILED":
        raise TaskGraphError("revision requires a pending task or its active original agent")
    if name == "revise":
        explicit_message = isinstance(value, dict) and "message" in value
        _fields(value, {"set", "source", "message"} if explicit_message else {"set", "source"}, "revise")
        _source(value["source"], "revise.source")
        if explicit_message and value["message"] != value["source"]:
            raise TaskGraphError("revision native message must match the explicitly observed revision source")
        fields = value["set"]
        if not isinstance(fields, dict) or not fields or set(fields) - REVISION_FIELDS:
            raise TaskGraphError("revise requires a changed implementation contract within the same ownership")
        _protect_startup_history(task, fields)
        change = hashlib.sha256(json.dumps(fields, sort_keys=True, ensure_ascii=False,
                                           separators=(",", ":")).encode("utf-8")).hexdigest()
        # 已消费的消息重放不产生新修订，也不回滚新版。相同来源对应
        # 不同合同补丁时明确拒绝，不将其冒充重复执行。
        revisions = [{"source": task.get("revision_source"), "change_sha256": task.get("revision_change_sha256")},
                     *task.get("revision_history", [])]
        # 旧 source 只是业务批准或回执来源，可合法跨次复用。仅新协议显式
        # 关联的原生消息绑定唯一修订；不能把普通自然语言或批准引用推断成消息 ID。
        consumed = [revision for revision in revisions
                    if revision["source"] == value["source"] and revision.get("change_sha256")]
        if consumed:
            if any(revision.get("change_sha256") == change for revision in consumed):
                return
            raise TaskGraphError("revision source was already consumed by a different amendment")
        if all(task.get(key) == entry for key, entry in fields.items()):
            raise TaskGraphError("revise requires a changed implementation contract within the same ownership")
        from lib.harness.dispatch.document_projection import assess
        assess(task, fields)
        for key, entry in fields.items():
            if key == "controlled_document_projection":
                continue
            if key == "goal":
                _source(entry, "goal")
            elif not isinstance(entry, list) or not entry:
                raise TaskGraphError(f"revised {key} must be a non-empty array")
            else:
                for item in entry:
                    if key == "verification_commands":
                        validate_command(item, "verification command")
                    else:
                        _source(item, key)
        task.update(copy.deepcopy(fields))
        record_revision(task, value["source"])
        if explicit_message:
            task["revision_change_sha256"] = change
        return
    _receipt(task, value, {"delivery_source", "ack_source"})
    if not active(task) or "revision_ack" in task:
        raise TaskGraphError("revision acknowledgment requires the active original instance and is single-use")
    task["revision_ack"] = copy.deepcopy(value)


def reopen_changed_review(task, previous, new_scope):
    """只在实际受审范围改变后续用原 Full Reviewer；显式冻结与原生检查点共用此迁移。"""
    # 旧普通 QA 记录可沿用此前已存在的 PM 冻结值。失败／失效前的实际范围
    # 独立于本次图 SHA 和 Reviewer 轮次，因此单纯领取、失败、重复请求不能制造差异。
    old_scope = previous.get("qa_result_scope") or previous.get("qa_scope_fingerprint")
    if (task["task_type"] != "qa" or task["workflow_level"] != "Full" or task["state"] not in {"FAILED", "DECLARED"}
            or not task.get("revision_result") or not task.get("agent_ref") or task.get("agent_retired")
            or not old_scope or old_scope == new_scope):
        return False
    # 新范围在现有 Writer barrier、受审文件与批准校验后才能成立。保留失败
    # 证据来源、同一实例和原批准；清掉旧轮回执，交付必须重新确认最新版。
    prior = task["revision_result"]
    task.setdefault("acceptance_evidence", []).append(
        f"QA 第 {prior['revision']} 版返工前回报：{prior['source']}")
    record_revision(task, task["revision_source"])
    task.pop("qa_failed_pack_fingerprint", None)
    task["state"] = "DECLARED"
    return True


def ordinary_operations(task, operations):
    """在旧操作解释之前识别修订结果，保留 settle、QA 等既有证据核验与独占语义。"""
    fields = operations.get("set", {})
    if not isinstance(fields, dict):
        raise TaskGraphError("task.set must be an object")
    _protect_startup_history(task, fields, operations.get("append"))
    state = fields.get("state")
    if "state" in fields and not isinstance(state, str):
        raise TaskGraphError("task state must be a string")
    if isinstance(state, str) and state in WITHDRAWAL_STATES:
        raise TaskGraphError("withdrawal state requires its explicit operation")
    if task["state"] in WITHDRAWAL_STATES:
        # 已领取但未绑定时，唯一有助于安全释放的补写是找回实际已创建实例。
        if (task["state"] == "STOP_REQUESTED" and set(operations) == {"set"}
                and set(fields) == {"agent_ref"} and "agent_ref" not in task):
            return operations
        raise TaskGraphError("withdrawal blocks delivery and ordinary task updates")
    if "claim_basis_sha256" in task and "agent_ref" not in task and state is not None:
        raise TaskGraphError("unbound claimed task requires claim, release_claim or withdrawal")
    if "claim_basis_sha256" in task and active(task):
        add = operations.get("append", {})
        # 已经过任务池实际准入的运行任务，后续修订只能保持原所有权。
        # 不允许普通 update 暗中扩大或改换冲突边界，否则原件丢失后无法用
        # 领取时持久化的锁范围安全隔离其他任务。
        if any(key in fields and fields[key] != task.get(key) or isinstance(add, dict)
               and key in add and (not isinstance(add[key], list)
                                   or any(value not in task.get(key, []) for value in add[key]))
               for key in ("owned_paths", "semantic_locks")):
            raise TaskGraphError("active claimed task cannot change its registered ownership or semantic locks")
    if "task_revision" not in task:
        # 已确认发给实例的旧 3.x 合同，其后第一次行为修改也必须进入显式修订。
        # 追加实际验收证据保留原语义；同值更新不凭空制造一个新的修订号。
        behavior = REVISION_FIELDS - {"acceptance_evidence"}
        additions = operations.get("append", {})
        # 旧记录在创建实例与绑定 ID 之间也已占用；此时新行为同样不能冒用
        # 刚发出的旧包。是否有新版领取基线只影响恢复，不影响合同版本边界。
        if (active(task)
                and (any(key in fields and fields[key] != task.get(key) for key in behavior)
                     or isinstance(additions, dict) and any(
                         key in additions and isinstance(additions[key], list)
                         and any(item not in task.get(key, []) for item in additions[key]) for key in behavior))):
            raise TaskGraphError("changing a dispatched implementation contract requires revise")
        if "revision_result" in operations:
            raise TaskGraphError("revision_result requires an existing task revision")
        return operations
    if "append" in operations and not isinstance(operations["append"], dict):
        raise TaskGraphError("task.append must be an object")
    proof = operations.get("revision_result")
    changes = {key: value for key, value in operations.items() if key != "revision_result"}
    if (set(fields) - {"state", "agent_ref", "agent_retired", "handoff_assessment"}
            or "documents" in changes or set(changes.get("append", {})) - {"acceptance_evidence"}):
        raise TaskGraphError("changed contract requires a separate explicit revise operation")
    # 依据任务类型识别实际结果。附加证据不能把 RUNNING→READY 包装成结算，
    # 否则仍在运行的实例可在同一补丁里放掉写锁。
    outcome = (state == "FAILED" or delivery_complete(task["task_type"], state)
               or state == "QA" and task["task_type"] == "writer")
    result_operations = {"settle", "accept_foundation", "accept_request", "accept_batch", "record_qa_fail"}
    returns_result = outcome or bool(changes.keys() & result_operations)
    # 第一次领取及确定未创建的释放仍由既有协议完成；已经绑定的实例不得借
    # RUNNING→READY 或 FAILED→RUNNING 绕过新版结果回执再进入另一轮。
    initial_claim = task["state"] in PENDING and not task.get("revision_result")
    unbound_release = active(task) and "agent_ref" not in task and state in PENDING
    foundation_next = (task.get("foundation_receipt") and "qa_result_scope" not in task and task["state"] in PENDING
                       and state in {"RUNNING", "QA"} and task["task_type"] == "qa")
    if not returns_result:
        start = initial_claim and state in PENDING | ({"RUNNING", "QA"} if task["task_type"] == "qa" else {"RUNNING"})
        if ("revision_result" in operations or "append" in changes
                or state is not None and not (start or unbound_release or foundation_next)):
            raise TaskGraphError("ordinary state updates cannot reopen a revised task")
        return changes
    if (not active(task) or task.get("agent_retired") or "revision_ack" not in task
            or not isinstance(proof, dict) or not (state or changes.keys() & result_operations)):
        raise TaskGraphError("revised result requires current original acknowledgment and active task")
    _receipt(task, proof, {"source"})
    if task.get("revision_result") == proof:
        raise TaskGraphError("duplicate revision result")
    task["revision_result"] = copy.deepcopy(proof)
    return changes


def handoff_task(task):
    """回执属于 PM 记录。交给同一实例的完整实现合同保留修订号/来源，确认前后内容一致。"""
    omitted = CLAIM_FIELDS | {"pm_exception", "pm_return_sha256", "qa_result_scope", "qa_failed_pack_fingerprint",
                              "qa_failure_receipt", "qa_batch", "qa_batch_receipts", "qa_batch_parent"}
    if active(task) or task["state"] in PENDING:
        omitted = omitted | {"revision_ack", "revision_result"}
    result = {key: value for key, value in task.items() if key not in omitted}
    if _startup_markers(task.get("acceptance_evidence")):
        result["acceptance_evidence"] = [item for item in task["acceptance_evidence"]
                                         if not isinstance(item, str) or not item.startswith(RECOVERY_PREFIXES)]
    return result


def _exception_paths(task, values):
    from lib.harness.task_graph.fields import string_list, safe_relative_path
    paths = string_list(values, "PM paths")
    if (not paths or len(set(paths)) != len(paths)
            or any(safe_relative_path(item, "PM path") != item or item not in task["owned_paths"]
                   for item in paths)):
        raise TaskGraphError("PM paths must name exact distinct Writer files")
    return sorted(paths)


def _validate_legacy_exception(task, history):
    from lib.delivery import writer_native_receipts as native
    from lib.harness.dispatch import admission_cli as dispatch

    if task["task_type"] != "writer" or task.get("native_creation_host") != "codex":
        raise TaskGraphError("PM execution requires the original Codex Writer")
    if "pm_return_sha256" in task:
        dispatch._sha(task["pm_return_sha256"])
    if "pm_exception" not in task:
        return
    proof = dispatch._object(task["pm_exception"], {"pm_id", "request_id", "task_id", "revision",
        "paths", "released_claim_sha256", "scope_sha256", "user_event_sha256"}, "PM execution")
    dispatch._sha(proof["scope_sha256"])
    dispatch._sha(proof["user_event_sha256"])
    if (task["state"] != "RUNNING" or task.get("agent_ref") or task.get("agent_retired")
            or not isinstance(proof["pm_id"], str) or not re.fullmatch("codex:" + native.CODEX_THREAD_ID, proof["pm_id"])
            or (task["request_id"], task["id"]) != (proof["request_id"], proof["task_id"])
            or type(proof["revision"]) is not int or proof["revision"] != task.get("task_revision", 0)
            or not history or proof["released_claim_sha256"] != history[-1]["claim_sha256"]
            or proof["paths"] != _exception_paths(task, proof["paths"])):
        raise TaskGraphError("PM execution must match the recovered Writer, revision and paths")
