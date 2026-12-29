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


def _arguments(call, name, key, *, observed=False):
    if (call.get("type") == "function_call" and call.get("name") == name
            and call.get("namespace") in (None, "functions")):
        raw = call.get("arguments")
        try:
            args = records.decode(raw) if isinstance(raw, str) else None
        except ValueError:
            return None
        return args if isinstance(args, dict) and isinstance(args.get(key), str) else None
    source = _exec_source(call)
    match = re.fullmatch(r"text\s*\(\s*await\s+tools\s*\.\s*" + name + r"\s*\(\s*(\{.*\})\s*\)\s*\);?", source, re.S)
    if match and (observed or source.removesuffix(";") == f"text(await tools.{name}({match[1]}))"):
        return _literal_arguments(match[1], key=key)
    if observed or name != "exec_command":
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


_QUOTED = r""""(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'"""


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

    tokens = _QUOTED + r"|\b[A-Za-z_][A-Za-z_0-9]*(?=\s*:)"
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


def codex_script_commands(call):
    """Literal script attempts can supersede a receipt but cannot supply one."""
    source = _exec_source(call)
    if not source:
        return ()
    # Only statement boundaries outside quoted data are relevant. The literal
    # argument parser still owns quoting, duplicate keys and dynamic values.
    parts = re.split(f"({_QUOTED})", source)
    parts[::2] = [part.replace(";", "\n") for part in parts[::2]]
    args = tuple(_arguments(dict(call, input=part), "exec_command", "cmd", observed=True)
                 for part in "".join(parts).split("\n") if part.strip())
    return args if all(args) else ()


def _reported_commands(call, result):
    """Bind unlabelled outputs to literal commands, never to validation receipts."""
    statements = codex_script_commands(call)
    blocks = result.get("output")
    if not isinstance(blocks, list) or len(blocks) != len(statements) + 1:
        return ()
    reports = []
    for args, block in zip(statements, blocks[1:]):
        report = process_report(dict(result, output=[blocks[0], block]))
        if report.code is None or not isinstance(report.output, str) or _truncated_output(report.output):
            return ()
        reports.append((sha256(args["cmd"].encode()).hexdigest(), report.code, process_output_digest(report.output)))
    return reports


def _identity(value):
    return value if isinstance(value, str) and value.strip() else None


def same_turn(first, second):
    return first is None or second is None or first == second


def execution_matches(item, cid, turn, digest):
    return (item.get("call_id", cid) == cid and same_turn(turn, item.get("turn_id"))
            and item.get("command_sha256", digest) == digest
            and ("command" not in item or native_command_digest(item) == digest))


