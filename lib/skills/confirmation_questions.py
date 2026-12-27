"""依产品确认策略产生原生弹窗中的提案文案。"""
import json

from lib.runtime.record_io import json_digest as _digest


def _host_question(host, anchor, digest, header, prompt_text, confirm_label, confirm_desc, decline_desc, *, version=1):
    options = [dict(label=confirm_label, description=confirm_desc),
               dict(label="暂不执行", description=decline_desc)]
    if host == "claude":
        if version >= 2:
            prompt_text += " [范围 " + _digest([anchor, digest]) + "]"
        return dict(header=header, question=prompt_text, options=options, multiSelect=False)
    return dict(id="decision_" + _digest([anchor, digest])[:32],
                header=header, question=prompt_text, options=options)


def independent_confirmation(proposal, *, reasons):
    """One explicit decision for the immutable object, with its own native answer."""
    if not reasons:
        return None
    scope = proposal["scope"]
    anchor, digest = proposal["anchor"], proposal["digest"]
    # Include the concrete decision objects, not a PM-supplied confirmation label.
    details = dict(scope=scope, frozen={key: proposal[key] for key in (
        "exception_gates", "exception_directories", "solution_gates", "prototype_sha256",
        "prototype_dependencies", "standards_adapter_sha256") if key in proposal})
    tag = _digest([anchor, digest, reasons])
    answer = "确认此项业务决定 " + tag
    prompt = "请独立确认以下业务决定（" + "、".join(reasons) + "）：\n" + json.dumps(
        details, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n" + "回复：" + answer
    question = _host_question(proposal["pm"].partition(":")[0], anchor, digest,
                              "确认业务决定", prompt, "确认此项业务决定",
                              "批准以上冻结对象和范围。", "保留提案，等待明确决定。", version=2)
    return dict(reasons=reasons, prompt=prompt, reply=answer, question=question)


def question_for(plan, proposal):
    """Offer a host-native synchronous confirmation question for an ordinary or UI-route proposal."""
    host = proposal["pm"].partition(":")[0]
    if (host not in ("codex", "claude") or plan["needs_solution"]
            or plan["business_question"] or plan["exception_gates"] or plan["external_sources"]):
        return None
    goal = proposal["scope"]["goal"]
    if not goal.isprintable() or len(goal) > 100:
        return None
    route = plan["prototype_route"]
    if plan["reverify"]:
        spec = ("确认只读复验", f"是否按上述范围只读复验「{goal}」？",
                "确认只读复验", "按已说明的范围执行只读复验。", "保留提案，先讨论或调整范围。")
    elif plan["consultation"]:
        spec = ("确认只读咨询", f"是否按上述范围只读分析「{goal}」（不修改代码）？",
                "确认只读咨询", "仅只读分析现状并给出建议，不修改任何代码或文件。", "暂不分析，先继续讨论。")
    elif route == "直接开发":
        spec = ("确认直接开发", f"是否按上述范围立项「{goal}」（直接开发，不做原型）？",
                "确认立项（直接开发）", "沿用现有样式按上述范围直接开发。", "保留提案，改为先做原型或继续讨论。")
    elif route == "仅制作原型":
        spec = ("确认制作原型", f"是否按上述范围立项「{goal}」（仅制作原型）？",
                "确认仅制作原型", "先按上述范围制作高保真原型供验收。", "保留提案，先讨论或调整范围。")
    elif route == "先做原型":
        spec = ("确认先做原型", f"是否按上述范围立项「{goal}」（先做原型，验收后再开发）？",
                "确认先做原型", "先制作原型，验收通过后再进入生产开发。", "保留提案，改为直接开发或继续讨论。")
    else:
        action = "追加" if proposal["scope"].get("append") else "立项"
        spec = ("确认" + action, f"是否按上述范围{action}「{goal}」？",
                "确认" + action, "按已说明的范围执行。", "保留提案，先讨论或调整范围。")
    return _host_question(host, proposal["anchor"], proposal["digest"], *spec, version=proposal.get("question_version", 1))


def batch_question_for(pm, anchor, digest, goals, append, *, version=1):
    """Offer a host-native synchronous confirmation question for an ordered ordinary batch."""
    host = pm.partition(":")[0]
    if host not in ("codex", "claude"):
        return None
    verb = "追加" if append else "立项"
    shown = "、".join(goals[:3]) + (f" 等 {len(goals)} 项" if len(goals) > 3 else "")
    if not shown.isprintable() or len(shown) > 100:
        shown = f"共 {len(goals)} 项任务"
    return _host_question(
        host, anchor, digest,
        "确认全部" + verb,
        f"是否按上述范围全部{verb}（{shown}）？",
        "确认全部" + verb,
        f"按已说明的范围一次性{verb}全部 {len(goals)} 项任务。",
        "保留提案，先讨论或调整任务拆分。", version=version,
    )
