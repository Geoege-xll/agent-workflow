"""Prepare and reconcile native dispatch through the original task-pool authority."""

from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import stat
import time
import tomllib

from lib.delivery import writer_native_receipts as native
from lib.delivery.codex_rollout import MAX_CHILD, MAX_RECORD, read_record
from lib.harness.dispatch import admission_cli as dispatch, codex_v1, task_pool
from lib.harness.dispatch.admission import AdmissionDenied, select_candidates
from lib.harness.dispatch.continuation import active, validate_reference
from lib.harness.dispatch.native_evidence import ParentAdvanced, ParentRollouts
from lib.harness.settlement.closeout import closeout_host
from lib.harness.task_graph import records, shared_solution_records
from lib.harness.task_graph.model import TaskGraphError
from lib.hosts.factory import dispatch_policy, handoff_policy, packaged_host
from lib.runtime.safe_text import open_file, read_file


PACKAGE = Path(__file__).resolve().parents[3]
PREFERENCE_SOURCE = "plugins/dispatch_preferences.py"
LOCK_SECONDS = 2.0
CALL_ID = re.compile(r"call_[A-Za-z0-9_-]{1,200}\Z")
NATIVE_ROLE = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")
CLAUDE_STARTUP = "Reply exactly READY. No tools, commentary or other action. Wait for durable binding."
SESSION_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z")
CODEX_CONFIGURATION_EFFORTS = frozenset({"none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra", "disabled"})


def _claude_projects():
    return Path(pwd.getpwuid(os.getuid()).pw_dir) / ".claude" / "projects"


def _dispatch_marker(root, pm_id, receipt, task):
    # 调用 ID 只归属于宿主调用。任务标志另绑定物理项目、PM、原领取和当前修订，
    # 避免在两个尚未绑定的领取之间借用同一个合法子实例。
    return _slot_marker(root, records.digest(pm_id.encode("utf-8")), receipt, task)


def _slot_marker(root, key, receipt, task):
    scope = task_pool._index_scope(root, key)
    body = json.dumps([scope, receipt, task["role"], task.get("task_revision")], sort_keys=True).encode("ascii")
    return "xyh_" + records.digest(body)[:32]


def _codex_launch_fields(alias, marker, native_arguments=None):
    # 当前别名用短横线，历史记录还可能含点号。Codex 原生名称只接受小写字母、数字和下划线。
    name = alias.replace("-", "_").replace(".", "_")
    acknowledgment = f"## Native startup\nCodex startup claim: {marker}"
    # 整条启动指令随 spawn 一次投递。绑定前不发送任务包，也不需要再发一条消息解释如何回复。
    message = ("Return exactly the following two lines as your entire first final answer. "
               "No tools, commentary or other action. Wait for durable binding.\n" + acknowledgment)
    return {**codex_v1.arguments(native_arguments, message),
            "native_arguments": {**(native_arguments or {}), "task_name": name, "message": message},
            "fallback_task_name": f"{name}_{marker}",
            "startup_acknowledgment": acknowledgment}


class _ExtraStartupMessage(TaskGraphError):
    """已创建但违反单次投递约定，禁止重发、首绑和自动释放。"""

    def __init__(self):
        super().__init__("Codex startup has an extra MESSAGE or parent interaction before binding. "
                         "Keep the claim, do not resend. Only the original PM may review "
                         "--settle-terminal-startup after verified completion.")


def _native_events(path, project, *, source="parent", limit=2, stop_after=None, max_bytes=None):
    # 此入口的父日志来自 Claude，沿用原有单行和总量限制。
    child = source == "child"
    if max_bytes is None:
        max_bytes = MAX_CHILD if child else native.MAX_ROLLOUT
    with open_file(path) as stream:
        if stream is None:
            raise native.NativeResultPending(f"await the original native {source} log")
        before = os.fstat(stream.fileno())
        if (before.st_uid != os.getuid() or stat.S_IMODE(before.st_mode) & 0o022
                or stop_after is None and before.st_size > max_bytes):
            raise TaskGraphError(f"native {source} log is writable by other accounts or exceeds its read limit")
        matches = []
        prefix = hashlib.sha256() if stop_after is not None else None
        completed_prefix = False
        number = 0
        while (offset := stream.tell()) < before.st_size:
            remaining = max_bytes - offset
            if remaining <= 0:
                raise TaskGraphError(f"native {source} log exceeds its read limit before completion")
            record = read_record(stream, min(before.st_size - offset, remaining), source=source,
                                 prefix=prefix, limit=MAX_RECORD if child else native.MAX_LINE, compact=child)
            if record is None:
                if before.st_size > max_bytes:
                    raise TaskGraphError(f"native {source} log exceeds its read limit before completion")
                # 父会话会继续写自己的日志；文件尾尚未完整时，只采用此前已经成对的证据。
                if source == "child":
                    raise native.NativeResultPending("Codex startup rollout is still being written")
                break
            if (event := project(number, record.row)) is not None:
                matches.append((offset, record.size, record.sha256, event))
                if len(matches) > limit:
                    raise TaskGraphError("native creation evidence is ambiguous for this claim and call")
                if stop_after is not None and stop_after(event):
                    completed_prefix = True
                    break
            number += 1
        current = path.lstat()
        if (current.st_dev, current.st_ino) != (before.st_dev, before.st_ino) or current.st_size < before.st_size:
            raise native.NativeResultPending(f"native {source} log changed during observation")
        # 正常追加不会使已完成的调用失效。若文件有变，复核本次采用行的原字节，
        # 只保留调用与结果的摘要，不复制会话中的提示词或其它工具内容。
        if (current.st_size, current.st_mtime_ns, current.st_ctime_ns) != (
                before.st_size, before.st_mtime_ns, before.st_ctime_ns):
            if completed_prefix:
                if _range_digest(stream, 0, stream.tell()) != prefix.hexdigest():
                    raise native.NativeResultPending("Codex startup prefix changed during observation")
            elif source == "child":
                raise native.NativeResultPending("Codex startup rollout changed during observation")
            for offset, length, sha, _ in matches:
                if _range_digest(stream, offset, length) != sha:
                    raise native.NativeResultPending("native creation evidence changed during observation")
    return [(event, sha) for _, _, sha, event in matches]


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


def _codex_event(root, owner, marker, call_id, primary, fallback, number, row):
    if number == 0 and native.codex_session_metadata(row, owner, root) is None:
        raise TaskGraphError("Codex parent log does not match the original PM and project")
    item = row.get("payload")
    if not isinstance(item, dict):
        return None
    if row.get("type") == "event_msg" and item.get("type") == "item_completed":
        activity = item.get("item")
        if isinstance(activity, dict) and (activity.get("type"), activity.get("id")) == ("SubAgentActivity", call_id):
            if activity.get("kind") != "started":
                raise TaskGraphError("ambiguous native activity for the original Codex call")
            return {"kind": "activity", "owner": item.get("thread_id"), "path": activity.get("agent_path"),
                    "thread": activity.get("agent_thread_id"), "timestamp": row.get("timestamp")}
    if row.get("type") != "response_item":
        return None
    if (item.get("type"), item.get("namespace"), item.get("name")) == ("function_call", "collaboration", "spawn_agent"):
        arguments = item.get("arguments")
        args = records.decode(arguments.encode("utf-8")) if isinstance(arguments, str) else None
        name = args.get("task_name") if isinstance(args, dict) else None
        # 同标记的第二次调用始终冲突，包括裸标记。原调用只认职责短名或本次完整备用名。
        matches_claim = isinstance(name, str) and (name == marker or name.endswith("_" + marker))
        if matches_claim and item.get("call_id") != call_id:
            raise TaskGraphError("more than one Codex creation call names the current claim (another creation)")
        if item.get("call_id") == call_id:
            if (not matches_claim and name != primary) or args.get("fork_turns") != "none":
                raise TaskGraphError("Codex creation call does not match this claim marker and fresh role")
            if name not in (primary, fallback):
                raise TaskGraphError("Codex creation call used a task name outside the original claim's dispatch name")
            selector = args.get("agent_type")
            return {"kind": "call", "task_name": name,
                    "role": "default" if selector is None else selector, "explicit_role": selector is not None,
                    "options": {name: args[name] for name in ("model", "reasoning_effort") if args.get(name) is not None}}
    if item.get("type") == "function_call_output" and item.get("call_id") == call_id:
        return {"kind": "result", "output": item.get("output")}
    if item.get("call_id") == call_id:
        raise TaskGraphError("ambiguous Codex creation call ID")
    return None


def _codex_startup_rollout(thread, timestamp):
    try:
        moment = datetime.fromisoformat(timestamp)
        if moment.utcoffset() is None:
            raise ValueError("missing timezone")
        days = [moment.date() + timedelta(days=offset) for offset in (-1, 0, 1)]
    except (TypeError, ValueError, OverflowError) as exc:
        raise TaskGraphError("Codex startup activity lacks a valid native timestamp") from exc
    home = native._codex_sessions()
    original = None
    # 宿主的文件名使用本地日期，活动时间可为 UTC。只查相邻三天、同一 UUID 的原始未分段文件。
    for day in days:
        folder = home / f"{day.year:04d}" / f"{day.month:02d}" / f"{day.day:02d}"
        if any(parent.is_symlink() for parent in folder.parents):
            raise TaskGraphError("Codex startup requires a physical native session directory")
        filename = re.compile(rf"rollout-{day.isoformat()}T[0-9]{{2}}-[0-9]{{2}}-[0-9]{{2}}-{thread}\.jsonl")
        try:
            descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except FileNotFoundError:
            continue
        try:
            with os.scandir(descriptor) as entries:
                for entry in entries:
                    if filename.fullmatch(entry.name):
                        if original is not None:
                            raise TaskGraphError("Codex startup has more than one original child rollout")
                        original = folder / entry.name
        finally:
            os.close(descriptor)
    if original is None:
        raise native.NativeResultPending("await the original unsegmented Codex startup rollout")
    if native.codex_rollout_thread(original) != thread:
        raise TaskGraphError("Codex startup child rollout does not match the native thread UUID")
    return original


def _startup_native_item(event, expected, *, recovery=False):
    """Only known passive native events can contribute to a tool-free startup."""
    kind = event.get("type")
    if kind in {"task_started", "task_complete", "turn_aborted", "thread_settings_applied", "token_count",
                "agent_reasoning", "agent_reasoning_delta", "agent_reasoning_raw_content", "user_message"}:
        return None
    if kind not in {"item_started", "item_completed"}:
        raise TaskGraphError("Codex startup has native activity outside the supported acknowledgment")
    item = event.get("item")
    item_kind = item.get("type") if isinstance(item, dict) else None
    if item_kind not in {"Reasoning", "AgentMessage", "UserMessage"}:
        raise TaskGraphError("Codex startup used native activity before binding")
    if item_kind == "AgentMessage":
        phase = item.get("phase")
        if phase == "commentary" and recovery:
            return item if kind == "item_completed" else None
        if phase == "commentary":
            raise TaskGraphError("Codex startup requires only the final acknowledgment")
        if kind == "item_completed":
            parts = item.get("content")
            if (phase != "final_answer" or not isinstance(parts, list) or not parts
                    or not all(isinstance(part, dict) and part.get("type") == "Text"
                               and isinstance(part.get("text"), str) for part in parts)
                    or "".join(part["text"] for part in parts) != expected):
                raise TaskGraphError("Codex startup native message differs from the current acknowledgment")
    return None


def _record_startup_final(row, finals):
    """The native and response views can describe one final message, each once."""
    item = row.get("payload")
    if not isinstance(item, dict):
        return
    source = row.get("type")
    if source == "event_msg" and item.get("type") == "item_completed":
        item = item.get("item")
        if not isinstance(item, dict) or item.get("type") != "AgentMessage":
            return
    elif source != "response_item" or item.get("type") != "message" or item.get("role") != "assistant":
        return
    if item.get("phase") != "final_answer":
        return
    identifier = item.get("id")
    if source in finals or (identifier is not None and any(
            earlier is not None and earlier != identifier for earlier in finals.values())):
        raise TaskGraphError("Codex startup recorded more than one final answer")
    finals[source] = identifier


