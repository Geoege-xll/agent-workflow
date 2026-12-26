"""Session native creation options and serial Writer reuse over host-format JSONL."""
import json
import os
import shlex
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.harness.dispatch import session_native as sn, session_roles
from lib.harness.task_graph.model import TaskGraphError
from tests.harness.dispatch.session_fixtures import user_turn


class SessionReceiptTest(unittest.TestCase):
    def test_isolated_claude_logs_require_matching_private_host_root(self):
        config = self.home / "isolated"
        data = config / "plugins/data/xy-workflow-inline"
        data.mkdir(parents=True)
        projects = config / "projects"
        parent = projects / "test"
        parent.mkdir(parents=True)
        log = parent / (self.owner + ".jsonl")
        log.write_text("{}\n")
        with patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(config), CLAUDE_PLUGIN_DATA=str(data)):
            self.assertEqual(log, sn.host_events._prepared_parent("claude", self.owner))
            self.assertEqual({"CLAUDE_PLUGIN_DATA": str(data)}, sn.design_resource_env("claude"))
            with patch.dict(os.environ, CLAUDE_PLUGIN_DATA=str(self.home)):
                with self.assertRaises(TaskGraphError):
                    sn.host_events._prepared_parent("claude", self.owner)
            projects.chmod(0o777)
            with self.assertRaises(TaskGraphError):
                sn.host_events._prepared_parent("claude", self.owner)
            projects.chmod(0o700)
            real = projects.rename(config / "moved")
            projects.symlink_to(real, target_is_directory=True)
            with self.assertRaises(TaskGraphError):
                sn.host_events._prepared_parent("claude", self.owner)

    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, CODEX_HOME=str(self.home / ".codex"),
                                     CLAUDE_CONFIG_DIR=str(self.home / ".claude")))
        self.root = self.home / "project"
        self.root.mkdir()
        self.owner = str(uuid4())
        self.thread = str(uuid4())
        self.agent = "/root/api"
        self.profile = dict(role="xy-backend", selector="xy-backend", model="test-model", effort="high", skills=[])
        self.binding = dict(agent=self.agent, thread=self.thread, workspace=str(self.home / "isolated"),
                            marker="first", kind="writer", profile=self.profile)

    def append(self, path, *rows):
        with path.open("a") as stream:
            for row in rows:
                print(json.dumps(row), file=stream)

    def codex(self):
        self.pm = "codex:" + self.owner
        user_turn(self.home, self.root, self.pm, "start")
        self.parent = next(self.home.rglob("*.jsonl"))
        self.child = self.parent.with_name(self.parent.name.replace(self.owner, self.thread))
        self.enterContext(patch.object(sn.host_events.native, "_codex_sessions",
                                       return_value=self.home / ".codex/sessions"))
        injected = self.profile.get("mode") == "injected"
        self.invoke("spawn_agent", "started", "first", task_name="api", fork_turns="none",
                    model="test-model", reasoning_effort="high",
                    **({} if injected else {"agent_type": "xy-backend"}))
        spawn = dict(parent_thread_id=self.owner, depth=1, agent_path=self.agent, agent_role="default" if injected else "xy-backend")
        self.append(self.child, dict(type="session_meta", payload=dict(
            id=self.thread, cwd=self.binding["workspace"], source=dict(subagent=dict(thread_spawn=spawn)))))
        self.turn("READY first")

    def invoke(self, name, kind, marker, **args):
        self.append(self.parent, dict(type="response_item", payload=dict(
            type="function_call", namespace="collaboration", name=name, call_id=marker,
            arguments=json.dumps(dict(message=sn.prompt(marker, self.binding["kind"]), **args)))),
            dict(type="event_msg", payload=dict(type="item_completed", thread_id=self.owner,
                 item=dict(type="SubAgentActivity", kind=kind, id=marker, agent_path=self.agent,
                           agent_thread_id=self.thread))))

    def turn(self, text, *extra):
        turn = str(uuid4())
        self.append(self.child, dict(type="event_msg", payload=dict(type="task_started", turn_id=turn)),
                    *extra, dict(type="event_msg", payload=dict(type="task_complete",
                                 turn_id=turn, last_agent_message=text)))

    def reuse(self):
        self.binding.update(reuse=True, marker="second", initial_marker="first", previous_marker="first")

    def test_codex_parent_turn_uses_requested_workspace_and_host_policy(self):
        turn = sn.codex_turn("codex:" + self.owner, self.root, "literal")
        self.assertEqual(self.owner, turn["threadId"])
        self.assertEqual(str(self.root), turn["cwd"])
        self.assertEqual(set(turn), {"threadId", "cwd", "input"})
        self.assertEqual([dict(type="text", text="literal")], turn["input"])

    def test_parallel_message_checks_idle_receipts_and_activation_before_dispatch(self):
        self.profile_for("codex", "injected")
        self.binding.update(codex_resume=True, launch_contract="codex-task-v1", marker="xy-" + "a" * 32)
        task = dict(binding=self.binding, approval=dict(scope={"paths": ["src/A"]}))
        marker = self.binding["marker"]
        with patch.object(sn, "_codex", return_value=(["READY " + marker], [], None)) as logs, patch.object(sn, "_runtime"):
            with self.assertRaises(TaskGraphError):
                sn.parallel_message(self.root, "codex:" + self.owner, task, "unknown")
            probe = sn.parallel_message(self.root, "codex:" + self.owner, task, "probe")
            self.assertEqual(self.agent, probe["target"])
            self.assertIn("BOUND " + marker, probe["message"])
            with patch.object(sn, "read_file", return_value=session_roles.activation(self.profile, marker).encode()):
                direct = sn.parallel_message(self.root, "codex:" + self.owner, task, "dispatch")
            logs.return_value = (["READY " + marker, "BOUND " + marker], [], None)
            with patch.object(sn, "read_file", return_value=b"changed"):
                with self.assertRaisesRegex(TaskGraphError, "activation changed"):
                    sn.parallel_message(self.root, "codex:" + self.owner, task, "dispatch")
            with (patch.object(sn, "read_file", return_value=session_roles.activation(self.profile, marker).encode()),
                  patch.object(session_roles, "_verified_material", wraps=session_roles._verified_material) as verify):
                message = sn.parallel_message(self.root, "codex:" + self.owner, task, "dispatch")["message"]
            verify.assert_called_once_with(self.profile)
            self.assertEqual(direct["message"], message)
            self.assertIn("DELIVERED " + marker, message)
            self.assertIn("Batch independent authorized reads", message)
            self.assertIn("Never combine verification calls", message)
            scope = message.split("Approved task data: ", 1)[1]
            self.assertEqual(json.loads(scope), task["approval"]["scope"])
            for skill in self.profile["skills"]:
                self.assertIn(skill + "/SKILL.md", message)
            self.binding["review_standards"] = {"/project/approved.html": "a" * 64}
            original = session_roles.bound_activation_bundle(self.binding)[0]
            with patch.object(sn, "read_file", return_value=original.encode()):
                sn.parallel_message(self.root, "codex:" + self.owner, task, "dispatch")
            logs.return_value = (["READY " + marker, "BOUND " + marker, "BOUND " + marker], [], None)
            with self.assertRaises(TaskGraphError):
                sn.parallel_message(self.root, "codex:" + self.owner, task, "dispatch")

    def test_parallel_preflight_rejects_pending_or_repeated_followup(self):
        self.codex()
        def check():
            return sn._codex(self.root, self.owner, self.agent, self.thread, self.binding, preflight=True)
        self.assertEqual(["READY first"], check()[0])
        args = dict(target=self.agent, message="Use no tools. Do no work. Reply exactly BOUND first")
        call = dict(type="response_item", payload=dict(type="function_call", namespace="collaboration",
                    name="followup_task", call_id="probe", arguments=json.dumps(args)))
        self.append(self.parent, call)
        with self.assertRaises(TaskGraphError):
            check()
        self.append(self.parent, dict(type="event_msg", payload=dict(type="item_completed", thread_id=self.owner,
                    item=dict(type="SubAgentActivity", kind="interacted", id="probe", agent_path=self.agent,
                              agent_thread_id=self.thread))))
        with self.assertRaises(TaskGraphError):
            check()
        self.turn("BOUND first")
        self.assertEqual(["READY first", "BOUND first"], check()[0])
        self.append(self.parent, call)
        with self.assertRaises(TaskGraphError):
            check()

    def test_codex_resume_keeps_cwd_and_inherits_host_policy(self):
        for kind in ("writer", "reviewer"):
            self.binding["kind"] = kind
            for policy in (None, {"type": "workspace-write", "writable_roots": ["/tmp"]}, {"type": "read-only"}):
                sn._check_resume_context(dict(cwd=self.binding["workspace"], sandbox_policy=policy), self.binding)
            with self.assertRaises(TaskGraphError):
                sn._check_resume_context(dict(cwd=str(self.root)), self.binding)

    def test_codex_resume_activation_file_requires_complete_first_read(self):
        events = self.codex_evidence("injected")
        self.binding.update(codex_resume=True, marker="xy-" + "a" * 32)
        activation = session_roles.activation(self.profile, self.binding["marker"])
        command = "cat -- " + shlex.quote(str(sn.activation_path(self.binding)))
        reads = self.command(command, activation)
        stream = [dict(type="event_msg", payload=dict(type="task_started", turn_id="activation")),
                  events[0], *reads, *events[2:],
                  dict(type="event_msg", payload=dict(type="task_complete", turn_id="activation"))]
        self.assertTrue(sn._runtime("codex", self.binding, stream, True)["role_verified"])
        for first in ([dict(type="event_msg", payload=dict(type="user_message", message=activation))],
                      self.command(command, activation[:40]),
                      self.command("pwd", activation),
                      self.command(command + ".wrong", activation)):
            with self.subTest(first=first), self.assertRaises(TaskGraphError):
                sn._runtime("codex", self.binding, stream[:2] + first + stream[4:], True)

    def test_browser_review_preserves_isolated_workspace_without_imposing_policy(self):
        binding = dict(self.binding, kind="reviewer", browser_scratch="/private/browser-scratch",
                       workspace="/private/reviewer-copy")
        sn._check_resume_context(dict(cwd=binding["workspace"]), binding)
        with self.assertRaises(TaskGraphError):
            sn._check_resume_context(dict(cwd="/private/original"), binding)

    def ready_reused_codex(self):
        self.reuse()
        self.invoke("followup_task", "interacted", "second", target=self.agent)
        self.turn("READY second")

    def test_legacy_reviewer_binding_inherits_current_host_permissions(self):
        binding = dict(self.binding, kind="reviewer", shared_workspace=True,
                       host_permissions=True, review_no_escalation=True)
        turn = sn.shared_turn("codex:pm", binding, "review")
        self.assertEqual({"threadId", "cwd", "input"}, set(turn["app_server_turn"]))
        self.assertEqual(["--cd", binding["workspace"], "resume", "pm"], turn["cli_arguments"])
        sn._check_resume_context(dict(cwd=binding["workspace"], approval_policy="on-request"), binding)

    def test_codex_explicit_options_and_reuse(self):
        self.codex()
        sn.observe(self.root, self.pm, self.binding)
        for key in ("model", "effort", "selector"):
            with self.subTest(key=key), self.assertRaises(TaskGraphError):
                sn.observe(self.root, self.pm, dict(self.binding, profile={**self.profile, key: "changed"}))
        self.turn("DELIVERED first")
        sn.observe(self.root, self.pm, self.binding, "DELIVERED")
        self.ready_reused_codex()
        sn.observe(self.root, self.pm, self.binding)
        with self.assertRaises(TaskGraphError):
            sn.observe(self.root, self.pm, dict(self.binding, kind="reviewer"))
        with self.assertRaises(TaskGraphError):
            sn.observe(self.root, self.pm, dict(self.binding, previous_marker="wrong"))
        self.turn("DELIVERED second")
        sn.observe(self.root, self.pm, self.binding, "DELIVERED")
        self.turn("READY second")
        with self.assertRaises(TaskGraphError):
            sn.observe(self.root, self.pm, self.binding)

    def test_reuse_rejects_tool_before_readiness(self):
        self.codex()
        self.turn("DELIVERED first")
        self.reuse()
        self.invoke("followup_task", "interacted", "second", target=self.agent)
        self.turn("READY second", dict(type="response_item", payload=dict(type="function_call")))
        with self.assertRaisesRegex(TaskGraphError, "tool before"):
            sn.observe(self.root, self.pm, self.binding)

    def claude(self):
        self.pm = "claude:" + self.owner
        user_turn(self.home, self.root, self.pm, "start")
        self.enterContext(patch.object(sn.host_events, "_claude_projects", return_value=self.home / ".claude/projects"))
        self.parent = next(self.home.rglob("*.jsonl"))
        self.agent = self.binding["agent"] = "api"
        self.profile["selector"] = "xy-workflow:xy-backend"
        self.child = self.parent.parent / self.owner / "subagents/agent-api.jsonl"
        self.child.parent.mkdir(parents=True)

        def event(role, block, side=False):
            row = dict(type=role, uuid=str(uuid4()), sessionId=self.owner,
                       cwd=self.binding["workspace"] if side else str(self.root), isSidechain=side,
                       message=dict(role=role, content=[block], stop_reason="end_turn"))
            if side:
                row["agentId"] = self.agent
            return row

        def launch(name, **args):
            cid = "toolu_" + name
            call = event("assistant", dict(type="tool_use", name=name, id=cid, input=args))
            result = event("user", dict(type="tool_result", tool_use_id=cid, is_error=False))
            result.update(parentUuid=call["uuid"], toolUseResult=dict(agentId=self.agent, status="completed"))
            self.append(self.parent, call, result)

        def child(text):
            self.append(self.child, event("assistant", dict(type="text", text=text), True))

        return launch, child, event

    def test_claude_report_needs_one_successful_same_agent_delivery(self):
        launch, child, event = self.claude()
        launch("Agent", description="first", prompt=sn.prompt("first", "writer"),
               subagent_type=self.profile["selector"], model="test-model", effort="high")

        def handback(text, cid):
            call = event("assistant", dict(type="tool_use", id=cid, name="SubagentHandback",
                                           input=dict(message=text)), True)
            call["message"]["stop_reason"] = "tool_use"
            result = event("user", dict(type="tool_result", tool_use_id=cid, content="ack"), True)
            result.update(sourceToolAssistantUUID=call["uuid"], toolUseResult=dict(success=True))
            return call, result

        call, ack = handback("READY first", "toolu_ready")
        for rows in ([call], [call, dict(ack, agentId="another")],
                     [call, dict(ack, sourceToolAssistantUUID="another")],
                     [call, dict(ack, toolUseResult=None)], [call, dict(ack, toolUseResult=dict(success=False))],
                     [call, dict(ack, message=dict(ack["message"], content=[dict(
                         ack["message"]["content"][0], is_error=True)]))],
                     [call, ack, call, ack], handback("READY first with extra text", "toolu_extra"),
                     [event("assistant", dict(type="tool_use", name="Read"), True), call, ack]):
            self.child.write_bytes(b"")
            self.append(self.child, *rows)
            with self.assertRaises(TaskGraphError):
                sn.observe(self.root, self.pm, self.binding)
        self.child.write_bytes(b"")
        self.append(self.child, call, ack)
        sn.observe(self.root, self.pm, self.binding)
        self.append(self.child, *handback("STOPPED first", "toolu_stop"))
        sn.observe(self.root, self.pm, self.binding, "STOPPED")

    def test_claude_role_options_and_followup(self):
        launch, child, _ = self.claude()
        launch("Agent", description="first", prompt=sn.prompt("first", "writer"),
               subagent_type=self.profile["selector"], model="test-model", effort="high")
        child("READY first")
        sn.observe(self.root, self.pm, self.binding)
        with self.assertRaises(TaskGraphError):
            sn.observe(self.root, self.pm, dict(self.binding, profile=dict(self.profile, effort=None)))
        child("DELIVERED first")
        self.reuse()
        child("READY second")
        with self.assertRaises(TaskGraphError):
            sn.observe(self.root, self.pm, self.binding)
        launch("SendMessage", to=self.agent, message=sn.prompt("second", "writer"))
        with patch.object(sn.host_events, "_native_events", wraps=sn.host_events._native_events) as read:
            sn.observe(self.root, self.pm, self.binding)
        self.assertEqual([self.parent, self.child], [call.args[0] for call in read.call_args_list])
        lines = self.parent.read_text().splitlines(keepends=True)
        for position in (-2, len(lines)):
            self.parent.write_text("".join(lines[:position] + [lines[-1]] + lines[position:]))
            with self.assertRaisesRegex(TaskGraphError, "ambiguous Claude reuse"):
                sn.observe(self.root, self.pm, self.binding)

    def test_claude_single_snapshot_rejects_prior_result_or_duplicate_launch(self):
        launch, child, _ = self.claude()
        launch("Agent", description="first", prompt=sn.prompt("first", "writer"),
               subagent_type=self.profile["selector"], model="test-model", effort="high")
        child("READY first")
        lines = self.parent.read_text().splitlines(keepends=True)
        for extra in (lines[-1], lines[-2]):
            self.parent.write_text("".join(lines[:-2] + [extra] + lines[-2:]))
            with self.assertRaises(TaskGraphError):
                sn.observe(self.root, self.pm, self.binding)

    def profile_for(self, host, mode):
        task = dict(paths=["src/app.py"], role="xy-backend")
        if self.binding["kind"] == "consultant":
            task.update(paths=[], inputs=["src"], solution_consultation=True)
        self.profile.update(session_roles.resolve(self.root, host + ":" + self.owner, task, self.binding["kind"], mode))
        self.profile.update(model="test-model" if host == "codex" else "opus", effort="high")
        return (session_roles.activation(self.profile, "first"),
                session_roles.instructions(self.profile)["skill_files"])

    def codex_evidence(self, mode, **options):
        _, paths = self.profile_for("codex", mode)
        self.profile.update(options)
        activation = session_roles.activation(self.profile, "first")
        self.codex()
        evidence = [dict(type="turn_context", payload=dict(model="test-model", effort="high")),
                    dict(type="event_msg", payload=dict(type="user_message", message=activation + "\nscope"))]
        for path in paths:
            evidence.extend(self.command("cat -- " + shlex.quote(path), Path(path).read_text()))
        return evidence

    def command(self, cmd, output):
        cid = str(uuid4())
        args = dict(cmd=cmd, workdir=self.binding["workspace"])
        return [dict(type="response_item", payload=dict(type="function_call", name="exec_command",
                     call_id=cid, arguments=json.dumps(args))),
                dict(type="response_item", payload=dict(type="function_call_output", call_id=cid,
                     output=json.dumps(dict(exit_code=0, output=output))))]

    def test_consultation_requires_scoped_native_fact_and_no_writes_or_delegation(self):
        self.binding["kind"] = "consultant"
        path = Path(self.binding["workspace"]) / "src/app.py"
        path.parent.mkdir(parents=True)
        path.write_text("return active")
        events = self.codex_evidence("injected")
        baseline = self.child.read_bytes()
        consultation = dict(facts=["src/app.py returns active"], options=["keep"], tradeoffs=["legacy behavior"])
        terminal = "CONSULTATION " + json.dumps(consultation, indent=2) + "\nCONSULTED first"
        read = self.command("cat -- src/app.py", path.read_text())
        nested = self.command("cat -- src/app.py", path.read_text())
        nested[0]["payload"].update(namespace="collaboration", name="spawn_agent")
        outside = self.command("cat -- src/../other", "secret")
        for extra in ([], self.command("cat -- src/app.py", "wrong"), read + nested,
                      read + outside, read + self.command("touch src/app.py", "ok")):
            self.child.write_bytes(baseline)
            self.turn(terminal, *events, *extra)
            with self.assertRaises(TaskGraphError):
                sn.observe(self.root, self.pm, self.binding, "CONSULTED")
        for broken in ("CONSULTED first", terminal.replace('"keep"', '""'), "PASS first"):
            self.child.write_bytes(baseline)
            self.turn(broken, *events, *read)
            with self.assertRaises(TaskGraphError):
                sn.observe(self.root, self.pm, self.binding, "CONSULTED")
        self.child.write_bytes(baseline)
        self.turn(terminal, *events, *read)
        runtime = sn.observe(self.root, self.pm, self.binding, "CONSULTED")
        self.assertEqual(consultation, runtime["consultation"])
        self.assertEqual(["src/app.py"], runtime["consultation_reads"])
        for result in ("PASS", "DELIVERED"):
            with self.assertRaises(TaskGraphError):
                sn.observe(self.root, self.pm, self.binding, result)
        self.turn(terminal, *events[:1])
        with self.assertRaises(TaskGraphError):
            sn.observe(self.root, self.pm, self.binding, "CONSULTED")

    def test_consultation_references_follow_selected_skill_and_never_replace_project_facts(self):
        workspace = Path(self.binding["workspace"])
        workspace.mkdir()
        source = workspace / "page"
        source.write_text("page content")
        skills = session_roles.PACKAGE / "platforms/shared/skills"
        reference = skills / "xy-ui-design/references/foundations-rules.md"
        policy = skills / "xy-workflow/references/skill-selection.md"
        other = skills / "xy-code-standards/references/rules.md"
        copy = self.home / "other/xy-ui-design/references" / reference.name
        copy.parent.mkdir(parents=True)
        copy.write_bytes(reference.read_bytes())
        spec = dict(role="xy-uiux", paths=[], inputs=["page"], solution_consultation=True)
        for host in ("codex", "claude"):
            profile = session_roles.resolve(self.root, host + ":" + self.owner, spec, "consultant", "injected")
            profile.update(model=None, effort=None)
            binding = dict(self.binding, kind="consultant", profile=profile)
            activation = session_roles.activation(profile, "first")
            paths = session_roles.instructions(profile)["skill_files"]

            def read(path):
                if host == "codex":
                    return self.command("cat -- " + shlex.quote(str(path)), Path(path).read_text())
                cid = str(uuid4())
                call = dict(type="tool_use", id=cid, name="Read", input=dict(file_path=str(path)))
                result = dict(type="tool_result", tool_use_id=cid, content=Path(path).read_text())
                return [dict(type="assistant", message=dict(role="assistant", content=[call])),
                        dict(type="user", message=dict(role="user", content=[result]))]

            start = (dict(type="event_msg", payload=dict(type="user_message", message=activation))
                     if host == "codex" else dict(type="user", message=dict(role="user", content=activation)))
            activated = [start] + [row for path in paths for row in read(path)]
            for guide in (reference, policy):
                self.assertTrue(sn.consultation_read(profile, workspace, "Read", dict(file_path=str(guide))))
                self.assertTrue(sn._shared_read(binding, str(guide), paths))
            nested = dict(profile, consultation_inputs=["product/WORKFLOW.md"])
            self.assertEqual((session_roles.PACKAGE / "product/WORKFLOW.md", True),
                             sn._consultation_input(nested, session_roles.PACKAGE, "product/WORKFLOW.md"))
            with self.assertRaisesRegex(TaskGraphError, "missing consultation evidence"):
                sn._runtime(host, binding, activated + read(reference) + read(policy), True)
            verified = sn._runtime(host, binding, activated + read(reference) + read(policy) + read(source), True)
            self.assertEqual(["page"], verified["consultation_reads"])
            for bad in (copy, other, reference.parent / ".." / "references" / reference.name):
                self.assertFalse(sn.consultation_read(profile, workspace, "Read", dict(file_path=str(bad))))
                self.assertFalse(sn._shared_read(binding, str(bad), paths))
                with self.assertRaisesRegex(TaskGraphError, "outside consultation scope"):
                    sn._runtime(host, binding, activated + read(bad) + read(source), True)

    def test_selected_design_requires_original_and_contiguous_pinned_pages(self):
        from lib.skills.selected_skills import read_selected_chunk, skill_path
        root = session_roles.PACKAGE
        workspace = Path(self.binding["workspace"])
        workspace.mkdir()
        fact = workspace / "page"
        fact.write_text("existing design")
        for host in ("codex", "claude"):
            profile = session_roles.resolve(self.root, host + ":pm", dict(
                role="xy-uiux", paths=[], inputs=["page"], solution_consultation=True,
                skill_triggers=["design"]), "consultant", "injected")
            binding = dict(self.binding, kind="consultant", profile=profile)
            activation = session_roles.activation(profile, "first")
            start = (dict(type="event_msg", payload=dict(type="user_message", message=activation))
                     if host == "codex" else dict(type="user", message=dict(role="user", content=activation)))

            def call(target, result=None):
                shell = result is not None
                if not shell:
                    result = Path(target).read_text()
                if host == "codex":
                    return self.command(target if shell else "cat -- " + shlex.quote(str(target)), result)
                uid = str(uuid4())
                tool = dict(type="tool_use", id=uid, name="Bash" if shell else "Read",
                            input=dict(command=target) if shell else dict(file_path=str(target)))
                output = dict(type="tool_result", tool_use_id=uid, content=result)
                return [dict(type="assistant", message=dict(role="assistant", content=[tool])),
                        dict(type="user", message=dict(role="user", content=[output]))]

            prefix = [start]
            for path in session_roles.instructions(profile)["skill_files"]:
                prefix.extend(call(path))
            prefix.extend(call(fact))
            command = (f'bash "{root}/lib/python_runtime.sh" -B -X utf8 "{root}/plugins/source_pack.py" '
                       'selected-skills read xy-impeccable --offset {} --length 4000')
            pages = []
            offset = 0
            while True:
                page = read_selected_chunk(root, "xy-impeccable", offset, 4000)
                body = json.dumps(page, ensure_ascii=False, sort_keys=True)
                pages.extend(call(command.format(offset), body))
                if page["eof"]:
                    break
                offset = page["next_offset"]
            self.assertTrue(sn.consultation_read(profile, workspace, "Bash", dict(command=command.format(0))))
            for bad in ([], pages[:2], pages[2:], pages[:-2] + call(command.format(offset), body[:-5]),
                        call(command.format(0) + "; echo other", body)):
                with self.assertRaises(TaskGraphError):
                    sn._runtime(host, binding, prefix + bad, True)
            original = root / skill_path("xy-impeccable")
            for good in (pages, call(original) + call(original.parent / "reference/layout.md")):
                result = sn._runtime(host, binding, prefix + good, True)
                self.assertEqual(["page"], result["consultation_reads"])

    def test_native_budget_is_json_and_cannot_hide_a_second_call(self):
        events = self.codex_evidence("injected")[:2]
        for index, path in enumerate(session_roles.instructions(self.profile)["skill_files"]):
            header = ['{ "max_output_tokens": 50000 }', '{"yield_time_ms":10000,"max_output_tokens":50000}'][index]
            src = '// @exec: ' + header + '\ntext((await tools.exec_command({cmd:"cat -- ' + path + '"})).output)'
            call = dict(type="custom_tool_call", name="exec", call_id=path, input=src)
            output = dict(type="custom_tool_call_output", call_id=path, output=[
                dict(type="input_text", text="Script completed\nWall time 0.0 seconds\nOutput:\n"),
                dict(type="input_text", text=Path(path).read_text())])
            events.extend(dict(type="response_item", payload=item) for item in (call, output))
            for invalid in (src + ";other()", src.replace("50000", "false"), src.replace("50000", "0,\"extra\":1")):
                self.assertIsNone(sn._projected_skill_path(dict(call, input=invalid)))
        self.turn("DELIVERED first", *events)
        self.assertEqual(self.profile["skills"], sn.observe(self.root, self.pm, self.binding, "DELIVERED")["skills_read"])

    def test_shared_qa_inherits_host_permissions_and_stops_need_a_unique_generation(self):
        binding = dict(self.binding, kind="reviewer", shared_workspace=True, host_permissions=True)
        result = sn.shared_turn("codex:pm", binding, "review")
        self.assertNotIn("sandboxPolicy", result["app_server_turn"])
        self.assertNotIn("--sandbox", result["cli_arguments"])
        for policy in (None, {"type": "workspace-write"}):
            sn._check_resume_context(dict(cwd=binding["workspace"], sandbox_policy=policy), binding)
        for word in ("READY", "STOPPED"):
            value = word + " first"
            self.assertEqual(value, sn._acknowledgment("  " + value + "\n", binding, False))
            for text in ("未停止写入。\n" + value, "FAIL first\n" + value, word + " other", value + "\n" + value):
                self.assertNotEqual(value, sn._acknowledgment(text, binding, False))

    def test_claude_read_only_consultation(self):
        self.binding["kind"] = "consultant"
        launch, child, event = self.claude()
        activation, paths = self.profile_for("claude", "injected")
        launch("Agent", description="first", prompt=sn.prompt("first", "consultant"),
               subagent_type="general-purpose", model="opus", effort="high")
        child("READY first")
        workspace = Path(self.binding["workspace"])
        source = workspace / "src/app.py"
        source.parent.mkdir(parents=True)
        source.write_text("active")
        (workspace / "src/link").symlink_to(source)
        for tool, raw in (("Read", workspace / "src/link"), ("Read", self.root),
                          ("Read", workspace / "other"), ("Write", source), ("Glob", source)):
            self.assertFalse(sn.consultation_read(self.profile, workspace, tool, dict(file_path=str(raw))))
        self.append(self.child, event("user", dict(type="text", text=activation), True))
        for path in [*paths, str(source)]:
            self.assertTrue(sn.consultation_read(self.profile, workspace, "Read", dict(file_path=path)))
            cid = str(uuid4())
            call = event("assistant", dict(type="tool_use", name="Read", id=cid,
                         input=dict(file_path=path)), True)
            call["message"].update(stop_reason="tool_use", model="opus", effort="high")
            output = event("user", dict(type="tool_result", tool_use_id=cid, content=Path(path).read_text()), True)
            self.append(self.child, call, output)
        report = dict(facts=["active"], options=["keep"], tradeoffs=["compatibility"])
        final = event("assistant", dict(type="text", text="CONSULTATION " + json.dumps(report)
                     + "\nCONSULTED first"), True)
        final["message"].update(model="opus", effort="high")
        self.append(self.child, final)
        self.assertEqual(report, sn.observe(self.root, self.pm, self.binding, "CONSULTED")["consultation"])

    def test_injected_codex_requires_activation_runtime_and_successful_reads(self):
        events = self.codex_evidence("injected")
        self.assertFalse(sn.observe(self.root, self.pm, self.binding)["role_verified"])
        self.turn("DELIVERED first", *events)
        with (patch.object(sn, "codex_shell_arguments", wraps=sn.codex_shell_arguments) as parse,
              patch.object(session_roles, "_verified_material", wraps=session_roles._verified_material) as verify):
            observed = sn.observe(self.root, self.pm, self.binding, "DELIVERED")
        self.assertEqual(len(self.profile["skills"]), parse.call_count)
        verify.assert_called_once_with(self.profile)
        self.assertEqual(dict(role_verified=True, model="test-model", effort="high",
                              skills_read=self.profile["skills"], supplemental_read=[],
                              supplemental_sources={}, skill_commands_verified=[]), observed)
        with self.assertRaises(TaskGraphError):
            sn.observe(self.root, self.pm, dict(self.binding, profile={**self.profile, "mode": "named"}))
        self.ready_reused_codex()
        self.turn("DELIVERED second", *events)
        with self.assertRaisesRegex(TaskGraphError, "activation"):
            sn.observe(self.root, self.pm, self.binding, "DELIVERED")

    def test_bound_child_must_finish_its_current_role_and_skills_before_any_work(self):
        events = self.codex_evidence("named")
        baseline = self.child.read_bytes()
        context, activation, *skills = events
        original = activation["payload"]["message"]
        role = session_roles.instructions(self.profile)["role_text"]
        self.assertIn(role, original)
        claimed = dict(type="event_msg", payload=dict(type="user_message",
                       message=original.replace(role, "I read the assigned role")))
        search = dict(type="response_item", payload=dict(type="web_search_call", id="native-search"))
        for attempt in ([context, claimed, *skills], [context, activation],
                        [context, activation, search, *skills],
                        [context, activation, skills[0], search, *skills[1:]]):
            self.child.write_bytes(baseline)
            self.turn("DELIVERED first", *attempt)
            with self.assertRaises(TaskGraphError):
                sn.observe(self.root, self.pm, self.binding, "DELIVERED")

        self.child.write_bytes(baseline)
        self.turn("DELIVERED first", *events)
        sn.observe(self.root, self.pm, self.binding, "DELIVERED")
        self.ready_reused_codex()
        current = dict(type="event_msg", payload=dict(type="user_message",
                       message=session_roles.activation(self.profile, "second")))
        bound = self.child.read_bytes()
        self.turn("DELIVERED second", context, current)
        with self.assertRaisesRegex(TaskGraphError, "unverified Skill reads"):
            sn.observe(self.root, self.pm, self.binding, "DELIVERED")
        self.child.write_bytes(bound)
        fresh = []
        for path in session_roles.instructions(self.profile)["skill_files"]:
            fresh.extend(self.command('/bin/cat -- "' + path + '"', Path(path).read_text()))
        self.turn("DELIVERED second", context, current, *fresh)
        self.assertEqual(self.profile["skills"], sn.observe(self.root, self.pm, self.binding, "DELIVERED")["skills_read"])

    def test_codex_supplemental_read_requires_exact_trusted_source_and_content(self):
        events = self.codex_evidence("named")
        path = session_roles.PACKAGE / "platforms/shared/skills/xy-apple-guidance/SKILL.md"
        body = path.read_text()
        cmd = "cat -- " + shlex.quote(str(path))
        baseline = self.child.read_bytes()
        for command, output in ((cmd, body[:60]), (cmd + " && true", body),
                                ("cat -- /tmp/xy-apple-guidance/SKILL.md", body)):
            self.child.write_bytes(baseline)
            self.turn("DELIVERED first", *events, *self.command(command, output))
            self.assertEqual([], sn.observe(self.root, self.pm, self.binding, "DELIVERED")["supplemental_read"])
        self.child.write_bytes(baseline)
        self.turn("DELIVERED first", *events, *self.command(cmd, body), *self.command(cmd, body))
        observed = sn.observe(self.root, self.pm, self.binding, "DELIVERED")
        self.assertEqual(["xy-apple-guidance"], observed["supplemental_read"])
        self.assertEqual({"xy-apple-guidance": "builtin"}, observed["supplemental_sources"])

    def test_skill_command_must_be_in_current_verified_runs(self):
        events = self.codex_evidence("injected", skill_commands={"xy-build-verify": "cat board"})
        rows = self.command("cat board", "board")
        log = self.root / "run.jsonl"
        self.append(log, *rows)
        data = dict(runs=[dict(command="cat board", path=log.name, sha256=sn.records.digest(log.read_bytes()))])
        baseline = self.child.read_bytes()
        self.turn("DELIVERED first", *events)
        with self.assertRaisesRegex(TaskGraphError, "command evidence"):
            sn.observe(self.root, self.pm, self.binding, "DELIVERED")
        with self.assertRaises(TaskGraphError):
            sn.observe(self.root, self.pm, self.binding, "DELIVERED", data)
        self.child.write_bytes(baseline)
        self.turn("DELIVERED first", *events, *rows)
        observed = sn.observe(self.root, self.pm, self.binding, "DELIVERED", data)
        self.assertEqual(["xy-build-verify"], observed["skill_commands_verified"])

    def test_reviewer_must_supply_current_structured_audit(self):
        self.binding["kind"] = "reviewer"
        events = self.codex_evidence("injected", audit_surfaces=["code"])
        baseline = self.child.read_bytes()
        self.turn('[Audit result] PASS\nSKILL_EVIDENCE {"code":"verified"}\nPASS first', *events)
        with self.assertRaisesRegex(TaskGraphError, "Start the bound response with 'SKILL_EVIDENCE '"):
            sn.observe(self.root, self.pm, self.binding, "PASS")
        for terminal in ("PASS first", "SKILL_EVIDENCE []\nPASS first", "SKILL_EVIDENCE {\nPASS first",
                         "SKILL_EVIDENCE {}\nPASS old", 'SKILL_EVIDENCE {"a":1,"a":2}\nPASS first'):
            self.child.write_bytes(baseline)
            self.turn(terminal, *events)
            with self.assertRaises(TaskGraphError):
                sn.observe(self.root, self.pm, self.binding, "PASS")
        self.child.write_bytes(baseline)
        self.turn('SKILL_EVIDENCE {"code":"verified"}\nPASS first', *events)
        observed = sn.observe(self.root, self.pm, self.binding, "PASS")
        self.assertEqual({"code": "verified"}, observed["skill_evidence"])

    def test_explained_failure_is_final_for_this_reviewer(self):
        self.binding["kind"] = "reviewer"
        events = self.codex_evidence("injected", audit_surfaces=["code"])
        baseline = self.child.read_bytes()
        for previous in ("FAIL first", "Missing handoff.\n\nFAIL first", "Evidence missing.\r\nFAIL first\r\n"):
            self.child.write_bytes(baseline)
            self.turn(previous, *events)
            failure = sn.observe(self.root, self.pm, self.binding, "FAIL")
            self.assertEqual(failure["finding"], previous.rstrip().rpartition("\n")[0].rstrip())
            self.turn('SKILL_EVIDENCE {"code":"verified"}\nPASS first')
            with self.assertRaisesRegex(TaskGraphError, "superseded native terminal"):
                sn.observe(self.root, self.pm, self.binding, "PASS")
        for invalid in ("not FAIL first", "FAIL other", "FAIL first\nnot final"):
            with self.assertRaises(TaskGraphError):
                sn._terminal(invalid, "FAIL", "first", {})
        for strict in ("PASS", "STOPPED", "DELIVERED"):
            with self.assertRaises(TaskGraphError):
                sn._terminal("unexpected text\n" + strict + " first", strict, "first", {})

    def test_skill_read_does_not_double_as_execution(self):
        path = session_roles.PACKAGE / "platforms/shared/skills/xy-build-verify/SKILL.md"
        command = "cat -- " + shlex.quote(str(path))
        events = self.codex_evidence("named", skill_commands={"xy-build-verify": command})
        self.turn("DELIVERED first", *events)
        log = self.root / "read.jsonl"
        self.append(log, *events[-2:])
        data = dict(runs=[dict(command=command, path=log.name, sha256=sn.records.digest(log.read_bytes()))])
        with self.assertRaisesRegex(TaskGraphError, "command evidence") as caught:
            sn.observe(self.root, self.pm, self.binding, "DELIVERED", data)
        self.assertEqual([], caught.exception.feedback["skill_commands_verified"])

    def test_missing_or_changed_runtime_blocks_delivery_without_preventing_stop(self):
        events = self.codex_evidence("named")
        baseline = self.child.read_bytes()
        for context in (dict(model="test-model"), dict(effort="high"), dict(model="other", effort="high")):
            self.child.write_bytes(baseline)
            events[0]["payload"] = context
            self.turn("DELIVERED first", *events)
            with self.assertRaises(TaskGraphError) as caught:
                sn.observe(self.root, self.pm, self.binding, "DELIVERED")
            self.assertEqual(context.get("model"), caught.exception.feedback["model"])
        self.turn("STOPPED first")
        sn.observe(self.root, self.pm, self.binding, "STOPPED")

    def test_final_context_cannot_fill_an_earlier_turn(self):
        events = self.codex_evidence("injected")
        baseline = self.child.read_bytes()
        for missing in ("model", "effort"):
            self.child.write_bytes(baseline)
            context = events[0]["payload"].copy()
            del context[missing]
            self.turn("working", dict(type="turn_context", payload=context), *events[1:])
            self.turn("DELIVERED first", events[0])
            with self.assertRaisesRegex(TaskGraphError, "missing native " + missing):
                sn.observe(self.root, self.pm, self.binding, "DELIVERED")
            inherited = dict(self.binding, profile={**self.profile, missing: None})
            observed = sn._runtime("codex", inherited, sn._codex(
                self.root, self.owner, self.agent, self.thread, self.binding)[2], True)
            self.assertIsNone(observed[missing])

    def test_skill_read_can_use_one_host_command_with_exact_visible_output(self):
        events = self.codex_evidence("injected")
        path = session_roles.instructions(self.profile)["skill_files"][0]
        body = Path(path).read_text()
        call = dict(type="response_item", payload=dict(type="custom_tool_call", call_id="helper",
                    name="exec", input='await eval(load("reader"))()'))
        command = dict(type="CommandExecution", id="native", process_id="42", status="completed", exit_code=0,
                       cwd=self.binding["workspace"], command=["/bin/zsh", "-lc", "cat -- " + shlex.quote(path)],
                       aggregated_output=body)

        def read(item, visible, count=1):
            row = dict(type="event_msg", payload=dict(type="item_completed", item=item, thread_id=self.thread))
            projected = sn._codex_child(1, row, execution_thread=self.thread)
            output = dict(type="response_item", payload=dict(type="custom_tool_call_output", call_id="helper",
                          output=[dict(type="input_text", text=value) for value in ("Script completed", visible)]))
            begin = dict(type="event_msg", payload=dict(type="task_started", turn_id="review"))
            completions = [projected]
            if count == 2:
                second = dict(row, payload=dict(row["payload"], item=dict(item, id="other", process_id="43")))
                completions.append(sn._codex_child(1, second, execution_thread=self.thread))
            stream = [begin, *events[:2], call, *completions, output, *events[4:]]
            _, reads = sn._settled("codex", stream, workspace=self.binding["workspace"])
            return sn._runtime("codex", self.binding, stream, True, host_reads=reads)

        self.assertEqual(self.profile["skills"], read(command, body)["skills_read"])
        uri = Path(command["cwd"]).as_uri()
        self.assertEqual(self.profile["skills"], read(dict(command, cwd=uri), body)["skills_read"])
        call["payload"]["input"] = 'text((await tools.exec_command({cmd:"cat -- ' + path + '"})).output)'
        self.assertEqual(self.profile["skills"], read(command, body)["skills_read"])
        for changes, visible, count in (({}, body, 2), ({}, body[:40], 1), (dict(exit_code=1), body, 1),
                (dict(cwd=uri.replace("file://", "file://remote")), body, 1), (dict(cwd=uri + "/other"), body, 1),
                (dict(aggregated_output="changed"), body, 1), (dict(cwd="/wrong"), body, 1),
                (dict(command=["/bin/sh", "-c", "cat -- " + path + "; pwd"]), body, 1)):
            with self.assertRaises(TaskGraphError):
                read(dict(command, **changes), visible, count)

    def test_page_reads_require_contiguous_current_skill_text(self):
        events = self.codex_evidence("named")
        path = session_roles.instructions(self.profile)["skill_files"][0]
        lines = Path(path).read_text().splitlines(keepends=True)
        def page(start, end):
            return self.command(f"sed -n '{start},{end}p' " + shlex.quote(path),
                                "".join(lines[start-1:end]))
        self.assertEqual(path, sn._shell_read(f"sed -n '1,10p' " + shlex.quote(path))[0])
        original = self.child.read_bytes()
        for pages in (page(1, 4), page(1, 4) + page(6, len(lines)), page(2, len(lines))):
            self.child.write_bytes(original)
            self.turn("DELIVERED first", *events[:2], *pages, *events[4:])
            with self.assertRaises(TaskGraphError):
                sn.observe(self.root, self.pm, self.binding, "DELIVERED")
        self.child.write_bytes(original)
        self.turn("DELIVERED first", *events[:2], *page(1, 4), *page(5, len(lines)), *events[4:])
        self.assertEqual(self.profile["skills"], sn.observe(
            self.root, self.pm, self.binding, "DELIVERED")["skills_read"])

    def test_codex_failed_skill_requires_fresh_full_read_before_task_tools(self):
        events = self.codex_evidence("injected")
        path = session_roles.instructions(self.profile)["skill_files"][0]
        skill = self.profile["skills"][0]
        lines = Path(path).read_text().splitlines(keepends=True)
        first = self.command("sed -n '1,4p' " + shlex.quote(path), "".join(lines[:4]))
        last = "sed -n '5,99999p' " + shlex.quote(path)
        failed = self.command(last, "")
        failed[1]["payload"]["output"] = json.dumps(dict(exit_code=1, output="read error"))
        baseline = self.child.read_bytes()
        orphan = dict(failed[1], payload=dict(failed[1]["payload"], call_id=events[2]["payload"]["call_id"]))
        self.turn("DELIVERED first", *events[:2], orphan, *events[2:])
        with self.assertRaises(TaskGraphError):
            sn.observe(self.root, self.pm, self.binding, "DELIVERED")
        self.child.write_bytes(baseline)
        self.turn("Skill unavailable", *events[:2], *first, *failed)
        blocked = self.child.read_bytes()
        for retry in ([], self.command(last, "".join(lines[4:])), failed + events[2:4],
                      self.command("pwd", "work") + events[2:4],
                      self.command("cat -- /other/SKILL.md", "".join(lines)) + events[2:4]):
            self.child.write_bytes(blocked)
            self.turn("DELIVERED first", events[0], *retry, *events[4:])
            with self.assertRaises(TaskGraphError):
                sn.observe(self.root, self.pm, self.binding, "DELIVERED")
        self.child.write_bytes(blocked)
        self.turn("DELIVERED first", events[0], *events[2:])
        result = sn.observe(self.root, self.pm, self.binding, "DELIVERED")
        self.assertEqual({skill: 1}, result["skill_read_failures"])
        self.assertEqual(self.profile["skills"], result["skills_read"])
        for change in (dict(workdir=str(self.root)), dict(sandbox_permissions="require_escalated")):
            self.child.write_bytes(baseline)
            attempt = json.loads(json.dumps(failed))
            args = json.loads(attempt[0]["payload"]["arguments"])
            attempt[0]["payload"]["arguments"] = json.dumps({**args, **change})
            self.turn("DELIVERED first", *events[:2], *first, *attempt, *events[2:])
            with self.assertRaisesRegex(TaskGraphError, "options or workspace"):
                sn.observe(self.root, self.pm, self.binding, "DELIVERED")
        # A corrupt success is never a recoverable I/O failure, even after a fresh full read.
        for raw in ('{"exit_code":0,"output":"changed"}', '{"exit_code":true,"output":"bad"}',
                    '{"exit_code":1,"session_id":23,"output":"not finished"}',
                    "Process exited with code 0\nProcess exited with code 1\nOutput:\n"):
            self.child.write_bytes(baseline)
            failed[1]["payload"]["output"] = raw
            self.turn("DELIVERED first", *events[:2], *first, *failed, *events[2:])
            with self.assertRaises(TaskGraphError):
                sn.observe(self.root, self.pm, self.binding, "DELIVERED")

    def test_reviewer_supplement_requires_same_child_read_and_fresh_run(self):
        from lib.harness.dispatch.session_flow import _audit_skills
        self.binding["kind"] = "reviewer"
        events = self.codex_evidence("injected", audit_surfaces=["standards-conformance"])
        report = dict(skills_used=["xy-qa-review", "xy-code-standards"],
                      covered_audit_surfaces=self.profile["audit_surfaces"],
                      unavailable_required_skills=[], uncovered_audit_surfaces=[])
        verdict = "SKILL_EVIDENCE " + json.dumps(report) + "\nPASS first"
        def run(name):
            command = self.command("cat board", "board")
            path = self.root / name
            self.append(path, *command)
            return command, dict(runs=[dict(command="cat board", path=name, sha256=sn.records.digest(path.read_bytes()))])

        old, old_data = run("previous.jsonl")
        self.turn(verdict, *events, *old)
        with self.assertRaisesRegex(TaskGraphError, "unobserved"):
            _audit_skills(self.profile, sn.observe(self.root, self.pm, self.binding, "PASS", old_data))
        skill = session_roles.PACKAGE / "platforms/shared/skills/xy-code-standards/SKILL.md"
        extra = self.command("cat -- " + shlex.quote(str(skill)), skill.read_text())
        current, data = run("fresh.jsonl")
        baseline = self.child.read_bytes()
        for calls, submitted in ((current + extra, data), (extra + old, old_data)):
            self.child.write_bytes(baseline)
            self.turn(verdict, events[0], *calls)
            with self.assertRaises(TaskGraphError):
                sn.observe(self.root, self.pm, self.binding, "PASS", submitted)
        self.child.write_bytes(baseline)
        self.turn(verdict, events[0], *extra, *current)
        with self.assertRaises(TaskGraphError):
            sn.observe(self.root, self.pm, self.binding, "PASS", old_data)
        verified = sn.observe(self.root, self.pm, self.binding, "PASS", data)
        _audit_skills(self.profile, verified)
        self.assertEqual(["xy-code-standards"], verified["supplemental_read"])

    def test_reviewer_requires_current_complete_project_standards_on_both_hosts(self):
        workspace = Path(self.binding["workspace"])
        workspace.mkdir()
        rule = workspace / "工程规范.md"
        rule.write_text("rule\nexception\n")
        for host in ("codex", "claude"):
            profile = session_roles.resolve(self.root, host + ":" + self.owner, {}, "reviewer", "injected")
            binding = dict(self.binding, kind="reviewer", profile=profile,
                           review_standards={str(rule): sn.records.digest(rule.read_bytes())})
            activation = session_roles.bound_activation_bundle(binding)[0]
            self.assertIn(str(rule), activation)

            def read(path, contents, line=None):
                if host == "codex":
                    cmd = f"sed -n '{line},{line}p' " if line else "cat -- "
                    return self.command(cmd + shlex.quote(str(path)), contents)
                args = dict(file_path=str(path))
                if line:
                    args.update(offset=line, limit=1)
                cid = str(uuid4())
                call = dict(type="tool_use", id=cid, name="Read", input=args)
                result = dict(type="tool_result", tool_use_id=cid, content=contents)
                return [dict(type="assistant", message=dict(role="assistant", content=[call])),
                        dict(type="user", message=dict(role="user", content=[result]))]

            start = (dict(type="event_msg", payload=dict(type="user_message", message=activation))
                     if host == "codex" else dict(type="user", message=dict(role="user", content=activation)))
            events = [start]
            for path in session_roles.instructions(profile)["skill_files"]:
                events.extend(read(path, Path(path).read_text()))
            first = read(rule, "rule\n", 1)
            last = read(rule, "exception\n", 2)
            for incomplete in ([], first, last, read(rule, "rule"), read(workspace / "other", rule.read_text())):
                with self.assertRaises(TaskGraphError):
                    sn._runtime(host, binding, events + incomplete, True)
            for full in (first + last, read(rule, rule.read_text())):
                self.assertEqual([str(rule)], sn._runtime(host, binding, events + full, True)["standards_read"])
            stale = dict(binding, review_standards={str(rule): "0" * 64})
            with self.assertRaises(TaskGraphError):
                sn._runtime(host, stale, events + first + last, True)
            check = read(rule, rule.read_text())
            cid = (check[0]["payload"]["call_id"] if host == "codex"
                   else check[0]["message"]["content"][0]["id"])
            with self.assertRaisesRegex(TaskGraphError, "verification before project standards"):
                sn._runtime(host, binding, events + check + first + last, True, verified_ids={cid})

    def test_runtime_model_and_feedback_share_identifier_contract(self):
        events = self.codex_evidence("injected")
        events.insert(0, dict(type="event_msg", payload=dict(type="task_started", turn_id=self.thread)))
        for name in ("vendor/custom+v2", "vendor/custom@v2", "vendor/model[stable]", "v" * 200):
            self.profile["model"] = events[1]["payload"]["model"] = name
            self.assertEqual(name, sn._runtime("codex", self.binding, events, True)["model"])
        for name in ("v" * 201, "vendor/model\n", "a b", "different-model"):
            events[1]["payload"]["model"] = name
            with self.assertRaises(TaskGraphError):
                sn._runtime("codex", self.binding, events, True)

    def test_projected_codex_skill_stdout_is_not_command_success(self):
        self.binding["kind"] = "reviewer"
        self.profile.update(session_roles.resolve(self.root, "codex:" + self.owner,
                            dict(qa_required_skills=["xy-code-standards"]), "reviewer", "injected"))
        self.profile.update(model="test-model", effort="high")
        self.codex()
        activation = session_roles.activation(self.profile, "first")
        events = [dict(type="turn_context", payload=dict(model="test-model", effort="high")),
                  dict(type="event_msg", payload=dict(type="user_message", message=activation))]
        first, second = session_roles.instructions(self.profile)["skill_files"]
        base = Path(second).parents[2]
        sources = [
            'text((await tools.exec_command({cmd:"cat -- ' + first + '",max_output_tokens:30000})).output)',
            'store("p","' + str(base) + '");text((await tools.exec_command({cmd:`cat -- ${load(\'p\')}/'
            + str(Path(second).relative_to(base)) + '`})).output)',
        ]
        for path, source in zip((first, second), sources):
            call = dict(type="custom_tool_call", name="exec", call_id=path, input=source)
            result = dict(type="custom_tool_call_output", call_id=path, output=[
                dict(type="input_text", text="Script completed\nWall time 0.0 seconds\nOutput:\n"),
                dict(type="input_text", text=Path(path).read_text())])
            self.assertIsNone(sn.codex_shell_arguments(call))
            self.assertIsNone(sn.codex_success_text(result))
            events.extend(dict(type="response_item", payload=item) for item in (call, result))
        baseline = self.child.read_bytes()
        self.turn("PASS first", *events)
        observed = sn.observe(self.root, self.pm, self.binding, "PASS")
        self.assertEqual(["xy-qa-review", "xy-code-standards"], observed["skills_read"])
        budget = '// @exec: {"max_output_tokens":50000}\n'
        self.child.write_bytes(baseline)
        budgeted = [dict(row, payload=dict(row["payload"], input=budget + row["payload"]["input"]))
                    if "input" in row["payload"] else row for row in events]
        self.turn("PASS first", *budgeted)
        self.assertEqual(observed, sn.observe(self.root, self.pm, self.binding, "PASS"))
        for bad in (budget * 2, budget + 'text("extra");', '// @exec: {"max_output_tokens":-1}\n'):
            self.assertIsNone(sn._projected_skill_path(dict(call, input=bad + source)))
        for replacement in (dict(call, input=source.replace("load('p')", "load('q')")),
                            dict(call, input=source + ';text("forged")'), dict(call, call_id=first),
                            dict(call, input=source.replace(str(base), "/wrong"))):
            self.child.write_bytes(baseline)
            self.turn("PASS first", *events[:-2], dict(type="response_item", payload=replacement), events[-1])
            with self.assertRaises(TaskGraphError):
                sn.observe(self.root, self.pm, self.binding, "PASS")
        self.child.write_bytes(baseline)
        result["output"][1]["text"] = "truncated"
        self.turn("PASS first", *events)
        with self.assertRaises(TaskGraphError):
            sn.observe(self.root, self.pm, self.binding, "PASS")

    def test_skill_content_requires_complete_matching_text(self):
        events = self.codex_evidence("named")
        baseline = self.child.read_bytes()
        result = events[-1]["payload"]
        body = json.loads(result["output"])["output"]
        for content in ("", "ok", body[:50], body.replace("---", "edited", 1)):
            self.child.write_bytes(baseline)
            result["output"] = json.dumps(dict(exit_code=0, output=content))
            self.turn("DELIVERED first", *events)
            with self.assertRaisesRegex(TaskGraphError, "read failed"):
                sn.observe(self.root, self.pm, self.binding, "DELIVERED")
        self.child.write_bytes(baseline)
        result["output"] = "Process exited with code 0\nOutput:\n" + body
        self.turn("DELIVERED first", *events)
        sn.observe(self.root, self.pm, self.binding, "DELIVERED")

    def test_command_chaining_failed_read_and_tool_before_activation_are_rejected(self):
        events = self.codex_evidence("injected")
        baseline = self.child.read_bytes()
        for attempt in (events[:1] + events[2:] + events[1:2], events[:-1], events[:2] + events[1:]):
            self.child.write_bytes(baseline)
            self.turn("DELIVERED first", *attempt)
            with self.assertRaises(TaskGraphError):
                sn.observe(self.root, self.pm, self.binding, "DELIVERED")
        self.child.write_bytes(baseline)
        events[-1]["payload"]["output"] = json.dumps(dict(exit_code=1, output="read error"))
        self.turn("DELIVERED first", *events)
        with self.assertRaisesRegex(TaskGraphError, "read failed"):
            sn.observe(self.root, self.pm, self.binding, "DELIVERED")
        self.child.write_bytes(baseline)
        args = json.loads(events[2]["payload"]["arguments"])
        args["cmd"] += " && true"
        events[2]["payload"]["arguments"] = json.dumps(args)
        self.turn("DELIVERED first", *events)
        with self.assertRaisesRegex(TaskGraphError, "distinct native Skill"):
            sn.observe(self.root, self.pm, self.binding, "DELIVERED")

    def test_command_receipt_requires_one_call_and_one_result_per_id(self):
        from lib.harness.qa.session_delivery import verify_origin
        cwd = self.binding["workspace"]
        codex = self.command("pwd", "good")
        claude = [dict(type="assistant", cwd=cwd, message=dict(content=[
            dict(type="tool_use", id="toolu_pwd", name="Bash", input=dict(command="pwd"))])),
            dict(type="user", cwd=cwd, message=dict(content=[
                dict(type="tool_result", tool_use_id="toolu_pwd", is_error=False, content="good")]))]
        for host, pair in (("codex", codex), ("claude", claude)):
            path = self.root / (host + ".jsonl")
            self.append(path, *pair)
            run = dict(command="pwd", path=path.name, sha256=sn.records.digest(path.read_bytes()))
            failed = json.loads(json.dumps(pair[1]))
            if host == "codex":
                failed["payload"]["output"] = json.dumps(dict(exit_code=1, output="bad"))
            else:
                failed["message"]["content"][0]["is_error"] = True
            self.assertTrue(verify_origin(self.root, dict(runs=[run]), pair, cwd=cwd))
            for extra in (failed, pair[0], pair[1]):
                for i in range(3):
                    with self.subTest(host=host, position=i), self.assertRaises(TaskGraphError):
                        verify_origin(self.root, dict(runs=[run]), pair[:i] + [extra] + pair[i:], cwd=cwd)

    def test_command_receipts_use_current_order_and_same_exit_rules_as_reads(self):
        from lib.harness.qa.session_delivery import verify_origin
        first, last = self.command("pwd", "here"), self.command("cat board", "board")
        runs = []
        for i, pair in enumerate((first, last)):
            path = self.root / f"run{i}.jsonl"
            self.append(path, *pair)
            runs.append(dict(command=("pwd", "cat board")[i], path=path.name, sha256=sn.records.digest(path.read_bytes())))

        def verify(events):
            return verify_origin(self.root, dict(runs=runs), events, cwd=self.binding["workspace"])

        self.assertTrue(verify(first + last))
        for events in (last + first, first + last[:1], first + list(reversed(last))):
            with self.assertRaises(TaskGraphError):
                verify(events)
        for raw in ('{"exit_code":false,"output":"board"}', 'Process exited with code 0\nboard',
                    'Process exited with code 1\nProcess exited with code 0\nOutput:\nboard'):
            last[1]["payload"]["output"] = raw
            path.write_text("")
            self.append(path, *last)
            runs[-1]["sha256"] = sn.records.digest(path.read_bytes())
            self.assertFalse(sn._read_succeeded("codex", last[1]["payload"], "board"))
            with self.assertRaisesRegex(TaskGraphError, "native execution failed"):
                verify(first + last)

    def test_claude_native_row_effort(self):
        row = dict(type="assistant", effort="medium", perTurnEffort=None,
                   message=dict(role="assistant", content=[], model="native"))
        self.assertEqual("medium", dict(sn._claude_events([row]))["context"]["effort"])
        for conflict in (dict(row, perTurnEffort="high"), dict(row, message=dict(row["message"], effort="low"))):
            with self.assertRaisesRegex(TaskGraphError, "conflicting Claude effort"):
                list(sn._claude_events([conflict]))

    def test_claude_read_numbers_trailing_newline_only_when_present(self):
        self.assertTrue(sn._full_text("1\ta\n2\t", "a\n", numbered=True))
        self.assertFalse(sn._full_text("1\ta\n2\t", "a", numbered=True))
        self.assertFalse(sn._full_text("1\ta\n3\t", "a\n", numbered=True))
        self.assertFalse(sn._full_text("1\ta\n2\t", "a\nb\n", numbered=True))

    def test_claude_coordinator_envelope_requires_native_metadata(self):
        prefix = "The coordinator sent a message while you were working:\n"
        row = dict(type="user", message=dict(role="user", content=prefix + "activation"),
                   origin={"kind": "coordinator"}, isMeta=True)
        self.assertEqual([("input", "activation")], list(sn._claude_events([row])))
        for invalid in (dict(row, isMeta=False), dict(row, origin={"kind": "other"})):
            self.assertEqual([("input", prefix + "activation")], list(sn._claude_events([invalid])))

    def test_claude_native_verification_envelope_preserves_exact_payload(self):
        prefix = "The coordinator sent a message while you were working:\n"
        suffix = "\n\nAddress this before completing your current task."
        prompt = "VERIFY one\nDELIVERED xy-test"
        text = prefix + prompt + suffix
        row = dict(type="user", message=dict(role="user", content=text),
                   origin={"kind": "coordinator"}, isMeta=True)
        self.assertEqual([("input", prompt)], list(sn._claude_events([row])))
        for changed in (prompt + suffix, text + " ", text + suffix, prefix + text, text[:-1],
                        prefix + prompt + "extra" + suffix):
            with self.subTest(changed=changed):
                self.assertNotEqual([("input", prompt)], list(sn._claude_events(
                    [dict(row, message=dict(role="user", content=changed))])))
        for invalid in (dict(row, isMeta=False), dict(row, origin={"kind": "other"})):
            self.assertEqual([("input", text)], list(sn._claude_events([invalid])))

    def test_claude_shared_file_activation_exact_first_complete_and_no_replay(self):
        _, _, event = self.claude()
        _, paths = self.profile_for("claude", "injected")
        marker = "xy-" + "a" * 32
        target = str(self.home / (marker + ".activation.txt"))
        self.binding.update(marker=marker, shared_workspace=True, claude_start="start1",
                            claude_shared_activation=target)
        activation = session_roles.activation(self.profile, self.binding["marker"])
        Path(target).write_text(activation)

        def read(cid, path, text, **extra):
            call = event("assistant", dict(type="tool_use", name="Read", id=cid,
                         input=dict(file_path=path, **extra)), True)
            call["message"].update(stop_reason="tool_use", model="opus", effort="high")
            return [call, event("user", dict(type="tool_result", tool_use_id=cid,
                                           content=text), True)]

        skills = [row for i, path in enumerate(paths)
                  for row in read("skill" + str(i), path, Path(path).read_text())]
        final = event("assistant", dict(type="text", text="DELIVERED " + self.binding["marker"]), True)
        final["message"].update(model="opus", effort="high")
        good = read("activation", target, activation)
        search = event("assistant", dict(type="server_tool_use", name="web_search", id="search", input={}), True)
        search["message"].update(stop_reason="tool_use", model="opus", effort="high")
        valid = good + skills + [final]
        observed = sn._runtime("claude", self.binding, valid, True)
        self.assertTrue(observed["role_verified"])
        self.assertEqual(set(self.profile["skills"]), set(observed["skills_read"]))
        bad_streams = {
            "wrong path": read("activation", target + ".wrong", activation) + skills + [final],
            "truncated output": read("activation", target, activation[:80]) + skills + [final],
            "changed output": read("activation", target, activation.replace("Read", "READ", 1)) + skills + [final],
            "offset": read("activation", target, activation, offset=1) + skills + [final],
            "limit": read("activation", target, activation, limit=99999) + skills + [final],
            "skill before activation": skills + good + [final],
            "missing skills": good + [final],
            "work before skills": good + [search] + skills + [final],
            "partial skill": good + read("partial", paths[0], Path(paths[0]).read_text()[:80]) + skills + [final],
            "wrong skill source": good + read("other", paths[0] + ".wrong", Path(paths[0]).read_text()) + skills + [final],
            "replayed file": good + skills + read("again", target, activation) + [final],
            "inline substitution": [event("user", dict(type="text", text=activation), True)] + skills + [final],
        }
        for name, stream in bad_streams.items():
            with self.subTest(name=name), self.assertRaises(TaskGraphError):
                sn._runtime("claude", self.binding, stream, True)

        Path(target).write_text(activation + "changed")
        with self.assertRaises(TaskGraphError):
            sn._runtime("claude", self.binding, valid, True)
        with self.assertRaises(TaskGraphError):
            sn._runtime("claude", dict(self.binding, shared_workspace=False), valid, True)

    def start_injected_claude(self):
        launch, child, event = self.claude()
        activation, paths = self.profile_for("claude", "injected")
        launch("Agent", description="first", prompt=sn.prompt("first", "writer"),
               subagent_type="general-purpose", model="opus", effort="high")
        child("READY first")
        self.append(self.child, event("user", dict(type="text", text=activation), True))
        return event, paths

    def test_claude_error_requires_new_read_id_and_no_intervening_work(self):
        event, paths = self.start_injected_claude()

        def tool(cid, path, *, error=False, name="Read"):
            call = event("assistant", dict(type="tool_use", name=name, id=cid, input=dict(file_path=path)), True)
            call["message"].update(stop_reason="tool_use", model="opus", effort="high")
            result = event("user", dict(type="tool_result", tool_use_id=cid, is_error=error,
                                        content="read denied" if error else Path(path).read_text()), True)
            return [call, result]

        self.append(self.child, *tool("failed", paths[0], error=True))
        final = event("assistant", dict(type="text", text="DELIVERED first"), True)
        final["message"].update(model="opus", effort="high")
        baseline = self.child.read_bytes()
        for bad in (tool("failed", paths[0]), tool("bad", paths[0], name="Edit"),
                    tool("failed", paths[0])[1:]):
            self.child.write_bytes(baseline)
            self.append(self.child, *bad, *tool("new", paths[0]), *tool("second", paths[1]), final)
            with self.assertRaises(TaskGraphError):
                sn.observe(self.root, self.pm, self.binding, "DELIVERED")
        self.child.write_bytes(baseline)
        self.append(self.child, *tool("new", paths[0]), *tool("second", paths[1]), final)
        verified = sn.observe(self.root, self.pm, self.binding, "DELIVERED")
        self.assertEqual({self.profile["skills"][0]: 1}, verified["skill_read_failures"])

    def test_claude_injected_alias_and_read_results(self):
        event, paths = self.start_injected_claude()
        for path in paths:
            cid = str(uuid4())
            call = event("assistant", dict(type="tool_use", name="Read", id=cid,
                         input=dict(file_path=path)), True)
            call["message"].update(stop_reason="tool_use", model="claude-opus-4-6")
            call.update(effort="high", perTurnEffort=None)
            numbered = "\n".join(f"{n:6}→{line}" for n, line in enumerate(Path(path).read_text().splitlines(), 1))
            result = event("user", dict(type="tool_result", tool_use_id=cid, is_error=False,
                           content=numbered), True)
            before_read = self.child.read_bytes()
            self.append(self.child, call, result)
        baseline = self.child.read_bytes()
        final = event("assistant", dict(type="text", text="DELIVERED first"), True)
        final["message"].update(model="claude-opus-4-6")
        final.update(effort="high", perTurnEffort=None)
        self.append(self.child, final)
        verified = sn.observe(self.root, self.pm, self.binding, "DELIVERED")
        self.assertEqual("claude-opus-4-6", verified["model"])
        self.assertEqual(self.profile["skills"], verified["skills_read"])
        self.child.write_bytes(baseline)
        extra = session_roles.PACKAGE / "platforms/shared/skills/xy-web-guidance/SKILL.md"
        read = event("assistant", dict(type="tool_use", name="Read", id="extra",
                     input=dict(file_path=str(extra), offset=1, limit=5000)), True)
        read["message"].update(stop_reason="tool_use", model="claude-opus-4-6", effort="high")
        output = event("user", dict(type="tool_result", tool_use_id="extra", is_error=False,
                       content=extra.read_text()), True)
        self.append(self.child, read, output, final)
        verified = sn.observe(self.root, self.pm, self.binding, "DELIVERED")
        self.assertEqual(["xy-web-guidance"], verified["supplemental_read"])
        self.assertEqual({"xy-web-guidance": "builtin"}, verified["supplemental_sources"])
        for content in (numbered[:60], numbered.replace("1→", "9→", 1), "ok"):
            self.child.write_bytes(before_read)
            result["message"]["content"][0]["content"] = content
            self.append(self.child, call, result, final)
            with self.assertRaisesRegex(TaskGraphError, "read failed"):
                sn.observe(self.root, self.pm, self.binding, "DELIVERED")
        self.child.write_bytes(before_read)
        result["message"]["content"][0]["content"] = numbered
        del call["effort"]
        self.append(self.child, call, result, final)
        with self.assertRaisesRegex(TaskGraphError, "missing native effort"):
            sn.observe(self.root, self.pm, self.binding, "DELIVERED")
        for model in ("claude-sonnet-4-6", "claude-opus-4-6-other"):
            self.child.write_bytes(baseline)
            final["message"].update(model=model)
            self.append(self.child, final)
            with self.assertRaisesRegex(TaskGraphError, "preferences changed"):
                sn.observe(self.root, self.pm, self.binding, "DELIVERED")


