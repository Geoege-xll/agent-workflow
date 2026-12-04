"""Replay the focus-only receipt sequence observed in Antigravity App 2.36.0."""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from lib.hosts import antigravity_dispatch
from lib.hosts.dispatch_contract import AGY_NATIVE_HANDOFF_PROMPT
from lib.harness.task_graph.model import TaskGraphError
from tests.harness.task_graph.test_task_graph_records import graph


class AntigravityDispatchReceiptTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.app, self.cli, self.workspace = (root / name for name in ("app", "cli", "workspace"))
        self.enterContext(mock.patch.object(antigravity_dispatch, "_brain_roots", return_value=(self.app, self.cli)))
        self.parent = "10000000-0000-4000-8000-000000000001"
        self.child = "20000000-0000-4000-8000-000000000002"
        self.workspace.mkdir()
        self.pm_id = "antigravity:" + self.parent
        self.policy = antigravity_dispatch.AntigravityDispatch(self.pm_id)
        self.record = self.workspace / "graph.json"
        self.graph = graph()
        self.task = self.graph["tasks"][0]
        self.task["state"] = "RUNNING"
        self.role = self.task["role"]
        self.target = {"record": str(self.record), "request_id": self.task["request_id"], "task_id": self.task["id"]}
        basis = "1" * 64
        claim = {"parent": self.parent, "nonce": "2" * 64, "prompt_format": "task-pack-v1"}
        self.marker = antigravity_dispatch.dispatch_marker(self.workspace, self.target, basis, claim)
        self.claim_receipt = {"dispatch_marker": self.marker}
        self.task.update(antigravity_claim=claim, claim_basis_sha256=basis, claim_prior_state="READY")
        self.record.write_text(json.dumps(self.graph), encoding="utf-8")
        self.prompt = antigravity_dispatch.initial_prompt(self.workspace, self.target, self.marker)
        self.focus = {"name": "update_focus", "args": {"focus": "派发实现任务"}}
        self.creation = {"name": "invoke_subagent", "args": {
            "Prompt": self.prompt, "Role": "Backend engineer", "TypeName": self.role,
        }}
        self.plan = {"step_index": 81, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
                     "tool_calls": [self.focus, self.creation]}
        self.ack = self.event(82, self.timestamps("39") + "OK")

    @staticmethod
    def event(index, content):
        return {"step_index": index, "source": "MODEL", "type": "GENERIC", "status": "DONE", "content": content}

    @staticmethod
    def timestamps(second):
        return (f"Created At: 2026-11-28T16:29:{second}+08:00\n"
                "Completed At: 2026-11-28T16:29:46+08:00\n") * 2

    def receipt(self, brain):
        child_log = brain / self.child / ".system_generated/logs/transcript.jsonl"
        payload = {"conversationId": self.child, "logAbsoluteUri": child_log.as_uri(),
                   "workspaceUris": [self.workspace.as_uri()]}
        return self.event(83, self.timestamps("45") + "Created the following subagent:\n" + json.dumps(payload)
                          + "\nThe subagent will send you a message when it has completed its task or requires guidance. "
                            "There is no need to poll for its response.")

    def write(self, brain, *events):
        log = brain / self.parent / ".system_generated/logs/transcript_full.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")

    def verify(self, *, expected_prompt=True):
        antigravity_dispatch.verify_creation(
            self.parent, self.child, self.workspace, self.marker, self.role,
            expected_prompt=(lambda: self.prompt) if expected_prompt else None, expected_task=self.target,
        )

    def check_binding(self, task, prompt):
        create = {**self.creation, "args": {**self.creation["args"], "Prompt": prompt}}
        self.write(self.app, {**self.plan, "tool_calls": [self.focus, create]}, self.ack, self.receipt(self.app))
        self.policy.check_binding(
            self.workspace, self.target, task, self.claim_receipt,
            {"host": "antigravity", "agent_id": self.child}, lambda: self.workspace,
        )

    def test_qa_claim_and_creation_prompt_forward_the_selected_original(self):
        from lib.harness.dispatch import admission_cli as dispatch_admission_cli, task_pool
        from lib.harness.task_graph import cli as task_graph_cli, records as task_graph_records
        from tests.harness.task_graph.test_scheduler_boundaries import v2_task

        source = graph()
        writer = source["tasks"][0]
        writer["state"] = "BUILD_VERIFIED"
        qa = v2_task({"id": "qa", "request_id": writer["request_id"], "task_type": "qa", "state": "DECLARED",
                      "depends_on": [], "blocks": [], "gates": [], "owned_paths": [], "semantic_locks": []})
        source["tasks"].append(qa)
        self.record.write_text(json.dumps(source), encoding="utf-8")
        body = self.record.read_bytes()
        target = {**self.target, "task_id": qa["id"]}
        descriptor = {"path": str(self.record), "sha256": task_graph_records.digest(body),
                      "execution_roots": {task["id"]: str(self.workspace) for task in source["tasks"]}}
        manifest = {"schema_version": 1, "project_root": str(self.workspace), "records": [descriptor],
                    "capacity": {"configured_subagents": 2, "configured_writers": 1, "host_available_subagents": 2}}
        state = self.workspace.parent / "state"
        state.mkdir(mode=0o700)
        self.enterContext(mock.patch.dict(os.environ, {task_pool.STATE_HOME_ENV: str(state)}))
        # 真实领取在原图尚无冻结范围时拒绝，保持原字节；同时核对传给共享检查的来源。
        with mock.patch.object(task_graph_cli, "export_task_pack", wraps=task_graph_cli.export_task_pack) as export:
            with self.assertRaises(TaskGraphError):
                dispatch_admission_cli.admission("claim", manifest, target, policy=self.policy)
            export.assert_called_once_with(source, qa["id"], root=self.workspace, require_current_qa=True,
                                           record_path=self.record)
        self.assertEqual(body, self.record.read_bytes())

        with mock.patch.object(task_graph_cli, "export_current_task_pack",
                               wraps=task_graph_cli.export_current_task_pack) as export:
            prompt = antigravity_dispatch.initial_prompt(self.workspace, target, self.marker)
            export.assert_called_once_with(source, qa["id"], root=self.workspace, record_path=self.record)
        self.assertEqual(qa["id"], json.loads(prompt.rsplit("\n", 1)[-1])["task"]["id"])

    def test_ready_reads_the_original_and_rejects_a_different_snapshot(self):
        from lib.harness.dispatch.admission_cli import _query

        source = graph()
        self.record.write_text(json.dumps(source), encoding="utf-8")
        self.assertEqual({"ready": ["api"]}, _query(source, self.workspace, "ready", record_path=self.record))
        projected = {**source, "capacity": 0}
        self.assertEqual({"ready": []}, _query(projected, self.workspace, "ready"))
        with self.assertRaisesRegex(TaskGraphError, "snapshot differs"):
            _query(projected, self.workspace, "ready", record_path=self.record)

    def test_app_focus_then_create_accepts_adjacent_ack_and_receipt(self):
        self.write(self.app, self.plan, self.ack, self.receipt(self.app))
        self.verify()
        self.verify(expected_prompt=False)  # 重放历史 V1 的规范化任务包。

    def reference_prompt(self):
        from lib.harness.task_graph.records import digest
        from lib.harness.task_graph.task_intent import apply_control

        self.graph = graph()
        self.task = self.graph["tasks"][0]
        self.task["input_contracts"].append("Retain this detailed input. " * 500)
        self.record.write_text(json.dumps(self.graph), encoding="utf-8")
        basis = digest(self.record.read_bytes())
        claim, self.claim_receipt = self.policy.claim_fields(self.workspace, self.target, basis)
        apply_control(self.task, "claim", {"previous_sha256": basis, **claim}, record_sha=basis)
        self.record.write_text(json.dumps(self.graph), encoding="utf-8")
        return antigravity_dispatch.publish_reference(self.workspace, self.workspace, self.target,
                                                       self.graph, self.task, self.claim_receipt["dispatch_marker"])

    def test_app_focus_then_create_accepts_the_exact_short_reference(self):
        from lib.harness.task_graph.records import digest

        prompt = self.reference_prompt()
        _, label, location, checksum, _ = prompt.splitlines()
        self.assertLess(len(prompt), 640)
        self.assertEqual("XY-WORKFLOW-TASK-PACK-REF-V2", label)
        pack = Path(location.removeprefix("Path: ")).read_bytes()
        self.assertEqual("SHA-256: " + digest(pack), checksum)
        self.assertEqual(self.task["input_contracts"], json.loads(pack)["task"]["input_contracts"])
        self.check_binding(self.task, prompt)

        with self.assertRaisesRegex(TaskGraphError, "no matching native"):
            self.check_binding(self.task, prompt.replace("SHA-256: ", "SHA256: "))

    def test_hook_receipt_binds_only_the_initial_prompt_actually_delivered_to_the_child(self):
        prompt = self.reference_prompt()
        create = {**self.creation, "args": {**self.creation["args"], "Prompt": AGY_NATIVE_HANDOFF_PROMPT}}
        plan = {**self.plan, "tool_calls": [self.focus, create]}
        receipt = self.receipt(self.app)
        timestamps = self.timestamps("45").splitlines(keepends=True)
        notice = ("".join(timestamps[:2])
                  + "A pre-tool hook changed the arguments of this tool call before it ran. Changed: Prompt.\n\n")
        wrapped = {**receipt, "content": notice + receipt["content"]}
        child = self.app / self.child / ".system_generated/logs/transcript_full.jsonl"
        child.parent.mkdir(parents=True)
        date = "2026-12-01T13:35:45Z"
        body = ("The following is a <SYSTEM_MESSAGE> not actually sent by the user. "
                "It is provided by the system as important information to pay attention to.\n\n"
                f"<SYSTEM_MESSAGE>\n[Message] timestamp={date} sender={self.parent} priority=MESSAGE_PRIORITY_HIGH content={prompt}"
                "\n</SYSTEM_MESSAGE>")
        initial = {"step_index": 0, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "status": "DONE",
                   "created_at": "2026-12-01T13:35:46Z", "content": body}

        def bind():
            self.policy.check_binding(self.workspace, self.target, self.task, self.claim_receipt,
                                      {"host": "antigravity", "agent_id": self.child}, lambda: self.workspace)

        for label, current_receipt, first in (
                ("no overwrite", receipt, initial),
                ("extra changed key", {**wrapped, "content": wrapped["content"].replace("Changed: Prompt.", "Changed: Prompt, Workspace.")}, initial),
                ("missing child startup", wrapped, None),
                ("different pack", wrapped, {**initial, "content": body.replace("SHA-256: ", "SHA256: ")}),
                ("different sender", wrapped, {**initial, "content": body.replace(self.parent, self.child)}),
                ("later native message", wrapped, {**initial, "step_index": 1}),
                ("truncated startup", wrapped, {**initial, "truncated_fields": ["content"]}),
                ("chat startup", wrapped, {**initial, "source": "USER_EXPLICIT"}),
        ):
            with self.subTest(label=label):
                if first is None:
                    child.unlink(missing_ok=True)
                else:
                    child.write_text(json.dumps(first) + "\n", encoding="utf-8")
                self.write(self.app, plan, self.ack, current_receipt)
                with self.assertRaisesRegex(TaskGraphError, "no matching native"):
                    bind()

        self.write(self.app, plan, self.ack, wrapped)
        child.write_text(json.dumps(initial) + "\n", encoding="utf-8")
        bind()

        # A generic selector has the same binding plus the actual installed role content.
        from lib.hosts.antigravity_dispatch import _role_text
        generic = {**create, "args": {**create["args"], "TypeName": "research"}}
        self.write(self.app, {**plan, "tool_calls": [self.focus, generic]}, self.ack, wrapped)
        with self.assertRaisesRegex(TaskGraphError, "no matching native"):
            bind()
        role_text, _ = _role_text(self.role)
        child.write_text(json.dumps({**initial, "content": body.replace(prompt, prompt + "\n\n" + role_text)}) + "\n",
                         encoding="utf-8")
        bind()

    def test_app_focus_then_create_requires_the_native_ack_and_exact_prompt(self):
        receipt = self.receipt(self.app)
        altered_creation = {**self.creation, "args": {**self.creation["args"], "Prompt": self.prompt + "\n"}}
        altered_plan = {**self.plan, "tool_calls": [self.focus, altered_creation]}
        for case, events in {
            "wrong acknowledgement": [self.plan, {**self.ack, "content": "OK"}, receipt],
            "missing acknowledgement": [self.plan, {**receipt, "step_index": 82}],
            "different prompt": [altered_plan, self.ack, receipt],
        }.items():
            with self.subTest(case=case):
                self.write(self.app, *events)
                with self.assertRaisesRegex(TaskGraphError, "no matching native"):
                    self.verify()

    def test_cli_rejects_focus_then_create_even_when_the_ack_and_receipt_match(self):
        self.write(self.cli, self.plan, self.ack, self.receipt(self.cli))
        with self.assertRaisesRegex(TaskGraphError, "no matching native"):
            self.verify()

    def test_binding_a_revised_withdrawal_requires_the_original_pack_identity(self):
        header, data = self.prompt.rsplit("\n", 1)
        original = json.loads(data)
        stopped = {**self.task, "state": "STOP_REQUESTED", "goal": "Revised scope",
                   "task_revision": 1, "revision_source": "user:revision"}
        self.graph["tasks"] = [stopped]
        self.record.write_text(json.dumps(self.graph), encoding="utf-8")
        self.check_binding(stopped, self.prompt)
        for field in ("id", "request_id", "role"):
            with self.subTest(field=field), self.assertRaisesRegex(TaskGraphError, "no matching native"):
                candidate = {**original, "task": {**original["task"], field: "different"}}
                body = json.dumps(candidate, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
                self.check_binding(stopped, f"{header}\n{body}")
        with self.assertRaisesRegex(TaskGraphError, "no matching native"):
            self.check_binding(stopped, header + "\n{")
