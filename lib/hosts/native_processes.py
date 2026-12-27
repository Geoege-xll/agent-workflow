"""Codex command parsing, process identity, exit ownership and native settlement."""
from collections import Counter
from dataclasses import dataclass, field
from enum import Enum, auto
from hashlib import sha256
from pathlib import Path
import re
import shlex

from lib.hosts.dispatch_contract import _collaboration_arguments, _script_header
from lib.runtime import record_io as records
from lib.runtime.contracts import require


def _exec_source(call):
    if call.get("type") != "custom_tool_call" or call.get("name") != "exec" or call.get("namespace") not in (None, "functions"):
        return ""
    source = call.get("input", "")
    # The outer exec renderer has a separate output budget from exec_command.
    if not isinstance(source, str):
        return ""
    if source.startswith("// @exec:"):
        header, sep, source = source.partition("\n")
        try:
            options = records.decode(header.removeprefix("// @exec:").encode())
        except ValueError:
            return ""
        if (not sep or not isinstance(options, dict) or options.keys() - {"max_output_tokens", "yield_time_ms"}
                or any(type(v) is not int or v < 0 for v in options.values())):
            return ""
    return source.strip()


def codex_shell_arguments(call):
    """Recognize exactly one literal exec wrapper; never execute transcript code."""
    if call.get("type") == "function_call" and call.get("name") == "exec_command" and call.get("namespace") in (None, "functions"):
        return _collaboration_arguments(call)
    source = _exec_source(call)
    match = re.fullmatch(r'\s*text\(await tools\.exec_command\((\{.*\})\)\);?\s*', source, re.S)
    if match:
        return _literal_arguments(match[1])
    # A single immutable result, optionally cached unchanged before display.
    # Never resolve load(), evaluate JavaScript, or accept projected output.
    saved = re.fullmatch(
        r"const\s+([A-Za-z_]\w*)\s*=\s*await tools\.exec_command\((\{.*\})\);\s*"
        r"""(?:store\((['"])[\w-]+\3,\s*\1\);\s*)?text\(\1\);?""", source, re.S)
    return _literal_arguments(saved[2]) if saved else None


def _literal_arguments(source, *, key="cmd"):
    """Normalize only string delimiters and bare keys, then require strict data."""
    def normalize(match):
        token = match[0]
        if token.startswith('"'):
            return token
        if token.startswith("'"):
            # Translate delimiters without interpreting escape sequences or
            # rewriting key-like text embedded in a command.
            token = re.sub(r'\\.|"', lambda m: {r"\'": "'", '"': r'\"'}.get(m[0], m[0]), token[1:-1])
        return '"' + token + '"'

    tokens = r'''"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|\b[A-Za-z_][A-Za-z_0-9]*(?=\s*:)'''
    try:
        args = records.decode(re.sub(tokens, normalize, source))
        return args if isinstance(args, dict) and isinstance(args.get(key), str) else None
    except ValueError:
        return None


def _projected_skill_path(call):
    """Accept stdout alone only for a literal Skill read, never as an exit status."""
    source = _exec_source(call)
    # A same-call literal store/load pair is self-contained. Never resolve
    # prior session state, evaluate JS or accept arbitrary interpolation.
    saved = re.fullmatch(
        r'store\("(?P<key>[\w-]+)",\s*"(?P<base>/[\w./-]+)"\);\s*'
        r'text\(\(await tools\.exec_command\(\{cmd:`cat -- '
        r'\$\{load\((?P<quote>[\'"])(?P=key)(?P=quote)\)\}'
        r'(?P<suffix>/[\w./-]+)`\}\)\)\.output\);?', source)
    if saved:
        return saved["base"] + saved["suffix"]
    match = re.fullmatch(r'text\(\(await tools\.exec_command\((\{.*\})\)\)\.output\);?', source, re.S)
    if match:
        args = _literal_arguments(match[1])
        if args and set(args) <= {"cmd", "max_output_tokens"}:
            return _cat_path(args["cmd"])


def codex_shell_output(result):
    raw = result.get("output")
    if result.get("type") != "custom_tool_call_output":
        return raw
    if not isinstance(raw, list) or len(raw) != 2:
        return None
    if any(not isinstance(b, dict) or b.get("type") != "input_text" or not isinstance(b.get("text"), str) for b in raw):
        return None
    return raw[1]["text"] if raw[0]["text"].split("\n", 1)[0] == "Script completed" else None


def _codex_execution(result):
    """Distinguish an explicit process exit from an incomplete or ambiguous receipt."""
    process = _process_result(codex_shell_output(result))
    return process.code if process.direct_exit else None, process.output


class _ReportedStatus(Enum):
    ABSENT = auto()
    INVALID = auto()
    EXITED = auto()
    RUNNING = auto()


@dataclass(frozen=True)
class _ProcessResult:
    status: _ReportedStatus
    code: int | None = None
    output: str | None = None
    session: int | None = None
    direct_exit: bool = False


def _process_result(raw):
    """Parse reported status independently of stdout availability."""
    absent = _ProcessResult(_ReportedStatus.ABSENT)
    invalid = _ProcessResult(_ReportedStatus.INVALID)
    if not isinstance(raw, str) or _truncated_output(raw):
        return absent
    if raw.lstrip().startswith("{"):
        try:
            value = records.decode(raw)
        except ValueError:
            return invalid
        if isinstance(value, dict):
            output = value.get("output")
            output = output if isinstance(output, str) else None
            if value.get("session_id") is not None:
                if "exit_code" in value or type(value["session_id"]) is not int:
                    return invalid
                return _ProcessResult(_ReportedStatus.RUNNING, output=output, session=value["session_id"])
            if "exit_code" in value:
                if type(value["exit_code"]) is not int:
                    return invalid
                return _ProcessResult(_ReportedStatus.EXITED, code=value["exit_code"], output=output, direct_exit=True)
        return absent
    header, separator, text = raw.replace("\r\n", "\n").partition("\nOutput:")
    # 只解析宿主回执头。缺少输出分隔符不会消除可见退出码，重复或
    # 无法解析的状态也不能降级为未知；分隔符后的同形字符串仅属于 stdout。
    statuses = re.findall(r"(?m)^Process (?:exited with code|running with session ID).*?$", header)
    if not statuses:
        return absent
    if len(statuses) != 1:
        return invalid
    output = text.removeprefix("\n") if separator and (not text or text.startswith("\n")) else None
    if match := re.fullmatch(r"Process exited with code (0|[1-9][0-9]{0,2})", statuses[0]):
        # 不完整的文本头只能核对已归属的原生退出，不能单独证明实际进程终态。
        return _ProcessResult(_ReportedStatus.EXITED, code=int(match[1]), output=output, direct_exit=output is not None)
    if match := re.fullmatch(r"Process running with session ID (\d+)", statuses[0]):
        return _ProcessResult(_ReportedStatus.RUNNING, output=output, session=int(match[1]))
    return invalid


def _truncated_output(text):
    return isinstance(text, str) and text.startswith("Warning: truncated output (")


