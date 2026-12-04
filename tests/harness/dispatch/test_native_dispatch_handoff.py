"""AGY 项目内原件、持久领取和连续原生交接的 CLI 回归。"""

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.harness.task_graph import records
from lib.harness.dispatch import task_pool, pool_cli as task_pool_cli
from lib.hosts import antigravity_dispatch, antigravity_pool
from tests.harness.task_graph.test_task_graph_records import graph


class NativeDispatchHandoffTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory(dir=os.environ.get("AWF_TEST_SCRATCH")))
        work = Path(directory).resolve()
        self.root, state, self.app = (work / name for name in ("project", "state", "app"))
        self.root.mkdir()
        (self.root / "src").mkdir()
        (self.root / "src/one").touch()
        (self.root / "src/staff").touch()
        state.mkdir(mode=0o700)
        self.enterContext(patch.dict(os.environ, {task_pool.STATE_HOME_ENV: str(state)}))
        self.enterContext(patch.object(task_pool_cli, "packaged_host", return_value="antigravity"))
        self.enterContext(patch.object(antigravity_dispatch, "_brain_roots", return_value=(self.app, work / "cli")))
        self.parent, self.first_id, self.second_id = (str(uuid4()) for _ in range(3))
        self.pm = "antigravity:" + self.parent
        source = graph()
        source.update(active_paths=[], active_semantic_locks=[])
        first = source["tasks"][0]
        second = deepcopy(first)
        second.update(id="staff", agent_alias="staff-backend", owned_paths=["src/staff"], semantic_locks=[])
        for document in second["controlled_document_access"]["documents"]:
            document["applies_to"] = second["owned_paths"]
        source["tasks"].append(second)
        self.record = self.root / "graph.json"
        self.record.write_text(json.dumps(source), encoding="utf-8")
        self.scope = ["--root", str(self.root), "--pm-id", self.pm, "--record", str(self.record),
                      "--request-id", first["request_id"]]

    def call(self, *args, code=0, command="agy-dispatch"):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            actual = task_pool_cli.main([command, *self.scope, *args])
        self.assertEqual(code, actual, err.getvalue() or out.getvalue())
        return json.loads((err if code else out).getvalue())

    def next_task(self, identifier, sha, slots):
        return ["--task-id", identifier, "--expect-sha256", sha, "--configured-subagents", "2",
                "--configured-writers", "2", "--host-available-subagents", str(slots)]

    def first(self):
        return self.call("--register", *self.next_task("api", records.digest(self.record.read_bytes()), 2))

    def native_event(self, result, child):
        handoff = result["handoff"]
        log = Path(".system_generated/logs/transcript.jsonl")
        receipt = {"conversationId": child, "logAbsoluteUri": (self.app / child / log).as_uri(),
                   "workspaceUris": [self.root.as_uri()]}
        create = {"name": "invoke_subagent", "args": {"Prompt": handoff["prompt"], "TypeName": handoff["role"]}}
        events = [
            {"step_index": 10, "type": "PLANNER_RESPONSE", "tool_calls": [create]},
            {"step_index": 11, "type": "GENERIC", "content": "Created the following subagent:\n" + json.dumps(receipt)
             + "\nThe subagent will send you a message when it has completed its task or requires guidance. "
               "There is no need to poll for its response."},
        ]
        parent_log = self.app / self.parent / log.with_name("transcript_full.jsonl")
        parent_log.parent.mkdir(parents=True, exist_ok=True)
        parent_log.write_text("".join(json.dumps(dict(event, status="DONE", source="MODEL")) + "\n"
                                      for event in events), encoding="utf-8")

    def tasks(self):
        return {task["id"]: task for task in json.loads(records.read_record(self.record))["tasks"]}

    def test_two_active_writers_bind_from_their_own_native_receipts(self):
        first = self.first()
        self.assertEqual(first["claim"], self.call("--task-id", "api", command="claim-receipt"))
        self.native_event(first, self.first_id)
        second = self.call("--bind-task-id", "api", "--agent-id", self.first_id,
                           *self.next_task("staff", first["handoff"]["sha256"], 1))
        self.assertEqual(second["bound"]["sha256"], second["claim"]["previous_sha256"])
        for identifier, result in (("api", first), ("staff", second)):
            prompt = result["handoff"]["prompt"]
            marker, _, locator, fingerprint = prompt.splitlines()[:4]
            self.assertEqual(result["claim"]["dispatch_marker"], marker)
            body = records.read_record(Path(locator.removeprefix("Path: ")))
            self.assertEqual("SHA-256: " + records.digest(body), fingerprint)
            pack = records.decode(body)
            task = pack["task"]
            self.assertEqual(2, pack["schema_version"])
            self.assertEqual((identifier, "RUNNING", "fresh", "handoff_only"),
                             (task["id"], task["state"], task["instance_policy"], task["context_policy"]))
        self.assertNotEqual(first["claim"]["dispatch_marker"], second["claim"]["dispatch_marker"])
        self.native_event(second, self.second_id)
        bind = ("--bind-task-id", "staff", "--agent-id", self.second_id)
        finished = self.call(*bind)
        self.assertEqual(finished, self.call(*bind))
        self.assertEqual({"api": ("RUNNING", self.first_id), "staff": ("RUNNING", self.second_id)},
                         {key: (row["state"], row["agent_ref"]["agent_id"]) for key, row in self.tasks().items()})
        accepted = self.call("--task-id", "staff", "--agent-id", self.second_id,
                             "--expect-sha256", finished["bound"]["sha256"], "--verification-exit-code", "0",
                             "--source", "fixture:native-result", "--evidence", "fixture build passed",
                             command="complete-writer")
        self.assertEqual(("BUILD_VERIFIED", False), (accepted["state"], accepted["active"]))

    def test_unproven_child_and_stale_next_claim_preserve_current_authority(self):
        first = self.first()
        self.native_event(first, self.first_id)
        next_args = self.next_task("staff", first["handoff"]["sha256"], 1)
        denied = self.call("--bind-task-id", "api", "--agent-id", self.second_id, *next_args, code=2)
        self.assertIn("no matching native", denied["error"])
        self.assertNotIn("agent_ref", self.tasks()["api"])
        bind = ("--bind-task-id", "api", "--agent-id", self.first_id)
        stale = self.call(*bind, *self.next_task("staff", "0" * 64, 1), code=2)
        self.assertEqual(self.first_id, stale["bound"]["agent_ref"]["agent_id"])
        self.assertIn("fingerprint changed", stale["error"])
        self.assertEqual("DECLARED", self.tasks()["staff"]["state"])
        busy = self.call(*self.next_task("staff", stale["bound"]["sha256"], 0), code=2)
        self.assertIn("not an admitted", busy["error"])
        self.assertEqual(stale["bound"], self.call(*bind)["bound"])
        next_result = self.call(*self.next_task("staff", stale["bound"]["sha256"], 1))
        self.assertEqual("staff", next_result["claim"]["target"]["task_id"])

    def test_interrupted_handoff_preserves_the_original_recoverable_claim(self):
        with patch.object(antigravity_pool, "handoff", side_effect=PermissionError("denied")):
            result = self.call("--register", *self.next_task("api", records.digest(self.record.read_bytes()), 2), code=2)
        receipt = self.call("--task-id", "api", command="claim-receipt")
        self.assertEqual(result, {"claim": receipt, "error": "denied"})
        replay = antigravity_pool.handoff(self.root, self.pm, receipt)
        self.assertEqual(receipt["dispatch_marker"], replay["prompt"].splitlines()[0])
        self.assertNotIn("agent_ref", self.tasks()["api"])

    def test_binding_uses_registered_name_for_a_physical_case_alias_only(self):
        first = self.first()
        self.native_event(first, self.first_id)
        alias = self.record.with_name(self.record.name.upper())
        same_file = alias.exists() and alias.samefile(self.record)
        # 大小写敏感的卷允许这两个拼写指向独立文件；相同字节也不能借用领取。
        other = self.record.with_name("unregistered.json") if same_file else alias
        original_bytes = records.read_record(self.record)
        other.write_bytes(original_bytes)
        self.assertFalse(other.samefile(self.record))
        slot = self.scope.index("--record") + 1
        self.scope[slot] = str(other)
        bind = ("--bind-task-id", "api", "--agent-id", self.first_id)
        self.assertIn("not registered", self.call(*bind, code=2)["error"])
        self.assertEqual(original_bytes, records.read_record(self.record))
        self.scope[slot] = str(alias if same_file else self.record)
        self.assertEqual(first["claim"], self.call("--task-id", "api", command="claim-receipt"))
        bound = self.call(*bind)["bound"]
        self.assertEqual(first["claim"]["target"], bound["target"])
        self.assertEqual(self.first_id, self.tasks()["api"]["agent_ref"]["agent_id"])
        self.assertEqual(original_bytes, other.read_bytes())

    def test_other_hosts_refuse_before_registration(self):
        with patch.object(task_pool_cli, "packaged_host", return_value="codex"):
            denied = self.call("--register", *self.next_task("api", records.digest(self.record.read_bytes()), 2), code=2)
        self.assertIn("Antigravity plugin package", denied["error"])
        self.assertEqual("DECLARED", self.tasks()["api"]["state"])