def _codex_delivery(item, path, *, followup=False, allow_peer=False):
    # 仅停写复查可识别同级通知。这里只校验接收端路由，发送方须另行取证，
    # 不允许同级 NEW_TASK、发给自己或将普通消息当作 PM 续派。
    author = item.get("author")
    peer = author != "/root"
    if peer:
        validate_reference({"host": "codex", "agent_id": author})
        if not (followup and allow_peer and author != path and re.fullmatch(r"/root/[a-z0-9_]+", author)):
            raise TaskGraphError("Codex startup delivery does not match the original PM and child")
    suffix = f"\nTask name: {path}\nSender: {author}\nPayload:\n"
    content = item.get("content")
    if (item.get("recipient") != path
            or not isinstance(content, list) or len(content) < 2):
        raise TaskGraphError("Codex startup delivery does not match the original PM and child")
    message = content[0] == {"type": "input_text", "text": "Message Type: MESSAGE" + suffix}
    if not message and (peer or content[0] != {"type": "input_text", "text": "Message Type: NEW_TASK" + suffix}):
        raise TaskGraphError("Codex startup delivery does not match the original PM and child")
    if message or followup:
        # 续派正文不可解密比较。另在原父日志核对实际调用、接收实例、活动与空结果。
        body = content[1]
        if (len(content) != 2 or not isinstance(body, dict) or set(body) != {"type", "encrypted_content"}
                or body["type"] != "encrypted_content" or not isinstance(body["encrypted_content"], str)
                or not body["encrypted_content"].strip()):
            raise TaskGraphError("Codex startup MESSAGE lacks its original native payload")
    if peer:
        return "peer"
    return "message" if message else "delivery"


def _codex_startup_event(root, owner, role, path, thread, expected, number, row, *, require_ack=False, recovering=False, reviewed_terminal=False):
    if number == 0:
        if not native._codex_child_metadata(row, thread, owner, path, root):
            raise TaskGraphError("Codex startup rollout does not match the original parent, direct child and project")
        spawn = row["payload"]["source"]["subagent"]["thread_spawn"]
        if spawn.get("agent_role") != role:
            raise TaskGraphError("Codex startup child used a different native role")
    item = row.get("payload")
    if not isinstance(item, dict):
        return None
    kind = item.get("type")
    if row.get("type") == "event_msg":
        if require_ack and _startup_native_item(item, expected, recovery=recovering) is not None:
            return ("commentary", None)
        if kind == "task_started":
            return ("start", item.get("turn_id"))
        if kind == "turn_aborted":
            raise TaskGraphError("Codex startup turn was aborted")
        if kind == "task_complete":
            if item.get("error") is not None or item.get("last_agent_message") != expected:
                raise TaskGraphError("Codex startup completion does not match the current claim")
            return ("complete", item.get("turn_id"))
    if row.get("type") == "response_item":
        if kind == "configuration_update" and not reviewed_terminal:
            metadata = row.get("metadata")
            if (not isinstance(metadata, dict) or metadata.get("harness_authored_configuration") is not True
                    or metadata.get("client_authored") is not False):
                raise TaskGraphError("Codex startup configuration is missing native harness authorship")
            reasoning = item.get("reasoning")
            if (set(item) != {"type", "reasoning"} or not isinstance(reasoning, dict)
                    or set(reasoning) != {"effort"} or not isinstance(reasoning["effort"], str)
                    or reasoning["effort"] not in CODEX_CONFIGURATION_EFFORTS):
                raise TaskGraphError("Codex startup configuration must contain only a native reasoning effort")
            return ("configuration", reasoning["effort"])
        if kind == "agent_message":
            return (_codex_delivery(item, path), None)
        if not reviewed_terminal and isinstance(kind, str) and kind.endswith(("_call", "_call_output")):
            raise TaskGraphError("Codex startup used a tool before binding")
        if kind == "message" and item.get("role") == "assistant":
            if item.get("phase") != "final_answer":
                if recovering and item.get("phase") == "commentary" and native._final_text(item) is not None:
                    return ("commentary", None)
                if not require_ack:
                    return None
                raise TaskGraphError("Codex startup requires only the final acknowledgment")
            if native._final_text(item) != expected:
                raise TaskGraphError("Codex startup final answer does not match the current claim")
            return ("final", None)
        if require_ack and kind not in {"message", "reasoning", "additional_tools"}:
            raise TaskGraphError("Codex startup has unsupported response activity before binding")
    return None


def _codex_inherited_app_result(row):
    item = row.get("payload")
    if row.get("type") != "response_item" or not isinstance(item, dict):
        return None
    if (item.get("type"), item.get("namespace")) != ("function_call_output", "codex_app"):
        return None
    result_id = item.get("id")
    delivery = item.get("internal_chat_message_metadata_passthrough")
    turn_id = delivery.get("turn_id") if isinstance(delivery, dict) else None
    if (not isinstance(result_id, str) or not result_id.startswith("fco_")
            or not isinstance(turn_id, str) or not re.fullmatch(native.CODEX_THREAD_ID, turn_id)):
        return None
    # 宿主重新记录子会话的外层时间。内部回执、来源回合及输出内容必须保持一致。
    return result_id, records.digest(json.dumps(item, sort_keys=True, ensure_ascii=False).encode("utf-8"))


def _verify_codex_inherited_results(root, owner, parent, call_id, call_sha, inherited, *, parents):

    def segment_events(path):
        before_call = True

        def project(number, row):
            nonlocal before_call
            if number == 0 and native.codex_session_metadata(row, owner, root) is None:
                raise TaskGraphError("Codex parent log does not match the original PM and project")
            item = row.get("payload")
            timestamp = row.get("timestamp")
            if row.get("type") == "response_item" and isinstance(item, dict) and (
                    item.get("type"), item.get("namespace"), item.get("name"), item.get("call_id")
            ) == ("function_call", "collaboration", "spawn_agent", call_id):
                before_call = False
                return ("call", timestamp)
            receipt = _codex_inherited_app_result(row)
            if (path != parent or before_call) and receipt is not None and receipt[0] in inherited:
                return ("receipt", (receipt, timestamp))
            return None

        return parents.events(path, project, limit=len(inherited) + 1)

    def native_time(value):
        try:
            moment = datetime.fromisoformat(value)
            if moment.utcoffset() is None:
                raise ValueError("missing timezone")
            return moment
        except (TypeError, ValueError, OverflowError) as exc:
            raise TaskGraphError("Codex cross-segment startup requires native timestamps") from exc

    events = [(path, kind, value, sha) for path in parents.paths for (kind, value), sha in segment_events(path)]
    calls = [(path, time, sha) for path, kind, time, sha in events if kind == "call"]
    if len(calls) > 1:
        raise TaskGraphError("Codex startup has more than one original parent call across segments")
    if not calls or (calls[0][0], calls[0][2]) != (parent, call_sha):
        raise native.NativeResultPending("Codex parent call changed while checking startup context")
    matched = {}
    for path, kind, value, sha in events:
        if kind != "receipt":
            continue
        (result_id, fingerprint), timestamp = value
        # Within one file, line order is authoritative. Across files, suffix UUIDs carry no order.
        if path != parent and native_time(timestamp) >= native_time(calls[0][1]):
            continue
        if result_id in matched or inherited[result_id] != fingerprint:
            raise TaskGraphError("Codex startup app result is not uniquely recorded before the original parent call")
        matched[result_id] = {"path": str(path), "sha256": sha}
    if matched.keys() != inherited.keys():
        raise TaskGraphError("Codex startup app result is not uniquely recorded before the original parent call")
    return [matched[result_id] for result_id in inherited]


def _codex_startup(root, execution_root, owner, role, agent, activity, expected, *, parents, parent, call_id, call_sha,
                   require_ack, bound_replay=False, recovering=False, reviewed_message_sha=None):
    thread = activity["thread"]
    if (activity["owner"] != owner or activity["path"] != agent or thread == owner
            or not isinstance(thread, str) or not re.fullmatch(native.CODEX_THREAD_ID, thread)):
        raise TaskGraphError("Codex start activity does not match the original PM and returned child")
    path = _codex_startup_rollout(thread, activity["timestamp"])
    return _codex_handshake(root, execution_root, owner, role, agent, path, thread, expected,
                            parents=parents, parent=parent, call_id=call_id, call_sha=call_sha,
                            require_ack=require_ack, bound_replay=bound_replay, recovering=recovering,
                            reviewed_message_sha=reviewed_message_sha)


def _codex_handshake(root, execution_root, owner, role, agent, path, thread, expected, *,
                     parents, parent, call_id, call_sha, require_ack, bound_replay,
                     recovering=False, reviewed_message_sha=None):
    inherited, finals = {}, {}
    started = False
    strict = require_ack or not bound_replay

    def project(number, row):
        nonlocal started
        if number and not started and (receipt := _codex_inherited_app_result(row)) is not None:
            result_id, fingerprint = receipt
            if result_id in inherited:
                raise TaskGraphError("Codex startup repeated an inherited app result")
            inherited[result_id] = fingerprint
            return None
        if strict:
            _record_startup_final(row, finals)
        event = _codex_startup_event(execution_root, owner, role, agent, thread, expected, number, row,
                                     require_ack=strict, recovering=recovering)
        if event is not None and event[0] == "message" and reviewed_message_sha is None:
            raise _ExtraStartupMessage()
        if event is not None and event[0] == "start":
            started = True
        return event

    # A bound worker may already be executing a later authorized turn. Verify its
    # original handshake again, up to and including native completion.
    stop = (lambda event: event[0] == "complete") if bound_replay else None
    limit = 6 if reviewed_message_sha is not None else 5
    events = _native_events(path, project, source="child", limit=1024 if recovering else limit, stop_after=stop)
    order = ("start", "delivery", "final", "complete")
    handshake = []
    commentary = False
    configuration = None
    for event, sha in events:
        if event[0] == "message" and len(handshake) == 2 and sha == reviewed_message_sha:
            reviewed_message_sha = None
            continue
        if event[0] == "commentary" and len(handshake) == 2:
            commentary = True
            continue
        if event[0] == "configuration":
            if len(handshake) != 2 or configuration is not None or commentary:
                raise TaskGraphError("Codex startup configuration must precede the first assistant answer")
            configuration = {"effort": event[1], "sha256": sha}
            continue
        if len(handshake) >= len(order) or event[0] != order[len(handshake)]:
            raise TaskGraphError("Codex startup requires one ordered first turn and one original delivery")
        handshake.append((event, sha))
    if reviewed_message_sha is not None:
        raise TaskGraphError("reviewed Codex startup MESSAGE changed during observation")
    if len(handshake) != len(order):
        raise native.NativeResultPending("await the Codex child's first completed startup acknowledgment")
    (start, _), (_, delivery_sha), (_, final_sha), (complete, completion_sha) = handshake
    turn = start[1]
    if not isinstance(turn, str) or not turn or complete[1] != turn:
        raise TaskGraphError("Codex startup completion does not match its first turn")
    if recovering:
        _unique_codex_rollout(path, thread)
        if not commentary:
            raise TaskGraphError("startup recovery requires a tool-free first turn with commentary")
    elif not bound_replay:
        _check_child_segments(path, thread)
    evidence = {"source": str(path), "thread_id": thread, "turn_id": turn}
    if configuration is not None:
        evidence["configuration_update"] = configuration
    if inherited:
        if parents is None:
            raise TaskGraphError("inherited app results require the original Codex parent")
        evidence["inherited_app_evidence"] = _verify_codex_inherited_results(
            root, owner, parent, call_id, call_sha, inherited, parents=parents)
    if recovering:
        return {**evidence, "events_sha256": [sha for _, sha in events], "outcome": "commentary_without_tools"}
    return {**evidence, "delivery_sha256": delivery_sha, "final_sha256": final_sha, "event_sha256": completion_sha}


_BOOTSTRAP_RESOURCES = {
    "workflow-sources.json", "plugins/source_pack.py", "plugins/codex_worker.py", "lib/python_runtime.sh",
}


def _historical_codex_source(source):
    # 源码离线检验没有本端运行时，继续校验实际提供的物理包。已安装入口只认本端证明。
    if not (PACKAGE / "sources.json").exists() and (PACKAGE / "packaging/build_plugin.py").is_file():
        return False
    from lib.harness.dispatch import source_identity

    historical = source_identity.historical(PACKAGE, source["root"], "codex",
                                             dispatch._sha(source["manifest_sha256"]))
    if historical is None:
        return False
    if historical != source:
        raise TaskGraphError("original Codex source differs from retained proof")
    return True


