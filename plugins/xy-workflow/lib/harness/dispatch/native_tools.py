"""Native tool records shared by dispatch, Skill verification and QA.

Parse host events without executing transcript code. Process settlement proves
termination only. Command identity, exit success and task scope remain separate.
"""
from collections import Counter
import re
import shlex
from hashlib import sha256
from pathlib import Path

from lib.harness.dispatch import host_events
from lib.harness.task_graph import records
from lib.harness.task_graph.model import require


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
        return host_events._collaboration_arguments(call)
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
    return raw[1]["text"] if raw[0]["text"].startswith("Script completed") else None


def _codex_execution(result):
    """Distinguish an explicit process exit from an incomplete or ambiguous receipt."""
    return _process_result(codex_shell_output(result))[:2]


def _process_result(raw):
    """Exit, stdout and live session for one native process result."""
    if not isinstance(raw, str):
        return None, None, None
    if raw.lstrip().startswith("{"):
        value = records.decode(raw)
        if isinstance(value, dict):
            if value.get("session_id") is not None:
                return None, None, value["session_id"]
            if type(value.get("exit_code")) is int and isinstance(value.get("output"), str):
                return value["exit_code"], value["output"], None
        return None, None, None
    header, separator, text = raw.replace("\r\n", "\n").partition("\nOutput:")
    if running := re.search(r"(?m)^Process running with session ID (\d+)", header):
        return None, None, int(running[1])
    codes = re.findall(r"(?m)^Process exited with code (.*)$", header)
    if (separator and (not text or text.startswith("\n"))
            and len(codes) == 1 and re.fullmatch(r"0|[1-9][0-9]{0,2}", codes[0])):
        return int(codes[0]), text.removeprefix("\n"), None
    return None, None, None


def codex_success_text(result):
    """One success rule for Skill reads and command receipts, including empty stdout."""
    code, text = _codex_execution(result)
    return text if code == 0 else None


def claude_foreground_pair(command, call, result):
    """Check native pairing before checking cwd, output and exit."""
    invocation, = call["message"]["content"]
    response, = result["message"]["content"]
    require(call["type"] == "assistant" and result["type"] == "user"
             and invocation["type"] == "tool_use" and invocation["name"] == "Bash"
             and invocation["input"]["command"] == command and not invocation["input"].get("run_in_background")
             and invocation["id"] and invocation["id"] == response["tool_use_id"]
             and response["type"] == "tool_result" and response.get("is_error") is False,
             "mismatched native Bash result")
    return invocation, response


def validate_transcript_pair(run, call, result, cwd):
    """Use identical success, workspace and identity checks for both receipt sources."""
    if call["type"] == "response_item":
        invocation, response = call["payload"], result["payload"]
        args = codex_shell_arguments(invocation)
        require(args is not None
                 and args["cmd"] == run["command"] and args.get("workdir", cwd) == cwd
                 and result["type"] == "response_item" and response["type"] == ("custom_tool_call_output" if invocation["type"] == "custom_tool_call" else "function_call_output")
                 and invocation["call_id"] and invocation["call_id"] == response["call_id"],
                 "mismatched native command")
        require(codex_success_text(response) is not None, "native execution failed")
    else:
        invocation, response = claude_foreground_pair(run["command"], call, result)
        require("content" in response and call["cwd"] == result["cwd"] == cwd, "mismatched native Bash result")
        # Claude may expose only is_error. An explicit conflicting status cannot
        # be normalized to success, even when the outer tool_result says success.
        for status in (response, result.get("toolUseResult")):
            if isinstance(status, dict):
                require(status.get("interrupted", False) is False, "interrupted native Bash result")
                for key in ("exit_code", "exitCode"):
                    if key in status:
                        require(type(status[key]) is int and status[key] == 0, "invalid native Bash exit code")
    return invocation["call_id" if call["type"] == "response_item" else "id"], call, result


def tool_ids(event):
    if event.get("type") == "response_item":
        yield event["payload"].get("call_id")
    elif event.get("type") in {"assistant", "user"}:
        blocks = event["message"]["content"]
        if isinstance(blocks, list):
            for block in blocks:
                if block.get("type") == "tool_use":
                    yield block.get("id")
                elif block.get("type") == "tool_result":
                    yield block.get("tool_use_id")


