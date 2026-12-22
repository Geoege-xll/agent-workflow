"""Real Harness routing and JSONL user, launch, result and QA evidence. No package build."""
import io
import json
import os
import shlex
from native_config import preference_contract as preferences
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.harness.dispatch import harness_cli, host_events, session_flow, session_native, write_guard
from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError
from tests.harness.dispatch.session_fixtures import user_turn
from tests.harness.dispatch.test_session_flow import NO_DOCS


class NativeSessionTest(unittest.TestCase):
    def test_codex_projection_keeps_only_verification_events_and_original_receipts(self):
        project = session_native._codex_child
        meta = dict(type="session_meta", payload=dict(id="child", cwd="/tmp",
                    source={"subagent": {}}, base_instructions="irrelevant"))
        self.assertNotIn("base_instructions", project(0, meta)["payload"])
        noise = dict(type="response_item", payload=dict(type="reasoning", content="irrelevant"))
        with self.assertRaisesRegex(TaskGraphError, "missing child metadata"):
            project(0, noise)
        with self.assertRaisesRegex(TaskGraphError, "ambiguous child origin"):
            project(1, meta)
        with self.assertRaisesRegex(TaskGraphError, "too many"):
            project(session_native.MAX_EVENTS, noise)
        self.assertIsNone(project(1, noise))
        self.assertIsNone(project(2, dict(type="event_msg", payload=dict(type="token_count"))))
        policy = dict(type="read-only")
        context = dict(type="turn_context", payload=dict(turn_id="t", cwd="/tmp", model="m", effort="high",
                      sandbox_policy=policy, developer_instructions="irrelevant"))
        self.assertEqual(dict(turn_id="t", cwd="/tmp", model="m", effort="high", sandbox_policy=policy),
                         project(3, context)["payload"])
        for kind in ("function_call", "function_call_output", "custom_tool_call", "custom_tool_call_output"):
            tool = dict(type="response_item", timestamp="original", payload=dict(type=kind, call_id="abc"))
            self.assertIs(tool, project(4, tool))

    def test_claude_projection_preserves_response_boundaries_and_unmodified_commands(self):
        project = session_native._claude_child
        row = dict(type="assistant", message=dict(role="assistant", id="msg", stop_reason="end_turn",
                   content=[dict(type="thinking", thinking="irrelevant"), dict(type="redacted_thinking", data="private")]))
        self.assertEqual(dict(row, message=dict(row["message"], content=[
            dict(type="thinking"), dict(type="redacted_thinking")])), project(0, row))
        row["message"]["content"].append(dict(type="tool_use", name="Bash", id="abc"))
        self.assertIs(row, project(1, row))

    def test_single_quoted_native_read_is_still_one_literal_file(self):
        path = "/tmp/role.activation.txt"
        for literal in (path, "'" + path + "'"):
            self.assertEqual(session_native._cat_path("cat -- " + literal), path)
        for cmd in ("cat -- '$HOME'/role", "cat -- '/tmp/a' '/tmp/b'",
                    "cat -- '/tmp/a' && echo pass", 'cat -- "$HOME"', "cat -- 'unfinished"):
            self.assertIsNone(session_native._cat_path(cmd))

    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = self.home / "project"
        self.root.mkdir()
        self.owner = str(uuid4())
        self.host = "codex"
        self.pm = "codex:" + self.owner
        self.enterContext(patch.dict(os.environ, CODEX_THREAD_ID=self.owner, PLUGIN_DATA="", CLAUDE_PLUGIN_DATA="",
                                         CODEX_HOME=str(self.home / ".codex"), CLAUDE_CONFIG_DIR=str(self.home / ".claude")))
        self.packaged = self.enterContext(patch("lib.hosts.factory.packaged_host", return_value="codex"))
        self.logs = self.home / ".codex/sessions"
        self.enterContext(patch.object(host_events.native, "_codex_sessions", return_value=self.logs))
        self.enterContext(patch.object(session_flow, "user_storage_root", return_value=self.home / "private"))
        self.enterContext(patch.object(write_guard, "storage_root", return_value=self.home / "guards"))
        self.enterContext(patch.object(session_flow.private_storage, "legacy_project_dir", side_effect=AssertionError))
        user_turn(self.home, self.root, self.pm, "请实现星河看板")
        self.parent = next(self.logs.rglob("*.jsonl"))
        self.spec = dict(id="A", role="xy-backend", revision=1, goal="星河看板", solution="显示订单",
                         acceptance="检查结果", paths=["board"], commands=["cat board"],
                         controlled_document_projection=NO_DOCS)

    def cli(self, action, *, compact=False, **kw):
        if action == "start" or kw.get("phase") == "start":
            kw.setdefault("native_fields", ["agent_type", "fork_turns"] if self.host == "codex" else ["subagent_type"])
            kw.setdefault("isolated_workspace", True)
        out = io.StringIO()
        stdin = io.TextIOWrapper(io.BytesIO(json.dumps({"id": "A", **kw}).encode()))
        with stdin, patch("sys.stdin", stdin), redirect_stdout(out):
            result = harness_cli.main(self.root, {"host": self.host}, "read" if action == "view" else "write",
                                      (["--compact"] if compact else []) + ["session-" + action])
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

    def launch(self, name, *, shared=False, task_id="A", joint=False, opaque=False, contract=False, wrong_name=False, context_cwd=None, compact_review=False, **options):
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
        self.append(self.child,
            dict(type="session_meta", payload=dict(id=thread, cwd=str(self.workspace),
                 source=dict(subagent=dict(thread_spawn=dict(parent_thread_id=self.owner,
                                                            depth=1, agent_path=self.agent, agent_role=start["profile"]["native_arguments"].get("agent_type", "default")))))),
            dict(type="event_msg", payload=dict(type="task_started", turn_id=turn)))
        if compact_review:
            self.append(self.child, dict(type="turn_context", payload=dict(turn_id=turn,
                        cwd=str(self.workspace), sandbox_policy={"type": "read-only"})))
        self.append(self.child, dict(type="event_msg", payload=dict(type="task_complete", turn_id=turn,
                                                last_agent_message="READY " + self.marker)))
        if context_cwd is not None:
            self.append(self.child, dict(type="turn_context", payload=dict(cwd=context_cwd)))
        return stage("bind", compact=compact_review, agent=self.agent, thread=thread)

    def terminal(self, result, marker, report=None):
        if result != "PASS":
            return result + " " + marker
        observed = dict(skills_used=["xy-qa-review", *self.spec.get("qa_required_skills", [])],
                        unavailable_required_skills=[], uncovered_audit_surfaces=[],
                        covered_audit_surfaces=["standards-conformance", *self.spec.get("audit_surfaces", [])])
        observed.update(report or {})
        return "SKILL_EVIDENCE " + json.dumps(observed) + "\nPASS " + marker

    def finish(self, result, *, report=None, extra_reads=(), **context):
        turn = str(uuid4())
        call = dict(type="response_item", payload=dict(type="function_call", call_id=turn,
                    name="exec_command", arguments=json.dumps({"cmd": "cat board"})))
        output = dict(type="response_item", payload=dict(type="function_call_output", call_id=turn,
                      output=json.dumps({"exit_code": 0, "output": "board"})))
        packet = self.bound and self.bound["instructions"].get("review_packet")
        if packet:
            context.update(turn_id=turn, cwd=str(self.workspace), sandbox_policy={"type": "read-only"})
        self.append(self.child, dict(type="event_msg", payload=dict(type="task_started", turn_id=turn)),
                    dict(type="turn_context", payload=context))
        if self.bound:
            self.append(self.child, dict(type="event_msg", payload=dict(
                type="user_message", message=packet or self.bound["activation"] + "\n" + json.dumps(self.bound["scope"]))))
            paths = self.bound["instructions"]["skill_files"]
            if packet:
                paths = [self.bound["instructions"]["activation_file"], *paths, packet]
            for path in [*paths, *extra_reads]:
                uid = str(uuid4())
                self.append(self.child, dict(type="response_item", payload=dict(type="function_call",
                    name="exec_command", call_id=uid, arguments=json.dumps({"cmd": "cat -- " + shlex.quote(path)}))),
                    dict(type="response_item", payload=dict(type="function_call_output", call_id=uid,
                        output=json.dumps(dict(exit_code=0, output=Path(path).read_text())))))
            self.bound = None
        self.append(self.child,
                    call, output, dict(type="event_msg", payload=dict(type="task_complete", turn_id=turn,
                                      last_agent_message=self.terminal(result, self.marker, report))))
        log = self.root / (turn + ".jsonl")
        self.append(log, call, output)
        return [dict(command="cat board", agent_id=self.agent, exit_code=0,
                     path=log.name, sha256=records.digest(log.read_bytes()))]

    def configured(self):
        path = preferences.preference_path("codex")
        path.parent.mkdir(parents=True, exist_ok=True)
        document = preferences.empty_document("codex")
        document["projects"][str(self.root)] = dict(defaults={"model": "example-1"},
            agents={"xy-apple": dict(effort="high")})
        path.write_text(json.dumps(document))
        self.cli("propose", task=dict(self.spec, role="xy-apple"))
        self.cli("authorize")

    def feedback(self):
        return preferences.read_feedback("codex", "xy-apple", self.root)

    def test_single_writer_dispatch_returns_parent_to_intake(self):
        self.configured()
        self.launch("writer", native_fields=["agent_type", "fork_turns", "model", "reasoning_effort"])
        with patch.object(session_native, "parallel_message", return_value={"target": self.agent}):
            for phase in ("probe", "dispatch"):
                turn = session_flow.parallel_turn(self.root, self.pm, [phase, "A"])
                self.assertEqual("readOnly", turn["sandboxPolicy"]["type"])
                self.assertEqual(phase == "dispatch", "Do not wait" in turn["input"][0]["text"])
                if phase == "probe":
                    self.assertIn("outstanding targets", turn["input"][0]["text"])
                    self.assertIn("each matching native completion once", turn["input"][0]["text"])
                events = session_flow.parallel_turn(self.root, self.pm, [phase, "A"], native_events=True)
                self.assertIn("Do not wait or poll", events["input"][0]["text"])
                self.assertIn("SENT only", events["input"][0]["text"])
                self.assertIn("Report any send error", events["input"][0]["text"])
                self.assertNotIn("SENT only", turn["input"][0]["text"])
                self.assertIn(self.agent, events["input"][0]["text"])
                self.assertEqual({k:v for k,v in turn.items() if k != "input"},
                                 {k:v for k,v in events.items() if k != "input"})
        self.assertEqual(1, len(write_guard.view(self.root)))

    def test_parallel_turn_duplicate_and_failed_preflight_emit_no_parent_turn(self):
        self.configured()
        self.launch("writer", native_fields=["agent_type", "fork_turns", "model", "reasoning_effort"])
        with patch.object(session_flow.session_native, "codex_turn") as turn:
            for args in (["probe", "A", "A"], ["probe", "A", "missing"]):
                with self.subTest(args=args), self.assertRaises(TaskGraphError):
                    session_flow.parallel_turn(self.root, self.pm, args)
                turn.assert_not_called()
            with self.assertRaises(TaskGraphError):
                session_flow.parallel_turn(self.home, self.pm, ["probe", "A", "B"])
            turn.assert_not_called()
        self.assertEqual(1, len(write_guard.view(self.root)))

    def test_codex_resume_launch_uses_managed_workspace_and_cli_arguments(self):
        self.configured()
        fields = ["fork_turns", "model", "reasoning_effort", "task_name"]
        from lib.harness.dispatch import session_workspace
        import tempfile
        allocate_temp = tempfile.mkdtemp
        def controlled_temp(**options):
            return allocate_temp(prefix=options["prefix"], dir=self.home)
        with patch.object(session_workspace.tempfile, "mkdtemp", side_effect=controlled_temp):
            start = self.cli("start", capacity={"host_available_subagents": 1},
                             native_fields=fields, codex_resume=True)
        workspace = Path(start["workspace"])
        self.assertFalse(workspace.is_relative_to(self.root))
        self.assertTrue(workspace.is_dir())
        self.assertTrue(start["codex_resume"])
        self.assertEqual(["--sandbox", "workspace-write",
                          "-c", "sandbox_workspace_write.exclude_tmpdir_env_var=true",
                          "-c", "sandbox_workspace_write.exclude_slash_tmp=true",
                          "--cd", str(workspace), "resume", self.owner], start["cli_arguments"])
        self.assertNotIn("workspace_arguments", start)

    def test_event_delivery_still_requires_a_real_resident_launch_and_ready(self):
        self.configured()
        fields = ["fork_turns", "model", "reasoning_effort", "task_name"]
        with self.assertRaises(TaskGraphError):
            self.cli("start", native_fields=fields, native_events=True, capacity={"host_available_subagents": 1})
        from lib.harness.dispatch import session_workspace
        import tempfile
        allocate = tempfile.mkdtemp
        with patch.object(session_workspace.tempfile, "mkdtemp",
                          side_effect=lambda **opts: allocate(prefix=opts["prefix"], dir=self.home)):
            launch = self.cli("start", native_fields=fields, codex_resume=True,
                              native_events=True, capacity={"host_available_subagents": 1})
        prompt = launch["app_server_turn"]["input"][0]["text"]
        self.assertIn("Do not wait or poll", prompt)
        self.assertIn("READY " + launch["marker"], prompt)
        self.assertEqual(self.cli("view")["tasks"][0]["status"], "starting")
        with self.assertRaises(TaskGraphError):
            self.cli("bind", agent="/root/" + launch["task_name"], thread=str(uuid4()))
        self.assertFalse(write_guard.view(self.root))

    def test_event_option_only_affects_resident_codex_dispatch(self):
        for mode, action in [("read", "session-view"), ("write", "session-bind"),
                             ("write", "session-stop"), ("write", "session-close")]:
            with self.subTest(action=action), self.assertRaises(ValueError):
                harness_cli.main(self.root, {"host": "codex"}, mode, ["--native-events", action])
        with self.assertRaises(ValueError):
            harness_cli.main(self.root, {"host": "claude"}, "write", ["--native-events", "session-start"])

    def test_pre_context_disconnect_is_never_a_stop_or_delivery(self):
        self.configured()
        self.launch("worker", native_fields=["agent_type", "fork_turns", "model", "reasoning_effort"])
        binding = self.cli("view")["tasks"][0]["binding"]
        binding["codex_resume"] = True
        first = next(row["payload"]["turn_id"] for row in map(json.loads, self.child.read_text().splitlines())
                     if row["payload"].get("type") == "task_started")
        def context(uid):
            return dict(type="turn_context", payload=dict(turn_id=uid, cwd=str(self.workspace),
                        sandbox_policy=dict(type="workspace-write", exclude_tmpdir_env_var=True,
                                            exclude_slash_tmp=True)))
        def event(uid, kind, **fields):
            return dict(type="event_msg", payload=dict(type=kind, turn_id=uid, **fields))
        self.append(self.child, context(first), event("lost", "task_started"),
                    event("lost", "turn_aborted", reason="interrupted"))
        args = self.root, self.owner, self.agent, binding["thread"], binding
        with self.assertRaises(TaskGraphError):
            session_native._codex(*args)
        with self.assertRaises(TaskGraphError):
            session_native.observe(self.root, self.pm, binding, "STOPPED")
        self.assertEqual(["READY " + self.marker], session_native._codex(*args, stopping=True)[0])
        self.append(self.child, event("stop", "task_started"), context("stop"),
                    event("stop", "task_complete", last_agent_message="STOPPED " + self.marker))
        session_native.observe(self.root, self.pm, binding, "STOPPED")
        with self.assertRaises(TaskGraphError):
            session_native._codex(*args)
        self.append(self.child, event("missing", "task_started"),
                    event("missing", "task_complete", last_agent_message="STOPPED " + self.marker))
        with self.assertRaises(TaskGraphError):
            session_native._codex(*args, stopping=True)

    def test_codex_resume_rejects_cwd_or_missing_task_name(self):
        self.configured()
        for fields in (["fork_turns", "model", "reasoning_effort"],
                       ["fork_turns", "model", "reasoning_effort", "task_name", "cwd"]):
            with self.subTest(fields=fields), self.assertRaisesRegex(TaskGraphError, "Codex CLI resume"):
                self.cli("start", capacity={"host_available_subagents": 1},
                         native_fields=fields, codex_resume=True)
        self.assertFalse(write_guard.view(self.root))

    def test_codex_start_contract_native_envelope_binds(self):
        self.configured()
        reply = self.launch("ignored", contract=True,
                            native_fields=["fork_turns", "model", "reasoning_effort", "task_name"])
        self.assertIn("activation", reply)

    def test_codex_start_contract_wrong_task_name_rejected(self):
        self.configured()
        with self.assertRaisesRegex(TaskGraphError, "launch prompt unavailable or mismatched"):
            self.launch("ignored", contract=True, wrong_name=True,
                        native_fields=["fork_turns", "model", "reasoning_effort", "task_name"])

    def test_codex_start_contract_child_context_workspace_change_rejected(self):
        self.configured()
        with self.assertRaisesRegex(TaskGraphError, "workspace"):
            self.launch("ignored", contract=True, context_cwd="/tmp/wrong-workspace",
                        native_fields=["fork_turns", "model", "reasoning_effort", "task_name"])

    def test_codex_ready_cannot_replace_unverifiable_launch_prompt(self):
        self.configured()
        with self.assertRaisesRegex(TaskGraphError, "launch prompt unavailable or mismatched"):
            self.launch("apple", opaque=True, native_fields=["fork_turns", "model", "reasoning_effort"])

    def test_injected_apple_preferences_and_private_feedback(self):
        self.configured()
        reply = self.launch("apple", native_fields=["fork_turns", "model", "reasoning_effort"])
        self.assertIn("injected | xy-apple", reply["activation"])
        self.assertEqual("awaiting_result", self.feedback()["reason"])
        (self.workspace / "board").write_text("board")
        runs = self.finish("DELIVERED", model="example-1", effort="high")
        self.assertEqual("verified", self.cli("deliver", runs=runs)["feedback"])
        row = self.feedback()
        self.assertEqual(("verified", "injected", "example-1", "high"),
                         (row["status"], row["mode"], row["model"], row["effort"]))
        self.assertEqual(row["skills"], row["skills_read"])
        self.assertNotIn(self.owner, json.dumps(row))
        self.assertNotIn(str(self.root), json.dumps(row))
        self.assertIsNone(preferences.read_feedback("codex", "xy-qa", self.root))
        other = self.home / "other"
        other.mkdir()
        self.assertIsNone(preferences.read_feedback("codex", "xy-apple", other))

    def test_injected_missing_effort_cannot_land_or_claim_success(self):
        self.configured()
        self.launch("apple", native_fields=["fork_turns", "model", "reasoning_effort"])
        (self.workspace / "board").write_text("board")
        with self.assertRaisesRegex(TaskGraphError, "effort"):
            self.cli("deliver", runs=self.finish("DELIVERED", model="example-1"))
        self.assertEqual("blocked", self.feedback()["status"])
        self.assertIsNone(self.feedback()["effort"])
        self.assertFalse((self.root / "board").exists())
        self.assertEqual(1, len(write_guard.view(self.root)))

    def test_missing_host_capabilities_prevent_reservation(self):
        self.configured()
        for opts in [dict(isolated_workspace=False), dict(mode="named"), dict(native_fields=["fork_turns", "model"]),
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

    def test_approved_external_source_is_only_reported_after_actual_dynamic_read(self):
        path = self.home / "local skills" / "project-review" / "SKILL.md"
        path.parent.mkdir(parents=True)
        path.write_text("---\nname: project-review\n---\nInspect local layout constraints.\n")
        self.spec.update(skill_sources={"project-review": dict(path=str(path),
                         sha256=records.digest(path.read_bytes()))})
        proposal = self.cli("propose", task=self.spec)
        self.assertEqual("needs_inception", proposal["authorization"])
        user_turn(self.home, self.root, self.pm, "按刚才这个方案开工")
        self.cli("authorize")
        reply = self.launch("worker", native_fields=["fork_turns"])
        self.assertNotIn(str(path), reply["instructions"]["skill_files"])
        (self.workspace / "board").write_text("board")
        self.cli("deliver", runs=self.finish("DELIVERED", extra_reads=[str(path)]))
        record = preferences.read_feedback("codex", "xy-backend", self.root)
        self.assertEqual(["project-review"], record["supplemental_read"])
        self.assertEqual("external", record["skill_sources"]["project-review"])
        self.assertNotIn(str(path), json.dumps(record))

    def test_missing_required_and_optional_skills_have_different_effects(self):
        self.spec.update(required_skills=["absent"], supplemental_skills=["optional"])
        self.cli("propose", task=self.spec)
        self.cli("authorize")
        with self.assertRaises(TaskGraphError):
            self.launch("worker")
        report = preferences.read_feedback("codex", "xy-backend", self.root)
        self.assertEqual(("blocked", "absent"), (report["status"], report["missing_skill"]))
        self.assertFalse(write_guard.view(self.root))
        self.assertEqual(["A"], self.cli("view")["ready"])

    def test_optional_absence_does_not_prevent_binding(self):
        self.spec.update(supplemental_skills=["optional"])
        self.cli("propose", task=self.spec)
        self.cli("authorize")
        self.launch("worker")
        report = preferences.read_feedback("codex", "xy-backend", self.root)
        self.assertEqual(["optional"], report["optional_unavailable"])
        self.assertEqual("writing", self.cli("view")["tasks"][0]["status"])

    def test_task_skills_approved_executed_and_reviewed_separately(self):
        self.spec.update(required_skills=["xy-mobile-ui"], qa_required_skills=["xy-code-standards"],
                         audit_surfaces=["concurrency"], skill_commands={"xy-mobile-ui": "cat board"})
        self.cli("propose", task=self.spec)
        self.cli("authorize")
        worker = self.launch("worker", native_fields=["fork_turns"])
        self.assertIn("xy-mobile-ui", worker["activation"])
        (self.workspace / "board").write_text("board")
        runtime = self.cli("deliver", runs=self.finish("DELIVERED"))["runtime"]
        self.assertEqual(["xy-mobile-ui"], runtime["skill_commands_verified"])
        reviewer = self.launch("reviewer")
        self.assertIn("xy-code-standards", reviewer["activation"])
        reviewed = self.cli("review", verdict="PASS", runs=self.finish("PASS"))["runtime"]
        self.assertIn("concurrency", reviewed["skill_evidence"]["covered_audit_surfaces"])
        with session_flow._plan(self.root, self.pm, write=True) as (state, save):
            state["tasks"]["A"]["reviewer_runtime"]["skill_evidence"]["skills_used"] = []
            save()
        self.assertEqual("recheck_required", self.cli("view")["tasks"][0]["status"])

    def test_interrupted_review_requires_fresh_completed_turn(self):
        self.cli("propose", task=self.spec)
        self.cli("authorize")
        self.launch("worker")
        (self.workspace / "board").write_text("board")
        self.cli("deliver", runs=self.finish("DELIVERED"))
        self.launch("reviewer")
        turn = str(uuid4())
        self.append(self.child,
                    dict(type="event_msg", payload=dict(type="task_started", turn_id=turn)),
                    dict(type="event_msg", payload=dict(type="turn_aborted", turn_id=turn,
                                                        reason="interrupted")))
        with session_flow._plan(self.root, self.pm, write=False) as (state, _):
            binding = state["tasks"]["A"]["binding"]
        with self.assertRaisesRegex(TaskGraphError, "still running"):
            session_native.observe(self.root, self.pm, binding, "PASS")
        self.assertEqual("accepted", self.cli("review", verdict="PASS", runs=self.finish("PASS"))["status"])

    def test_false_reviewer_claim_is_not_accepted(self):
        self.cli("propose", task=self.spec)
        self.cli("authorize")
        self.launch("worker")
        (self.workspace / "board").write_text("board")
        self.cli("deliver", runs=self.finish("DELIVERED"))
        self.launch("reviewer")
        with self.assertRaisesRegex(TaskGraphError, "unobserved"):
            self.cli("review", verdict="PASS", runs=self.finish(
                "PASS", report={"skills_used": ["xy-qa-review", "imaginary"]}))

    def consultation(self):
        (self.root / "board").write_text("board")
        return dict(id="A", revision=1, goal="星河看板", solution="比较展示布局", acceptance="核对现状和取舍",
                    role="xy-uiux", surface_kind="design_ui", solution_consultation=True,
                    task_type="read_only", workflow_level="Full", inputs=["board"], paths=[], commands=[])

    def test_consultation_needs_implementation_and_read_only_scope(self):
        spec = self.consultation()
        for text in ("请实现星河看板", "只读咨询星河看板", "请实现星河看板，先只读咨询吗？"):
            user_turn(self.home, self.root, self.pm, text)
            self.assertEqual("needs_inception", self.cli("propose", task=spec)["authorization"])
            with self.assertRaises(TaskGraphError):
                self.cli("authorize")
        user_turn(self.home, self.root, self.pm, "请实现星河看板，先只读咨询")
        self.assertEqual("direct", self.cli("propose", task=spec)["authorization"])
        self.cli("authorize")
        self.launch("consultant")
        self.assertFalse(write_guard.view(self.root))
        report = dict(facts=["board:1 shows board"], options=["Keep title"], tradeoffs=["No status"])
        self.finish("CONSULTATION " + json.dumps(report) + "\nCONSULTED")
        with self.assertRaises(TaskGraphError):
            self.cli("deliver", runs=[])
        result = self.cli("consult")
        self.assertEqual("consulted", result["status"])
        self.assertEqual(report, result["runtime"]["consultation"])
        self.assertEqual(["board"], result["runtime"]["consultation_reads"])
        self.assertEqual(report, self.cli("view")["tasks"][0]["consultation"])
        self.assertEqual("board", (self.root / "board").read_text())
        (self.root / "board").write_text("changed")
        self.assertEqual("recheck_required", self.cli("view")["tasks"][0]["status"])

    def test_consultation_external_skill_needs_adjacent_scope_without_solution_approval(self):
        spec = self.consultation()
        path = self.home / "project-review" / "SKILL.md"
        path.parent.mkdir()
        path.write_text("---\nname: project-review\n---\nInspect layout.\n")
        spec["skill_sources"] = {"project-review": dict(path=str(path), sha256=records.digest(path.read_bytes()))}
        for replies in (("确认立项",), ("按刚才这个方案开工",), ("再讨论一下", "确认立项，先只读咨询")):
            user_turn(self.home, self.root, self.pm, "请实现星河看板，先只读咨询")
            proposal = self.cli("propose", task=spec)
            self.assertEqual("needs_inception", proposal["authorization"])
            self.assertEqual("确认立项，先只读咨询", proposal["inception_reply"])
            for text in replies:
                user_turn(self.home, self.root, self.pm, text)
            with self.assertRaises(TaskGraphError):
                self.cli("authorize")
        user_turn(self.home, self.root, self.pm, "先看看需要咨询的范围")
        self.cli("propose", task=spec)
        user_turn(self.home, self.root, self.pm, "确认立项，先只读咨询")
        self.cli("authorize")

    def test_bound_review_packet_cannot_replace_original_writer_transcript(self):
        self.cli("propose", task=self.spec)
        self.cli("authorize")
        self.launch("worker")
        (self.workspace / "board").write_text("board")
        original = self.finish("DELIVERED")
        self.cli("deliver", runs=original)
        reply = self.launch("reviewer", contract=True, compact_review=True, codex_resume=True,
                            native_fields=["agent_type", "fork_turns", "task_name"])
        packet = Path(reply["instructions"]["review_packet"])
        body = packet.read_bytes()
        runs = self.finish("PASS")
        transcript = self.root / original[0]["path"]
        backup = transcript.with_suffix(".retained")
        transcript.rename(backup)
        with self.assertRaises(TaskGraphError):
            self.cli("review", verdict="PASS", runs=runs)
        self.assertEqual(packet.read_bytes(), body)
        self.assertEqual("reviewing", self.cli("view")["tasks"][0]["status"])
        backup.rename(transcript)
        self.assertEqual("accepted", self.cli("review", verdict="PASS", runs=runs)["status"])

    def test_native_session_round_trip(self):
        self.assertEqual([], self.cli("view")["tasks"])
        self.cli("propose", task=self.spec)
        self.cli("authorize")
        self.launch("worker")
        (self.workspace / "board").write_text("board")
        old = self.finish("DELIVERED")
        fresh = self.finish("DELIVERED")
        with self.assertRaises(TaskGraphError):
            self.cli("deliver", runs=old)
        self.cli("deliver", runs=fresh)
        self.launch("reviewer")
        runs = self.finish("PASS")
        self.cli("review", verdict="PASS", runs=runs)
        self.cli("close", controlled_document_projection=NO_DOCS)
        self.assertEqual("closed", self.cli("view")["tasks"][0]["status"])
        (self.root / "board").write_text("changed")
        self.assertEqual("recheck_required", self.cli("view")["tasks"][0]["status"])
        self.assertFalse(write_guard.view(self.root))


    def test_protected_exception_through_landing_and_review(self):
        from tests.harness.dispatch.test_session_protected import protected_task
        spec = dict(self.spec, **protected_task(self.root), inputs=["board"])
        (self.root / "board").write_text("board")
        spec["commands"] = spec["standards_exceptions"][0]["verification_commands"] = ["cat board"]
        proposal = self.cli("propose", task=spec)
        user_turn(self.home, self.root, self.pm, proposal["inception_reply"])
        self.cli("authorize")
        self.launch("worker")
        self.assertTrue(write_guard.view(self.root))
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
        self.cli("propose", task=self.spec)
        self.cli("authorize")
        self.launch("worker")
        (self.workspace / "board").write_text("board")
        self.cli("deliver", runs=self.finish("DELIVERED"))
        self.launch("reviewer")
        runs = self.finish("PASS")
        self.cli("review", verdict="PASS", runs=runs)
        (self.root / runs[0]["path"]).rename(self.home / "archived.jsonl")
        self.assertEqual("awaiting_qa", self.cli("retry")["status"])
        self.launch("newreview")
        self.assertFalse(write_guard.view(self.root))
        self.cli("review", verdict="PASS", runs=self.finish("PASS"))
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
        self.assertEqual("needs_inception", proposal["authorization"])
        with self.assertRaises(TaskGraphError):
            self.cli("authorize")
        user_turn(self.home, self.root, self.pm, proposal["inception_reply"])
        self.cli("authorize")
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
        self.assertEqual("recheck_required", self.cli("view")["tasks"][0]["status"])
        self.cli("retry")
        self.launch("fresh")
        self.cli("review", verdict="PASS", runs=self.finish("PASS"))
        (self.root / "board").write_text("new input")
        self.assertEqual("recheck_required", self.cli("view")["tasks"][0]["status"])
        self.assertEqual(guards, write_guard.view(self.root))

    def test_joint_projection_conflict_precedes_dispatch(self):
        self.cli("propose", task=dict(self.spec, document_paths=["docs/PROJECT.md"]))
        self.cli("authorize")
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
            self.cli("propose", task=spec)
            self.cli("authorize", id=name)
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
        self.assertEqual(["recheck_required"] * 2, [t["status"] for t in self.cli("view")["tasks"]])

    def test_claude_native_worker_and_qa(self):
        self.claude_workflow("named")

    def test_claude_injected_worker_and_qa(self):
        self.claude_workflow("injected")

    def test_claude_managed_worktree_worker_and_qa(self):
        self.claude_workflow("named", worktree=True)

    def claude_workflow(self, mode, worktree=False):
        self.host = self.packaged.return_value = "claude"
        self.pm = "claude:" + self.owner
        self.enterContext(patch.dict(os.environ, CLAUDE_CODE_SESSION_ID=self.owner))
        logs = self.home / ".claude/projects"
        self.enterContext(patch.object(host_events, "_claude_projects", return_value=logs))
        user_turn(self.home, self.root, self.pm, "请实现星河看板")
        parent = next(logs.rglob("*.jsonl"))
        self.cli("propose", task=self.spec)
        self.cli("authorize")
        if worktree:
            with self.assertRaisesRegex(TaskGraphError, "managed worktree requires"):
                self.cli("start", mode=mode, capacity={"host_available_subagents": 1},
                         managed_worktree=True, native_fields=["subagent_type"])
        for kind, result in (("writer", "DELIVERED"), ("reviewer", "PASS")):
            options = dict(managed_worktree=True, native_fields=["subagent_type", "isolation"]) if worktree else {}
            start = self.cli("start", mode=mode, capacity={"host_available_subagents": 1}, **options)
            self.assertEqual(mode, start["profile"]["mode"])
            if mode == "injected":
                self.assertEqual("general-purpose", start["profile"]["native_arguments"]["subagent_type"])
            marker = start["marker"]
            agent = "agent" + kind
            call_id = "toolu_" + kind
            child = parent.parent / self.owner / "subagents" / f"agent-{agent}.jsonl"
            child.parent.mkdir(parents=True, exist_ok=True)

            def event(role, block, *, side=True, **metadata):
                row = dict(type=role, uuid=str(uuid4()), sessionId=self.owner,
                           cwd=start["workspace"] if side else str(self.root), isSidechain=side,
                           message=dict(role=role, content=[block], **metadata))
                if side:
                    row["agentId"] = agent
                return row

            launch = dict(type="tool_use", name="Agent", id=call_id, input=dict(
                description=marker, prompt=start["prompt"], **start["profile"]["native_arguments"]))
            if worktree:
                self.assertEqual({"isolation": "worktree"}, start["workspace_arguments"])
                launch["input"].update(start["workspace_arguments"])
                launch["input"]["run_in_background"] = False
                common = dict(prompt_id=str(uuid4()), cwd=str(self.root), session_id=self.owner)
                pre = dict(common, hook_event_name="PreToolUse", tool_name="Agent",
                           tool_input=launch["input"], tool_use_id=call_id)
                create = dict(common, hook_event_name="WorktreeCreate", name="agent-" + agent)
                def hook(payload):
                    return session_flow.claude_worktree(self.root, self.pm, payload)
                with self.assertRaises(TaskGraphError):
                    hook(dict(pre, tool_input=dict(launch["input"], prompt="wrong")))
                with self.assertRaises(TaskGraphError):
                    hook(dict(pre, tool_input=dict(launch["input"], run_in_background=True)))
                hook(pre)
                for invalid in [pre, dict(create, prompt_id="wrong"), dict(create, agent_id="child")]:
                    with self.assertRaises(TaskGraphError):
                        hook(invalid)
                self.assertEqual(start["workspace"], hook(create))
                with self.assertRaises(TaskGraphError):
                    hook(create)
            outcome = event("user", dict(type="tool_result", tool_use_id=call_id), side=False)
            outcome["toolUseResult"] = dict(agentId=agent, status="completed")
            start_event = event("assistant", launch, side=False)
            outcome["parentUuid"] = start_event["uuid"]
            self.append(parent, start_event, outcome)
            ready = event("assistant", dict(type="text", text="READY " + marker),
                          id="msg_ready", stop_reason="end_turn")
            if mode == "named":
                prefix = event("assistant", dict(type="thinking"), id="msg_ready", stop_reason="end_turn")
                tool = event("assistant", dict(type="tool_use", name="Read"), stop_reason="tool_use")
                for invalid in ([tool, prefix, ready], [ready, ready], [ready, prefix],
                                [dict(prefix, message=dict(prefix["message"], id="other")), ready]):
                    child.write_text("")
                    self.append(child, *invalid)
                    with self.assertRaises(TaskGraphError):
                        self.cli("bind", agent=agent)
                child.write_text("")
                self.append(child, prefix)
            self.append(child, ready)
            bound = self.cli("bind", agent=agent)
            self.append(child, event("user", dict(type="text", text=bound["activation"])))
            for path in bound["instructions"]["skill_files"]:
                uid = str(uuid4())
                self.append(child, event("assistant", dict(type="tool_use", name="Read", id=uid,
                    input=dict(file_path=path)), stop_reason="tool_use"),
                    event("user", dict(type="tool_result", tool_use_id=uid, is_error=False,
                                       content=Path(path).read_text())))
            if kind == "writer":
                (Path(start["workspace"]) / "board").write_text("board")
            call = event("assistant", dict(type="tool_use", name="Bash", id=agent,
                                            input=dict(command="cat board")), stop_reason="tool_use")
            response = event("user", dict(type="tool_result", tool_use_id=agent, is_error=False, content="board"))
            self.append(child, call, response, event("assistant", dict(type="text", text=self.terminal(result, marker)),
                                                   stop_reason="end_turn"))
            log = self.root / (kind + ".jsonl")
            self.append(log, call, response)
            runs = [dict(command="cat board", agent_id=agent, exit_code=0,
                         path=log.name, sha256=records.digest(log.read_bytes()))]
            if kind == "writer":
                self.cli("deliver", runs=runs)
            else:
                self.cli("review", verdict="PASS", runs=runs)
        self.cli("close", controlled_document_projection=NO_DOCS)
        self.assertEqual("closed", self.cli("view")["tasks"][0]["status"])

    def test_pm_projects_new_topic_after_independent_acceptance(self):
        from tests.harness.task_graph.test_task_graph_init import ADAPTER
        from tests.harness.dispatch.test_document_projection import decision
        from tests.harness.qa.test_session_delivery import DRAFT, TOPIC

        (self.root / "project.yaml").write_text(ADAPTER)
        topic = self.root / TOPIC
        topic.parent.mkdir(parents=True)
        index = self.root / "docs/PROJECT.md"
        index.write_text("# 项目\n## 主题目录\n")
        draft = DRAFT.replace("订单导出", "星河看板").replace("可导出全部订单", "显示订单")
        projection = dict(controlled_document_projection=dict(decision(TOPIC, index=True), change_type="added"))
        self.spec.update(drafts={TOPIC: draft}, **projection)
        self.cli("propose", task=self.spec)
        self.cli("authorize")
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

    def test_refuse_shared_child_and_retry_without_old_reservation(self):
        self.cli("propose", task=self.spec)
        self.cli("authorize")
        self.assertEqual(["A"], self.cli("view")["ready"])
        with self.assertRaisesRegex(TaskGraphError, "workspace"):
            self.launch("wrong", shared=True)
        self.assertFalse(write_guard.view(self.root))
        launch = self.cli("view")["tasks"][0]["binding"]
        with self.assertRaises(TaskGraphError):
            self.cli("abandon", marker="different")
        self.cli("abandon", marker=launch["marker"])
        with self.assertRaises(TaskGraphError):
            self.cli("bind", agent="retired")
        self.assertEqual(["A"], self.cli("view")["ready"])

    def test_idle_writer_rework_keeps_workspace_and_rotates_marker(self):
        self.cli("propose", task=self.spec)
        self.cli("authorize")
        self.launch("worker")
        (self.workspace / "board").write_text("first")
        writer, child, workspace, marker = self.agent, self.child, self.workspace, self.marker
        self.cli("deliver", runs=self.finish("DELIVERED"))
        self.launch("reviewer")
        self.finish("FAIL")
        self.cli("review", verdict="FAIL")
        self.cli("retry")
        capacity = {"host_available_subagents": 1}
        with self.assertRaises(TaskGraphError):
            self.cli("start", capacity=capacity, reuse_agent=self.agent)
        launch = self.cli("start", capacity=capacity, reuse_agent=writer)
        self.assertTrue(launch["reuse"])
        self.assertEqual(str(workspace), launch["workspace"])
        self.assertNotEqual(marker, launch["marker"])
        thread = launch["thread"]
        turn = str(uuid4())
        self.marker, self.agent, self.child = launch["marker"], writer, child
        self.append(self.parent,
            dict(type="response_item", payload=dict(type="function_call", namespace="collaboration",
                 name="followup_task", call_id=turn, arguments=json.dumps(dict(
                     target=writer, message=launch["prompt"])))),
            dict(type="event_msg", payload=dict(type="item_completed", thread_id=self.owner,
                 item=dict(type="SubAgentActivity", kind="interacted", id=turn, agent_path=writer,
                           agent_thread_id=thread))))
        self.append(child, dict(type="event_msg", payload=dict(type="task_started", turn_id=turn)),
                    dict(type="event_msg", payload=dict(type="task_complete", turn_id=turn,
                         last_agent_message="READY " + self.marker)))
        self.cli("bind", agent=writer, thread=thread)
        (workspace / "board").write_text("fixed")
        self.cli("deliver", runs=self.finish("DELIVERED"))
        self.assertEqual("fixed", (self.root / "board").read_text())

class CodexLaunchContractTest(unittest.TestCase):
    def test_contract_binds_prompt_workspace_profile_and_survives_reuse(self):
        from lib.harness.dispatch.session_native import codex_task_name
        binding = dict(marker="first", kind="reviewer", workspace="/tmp/work",
                       profile=dict(model=None, effort=None, role="xy-qa"))
        name = codex_task_name(binding)
        self.assertRegex(name, r"^awf_[0-9a-f]{64}$")
        for key, value in (("marker", "second"), ("kind", "worker"),
                           ("workspace", "/tmp/other"), ("profile", dict(model="other"))):
            self.assertNotEqual(name, codex_task_name(dict(binding, **{key: value})))
        self.assertEqual(name, codex_task_name(dict(binding, reuse=True,
                                                  marker="second", initial_marker="first")))

    def test_envelope_shape_never_accepts_plaintext_or_empty_messages(self):
        from lib.harness.dispatch.session_native import _opaque_codex_message
        for value in (None, "", "unavailable", "wrong startup", "READY first", "gAAAAAshort"):
            self.assertFalse(_opaque_codex_message(value))
        self.assertTrue(_opaque_codex_message("gAAAAA" + "a" * 240 + "=="))