def _original_named_writer_source(index, receipt, role, *, retained_anchor=None):
    """核对原领取的具名 Writer 来源，绝不导入、执行或替换原实体包。"""
    preparation = task_pool.read_writer_preparation(index, receipt)
    raw = task_pool._private_body(task_pool._codex_worker_receipt(index, receipt["target"]))
    if preparation is None or raw is None:
        raise TaskGraphError("original Codex Writer verification requires the preparation and source seal")
    seal = dispatch._object(records.decode(raw), {"schema_version", "claim", "role", "source"},
                            "original Codex Worker source seal")
    source = dispatch._object(seal["source"], {"root", "version", "manifest_sha256", "resources"},
                              "original Codex package")
    launch = preparation["launch"]
    if (type(seal["schema_version"]) is not int or seal["schema_version"] != 1
            or seal["claim"] != receipt or seal["role"] != role
            or launch.get("host") != "codex" or launch.get("role") != role
            or launch.get("package") != source["root"] or launch.get("sources_sha256") != source["manifest_sha256"]
            or not isinstance(launch.get("native_arguments"), dict)
            or launch["native_arguments"].get("fork_turns") != "none"
            or launch["native_arguments"].get("agent_type") != role
            or not isinstance(source["resources"], dict) or set(source["resources"]) != _BOOTSTRAP_RESOURCES):
        raise TaskGraphError("original Codex Writer verification requires the named Writer preparation and role source")
    if retained_anchor is not None and (source["root"], source["manifest_sha256"]) != retained_anchor:
        raise TaskGraphError("retained original Codex package does not match the sealed root and SHA-256")
    dispatch._sha(launch.get("role_definition_sha256"))
    if _historical_codex_source(source):
        return {"preparation": preparation, "source_seal": seal}
    old = dispatch._absolute(source["root"], directory=True)
    if str(old) != source["root"]:
        raise TaskGraphError("original Codex package path is not canonical")
    body = read_file(old / "sources.json")
    if body is None or records.digest(body) != dispatch._sha(source["manifest_sha256"]):
        raise TaskGraphError("original Codex package manifest changed")
    manifest = records.decode(body)
    if (not isinstance(manifest, dict) or manifest.get("plugin_name") != "xy-workflow"
            or manifest.get("plugin_version") != source["version"]):
        raise TaskGraphError("original Codex package identity changed")
    template = f"native-agent-templates/codex/{role}.toml"
    role_source = f"roles/{role}.md"
    # 已绑定的旧 Writer 继续使用旧角色及其约束。当前读取器只核验这些旧字节，
    # 不执行旧 reader，也不以当前版本的角色和约束替代旧来源。
    constraints = ("PLUGIN.md", "platforms/codex/WORKER_CONSTRAINTS.md") if retained_anchor is not None else ()
    packaged_host(old, provenance=manifest, expected="codex",
                  resources=(*sorted(_BOOTSTRAP_RESOURCES), template, role_source, *constraints))
    for relative, expected in source["resources"].items():
        if manifest["payload_sha256"].get(relative) != dispatch._sha(expected):
            raise TaskGraphError("original Codex bootstrap resource differs from its sealed digest")
    definition_body = read_file(old / template)
    if definition_body is None or records.digest(definition_body) != manifest["payload_sha256"][template]:
        raise TaskGraphError("original named Codex bootstrap template changed")
    definition = tomllib.loads(definition_body.decode("utf-8"))
    instructions = definition.get("developer_instructions")
    if (definition.get("name") != role or not isinstance(instructions, str)
            or not instructions.startswith(f"Codex managed role bootstrap v1: {role}\n")):
        raise TaskGraphError("original role does not provide the fixed managed bootstrap")
    return {"preparation": preparation, "source_seal": seal}


def _original_startup_source(index, receipt, task):
    if receipt.get("dispatch_marker") == task_pool.CODEX_ACK or task["role"] == "default":
        raw = task_pool._private_body(task_pool._codex_worker_receipt(index, receipt["target"]))
        seal = records.decode(raw) if raw is not None else None
        if (not isinstance(seal, dict) or seal.get("claim") != receipt or seal.get("role") != task["role"]
                or type(seal.get("schema_version")) is not int or seal["schema_version"] != 1
                or not isinstance(seal.get("source"), dict)):
            raise TaskGraphError("startup recovery requires the original Codex claim and source seal")
        source = seal["source"]
        if not _historical_codex_source(source):
            package = dispatch._absolute(source.get("root"), directory=True)
            manifest = read_file(package / "sources.json")
            if str(package) != source["root"] or manifest is None or records.digest(manifest) != dispatch._sha(source.get("manifest_sha256")):
                raise TaskGraphError("startup recovery original Codex package manifest changed")
            provenance = records.decode(manifest)
            packaged_host(package, provenance=provenance, expected="codex", resources=tuple(sorted(_BOOTSTRAP_RESOURCES)))
            if (source.get("version") != provenance["plugin_version"] or source.get("resources") !=
                    {name: provenance["payload_sha256"][name] for name in _BOOTSTRAP_RESOURCES}):
                raise TaskGraphError("startup recovery original Codex source resources changed")
        if receipt.get("dispatch_marker") == task_pool.CODEX_ACK:
            return {"source_seal": seal}
        preparation = task_pool.read_writer_preparation(index, receipt)
        launch = preparation["launch"]
        if (launch.get("package") != source["root"] or launch.get("sources_sha256") != source["manifest_sha256"]
                or launch.get("host") != "codex" or launch.get("role") != "default"
                or launch.get("role_definition_sha256") is not None
                or preparation.get("task_revision") != task.get("task_revision")):
            raise TaskGraphError("default startup recovery requires the original Codex preparation")
        return {"source_seal": seal, "preparation": preparation}
    evidence = _original_named_writer_source(index, receipt, task["role"])
    if evidence["preparation"].get("task_revision") != task.get("task_revision"):
        raise TaskGraphError("startup recovery requires the original named Writer preparation and role source")
    return evidence


def verify_retained_codex_writer_source(index, receipt, role, original_source):
    """从私有原领取证明核对指定旧来源；不重新创建或更改任何绑定。"""
    evidence = _original_named_writer_source(index, receipt, role, retained_anchor=original_source)
    return evidence["source_seal"]["source"]


def _child_rollouts(thread):
    return [item for item in native._codex_sessions().glob(f"*/*/*/rollout-*-{thread}*.jsonl")
            if native.codex_rollout_thread(item) == thread]


def _rollout_digest(path):
    with open_file(path) as stream:
        if stream is None:
            raise native.NativeResultPending("Codex child segment changed during observation")
        before = os.fstat(stream.fileno())
        if (before.st_uid != os.getuid() or before.st_mode & 0o022 or before.st_size > MAX_CHILD):
            raise TaskGraphError("Codex child segment requires a bounded original file")
        fingerprint = hashlib.sha256()
        remaining = before.st_size
        while remaining:
            block = stream.read(min(65536, remaining))
            if not block:
                raise native.NativeResultPending("Codex child segment changed during observation")
            fingerprint.update(block)
            remaining -= len(block)
        after = path.lstat()
        if ((before.st_dev, before.st_ino, before.st_size, before.st_ctime_ns) !=
                (after.st_dev, after.st_ino, after.st_size, after.st_ctime_ns)):
            raise native.NativeResultPending("Codex child segment changed during observation")
        return fingerprint.digest()


def _check_child_segments(path, thread):
    segments = _child_rollouts(thread)
    if path not in segments:
        raise native.NativeResultPending("await the original Codex startup rollout")
    if len(segments) > 1:
        original = _rollout_digest(path)
        if any(_rollout_digest(segment) != original for segment in segments if segment != path):
            raise TaskGraphError("Codex child has additional segmented activity before binding")


def recovery_rollouts(thread):
    """仅在撤销时检查系统账户的归档，活动段和归档段并存时拒绝推测。"""
    archive = native._codex_sessions().parent / "archived_sessions"
    paths = _child_rollouts(thread)
    try:
        archive.lstat()
    except FileNotFoundError:
        return paths
    if archive.resolve(strict=True) != archive or not archive.is_dir():
        raise TaskGraphError("invalid Codex archive")
    return paths + [p for p in archive.iterdir() if native.codex_rollout_thread(p, recovery=True) == thread]


def _unique_codex_rollout(path, thread, *, recovery=False):
    if (recovery_rollouts(thread) if recovery else _child_rollouts(thread)) != [path]:
        raise TaskGraphError("startup recovery requires unique original unsegmented Codex rollouts")


def _codex_parent_rollouts(owner, selected):
    paths = sorted(_child_rollouts(owner), key=lambda p: (p.name, str(p)))
    if selected not in paths:
        raise TaskGraphError("startup evidence requires the original PM rollout")
    return paths


def _observe_parents(root, owner, path, call_id, **options):
    if (call_id is not None and not CALL_ID.fullmatch(call_id)) or not path.is_absolute() or ".." in path.parts:
        raise TaskGraphError("native creation requires a physical parent log and actual call ID")
    if native.codex_rollout_thread(path) != owner:
        raise TaskGraphError("Codex native creation requires the original PM's dated parent rollout")
    return ParentRollouts(root, owner, path, _codex_parent_rollouts(owner, path), **options)


def _codex_call_for_agent(parents, path, agent):
    """只解析定位符。仍须完整核对原段调用、启动、结果、子会话及各段唯一性。"""
    def candidate(_, row):
        item = row.get("payload")
        if not isinstance(item, dict):
            return None
        if row.get("type") == "event_msg" and item.get("type") == "item_completed":
            activity = item.get("item")
            if (isinstance(activity, dict) and activity.get("type") == "SubAgentActivity"
                    and activity.get("kind") == "started" and activity.get("agent_path") == agent):
                return "start", activity.get("id")
            if (codex_v1.activity(row).get("tool") == "spawn_agent"
                    and activity.get("receiver_thread_ids") == [agent] and SESSION_UUID.fullmatch(agent)):
                return "v1", activity.get("id")
        elif (row.get("type") == "response_item" and item.get("type") == "function_call"
              and item.get("namespace") == "collaboration" and item.get("name") == "spawn_agent"):
            if _collaboration_arguments(item).get("task_name") == agent.removeprefix("/root/"):
                return "spawn", item.get("call_id")
        return None

    # 同名重试或旧分段残留不能靠先后顺序消歧。显式调用 ID 的传统路径不依赖名称检索。
    for segment in parents.paths:
        if segment != path and parents.events(segment, candidate):
            raise TaskGraphError("ambiguous Codex child name across original PM segments")
    events = [event for event, _ in parents.events(path, candidate)]
    if not events or len(events) == 1 and events[0][0] == "spawn":
        raise native.NativeResultPending("await the original Codex spawn and start activity for this child")
    call_id = events[0][1]
    if (not isinstance(call_id, str) or not CALL_ID.fullmatch(call_id)
            or events not in ([("spawn", call_id), ("start", call_id)], [("v1", call_id)])):
        raise TaskGraphError("ambiguous Codex child name or conflicting native start activity")
    return call_id


def _collaboration_arguments(item):
    raw = item.get("arguments")
    args = records.decode(raw.encode("utf-8")) if isinstance(raw, str) else None
    if not isinstance(args, dict):
        raise TaskGraphError("native parent collaboration call has invalid arguments")
    return args


def _reject_unbound_contact(row, agent, thread):
    # 宿主可能在父端已记录发送和 interacted 时完成子端首轮，子端还没有 MESSAGE。
    # 只在首次绑定前检查。已绑定后的同 ID 续派不能反过来污染首轮证明。
    item = row.get("payload")
    if not isinstance(item, dict):
        return
    if (row.get("type"), item.get("type"), item.get("namespace")) == ("response_item", "function_call", "collaboration"):
        if _collaboration_arguments(item).get("target") in (agent, agent.rsplit("/", 1)[-1], thread):
            raise _ExtraStartupMessage()
    if row.get("type") == "event_msg" and item.get("type") == "item_completed":
        activity = item.get("item")
        if (isinstance(activity, dict) and activity.get("type") == "SubAgentActivity"
                and activity.get("kind") == "interacted" and
                (activity.get("agent_path") == agent or activity.get("agent_thread_id") == thread)):
            raise _ExtraStartupMessage()


