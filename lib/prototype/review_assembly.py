"""从已捕获的项目和工具字节装配当前离线评审包4，不读取或发布文件。"""
from __future__ import annotations

import html
import posixpath
import re

from lib.documents.prototype_targets import inject_source_targets, json_bytes
from lib.documents.safe_documents import normalized_relative


LEGACY_TOOL_ASSETS = ("index.html", "workspace.css", "workspace.js", "feedback.css", "feedback.js", "page-shell.js")
V3_TOOL_ASSETS = LEGACY_TOOL_ASSETS + ("review-state.js", "review-camera.js", "THIRD_PARTY_NOTICES.txt")
# 不可变包4必须永久使用发布时的九项名单；活动源5的工具升级不得使历史包失效。
V4_TOOL_ASSETS = V3_TOOL_ASSETS


def _assemble(context: dict, files: dict[str, bytes], tools: dict[str, bytes], navigation: list[dict]) -> dict[str, bytes]:
    result = dict(tools)
    selected = {page["path"] for page in context["pages"]}
    for path, body in files.items():
        target = "project/" + normalized_relative(path).as_posix()
        if path in selected:
            from lib.documents.prototype_file_entry import strip_entry
            # 新原稿的file入口不能递归进入历史离线派生包；仍先按原字节定位，
            # 再移除唯一精确标签。无标签4装配字节及资产名单保持原合同。
            source = strip_entry(inject_source_targets(path, body)).decode("utf-8")
            bridge = posixpath.relpath("tool/page-shell.js", posixpath.dirname(target))
            addition = '<script src="' + html.escape(bridge, quote=True) + '" data-prototype-review-bridge="4"></script>'
            matches = list(re.finditer(r"</body\s*>", source, re.I))
            if len(matches) != 1: raise ValueError("具体页面必须有唯一 body 结束标签")
            source = source[:matches[0].start()] + addition + source[matches[0].start():]
            body = source.encode("utf-8")
        result[target] = body
    result["index.html"] = _render_index(context, navigation, tools["tool/index.html"], format_version=4)
    return result


def _render_index(context: dict, navigation: list[dict], template: bytes, *, format_version: int) -> bytes:
    """纯字节入口投影：生成当前4，归档检查只用冻结工具核对原入口，不落盘。"""
    asset_names = LEGACY_TOOL_ASSETS if format_version == 2 else V3_TOOL_ASSETS if format_version == 3 else V4_TOOL_ASSETS
    boot = {"schema_version": format_version, "context": context, "pages": navigation}
    # JSON 是非执行数据；转义 '<' 防止业务标签中的 </script> 结束数据元素。
    encoded = json_bytes(boot).decode("utf-8")
    for char, replacement in (("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e"), ("\u2028", "\\u2028"), ("\u2029", "\\u2029")):
        encoded = encoded.replace(char, replacement)
    source = template.decode("utf-8")
    for name in asset_names:
        if name != "index.html":
            source = source.replace('"' + name + '"', '"tool/' + name + '"')
    if 'id="prototype-review-data"' in source: raise ValueError("工具模板不能预带评审数据")
    source = source.replace("</head>", '<script type="application/json" id="prototype-review-data">' + encoded + '</script></head>', 1)
    return source.encode("utf-8")
