"""Private PM plans, isolated host originals, independent QA and resource protection."""
import io
import json
import os
import shlex
import subprocess
from native_config import preference_contract as preferences
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from tests.harness.dispatch.session_fixtures import compare_capture
from lib.harness.dispatch import harness_cli, host_events, session_flow, session_native, write_guard
from lib.harness.task_graph import records
from lib.hosts import dispatch_contract, native_tools
from lib.harness.task_graph.model import TaskGraphError, require
from lib.runtime.contracts import Fault
from tests.harness.dispatch.session_fixtures import pm_decision, user_turn
from tests.harness.dispatch.test_session_flow import NO_DOCS


def assert_native_facts(host, events):
    """Assert the native facts consumed by stop and receipt validation."""
    facts = dispatch_contract.native_event_settlement(host, events)
    require(not facts.resource_risk and not facts.write_risk, facts.risk_reason(), code=Fault.PENDING)
    return facts


def restore_legacy_binding(root, pm, name):
    """Simulate an already reserved pre-direct generation before binding."""
    with session_flow._plan(root, pm, write=True) as (state, save):
        task = state["tasks"][name]
        assert task["status"] == "starting"
        task["binding"].pop("host_permissions", None)
        task["binding"].pop("native_tool_evidence", None)
        save()


class NativeSessionTest(unittest.TestCase):
    def test_codex_projection_keeps_only_verification_events_and_original_receipts(self):
        project = session_native.native_generation._codex_child
        meta = dict(type="session_meta", payload=dict(id="child", cwd="/tmp",
                    source={"subagent": {}}, base_instructions="irrelevant"))
        self.assertNotIn("base_instructions", project(0, meta)["payload"])
        noise = dict(type="response_item", payload=dict(type="reasoning", content="irrelevant"))
        with self.assertRaisesRegex(TaskGraphError, "missing child metadata"):
            project(0, noise)
        with self.assertRaisesRegex(TaskGraphError, "ambiguous child origin"):
            project(1, meta)
        with self.assertRaisesRegex(TaskGraphError, "too many"):
            project(session_native.native_generation.MAX_EVENTS, noise)
        self.assertIsNone(project(1, noise))
        self.assertIsNone(project(2, dict(type="event_msg", payload=dict(type="token_count"))))
        policy = dict(type="read-only")
        context = dict(type="turn_context", payload=dict(turn_id="t", cwd="/tmp", model="m", effort="high",
                      sandbox_policy=policy, developer_instructions="irrelevant"))
        self.assertEqual(dict(turn_id="t", cwd="/tmp"),
                         project(3, context)["payload"])
        for kind in ("function_call", "function_call_output", "custom_tool_call", "custom_tool_call_output"):
            tool = dict(type="response_item", timestamp="original", payload=dict(type=kind, call_id="abc"))
            self.assertIs(tool, project(4, tool))

    def test_claude_projection_preserves_response_boundaries_and_unmodified_commands(self):
        project = session_native.native_generation._claude_child
        row = dict(type="assistant", message=dict(role="assistant", id="msg", stop_reason="end_turn",
                   content=[dict(type="thinking", thinking="irrelevant"), dict(type="redacted_thinking", data="private")]))
        self.assertEqual(dict(row, message=dict(row["message"], content=[
            dict(type="thinking"), dict(type="redacted_thinking")])), project(0, row))
        row["message"]["content"].append(dict(type="tool_use", name="Bash", id="abc"))
        self.assertIs(row, project(1, row))

    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = self.home / "project"
        self.root.mkdir()
        self.owner = str(uuid4())
        self.host = "codex"
        self.content = self.filename = "board"
        self.pm = "codex:" + self.owner
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), CODEX_THREAD_ID=self.owner,
                                     PLUGIN_DATA="", CLAUDE_PLUGIN_DATA="",
                                     CODEX_HOME=str(self.home / ".codex"), CLAUDE_CONFIG_DIR=str(self.home / ".claude")))
        self.packaged = self.enterContext(patch("lib.hosts.factory.packaged_host", return_value="codex"))
        self.logs = self.home / ".codex/sessions"
        self.enterContext(patch("tempfile.tempdir", str(self.home)))
        self.enterContext(patch.object(host_events.native, "_codex_sessions", return_value=self.logs))
        self.enterContext(patch.object(session_flow, "user_storage_root", return_value=self.home / "private"))
        self.enterContext(patch.object(write_guard, "storage_root", return_value=self.home / "guards"))
        user_turn(self.home, self.root, self.pm, "请实现星河看板")
        self.parent = next(self.logs.rglob("*.jsonl"))
        self.spec = dict(id="A", role="xy-backend", revision=1, goal="星河看板", solution="显示订单",
                         acceptance="检查结果", paths=["board"], commands=["cat board"],
                         controlled_document_projection=NO_DOCS)

    def cli(self, action, *, compact=False, launch_transport=None, default_workspace=False, **kw):
        if action == "start" or kw.get("phase") == "start":
            kw.setdefault("native_fields", ["agent_type", "fork_turns"] if self.host == "codex" else ["subagent_type"])
            if not default_workspace:
                kw.setdefault("isolated_workspace", True)
        out = io.StringIO()
        body = json.dumps({"id": "A", **kw})
        inline = self.host == "claude" and default_workspace and action != "view"
        stdin = io.TextIOWrapper(io.BytesIO(b"" if inline else body.encode()))
        with stdin, patch("sys.stdin", stdin), redirect_stdout(out):
            result = harness_cli.main(self.root, {"host": self.host}, "read" if action == "view" else "write",
                                      (["--compact"] if compact else [])
                                      + (["--launch-transport", launch_transport] if launch_transport else [])
                                      + ["session-" + action] + ([body] if inline else []))
        self.assertEqual(0, result)
        reply = json.loads(out.getvalue())
        if action == "bind" or kw.get("phase") == "bind":
            self.bound = reply
        return reply

    @staticmethod
    def append(file, *rows):
        with file.open("a") as stream:
            for row in rows:
                print(json.dumps(row), file=stream)

    def launch(self, name, *, shared=False, task_id="A", joint=False, opaque=False, contract=False, wrong_name=False, context_cwd=None, compact_review=False, infer=False, **options):
        def stage(phase, **params):
            if joint:
                return self.cli("integrate", id=task_id, phase=phase, **params)
            return self.cli(phase, id=task_id, **params)
        start = stage("start", capacity={"host_available_subagents": 1}, **options)
        if contract:
            self.assertEqual("codex-task-v1", start["launch_contract"])
            name = start["task_name"] + ("_wrong" if wrong_name else "")
        self.marker = start["marker"]
        self.workspace = self.root if shared else Path(start["workspace"])
        thread, turn = str(uuid4()), str(uuid4())
        self.agent = "/root/" + name
        self.child = self.parent.with_name(self.parent.name.replace(self.owner, thread))
        self.append(self.parent,
            dict(type="response_item", payload=dict(type="function_call", namespace="collaboration",
                 name="spawn_agent", call_id=name, arguments=json.dumps(dict(
                     task_name=name, message=("gAAAAA" + "a" * 240 + "==") if contract else ("unavailable" if opaque else start["prompt"]),
                     **start["profile"]["native_arguments"])))),
            dict(type="event_msg", payload=dict(type="item_completed", thread_id=self.owner,
                 item=dict(type="SubAgentActivity", kind="started", id=name, agent_path=self.agent,
                           agent_thread_id=thread))))
        if self.filename.endswith(".html"):
            self.check_late_launch()
        self.append(self.child,
            dict(type="session_meta", payload=dict(id=thread, cwd=str(self.workspace),
                 source=dict(subagent=dict(thread_spawn=dict(parent_thread_id=self.owner,
                                                            depth=1, agent_path=self.agent, agent_role=start["profile"]["native_arguments"].get("agent_type", "default")))))),
            dict(type="event_msg", payload=dict(type="task_started", turn_id=turn)))
        if compact_review or options.get("codex_resume") and start["kind"] in {"reviewer", "consultant"}:
            self.append(self.child, dict(type="turn_context", payload=dict(turn_id=turn,
                        cwd=str(self.workspace), sandbox_policy={"type": "read-only"}, approval_policy="never")))
        self.append(self.child, dict(type="event_msg", payload=dict(type="task_complete", turn_id=turn,
                                                last_agent_message="READY " + self.marker)))
        if context_cwd is not None:
            self.append(self.child, dict(type="turn_context", payload=dict(cwd=context_cwd)))
        if infer:
            return stage("bind", compact=compact_review)
        return stage("bind", compact=compact_review, agent=self.agent, thread=thread)

    def terminal(self, result, marker, report=None):
        if result == "FAIL" and report:
            return json.dumps(report) + "\nFAIL " + marker
        if result != "PASS":
            return result + " " + marker
        observed = dict(skills_used=[Path(path).parent.name for path in self.bound["instructions"]["skill_files"]],
                        unavailable_required_skills=[], uncovered_audit_surfaces=[],
                        covered_audit_surfaces=["standards-conformance", *self.spec.get("audit_surfaces", [])])
        # The fixture verifies a single file read. Multi-point scenarios
        # must supply their own item findings, including deliberately missing ones.
        scope = self.bound["scope"]
        members = [m["scope"] for m in scope["members"]] if "members" in scope else [scope]
        rows = [dict(task_id=m["id"], item=m["acceptance_items"][0], verdict="PASS", run_index=0,
                     finding="The fresh read returned " + self.content + ".", uncovered_reason="")
                for m in members if m.get("acceptance_version") == 2 and len(m["acceptance_items"]) == 1]
        if rows:
            observed["acceptance_results"] = rows
        observed.update(report or {})
        return "SKILL_EVIDENCE " + json.dumps(observed) + "\nPASS " + marker

    def finish(self, result, *, report=None, extra_reads=(), omit_packet=False, commands=None, extra_calls=(), **context):
        commands = commands or ["cat " + self.filename]
        turn = str(uuid4())
        terminal = self.terminal(result, self.marker, report)
        packet = self.bound and self.bound["instructions"].get("review_packet")
        manifest = self.bound and self.bound["instructions"].get("review_handoff")
        activation_file = self.bound and self.bound["instructions"].get("activation_file")
        if result in ("PASS", "FAIL") or result.endswith("CONSULTED"):
            context.update(turn_id=turn, cwd=str(self.workspace), sandbox_policy={"type": "read-only"}, approval_policy="never")
        self.append(self.child, dict(type="event_msg", payload=dict(type="task_started", turn_id=turn)),
                    dict(type="turn_context", payload=context))
        if self.bound:
            self.append(self.child, dict(type="event_msg", payload=dict(
                type="user_message", message=packet or (manifest and manifest["path"]) or activation_file or
                self.bound["activation"] + "\n" + json.dumps(self.bound["scope"]))))
            paths = self.bound["instructions"]["skill_files"]
            if activation_file:
                paths = [activation_file, *paths]
                if packet and not omit_packet:
                    paths.append(packet)
            for path in [*paths, *extra_reads]:
                uid = str(uuid4())
                self.append(self.child, dict(type="response_item", payload=dict(type="function_call",
                    name="exec_command", call_id=uid, arguments=json.dumps({"cmd": "cat -- " + shlex.quote(path)}))),
                    dict(type="response_item", payload=dict(type="function_call_output", call_id=uid,
                        output=json.dumps(dict(exit_code=0, output=Path(path).read_text())))))
            self.bound = None
        runs = []
        for index, command in enumerate(commands):
            call_id = turn if index == 0 else str(uuid4())
            call = dict(type="response_item", payload=dict(type="function_call", call_id=call_id,
                        name="exec_command", arguments=json.dumps({"cmd": command})))
            output = dict(type="response_item", payload=dict(type="function_call_output", call_id=call_id,
                          output=json.dumps({"exit_code": 0, "output": self.content})))
            self.append(self.child, call, output)
            log = self.root / (call_id + ".jsonl")
            self.append(log, call, output)
            runs.append(dict(command=command, agent_id=self.agent, exit_code=0,
                             path=log.name, sha256=records.digest(log.read_bytes())))
        self.append(self.child, *extra_calls, dict(type="event_msg", payload=dict(type="task_complete", turn_id=turn,
                                      last_agent_message=terminal)))
        return runs

    def configured(self):
        path = preferences.preference_path("codex")
        path.parent.mkdir(parents=True, exist_ok=True)
        document = preferences.empty_document("codex")
        document["projects"][str(self.root)] = dict(defaults={"model": "example-1"},
            agents={"xy-apple": dict(effort="high")})
        path.write_text(json.dumps(document))
        proposal = self.cli("propose", task=dict(self.spec, role="xy-apple"))
        self.cli("authorize", decision=pm_decision(proposal))

    def feedback(self):
        return preferences.read_feedback("codex", "xy-apple", self.root)

    def test_outstanding_process_keeps_exclusive_resource_until_confirmed_release(self):
        self.spec.update(locks=["ddl:board", "development-db"])
        self.start_worker()
        guard, = write_guard.view(self.root)
        self.assertEqual(["ddl:board"], guard["locks"])
        (self.workspace / "board").write_text("board")
        call = dict(type="response_item", payload=dict(type="function_call", name="exec_command",
                    call_id="aux", arguments=json.dumps(dict(cmd="background"))))
        running = dict(type="response_item", payload=dict(type="function_call_output", call_id="aux",
                       output=json.dumps(dict(session_id=42, output="running"))))
        self.finish("DELIVERED", extra_calls=[call, running])
        self.cli("deliver", auto_evidence=True)
        row, = self.cli("view")["tasks"]
        self.assertEqual(("stopping", "awaiting_qa"), (row["status"], row["recorded_status"]))
        self.assertEqual([guard], write_guard.view(self.root))
        self.finish("STOPPED")
        for options in ({}, {"release": dict(marker="stale", evidence="exited")},
                        {"release": dict(marker=self.marker, evidence=" ")}):
            with self.subTest(options=options), self.assertRaises(TaskGraphError):
                self.cli("stop", **options)
            self.assertEqual([guard], write_guard.view(self.root))
        self.cli("stop", release=dict(marker=self.marker, evidence="Host confirmed process 42 exited"))
        self.assertFalse(write_guard.view(self.root))
        self.assertEqual("awaiting_qa", self.cli("view")["tasks"][0]["status"])
        with session_flow._plan(self.root, self.pm, write=False) as (state, _):
            task = state["tasks"]["A"]
            self.assertEqual(self.marker, task["releases"][-1]["marker"])
            run, = task["delivery"]["runs"]
            self.assertEqual(run["sha256"], records.digest(Path(run["path"]).read_bytes()))



    def prepare_ui_delivery(self):
        (self.root / "mock.html").write_text("<main>approved</main>")
        proposal = self.cli("propose", task=dict(self.spec, role="xy-web", ui="accepted_prototype", prototype="mock.html"))
        user_turn(self.home, self.root, self.pm, "验收原型并按方案开发")
        self.cli("authorize", decision=pm_decision(proposal))
        bound = self.launch("web")
        self.assertIn("xy-ui-design", [Path(p).parent.name for p in bound["instructions"]["skill_files"]])
        (self.workspace / "board").write_text("board")
        runs = self.finish("DELIVERED", extra_reads=[str(self.workspace / "mock.html")])
        return runs

    def test_ui_delivery_requires_the_original_accepted_page(self):
        runs = self.prepare_ui_delivery()
        page = self.workspace / "mock.html"
        page.write_text("different design")
        with self.assertRaises(TaskGraphError):
            self.cli("deliver", runs=runs)
        self.assertFalse((self.root / "board").exists())

    def test_ui_delivery_with_unchanged_approved_page(self):
        runs = self.prepare_ui_delivery()
        self.assertEqual("awaiting_qa", self.cli("deliver", runs=runs)["status"])

    def test_diamond_verification_is_local_to_one_snapshot(self):
        tasks, previous = {}, []
        for level in range(8):
            names = [str(level) + suffix for suffix in ("a" if level in (0, 7) else "ab")]
            for name in names:
                tasks[name] = dict(id=name, revision=1, generation=1, status="accepted", dependencies=previous)
            previous = names
        with patch.object(session_flow, "_verify") as verify, \
                patch("lib.harness.qa.session_delivery.current", return_value=True) as current:
            checked = {}
            for task in reversed(list(tasks.values())):
                self.assertTrue(session_flow._valid(self.root, self.pm, tasks, task, checked))
            self.assertEqual(14, verify.call_count)
            current.return_value = False
            self.assertFalse(session_flow._valid(self.root, self.pm, tasks, tasks["7a"]))

    def test_single_writer_dispatch_returns_parent_to_intake(self):
        self.configured()
        bound = self.launch("writer", contract=True, codex_resume=True,
                            native_fields=["fork_turns", "task_name", "model", "reasoning_effort"])
        for phase in ("probe", "dispatch"):
            turn = session_flow.parallel_turn(self.root, self.pm, [phase, "A"], native_events=True)
            text = turn["input"][0]["text"]
            self.assertIn("client receives completion events", text)
            self.assertIn(self.agent, text)
            self.assertNotIn("sandboxPolicy", turn)
            self.assertEqual(phase == "dispatch", "activation_file" in text)
        path = Path(bound["instructions"]["activation_file"])
        path.write_text("replaced")
        with self.assertRaisesRegex(TaskGraphError, "handoff changed"):
            session_flow.parallel_turn(self.root, self.pm, ["dispatch", "A"])
        self.assertFalse(write_guard.view(self.root))

    def test_parallel_turn_duplicate_and_failed_preflight_emit_no_parent_turn(self):
        self.configured()
        self.launch("writer", native_fields=["agent_type", "fork_turns", "model", "reasoning_effort"])
        with patch.object(session_flow.host_dispatch, "codex_turn") as turn:
            for args in (["probe", "A", "A"], ["probe", "A", "missing"]):
                with self.subTest(args=args), self.assertRaises(TaskGraphError):
                    session_flow.parallel_turn(self.root, self.pm, args)
                turn.assert_not_called()
            with self.assertRaises(TaskGraphError):
                session_flow.parallel_turn(self.home, self.pm, ["probe", "A", "B"])
            turn.assert_not_called()
        self.assertFalse(write_guard.view(self.root))

    def test_codex_resume_launch_uses_managed_workspace_and_cli_arguments(self):
        self.configured()
        fields = ["fork_turns", "model", "reasoning_effort", "task_name"]
        start = self.cli("start", capacity={"host_available_subagents": 1},
                         native_fields=fields, codex_resume=True)
        workspace = Path(start["workspace"])
        self.assertFalse(workspace.is_relative_to(self.root))
        self.assertTrue(workspace.is_dir())
        self.assertTrue(start["codex_resume"])
        self.assertEqual(["--cd", str(workspace), "resume", self.owner], start["cli_arguments"])
        self.assertNotIn("workspace_arguments", start)

    def test_resident_dispatch_binds_pm_identity_without_polling(self):
        self.configured()
        fields = ["fork_turns", "model", "reasoning_effort", "task_name"]
        with self.assertRaises(TaskGraphError):
            self.cli("start", native_fields=fields, native_events=True, capacity={"host_available_subagents": 1})
        launch = self.cli("start", native_fields=fields, codex_resume=True,
                          native_events=True, capacity={"host_available_subagents": 1})
        prompt = launch["app_server_turn"]["input"][0]["text"]
        self.assertIn("client receives completion events", prompt)
        self.assertIn(launch["marker"], prompt)
        self.assertEqual("starting", self.cli("view")["tasks"][0]["status"])
        agent = "/root/" + launch["task_name"]
        with self.assertRaisesRegex(TaskGraphError, "child thread"):
            self.cli("bind", agent=agent, thread=self.owner)
        bound = self.cli("bind", agent=agent, thread=str(uuid4()))
        self.assertEqual(dict(source="pm", agent=agent), bound["runtime"])
        self.assertFalse(write_guard.view(self.root))

    def test_event_option_only_affects_resident_codex_dispatch(self):
        for mode, action in [("read", "session-view"), ("write", "session-bind"),
                             ("write", "session-stop"), ("write", "session-close")]:
            with self.subTest(action=action), self.assertRaises(ValueError):
                harness_cli.main(self.root, {"host": "codex"}, mode, ["--native-events", action])
        with self.assertRaises(ValueError):
            harness_cli.main(self.root, {"host": "claude"}, "write", ["--native-events", "session-start"])

    def test_automatic_stop_needs_current_child_and_exact_generation(self):
        self.spec.update(locks=["ddl:board"])
        self.start_worker()
        guards = write_guard.view(self.root)
        self.assertTrue(guards)
        initial = self.child.read_bytes()
        for text in ("", "STOPPED another", "Stopped " + self.marker, "DELIVERED " + self.marker):
            with self.subTest(text=text):
                self.child.write_bytes(initial)
                self.finish(text)
                with self.assertRaises(TaskGraphError):
                    self.cli("stop")
                self.assertEqual(guards, write_guard.view(self.root))
        self.child.write_bytes(initial)
        self.finish("STOPPED")
        self.cli("stop")
        self.assertFalse(write_guard.view(self.root))

    def test_independent_review_rejects_writer_agent_or_thread(self):
        self.start_worker()
        writer = self.cli("view")["tasks"][0]["binding"]
        (self.workspace / "board").write_text("board")
        runs = self.finish("DELIVERED")
        self.cli("deliver", runs=runs)
        self.cli("start", capacity={"host_available_subagents": 1})
        for agent, thread in ((writer["agent"], str(uuid4())), ("/root/qa", writer["thread"])):
            with self.subTest(agent=agent), self.assertRaises(TaskGraphError):
                self.cli("bind", agent=agent, thread=thread)
        self.assertEqual("starting", self.cli("view")["tasks"][0]["status"])
        self.cli("bind", agent="/root/qa", thread=str(uuid4()))
        with self.assertRaises(TaskGraphError):
            self.cli("review", verdict="PASS", runs=runs, report={"agent": writer["agent"]})
        self.assertEqual("reviewing", self.cli("view")["tasks"][0]["status"])


    def test_structured_acceptance_and_reviewer_failure_routing_keep_member_identity(self):
        from lib.harness.qa import session_acceptance
        text = "核对 //server/share 和 A/B，保持原序；不拆分技术名词"
        raw = dict(self.spec, acceptance=text)
        self.assertEqual([text], session_acceptance.admit(raw)["acceptance_items"])
        items = ["核对 //server/share 和 A/B", "保持原序"]
        frozen = session_acceptance.admit(dict(raw, acceptance_items=items))
        self.assertEqual(items, frozen["acceptance_items"])
        first = dict(frozen, id="A", acceptance_items=[items[0]])
        second = dict(frozen, id="B", paths=["details"], commands=["cat details"], acceptance_items=[items[1]])
        job = dict(members=[dict(scope=first), dict(scope=second)], commands=["cat board", "cat details"])
        rows = [dict(task_id="A", item=items[0], verdict="PASS", finding="原件一致", run_index=0,
                     uncovered_reason=""),
                dict(task_id="B", item=items[1], verdict="UNCOVERED", finding="", run_index=None,
                     uncovered_reason="缺少原件")]

        def classify(result):
            return session_acceptance.rejection(job, dict(finding="SKILL_EVIDENCE " + json.dumps(
                dict(acceptance_results=result), ensure_ascii=False)))

        self.assertEqual("evidence_gap", classify(rows))
        self.assertEqual("review_rejected", classify(rows[::-1]))
        self.assertEqual("review_rejected", classify([rows[0], dict(rows[1], verdict="FAIL")]))
        defect = dict(rows[1], verdict="FAIL", finding="实际输出顺序反转", uncovered_reason="", run_index=1)
        self.assertEqual("implementation_defect", classify([rows[0], defect]))
        for invalid in ({k: v for k, v in rows[1].items() if k != "uncovered_reason"},
                        dict(rows[1], uncovered_reason=" "), dict(rows[1], run_index=1),
                        dict(defect, run_index=0), dict(defect, run_index=False), dict(defect, finding=" ")):
            with self.subTest(row=invalid):
                self.assertEqual("review_rejected", classify([rows[0], invalid]))
        self.assertEqual("review_rejected", classify([dict(rows[0], run_index=1), defect]))
        self.assertEqual("review_rejected", classify([dict(rows[0], finding=""), rows[1]]))
        self.assertEqual("review_rejected", session_acceptance.rejection(job, {"finding": ""}))

    def test_codex_resume_rejects_cwd_or_missing_task_name(self):
        self.configured()
        for fields in (["fork_turns", "model", "reasoning_effort"],
                       ["fork_turns", "model", "reasoning_effort", "task_name", "cwd"]):
            with self.subTest(fields=fields), self.assertRaisesRegex(TaskGraphError, "Codex CLI resume"):
                self.cli("start", capacity={"host_available_subagents": 1},
                         native_fields=fields, codex_resume=True)
        self.assertFalse(write_guard.view(self.root))

    def test_codex_task_contract_supplies_default_agent(self):
        self.configured()
        reply = self.launch("ignored", contract=True, infer=True,
                            native_fields=["fork_turns", "model", "reasoning_effort", "task_name"])
        self.assertIn("activation", reply)

    def test_script_header_accepts_only_known_text_shapes(self):
        for header in ("Script completed", "Script running with cell ID cell:build\nWall time 1.0 seconds\nOutput:\n"):
            typed = dict(type="input_text", text=header)
            legacy = dict(text=header)
            for output in (header, [typed], [legacy], [typed, dict(type="input_image", image_url="image")]):
                with self.subTest(output=output):
                    self.assertEqual(header, dispatch_contract._script_header(output))
            for output in (None, "", 1, typed, [], [header], [None], [[typed]], [{}],
                           [dict(type="input_text")], [dict(text="")], [dict(text=None)], [dict(text=1)],
                           [dict(type="input_text", text="")], [dict(type="input_text", text=[])],
                           [dict(type=None, text=header)], [dict(type="text", text=header)],
                           [dict(type="input_image", text=header)], [dict(legacy, image_url="image")],
                           [dict(typed, extra=None)], [dict(type="input_image", image_url="image"), typed]):
                with self.subTest(output=output):
                    self.assertEqual("", dispatch_contract._script_header(output))

    def test_legacy_script_headers_keep_wait_chain_and_receipt_boundaries(self):
        from lib.harness.dispatch.native_tools import validate_transcript_pair

        def row(kind, cid, **fields):
            return dict(type="response_item", payload=dict(type=kind, call_id=cid, **fields))

        header = "Script running with cell ID cell:build\nWall time 1.0 seconds\nOutput:\n"
        call = row("custom_tool_call", "build", name="exec", input='text(await tools.exec_command({cmd:"build"}))')
        yielded = row("custom_tool_call_output", "build", output=[dict(text=header)])
        wait = row("function_call", "progress", name="wait", arguments=json.dumps(dict(cell_id="cell:build")))
        progress = row("function_call_output", "progress", output=[dict(text=header)])
        final_wait = row("function_call", "final", name="wait", arguments=json.dumps(dict(cell_id="cell:build")))
        data = dict(type="input_text", text=json.dumps(dict(exit_code=0, output="done")))
        terminal = dict(type="input_text", text="Script completed")
        for block in (terminal, dict(text="Script completed")):
            final = row("function_call_output", "final", output=[block, data])
            events = [call, yielded, wait, progress, final_wait, final]
            before = records.json_digest(events)
            original_call, result = dispatch_contract.join_codex_waits(events)
            self.assertIs(call, original_call)
            self.assertEqual(events[1:], result["native_wait_chain"])
            self.assertEqual([block, data], result["payload"]["output"])
            self.assertEqual(before, records.json_digest(events))
            if block == terminal:
                assert_native_facts("codex", [original_call, result])
                validate_transcript_pair(dict(command="build"), original_call, result, "/tmp")
            else:
                with self.assertRaises(TaskGraphError):
                    assert_native_facts("codex", [original_call, result])
                with self.assertRaises(TaskGraphError):
                    validate_transcript_pair(dict(command="build"), original_call, result, "/tmp")

        for block in (dict(type="input_image", text="Script completed"), dict(terminal, extra=None),
                      dict(text="Script completed", image_url="image")):
            final = row("function_call_output", "final", output=[block, data])
            joined = dispatch_contract.join_codex_waits([call, yielded, wait, progress, final_wait, final])
            with self.subTest(block=block), self.assertRaises(TaskGraphError):
                native_tools.select_receipts(joined, ["build"])

    def test_parallel_exit_and_file_change_protect_resources_independently(self):
        def event(phase, kind, key, **fields):
            return dict(type="event_msg", payload=dict(type="item_" + phase,
                        item=dict(type=kind, id=key, **fields)))

        def process(pid, code):
            return [event("started", "CommandExecution", pid, process_id=pid, status="in_progress"),
                    event("completed", "CommandExecution", pid, process_id=pid, exit_code=code,
                          status="failed" if code else "completed")]

        first, failed = process("one", 0), process("two", 128)
        change = event("started", "FileChange", "edit")
        pending = [first[0], failed[0], change, first[1]]
        facts = dispatch_contract.native_event_settlement("codex", pending)
        self.assertEqual({"edit", "two"}, set(facts.unresolved))
        self.assertTrue(facts.write_risk)
        for status in ("completed", "failed"):
            done = event("completed", "FileChange", "edit", status=status)
            for rows in ([done, failed[1]], [failed[1], done]):
                facts = assert_native_facts("codex", pending + rows)
                self.assertEqual(status == "completed", facts.changed_files)
        for bad in (event("completed", "CommandExecution", "two", process_id="other",
                          status="completed", exit_code=0),
                    event("completed", "CommandExecution", "two", process_id="two",
                          status="completed", exit_code=False)):
            with self.assertRaises(TaskGraphError):
                assert_native_facts("codex", [failed[0], bad])

    def test_process_exit_does_not_settle_a_later_reused_session(self):
        def launch(cid):
            return [dict(type="response_item", payload=dict(type="function_call", name="exec_command",
                         arguments=json.dumps(dict(cmd="build")), call_id=cid)),
                    dict(type="response_item", payload=dict(type="function_call_output", call_id=cid,
                         output=json.dumps(dict(session_id=42, output="building"))))]

        def exit_event(key):
            return dict(type="event_msg", payload=dict(type="item_completed", item=dict(
                        type="CommandExecution", id=key, process_id="42", status="completed", exit_code=0)))

        first = launch("first") + [exit_event("one")]
        later = first + launch("later")
        self.assertEqual({"later"}, set(dispatch_contract.native_event_settlement("codex", later).unresolved))
        complete = later + [exit_event("two")]
        assert_native_facts("codex", complete)
        with self.assertRaises(TaskGraphError):
            native_tools.select_receipts(complete, ["build"])


    def test_codex_start_contract_explicit_agent_binds(self):
        self.configured()
        reply = self.launch("ignored", contract=True,
                            native_fields=["fork_turns", "model", "reasoning_effort", "task_name"])
        self.assertIn("activation", reply)

    def test_auto_capture_checks_child_workspace_after_pm_binding(self):
        self.configured()
        self.launch("ignored", contract=True, context_cwd=str(self.home),
                    native_fields=["fork_turns", "model", "reasoning_effort", "task_name"])
        (self.workspace / "board").write_text("board")
        self.finish("DELIVERED")
        with self.assertRaisesRegex(TaskGraphError, "workspace"):
            self.cli("deliver", auto_evidence=True)
        self.assertFalse((self.root / "board").exists())

    def test_injected_apple_preferences_and_private_feedback(self):
        self.configured()
        reply = self.launch("apple", native_fields=["fork_turns", "model", "reasoning_effort"])
        self.assertIn("xy-apple | codex | injected", reply["activation"])
        self.assertEqual("awaiting_result", self.feedback()["reason"])
        (self.workspace / "board").write_text("board")
        runs = self.finish("DELIVERED", model="example-1", effort="high")
        self.assertEqual("unverified", self.cli("deliver", runs=runs)["feedback"])
        row = self.feedback()
        self.assertEqual(("unverified", "injected", "example-1", "high"),
                         (row["status"], row["mode"], row["requested_model"], row["requested_effort"]))
        self.assertFalse(row["skills_read"])
        self.assertFalse(row["role_verified"])
        self.assertNotIn(self.owner, json.dumps(row))
        self.assertNotIn(str(self.root), json.dumps(row))
        self.assertIsNone(preferences.read_feedback("codex", "xy-qa", self.root))
        other = self.home / "other"
        other.mkdir()
        self.assertIsNone(preferences.read_feedback("codex", "xy-apple", other))

    def test_missing_runtime_metadata_does_not_certify_preferences(self):
        self.configured()
        self.launch("apple", native_fields=["fork_turns", "model", "reasoning_effort"])
        (self.workspace / "board").write_text("board")
        result = self.cli("deliver", runs=self.finish("DELIVERED", model="example-1"))
        self.assertEqual("awaiting_qa", result["status"])
        self.assertEqual("unverified", self.feedback()["status"])
        self.assertIsNone(self.feedback()["effort"])
        self.assertEqual("board", (self.root / "board").read_text())
        self.assertFalse(write_guard.view(self.root))

    def test_optional_effort_falls_back_without_losing_role_or_model(self):
        self.configured()
        reply = self.launch("apple", native_fields=["fork_turns", "model"])
        self.assertIn("xy-apple | codex | injected", reply["activation"])
        profile = self.cli("view")["tasks"][0]["binding"]["profile"]
        self.assertEqual(["effort"], profile["host_defaults"])
        self.assertEqual(dict(fork_turns="none", model="example-1"), profile["native_arguments"])

    def test_missing_host_capabilities_prevent_reservation(self):
        self.configured()
        for opts in [dict(isolated_workspace=False), dict(mode="named"), dict(strict_preferences=True, native_fields=["fork_turns", "model"]),
                     dict(native_fields=["model", "reasoning_effort"])]:
            with self.assertRaises(TaskGraphError):
                self.cli("start", capacity=dict(host_available_subagents=1),
                         **{"native_fields": ["fork_turns", "model", "reasoning_effort"], **opts})
            self.assertEqual("capability", self.feedback()["reason"])
            self.assertEqual(["A"], self.cli("view")["ready"])
        self.assertFalse(write_guard.view(self.root))

    def test_feedback_cannot_overwrite_link_or_roll_back_delivery(self):
        self.configured()
        self.launch("apple", native_fields=["fork_turns", "model", "reasoning_effort"])
        path = preferences.feedback_path("codex", "xy-apple", self.root)
        original = self.home / "keep"
        original.write_text("safe")
        path.unlink()
        path.symlink_to(original)
        (self.workspace / "board").write_text("board")
        reply = self.cli("deliver", runs=self.finish("DELIVERED", model="example-1", effort="high"))
        self.assertEqual("unavailable", reply["feedback"])
        self.assertEqual("awaiting_qa", reply["status"])
        self.assertEqual("safe", original.read_text())
        with self.assertRaises(ValueError):
            self.feedback()

    def test_external_source_is_not_claimed_as_verified_by_handoff(self):
        path = self.home / "local skills" / "project-review" / "SKILL.md"
        path.parent.mkdir(parents=True)
        path.write_text("---\nname: project-review\n---\nInspect local layout constraints.\n")
        self.spec.update(skill_sources={"project-review": dict(path=str(path),
                         sha256=records.digest(path.read_bytes()))})
        proposal = self.cli("propose", task=self.spec)
        self.assertEqual("ordinary", proposal["decision_kind"])
        self.cli("authorize", decision=pm_decision(proposal))
        reply = self.launch("worker", native_fields=["fork_turns"])
        self.assertNotIn(str(path), reply["instructions"]["skill_files"])
        (self.workspace / "board").write_text("board")
        self.cli("deliver", runs=self.finish("DELIVERED", extra_reads=[str(path)]))
        record = preferences.read_feedback("codex", "xy-backend", self.root)
        self.assertEqual([], record["supplemental_read"])
        self.assertNotIn("project-review", record["skill_sources"])
        self.assertNotIn(str(path), json.dumps(record))

    def test_missing_required_and_optional_skills_have_different_effects(self):
        self.spec.update(required_skills=["absent"], supplemental_skills=["optional"])
        proposal = self.cli("propose", task=self.spec)
        self.cli("authorize", decision=pm_decision(proposal))
        with self.assertRaises(TaskGraphError):
            self.launch("worker")
        report = preferences.read_feedback("codex", "xy-backend", self.root)
        self.assertEqual(("blocked", "absent"), (report["status"], report["missing_skill"]))
        self.assertFalse(write_guard.view(self.root))
        self.assertEqual(["A"], self.cli("view")["ready"])

    def start_worker(self):
        proposal = self.cli("propose", task=self.spec)
        self.cli("authorize", decision=pm_decision(proposal))
        self.launch("worker")

    def test_optional_absence_does_not_prevent_binding(self):
        self.spec.update(supplemental_skills=["optional"])
        self.start_worker()
        report = preferences.read_feedback("codex", "xy-backend", self.root)
        self.assertEqual(["optional"], report["optional_unavailable"])
        self.assertEqual("writing", self.cli("view")["tasks"][0]["status"])

    def test_separate_skill_handoffs_and_independent_acceptance_report(self):
        self.spec.update(required_skills=["xy-mobile-ui"], qa_required_skills=["xy-code-standards"],
                         audit_surfaces=["concurrency"], skill_commands={"xy-mobile-ui": "cat board"})
        proposal = self.cli("propose", task=self.spec)
        self.cli("authorize", decision=pm_decision(proposal))
        worker = self.launch("worker", native_fields=["fork_turns"])
        self.assertIn("xy-mobile-ui", worker["activation"])
        (self.workspace / "board").write_text("board")
        runtime = self.cli("deliver", runs=self.finish("DELIVERED"))["runtime"]
        self.assertEqual("pm", runtime["source"])
        self.assertEqual({"xy-mobile-ui": "cat board"}, worker["scope"]["skill_commands"])
        reviewer = self.launch("reviewer")
        self.assertIn("xy-code-standards", reviewer["activation"])
        reviewed = self.cli("review", verdict="PASS", runs=self.finish("PASS"))["runtime"]
        self.assertIn("concurrency", reviewed["report"]["covered_audit_surfaces"])
        with session_flow._plan(self.root, self.pm, write=True) as (state, save):
            state["tasks"]["A"]["reviewer_runtime"]["report"]["acceptance_results"] = []
            save()
        self.assertEqual("recheck_required", self.cli("view")["tasks"][0]["status"])

    def start_review(self):
        self.start_worker()
        (self.workspace / "board").write_text("board")
        self.cli("deliver", runs=self.finish("DELIVERED"))
        self.launch("reviewer")

    def test_interrupted_review_requires_fresh_completed_turn(self):
        self.start_review()
        turn = str(uuid4())
        self.append(self.child,
                    dict(type="event_msg", payload=dict(type="task_started", turn_id=turn)),
                    dict(type="event_msg", payload=dict(type="turn_aborted", turn_id=turn,
                                                        reason="interrupted")))
        with session_flow._plan(self.root, self.pm, write=False) as (state, _):
            binding = state["tasks"]["A"]["binding"]
        with self.assertRaisesRegex(TaskGraphError, "no complete child report"):
            session_native.observe(self.root, self.pm, binding, "PASS")
        self.assertEqual("accepted", self.cli("review", verdict="PASS", runs=self.finish("PASS"))["status"])

    def test_false_reviewer_claim_is_not_accepted(self):
        self.start_review()
        runs = self.finish("PASS", report={"agent": "/root/worker"})
        with self.assertRaisesRegex(TaskGraphError, "different agent"):
            self.cli("review", verdict="PASS", runs=runs)
        self.assertEqual("reviewing", self.cli("view")["tasks"][0]["status"])

    def consultation(self):
        (self.root / "board").write_text("board")
        return dict(id="A", revision=1, goal="星河看板", solution="比较展示布局", acceptance="核对现状和取舍",
                    role="xy-uiux", surface_kind="design_ui", solution_consultation=True,
                    task_type="read_only", workflow_level="Full", inputs=["board"], paths=[], commands=[])

    def test_consultation_needs_implementation_and_read_only_scope(self):
        spec = self.consultation()
        user_turn(self.home, self.root, self.pm, "现在 UI 风格还不够精致，帮我分析一下星河看板怎么优化")
        proposal = self.cli("propose", task=spec)
        self.cli("authorize", decision=pm_decision(proposal))
        bound = self.launch("consultant")
        self.assertIn("xy-ui-design", bound["activation"])
        self.assertFalse(write_guard.view(self.root))
        report = dict(facts=["board:1 shows board"], options=["Keep title"], tradeoffs=["No status"])
        self.finish("CONSULTATION " + json.dumps(report) + "\nCONSULTED")
        with self.assertRaises(TaskGraphError):
            self.cli("deliver", runs=[])
        result = self.cli("consult")
        self.assertEqual("consulted", result["status"])
        self.assertEqual(self.agent, result["runtime"]["agent"])
        self.assertEqual(report, result["runtime"]["consultation"])
        self.assertEqual(report, self.cli("view")["tasks"][0]["consultation"])
        self.assertEqual("board", (self.root / "board").read_text())
        (self.root / "board").write_text("changed")
        self.assertEqual("queued", self.cli("retry")["status"])

    def test_consultation_external_skill_pins_selected_source(self):
        spec = self.consultation()
        path = self.home / "project-review" / "SKILL.md"
        path.parent.mkdir()
        path.write_text("---\nname: project-review\n---\nInspect layout.\n")
        spec["skill_sources"] = {"project-review": dict(path=str(path), sha256=records.digest(path.read_bytes()))}
        user_turn(self.home, self.root, self.pm, "按外部规范只读分析星河看板")
        proposal = self.cli("propose", task=spec)
        self.assertEqual("ordinary", proposal["decision_kind"])
        self.assertEqual(spec["skill_sources"], proposal["scope"]["skill_sources"])
        self.cli("authorize", decision=pm_decision(proposal))
        self.assertEqual([], self.launch("consultant")["scope"]["paths"])
        with self.assertRaises(TaskGraphError):
            self.cli("deliver", runs=[])

    def test_bound_review_packet_cannot_replace_original_writer_transcript(self):
        self.check_review_packet_original(read_original=True)

    def check_review_packet_original(self, *, read_original):
        self.start_worker()
        (self.workspace / "board").write_text("board")
        original = self.finish("DELIVERED")
        self.cli("deliver", runs=original)
        reply = self.launch("reviewer", contract=True, compact_review=True, codex_resume=True,
                            native_fields=["agent_type", "fork_turns", "task_name"])
        packet = Path(reply["instructions"]["review_packet"])
        body = packet.read_bytes()
        transcript = self.root / original[0]["path"]
        runs = self.finish("PASS", extra_reads=[str(transcript)] if read_original else [])
        backup = transcript.with_suffix(".retained")
        transcript.rename(backup)
        with self.assertRaises(TaskGraphError):
            self.cli("review", verdict="PASS", runs=runs)
        self.assertEqual(packet.read_bytes(), body)
        self.assertEqual("reviewing", self.cli("view")["tasks"][0]["status"])
        backup.rename(transcript)
        self.assertEqual("accepted", self.cli("review", verdict="PASS", runs=runs)["status"])

    def test_pm_records_independent_originals_without_host_history(self):
        """Run both checks locally and encode their distinct results as host-format fixtures."""
        self.parent.unlink()
        proposal = self.cli("propose", task=self.spec)
        self.cli("authorize", decision=dict(source="fixture-request", kind="ordinary", outcome="approve",
                                            quote="请实现星河看板", scope=proposal["digest"]))

        def check(agent):
            start = self.cli("start", capacity={"host_available_subagents": 1})
            self.cli("bind", agent=agent)
            workspace = Path(start["workspace"])
            if start["kind"] == "writer":
                (workspace / "board").write_text("board")
            output = subprocess.check_output(["cat", "board"], cwd=workspace, text=True)
            self.assertEqual("board", output)
            cid = str(uuid4())
            path = self.root / (cid + ".jsonl")
            self.append(path, dict(type="response_item", payload=dict(type="function_call",
                        name="exec_command", call_id=cid, arguments=json.dumps(dict(cmd="cat board")))),
                        dict(type="response_item", payload=dict(type="function_call_output", call_id=cid,
                        output=json.dumps(dict(exit_code=0, output=output)))))
            return dict(command="cat board", agent_id=agent, exit_code=0, path=path.name,
                        sha256=records.digest(path.read_bytes()))

        writer = check("/root/worker")
        self.cli("deliver", runs=[writer])
        reviewer = check("/root/audit")
        report = dict(agent=reviewer["agent_id"], verdict="PASS", acceptance_results=[
            dict(task_id="A", item="检查结果", verdict="PASS", finding="cat board returned board",
                 uncovered_reason="", run_index=0)])
        replay = self.root / "copy.jsonl"
        replay.write_bytes((self.root / writer["path"]).read_bytes())
        copied = dict(writer, path=replay.name, agent_id=reviewer["agent_id"])
        with self.assertRaisesRegex(TaskGraphError, "independently"):
            self.cli("review", verdict="PASS", report=report, runs=[copied])
        self.assertEqual("reviewing", self.cli("view")["tasks"][0]["status"])
        result = self.cli("review", verdict="PASS", report=report, runs=[reviewer])
        self.assertEqual("accepted", result["status"])
        self.assertEqual("pm", result["runtime"]["source"])
        self.assertFalse(list(self.logs.rglob("*.jsonl")))

    def test_native_session_round_trip(self):
        self.codex_round_trip()
        (self.root / "board").write_text("changed")
        self.assertEqual("recheck_required", session_flow.view(self.root, self.pm, recheck=True)["tasks"][0]["status"])
        self.assertFalse(write_guard.view(self.root))

    def codex_round_trip(self):
        self.assertEqual([], self.cli("view")["tasks"])
        proposal = self.cli("propose", task=self.spec)
        self.cli("authorize", decision=pm_decision(proposal))
        self.launch("worker")
        (self.workspace / self.filename).write_text(self.content)
        fresh = self.finish("DELIVERED")
        with self.assertRaises(TaskGraphError):
            self.cli("deliver", runs=[dict(fresh[0], sha256="0" * 64)])
        self.assertFalse((self.root / self.filename).exists())
        self.cli("deliver", runs=fresh)
        self.launch("reviewer")
        runs = self.finish("PASS")
        self.cli("review", verdict="PASS", runs=runs)
        self.cli("close", controlled_document_projection=NO_DOCS)
        self.assertEqual("closed", self.cli("view")["tasks"][0]["status"])
        self.assertEqual((self.root / self.filename).read_text(), self.content)
        self.assertFalse(write_guard.view(self.root))

    def test_protected_exception_through_landing_and_review(self):
        from tests.harness.dispatch.test_session_protected import protected_task
        spec = dict(self.spec, **protected_task(self.root), inputs=["board"])
        (self.root / "board").write_text("board")
        spec["commands"] = spec["standards_exceptions"][0]["verification_commands"] = ["cat board"]
        proposal = self.cli("propose", task=spec)
        self.assertEqual("protected", proposal["decision_kind"])
        with self.assertRaises(TaskGraphError):
            self.cli("authorize")
        quote = "同意按提案中的例外修改上游代码并执行指定验证"
        user_turn(self.home, self.root, self.pm, quote)
        decision = dict(source="user-turn-2", kind="protected", outcome="approve",
                        scope=proposal["digest"], quote=quote)
        with self.assertRaises(TaskGraphError):
            self.cli("authorize", decision=dict(decision, scope="0" * 64))
        self.cli("authorize", decision=decision)
        self.launch("worker")
        self.assertFalse(write_guard.view(self.root))
        (self.workspace / "src").mkdir(exist_ok=True)
        (self.workspace / "src/api.py").write_text("patch")
        self.cli("deliver", runs=self.finish("DELIVERED"))
        self.assertEqual("patch", (self.root / "src/api.py").read_text())
        self.launch("reviewer")
        self.assertTrue((self.workspace / "docs/STANDARDS.md").is_file())
        self.cli("review", verdict="PASS", runs=self.finish("PASS"))
        self.cli("close", controlled_document_projection=NO_DOCS)
        self.assertFalse(write_guard.view(self.root))

    def test_lost_reviewer_evidence_keeps_current_delivery(self):
        self.start_review()
        runs = self.finish("PASS")
        self.cli("review", verdict="PASS", runs=runs)
        (self.root / runs[0]["path"]).rename(self.home / "archived.jsonl")
        self.assertEqual("awaiting_qa", self.cli("retry")["status"])
        self.launch("newreview")
        self.assertFalse(write_guard.view(self.root))
        current = self.finish("PASS")
        (self.root / "replayed.jsonl").write_bytes((self.home / "archived.jsonl").read_bytes())
        replay = dict(runs[0], path="replayed.jsonl", agent_id=self.agent)
        binding = self.cli("view")["tasks"][0]["binding"]
        _, events, _ = session_native.native_generation.read(self.root, self.pm, binding)
        self.assertFalse(compare_capture(self.root, dict(runs=[replay]), events, cwd=str(self.workspace)))
        with self.assertRaises(TaskGraphError):
            self.cli("review", verdict="PASS", runs=[dict(replay, agent_id=runs[0]["agent_id"])])
        with self.assertRaisesRegex(TaskGraphError, "previous execution"):
            self.cli("review", verdict="PASS", runs=[replay])
        self.cli("review", verdict="PASS", runs=current)
        self.cli("close", controlled_document_projection=NO_DOCS)

    def test_fresh_reverification_never_takes_over_another_session(self):
        (self.root / "board").write_text("board")
        owner = "retired-session"
        write_guard.acquire(self.root, owner, ["board"])
        guards = write_guard.view(self.root)
        spec = dict(id="A", revision=1, goal="星河看板", solution="复核现有内容", acceptance="检查结果",
                    paths=[], inputs=["board"], commands=["cat board"], reverify=True)
        with self.assertRaises(TaskGraphError):
            self.cli("propose", task=dict(spec, paths=["board"]))
        proposal = self.cli("propose", task=spec)
        self.assertEqual("ordinary", proposal["decision_kind"])
        self.cli("authorize", decision=pm_decision(proposal))
        self.launch("independent")
        self.assertEqual("reviewing", self.bound["status"])
        runs = self.finish("PASS")
        self.cli("review", verdict="PASS", runs=runs)
        self.assertEqual("reverified", self.cli("view")["tasks"][0]["status"])
        with session_flow._plan(self.root, self.pm, write=False) as (state, _):
            self.assertFalse(session_flow._dependencies(self.root, self.pm, state["tasks"], {"dependencies": ["A"]}))
        with self.assertRaises(TaskGraphError):
            self.cli("deliver", runs=runs)
        with self.assertRaises(TaskGraphError):
            self.cli("close", controlled_document_projection=NO_DOCS)
        (self.root / runs[0]["path"]).rename(self.home / "retired.jsonl")
        self.assertEqual("queued", self.cli("retry")["status"])
        self.launch("fresh")
        self.assertIn("xy-qa-review", self.bound["activation"])
        reviewed = self.cli("review", verdict="PASS", runs=self.finish("PASS"))
        self.assertEqual("reverified", reviewed["status"])
        (self.root / "board").write_text("new input")
        self.assertEqual("queued", self.cli("retry")["status"])
        self.assertEqual(guards, write_guard.view(self.root))

    def test_joint_projection_conflict_precedes_dispatch(self):
        proposal = self.cli("propose", task=dict(self.spec, document_paths=["docs/PROJECT.md"]))
        self.cli("authorize", decision=pm_decision(proposal))
        user_turn(self.home, self.root, self.pm, "请实现订单列表")
        with self.assertRaisesRegex(TaskGraphError, "single batch"):
            self.cli("propose", task=dict(self.spec, id="B", request_id="A", goal="订单列表",
                                          paths=["orders"], document_paths=["docs/PROJECT.md"]))

    def test_joint_acceptance_requires_fresh_qa_and_all_current_members(self):
        from lib.delivery.worktree_cli import git
        git(self.root, "init", "-q")
        child = self.root / "client"
        child.mkdir()
        git(child, "init", "-q")
        for name, spec in [("A", self.spec), ("B", dict(self.spec, id="B", request_id="A",
                            goal="订单列表", paths=["client/orders"], inputs=["board"]))]:
            if name == "B":
                user_turn(self.home, self.root, self.pm, "请实现订单列表")
            proposal = self.cli("propose", task=spec)
            self.cli("authorize", id=name, decision=pm_decision(proposal))
            self.launch("worker" + name, task_id=name)
            target = spec["paths"][0]
            (self.workspace / target).write_text(target)
            self.cli("deliver", id=name, runs=self.finish("DELIVERED"))
            self.launch("qa" + name, task_id=name)
            self.cli("review", id=name, verdict="PASS", runs=self.finish("PASS"))
        with self.assertRaises(TaskGraphError):
            self.cli("close", controlled_document_projection=NO_DOCS)
        self.launch("joint", joint=True)
        self.assertEqual(2, len(self.bound["scope"]["members"]))
        self.assertEqual([".", "client"], [r["path"] for r in self.bound["repositories"]])
        self.assertEqual(["orders"], self.bound["scope"]["members"][1]["repositories"][1]["changed_paths"])
        instructions = self.bound["instructions"]
        self.assertEqual(self.agent, instructions["recipient"]["agent"])
        joint = instructions["joint_baseline"]
        self.assertEqual(["A", "B"], [member["id"] for member in joint["members"]])
        self.assertIn("board", joint["snapshot"]["files"])
        self.assertIn("client/orders", joint["snapshot"]["files"])
        first, second = joint["member_changes"]
        self.assertIsNone(first["files"]["board"]["before"])
        self.assertEqual(joint["snapshot"]["files"]["client/orders"], second["files"]["client/orders"]["after"])
        self.assertFalse(write_guard.view(self.root))
        runs = self.finish("PASS", report=dict(covered_audit_surfaces=["standards-conformance", "integration"]))
        self.cli("integrate", phase="review", verdict="PASS", runs=runs)
        with self.assertRaises(TaskGraphError):
            self.launch("duplicate", joint=True)
        (self.root / runs[0]["path"]).rename(self.home / "archived.jsonl")
        with self.assertRaises(TaskGraphError):
            self.cli("close", controlled_document_projection=NO_DOCS)
        self.launch("recheck", joint=True)
        runs = self.finish("PASS", report=dict(covered_audit_surfaces=["standards-conformance", "integration"]))
        self.cli("integrate", phase="review", verdict="PASS", runs=runs)
        for name in ("A", "B"):
            self.cli("close", id=name, controlled_document_projection=NO_DOCS)
        self.assertEqual(["closed", "closed"], [t["status"] for t in self.cli("view")["tasks"]])
        (child / "orders").write_text("later edit")
        checked = session_flow.view(self.root, self.pm, recheck=True)
        self.assertEqual("recheck_required", checked["tasks"][1]["status"])
        self.assertEqual("recheck_required", checked["tasks"][1]["integration"]["status"])
        self.assertEqual("accepted", self.cli("view")["tasks"][0]["integration"]["status"])
        with session_flow._plan(self.root, self.pm, write=False) as (state, _):
            for member in state["tasks"].values():
                with self.assertRaises(TaskGraphError):
                    session_flow.session_integration.require_current(self.root, self.pm, state["tasks"], member)

    def check_late_launch(self):
        # Native dispatch was recorded but the child receipt has not arrived.
        self.assertEqual("starting", self.cli("view")["tasks"][0]["status"])
        with self.assertRaises(TaskGraphError):
            self.cli("start", capacity={"host_available_subagents": 1})

    def animation(self):
        self.filename = name = "golden-monkey-cycling.html"
        self.spec.update(goal=name, paths=[name], role="xy-web", ui="direct", commands=["cat " + name],
                         audit_surfaces=["ui", "accessibility"],
                         solution="离线金丝猴骑行动画", acceptance="动画文件可读取")
        self.content = "<style>@keyframes ride{to{transform:translateX(70vw)}}div{animation:ride 3s infinite}</style><div>🐒🚲</div>"
        return name

    def test_codex_html_direct_delivery_and_independent_review(self):
        name = self.animation()
        user_turn(self.home, self.root, self.pm, "请将动画保存为 " + name)
        self.codex_round_trip()

    def test_claude_shared_web_delivery_and_independent_review(self):
        name = self.animation()
        self.claude_workflow("named", shared=True)
        self.assertEqual((self.root / name).read_text(), self.content)
        self.assertFalse(write_guard.view(self.root))

    def test_claude_native_worker_and_qa(self):
        self.claude_workflow("named")

    def test_claude_injected_worker_and_qa(self):
        self.claude_workflow("injected")

    def test_claude_shared_named_hook_worker_and_independent_qa(self):
        from lib.harness.dispatch import session_workspace
        with patch.object(session_workspace, "create", side_effect=AssertionError("no copy")), \
                patch.object(session_workspace, "land", side_effect=AssertionError("no copy-back")):
            self.claude_workflow("named", shared=True)
        self.assertFalse((self.root / ".awf/evidence").exists())

    def test_claude_shared_manual_originals_remain_supported(self):
        self.claude_workflow("named", shared=True, manual=True)

    def test_claude_shared_abandon_requires_current_release(self):
        self.spec.update(locks=["ddl:board"])
        self.claude_workflow("named", shared=True, abandon=True)

    def test_claude_vehicle_catalog_retirement_after_source_change(self):
        self.spec.update(role="xy-web", locks=["vehicle-catalog:development-db", "ddl:vehicles"])
        self.claude_workflow("named", shared=True, vehicle=True)

    def claude_workflow(self, mode, shared=False, abandon=False, manual=False, vehicle=False,
                        large_review=False, legacy_review=False, inline_review=False, reject_downgrade=False):
        from lib.harness.dispatch import private_storage

        self.host = self.packaged.return_value = "claude"
        self.pm = "claude:" + self.owner
        config = self.home / ".claude"
        data = config / "plugins/data/xy-workflow-inline"
        data.mkdir(parents=True)
        self.enterContext(patch.dict(os.environ, CLAUDE_CODE_SESSION_ID=self.owner, CLAUDE_PLUGIN_DATA=str(data)))
        name = self.spec["paths"][0]
        request = "请在根目录创建 " + name if name.endswith(".html") else "请实现星河看板"
        user_turn(self.home, self.root, self.pm, request)
        parent = next((config / "projects").rglob("*.jsonl"))
        command, = self.spec["commands"]
        proposal = self.cli("propose", task=self.spec)
        self.cli("authorize", decision=pm_decision(proposal))
        for kind in ("writer", "reviewer"):
            if kind == "reviewer" and large_review:
                with session_flow._plan(self.root, self.pm, write=True) as (state, save):
                    state["tasks"]["A"]["prior_review_finding"] = "历史审查原件。" * 5000
                    save()
            options = dict(default_workspace=shared, mode=mode, capacity={"host_available_subagents": 1})
            if shared:
                for override in (dict(mode="injected"), dict(reuse_agent="old")):
                    with self.assertRaises(TaskGraphError):
                        self.cli("start", **dict(options, **override))
            start = self.cli("start", **options)
            marker = start["marker"]
            self.assertEqual(mode, start["profile"]["mode"])
            if mode == "injected":
                self.assertEqual("general-purpose", start["profile"]["native_arguments"]["subagent_type"])
            if abandon:
                guard, = write_guard.view(self.root)
                for params in (dict(marker=marker), dict(release=dict(marker="old", evidence="host cancelled"))):
                    with self.assertRaises(TaskGraphError):
                        self.cli("abandon", **params)
                    self.assertEqual([guard], write_guard.view(self.root))
                self.cli("abandon", release=dict(marker=marker, evidence="Host confirmed launch cancelled"))
                self.assertFalse(write_guard.view(self.root))
                self.assertEqual(["A"], self.cli("view")["ready"])
                return

            self.agent = "agent-" + kind
            self.workspace = Path(start["workspace"])
            self.assertEqual(shared, self.workspace == self.root)
            child = parent.parent / self.owner / "subagents" / f"agent-{self.agent}.jsonl"
            child.parent.mkdir(parents=True, exist_ok=True)
            bound = self.cli("bind", agent=self.agent, compact=shared and not (kind == "reviewer" and inline_review))

            def event(role, block, *, stop_reason=None):
                return dict(type=role, uuid=str(uuid4()), sessionId=self.owner, agentId=self.agent,
                            cwd=str(self.workspace), isSidechain=True,
                            message=dict(role=role, content=[block], stop_reason=stop_reason))

            if vehicle:
                guard, = write_guard.view(self.root)
                self.assertEqual(["ddl:vehicles"], guard["locks"])
                Path(bound["instructions"]["activation_file"]).unlink()
                stop = event("assistant", dict(type="text", text="STOPPED " + marker), stop_reason="end_turn")
                for bad in (dict(stop, agentId="different"), dict(stop, sessionId=str(uuid4())),
                            dict(stop, cwd=str(self.home)), event("assistant", dict(type="text", text="completed"),
                                                                  stop_reason="end_turn")):
                    child.write_text("")
                    self.append(child, bad)
                    result = session_flow.change(self.root, self.pm, "recover", {})
                    self.assertTrue(result["retained"])
                    self.assertEqual([guard], write_guard.view(self.root))
                child.write_text("")
                self.append(child, stop)
                saved = child.read_bytes()
                self.append(child, event("assistant", dict(type="tool_use", id="later", name="Write"),
                                         stop_reason="tool_use"))
                with self.assertRaises(TaskGraphError):
                    self.cli("stop")
                child.write_bytes(saved)
                result = session_flow.change(self.root, self.pm, "recover", {})
                self.assertEqual([guard["owner"]], result["recovered"])
                self.assertFalse(write_guard.view(self.root))
                return
            if kind == "writer":
                (self.workspace / name).write_text(self.content)
                report = "Implemented and checked " + name
            else:
                self.assertEqual(self.content, (self.workspace / name).read_text())
                if shared:
                    instructions = bound["instructions"]
                    originals = instructions.get("review_runs", [])
                    if large_review:
                        reference = instructions["review_handoff"]
                        path = Path(reference["path"])
                        private_storage.review_handoff_files(path.parent, marker, reference, required_only=True)
                        section = next(s for s in json.loads(path.read_text())["sections"] if s["field"] == "review_runs")
                        originals = json.loads("".join(Path(p["path"]).read_text() for p in section["pages"]))
                    if legacy_review:
                        self.assertFalse(originals)
                    else:
                        original, = originals
                        self.assertEqual("agent-writer", original["agent_id"])
                        self.assertEqual(original["sha256"], records.digest(Path(original["path"]).read_bytes()))
                report = self.terminal("PASS", marker)

            cid = "toolu_" + kind
            call = event("assistant", dict(type="tool_use", id=cid, name="Bash",
                         input=dict(command=command)), stop_reason="tool_use")
            result = event("user", dict(type="tool_result", tool_use_id=cid, is_error=False, content=self.content))
            result["parentUuid"] = call["uuid"]
            self.append(child, call, result, event("assistant", dict(type="text", text=report), stop_reason="end_turn"))
            proof = dict(auto_evidence=True)
            if manual:
                path = self.root / (cid + ".jsonl")
                self.append(path, call, result)
                proof = dict(runs=[dict(command=command, agent_id=self.agent, exit_code=0, path=path.name,
                                        sha256=records.digest(path.read_bytes()))])
            if kind == "writer":
                self.assertEqual("awaiting_qa", self.cli("deliver", **proof)["status"])
                continue
            if reject_downgrade:
                with session_flow._plan(self.root, self.pm, write=True) as (state, save):
                    binding = state["tasks"]["A"]["binding"]
                    self.assertEqual("inline", binding["review_originals_contract"])
                    originals = binding.pop("shared_review_files")
                    save()
                with self.assertRaises(TaskGraphError):
                    self.cli("review", verdict="PASS", **proof)
                with session_flow._plan(self.root, self.pm, write=True) as (state, save):
                    state["tasks"]["A"]["binding"]["shared_review_files"] = originals
                    save()
            self.assertEqual("accepted", self.cli("review", verdict="PASS", **proof)["status"])
        self.cli("close", controlled_document_projection=NO_DOCS)
        self.assertEqual("closed", self.cli("view")["tasks"][0]["status"])


    def prepare_topic(self):
        from tests.harness.dispatch.fixtures import ADAPTER
        from tests.harness.dispatch.test_document_projection import decision
        from tests.harness.qa.test_session_delivery import DRAFT, TOPIC

        (self.root / "project.yaml").write_text(ADAPTER)
        topic = self.root / TOPIC
        topic.parent.mkdir(parents=True)
        index = self.root / "docs/PROJECT.md"
        index.write_text("# 项目\n## 主题目录\n")
        draft = DRAFT.replace("订单导出", "星河看板").replace("可导出全部订单", "显示订单")
        return topic, index, draft, dict(decision(TOPIC, index=True), change_type="added")

    def test_pm_projects_new_topic_after_independent_acceptance(self):
        topic, index, draft, projection = self.prepare_topic()
        projection = dict(controlled_document_projection=projection)
        self.spec.update(drafts={topic.relative_to(self.root).as_posix(): draft}, **projection)
        proposal = self.cli("propose", task=self.spec)
        self.cli("authorize", decision=pm_decision(proposal))
        approval = self.launch("author")["approval"]
        (self.workspace / "board").write_text("board")
        self.cli("deliver", runs=self.finish("DELIVERED"))
        self.launch("audit")
        receipt = self.cli("review", verdict="PASS", runs=self.finish("PASS"))["review"]
        self.cli("documents", **projection)
        topic.write_text(draft.replace("版本: none", "版本: v1")
                         + "\n## 验收结果与当前已交付行为\n看板显示订单。\n"
                         + "\n## 批准依据与必要证据\n- 批准依据: " + approval + "\n- 验收证据: " + receipt + "\n")
        with self.assertRaises(TaskGraphError):
            self.cli("close", **projection)
        self.assertEqual("documenting", self.cli("view")["tasks"][0]["status"])
        index.write_text("# 项目\n## 主题目录\n- [看板](plans/export.md)\n")
        self.cli("close", **projection)
        self.assertEqual("closed", self.cli("view")["tasks"][0]["status"])
        self.assertFalse(write_guard.view(self.root))

    def test_auto_capture_two_git_roots_joint_qa_then_document_close(self):
        """Exercise the entire plan with real Git roots and synthetic host events."""
        from lib.delivery.worktree_cli import git

        client = self.root / "client"
        client.mkdir()
        for repo in (self.root, client):
            git(repo, "init", "-q")
        topic, index, draft, projection = self.prepare_topic()
        lead = dict(self.spec, drafts={topic.relative_to(self.root).as_posix(): draft},
                    controlled_document_projection=projection)
        sibling = dict(self.spec, id="B", request_id="A", goal="订单列表",
                       paths=["client/orders"], inputs=["board"])
        for spec in (lead, sibling):
            name = spec["id"]
            if name == "B":
                user_turn(self.home, self.root, self.pm, "请实现订单列表")
            proposal = self.cli("propose", task=spec)
            self.cli("authorize", id=name, decision=pm_decision(proposal))
            bound = self.launch("writer" + name, task_id=name)
            (self.workspace / spec["paths"][0]).write_text("board")
            self.finish("DELIVERED")
            self.cli("deliver", id=name, auto_evidence=True)
            self.launch("qa" + name, task_id=name)
            self.finish("PASS")
            reviewed = self.cli("review", id=name, verdict="PASS", auto_evidence=True)
            if name == "A":
                approval, receipt = bound["approval"], reviewed["review"]
        with self.assertRaises(TaskGraphError):
            self.cli("documents", controlled_document_projection=projection)
        self.launch("joint", joint=True)
        self.assertEqual([".", "client"], [row["path"] for row in self.bound["repositories"]])
        self.finish("PASS", report=dict(covered_audit_surfaces=["standards-conformance", "integration"]))
        with self.assertRaisesRegex(TaskGraphError, "verdict PASS or FAIL"):
            self.cli("integrate", phase="review", auto_evidence=True)
        self.cli("integrate", phase="review", verdict="PASS", auto_evidence=True)
        self.cli("documents", controlled_document_projection=projection)
        topic.write_text(draft.replace("版本: none", "版本: v1")
                         + "\n## 验收结果与当前已交付行为\n看板显示订单。\n"
                         + "\n## 批准依据与必要证据\n- 批准依据: " + approval + "\n- 验收证据: " + receipt + "\n")
        with self.assertRaises(TaskGraphError):
            self.cli("close", controlled_document_projection=projection)
        self.assertFalse(write_guard.view(self.root))
        index.write_text("# 项目\n## 主题目录\n- [看板](plans/export.md)\n")
        self.cli("close", controlled_document_projection=projection)
        self.cli("close", id="B", controlled_document_projection=NO_DOCS)
        self.assertEqual(["closed", "closed"], [t["status"] for t in self.cli("view")["tasks"]])
        self.assertFalse(write_guard.view(self.root))
        captures = session_flow.location(self.root, self.pm) / "native-command-evidence"
        self.assertEqual(5, len(list(captures.rglob("*.jsonl"))))
        self.assertFalse((self.home / "private" / "task-pools").exists())

    def test_abandon_only_current_unbound_isolated_reservation(self):
        proposal = self.cli("propose", task=self.spec)
        self.cli("authorize", decision=pm_decision(proposal))
        self.assertEqual(["A"], self.cli("view")["ready"])
        self.cli("start", capacity={"host_available_subagents": 1})
        with self.assertRaises(TaskGraphError):
            self.cli("bind", agent_id="wrong-field")
        self.assertFalse(write_guard.view(self.root))
        launch = self.cli("view")["tasks"][0]["binding"]
        with self.assertRaises(TaskGraphError):
            self.cli("abandon", marker="different")
        self.cli("abandon", marker=launch["marker"])
        with self.assertRaises(TaskGraphError):
            self.cli("bind", agent="retired")
        self.assertEqual(["A"], self.cli("view")["ready"])

    def test_idle_writer_rework_keeps_workspace_and_rotates_marker(self):
        self.start_worker()
        (self.workspace / "board").write_text("first")
        self.content = "first"
        writer, child, workspace, marker = self.agent, self.child, self.workspace, self.marker
        self.cli("deliver", runs=self.finish("DELIVERED"))
        self.launch("reviewer")
        item, = self.bound["scope"]["acceptance_items"]
        report = dict(acceptance_results=[dict(task_id="A", item=item, verdict="FAIL",
                      finding="The board still contains the incorrect first result.", run_index=0, uncovered_reason="")])
        self.finish("FAIL", report=report)
        rejection = self.cli("review", verdict="FAIL")
        self.assertEqual("implementation_defect", rejection["review_issue"])
        self.cli("retry")
        capacity = {"host_available_subagents": 1}
        with self.assertRaises(TaskGraphError):
            self.cli("start", capacity=capacity, reuse_agent=self.agent)
        launch = self.cli("start", capacity=capacity, reuse_agent=writer)
        self.assertTrue(launch["reuse"])
        self.assertEqual(str(workspace), launch["workspace"])
        self.assertNotEqual(marker, launch["marker"])
        thread = launch["thread"]
        self.marker, self.agent, self.child = launch["marker"], writer, child
        self.workspace = workspace
        self.cli("bind", agent=writer, thread=thread)
        (workspace / "board").write_text("fixed")
        self.content = "fixed"
        self.cli("deliver", runs=self.finish("DELIVERED"))
        self.assertEqual("fixed", (self.root / "board").read_text())