def codex_success_text(result):
    """One success rule for Skill reads and command receipts, including empty stdout."""
    code, text = _codex_execution(result)
    return text if code == 0 and not _truncated_output(text) else None


def codex_dispatch_aborted(result):
    """A host cancellation before dispatch carries no execution or read evidence."""
    return (result.get("type") in {"custom_tool_call_output", "function_call_output"}
            and result.get("output") == "aborted before dispatch")


def _cat_path(command):
    """Parse one literal cat path without evaluating shell syntax or expanding arguments."""
    prefixes = ("cat ", "cat -- ", "/bin/cat ", "/bin/cat -- ")
    if not isinstance(command, str) or not command.startswith(prefixes):
        return None
    try:
        args = shlex.split(command)
    except ValueError:
        return None
    if not args:
        return None
    path = args[-1]
    # Native Writers sometimes single-quote even a shell-safe absolute path.
    literals = {shlex.quote(path)}
    if "'" not in path:
        literals.add("'" + path + "'")
    if not any(c in path for c in '"$`\\!'):
        literals.add('"' + path + '"')
    if any(command == prefix + literal for prefix in prefixes
           for literal in literals):
        return path


def _script_mask(source):
    """Pair each visible result with its wait target. No script evaluation."""
    literal = r""""(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\$]|\$(?!\{))*`"""
    # Mask literals at their original offsets so examples in patches and
    # comments cannot count as commands or supply a process ID.
    return re.sub(literal + r"|//[^\r\n\u2028\u2029]*|/\*.*?\*/", lambda m: " " * len(m[0]), source, flags=re.S)


def _batch_waits(source):
    script = _script_mask(source)
    if not re.search(r"\b(?:exec_command|write_stdin|eval)\b|\btools\b(?!\s*\.)", script):
        return None
    wrapper = (r"(?:(?:let|const|var)\s+(\w+)\s*=|text\s*\()\s*await\s+tools\.(exec_command|write_stdin)"
               r"\(\s*(\{[^{}()]*\})\s*\)(?(1)\s*[;\n]\s*text\(\s*\1\s*\)|\s*\))")
    waits = []
    end = 0
    for match in re.finditer(wrapper, script):
        if script[end:match.start()].strip(" ;\r\n\t"):
            return []
        end = match.end()
        args = source[slice(*match.span(3))]
        waits.append(_literal_arguments(args, key="chars") if match[2] == "write_stdin" else None)
    return [] if script[end:].strip(" ;\r\n\t") else waits


def _live_sessions(value):
    if isinstance(value, dict):
        if value.get("session_id") is not None:
            require(type(value["session_id"]) is int, "invalid native process identity")
            yield value["session_id"]
        for child in value.values():
            yield from _live_sessions(child)
    elif isinstance(value, list):
        for child in value:
            yield from _live_sessions(child)


def _reported_sessions(raw):
    if isinstance(raw, str) and ('"session_id"' in raw or "Process running with session ID" in raw):
        if raw.lstrip().startswith(("{", "[")):
            yield from _live_sessions(records.decode(raw))
        elif (session := _process_result(raw).session) is not None:
            yield session


def _projected_result(raw):
    if isinstance(raw, str) and raw.lstrip().startswith("["):
        try:
            value = records.decode(raw)
        except ValueError:
            return None
        if (isinstance(value, list) and len(value) == 2 and isinstance(value[0], str)
                and (value[1] is None or type(value[1]) is int)):
            return value
    return None


def process_output_digest(text):
    return sha256(text.rstrip("\r\n").encode()).hexdigest()


class _ScriptOutput:
    """Parse a tool result once within its own native settlement scope."""
    def __init__(self, call, item):
        self.raw = item.get("output")
        require(not isinstance(self.raw, list) or all(isinstance(block, dict) for block in self.raw),
                "invalid native script output")
        self.header = _script_header(self.raw)
        self.script_status = self.header.split("\n", 1)[0]
        self.failed = call.native["type"] == "custom_tool_call" and self.script_status == "Script failed"
        self.texts = [block.get("text") for block in self.raw[1:]] if isinstance(self.raw, list) else [self.raw]
        self.images = (isinstance(self.raw, list) and bool(self.raw[1:])
                       and all(block.get("type") == "input_image" for block in self.raw[1:]))
        # 失败回执只进入下面的诊断校验，避免把其中的任意结构解释成原生进程证据。
        self.reports = [] if self.failed else [_process_result(raw) for raw in self.texts]
        self.progress = []
        self.signatures = Counter()
        for index, (raw, report) in enumerate(zip(self.texts, self.reports)):
            projection = _projected_result(raw) if report.code is None else None
            self.progress.append(projection is not None and projection[1] is None)
            if call.waits and index < len(call.waits) and call.waits[index] is not None:
                continue
            content, code = projection if projection is not None else (report.output, report.code)
            if code is not None and isinstance(content, str):
                self.signatures[code, process_output_digest(content)] += 1
        self.foreground = (self.reports[0] if call.waits == [None] and not call.projected_read
                           and len(self.reports) == 1 and self.reports[0].status != _ReportedStatus.RUNNING else None)

    def failed_without_process_reports(self):
        # 失败脚本的首块只能是完整宿主头。旧版字符串没有分离的输出块，
        # 因此仅允许空输出头；任何附加内容都可能隐藏未核对的进程回执。
        if not re.fullmatch(r"Script failed(?:\nWall time [0-9]+(?:\.[0-9]+)? seconds)?(?:\nOutput:[ \t\n]*)?",
                            self.header):
            return False
        if isinstance(self.raw, str):
            return True
        if len(self.texts) > 1 or not all(set(block) == {"type", "text"} and block["type"] == "input_text"
                                          for block in self.raw):
            return False
        # 单次空轮询失败只允许无结构的诊断文本。容器、转义、控制字符和可见的
        # 进程状态/截断标记均使输出有歧义；无需推测其嵌套层数或尝试解码残缺数据。
        ambiguity = (r"[{}\[\]\\\x00-\x08\x0b\x0c\x0e-\x1f\x7f]|\b(?:exit_code|session_id)\b"
                     r"|\bProcess\s+(?:exited|running)\b|\btruncated\s+output\b")
        return all(isinstance(raw, str) and not re.search(ambiguity, raw, re.I) for raw in self.texts)


def _matching_exits(counts, candidates, native_exits, exclusive, unavailable):
    """Match whole signature groups or a provably independent subset."""
    by_signature = {}
    for pid in candidates:
        signature = native_exits[pid]
        if signature[1] is not None:
            by_signature.setdefault(signature, set()).add(pid)
    matched = set()
    for signature, pids in by_signature.items():
        count = counts[signature]
        if not count:
            continue
        independent = pids & exclusive
        if count == len(pids):
            matched.update(pids)
        else:
            # 独占的新执行可与仍未结算的旧进程区分；若旧证据已归属，
            # 部分相同签名无法证明当前回执对应哪一份退出。
            require(count == len(independent) and not pids & unavailable,
                    "ambiguous native process identity: indistinguishable exits")
            matched.update(independent)
    require(not matched & unavailable, "ambiguous native process identity: exit already consumed")
    return matched


