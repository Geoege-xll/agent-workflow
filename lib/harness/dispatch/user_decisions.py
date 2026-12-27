"""真实宿主输入与被冻结的业务决定关联；执行代次仍由会话状态管理。"""
import re
import shlex
import unicodedata

from lib.hosts.native_questions import Answer
from lib.runtime.record_io import json_digest
from lib.runtime.contracts import require
from lib.harness.dispatch.session_authorization_question import DecisionMismatch


def _normalized(text):
    return unicodedata.normalize("NFKC", text).strip().casefold()


# 保守拒绝是最后一道安全边界，不是自然语言批准器。真实用户输入的意图由 PM
# 解释，运行时只接受已冻结的对象及原生事件。不能由词语命中推导授权范围。
_WITHDRAWN = re.compile(r"^(?:请你|请|我决定|我|先|暂时)?(?:撤回|取消)|"
                        r"^(?:please )?(?:withdraw|revoke|cancel)\b", re.I)
_WAITING = re.compile(r"(?:等待|等)(?:我|用户)(?:确认|批准)|"
                      r"^(?:先等等|不同意|不行|拒绝|暂不|no\b|not yet\b)|"
                      r"(?:先|暂时)(?:别|不要)(?:开工|执行)|\b(?:hold off|wait for approval)\b", re.I)
_CONDITIONAL = re.compile(r"^(?:如果|假如|条件是|前提是|if\b|unless\b)|"
                          r"(?:确认|批准)后再开工|\bprovided that\b", re.I)
_DISCUSSION = re.compile(r"^(?:请|帮我)?(?:先)?(?:讨论|解释|考虑|研究|能否|是否|如何|怎么|为什么|请问|"
                         r"can you explain|what\b|how\b|why\b|discuss\b)", re.I)
# Explicit write limits are interpreted by the PM. If a restriction cannot be
# enforced by the task's typed boundary, require a separately confirmed scope.
_WRITE_LIMIT = re.compile(r"(?:仅|只|只能|限于|不(?:要|得|允许)?)(?:修改|编辑|写入|改动)|"
                          r"(?:only|do not|don't) (?:edit|modify|write|change)", re.I)
_READ_ONLY = re.compile(r"(?:仅|只)(?:只读|分析|咨询|讨论)|只读(?:复验|分析|咨询)", re.I)
_HIGH_IMPACT = re.compile(r"\bgit\s+(?:push|reset\s+--hard|clean\s+-[a-z]*f)|\brm\s+-[a-z]*r[a-z]*f|"
                          r"\b(?:deploy|publish|release|drop\s+(?:database|table)|sudo)\b|\bcurl\s+[^;]*(?:-X\s+(?:POST|PUT|DELETE)|--data)", re.I)


def _negative(text):
    return bool(_WITHDRAWN.search(text) or _WAITING.search(text) or _CONDITIONAL.search(text))


def _unresolved(text):
    return (not text or _negative(text) or _DISCUSSION.search(text)
            or text.endswith(("?", "？")) or text.startswith(('"', "'", "“", "‘", ">", "`")))


def _after(event, anchor):
    if anchor == event["current"]:
        return []
    found = False
    result = []
    for key, value in event.get("input_history", ()):
        if key == anchor:
            found = True
        elif found and key != event["current"]:
            result.append((key, value))
    if not found:
        raise DecisionMismatch("missing original user decision anchor")
    return result


def _matched_control(controls, key, value):
    control = (controls or {}).get(key)
    if control is None:
        return None
    require(control.get("event", {}).get("current") == key and control["event"].get("input") == value
            and control.get("action") in {"cancel", "pause", "resume"} and isinstance(control.get("task"), str),
            "invalid recorded user control decision")
    return control


def _deny_intervening(event, anchor, specs=(), *, controls=None):
    ids = {spec["id"] for spec in specs}
    for key, value in _after(event, anchor):
        control = _matched_control(controls, key, value)
        if control is not None and control["task"] not in ids:
            continue
        if (control and control["action"] in {"cancel", "pause"}
                or value is None or isinstance(value, Answer) and value.label == "暂不执行"
                or isinstance(value, str) and _negative(_normalized(value))):
            raise DecisionMismatch("intervening refusal, withdrawal or conditional authorization; freeze the new decision")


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