class CodexLaunchContractTest(unittest.TestCase):
    def test_pre_task_id_binding_requires_the_complete_original_commitment(self):
        import hashlib
        binding = dict(marker="original", kind="writer", workspace="/tmp/work", launch_contract="codex-task-v1",
                       profile=dict(role="xy-uiux"))
        contract = dict(version="codex-task-v1", prompt=session_native.prompt("original", "writer"),
                        workspace=binding["workspace"], profile=binding["profile"], fork_turns="none")
        old = "awf_" + hashlib.sha256(json.dumps(contract, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        binding["agent"] = "/root/" + old
        self.assertEqual(old, session_native.codex_task_name(binding))
        self.assertEqual(old, session_native.codex_task_name(dict(binding, reuse=True,
                         initial_marker="original", marker="next")))
        self.assertNotEqual(old, session_native.codex_task_name(dict(binding, marker="different")))
        self.assertNotEqual(old, session_native.codex_task_name(dict(binding, task_id="fresh")))

    def test_contract_binds_prompt_workspace_profile_and_survives_reuse(self):
        from lib.harness.dispatch.session_native import codex_task_name
        binding = dict(marker="first", kind="reviewer", workspace="/tmp/work",
                       profile=dict(model=None, effort=None, role="xy-qa"))
        name = codex_task_name(binding)
        self.assertRegex(name, r"^qa_[0-9a-f]{8}$")
        for key, value in (("marker", "second"), ("kind", "worker"),
                           ("workspace", "/tmp/other"), ("profile", dict(model="other"))):
            self.assertNotEqual(name, codex_task_name(dict(binding, **{key: value})))
        self.assertEqual(name, codex_task_name(dict(binding, reuse=True,
                                                  marker="second", initial_marker="first")))
        web = codex_task_name(dict(marker="first", kind="writer", task_id="product-filter",
                                   workspace="/tmp/work", profile=dict(role="xy-web")))
        self.assertRegex(web, r"^web_product_filter_[0-9a-f]{8}$")
        consult = codex_task_name(dict(marker="first", kind="consultant", task_id="settings-polish",
                                       workspace="/tmp/work", profile=dict(role="xy-uiux")))
        self.assertRegex(consult, r"^uiux_consult_settings_polish_[0-9a-f]{8}$")
