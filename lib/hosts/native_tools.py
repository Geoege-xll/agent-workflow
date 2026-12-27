"""Host tool events and original receipts for dispatch, Skill verification and QA."""
from collections import Counter
from dataclasses import dataclass
import re
from hashlib import sha256

from lib.runtime import record_io as records
from lib.runtime.contracts import require
from lib.hosts.dispatch_contract import _codex_events, _collaboration_arguments, codex_read_options, review_tool
from lib.hosts.native_processes import (
    _cat_path, _projected_skill_path, _codex_execution, _input_free_poll, _process_call, _process_result, _process_waits,
    _truncated_output, codex_dispatch_aborted, codex_shell_arguments, codex_shell_output,
    codex_success_text, settle_stream,
)


def codex_call_result_matches(call, result):
    """Check the original native call's ID and output kind."""
    cid = call.get("call_id")
    return (isinstance(cid, str) and bool(cid) and result.get("call_id") == cid
            and call.get("type") in {"function_call", "custom_tool_call"}
            and result.get("type") == call["type"] + "_output")


def codex_cancelled_call(call, result):
    """Match the original native call identity and its explicit dispatch cancellation."""
    return codex_call_result_matches(call, result) and codex_dispatch_aborted(result)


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
    parent = result.get("sourceToolAssistantUUID") or result.get("parentUuid")
    if parent is not None:
        require(call.get("uuid") == parent, "mismatched native Bash result origin")
    return invocation, response


def _pair_identity(command, call, result):
    """Screen the original foreground result before binding the individual receipt."""
    if call["type"] == "response_item":
        invocation, response = call["payload"], result["payload"]
        args = codex_shell_arguments(invocation)
        require(args is not None
                 and args["cmd"] == command
                 and result["type"] == "response_item" and response["type"] == ("custom_tool_call_output" if invocation["type"] == "custom_tool_call" else "function_call_output")
                 and invocation["call_id"] and invocation["call_id"] == response["call_id"],
                 "mismatched native command")
        require(codex_success_text(response) is not None, "native execution failed")
        return invocation["call_id"], args
    else:
        invocation, response = claude_foreground_pair(command, call, result)
        require("content" in response, "mismatched native Bash result")
        # Claude may expose only is_error. An explicit conflicting status cannot
        # be normalized to success, even when the outer tool_result says success.
        for status in (response, result.get("toolUseResult")):
            if isinstance(status, dict):
                require(status.get("interrupted", False) is False, "interrupted native Bash result")
                require(not status.get("backgroundTaskId"), "unverified native Bash background process")
                for key in ("exit_code", "exitCode"):
                    if key in status:
                        require(type(status[key]) is int and status[key] == 0, "invalid native Bash exit code")
    return invocation["id"], None


def validate_transcript_pair(run, call, result, cwd):
    cid, args = _pair_identity(run["command"], call, result)
    if args is not None:
        require(args.get("workdir", cwd) == cwd, "mismatched native command")
    else:
        require(call["cwd"] == result["cwd"] == cwd, "mismatched native Bash result")
    return cid, call, result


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