def _process_call(call):
    return (call.get("namespace") in (None, "functions") and (
        call.get("type") == "custom_tool_call" and call.get("name") == "exec"
        or call.get("type") == "function_call" and call.get("name") in {"exec_command", "write_stdin"}))


def _process_waits(call):
    """Return literal poll targets, or the existing opaque/foreground markers."""
    if call.get("type") == "custom_tool_call":
        return [None] if codex_shell_arguments(call) is not None else _batch_waits(_exec_source(call))
    return [_collaboration_arguments(call) if call.get("name") == "write_stdin" else None]


def _input_free_poll(wait):
    return (wait is not None and wait.get("chars") == ""
            and set(wait) <= {"session_id", "chars", "yield_time_ms", "max_output_tokens"})


def _isolated_input_free_poll(call):
    """Prove the original script consists of just one literal empty poll."""
    source = _exec_source(call)
    # 批量脚本的遮罩仅用于输出归属，不能证明没有其他操作。这里核对完整原文，
    # 只接受直接打印结果，或同一脚本内一次字面调用及打印该绑定的结果。
    match = re.fullmatch(
        r"(?:(?:let|const|var)\s+([A-Za-z_]\w*)\s*=|text\s*\()\s*await\s+tools\.write_stdin"
        r"\(\s*(\{.*\})\s*\)(?(1)\s*[;\n]\s*text\(\s*\1\s*\)|\s*\))\s*;?", source, re.S)
    if match:
        wait = _literal_arguments(match[2], key="chars")
        if (_input_free_poll(wait) and "session_id" in wait
                and all(type(value) is int and 0 <= value <= 2**53 - 1
                        for key, value in wait.items() if key != "chars")):
            return wait


@dataclass
class _PendingCall:
    """All process-candidate and progress state belongs to this one tool call."""
    native: dict
    process: bool = field(init=False)
    waits: list | None = field(init=False)
    projected_read: str | None = field(init=False)
    possible: set = field(default_factory=set)
    exclusive: set = field(default_factory=set)
    foreign: set = field(default_factory=set)
    partial_sessions: set = field(default_factory=set)
    partial_count: int = 0
    activity: bool = False
    reusable: dict = field(default_factory=dict)
    unsettled: dict = field(default_factory=dict)
    open_executions: set = field(default_factory=set)
    in_flight_polls: dict = field(default_factory=dict)

    def __post_init__(self):
        self.process = _process_call(self.native)
        self.waits = _process_waits(self.native) if self.process else None
        self.projected_read = _projected_skill_path(self.native) if self.process else None


def _launch_candidates(pending):
    """Only pending process-capable launches can own a new native execution."""
    return frozenset(cid for cid, call in pending.items() if call.process and
                     (not call.waits or None in call.waits))


def _same_running_source(reports, partial_sessions):
    return len(reports) >= 2 and len(partial_sessions) == 1 and all(
        report.session in partial_sessions and not _truncated_output(report.output) for report in reports)


def _reconcile_foreground_exit(process, native_code=None):
    """Validate a foreground report against its uniquely owned native exit."""
    require(process.status == _ReportedStatus.ABSENT or
            process.status == _ReportedStatus.EXITED and (native_code is None or process.code == native_code),
            "conflicting native process exit evidence")


def _settle_processes(pending, reply, sessions, exits, *, native_exits, running_exits, awaiting, complete_events):
    """Only native reports establish exit. Batch reports never prove acceptance."""
    call, waits = pending.native, pending.waits
    # 原生事件先记录退出，归属确认后由当前脚本消费对应的尾部读取证明。
    # 未归属的分离退出仍可由后续轮询结算，已归属的退出不能再次通过 defer 消费。
    owner = call.get("call_id")
    for pid in exits:
        sessions.consume(int(pid), owner=owner)
    name, output = call.get("name"), reply.raw
    if name == "exec" and call["type"] == "custom_tool_call":
        source = _exec_source(call)
        require(source and isinstance(output, list) and reply.script_status == "Script completed",
                "unfinished native script at stop")
        texts, reports = reply.texts, reply.reports
        if pending.projected_read:
            return
        if waits is None or waits == []:
            # 图片结果不是进程轮询。尤其不能把并发脚本的退出事件
            # 归给查看图片的脚本，或由图片工具消耗未知的进程尾部输出。
            if reply.images:
                require(not re.search(r"\b(?:exec_command|write_stdin)\b", _script_mask(source)),
                        "missing native process exit evidence")
                return
        if waits == [] or (waits is None and (exits or awaiting)):
            # An opaque progress report has no authority to finish a process.
            # Keep every reported ID live until a host event settles it.
            if not (exits or awaiting) or not complete_events:
                require(len(exits | set(running_exits) | set(awaiting)) >= len(re.findall(r"\btools\s*\.\s*exec_command\s*\(", _script_mask(source))),
                        "native process still running or missing native process exit evidence")
            reported = {pid for raw in texts for pid in _reported_sessions(raw)}
            running = [report.status == _ReportedStatus.RUNNING for report in reports]
            progress = bool(texts) and all(live or projected for live, projected in zip(running, reply.progress))
            # 只有在同一脚本内观察到原生退出或中间运行段，迟到的运行回执才可
            # 直接登记身份。其余不透明回执必须关联当前唯一候选；终态独占预留。
            observed = {int(pid) for pid in running_exits} | pending.partial_sessions
            late_running = bool(texts) and all(running) and reported <= observed
            if not (exits or awaiting) and not late_running:
                sessions.defer(owner=owner, progress=progress)
            for session in reported:
                sessions.report(session, owner=owner, late=session in observed)
            return
    elif name in ("exec_command", "write_stdin"):
        texts = [output]
        reports = [_process_result(output)] if isinstance(output, list) else reply.reports
    else:
        return
    if waits is not None:
        # 单一调用在 cell 的多个进度段中可以重复报告其运行身份。仍保留原始
        # 输出，只在结算时按同一调用位置识别这些回执，不能折叠终态或其他 PID。
        same_progress = len(waits) == 1 and _same_running_source(reports, pending.partial_sessions)
        require(waits and (len(waits) == len(texts) or same_progress),
                "native process still running or missing native process exit evidence")
        if waits == [None] and len(texts) == 1 and (exits or awaiting):
            # 独占前台退出可能先于或晚于回执。后者在真实退出到达时核对状态，
            # 不能用尚未到达的原生事件补授本回执位置的阶段权限。
            require(len(exits | set(awaiting)) == 1, "ambiguous native process exit evidence")
            process = reports[0]
            _reconcile_foreground_exit(process, native_exits[next(iter(exits))][0] if exits else None)
            require(not any(_reported_sessions(texts[0])), "conflicting native process exit evidence")
            return bool(exits) or process.direct_exit
    foreground = waits == [None] and len(texts) == 1
    for index, (raw, process) in enumerate(zip(texts, reports)):
        if waits is None and not (isinstance(raw, str) and
                                  ('"session_id"' in raw or "Process running with session ID" in raw)):
            continue
        require(process.status != _ReportedStatus.INVALID, "invalid native process status")
        slot = (0 if len(waits) == 1 else index) if waits is not None else None
        wait = waits[slot] if slot is not None else None
        if process.status == _ReportedStatus.RUNNING:
            sessions.report(process.session, owner=owner, slot=slot, poll=wait,
                            poll_entry=pending.in_flight_polls.get(process.session))
        elif waits is not None:
            require(process.direct_exit, "missing native process exit evidence")
            if wait is not None:
                pid = sessions.poll_identity(wait)
                sessions.consume(pid, owner=owner)
    # 此处证明的是单一前台调用在其回执处已退出；整轮其余事件可能稍后结算。
    return foreground and process.direct_exit


