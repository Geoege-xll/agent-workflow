"""Current native PM identity and input sequence, independent of historical claims."""

from dataclasses import dataclass
from datetime import datetime
import os
import stat

from lib.delivery import writer_native_receipts as native
from lib.harness.dispatch import host_events
from lib.harness.dispatch.task_admission import _digest
from lib.harness.task_graph.model import TaskGraphError
from lib.runtime.safe_text import open_file


def _identity(info):
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_uid != os.getuid() or info.st_mode & 0o022):
        raise TaskGraphError("PM evidence requires an owned, single-link original rollout")
    return [info.st_dev, info.st_ino]


def _stamp(info):
    return _identity(info), info.st_size, info.st_ctime_ns, info.st_mtime_ns


def _pm_paths(host, owner):
    if host == "claude":
        return [host_events._prepared_parent(host, owner)]
    paths = sorted(host_events._child_rollouts(owner))
    if not paths:
        raise native.NativeResultPending("await the current PM rollout")
    return paths


def _pm_metadata(row, owner, root):
    meta = native.codex_session_metadata(row, owner, root)
    if not meta or isinstance(meta.get("source"), dict) and "subagent" in meta["source"]:
        raise TaskGraphError("require the current project PM rollout")


def _claude_main(row, owner, root):
    return (row.get("sessionId") == owner and row.get("cwd") == str(root)
            and row.get("isSidechain") is False and not row.get("agentId")
            and row.get("uuid") and isinstance(row.get("message"), dict)
            and row["message"].get("role") == row.get("type"))


def _check_actor(root, pm, host):
    # 同项目历史 SessionStart 也可能完整有效，必须另核验当前进程的宿主身份。
    from lib.harness.dispatch import harness_cli
    from lib.hosts.factory import packaged_host
    if (host not in ("codex", "claude") or packaged_host() != host
            or not os.environ.get("CODEX_THREAD_ID" if host == "codex" else "CLAUDE_CODE_SESSION_ID")
            or harness_cli._identity(host, pm) != pm):
        raise TaskGraphError("session requires the current native PM")
    return pm.partition(":")[2]


@dataclass(frozen=True)
class _InputSegment:
    first: datetime | None
    last: datetime | None
    current: str
    previous: str | None
    latest: str | None
    timestamp: str | None


