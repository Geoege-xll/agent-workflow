import json
from uuid import uuid4


def user_turn(home, project, pm, text):
    host, session = pm.split(":")
    if host == "codex":
        path = home / ".codex/sessions/2026/12/05" / f"rollout-2026-12-05T13-00-00-{session}.jsonl"
        rows = [] if path.exists() else [dict(type="session_meta", payload=dict(id=session, cwd=str(project)))]
        rows.extend([dict(type="event_msg", payload=dict(type="task_started", turn_id=str(uuid4()))),
                     dict(type="event_msg", payload=dict(type="user_message", message=text))])
    else:
        path = home / ".claude/projects/test" / f"{session}.jsonl"
        rows = [dict(type="user", uuid=str(uuid4()), sessionId=session, cwd=str(project), isSidechain=False,
                     message=dict(role="user", content=text))]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as log:
        for row in rows:
            print(json.dumps(row), file=log)


def pm_decision(proposal, quote="同意按本次提案实施", *, source="fixture-user"):
    """The PM cites a fixture instruction for this specific frozen scope."""
    return dict(source=source, quote=quote, scope=proposal["digest"],
                kind=proposal["decision_kind"], outcome="approve")


def compare_capture(root, data, events, *, cwd=None, terminal=None, approved_commands=None):
    """Compare the two actual readers in tests. Manual submission needs no parent log."""
    from lib.harness.qa import session_delivery
    from lib.hosts.native_tools import select_receipts

    commands = approved_commands or [r["command"] for r in data["runs"]]
    runs = session_delivery.ordered_runs(commands, data["runs"])
    captured = select_receipts(events, commands, cwd=cwd or str(root), terminal=terminal)
    for run, original in zip(runs, captured, strict=True):
        call_id, *chain = session_delivery._transcript(root, run, cwd)
        if (call_id, tuple(chain)) != (original.call_id, original.events):
            return frozenset()
    return frozenset(item.call_id for item in captured)