def match_transcripts(events, transcripts):
    """Match submitted pairs to the final turn, including any later ID collisions."""
    expected = []
    ids = set()
    for cid, call, result in transcripts:
        require(isinstance(cid, str) and cid and cid not in ids, "duplicate or invalid native command ID")
        ids.add(cid)
        expected.extend((records.json_digest(call), records.json_digest(result)))
    require(ids, "missing native executions")
    sequence = iter(expected)
    for event in events:
        if any(cid in ids for cid in tool_ids(event)):
            require(next(sequence, None) == records.json_digest(event), "ambiguous or out-of-order native command")
    require(next(sequence, None) is None, "native command or result missing from current turn")
    return frozenset(ids)


def claude_reports(events):
    """Expose a delivered Claude report as one response boundary.

    The host can use end_turn or a dedicated SubagentHandback exchange.
    Only the latter's sole, acknowledged message is transport. Keep ordinary
    tool and result rows unchanged for the receipt and settlement checks.
    """
    counts = None
    rows = iter(events)
    for row in rows:
        message = row["message"]
        blocks = message["content"]
        if row["type"] != "assistant" or not any(
                b.get("type") == "tool_use" and b.get("name") == "SubagentHandback" for b in blocks):
            yield row
            continue
        require(message.get("role") == "assistant" and message.get("stop_reason") == "tool_use"
                and len(blocks) == 1, "ambiguous Claude report")
        call = blocks[0]
        cid = call.get("id")
        args = call.get("input")
        text = args.get("message") if isinstance(args, dict) else None
        result = next(rows, None)
        receipt = result and result.get("toolUseResult")
        if counts is None:
            counts = Counter(key for event in events for key in tool_ids(event))
        require(isinstance(text, str) and text.strip() and isinstance(cid, str) and cid and counts[cid] == 2
                and result and result["type"] == "user" and result["message"].get("role") == "user"
                and row.get("uuid") and (result.get("sourceToolAssistantUUID") or result.get("parentUuid")) == row["uuid"]
                and isinstance(receipt, dict) and receipt.get("success") is True,
                "missing or unverified Claude report")
        reply = result["message"]["content"]
        require(isinstance(reply, list) and len(reply) == 1 and reply[0].get("type") == "tool_result"
                and reply[0].get("tool_use_id") == cid and reply[0].get("is_error", False) is False,
                "mismatched Claude report receipt")
        yield dict(row, message=dict(message, stop_reason="end_turn", content=[dict(type="text", text=text)]))


def approved_pairs(events, commands):
    """Select each approved command once from a verified final turn, in order."""
    candidates = {command: [] for command in commands}
    # Include all events, even unrelated commands that reuse a selected ID.
    by_id = {}
    for index, event in enumerate(events):
        for call_id in {key for key in tool_ids(event) if isinstance(key, str)}:
            by_id.setdefault(call_id, []).append((index, event))
        if event.get('type') == 'response_item':
            call = event['payload']
            args = codex_shell_arguments(call)
            if args is not None and args.get('cmd') in candidates:
                candidates[args['cmd']].append((index, call.get('call_id'), event))
        elif event.get('type') == 'assistant':
            blocks = event['message']['content']
            for block in blocks:
                if block.get('type') == 'tool_use' and block.get('name') == 'Bash':
                    command = block.get('input', {}).get('command')
                    if command in candidates:
                        require(len(blocks) == 1, 'automatic evidence requires an individual native Bash event')
                        candidates[command].append((index, block.get('id'), event))
    selected = []
    previous = -1
    for command in commands:
        matches = candidates[command]
        require(
            len(matches) == 1,
            f"missing or ambiguous approved native command: expected 1 exact run of {command!r} "
            f"(matched {len(matches)}; run verbatim without extra shell wrappers or suffixes)",
        )
        position, cid, call = matches[0]
        require(isinstance(cid, str) and cid, 'invalid native command ID')
        related = by_id.get(cid, ())
        require(len(related) == 2 and related[0] == (position, call) and related[1][0] > position,
                 'ambiguous or incomplete native command result')
        require(position > previous, 'approved native commands are out of order')
        previous, result = related[1]
        selected.append((command, call, result))
    return selected


