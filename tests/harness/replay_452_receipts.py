"""Opt in with python3 -B -m tests.harness.replay_452_receipts ORIGINAL_PROPOSAL.json.

Read only the two named child logs through their first work report. Do not
run the historical commands, publish receipts or access a live PM plan.
"""
from argparse import ArgumentParser
from pathlib import Path
from unittest.mock import patch

from lib.harness.dispatch import session_auto_evidence as capture
from lib.hosts import native_generation
from lib.hosts.dispatch_contract import join_codex_waits, native_event_settlement
from lib.hosts.native_tools import validate_transcript
from lib.runtime import record_io as records

CLEANUP = "python3 -B dist/xy-workflow-0.4.52-candidate-cleanup/verify-cleanup.py"


def first_report(thread, verdict):
    path, = (Path.home() / ".codex/sessions").glob(f"*/*/*/rollout-*-{thread}.jsonl")
    with path.open("rb") as stream:
        meta = records.decode(next(stream))["payload"]
        if meta["id"] != thread:
            raise AssertionError("wrong child")
        events = []
        for number, line in enumerate(stream, 1):
            if b'"event_msg"' not in line and b'"response_item"' not in line:
                continue
            row = records.decode(line)
            if row["type"] not in ("event_msg", "response_item") or row["payload"].get("type") == "user_message":
                continue
            event = native_generation._codex_child(number, row, execution_thread=thread)
            if event is None:
                continue
            kind = event["payload"]["type"]
            if kind == "task_started":
                events.clear()
            events.append(event)
            if kind == "task_complete":
                text = event["payload"].get("last_agent_message") or ""
                last = text.strip().splitlines()[-1:]
                if last and last[0].startswith(verdict + " "):
                    return meta, last[0].split()[-1], join_codex_waits(events)
    raise AssertionError("missing first work report")


def replay(thread, verdict, commands, expected_pids):
    meta, marker, events = first_report(thread, verdict)
    spawn = meta["source"]["subagent"]["thread_spawn"]
    root = Path(meta["cwd"])
    binding = dict(agent=spawn["agent_path"], marker=marker, thread=thread, workspace=str(root))
    facts = native_event_settlement("codex", events, workspace=str(root))
    with patch.object(capture, "_base", return_value=Path("in-memory")):
        runs, bodies, ids = capture.prepare(root, "codex:" + spawn["parent_thread_id"], binding, events,
                                            commands, terminal=None, settlement=facts)
    pids = []
    for run, body in zip(runs, bodies, strict=True):
        chain = [records.decode(line) for line in body.splitlines()]
        cid, *_ = validate_transcript(run, chain, str(root))
        if cid not in ids or run["exit_code"] != 0 or records.digest(body) != run["sha256"]:
            raise AssertionError("invalid original")
        pids.extend(e["payload"]["item"]["process_id"] for e in chain if e["payload"]["type"] == "item_completed")
    if pids != expected_pids or len(ids) != len(commands):
        raise AssertionError("unexpected command selection or later retry")
    print(f"PASS {thread} first {verdict}, {len(ids)} receipts, process IDs {', '.join(pids)}")


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("proposal", type=Path, help="original Writer task proposal for this incident")
    proposal = parser.parse_args().proposal
    replay("01a2bd2c-26f1-7df2-ace1-6bfc897ebd80", "DELIVERED",
           records.decode(proposal.read_bytes())["task"]["commands"], ["29037", "5279"])
    replay("01a2bd61-a6b8-7c21-a206-0a2d4d98c944", "PASS", [CLEANUP], ["88811"])
