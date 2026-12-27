"""Real Harness routing and JSONL user, launch, result and QA evidence. No package build."""
import io
import json
import os
import shlex
from native_config import preference_contract as preferences
from contextlib import redirect_stdout
from itertools import permutations
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.harness.dispatch import harness_cli, host_events, session_flow, session_native, write_guard
from lib.harness.task_graph import records
from lib.hosts import dispatch_contract, native_processes
from lib.harness.task_graph.model import TaskGraphError
from tests.harness.dispatch.session_fixtures import user_turn
from tests.harness.dispatch.test_session_flow import NO_DOCS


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
        self.assertEqual(dict(turn_id="t", cwd="/tmp", model="m", effort="high", sandbox_policy=policy),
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

    def test_single_quoted_native_read_is_still_one_literal_file(self):
        path = "/tmp/role.activation.txt"
        for literal in (path, "'" + path + "'", '"' + path + '"'):
            self.assertEqual(native_processes._cat_path("cat -- " + literal), path)
            self.assertEqual(native_processes._cat_path("/bin/cat -- " + literal), path)
        for cmd in ("cat -- '$HOME'/role", "cat -- '/tmp/a' '/tmp/b'",
                    "cat -- '/tmp/a' && echo pass", 'cat -- "$HOME"', "cat -- 'unfinished"):
            self.assertIsNone(native_processes._cat_path(cmd))

    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = self.home / "project"
        self.root.mkdir()
        self.owner = str(uuid4())
        self.host = "codex"
        self.content = self.filename = "board"
        self.pm = "codex:" + self.owner
        self.enterContext(patch.dict(os.environ, CODEX_THREAD_ID=self.owner, PLUGIN_DATA="", CLAUDE_PLUGIN_DATA="",
                                         CODEX_HOME=str(self.home / ".codex"), CLAUDE_CONFIG_DIR=str(self.home / ".claude")))
        self.packaged = self.enterContext(patch("lib.hosts.factory.packaged_host", return_value="codex"))
        self.logs = self.home / ".codex/sessions"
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
        if compact_review:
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

    def finish(self, result, *, report=None, extra_reads=(), **context):
        command = "cat " + self.filename
        turn = str(uuid4())
        terminal = self.terminal(result, self.marker, report)
        call = dict(type="response_item", payload=dict(type="function_call", call_id=turn,
                    name="exec_command", arguments=json.dumps({"cmd": command})))
        output = dict(type="response_item", payload=dict(type="function_call_output", call_id=turn,
                      output=json.dumps({"exit_code": 0, "output": self.content})))
        packet = self.bound and self.bound["instructions"].get("review_packet")
        if result in ("PASS", "FAIL") or result.endswith("CONSULTED"):
            context.update(turn_id=turn, cwd=str(self.workspace), sandbox_policy={"type": "read-only"}, approval_policy="never")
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
                                      last_agent_message=terminal)))
        log = self.root / (turn + ".jsonl")
        self.append(log, call, output)
        return [dict(command=command, agent_id=self.agent, exit_code=0,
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

    def test_ui_delivery_requires_the_original_accepted_page(self):
        (self.root / "mock.html").write_text("<main>approved</main>")
        self.cli("propose", task=dict(self.spec, role="xy-web", ui="accepted_prototype", prototype="mock.html"))
        user_turn(self.home, self.root, self.pm, "验收原型并按方案开发")
        self.cli("authorize")
        bound = self.launch("web")
        self.assertIn("xy-ui-design", [Path(p).parent.name for p in bound["instructions"]["skill_files"]])
        (self.workspace / "board").write_text("board")
        initial = self.child.read_bytes()
        with self.assertRaisesRegex(TaskGraphError, "before project standards"):
            self.cli("deliver", runs=self.finish("DELIVERED"))
        self.child.write_bytes(initial)
        self.bound = bound
        runs = self.finish("DELIVERED", extra_reads=[str(self.workspace / "mock.html")])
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
        self.launch("writer", native_fields=["agent_type", "fork_turns", "model", "reasoning_effort"])
        with patch.object(session_native, "parallel_message", return_value={"target": self.agent}):
            for phase in ("probe", "dispatch"):
                turn = session_flow.parallel_turn(self.root, self.pm, [phase, "A"])
                self.assertNotIn("sandboxPolicy", turn)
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
        self.assertEqual(["--cd", str(workspace), "resume", self.owner], start["cli_arguments"])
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

    def test_control_receipts_ignore_ordinary_ready_explanation_but_require_real_stop(self):
        self.cli("propose", task=self.spec)
        self.cli("authorize")
        self.launch("worker")
        binding = self.cli("view")["tasks"][0]["binding"]
        baseline = self.child.read_bytes()
        explanation = "READY 标记和文件名匹配。交接路径中的会话键缺少可核验的宿主绑定，我没有读取该文件。"
        wrong = "xy-" + "0" * 32

        def turn(message, *tool_events):
            uid = str(uuid4())
            self.append(self.child, dict(type="event_msg", payload=dict(type="task_started", turn_id=uid)),
                        *tool_events, dict(type="event_msg", payload=dict(type="task_complete", turn_id=uid,
                              last_agent_message=message)))

        # 首次绑定必须实际收到完整 nonce。裸 READY 和普通解释皆无绑定效力。
        rows = [json.loads(row) for row in baseline.splitlines()]
        for text in (explanation, "READY", "READY " + wrong, "READY " + self.marker + " extra"):
            with self.subTest(first=text):
                self.child.write_bytes(b"")
                self.append(self.child, *rows[:-1], dict(rows[-1], payload=dict(rows[-1]["payload"],
                                                                             last_agent_message=text)))
                with self.assertRaises(TaskGraphError):
                    session_native.observe(self.root, self.pm, binding)
        self.child.write_bytes(baseline)
        session_native.observe(self.root, self.pm, binding)
        stop = "STOPPED " + self.marker
        for text in (explanation, "STOPPED " + self.marker + " is the requested reply", "READY notes"):
            with self.subTest(prose=text):
                self.child.write_bytes(baseline)
                turn(text)
                with self.assertRaises(TaskGraphError):
                    session_native.observe(self.root, self.pm, binding, "STOPPED")
                turn(stop)
                session_native.observe(self.root, self.pm, binding, "STOPPED")
        for text in ("READY " + self.marker, "READY " + wrong, "STOPPED " + wrong, stop):
            with self.subTest(conflicting=text):
                self.child.write_bytes(baseline)
                turn(text)
                turn(stop)
                with self.assertRaises(TaskGraphError):
                    session_native.observe(self.root, self.pm, binding, "STOPPED")
        self.child.write_bytes(baseline)
        turn(explanation, dict(type="response_item", payload=dict(type="function_call", call_id="unfinished",
                                                                  name="exec_command", arguments='{"cmd":"write"}')))
        turn(stop)
        with self.assertRaises(TaskGraphError):
            session_native.observe(self.root, self.pm, binding, "STOPPED")
        self.child.write_bytes(baseline)
        turn(explanation)
        turn(stop)
        with self.assertRaises(TaskGraphError):
            session_native.observe(self.root, self.pm, dict(binding, agent="/root/other"), "STOPPED")

    def test_ordinary_ready_explanation_does_not_supersede_writer_delivery(self):
        self.cli("propose", task=self.spec)
        self.cli("authorize")
        self.launch("worker")
        binding = self.cli("view")["tasks"][0]["binding"]
        (self.workspace / "board").write_text("board")
        self.append(self.child, dict(type="event_msg", payload=dict(type="task_started", turn_id="explanation")),
                    dict(type="event_msg", payload=dict(type="task_complete", turn_id="explanation",
                        last_agent_message="READY 标记和文件名匹配。交接路径中的会话键缺少可核验的宿主绑定，我没有读取该文件。")))
        runs = self.finish("DELIVERED")
        self.assertEqual("awaiting_qa", self.cli("deliver", runs=runs)["status"])
        self.assertEqual("DELIVERED", session_native._control("DELIVERED " + self.marker, binding)[0])
        self.assertIsNone(session_native._control("Explanation\nDELIVERED " + self.marker, binding))
        fail = "FAIL " + self.marker
        self.assertEqual(("FAIL", self.marker), session_native._control("Missing evidence\n" + fail, binding))
        for contradictory in (fail + "\n" + fail, "READY " + self.marker + "\n" + fail,
                              "PASS " + self.marker + "\n" + fail):
            self.assertIsNone(session_native._control(contradictory, binding))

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

    def test_native_activity_supplies_identity_without_pm_transcription(self):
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
            dispatch_contract.settle_native_events("codex", [original_call, result])
            if block == terminal:
                validate_transcript_pair(dict(command="build"), original_call, result, "/tmp")
            else:
                # 历史首块可用于结算，正式命令证据仍须有明确的文本类型。
                with self.assertRaises(TaskGraphError):
                    validate_transcript_pair(dict(command="build"), original_call, result, "/tmp")

        for block in (dict(type="input_image", text="Script completed"), dict(terminal, extra=None),
                      dict(text="Script completed", image_url="image")):
            final = row("function_call_output", "final", output=[block, data])
            with self.subTest(block=block), self.assertRaises(TaskGraphError):
                dispatch_contract.join_codex_waits([call, yielded, wait, progress, final_wait, final])

    def test_native_parallel_completion_requires_all_exits_and_file_settlement(self):
        def activity(key, status, code):
            item = dict(type="CommandExecution", id=key, process_id=key, status=status, exit_code=code)
            return dict(type="event_msg", payload=dict(type="item_completed", item=item))
        call = dict(type="response_item", payload=dict(type="custom_tool_call", call_id="batch",
                    name="exec", input="await Promise.allSettled([tools.exec_command({}),tools.exec_command({})])"))
        output = dict(type="response_item", payload=dict(type="custom_tool_call_output", call_id="batch",
                      output=[dict(text="Script completed")]))
        first = activity("1", "failed", 128)
        last = activity("2", "completed", 0)
        dispatch_contract.settle_native_events("codex", [call, first, last, output])
        live = dict(output, payload=dict(output["payload"], output=[dict(text="Script completed"),
                    dict(text=json.dumps({"result": {"value": {"session_id": 42}}}))]))
        with self.assertRaisesRegex(TaskGraphError, "still running"):
            dispatch_contract.settle_native_events("codex", [call, first, last, live])
        live["payload"]["output"][1]["text"] = json.dumps({"session_id": 2})
        dispatch_contract.settle_native_events("codex", [call, first, last, live])
        for extra in ([], [first], [activity("2", "completed", None)],
                      [last, dict(type="event_msg", payload=dict(type="item_started",
                             item=dict(type="FileChange", id="edit")))]):
            with self.assertRaises(TaskGraphError):
                dispatch_contract.settle_native_events("codex", [call, first, *extra, output])

    def test_process_settlement_does_not_treat_concurrent_images_as_polls(self):
        from lib.hosts.native_processes import process_output_digest

        def row(kind, cid, **fields):
            return dict(type="response_item", payload=dict(type=kind, call_id=cid, **fields))

        def script(cid, source):
            return row("custom_tool_call", cid, name="exec", input=source)

        def result(cid, *blocks):
            return row("custom_tool_call_output", cid, output=[dict(type="input_text", text="Script completed"), *blocks])

        def text(value):
            return dict(type="input_text", text=json.dumps(value))

        def exited(pid, body):
            return dict(type="event_msg", payload=dict(type="item_completed", item=dict(type="CommandExecution",
                        id="exec-" + pid, process_id=pid, status="completed", exit_code=0,
                        process_output_sha=process_output_digest(body))))

        start = dict(type="event_msg", payload=dict(type="task_started", turn_id="work"))
        end = dict(type="event_msg", payload=dict(type="task_complete"))
        launch = [script("build", 'text(await tools.exec_command({cmd:"build"}))'),
                  result("build", text(dict(session_id=81, output="")))]
        cell = [script("shell", 'await eval(load("shell"))()'), script("image", 'await eval(load("image"))()'),
                exited("82", "other command"),
                result("image", dict(type="input_image", image_url="native-image")),
                result("shell", text(dict(exit_code=0, output="other command")))]
        drain = [exited("81", ""), script("poll", 'await eval(load("poll"))()'),
                 result("poll", text(["done", 0]))]
        dispatch_contract.settle_native_events("codex", [start, *launch, *cell, *drain, end])
        with self.assertRaisesRegex(TaskGraphError, "still running"):
            dispatch_contract.settle_native_events("codex", [start, *launch, *cell, end])
        forged = result("shell", text(dict(exit_code=0, output="unmatched command")))
        with self.assertRaises(TaskGraphError):
            dispatch_contract.settle_native_events("codex", [start, *cell[:-1], forged, end])

        # An exit during a dynamic poll is already consumed by that script.
        # It cannot subsequently authorize a different opaque script through defer().
        poll_call = script("owned-poll", 'await eval(load("poll"))()')
        poll_exit = exited("81", "last output")
        poll_result = result("owned-poll", text(dict(exit_code=0, output="last output")))
        other_image = [script("other-image", 'await eval(load("image"))()'),
                       result("other-image", dict(type="input_image", image_url="native-image"))]
        extra_poll = [script("extra-poll", 'await eval(load("poll"))()'),
                      result("extra-poll", text(["done", 0]))]
        detached = [script("other-build", 'text(await tools.exec_command({cmd:"other-build"}))'),
                    result("other-build", text(dict(session_id=85))), exited("85", ""),
                    script("other-drain", 'await eval(load("poll"))()'),
                    result("other-drain", text(["done", 0]))]
        for parallel in (False, True):
            poll = [poll_call, *(other_image[:1] if parallel else []), poll_exit,
                    *(other_image[1:] if parallel else []), poll_result]
            prefix = [start, *launch, *poll]
            for subsequent in ([], detached):
                with self.subTest(parallel=parallel, detached=bool(subsequent), extra_poll=False):
                    dispatch_contract.settle_native_events("codex", [*prefix, *subsequent, end])
                with self.subTest(parallel=parallel, detached=bool(subsequent), extra_poll=True):
                    with self.assertRaisesRegex(TaskGraphError, "missing native process exit evidence"):
                        dispatch_contract.settle_native_events("codex", [*prefix, *subsequent, *extra_poll, end])

        # 同一原生退出同时处于两个脚本的候选集中时，两种回执顺序都必须拒绝复用。
        for results in ([extra_poll[1], poll_result], [poll_result, extra_poll[1]]):
            with self.subTest(reverse=results[0] == extra_poll[1]):
                with self.assertRaises(TaskGraphError):
                    dispatch_contract.settle_native_events("codex", [start, *launch, poll_call, extra_poll[0],
                                                    poll_exit, *results, end])

        # 分离退出和并发脚本自身的退出是两个身份，交错回执仍各自结算一次。
        independent = exited("82", "last output")
        for results in ([extra_poll[1], poll_result], [poll_result, extra_poll[1]]):
            dispatch_contract.settle_native_events("codex", [start, *launch, exited("81", "detached"),
                                            poll_call, extra_poll[0], independent, *results, end])

        # 显式轮询也只能读取一次；原生退出先到或晚到均不能再次归属动态脚本。
        literal = [script("literal", 'text(await tools.write_stdin({session_id:81,chars:""}))'),
                   result("literal", text(dict(exit_code=0, output="last output")))]
        duplicate = [script("literal-again", 'text(await tools.write_stdin({session_id:81,chars:""}))'),
                     result("literal-again", text(dict(exit_code=0, output="last output")))]
        for stream in ([poll_exit, *literal], [literal[0], poll_exit, literal[1]]):
            dispatch_contract.settle_native_events("codex", [start, *launch, *stream, end])
            with self.assertRaises(TaskGraphError):
                dispatch_contract.settle_native_events("codex", [start, *launch, *stream, *duplicate, end])
        with self.assertRaises(TaskGraphError):
            dispatch_contract.settle_native_events("codex", [start, *launch, *literal, poll_call, poll_exit, poll_result, end])

        # 显式轮询 81 时到达的另一个进程的退出仍可由后续轮询读取。
        other_launch = [script("other-build", 'text(await tools.exec_command({cmd:"other-build"}))'),
                        result("other-build", text(dict(session_id=85)))]
        other_exit = exited("85", "detached")
        dispatch_contract.settle_native_events("codex", [start, *launch, *other_launch, literal[0], other_exit,
                                        poll_exit, literal[1], *extra_poll, end])

        # 在退出之后收到此前的运行状态，并不等于读取了退出后的尾部输出。
        running_poll_result = result("literal", text(dict(session_id=81, output="progress")))
        dispatch_contract.settle_native_events("codex", [start, *launch, literal[0], poll_exit,
                                        running_poll_result, *extra_poll, end])

        # Completion-only host records need the same coverage even if the
        # command exit is associated by output digest during a parallel cell.
        batch = script("batch", 'await Promise.allSettled([tools.exec_command({}),tools.exec_command({})])')
        batch_result = result("batch", text(dict(exit_code=0, output="first")),
                              text(dict(exit_code=0, output="second")))
        image = [script("image", 'await eval(load("image"))()'),
                 result("image", dict(type="input_image", image_url="native-image"))]
        for parallel in (False, True):
            for complete in (False, True):
                prefix = [start, batch, *image[:1]] if parallel else [start, *image, batch]
                reports = [exited("83", "first")]
                if complete:
                    reports.append(exited("84", "second"))
                stream = [*prefix, *reports, *(image[1:] if parallel else []), batch_result, end]
                with self.subTest(parallel=parallel, complete=complete):
                    if complete:
                        dispatch_contract.settle_native_events("codex", stream)
                    else:
                        with self.assertRaisesRegex(TaskGraphError, "missing native process exit evidence"):
                            dispatch_contract.settle_native_events("codex", stream)

        # The cell can still be running even after the actual child process was
        # reported as live in its first output segment and then polled to exit.
        running = "Script running with cell ID cell:build\nWall time 1.0 seconds\nOutput:\n"
        yielded = row("custom_tool_call_output", "build", output=[dict(type="input_text", text=running),
                      text(dict(session_id=91, output=""))])
        poll = [script("last-poll", 'text(await tools.write_stdin({session_id:91,chars:""}))'),
                result("last-poll", text(dict(exit_code=0, output="ok")))]
        wait = row("function_call", "cell-wait", name="wait", arguments=json.dumps(dict(cell_id="cell:build")))
        final = row("function_call_output", "cell-wait", output=[dict(type="input_text", text="Script completed")])
        raw = [start, launch[0], yielded, *poll, wait, final, end]
        dispatch_contract.settle_native_events("codex", dispatch_contract.join_codex_waits(raw))
        with self.assertRaises(TaskGraphError):
            dispatch_contract.join_codex_waits(raw[:-2] + [end])
        with self.assertRaises(TaskGraphError):
            dispatch_contract.settle_native_events("codex", dispatch_contract.join_codex_waits([start, launch[0], yielded, wait, final, end]))

    def test_process_exit_reservation_and_consumption_follow_one_identity(self):
        from lib.hosts.native_processes import process_output_digest

        def call(cid, source='await eval(load("poll"))()'):
            return dict(type="response_item", payload=dict(type="custom_tool_call", call_id=cid,
                        name="exec", input=source))

        def result(cid, value):
            return dict(type="response_item", payload=dict(type="custom_tool_call_output", call_id=cid,
                        output=[dict(type="input_text", text="Script completed"),
                                dict(type="input_text", text=json.dumps(value))]))

        def exit_event(pid, output):
            return dict(type="event_msg", payload=dict(type="item_completed", item=dict(type="CommandExecution",
                        id=f"command-{pid}", process_id=str(pid), status="completed", exit_code=0,
                        process_output_sha=process_output_digest(output))))

        def launch(cid, pid):
            return [call(cid, 'text(await tools.exec_command({cmd:"build"}))'),
                    result(cid, dict(session_id=pid))]

        start = dict(type="event_msg", payload=dict(type="task_started", turn_id="work"))
        end = dict(type="event_msg", payload=dict(type="task_complete"))
        first = launch("first", 81)
        second = launch("second", 82)
        native = exit_event(81, "last output")
        other = exit_event(82, "independent output")
        owner = [call("owner"), result("owner", dict(exit_code=0, output="last output"))]
        extra = [call("extra"), result("extra", ["done", 0])]
        literal = [call("literal", 'text(await tools.write_stdin({session_id:81,chars:""}))'),
                   result("literal", dict(exit_code=0, output="last output"))]
        progress = [call("progress"), result("progress", ["observed output", None])]
        running = [literal[0], result("literal", dict(session_id=81, output="progress"))]
        opaque_running = [call("opaque-running"), result("opaque-running", dict(session_id=81, output="progress"))]
        independent = [call("independent"), result("independent", dict(exit_code=0, output="independent output"))]
        conflict = result("independent", dict(exit_code=0, output="last output"))

        # 同一身份的完成回执可以先于原生退出，但预留只允许一次；原生退出结算后不可再读。
        for name, events, valid in (
                ("native-before", [native, *owner], True),
                ("native-during", [owner[0], native, owner[1]], True),
                ("native-after", [*owner, native], True),
                ("native-after-detach", [*extra, native], True),
                ("no-native", owner, False),
                ("double-late-sequential", [*owner, *extra, native], False),
                ("double-late-overlap", [owner[0], extra[0], owner[1], extra[1], native], False),
                ("double-late-reversed", [extra[0], owner[0], extra[1], owner[1], native], False),
                ("reserved-then-claim", [*extra, owner[0], native, owner[1]], False),
                ("reserved-then-overlapping-claim", [extra[0], owner[0], extra[1], native, owner[1]], False),
                ("reserved-then-detached-drain", [*owner, native, *extra], False),
                ("reserved-then-literal", [*owner, *literal, native], False),
                ("reserved-then-late-literal", [*owner, literal[0], native, literal[1]], False),
                ("literal-then-reserve", [*literal, *extra, native], False),
                ("literal-then-claim", [*literal, owner[0], native, owner[1]], False),
                ("literal-late-native", [*literal, native], True),
                ("reserved-late-running", [*owner, running[0], native, running[1]], True),
                ("reserved-late-running-no-redrain", [*owner, running[0], native, running[1], *extra], False),
                ("reserved-late-opaque-running", [*owner, opaque_running[0], native, opaque_running[1]], True),
                ("reserved-opaque-running-no-reset", [*owner, *opaque_running, *extra, native], False),
                ("consumed-then-opaque-running", [*owner, native, *opaque_running], False),
                ("progress-before-terminal", [*progress, *owner, native], True),
                ("progress-before-detached-drain", [*progress, native, *extra], True),
                ("progress-overlaps-native-drain", [progress[0], native, progress[1], *extra], True),
                ("progress-before-detached-drain-duplicate", [*progress, native, *extra, *owner], False),
                ("progress-without-exit", progress, False),
                ("late-running-then-detached-drain", [running[0], native, running[1], *extra], True),
                ("late-running-before-terminal", [*running, *owner, native], True),
                ("reserved-progress-does-not-reset", [*owner, *progress, *extra, native], False),
                ("independent-after-reservation", [*owner, native, *second, independent[0], other, independent[1]], True),
                # 旧预留在新脚本期间结算时，独立退出仍应归属于新脚本；明确匹配旧退出的冲突必须拒绝。
                ("independent-late-reservation-first", [*owner, independent[0], native, other, independent[1]], True),
                ("independent-late-reservation-last", [*owner, independent[0], other, native, independent[1]], True),
                ("conflict-late-reservation-first", [*owner, independent[0], native, other, conflict], False),
                ("conflict-late-reservation-last", [*owner, independent[0], other, native, conflict], False),
                ("independent-launch-then-drain", [*owner, second[0], native, second[1], other, *extra], True),
                ("independent-launch-late-receipt-first", [*owner, second[0], native, other, second[1], *extra], True),
                ("independent-launch-late-receipt-last", [*owner, second[0], other, native, second[1], *extra], True),
                # 旧进程退出发生于独立启动期间，仍由其自己的轮询结算。
                ("live-exit-during-launch-first", [second[0], native, second[1], other, *literal, *extra], True),
                ("live-exit-during-launch-last", [second[0], native, second[1], *literal, other, *extra], True),
                ("live-exit-during-launch-duplicate", [second[0], native, second[1], other, *literal, *extra, *owner], False),
                ("live-exit-during-launch-missing", [second[0], native, second[1], *literal, *extra], False),
                ("live-exit-during-foreground", [second[0], native, other,
                    result("second", dict(exit_code=0, output="independent output")), *literal], True),
                ("live-exit-during-matching-foreground", [second[0], native, exit_event(82, "last output"),
                    result("second", dict(exit_code=0, output="last output")), *literal], True),
                ("live-exit-during-opaque-launch", [independent[0], native, other,
                    result("independent", dict(session_id=82)), *literal, *extra], True),
                ("live-exit-during-opaque-foreground", [independent[0], native, other, independent[1], *literal], True),
                ("live-exit-during-matching-opaque-foreground", [independent[0], native,
                    exit_event(82, "last output"), conflict, *literal], True),
                ("independent-detached", [*second, native, other, *extra], False),
                ("ambiguous-live-reservation", [*second, *owner, native, other], False),
                ("duplicate-native-exit", [*owner, native, native], False)):
            with self.subTest(case=name):
                stream = [start, *first, *events, end]
                if valid:
                    dispatch_contract.settle_native_events("codex", stream)
                else:
                    with self.assertRaises(TaskGraphError):
                        dispatch_contract.settle_native_events("codex", stream)

        # 原生退出可能早于首次运行回执。进度回执不能消费真实尾部输出。
        dispatch_contract.settle_native_events("codex", [start, first[0], native, first[1], *extra, end])
        # 两个真正分离的退出，一次显式轮询与一次动态轮询各结算一个身份。
        dispatch_contract.settle_native_events("codex", [start, *first, *second, native, other, *literal, *extra, end])
        for results in ((owner[1], independent[1]), (independent[1], owner[1])):
            dispatch_contract.settle_native_events("codex", [start, *first, *second, owner[0], independent[0],
                                            native, other, *results, end])
        indistinguishable = exit_event(82, "last output")
        with self.assertRaises(TaskGraphError):
            dispatch_contract.settle_native_events("codex", [start, *first, *second, owner[0], extra[0], native,
                                            indistinguishable, owner[1], extra[1], end])

        # 一份旧预留的迟到退出不能因另一份相同签名的新退出而被掩盖。
        projection = result("independent", ["last output", 0])
        for exits in ((native, indistinguishable), (indistinguishable, native)):
            for receipt in (conflict, projection):
                with self.subTest(case="equal-signatures-reserved", reverse=exits[0] == indistinguishable,
                                  projected=receipt == projection):
                    with self.assertRaises(TaskGraphError):
                        dispatch_contract.settle_native_events("codex", [start, *first, *owner, independent[0],
                                                        *exits, receipt, end])

        # 同一脚本的完整终态签名组可以关联全部退出；部分组不能靠独占回退补齐。
        equal_results = result("owner", dict(exit_code=0, output="last output"))
        equal_results["payload"]["output"].append(dict(type="input_text", text=json.dumps(
            dict(exit_code=0, output="last output"))))
        for exits in ((native, indistinguishable), (indistinguishable, native)):
            dispatch_contract.settle_native_events("codex", [start, owner[0], *exits, equal_results, end])
            with self.assertRaises(TaskGraphError):
                dispatch_contract.settle_native_events("codex", [start, owner[0], *exits, owner[1], end])
            with self.assertRaises(TaskGraphError):
                dispatch_contract.settle_native_events("codex", [start, *first, *extra, owner[0], *exits, equal_results, end])

        # 启动时的调用归属在回执与原生完成事件交错时仍然有效。
        foreground = [first[0], result("first", dict(exit_code=0, output="last output"))]
        for includes_pid in (False, True):
            def started(pid):
                item = dict(type="CommandExecution", id=f"command-{pid}", status="inProgress")
                if includes_pid:
                    item["process_id"] = str(pid)
                return dict(type="event_msg", payload=dict(type="item_started", item=item))

            native_start = started(81)
            for events in ([foreground[0], native_start, native, foreground[1]],
                           [foreground[0], native_start, foreground[1], native],
                           [*foreground, native_start, native]):
                with self.subTest(case="foreground-before-late-script", includes_pid=includes_pid):
                    dispatch_contract.settle_native_events("codex", [start, *events, end])
                    with self.assertRaises(TaskGraphError):
                        dispatch_contract.settle_native_events("codex", [start, *events, *owner, end])

            for events in ([foreground[0], native_start, foreground[1], owner[0], native, owner[1]],
                           [*foreground, native_start, owner[0], native, owner[1]],
                           [foreground[0], native_start, owner[0], native, owner[1], foreground[1]],
                           [foreground[0], owner[0], native_start, foreground[1], native, owner[1]],
                           [foreground[0], owner[0], native_start, native, owner[1], foreground[1]]):
                with self.subTest(case="foreground-overlapping-late-script", includes_pid=includes_pid):
                    with self.assertRaises(TaskGraphError):
                        dispatch_contract.settle_native_events("codex", [start, *events, end])

            # 迟到的前台完成即使遇到后续运行回执，仍属于此前的终态。
            reused = launch("reused", 81)
            for events in ([*reused, native, *owner], [native, *reused, *owner],
                           [*reused, *literal, native]):
                with self.subTest(case="foreground-late-running-reuse", includes_pid=includes_pid):
                    with self.assertRaises(TaskGraphError):
                        dispatch_contract.settle_native_events("codex", [start, foreground[0], native_start,
                                                        foreground[1], *events, end])

            # 可选摘要缺失时，后续脚本报告的运行身份也不能改变启动归属。
            for digest_present in (False, True):
                completion = exit_event(81, "last output")
                if not digest_present:
                    completion["payload"]["item"].pop("process_output_sha")
                for index, events in enumerate(([*reused, completion, *owner],
                                                 [*reused, owner[0], completion, owner[1]],
                                                 [completion, *reused, *owner],
                                                 [*reused, *literal, completion],
                                                 [*reused, literal[0], completion, literal[1]])):
                    with self.subTest(case="late-foreground-optional-digest", includes_pid=includes_pid,
                                      digest_present=digest_present, order=index):
                        with self.assertRaises(TaskGraphError):
                            dispatch_contract.settle_native_events("codex", [start, foreground[0], native_start,
                                                            foreground[1], *events, end])
                for index, events in enumerate(([first[0], native_start, first[1], completion, *owner],
                                                 [first[0], native_start, first[1], owner[0], completion, owner[1]],
                                                 [first[0], native_start, completion, first[1], *owner],
                                                 [first[0], native_start, first[1], completion, *literal])):
                    with self.subTest(case="genuine-running-optional-digest", includes_pid=includes_pid,
                                      digest_present=digest_present, order=index):
                        dispatch_contract.settle_native_events("codex", [start, *events, end])
                        with self.assertRaises(TaskGraphError):
                            dispatch_contract.settle_native_events("codex", [start, *events, *extra, end])
                # 即使启动时另有脚本仍未结束，外部报告也不能使该身份变成可轮询的分离退出。
                for index, events in enumerate(([completion, *owner], [*owner, completion],
                                                 [completion, *literal], [*literal, completion])):
                    with self.subTest(case="foreign-running-during-overlap", includes_pid=includes_pid,
                                      digest_present=digest_present, order=index):
                        with self.assertRaises(TaskGraphError):
                            dispatch_contract.settle_native_events("codex", [start, foreground[0], independent[0], native_start,
                                                            foreground[1], started(82), *reused, *events,
                                                            other, independent[1], end])
                # 两个脚本均在原生启动时进入候选集合；结构化运行身份与显式无输入轮询
                # 可独立确定实际启动。仅依赖不透明终态签名时，竞争归属仍必须拒绝。
                for calls in ((foreground[0], reused[0]), (reused[0], foreground[0])):
                    for index, receipts in enumerate(permutations((foreground[1], reused[1], completion))):
                        for drain in (owner, literal):
                            with self.subTest(case="competing-start-running-report", includes_pid=includes_pid,
                                              digest_present=digest_present, calls=calls[0]["payload"]["call_id"],
                                              order=index,
                                              drain=drain[0]["payload"]["call_id"]):
                                stream = [start, *calls, native_start, *receipts, *drain, end]
                                if drain == literal:
                                    dispatch_contract.settle_native_events("codex", stream)
                                else:
                                    with self.assertRaises(TaskGraphError):
                                        dispatch_contract.settle_native_events("codex", stream)
                    for drain in (owner, literal):
                        with self.subTest(case="competing-start-reserved-before-native", includes_pid=includes_pid,
                                          digest_present=digest_present, drain=drain[0]["payload"]["call_id"]):
                            stream = [start, *calls, native_start, foreground[1], reused[1], *drain, completion, end]
                            if drain == literal:
                                dispatch_contract.settle_native_events("codex", stream)
                            else:
                                with self.assertRaises(TaskGraphError):
                                    dispatch_contract.settle_native_events("codex", stream)
                # 运行身份也可能在原生启动投影前报告。既有运行身份不能抹去
                # 此次启动时另一个前台终态的竞争证据。
                for prefix in ([*reused, foreground[0]], [foreground[0], *reused]):
                    for receipts in ((foreground[1], completion), (completion, foreground[1])):
                        for drain in (owner, literal):
                            with self.subTest(case="running-before-competing-start", includes_pid=includes_pid,
                                              digest_present=digest_present, drain=drain[0]["payload"]["call_id"]):
                                with self.assertRaises(TaskGraphError):
                                    dispatch_contract.settle_native_events("codex", [start, *prefix, native_start,
                                                                    *receipts, *drain, end])
                for drain in (owner, literal):
                    dispatch_contract.settle_native_events("codex", [start, *reused, native_start, completion, *drain, end])

                # 独立脚本仍可结算自己的真实退出，即使旧前台退出缺少摘要。
                for exits in ((completion, other), (other, completion)):
                    dispatch_contract.settle_native_events("codex", [start, foreground[0], native_start, foreground[1],
                                                    independent[0], started(82), *exits, independent[1], end])

            # 正向对照：前台终态有另一份明确归属的原生退出，因此重叠启动中
            # 第二个进程的真实运行回执可以证明分离退出，后续仍只允许读取一次。
            other_literal = [call("other-literal", 'text(await tools.write_stdin({session_id:82,chars:""}))'),
                             result("other-literal", dict(exit_code=0, output="independent output"))]
            for digest_present in (False, True):
                other_completion = exit_event(82, "independent output")
                if not digest_present:
                    other_completion["payload"]["item"].pop("process_output_sha")
                for topology, prefix in (
                        ("exclusive", [foreground[0], native_start, second[0], started(82)]),
                        ("foreground-first", [foreground[0], second[0], native_start, started(82)]),
                        ("running-first", [second[0], foreground[0], native_start, started(82)])):
                    for index, receipts in enumerate(permutations((foreground[1], second[1], native,
                                                                  other_completion))):
                        for drain in (extra, other_literal):
                            with self.subTest(case="independently-attributed-overlap", includes_pid=includes_pid,
                                              topology=topology, digest_present=digest_present, order=index,
                                              drain=drain[0]["payload"]["call_id"]):
                                stream = [start, *prefix, *receipts, *drain]
                                dispatch_contract.settle_native_events("codex", [*stream, end])
                                with self.assertRaises(TaskGraphError):
                                    dispatch_contract.settle_native_events("codex", [*stream, *owner, end])
            # 独占启动已有明确的调用归属，即使其完成晚于另一进程的相同终态签名，
            # 前台回执也必须保留这份归属。另一执行的运行身份仍可读取尾部一次。
            for foreground_digest in (False, True):
                for running_digest in (False, True):
                    foreground_exit = exit_event(81, "last output")
                    running_exit = exit_event(82, "last output")
                    for completion, present in ((foreground_exit, foreground_digest),
                                                (running_exit, running_digest)):
                        if not present:
                            completion["payload"]["item"].pop("process_output_sha")
                    matching_poll = [other_literal[0], result("other-literal",
                                     dict(exit_code=0, output="last output"))]
                    projected_poll = [call("projected-poll"), result("projected-poll", ["last output", 0])]
                    for foreground_call in (foreground[0], call("first")):
                        for index, receipts in enumerate(permutations((foreground[1], second[1],
                                                                      foreground_exit, running_exit))):
                            for drain in (matching_poll, projected_poll):
                                with self.subTest(case="exclusive-start-matching-signatures", includes_pid=includes_pid,
                                                  foreground_digest=foreground_digest, running_digest=running_digest,
                                                  dynamic=foreground_call != foreground[0], order=index,
                                                  drain=drain[0]["payload"]["call_id"]):
                                    stream = [start, foreground_call, native_start, second[0], started(82),
                                              *receipts, *drain]
                                    dispatch_contract.settle_native_events("codex", [*stream, end])
                                    with self.assertRaises(TaskGraphError):
                                        dispatch_contract.settle_native_events("codex", [*stream, *extra, end])
                                    # 缺少额外的原生事件时，字面前台调用自身的完整终态仍有效，
                                    # 但不透明前台或不透明轮询依然缺少独立的退出归属证明。
                                    without_foreground_pair = [event for event in [*stream, end]
                                                               if event is not foreground_exit and event is not native_start]
                                    if foreground_call == foreground[0] and drain == matching_poll:
                                        terminal_calls = set()
                                        dispatch_contract.settle_native_events("codex", without_foreground_pair,
                                                                terminal_calls=terminal_calls)
                                        self.assertIn("first", terminal_calls)
                                        self.assertNotIn("second", terminal_calls)
                                    else:
                                        with self.assertRaises(TaskGraphError):
                                            dispatch_contract.settle_native_events("codex", without_foreground_pair)
            for completions in ((native, indistinguishable), (indistinguishable, native)):
                stream = [start, owner[0], native_start, started(82), *completions]
                dispatch_contract.settle_native_events("codex", [*stream, equal_results, end])
                with self.assertRaises(TaskGraphError):
                    dispatch_contract.settle_native_events("codex", [*stream, owner[1], end])

            # 真实运行回执保留了进程身份，所以启动属于此前的调用不会阻止后续轮询。
            for events in ([first[0], native_start, native, first[1], *owner],
                           [first[0], native_start, first[1], owner[0], native, owner[1]]):
                dispatch_contract.settle_native_events("codex", [start, *events, end])
                with self.assertRaises(TaskGraphError):
                    dispatch_contract.settle_native_events("codex", [start, *events, *extra, end])

            # 独立启动及其真实结果可以在此前前台的迟到完成事件前后结算。
            for exits in ((native, other), (other, native)):
                dispatch_contract.settle_native_events("codex", [start, foreground[0], native_start, foreground[1],
                                                independent[0], started(82), *exits, independent[1], end])
                with self.assertRaises(TaskGraphError):
                    dispatch_contract.settle_native_events("codex", [start, foreground[0], native_start, foreground[1],
                                                    independent[0], started(82), *exits, conflict, end])

    def test_process_launch_origin_is_unique_across_cells_and_turns(self):
        from lib.hosts.native_processes import process_output_digest

        def row(kind, cid, **fields):
            return dict(type="response_item", payload=dict(type=kind, call_id=cid, **fields))

        def launch(cid):
            return row("custom_tool_call", cid, name="exec", input='text(await tools.exec_command({cmd:"build"}))')

        def block(value):
            return dict(type="input_text", text=json.dumps(value))

        def result(cid, *values):
            return row("custom_tool_call_output", cid, output=[dict(text="Script completed"),
                       *(block(value) for value in values)])

        def partial(cid, value):
            return dict(type="native_script_progress", payload=dict(script_call_id=cid, output=[block(value)]))

        def native(key, kind="item_completed"):
            item = dict(type="CommandExecution", id=key, process_id="81", status="inProgress")
            if kind == "item_completed":
                item.update(status="completed", exit_code=0, process_output_sha=process_output_digest("done"))
            return dict(type="event_msg", payload=dict(type=kind, item=item))

        def turn(key):
            return dict(type="event_msg", payload=dict(type="task_started", turn_id=key))

        end = dict(type="event_msg", payload=dict(type="task_complete"))
        running = dict(session_id=81, output="progress")
        terminal = dict(exit_code=0, output="done")
        poll = row("custom_tool_call", "poll", name="exec", input='text(await tools.write_stdin({session_id:81,chars:""}))')
        drain = [poll, result("poll", terminal)]
        first = [launch("first"), result("first", running), native("first-exit"), *drain]
        second = [launch("second"), result("second", running)]
        # 已登记的运行身份不能被新启动复用；换成 cell 中间段也不能绕过来源校验。
        for results in ((result("first", running), result("second", running)),
                        (result("second", running), result("first", running))):
            for prefix in ([launch("first"), launch("second")],
                           [launch("first"), partial("first", running), launch("second"),
                            partial("second", running), native("first-exit"), *drain]):
                suffix = [] if prefix[-1] == drain[-1] else [native("first-exit"), *drain]
                with self.subTest(partial=bool(not suffix), first_result=results[0]["payload"]["call_id"]):
                    with self.assertRaisesRegex(TaskGraphError, "duplicate native process identity"):
                        dispatch_contract.settle_native_events("codex", [turn("work"), *prefix, *results, *suffix, end])
        for label, events in (("consumed", [*first, *second]),
                              ("previous-turn-repeated-execution", [*first, end, turn("next"), launch("second"),
                                                 native("first-exit"), result("second", terminal)])):
            with self.subTest(duplicate=label), self.assertRaises(TaskGraphError):
                dispatch_contract.settle_native_events("codex", [turn("work"), *events, end])

        # 同一 cell 的中间回执与最终汇总可重复；已消费后迟到的汇总也属于原启动。
        dispatch_contract.settle_native_events("codex", [turn("work"), launch("first"), partial("first", running),
                                        partial("first", running), native("first-exit"), *drain,
                                        result("first", running), end])
        # 显式轮询报告相同 ID 属于读取现有进程；真实独立启动允许下一轮复用数值。
        progress = row("custom_tool_call", "progress", name="exec", input=poll["payload"]["input"])
        dispatch_contract.settle_native_events("codex", [turn("work"), *first[:2], progress, result("progress", running),
                                        *first[2:], end])
        new_poll = row("custom_tool_call", "next-poll", name="exec", input=poll["payload"]["input"])
        new_start = native("second-exit", "item_started")
        new_exit = native("second-exit")
        for receipt, completion in ((result("second", running), new_exit),
                                    (new_exit, result("second", running))):
            dispatch_contract.settle_native_events("codex", [turn("work"), *first, end, turn("next"), launch("second"),
                                            new_start, receipt, completion, new_poll, result("next-poll", terminal), end])
        dispatch_contract.settle_native_events("codex", [turn("work"), *first, end, turn("next"), launch("second"),
                                        new_start, new_exit, result("second", terminal), end])

    def test_joined_progress_receipts_keep_one_explicit_launch(self):
        from lib.hosts.native_processes import codex_shell_arguments, process_output_digest

        def row(kind, cid, **fields):
            return dict(type="response_item", payload=dict(type=kind, call_id=cid, **fields))

        def output(kind, cid, header, *values):
            return row(kind, cid, output=[dict(type="input_text", text=header),
                        *(dict(type="input_text", text=value) for value in values)])

        cell = "cell:launch"
        header = f"Script running with cell ID {cell}\nWall time 1.0 seconds\nOutput:\n"
        start = dict(type="event_msg", payload=dict(type="task_started", turn_id="work"))
        end = dict(type="event_msg", payload=dict(type="task_complete"))
        launch = row("custom_tool_call", "launch", name="exec", input='text(await tools.exec_command({cmd:"build"}))')
        running = json.dumps(dict(session_id=81, output="progress"))
        more = json.dumps(dict(session_id=81, output="more progress"))
        terminal = json.dumps(dict(exit_code=0, output="done"))
        yielded = output("custom_tool_call_output", "launch", header, running)
        wait = row("function_call", "wait", name="wait", arguments=json.dumps(dict(cell_id=cell)))
        final_wait = row("function_call", "final-wait", name="wait", arguments=json.dumps(dict(cell_id=cell)))
        final = output("function_call_output", "final-wait", "Script completed")
        native = dict(type="event_msg", payload=dict(type="item_completed", item=dict(type="CommandExecution",
                      id="execution", process_id="81", status="completed", exit_code=0,
                      process_output_sha=process_output_digest("done"))))
        poll = row("custom_tool_call", "poll", name="exec", input='text(await tools.write_stdin({session_id:81,chars:""}))')
        drain = [native, poll, output("custom_tool_call_output", "poll", "Script completed", terminal)]

        for name, value, valid in (
                ("same-process", more, True),
                ("different-process", json.dumps(dict(session_id=82, output="progress")), False),
                ("terminal", terminal, False),
                ("truncated", 'Warning: truncated output (incomplete)', False),
                ("truncated-running", json.dumps(dict(session_id=81, output="Warning: truncated output (incomplete)")), False)):
            with self.subTest(case=name):
                progress = output("function_call_output", "wait", header, value)
                raw = [start, launch, yielded, wait, progress, *drain, final_wait, final, end]
                before = records.json_digest(raw)
                joined = dispatch_contract.join_codex_waits(raw)
                aggregate = next(event for event in joined if "native_wait_chain" in event)
                self.assertEqual([yielded, wait, progress, final_wait, final], aggregate["native_wait_chain"])
                self.assertEqual([running, value], [block["text"] for block in aggregate["payload"]["output"][1:]])
                self.assertEqual("build", codex_shell_arguments(launch["payload"])["cmd"])
                self.assertEqual(before, records.json_digest(raw))
                if valid:
                    dispatch_contract.settle_native_events("codex", joined)
                else:
                    with self.assertRaises(TaskGraphError):
                        dispatch_contract.settle_native_events("codex", joined)

        terminal_first = output("custom_tool_call_output", "launch", header, terminal)
        terminal_again = output("function_call_output", "wait", "Script completed", terminal)
        other = row("custom_tool_call", "another-launch", name="exec", input=launch["payload"]["input"])
        two_launches = row("custom_tool_call", "launch", name="exec",
                           input=launch["payload"]["input"] + ";\n" + launch["payload"]["input"])
        for raw in ([start, launch, terminal_first, wait, terminal_again, end],
                    [start, two_launches, yielded, wait, output("function_call_output", "wait", "Script completed", more),
                     *drain, end],
                    [start, launch, yielded, wait, output("function_call_output", "wait", "Script completed"),
                     other, output("custom_tool_call_output", "another-launch", "Script completed", running),
                     *drain, end]):
            with self.assertRaises(TaskGraphError):
                dispatch_contract.settle_native_events("codex", dispatch_contract.join_codex_waits(raw))

    def test_reused_pid_requires_new_execution_even_when_start_projection_is_late(self):
        def row(kind, cid, **fields):
            return dict(type="response_item", payload=dict(type=kind, call_id=cid, **fields))

        def launch(cid):
            return row("custom_tool_call", cid, name="exec", input='text(await tools.exec_command({cmd:"build"}))')

        def result(cid, value):
            return row("custom_tool_call_output", cid, output=[dict(type="input_text", text="Script completed"),
                       dict(type="input_text", text=json.dumps(value))])

        def native(key, kind, include_pid=True):
            item = dict(type="CommandExecution", id=key, status="inProgress")
            if include_pid:
                item["process_id"] = "81"
            if kind == "item_completed":
                item.update(status="completed", exit_code=0)
            return dict(type="event_msg", payload=dict(type=kind, item=item))

        def turn(key):
            return dict(type="event_msg", payload=dict(type="task_started", turn_id=key))

        def poll(cid):
            return [row("custom_tool_call", cid, name="exec", input='text(await tools.write_stdin({session_id:81,chars:""}))'),
                    result(cid, dict(exit_code=0, output="done"))]

        end = dict(type="event_msg", payload=dict(type="task_complete"))
        running = dict(session_id=81, output="progress")
        first_exit = native("first-execution", "item_completed")
        base = [turn("first"), launch("first"), native("first-execution", "item_started"),
                result("first", running), first_exit, *poll("first-poll"), end,
                turn("second"), launch("second")]
        receipt = result("second", running)
        completion = native("second-execution", "item_completed")
        for includes_pid in (False, True):
            new_start = native("second-execution", "item_started", includes_pid)
            for order in ([new_start, receipt], [receipt, new_start]):
                with self.subTest(includes_pid=includes_pid, running_first=order[0] == receipt):
                    dispatch_contract.settle_native_events("codex", [*base, *order, completion, *poll("second-poll"), end])
                    with self.assertRaises(TaskGraphError):
                        dispatch_contract.settle_native_events("codex", [*base, *order, completion, *poll("second-poll"),
                                                        *poll("duplicate-poll"), end])
        # 已完整结算的前一回合允许同代次新完成身份，缺少新原件或重复旧身份依然拒绝。
        dispatch_contract.settle_native_events("codex", [*base, receipt, completion, *poll("second-poll"), end])
        for invalid in ([*base, receipt, first_exit, *poll("second-poll"), end],
                        [*base, receipt, *poll("second-poll"), end],
                        [row for row in base if row != first_exit] + [receipt, completion, *poll("second-poll"), end]):
            with self.assertRaises(TaskGraphError):
                dispatch_contract.settle_native_events("codex", invalid)
        with self.assertRaises(TaskGraphError):
            dispatch_contract.settle_native_events("codex", [*base, receipt, native("first-execution", "item_started"),
                                            first_exit, *poll("second-poll"), end])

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
        self.assertFalse(write_guard.view(self.root))

    def test_optional_effort_falls_back_without_losing_role_or_model(self):
        self.configured()
        reply = self.launch("apple", native_fields=["fork_turns", "model"])
        self.assertIn("injected | xy-apple", reply["activation"])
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

    def test_approved_external_source_is_only_reported_after_actual_dynamic_read(self):
        path = self.home / "local skills" / "project-review" / "SKILL.md"
        path.parent.mkdir(parents=True)
        path.write_text("---\nname: project-review\n---\nInspect local layout constraints.\n")
        self.spec.update(skill_sources={"project-review": dict(path=str(path),
                         sha256=records.digest(path.read_bytes()))})
        proposal = self.cli("propose", task=self.spec)
        self.assertEqual("direct", proposal["authorization"])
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

    def start_worker(self):
        self.cli("propose", task=self.spec)
        self.cli("authorize")
        self.launch("worker")

    def test_optional_absence_does_not_prevent_binding(self):
        self.spec.update(supplemental_skills=["optional"])
        self.start_worker()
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
        with self.assertRaisesRegex(TaskGraphError, "still running"):
            session_native.observe(self.root, self.pm, binding, "PASS")
        self.assertEqual("accepted", self.cli("review", verdict="PASS", runs=self.finish("PASS"))["status"])

    def test_false_reviewer_claim_is_not_accepted(self):
        self.start_review()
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
        user_turn(self.home, self.root, self.pm, "现在 UI 风格还不够精致，帮我分析一下星河看板怎么优化")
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
        self.assertTrue(result["runtime"]["role_verified"])
        self.assertIn("xy-ui-design", result["runtime"]["skills_read"])
        self.assertEqual(report, result["runtime"]["consultation"])
        self.assertEqual(["board"], result["runtime"]["consultation_reads"])
        self.assertEqual(report, self.cli("view")["tasks"][0]["consultation"])
        self.assertEqual("board", (self.root / "board").read_text())
        (self.root / "board").write_text("changed")
        self.assertEqual("recheck_required", self.cli("view")["tasks"][0]["status"])

    def test_consultation_external_skill_pins_source_and_requires_fresh_user_turn(self):
        spec = self.consultation()
        path = self.home / "project-review" / "SKILL.md"
        path.parent.mkdir()
        path.write_text("---\nname: project-review\n---\nInspect layout.\n")
        spec["skill_sources"] = {"project-review": dict(path=str(path), sha256=records.digest(path.read_bytes()))}
        user_turn(self.home, self.root, self.pm, "按外部规范只读分析星河看板")
        proposal = self.cli("propose", task=spec)
        self.assertEqual("direct", proposal["authorization"])
        self.assertEqual("确认只读咨询", proposal["inception_reply"])
        self.cli("authorize")
        # Same turn cannot propose/authorize a second separate consultation without a new human turn.
        spec2 = dict(spec, id="B", goal="星河看板二期")
        with self.assertRaises(TaskGraphError):
            self.cli("propose", task=spec2)
        user_turn(self.home, self.root, self.pm, "继续分析二期")
        self.cli("propose", task=spec2)
        self.cli("authorize", id="B")

    def test_bound_review_packet_cannot_replace_original_writer_transcript(self):
        self.start_worker()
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
        self.codex_round_trip()
        (self.root / "board").write_text("changed")
        self.assertEqual("recheck_required", self.cli("view")["tasks"][0]["status"])
        self.assertFalse(write_guard.view(self.root))

    def codex_round_trip(self):
        self.assertEqual([], self.cli("view")["tasks"])
        self.assertEqual("direct", self.cli("propose", task=self.spec)["authorization"])
        self.cli("authorize")
        self.launch("worker")
        (self.workspace / self.filename).write_text(self.content)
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
        self.assertEqual((self.root / self.filename).read_text(), self.content)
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
        with self.assertRaises(TaskGraphError):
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
        self.assertEqual("direct", proposal["authorization"])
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
        fresh = self.bound
        original = self.child.read_bytes()
        self.bound = dict(fresh, instructions=dict(fresh["instructions"], skill_files=[]))
        with self.assertRaisesRegex(TaskGraphError, "prior role and Skill reads"):
            self.cli("review", verdict="PASS", runs=self.finish("PASS"))
        self.child.write_bytes(original)
        self.bound = fresh
        reviewed = self.cli("review", verdict="PASS", runs=self.finish("PASS"))
        self.assertIn("xy-qa-review", reviewed["runtime"]["skills_read"])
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
        self.assertEqual(["recheck_required"] * 2, [t["status"] for t in self.cli("view")["tasks"]])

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

    def test_claude_native_tool_id_shapes(self):
        for good in ("aB9Z" * 8, "call_1", "toolu_1"):
            self.assertTrue(session_native.claude_tool_id(good))
        for bad in (None, "", "a" * 31, "a" * 33, "a" * 31 + "/", "toolu_"):
            self.assertFalse(session_native.claude_tool_id(bad))

    def test_claude_native_permission_then_web_delivery_and_independent_review(self):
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

    def test_claude_shared_no_ready_needs_exact_native_stop(self):
        self.spec.update(locks=["ddl:board"])
        self.claude_workflow("named", shared=True, abandon=True)

    def test_claude_vehicle_catalog_retirement_after_source_change(self):
        self.spec.update(role="xy-web", locks=["vehicle-catalog:development-db", "ddl:vehicles"])
        self.claude_workflow("named", shared=True, vehicle=True)

    def test_claude_shared_static_validation_binds_physical_script_adapter_and_each_page(self):
        from contextlib import chdir
        from lib.documents import validate_prototype_workspace as validator
        from lib.harness.dispatch import session_claude_guard as guard
        from lib.harness.qa import session_delivery
        from tests.prototype.test_prototype_workspace import write_valid_project, bind_requirement_documents
        root = write_valid_project(self.home / "design")
        bind_requirement_documents(root)
        self.packaged.return_value = "claude"
        pm = "claude:" + self.owner
        with patch("lib.hosts.dispatch_contract.claude_prototype_prefix", side_effect=TaskGraphError("missing validator")):
            self.assertIsNone(session_flow.permissions(root, pm)["claude_prototype_prefix"])
        prefix = session_flow.permissions(root, pm)["claude_prototype_prefix"]
        with patch.dict(os.environ, CLAUDE_PLUGIN_DATA=str(self.home / "private-data")):
            self.assertEqual(guard.prototype_prefix(root),
                             ["/usr/bin/env", "CLAUDE_PLUGIN_DATA=" + str(self.home / "private-data"), *prefix])
        with patch.dict(os.environ, CLAUDE_PLUGIN_DATA=str(root / "private-data")):
            with self.assertRaises(TaskGraphError):
                guard.prototype_prefix(root)
        self.assertIn("-ISB", prefix)
        self.assertEqual(Path(prefix[4]), Path(__file__).resolve().parents[3] /
                         "lib/documents/validate_prototype_workspace.py")
        base = "docs/standards/prototype"
        task = dict(self.spec, role="xy-uiux", paths=[base + "/new.html", base + "/extra.html"],
                    ui="prototype_only")
        command = shlex.join([*prefix, base, "--adapter", "project.yaml", "--standalone", "--json",
                              "--page", "new.html", "--page", "extra.html"])
        self.assertEqual(command, session_delivery.prototype_command(root, task, "claude", shared=True))
        single = dict(task, paths=[base + "/settings.html"])
        approved = session_delivery.prototype_command(root, single, "claude", shared=True)
        with chdir(root), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(validator.main(shlex.split(approved)[4:]), 0)
        self.assertIn("dependency_fingerprint", json.loads(output.getvalue())["pages"][0])
        self.assertNotEqual(command, approved)
        self.assertIsNone(session_delivery.prototype_command(root, self.spec, "claude", shared=True))

    def shared_claude_hooks(self, parent):
        from platforms.claude.hooks import session_start
        from plugins import source_pack

        entry = Path(__file__).resolve().parents[3]
        record = self.home / "record"
        self.enterContext(patch.dict(os.environ, CLAUDE_PROJECT_DIR=str(self.root)))
        self.enterContext(patch.object(session_start, "PLUGIN", entry))
        self.enterContext(patch.object(session_start, "ENTRY", entry, create=True))
        self.enterContext(patch.object(session_start, "package_identity", return_value=("xy-workflow", "source")))
        self.enterContext(patch.object(source_pack, "SESSION_ENTRY", entry))
        self.enterContext(patch.object(source_pack, "session_data", return_value=record))

        def preflight(tool, uid, args, *, deny=False, **actor):
            event = dict(hook_event_name="PreToolUse", session_id=self.owner, cwd=str(self.root),
                         tool_name=tool, tool_use_id=uid, tool_input=args)
            result = session_start.hook_output(dict(event, **(actor or {"agent_type": session_start.PM_AGENT})))
            if deny:
                self.assertEqual(result["permissionDecision"], "deny")
            else:
                self.assertIsNone(result)

        def authorize_start(data):
            prefix = shlex.join(["/bin/bash", "-p", str(entry / "plugins/xy-harness"), "write",
                                 "--session-data", str(record), "--pm-id", self.pm, "--compact", "session-start"])
            args = dict(command=prefix + " " + shlex.quote(json.dumps(data)))
            uid = uuid4().hex
            call = dict(type="tool_use", id=uid, name="Bash", input=args)
            self.append(parent, dict(type="assistant", uuid=str(uuid4()), sessionId=self.owner,
                        cwd=str(self.root), isSidechain=False, message=dict(role="assistant", content=[call])))
            with self.assertRaisesRegex(TaskGraphError, "PreToolUse"):
                self.cli("start", compact=True, default_workspace=True, **data)
            preflight("Bash", uid, args)
            preflight("Bash", uid, args)
            with self.assertRaisesRegex(TaskGraphError, "PreToolUse"):
                self.cli("start", compact=True, default_workspace=True, **dict(data, mode="auto"))
            start = self.cli("start", compact=True, default_workspace=True, **data)
            response = dict(type="tool_result", tool_use_id=uid, is_error=False)
            self.append(parent, dict(type="user", uuid=str(uuid4()), sessionId=self.owner,
                        cwd=str(self.root), isSidechain=False, message=dict(role="user", content=[response])))
            return start

        return preflight, authorize_start

    def test_claude_joint_review_adapter_requires_both_snapshot_and_input(self):
        tasks, context = {}, []
        for name, digest in (("W", "a" * 64), ("S", "b" * 64), ("T", None)):
            scope = dict(goal=name, acceptance_items=["verify " + name], paths=[name], private_note="omit")
            tasks[name] = dict(approval=dict(scope=scope), goal="unapproved")
            context.append(dict(task_id=name, adapter=f"{name}/project.yaml", adapter_sha256=digest))
        joint = dict(members=[dict(scope=dict(id=name)) for name in tasks])
        binding = dict(shared_inputs=["W/project.yaml", "T/project.yaml"])
        rows = session_flow._claude_review_scope(tasks, joint, binding, context)
        self.assertEqual([True, False, False], [row["adapter_readable"] for row in rows])
        for row, name in zip(rows, tasks, strict=True):
            self.assertEqual(row["task_id"], name)
            self.assertEqual(row["scope"], dict(goal=name, acceptance_items=["verify " + name], paths=[name]))

    def check_claude_review_binding(self, bound, command, manual):
        with session_flow._plan(self.root, self.pm, write=False) as (state, _):
            task = state["tasks"]["A"]
            binding = task["binding"]
        activation = Path(bound["instructions"]["activation_file"]).read_text()
        digest = records.digest(self.content.encode())
        digests = [digest]
        changes = [dict(task_id="A", approval=task["approval"]["digest"],
                        files={self.spec["paths"][0]: dict(before=None, after=[digest, 0])},
                        repositories=task["delivery"]["repositories"])]
        self.assertEqual(binding["review_changes"], changes)
        scope, = binding["review_scope"]
        self.assertEqual(scope["task_id"], "A")
        self.assertFalse(scope["adapter_readable"])
        for key in ("goal", "acceptance", "commands", "paths"):
            self.assertEqual(scope["scope"][key], self.spec[key])
        parts = [changes, [scope]]
        if manual:
            self.assertNotIn("review_command_status", binding)
        else:
            run, = bound["instructions"]["review_runs"]
            self.assertIs(type(run["exit_code"]), int)
            self.assertEqual(run["exit_code"], 0)
            body = Path(run["path"]).read_bytes()
            self.assertNotIn(b'"exit_code"', body)
            self.assertIs(json.loads(body.splitlines()[1])["message"]["content"][0]["is_error"], False)
            statuses = [dict(task_id="A", kind="writer", command=command, sha256=records.digest(body), exit_code=0)]
            self.assertEqual(binding["review_command_status"], statuses)
            parts.extend([statuses, {run["path"]: records.digest(body)}])
            digests.append(run["sha256"])
        for part in parts:
            self.assertIn(json.dumps(part, ensure_ascii=False, sort_keys=True, separators=(",", ":")), activation)
        return digests

    def denied_review_read(self, child, event, marker, *, guide=None):
        original = child.read_bytes()
        previous = json.loads(original.splitlines()[-1])
        uid = "call_rejected"
        reason = ("PreToolUse:Read hook error: [no_match] Wait for the PM to verify the native "
                  "binding, role and execution directory.")
        call = event("assistant", dict(type="tool_use", name="Read", id=uid,
                     input=dict(file_path=str(guide or self.root / "docs/STANDARDS.md"))), stop_reason="tool_use")
        reply = event("user", dict(type="tool_result", tool_use_id=uid, is_error=True, content=reason))
        reply.update(sourceToolAssistantUUID=call["uuid"], toolUseResult="Error: " + reason,
                     toolDenialKind="permission-rule", permissionDecision=dict(decision="reject", source="hook",
                     reasonType="hook", reasonCode="hook:PreToolUse"))
        report = "Status: BLOCKED. Activation complete." if guide else "Read blocked\nFAIL " + marker
        failed = event("assistant", dict(type="text", text=report), stop_reason="end_turn")
        terminal = "STOPPED " + marker
        request = event("user", {})
        request.update(isMeta=True, origin={"kind": "coordinator"})
        request["message"]["content"] = ("The coordinator sent a message while you were working:\n" + terminal
                                         + "\n\nAddress this before completing your current task.")
        stop = event("assistant", dict(type="text", text=terminal), stop_reason="end_turn")
        tail = [call, reply, failed, request, stop]
        for row in tail:
            row["parentUuid"] = previous["uuid"]
            previous = row
        if guide:
            for field, value in (("input", dict(file_path=str(self.root / "PLUGIN.md"))),
                                 ("input", dict(file_path=str(guide), limit=1)), ("name", "Bash")):
                bad = json.loads(json.dumps(call))
                bad["message"]["content"][0][field] = value
                child.write_bytes(original)
                self.append(child, bad, *tail[1:])
                with self.subTest(field=field), self.assertRaises(TaskGraphError):
                    self.cli("stop")
            lines = [json.loads(row) for row in original.splitlines()]
            lines[-1]["message"]["content"][0]["content"] = "truncated"
            child.write_bytes(b"")
            self.append(child, *lines, *tail)
            with self.assertRaises(TaskGraphError):
                self.cli("stop")
            self.assertFalse(write_guard.view(self.root))
        for field, row, value in (("permissionDecision", reply, {}), ("toolDenialKind", reply, "other"),
                                  ("sourceToolAssistantUUID", reply, "wrong"), ("parentUuid", request, "wrong"),
                                  ("origin", request, {}), ("toolUseResult", reply, "ok"),
                                  ("uuid", failed, call["uuid"]), ("message", stop, failed["message"])):
            child.write_bytes(original)
            self.append(child, *(dict(item, **{field: value}) if item is row else item for item in tail))
            with self.subTest(field=field), self.assertRaises(TaskGraphError):
                self.cli("stop")
            self.assertFalse(write_guard.view(self.root))
        child.write_bytes(original)
        self.append(child, call, reply, failed)
        with self.assertRaises(TaskGraphError):
            self.cli("stop")
        with self.assertRaises(TaskGraphError):
            if guide:
                self.cli("deliver", phase="patch")
            else:
                self.cli("review", verdict="FAIL", auto_evidence=True)
        self.assertFalse(write_guard.view(self.root))
        self.append(child, request, stop)
        if guide == self.root / "docs/STANDARDS.md":
            guide.parent.mkdir(exist_ok=True)
            guide.write_text("new standard")
            with self.assertRaises(TaskGraphError):
                self.cli("stop")
            self.assertFalse(write_guard.view(self.root))
            guide.unlink()
        self.assertEqual(self.cli("stop")["status"], "failed")
        self.assertFalse(write_guard.view(self.root))
        if guide:
            self.assertEqual(self.cli("retry")["status"], "queued")

    def claude_workflow(self, mode, shared=False, abandon=False, manual=False, rejected=False,
                        rejected_read=False, rejected_guide=False, rejected_standard=False, vehicle=False):
        self.host = self.packaged.return_value = "claude"
        self.pm = "claude:" + self.owner
        self.enterContext(patch.dict(os.environ, CLAUDE_CODE_SESSION_ID=self.owner))
        logs = self.home / ".claude/projects"
        self.enterContext(patch.object(host_events, "_claude_projects", return_value=logs))
        name = self.spec["paths"][0]
        request = "请在根目录创建 " + name if name.endswith(".html") else "请实现星河看板"
        user_turn(self.home, self.root, self.pm, request)
        parent = next(logs.rglob("*.jsonl"))
        if shared:
            preflight, authorize_start = self.shared_claude_hooks(parent)
            self.spec.update(commands=["/bin/cat -- " + name])
            if name.endswith(".html"):
                preflight("Write", "toolu_pm", dict(file_path=str(self.root / name), content="native permission"))
                self.assertFalse((self.root / name).exists())
                self.assertFalse(self.cli("view")["tasks"])
        command, = self.spec["commands"]
        self.cli("propose", task=self.spec)
        self.cli("authorize")
        for kind, result in (("writer", "DELIVERED"), ("reviewer", "PASS")):
            options = dict(id="A", mode=mode, capacity={"host_available_subagents": 1})
            if shared:
                options.update(native_fields=["subagent_type"])
                for overrides in (dict(mode="injected"), dict(reuse_agent="old")):
                    with self.assertRaisesRegex(TaskGraphError, "fresh named Claude"):
                        self.cli("start", default_workspace=True, **dict(options, **overrides))
                with self.assertRaises(TaskGraphError):
                    self.cli("start", default_workspace=True, **options)
                start = authorize_start(options)
            else:
                start = self.cli("start", **options)
            self.assertEqual(mode, start["profile"]["mode"])
            if mode == "injected":
                self.assertEqual("general-purpose", start["profile"]["native_arguments"]["subagent_type"])
            marker = start["marker"]
            agent = "agent" + kind
            call_id = uuid4().hex if shared else "toolu_" + kind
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
            outcome = event("user", dict(type="tool_result", tool_use_id=call_id), side=False)
            outcome["toolUseResult"] = dict(agentId=agent, status="completed")
            start_event = event("assistant", launch, side=False)
            outcome["parentUuid"] = start_event["uuid"]
            self.append(parent, start_event)
            if shared:
                self.assertEqual(start["workspace"], str(self.root))
                actor = dict(agent_type=start["profile"]["selector"], agent_id=agent)
                preflight("Agent", call_id, launch["input"])
                preflight("Agent", call_id, launch["input"])
                preflight("Read", "toolu_early", dict(file_path=str(self.root / name)), **actor)
            if name.endswith(".html"):
                self.check_late_launch()
            self.append(parent, outcome)
            if abandon:
                for target in ("other", agent):
                    preflight("SendMessage", "toolu_stop", dict(to=target, message="STOPPED " + marker),
                              deny=False)
                with self.assertRaises(TaskGraphError):
                    self.cli("abandon", marker=marker)
                self.assertTrue(write_guard.view(self.root))
                self.append(child, event("assistant", dict(type="text", text="STOPPED " + marker),
                                          stop_reason="end_turn"))
                self.assertEqual(self.cli("abandon", marker=marker, agent=agent)["status"], "queued")
                self.assertFalse(write_guard.view(self.root))
                return
            ready = event("assistant", dict(type="text", text="READY " + marker),
                          id="msg_ready", stop_reason="end_turn")
            if mode == "named":
                prefix = event("assistant", dict(type="thinking"), id="msg_ready", stop_reason="end_turn")
                tool = event("assistant", dict(type="tool_use", name="Read"), stop_reason="tool_use")
                for invalid in ([tool, prefix, ready], [ready, ready], [ready, prefix],
                                [prefix, dict(prefix, message=dict(prefix["message"], id="other")), ready],
                                [dict(prefix, message=dict(prefix["message"], id="other")), ready]):
                    child.write_text("")
                    self.append(child, *invalid)
                    with self.assertRaises(TaskGraphError):
                        self.cli("bind", agent=agent)
                child.write_text("")
                self.append(child, prefix, event("assistant", dict(type="redacted_thinking"),
                                                id="msg_ready", stop_reason="end_turn"))
            self.append(child, ready)
            bound = self.cli("bind", agent=agent, compact=shared)
            if vehicle:
                guard, = write_guard.view(self.root)
                self.assertEqual(["ddl:vehicles"], guard["locks"])
                Path(bound["instructions"]["activation_file"]).unlink()
                child.write_text("")
                stop = event("assistant", dict(type="text", text="STOPPED " + marker), stop_reason="end_turn")
                for bad in (dict(stop, agentId="different"), dict(stop, sessionId=str(uuid4())),
                            dict(stop, cwd=str(self.home)), event("assistant", dict(type="text", text="completed"),
                                                                  stop_reason="end_turn")):
                    child.write_text("")
                    self.append(child, bad)
                    result = session_flow.change(self.root, self.pm, "recover", {})
                    self.assertTrue(result["retained"][0]["reason"])
                    self.assertEqual([guard], write_guard.view(self.root))
                child.write_text("")
                self.append(child, stop)
                saved = child.read_bytes()
                self.append(child, event("assistant", dict(type="tool_use", id="later", name="Write"),
                                         stop_reason="tool_use"))
                with self.assertRaisesRegex(TaskGraphError, "still active"):
                    self.cli("stop")
                child.write_bytes(saved)
                result = session_flow.change(self.root, self.pm, "recover", {})
                self.assertEqual([guard["owner"]], result["recovered"])
                self.assertFalse(write_guard.view(self.root))
                return
            if rejected:
                uid = "call_first"
                reason = ("PreToolUse:Read hook error: [invalid_record] The plugin or session binding "
                          "could not be verified. Ask the PM to inspect it.")
                call = event("assistant", dict(type="tool_use", name="Read", id=uid,
                             input=bound["instructions"]["first_read"]), stop_reason="tool_use")
                reply = event("user", dict(type="tool_result", tool_use_id=uid, is_error=True, content=reason))
                reply.update(parentUuid=call["uuid"], sourceToolAssistantUUID=call["uuid"],
                             toolUseResult="Error: " + reason, toolDenialKind="permission-rule",
                             permissionDecision=dict(decision="reject", source="hook",
                                                     reasonType="hook", reasonCode="hook:PreToolUse"))
                blocked = event("assistant", dict(type="text", text="BLOCKED"), stop_reason="end_turn")
                stop = event("assistant", dict(type="text", text="STOPPED " + marker), stop_reason="end_turn")
                before = child.read_bytes()
                numeric_error = dict(reply["message"]["content"][0], is_error=1)
                for tail in ([call, reply, blocked], [call, reply, stop],
                             [call, dict(reply, uuid=None), blocked, stop],
                             [call, dict(reply, uuid=call["uuid"]), blocked, stop],
                             [call, reply, blocked, dict(stop, uuid=blocked["uuid"])],
                             [call, reply, dict(blocked, message=dict(blocked["message"], id="same")),
                              dict(stop, message=dict(stop["message"], id="same"))],
                             [call, dict(reply, message=dict(reply["message"], role="assistant")), blocked, stop],
                             [call, dict(reply, message=dict(reply["message"], content=[numeric_error])), blocked, stop],
                             [call, dict(reply, sourceToolAssistantUUID="wrong"), blocked, stop],
                             [call, dict(reply, permissionDecision={}), blocked, stop],
                             [call, reply, reply, blocked, stop],
                             [call, dict(reply, toolUseResult="ok"), blocked, stop]):
                    child.write_bytes(before)
                    self.append(child, *tail)
                    with self.assertRaises(TaskGraphError):
                        self.cli("stop")
                    self.assertFalse(write_guard.view(self.root))
                child.write_bytes(before)
                prefix = event("assistant", dict(type="thinking"), id="msg_stop", stop_reason="end_turn")
                self.append(child, call, reply, blocked, prefix, dict(stop, message=dict(stop["message"], id="msg_stop")))
                with self.assertRaises(TaskGraphError):
                    self.cli("deliver", phase="patch")
                self.assertEqual(self.cli("stop")["status"], "failed")
                self.assertFalse(write_guard.view(self.root))
                self.assertEqual(self.cli("retry")["status"], "queued")
                return
            legacy_writer = False
            if shared:
                preflight("Write", "toolu_write_" + agent, dict(file_path=str(self.root / name), content="no"),
                          deny=False, **actor)
                preflight("Bash", "toolu_misrouted", dict(command=command), deny=True,
                          agent_id=agent, agent_type="another:role")
                if kind == "writer":
                    preflight("Bash", "toolu_earlycmd", dict(command=command), deny=False, **actor)
            activation_read = None
            original_reads = []

            def private_read(path, *, first=False):
                uid = "toolu_" + uuid4().hex
                arguments = dict(file_path=path)
                if first:
                    self.assertEqual(arguments, bound["instructions"]["first_read"])
                preflight("Read", uid, arguments, **actor)
                body = Path(path).read_text()
                numbered = "\n".join(f"{number}→{line}" for number, line in enumerate(body.splitlines(), 1))
                self.append(child, event("assistant", dict(type="tool_use", name="Read", id=uid,
                            input=arguments), stop_reason="tool_use"),
                            event("user", dict(type="tool_result", tool_use_id=uid, is_error=False,
                                               content=numbered)))
                return uid

            def reject_damaged_read(path, uid, action, **payload):
                original = child.read_bytes()
                rows = [json.loads(line) for line in original.splitlines()]
                call = next(row for row in rows if row["message"]["content"][0].get("id") == uid)
                response = next(row for row in rows if row["message"]["content"][0].get("tool_use_id") == uid)
                for fault in ("missing", "wrong-path", "truncated", "replayed", "partial-input", "wrong-tool"):
                    damaged = json.loads(json.dumps(rows))
                    if fault == "missing":
                        damaged = [row for row in damaged if row["uuid"] not in {call["uuid"], response["uuid"]}]
                    elif fault == "replayed":
                        index = next(i for i, row in enumerate(damaged) if row["uuid"] == response["uuid"])
                        damaged[index + 1:index + 1] = [call, response]
                    else:
                        item = next(row for row in damaged if row["uuid"] ==
                                    (response["uuid"] if fault == "truncated" else call["uuid"]))["message"]["content"][0]
                        if fault == "wrong-path":
                            item["input"]["file_path"] = str(self.home / "wrong-original")
                        elif fault == "partial-input":
                            item["input"]["limit"] = 1
                        elif fault == "wrong-tool":
                            item.update(name="Bash", input=dict(command="cat -- " + shlex.quote(path)))
                        else:
                            item["content"] = item["content"][:max(1, len(item["content"]) // 2)]
                    child.write_text("\n".join(json.dumps(row) for row in damaged) + "\n")
                    with self.subTest(kind=kind, read=path, fault=fault), self.assertRaises(TaskGraphError):
                        self.cli(action, **payload)
                    self.assertFalse(write_guard.view(self.root))
                    if kind == "writer":
                        self.assertFalse((self.root / name).exists())
                child.write_bytes(original)

            if shared:
                self.assertNotIn("activation", bound)
                activation = bound["instructions"]["activation_file"]
                self.assertTrue(Path(activation).is_absolute())
                self.assertEqual("Do not open PLUGIN.md" in Path(activation).read_text(), bool(legacy_writer or rejected_standard))
                if kind == "writer":
                    self.assertEqual("Never probe unlisted paths" in Path(activation).read_text(),
                                     legacy_writer)
                activation_read = private_read(activation, first=True)
            else:
                self.append(child, event("user", dict(type="text", text=bound["activation"])))
            for path in bound["instructions"]["skill_files"]:
                uid = "toolu_" + uuid4().hex
                if shared:
                    preflight("Read", uid, dict(file_path=path), **actor)
                self.append(child, event("assistant", dict(type="tool_use", name="Read", id=uid,
                    input=dict(file_path=path)), stop_reason="tool_use"),
                    event("user", dict(type="tool_result", tool_use_id=uid, is_error=False,
                                       content=Path(path).read_text())))
            if rejected_guide or rejected_standard:
                package = session_flow.session_roles.PACKAGE
                guide = package / "PLUGIN.md"
                if rejected_standard:
                    for path in self.spec["inputs"]:
                        private_read(str(self.root / path))
                    private_read(str(package / "platforms/shared/skills/xy-code-standards/references/rules.md"))
                    private_read(str(self.root / "project.yaml"))
                    guide = self.root / "docs/STANDARDS.md"
                preflight("Read", "call_rejected", dict(file_path=str(guide)), deny=True, **actor)
                self.denied_review_read(child, event, marker, guide=guide)
                return
            if shared:
                for run in bound["instructions"].get("review_runs", []):
                    path = run["path"]
                    self.assertTrue(Path(path).is_absolute())
                    self.assertEqual(run["sha256"], records.digest(Path(path).read_bytes()))
                    original_reads.append((path, private_read(path)))
                if kind == "reviewer":
                    self.assertEqual(bool(original_reads), not manual)
                    review_digests = self.check_claude_review_binding(bound, command, manual)
                    if rejected_read:
                        self.denied_review_read(child, event, marker)
                        return
            if kind == "writer":
                if shared:
                    args = dict(file_path=str(self.root / name), content=self.content)
                    preflight("Write", "toolu_direct", args, **actor)
                    self.append(child, event("assistant", dict(type="tool_use", name="Write", id="toolu_direct",
                                input=args), stop_reason="tool_use"),
                                event("user", dict(type="tool_result", tool_use_id="toolu_direct",
                                                   is_error=False, content="written")))
                (Path(start["workspace"]) / name).write_text(self.content)
            if shared and kind == "reviewer" and not rejected_read:
                ordinary = dict(command="git status --short")
                preflight("Bash", "toolu_extra_query", ordinary, **actor)
                self.append(child, event("assistant", dict(type="tool_use", name="Bash", id="toolu_extra_query",
                            input=ordinary), stop_reason="tool_use"),
                            event("user", dict(type="tool_result", tool_use_id="toolu_extra_query",
                                               is_error=False, content="")))
            uid = "toolu_" + agent
            if shared:
                preflight("Bash", "toolu_other_" + agent, dict(command=command + " > other"), deny=legacy_writer, **actor)
                preflight("Bash", uid, dict(command=command), **actor)
            call = event("assistant", dict(type="tool_use", name="Bash", id=uid,
                                            input=dict(command=command)), stop_reason="tool_use")
            response = event("user", dict(type="tool_result", tool_use_id=uid, is_error=False, content=self.content))
            self.append(child, call, response)
            if kind == "reviewer" and shared and not manual:
                for block_type in ("thinking", "redacted_thinking"):
                    self.append(child, event("assistant", dict(type=block_type), id="msg_review", stop_reason="end_turn"))
            self.append(child, event("assistant", dict(type="text", text=self.terminal(result, marker)),
                                     id="msg_review", stop_reason="end_turn"))
            proof = dict(auto_evidence=True)
            if not shared or manual:
                log = self.root / (kind + ".jsonl")
                if shared:
                    log = self.root / ".awf/evidence" / (marker + "-0.jsonl")
                    log.parent.mkdir(parents=True, exist_ok=True)
                    preflight("Write", "toolu_evidence", dict(file_path=str(log), content="\n".join(
                              json.dumps(row) for row in (call, response)) + "\n"))
                self.append(log, call, response)
                proof = dict(runs=[dict(command=command, agent_id=agent, exit_code=0,
                             path=str(log.relative_to(self.root)), sha256=records.digest(log.read_bytes()))])
            if kind == "writer":
                self.cli("deliver", **proof)
            else:
                if shared:
                    original = child.read_bytes()
                    for source in review_digests:
                        self.assertIn(source.encode(), original)
                        child.write_bytes(original.replace(source.encode(), b"0" * 64, 1))
                        with self.assertRaises(TaskGraphError):
                            self.cli("review", verdict="PASS", **proof)
                        self.assertFalse(write_guard.view(self.root))
                        child.write_bytes(original)
                    for path, read_id in original_reads:
                        reject_damaged_read(path, read_id, "review", verdict="PASS", **proof)
                if shared and not rejected_read:
                    original = child.read_bytes()
                    rows = original.splitlines(keepends=True)
                    args = dict(file_path=str(self.root / name), content=self.content)
                    claimed_write = event("assistant", dict(type="tool_use", id="toolu_extra_write",
                                                           name="Write", input=args), stop_reason="tool_use")
                    written = event("user", dict(type="tool_result", tool_use_id="toolu_extra_write",
                                                 is_error=False, content="written"))
                    check_index = next(i for i, row in enumerate(rows) if json.loads(row)["message"]["content"][0].get("id") == uid)
                    child.write_bytes(b"".join(rows[:check_index]) + b"".join((json.dumps(row) + "\n").encode()
                                      for row in (claimed_write, written)) + b"".join(rows[check_index:]))
                    with self.assertRaisesRegex(TaskGraphError, "independent role performed"):
                        self.cli("review", verdict="PASS", **proof)
                    child.write_bytes(original)
                self.cli("review", verdict="PASS", **proof)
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
            self.cli("propose", task=spec)
            self.cli("authorize", id=name)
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
        self.start_worker()
        (self.workspace / "board").write_text("first")
        self.content = "first"
        writer, child, workspace, marker = self.agent, self.child, self.workspace, self.marker
        self.cli("deliver", runs=self.finish("DELIVERED"))
        self.launch("reviewer")
        item, = self.bound["scope"]["acceptance_items"]
        report = dict(acceptance_results=[dict(task_id="A", item=item, verdict="FAIL",
                      finding="The board still contains the incorrect first result.", run_index=0, uncovered_reason="")])
        failure = "SKILL_EVIDENCE " + json.dumps(report) + "\nFAIL " + self.marker
        with patch.object(self, "terminal", return_value=failure):
            self.finish("FAIL")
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

    def test_envelope_shape_never_accepts_plaintext_or_empty_messages(self):
        from lib.hosts.native_generation import _opaque_codex_message
        for value in (None, "", "unavailable", "wrong startup", "READY first", "gAAAAAshort"):
            self.assertFalse(_opaque_codex_message(value))
        self.assertTrue(_opaque_codex_message("gAAAAA" + "a" * 240 + "=="))

    def test_opaque_reuse_requires_one_attributed_turn_and_exact_pm_instruction(self):
        from copy import deepcopy
        owner, thread = str(uuid4()), str(uuid4())
        profile = dict(role="xy-uiux", selector="xy-uiux", mode="named", model="preferred", effort="low")
        binding = dict(kind="writer", reuse=True, codex_resume=True, launch_contract="codex-task-v1",
                       profile=profile, workspace="/writer", marker="new", previous_marker="old",
                       initial_marker="old", thread=thread)
        name = session_native.codex_task_name(binding)
        agent = binding["agent"] = "/root/" + name

        def event(kind, **fields):
            return dict(type="event_msg", payload=dict(type=kind, **fields))

        def context(turn, root):
            return dict(type="turn_context", payload=dict(turn_id=turn, root_turn_id=root, cwd="/writer",
                        sandbox_policy=dict(type="workspace-write", exclude_tmpdir_env_var=True, exclude_slash_tmp=True)))

        def call(method, identifier, **args):
            return dict(type="response_item", payload=dict(type="function_call", namespace="collaboration",
                        name=method, call_id=identifier, arguments=json.dumps(dict(message="gAAAAA" + "a"*200, **args))))

        def activity(kind, identifier):
            return event("item_completed", thread_id=owner, turn_id="pm", item=dict(type="SubAgentActivity",
                         kind=kind, id=identifier, agent_path=agent, agent_thread_id=thread))

        ready = session_native.prompt("new", "writer")
        text = dispatch_contract.codex_reuse_prompt(agent, ready, True)
        pm = [dict(type="session_meta", payload={}),
              call("spawn_agent", "launch", task_name=name, fork_turns="none", agent_type="xy-uiux",
                   model="preferred", reasoning_effort="low"), activity("started", "launch"),
              event("task_started", turn_id="pm", root_turn_id="pm"), context("pm", "pm"),
              event("item_completed", thread_id=owner, turn_id="pm", item=dict(type="UserMessage",
                    content=[dict(type="text", text=text, text_elements=[])])),
              call("followup_task", "send", target=agent), activity("interacted", "send"),
              event("task_complete", turn_id="pm", root_turn_id="pm")]
        spawn = dict(parent_thread_id=owner, depth=1, agent_path=agent, agent_role="xy-uiux")
        child = [dict(type="session_meta", payload=dict(id=thread, cwd="/writer",
                      source=dict(subagent=dict(thread_spawn=spawn))))]
        for turn, result in (("one", "READY old"), ("two", "DELIVERED old"), ("three", "READY new")):
            root = "pm" if turn == "three" else "earlier"
            child.extend([event("task_started", turn_id=turn, root_turn_id=root, turn_attribution=dict(
                          turn_id=turn, initiating_agent_path="/root", parent_turn_id=root, root_turn_id=root)),
                          context(turn, root), event("task_complete", turn_id=turn, root_turn_id=root,
                          last_agent_message=result)])

        def observe(parent_rows, child_rows):
            def rows(path, select, **kwargs):
                data = child_rows if kwargs.get("child") else parent_rows
                return [value for i, row in enumerate(data) if (value := select(i, row)) is not None]
            with patch.object(session_native.native_generation.pm_inputs, "_pm_paths", return_value=["pm"]), \
                    patch.object(session_native.native_generation.pm_inputs, "_pm_metadata"), \
                    patch.object(host_events, "_child_rollouts", return_value=["child"]), \
                    patch.object(session_native.native_generation, "_rows", side_effect=rows):
                session_native.observe(Path("/project"), "codex:" + owner, binding)

        observe(pm, child)
        for label, change in (
            ("instruction", lambda p, c: p[5]["payload"]["item"]["content"][0].update(text=text + "!")),
            ("owner", lambda p, c: p[5]["payload"].update(thread_id="other")),
            ("target", lambda p, c: p.__setitem__(6, call("followup_task", "send", target="/root/other"))),
            ("workspace", lambda p, c: p[4]["payload"].update(cwd="/project")),
            ("receipt", lambda p, c: p[7]["payload"]["item"].update(id="other")),
            ("interruption", lambda p, c: p[-1]["payload"].update(type="turn_aborted")),
            ("duplicate", lambda p, c: p.extend(p[3:])),
            ("extra tool", lambda p, c: p.insert(6, p[6])),
            ("parent", lambda p, c: c[-3]["payload"]["turn_attribution"].update(parent_turn_id="other")),
            ("context", lambda p, c: c[-2]["payload"].update(root_turn_id="other")),
            ("completion", lambda p, c: c[-1]["payload"].update(root_turn_id="other")),
            ("premature tool", lambda p, c: c.insert(-1, p[6])),
        ):
            with self.subTest(label=label):
                parent_rows, child_rows = deepcopy((pm, child))
                change(parent_rows, child_rows)
                with self.assertRaises(TaskGraphError):
                    observe(parent_rows, child_rows)

    def test_codex_legacy_multi_agent_v1_launch_gives_actionable_diagnostic(self):
        owner = str(uuid4())
        binding = dict(kind="writer", marker="xy-marker", launch_contract="codex-task-v1",
                       workspace="/project", codex_task="worker_1",
                       profile=dict(role="xy-backend", mode="injected", selector="xy-backend"))
        parent_rows = [
            dict(type="session_meta", payload={}),
            dict(type="response_item", payload=dict(
                type="function_call", namespace="multi_agent_v1", name="spawn_agent",
                call_id="call_v1", arguments=json.dumps(dict(message="READY", fork_context=False)),
            )),
        ]

        def rows(path, select, **kwargs):
            return [value for i, row in enumerate(parent_rows) if (value := select(i, row)) is not None]

        with patch.object(session_native.native_generation.pm_inputs, "_pm_paths", return_value=["pm"]), \
                patch.object(session_native.native_generation.pm_inputs, "_pm_metadata"), \
                patch.object(session_native.native_generation, "_rows", side_effect=rows):
            with self.assertRaisesRegex(TaskGraphError, r"missing matching native launch.*multi_agent_v2"):
                session_native._codex(Path("/project"), owner, "/root/worker_1", "thread-1", binding)