def _codex_events(events):
    """Only host-side user, runtime and tool events can attest activation."""
    for event in events:
        item = event.get("payload", {})
        kind = item.get("type")
        if event.get("type") == "event_msg" and kind == "task_started":
            yield "turn", item["turn_id"]
        elif event.get("type") == "event_msg" and kind in ("task_complete", "turn_aborted"):
            yield "end", None
        elif event.get("type") == "turn_context":
            yield "context", item
        elif event.get("type") == "event_msg" and kind == "user_message":
            yield "input", item.get("message")
        elif (event.get("type") == "event_msg" and kind in {"item_started", "item_completed"}
              and item.get("item", {}).get("type") in {"CommandExecution", "FileChange"}):
            yield kind, item["item"]
        elif event.get("type") == "response_item":
            if kind and kind.endswith("_call"):
                yield "call", item
            elif kind in ("function_call_output", "custom_tool_call_output"):
                yield "output", item


def _claude_events(events):
    for event in events:
        message = event["message"]
        require(message.get("role") == event["type"], "untrusted Claude event role")
        if event["type"] == "assistant":
            yield "turn", None
            # Claude Code 2.1.332 records effort on the transcript row.
            # Do not infer it from the parent request or a configured default.
            effort = message.get("effort")
            for candidate in (event.get("effort"), event.get("perTurnEffort")):
                if candidate is not None:
                    require(effort is None or effort == candidate, "conflicting Claude effort evidence")
                    effort = candidate
            yield "context", dict(message, effort=effort)
            for block in message["content"]:
                if block.get("type", "").endswith("tool_use"):
                    yield "call", block
            yield "end", None
        elif isinstance(message["content"], str):
            text = message["content"]
            prefix = "The coordinator sent a message while you were working:\n"
            if (event.get("isMeta") is True and event.get("origin") == {"kind": "coordinator"}
                    and text.startswith(prefix)):
                # Older hosts only prepend the header. Remove exactly one native envelope.
                text = text[len(prefix):].removesuffix("\n\nAddress this before completing your current task.")
            yield "input", text
        else:
            for block in message["content"]:
                if block.get("type") == "text":
                    yield "input", block.get("text")
                elif block.get("type") == "tool_result":
                    yield "output", block


def _cat_path(command):
    if not isinstance(command, str) or not command.startswith(("cat ", "/bin/cat ")):
        return None
    try:
        args = shlex.split(command)
    except ValueError:
        return None
    path = args[-1]
    # Native Writers sometimes single-quote even a shell-safe absolute path.
    literals = {shlex.quote(path)}
    if "'" not in path:
        literals.add("'" + path + "'")
    if not any(c in path for c in '"$`\\!'):
        literals.add('"' + path + '"')
    if any(command == prefix + literal for prefix in ("cat ", "cat -- ", "/bin/cat ", "/bin/cat -- ")
           for literal in literals):
        return path


def skill_read_digest(item):
    """Project only a successful native single-file read. Never open a log path."""
    command = item.get("command")
    body = item.get("aggregated_output")
    if (item.get("type") == "CommandExecution" and item.get("status") == "completed"
            and type(item.get("exit_code")) is int and item["exit_code"] == 0
            and isinstance(body, str) and isinstance(command, list) and len(command) == 3
            and command[0] in ("/bin/sh", "/bin/bash", "/bin/zsh", "/usr/bin/bash")
            and command[1] in ("-c", "-lc")):
        path = _cat_path(command[2])
        if path and path.endswith("/SKILL.md"):
            return item.get("cwd"), path, sha256(body.encode()).hexdigest()


def _claude_read(tool, args):
    """Only a complete Read or an explicit range can attest the approved text."""
    if (tool == "Read" and isinstance(args, dict) and set(args) <= {"file_path", "limit", "offset"}
            and type(args.get("limit", 1)) is int and args.get("limit", 1) > 0
            and type(args.get("offset", 1)) is int and args.get("offset", 1) >= 0):
        return args.get("file_path"), max(1, args.get("offset", 1)), args.get("limit")
    return None, 1, None


def _shell_read(command):
    if isinstance(command, str):
        match = re.fullmatch(r"sed -n '([1-9][0-9]{0,7}),([1-9][0-9]{0,7})p' (.+)", command)
        if match:
            start, end = map(int, match.groups()[:2])
            if end >= start:
                return _cat_path("cat " + match[3]), start, end - start + 1
        return _cat_path(command), 1, None
    return None, 1, None


