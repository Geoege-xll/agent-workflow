"""Compact CLI receipts retain the verified shared-workspace dispatch contract."""
import io
import json
from contextlib import redirect_stdout
from hashlib import sha256
from pathlib import Path
import unittest
from unittest.mock import patch

from lib.harness.dispatch import harness_cli, session_flow, session_native
from lib.harness.task_graph.model import TaskGraphError
from lib.hosts import dispatch_contract
from tests.harness.dispatch import test_session_native as native
from tests.harness.dispatch import test_shared_workspace as shared


class IsolatedHandoffTest(unittest.TestCase):
    def test_cli_transport_keeps_the_complete_parent_turn_for_codex_resume(self):
        fixture = native.NativeSessionTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.configured()
        with patch("tempfile.gettempdir", return_value=str(fixture.home)):
            result = fixture.cli("start", launch_transport="cli", codex_resume=True, native_events=False,
                                 native_fields=["fork_turns", "model", "reasoning_effort", "task_name"],
                                 capacity={"host_available_subagents": 1})
        self.assertEqual(result["cli_arguments"][-2:], ["resume", fixture.owner])
        turn = result["app_server_turn"]
        self.assertEqual(turn["threadId"], fixture.owner)
        text = turn["input"][0]["text"]
        self.assertIn("collaboration.spawn_agent", text)
        expected = dict(result["profile"]["native_arguments"], task_name=result["task_name"], message=result["prompt"])
        self.assertEqual(json.loads(text[text.index("{"):]), expected)


