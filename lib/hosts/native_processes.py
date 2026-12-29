"""Literal Codex tool reports and observable resource facts. Never evaluate scripts."""
from dataclasses import dataclass, field
from hashlib import sha256
import re

from lib.runtime import record_io as records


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


def _arguments(call, name, key):
    if (call.get("type") == "function_call" and call.get("name") == name
            and call.get("namespace") in (None, "functions")):
        raw = call.get("arguments")
        try:
            args = records.decode(raw) if isinstance(raw, str) else None
        except ValueError:
            return None
        return args if isinstance(args, dict) and isinstance(args.get(key), str) else None
    source = _exec_source(call)
    match = re.fullmatch(r"text\(await tools\." + name + r"\((\{.*\})\)\);?", source, re.S)
    if match:
        return _literal_arguments(match[1], key=key)
    if name != "exec_command":
        return None
    # A single immutable result, optionally cached unchanged before display.
    # Never resolve load(), evaluate JavaScript, or accept projected output.
    saved = re.fullmatch(
        r"const\s+([A-Za-z_]\w*)\s*=\s*await tools\.exec_command\((\{.*\})\);\s*"
        r"""(?:store\((['"])[\w-]+\3,\s*\1\);\s*)?text\(\1\);?""", source, re.S)
    return _literal_arguments(saved[2]) if saved else None


def codex_shell_arguments(call):
    """A single literal invocation and unmodified native output."""
    return _arguments(call, "exec_command", "cmd")


def poll_arguments(call):
    return _arguments(call, "write_stdin", "chars")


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


def codex_shell_output(result):
    raw = result.get("output")
    if result.get("type") != "custom_tool_call_output":
        return raw
    if not isinstance(raw, list) or len(raw) != 2:
        return None
    if any(not isinstance(b, dict) or b.get("type") != "input_text" or not isinstance(b.get("text"), str) for b in raw):
        return None
    return raw[1]["text"] if raw[0]["text"].split("\n", 1)[0] == "Script completed" else None


@dataclass(frozen=True)
class ProcessReport:
    code: int | None = None
    output: str | None = None
    session: int | None = None


def process_report(result):
    """Only host headers or top-level native fields can establish a process exit."""
    raw = codex_shell_output(result)
    if not isinstance(raw, str) or _truncated_output(raw):
        return ProcessReport()
    if raw.lstrip().startswith("{"):
        try:
            value = records.decode(raw)
        except ValueError:
            return ProcessReport()
        code, session, output = (value.get(key) for key in ("exit_code", "session_id", "output"))
        if type(session) is int and "exit_code" not in value:
            return ProcessReport(session=session, output=output)
        if type(code) is int and session is None:
            return ProcessReport(code=code, output=output)
        return ProcessReport()
    header, sep, text = raw.replace("\r\n", "\n").partition("\nOutput:")
    statuses = re.findall(r"(?m)^Process (?:exited with code|running with session ID).*$", header)
    if len(statuses) != 1 or not sep or (text and not text.startswith("\n")):
        return ProcessReport()
    output = text.removeprefix("\n")
    if match := re.fullmatch(r"Process exited with code (0|[1-9][0-9]{0,2})", statuses[0]):
        return ProcessReport(code=int(match[1]), output=output)
    if match := re.fullmatch(r"Process running with session ID ([0-9]{1,20})", statuses[0]):
        return ProcessReport(session=int(match[1]), output=output)
    return ProcessReport()


def _truncated_output(text):
    return isinstance(text, str) and text.startswith("Warning: truncated output (")


def codex_success_text(result):
    """An explicit successful exit, including empty stdout."""
    report = process_report(result)
    text = report.output
    return text if report.code == 0 and isinstance(text, str) and not _truncated_output(text) else None


def codex_dispatch_aborted(result):
    """A host cancellation before dispatch carries no execution or read evidence."""
    return (result.get("type") in {"custom_tool_call_output", "function_call_output"}
            and result.get("output") == "aborted before dispatch")


def process_output_digest(text):
    return sha256(text.rstrip("\r\n").encode()).hexdigest()


def native_command_digest(item):
    """Hash the actual host shell argument without persisting command text."""
    command = item.get("command")
    if (isinstance(command, list) and len(command) == 3 and all(isinstance(value, str) for value in command)
            and command[0] in {"/bin/sh", "/bin/bash", "/bin/zsh", "/usr/bin/bash"}
            and command[1] in {"-c", "-lc"}):
        return sha256(command[2].encode()).hexdigest()


@dataclass
class NativeSettlement:
    """Independent observations for the resource owner, never delivery criteria."""
    changed_files: bool = False
    write_risk: bool = False
    unresolved: dict[str | None, str] = field(default_factory=dict)
    unknown: dict[str | None, str] = field(default_factory=dict)

    @property
    def resource_risk(self):
        return bool(self.unresolved or self.unknown)

    def risk_reason(self):
        return next(iter((self.unresolved or self.unknown).values()), "no outstanding execution observed")


def settle_stream(stream, *, workspace=None):
    """Record direct host facts only. A turn boundary is not a process exit."""
    facts = NativeSettlement()
    calls, started, running, exits = {}, {}, {}, {}
    seen = set()
    for index, (kind, item) in enumerate(stream):
        if kind == "call":
            cid = item.get("call_id")
            if not cid or cid in seen:
                facts.unknown[cid] = "ambiguous native call"
            seen.add(cid)
            calls[cid] = index, item
        elif kind == "output":
            cid = item.get("call_id")
            if cid not in calls:
                facts.unknown[cid] = "unmatched native result"
                continue
            position, call = calls.pop(cid)
            if item.get("type") != call.get("type", "") + "_output":
                facts.unknown[cid] = "mismatched native result"
                continue
            if codex_dispatch_aborted(item):
                continue
            if call.get("name") == "spawn_agent":
                facts.unresolved[cid] = "delegated work without stop evidence"
                continue
            if call.get("name") not in {"exec", "exec_command", "write_stdin"}:
                continue
            poll = poll_arguments(call)
            if poll is None and codex_shell_arguments(call) is None:
                facts.unknown[cid] = "opaque native execution"
                continue
            report = process_report(item)
            if report.session is not None:
                running[cid] = position, str(report.session)
            elif report.code is None:
                facts.unknown[cid] = "unknown native process status"
            elif poll and type(poll.get("session_id")) is int:
                exits[str(poll["session_id"])] = position
        elif kind == "item_started":
            started[item.get("id")] = item
        elif kind == "item_completed":
            key = item.get("id")
            start = started.pop(key, None)
            if start and (start.get("type") != item.get("type") or
                          start.get("process_id") not in (None, item.get("process_id"))):
                facts.unknown[key] = "mismatched native execution"
            if item.get("type") == "FileChange":
                if item.get("status") == "completed":
                    facts.changed_files = True
                elif item.get("status") != "failed":
                    facts.unknown[key] = "unknown native file change status"
            elif item.get("type") == "CommandExecution":
                code = item.get("exit_code")
                if type(code) is int and item.get("status") == ("completed" if code == 0 else "failed"):
                    exits[item.get("process_id")] = index
                else:
                    facts.unknown[key] = "unknown native process exit"
    facts.write_risk = any(item.get("type") == "FileChange" for item in started.values())
    facts.unresolved.update(dict.fromkeys(calls, "unfinished native tool"))
    facts.unresolved.update(dict.fromkeys(started, "unfinished native execution"))
    for cid, (position, pid) in running.items():
        if exits.get(pid, -1) <= position:
            facts.unresolved[cid] = "native session still outstanding: " + pid
    return facts
