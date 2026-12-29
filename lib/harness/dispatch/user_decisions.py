"""PM 登记用户决定。只校验决定类型、来源、范围和原件，不判读自然语言。"""
import hashlib
import re
import shlex

from lib.harness.dispatch.task_admission import decision_key
from lib.runtime.record_io import json_digest
from lib.runtime.contracts import Fault, require, TaskGraphError


_HIGH_IMPACT = re.compile(r"\bgit\s+(?:push|reset\s+--hard|clean\s+-[a-z]*f)|\brm\s+-[a-z]*r[a-z]*f|"
                          r"\b(?:deploy|publish|release|drop\s+(?:database|table)|sudo)\b|\bcurl\s+[^;]*(?:-X\s+(?:POST|PUT|DELETE)|--data)", re.I)


def architecture_decision(proposal):
    """返回同一冻结提案中需要独立明确决定的架构正文对象。"""
    targets = {path: hashlib.sha256(body.encode()).hexdigest()
               for path, body in proposal["scope"].get("drafts", {}).items()
               if path.rsplit("/", 1)[-1] == "ARCHITECTURE.md"}
    return dict(scope=proposal["digest"], targets=targets) if targets else None


def has_architecture_draft(spec):
    return any(path.rsplit("/", 1)[-1] == "ARCHITECTURE.md" for path in spec.get("drafts", {}))


def high_impact(specs):
    # This is a conservative command-risk veto, never evidence of user intent.
    # Git global arguments are parsed as such before inspecting its subcommand.
    for spec in specs:
        for command in spec.get("commands", []):
            if _HIGH_IMPACT.search(command):
                return True
            try:
                words = shlex.split(command)
            except ValueError:
                return True
            for index, word in enumerate(words):
                if word.rsplit("/", 1)[-1] != "git":
                    continue
                index += 1
                while index < len(words) and words[index].startswith("-"):
                    index += 2 if words[index] in {"-C", "-c", "--git-dir", "--work-tree", "--namespace"} else 1
                if _HIGH_IMPACT.search("git " + " ".join(words[index:])):
                    return True
    return False


def kind(specs):
    if high_impact(specs) or any(spec.get("additional_business_confirmation") for spec in specs):
        return "high_impact"
    if any(has_architecture_draft(spec) for spec in specs):
        return "architecture"
    if any(spec.get("standards_exceptions") for spec in specs):
        return "protected"
    return "ordinary"


def register(pm, proposal, decision, document=None):
    scope = proposal["digest"]
    key = decision_key(decision, scope, proposal["decision_kind"])
    require(decision["outcome"] == "approve", "explicit user approval required", code=Fault.AUTHORIZATION)
    require(document == proposal.get("architecture_decision"),
            "architecture decision differs from frozen document target", code=Fault.AUTHORIZATION)
    context = dict(kind="pm_record", action="authorize", scope=scope, decision=decision)
    if document:
        context["architecture_decision"] = document
    return dict(actor=pm, current=key, decision_context=context)


def current(approval, *, controls=None):
    for row in (controls or {}).values():
        if (row.get("task") == approval["scope"]["id"] and row.get("approval") == approval["key"]
                and row.get("action") in ("cancel", "withdraw", "refuse")):
            raise TaskGraphError("original user decision withdrawn", code=Fault.AUTHORIZATION)


def receipt(event):
    return {k: v for k, v in event.items() if k not in ("input_history", "prior_anchors", "displayed_questions", "display_history")}


def business_basis(snapshot):
    scope = dict(snapshot["scope"])
    scope.pop("revision", None)
    basis = {key: value for key, value in snapshot.items() if key not in ("digest", "scope")}
    return dict(basis, scope=scope)


def seal(snapshot, event, *, batch=None):
    # 业务指纹排除执行修订号，其余范围与原先受保护输入全部冻结。原始输入及审批键独立于执行代次。
    basis = business_basis(snapshot)
    record = dict(scope_sha256=json_digest(basis), basis=basis, snapshot=snapshot["digest"],
                  input=receipt(event), batch=batch)
    return dict(record, sha256=json_digest(record))


def authorize(event, proposal, specs, *, document_decision):
    """Reconstruct a historical dedicated architecture receipt for projection checks only."""
    from lib.skills.confirmation_questions import independent_confirmation
    confirmation = proposal.get("independent_confirmation", {})
    reasons = confirmation.get("reasons", [])
    require(specs == [proposal["scope"]] and document_decision
            and document_decision == architecture_decision(proposal)
            and "架构正文" in reasons and confirmation == independent_confirmation(proposal, reasons=reasons),
            "architecture decision differs from historical question")
    context = dict(kind="independent", action="authorize", scope=proposal["digest"], anchor=proposal["anchor"],
                   confirmation=confirmation, architecture_decision=document_decision)
    if event.get("direct"):
        display = json_digest(confirmation["prompt"])
        require(display in event.get("displayed_questions", ()) and event.get("previous")
                and event["current"] != proposal["anchor"] and event.get("input"),
                "missing historical architecture display")
        context.update(display=display, display_anchor=event["previous"])
        if event["input"] != confirmation["reply"]:
            context["kind"] = "pm_interpretation"
    verify_context(proposal, dict(event=dict(event, decision_context=context)), dict(snapshot=proposal["digest"]))
    return context