def match_transcripts(events, transcripts, *, cwd=None, terminal=None):
    """Re-select the current turn independently of each submitted, validated original."""
    transcripts = list(transcripts)
    commands = []
    ids = set()
    for cid, *chain in transcripts:
        require(isinstance(cid, str) and cid and cid not in ids, "duplicate or invalid native command ID")
        matches = [command for event in chain for command, call_id in _shell_calls(event) if call_id == cid]
        require(len(matches) == 1 and isinstance(matches[0], str), "missing or ambiguous native command")
        commands.append(matches[0])
        ids.add(cid)
    require(ids, "missing native executions")
    for (_, *chain), original in zip(transcripts, select_receipts(events, commands, cwd=cwd, terminal=terminal), strict=True):
        require(records.json_digest(chain) == records.json_digest(original.events), "incomplete or changed native command receipt")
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
    """Index one native turn's original rows; no evidence from another scope is used."""
    def __init__(self, events, commands):
        self.events = list(events)
        self.candidates = {command: [] for command in commands}
        self.by_id = {}
        self.executions = {}
        self.progress = {}
        self.boundaries = []
        self.selected_ids = set()
        for index, event in enumerate(self.events):
            row = index, event
            for cid in {key for key in tool_ids(event) if isinstance(key, str)}:
                self.by_id.setdefault(cid, []).append(row)
            for command, cid in _shell_calls(event):
                if command in self.candidates:
                    if event.get("type") == "assistant":
                        require(len(event["message"]["content"]) == 1,
                                "command evidence requires an individual native Bash event")
                    self.candidates[command].append((index, cid, event))
            if event.get("type") == "event_msg":
                item = event["payload"]
                if item.get("type") in {"task_started", "task_complete", "turn_aborted"}:
                    self.boundaries.append(row)
                if item.get("type") in {"item_started", "item_completed"}:
                    execution = item.get("item", {})
                    if isinstance(execution.get("id"), str):
                        self.executions.setdefault(execution["id"], []).append(row)
            elif event.get("type") == "native_script_progress":
                self.progress.setdefault(event["payload"]["script_call_id"], []).append(row)
        self.stream = list(_codex_events(self.events))
        self.settlement = None
        # 选择前台回执也要核对迟到的真实退出。整轮只有一次独立的结算。
        if any(kind in {"item_started", "item_completed"} and item["type"] == "CommandExecution"
               for kind, item in self.stream):
            self.settlement = settle_stream("codex", self.stream)

    def candidates_for(self, command):
        matches = []
        for position, cid, call in self.candidates[command]:
            related = self.by_id.get(cid, ()) if isinstance(cid, str) else ()
            # 唯一且配对完整的派发前取消没有执行命令，不计作有效调用。
            if (call.get("type") == "response_item" and len(related) == 2
                    and related[0] == (position, call) and related[1][0] > position
                    and related[1][1].get("type") == "response_item"
                    and codex_cancelled_call(call["payload"], related[1][1]["payload"])):
                continue
            matches.append((position, cid, call))
        return matches

    def pair(self, command, candidate):
        position, cid, call = candidate
        require(isinstance(cid, str) and cid, "invalid native command ID")
        related = self.by_id.get(cid, ())
        require(len(related) == 2 and related[0] == (position, call) and related[1][0] > position,
                "ambiguous or incomplete native command result")
        return related

    def completed_turn(self, terminal):
        """Only the current native closed work turn may contain complete repeat batches."""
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

    def independent_single_group(self, command, candidate):
        """单命令重跑只有宿主的独占实际进程终结才能证明独立组界。"""
        (position, call), (last, result) = self.pair(command, candidate)
        if call.get("type") != "response_item" or self.settlement is None:
            return False
        process = _process_result(codex_shell_output(result["payload"]))
        if process.session is not None:
            # 异步进程的启动、原生完成和最后一次空轮询由 select 完整核验。
            return len(self.process_instances(process.session, candidate[1])) == 1
        executions = [(key, rows) for key, rows in self.executions.items()
                      if rows and position < rows[0][0] < last]
        if len(executions) != 1:
            return False
        execution_id, rows = executions[0]
        cid = candidate[1]
        # 宿主可能仅投影完成事件。以结算确认的原生执行 ID 和唯一调用归属证明组界，
        # 同一调用也不能关联其他执行。完成原件必须早于该调用的退出回执。
        owned = {key: owners for key, (_, owners) in self.settlement.process_instances.items() if cid in owners}
        kinds = [event["payload"]["type"] for _, event in rows]
        end_position, end = rows[-1]
        return (owned == {execution_id: {cid}}
                and end_position < last and kinds in (["item_completed"], ["item_started", "item_completed"])
                and all(event["payload"]["item"].get("type") == "CommandExecution" for _, event in rows)
                and type(end["payload"]["item"].get("exit_code")) is int
                and end["payload"]["item"]["exit_code"] == 0
                and cid in self.settlement.terminal_calls
                and all(owner == cid or rows[-1][0] < position or rows[0][0] > last
                        for owner, rows in self.by_id.items()))

    def process_instances(self, pid, cid):
        return [(execution, owners) for execution, (number, owners) in self.settlement.process_instances.items()
                if number == pid and cid in owners]

    def groups(self, commands, terminal):
        if terminal is not None:
            # 唯一命令组和重复命令组共用最终回合界限；唯一匹配不能拼接不同回合的结果。
            require(self.completed_turn(terminal), "approved native commands require one completed terminal turn")
        matches = {command: self.candidates_for(command) for command in commands}
        if all(len(items) == 1 for items in matches.values()):
            return [[(command, matches[command][0]) for command in commands]]
        # 多个批准命令必须按完整组重复，不能从不同执行组各抽一条。
        # 没有真实交付终态、单命令没有独立组界或出现不等量/错序，仍拒绝。
        count = len(matches[commands[0]])
        if (terminal is not None and count > 1 and all(len(items) == count for items in matches.values())
                and (len(commands) > 1 or terminal[0] == "codex"
                     and all(self.independent_single_group(commands[0], candidate)
                             for candidate in matches[commands[0]]))):
            ordered = sorted((candidate[0], command, candidate)
                             for command, items in matches.items() for candidate in items)
            require([command for _, command, _ in ordered] == commands * count,
                    "approved native command groups are out of order")
            # 若组内夹有其他 shell 命令，无法断言它们就是独立完整的同一验证组。
            for begin in range(0, len(ordered), len(commands)):
                group = ordered[begin:begin+len(commands)]
                first, last = group[0][0], group[-1][0]
                require(sum(1 for event in self.events[first:last+1] for _ in _shell_calls(event)) == len(commands),
                        "ambiguous native command group boundary")
                if terminal[0] == "claude":
                    for _, command, candidate in group:
                        (_, call), (_, result) = self.pair(command, candidate)
                        require(call.get("uuid") and (result.get("sourceToolAssistantUUID")
                                or result.get("parentUuid")) == call["uuid"],
                                "unverified Claude command group origin")
            return [[(command, candidate) for _, command, candidate in ordered[i:i+len(commands)]]
                    for i in range(0, len(ordered), len(commands))]
        for command, items in matches.items():
            require(len(items) == 1,
                    f"missing or ambiguous approved native command: expected 1 exact run of {command!r} "
                    f"(matched {len(items)}; run verbatim without extra shell wrappers or suffixes)")

    def select(self, command, candidate, previous, cwd):
        pair = self.pair(command, candidate)
        (position, call), (last, result) = pair
        require(position > previous, "approved native commands are out of order")
        if (call.get("type") == "response_item"
                and (pid := _process_result(codex_shell_output(result["payload"])).session) is not None):
            if self.settlement is None:
                self.settlement = settle_stream("codex", self.stream)
            chain, last = _process_receipt(self, position, call, pid)
            args = codex_shell_arguments(call["payload"])
            require(args and args["cmd"] == command, "mismatched native command")
            cid = call["payload"]["call_id"]
            if cwd is not None:
                require(args.get("workdir", cwd) == cwd, "mismatched native command")
        else:
            cid, args = _pair_identity(command, call, result)
            if cwd is not None:
                require(args.get("workdir", cwd) == cwd if args is not None else call["cwd"] == result["cwd"] == cwd,
                        "mismatched native command")
            chain = pair
        # 所有被选中的调用 ID 在原回合内须完整出现且只归属一个回执。
        chain_ids = {}
        for index, event in chain:
            for related_id in {key for key in tool_ids(event) if isinstance(key, str)}:
                chain_ids.setdefault(related_id, []).append(index)
        require(not self.selected_ids & chain_ids.keys() and all(
            positions == [index for index, _ in self.by_id[cid]] for cid, positions in chain_ids.items()),
            "ambiguous or out-of-order native command")
        self.selected_ids.update(chain_ids)
        return SelectedCommand(command, cid, tuple(event for _, event in chain)), last


