"""Natural-language scope and confirmation matching."""

import json
import re

from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError


def _digest(value):
    return records.digest(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode())


# 只允许单一名称。限定、转述、条件或额外操作不能被吸收到 PM 填写的名称里。
_NAME = re.compile(r"[A-Za-z一-龥][A-Za-z0-9一-龥_.-]{0,63}")
_QUALIFIER = re.compile(
    r"示例|例子|举例|比如|例如|演示|引用|转述|原话|他说|她说|要求我|指令|这句话|任意文字|"
    r"仅|只|不要|不用|不可|不能|不许|不做|不动|不开发|不执行|别|勿|无需|禁止|暂|等我|等待|等到|等批准|等审批|待批准|待审批|批准后|通过后|确认后|同意后|允许后|"
    r"如果|假如|除非|是否|(?<=.)先|再|然后|之后|之前|前要|后删除|同时|顺便|以及|并且|(?<=.)和|或者|"
    r"讨论|考虑|建议|假设|可能|试试|可以吗|可否|怎么办|怎么做|吗$|呢$|的话|但是|而非|"
    r"^(?:实现|开发|追加|新增|修复|制作|添加|请|帮我|直接|立刻|马上|现在)"
)


def _single_deliverable(goal):
    return isinstance(goal, str) and bool(_NAME.fullmatch(goal)) and not _QUALIFIER.search(goal)


def _instructions(plan):
    """只生成完整可比对指令，不从用户消息中截词。复杂范围绑定唯一既有提案。"""
    tasks = plan["proposed"]["tasks"]
    if (not tasks or len({task["request_id"] for task in tasks}) != 1
            or plan["conflicts"] or "、" in plan["prototype_route"]):
        return ()
    task = tasks[0]
    goal = task.get("goal", "")
    # 首轮自然委托只对应一个可复述的业务交付。不得把引语、条件或否定
    # 塞入目标，再拼成似乎匹配的执行命令。技术路径、方案和验收仍冻结在快照中。
    if (any(item["task_type"] != "writer" or item.get("goal") != goal
            or item.get("output_contracts") != [goal] for item in tasks)
            or not _single_deliverable(goal)):
        return ()
    append = plan["user_message"] == "确认追加"
    route = plan["prototype_route"]
    verbs = ("追加", "追加实现", "追加开发") if append else ("实现", "开发", "添加", "新增", "修复")
    if route == "仅制作原型":
        verbs = ("追加制作",) if append else ("制作",)
    # 自然语序只改变动词位置和礼貌用语，不删除用户限定词或额外分句。
    suffix = "，" + route if route else ""
    phrases = {verb + goal + suffix for verb in verbs}
    if route == "仅制作原型":
        phrases.add(("追加" if append else "") + "只做" + goal + "原型")
    elif route == "先做原型再开发":
        phrases.add(("追加" if append else "") + "先做" + goal + "原型，验收后再开发")
    elif route == "直接开发":
        phrases.add(("追加" if append else "") + "直接开发" + goal)
    elif append:
        phrases.update(("把" + goal + "也加上", "继续追加" + goal))
    else:
        phrases.update(("把" + goal + "做出来", "开始实现" + goal))
    return tuple(prefix + phrase + end for phrase in phrases
                 for prefix in ("", "请", "请直接", "帮我", "请帮我", "立即", "现在", "请立即", "请现在", "马上", "请马上") for end in ("", "。", "！"))


def _inception_reply(plan):
    parts = ["确认立项"]
    if plan["prototype_route"]:
        parts.append(plan["prototype_route"])
    if plan["conflicts"]:
        parts.append("按已说明的冲突安排执行")
    return "，".join(parts)


def _responses(plan):
    # 已有立项快照的简短回复只对紧邻的同一提案有效。兼容旧版确认语，
    # 但不将一条泛指性“按方案执行”解释为从未预览的首轮授权。
    # 路线及冲突分别需要用户明确选择。两者并存时不能只确认其中之一。
    if plan["conflicts"]:
        replies = [_inception_reply(plan)]
    elif plan["prototype_route"]:
        replies = [_inception_reply(plan), plan["prototype_route"]]
    else:
        replies = _ordinary_replies(plan)
    return tuple(text + end for text in replies for end in ("", "。"))


def _ordinary_replies(plan):
    append = plan["user_message"] == "确认追加"
    verb = "追加" if append else "实施"
    replies = [plan["user_message"], "确认立项", "按已讨论方案" + verb,
               "按已讨论的方案" + verb, "按以上方案" + verb, "按这个方案" + verb]
    replies.extend("按" + subject + "方案" + action
                   for subject in ("之前讨论的", "刚才讨论的", "以上几轮讨论的", "已讨论的")
                   for action in ((verb, "继续追加") if append else (verb, "执行", "开始开发")))
    replies.extend("按" + subject + "方案" + action
                   for subject in ("", "刚才的", "刚才讨论的", "已讨论的", "这个", "上述", "之前的")
                   for action in (("追加", "继续追加") if append else ("执行", "实施", "开始开发", "开发")))
    return replies


_RENEWAL = "Full re-verification: "


def renewal_source(task):
    markers = [line for line in task.get("input_contracts", []) if isinstance(line, str) and line.startswith(_RENEWAL)]
    if not markers:
        return None
    if len(markers) != 1:
        raise TaskGraphError("ambiguous re-verification source")
    source = records.decode(markers[0][len(_RENEWAL):])
    if not isinstance(source, dict) or not isinstance(source.get("record"), str):
        raise TaskGraphError("invalid re-verification source")
    return source
