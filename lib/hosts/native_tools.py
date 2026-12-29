"""Original command receipts from host events. The caller chooses the work scope."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from hashlib import sha256

from lib.runtime import record_io as records
from lib.runtime.contracts import Fault, require
from lib.hosts.native_processes import (
    _truncated_output, codex_dispatch_aborted, codex_shell_arguments, codex_success_text,
    native_command_digest, poll_arguments, process_output_digest, process_report,
)


def codex_call_result_matches(call, result):
    """Check the original native call's ID and output kind."""
    cid = call.get("call_id")
    return (isinstance(cid, str) and bool(cid) and result.get("call_id") == cid
            and call.get("type") in {"function_call", "custom_tool_call"}
            and result.get("type") == call["type"] + "_output")


def claude_foreground_pair(command, call, result):
    """Check native pairing before checking cwd, output and exit."""
    require(len(call["message"]["content"]) == len(result["message"]["content"]) == 1,
            "expected individual native Bash events")
    invocation, = call["message"]["content"]
    response, = result["message"]["content"]
    require(call["type"] == "assistant" and result["type"] == "user"
             and call["message"].get("role", "assistant") == "assistant"
             and result["message"].get("role", "user") == "user"
             and invocation["type"] == "tool_use" and invocation["name"] == "Bash"
             and invocation["input"]["command"] == command and not invocation["input"].get("run_in_background")
             and invocation["id"] and invocation["id"] == response["tool_use_id"]
             and response["type"] == "tool_result" and response.get("is_error") is False,
             "mismatched native Bash result")
    parent = result.get("sourceToolAssistantUUID") or result.get("parentUuid")
    if parent is not None:
        require(call.get("uuid") == parent, "mismatched native Bash result origin")
    return invocation, response


def validate_transcript_pair(run, call, result, cwd):
    command = run["command"]
    if call["type"] == "response_item":
        invocation, response = call["payload"], result["payload"]
        args = codex_shell_arguments(invocation)
        require(args and args["cmd"] == command and (cwd is None or args.get("workdir", cwd) == cwd)
                and result["type"] == "response_item" and codex_call_result_matches(invocation, response),
                "mismatched native command")
        require(codex_success_text(response) is not None,
                "native execution failed or has incomplete output", code=Fault.RECEIPT)
        return invocation["call_id"], call, result
    invocation, response = claude_foreground_pair(command, call, result)
    require(cwd is None or call.get("cwd") == result.get("cwd") == cwd, "mismatched native Bash workspace")
    for field in ("agentId", "sessionId", "isSidechain"):
        require(call.get(field) == result.get(field), "mismatched native Bash identity")
    content = response.get("content")
    require(isinstance(content, str) or isinstance(content, list) and content and all(
        isinstance(block, dict) and block.get("type") == "text" for block in content),
        "mismatched native Bash result")
    texts = [content] if isinstance(content, str) else [block.get("text") for block in content]
    require(all(isinstance(value, str) and not _truncated_output(value)
                and not value.lstrip().startswith("<persisted-output>") for value in texts),
            "incomplete native Bash output", code=Fault.RECEIPT)
    for status in (response, result.get("toolUseResult")):
        if isinstance(status, dict):
            require(status.get("interrupted", False) is False, "interrupted native Bash result")
            require(not status.get("backgroundTaskId"), "unverified native Bash background process")
            require(not status.get("truncated") and not status.get("isTruncated"),
                    "incomplete native Bash output", code=Fault.RECEIPT)
            for key in ("exit_code", "exitCode"):
                if key in status:
                    require(type(status[key]) is int, "invalid native Bash exit code")
                    require(status[key] == 0, "native Bash execution failed", code=Fault.RECEIPT)
    return invocation["id"], call, result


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