def _input_segment(root, host, owner, path, stamp, identities):
    # 每段独立解析，回合、镜像和消息内容绝不从另一段补足。
    latest = turn = previous = timestamp = mirror = None
    current = seed = _digest([owner, str(path), stamp[0]])
    first = last = None
    ordered = True

    def boundary(row, identity=None):
        nonlocal first, last, ordered
        if identity:
            key = (row["payload"]["type"], identity)
            if not isinstance(identity, str) or key in identities:
                raise TaskGraphError("ambiguous native PM event identity")
            identities.add(key)
        try:
            moment = datetime.fromisoformat(row.get("timestamp"))
            if moment.utcoffset() is None or last and moment < last:
                ordered = False
            first = first or moment
            last = moment
        except (TypeError, ValueError, OverflowError):
            ordered = False

    def user_event(number, row):
        nonlocal current, previous, timestamp
        timestamp = row.get("timestamp")
        # 只记用户事件序列。工具输出、助手答复或重复读取不产生新的批准。
        previous, current = current, _digest([current, number, row])

    def codex_input(number, row, kind):
        nonlocal mirror
        # 同一回合可同时记录 UserMessage 和兼容事件 user_message。仅相邻、已独立
        # 验证、原文完全一致的异构对复用首条事件身份，迟到的副本不能再消费一次。
        if turn and latest and mirror and mirror[0] != kind and mirror[1] == latest:
            mirror = None
            return
        user_event(number, row)
        mirror = (kind, latest) if turn and isinstance(latest, str) else None

    def observe(number, row):
        nonlocal latest, turn, mirror
        if host == "codex":
            if number == 0:
                _pm_metadata(row, owner, root)
            elif row.get("type") == "session_meta":
                raise TaskGraphError("ambiguous PM identity")
            item = row.get("payload")
            if row.get("type") != "event_msg" or not isinstance(item, dict):
                if row.get("type") == "response_item" and isinstance(item, dict) and item.get("role") != "user":
                    mirror = None
                return
            kind = item.get("type")
            if kind not in ("user_message", "item_started", "item_completed"):
                mirror = None
            if kind == "task_started":
                turn = item.get("turn_id")
                boundary(row, turn)
                latest = None
            elif kind == "user_message":
                boundary(row)
                latest = None
                if (item.get("thread_id", owner) == owner and not item.get("images")
                        and item.get("turn_id", turn) == turn
                        and not any(item.get(k) or row.get(k) for k in ("source", "sender", "agent_id", "origin", "is_meta"))
                        and not item.get("local_images") and not item.get("text_elements")):
                    latest = item.get("message")
                codex_input(number, row, kind)
            elif kind in ("item_started", "item_completed") and isinstance(item.get("item"), dict):
                user = item["item"]
                if user.get("type") != "UserMessage":
                    mirror = None
                    return
                boundary(row, user.get("id") if kind == "item_completed" else None)
                latest = None
                content = user.get("content")
                if (kind == "item_completed" and item.get("thread_id") == owner and user.get("id")
                        and not any(obj.get(k) for obj in (row, item, user) for k in ("source", "sender", "agent_id", "origin", "is_meta"))
                        and item.get("turn_id") and item["turn_id"] == turn
                        and isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict)
                        and content[0].get("type") == "text" and not content[0].get("text_elements")):
                    latest = content[0].get("text")
                if kind == "item_completed":
                    codex_input(number, row, kind)
        elif row.get("type") == "user":
            message = row.get("message", {})
            content = message.get("content")
            if isinstance(content, list) and content and all(
                    isinstance(item, dict) and item.get("type") == "tool_result" for item in content):
                return
            user_event(number, row)
            latest = None
            if (_claude_main(row, owner, root)
                    and not row.get("isMeta") and not row.get("isCompactSummary")
                    and not any(row.get(k) for k in ("sourceToolAssistantUUID", "origin", "source", "isSynthetic"))):
                if isinstance(content, list) and len(content) == 1 and content[0].get("type") == "text":
                    content = content[0].get("text")
                latest = content if isinstance(content, str) else None

    host_events._native_events(path, observe, source="child" if host == "codex" else "parent")
    with open_file(path) as stream:
        if stream is None or not stamp[1]:
            raise TaskGraphError("missing current native PM session")
        stream.seek(-1, 2)
        if stream.read() != b"\n" or _stamp(path.lstat()) != stamp:
            raise TaskGraphError("await a stable PM user event")
    if previous is None and first is None and ordered:
        return None
    return _InputSegment(first if ordered else None, last, current,
                         previous if previous != seed else None, latest, timestamp)


def _actor(root, pm, host, expected=None, *, directives=()):
    """仅采纳当前会话最后一条真实用户输入。工具结果、引用和其它项目没有决定权。"""
    owner = _check_actor(root, pm, host)
    paths = _pm_paths(host, owner)
    stamps = {path: _stamp(path.lstat()) for path in paths}
    identities = set()
    segments = [segment for path in paths
                if (segment := _input_segment(root, host, owner, path, stamps[path], identities))]
    if paths != _pm_paths(host, owner) or any(_stamp(p.lstat()) != stamps[p] for p in paths):
        raise TaskGraphError("await stable native PM segments")
    # 只有实际含输入或新回合的多段需要跨段排序。日志名、mtime、目录枚举顺序
    # 均不能证明先后。时间范围重叠、缺时区或逆序时不推断用户意图。
    if len(segments) > 1:
        if any(s.first is None for s in segments):
            raise TaskGraphError("ambiguous native PM event order")
        segments.sort(key=lambda s: s.first)
        if any(a.last >= b.first for a, b in zip(segments, segments[1:])):
            raise TaskGraphError("ambiguous native PM event order")
    current = None
    for segment in segments:
        # 保持单段回执兼容。新段第一条输入直接承接上段尾，随后只拼接各段
        # 的事件链摘要，任何历史输入或原件节点变化都会使旧预览失效。
        previous = segment.previous
        if current is not None:
            previous = _digest([current, previous]) if previous else current
        current = segment.current if current is None else _digest([current, segment.current])
    latest = segments[-1].latest if segments else None
    if not isinstance(latest, str) or not latest:
        raise TaskGraphError("current native user confirmation required for this exact scope and snapshot")
    text = latest.removesuffix("\r\n") if latest.endswith("\r\n") else latest.removesuffix("\n")
    direct = text in directives
    if not direct and expected is not None and text not in (expected if isinstance(expected, tuple) else (expected,)):
        raise TaskGraphError("current native user confirmation required for this exact scope and snapshot")
    return dict(current=current, previous=previous, direct=direct, timestamp=segments[-1].timestamp)