class CompactHandoffTest(unittest.TestCase):
    def setUp(self):
        self.flow = shared.SharedWorkspaceTest()
        self.addCleanup(self.flow.doCleanups)
        self.flow.setUp()

    def test_app_server_only_elides_equivalent_cli(self):
        turn = dict(threadId="pm", input=[dict(type="text", text="launch")])
        launch = dict(cli_prompt="launch", cli_arguments=["resume"], app_server_turn=turn)
        self.assertEqual(dict(app_server_turn=turn), harness_cli._launch_transport(launch.copy(), "app-server"))
        launch["cli_prompt"] = "different"
        self.assertEqual(launch, harness_cli._launch_transport(launch.copy(), "app-server"))

    def test_joint_status_keeps_identity_on_lead_and_all_member_scopes_and_guards(self):
        flow = self.flow
        flow.joint_review(automatic=True)
        full = flow.cli("view")
        compact = flow.cli("view", compact=True)
        self.assertEqual(full, flow.cli("view"))
        self.assertTrue(compact.pop("compact"))
        self.assertEqual(["A", "B"], [row["id"] for row in compact["tasks"]])
        lead, member = compact["tasks"]
        binding = full["tasks"][0]["integration"]["binding"]
        self.assertTrue(binding["shared_review_files"])
        self.assertEqual(lead["integration"]["binding"], dict(role="xy-qa", **{key: binding[key] for key in
                         ("kind", "marker", "agent", "thread", "workspace", "reuse") if key in binding}))
        self.assertEqual(member["integration"], dict(lead=lead["id"], status="reviewing"))
        self.assertEqual(json.dumps(compact).count(binding["marker"]), 1)
        lead["integration"]["binding"] = binding
        member["integration"] = lead["integration"]
        self.assertEqual(compact, full)
        self.assertEqual("accepted", flow.cli("integrate", phase="review", verdict="PASS",
                                               auto_evidence=True)["status"])
        self.assertFalse(flow.guard())

    def test_both_hosts_emit_one_joint_roster_and_keep_retry_and_receipt(self):
        names = [f"task-{i:03}" for i in range(100)]
        retry = dict(action="integrate", data=dict(id=names[-1], phase="start"))
        for phase in (dict(status="failed", next_action=retry), dict(status="accepted", sha256="a" * 64)):
            integration = dict(lead=names[-1], members=names, **phase)
            tasks = [dict(id=name, integration=integration) for name in names]
            before = json.dumps(tasks, separators=(",", ":"))
            for host in ("codex", "claude"):
                owner = self.flow.fixture.owner
                pm = f"{host}:{owner}"
                args = ["--pm-id", pm] if host == "claude" else []
                with (self.subTest(host=host, phase=phase["status"]),
                      patch.dict("os.environ", CODEX_THREAD_ID=owner, CLAUDE_CODE_SESSION_ID=owner),
                      patch("lib.harness.dispatch.native_evidence._check_actor") as actor,
                      patch.object(session_flow, "view", return_value=dict(tasks=tasks)),
                      redirect_stdout(io.StringIO()) as output):
                    harness_cli.main(self.flow.root, {"host": host}, "read", [*args, "--compact", "session-view"])
                    actor.assert_called_once_with(self.flow.root, pm, host)
                    rows = json.loads(output.getvalue())["tasks"]
                    self.assertEqual(json.dumps(tasks, separators=(",", ":")), before)
                    self.assertEqual(rows[-1], tasks[-1])
                    for row in rows[:-1]:
                        self.assertEqual(row["integration"], dict(lead=names[-1], **phase))
                    self.assertLess(len(output.getvalue()), len(before) // 4)

    def test_compact_joint_view_does_not_hide_unmatched_member_details(self):
        job = dict(lead="A", members=["A", "B"], status="accepted", sha256="a" * 64)
        member = dict(id="B", integration=job)
        lead = dict(id="A", integration=dict(job, sha256="b" * 64))
        for tasks in ([member], [lead, member]):
            self.assertEqual(harness_cli._compact_handoff("session-view", dict(tasks=tasks))["tasks"], tasks)

    def test_json_native_events_project_only_the_resident_launch(self):
        flow = self.flow
        flow.approve()
        fields = ["agent_type", "task_name", "fork_turns", "message"]
        options = dict(compact=True, default_workspace=True, native_events=True,
                       native_fields=fields, capacity={"host_available_subagents": 1})
        with self.assertRaises(TaskGraphError):
            flow.cli("start", reuse_agent="/root/unassigned", **options)
        self.assertFalse(flow.guard())
        self.assertEqual("queued", flow.cli("view")["tasks"][0]["status"])
        launch = flow.cli("start", **options)
        self.assertTrue(flow.guard())
        self.assertFalse(launch["reuse"])
        self.assertFalse({"cli_arguments", "cli_prompt", "prompt"} & launch.keys())
        turn = launch["app_server_turn"]
        self.assertEqual(set(turn), {"threadId", "cwd", "input"})
        self.assertEqual(flow.fixture.owner, turn["threadId"])
        self.assertEqual(str(flow.root), turn["cwd"])
        message, = turn["input"]
        self.assertEqual("text", message["type"])
        instruction, arguments = self._native_call(message["text"], "spawn_agent")
        self.assertIn(dispatch_contract.EVENT_RETURN, instruction)
        binding = flow.cli("view")["tasks"][0]["binding"]
        self.assertEqual(launch["marker"], binding["marker"])
        self.assertEqual(launch["id"], binding["task_id"])
        self.assertEqual(session_native.codex_task_name(binding), launch["task_name"])
        self.assertLessEqual(arguments.keys(), set(fields))
        self.assertEqual(dict(binding["profile"]["native_arguments"], task_name=launch["task_name"],
                              message=session_native.prompt(binding["marker"], binding["kind"])), arguments)
        self.assertIn(binding["marker"], arguments["message"])

    def _native_call(self, text, operation):
        instruction, start, fields = text.partition("{")
        self.assertIn("collaboration." + operation, instruction)
        return instruction, json.loads(start + fields)

    def _assert_followup(self, full, reply):
        _, follow = self._native_call(full["app_server_turn"]["input"][0]["text"], "followup_task")
        self.assertEqual(self.flow.agent, follow["target"])
        payload = json.loads(follow["message"][follow["message"].index("{"):])
        instructions = {k: v for k, v in full["instructions"].items() if k != "role_text"}
        self.assertEqual(instructions, reply["instructions"])
        expected = dict(scope=full["scope"], instructions=instructions)
        if "repositories" in full:
            expected["repositories"] = full["repositories"]
        self.assertEqual(expected, payload)
        self.assertEqual(dict(host="codex", agent=self.flow.agent, thread=self.flow.thread, marker=full["marker"]),
                         payload["instructions"]["recipient"])
        self.assertNotIn("activation", reply)
        self.assertEqual(full["activation"], Path(reply["instructions"]["activation_file"]).read_text())
        for key in ("scope", "runtime", "approval", "repositories"):
            if key in full:
                self.assertEqual(full[key], reply[key])

    def test_shared_cli_writer_qa_and_joint_review_keep_literal_transport_and_evidence(self):
        flow = self.flow
        original_cli = flow.cli
        launches, recipients = {}, {}

        def cli(action, **options):
            phase = options.get("phase") if action == "integrate" else action
            if phase not in {"start", "bind"}:
                return original_cli(action, **options)
            options.update(compact=True, launch_transport="cli")
            # Compare the CLI's serialized reply with the actual input to the projection.
            with patch.object(harness_cli, "_compact_handoff", wraps=harness_cli._compact_handoff) as project:
                reply = original_cli(action, **options)
            operation, full = project.call_args.args
            self.assertEqual("session-" + phase, operation)
            self.assertNotIn("app_server_turn", reply)
            self.assertEqual(full["cli_prompt"], reply["cli_prompt"])
            self.assertEqual(full["cli_arguments"], reply["cli_arguments"])
            self.assertEqual(full["app_server_turn"]["input"][0]["text"], reply["cli_prompt"])
            self.assertEqual(["--cd", str(flow.root), "resume", flow.fixture.owner], reply["cli_arguments"])
            self.assertLess(len(json.dumps(reply)), len(json.dumps(full)))
            marker = reply["marker"]
            if phase == "start":
                _, args = self._native_call(reply["cli_prompt"], "spawn_agent")
                self.assertEqual(dict(full["profile"]["native_arguments"], task_name=full["task_name"],
                                      message=full["prompt"]), args)
                self.assertIn(marker, args["message"])
                self.assertNotIn(marker, launches)
                launches[marker] = (full["kind"], "/root/" + args["task_name"])
            else:
                self._assert_followup(full, reply)
                self.assertNotIn(marker, recipients)
                kind = {"writing": "writer", "reviewing": "reviewer"}[reply["status"]]
                recipients[marker] = (kind, flow.agent)
            return reply

        with patch.object(flow, "cli", cli):
            flow.joint_review(automatic=True)
            result = flow.cli("integrate", phase="review", verdict="PASS", auto_evidence=True)
        self.assertEqual("accepted", result["status"])
        self.assertEqual(launches, recipients)
        with session_flow._plan(flow.root, flow.fixture.pm, write=False) as (state, _):
            tasks = state["tasks"]
            joint = tasks["A"]["integration"]
            self.assertEqual(joint["sha256"], result["review"])
            self.assertEqual(joint["receipt"]["runtime"], result["runtime"])
            calls, actors = set(), {}
            for task, key, kind in ((tasks["A"], "delivery", "writer"), (tasks["B"], "delivery", "writer"),
                                    (tasks["A"], "review", "reviewer"), (tasks["B"], "review", "reviewer"),
                                    (joint, "receipt", "reviewer")):
                receipt = task[key]
                run, = receipt["runs"]
                self.assertEqual(task[kind], run["agent_id"])
                self.assertEqual(task[kind], receipt["runtime"]["agent"])
                self.assertEqual(("cat board", 0), (run["command"], run["exit_code"]))
                self.assertEqual(run["sha256"], sha256(Path(run["path"]).read_bytes()).hexdigest())
                self.assertNotIn(run["call_id"], calls)
                calls.add(run["call_id"])
                self.assertNotIn(run["agent_id"], actors)
                actors[run["agent_id"]] = kind
            self.assertCountEqual(recipients.values(), [(kind, agent) for agent, kind in actors.items()])
            items = result["runtime"]["report"]["acceptance_results"]
            self.assertEqual([("A", "PASS"), ("B", "PASS")], [(r["task_id"], r["verdict"]) for r in items])
        self.assertFalse(flow.guard())

    def test_invalid_compact_integration_phases_fail_before_transition(self):
        for phase in (None, "review", "stop", "abandon"):
            with self.subTest(phase=phase):
                self.invoke_rejected(["--compact", "session-integrate"], dict(id="A", phase=phase))

    def test_integration_bind_rejects_caller_supplied_internal_compact_options(self):
        for compact in (False, True):
            for option in ("_compact_codex_bind", "_compact_claude_bind"):
                with self.subTest(compact=compact, option=option):
                    self.invoke_rejected((["--compact"] if compact else []) + ["session-integrate"],
                                         dict(id="A", phase="bind", **{option: True}))

    def test_invalid_compact_delivery_phases_fail_before_transition(self):
        for phase in (None, "review", "bind", "start"):
            with self.subTest(phase=phase):
                self.invoke_rejected(["--compact", "--launch-transport", "cli", "session-deliver"], dict(id="A", phase=phase))

    def test_cli_transport_requires_codex_dispatch(self):
        for host, argv in (
                ("claude", ["--compact", "--launch-transport", "cli", "session-start"]),
                ("codex", ["--compact", "--launch-transport", "cli", "session-view"]),
                ("codex", ["--compact", "--native-events", "--launch-transport", "cli", "session-start"])):
            with self.subTest(host=host, argv=argv):
                self.invoke_rejected(argv, {}, host=host)

    def test_cli_transport_rejects_json_native_events_before_any_transition(self):
        for action, phase in (("start", None), ("bind", None), ("integrate", "start"),
                              ("integrate", "bind"), ("deliver", "patch"), ("deliver", "controller_patch")):
            with self.subTest(action=action, phase=phase):
                payload = dict(id="A", native_events=True)
                if phase:
                    payload["phase"] = phase
                self.invoke_rejected(["--compact", "--launch-transport", "cli", "session-" + action], payload)

    def test_resident_projection_omits_only_the_duplicate_parent_prompt(self):
        flow = self.flow
        flow.approve()
        launch = flow.cli("start", default_workspace=True, native_events=True,
                          native_fields=["agent_type", "task_name", "fork_turns", "message"],
                          capacity={"host_available_subagents": 1})
        original = json.dumps(launch)
        reply = harness_cli._compact_handoff("session-start", launch, native_events=True)
        self.assertEqual(original, json.dumps(launch))
        self.assertFalse({"cli_arguments", "cli_prompt", "prompt"} & reply.keys())
        self.assertNotIn("native_arguments", reply["profile"])
        for key in launch.keys() - {"profile", "cli_arguments", "cli_prompt", "prompt"}:
            self.assertEqual(launch[key], reply[key])
        for key in launch["profile"].keys() - {"resources", "native_arguments"}:
            if key in {"external_skills", "skill_commands", "optional_unavailable"} and not launch["profile"][key]:
                continue
            self.assertEqual(launch["profile"][key], reply["profile"][key])
        self.assertEqual(reply["app_server_turn"]["input"][0]["text"], launch["cli_prompt"])
        _, args = self._native_call(launch["cli_prompt"], "spawn_agent")
        self.assertEqual(dict(launch["profile"]["native_arguments"], task_name=launch["task_name"],
                              message=launch["prompt"]), args)
        flow.marker = launch["marker"]
        flow.spawn(launch, args["task_name"], ready=False)
        bound = flow.bind()
        resident = harness_cli._compact_handoff("session-bind", bound, launch_transport="app-server")
        self.assertEqual(bound["app_server_turn"], resident["app_server_turn"])
        self.assertFalse({"cli_prompt", "cli_arguments"} & resident.keys())
        self._assert_followup(bound, resident)
        launch["cli_prompt"] = "different text"
        self.assertEqual(harness_cli._compact_handoff("session-start", launch, native_events=True)["cli_prompt"],
                         launch["cli_prompt"])
        self.assertIn("app_server_turn", harness_cli._compact_handoff("session-start", launch, launch_transport="cli"))

    def invoke_rejected(self, argv, payload, host="codex"):
        stdin = io.TextIOWrapper(io.BytesIO(json.dumps(payload).encode()))
        with stdin, patch("sys.stdin", stdin), redirect_stdout(io.StringIO()), patch.object(session_flow, "change") as change:
            with self.assertRaises(ValueError):
                harness_cli.main(self.flow.root, {"host": host}, "read" if argv[-1] == "session-view" else "write", argv)
            change.assert_not_called()

    def test_existing_compact_transport_default_and_inline_activation_stay_available(self):
        result = dict(profile=dict(resources=["large"], native_arguments={"fork_turns": "none"}),
                      prompt="READY", cli_prompt="literal", cli_arguments=["resume"], app_server_turn={"input": []})
        reply = harness_cli._compact_handoff("session-start", result)
        self.assertIn("app_server_turn", reply)
        self.assertIn("resources", result["profile"])
        binding = dict(activation="full inline role", instructions=dict(role_text="full inline role", skill_files=["skill"]))
        self.assertEqual("full inline role", harness_cli._compact_handoff("session-bind", binding)["activation"])
        self.assertIn("role_text", binding["instructions"])