@dataclass(frozen=True)
class SelectedCommand:
    command: str
    call_id: str
    events: tuple


def select_receipts(events, commands, *, cwd=None, terminal=None):
    """Validate all complete groups; only the last independently verified group is evidence."""
    commands = list(commands)
    require(commands and len(set(commands)) == len(commands), "expected distinct approved commands")
    turn = _ReceiptTurn(events, commands)
    previous = -1
    selected = []
    groups = turn.groups(commands, terminal)
    boundaries = []
    for group in groups:
        selected = []
        for command, candidate in group:
            receipt, previous = turn.select(command, candidate, previous, cwd)
            selected.append(receipt)
        first = group[0][1][0]
        boundaries.append((first, previous))
        if len(groups) > 1:
            group_ids = {cid for receipt in selected for event in receipt.events
                         for cid in tool_ids(event) if isinstance(cid, str)}
            require(all(not _process_call(event["payload"]) or event["payload"].get("call_id") in group_ids
                        for event in turn.events[first:previous+1] if event.get("type") == "response_item"),
                    "unattributed native execution within command group")
    if len(groups) > 1:
        # 任意原生执行跨越两个候选组会使前后结果难以独立归属。
        for rows in turn.executions.values():
            for first, last in boundaries:
                if any(first <= index <= last for index, _ in rows):
                    require(all(first <= index <= last for index, _ in rows),
                            "native execution crosses command group boundary")
    return selected


