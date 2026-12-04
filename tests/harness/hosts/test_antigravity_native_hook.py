"""Exercise official placeholder resolution against the registered AGY pool."""

import copy
import json
import os
from pathlib import Path
import tempfile
from time import monotonic
import unittest
from unittest import mock

from lib.delivery.worktree_cli import create, git, head
from lib.harness.dispatch import task_pool
from lib.harness.task_graph import records, standards
from lib.harness.task_graph.cli import publish_task_update
from lib.harness.task_graph.model import TaskGraphError
from lib.harness.task_graph.records import digest
from lib.hosts import antigravity_dispatch, antigravity_native_hook, antigravity_progress
from lib.hosts.antigravity_dispatch import AntigravityDispatch
from lib.hosts.antigravity_pool import complete_writer, handoff
from lib.hosts.dispatch_contract import AGY_NATIVE_HANDOFF_PROMPT
from tests.harness.dispatch.test_task_pool import HISTORICAL_ENGINEERING_SHA, freeze_engineering_source
from tests.harness.hosts.test_antigravity_progress import reply, step, system
from tests.harness.task_graph.test_task_graph_records import graph


class AntigravityNativeHookTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = self.base / "project"
        (self.root / "src").mkdir(parents=True)
        pool = self.base / "pool"
        pool.mkdir(mode=0o700)
        self.enterContext(mock.patch.dict(os.environ, {task_pool.STATE_HOME_ENV: str(pool)}))
        self.parent = "10000000-0000-4000-8000-000000000001"
        self.child = "20000000-0000-4000-8000-000000000002"
        self.pm = "antigravity:" + self.parent
        self.brain = self.base / "app"
        for module in (antigravity_dispatch, antigravity_native_hook):
            self.enterContext(mock.patch.object(module, "_brain_roots", return_value=(self.brain, self.base / "cli")))
        self.transcript = str(self.brain / self.parent / antigravity_dispatch._LOG)

    def claim(self, request="req-api", task_id="api", pm=None, *, inputs=(), execution=None, integration=None):
        source = graph()
        task = source["tasks"][0]
        task.update(id=task_id, request_id=request, agent_alias=task_id, owned_paths=["src/" + task_id], semantic_locks=[])
        task["input_contracts"].extend(inputs)
        if execution is not None:
            task["execution_workspace"] = execution
            source["worktree_integrations"] = {request: integration}
        (self.root / task["owned_paths"][0]).touch()
        for document in task["controlled_document_access"]["documents"]:
            document["applies_to"] = task["owned_paths"]
        source.update(request_id=request, capacity=4, active_paths=[], active_semantic_locks=[])
        original = self.root / (task_id + ".json")
        body = json.dumps(source).encode()
        original.write_bytes(body)
        target = {"record": str(original), "request_id": request, "task_id": task_id}
        pm = pm or self.pm
        policy = AntigravityDispatch(pm)
        task_pool.register(self.root, pm, str(original), digest(body), None, dispatch_target=target, policy=policy)
        capacity = {"configured_subagents": 4, "configured_writers": 4, "host_available_subagents": 4}
        return task_pool.operate(self.root, pm, "claim", capacity, target=target, expected=digest(body), policy=policy)

    def event(self, *, args=None, **fields):
        event = {"hookEventName": "PreToolUse", "conversationId": self.parent, "cwd": str(self.root),
                 "workspacePaths": [str(self.root)], "transcriptPath": self.transcript,
                 "toolCall": {"name": "invoke_subagent", "args": {
                     "Prompt": AGY_NATIVE_HANDOFF_PROMPT, "Role": "Writer", "TypeName": "xy-backend", **(args or {}),
                 }}}
        return {**event, **fields}

    def write_trace(self, conversation, *steps):
        path = self.brain / conversation / antigravity_dispatch._FULL_LOG
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in steps), encoding="utf-8")
        return path

    def native_message(self, index, sender, body):
        return system(index, f"[Message] timestamp=2026-12-02T02:03:36Z sender={sender} "
                      f"priority=MESSAGE_PRIORITY_HIGH content={body}")

    def native_creation(self, workspace=None):
        event = self.event(args={"Workspace": str(workspace)} if workspace is not None else None)
        prompt = antigravity_native_hook.handle(event)["overwrite"]["Prompt"]
        child_trace = self.write_trace(self.child, self.native_message(0, self.parent, prompt))
        timestamp = "Created At: 2026-12-02T10:03:35+08:00\nCompleted At: 2026-12-02T10:03:36+08:00\n"
        creation = (timestamp + "A pre-tool hook changed the arguments of this tool call before it ran. "
                    "Changed: Prompt.\n\nCreated the following subagent:\n" + json.dumps({
                        "conversationId": self.child, "workspaceUris": [(workspace or self.root).as_uri()],
                        "logAbsoluteUri": child_trace.with_name("transcript.jsonl").as_uri(),
                    }) + antigravity_dispatch._RECEIPT_FOOTER)
        create_steps = (reply(0, tool_calls=[event["toolCall"]]), step(1, "MODEL", "GENERIC", creation))
        self.write_trace(self.parent, *create_steps)
        return child_trace, create_steps

    def historical_claim(self):
        old = self.claim("req-old", "old")
        child_trace, _ = self.native_creation()
        reference = {"agent_id": self.child, "host": "antigravity"}
        task_pool.bind_registered_claim(self.root, self.pm, old["target"], reference, policy=AntigravityDispatch(self.pm))
        old_tool = self.event(conversationId=self.child, transcriptPath=str(child_trace),
                              toolCall={"name": "read_file", "args": {"Path": str(self.root / "src/old")}})
        old_close = self.event(toolCall={"name": "manage_subagents", "args": {
            "Action": "kill", "ConversationIds": [self.child],
        }})
        original = Path(old["target"]["record"])
        frozen = json.loads(original.read_bytes())
        freeze_engineering_source(frozen, HISTORICAL_ENGINEERING_SHA)
        original.write_text(json.dumps(frozen), encoding="utf-8")
        self.child = "30000000-0000-4000-8000-000000000003"
        return original, old_tool, old_close

    def test_current_dispatch_binding_tools_and_close_in_a_verified_mixed_pool(self):
        original, old_tool, old_close = self.historical_claim()
        preserved = original.read_bytes()
        claim = self.claim()
        view = task_pool.view(self.root, self.pm, path=None, query=None, capacity={
            "configured_subagents": 4, "configured_writers": 4, "host_available_subagents": 4,
        })
        self.assertEqual([], view["errors"])
        self.assertEqual(2, view["admission"]["active_writers"])
        self.assertIn("overwrite", antigravity_native_hook.handle(self.event()))
        child_trace, _ = self.native_creation()
        startup = child_trace.read_bytes()
        child_trace.unlink()
        child_tool = self.event(conversationId=self.child, transcriptPath=str(child_trace),
                                toolCall={"name": "read_file", "args": {"Path": str(self.root / "src/api")}})
        close = self.event(toolCall={"name": "manage_subagents", "args": {
            "Action": "kill", "ConversationIds": [self.child],
        }})
        self.assertIn("durable task binding", antigravity_native_hook.handle(child_tool)["reason"])
        self.assertIn("Durably settle", antigravity_native_hook.handle(close)["reason"])
        child_trace.write_bytes(startup)
        reference = {"agent_id": self.child, "host": "antigravity"}
        task_pool.bind_registered_claim(self.root, self.pm, claim["target"], reference, policy=AntigravityDispatch(self.pm))
        self.assertEqual({"decision": "allow"}, antigravity_native_hook.handle(child_tool))
        self.assertIn("Durably settle", antigravity_native_hook.handle(close)["reason"])
        self.assertEqual("deny", antigravity_native_hook.handle(old_tool)["decision"])
        self.assertEqual("deny", antigravity_native_hook.handle(old_close)["decision"])
        self.assertEqual(preserved, original.read_bytes())

    def test_historical_active_binding_blocks_targeted_close_without_child_startup(self):
        original, old_tool, old_close = self.historical_claim()
        preserved = original.read_bytes()
        child = old_tool["conversationId"]
        row, = task_pool.view(self.root, self.pm, path=None, query=None, capacity=None)["tasks"]
        self.assertEqual((True, {"host": "antigravity", "agent_id": child}), (row["active"], row["agent_ref"]))
        self.assertEqual({"xy-backend"}, antigravity_dispatch.overwritten_creation_selectors(
            self.brain / self.parent, child, self.root))
        child_trace = Path(old_tool["transcriptPath"])
        self.assertIn("Durably settle", antigravity_native_hook.handle(old_close)["reason"])
        child_trace.unlink()
        response = antigravity_native_hook.handle(old_close)
        self.assertEqual("deny", response["decision"])
        self.assertIn("Durably settle", response["reason"])
        ordinary_close = self.event(toolCall={"name": "manage_subagents", "args": {
            "Action": "kill", "ConversationIds": [self.child],
        }})
        self.assertEqual({"decision": "allow"}, antigravity_native_hook.handle(ordinary_close))
        kill_all = self.event(toolCall={"name": "manage_subagents", "args": {"Action": "kill_all"}})
        self.assertEqual("deny", antigravity_native_hook.handle(kill_all)["decision"])
        self.assertEqual(preserved, original.read_bytes())

    def test_foreign_startup_requires_an_exact_local_claim_to_block_close(self):
        foreign_parent = "40000000-0000-4000-8000-000000000004"
        for pm in (self.pm, "antigravity:" + foreign_parent):
            view = task_pool.view(self.root, pm, path=None, query=None, capacity=None)
            self.assertEqual((0, []), (view["registered_records"], view["errors"]))
        close = self.event(toolCall={"name": "manage_subagents", "args": {
            "Action": "kill", "ConversationIds": [self.child],
        }})
        self.write_trace(self.child, self.native_message(0, foreign_parent, "Ordinary startup"))
        self.assertEqual({"decision": "allow"}, antigravity_native_hook.handle(close))
        absent_pack = self.root / "absent-pack.json"
        self.assertFalse(absent_pack.exists())
        unrelated_prompt = antigravity_dispatch._reference_prompt(
            antigravity_dispatch._MARKER + "a" * 64, absent_pack, "b" * 64)
        self.write_trace(self.child, self.native_message(0, foreign_parent, unrelated_prompt))
        self.assertEqual({"decision": "allow"}, antigravity_native_hook.handle(close))

        claim = self.claim()
        self.assertEqual({"decision": "allow"}, antigravity_native_hook.handle(close))
        local_prompt = handoff(self.root, self.pm, claim)["prompt"]
        self.write_trace(self.child, self.native_message(0, foreign_parent, local_prompt))
        self.assertIn("Durably settle", antigravity_native_hook.handle(close)["reason"])

    def test_historical_unbound_creation_blocks_only_the_matching_targeted_close(self):
        claim = self.claim("req-old", "old")
        original = Path(claim["target"]["record"])
        child_trace, parent_steps = self.native_creation()
        startup = child_trace.read_bytes()
        child_trace.unlink()
        close = self.event(toolCall={"name": "manage_subagents", "args": {
            "Action": "kill", "ConversationIds": [self.child],
        }})
        self.assertIn("Durably settle", antigravity_native_hook.handle(close)["reason"])

        historical = records.decode(original.read_bytes())
        freeze_engineering_source(historical, HISTORICAL_ENGINEERING_SHA)
        preserved = json.dumps(historical).encode()
        original.write_bytes(preserved)
        view = task_pool.view(self.root, self.pm, path=None, query=None, capacity=None)
        self.assertEqual([], view["errors"])
        row, = view["tasks"]
        self.assertEqual(("RUNNING", True), (row["state"], row["active"]))
        self.assertNotIn("agent_ref", row)
        self.assertEqual({"xy-backend"}, antigravity_dispatch.overwritten_creation_selectors(
            self.brain / self.parent, self.child, self.root))
        self.assertEqual("deny", antigravity_native_hook.handle(close)["decision"])
        child_trace.write_bytes(startup)
        self.assertEqual("deny", antigravity_native_hook.handle(close)["decision"])
        child_trace.unlink()

        ordinary_id = "30000000-0000-4000-8000-000000000003"
        self.assertEqual({"decision": "allow"}, antigravity_native_hook.handle(self.event(toolCall={
            "name": "manage_subagents", "args": {"Action": "kill", "ConversationIds": [ordinary_id]},
        })))
        foreign_parent = "40000000-0000-4000-8000-000000000004"
        foreign_log = self.write_trace(foreign_parent, *parent_steps)
        self.write_trace(self.parent)
        self.assertEqual({"decision": "allow"}, antigravity_native_hook.handle(close))
        self.assertEqual({"decision": "allow"}, antigravity_native_hook.handle({
            **close, "conversationId": foreign_parent, "transcriptPath": str(foreign_log),
        }))

        mismatched = copy.deepcopy(parent_steps)
        mismatched[1]["content"] = mismatched[1]["content"].replace(self.root.as_uri(), self.base.as_uri(), 1)
        self.write_trace(self.parent, *mismatched)
        self.assertEqual({"decision": "allow"}, antigravity_native_hook.handle(close))
        wrong_role = copy.deepcopy(parent_steps)
        wrong_role[0]["tool_calls"][0]["args"]["TypeName"] = "xy-qa"
        self.write_trace(self.parent, *wrong_role)
        self.assertEqual({"decision": "allow"}, antigravity_native_hook.handle(close))
        self.write_trace(self.parent, *parent_steps)
        self.assertIn("Durably settle", antigravity_native_hook.handle(close)["reason"])
        self.assertEqual(preserved, original.read_bytes())

    def test_historical_unbound_creation_after_formal_stop_does_not_block_targeted_close(self):
        claim = self.claim("req-old", "old")
        target = claim["target"]
        child_trace, parent_steps = self.native_creation()
        startup = child_trace.read_bytes()
        _, prompt = antigravity_dispatch.first_native_message(child_trace.parents[2])
        child_id = self.child
        original = Path(target["record"])
        body = records.read_record(original)
        publish_task_update(original, self.root, records.decode(body), body, records.digest(body), {
            "tasks": {target["task_id"]: {"withdraw": {"reason": "fixture explicit stop"}}},
        })
        close = self.event(toolCall={"name": "manage_subagents", "args": {
            "Action": "kill", "ConversationIds": [child_id],
        }})
        self.write_trace(self.parent)
        self.assertEqual({"decision": "allow"}, antigravity_native_hook.handle(close))
        self.write_trace(self.parent, *parent_steps)

        historical = records.decode(original.read_bytes())
        freeze_engineering_source(historical, HISTORICAL_ENGINEERING_SHA)
        preserved = json.dumps(historical).encode()
        original.write_bytes(preserved)
        child_trace.unlink()
        row, = task_pool.view(self.root, self.pm, path=None, query=None, capacity=None)["tasks"]
        self.assertEqual(("STOP_REQUESTED", True), (row["state"], row["active"]))
        self.assertNotIn("agent_ref", row)
        self.assertEqual({"decision": "allow"}, antigravity_native_hook.handle(close))
        child_trace.write_bytes(startup)
        self.assertEqual({"decision": "allow"}, antigravity_native_hook.handle(close))

        foreign_parent = "40000000-0000-4000-8000-000000000004"
        other_child = "30000000-0000-4000-8000-000000000003"
        marker, _, body = prompt.partition("\n")
        mismatches = (
            ("stale claim", self.parent, antigravity_dispatch._MARKER + "a" * 64 + "\n" + body),
            ("wrong parent", foreign_parent, prompt),
            ("changed reference", self.parent, marker + "\n" + body.replace("SHA-256: ", "SHA-256: a", 1)),
        )
        for label, sender, text in mismatches:
            with self.subTest(label=label):
                self.write_trace(child_id, self.native_message(0, sender, text))
                self.assertIn("Durably settle", antigravity_native_hook.handle(close)["reason"])
        child_trace.write_bytes(startup)

        wrong_workspace = copy.deepcopy(parent_steps)
        wrong_workspace[1]["content"] = wrong_workspace[1]["content"].replace(self.root.as_uri(), self.base.as_uri(), 1)
        wrong_selector = copy.deepcopy(parent_steps)
        wrong_selector[0]["tool_calls"][0]["args"]["TypeName"] = "xy-qa"
        for trace in (wrong_workspace, wrong_selector):
            self.write_trace(self.parent, *trace)
            self.assertIn("Durably settle", antigravity_native_hook.handle(close)["reason"])
        self.write_trace(self.parent, *parent_steps)

        self.write_trace(other_child, self.native_message(0, self.parent, prompt))
        wrong_child = self.event(toolCall={"name": "manage_subagents", "args": {
            "Action": "kill", "ConversationIds": [other_child],
        }})
        self.assertIn("Durably settle", antigravity_native_hook.handle(wrong_child)["reason"])

        unknown = records.decode(preserved)
        freeze_engineering_source(unknown, "b" * 64)
        original.write_bytes(json.dumps(unknown).encode())
        self.assertIn("unrecognized historical builtin standards source", antigravity_native_hook.handle(close)["reason"])
        original.write_bytes(preserved)
        with mock.patch.object(standards, "read_file", return_value=b"changed historical source"):
            self.assertIn("historical builtin standards source SHA-256 mismatch", antigravity_native_hook.handle(close)["reason"])

        self.claim("req-live", "live")
        self.child = other_child
        _, live_steps = self.native_creation()
        self.write_trace(self.parent, *parent_steps, *(dict(step, step_index=step["step_index"] + 2) for step in live_steps))
        self.assertEqual({"decision": "allow"}, antigravity_native_hook.handle(close))
        multi = self.event(toolCall={"name": "manage_subagents", "args": {
            "Action": "kill", "ConversationIds": [child_id, other_child],
        }})
        self.assertIn("Durably settle", antigravity_native_hook.handle(multi)["reason"])
        self.assertEqual(preserved, original.read_bytes())

    def test_targeted_close_blocks_a_binding_completed_during_the_native_read(self):
        claim = self.claim()
        child_trace, _ = self.native_creation()
        startup = child_trace.read_bytes()
        child_trace.unlink()
        close = self.event(toolCall={"name": "manage_subagents", "args": {
            "Action": "kill", "ConversationIds": [self.child],
        }})
        registered = task_pool.registered_tasks

        def after_binding(*args, **kwargs):
            child_trace.write_bytes(startup)
            reference = {"agent_id": self.child, "host": "antigravity"}
            _, bound = task_pool.bind_registered_claim(self.root, self.pm, claim["target"], reference,
                                                       policy=AntigravityDispatch(self.pm))
            self.assertEqual("bound", bound["status"])
            return registered(*args, **kwargs)

        with mock.patch.object(task_pool, "registered_tasks", side_effect=after_binding):
            self.assertIn("Durably settle", antigravity_native_hook.handle(close)["reason"])

    def test_unknown_and_tampered_history_blocks_managed_calls_in_a_mixed_pool(self):
        original, _, old_close = self.historical_claim()
        frozen = original.read_bytes()
        claim = self.claim()
        child_trace, _ = self.native_creation()
        startup = child_trace.read_bytes()
        child_tool = self.event(conversationId=self.child, transcriptPath=str(child_trace),
                                toolCall={"name": "read_file", "args": {"Path": str(self.root / "src/api")}})
        unknown = json.loads(frozen)
        freeze_engineering_source(unknown, "a" * 64)
        original.write_text(json.dumps(unknown), encoding="utf-8")
        for event in (self.event(), child_tool, old_close):
            result = antigravity_native_hook.handle(event)
            self.assertEqual("deny", result["decision"])
            self.assertNotIn("overwrite", result)
            self.assertIn("unrecognized historical builtin standards source", result["reason"])
        original.write_bytes(frozen)
        reference = {"agent_id": self.child, "host": "antigravity"}
        task_pool.bind_registered_claim(self.root, self.pm, claim["target"], reference, policy=AntigravityDispatch(self.pm))
        child_trace.unlink()
        with mock.patch.object(standards, "read_file", return_value=b"changed historical source"):
            result = antigravity_native_hook.handle(child_tool)
            self.assertEqual("deny", result["decision"])
            self.assertIn("historical builtin standards source SHA-256 mismatch", result["reason"])
        child_trace.write_bytes(startup)
        self.assertEqual({"decision": "allow"}, antigravity_native_hook.handle(child_tool))
        self.assertEqual(frozen, original.read_bytes())

    def test_replaces_only_prompt_using_the_actual_original_receipt(self):
        receipt = self.claim()
        expected = handoff(self.root, self.pm, receipt)
        self.assertEqual(AGY_NATIVE_HANDOFF_PROMPT, expected["native_prompt"])
        for transcript in (self.transcript, str(Path(self.transcript).with_name("transcript_full.jsonl"))):
            with self.subTest(transcript=transcript):
                event = self.event(transcriptPath=transcript)
                self.assertEqual({"decision": "allow", "overwrite": {"Prompt": expected["prompt"]}},
                                 antigravity_native_hook.handle(event))
                self.assertEqual(AGY_NATIVE_HANDOFF_PROMPT, event["toolCall"]["args"]["Prompt"])
        generic = antigravity_native_hook.handle(self.event(args={"TypeName": "research"}))
        self.assertTrue(generic["overwrite"]["Prompt"].startswith(expected["prompt"] + "\n\n---\n"))

    def test_unrelated_creation_does_not_query_the_workflow_pool(self):
        with mock.patch.object(task_pool, "registered_tasks") as read:
            for event in (self.event(args={"Prompt": "Review a local file."}), self.event(hookEventName="PostToolUse")):
                self.assertEqual({"decision": "allow"}, antigravity_native_hook.handle(event))
            read.assert_not_called()

    def test_no_claim_and_claim_from_another_parent_are_not_eligible(self):
        self.assertEqual("deny", antigravity_native_hook.handle(self.event())["decision"])
        self.claim(pm="antigravity:20000000-0000-4000-8000-000000000002")
        self.assertEqual("deny", antigravity_native_hook.handle(self.event())["decision"])

    def test_wrong_role_workspace_and_unsupported_batch_do_not_get_a_prompt(self):
        self.claim()
        full_transcript = Path(self.transcript).with_name("transcript_full.jsonl")
        other_parent = self.brain / "20000000-0000-4000-8000-000000000002"
        events = (
            self.event(args={"TypeName": "xy-qa"}),
            self.event(args={"Workspace": str(self.base)}),
            self.event(workspacePaths=[str(self.base)]),
            self.event(transcriptPath=str(self.base / "imitation.jsonl")),
            self.event(transcriptPath=str(other_parent / ".system_generated/logs" / full_transcript.name)),
            self.event(transcriptPath=str(full_transcript.parent / ".." / "logs" / full_transcript.name)),
            self.event(transcriptPath={"unexpected": self.transcript}),
            self.event(toolCall={"name": "invoke_subagent", "args": {"Subagents": [{"Prompt": AGY_NATIVE_HANDOFF_PROMPT}]}}),
        )
        for event in events:
            with self.subTest(event=event):
                result = antigravity_native_hook.handle(event)
                self.assertEqual("deny", result["decision"])
                self.assertNotIn("overwrite", result)

    def test_multiple_unbound_claims_cannot_select_an_arbitrary_task(self):
        self.claim()
        self.claim("req-db", "db")
        result = antigravity_native_hook.handle(self.event())
        self.assertEqual("deny", result["decision"])
        self.assertIn("exactly one", result["reason"])

    def test_worker_tools_open_only_after_the_exact_native_binding(self):
        claim = self.claim()
        child_trace, _ = self.native_creation()
        target = claim["target"]
        original = Path(target["record"])
        before = original.read_bytes()
        for name in ("read_file", "edit_file", "run_command", "call_mcp_tool"):
            event = self.event(conversationId=self.child, transcriptPath=str(child_trace),
                               toolCall={"name": name, "args": {"content": "private tool input"}})
            response = antigravity_native_hook.handle(event)
            self.assertEqual("deny", response["decision"])
            self.assertIn("durable task binding", response["reason"])
            self.assertNotIn("private tool input", repr(response))
        self.assertEqual(before, original.read_bytes())
        reference = {"agent_id": self.child, "host": "antigravity"}
        task_pool.bind_registered_claim(self.root, self.pm, target, reference, policy=AntigravityDispatch(self.pm))
        self.assertEqual({"decision": "allow"}, antigravity_native_hook.handle(event))
        self.assertEqual("deny", antigravity_native_hook.handle({**event, "workspacePaths": [str(self.base)]})["decision"])
        ordinary = self.event(toolCall={"name": "run_command", "args": {"CommandLine": "git status"}})
        self.assertEqual({"decision": "allow"}, antigravity_native_hook.handle(ordinary))

    def test_native_creation_receipt_guards_tools_before_the_child_startup_is_published(self):
        claim = self.claim()
        child_trace, parent_steps = self.native_creation()
        startup = child_trace.read_bytes()
        target = claim["target"]
        original = Path(target["record"])
        before = original.read_bytes()
        reference = {"agent_id": self.child, "host": "antigravity"}
        event = self.event(conversationId=self.child, transcriptPath=str(child_trace),
                           toolCall={"name": "read_file", "args": {"Path": str(self.root / "src/api")}})
        child_trace.unlink()
        self.assertEqual("deny", antigravity_native_hook.handle(event)["decision"])
        close = self.event(toolCall={"name": "manage_subagents", "args": {
            "Action": "kill", "ConversationIds": [self.child],
        }})
        self.assertIn("Durably settle", antigravity_native_hook.handle(close)["reason"])
        child_trace.write_bytes(startup[:-1])
        self.assertEqual("deny", antigravity_native_hook.handle(event)["decision"])
        with self.assertRaisesRegex(TaskGraphError, "no matching native invoke_subagent receipt"):
            task_pool.bind_registered_claim(self.root, self.pm, target, reference, policy=AntigravityDispatch(self.pm))
        self.assertEqual(before, original.read_bytes())

        other = "30000000-0000-4000-8000-000000000003"
        ordinary = self.event(conversationId=other, transcriptPath=str(self.brain / other / antigravity_dispatch._LOG),
                              toolCall=event["toolCall"])
        self.assertEqual({"decision": "allow"}, antigravity_native_hook.handle(ordinary))

        conflicting = copy.deepcopy(parent_steps)
        conflicting[0]["tool_calls"][0]["args"]["TypeName"] = "xy-qa"
        self.write_trace(self.parent, *conflicting)
        self.assertIn("conflicts with the registered", antigravity_native_hook.handle(event)["reason"])
        child_trace.write_bytes(startup)
        with self.assertRaisesRegex(TaskGraphError, "no matching native invoke_subagent receipt"):
            task_pool.bind_registered_claim(self.root, self.pm, target, reference, policy=AntigravityDispatch(self.pm))

        child_trace.unlink()
        self.write_trace(self.parent, *parent_steps, *parent_steps)
        self.assertEqual("deny", antigravity_native_hook.handle(event)["decision"])
        self.assertEqual(before, original.read_bytes())
        child_trace.write_bytes(startup)
        self.assertEqual("deny", antigravity_native_hook.handle(event)["decision"])
        _, bound = task_pool.bind_registered_claim(self.root, self.pm, target, reference,
                                                   policy=AntigravityDispatch(self.pm))
        self.assertEqual(("bound", reference), (bound["status"], bound["agent_ref"]))
        self.assertEqual({"decision": "allow"}, antigravity_native_hook.handle(event))

    def test_delayed_start_resolves_the_registered_project_from_the_execution_worktree(self):
        git(self.root, "init", "-b", "main")
        git(self.root, "-c", "user.name=Workflow Fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "--allow-empty", "-m", "fixture baseline")
        baseline = head(self.root)
        workspace = self.base / "writer"
        create(self.root, workspace, baseline)
        integration = self.base / "integration"
        create(self.root, integration, baseline)
        claim = self.claim(execution={"root": str(workspace), "base_revision": baseline, "head_revision": None},
                           integration={"root": str(integration), "target_branch": "main", "target_base": baseline,
                                        "head_revision": None, "verification": []})
        child_trace, _ = self.native_creation(workspace)
        startup = child_trace.read_bytes()
        child_trace.unlink()
        event = self.event(conversationId=self.child, transcriptPath=str(child_trace),
                           cwd=str(workspace), workspacePaths=[str(workspace)],
                           toolCall={"name": "run_command", "args": {"CommandLine": "git status"}})
        self.assertIn("durable task binding", antigravity_native_hook.handle(event)["reason"])
        child_trace.write_bytes(startup)
        reference = {"agent_id": self.child, "host": "antigravity"}
        task_pool.bind_registered_claim(self.root, self.pm, claim["target"], reference, policy=AntigravityDispatch(self.pm))
        self.assertEqual({"decision": "allow"}, antigravity_native_hook.handle(event))

    def test_worktree_discovery_timeout_preserves_known_managed_tool_denial(self):
        git(self.root, "init", "-b", "main")
        git(self.root, "-c", "user.name=Workflow Fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "--allow-empty", "-m", "fixture baseline")
        workspace = self.base / "writer"
        create(self.root, workspace, head(self.root))
        attempts = self.base / "git-attempts"
        fake_git = self.base / "git"
        fake_git.write_text('#!/bin/sh\nprintf "%s\\n" "worktree lookup" >> "$AWF_TEST_AGY_GIT_ATTEMPTS"\n'
                            'exec /bin/sleep 8\n', encoding="utf-8")
        fake_git.chmod(0o700)
        event = self.event(conversationId=self.child, transcriptPath=str(self.brain / self.child / antigravity_dispatch._LOG),
                           cwd=str(workspace), workspacePaths=[str(workspace)],
                           toolCall={"name": "read_file", "args": {"Path": str(workspace / "src/api")}})
        # 官方回调没有父身份。Git 无法确认归属的普通子会话仍走宿主权限，已识别的受管提示直接等待绑定。
        with mock.patch.dict(os.environ, {"PATH": str(self.base) + os.pathsep + os.environ["PATH"],
                                          "AWF_TEST_AGY_GIT_ATTEMPTS": str(attempts)}), mock.patch.object(
                antigravity_native_hook, "_STARTUP_GIT_SECONDS", 0.15):
            started = monotonic()
            self.assertEqual({"decision": "allow"}, antigravity_native_hook.handle(event))
            self.assertLess(monotonic() - started, 3)
            self.assertEqual(["worktree lookup"], attempts.read_text().splitlines())
            prompt = antigravity_dispatch._reference_prompt(antigravity_dispatch._MARKER + "a" * 64,
                                                          workspace / "task-pack.json", "b" * 64)
            self.assertIn("durable task binding", antigravity_native_hook.handle({**event, "lastUserInput": prompt})["reason"])
            self.assertEqual(["worktree lookup"], attempts.read_text().splitlines())

    def test_writer_requires_actual_checks_and_durable_acceptance_before_close(self):
        historical, _, _ = self.historical_claim()
        preserved = historical.read_bytes()
        claim = self.claim()
        child_trace, steps = self.native_creation()
        target = claim["target"]
        reference = {"agent_id": self.child, "host": "antigravity"}
        killer = self.event(toolCall={"name": "manage_subagents", "args": {
            "Action": "kill", "ConversationIds": [self.child],
        }})
        self.assertIn("Durably settle", antigravity_native_hook.handle(killer)["reason"])
        _, bound = task_pool.bind_registered_claim(
            self.root, self.pm, target, reference, policy=AntigravityDispatch(self.pm))
        self.assertIn("Durably settle", antigravity_native_hook.handle(killer)["reason"])
        self.assertEqual({"decision": "allow"}, antigravity_native_hook.handle(
            self.event(toolCall={"name": "manage_subagents", "args": {"Action": "list"}})))
        self.write_trace(self.parent, *steps, self.native_message(2, self.child, "## Build-verify"))
        task_in_original = json.loads(Path(target["record"]).read_bytes())["tasks"][0]
        handoff_path = antigravity_dispatch._reference_path(self.root, target, task_in_original["antigravity_claim"])
        task = json.loads(handoff_path.read_bytes())["task"]
        evidence = handoff_path.with_name("verification.json")
        log = evidence.with_name("check.log")
        log.write_text("verification log\n", encoding="utf-8")
        receipt = {"schema_version": 1, "request_id": target["request_id"], "task_id": target["task_id"],
                   "agent_ref": reference, "claim_basis_sha256": claim["previous_sha256"], "task_revision": None,
                   "summary": "Checked native outputs", "verification": []}
        evidence.write_text(json.dumps(receipt), encoding="utf-8")

        def complete():
            return complete_writer(self.root, self.pm, target, bound["sha256"], self.child, revision=None,
                                   verification_exit_code=0, source=f"native-inbox:{self.child}/2",
                                   evidence="@" + str(evidence))

        with self.assertRaisesRegex(TaskGraphError, "every current command"):
            complete()
        for command in task["verification_commands"]:
            descriptor = {"path": str(log), "sha256": records.digest(log.read_bytes())}
            receipt["verification"].append({"command": command, "exit_code": 0, "evidence": descriptor})
        evidence.write_text(json.dumps(receipt), encoding="utf-8")
        self.assertEqual("BUILD_VERIFIED", complete()["state"])
        self.assertEqual({"decision": "allow"}, antigravity_native_hook.handle(killer))
        business_tool = self.event(conversationId=self.child, transcriptPath=str(child_trace),
                                   toolCall={"name": "read_file", "args": {"Path": str(self.root / "src/api")}})
        self.assertIn("original task is no longer active", antigravity_native_hook.handle(business_tool)["reason"])
        child_trace.unlink()
        other = self.claim("req-other", "other")
        rows = task_pool.view(self.root, self.pm, path=None, query=None, capacity=None)["tasks"]
        completed = next(row for row in rows if row.get("agent_ref") == reference)
        pending = next(row for row in rows if row["record"] == other["target"]["record"])
        self.assertEqual(("BUILD_VERIFIED", False), (completed["state"], completed["active"]))
        self.assertTrue(pending["active"])
        self.assertNotIn("agent_ref", pending)
        self.assertEqual({"xy-backend"}, antigravity_dispatch.overwritten_creation_selectors(
            self.brain / self.parent, self.child, self.root))
        self.assertEqual({"decision": "allow"}, antigravity_native_hook.handle(killer))
        self.assertEqual(preserved, historical.read_bytes())

    def test_proceed_blocks_direct_execution_and_checks_the_writer_original(self):
        directory = self.brain / self.parent
        directory.mkdir(parents=True)
        path = directory / "implementation_plan.md"
        content = "# Current approved plan\n"
        path.write_text(content, encoding="utf-8")
        timestamp = "Created At: 2026-12-02T10:34:23+08:00\nCompleted At: 2026-12-02T10:34:24+08:00\n"
        write = reply(0, tool_calls=[{"name": "write_file", "args": {
            "Path": str(path), "Content": content, "ArtifactMetadata": {"RequestFeedback": True, "UserFacing": True},
        }}])
        approved = step(2, "USER_EXPLICIT", "USER_INPUT", f"Comments on artifact URI: {path.as_uri()}\n\n"
                        "The user has approved this document.\n\n\n<USER_REQUEST>\n\n</USER_REQUEST>\n"
                        "<ADDITIONAL_METADATA>\nThe current local time is 10:34:55.\n</ADDITIONAL_METADATA>")
        events = (write, step(1, "MODEL", "GENERIC", timestamp * 2 + "Created file."), approved)
        self.write_trace(self.parent, *events)
        self.claim(inputs=(antigravity_progress.NativePlan(2, path, digest(path.read_bytes())).input_contract,))
        self.assertIn("overwrite", antigravity_native_hook.handle(self.event()))
        edit = self.event(toolCall={"name": "edit_file", "args": {"Path": str(self.root / "src/api")}})
        shell = self.event(toolCall={"name": "run_command", "args": {"CommandLine": "python3 application.py"}})
        for tool in (edit, shell):
            self.assertIn("must go through", antigravity_native_hook.handle(tool)["reason"])
        path.write_text("# Changed after approval\n", encoding="utf-8")
        self.assertIn("could not verify", antigravity_native_hook.handle(self.event())["reason"])
        self.write_trace(self.parent, *events, step(3, "USER_EXPLICIT", "USER_INPUT", "A later distinct request"))
        self.assertEqual({"decision": "allow"}, antigravity_native_hook.handle(edit))
