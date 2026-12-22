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
