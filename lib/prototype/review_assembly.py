"""从已捕获的项目和工具字节重建历史离线评审包，不读取或发布文件。"""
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


def _assemble_v2(context: dict, files: dict[str, bytes], tools: dict[str, bytes], navigation: list[dict]) -> dict[str, bytes]:
    result = dict(tools)
    selected = {page["path"] for page in context["pages"]}
    for path, body in files.items():
        target = "project/" + normalized_relative(path).as_posix()
        if path in selected:
            source = body.decode("utf-8")
            bridge = posixpath.relpath("tool/page-shell.js", posixpath.dirname(target))
            addition = '<script src="' + html.escape(bridge, quote=True) + '" data-prototype-review-bridge></script>'
            matches = list(re.finditer(r"</body\s*>", source, re.I))
            if len(matches) != 1: raise ValueError("具体页面必须有唯一 body 结束标签")
            source = source[:matches[0].start()] + addition + source[matches[0].start():]
            body = source.encode("utf-8")
        result[target] = body
    boot = {"schema_version": 2, "context": context, "pages": navigation}
    # JSON 是非执行数据；转义 '<' 防止业务标签中的 </script> 结束数据元素。
    encoded = json_bytes(boot).decode("utf-8")
    for char, replacement in (("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e"), ("\u2028", "\\u2028"), ("\u2029", "\\u2029")):
        encoded = encoded.replace(char, replacement)
    source = tools["tool/index.html"].decode("utf-8")
    for name in LEGACY_TOOL_ASSETS:
        if name != "index.html":
            source = source.replace('"' + name + '"', '"tool/' + name + '"')
    if 'id="prototype-review-data"' in source: raise ValueError("工具模板不能预带评审数据")
    source = source.replace("</head>", '<script type="application/json" id="prototype-review-data">' + encoded + '</script></head>', 1)
    result["index.html"] = source.encode("utf-8")
    return result


def _assemble_v3(context: dict, files: dict[str, bytes], tools: dict[str, bytes], navigation: list[dict]) -> dict[str, bytes]:
    """冻结旧 v3 装配语义；新工具白名单变化不能影响既有包的只读验证。"""
    return _assemble_source_bundle(context, files, tools, navigation, format_version=3, asset_names=V3_TOOL_ASSETS)


def _assemble(context: dict, files: dict[str, bytes], tools: dict[str, bytes], navigation: list[dict]) -> dict[str, bytes]:
    return _assemble_source_bundle(context, files, tools, navigation, format_version=4, asset_names=V4_TOOL_ASSETS)


def _assemble_source_bundle(context: dict, files: dict[str, bytes], tools: dict[str, bytes], navigation: list[dict], *, format_version: int, asset_names: tuple) -> dict[str, bytes]:
    result = dict(tools)
    selected = {page["path"] for page in context["pages"]}
    for path, body in files.items():
        target = "project/" + normalized_relative(path).as_posix()
        if path in selected:
            from lib.documents.prototype_file_entry import strip_entry
            # 新原稿的file入口不能递归进入历史离线派生包；仍先按原字节定位，
            # 再移除唯一精确标签。旧无标签2/3/4装配字节及资产名单保持原合同。
            source = strip_entry(inject_source_targets(path, body)).decode("utf-8")
            bridge = posixpath.relpath("tool/page-shell.js", posixpath.dirname(target))
            addition = '<script src="' + html.escape(bridge, quote=True) + '" data-prototype-review-bridge="' + str(format_version) + '"></script>'
            matches = list(re.finditer(r"</body\s*>", source, re.I))
            if len(matches) != 1: raise ValueError("具体页面必须有唯一 body 结束标签")
            source = source[:matches[0].start()] + addition + source[matches[0].start():]
            body = source.encode("utf-8")
        result[target] = body
    boot = {"schema_version": format_version, "context": context, "pages": navigation}
    # JSON 是非执行数据；转义 '<' 防止业务标签中的 </script> 结束数据元素。
    encoded = json_bytes(boot).decode("utf-8")
    for char, replacement in (("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e"), ("\u2028", "\\u2028"), ("\u2029", "\\u2029")):
        encoded = encoded.replace(char, replacement)
    source = tools["tool/index.html"].decode("utf-8")
    for name in asset_names:
        if name != "index.html":
            source = source.replace('"' + name + '"', '"tool/' + name + '"')
    if 'id="prototype-review-data"' in source: raise ValueError("工具模板不能预带评审数据")
    source = source.replace("</head>", '<script type="application/json" id="prototype-review-data">' + encoded + '</script></head>', 1)
    result["index.html"] = source.encode("utf-8")
    return result