class _ProcessState(Enum):
    LIVE = auto()
    PROGRESS = auto()
    RESERVED = auto()
    EXITED = auto()
    UNREAD = auto()
    CONSUMED = auto()


@dataclass
class _ProcessEntry:
    turn: str | None
    state: _ProcessState | None = None
    consumer: str | None = None
    reporter: tuple | None = None
    exit_owners: frozenset | set | None = None
    execution_id: str | None = None
    receipts: set = field(default_factory=set)
    needs_execution: bool = False
    closed: bool = False

    @property
    def consumed(self):
        return self.state in {_ProcessState.RESERVED, _ProcessState.CONSUMED}


class _Processes:
    """Process exit and reading the last output are independent host events."""
    _pending = {_ProcessState.LIVE, _ProcessState.PROGRESS, _ProcessState.RESERVED}

    def __init__(self, receipt_calls, instances):
        self.turn = None
        self.entries = {}
        self.retired = {}
        self.receipt_calls = receipt_calls
        self.instances = instances

    def _observe_receipt_call(self, pid, owner):
        # 只记录已经通过既有归属检查的调用身份，供验收回执选择原件。
        self.receipt_calls.setdefault(pid, set()).add(owner)
        self.entries[pid].receipts.add(owner)

    @property
    def identities(self):
        return {pid: entry for pid, entry in self.entries.items() if entry.state is not None}

    @property
    def live(self):
        return {pid for pid, entry in self.entries.items() if entry.state in self._pending}

    def poll_identity(self, wait):
        pid = wait.get("session_id")
        require(type(pid) is int and pid in self.entries, "unknown native process poll identity")
        return pid

    def require_exited_poll(self, wait, native_exits):
        pid = self.poll_identity(wait)
        entry = self.entries[pid]
        # 停写依据已观察到且归属确定的原生退出。失败的轮询不消费尾部输出，
        # 不成为该进程的验收回执，也不能把上一轮的终态用于当前轮询。
        require(self.turn is not None and entry.turn == self.turn and str(pid) in native_exits
                and entry.state in {_ProcessState.EXITED, _ProcessState.UNREAD, _ProcessState.CONSUMED}
                and (entry.reporter is not None or entry.consumer is not None)
                and (entry.exit_owners is None or self.reporter(pid) in entry.exit_owners
                     or entry.consumer in entry.exit_owners),
                "unverified native process exit for failed poll")

    def reporter(self, pid):
        entry = self.entries.get(pid)
        return entry.reporter[0] if entry and entry.reporter is not None else None

    def consumed(self, pid):
        entry = self.entries.get(pid)
        return bool(entry and entry.consumed)

    def report(self, pid, *, owner, slot=None, poll=None, late=False, poll_entry=None):
        require(type(pid) is int, "invalid native process identity")
        # 显式启动的来源独占身份，轮询不能更换来源，也不能重新激活已消费的退出。
        if poll is not None:
            require(self.poll_identity(poll) == pid, "changed native process identity")
            # 已在途的同一实例进度可以晚于终态到达；预留尚未得到原生终结也不等于
            # 完成消费。只登记调用归属，不重新激活状态。正式回执仍核查完整且不重叠的调用链。
            if self.consumed(pid):
                require(poll_entry is self.entries[pid], "ambiguous native process identity: poll after exit consumed")
                self._observe_receipt_call(pid, owner)
                return
        entry = self.entries.setdefault(pid, _ProcessEntry(self.turn))
        if poll is None:
            source = (owner, slot)
            if slot is not None:
                require(entry.reporter == source or entry.reporter is None and (
                    not entry.consumed or entry.consumer == owner) and (
                    entry.exit_owners is None or owner in entry.exit_owners), "duplicate native process identity")
            elif entry.consumed:
                require(late or self.reporter(pid) == owner or entry.consumer == owner,
                        "duplicate native process identity")
            if entry.reporter is None:
                entry.reporter = source
        self._observe_receipt_call(pid, owner)
        # 迟到的运行回执不能重置已预留或已消费的身份；已退出的原生尾部只能读取一次。
        if entry.state is None:
            entry.state = _ProcessState.LIVE
        elif (entry.state == _ProcessState.EXITED and entry.turn == self.turn
              and (entry.exit_owners is None or self.reporter(pid) in entry.exit_owners)):
            entry.state = _ProcessState.UNREAD

    def defer(self, *, owner, progress=False):
        candidates = {pid for pid, entry in self.entries.items()
                      if entry.state in self._pending or entry.state == _ProcessState.UNREAD}
        require(self.turn and len(candidates) == 1,
                "native process still running or missing native process exit evidence")
        pid = next(iter(candidates))
        entry = self.entries[pid]
        require(entry.turn == self.turn, "native process still running or missing native process exit evidence")
        if progress:
            self._observe_receipt_call(pid, owner)
            if entry.state == _ProcessState.LIVE:
                entry.state = _ProcessState.PROGRESS
        else:
            self.consume(pid, owner=owner, native_required=True)

    def consume(self, pid, *, owner, native_required=False):
        # 所有终态经过同一消费入口；迟到的真实退出才能把 RESERVED 转为 CONSUMED。
        entry = self.entries.setdefault(pid, _ProcessEntry(self.turn))
        require(not entry.consumed, "ambiguous native process identity: exit already consumed")
        require(entry.state != _ProcessState.EXITED or entry.exit_owners is None or owner is None
                or owner in entry.exit_owners, "ambiguous native process identity: foreign exit")
        entry.consumer = owner
        self._observe_receipt_call(pid, owner)
        entry.state = (_ProcessState.RESERVED if entry.state == _ProcessState.PROGRESS
                       or native_required and entry.state == _ProcessState.LIVE else _ProcessState.CONSUMED)

    def record_exit(self, pid, *, execution_id, start_calls, known_at_start=False, retired_at_start=None):
        # 历史编号只由启动时已核实的旧终态和新的独立原生完成身份再次使用。
        if pid in self.retired:
            require(retired_at_start == self.retired[pid] and retired_at_start[-1],
                    "ambiguous native process identity: exit already consumed")
            del self.retired[pid]
        # 启动投影可能晚于当前运行回执，已知状态用于识别分离退出。
        if known_at_start:
            start_calls = None
        entry = self.entries.setdefault(pid, _ProcessEntry(self.turn))
        require(entry.execution_id is None, "ambiguous native process identity")
        entry.execution_id = execution_id
        self.instances[execution_id] = (pid, entry.receipts)
        new_execution = entry.state is None
        if start_calls is not None:
            entry.exit_owners = start_calls
            new_execution = self.reporter(pid) not in start_calls
            require(not new_execution or not entry.consumed or entry.consumer in start_calls,
                    "ambiguous native process identity: foreign exit")
        if entry.consumed:
            entry.state = _ProcessState.CONSUMED
        elif not new_execution and entry.state in self._pending and self.turn and entry.turn == self.turn:
            entry.state = _ProcessState.UNREAD
        else:
            entry.state = _ProcessState.EXITED
        return new_execution

    def end_turn(self):
        require(all(entry.state not in {_ProcessState.PROGRESS, _ProcessState.RESERVED} for entry in self.entries.values()),
                "unverifiable native process poll; missing matching native exit in this turn")
        require(not self.retired.keys() & self.entries.keys(), "ambiguous native process identity: reused exit identity")
        require(all(not entry.needs_execution or entry.execution_id is not None for entry in self.entries.values()),
                "missing native process exit evidence for reused identity")
        self.retired.update((pid, (self.turn, entry.execution_id, entry.closed)) for pid, entry in self.entries.items()
                            if entry.state != _ProcessState.LIVE)
        self.entries = {pid: entry for pid, entry in self.entries.items() if entry.state == _ProcessState.LIVE}
        for entry in self.entries.values():
            entry.consumer = entry.exit_owners = None
        self.turn = None


