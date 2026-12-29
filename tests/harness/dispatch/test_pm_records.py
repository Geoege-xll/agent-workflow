"""Exercise PM decisions, independent receipts and resource recovery without host logs."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.harness.dispatch import session_flow as flow, session_pm, write_guard
from lib.runtime.record_io import digest
from lib.runtime.contracts import TaskGraphError

NO_DOCS = dict(project_docs_update="not_required", project_index_update="not_required",
               change_type="none", affected_features=[], reason="No durable changes")


class PMRecords(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = home / "project"
        (self.root / "src").mkdir(parents=True)
        (self.root / "src"/"existing.py").touch()
        owner = str(uuid4())
        self.pm = "codex:" + owner
        self.enterContext(patch.dict(os.environ, CODEX_THREAD_ID=owner, CODEX_HOME=str(home / ".codex"),
                                     PLUGIN_DATA="", CLAUDE_PLUGIN_DATA=""))
        self.enterContext(patch("lib.hosts.factory.packaged_host", return_value="codex"))
        self.enterContext(patch.object(flow, "user_storage_root", return_value=home / "private"))
        self.enterContext(patch.object(write_guard, "storage_root", return_value=home / "guards"))

    def change(self, action, **data):
        return flow.change(self.root, self.pm, action, {"id": "A", **data})

    def authorize(self, locks):
        task = dict(id="A", role="xy-backend", revision=1, goal="模块A", locks=locks, paths=["src/A"],
                    commands=["check", "inspect"], solution="添加模块", acceptance="检查模块",
                    controlled_document_projection=NO_DOCS)
        proposal = flow.change(self.root, self.pm, "propose", dict(task=task))
        self.change("authorize", decision=dict(source="original user request", quote="同意开发模块A",
            outcome="approve", kind=proposal["decision_kind"], scope=proposal["digest"]))

    def launch(self, agent):
        self.change("start", native_fields=["fork_context"])
        return self.change("bind", agent=agent)["marker"]

    def runs(self, actor, *, original=None):
        runs = []
        for command in ["inspect", "check"]:
            cid = (original or actor) + command
            call = dict(type="function_call", name="exec_command", call_id=cid,
                        arguments=json.dumps(dict(cmd=command, workdir=str(self.root))))
            result = dict(type="function_call_output", call_id=cid, output=json.dumps(dict(exit_code=0, output="ok")))
            if original:
                call["arguments"] = json.dumps(json.loads(call["arguments"]), separators=(",", ":"))
            body = b"".join(json.dumps(dict(type="response_item", payload=row, timestamp=actor), sort_keys=bool(original)).encode()
                            + b"\n" for row in [call, result])
            path = actor + command + ".jsonl"
            (self.root / path).write_bytes(body)
            runs.append(dict(command=command, agent_id=actor, exit_code=0, sha256=digest(body), path=path))
        return runs

    def test_pm_accepts_independent_delivery_without_parent_or_child_logs(self):
        self.authorize([])
        self.launch("writer")
        source = self.root / "src/A"
        source.write_text("ok")
        runs = self.runs("writer")
        for bad in (runs[:1], runs * 2, [runs[0], dict(runs[1], exit_code=1)]):
            with self.assertRaises(TaskGraphError):
                self.change("deliver", runs=bad)
        self.assertEqual("awaiting_qa", self.change("deliver", runs=runs)["status"])
        self.launch("reviewer")
        row = dict(task_id="A", item="检查模块", verdict="PASS", finding="确认模块行为",
                   run_index=0, uncovered_reason="")
        report = dict(acceptance_results=[row])
        for bad, evidence in ((report, self.runs("reviewer", original="writer")),
                              (dict(acceptance_results=[]), self.runs("other"))):
            with self.assertRaises(TaskGraphError):
                self.change("review", verdict="PASS", report=bad, runs=evidence)
        result = self.change("review", verdict="PASS", report=report, runs=self.runs("reviewer"))
        self.assertEqual("accepted", result["status"])
        self.assertEqual("closed", self.change("close", controlled_document_projection=NO_DOCS)["status"])
        source.write_text("later change")
        history = session_pm.check(self.root, self.pm, ["report", "A"])
        self.assertEqual("closed", history["status"])
        self.assertEqual((self.pm, result["review"]), (history["acceptance_record"]["pm"], history["acceptance_record"]["review"]))
        with self.assertRaises(TaskGraphError):
            session_pm.check(self.root, self.pm, ["recheck", "A"])
        self.assertEqual("closed", flow.view(self.root, self.pm)["tasks"][0]["status"])
        self.assertEqual("recheck_required", flow.view(self.root, self.pm, recheck=True)["tasks"][0]["status"])

    def test_guard_waits_for_release_without_discarding_result(self):
        self.authorize(["ddl:orders"])
        marker = self.launch("writer")
        (self.root / "src/A").write_text("ok")
        result = self.change("deliver", runs=self.runs("writer"))
        self.assertEqual(("stopping", "awaiting_qa"), (result["status"], result["recorded_status"]))
        self.assertTrue(write_guard.conflicts(self.root, ["ddl:orders"]))
        for release in (dict(marker="stale", evidence="stop"), dict(marker=marker, evidence="")):
            with self.assertRaises(TaskGraphError):
                self.change("stop", release=release)
        self.assertTrue(write_guard.conflicts(self.root, ["ddl:orders"]))
        self.assertEqual("awaiting_qa", self.change("stop", release=dict(marker=marker, evidence="host result #1"))["status"])
        self.assertFalse(write_guard.conflicts(self.root, ["ddl:orders"]))
        reviewer = self.launch("reviewer")
        result = self.change("review", verdict="FAIL", report=dict(finding="缺少负例"))
        self.assertEqual("failed", result["recorded_status"])
        self.assertEqual("failed", self.change("stop", release=dict(marker=reviewer, evidence="host result #2"))["status"])

    def test_structured_review_is_authoritative_even_with_plain_terminal_line(self):
        native = flow.session_native
        binding = dict(kind="reviewer", agent="independent", marker="xy-" + "a"*32, profile={},
                       workspace=str(self.root))
        report = dict(acceptance_results=[dict(verdict="UNCOVERED")])
        for suffix in ("", "\nPASS", "\nPASS " + binding["marker"]):
            text = json.dumps(report) + suffix
            with patch.object(native.native_generation, "read", return_value=([text], [], [])):
                self.assertEqual(report, native.observe(self.root, self.pm, binding, "PASS")["report"])
                with self.assertRaisesRegex(TaskGraphError, "conflicts with original"):
                    native.observe(self.root, self.pm, binding, "PASS",
                        dict(auto_evidence=True, report=dict(acceptance_results=[dict(verdict="PASS")])))
        for text in ('{"acceptance_results":', 'SKILL_EVIDENCE broken', 'FAIL', 'READY ' + binding["marker"]):
            with self.subTest(text=text), self.assertRaises(TaskGraphError):
                native._report(text, "PASS", binding)

    def test_unfinished_file_change_preserves_shared_delivery_even_without_a_named_lock(self):
        self.authorize([])
        marker = self.launch("writer")
        (self.root / "src/A").write_text("ok")
        runs = self.runs("writer")
        events = [json.loads(line) for run in runs for line in (self.root / run["path"]).read_bytes().splitlines()]
        events.append(dict(type="event_msg", payload=dict(type="item_started", item=dict(type="FileChange", id="edit"))))
        with patch.object(flow.session_native.native_generation, "read", return_value=(["done"], events, events)):
            result = self.change("deliver", auto_evidence=True)
        self.assertEqual(("stopping", "awaiting_qa"), (result["status"], result["recorded_status"]))
        self.assertNotIn("A", flow.view(self.root, self.pm)["ready"])
        with flow._plan(self.root, self.pm, write=False) as (state, _):
            self.assertEqual(2, len(state["tasks"]["A"]["delivery"]["runs"]))
        self.change("stop", release=dict(marker=marker, evidence="host file change completed"))
        self.assertIn("A", flow.view(self.root, self.pm)["ready"])
