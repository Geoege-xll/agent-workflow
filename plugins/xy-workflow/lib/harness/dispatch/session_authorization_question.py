"""Optional native question receipts. Unlinked text and generic tool output never vote."""

from dataclasses import dataclass
import re

from lib.harness.dispatch.task_admission import _digest
from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError


class DecisionMismatch(TaskGraphError):
    """User input did not decide this proposal. Distinct from a technical failure."""


@dataclass(frozen=True)
class Answer:
    question: str
    label: str
    call_id: str


def _host_question(host, anchor, digest, header, prompt_text, confirm_label, confirm_desc, decline_desc):
    options = [dict(label=confirm_label, description=confirm_desc),
               dict(label="暂不执行", description=decline_desc)]
    if host == "claude":
        return dict(header=header, question=prompt_text, options=options, multiSelect=False)
    return dict(id="decision_" + _digest([anchor, digest])[:32],
                header=header, question=prompt_text, options=options)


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
    return _host_question(host, proposal["anchor"], proposal["digest"], *spec)


def batch_question_for(pm, anchor, digest, goals, append):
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
        "保留提案，先讨论或调整任务拆分。",
    )


def _object(value):
    if isinstance(value, str):
        try:
            decoded = records.decode(value)
            if isinstance(decoded, dict):
                return decoded
        except (ValueError, TaskGraphError, RecursionError):
            pass
    return {}


class CodexQuestions:
    """Observe the built-in synchronous tool in a verified PM rollout only.

    An async acknowledgement, pasted JSON, a custom/MCP tool or a free-form tool
    result cannot attest a selection. The proposal also checks the full question
    and both options, including the private, scope-bound native question ID.
    """
    def __init__(self, owner, identities):
        self.owner = owner
        self.identities = identities
        self.pending = None
        self.synchronous = True

    def observe(self, row, item, turn):
        kind = item.get("type")
        if kind in ("function_call", "custom_tool_call") and item.get("name") in (
                "request_user_input", "request_user_input_async", "send_message_to_user_async"):
            # Acknowledging an asynchronous prompt is not evidence that a linked
            # answer will be available. A fresh verified pair is required.
            self.synchronous = False
            self.pending = None
        if kind not in ("function_call", "function_call_output"):
            return None
        cid = item.get("call_id")
        if not isinstance(cid, str) or not cid:
            return None
        key = ("question_tool_" + kind, cid)
        duplicate = key in self.identities
        self.identities.add(key)
        trusted = (turn and item.get("turn_id", turn) == turn and item.get("thread_id", self.owner) == self.owner
                   and not any(obj.get(k) for obj in (row, item)
                               for k in ("source", "sender", "agent_id", "origin", "is_meta", "is_error")))
        if kind == "function_call":
            if item.get("name") != "request_user_input" or item.get("namespace") not in (None, "functions"):
                return None
            self.identities.add(("question_call", cid))
            if (duplicate or ("question_tool_function_call_output", cid) in self.identities
                    or not trusted or not re.fullmatch(r"call_[a-zA-Z0-9_-]{1,200}", cid)):
                self.pending = None
                return Answer("", "", cid)
            self.pending = (cid, turn, item)
            return None
        if ("question_call", cid) not in self.identities:
            return None
        self.synchronous = False
        call, self.pending = self.pending, None
        if duplicate or not trusted or not call or call[:2] != (cid, turn):
            return Answer("", "", cid)
        args = _object(call[2].get("arguments"))
        choices = args.get("questions")
        if (set(args) == {"questions"} and isinstance(choices, list) and len(choices) == 1
                and isinstance(choices[0], dict) and isinstance(choices[0].get("id"), str)
                and isinstance(choices[0].get("options"), list) and len(choices[0]["options"]) >= 2):
            question = choices[0]
            answers = _object(item.get("output"))
            for option in question.get("options") or []:
                if not isinstance(option, dict) or not isinstance(option.get("label"), str):
                    break
                if answers == {"answers": {question["id"]: {"answers": [option["label"]]}}}:
                    self.synchronous = True
                    return Answer(_digest(question), option["label"], cid)
        return Answer("", "", cid)


class ClaudeQuestions:
    """Observe Claude Code's built-in synchronous AskUserQuestion tool in a verified PM transcript."""

    def __init__(self, owner, identities):
        self.owner = owner
        self.identities = identities
        self.pending = {}
        self.synchronous = True

    def clear(self):
        self.pending.clear()

    def _trusted(self, row):
        if (row.get("session_id", self.owner) != self.owner
                or any(row.get(k) for k in ("agentId", "agent_id", "sender", "source",
                                            "isSynthetic", "is_meta", "isMeta"))):
            return False
        if "entrypoint" in row and row.get("entrypoint") != "cli":
            return False
        if "userType" in row and row.get("userType") != "external":
            return False
        return True

    def observe_assistant(self, row, valid_main):
        if not valid_main:
            return
        blocks = row["message"].get("content")
        if not isinstance(blocks, list):
            return
        for block in blocks:
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            if block.get("name") != "AskUserQuestion":
                continue
            cid = block.get("id")
            if not isinstance(cid, str) or not cid or len(cid) > 200:
                continue
            key = ("claude_question_call", cid)
            duplicate = key in self.identities
            self.identities.add(key)
            if (duplicate or ("claude_question_result", cid) in self.identities
                    or not self._trusted(row)):
                self.pending.pop(cid, None)
                continue
            inp = block.get("input")
            choices = inp.get("questions") if isinstance(inp, dict) else None
            if (isinstance(inp, dict) and set(inp) == {"questions"}
                    and isinstance(choices, list) and len(choices) == 1
                    and isinstance(choices[0], dict)
                    and isinstance(choices[0].get("question"), str) and choices[0]["question"]
                    and isinstance(choices[0].get("options"), list) and len(choices[0]["options"]) >= 2):
                self.pending[cid] = (row["uuid"], row.get("promptId"), choices[0])

    def observe_user(self, row, valid_main):
        blocks = row.get("message", {}).get("content")
        if not isinstance(blocks, list):
            return None
        matched = None
        for block in blocks:
            if not isinstance(block, dict) or block.get("type") != "tool_result":
                continue
            cid = block.get("tool_use_id")
            if not isinstance(cid, str) or ("claude_question_call", cid) not in self.identities:
                continue
            res_key = ("claude_question_result", cid)
            duplicate = res_key in self.identities
            self.identities.add(res_key)
            entry = self.pending.pop(cid, None)
            if (duplicate or not valid_main or not self._trusted(row) or not entry
                    or block.get("is_error", False) is not False):
                return Answer("", "", cid)
            asst_uuid, prompt_id, question = entry
            if (row.get("sourceToolAssistantUUID") != asst_uuid
                    or row.get("parentUuid") != asst_uuid
                    or (prompt_id and row.get("promptId") != prompt_id)):
                return Answer("", "", cid)
            tur = row.get("toolUseResult")
            answers = tur.get("answers") if isinstance(tur, dict) else None
            q_text = question["question"]
            if isinstance(answers, dict) and set(answers) == {q_text}:
                selected = answers[q_text]
                for option in question.get("options") or []:
                    if not isinstance(option, dict) or not isinstance(option.get("label"), str):
                        break
                    if selected == option["label"]:
                        matched = Answer(_digest(question), option["label"], cid)
                        break
                else:
                    return Answer("", "", cid)
            else:
                return Answer("", "", cid)
        return matched