def _shell_calls(event):
    """Yield literal command text and its native invocation ID."""
    if event.get("type") == "response_item":
        call = event["payload"]
        args = codex_shell_arguments(call)
        if args is not None:
            yield args["cmd"], call.get("call_id")
    elif event.get("type") == "assistant":
        for block in event["message"]["content"]:
            if block.get("type") == "tool_use" and block.get("name") == "Bash":
                yield block.get("input", {}).get("command"), block.get("id")


def compare_receipt_events(chain, actual):
    """Compare an immutable older projection to a freshly settled native receipt."""
    # 只有完整旧投影没有新增字段时才允许投影当前原件。调用者必须先用
    # select_receipts 结算真实原件，不能用提交的旧回执自行证明命令归属。
    if not any("command_sha256" in event.get("payload", {}).get("item", {}) for event in chain):
        actual = [dict(event, payload=dict(event["payload"], item={k: v for k, v in event["payload"]["item"].items()
                    if k != "command_sha256"})) if "command_sha256" in event.get("payload", {}).get("item", {})
                  else event for event in actual]
    require(records.json_digest(chain) == records.json_digest(actual),
            "incomplete or changed native command receipt", code=Fault.RECEIPT)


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


def claude_turn_end(row, following):
    """A separate thinking record of the same native response does not close a turn."""
    message = row.get("message", {})
    if row.get("type") != "assistant" or message.get("stop_reason") != "end_turn":
        return False
    next_message = following.get("message", {})
    return not (message.get("content") and all(block.get("type") in {"thinking", "redacted_thinking"}
                for block in message["content"]) and isinstance(message.get("id"), str) and message["id"].strip()
                and following.get("type") == "assistant" and next_message.get("stop_reason") == "end_turn"
                and all(message.get(k) == next_message.get(k) for k in ("id", "model", "effort"))
                and next_message.get("content")
                and (any(b.get("type") == "text" for b in next_message["content"])
                     or all(b.get("type") in {"thinking", "redacted_thinking"} for b in next_message["content"])))


class _ReceiptTurn:
    """Index the supplied originals once by host identity, without simulating execution."""
    def __init__(self, events, commands):
        self.events = list(events)
        self.by_id = defaultdict(list)
        self.candidates = defaultdict(list)
        self.polls = defaultdict(list)
        self.launches = {}
        self.executions = defaultdict(list)
        self.boundaries = []
        for index, event in enumerate(self.events):
            for cid in tool_ids(event):
                if isinstance(cid, str) and cid:
                    self.by_id[cid].append(index)
            for command, cid in _shell_calls(event):
                self.launches[index] = cid
                if isinstance(command, str) and command in commands:
                    self.candidates[command].append((index, cid))
            item = event.get("payload", {})
            if event.get("type") == "response_item":
                poll = poll_arguments(item)
                if poll and type(poll.get("session_id")) is int:
                    self.polls[poll["session_id"]].append((index, poll))
            elif event.get("type") == "event_msg":
                if item.get("type") in {"task_started", "task_complete", "turn_aborted"}:
                    self.boundaries.append((index, event))
                execution = item.get("item", {})
                if (item.get("type") in {"item_started", "item_completed"}
                        and execution.get("type") == "CommandExecution"):
                    self.executions[execution.get("id")].append(index)

    def completed_turn(self, terminal):
        """Check a legacy explicit terminal binding only when supplied."""
        host, result, marker = terminal
        if host == "codex":
            if not self.events or self.boundaries != [(0, self.events[0]), (len(self.events)-1, self.events[-1])]:
                return False
            first, final = self.events[0]["payload"], self.events[-1]["payload"]
            return (first.get("type") == "task_started" and final.get("type") == "task_complete"
                    and bool(first.get("turn_id")) and first["turn_id"] == final.get("turn_id")
                    and isinstance(final.get("last_agent_message"), str)
                    and final["last_agent_message"].splitlines()[-1:] == [result + " " + marker])
        if host == "claude" and self.events:
            final = self.events[-1]
            message = final.get("message", {})
            if final.get("type") != "assistant" or message.get("stop_reason") != "end_turn":
                return False
            text = "".join(b.get("text", "") for b in message.get("content", [])
                           if b.get("type") == "text")
            return text.splitlines()[-1:] == [result + " " + marker] and all(
                row.get("type") in ("assistant", "user") and
                row.get("agentId") == final.get("agentId") and bool(row.get("agentId")) and
                row.get("sessionId") == final.get("sessionId") and bool(row.get("sessionId")) and
                row.get("isSidechain") is True for row in self.events) and not any(
                    claude_turn_end(row, next_row) for row, next_row in zip(self.events, self.events[1:]))
        return False


