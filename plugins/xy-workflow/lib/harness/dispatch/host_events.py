"""Read and verify native parent and child events."""

import hashlib
import os
from pathlib import Path
import pwd
import re
import stat

from lib.delivery import writer_native_receipts as native
from lib.delivery.codex_rollout import MAX_CHILD, MAX_RECORD, read_record
from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError
from lib.runtime.safe_text import open_file


SESSION_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z")


def _claude_projects():
    return Path(pwd.getpwuid(os.getuid()).pw_dir) / ".claude" / "projects"


def _native_events(path, project, *, source="parent", limit=2):
    # 此入口的父日志来自 Claude，沿用原有单行和总量限制。
    child = source == "child"
    max_bytes = MAX_CHILD if child else native.MAX_ROLLOUT
    with open_file(path) as stream:
        if stream is None:
            raise native.NativeResultPending(f"await the original native {source} log")
        before = os.fstat(stream.fileno())
        if (before.st_uid != os.getuid() or stat.S_IMODE(before.st_mode) & 0o022
                or before.st_size > max_bytes):
            raise TaskGraphError(f"native {source} log is writable by other accounts or exceeds its read limit")
        matches = []
        number = 0
        while (offset := stream.tell()) < before.st_size:
            record = read_record(stream, before.st_size - offset, source=source,
                                 limit=MAX_RECORD if child else native.MAX_LINE, compact=child)
            if record is None:
                # 父会话会继续写自己的日志；文件尾尚未完整时，只采用此前已经成对的证据。
                if source == "child":
                    raise native.NativeResultPending("Codex startup rollout is still being written")
                break
            if (event := project(number, record.row)) is not None:
                matches.append((offset, record.size, record.sha256, event))
                if len(matches) > limit:
                    raise TaskGraphError("native creation evidence is ambiguous for this claim and call")
            number += 1
        current = path.lstat()
        if (current.st_dev, current.st_ino) != (before.st_dev, before.st_ino) or current.st_size < before.st_size:
            raise native.NativeResultPending(f"native {source} log changed during observation")
        # 正常追加不会使已完成的调用失效。若文件有变，复核本次采用行的原字节，
        # 只保留调用与结果的摘要，不复制会话中的提示词或其它工具内容。
        if (current.st_size, current.st_mtime_ns, current.st_ctime_ns) != (
                before.st_size, before.st_mtime_ns, before.st_ctime_ns):
            if child:
                raise native.NativeResultPending("Codex startup rollout changed during observation")
            for offset, length, sha, _ in matches:
                if _range_digest(stream, offset, length) != sha:
                    raise native.NativeResultPending("native creation evidence changed during observation")
    return [event for _, _, _, event in matches]


def _range_digest(stream, offset, length):
    digest = hashlib.sha256()
    while length:
        block = os.pread(stream.fileno(), min(length, 65536), offset)
        if not block:
            return None
        offset += len(block)
        length -= len(block)
        digest.update(block)
    return digest.hexdigest()


def _child_rollouts(thread):
    return [item for item in native._codex_sessions().glob(f"*/*/*/rollout-*-{thread}*.jsonl")
            if native.codex_rollout_thread(item) == thread]


def _collaboration_arguments(item):
    raw = item.get("arguments")
    args = records.decode(raw.encode("utf-8")) if isinstance(raw, str) else None
    if not isinstance(args, dict):
        raise TaskGraphError("native parent collaboration call has invalid arguments")
    return args


def _prepared_parent(host, owner):
    """唯一日志仅作定位。仍由正式观察路径核对宿主、项目、调用和结果。"""
    if not SESSION_UUID.fullmatch(owner):
        raise TaskGraphError("native lookup requires the original PM session UUID")
    paths = (_child_rollouts(owner) if host == "codex"
             else list(_claude_projects().glob(f"*/{owner}.jsonl")))
    if not paths:
        raise native.NativeResultPending("await the original PM log")
    if len(paths) != 1:
        raise TaskGraphError("ambiguous PM logs; supply the original parent log and its call ID")
    return paths[0]