def _startup_terminal_parent(root, owner, path, child, agent, creation, *, parents, manual, marker):
    if not manual:
        _unique_codex_rollout(path, owner)
    thread, turn = child["thread_id"], child["turn_id"]
    short_name = agent.rsplit("/", 1)[-1]
    phase = None
    inventories = set()
    send_id = None
    observed_ids = set()

    def project(number, row):
        nonlocal phase, send_id
        if number == 0 and native.codex_session_metadata(row, owner, root) is None:
            raise TaskGraphError("startup recovery terminal evidence is not from the original PM")
        item = row.get("payload")
        if not isinstance(item, dict):
            return None
        if row.get("type") == "event_msg" and item.get("type") == "item_completed":
            a = item.get("item")
            if isinstance(a, dict) and a.get("type") == "SubAgentActivity":
                # 同一调用 ID 决不能再指向其它线程，哪怕另有一条看似正确的活动。
                # 真正无关的兄弟实例同时拥有独立的路径、线程和调用 ID。
                activity_id = a.get("id")
                if isinstance(activity_id, str):
                    observed_ids.add(activity_id)
                if (a.get("agent_path") != agent and a.get("agent_thread_id") != thread
                        and activity_id not in (creation["call_id"], "subagent-completed-" + turn)
                        and (send_id is None or activity_id != send_id)):
                    return None
                if (item.get("thread_id") != owner or a.get("agent_path") != agent or a.get("agent_thread_id") != thread):
                    raise TaskGraphError("startup recovery terminal activity belongs to a different native child")
                if phase is None and (a.get("kind"), a.get("id")) == ("started", creation["call_id"]):
                    phase = "started"
                    return ("start", None)
                if phase == "sending" and (a.get("kind"), a.get("id")) == ("interacted", send_id):
                    phase = "interacted"
                    return ("interaction", send_id)
                if phase in {"created", "sent"} and (a.get("kind"), a.get("id")) == ("completed", "subagent-completed-" + turn):
                    phase = "completed"
                    return ("complete", None)
                raise TaskGraphError("startup recovery native child has ambiguous or later parent activity")
        if row.get("type") != "response_item":
            return None
        call_id = item.get("call_id")
        kind = item.get("type")
        if isinstance(call_id, str) and kind in {"function_call", "function_call_output"}:
            # 不保留无关调用正文。先见到同 ID 的其它调用或结果时，不能再用它证明唯一发送。
            seen_id = call_id in observed_ids
            observed_ids.add(call_id)
            if call_id == creation["call_id"]:
                if kind == "function_call" and not seen_id and phase is None:
                    return ("spawn", None)
                if kind == "function_call_output" and phase == "started":
                    phase = "created"
                    return ("created", None)
                raise TaskGraphError("startup recovery parent creation is ambiguous or out of order")
            if call_id == send_id:
                if kind != "function_call_output" or phase != "interacted" or item.get("output") != "":
                    raise TaskGraphError("startup recovery requires one matching empty send_message result")
                phase = "sent"
                return ("send_result", send_id)
        if (item.get("type"), item.get("namespace")) == ("function_call", "collaboration"):
            args = _collaboration_arguments(item)
            if manual and item.get("name") == "spawn_agent":
                name = args.get("task_name")
                if isinstance(name, str) and (name in {marker, short_name} or name.endswith("_" + marker)):
                    raise TaskGraphError("manual startup settlement found another creation for the original claim")
            if args.get("target") in (agent, short_name, thread):
                if phase == "completed":
                    raise TaskGraphError("startup recovery native child received later parent activity")
                if not manual:
                    raise _ExtraStartupMessage()
                if (phase != "created" or child["tool_activity"] or item.get("name") != "send_message"
                        or set(args) != {"target", "message"} or args["target"] == thread
                        or not isinstance(args["message"], str) or not args["message"].strip()
                        or not isinstance(call_id, str) or not CALL_ID.fullmatch(call_id) or seen_id):
                    raise TaskGraphError("manual startup settlement requires one original send_message before completion")
                phase = "sending"
                send_id = call_id
                return ("send", send_id)
            if phase == "completed" and item.get("name") == "list_agents" and not args:
                if not isinstance(call_id, str) or not CALL_ID.fullmatch(call_id) or call_id in inventories:
                    raise TaskGraphError("startup recovery native inventory is ambiguous")
                inventories.add(call_id)
                return ("inventory_call", call_id)
        if kind == "function_call_output" and isinstance(call_id, str) and call_id in inventories:
            output = item.get("output")
            result = records.decode(output.encode("utf-8")) if isinstance(output, str) else None
            rows = result.get("agents") if isinstance(result, dict) else None
            if (not isinstance(rows, list) or not all(isinstance(row, dict) and isinstance(row.get("agent_name"), str)
                                                     for row in rows)
                    or not any(row["agent_name"] == "/root" for row in rows)):
                raise TaskGraphError("startup recovery native inventory lacks its original PM")
            child_rows = [row for row in rows if agent == row["agent_name"] or thread == row.get("agent_thread_id")]
            terminal = not child_rows
            if manual and len(child_rows) == 1:
                current = child_rows[0]
                status = current.get("agent_status")
                terminal = (current["agent_name"] == agent and current.get("agent_thread_id", thread) == thread
                            and isinstance(status, dict) and set(status) == {"completed"}
                            and status["completed"] == child["acknowledgment"])
            return ("inventory_result", (call_id, terminal))
        return None

    events = [event for segment in parents.paths for event in parents.events(segment, project, limit=1024)]
    parents.check_current(_codex_parent_rollouts(owner, path))
    if events[:3] != [(("spawn", None), creation["call_sha256"]),
                      (("start", None), creation["startup"]["activity_sha256"]),
                      (("created", None), creation["result_sha256"])]:
        raise TaskGraphError("startup recovery parent creation changed during terminal observation")
    events = events[3:]
    contact = {}
    if send_id is not None:
        if [kind for (kind, _), _ in events[:3]] != ["send", "interaction", "send_result"]:
            raise TaskGraphError("manual startup settlement lacks the complete send_message evidence")
        contact["send_message"] = {"call_id": send_id, "call_sha256": events[0][1],
                                   "activity_sha256": events[1][1], "result_sha256": events[2][1],
                                   "child_message_sha256": child.get("message_sha256")}
        events = events[3:]
    elif "message_sha256" in child:
        raise TaskGraphError("Codex startup MESSAGE lacks the original PM's matching send_message")
    if not events or events[0][0] != ("complete", None):
        raise native.NativeResultPending("await the original PM's native completion of the exact child turn")
    pending, seen, first_absent, latest = {}, set(), None, None
    for (kind, entry), sha in events[1:]:
        if kind == "inventory_call":
            pending[entry] = sha
        elif kind == "inventory_result":
            call_id, absent = entry
            if call_id not in pending or call_id in seen:
                raise TaskGraphError("startup recovery parent inventory has ambiguous native results")
            latest = (call_id, absent, pending.pop(call_id), sha)
            seen.add(call_id)
            if absent and first_absent is None:
                first_absent = latest
            elif first_absent is not None and not absent:
                raise TaskGraphError("startup recovery native child reappeared in a later inventory")
    if pending or latest is None or not latest[1]:
        raise native.NativeResultPending("await an original PM native inventory confirming the child terminal state")
    return {**contact, "completion_sha256": events[0][1], "inventory_call_id": first_absent[0],
            "inventory_call_sha256": first_absent[2], "inventory_result_sha256": first_absent[3]}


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


def _claude_call_for_marker(path, marker):
    def candidate(_, row):
        message = row.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if row.get("type") != "assistant" or not isinstance(content, list):
            return None
        for item in content:
            if (isinstance(item, dict) and item.get("type") == "tool_use" and item.get("name") == "Agent"
                    and isinstance(item.get("input"), dict) and item["input"].get("description") == marker):
                call_id = item.get("id")
                if not isinstance(call_id, str) or not CALL_ID.fullmatch(call_id):
                    raise TaskGraphError("invalid Claude Agent call ID")
                return call_id
        return None

    # 原观察器在全量复核中拒绝同一行或其它行里的第二个同标记调用。
    events = _native_events(path, candidate, limit=1)
    if not events:
        raise native.NativeResultPending("await the marked Claude Agent call")
    return events[0][0]


def _claude_event(root, owner, marker, call_id, row, *, startup=None):
    message = row.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if row.get("type") not in {"assistant", "user"} or not isinstance(content, list):
        return None
    matches = []
    for item in content:
        if not isinstance(item, dict):
            continue
        if row["type"] == "assistant" and item.get("type") == "tool_use" and item.get("name") == "Agent":
            args = item.get("input")
            if isinstance(args, dict) and args.get("description") == marker and item.get("id") != call_id:
                raise TaskGraphError("more than one Claude Agent call names the current claim")
            if item.get("id") == call_id:
                if not isinstance(args, dict) or args.get("description") != marker:
                    raise TaskGraphError("Claude Agent call does not match this claim marker")
                if startup is not None and args.get("prompt") != startup:
                    raise TaskGraphError("Claude startup prompt differs from the prepared invocation")
                matches.append({"kind": "call", "role": args.get("subagent_type"), "uuid": row.get("uuid"),
                                "options": {name: args[name] for name in ("model", "effort")
                                            if args.get(name) is not None}})
        elif row["type"] == "user" and item.get("type") == "tool_result" and item.get("tool_use_id") == call_id:
            matches.append({"kind": "result", "output": row.get("toolUseResult"), "error": item.get("is_error"),
                            "parent": row.get("parentUuid"), "source": row.get("sourceToolAssistantUUID")})
    if not matches:
        return None
    if (len(matches) != 1 or row.get("isSidechain") is not False or row.get("sessionId") != owner
            or row.get("cwd") != str(root) or message.get("role", row["type"]) != row["type"]):
        raise TaskGraphError("Claude native call does not match the original parent, project and call identity")
    return matches[0]


def _native_creation_proof(root, host, owner, path, call_id, marker, role, *, execution_root, prepared_arguments, codex_fields,
                           recovering=False, bound_agent=None, require_ack=False, parents=None, allow_refresh=True,
                           infer_agent=None):
    if ((infer_agent is None and not CALL_ID.fullmatch(call_id))
            or not path.is_absolute() or ".." in path.parts):
        raise TaskGraphError("native creation requires a physical parent log and actual call ID")
    if host == "codex" and parents is None:
        parents = _observe_parents(root, owner, path, call_id)
    # 宿主可能在检查期间追加活动。只在锁外重做只读观察，复核既有前缀后再读新增行，
    # 重跑全部唯一性及子实例检查。不得重放原生调用或任何发布操作。
    for attempt in range(3):
        try:
            actual_id = _codex_call_for_agent(parents, path, infer_agent) if infer_agent is not None else call_id
            proof = _creation_from_rollouts(root, host, owner, path, actual_id, marker, role, execution_root,
                                             prepared_arguments, codex_fields, recovering, bound_agent,
                                             require_ack, parents)
            if parents is not None:
                parents.check_current(_codex_parent_rollouts(owner, path))
            return proof
        except ParentAdvanced:
            if not allow_refresh or attempt == 2:
                raise
            parents.refresh(_codex_parent_rollouts(owner, path))