@dataclass(frozen=True)
class SelectedCommand:
    command: str
    call_id: str
    events: tuple


def _pair(turn, index, cid):
    positions = turn.by_id.get(cid, ()) if isinstance(cid, str) else ()
    require(len(positions) == 2 and positions[0] == index and positions[1] > index,
            "ambiguous or incomplete native command", code=Fault.RECEIPT)
    require(not any(index < i < positions[1] for i, _ in turn.boundaries),
            "native command result crosses turns", code=Fault.RECEIPT)
    return positions[1], turn.events[positions[1]]


def _check_execution(turn, positions, command, output, *, pid=None):
    """Corroborate an original result with its host lifecycle when available."""
    rows = [turn.events[i]["payload"] for i in positions]
    require([row["type"] for row in rows] in (["item_completed"], ["item_started", "item_completed"]),
            "incomplete or duplicate native process exit", code=Fault.RECEIPT)
    end = rows[-1]["item"]
    require(isinstance(end.get("id"), str) and end["id"] and end.get("status") == "completed"
            and type(end.get("exit_code")) is int and end["exit_code"] == 0,
            "missing or unsuccessful native process exit", code=Fault.RECEIPT)
    digest = sha256(command.encode()).hexdigest()
    if pid is not None:
        require(end.get("process_id") == str(pid), "missing native process ID")
    for row in rows:
        item = row["item"]
        if "command" in item:
            require(native_command_digest(item) == digest, "mismatched native command")
        require(item.get("command_sha256", digest) == digest, "mismatched native command digest")
        if item.get("process_id") is not None:
            require(item["process_id"] == end.get("process_id"), "mismatched native process ID")
    if "process_output_sha" in end:
        require(end["process_output_sha"] == process_output_digest(output), "changed native process output")
    if "aggregated_output" in end:
        require(isinstance(end["aggregated_output"], str)
                and process_output_digest(end["aggregated_output"]) == process_output_digest(output),
                "changed native process output")


def _background(turn, command, first, last, report):
    """A literal launch, input-free polls and one host exit for the same session."""
    pid = report.session
    positions = [first, last]
    chunks = [report.output]
    for index, args in turn.polls[pid]:
        if index < first:
            continue
        call = turn.events[index]["payload"]
        require(index > last and args["chars"] == ""
                and args.keys() <= {"session_id", "chars", "yield_time_ms", "max_output_tokens"},
                "ambiguous or interactive native poll")
        last, result = _pair(turn, index, call.get("call_id"))
        require(result["type"] == "response_item" and codex_call_result_matches(call, result["payload"]),
                "mismatched native poll")
        report = process_report(result["payload"])
        positions.extend((index, last))
        chunks.append(report.output)
        if report.session != pid:
            break
    require(report.code == 0 and all(isinstance(s, str) and not _truncated_output(s) for s in chunks),
            "missing successful terminal poll or complete output", code=Fault.RECEIPT)
    for index, cid in turn.launches.items():
        if first < index < last and isinstance(cid, str):
            for i in turn.by_id[cid][1:]:
                require(process_report(turn.events[i].get("payload", {})).session != pid,
                        "conflicting native session launches", code=Fault.RECEIPT)
    matches = [rows for rows in turn.executions.values() if any(
        first < i <= last and turn.events[i]["payload"]["item"].get("process_id") == str(pid) for i in rows)]
    require(len(matches) == 1 and first < matches[0][0] and matches[0][-1] <= last,
            "missing or ambiguous native process", code=Fault.RECEIPT)
    execution = matches[0]
    _check_execution(turn, execution, command, "".join(chunks), pid=pid)
    positions.extend(execution)
    if turn.boundaries:
        require(len(turn.boundaries) == 2, "native process receipt crosses turns")
        (start, a), (stop, b) = turn.boundaries
        tid = a["payload"].get("turn_id")
        require(start < first < last < stop and a["payload"]["type"] == "task_started"
                and b["payload"]["type"] == "task_complete" and tid and b["payload"].get("turn_id") == tid
                and all(turn.events[i]["payload"].get("turn_id") == tid for i in execution),
                "wrong native process turn")
        positions.extend((start, stop))
    return tuple(turn.events[i] for i in sorted(positions))


