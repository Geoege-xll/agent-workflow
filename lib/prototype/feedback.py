"""原型反馈的只读准备、封闭协议与真实来源复核，不承担修订或批准。"""

from __future__ import annotations

import json
from pathlib import Path
import re
from urllib.parse import urlencode

from lib.documents import prototype_review as review
from lib.documents.prototype_handoff import check_feedback, compact_handoff
from lib.documents.prototype_targets import FeedbackError, _json_bytes, _unique_object, _object, MAX_FEEDBACK_BYTES

MARKDOWN_PAYLOAD_HEADING = "## Agent Workflow Feedback Payload"
NOTICE = "本结果仅为用户修订输入；当前文字是浏览器摘录，建议文字是修改提案，没有可信已批准基线。不会自动修改文件或授予批准。"


def parse_feedback(raw: bytes) -> dict:
    """在执行任何文件来源核验前拒绝超限、重复键和非标准 JSON 数字。"""
    if not isinstance(raw, bytes) or len(raw) > MAX_FEEDBACK_BYTES:
        raise FeedbackError("反馈文件超过 1 MiB 限额")
    # Markdown 是同一封闭协议的运输包装。只接受固定标题和唯一 json 围栏，
    # 摘要既不能再携带第二份机器输入，也不能靠近似标题制造解释歧义。
    try:
        decoded = raw.decode("utf-8", errors="strict")
        wrapper = None
        if not decoded.lstrip().startswith("{"):
            lines = decoded.splitlines()
            if lines.count(MARKDOWN_PAYLOAD_HEADING) != 1:
                raise FeedbackError("Markdown 必须包含唯一固定机器载荷标题")
            index = lines.index(MARKDOWN_PAYLOAD_HEADING) + 1
            while index < len(lines) and not lines[index].strip(): index += 1
            fences = [i for i, line in enumerate(lines) if re.match(r"^\s*(`{3,}|~{3,})", line)]
            if index >= len(lines) or lines[index] != "```json" or len(fences) != 2 or fences[0] != index or lines[fences[1]] != "```":
                raise FeedbackError("Markdown 仅允许标题后单个 fenced JSON 机器载荷")
            decoded = "\n".join(lines[index + 1:fences[1]])
            wrapper = (lines, index, fences[1])
        value = json.loads(decoded, object_pairs_hook=_unique_object,
                           parse_constant=lambda _: (_ for _ in ()).throw(FeedbackError("反馈不得含非标准 JSON 数字")))
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise FeedbackError("反馈不是有效的 UTF-8 JSON 对象") from exc
    version = value.get("schema_version") if isinstance(value, dict) else None
    if type(version) is not int or version not in (4, 5):
        raise FeedbackError("反馈仅支持当前版本4或5；旧意见保留原件，不导入当前任务")
    _object(value, {"schema_version", "review", "anchors", "items"}, "反馈")
    if wrapper is not None:
        lines, start, end = wrapper
        if any(line.strip() for line in lines[:start] if line != MARKDOWN_PAYLOAD_HEADING) or any(line.strip() for line in lines[end + 1:]):
            raise FeedbackError("反馈4/5 Markdown仅允许固定标题和单个JSON围栏")
    return value


# 来源捕获归装配域所有；保留公开名称供既有Python调用者复用。
capture_review = review.capture_review


def prepare_review(root: str | Path, adapter: str, plan: str, request_id: str,
                   pages: list[str] | None = None, *, data_dir: str | Path | None = None) -> dict:
    """将固定工具与选定业务页面装配成用户级私有离线快照，不写项目。"""
    review.require_external_data_dir(root, data_dir)
    tool, tools = review.capture_tool()
    context, _, files, navigation = capture_review(root, adapter, plan, request_id, pages, tool=tool, data_dir=data_dir)
    if data_dir is None:
        from lib.documents.prototype_file_entry import entry_present, mounted_store
        if any(entry_present(files[p["path"]]) for p in context["pages"]):
            data_dir = mounted_store(root, context["prototype_root"])
    published = review.publish_bundle(context, files, tools, navigation, data_dir=data_dir)
    review_url = (Path(published["bundle_path"]) / "index.html").as_uri() + "#" + urlencode({"page": navigation[0]["name"]})
    return {"status": "ready", "context": context, "review_url": review_url, **published}


def validate_feedback(root: str | Path, adapter: str, feedback: dict, *,
                      data_dir: str | Path | None = None) -> dict:
    """重算权威输入并按稳定节点交接；意见字样和哈希相等都不授予修订/批准权限。"""
    # 公开 Python API 与 CLI 使用同样的限额和封闭字段，不信任调用方已做前端校验。
    if len(_json_bytes(feedback)) > MAX_FEEDBACK_BYTES:
        raise FeedbackError("反馈文件超过 1 MiB 限额")
    if isinstance(feedback, dict) and type(feedback.get("schema_version")) is int and feedback["schema_version"] in (4, 5):
        from lib.documents.prototype_handoff import check_review_reference
        reference = check_review_reference(feedback.get("review"))
        data_dir = review.request_data_dir(root, reference["request_id"], data_dir,
                                           review_id=reference["review_id"], live=feedback["schema_version"] == 5, adapter=adapter)
    if isinstance(feedback, dict) and type(feedback.get("schema_version")) is int and feedback["schema_version"] == 5:
        # 活动源只读取独立live元数据，不把旧不可变包或最新服务指针当作来源身份。
        from lib.documents.prototype_live import validate_live_feedback
        return validate_live_feedback(root, adapter, feedback, data_dir=data_dir)
    if isinstance(feedback, dict) and type(feedback.get("schema_version")) is int and feedback["schema_version"] == 4:
        return _validate_feedback_v4(root, adapter, feedback, data_dir=data_dir)
    raise FeedbackError("反馈仅支持当前版本4或5；旧意见保留原件，不导入当前任务")


def _validate_feedback_v4(root, adapter, envelope, *, data_dir=None):
    """先解析当前项目的真实包，再重读来源；短引用不提供任何可信源数据。"""
    _object(envelope, {"schema_version", "review", "anchors", "items"}, "反馈")
    context = review.resolve_review_reference(root, envelope["review"], data_dir=data_dir)
    if adapter != context["adapter"]: raise FeedbackError("反馈适配器与显式选择不一致")
    pages = [page["path"] for page in context["pages"]]
    check_feedback(envelope, pages)
    current, metadata, files, navigation = capture_review(root, adapter, context["plan_source"],
            context["request_id"], pages, tool=context["tool"], format_version=4,
            data_dir=data_dir, historical_pages={page["path"]: page["dependency_fingerprint"] for page in context["pages"]})
    review.validate_bundle(context, data_dir=data_dir, source_files=files, navigation=navigation, format_version=4)
    if current != context:
        raise FeedbackError("反馈绑定已过期或来源不匹配；请保留原意见并重新准备评审")
    return compact_handoff(envelope, current, metadata)