class LiteralExecWrapperTest(unittest.TestCase):
    def test_literal_arguments_preserve_shell_text_and_reject_expressions(self):
        def parse(args):
            return sn.codex_shell_arguments(dict(type="custom_tool_call", name="exec",
                                                input="text(await tools.exec_command(" + args + "))"))

        command = """printf '%s' "key: value" """
        expected = dict(cmd=command, workdir="/tmp")
        self.assertEqual(parse(json.dumps(expected)), expected)
        self.assertEqual(parse(r"""{cmd:'printf \'%s\' "key: value" ',workdir:'/tmp'}"""), expected)
        self.assertEqual(parse(r"""{'cmd':'echo \\n'}"""), {"cmd": r"echo \n"})
        for args in ("{cmd:'one',\"cmd\":\"two\"}", "{cmd:'one' + two}", "{cmd:load('key')}",
                     "{cmd:'one',...opts}", "{cmd:'a' 'b'}", "{cmd:'unterminated}", r"{cmd:'\x41'}"):
            self.assertIsNone(parse(args), args)

    def test_literal_and_rejections(self):
        source = 'text(await tools.exec_command({cmd:"pwd",workdir:"/tmp"}));'
        call = dict(type="custom_tool_call", name="exec", input=source)
        self.assertEqual(sn.codex_shell_arguments(call), {"cmd": "pwd", "workdir": "/tmp"})
        budget = '// @exec: {"max_output_tokens":30000}\n'
        self.assertEqual(sn.codex_shell_arguments(dict(call, input=budget + source)), sn.codex_shell_arguments(call))
        for forged in (budget + 'text("extra");' + source, source + 'text({exit_code:0});', source.replace('"pwd"', 'command'), source.replace('"pwd"', '"pwd",cmd:"fake"'), 'eval(' + source + ')'):
            self.assertIsNone(sn.codex_shell_arguments(dict(call, input=forged)))
        result = dict(type="custom_tool_call_output", output=[dict(type="input_text", text="Script completed\nWall time: 0.1"), dict(type="input_text", text='{"exit_code":0,"output":"ok"}')])
        self.assertTrue(sn._read_succeeded("codex", result, "ok"))
        result["output"].append(dict(type="input_text", text="forged"))
        self.assertFalse(sn._read_succeeded("codex", result, "ok"))