def approved_pairs(events, commands, *, terminal=None):
    """Select successful literal commands from one native turn in approved order."""
    return [(item.command, *item.events) for item in select_receipts(events, commands, terminal=terminal)]


def _process_receipt(turn, launch, call, pid):
    """Select only indexed original events of one independently settled execution."""
    cid = call["payload"]["call_id"]
    instances = turn.process_instances(pid, cid)
    require(type(pid) is int and len(instances) == 1, "unverified native process receipt identity")
    execution_id, owners = instances[0]
    require(None not in owners, "unverified native process receipt identity")
    first, final = turn.events[0], turn.events[-1]
    require(first.get("type") == "event_msg" and first["payload"].get("type") == "task_started"
            and final.get("type") == "event_msg" and final["payload"].get("type") == "task_complete"
            and first["payload"].get("turn_id") == final["payload"].get("turn_id"),
            "native process receipt requires one completed turn")
    require(turn.boundaries == [(0, first), (len(turn.events) - 1, final)], "native process receipt crosses turns")
    turn_id = first["payload"]["turn_id"]
    executions = turn.executions[execution_id]
    completions = [row for row in executions if row[1]["payload"]["type"] == "item_completed"]
    require(len(completions) == 1, "missing or ambiguous native process completion")
    completion = completions[0][1]["payload"]
    require(completion.get("turn_id") == turn_id and completion["item"].get("exit_code") == 0,
            "missing successful native process completion")
    require(all(index > launch and event["payload"].get("turn_id") == turn_id for index, event in executions),
            "wrong native process receipt turn or owner")
    calls = [row for owner in owners for row in turn.by_id.get(owner, ()) if row[1].get("type") == "response_item"]
    progress = [row for owner in owners for row in turn.progress.get(owner, ())]
    chain = sorted([*executions, *calls, *progress], key=lambda row: row[0])
    polls, pending = [], None
    for _, event in sorted(calls, key=lambda row: row[0]):
        item = event["payload"]
        if item["type"].endswith("_call"):
            require(pending is None, "overlapping native process receipt polls")
            pending = item["call_id"]
            if event != call:
                waits = _process_waits(item) if _process_call(item) else None
                require(waits and len(waits) == 1 and waits[0] is not None, "native process receipt requires a literal poll")
                wait = waits[0]
                require(wait.get("session_id") == pid and _input_free_poll(wait),
                        "native process receipt requires an input-free poll")
        else:
            require(pending == item["call_id"], "incomplete native process receipt call")
            process = _process_result(codex_shell_output(item))
            require(isinstance(process.output, str), "missing native process receipt output")
            require(not _truncated_output(process.output), "truncated native process receipt output")
            polls.append((pending, process.code, process.session, item))
            pending = None
    require(pending is None and len(polls) >= 2 and polls[0][0] == cid
            and all(code is None and session == pid for _, code, session, _ in polls[:-1])
            and polls[-1][1:3] == (0, None) and codex_success_text(polls[-1][3]) is not None,
            "native process receipt requires one successful terminal poll")
    return [turn.boundaries[0], *chain, turn.boundaries[-1]], max(index for index, _ in executions + calls)