def _creation_from_rollouts(root, host, owner, path, call_id, marker, role, execution_root, prepared_arguments,
                            codex_fields, recovering, bound_agent, require_ack, parents):
    if host == "codex":
        def v1_call(_, row):
            item = codex_v1.activity(row)
            if item.get("tool") == "spawn_agent" and (item.get("id") == call_id or marker in str(item.get("prompt"))):
                if item.get("id") != call_id:
                    raise TaskGraphError("another Codex creation names this claim")
                return True

        if any(parents.events(segment, v1_call, limit=1) for segment in parents.paths):
            args = codex_fields.get("codex_v1_arguments")
            if not prepared_arguments or recovering or not args or not (require_ack or bound_agent):
                raise TaskGraphError("Codex v1 requires the original prepared startup")
            child, turn, timestamp, call_sha, activity_sha, result_sha, nickname = codex_v1.creation(
                parents, path, owner, call_id, marker, role, args, bound_agent)
            rollout = _codex_startup_rollout(child, timestamp)
            startup = codex_v1.startup(rollout, execution_root, owner, child, turn, args,
                                       codex_fields["startup_acknowledgment"], _native_events, bool(bound_agent), nickname)
            if not bound_agent:
                _unique_codex_rollout(rollout, child)
            return child, False, {"path": str(path), "call_id": call_id, "call_sha256": call_sha,
                                  "result_sha256": result_sha, "startup": {**startup, "activity_sha256": activity_sha}}
        primary = codex_fields["native_arguments"]["task_name"]
        creation_activity = None

        def project(number, row):
            nonlocal creation_activity
            if creation_activity is not None and not recovering and bound_agent is None:
                _reject_unbound_contact(row, creation_activity["path"], creation_activity["thread"])
            event = _codex_event(root, owner, marker, call_id, primary, codex_fields["fallback_task_name"], number, row)
            if event is not None and event["kind"] == "activity" and isinstance(event["path"], str):
                creation_activity = event
            return event

        events = parents.events(path, project, limit=3)

        # 仅指定原段能给出有序的调用与结果。追加段 UUID 没有时间顺序，
        # 首绑、拒绝、核销和已绑定回放都要排除其它段中的同 ID 调用、结果或活动。
        def other_segment(number, row):
            event = _codex_event(root, owner, marker, call_id, primary, codex_fields["fallback_task_name"], number, row)
            if event is not None:
                raise TaskGraphError("ambiguous Codex creation call or result across original PM segments")
            if creation_activity is not None and not recovering and bound_agent is None:
                _reject_unbound_contact(row, creation_activity["path"], creation_activity["thread"])

        for segment in parents.paths:
            if segment != path:
                parents.events(segment, other_segment)
    else:
        home = _claude_projects()
        if (not SESSION_UUID.fullmatch(owner) or not path.is_relative_to(home)
                or len(path.relative_to(home).parts) != 2 or path.name != owner + ".jsonl"):
            raise TaskGraphError("Claude native creation requires the original PM's project transcript")
        startup = (prepared_arguments or {}).get("prompt")
        events = _native_events(path, lambda _, row: _claude_event(root, owner, marker, call_id, row, startup=startup))
    order = tuple(event["kind"] for event, _ in events)
    if len(order) < 2 or order == ("call", "activity"):
        raise native.NativeResultPending("await the matching native creation call and result")
    if order not in (("call", "result"), ("call", "activity", "result")):
        raise TaskGraphError("native creation evidence is out of order or ambiguous")
    (call, call_sha), (result, result_sha) = events[0], events[-1]
    activity, activity_sha = events[1] if len(events) == 3 else (None, None)
    short_name = host == "codex" and call["task_name"] == primary
    actual_role, output = call["role"], result["output"]
    if not isinstance(actual_role, str) or not NATIVE_ROLE.fullmatch(actual_role):
        raise TaskGraphError("native creation evidence lacks the actual requested role")
    codex_default = host == "codex" and role == "default"
    if codex_default and not call["explicit_role"]:
        raise TaskGraphError("Codex default requires an explicit native agent_type")
    if prepared_arguments is not None:
        selector, effort = (("agent_type", "reasoning_effort") if host == "codex"
                            else ("subagent_type", "effort"))
        options = {name: prepared_arguments[name] for name in ("model", effort) if name in prepared_arguments}
        if actual_role != prepared_arguments.get(selector) or call["options"] != options:
            raise TaskGraphError("native creation call differs from the prepared Writer arguments")
    if host == "codex":
        refused = output == f"unknown agent_type '{actual_role}'"
        if refused and activity is not None:
            raise TaskGraphError("Codex noncreation conflicts with a recorded native start")
        if refused and short_name:
            # 短名称拒绝没有子线程领取回执，不能作为这个领取未创建的证明。
            raise native.NativeResultPending("Codex short-name refusal cannot establish noncreation for the current claim")
        payload = records.decode(output.encode("utf-8")) if isinstance(output, str) and output.startswith("{") else None
        child = payload.get("task_name") if isinstance(payload, dict) else None
        agent = child if child == f"/root/{call['task_name']}" else None
    else:
        if not call["uuid"] or call["uuid"] != result["parent"] or call["uuid"] != result["source"]:
            raise TaskGraphError("Claude result does not link back to this exact Agent invocation")
        prefix = f"Error: Agent type '{actual_role}' not found. Available agents: "
        refused = result["error"] is True and isinstance(output, str) and output.startswith(prefix)
        role = f"xy-workflow:{role}"
        agent = None
        if (result["error"] is None or result["error"] is False) and isinstance(output, dict):
            status = output.get("status")
            if status in ("async_launched", "completed"):
                # 前台首轮已结束，可直接核对原始回执。即使被 Hook 拒绝的工具也计入次数。
                if status == "completed" and (
                    type(output.get("totalToolUseCount")) is not int or output["totalToolUseCount"] != 0
                    or output.get("content") != [{"type": "text", "text": "READY"}]
                ):
                    raise TaskGraphError("Claude foreground startup requires exactly READY and zero tool calls")
                # Claude 的前台 completed 回执不一定重复 description。原领取仍由已配对
                # 的父调用标记证明；此形态必须返回同一实际角色，任何明确冲突都不接受。
                if ("description" in output and output["description"] != marker
                        or "agentType" in output and output["agentType"] != actual_role):
                    raise TaskGraphError("Claude result conflicts with the original claim marker or Agent role")
                if output.get("description") == marker or (
                        status == "completed" and output.get("agentType") == actual_role):
                    agent = output.get("agentId")
    # 只把宿主明确在派发前拒绝不存在角色的固定结果当作未创建。普通错误、拒绝或超时
    # 可能发生在创建之后，保留领取。成功则必须核对实际角色与原任务角色一致。
    if not refused and agent is None:
        raise native.NativeResultPending("native creation outcome is unavailable or unsupported")
    if actual_role != role and (codex_default or not refused):
        raise TaskGraphError("native creation used a different role from the original claim")
    if agent is not None:
        validate_reference({"host": host, "agent_id": agent})
    startup = None
    if recovering:
        if host != "codex" or refused or activity is None:
            raise TaskGraphError("startup recovery requires a uniquely created Codex child and start activity")
        startup = {"activity": activity, "activity_sha256": activity_sha, "actual_role": actual_role}
    elif host == "codex" and not refused and (require_ack or short_name):
        # The retained claim selects the startup protocol, even on native replay.
        if activity is None:
            raise native.NativeResultPending("await the Codex start activity for the exact spawn call")
        startup = _codex_startup(root, execution_root, owner, actual_role, agent, activity, codex_fields["startup_acknowledgment"],
                                 parents=parents, parent=path, call_id=call_id, call_sha=call_sha, require_ack=require_ack,
                                 bound_replay=bound_agent == agent)
        startup["activity_sha256"] = activity_sha
    return agent, refused, {"path": str(path), "call_id": call_id, "call_sha256": call_sha, "result_sha256": result_sha,
                            **({"startup": startup} if startup is not None else {})}


def _creation_task(root, target, claim_sha, data):
    receipt = task_pool._original_claim(data["records"], target, None, action="native creation")
    if receipt["previous_sha256"] != claim_sha:
        raise TaskGraphError("native creation observation belongs to a different original claim")
    entry = data["records"][target["record"]]
    task_pool._verify_persisted_entry(root, target["record"], entry)
    snap = task_pool._snapshot(root, target["record"], validate_ready=False)
    task_pool._check_binding(entry, snap)
    task = task_pool._selected_task(snap, target)
    if (task.get("claim_basis_sha256") != receipt["previous_sha256"]
            or task.get("claim_prior_state") != receipt["prior_state"]):
        raise TaskGraphError("native creation requires the published original claim")
    return receipt, snap, task


def _creation_state(root, pm_id, receipt, snap, task, reference, not_created, index):
    bound = task.get("agent_ref")
    host, owner = closeout_host(pm_id)
    if bound and (bound["host"] != host or bound["agent_id"] == owner):
        raise TaskGraphError("native creation requires the original PM's distinct same-host binding")
    facts = {"active": active(task), "state": task["state"], "run": task_pool.host_event_basis(snap, task)}
    if bound:
        facts["agent_ref"] = bound
    sha = snap.descriptor["sha256"]
    if not bound and not active(task):
        release = task_pool._host_release(index, receipt)
        if (task["state"] == "WITHDRAWN" and task.get("withdrawal", {}).get("confirmation", {}).get("outcome")
                == "created_unbound_terminal"):
            archived = task_pool.startup_recovery_readback(index, receipt, task)
            if archived is None or "impact_review" not in archived["evidence"]:
                raise TaskGraphError("terminal withdrawal requires its original reviewed startup evidence")
            if reference is not None or not_created:
                raise TaskGraphError("reviewed terminal withdrawal cannot be bound or released as noncreation")
            return {**facts, "record_sha256": sha, **archived["release"], "outcome": "created_unbound_terminal",
                    "next_action": "inspect_original"}
        # 正式释放保留原领取基线。私有回执优先给出发布时的摘要，回包途中断时按同一原件
        # 的已释放状态恢复，不能把未发布的准备记录当作释放。
        if release or task["state"] == receipt["prior_state"] or (
                task["state"] == "WITHDRAWN" and task.get("withdrawal", {}).get("confirmation", {}).get("outcome")
                == "definitely_not_created"):
            if reference is not None:
                return {**facts, "record_sha256": sha, "status": "blocked",
                                 "observed_agent_ref": reference, "reason": "native_creation_conflicts_with_release",
                                 "next_action": "recheck_original_native_call"}
            return {**facts, "record_sha256": sha, "status": "released",
                             "sha256": release["sha256"] if release else sha, "next_action": "check_admission"}
    if bound:
        if not_created or (reference is not None and reference != bound):
            return {**facts, "record_sha256": sha, "status": "blocked",
                             "observed_agent_ref": reference, "reason": "native_creation_conflicts_with_binding",
                             "next_action": "recheck_original_native_call"}
        confirmation = task.get("withdrawal", {}).get("confirmation", {})
        if task["state"] == "WITHDRAWN" and confirmation.get("outcome") == "bound_undelivered":
            return {**facts, "record_sha256": sha, "status": "withdrawn", "outcome": "bound_undelivered",
                    "evidence_sha256": confirmation["evidence_sha256"], "next_action": "inspect_original"}
        return {**facts, "record_sha256": sha, "status": "bound", "sha256": sha,
                         "next_action": "read_bound_task"}
    if not task_pool._matches_claim(root, pm_id, task, receipt):
        raise TaskGraphError("native creation requires the current unbound claim")
    if reference is None and not not_created:
        return {**facts, "record_sha256": sha, "status": "waiting", "reason": "native_creation_unknown",
                         "missing": ["original_native_creation_result"], "next_action": "verify_original_native_call"}
    return None


def _reviewed_startup_child(root, execution, owner, role, agent, creation, acknowledgment, parents):
    activity = creation["startup"]["activity"]
    thread = activity["thread"]
    if (activity["owner"] != owner or activity["path"] != agent or not isinstance(thread, str)
            or thread == owner or not re.fullmatch(native.CODEX_THREAD_ID, thread)):
        raise TaskGraphError("manual settlement requires the original direct Codex child")
    path = _codex_startup_rollout(thread, activity["timestamp"])
    _unique_codex_rollout(path, thread)
    digest = _rollout_digest(path).hex()

    inherited, finals, invocations = {}, {}, set()
    started, completed, used_tool = False, False, False

    def project(number, row):
        nonlocal started, completed, used_tool
        if number and not started and (receipt := _codex_inherited_app_result(row)) is not None:
            result_id, fingerprint = receipt
            if result_id in inherited:
                raise TaskGraphError("manual settlement child repeated an inherited app result")
            inherited[result_id] = fingerprint
            return None
        _record_startup_final(row, finals)
        event = _codex_startup_event(execution, owner, role, agent, thread, acknowledgment, number, row,
                                     reviewed_terminal=True)
        if event is not None:
            started = started or event[0] == "start"
            completed = completed or event[0] == "complete"
        item = row.get("payload")
        if started and not completed and isinstance(item, dict):
            kind = item.get("type")
            call_id = item.get("call_id")
            if row.get("type") == "response_item" and isinstance(kind, str) and isinstance(call_id, str):
                if kind.endswith("_call"):
                    invocations.add(call_id)
                elif kind.endswith("_call_output") and call_id in invocations:
                    used_tool = True
            if row.get("type") == "event_msg" and kind == "item_completed":
                observed = item.get("item")
                if isinstance(observed, dict) and observed.get("type") in (
                        "CommandExecution", "McpToolCall", "DynamicToolCall", "WebSearch", "FileChange"):
                    used_tool = True
        return event

    events = _native_events(path, project, source="child", limit=5)
    order = tuple(event[0] for event, _ in events)
    message_sha = None
    if order == ("start", "delivery", "message", "final", "complete") and not used_tool:
        message_sha = events[2][1]
    elif order != ("start", "delivery", "final", "complete"):
        raise TaskGraphError("manual settlement requires exactly one original completed child turn")
    turn = events[0][0][1]
    if not isinstance(turn, str) or not re.fullmatch(native.CODEX_THREAD_ID, turn) or events[-1][0][1] != turn:
        raise TaskGraphError("manual settlement requires matching Codex turn identities")
    if not used_tool:
        # 没有配对工具回执不等于零工具。只允许复核这一条额外投递，仍按首绑规则
        # 严格核对配置、原生消息、ACK 与零工具，之后还必须与父端发送证据配对。
        startup = _codex_startup(root, execution, owner, role, agent, activity, acknowledgment,
                                 parents=parents, parent=Path(creation["path"]), call_id=creation["call_id"],
                                 call_sha=creation["call_sha256"], require_ack=True,
                                 reviewed_message_sha=message_sha)
        if (startup["source"], startup["turn_id"]) != (str(path), turn):
            raise native.NativeResultPending("reviewed Codex child changed during observation")
        _unique_codex_rollout(path, thread)
    elif inherited:
        _verify_codex_inherited_results(root, owner, Path(creation["path"]), creation["call_id"],
                                        creation["call_sha256"], inherited, parents=parents)
    if _rollout_digest(path).hex() != digest:
        raise native.NativeResultPending("reviewed Codex child changed during observation")
    return {"source": str(path), "thread_id": thread, "turn_id": turn, "source_sha256": digest,
            "tool_activity": used_tool, **({"message_sha256": message_sha} if message_sha else {}),
            "acknowledgment": acknowledgment, "outcome": "pm_reviewed_terminal"}


