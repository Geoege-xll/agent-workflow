"""CLI、HTTP 与 stdio MCP 共用的输入、错误和组件版本合同。"""

from __future__ import annotations

import json
import math
from pathlib import Path
import re

from .contracts import HOSTS

PROTOCOL_VERSION = 2
ROOT = Path(__file__).resolve().parent.parent
VERSION_PATTERN = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?")


def service_version() -> str:
    """发行版本必须来自包内唯一版本源，缺文件不能冒充兼容版本。"""
    try:
        version = (Path(__file__).resolve().parent / "VERSION").read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ValueError("独立配置服务版本文件缺失，请使用完整配置服务包") from exc
    if not VERSION_PATTERN.fullmatch(version):
        raise ValueError("独立配置服务版本文件无效")
    return version


def service_error(exc):
    """只传递核心定义的恢复字段，不把原始异常正文、文件正文或令牌拼进响应。"""
    code = getattr(exc, "code", "invalid_request")
    if code == "partial_failure":
        result = {"saved": False, "partial_failure": True,
                  "error": {"code": code, "message": "部分原生文件保存未完成，请检查逐项结果及恢复文件"}}
        payload = getattr(exc, "result", {})
        for key in ("results", "recovery", "cleanup_pending", "effect", "published"):
            if isinstance(payload, dict) and key in payload:
                result[key] = payload[key]
            elif hasattr(exc, key):
                result[key] = getattr(exc, key)
        # 命名空间曾被改动与曾出现可见性空隙是核心提供的独立事实，不能从
        # published、逐项状态或 partial_failure 推断。仅透传实际存在的 bool，
        # 保留明确 False；缺失或类型不符时不补默认值，也不把字符串转成真值。
        for key in ("namespace_touched", "temporary_visibility_gap"):
            value = payload[key] if isinstance(payload, dict) and key in payload else getattr(exc, key, None)
            if type(value) is bool:
                result[key] = value
        return 409, result
    if code == "conflict":
        return 409, {"error": {"code": code, "message": "原生配置已变化，请重新读取并预览"}}
    if code not in {"invalid_request", "unsupported_format"}:
        code = "invalid_request"
    return 400, {"error": {"code": code, "message": "请求或原生配置无效，请检查输入"}}


def parse_json(raw: bytes):
    """拒绝重复键、非有限数字和过深结构，防止不同层对同一输入产生歧义。"""
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("重复 JSON 字段")
            result[key] = value
        return result

    def invalid_constant(_value):
        raise ValueError("无效 JSON 数字")

    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique,
                           parse_constant=invalid_constant)
        pending = [(value, 0)]
        count = 0
        while pending:
            item, depth = pending.pop()
            count += 1
            if depth > 24 or count > 4096:
                raise ValueError("JSON 结构超限")
            if isinstance(item, dict):
                for key in item:
                    key.encode("utf-8", errors="strict")
                pending.extend((child, depth + 1) for child in item.values())
            elif isinstance(item, list):
                pending.extend((child, depth + 1) for child in item)
            elif isinstance(item, str):
                item.encode("utf-8", errors="strict")
            elif isinstance(item, float) and not math.isfinite(item):
                raise ValueError("无效 JSON 数字")
        return value
    except (UnicodeError, RecursionError, json.JSONDecodeError) as exc:
        raise ValueError("无效 JSON") from exc


def validate_location(host, project=None):
    """传输入口仅接受已知宿主和绝对项目路径；项目是否可用交给业务服务。"""
    if not isinstance(host, str) or host not in HOSTS:
        raise ValueError("未知宿主")
    if project is not None:
        if (not isinstance(project, str) or len(project) > 4096 or "\x00" in project
                or not Path(project).is_absolute() or ".." in Path(project).parts):
            raise ValueError("项目路径必须为不含上级跳转的绝对路径")
    return host, project