def validate_transcript(run, chain, cwd):
    """Validate legacy pairs and multi-event process receipts with the same native rules."""
    if len(chain) == 2:
        return validate_transcript_pair(run, *chain, cwd)
    selected = approved_pairs(chain, [run["command"]])
    command, *original = selected[0]
    require(chain == original, "invalid native process receipt chain")
    call = next(event for event in chain if event.get("type") == "response_item")
    args = codex_shell_arguments(call["payload"])
    require(args and args["cmd"] == command and args.get("workdir", cwd) == cwd, "mismatched native command")
    return call["payload"]["call_id"], *chain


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
        if codex_dispatch_aborted(result):
            return "failed"
        code, content = _codex_execution(result)
        if code is None:
            return "invalid"
        if code != 0:
            return "failed"
    return "verified" if _full_text(content, expected, numbered=host == "claude", start=start) else "invalid"


def _read_succeeded(host, result, expected, start=1):
    return _read_status(host, result, expected, start) == "verified"


@dataclass(frozen=True)
class NativeRead:
    """原生调用的读取事实。解析一次即可用于授权、激活和原件比对。"""
    path: str | None
    first: int
    limit: int | None
    projected: bool
    workspace_allowed: bool
    complete: bool
    command: str | None
    permitted_shell: bool
    requested_path: str | None


def tool_call_id(host, item, *, result=False):
    return item.get("call_id" if host == "codex" else "tool_use_id" if result else "id")


def native_read(host, item, binding, *, allow_projected=False, host_reads=None):
    if host == "codex":
        args = codex_shell_arguments(item) or {}
        command = args.get("cmd")
        path, first, limit = _shell_read(command)
        projected = False
        if not args and allow_projected:
            cid = tool_call_id(host, item)
            path = host_reads[cid] if host_reads is not None and cid in host_reads else _projected_skill_path(item)
            projected = path is not None
        allowed = codex_read_options(args, binding)
        complete = bool(allowed and path and command and command.startswith("cat -- ") and _cat_path(command) == path)
        return NativeRead(path, first, limit, projected, allowed, complete,
                          command if allowed else None, allowed, path)
    args = item.get("input")
    tool = item.get("name") if item.get("type") == "tool_use" else None
    path, first, limit = _claude_read(tool, args)
    command = args.get("command") if isinstance(args, dict) and tool == "Bash" else None
    return NativeRead(path, first, limit, False, True, bool(path and args == {"file_path": path}),
                      command, review_tool(tool, args, [command]),
                      args.get("file_path") if isinstance(args, dict) else None)


def independent_effect(host, item):
    """Return only host-visible effects; the core owns the read-only role policy."""
    if host == "claude" and item.get("name") in {"Write", "Edit", "MultiEdit", "NotebookEdit", "Agent", "SendMessage"}:
        return "denial_required"
    if host == "codex" and item.get("namespace") == "collaboration":
        message = _collaboration_arguments(item)
        if item.get("name") != "send_message" or message.get("target") != "/root":
            return "foreign_interaction"
    return None


def original_read_result(host, call_type, item, expected):
    if host == "codex":
        return item.get("type") == call_type + "_output" and codex_success_text(item) == expected
    return item.get("type") == "tool_result" and _read_succeeded(host, item, expected)


def activation_read_result(host, call_type, item, expected):
    cancelled = host == "codex" and codex_dispatch_aborted(item)
    paired = host != "codex" or item.get("type") == call_type + "_output"
    return paired and (cancelled or _read_succeeded(host, item, expected)), cancelled