def _manual_impact(path, expected_sha, owner, target, claim_sha, child):
    raw = records.read_record(path)
    if records.digest(raw) != dispatch._sha(expected_sha):
        raise TaskGraphError("manual startup impact review changed")
    review = dispatch._object(records.decode(raw), {"schema_version", "pm_id", "target", "claim_sha256",
                                                    "child_sha256", "impact"}, "manual startup impact")
    if (type(review["schema_version"]) is not int or review["schema_version"] != 1
            or (review["pm_id"], review["target"], review["claim_sha256"], review["child_sha256"])
            != (owner, target, claim_sha, child["source_sha256"])):
        raise TaskGraphError("manual startup impact must identify the current PM, claim and original child bytes")
    task_pool.checked_text(review["impact"], "reviewed impact", 2500)
    return {"path": str(path), "sha256": expected_sha, "impact": review["impact"]}


def _recover_invalid_startup(root, pm_id, target, *, host, owner, claim_sha256, expected, capacity, policy,
                             native_parent_log, native_call_id, impact=None, impact_sha=None, confirm=None):
    manual = impact is not None
    if host != "codex" or capacity is None or native_parent_log is None or native_call_id is None:
        raise TaskGraphError("startup recovery requires Codex, the original parent call and current host capacity")
    claim_sha, expected = dispatch._sha(claim_sha256), dispatch._sha(expected)
    select_candidates((), capacity)
    deadline = time.monotonic() + LOCK_SECONDS
    with task_pool._index(root, pm_id, create=False, lock_deadline=deadline) as (index, data):
        receipt, snap, task = _creation_task(root, target, claim_sha, data)
        existing = task_pool.startup_recovery_readback(index, receipt, task)
        if existing is None and (not task_pool._matches_claim(root, pm_id, task, receipt)
                or task["state"] not in ({"RUNNING", "STOP_REQUESTED"} if manual else {"RUNNING"}) or (task.get("task_type") != "writer" and not task_pool.codex_ack_required(receipt))
                or task.get("native_creation_host") != "codex" or snap.descriptor["sha256"] != expected):
            raise TaskGraphError("startup recovery requires the unbound original RUNNING Codex Writer and current CAS")
        if existing is not None:
            if (task.get("agent_ref") or active(task) or expected not in {existing["before_sha256"],
                    existing["release"]["sha256"], snap.descriptor["sha256"]}
                    or existing["evidence"]["creation"]["path"] != str(native_parent_log)
                    or existing["evidence"]["creation"]["call_id"] != native_call_id
                    or manual != ("impact_review" in existing["evidence"])
                    or manual and (existing["evidence"]["impact_review"]["sha256"] != impact_sha
                                   or confirm != task_pool.startup_evidence_sha(existing["evidence"]))):
                raise TaskGraphError("startup recovery replay differs from the original recovered attempt")
            return {**existing["release"], "record_sha256": snap.descriptor["sha256"],
                    "outcome": "created_unbound_terminal", "active": False,
                    "startup_recovery_evidence": existing["evidence"],
                    "next_action": "inspect_original" if manual else "check_admission"}
        original_source = _original_startup_source(index, receipt, task)
    marker = _dispatch_marker(root, pm_id, receipt, task)
    fields = _codex_launch_fields(task["agent_alias"], marker)

    execution_root = Path(snap.descriptor["execution_roots"][task["id"]])
    parents = _observe_parents(root, owner, native_parent_log, native_call_id, index=index, marker=marker)

    def native_evidence(*, allow_refresh):
        agent, refused, creation = _native_creation_proof(root, host, owner, native_parent_log, native_call_id,
            marker, task["role"], prepared_arguments=(original_source["preparation"]["launch"]["native_arguments"]
                                                       if "preparation" in original_source else None),
            codex_fields=fields, execution_root=execution_root, recovering=True, parents=parents,
            allow_refresh=allow_refresh)
        if refused or agent is None:
            raise TaskGraphError("startup recovery is distinct from native noncreation")
        acknowledgment = fields["startup_acknowledgment"]
        if manual:
            child = _reviewed_startup_child(root, execution_root, owner, task["role"], agent, creation,
                                            acknowledgment, parents)
            review = _manual_impact(impact, impact_sha, pm_id, receipt["target"], claim_sha, child)
        else:
            child = _codex_startup(root, execution_root, owner, task["role"], agent, creation["startup"]["activity"],
                                   acknowledgment, parents=parents, parent=native_parent_log, call_id=native_call_id,
                                   call_sha=creation["call_sha256"], require_ack=True, recovering=True)
        terminal = _startup_terminal_parent(root, owner, native_parent_log, child, agent, creation,
                                            parents=parents, manual=manual, marker=marker)
        evidence = {**original_source, "original_record_sha256": expected,
                    "creation": creation, "child": child, "terminal": terminal,
                    "agent_ref": {"host": "codex", "agent_id": agent}}
        if manual:
            evidence["impact_review"] = review
        return evidence

    evidence = native_evidence(allow_refresh=True)
    if manual:
        confirmation_sha = task_pool.startup_evidence_sha(evidence)
        if confirm is None:
            return {"status": "review_ready", "confirm_sha256": confirmation_sha, "active": True,
                    "startup_recovery_evidence": evidence}
        if dispatch._sha(confirm) != confirmation_sha:
            raise TaskGraphError("manual startup confirmation does not match current terminal evidence")

    def check_observation(current):
        # 只有持原 PM 池锁、项目准入锁和原件 CAS 的当前变更可使用前置观察；写前再读
        # 旧包和两份真实原生日志，防止新回合、其他实例、变化后的准备或迟到回执核销新领取。
        if (_dispatch_marker(root, pm_id, receipt, current) != marker
                or current["agent_alias"] != task["agent_alias"]
                or _original_startup_source(index, receipt, current) != original_source
                or native_evidence(allow_refresh=False) != evidence):
            raise TaskGraphError("startup recovery original preparation or native terminal evidence changed")

    deadline = time.monotonic() + LOCK_SECONDS
    def readback():
        with task_pool._index(root, pm_id, create=False, lock_deadline=deadline) as (index, data):
            current, snap, task = _creation_task(root, target, claim_sha, data)
            published = task_pool.startup_recovery_readback(index, current, task)
            if published is None or published["evidence"] != evidence:
                return None
            return published, snap.descriptor["sha256"]

    try:
        task_pool.operate(root, pm_id, "release", capacity, receipt=receipt, expected=expected,
                          outcome="created_unbound_terminal", policy=policy, lock_deadline=deadline,
                          check_observation=check_observation, startup_recovery=evidence)
    except (OSError, ValueError):
        if (published := readback()) is None:
            raise
    else:
        if (published := readback()) is None:
            raise TaskGraphError("startup recovery CAS has no matching original readback")
    published, published_sha = published
    return {**published["release"], "record_sha256": published_sha, "outcome": "created_unbound_terminal", "active": False,
            "startup_recovery_evidence": evidence, "next_action": "inspect_original" if manual else "check_admission"}


def _creation(root, pm_id, target, *, host, owner, claim_sha256, agent_id, definitely_not_created, capacity, policy,
              native_parent_log=None, native_call_id=None, recover_invalid_startup=False, expected=None,
              impact=None, impact_sha=None, confirm=None):
    if recover_invalid_startup or impact is not None:
        if agent_id is not None or definitely_not_created or recover_invalid_startup and impact is not None:
            raise TaskGraphError("startup recovery is not a binding or a noncreation release")
        return _recover_invalid_startup(root, pm_id, target, host=host, owner=owner, claim_sha256=claim_sha256,
            expected=expected, capacity=capacity, policy=policy, native_parent_log=native_parent_log,
            native_call_id=native_call_id, impact=impact, impact_sha=impact_sha, confirm=confirm)
    if impact_sha is not None or confirm is not None:
        raise TaskGraphError("manual startup settlement requires the original PM impact review")
    if expected is not None:
        raise TaskGraphError("--expect-sha256 is only used for terminal startup recovery")
    claim_sha = dispatch._sha(claim_sha256)
    lookup = (host in {"codex", "claude"} and agent_id is not None and native_call_id is None
              and not definitely_not_created and native_parent_log is None)
    infer_agent = agent_id if host == "codex" and native_call_id is None else None
    if (infer_agent is None and (native_parent_log is None) != (native_call_id is None)
            or host != "antigravity" and agent_id is not None and native_parent_log is None and not lookup):
        raise TaskGraphError("native creation requires both a parent log and its call ID")
    reference, evidence, not_created = None, None, False
    parents = None
    deadline = time.monotonic() + LOCK_SECONDS
    with task_pool._index(root, pm_id, create=False, lock_deadline=deadline) as (index, data):
        receipt, snap, task = _creation_task(root, target, claim_sha, data)
        policy.require_current_claim(task, receipt)
        original_state = _creation_state(root, pm_id, receipt, snap, task, None, False, index)
        marker = _dispatch_marker(root, pm_id, receipt, task)
        role = task["role"]
        preparation = task_pool.read_writer_preparation(index, receipt)
        if lookup and preparation is None:
            raise TaskGraphError("stepwise creation requires the original parent log and its call ID")
        original_source = None
        if host in {"codex", "claude"} and packaged_host() is not None:
            from lib.harness.dispatch.task_delivery import claim_source

            # 发布绑定前核对领取来源。角色和命令由当前可信读取器复核。
            original_source = claim_source(index, target, receipt, task, host)
        codex_fields = {}
        if host == "codex":
            arguments = (preparation["launch"].get("native_arguments") if preparation is not None
                         else {"agent_type": role, "fork_turns": "none"})
            if not isinstance(arguments, dict) or arguments.get("agent_type") != role or arguments.get("fork_turns") != "none":
                raise TaskGraphError("Codex creation requires the verified original selector and fresh context")
            codex_fields = _codex_launch_fields(task["agent_alias"], marker, arguments)
            if infer_agent is not None and not SESSION_UUID.fullmatch(infer_agent) and infer_agent not in (
                    "/root/" + codex_fields["native_arguments"]["task_name"],
                    "/root/" + codex_fields["fallback_task_name"]):
                raise TaskGraphError("Codex child ID differs from the current claim's dispatch name")
    if lookup:
        native_parent_log = _prepared_parent(host, owner)
        if host == "claude":
            native_call_id = _claude_call_for_marker(native_parent_log, marker)
    if host == "antigravity":
        if native_parent_log is not None:
            raise TaskGraphError("Antigravity creation uses its existing native dispatch evidence")
        child = agent_id  # 原生 AGY 策略会在正式 bind 前核对调用、Prompt 与子会话。
    elif native_parent_log is None:
        if original_state["status"] != "waiting":
            return original_state
        return {**original_state, "dispatch_marker": marker, **codex_fields}
    else:
        prepared_arguments = None
        if preparation is not None:
            # prepare-agent 的首绑还核对该原领取冻结的 selector 与参数。
            launch = preparation["launch"]
            if original_source is None:
                from lib.harness.dispatch.source_identity import reader
                original_source = reader(PACKAGE)
            if (launch.get("package") != original_source["source_root"]
                    or launch.get("sources_sha256") != original_source["source_sha256"]
                    or launch.get("host") != host or launch.get("role") != role
                    or not task.get("agent_ref") and not _prepared_revision(preparation, task)
                    or not isinstance(launch.get("native_arguments"), dict)):
                raise TaskGraphError("native creation requires the original preparation source, revision and role")
            prepared_arguments = launch["native_arguments"]
            if host == "claude" and lookup:
                prepared_arguments = {**prepared_arguments, "prompt": CLAUDE_STARTUP}

        def native_proof(*, allow_refresh):
            return _native_creation_proof(root, host, owner, native_parent_log, native_call_id, marker, role,
                                          prepared_arguments=prepared_arguments, codex_fields=codex_fields,
                                          execution_root=Path(snap.descriptor["execution_roots"][task["id"]]),
                                          require_ack=(task_pool.codex_ack_required(receipt) or
                                                       task.get("native_creation_host") == "codex" and not task.get("agent_ref")),
                                          bound_agent=(task.get("agent_ref") or {}).get("agent_id"), parents=parents,
                                          allow_refresh=allow_refresh, infer_agent=infer_agent)

        try:
            if host == "codex":
                parents = _observe_parents(root, owner, native_parent_log, native_call_id,
                                            index=index, marker=marker, bound=bool(task.get("agent_ref")))
            child, not_created, evidence = native_proof(allow_refresh=True)
        except native.NativeResultPending as exc:
            if original_state["status"] != "waiting":
                raise
            # 已提交实际调用时只允许核对原调用，不能把等待回执再当成一次创建准备。
            return {**original_state, "reason": str(exc)}
        if (agent_id is not None and agent_id != child) or (definitely_not_created and not not_created):
            raise TaskGraphError("supplied creation outcome differs from the verified native result")
    if child == owner:
        raise TaskGraphError("native creation requires a distinct child")
    if child is not None:
        reference = validate_reference({"host": host, "agent_id": child})
    if not_created and definitely_not_created and capacity is None:
        raise TaskGraphError("native creation release requires current host capacity")

    def check_observation(current):
        if _dispatch_marker(root, pm_id, receipt, current) != marker:
            raise TaskGraphError("task revision changed after native creation was observed")
        if host == "codex" and current["agent_alias"] != task["agent_alias"]:
            raise TaskGraphError("task alias changed after native creation was observed")
        if parents is not None:
            parents.check_current(_codex_parent_rollouts(owner, native_parent_log))
            if current.get("agent_ref"):
                parents.binding(evidence)
        if policy.native_creation_host == "codex" and reference is not None and current.get("agent_ref") is None:
            execution = dispatch.execution_root(snap.source, current, root)
            current_role = require_codex_dispatch_role(root, pm_id, current["role"], execution=execution,
                                                       package=PACKAGE)
            if preparation is not None and current_role["definition_sha256"] != preparation["launch"].get(
                    "role_definition_sha256"):
                raise TaskGraphError("Codex user role changed after Writer preparation")

    def check_binding_publication(current):
        check_observation(current)
        if lookup and _prepared_parent(host, owner) != native_parent_log:
            raise TaskGraphError("original PM log changed during native lookup")
        if (not current.get("agent_ref") and evidence and ("startup" in evidence or lookup)
                and native_proof(allow_refresh=False) != (child, not_created, evidence)):
            raise TaskGraphError(f"{'Codex' if host == 'codex' else 'Claude'} startup evidence changed before first binding")
        if parents is not None and not current.get("agent_ref"):
            parents.binding(evidence, publish=True)

    def readback():
        with task_pool._index(root, pm_id, create=False, lock_deadline=deadline) as (index, data):
            current, snap, task = _creation_task(root, target, claim_sha, data)
            if current != receipt:
                raise TaskGraphError("original claim changed during native creation observation")
            task_pool.read_writer_preparation(index, current)
            check_observation(task)
            result = _creation_state(root, pm_id, current, snap, task, reference, not_created, index)
        if result is not None and evidence is not None:
            result["native_creation_evidence"] = evidence
        return result

    deadline = time.monotonic() + LOCK_SECONDS
    observed = readback()
    if observed is not None:
        return observed
    if not_created and not definitely_not_created:
        return {**original_state, "reason": "native_noncreation_verified", "next_action": "release_original_claim",
                "missing": [], "native_creation_evidence": evidence}
    try:
        if reference is not None:
            task_pool.bind(root, pm_id, receipt, reference, policy=policy, lock_deadline=deadline,
                           check_observation=check_binding_publication)
        else:
            task_pool.operate(root, pm_id, "release", capacity, receipt=receipt, outcome="definitely_not_created",
                              policy=policy, retain_host_release=True, lock_deadline=deadline,
                              check_observation=check_observation)
    except (ValueError, OSError):
        # 并发观察可能已经完成原件 CAS。只读回同一领取的已发布结果，不换版本重发写入，
        # 也不把实际冲突或发布失败改写成成功。
        observed = readback()
        if observed is None:
            raise
        return observed
    observed = readback()
    if observed is None:
        raise TaskGraphError("native creation transition could not be read back from the original")
    return observed


