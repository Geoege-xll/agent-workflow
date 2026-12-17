"""无路径 UUID 子会话的双视图终态必须属于同一轮和同一回复。"""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.delivery import writer_native_receipts as native


class CodexCompletedTurnTest(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(native, "_codex_sessions", return_value=home))
        self.project = home / "project"
        self.project.mkdir()
        self.owner, self.thread, self.turn = (str(uuid4()) for _ in range(3))
        self.path = home / "2026/12/17" / f"rollout-2026-12-17T15-00-00-{self.thread}.jsonl"
        self.path.parent.mkdir(parents=True)
        self.spawn = dict(parent_thread_id=self.owner, depth=1, agent_path=None)
        self.meta = dict(id=self.thread, cwd=str(self.project), agent_path=None,
                         source={"subagent": {"thread_spawn": self.spawn}})
        self.start = dict(type="task_started", turn_id=self.turn)
        self.mirror = dict(type="item_completed", thread_id=self.thread, turn_id=self.turn,
                           item=dict(type="AgentMessage", id="msg_1", content=[dict(type="Text", text="OK")]))
        self.message = dict(type="message", role="assistant", status="completed", id="msg_1",
                            content=[dict(type="output_text", text="OK")],
                            internal_chat_message_metadata_passthrough={"turn_id": self.turn})
        self.end = dict(type="task_complete", turn_id=self.turn, last_agent_message="OK")

    def read(self, *events, agent=None):
        rows = [dict(type="session_meta", payload=self.meta), dict(type="event_msg", payload=self.start)]
        rows.extend(dict(type="response_item" if e["type"] == "message" else "event_msg", payload=e)
                    for e in events)
        self.path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        return native.codex_completed_turn(self.path, self.owner, agent or self.thread, self.project)

    def test_uuid_requires_one_exact_completed_pair(self):
        a, b, c = self.mirror, self.message, self.end
        answer, proof = self.read(a, b, c)
        self.assertEqual(("OK", self.turn), (answer, proof["turn_id"]))
        for i, events in enumerate([
            (b, c), (a, c), (b, a, c), (a, a, b, c), (a, b, b, c), (a, b, c, a), (a, b, c, c),
            (a, b, c, self.start), (a, b, c, {"type": "turn_aborted"}), (a, {"type": "turn_aborted"}, b, c),
            ({**a, "thread_id": self.owner}, b, c), ({**a, "turn_id": "other"}, b, c),
            (a, {**b, "id": "other"}, c), (a, {**b, "status": "in_progress"}, c),
            (a, {**b, "internal_chat_message_metadata_passthrough": {"turn_id": "other"}}, c),
            (a, {**b, "phase": "commentary"}, c), (a, b, {**c, "turn_id": "other"}),
            (a, b, {**c, "last_agent_message": "other"}),
            (a, b, {**c, "error": {"codex_error_info": "usage_limit_exceeded"}}),
            (a, b, {**c, "error": {}}, c),
            ({**a, "item": {**a["item"], "content": [{"type": "Text", "text": "other"}]}}, b, c),
        ]):
            with self.subTest(case=i), self.assertRaises(native.NativeResultPending):
                self.read(*events)

    def test_named_child_still_requires_explicit_final_phase(self):
        path = self.spawn["agent_path"] = self.meta["agent_path"] = "/root/worker"
        with self.assertRaises(native.NativeResultPending):
            self.read(self.mirror, self.message, self.end, agent=path)
        text, _ = self.read({**self.message, "phase": "final_answer"}, self.end, agent=path)
        self.assertEqual("OK", text)
