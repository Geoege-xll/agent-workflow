"""隔离宿主日志的脱敏夹具，仅验证计量，不证明宿主真实派发。"""

import json
import tempfile
import unittest
from pathlib import Path

from scripts.verify_native_reuse import TASKS, measure, workload


class ReuseMetricsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / "exit.json").write_text('{"exit":0}')

    def read(self, rows, host="claude"):
        (self.root / "real.log").write_text("".join(json.dumps(row) + "\n" for row in rows))
        return measure(self.root, host, reuse=True)

    def claude(self):
        rows = []
        for (name, expr), prompt in zip(TASKS, workload(), strict=True):
            first = name.endswith("1")
            args = {"prompt": prompt} if first else {"to": name[0], "message": prompt}
            call = dict(type="tool_use", name="Agent" if first else "SendMessage", id=name, input=args)
            rows.append(dict(session_id="pm", type="assistant", message={"content": [call]}))
            rows.append(dict(session_id="pm", type="system", subtype="task_notification", tool_use_id=name,
                             status="completed", task_id=name[0], usage={"total_tokens": 11},
                             summary=f"{name}={sum(map(int, expr.split('+')))}"))
        rows.append(dict(type="result", session_id="pm", uuid="result",
                         usage=dict(input_tokens=5, output_tokens=3, cache_read_input_tokens=7,
                                    cache_creation_input_tokens=0)))
        return rows

    def test_duplicate_notifications_and_missing_usage(self):
        rows = self.claude()
        parent = self.root / "profile/projects/synthetic"
        children = parent / "pm/subagents"
        children.mkdir(parents=True)
        for agent in (None, "B", "W", "Q"):
            path = children / f"agent-{agent}.jsonl" if agent else parent / "pm.jsonl"
            # 每个子代理三次响应，每次两个内容块，通知用量与实际累计特意不同。
            answers = [x["summary"] for x in rows if x.get("task_id") == agent and "summary" in x]
            messages = [dict(type="assistant", agentId=agent, sessionId="pm", isSidechain=bool(agent),
                             message=dict(id=str(index), usage=rows[-1]["usage"], stop_reason="end_turn",
                                          content=[dict(type="text", text=answer)]))
                        for index, answer in enumerate(answers or ["done"])]
            path.write_text("".join(json.dumps(x) + "\n" for x in messages for _ in range(2)))
        result = self.read(rows + rows)
        self.assertEqual((3, 6, 150), (result["instances"], result["followups"], result["total_tokens"]))
        self.assertEqual(99, result["notification_tokens"])
        rows[-1]["usage"]["output_tokens"] += 1
        with self.assertRaises(ValueError):
            self.read(rows)
        rows[-1]["usage"]["output_tokens"] -= 1
        child = children / "agent-B.jsonl"
        full = child.read_text()
        child.write_text("".join(full.splitlines(keepends=True)[:2]))
        self.assertIsNone(self.read(rows)["total_tokens"])
        child.write_text(full)
        (children / "agent-W.jsonl").unlink()
        self.assertIsNone(self.read(rows)["total_tokens"])

    def test_no_credit_for_unrelated_or_incomplete_work(self):
        for field, value in (("task_id", "W"), ("summary", "B1=41"), ("status", "failed")):
            with self.subTest(field=field):
                rows = self.claude()
                rows[7][field] = value
                with self.assertRaises(ValueError):
                    self.read(rows)
        rows = self.claude()
        rows[0]["message"]["content"][0]["input"]["prompt"] = "Reply READY"
        with self.assertRaises(ValueError):
            self.read(rows)

    def test_codex_wait_and_cumulative_thread_usage(self):
        rows = [dict(type="thread.started", thread_id="pm")]
        sessions = self.root / "profile/sessions/2026/01/01"
        sessions.mkdir(parents=True)
        for agent in ("pm", "B", "W", "Q"):
            meta = dict(id=agent, source={"subagent": {"thread_spawn": {"parent_thread_id": "pm"}}})
            events = [dict(type="session_meta", payload=meta)]
            answers = [f"{name}={sum(map(int, expr.split('+')))}"
                       for name, expr in TASKS if name.startswith(agent)]
            for count, answer in enumerate(answers or ["done"], 1):
                events.append(dict(type="event_msg", payload=dict(type="task_started", turn_id=str(count))))
                events.append(dict(type="event_msg", payload=dict(type="token_count",
                                   info={"total_token_usage": {"total_tokens": count}})))
                events.append(dict(type="event_msg", payload=dict(type="task_complete", turn_id=str(count),
                                                                    last_agent_message=answer)))
            (sessions / f"rollout-{agent}.jsonl").write_text("".join(json.dumps(x) + "\n" for x in events))
        for (name, expr), prompt in zip(TASKS, workload(), strict=True):
            common = dict(type="collab_tool_call", sender_thread_id="pm", status="completed",
                          receiver_thread_ids=[name[0]])
            send = dict(common, id=name, tool="spawn_agent" if name.endswith("1") else "send_input",
                        prompt=prompt, agents_states={name[0]: dict(status="completed", message="READY")})
            response = dict(status="completed", message=f"{name}={sum(map(int, expr.split('+')))}")
            wait = dict(common, id="wait-" + name, tool="wait", agents_states={name[0]: response})
            rows.extend(dict(type="item.completed", item=item) for item in (send, wait))
        rows.append(dict(type="turn.completed", usage=dict(input_tokens=1, output_tokens=0)))
        self.assertEqual(10, self.read(rows, "codex")["total_tokens"])
        child = sessions / "rollout-B.jsonl"
        lines = child.read_text().splitlines(keepends=True)
        del lines[-2]
        child.write_text("".join(lines))
        self.assertIsNone(self.read(rows, "codex")["total_tokens"])
        with self.assertRaises(ValueError):
            self.read(rows[:-2], "codex")