def _codex_user_role_directory() -> Path:
    from plugins.dispatch_preferences import host_root

    return host_root("codex") / "agents"


def _codex_role_file_name(path: Path, *, required: bool = False) -> str | None:
    try:
        body = read_file(path)
        name = tomllib.loads(body.decode("utf-8")).get("name") if body is not None else None
    except (tomllib.TOMLDecodeError, UnicodeError) as exc:
        if required:
            raise TaskGraphError(f"cannot inspect Codex role definition: {path}") from exc
        return None
    except (ValueError, OSError) as exc:
        raise TaskGraphError(f"cannot inspect Codex role definition: {path}") from exc
    return name.strip() if isinstance(name, str) else None


def _check_codex_role_scope(agents: Path, role: str, *, kind: str, user_definition: Path | None = None) -> None:
    reason = f"codex_{kind}_role_conflict"
    config = agents.parent / "config.toml"
    try:
        body = read_file(config)
        settings = tomllib.loads(body.decode("utf-8")).get("agents", {}) if body is not None else {}
    except (ValueError, OSError) as exc:
        raise TaskGraphError(f"cannot inspect Codex role configuration: {config}") from exc
    if isinstance(settings, dict):
        if role in settings:
            raise TaskGraphError(f"{reason}: {config} ({role})")
        # Native Codex resolves relative config_file paths here and uses the file's name when present.
        for declared, entry in settings.items():
            location = entry.get("config_file") if isinstance(entry, dict) else None
            if isinstance(location, str) and location:
                path = config.parent / location
                if _codex_role_file_name(path) == role:
                    raise TaskGraphError(f"{reason}: {config} ({declared} -> {path})")

    if agents.is_symlink():
        raise TaskGraphError(f"cannot inspect Codex role directory: {agents}")
    if not agents.exists():
        return
    files = (path for path in agents.iterdir() if path.suffix == ".toml" and path != user_definition
             and (path.is_symlink() or not path.is_dir()))
    for index, path in enumerate(files):
        if index >= 512:
            raise TaskGraphError(f"Codex role inventory exceeds 512 files: {agents}")
        if _codex_role_file_name(path, required=path.name == f"{role}.toml") == role:
            raise TaskGraphError(f"{reason}: {path}")


def check_codex_project_role(project: Path, role: str) -> None:
    """Keep the native selector clear of project-scoped definitions of this role."""
    scopes = (project, *project.parents)
    for index, root in enumerate(scopes):
        marker = root / ".git"
        if not marker.is_symlink() and (marker.is_dir() or marker.is_file()):
            scopes = scopes[:index + 1]
            break
    else:
        scopes = (project,)
    for scope in scopes:
        _check_codex_role_scope(scope / ".codex/agents", role, kind="project")


def codex_role_preflight(project: Path, pm_id: str, role: str, definition: Path, *, root=PACKAGE) -> dict:
    """Validate the observed user role before reserving or starting a Codex agent."""
    manifest_body = read_file(root / "sources.json")
    manifest = records.decode(manifest_body) if manifest_body is not None else None
    if not isinstance(manifest, dict) or manifest.get("plugin_name") != "xy-workflow":
        raise TaskGraphError("role preflight requires the current packaged Codex workflow")
    template = f"native-agent-templates/codex/{role}.toml"
    role_source = f"roles/{role}.md"
    adapter = "plugins/codex/native-agent-context.md"
    dependencies = ("product/ROLES.yaml", "platforms/codex/WORKER_CONSTRAINTS.md", adapter)
    resources = (template, role_source, *dependencies)
    packaged_host(root, provenance=manifest, expected="codex")
    host, _, native_pm = pm_id.partition(":")
    if host != "codex" or not definition.is_absolute() or ".." in definition.parts:
        raise TaskGraphError("role preflight requires a Codex PM and its observed absolute definition path")
    validate_reference({"host": host, "agent_id": native_pm}, "role preflight PM identity")
    user_directory = _codex_user_role_directory()
    user_definition = user_directory / f"{role}.toml"
    if definition != user_definition:
        return {"status": "blocked", "role": role, "definition": str(definition),
                "reason": "codex_role_requires_user_definition", "user_definition": str(user_definition)}
    check_codex_project_role(project, role)
    _check_codex_role_scope(user_directory, role, kind="user", user_definition=user_definition)

    # 当前包摘要与实际读到的模板、约束和角色必须一致；同一路径及版本可对应不同字节。
    bodies = {name: read_file(root / name) for name in resources}
    digests = {}
    for name, body in bodies.items():
        if body is None:
            raise TaskGraphError("Codex role source digest mismatch: " + name)
        digests[name] = records.digest(body)
        if digests[name] != manifest["payload_sha256"].get(name):
            raise TaskGraphError("Codex role source digest mismatch: " + name)
    projections, source_files = manifest.get("projections"), manifest.get("source_files")
    projection = projections.get(template) if isinstance(projections, dict) else None
    if (not isinstance(projection, dict) or not isinstance(source_files, dict)
            or projection.get("source") != role_source or projection.get("adapter") != adapter
            or projection.get("transform") != "codex-managed-role-bootstrap-v1"
            or projection.get("source_sha256") != digests[role_source]
            or projection.get("projection_sha256") != digests[template]
            or projection.get("dependencies") != {name: digests[name] for name in dependencies}
            or any(source_files.get(name) != digests[name] for name in (role_source, *dependencies))):
        raise TaskGraphError("Codex role projection does not match its package sources")
    expected = tomllib.loads(bodies[template].decode("utf-8"))
    fields = {"name", "description", "developer_instructions"}
    if set(expected) != fields or expected["name"] != role or not all(isinstance(v, str) for v in expected.values()):
        raise TaskGraphError("Codex packaged role template has invalid managed fields")
    body = read_file(definition)
    selected = tomllib.loads(body.decode("utf-8")) if body is not None else {}
    current = all(selected.get(field) == expected[field] for field in fields)
    return {"status": "matched" if current else "blocked", "role": role, "definition": str(definition),
            "definition_sha256": records.digest(body) if body is not None else None,
            "template_sha256": digests[template], "plugin_version": manifest["plugin_version"],
            "sources_sha256": records.digest(manifest_body),
            **({} if current else {"reason": "codex_role_definition_mismatch",
                                   "recovery": "Observe the matching user-level definition from the current package."})}


def require_codex_user_role(project, pm_id, role, definition=None, *, execution=None, package=PACKAGE):
    observed = definition if definition is not None else _codex_user_role_directory() / f"{role}.toml"
    result = codex_role_preflight(project, pm_id, role, observed, root=package)
    if result["status"] != "matched":
        raise TaskGraphError(result["reason"])
    if execution is not None and execution != project:
        check_codex_project_role(execution, role)
    return result


def require_codex_dispatch_role(project, pm_id, role, *, execution=None, package=PACKAGE):
    if role != "default":
        return require_codex_user_role(project, pm_id, role, execution=execution, package=package)
    check_codex_project_role(project, role)
    _check_codex_role_scope(_codex_user_role_directory(), role, kind="user")
    if execution is not None and execution != project:
        check_codex_project_role(execution, role)
    return {"definition_sha256": None}


def _native_launch(root, pm_id, role, selector, definition, source_sha, access, native_fields, claude_version,
                   *, package=PACKAGE):
    host, _ = closeout_host(pm_id)
    if host not in {"codex", "claude"} or os.environ.get("AGENT_WORKFLOW_PLUGIN_ROOT") != str(PACKAGE):
        raise TaskGraphError("Agent preparation requires the verified Codex or Claude package helper")
    if access != "available":
        raise TaskGraphError(f"observed native creation access: {access}")

    body = read_file(package / "sources.json")
    if body is None or records.digest(body) != dispatch._sha(source_sha):
        raise TaskGraphError("loaded native package source SHA-256 differs from this helper")
    metadata = records.decode(body)
    if role == "default":
        # 宿主内置角色没有模板。仍核对同源包、同名覆盖及偏好；可选任务类型由任务图限定。
        if host != "codex" or selector != role or definition is not None:
            raise TaskGraphError("default requires the explicit built-in Codex selector without a role override")
        packaged_host(package, provenance=metadata, expected=host, resources=(PREFERENCE_SOURCE,))
    else:
        role_source = f"roles/{role}.md"
        native_source = (f"agents/{role}.md" if host == "claude"
                         else f"native-agent-templates/codex/{role}.toml")
        packaged_host(package, provenance=metadata, expected=host,
                      resources=(role_source, native_source, PREFERENCE_SOURCE))
        projection = metadata.get("projections", {}).get(native_source, {})
        if projection.get("source") != role_source:
            raise TaskGraphError("native role projection does not match the canonical Agent role")
    if host == "claude":
        if selector != f"{metadata['plugin_name']}:{role}" or definition is not None:
            raise TaskGraphError("Claude preparation requires the observed plugin-qualified Agent role")
        if projection.get("transform") != "claude-agent-frontmatter-envelope-v1":
            raise TaskGraphError("Claude projected Agent has an unexpected source format")
        effort_field = "effort"
        arguments = {"subagent_type": selector}
    else:
        if role == "default":
            role_check = require_codex_dispatch_role(root, pm_id, role, package=package)
        elif selector != role or definition is None:
            raise TaskGraphError("Codex preparation requires the observed named definition from the user role directory")
        else:
            role_check = require_codex_user_role(root, pm_id, role, definition, package=package)
            if role_check["sources_sha256"] != source_sha:
                raise TaskGraphError("Codex loaded source changed during role preflight")
        if claude_version is not None:
            raise TaskGraphError("Claude client version only applies to Claude")
        effort_field = "reasoning_effort"
        arguments = {"agent_type": selector, "fork_turns": "none"}

    provided_fields = set(native_fields)
    if provided_fields - {"model", effort_field}:
        raise TaskGraphError("native option fields do not match the selected host's creation tool")
    from plugins.dispatch_preferences import resolve_preferences

    try:
        preferences = resolve_preferences(host, selector, root)["preferences"]
    except (ValueError, OSError) as exc:
        if isinstance(exc, TaskGraphError):
            raise
        raise TaskGraphError("native dispatch preferences could not be read safely") from exc

    for key, field in (("model", "model"), ("effort", effort_field)):
        if key not in preferences or (key == "model" and preferences[key] == "inherit"):
            continue
        if field not in provided_fields:
            raise TaskGraphError(f"native creation tool lacks configured {field} support")
        if host == "claude" and field == "effort":
            if (claude_version is None or not re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,6}){2}", claude_version)
                    or tuple(map(int, claude_version.split("."))) < (2, 1, 292)):
                raise TaskGraphError("Claude Agent effort requires an observed client version of at least 2.1.292")
        arguments[field] = preferences[key]
    return {"host": host, "role": role, "package": str(package), "sources_sha256": source_sha,
            "role_definition_sha256": role_check.get("definition_sha256") if host == "codex" else None,
            "native_arguments": arguments}