class _NativeExecutions:
    """Track host execution identities independently of script ownership."""
    def __init__(self, sessions):
        self.sessions = sessions
        self.started = {}
        self.completed = set()
        self.exits = {}
        self.completion_only = set()

    def begin_turn(self):
        self.exits.clear()
        self.completion_only.clear()

    def record(self, kind, item, pending, *, retired_at_launch=None):
        key = item.get("id")
        require(isinstance(key, str) and key and key not in self.completed, "ambiguous native execution")
        process = item.get("process_id")
        pid = _native_process_id(process)
        if item["type"] == "CommandExecution" and (kind != "item_started" or process is not None):
            require(pid is not None, "invalid native process identity")
        if kind == "item_started":
            require(key not in self.started, "duplicate native execution")
            self.started[key] = (item["type"], process, _launch_candidates(pending),
                                 self.sessions.identities, dict(self.sessions.retired))
            return None
        start = self.started.pop(key, None)
        require(start is None or start[0] == item["type"]
                and (start[1] is None or start[1] == item.get("process_id")), "changed native execution")
        self.completed.add(key)
        if item["type"] == "FileChange":
            require(item.get("status") == "completed", "unsettled native file change")
            return None
        code = item.get("exit_code")
        require(type(code) is int and item.get("status") == ("completed" if code == 0 else "failed"),
                "missing native process exit evidence")
        require(process not in self.exits, "ambiguous native process identity")
        start_calls = start[2] if start is not None else None
        # 已报告的身份仍按原进程结算，但启动时的其他候选终态也必须核对。
        new_execution = self.sessions.record_exit(pid, execution_id=key, start_calls=start_calls,
                                                  known_at_start=start is not None and pid in start[3]
                                                  and start[3][pid] is self.sessions.entries.get(pid),
                                                  retired_at_start=start[4].get(pid) if start is not None else retired_at_launch)
        self.exits[process] = (code, item.get("process_output_sha"))
        if start is None:
            self.completion_only.add(process)
        return process, new_execution, start_calls


def _native_process_id(value):
    """Native event IDs must round-trip to the integer identity used by polls."""
    if isinstance(value, str) and value.isdecimal():
        try:
            pid = int(value)
        except ValueError:
            return None
        if str(pid) == value:
            return pid


@dataclass
class _FinishedScript:
    signatures: Counter
    polls: dict
    no_input_polls: set
    foreground: _ProcessResult | None
    explicit_launch: bool
    launch: _PendingCall
    foreground_exit: int | None = None


@dataclass(frozen=True)
class _ExitCandidates:
    calls: frozenset | set
    started: bool
    new_execution: bool