def settle_stream(stream):
    """Observe native facts once. A tool or turn ending is not a process exit."""
    facts = NativeSettlement()
    calls, started, launches, exits, polls = {}, {}, {}, {}, {}
    seen, completed = set(), set()
    commands, reports, direct = {}, {}, {}
    for index, (kind, item) in enumerate(stream):
        cid = _identity(item.get("call_id"))
        if kind == "call":
            if not cid or cid in seen:
                facts.unknown[cid] = "ambiguous native call"
                continue
            seen.add(cid)
            calls[cid] = index, item
        elif kind == "output":
            if cid not in calls:
                facts.unknown[cid] = "unmatched native result"
                continue
            position, call = calls.pop(cid)
            if (item.get("type") != call.get("type", "") + "_output"
                    or not same_turn(item.get("turn_id"), call.get("turn_id"))):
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
            shell = codex_shell_arguments(call)
            turn = call.get("turn_id") or item.get("turn_id")
            if poll is None and shell is None:
                if group := _reported_commands(call, item):
                    reports[cid] = position, index, turn, group
                else:
                    facts.unknown[cid] = "opaque native execution"
                continue
            report = process_report(item)
            if report.code is None and report.session is None:
                facts.unknown[cid] = "unknown native process status"
            elif poll:
                if type(poll.get("session_id")) is not int or report.session not in (None, poll["session_id"]):
                    facts.unknown[cid] = "mismatched native poll"
                else:
                    polls.setdefault(str(poll["session_id"]), []).append((position, index, cid, report.code))
            else:
                digest = sha256(shell["cmd"].encode()).hexdigest()
                if report.session is None:
                    direct[cid] = position, index, turn, digest
                else:
                    launches.setdefault(str(report.session), []).append((position, index, cid, turn, digest))
        else:
            key = _identity(item.get("id"))
            change = item["type"] == "FileChange"
            if change and kind == "item_completed" and item.get("status") == "completed":
                facts.changed_files = True
            if not key or key in completed or kind == "item_started" and key in started:
                facts.unknown[key] = "ambiguous native execution"
                facts.write_risk |= change
                continue
            if kind == "item_started":
                started[key] = index, item
                continue
            completed.add(key)
            position, start = started.pop(key, (index, {}))
            if any(start.get(k) is not None and item.get(k) is not None and start[k] != item[k] for k in
                   ("type", "process_id", "command_sha256", "turn_id", "call_id")):
                facts.unknown[key] = "mismatched native execution"
                facts.write_risk |= change or start.get("type") == "FileChange"
                continue
            if change:
                if item.get("status") not in ("completed", "failed"):
                    facts.unknown[key] = "unknown native file change status"
                    facts.write_risk = True
                continue
            code, pid = item.get("exit_code"), _identity(item.get("process_id"))
            if not pid or type(code) is not int or item.get("status") != ("completed" if code == 0 else "failed"):
                facts.unknown[key] = "unknown native process exit"
                continue
            if start:
                item = {**start, **{k: v for k, v in item.items() if v is not None}}
            exits.setdefault(pid, []).append((position, index, item))
            if digest := _identity(item.get("command_sha256")):
                commands.setdefault(digest, []).append((position, item))

    def foreground(pos, end):
        # An anonymous exit inside a different compatible invocation is not
        # independent evidence for a background launch or a script.
        return any(a < pos < b and execution_matches(end, owner, turn, digest)
                   for owner, (a, b, turn, digest) in direct.items())

    used = set()
    for cid, (first, last, turn, group) in reports.items():
        pids, previous = set(), first
        for digest, code, output_sha in group:
            matches = [(pos, end) for pos, end in commands.get(digest, ())
                       if first < pos < last and execution_matches(end, cid, turn, digest)]
            if len(matches) != 1:
                facts.unknown[cid] = "missing or ambiguous native execution"
                break
            pos, end = matches[0]
            # Without a host output fingerprint, reordered anonymous blocks
            # cannot be attributed reliably. Completion delivery may be late.
            if (end["id"] in used or end["process_id"] in pids or end["exit_code"] != code
                    or foreground(pos, end)
                    or end.get("process_output_sha", output_sha) != output_sha
                    or "process_output_sha" not in end and pos < previous):
                facts.unknown[cid] = "inconsistent native execution"
                break
            used.add(end["id"])
            pids.add(end["process_id"])
            previous = pos

    facts.write_risk |= any(item["type"] == "FileChange" for _, item in started.values())
    facts.unresolved.update(dict.fromkeys(calls, "unfinished native tool"))
    facts.unresolved.update(dict.fromkeys(started, "unfinished native execution"))
    # Session numbers are reusable. Attribute observations by the issuing
    # call's generation, never by the order in which poll replies arrive.
    for pid in launches.keys() | polls.keys():
        generations = sorted(launches.get(pid, ()))
        observations = polls.get(pid, ())
        for pos, _, poll_id, code in observations:
            if code is None and (not generations or pos < generations[0][0]):
                facts.unresolved[poll_id] = "unattributed native poll: " + pid
        for n, (first, returned, cid, turn, digest) in enumerate(generations):
            limit = generations[n + 1][0] if n + 1 < len(generations) else float("inf")
            # Progress requested after an exit cannot be cleared by that exit.
            live = max((pos for pos, _, _, code in observations if first < pos < limit and code is None),
                       default=first)
            if any(max(returned, live) < pos < done < limit and code is not None
                   for pos, done, _, code in observations):
                continue
            if not any(first < pos and live < done < limit and end["id"] not in used
                       and execution_matches(end, cid, turn, digest) and not foreground(pos, end)
                       for pos, done, end in exits.get(pid, ())):
                facts.unresolved[cid] = "native session still outstanding: " + pid
    return facts