def authorize(event, proposal, specs, *, plan=None, controls=None):
    anchor = proposal["anchor"]
    linked = anchor != event["current"]
    _deny_intervening(event, anchor, specs, controls=controls)
    if proposal.get("requires_linked_decision") and not linked:
        raise DecisionMismatch("changed business scope requires a new linked decision")
    confirmation = proposal.get("independent_confirmation")
    risky = high_impact(specs)
    if risky and not (confirmation and all(spec.get("additional_business_confirmation") for spec in specs)):
        raise DecisionMismatch("high-impact commands require a separate frozen business decision")
    # 此标记是独立问答协议的一部分。使用它的答案须匹配真实
    # 展示与范围；其他自然语言由原 PM 解释，不能杜撰语义凭据。
    tagged_reply = event["direct"] and event["input"].startswith("确认此项业务决定 ")
    if risky or proposal.get("cancelled_revision") or tagged_reply or (confirmation and not event["direct"]):
        if not confirmation:
            raise DecisionMismatch("missing frozen independent business question")
        if not linked:
            raise DecisionMismatch("independent business decision requires a later native answer")
        if event["direct"]:
            if (proposal.get("unique_pending") is False or event.get("previous") != anchor
                    or event["input"] != confirmation["reply"]
                    or json_digest(confirmation["prompt"]) not in event.get("displayed_questions", ())):
                raise DecisionMismatch("require the displayed frozen business question and its exact linked answer")
        # Native structured answers are independently paired by _actor.
        return dict(kind="independent", anchor=anchor, scope=proposal["digest"],
                    action="authorize", confirmation=confirmation,
                    display=json_digest(confirmation["prompt"]) if event["direct"] else None)
    if not event["direct"]:
        if not linked:
            raise DecisionMismatch("native answer requires a previously frozen proposal")
        if proposal.get("question_version", 1) < 2 and proposal.get("unique_pending") is False:
            raise DecisionMismatch("legacy native answer requires a unique pending proposal")
        return dict(kind="native_selection", anchor=anchor, scope=proposal["digest"],
                    action="authorize", question=event.get("question"))
    # 当前轮已冻结的委托拥有自己的原生事件；只有跨轮普通答复才需要
    # 唯一关联待决问题。同轮范围竞争仍由提案登记的 anchor 检查拒绝。
    if linked and proposal.get("unique_pending") is False:
        raise DecisionMismatch("ambiguous pending proposal; clarify the affected scope")
    text = _normalized(event["input"])
    if _unresolved(text):
        raise DecisionMismatch("current native user input does not authorize this frozen scope")
    if any(spec.get("paths") for spec in specs) and _READ_ONLY.search(text):
        raise DecisionMismatch("read-only input cannot authorize a Writer")
    if (_WRITE_LIMIT.search(text) and any(spec.get("paths") and spec.get("ui") not in
                                        ("prototype_only", "prototype_first") for spec in specs)):
        raise DecisionMismatch("explicit write restriction requires a frozen scope confirmation")
    if not linked and plan and plan.get("output_file") and "new_file" not in event:
        raise DecisionMismatch("existing output requires explicit overwrite authorization")
    # The explicit PM authorization operation supplies the interpretation of
    # ordinary free text. Native provenance authenticates the text, not its
    # meaning or the PM's interpretation. Record that source distinctly.
    return dict(kind="pm_interpretation", anchor=anchor, scope=proposal["digest"], action="authorize")


def direct_ready(event, proposal, specs, *, plan=None):
    try:
        authorize(event, proposal, specs, plan=plan)
    except DecisionMismatch:
        return False
    return True


def control(event, task, action, *, tasks):
    require(event.get("direct"), "task control requires native human instruction")
    text = _normalized(event["input"])
    require(text and not _DISCUSSION.search(text) and not text.endswith(("?", "？"))
            and not (action == "resume" and _negative(text)),
            "current native user input does not authorize this task control")
    return dict(kind="pm_interpretation", action=action, scope=task["approval"]["digest"],
                anchor=event["current"])


def visual(event):
    require(event.get("direct") and not _unresolved(_normalized(event["input"])),
            "current native user input does not confirm visual acceptance")


def receipt(event):
    return {key: value for key, value in event.items() if key not in ("input_history", "prior_anchors", "displayed_questions")}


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


def verify_context(snapshot, approval, record):
    """Check the recorded authority mode against the actual frozen event and scope."""
    event = approval["event"]
    context = event.get("decision_context")
    if context is None:
        return  # Previously issued approvals predate the typed interpretation record.
    group = approval.get("batch")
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
            require(event.get("previous") == context["anchor"] and event.get("input") == confirmation["reply"]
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


def current(event, approval, *, controls=None):
    key = approval["key"]
    if key == event["current"]:
        return
    # Verify the original anchor even on a technical retry. Include the latest
    # event as well: a withdrawal is effective before a new Writer is reserved.
    values = _after(event, key) + [(event["current"], next((value for fingerprint, value in
              event.get("input_history", ()) if fingerprint == event["current"]), None))]
    for fingerprint, value in values:
        control = _matched_control(controls, fingerprint, value)
        if control is not None:
            if control["task"] != approval["scope"]["id"]:
                continue
            if control["action"] != "cancel":
                continue  # A pause preserves approval; resume has its own consumed event.
            raise DecisionMismatch("original business decision was withdrawn; new authorization required")
        if isinstance(value, str) and _WITHDRAWN.search(_normalized(value)):
            raise DecisionMismatch("original business decision was withdrawn; new authorization required")
