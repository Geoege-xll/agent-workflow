"""维护弹窗和旧版已封存决定的原题还原。新提案不生成原生问题。"""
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
    # 旧冻结问题照原样核验；新正文问题直接提示自然语言确认。
    version = proposal.get("question_version", 2)
    architecture = "架构正文" in reasons and version >= 3
    natural_reply = architecture and not {"高影响操作", "撤销后重新授权"}.intersection(reasons)
    instruction = "请明确决定是否批准以上完整架构正文和范围，可以用自然语言回答。" if natural_reply else "回复：" + answer
    prompt = "请独立确认以下业务决定（" + "、".join(reasons) + "）：\n" + json.dumps(
        details, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n" + instruction
    if architecture and version >= 4:
        # Same body after refusal is a different question, even on the free-text display route.
        prompt += "\n[本次提案 " + tag + "]"
    question = _host_question(proposal["pm"].partition(":")[0], anchor, digest,
                              "确认架构正文" if architecture else "确认业务决定", prompt,
                              "确认架构正文" if architecture else "确认此项业务决定",
                              "批准以上冻结对象和范围。", "保留提案，等待明确决定。", version=2)
    result = dict(reasons=reasons, prompt=prompt, reply=answer, question=question)
    if architecture:
        result["version"] = version
    return result


# Kept for the historical session_authorization_question import surface.
def question_for(plan, proposal):
    return proposal.get("native_question")


def batch_question_for(pm, anchor, digest, goals, append, *, version=1):
    return None