class _ScriptExitOwnership:
    """Associate each native exit at most once with an overlapping process call."""
    def __init__(self, stream, executions):
        self.executions = executions
        self.sessions = executions.sessions
        # 以真实完成事件补齐尚未完成的唯一启动身份。这里只读取关联所需字段，
        # 原生事件的配对、状态与退出证明仍由 _NativeExecutions 按顺序验证。
        self.completions = {}
        turn = None
        for kind, item in stream:
            if kind == "turn":
                turn = item
            elif kind == "end":
                turn = None
            elif kind == "item_completed" and item["type"] == "CommandExecution" and isinstance(item.get("id"), str):
                self.completions[turn, item["id"]] = item
        self.finished = {}
        self.candidates = {}
        self.late_receipt_conflicts = set()

    def _closed_execution(self, pid, entry):
        """A numerical identity is reusable only after its original exit and receipt settle."""
        if (entry.state != _ProcessState.CONSUMED or entry.execution_id is None
                or str(pid) not in self.executions.exits):
            return False
        receipt = self.finished.get(entry.consumer)
        if receipt is None:
            return False
        foreground = receipt.foreground
        return (foreground is not None and foreground.direct_exit and receipt.foreground_exit == pid
                or pid in receipt.no_input_polls and receipt.polls[pid].direct_exit
                and entry.reporter is not None)

    def reusable_at_launch(self):
        sessions = self.sessions
        return ({pid: retired[1] for pid, retired in sessions.retired.items()
                 if retired[-1] and pid not in sessions.entries}
                | {pid: entry.execution_id for pid, entry in sessions.entries.items()
                   if self._closed_execution(pid, entry)})

    def launch_for(self, cid, pending):
        return pending.get(cid) or (self.finished[cid].launch if cid in self.finished else None)

    def retired_at_launch(self, pid, pending):
        """Recover the launch snapshot when the host only projects completion."""
        retired = self.sessions.retired.get(pid)
        if retired is None:
            return None
        reporter = self.sessions.reporter(pid)
        candidates = {reporter} if reporter else _launch_candidates(pending) | self._unclaimed_launches()
        if len(candidates) == 1:
            call = self.launch_for(next(iter(candidates)), pending)
            if (call and call.waits == [None] and not call.projected_read
                    and call.reusable.get(pid) == retired[1] and retired[-1]):
                return retired

    def observe_late_exit(self, pid, pending, execution_id, started):
        # 无开始事件且旧尾部在新启动之前已被消费，数字编号没有足够归属依据。
        # 若后续启动另有独立身份，可以在回合末排除竞争；否则不能把新退出补给旧轮询。
        entry = self.sessions.entries.get(pid)
        if entry is None or not entry.consumed or entry.execution_id is not None:
            return
        finished_candidates = {cid for cid, receipt in self.finished.items() if self._unclaimed_terminal(receipt)}
        for cid in _launch_candidates(pending) | finished_candidates:
            call = self.launch_for(cid, pending)
            if call and call.unsettled.get(pid) is entry:
                # 上一执行的可核验开始若已在新启动前出现，迟到的完成仍可与其原件配对。
                if (started is not None and execution_id in call.open_executions
                        and (started[1] == str(pid) or self.sessions.reporter(pid) in started[2])):
                    continue
                self.late_receipt_conflicts.add(cid)

    def rotate(self, pid, cid, call, pending):
        """Retire a proved lifecycle before accepting a distinct native launch."""
        sessions, executions = self.sessions, self.executions
        entry = sessions.entries.get(pid)
        if entry is None or not entry.consumed or sessions.reporter(pid) == cid or entry.consumer == cid:
            return
        # 新启动必须在上一原生终态与消费回执完整结算之后才发出。任何仍在途的
        # 原启动、轮询或未知原生执行都不能被数值复用覆盖。新一代仍须自己的原生退出。
        starts = list(executions.started.values())
        own_start = (len(starts) == 1 and starts[0][0] == "CommandExecution"
                     and starts[0][1] in (None, str(pid)) and starts[0][2] == {cid})
        require(call.reusable.get(pid) == entry.execution_id and self._closed_execution(pid, entry)
                and call.waits == [None] and not call.projected_read
                and not any(other.process for owner, other in pending.items() if owner != cid)
                and (not starts or own_start),
                "duplicate native process identity")
        process = str(pid)
        candidate = self.candidates.get(process)
        if candidate is not None:
            self._verify_candidate(process, candidate)
            del self.candidates[process]
        # 原始执行 ID 和它的回执集合继续保留在 instances 中，只有用于活动轮询的
        # 数值编号被替换。旧签名及已消费状态不能参与下一生命周期的关联。
        del executions.exits[process]
        executions.completion_only.discard(process)
        sessions.entries[pid] = _ProcessEntry(sessions.turn, needs_execution=True)

    def prepare_running(self, cid, call, pending, reports):
        if call.waits == [None] and not call.projected_read:
            for report in reports:
                if report.status == _ReportedStatus.RUNNING:
                    self.rotate(report.session, cid, call, pending)

    def _compatible_receipts(self, cid, signature):
        finished = self.finished.get(cid)
        counts = finished.signatures if finished else {}
        code, digest = signature
        return {receipt for receipt, count in counts.items() if count and receipt[0] == code
                and (digest is None or receipt[1] == digest)}

    def _compatible_terminal(self, cid, signature):
        finished = self.finished.get(cid)
        return bool(self._compatible_receipts(cid, signature) or signature[1] is None
                    and finished and finished.foreground_exit is None and finished.foreground is not None
                    and finished.foreground.status == _ReportedStatus.EXITED
                    and finished.foreground.code == signature[0])

    def _terminal_candidates(self, calls, signature):
        if len(calls) == 1:
            cid = next(iter(calls))
            finished = self.finished.get(cid)
            if finished and finished.foreground is not None:
                # 独占启动直接给出身份。即使状态码矛盾或输出缺失，也必须核对
                # 这一份前台回执，不能依赖签名匹配成功才建立归属。
                return {cid}
        # 无摘要时仍可通过唯一的已报告退出码区分候选；同退出码的多个
        # 未结算前台回执必须继续竞争，不能按回执到达顺序挑选。
        candidates = {cid for cid in calls if self._compatible_terminal(cid, signature)}
        if not candidates and signature[1] is not None:
            # 辅助回执可能只保留状态码。没有可比摘要时仅在其他候选均不能
            # 匹配原生终态且状态码唯一时补齐归属，不能覆盖实际匹配的摘要。
            candidates = {cid for cid in calls if (finished := self.finished.get(cid))
                          and finished.foreground_exit is None and finished.foreground is not None
                          and finished.foreground.status == _ReportedStatus.EXITED
                          and finished.foreground.output is None and finished.foreground.code == signature[0]}
        return candidates

    def _settle_receipt(self, cid, process, signature):
        finished = self.finished.get(cid)
        if finished is None:
            return
        if process in finished.polls:
            _reconcile_foreground_exit(finished.polls[process], signature[0])
            return
        if finished.foreground is not None:
            require(finished.foreground_exit is None or finished.foreground_exit == process,
                    "ambiguous native process exit evidence")
            _reconcile_foreground_exit(finished.foreground, signature[0])
            finished.foreground_exit = process
            # 独立身份已确定这一份显式回执的归属，不受辅助输出摘要是否存在或
            # 是否匹配的影响，也不能再用它结算别的原生执行。
            finished.signatures.clear()
            return
        matches = self._compatible_receipts(cid, signature)
        if len(matches) == 1:
            finished.signatures[next(iter(matches))] -= 1

    @staticmethod
    def _unclaimed_terminal(finished):
        return (finished.foreground is not None and finished.foreground_exit is None
                or any(finished.signatures.values()))

    def _unclaimed_launches(self):
        return {cid for cid, finished in self.finished.items() if finished.explicit_launch
                and self._unclaimed_terminal(finished)}

    def late_foreground_candidate(self):
        # 无开始投影且退出晚到时，只有唯一尚未关联的完整前台回执可以作为复用候选。
        # rotate 仍核对其启动时已确认的上一代原生退出及消费，不能用回执先后代替这些原件。
        candidates = self._unclaimed_launches()
        if len(candidates) == 1:
            cid = next(iter(candidates))
            foreground = self.finished[cid].foreground
            if foreground is not None and foreground.direct_exit:
                return {cid}
        return set()

    def record(self, process, pending, *, new_execution, start_calls):
        sessions = self.sessions
        pid = int(process)
        signature = self.executions.exits[process]
        calls = start_calls
        if new_execution and calls is None:
            # 无开始事件时，当前启动及尚未关联原生身份的显式终态都是候选。
            # 无未归属候选时仍保留显式来源，以拒绝重复归属而非丢弃退出。
            calls = (_launch_candidates(pending) | self._unclaimed_launches()) or frozenset(
                cid for cid, finished in self.finished.items() if finished.explicit_launch)
            sessions.entries[pid].exit_owners = calls
        if calls is not None:
            self.candidates[process] = _ExitCandidates(calls, start_calls is not None, new_execution)
            if new_execution and not calls & pending.keys():
                previous = self._terminal_candidates(calls, signature)
                if sessions.consumed(pid):
                    require(sessions.entries[pid].consumer in previous,
                            "ambiguous native process identity: exit already consumed")
                elif len(calls) == 1 and len(previous) == 1:
                    sessions.consume(pid, owner=next(iter(previous)))
                elif not calls:
                    # 独立开始且不存在启动候选的宿主执行有自己的原生退出。
                    sessions.consume(pid, owner=None)
                # 多个共享候选或没有匹配回执时保留原生身份至回合结算。不能无
                # 所有者消费，否则矛盾、竞争、重复归属均会被悄然忽略。
        if sessions.consumed(pid):
            self._settle_receipt(sessions.entries[pid].consumer, pid, signature)
        for cid, call in pending.items():
            if call.process:
                own_execution = new_execution and cid in calls
                waits = call.waits
                # 已登记进程的退出与新的显式启动无关；显式轮询由目标身份结算。
                if waits and (not own_execution or all(wait is not None for wait in waits)
                              or any(wait and wait.get("session_id") == int(process) for wait in waits)):
                    continue
                call.possible.add(process)
                if new_execution and not own_execution:
                    call.foreign.add(process)
                if own_execution and len(calls) == 1:
                    call.exclusive.add(process)

    def _identified_exits(self, cid, related, running, native_exits, started, turn):
        identified = {pid: native_exits[pid] for pid in related
                      if (candidate := self.candidates.get(pid)) and candidate.started and candidate.calls == {cid}}
        for key, (kind, _, calls, known, _) in started.items():
            completion = self.completions.get((turn, key))
            if kind != "CommandExecution" or calls != {cid} or completion is None:
                continue
            pid = completion.get("process_id")
            if ((identity := _native_process_id(pid)) is not None and pid not in running
                    and (identity not in known or known[identity] is not self.sessions.entries.get(identity))):
                identified[pid] = (completion.get("exit_code"), completion.get("process_output_sha"))
        return identified

    def _reserve_identified(self, counts, identified):
        # 独占启动给出了独立的真实退出身份，优先结算其终态签名，再处理共享候选。
        # 摘要缺失时只有同退出码的唯一回执组可确定对应关系。
        reserved = set()
        groups = {}
        for pid, signature in identified.items():
            groups.setdefault(signature, set()).add(pid)
        for signature, pids in groups.items():
            if signature[1] is None:
                continue
            if counts[signature]:
                require(counts[signature] >= len(pids), "ambiguous native process identity: indistinguishable exits")
                counts[signature] -= len(pids)
                reserved.update(pids)
        for (code, digest), pids in groups.items():
            if digest is not None:
                continue
            matches = {receipt for receipt, count in counts.items() if count and receipt[0] == code}
            if len(matches) == 1:
                match = next(iter(matches))
                require(counts[match] >= len(pids), "ambiguous native process identity: indistinguishable exits")
                counts[match] -= len(pids)
                reserved.update(pids)
        return reserved

    def claim(self, cid, call, reply):
        sessions, native_exits = self.sessions, self.executions.exits
        related, possible, foreign = call.exclusive, call.possible, call.foreign
        if call.projected_read or reply.images:
            return set(), set(), set()
        running = {str(pid) for raw in reply.texts for pid in _reported_sessions(raw)}
        related.difference_update(running)
        if reply.progress and all(reply.progress):
            related.clear()
        unavailable = foreign | {pid for pid in possible if sessions.consumed(int(pid))}
        counts = reply.signatures.copy()
        identified = self._identified_exits(cid, related, running, native_exits, self.executions.started, sessions.turn)
        reserved = self._reserve_identified(counts, identified)
        foreground = reply.foreground
        if foreground is not None:
            # 在同轮且启动独占时保留晚到的真实退出，即使输出没有可匹配签名。
            # 仅预留所有者；退出状态和消费在对应完成事件处核验。
            reserved.update(identified)
        shared = set()
        if foreground is not None and foreground.direct_exit:
            shared = {pid for pid in possible if (candidate := self.candidates.get(pid)) and candidate.new_execution
                      and cid in candidate.calls and len(candidate.calls) > 1}
        matched = _matching_exits(counts, possible - reserved - shared, native_exits, related, unavailable)
        running_exits = (possible & running) - matched
        related.update(matched)
        return related, running_exits, reserved - related

    def finish(self, cid, call, reply):
        sessions, native_exits = self.sessions, self.executions.exits
        waits = call.waits
        # 显式轮询已经用原运行身份结算；真实退出无论先到还是迟到，都必须与
        # 这一份终态的状态码一致。运行中的进度回执不参与终态核对。
        polls = {wait["session_id"]: process for wait, process in zip(waits or (), reply.reports)
                 if wait is not None and process.status == _ReportedStatus.EXITED}
        no_input_polls = {wait["session_id"] for wait in waits or () if _input_free_poll(wait)
                          and wait["session_id"] in polls}
        self.finished[cid] = _FinishedScript(reply.signatures, polls, no_input_polls,
                                             reply.foreground, bool(waits and None in waits), call)
        for pid, entry in sessions.entries.items():
            if entry.consumer == cid and str(pid) in native_exits:
                self._settle_receipt(cid, pid, native_exits[str(pid)])

    def end_turn(self):
        sessions, native_exits = self.sessions, self.executions.exits
        # 共享退出与候选终态是一对多关系，每份终态只能消费一次。先结算能够
        # 唯一关联的退出，直到剩余候选不再减少；不同到达顺序不能改变结果。
        unresolved = {process: candidate.calls for process, candidate in self.candidates.items()
                      if candidate.new_execution and not sessions.consumed(int(process))
                      and sessions.reporter(int(process)) not in candidate.calls}
        while unresolved:
            unique = [(process, next(iter(candidates))) for process, calls in unresolved.items()
                      if len(candidates := self._terminal_candidates(calls, native_exits[process])) == 1]
            if not unique:
                break
            for process, owner in unique:
                signature = native_exits[process]
                candidates = self._terminal_candidates(unresolved[process], signature)
                require(owner in candidates, "ambiguous native process identity: exit already claimed")
                sessions.consume(int(process), owner=owner)
                self._settle_receipt(owner, int(process), signature)
                del unresolved[process]
        for process, calls in unresolved.items():
            # 不透明脚本的投影不能充当显式终态。没有显式启动或竞争回执的宿主
            # 退出仍可独立证明进程已结束；其余未能归属的原生退出必须拒绝。
            require(not any(self.finished[cid].explicit_launch for cid in calls if cid in self.finished)
                    and not self._terminal_candidates(calls, native_exits[process]),
                    "ambiguous or conflicting native process exit evidence")
            sessions.consume(int(process), owner=None)
        for process, candidate in self.candidates.items():
            self._verify_candidate(process, candidate)
        require(not any(self._unclaimed_terminal(self.finished[cid]) for cid in self.late_receipt_conflicts),
                "ambiguous native process identity: completion after unverified exit reuse")
        self.late_receipt_conflicts.clear()
        for pid, entry in sessions.entries.items():
            entry.closed = self._closed_execution(pid, entry)
        self.candidates.clear()
        owners = {owner for _, _, calls, _, _ in self.executions.started.values() for owner in calls}
        self.finished = {cid: receipt for cid, receipt in self.finished.items() if cid in owners}

    def _verify_candidate(self, process, candidate):
        pid, calls = int(process), candidate.calls
        entry = self.sessions.entries[pid]
        consumer, reporter = entry.consumer, entry.reporter
        drain = self.finished.get(consumer)
        # 原生开始/退出已配对、显式启动已登记 PID、同一身份只被一次无输入轮询
        # 消费且退出码已核对时，其他前台回执的输出签名不能推翻该身份归属。
        identified = (candidate.started and reporter is not None and reporter[0] in calls
                      and reporter[1] is not None and drain is not None and pid in drain.no_input_polls)
        if not identified and (consumer is not None or self.sessions.reporter(pid) in calls):
            require(not any(self._compatible_terminal(cid, self.executions.exits[process]) for cid in calls),
                    "ambiguous native process identity: competing terminal receipt")


