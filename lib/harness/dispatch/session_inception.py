"""会话立项。仅消费宿主用户事件，提案唯一性和消费防重放由会话事务落实。"""

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re

from lib.harness.dispatch import private_storage, native_evidence, session_confirmation, task_admission, user_decisions
from lib.harness.dispatch.session_authorization_question import DecisionMismatch
from lib.skills.confirmation_questions import question_for, independent_confirmation
from lib.skills.exceptional_confirmation import question as business_question
from lib.harness.task_graph import records
from lib.harness.task_graph.fields import nonempty_string, paths_overlap, safe_relative_path, string_list
from lib.harness.task_graph.model import TaskGraphError
from lib.hosts import factory
from lib.runtime.safe_text import read_file


def decision_gates(task: dict) -> dict[str, str]:
    """Bind each explicit solution decision ID and verbatim content to this request."""
    decisions = task.get("solution_decisions", [])
    if not isinstance(decisions, list):
        raise TaskGraphError("solution_decisions must be an array")
    if not decisions:
        return {}
    request = task.get("request_id")
    if task.get("task_type") != "writer" or not isinstance(request, str) or not request.strip():
        raise TaskGraphError("solution_decisions require a writer and a current request_id")
    gates = {}
    for decision in decisions:
        if not isinstance(decision, dict) or set(decision) != {"id", "content"}:
            raise TaskGraphError("solution_decisions entries require exactly id and content")
        key, content = decision["id"], decision["content"]
        if not isinstance(key, str) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", key) or key in gates:
            raise TaskGraphError("solution_decisions require unique canonical decision IDs")
        if not isinstance(content, str) or not content.strip():
            raise TaskGraphError("solution_decisions require non-empty decision content")
        binding = json.dumps([request, key, content], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        gates[key] = f"solution_approved:{key}@{hashlib.sha256(binding).hexdigest()}"
    return gates


_ROUTES = {"none": "", "direct": "直接开发", "prototype_only": "仅制作原型",
           "prototype_first": "先做原型再开发", "accepted_prototype": "验收原型并按方案开发"}


def _snapshot(root, pm, task):
    for name in ("id", "goal", "solution", "acceptance"):
        nonempty_string(task.get(name), name)
    if type(task.get("revision")) is not int or task["revision"] < 1:
        raise TaskGraphError("positive task revision required")
    if type(task.get("append", False)) is not bool:
        raise TaskGraphError("append must be a boolean")
    paths = string_list(task.get("paths"), "paths")
    for path in paths:
        safe_relative_path(path, "paths")
    ui = task.get("ui", "none")
    if not isinstance(ui, str) or ui not in _ROUTES:
        raise TaskGraphError("resolve the user prototype choice before admission")
    if ui in ("prototype_first", "prototype_only"):
        if (not any(path.lower().endswith(".html") for path in paths)
                or any((not path.lower().endswith(".html") and Path(path).name != "prototype.css")
                       or (root / path).is_dir() for path in paths)):
            raise TaskGraphError("prototype scope permits concrete HTML pages and the shared base stylesheet")
    snapshot = dict(project=[str(root), private_storage.node_identity(root)], pm=pm, scope=deepcopy(task))
    from lib.harness.dispatch import session_protected
    snapshot.update(session_protected.snapshot(root, task))
    if task.get("reverify") and (task.get("solution_consultation") or ui != "none" or paths or
            not task.get("inputs") or not task.get("commands") or task.get("role") != "xy-qa" or
            any(k in task for k in ("solution_decisions", "standards_exceptions", "additional_business_confirmation"))):
        raise TaskGraphError("read-only reverification cannot authorize implementation decisions")
    question = business_question(task, snapshot.get("exception_gates", []))
    if question:
        snapshot["business_question"] = question
    if "solution_decisions" in task:
        snapshot["solution_gates"] = decision_gates(dict(task, request_id=task.get("request_id", task["id"]), task_type="writer"))
    if ui == "accepted_prototype":
        page = safe_relative_path(task.get("prototype"), "prototype")
        if not page.lower().endswith(".html") or any(paths_overlap(page, path) for path in paths):
            raise TaskGraphError("production work must preserve the accepted prototype")
        body = read_file(root / page)
        if not body or not body.strip():
            raise TaskGraphError("empty prototype")
        snapshot["prototype_sha256"] = records.digest(body)
        adapter = task.get("adapter", "project.yaml")
        if (root / adapter).exists():
            from lib.harness.qa import session_delivery
            snapshot["prototype_dependencies"] = session_delivery.prototype_evidence(
                root, dict(task, ui="prototype_only", paths=[page]))
    elif task.get("prototype"):
        raise TaskGraphError("prototype reference requires user acceptance")
    return dict(snapshot, digest=task_admission._digest(snapshot))


def _plan(task, snapshot, prior=None):
    outputs = task.get("output_contracts", [task["goal"]])
    if not string_list(outputs, "output_contracts"):
        raise TaskGraphError("expected at least one deliverable")
    writer = dict(request_id=task.get("request_id", task["id"]), task_type="writer", goal=task["goal"], output_contracts=outputs)
    consultation = task.get("solution_consultation", False)
    drafts = task.get("drafts", {})
    if not isinstance(drafts, dict) or not all(isinstance(p, str) for p in drafts):
        raise TaskGraphError("drafts require approved document paths")
    architecture = any(Path(p).name == "ARCHITECTURE.md" for p in drafts)
    if architecture and (consultation or task.get("reverify") or task.get("ui") in ("prototype_only", "prototype_first")):
        raise TaskGraphError("architecture changes require production review")
    if consultation and (consultation is not True or task["paths"] or task.get("commands")
                         or not task.get("inputs") or task.get("task_type", "read_only") != "read_only"):
        raise TaskGraphError("consultation requires command-free, read-only inputs")
    if consultation and (snapshot.get("exception_gates") or task.get("solution_decisions") or task.get("ui", "none") != "none"):
        raise TaskGraphError("consultation cannot authorize an exception, solution or prototype")
    output = task["goal"]
    single_output = (task.get("role") == "xy-web" and task.get("ui") == "direct"
                   and re.fullmatch(r"[A-Za-z0-9一-龥][\w.-]{0,119}\.(?:html?|css|svg)", output, re.I)
                   and task["paths"] == outputs == [output] and not task.get("append")
                   and not any(task.get(k) for k in ("locks", "drafts", "solution_decisions", "document_paths"))
                   and task.get("controlled_document_projection", {}).get("change_type") == "none")
    return dict(output_file=output if single_output else None,
                business_question=snapshot.get("business_question", ""), reverify=task.get("reverify", False),
                exception_gates=snapshot.get("exception_gates", []),
                exception_directories=snapshot.get("exception_directories", []),
                consultation=consultation, external_sources=bool(task.get("skill_sources")),
                needs_solution=not consultation and bool(architecture or task.get("skill_sources") or
                    (task.get("solution_decisions") and not prior)),
                proposed=dict(tasks=[writer]), prototype_route=_ROUTES[task.get("ui", "none")],
                conflicts=[], user_message="确认追加" if task.get("append") else "确认添加任务")


def _reply(plan):
    if plan["reverify"]:
        return "确认只读复验"
    reply = task_admission._inception_reply(plan)
    if plan["consultation"]:
        reply = "确认追加只读咨询" if plan["user_message"] == "确认追加" else "确认只读咨询"
    elif plan["needs_solution"] or plan["exception_gates"] or plan["business_question"]:
        reply = "确认追加" if plan["user_message"] == "确认追加" else "确认立项"
    if plan["needs_solution"]:
        reply += "，同意上述方案"
    if (plan["needs_solution"] or plan["exception_gates"] or plan["business_question"]) and plan["prototype_route"]:
        reply += "，" + plan["prototype_route"]
    if plan["exception_directories"]:
        reply += "，确认目录范围 " + "、".join(plan["exception_directories"])
    return reply + "".join("，批准例外 " + gate for gate in plan["exception_gates"]) + plan["business_question"]


def _simple(plan):
    # 材料性决定和已验收原型必须先展示冻结提案。委托咨询不授予实施权。
    return not (plan["needs_solution"] or plan["exception_gates"] or plan["business_question"]
                or plan["prototype_route"] == _ROUTES["accepted_prototype"] or plan["external_sources"])


def independent_reasons(plan, task, *, cancelled=False):
    reasons = [label for label, applies in (
        ("实质方案", plan["needs_solution"]), ("受保护范围", plan["exception_gates"]),
        ("额外业务决定", plan["business_question"]), ("外部 Skill", plan["external_sources"]),
        ("已验收原型", plan["prototype_route"] == _ROUTES["accepted_prototype"]),
        ("高影响操作", user_decisions.high_impact([task])), ("撤销后重新授权", cancelled),
    ) if applies]
    return reasons


def register_confirmation(proposal, plan, *, cancelled=False):
    confirmation = independent_confirmation(proposal, reasons=independent_reasons(plan, proposal["scope"], cancelled=cancelled))
    if confirmation:
        # 已明确决定的材料性事项仍可由原 PM 在首次委托或自然语言
        # 答复中解释。保留完整的可选原生问答；高影响及撤销后的
        # 新授权则必须另行取得独立的业务决定。
        proposal["independent_confirmation"] = confirmation
        if cancelled or user_decisions.high_impact([proposal["scope"]]):
            proposal.update(authorization="needs_inception", inception_reply=confirmation["reply"])
        if proposal["pm"].startswith("claude:"):
            proposal["native_question"] = confirmation["question"]
    return confirmation


def _event(root, pm, plan, *, proposal=None):
    changed = proposal and proposal.get("scope_changes")
    confirmation = proposal and proposal.get("independent_confirmation")
    if proposal and (confirmation or proposal.get("cancelled_revision") or user_decisions.high_impact([proposal["scope"]])) and (
            confirmation != independent_confirmation(proposal, reasons=independent_reasons(
                plan, proposal["scope"], cancelled=proposal.get("cancelled_revision", False)))):
        raise DecisionMismatch("independent business question must be freshly registered")
    question = confirmation["question"] if confirmation else (
        question_for(plan, proposal) if proposal and proposal.get("native_question") and not changed else None)
    if question and proposal.get("native_question") and question != proposal["native_question"]:
        raise TaskGraphError("native question differs from frozen proposal")
    output = plan.get("output_file") if not changed and _simple(plan) else None
    if output and os.path.lexists(root / output):
        output = None
    return native_evidence._actor(root, pm, factory.packaged_host(),
                                  expected=() if proposal else None,
                                  question=question, output_file=output, include_history=proposal is not None)


def _prior_decisions(root, pm, task, snapshot, tasks):
    """Reuse only previously confirmed identical decisions in this private request."""
    required = snapshot.get("solution_gates")
    if not required:
        return {}
    sources = {}
    for name, other in sorted(tasks.items()):
        if name == task["id"] or other["status"] in {"cancelled", "paused", "stopping"}:
            continue
        if other.get("request_id", name) != task.get("request_id", task["id"]):
            continue
        approval = other["approval"]
        shared = approval.get("solution_gates", {})
        for key, gate in required.items():
            if key in shared and shared[key] != gate:
                raise TaskGraphError("conflicting solution decision in request")
            if shared.get(key) == gate and key not in sources:
                verify(root, pm, approval["scope"], approval)
                sources[key] = {k: approval[k] for k in ("key", "digest")}
    return sources if sources.keys() == required.keys() else {}


def propose(root, pm, task, tasks=None):
    snapshot = _snapshot(root, pm, task)
    prior = _prior_decisions(root, pm, task, snapshot, tasks or {})
    plan = _plan(task, snapshot, prior)
    event = _event(root, pm, plan)
    proposal = dict(snapshot, prior_decisions=prior, anchor=event["current"],
                    authorization="direct", inception_reply=_reply(plan), question_version=2)
    if not user_decisions.direct_ready(event, proposal, [task], plan=plan):
        proposal["authorization"] = "needs_inception"
    if not register_confirmation(proposal, plan) and pm.startswith("claude:") and (question := question_for(plan, proposal)):
        proposal["native_question"] = question
    return proposal


def check_anchor(proposal, event):
    anchor = proposal.get("anchor")
    if not anchor:
        raise DecisionMismatch("missing proposal anchor")
    if anchor == event["current"] or anchor in event.get("prior_anchors", ()):
        return
    raise DecisionMismatch("require a uniquely linked proposal or the original direct instruction; "
                           "check for intervening user decisions or changed native evidence")


def authorize(root, pm, task, proposal, tasks=None):
    """调用者必须提供会话存储中的提案，禁止使用请求自带的确认依据。"""
    snapshot = _snapshot(root, pm, task)
    if any(proposal.get(k) != v for k, v in snapshot.items()):
        raise TaskGraphError("project or proposal scope changed")
    prior = _prior_decisions(root, pm, task, snapshot, tasks or {})
    if proposal.get("prior_decisions", {}) != prior:
        raise TaskGraphError("decision sources changed since proposal")
    event = _event(root, pm, _plan(task, snapshot, prior), proposal=proposal)
    check_anchor(proposal, event)
    event["decision_context"] = user_decisions.authorize(
        event, proposal, [task], plan=_plan(task, snapshot, prior), controls=proposal.get("_controls"))
    return dict(snapshot, prior_decisions=prior, event=user_decisions.receipt(event), key=event["current"],
                decision=user_decisions.seal(snapshot, event))


def verify(root, pm, task, approval):
    """后续无关讨论不撤销已授权修订，撤销与实例代次由会话状态另行核对。"""
    snapshot = _snapshot(root, pm, task)
    if (not isinstance(approval, dict) or not isinstance(approval.get("event"), dict)
            or not approval.get("key") or approval["event"].get("current") != approval["key"]
            or any(approval.get(k) != v for k, v in snapshot.items())):
        raise TaskGraphError("request revision requires renewed inception")

    user_decisions.verify(snapshot, approval)
    if approval.get("inherited_from") and approval.get("decision"):
        # A technical lineage is valid only for the existing exact validator
        # relocation. A compatible business digest alone cannot approve a new
        # verification command or make a PM-supplied command authoritative.
        from lib.harness.qa.session_delivery import refresh_prototype_check
        original = dict(deepcopy(approval["decision"]["basis"]["scope"]), revision=task["revision"])
        if not refresh_prototype_check(root, pm, original) or original != task:
            raise TaskGraphError("invalid technical execution lineage")


def verify_current_decision(root, pm, task, tasks, *, controls=None):
    approval = task["approval"]
    # Old approvals preserve their human event without a separate business seal.
    # Use the same original anchor to check subsequent control without rewriting it.
    host = factory.packaged_host()
    owner = native_evidence._check_actor(root, pm, host)
    _, event = native_evidence.pm_inputs.latest_input(root, host, owner)
    user_decisions.current(event, approval, controls=controls)