def _prepared_revision(proof, task):
    return all(proof.get(field) == task.get(field) for field in ("task_revision", "qa_review_revision"))


def _claim_state(root, pm_id, target, claim_sha, launch, *, previous=None, issue=False):
    # 领取已经持久化，短暂争锁不能重做领取。只在读回和发布各自的锁边界有限等待。
    with task_pool._index(root, pm_id, create=False, lock_deadline=time.monotonic() + LOCK_SECONDS) as (index, data):
        target = {**target, "record": task_pool._required_name(data["records"], target["record"])}
        claim, snap, task = _creation_task(root, target, claim_sha, data)
        proof = task_pool.read_writer_preparation(index, claim)
        if proof is None or proof["launch"] != launch:
            raise TaskGraphError("original Agent preparation or its source, role or effective preferences changed")
        state = _creation_state(root, pm_id, claim, snap, task, None, False, index)
        if state["status"] == "waiting" and (task["state"] != "RUNNING" or not _prepared_revision(proof, task)):
            raise TaskGraphError("original Agent must still be running unbound at its prepared revision")
        if previous is not None and previous != (claim, snap.descriptor["sha256"], state):
            raise TaskGraphError("original changed during Agent preparation; inspect the current claim")
        if proof.get("reuse"):
            state["reuse"] = proof["reuse"]
        elif issue:
            task_pool.consume_launch_permit(root, index, claim, snap, proof)
        return claim, snap, task, state


def _pack(root, pm_id, claim, snap, task, marker, host):
    from lib.harness.task_graph.cli import export_current_task_pack

    target, original_sha = claim["target"], snap.descriptor["sha256"]
    original = Path(target["record"])
    # 复用 Full/Light 原件投影和跨登记决定核对，避免将旧批准或旁支任务交给执行者。
    exported = export_current_task_pack(snap.source, task["id"], root=root, record_path=original)
    if task.get("solution_decisions") and not shared_solution_records.filter_ready(original, [task], [task["id"]]):
        raise TaskGraphError("Agent preparation requires current shared solution approvals")
    body = (json.dumps(exported, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    handoff = handoff_policy(host)
    scratch = records.scratch_workspace(root, target["request_id"], handoff=handoff)["scratch_dir"]
    destination = Path(scratch) / f"{marker}-pre-bind.json"
    try:
        task_pool.write_observation_receipt(root, pm_id, target["request_id"], str(destination), body,
                                            handoff=handoff, lock_deadline=time.monotonic() + LOCK_SECONDS)
    except FileExistsError:
        if read_file(destination) != body:
            raise TaskGraphError("existing pre-bind pack differs from the current original Agent projection") from None
    if host == "claude":
        task_pool.arm_claude_observation(root, pm_id, target, original_sha)
    return {"path": str(destination), "sha256": records.digest(body)}


def prepare_agent(root, pm_id, target, expected, capacity, *, role, selector, definition, source_sha,
            access, native_fields, claude_version, register, title, recover, resume_unissued=False):
    """Claim one admitted Agent or recover its original preparation without invoking a host."""
    result = {"target": target}
    phase = "preflight"
    next_action = "recheck_selected_original_and_native_facts"
    try:
        retry = recover or resume_unissued
        if (title is not None and not register) or (retry and register) or (recover and resume_unissued):
            raise TaskGraphError("use --title only with --register; recovery reuses the original registration")
        select_candidates((), capacity)
        for field in ("request_id", "task_id"):
            task_pool.checked_text(target[field], field, 256)
        claim_sha = dispatch._sha(expected)
        target = {**target, "record": str(dispatch.record_locator(target["record"], root=root))}
        result["target"] = target
        original = None
        if retry:
            from lib.harness.dispatch.task_delivery import claim_source

            with task_pool._index(root, pm_id, create=False, lock_deadline=time.monotonic() + LOCK_SECONDS) as (index, data):
                target["record"] = task_pool._required_name(data["records"], target["record"])
                claim, _, task = _creation_task(root, target, claim_sha, data)
                original = claim_source(index, target, claim, task, packaged_host())
            # 恢复可提交原摘要或当前摘要。实际能力、偏好和角色仍用当前实体复核。
            if source_sha == original["source_sha256"]:
                from lib.harness.dispatch.source_identity import reader
                source_sha = reader(PACKAGE)["source_sha256"]
        launch = _native_launch(root, pm_id, role, selector, definition, source_sha, access, native_fields,
                                claude_version, package=PACKAGE)
        if original is not None:
            # _claim_state 仍逐字段匹配原准备，不改动原 SHA 或启动许可。
            launch.update(package=original["source_root"], sources_sha256=original["source_sha256"])
        policy = dispatch_policy(pm_id)
        if resume_unissued:
            if not task_pool.current_native_pm(root, pm_id, policy.native_creation_host):
                raise TaskGraphError("first launch requires the original native PM")
            if not capacity["host_available_subagents"]:
                raise TaskGraphError("require fresh host capacity before first launch")
        if not retry:
            if register:
                phase = "registration"
                registered = task_pool.register(root, pm_id, target["record"], claim_sha, title,
                                                dispatch_target=target, dispatch_role=role, policy=policy)
                target = {**target, "record": registered["record"]}
                result["target"] = target
            else:
                snap = task_pool._snapshot(root, target["record"], claim_sha, validate_ready=False)
                if task_pool._selected_task(snap, target)["role"] != role:
                    raise TaskGraphError("selected native role must match the original task")
            phase = "claim"
            next_action = "recheck_admission_or_recover_original_claim"
            receipt = task_pool.operate(root, pm_id, "claim", capacity, target=target, expected=claim_sha,
                                        policy=policy, writer_launch=launch)
            target = receipt["target"]
            result = {"target": target, "claim_sha256": receipt["previous_sha256"],
                      "record_sha256": receipt["claimed_sha256"]}

        phase = "claimed"
        next_action = "recover_original_claim"
        claim, snap, task, state = _claim_state(root, pm_id, target, claim_sha, launch)
        target = claim["target"]
        result = {"target": target, "claim_sha256": claim_sha, "record_sha256": snap.descriptor["sha256"]}
        if state.get("reuse"):
            from lib.harness.dispatch.native_reuse import deliver
            return {**result, **deliver(root, pm_id, claim, policy, state["reuse"])}
        if state["status"] != "waiting":
            return {**result, "status": state["status"], "next_action": state["next_action"],
                    **({"agent_ref": state["agent_ref"]} if "agent_ref" in state else {})}

        phase = "task_pack"
        marker = _dispatch_marker(root, pm_id, claim, task)
        pack = _pack(root, pm_id, claim, snap, task, marker, launch["host"])
        native_arguments = launch["native_arguments"]
        if launch["host"] == "codex":
            launch_fields = _codex_launch_fields(task["agent_alias"], marker, native_arguments)
        else:
            launch_fields = {"native_arguments": {**native_arguments, "description": marker, "prompt": CLAUDE_STARTUP}}
        _claim_state(root, pm_id, target, claim_sha, launch,
                     previous=(claim, snap.descriptor["sha256"], state), issue=not recover)
        return {**result, "status": "prepared", "task_pack": pack, "dispatch_marker": marker,
                **launch_fields,
                "next_action": "verify_original_native_call" if recover else "invoke_native_once"}
    except (ValueError, OSError) as exc:
        blocked = {**result, "status": "blocked", "phase": phase, "reason": str(exc)[:700],
                   "next_action": next_action}
        if isinstance(exc, AdmissionDenied):
            blocked.update(exc.details)
        return blocked


def _writer(root, pm_id, target, **options):
    from lib.harness.dispatch.writer_to_qa import advance

    result = advance(root, pm_id, target, observe_host_event=True, **options)
    writer, qa = result["writer"], result.get("qa", {})
    stage = qa if writer.get("registered") else writer
    status = stage.get("status", "waiting")
    return {**result, "status": status,
            **{key: stage[key] for key in ("reason", "missing", "next_action") if key in stage}}


def _basis(result):
    # 原件 SHA 仍随完整回执返回给 CAS。同图无关改动不改变这次判断；同一已验证创建的
    # 原生定位可以按需提供，判断仍由当前领取、状态和绑定决定。其它证据摘要继续参与比较。
    ignored = {"record_sha256", "native_creation_evidence"}
    if result.get("status") in {"waiting", "blocked", "bound"}:
        ignored.add("sha256")
    facts = {key: value for key, value in result.items() if key not in ignored}
    if facts.get("status") == "replayed":
        facts["status"] = "settled"
    if "writer" in facts:
        facts["writer"] = {key: value for key, value in facts["writer"].items() if key != "sha256"}
    if "qa" in facts:
        facts["qa"] = {key: value for key, value in facts["qa"].items() if key != "record_sha256"}
    if "batch_candidates" in facts:
        target = result["target"]
        facts["batch_candidates"] = [row for row in facts["batch_candidates"]
                                     if (row["record"], row["task_id"]) == (target["record"], target["task_id"])]
    return facts


def binding_attempt(pm_id, event, options):
    """区分实际绑定提交与准备、只读回查、明确未创建释放和终态核销。"""
    return (event == "creation" and pm_id.startswith(("codex:", "claude:"))
            and not options.get("definitely_not_created") and not options.get("recover_invalid_startup")
            and options.get("impact") is None
            and any(options.get(key) is not None for key in ("native_parent_log", "native_call_id", "agent_id")))


def observe(root, pm_id, target, event, *, known_fingerprint=None, installed=None, **options):
    """Check the original before emitting a full response or a short unchanged observation."""
    host, owner = closeout_host(pm_id, installed)
    root = dispatch._project_directory(str(root))
    target = {**target, "record": str(dispatch.record_locator(target["record"], root=root))}
    if known_fingerprint is not None:
        dispatch._sha(known_fingerprint)
    for field in ("request_id", "task_id"):
        task_pool.checked_text(target[field], field, 256)
    try:
        if event == "creation":
            if (installed == "codex" and binding_attempt(pm_id, event, options)
                    and os.environ.get("CODEX_THREAD_ID") != owner):
                raise TaskGraphError("native binding must run in the original Codex PM")
            if options.get("impact") is not None and installed == "codex" and os.environ.get("CODEX_THREAD_ID") != owner:
                raise TaskGraphError("manual startup settlement must run in the original native Codex PM")
            result = _creation(root, pm_id, target, host=host, owner=owner, **options)
        elif event == "writer":
            result = _writer(root, pm_id, target, installed=installed, **options)
        else:
            from lib.harness.dispatch.qa_settlement import settle

            result = settle(root, pm_id, target, installed=installed, observe_host_event=True, **options)
    except BlockingIOError:
        result = {"status": "blocked", "reason": "pool_scope_busy", "next_action": "retry_host_event"}
    except native.NativeResultPending as exc:
        result = {"status": "waiting", "reason": str(exc), "next_action": "verify_original_native_call"}
    except _ExtraStartupMessage as exc:
        result = {"status": "blocked", "reason": str(exc), "next_action": "review_terminal_startup"}
    except (OSError, ValueError, RecursionError) as exc:
        result = {"status": "blocked", "reason": str(exc).split("\n", 1)[0][:240] or "invalid_native_evidence",
                  "next_action": "recheck_registered_host_evidence"}
    header = {"schema_version": 1, "event": event, "target": target}
    basis = [task_pool._index_scope(root, records.digest(pm_id.encode("utf-8"))), header,
             options.get("claim_sha256"), _basis(result)]
    fingerprint = records.digest(json.dumps(basis, sort_keys=True, separators=(",", ":")).encode("ascii"))
    # 指纹描述绑定事实，不含首签状态。不能用 unchanged 遮蔽等待原因、阻断或待签发的原绑定。
    if fingerprint == known_fingerprint and not binding_attempt(pm_id, event, options):
        return {**header, "status": "unchanged", "fingerprint": fingerprint}
    return {**result, **header, "fingerprint": fingerprint}