def verify_context(snapshot, approval, record):
    """Check the recorded authority mode against the actual frozen event and scope."""
    event = approval["event"]
    context = event.get("decision_context")
    if context is None:
        return  # Previously issued approvals predate the typed interpretation record.
    group = approval.get("batch")
    if context.get("kind") == "pm_record":
        scope = group["digest"] if group else record["snapshot"]
        proposal = dict(digest=scope, decision_kind=kind([snapshot["scope"]]),
                        architecture_decision=architecture_decision(snapshot))
        expected = register(snapshot["pm"], proposal, context.get("decision"), context.get("architecture_decision"))
        require(all(event.get(k) == v for k, v in expected.items()), "user decision differs from frozen scope")
        return
    # Only previously sealed receipts use the legacy native question format.
    require(event.get("actor") == snapshot["pm"] and context.get("action") == "authorize"
            and context.get("scope") == (group["digest"] if group else record["snapshot"])
            and bool(context.get("anchor")) and (not group or context["anchor"] == group["anchor"]),
            "business decision original actor or object differs")
    mode = context.get("kind")
    if mode == "pm_interpretation":
        require(event.get("direct") is True and isinstance(event.get("input"), str),
                "missing original PM-interpreted human input")
        return
    require(mode in {"native_selection", "independent"} and context["anchor"] != event["current"],
            "invalid business decision authority source")
    if mode == "independent":
        confirmation = context.get("confirmation", {})
        require(isinstance(confirmation, dict) and isinstance(confirmation.get("question"), dict)
                and isinstance(confirmation.get("prompt"), str) and isinstance(confirmation.get("reply"), str),
                "missing original frozen business question")
        if event.get("direct") is True:
            require(event.get("previous") == context.get("display_anchor", context["anchor"])
                    and event.get("input") == confirmation["reply"]
                    and context.get("display") == json_digest(confirmation["prompt"]),
                    "original independent business answer differs")
            return
        require(event.get("question_original") == confirmation["question"], "original native question differs")
    question = event.get("question_original")
    options = question.get("options") if isinstance(question, dict) else None
    require(event.get("direct") is False and isinstance(options, list) and bool(options)
            and isinstance(options[0], dict)
            and event.get("question") == json_digest(question)
            and event.get("selection") == options[0].get("label")
            and (mode == "independent" or context.get("question") == event["question"]),
            "invalid original native selection")


def verify(snapshot, approval):
    record = approval.get("decision")
    if record is None:
        require(approval["event"].get("decision_context", {}).get("kind") != "pm_record",
                "missing sealed PM decision")
        return  # 原生旧批准仍由冻结快照和当前任务执行约束核验。
    require(isinstance(record, dict) and record.get("sha256") == json_digest({k: v for k, v in record.items() if k != "sha256"})
            and record.get("scope_sha256") == json_digest(record.get("basis"))
            and record.get("input") == receipt(approval["event"]) and record.get("batch") == approval.get("batch"),
            "invalid frozen business decision")
    verify_context(snapshot, approval, record)
    if "inherited_from" not in approval:
        require(record == seal(snapshot, approval["event"], batch=approval.get("batch")),
                "business decision scope changed")
    else:
        # 只有现有经核准的内置原型检查器迁移入口会生成 inherited_from；禁止 CLI 提供此字段。
        original = record["basis"]
        current = business_basis(snapshot)
        execution = {"commands", "skill_commands", "qa_skill_commands"}
        require(record["snapshot"] == approval["inherited_from"] and
                {key: value for key, value in original.items() if key != "scope"} ==
                {key: value for key, value in current.items() if key != "scope"} and
                {key: value for key, value in original["scope"].items() if key not in execution} ==
                {key: value for key, value in current["scope"].items() if key not in execution},
                "invalid technical execution lineage")


def verify_document_decision(approval):
    """正文投影复用原生批准的冻结范围及原件，不以输入界面形式判断授权。"""
    record = approval.get("decision")
    event = approval.get("event", {})
    context = event.get("decision_context", {})
    require(isinstance(record, dict) and isinstance(record.get("basis"), dict)
            and approval.get("key") and event.get("current") == approval["key"]
            and context.get("kind") in {"pm_record", "pm_interpretation", "native_selection", "independent"},
            "architecture text needs an explicit proposal, scope and independent review")
    basis = record["basis"]
    snapshot = dict(basis, scope=approval["scope"], digest=approval["digest"])
    require(all(approval.get(key) == value for key, value in snapshot.items())
            and json_digest({key: value for key, value in snapshot.items() if key != "digest"}) == snapshot["digest"],
            "architecture approval does not match its frozen snapshot")
    verify(snapshot, approval)
    document = context.get("architecture_decision")
    if context["kind"] == "pm_record":
        require(document and document == architecture_decision(snapshot),
                "architecture decision differs from frozen document target")
        return
    require(context["anchor"] != event["current"] and
            (document is None or document == architecture_decision(snapshot)),
            "architecture decision differs from frozen document target")
    from lib.skills.confirmation_questions import independent_confirmation
    confirmation = context.get("confirmation", {})
    reasons = confirmation.get("reasons", [])
    # 旧批准可能没有单列正文摘要，但真实独立正文问答包含整个冻结正文。
    # 通用任务封存原样有效，仅凭它不能授予正文投影权。
    require("架构正文" in reasons and confirmation == independent_confirmation(
        dict(snapshot, anchor=context["anchor"], question_version=confirmation.get("version", 2)), reasons=reasons),
        "architecture decision differs from frozen independent question; require explicit body confirmation")
    if context["kind"] == "pm_interpretation":
        require(event.get("previous") == context.get("display_anchor", context["anchor"])
                and context.get("display") == json_digest(confirmation["prompt"])
                and event["input"].strip(),
                "architecture decision lacks original displayed question")
    else:
        require(context["kind"] == "independent" or event.get("question_original") == confirmation["question"],
                "architecture decision requires independent confirmation")