def _select(turn, command, cwd):
    for first, cid in reversed(turn.candidates[command]):
        call = turn.events[first]
        last, result = _pair(turn, first, cid)
        if call["type"] == "response_item":
            invocation = call["payload"]
            require(result["type"] == "response_item" and codex_call_result_matches(invocation, result["payload"]),
                    "mismatched native command result")
            if codex_dispatch_aborted(result["payload"]):
                continue
            args = codex_shell_arguments(invocation)
            require(cwd is None or args.get("workdir", cwd) == cwd, "mismatched native workspace")
            report = process_report(result["payload"])
            if report.session is not None:
                return SelectedCommand(command, cid, _background(turn, command, first, last, report))
            require(report.code == 0 and isinstance(report.output, str) and not _truncated_output(report.output),
                    "missing successful native execution", code=Fault.RECEIPT)
            # A foreground tool already has its own exit. Check direct host
            # evidence too, without assigning other concurrent commands to it.
            digest = sha256(command.encode()).hexdigest()
            nearby = [rows for rows in turn.executions.values() if first < rows[0] < last]
            alone = len(nearby) == 1 and not any(
                i != first and i < last and isinstance(key, str) and key and turn.by_id[key][-1] > first
                for i, key in turn.launches.items())
            for rows in nearby:
                item = turn.events[rows[0]]["payload"]["item"]
                if alone or item.get("command_sha256") == digest:
                    _check_execution(turn, rows, command, report.output)
        else:
            validate_transcript_pair({"command": command}, call, result, cwd)
        return SelectedCommand(command, cid, (call, result))
    require(False, f"no native execution of {command!r}", code=Fault.PENDING)


def select_receipts(events, commands, *, cwd=None, terminal=None, settlement=None):
    """Select each requested command independently. Resource facts never certify an exit."""
    commands = list(commands)
    require(commands and all(isinstance(c, str) and c for c in commands)
            and len(set(commands)) == len(commands), "expected distinct approved commands")
    turn = _ReceiptTurn(events, set(commands))
    if terminal is not None:
        require(turn.completed_turn(terminal), "wrong original terminal turn")
    return [_select(turn, command, cwd) for command in commands]


def approved_pairs(events, commands, *, terminal=None):
    return [(item.command, *item.events) for item in select_receipts(events, commands, terminal=terminal)]


def validate_transcript(run, chain, cwd):
    """Only an exact original pair or a complete original process chain is evidence."""
    require(type(run.get("exit_code", 0)) is int and run.get("exit_code", 0) == 0,
            "unsuccessful command receipt", code=Fault.RECEIPT)
    receipt, = select_receipts(chain, [run["command"]], cwd=cwd)
    if run.get("agent_id") and chain[0].get("agentId") is not None:
        require(run["agent_id"] == chain[0]["agentId"], "native actor differs from recorded actor")
    require(tuple(chain) == receipt.events, "invalid native command receipt chain", code=Fault.RECEIPT)
    return receipt.call_id, *chain
