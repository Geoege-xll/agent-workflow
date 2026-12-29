"""冻结实际项目、业务范围和受保护输入。用户决定与提案分别登记。"""

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re

from lib.harness.dispatch import private_storage, native_evidence, task_admission, user_decisions
from lib.skills.exceptional_confirmation import question as business_question
from lib.harness.task_graph import records
from lib.harness.task_graph.fields import nonempty_string, paths_overlap, safe_relative_path, string_list
from lib.harness.task_graph.model import TaskGraphError
from lib.hosts import factory
from lib.runtime.safe_text import read_file
from lib.runtime.contracts import Fault, require
from lib.documents.closeout_projection import capture_closeout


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


_ROUTES = {"none", "direct", "prototype_only", "prototype_first", "accepted_prototype"}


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
    from lib.harness.qa.acceptance_retention import validate_contract
    validate_contract(task)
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


def _plan(task, snapshot):
    outputs = task.get("output_contracts", [task["goal"]])
    if not string_list(outputs, "output_contracts"):
        raise TaskGraphError("expected at least one deliverable")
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
    # A direct request naming one output must not silently recreate a user deletion.
    single_output = task.get("ui") == "direct" and task["paths"] == outputs == [output]
    return dict(output_file=output if single_output else None,
                exception_directories=snapshot.get("exception_directories", []),
                exception_gates=snapshot.get("exception_gates", []),
                business_question=snapshot.get("business_question", ""))


def _reply(plan):
    parts = []
    if plan["exception_directories"]:
        parts.append("确认目录范围 " + "、".join(plan["exception_directories"]))
    parts.extend("批准例外 " + gate for gate in plan["exception_gates"])
    return "，".join(parts) + plan["business_question"]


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


def restricted(proposal):
    # Legacy pending records may predate decision_kind. Their native prompts never
    # supply authority, but an explicit restriction must survive a technical retry.
    return (proposal.get("decision_kind") and proposal.get("authorization") == "needs_inception"
            or any(proposal.get(k) for k in (
                "cancelled_revision", "exception_gates", "scope_changes", "requires_linked_decision")))


def _freeze(root, pm, task, tasks):
    native_evidence._check_actor(root, pm, factory.packaged_host())
    validate_document_contract(root, task)
    snapshot = _snapshot(root, pm, task)
    prior = _prior_decisions(root, pm, task, snapshot, tasks)
    plan = _plan(task, snapshot)
    output = plan["output_file"]
    kind = user_decisions.kind([task])
    direct = (kind == "ordinary" and not snapshot.get("exception_gates")
              and tasks.get(task["id"], {}).get("status") != "cancelled")
    proposal = dict(snapshot, prior_decisions=prior, decision_kind=kind)
    if output:
        proposal["new_file"] = output if not os.path.lexists(root / output) else None
        direct = direct and bool(proposal["new_file"])
    if document := user_decisions.architecture_decision(snapshot):
        proposal["architecture_decision"] = document
    if summary := _reply(plan):
        proposal["decision_details"] = summary
    proposal["authorization"] = "direct" if direct else "needs_inception"
    return snapshot, proposal


def propose(root, pm, task, tasks=None):
    return _freeze(root, pm, task, tasks or {})[1]


def authorize(root, pm, task, proposal, tasks=None, *, decision=None, document_decision=None):
    """Recompute scope from the private proposal. Old questions have no authority."""
    snapshot, current = _freeze(root, pm, task, tasks or {})
    require(all(proposal.get(k) == v for k, v in snapshot.items())
            and current["prior_decisions"] == proposal.get("prior_decisions", {}),
            "project, proposal scope or decision sources changed")
    require(proposal.get("new_file") == current.get("new_file") or "new_file" not in proposal,
            "output changed since proposal")
    if decision is None:
        require(current["authorization"] == "direct" and not restricted(proposal),
                "explicit decision required for this scope", code=Fault.AUTHORIZATION)
        decision = native_evidence.ordinary_decision(root, pm, current["digest"])
    event = user_decisions.register(pm, current, decision, document_decision)
    if current.get("new_file"):
        event["new_file"] = current["new_file"]
    return dict(snapshot, prior_decisions=current["prior_decisions"], event=event, key=event["current"],
                decision=user_decisions.seal(snapshot, event))


def validate_document_contract(root, task):
    # 提案时可确定的文档契约错误应在消耗用户决定、派发与 QA 之前反馈；
    # 实际绑定仍捕获当前原件和冻结决定，正式关闭再校验投影及独立验收。
    decision = task.get("controlled_document_projection", {})
    if task.get("drafts") or not isinstance(decision, dict) or decision.get("change_type", "none") != "none":
        try:
            capture_closeout(root, task, proposed=True)
        except (OSError, KeyError, ValueError, TypeError) as exc:
            raise TaskGraphError(str(exc)) from exc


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
    native_evidence._check_actor(root, pm, factory.packaged_host())
    require(task.get("status") != "cancelled", "original user decision withdrawn", code=Fault.AUTHORIZATION)
    user_decisions.current(task["approval"], controls=controls)
