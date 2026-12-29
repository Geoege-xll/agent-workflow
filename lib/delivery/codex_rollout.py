"""Bounded JSONL projections for native Codex evidence."""

import hashlib
import re
from typing import NamedTuple

from lib.runtime import record_io as records
from lib.runtime.contracts import Fault, TaskGraphError


MAX_RECORD = 64 * 1024 * 1024
CHUNK = 64 * 1024
_IMAGE = re.compile(
    rb'(?:"image_url"\s*:\s*"data:image/[\w.+-]+;base64,|'
    rb'"type"\s*:\s*"base64"\s*,\s*"media_type"\s*:\s*"image/[\w.+-]+"\s*,\s*"data"\s*:\s*")[A-Za-z0-9+/]*\Z'
)
_BASE64 = re.compile(rb'[A-Za-z0-9+/]+')


class Record(NamedTuple):
    row: dict
    size: int
    sha256: str


def read_record(stream, remaining, *, source, prefix=None, limit=MAX_RECORD, compact=True):
    """Consume one physical row within a snapshot, returning None for an incomplete tail.

    Only inline Base64 image chunks inside non-decision tool outputs may be shortened in
    the in-memory projection. Both digests cover the original bytes, including the newline.
    The caller owns the stream and must discard the pending prefix on incomplete input.
    """
    start = stream.tell()
    digest = hashlib.sha256()
    body = bytearray()
    size = 0
    image = False
    while size < remaining:
        block = stream.readline(min(CHUNK, remaining - size))
        if not block:
            return None
        size += len(block)
        digest.update(block)
        if prefix is not None:
            prefix.update(block)
        # 仅略去内联图字符串内部的完整 Base64 块。引号、转义、换行、非 ASCII
        # 和字段边界均交原解码器检查，后置或转义的 call_id 与重复键不会被遮蔽。
        if compact and len(block) == CHUNK and _BASE64.fullmatch(block):
            image = image or _IMAGE.search(body, max(0, len(body) - 2 * CHUNK)) is not None
            if image:
                continue
        image = False
        if len(body) + len(block) > limit:
            raise TaskGraphError(f"native {source} log has an oversized record", code=Fault.SIZE)
        body.extend(block)
        if block.endswith(b"\n"):
            break
    else:
        return None

    row = records.decode(body.decode("utf-8"))
    if len(body) != size and not _compactable_result(row):
        # 其他事件可能参与继承回执的规范化摘要，不能以投影替代原值。
        stream.seek(start)
        full = read_record(stream, size, source=source, limit=limit, compact=False)
        if full is None or full.sha256 != digest.hexdigest():
            raise TaskGraphError(f"native {source} log changed during observation")
        return full
    if not isinstance(row, dict):
        raise TaskGraphError(f"invalid native {source} log record")
    return Record(row, size, digest.hexdigest())


def _compactable_result(row):
    if not isinstance(row, dict):
        return False
    if row.get("type") == "response_item" and isinstance(row.get("payload"), dict):
        payload = row["payload"]
        kind = payload.get("type")
        if kind == "custom_tool_call_output":
            return True
        if kind == "function_call_output":
            output = payload.get("output")
            return isinstance(output, list) or (isinstance(output, str) and '"answers"' not in output)
    if row.get("type") == "user" and isinstance(row.get("message"), dict):
        content = row["message"].get("content")
        tur = row.get("toolUseResult")
        if (isinstance(content, list) and content
                and all(isinstance(item, dict) and item.get("type") == "tool_result" for item in content)
                and not (isinstance(tur, dict) and "answers" in tur)):
            return True
    return False