@dataclass
class NativeSettlement:
    """Native process termination and visible reads for exactly one observed scope."""
    changed_files: bool = False
    skill_reads: dict = field(default_factory=dict)
    process_calls: dict = field(default_factory=dict)
    terminal_calls: set = field(default_factory=set)
    process_instances: dict = field(default_factory=dict)


def settle_stream(host, stream, *, workspace=None):
    """Pair tools and settle actual process events without interpreting task verdicts."""
    settled = NativeSettlement()
    pending, sessions, seen = {}, _Processes(settled.process_calls, settled.process_instances), set()
    executions = _NativeExecutions(sessions)
    ownership = _ScriptExitOwnership(stream if host == "codex" else (), executions)
    reads = settled.skill_reads
    locations = (workspace, Path(workspace).as_uri()) if host == "codex" and workspace else ()
    eligible = candidate = None
    for kind, item in stream:
        if kind == "turn":
            eligible = candidate = None
            sessions.turn = item
            executions.begin_turn()
        elif kind == "end":
            eligible = candidate = None
            require(host != "codex" or not pending, "unfinished native tool at stop")
            ownership.end_turn()
            sessions.end_turn()
        elif kind == "call":
            cid = item.get("call_id" if host == "codex" else "id")
            require(isinstance(cid, str) and cid and cid not in seen, "ambiguous native tool at stop")
            seen.add(cid)
            require(item.get("name") not in {"Agent", "Task", "spawn_agent"}
                    and (host != "claude" or not item.get("input", {}).get("run_in_background")),
                    "unverified background work at stop")
            eligible = cid if not pending and item.get("name") == "exec" and locations else None
            candidate = None
            call = pending[cid] = _PendingCall(item)
            for wait in call.waits or ():
                if wait is not None:
                    pid = wait.get("session_id")
                    entry = sessions.entries.get(pid) if type(pid) is int else None
                    if entry is not None and entry.state != _ProcessState.CONSUMED:
                        call.in_flight_polls[pid] = entry
            if cid in _launch_candidates(pending):
                call.unsettled = {pid: entry for pid, entry in sessions.entries.items()
                                  if entry.consumed and entry.execution_id is None}
                if call.unsettled:
                    call.open_executions = set(executions.started)
            if call.waits == [None] and not any(other.process for owner, other in pending.items() if owner != cid):
                call.reusable = ownership.reusable_at_launch()
        elif kind == "script_progress":
            cid = item["script_call_id"]
            call = pending.get(cid)
            require(call and call.native.get("name") == "exec", "unmatched native script progress")
            if call.projected_read:
                continue
            waits, offset = call.waits, call.partial_count
            for index, block in enumerate(item["output"], offset):
                # 进度投影与最终汇总使用同一登记入口。顺序可识别的调用使用原
                # 轮询目标；单一来源重复显示相同 ID 时仍使用该来源。
                slot = 0 if waits and len(waits) == 1 else index if waits and index < len(waits) else None
                wait = waits[slot] if slot is not None else None
                ownership.prepare_running(cid, call, pending, [_process_result(block.get("text"))])
                for pid in _reported_sessions(block.get("text")):
                    sessions.report(pid, owner=cid, slot=slot, poll=wait, poll_entry=call.in_flight_polls.get(pid))
                    call.partial_sessions.add(pid)
            call.partial_count = offset + len(item["output"])
        elif kind in {"item_started", "item_completed"}:
            retired_at_launch = None
            for call in pending.values():
                call.activity = True
            if item["type"] == "CommandExecution":
                pid = _native_process_id(item.get("process_id"))
                candidates = _launch_candidates(pending)
                started = None
                if kind == "item_completed":
                    if started := executions.started.get(item.get("id")):
                        candidates = started[2]
                    elif not candidates and str(pid) in executions.exits:
                        candidates = ownership.late_foreground_candidate()
                    if pid is not None:
                        if started is None:
                            retired_at_launch = ownership.retired_at_launch(pid, pending)
                        ownership.observe_late_exit(pid, pending, item.get("id"), started)
                if (pid is not None and len(candidates) == 1
                        and (kind == "item_started" or started is not None or str(pid) in executions.exits)):
                    cid = next(iter(candidates))
                    call = ownership.launch_for(cid, pending)
                    if call is not None:
                        ownership.rotate(pid, cid, call, pending)
            completion = executions.record(kind, item, pending, retired_at_launch=retired_at_launch)
            if kind == "item_started":
                continue
            if locations and pending:
                # A second completion or concurrent call makes attribution ambiguous.
                # Preserve the conflict so a script cannot substitute printed text.
                reads.update(dict.fromkeys(pending))
                candidate = item.get("skill_read") if eligible else None
                eligible = None
            if item["type"] == "FileChange":
                settled.changed_files = True
                continue
            process, new_execution, start_calls = completion
            ownership.record(process, pending, new_execution=new_execution, start_calls=start_calls)
        elif kind == "output":
            call = pending.pop(item.get("call_id" if host == "codex" else "tool_use_id"), None)
            require(call and (host == "claude" or item["type"] == call.native["type"] + "_output"),
                    "unmatched native tool result at stop")
            if host == "codex":
                cid = item["call_id"]
                if candidate and not pending and item["type"] == "custom_tool_call_output":
                    cwd, path, digest = candidate
                    visible = codex_shell_output(item)
                    if cwd in locations and visible and sha256(visible.encode()).hexdigest() == digest:
                        reads[cid] = path
                candidate = eligible = None
                if codex_dispatch_aborted(item):
                    require(not call.activity and not executions.started and not pending,
                            "ambiguous native cancellation before dispatch")
                    continue
                # 并发期间的进程完成不能按最近一次工具调用归属。
                # 同一进程回执只能关联一次；进程 ID 的终止证明独立于脚本。
                if not call.process:
                    continue
                reply = _ScriptOutput(call, item)
                if reply.failed:
                    # 单个字面空轮询无法启动新进程。只有轮询前已确认的退出可以
                    # 支撑停写；失败的外层脚本不参与任何正常的终态归属或回执匹配。
                    wait = _isolated_input_free_poll(call.native)
                    require(wait is not None and call.waits == [wait]
                            and not call.activity and not call.partial_count
                            and reply.failed_without_process_reports(),
                            "unfinished native script at stop")
                    sessions.require_exited_poll(wait, executions.exits)
                    continue
                ownership.prepare_running(cid, call, pending, reply.reports)
                related, running_exits, awaiting = ownership.claim(cid, call, reply)
                terminal = _settle_processes(call, reply, sessions, related,
                                             native_exits=executions.exits,
                                             running_exits=running_exits, awaiting=awaiting,
                                             complete_events=not (related | running_exits) & executions.completion_only)
                if terminal:
                    settled.terminal_calls.add(cid)
                ownership.finish(cid, call, reply)
    require(not pending and not executions.started, "unfinished native tool at stop")
    ownership.end_turn()
    sessions.end_turn()
    require(not sessions.live, "native process still running or missing exit evidence")
    return settled
