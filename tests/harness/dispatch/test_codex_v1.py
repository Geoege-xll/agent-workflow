"""The UUID transport requires a complete native proof, including both message views."""

from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from lib.harness.dispatch import codex_v1, host_events
from lib.harness.task_graph.model import TaskGraphError


class CodexV1Test(unittest.TestCase):
    def setUp(self):
        ids = [str(uuid4()) for _ in range(4)]
        self.owner, self.thread, self.parent, self.turn = ids
        self.role = "xy-web"
        self.marker = "xyh_" + uuid4().hex
        self.options = dict(agent_type=self.role, model="deepseek-flash", reasoning_effort="low", fork_turns="none")
        fields = host_events._codex_launch_fields("trial-web", self.marker, self.options)
        self.args = fields["codex_v1_arguments"]
        self.answer = fields["startup_acknowledgment"]
        self.message = self.args["message"]
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name).resolve()
        self.path = self.root / "child.jsonl"

    def test_exact_call_activity_and_result(self):
        self.assertIs(self.args["fork_context"], False)
        self.assertNotIn("task_name", self.args)
        self.assertNotIn("fork_turns", self.args)
        self.assertEqual({}, codex_v1.arguments({"agent_type": self.role}, self.message))
        common = dict(call_id="call_test", internal_chat_message_metadata_passthrough={"turn_id": self.parent})
        call = dict(type="function_call", status="completed", name="spawn_agent", namespace="multi_agent_v1",
                    arguments=json.dumps(self.args), **common)
        activity = dict(type="CollabAgentToolCall", tool="spawn_agent", id="call_test", status="completed",
                        sender_thread_id=self.owner, receiver_thread_ids=[self.thread], model=self.args["model"],
                        reasoning_effort="low", prompt=self.message, receiver_agents=[
                            dict(thread_id=self.thread, agent_role=self.role, agent_nickname="Ada")])
        event = dict(type="item_completed", item=activity, thread_id=self.owner, turn_id=self.parent)
        output = dict(type="function_call_output", output=json.dumps(dict(agent_id=self.thread, nickname="Ada")), **common)
        rows = [dict(type="response_item", payload=call), dict(type="event_msg", payload=event),
                dict(type="response_item", payload=output)]

        class Parents:
            paths = ["parent"]

            def events(self, path, project, limit=2):
                return [(value, "sha") for n, row in enumerate(sample) if (value := project(n, row)) is not None]

        def verify():
            return codex_v1.creation(Parents(), "parent", self.owner, "call_test", self.marker, self.role, self.args, None)

        sample = rows
        self.assertEqual((self.thread, self.parent), verify()[:2])
        for key, value in (("fork_context", True), ("fork_context", 0), ("message", "wrong"), ("model", "other")):
            sample = deepcopy(rows)
            sample[0]["payload"]["arguments"] = json.dumps({**self.args, key: value})
            self.assertRaises(TaskGraphError, verify)
        for key, value in (("receiver_thread_ids", [self.owner]), ("sender_thread_id", self.thread),
                           ("reasoning_effort", "high"), ("prompt", "other"), ("status", "failed")):
            sample = deepcopy(rows)
            sample[1]["payload"]["item"][key] = value
            self.assertRaises(TaskGraphError, verify)
        sample = deepcopy(rows)
        sample[2]["payload"]["output"] = json.dumps(dict(agent_id=self.owner, nickname="Ada"))
        self.assertRaises(TaskGraphError, verify)
        for sample in (rows[::-1], rows * 2, rows + [dict(type="response_item", payload=dict(
                type="function_call", namespace="multi_agent_v1", name="send_input", arguments=self.thread))]):
            self.assertRaises(TaskGraphError, verify)

    def test_original_startup_only(self):
        def item(kind, **values):
            return dict(type="event_msg", payload=dict(type="item_completed", turn_id=self.turn,
                        thread_id=self.thread, item=dict(type=kind, **values)))

        spawn = dict(parent_thread_id=self.owner, depth=1, agent_role=self.role, agent_nickname="Ada", agent_path=None)
        rows = [
            dict(type="session_meta", payload=dict(id=self.thread, cwd=str(self.root),
                 parent_thread_id=self.owner, session_id=self.owner, multi_agent_version="v1",
                 thread_source="subagent", agent_role=self.role, agent_nickname="Ada",
                 source=dict(subagent=dict(thread_spawn=spawn)))),
            dict(type="event_msg", payload=dict(type="task_started", turn_id=self.turn,
                 turn_attribution=dict(turn_id=self.turn, parent_turn_id=self.parent))),
            dict(type="turn_context", payload=dict(turn_id=self.turn, model=self.args["model"], effort="low")),
            dict(type="response_item", payload=dict(type="message", role="user",
                 internal_chat_message_metadata_passthrough=dict(turn_id=self.turn, content_item_kinds=["user.text"]),
                 content=[dict(type="input_text", text=self.message)])),
            item("UserMessage", content=[dict(type="text", text=self.message, text_elements=[])]),
            item("AgentMessage", id="m", content=[dict(type="Text", text=self.answer)]),
            dict(type="response_item", payload=dict(type="message", role="assistant", status="completed", id="m",
                 internal_chat_message_metadata_passthrough=dict(turn_id=self.turn),
                 content=[dict(type="output_text", text=self.answer)])),
            dict(type="event_msg", payload=dict(type="task_complete", turn_id=self.turn, last_agent_message=self.answer)),
        ]

        def verify(sample, replay=False):
            self.path.write_text("".join(json.dumps(row) + "\n" for row in sample))
            self.path.chmod(0o600)
            return codex_v1.startup(self.path, self.root, self.owner, self.thread, self.parent, self.args,
                                    self.answer, host_events._native_events, replay, "Ada")

        self.assertEqual(self.thread, verify(rows)["thread_id"])
        self.assertEqual(verify(rows), verify(rows + rows[1:], True))
        for n, key, value in [(0, "agent_role", "other"), (0, "agent_nickname", "other"),
                              (0, "parent_thread_id", self.thread), (0, "session_id", self.thread),
                              (0, "multi_agent_version", "v2"), (0, "cwd", "/wrong"), (1, "turn_attribution", {}), (2, "effort", "high"),
                              (3, "content", []), (4, "thread_id", self.owner), (5, "turn_id", self.parent),
                              (6, "id", "other"), (6, "phase", "commentary"), (7, "last_agent_message", "wrong"),
                              (7, "error", {"codex_error_info": "usage_limit_exceeded"}), (7, "error", {})]:
            sample = deepcopy(rows)
            sample[n]["payload"][key] = value
            self.assertRaises(TaskGraphError, verify, sample)
        for extra in (item("ToolCall"), rows[3], rows[5], dict(type="event_msg", payload=dict(type="turn_aborted")),
                      dict(type="response_item", payload=dict(type="function_call"))):
            self.assertRaises(TaskGraphError, verify, rows[:5] + [extra] + rows[5:])