def _full_text(content, expected, *, numbered=False, start=1):
    if not isinstance(content, str):
        return False
    content = content.replace("\r\n", "\n").removesuffix("\n")
    original = expected.replace("\r\n", "\n")
    expected = original.removesuffix("\n")
    if content == expected:
        return True
    if not numbered:
        return False
    lines = content.split("\n")
    for i, line in enumerate(lines):
        match = re.fullmatch(r"[ \t]*([0-9]+)(?:→|\t)(.*)", line)
        if not match or match[1] != str(i + start):
            return False
        lines[i] = match[2]
    # Claude Read may number the final empty line of a newline-terminated file.
    # Keep checking every line number, including that last line.
    return "\n".join(lines) in (expected, original)


def _read_status(host, result, expected, start=1):
    """Only an explicit host failure permits a retry. Damaged evidence never does."""
    if host == "claude":
        if result.get("is_error") is True:
            return "failed"
        if result.get("is_error", False) is not False:
            return "invalid"
        content = result.get("content")
        if isinstance(content, list):
            content = "".join(b["text"] for b in content if b.get("type") == "text")
    else:
        code, content = _codex_execution(result)
        if code is None:
            return "invalid"
        if code != 0:
            return "failed"
    return "verified" if _full_text(content, expected, numbered=host == "claude", start=start) else "invalid"


def _read_succeeded(host, result, expected, start=1):
    return _read_status(host, result, expected, start) == "verified"


def _codex_read_options(args, binding):
    return (set(args) <= {"cmd", "workdir", "yield_time_ms", "max_output_tokens", "login"}
            and args.get("workdir", binding["workspace"]) == binding["workspace"])


def _script_mask(source):
    """Pair each visible result with its wait target. No script evaluation."""
    literal = r""""(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\$]|\$(?!\{))*`"""
    # Mask literals at their original offsets so examples in patches and
    # comments cannot count as commands or supply a process ID.
    return re.sub(literal + r"|//[^\n]*|/\*.*?\*/", lambda m: " " * len(m[0]), source, flags=re.S)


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


def _settle_processes(call, item, sessions, exits, *, complete_events=False):
    """Only native reports establish exit. Batch reports never prove acceptance."""
    name, output = call.get("name"), item.get("output")
    if name == "exec" and call["type"] == "custom_tool_call":
        source = _exec_source(call)
        require(source and isinstance(output, list) and output and output[0]["text"].startswith("Script completed"),
                "unfinished native script at stop")
        texts = [block.get("text") for block in output[1:]]
        waits = None
        if not exits:
            if _projected_skill_path(call):
                return
            waits = [None] if codex_shell_arguments(call) is not None else _batch_waits(source)
        if exits or waits == []:
            # An opaque progress report has no authority to finish a process.
            # Keep every reported ID live until a host event settles it.
            if not exits or not complete_events:
                require(len(exits) >= len(re.findall(r"\btools\s*\.\s*exec_command\s*\(", _script_mask(source))),
                        "native process still running or missing native process exit evidence")
            if not exits:
                sessions.defer()
            for raw in texts:
                if isinstance(raw, str) and ('"session_id"' in raw or "Process running with session ID" in raw):
                    if raw.lstrip().startswith(("{", "[")):
                        for session in _live_sessions(records.decode(raw)):
                            if str(session) not in exits:
                                sessions.add(session)
                    elif (session := _process_result(raw)[2]) is not None:
                        if str(session) not in exits:
                            sessions.add(session)
            return
    elif name in ("exec_command", "write_stdin"):
        waits = [host_events._collaboration_arguments(call) if name == "write_stdin" else None]
        texts = [output]
    else:
        return
    if waits is not None:
        require(waits and len(waits) == len(texts),
                "native process still running or missing native process exit evidence")
    for index, raw in enumerate(texts):
        if waits is None and not (isinstance(raw, str) and
                                  ('"session_id"' in raw or "Process running with session ID" in raw)):
            continue
        code, _, session = _process_result(raw)
        if session is not None:
            require(type(session) is int, "invalid native process identity")
            sessions.add(session)
        elif waits is not None:
            wait = waits[index]
            require(code is not None, "missing native process exit evidence")
            if wait and type(wait.get("session_id")) is int:
                sessions.finish(wait["session_id"])


class _Processes:
    """Process exit and reading the last output are independent host events."""
    def __init__(self):
        self.turn = None
        self.live = {}
        self.deferred = set()
        self.unread = set()

    def add(self, pid):
        self.unread.discard(pid)
        self.live.setdefault(pid, self.turn)

    def defer(self):
        require(self.turn and (self.live or self.unread) and all(t == self.turn for t in self.live.values()),
                "native process still running or missing native process exit evidence")
        # Only a process poll can consume the outstanding final read.
        # Messages and unrelated tool results carry no process information.
        self.unread.clear()
        self.deferred.update(self.live)

    def finish(self, pid, *, native=False, detached=False):
        if native:
            # A background exit may arrive between polls. Only a tracked
            # process can have unread output and only within this turn.
            if detached and pid in self.live and self.turn and self.live[pid] == self.turn:
                self.unread.add(pid)
            self.deferred.discard(pid)
        else:
            self.unread.discard(pid)
        if pid not in self.deferred:
            self.live.pop(pid, None)

    def end_turn(self):
        require(not self.deferred, "unverifiable native process poll; missing matching native exit in this turn")
        self.unread.clear()
        self.turn = None


def _settled(host, events, *, workspace=None):
    """Pair tools once. Return file changes and visible Skill reads, never test verdicts."""
    stream = _codex_events if host == "codex" else _claude_events
    pending, sessions, seen = {}, _Processes(), set()
    started, completed, exits = {}, set(), {}
    completion_only = set()
    changed_files = False
    reads = {}
    locations = (workspace, Path(workspace).as_uri()) if host == "codex" and workspace else ()
    eligible = candidate = None
    if host == "claude":
        for event in events:
            result = event.get("toolUseResult")
            require(not isinstance(result, dict) or not result.get("backgroundTaskId"),
                    "unverified Claude background process at stop")
    for kind, item in stream(events):
        if kind == "turn":
            eligible = candidate = None
            sessions.turn = item
        elif kind == "end":
            eligible = candidate = None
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
            pending[cid] = item
        elif kind in {"item_started", "item_completed"}:
            key = item.get("id")
            require(isinstance(key, str) and key and key not in completed, "ambiguous native execution")
            if kind == "item_started":
                require(key not in started, "duplicate native execution")
                started[key] = (item["type"], item.get("process_id"))
                continue
            start = started.pop(key, None)
            require(start is None or start[0] == item["type"]
                    and (start[1] is None or start[1] == item.get("process_id")),
                    "changed native execution")
            completed.add(key)
            if locations and pending:
                # A second completion or concurrent call makes attribution ambiguous.
                # Preserve the conflict so a script cannot substitute printed text.
                reads.update(dict.fromkeys(pending))
                candidate = item.get("skill_read") if eligible else None
                eligible = None
            if item["type"] == "FileChange":
                require(item.get("status") == "completed", "unsettled native file change")
                changed_files = True
                continue
            code = item.get("exit_code")
            require(type(code) is int and item.get("status") == ("completed" if code == 0 else "failed"),
                    "missing native process exit evidence")
            process = item.get("process_id")
            require(isinstance(process, str) and process.isdecimal(), "invalid native process identity")
            sessions.finish(int(process), native=True, detached=not pending)
            if len(pending) == 1:
                cid = next(iter(pending))
                exits.setdefault(cid, set()).add(process)
                if start is None:
                    completion_only.add(cid)
        elif kind == "output":
            call = pending.pop(item.get("call_id" if host == "codex" else "tool_use_id"), None)
            require(call and (host == "claude" or item["type"] == call["type"] + "_output"),
                    "unmatched native tool result at stop")
            if host == "codex":
                cid = item["call_id"]
                if candidate and not pending and item["type"] == "custom_tool_call_output":
                    cwd, path, digest = candidate
                    visible = codex_shell_output(item)
                    if cwd in locations and visible and sha256(visible.encode()).hexdigest() == digest:
                        reads[cid] = path
                candidate = eligible = None
                _settle_processes(call, item, sessions, exits.pop(cid, ()),
                                  complete_events=cid not in completion_only)
    require(not pending and not started, "unfinished native tool at stop")
    sessions.end_turn()
    require(not sessions.live, "native process still running or missing exit evidence")
    return changed_files, reads
