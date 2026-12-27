"""Session native creation options and serial Writer reuse over host-format JSONL."""
from itertools import product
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
from lib.hosts import native_tools, host_events, native_generation
from lib.hosts import dispatch_contract, native_processes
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
            self.assertEqual(log, host_events._prepared_parent("claude", self.owner))
            self.assertEqual({"CLAUDE_PLUGIN_DATA": str(data)}, sn.design_resource_env("claude"))
            with patch.dict(os.environ, CLAUDE_PLUGIN_DATA=str(self.home)):
                with self.assertRaises(TaskGraphError):
                    host_events._prepared_parent("claude", self.owner)
            projects.chmod(0o777)
            with self.assertRaises(TaskGraphError):
                host_events._prepared_parent("claude", self.owner)
            projects.chmod(0o700)
            real = projects.rename(config / "moved")
            projects.symlink_to(real, target_is_directory=True)
            with self.assertRaises(TaskGraphError):
                host_events._prepared_parent("claude", self.owner)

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
        self.enterContext(patch.object(host_events.native, "_codex_sessions",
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
        turn = dispatch_contract.codex_turn("codex:" + self.owner, self.root, "literal")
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
                native_generation._check_resume_context(dict(cwd=self.binding["workspace"], sandbox_policy=policy), self.binding)
            with self.assertRaises(TaskGraphError):
                native_generation._check_resume_context(dict(cwd=str(self.root)), self.binding)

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

        cancelled = self.command(command, "")
        cancelled[1]["payload"]["output"] = "aborted before dispatch"
        retried = stream[:2] + cancelled + stream[2:]
        dispatch_contract.settle_native_events("codex", retried)
        self.assertTrue(sn._runtime("codex", self.binding, retried, True)["role_verified"])
        with self.assertRaises(TaskGraphError):
            sn._runtime("codex", self.binding, stream[:2] + cancelled + stream[4:], True)
        with self.assertRaises(TaskGraphError):
            sn._runtime("codex", self.binding, stream[:2] + cancelled + cancelled + stream[2:], True)

        skill = json.loads(json.dumps(stream[4:6]))
        skill[0]["payload"]["call_id"] = skill[1]["payload"]["call_id"] = "cancelled-skill"
        skill[1]["payload"]["output"] = "aborted before dispatch"
        observed = sn._runtime("codex", self.binding, stream[:4] + skill + stream[4:], True)
        self.assertEqual(self.profile["skills"], observed["skills_read"])
        with self.assertRaises(TaskGraphError):
            sn._runtime("codex", self.binding, stream[:4] + skill + stream[6:], True)

    def test_codex_first_actual_tool_must_read_bound_activation(self):
        events = self.codex_evidence("injected")
        self.binding.update(codex_resume=True, marker="xy-" + "b" * 32)
        activation = session_roles.activation(self.profile, self.binding["marker"])
        target = shlex.quote(str(sn.activation_path(self.binding)))
        start = dict(type="event_msg", payload=dict(type="task_started", turn_id="activation"))
        end = dict(type="event_msg", payload=dict(type="task_complete", turn_id="activation"))
        context = dict(type="turn_context", payload=dict(events[0]["payload"], turn_id="activation",
                      cwd=self.binding["workspace"]))
        handoff = dict(type="event_msg", payload=dict(type="user_message", message="Read " + target))
        prefix = [start, context, handoff]
        activation_read = self.command("cat -- " + target, activation)
        skills = events[2:]
        work = self.command("cat -- src/app.py", "source")

        def attest(*parts):
            return sn._runtime("codex", self.binding, [*prefix, *parts, end], True)

        self.assertTrue(attest(*activation_read, *skills, *work)["role_verified"])
        for command in ("pwd", "pwd -P", "/bin/pwd", "/bin/pwd -P",
                        *(verb + target for verb in ("test -e ", "test -f ", "test -d ", "test -L ",
                                                     "stat -- ", "realpath -- ")),
                        "test -d " + shlex.quote(self.binding["workspace"]),
                        "cat -- src/app.py", "python3 -c 'from pathlib import Path; Path(\"owned\").is_file()'",
                        "test -f /unbound/path", "test -f " + target + "; cat src/app.py",
                        "stat -- " + target + " > result", "sed -n '1,2p' " + target,
                        "head -n 2 " + target, "cat " + target, "cat -- " + target + ".wrong",
                        "cat -- " + shlex.quote(str(self.root / sn.activation_path(self.binding).name))):
            with self.subTest(command=command), self.assertRaises(TaskGraphError):
                attest(*self.command(command, activation), *activation_read, *skills)
        wrong_cwd = self.command("cat -- " + target, activation)
        wrong_cwd[0]["payload"]["arguments"] = json.dumps(dict(cmd="cat -- " + target, workdir=str(self.root)))
        projected = self.command("cat -- " + target, activation)
        projected[0]["payload"] = dict(type="custom_tool_call", name="exec", namespace="functions",
                                       call_id=projected[0]["payload"]["call_id"],
                                       input='text((await tools.exec_command({cmd:' + json.dumps("cat -- " + target) + '})).output)')
        projected[1]["payload"].update(type="custom_tool_call_output", output=[
            dict(type="input_text", text="Script completed\nWall time 0 seconds\nOutput:\n"),
            dict(type="input_text", text=activation)])
        for incomplete in (skills, activation_read, activation_read + work + skills,
                           activation_read + skills[:2] + work + skills[2:],
                           self.command("cat -- " + target, activation[:40]) + activation_read + skills,
                           wrong_cwd + activation_read + skills, projected + activation_read + skills):
            with self.assertRaises(TaskGraphError):
                attest(*incomplete)

        cancelled = self.command("cat -- " + target, "")
        cancelled[1]["payload"]["output"] = "aborted before dispatch"
        retry = [*prefix, *cancelled, *activation_read, *skills, *work, end]
        dispatch_contract.settle_native_events("codex", retry, workspace=self.binding["workspace"])
        self.assertTrue(sn._runtime("codex", self.binding, retry, True)["role_verified"])
        for forbidden in (self.command("pwd -P", self.binding["workspace"]), work):
            with self.assertRaises(TaskGraphError):
                attest(*cancelled, *forbidden, *activation_read, *skills)
            forbidden[1]["payload"]["output"] = "aborted before dispatch"
            with self.assertRaises(TaskGraphError):
                attest(*forbidden, *activation_read, *skills)

    def test_codex_native_process_exit_does_not_authorize_pre_activation_metadata(self):
        events = self.codex_evidence("injected")
        self.binding.update(codex_resume=True, marker="xy-" + "b" * 32)
        activation = session_roles.activation(self.profile, self.binding["marker"])
        target = shlex.quote(str(sn.activation_path(self.binding)))
        start = dict(type="event_msg", payload=dict(type="task_started", turn_id="activation"))
        end = dict(type="event_msg", payload=dict(type="task_complete", turn_id="activation"))
        role = self.command("cat -- " + target, activation)
        skills = events[2:]
        metadata = self.command("pwd -P", self.binding["workspace"])
        running = dict(metadata[1], payload=dict(metadata[1]["payload"],
                       output=json.dumps(dict(session_id=42, output=""))))
        completion = dict(type="event_msg", payload=dict(type="item_completed", turn_id="activation", item=dict(
            type="CommandExecution", id="metadata-execution", process_id="42", status="completed", exit_code=0)))
        unavailable = dict(metadata[1], payload=dict(metadata[1]["payload"],
                           output="Warning: truncated output (incomplete)"))
        began = dict(completion, payload=dict(completion["payload"], type="item_started",
                     item=dict(completion["payload"]["item"], status="in_progress", exit_code=None)))
        for fragment in (metadata + role + skills, [metadata[0], completion, unavailable, *role, *skills],
                         [metadata[0], running, *role, *skills, completion],
                         [metadata[0], began, unavailable, *role, *skills, completion]):
            stream = [start, events[0], *fragment, end]
            _, reads = dispatch_contract.settle_native_events("codex", stream, workspace=self.binding["workspace"])
            with self.assertRaises(TaskGraphError):
                sn._runtime("codex", self.binding, stream, True, host_reads=reads)

    def test_auxiliary_truncation_uses_native_exit_without_becoming_command_evidence(self):
        from lib.harness.dispatch.native_tools import approved_pairs, validate_transcript

        auxiliary = self.command("read-large", "")
        call_id = auxiliary[0]["payload"]["call_id"]
        auxiliary[0]["payload"] = dict(type="custom_tool_call", name="exec", namespace="functions",
                                       call_id=call_id, input='text(await tools.exec_command({cmd:"read-large"}))')
        warning = "Warning: truncated output (original token count: 30219)\nTotal output lines: 1\n\n{\"chunk_id\":\"partial"
        auxiliary[1]["payload"] = dict(type="custom_tool_call_output", call_id=call_id, output=[
            dict(type="input_text", text="Script completed\nWall time 0.1 seconds\nOutput:\n"),
            dict(type="input_text", text=warning)])
        completion = dict(type="event_msg", payload=dict(type="item_completed", turn_id="work", item=dict(
            type="CommandExecution", id="execution", process_id="42", status="completed", exit_code=0)))
        reread = self.command("read-range", "complete range")
        formal = self.command("check", "passed")
        start = dict(type="event_msg", payload=dict(type="task_started", turn_id="work"))
        end = dict(type="event_msg", payload=dict(type="task_complete", turn_id="work"))
        events = [start, auxiliary[0], completion, auxiliary[1], *reread, *formal, end]
        dispatch_contract.settle_native_events("codex", events)
        command, *receipt = approved_pairs(events, ["check"])[0]
        validate_transcript(dict(command=command), receipt, self.binding["workspace"])
        with self.assertRaises(TaskGraphError):
            command, *receipt = approved_pairs(events, ["read-large"])[0]
            validate_transcript(dict(command=command), receipt, self.binding["workspace"])
        header = "Chunk ID: abc\nWall time: 0.0 seconds\n"
        for raw, valid in (("output unavailable", True), (json.dumps(dict(exit_code=0)), True),
                           (json.dumps(dict(exit_code=1)), False),
                           (json.dumps(dict(exit_code=1, output="failed")), False),
                           (json.dumps(dict(session_id=99, exit_code=0)), False),
                           (header + "Process exited with code 0", True),
                           (header + "Process exited with code 1", False),
                           (header + "Process exited with code 0\nProcess exited with code 1\nOutput:\n\ntext", False),
                           (header + "Process exited with code 0\nProcess exited with code 0\nOutput:\n\ntext", False),
                           (header + "Process exited with code invalid\nOutput:\n\ntext", False)):
            with self.subTest(raw=raw):
                receipt = dict(auxiliary[1], payload=dict(auxiliary[1]["payload"], output=[
                    auxiliary[1]["payload"]["output"][0], dict(type="input_text", text=raw)]))
                stream = [start, auxiliary[0], completion, receipt, *formal, end]
                if valid:
                    dispatch_contract.settle_native_events("codex", stream)
                    with self.assertRaises(TaskGraphError):
                        command, *chain = approved_pairs(stream, ["read-large"])[0]
                        validate_transcript(dict(command=command), chain, self.binding["workspace"])
                else:
                    with self.assertRaises(TaskGraphError):
                        dispatch_contract.settle_native_events("codex", stream)
        # 标准输出中同形字符串只是内容，不能充当或否定外层终态。
        raw = header + "Process exited with code 0\nOutput:\n\nProcess exited with code 1\n"
        receipt = dict(auxiliary[1], payload=dict(auxiliary[1]["payload"], output=[
            auxiliary[1]["payload"]["output"][0], dict(type="input_text", text=raw)]))
        dispatch_contract.settle_native_events("codex", [start, auxiliary[0], completion, receipt, end])
        self.assertEqual("\nProcess exited with code 1\n", native_processes.codex_success_text(receipt["payload"]))
        incomplete = dict(auxiliary[1], payload=dict(auxiliary[1]["payload"], output=[
            auxiliary[1]["payload"]["output"][0], dict(type="input_text", text=header + "Process exited with code 0")]))
        with self.assertRaises(TaskGraphError):
            dispatch_contract.settle_native_events("codex", [start, auxiliary[0], incomplete, end])
        for bad in ([start, *auxiliary, *reread, *formal, end],
                    [start, auxiliary[0], completion, completion, auxiliary[1], end],
                    [start, auxiliary[0], dict(completion, payload=dict(completion["payload"],
                         item=dict(completion["payload"]["item"], exit_code=None))), auxiliary[1], end]):
            with self.assertRaises(TaskGraphError):
                dispatch_contract.settle_native_events("codex", bad)

    def test_failed_script_poll_preserves_only_previously_proven_process_exit(self):
        from lib.harness.dispatch.native_tools import approved_pairs
        from lib.hosts.native_processes import process_output_digest

        def event(kind, **fields):
            return dict(type="event_msg", payload=dict(dict(type=kind, turn_id="work"), **fields))

        def poll(cid, source, header="Script failed", *body):
            return [dict(type="response_item", payload=dict(type="custom_tool_call", name="exec",
                         namespace="functions", call_id=cid, input=source)),
                    dict(type="response_item", payload=dict(type="custom_tool_call_output", call_id=cid,
                         output=[dict(type="input_text", text=text) for text in (header, *body)]))]

        start, end = event("task_started"), event("task_complete", last_agent_message="work finished")
        command = self.command("check", "complete output")
        command[1]["payload"]["output"] = json.dumps(dict(session_id=42, output="complete output"))
        began = event("item_started", thread_id=self.thread, item=dict(type="CommandExecution", id="execution",
                      process_id="42", status="in_progress"))
        done = event("item_completed", thread_id=self.thread, item=dict(type="CommandExecution", id="execution",
                     process_id="42", status="completed", exit_code=0,
                     process_output_sha=process_output_digest("complete output")))
        empty_poll = 'text(await tools.write_stdin({session_id:42,chars:"",yield_time_ms:1000}))'
        failed = poll("retry", empty_poll, "Script failed\nWall time 0.0 seconds", "poll unavailable")
        prefix = [start, command[0], began, command[1], done]
        events = [*prefix, *failed, end]
        terminal_calls, process_calls = set(), {}
        dispatch_contract.settle_native_events("codex", events, terminal_calls=terminal_calls, process_calls=process_calls)
        self.assertNotIn("retry", terminal_calls)
        self.assertNotIn("retry", process_calls[42])
        with self.assertRaises(TaskGraphError):
            approved_pairs(events, ["check"])

        # A prior actual terminal receipt is independently valid. The failed poll
        # cannot supplement its output, acquire ownership or create another exit.
        terminal = poll("terminal", empty_poll, "Script completed", json.dumps(dict(exit_code=0, output="")))
        complete = [*prefix, *terminal, end]
        self.assertEqual(approved_pairs(complete, ["check"]),
                         approved_pairs([*complete[:-1], *failed, end], ["check"]))

        failure_header = "Script failed\nWall time 0.0 seconds\nOutput:\n"
        for raw in (failure_header, [dict(type="input_text", text=failure_header),
                                     dict(type="input_text", text="poll unavailable")]):
            verified = [failed[0], dict(failed[1], payload=dict(failed[1]["payload"], output=raw))]
            dispatch_contract.settle_native_events("codex", [*prefix, *verified, end])
            self.assertEqual(approved_pairs(complete, ["check"]),
                             approved_pairs([*complete[:-1], *verified, end], ["check"]))
        conflict = json.dumps(dict(exit_code=1, output="conflict"))
        for raw in (failure_header + conflict,
                    [dict(type="input_text", text=failure_header + conflict)],
                    [dict(type="input_text", text=failure_header + conflict),
                     dict(type="input_text", text="poll unavailable")],
                    [dict(type="input_text", text=failure_header),
                     dict(type="input_text", text="Warning: truncated output (incomplete)")]):
            ambiguous = [failed[0], dict(failed[1], payload=dict(failed[1]["payload"], output=raw))]
            for settled_prefix in (prefix, complete[:-1]):
                rows = [*settled_prefix, *ambiguous, end]
                with self.subTest(raw=raw, terminal=settled_prefix is not prefix, consumer="stop"), self.assertRaises(TaskGraphError):
                    dispatch_contract.settle_native_events("codex", rows)
                with self.subTest(raw=raw, terminal=settled_prefix is not prefix, consumer="receipt"), self.assertRaises(TaskGraphError):
                    approved_pairs(rows, ["check"])

        for alias in ("042", "４２", "٤٢"):
            aliased = event("item_completed", item=dict(done["payload"]["item"], id="alias",
                            process_id=alias, status="failed", exit_code=1))
            for settled_prefix in (prefix, complete[:-1]):
                rows = [*settled_prefix, aliased, *failed, end]
                with self.subTest(alias=alias, terminal=settled_prefix is not prefix, consumer="stop"), self.assertRaises(TaskGraphError):
                    dispatch_contract.settle_native_events("codex", rows)
                with self.subTest(alias=alias, terminal=settled_prefix is not prefix, consumer="receipt"), self.assertRaises(TaskGraphError):
                    approved_pairs(rows, ["check"])

        # The actual stop consumer still needs the separate zero-tool response.
        self.codex()
        self.binding.update(host_permissions=True, native_settlement=True)
        baseline = self.child.read_bytes()
        self.append(self.child, *events)
        with self.assertRaises(TaskGraphError):
            sn.observe(self.root, self.pm, self.binding, "STOPPED")
        self.turn("STOPPED first")
        sn.observe(self.root, self.pm, self.binding, "STOPPED")

        # Failed scripts may be ignored only after proving the entire original
        # script is an isolated poll and its output is an unstructured diagnostic.
        # In particular, comments and nested renderer output must not hide work
        # or competing receipts from either real consumer.
        hidden_launch = 'text(await tools.exec_command({cmd:"other"}));\n' + empty_poll
        ambiguous_failures = [
            ("line comment " + repr(separator), poll("retry", "// comment" + separator + hidden_launch))
            for separator in ("\r", "\u2028", "\u2029")
        ]
        ambiguous_failures.extend([
            ("comment obscures original syntax", poll("retry", "/* hidden syntax */" + empty_poll)),
            ("structured array", poll("retry", empty_poll, failure_header, "[" + conflict + "]")),
            ("nested report", poll("retry", empty_poll, failure_header, json.dumps({"details": [[json.loads(conflict)]]}))),
            ("escaped report key", poll("retry", empty_poll, failure_header, r'[{"exit\u005fcode":1}]')),
            ("serialized diagnostic", poll("retry", empty_poll, failure_header, json.dumps(json.dumps([json.loads(conflict)])))),
            ("partial report", poll("retry", empty_poll, failure_header, "diagnostic: [" + conflict[:-1])),
            ("embedded report", poll("retry", empty_poll, failure_header, "diagnostic: " + conflict)),
            ("partial renderer output", poll("retry", empty_poll, failure_header, "diagnostic: Warning: truncated output (incomplete)")),
            ("multiple body blocks", poll("retry", empty_poll, failure_header, "diagnostic", "other diagnostic")),
        ])
        for label, ambiguous in ambiguous_failures:
            rows = [*complete[:-1], *ambiguous, end]
            self.child.write_bytes(baseline)
            self.append(self.child, *rows)
            self.turn("STOPPED first")
            with self.subTest(label=label, consumer="stop"), self.assertRaises(TaskGraphError):
                sn.observe(self.root, self.pm, self.binding, "STOPPED")
            with self.subTest(label=label, consumer="receipt"), self.assertRaises(TaskGraphError):
                approved_pairs(rows, ["check"])

        for source in (empty_poll, '// @exec: {"max_output_tokens":1000}\n' + empty_poll + ';',
                       'const result = await tools.write_stdin({session_id:42,chars:\'\'}); text(result);'):
            retry = poll("retry", source, failure_header, "Error: poll unavailable")
            rows = [*complete[:-1], *retry, end]
            self.child.write_bytes(baseline)
            self.append(self.child, *rows)
            self.turn("STOPPED first")
            with self.subTest(source=source):
                sn.observe(self.root, self.pm, self.binding, "STOPPED")
                self.assertEqual(approved_pairs(complete, ["check"]), approved_pairs(rows, ["check"]))

        self.child.write_bytes(baseline)
        foreign = dict(done, payload=dict(done["payload"], thread_id=str(uuid4())))
        self.append(self.child, *prefix[:-1], foreign, *failed, end)
        self.turn("STOPPED first")
        with self.assertRaisesRegex(TaskGraphError, "wrong native execution thread"):
            sn.observe(self.root, self.pm, self.binding, "STOPPED")

        # Completion-only native projections for an already registered PID and
        # nonzero actual exits can also establish termination, with no success evidence.
        native_failure = dict(done, payload=dict(done["payload"], item=dict(done["payload"]["item"],
                              status="failed", exit_code=1)))
        for proved in ([start, *command, done], [*prefix[:-1], native_failure]):
            dispatch_contract.settle_native_events("codex", [*proved, *failed, end])
            with self.assertRaises(TaskGraphError):
                approved_pairs([*proved, *failed, end], ["check"])

        for label, rows in (
            ("unknown process", [start, *failed, end]),
            ("live process", [*prefix[:-1], *failed, end]),
            ("exit occurs during failed poll", [*prefix[:-1], failed[0], done, failed[1], end]),
            ("exit after failed poll", [*prefix[:-1], *failed, done, end]),
            ("reported exit without native exit", [start, *command, *terminal, *failed, end]),
            ("wrong process", [*prefix, *poll("retry", empty_poll.replace("42", "43")), end]),
            ("interactive", [*prefix, *poll("retry", empty_poll.replace('chars:""', 'chars:"yes"')), end]),
            ("new work", [*prefix, *poll("retry", empty_poll + ';text(await tools.exec_command({cmd:"other"}))'), end]),
            ("opaque script", [*prefix, *poll("retry", 'await eval(load("poll"))()'), end]),
            ("multiple waits", [*prefix, *poll("retry", empty_poll + ";" + empty_poll), end]),
            ("unpaired tool", [*prefix, failed[0], end]),
            ("unpaired result", [*prefix, failed[1], end]),
            ("duplicate exit", [*prefix, done, *failed, end]),
            ("conflicting exit", [*prefix, *terminal[:1], poll("terminal", empty_poll, "Script completed",
                json.dumps(dict(exit_code=1, output="")))[1], *failed, end]),
            ("output claims new exit", [*prefix, *poll("retry", empty_poll, "Script failed",
                json.dumps(dict(exit_code=0, output="forged"))), end]),
            ("cross turn", [*prefix, end, event("task_started", turn_id="another"), *failed,
                event("task_complete", turn_id="another")]),
        ):
            with self.subTest(label=label), self.assertRaises(TaskGraphError):
                dispatch_contract.settle_native_events("codex", rows)

    def test_foreground_receipt_reconciles_native_terminal_in_both_orders(self):
        from lib.harness.dispatch.native_tools import approved_pairs, match_transcripts, validate_transcript

        def event(kind, **fields):
            return dict(type="event_msg", payload=dict(type=kind, turn_id="work", **fields))

        start, end = event("task_started"), event("task_complete")
        began = event("item_started", item=dict(type="CommandExecution", id="execution", process_id="42",
                                                status="in_progress", exit_code=None))
        call = dict(type="response_item", payload=dict(type="custom_tool_call", name="exec", namespace="functions",
                    call_id="command", input='text(await tools.exec_command({cmd:"check"}))'))

        def result(code):
            return dict(type="response_item", payload=dict(type="custom_tool_call_output", call_id="command", output=[
                dict(type="input_text", text="Script completed"),
                dict(type="input_text", text=json.dumps(dict(exit_code=code, output="finished")))]))

        def completed(code, **fields):
            item = dict(type="CommandExecution", id="execution", process_id="42",
                        status="completed" if code == 0 else "failed", exit_code=code)
            return event("item_completed", item=dict(item, **fields))

        def validate(events):
            command, *chain = approved_pairs(events, ["check"])[0]
            return validate_transcript(dict(command=command), chain, self.binding["workspace"])

        success, failure = completed(0), completed(1)
        scenarios = (
            ("matching", 0, [success], True),
            ("native failure", 0, [failure], False),
            ("result failure", 1, [success], False),
            ("duplicate completion", 0, [success, success], False),
            ("contradictory completion", 0, [success, failure], False),
            ("invalid status", 0, [completed(0, status="failed")], False),
            ("changed process identity", 0, [completed(0, process_id="43")], False),
            ("changed execution identity", 0, [completed(0, id="foreign")], False),
            ("wrong turn", 0, [dict(success, payload=dict(success["payload"], turn_id="foreign"))], False),
        )
        for scenario, code, completions, valid in scenarios:
            for native_first in (True, False):
                response = result(code)
                middle = [*completions, response] if native_first else [response, *completions]
                events = [start, call, began, *middle, end]
                for stage, verify in (("settlement", lambda: dispatch_contract.settle_native_events("codex", events)),
                                      ("selection", lambda: approved_pairs(events, ["check"])),
                                      ("validation", lambda: validate(events)),
                                      ("original match", lambda: match_transcripts(events, [("command", call, response)]))):
                    with self.subTest(scenario=scenario, native_first=native_first, stage=stage):
                        if valid:
                            verify()
                        else:
                            with self.assertRaises(TaskGraphError):
                                verify()

        # 没有匹配的原生启动身份时，结果之后出现的退出不能补齐缺失的前台状态。
        unavailable = result(0)
        unavailable["payload"]["output"][1]["text"] = "Warning: truncated output (incomplete)"
        events = [start, call, unavailable, success, end]
        with self.assertRaises(TaskGraphError):
            dispatch_contract.settle_native_events("codex", events)
        with self.assertRaises(TaskGraphError):
            validate(events)

        # 已有独占启动可证明稍晚的真实退出，但不能追溯授予该回执位置的权限。
        events = [start, call, began, unavailable, success, end]
        terminal_calls = set()
        dispatch_contract.settle_native_events("codex", events, terminal_calls=terminal_calls)
        self.assertNotIn("command", terminal_calls)
        with self.assertRaises(TaskGraphError):
            validate(events)
        # 同一前台调用不能以两个独立的原生退出重复结算。
        second_start = dict(began, payload=dict(began["payload"], item=dict(began["payload"]["item"],
                            id="second", process_id="43")))
        second_completion = completed(0, id="second", process_id="43")
        for middle in ([success, second_completion, result(0)], [result(0), success, second_completion]):
            events = [start, call, began, second_start, *middle, end]
            with self.assertRaises(TaskGraphError):
                dispatch_contract.settle_native_events("codex", events)

    def test_overlapping_explicit_foreground_exits_require_consistent_assignment(self):
        from lib.harness.dispatch.native_tools import approved_pairs, match_transcripts, validate_transcript
        from lib.hosts.native_processes import process_output_digest

        def event(kind, **fields):
            return dict(type="event_msg", payload=dict(type=kind, turn_id="work", **fields))

        def row(kind, cid, **fields):
            return dict(type="response_item", payload=dict(type=kind, call_id=cid, **fields))

        def call(cid, command):
            return row("custom_tool_call", cid, name="exec", namespace="functions",
                       input='text(await tools.exec_command({cmd:' + json.dumps(command) + '}))')

        def receipt(cid, code, body):
            return row("custom_tool_call_output", cid, output=[
                dict(type="input_text", text="Script completed"),
                dict(type="input_text", text=json.dumps(dict(exit_code=code, output=body)))])

        def began(pid):
            return event("item_started", item=dict(type="CommandExecution", id="execution-" + pid,
                                                    process_id=pid, status="in_progress", exit_code=None))

        def completed(pid, code, body=None):
            item = dict(type="CommandExecution", id="execution-" + pid, process_id=pid,
                        status="completed" if code == 0 else "failed", exit_code=code)
            if body is not None:
                item["process_output_sha"] = process_output_digest(body)
            return event("item_completed", item=item)

        def validate(events):
            command, *chain = approved_pairs(events, ["check"])[0]
            validate_transcript(dict(command=command), chain, self.binding["workspace"])

        start, end = event("task_started"), event("task_complete")
        calls = [call("A", "check"), call("B", "auxiliary"), call("C", "another")]
        a, b, failing, c = (receipt("A", 0, "first"), receipt("B", 0, "second"),
                            receipt("B", 1, "failed"), receipt("C", 0, "third"))
        x, y, z = completed("42", 0, "first"), completed("43", 0, "second"), completed("44", 0, "third")
        # 真实原生执行可能只投影一部分并发工具。只有明确归属的终态可计入
        # 回执，不允许把矛盾、无法归属的原生事件或重复分配当成无关命令。
        scenarios = (
            ("conflict without digest", [a, b], [began("42")], [completed("42", 1)], False),
            ("conflicting code despite matching output", [a, b], [began("42")],
             [completed("42", 1, "first")], False),
            ("ambiguous status without digest", [a, b], [began("42")], [completed("42", 0)], False),
            ("ambiguous matching signature", [a, receipt("B", 0, "first")], [began("42")], [x], False),
            ("unmatched digest", [a, b], [began("42")], [completed("42", 0, "unknown")], False),
            ("unique signature", [a, b], [began("42")], [x], True),
            ("unique failed auxiliary", [a, failing], [began("42")], [completed("42", 1, "failed")], True),
            ("unique status without digest", [a, failing], [began("42")], [completed("42", 1)], True),
            ("two distinct exits", [a, b], [began("42"), began("43")], [x, y], True),
            ("two exits resolved jointly", [a, b], [began("42"), began("43")],
             [completed("42", 0), completed("43", 0, "first")], True),
            ("two indistinguishable exits", [a, b], [began("42"), began("43")],
             [completed("42", 0), completed("43", 0)], False),
            ("two exits for one receipt", [a, b], [began("42"), began("43")],
             [x, completed("43", 0, "first")], False),
            ("two exits with one conflict", [a, b], [began("42"), began("43")],
             [x, completed("43", 1, "second")], False),
            ("duplicate native completion", [a, b], [began("42")], [x, x], False),
            ("dangling native start", [a, b], [began("42"), began("43")], [x], False),
            ("three candidates conflict", [a, failing, c], [began("42")], [completed("42", 2)], False),
            ("three distinct exits", [a, failing, c], [began("42"), began("43"), began("44")],
             [x, completed("43", 1, "failed"), z], True),
        )
        for label, results, starts, exits, valid in scenarios:
            for order, middle in (
                    ("early", [*exits, *results]), ("late", [*results, *exits]),
                    ("reverse receipts", [*reversed(results), *reversed(exits)]),
                    ("interleaved", [results[0], *exits, *results[1:]])):
                events = [start, *calls[:len(results)], *starts, *middle, end]
                checks = [("settlement", lambda: dispatch_contract.settle_native_events("codex", events))]
                if (label == "conflict without digest" and order in {"early", "late"}) or (valid and order == "late"):
                    checks.extend((("automatic", lambda: validate(events)),
                                   ("manual", lambda: match_transcripts(events, [("A", calls[0], a)]))))
                for stage, verify in checks:
                    with self.subTest(case=label, order=order, stage=stage):
                        if valid:
                            verify()
                        else:
                            with self.assertRaises(TaskGraphError):
                                verify()

        # 未投影开始事件的并发退出仍须用真实签名核对；没有可能的调用归属的
        # 独立宿主执行不应反过来否定其它工具的真实回执。
        for completion, valid in ((x, True), (completed("42", 1), False), (completed("42", 0), False)):
            for middle in ([completion, a, b], [a, b, completion]):
                events = [start, *calls[:2], *middle, end]
                with self.subTest(case="completion only", valid=valid, native_first=middle[0] == completion):
                    if valid:
                        dispatch_contract.settle_native_events("codex", events)
                        validate(events)
                        match_transcripts(events, [("A", calls[0], a)])
                    else:
                        with self.assertRaises(TaskGraphError):
                            dispatch_contract.settle_native_events("codex", events)
                        with self.assertRaises(TaskGraphError):
                            validate(events)
                        with self.assertRaises(TaskGraphError):
                            match_transcripts(events, [("A", calls[0], a)])
        for completion, valid in ((x, True), (completed("42", 1), False), (completed("42", 0), False)):
            events = [start, calls[0], a, calls[1], completion, b, end]
            if valid:
                dispatch_contract.settle_native_events("codex", events)
                validate(events)
            else:
                with self.assertRaises(TaskGraphError):
                    dispatch_contract.settle_native_events("codex", events)
        unrelated = [start, began("42"), *calls[:2], a, completed("42", 1), b, end]
        dispatch_contract.settle_native_events("codex", unrelated)
        validate(unrelated)
        match_transcripts(unrelated, [("A", calls[0], a)])

        # 独立的启动身份可结算输出不完整的辅助命令，不应否定随后成功的验收。
        unavailable = row("custom_tool_call_output", "B", output=[
            dict(type="input_text", text="Script completed"),
            dict(type="input_text", text="Warning: truncated output (incomplete)")])
        for middle in ([y, unavailable, a], [unavailable, a, y]):
            events = [start, calls[1], began("43"), calls[0], *middle, end]
            dispatch_contract.settle_native_events("codex", events)
            validate(events)
        partial = row("custom_tool_call_output", "B", output=[dict(type="input_text", text="Script completed"),
                      dict(type="input_text", text=json.dumps(dict(exit_code=1)))])
        for middle in ([completed("42", 1, "actual"), partial, a], [partial, a, completed("42", 1, "actual")]):
            events = [start, *calls[:2], began("42"), *middle, end]
            dispatch_contract.settle_native_events("codex", events)
            validate(events)
        image_call = row("custom_tool_call", "image", name="exec", namespace="functions",
                         input='await eval(load("image"))()')
        image_result = row("custom_tool_call_output", "image", output=[
            dict(type="input_text", text="Script completed"), dict(type="input_image", image_url="native-image")])
        for code, valid in ((0, True), (1, False)):
            events = [start, calls[0], image_call, began("42"), completed("42", code), image_result, a, end]
            if valid:
                dispatch_contract.settle_native_events("codex", events)
            else:
                with self.assertRaises(TaskGraphError):
                    dispatch_contract.settle_native_events("codex", events)

        # 显式轮询用运行回执的真实进程身份，先到及迟到的原生终态均须与轮询状态一致。
        running = row("custom_tool_call_output", "B", output=[dict(type="input_text", text="Script completed"),
                      dict(type="input_text", text=json.dumps(dict(session_id=42, output="running")))])
        poll = row("custom_tool_call", "poll", name="exec", namespace="functions",
                   input='text(await tools.write_stdin({session_id:42,chars:""}))')
        for reported_code, native_code in product((0, 1), repeat=2):
            drain = receipt("poll", reported_code, "finished")
            native = completed("42", native_code)
            for middle in ([native, drain], [drain, native]):
                events = [start, calls[1], running, calls[0], poll, *middle, a, end]
                with self.subTest(case="explicit poll", reported=reported_code, native=native_code,
                                  native_first=middle[0] == native):
                    if reported_code == native_code:
                        dispatch_contract.settle_native_events("codex", events)
                        validate(events)
                    else:
                        with self.assertRaises(TaskGraphError):
                            dispatch_contract.settle_native_events("codex", events)
                        with self.assertRaises(TaskGraphError):
                            validate(events)

        # 原生启动时多个调用都在等待，B 的运行回执和显式轮询已确定原生身份。
        # A 独立的前台退出可以有相同签名，不能因此把一次已确认的退出变成竞争归属。
        for shared_start, native_first, digest_present, conflict in product((False, True), repeat=4):
            native = completed("42", 0, "first" if digest_present else None)
            drain = receipt("poll", int(conflict), "first")
            launches = ([*calls[:2], began("42")] if shared_start
                        else [calls[1], began("42"), calls[0]])
            middle = [native, drain] if native_first else [drain, native]
            events = [start, *launches, running, poll, *middle, a, end]
            for stage, verify in (("settlement", lambda: dispatch_contract.settle_native_events("codex", events)),
                                  ("automatic", lambda: validate(events)),
                                  ("manual", lambda: match_transcripts(events, [("A", calls[0], a)]))):
                with self.subTest(case="registered poll during overlapping starts", stage=stage,
                                  shared_start=shared_start, native_first=native_first,
                                  digest_present=digest_present, conflict=conflict):
                    if conflict:
                        with self.assertRaises(TaskGraphError):
                            verify()
                    else:
                        verify()

        # B 的真实身份只能证明 B 已退出，A 仍须提供自己的完整前台终态。
        missing_status = row("custom_tool_call_output", "A", output=[
            dict(type="input_text", text="Script completed"),
            dict(type="input_text", text=json.dumps(dict(output="first")))])
        truncated = row("custom_tool_call_output", "A", output=[
            dict(type="input_text", text="Script completed"),
            dict(type="input_text", text="Warning: truncated output (incomplete)")])
        for response in (None, missing_status, receipt("A", "0", "first"), truncated):
            events = [start, *calls[:2], began("42"), running, poll,
                      completed("42", 0, "first"), receipt("poll", 0, "first")]
            if response is not None:
                events.append(response)
            events.append(end)
            for stage, verify in (("settlement", lambda: dispatch_contract.settle_native_events("codex", events)),
                                  ("automatic", lambda: validate(events)),
                                  ("manual", lambda: match_transcripts(events, [("A", calls[0], response or a)]))):
                with self.subTest(case="missing independent foreground terminal", stage=stage,
                                  response=response):
                    with self.assertRaises(TaskGraphError):
                        verify()

    def test_browser_review_preserves_isolated_workspace_without_imposing_policy(self):
        binding = dict(self.binding, kind="reviewer", browser_scratch="/private/browser-scratch",
                       workspace="/private/reviewer-copy")
        native_generation._check_resume_context(dict(cwd=binding["workspace"]), binding)
        with self.assertRaises(TaskGraphError):
            native_generation._check_resume_context(dict(cwd="/private/original"), binding)

    def ready_reused_codex(self):
        self.reuse()
        self.invoke("followup_task", "interacted", "second", target=self.agent)
        self.turn("READY second")

    def test_legacy_reviewer_binding_inherits_current_host_permissions(self):
        binding = dict(self.binding, kind="reviewer", shared_workspace=True,
                       host_permissions=True, review_no_escalation=True)
        turn = dispatch_contract.shared_turn("codex:pm", binding, "review")
        self.assertEqual({"threadId", "cwd", "input"}, set(turn["app_server_turn"]))
        self.assertEqual(["--cd", binding["workspace"], "resume", "pm"], turn["cli_arguments"])
        native_generation._check_resume_context(dict(cwd=binding["workspace"], approval_policy="on-request"), binding)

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
        self.enterContext(patch.object(host_events, "_claude_projects", return_value=self.home / ".claude/projects"))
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
        with patch.object(host_events, "_native_events", wraps=host_events._native_events) as read:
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
            nested = dict(profile, consultation_inputs=["product/WORKFLOW.md"])
            self.assertEqual((session_roles.PACKAGE / "product/WORKFLOW.md", True),
                             sn._consultation_input(nested, session_roles.PACKAGE, "product/WORKFLOW.md"))
            with self.assertRaisesRegex(TaskGraphError, "missing consultation evidence"):
                sn._runtime(host, binding, activated + read(reference) + read(policy), True)
            verified = sn._runtime(host, binding, activated + read(reference) + read(policy) + read(source), True)
            self.assertEqual(["page"], verified["consultation_reads"])
            for bad in (copy, other, reference.parent / ".." / "references" / reference.name):
                self.assertFalse(sn.consultation_read(profile, workspace, "Read", dict(file_path=str(bad))))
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
                self.assertIsNone(native_processes._projected_skill_path(dict(call, input=invalid)))
        self.turn("DELIVERED first", *events)
        self.assertEqual(self.profile["skills"], sn.observe(self.root, self.pm, self.binding, "DELIVERED")["skills_read"])

    def test_shared_qa_inherits_host_permissions_and_stops_need_a_unique_generation(self):
        binding = dict(self.binding, kind="reviewer", shared_workspace=True, host_permissions=True)
        result = dispatch_contract.shared_turn("codex:pm", binding, "review")
        self.assertNotIn("sandboxPolicy", result["app_server_turn"])
        self.assertNotIn("--sandbox", result["cli_arguments"])
        for policy in (None, {"type": "workspace-write"}):
            native_generation._check_resume_context(dict(cwd=binding["workspace"], sandbox_policy=policy), binding)
        for word in ("READY", "STOPPED"):
            value = word + " first"
            self.assertEqual(value, native_generation._acknowledgment("  " + value + "\n", binding, False))
            for text in ("未停止写入。\n" + value, "FAIL first\n" + value, word + " other", value + "\n" + value):
                self.assertNotEqual(value, native_generation._acknowledgment(text, binding, False))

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
        with (patch.object(native_tools, "codex_shell_arguments", wraps=native_tools.codex_shell_arguments) as parse,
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
            projected = native_generation._codex_child(1, row, execution_thread=self.thread)
            output = dict(type="response_item", payload=dict(type="custom_tool_call_output", call_id="helper",
                          output=[dict(type="input_text", text=value) for value in ("Script completed", visible)]))
            begin = dict(type="event_msg", payload=dict(type="task_started", turn_id="review"))
            completions = [projected]
            if count == 2:
                second = dict(row, payload=dict(row["payload"], item=dict(item, id="other", process_id="43")))
                completions.append(native_generation._codex_child(1, second, execution_thread=self.thread))
            stream = [begin, *events[:2], call, *completions, output, *events[4:]]
            _, reads = dispatch_contract.settle_native_events("codex", stream, workspace=self.binding["workspace"])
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
            self.assertIsNone(native_tools.codex_shell_arguments(call))
            self.assertIsNone(native_processes.codex_success_text(result))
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
            self.assertIsNone(native_processes._projected_skill_path(dict(call, input=bad + source)))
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

    def test_manual_direct_receipt_requires_one_exact_execution_in_current_turn(self):
        from lib.harness.dispatch.native_tools import approved_pairs
        from lib.harness.qa.session_delivery import verify_origin

        cwd = self.binding["workspace"]

        def custom(command, code=0):
            cid = str(uuid4())
            return [dict(type="response_item", payload=dict(type="custom_tool_call", call_id=cid,
                         name="exec", namespace="functions",
                         input=f"text(await tools.exec_command({json.dumps(dict(cmd=command, workdir=cwd))}))")),
                    dict(type="response_item", payload=dict(type="custom_tool_call_output", call_id=cid, output=[
                         dict(type="input_text", text="Script completed"),
                         dict(type="input_text", text=json.dumps(dict(exit_code=code, output="checked")))]))]

        def claude(command, code=0):
            cid = str(uuid4())
            return [dict(type="assistant", cwd=cwd, message=dict(content=[
                         dict(type="tool_use", id=cid, name="Bash", input=dict(command=command))])),
                    dict(type="user", cwd=cwd, message=dict(content=[
                         dict(type="tool_result", tool_use_id=cid, is_error=code != 0, content="checked")]))]

        def event(kind, **fields):
            return dict(type="event_msg", payload=dict(type=kind, turn_id="work", **fields))

        start, end = event("task_started"), event("task_complete")
        began = event("item_started", item=dict(type="CommandExecution", id="execution", process_id="42",
                                                status="in_progress"))
        done = event("item_completed", item=dict(type="CommandExecution", id="execution", process_id="42",
                                                 status="completed", exit_code=0))
        for host, make_pair in (("codex", custom), ("claude", claude)):
            pair = make_pair("check")
            duplicate = make_pair("check")
            failed = make_pair("check", code=1)
            unrelated = make_pair("check --other")
            path = self.root / (host + "-unique.jsonl")
            self.append(path, *pair)
            run = dict(command="check", path=path.name, sha256=sn.records.digest(path.read_bytes()))

            def verify(events):
                return verify_origin(self.root, dict(runs=[run]), events, cwd=cwd)

            valid = [pair, [*unrelated, *pair], [*pair, *unrelated]]
            invalid = [[*pair, *duplicate], [*duplicate, *pair], [*pair, *failed], [*pair, duplicate[0]]]
            if host == "codex":
                native_pair = [start, pair[0], began, done, pair[1]]
                valid.append([*native_pair, end])
                # 原生成功终态只证明这一调用已结束，不能隐藏同轮另一执行。
                invalid.append([*native_pair, *duplicate, end])
                cancelled = self.command("check", "")
                cancelled[1]["payload"]["output"] = "aborted before dispatch"
                valid.append([*cancelled, *pair])
            for index, events in enumerate(valid):
                with self.subTest(host=host, valid=index):
                    self.assertEqual([("check", *pair)], approved_pairs(events, ["check"]))
                    self.assertTrue(verify(events))
            for index, events in enumerate(invalid):
                with self.subTest(host=host, duplicate=index):
                    with self.assertRaisesRegex(TaskGraphError, "matched 2"):
                        approved_pairs(events, ["check"])
                    with self.assertRaises(TaskGraphError):
                        verify(events)
            # 同名命令的正确结果也不能替代回执所指定的原始调用。
            for events in (duplicate, unrelated, pair[:1]):
                with self.subTest(host=host, events=events), self.assertRaises(TaskGraphError):
                    verify(events)

    def test_approved_receipt_selection_requires_success_in_both_hosts(self):
        from lib.harness.dispatch.native_tools import approved_pairs

        cwd = self.binding["workspace"]
        codex = self.command("check", "passed")
        claude = [dict(type="assistant", cwd=cwd, message=dict(content=[
                      dict(type="tool_use", id="check", name="Bash", input=dict(command="check"))])),
                  dict(type="user", cwd=cwd, message=dict(content=[
                      dict(type="tool_result", tool_use_id="check", is_error=False, content="passed")]))]
        for pair in (codex, claude):
            self.assertEqual([("check", *pair)], approved_pairs(pair, ["check"]))
        for value in (dict(exit_code=1, output="failed"), dict(exit_code=0),
                      dict(exit_code=0, output="Warning: truncated output (incomplete)")):
            result = dict(codex[1], payload=dict(codex[1]["payload"], output=json.dumps(value)))
            with self.subTest(result=value), self.assertRaises(TaskGraphError):
                approved_pairs([codex[0], result], ["check"])
        for status in (dict(is_error=True), dict(is_error=False, exit_code=1)):
            response = dict(claude[1]["message"]["content"][0], **status)
            result = dict(claude[1], message=dict(content=[response]))
            with self.subTest(result=status), self.assertRaises(TaskGraphError):
                approved_pairs([claude[0], result], ["check"])

    def test_manual_receipt_matches_only_the_final_native_turn(self):
        self.codex()
        old, current = self.command("check", "earlier"), self.command("check", "current")
        self.turn("progress", *old)
        self.turn("DELIVERED first", *current)
        for label, pair in (("old", old), ("current", current)):
            path = self.root / (label + ".jsonl")
            self.append(path, *pair)
            data = dict(runs=[dict(command="check", path=path.name, sha256=sn.records.digest(path.read_bytes()))])
            if label == "old":
                with self.assertRaises(TaskGraphError):
                    sn.observe(self.root, self.pm, self.binding, "DELIVERED", data=data)
            else:
                sn.observe(self.root, self.pm, self.binding, "DELIVERED", data=data)

    def test_approved_command_before_dispatch_cancellation_is_not_execution(self):
        from lib.harness.dispatch.native_tools import approved_pairs, validate_transcript_pair
        cancelled = self.command("pwd", "")
        cancelled[1]["payload"]["output"] = "aborted before dispatch"
        success = self.command("pwd", "here")
        events = cancelled + success
        dispatch_contract.settle_native_events("codex", events)
        selected = approved_pairs(events, ["pwd"])
        self.assertEqual([("pwd", *success)], selected)
        validate_transcript_pair(dict(command="pwd"), *success, self.binding["workspace"])
        with self.assertRaises(TaskGraphError):
            approved_pairs(cancelled, ["pwd"])
        cancelled[1]["payload"]["output"] = json.dumps(dict(exit_code=1, output="failed"))
        with self.assertRaises(TaskGraphError):
            approved_pairs(events, ["pwd"])

    def test_long_command_receipt_persists_and_rechecks_the_original_process_chain(self):
        from lib.harness.dispatch import session_auto_evidence, session_flow
        from lib.harness.qa.session_delivery import verify_origin, validate_runs

        turn = "work"
        start = dict(type="event_msg", payload=dict(type="task_started", turn_id=turn))
        end = dict(type="event_msg", payload=dict(type="task_complete", turn_id=turn))
        command = self.command("pwd", "")
        command[1]["payload"]["output"] = json.dumps(dict(session_id=42, output="first"))

        def poll(cid, *, chars="", pid=42, terminal=False, code=0):
            args = dict(session_id=pid, chars=chars)
            call = dict(type="response_item", payload=dict(type="custom_tool_call", name="exec", namespace="functions",
                        call_id=cid, input=f"text(await tools.write_stdin({json.dumps(args)}));"))
            value = dict(exit_code=code, output="done") if terminal else dict(session_id=pid, output="progress")
            result = dict(type="response_item", payload=dict(type="custom_tool_call_output", call_id=cid,
                          output=[dict(type="input_text", text="Script completed"),
                                  dict(type="input_text", text=json.dumps(value))]))
            return [call, result]

        progress = poll("progress")
        terminal = poll("terminal", terminal=True)
        completion = dict(type="event_msg", payload=dict(type="item_completed", turn_id=turn, item=dict(
            type="CommandExecution", id="execution", process_id="42", status="completed", exit_code=0)))
        other = self.command("other", "unrelated")
        events = [start, *command, *progress, *other, terminal[0], completion, terminal[1], end]
        expected = [event for event in events if event not in other]
        storage = self.home / "receipt-store"
        storage.mkdir(mode=0o700)
        pm = "codex:" + self.owner
        with patch.object(session_flow, "user_storage_root", return_value=storage):
            with session_flow._plan(self.root, pm, write=True) as (_, save):
                save()

            def prepare(source):
                return session_auto_evidence.prepare(self.root, pm, self.binding, source, ["pwd"])

            runs, bodies, ids = prepare(events)
            self.assertEqual([expected], [[json.loads(line) for line in body.splitlines()] for body in bodies])
            session_auto_evidence.publish(self.root, runs, bodies)
            self.assertEqual(ids, verify_origin(self.root, dict(runs=runs), events, cwd=self.binding["workspace"]))
            validate_runs(self.root, dict(commands=["pwd"], writer=self.binding["agent"],
                                           writer_workspace=self.binding["workspace"]), dict(runs=runs), "writer")
            self.assertEqual((runs, bodies, ids), prepare(events))
            session_auto_evidence.publish(self.root, runs, bodies)
            self.assertEqual(1, len(list(storage.rglob("*.jsonl"))))

            for invalid in (
                [start, *command, *progress, *terminal, end],  # missing native completion
                [start, *command, progress[0], terminal[0], completion, terminal[1], end],
                [start, *command, *progress, terminal[0], completion, end],
                [start, *command, *progress, terminal[0], completion, terminal[1], *terminal, end],
                [start, *command, *poll("foreign", pid=43), terminal[0], completion, terminal[1], end],
                [start, *command, *poll("interactive", chars="yes\n"), terminal[0], completion, terminal[1], end],
                [start, *command, *progress, poll("failed", terminal=True, code=1)[0], completion,
                 poll("failed", terminal=True, code=1)[1], end],
                [start, *command, *progress, terminal[0], dict(completion, payload=dict(completion["payload"],
                 item=dict(completion["payload"]["item"], status="failed", exit_code=1))), terminal[1], end],
                [start, *command, end, dict(start, payload=dict(type="task_started", turn_id="another")),
                 *progress, terminal[0], completion, terminal[1], end],
            ):
                with self.subTest(source=invalid), self.assertRaises(TaskGraphError):
                    prepare(invalid)

            # 即使原生终态真实成功，启动或任意轮询的截断输出也不能构成完整回执。
            warning = "Warning: truncated output (original token count: 120)\nOutput: ..."
            for stage, receipt in (("launch", command[1]), ("progress", progress[1]), ("terminal", terminal[1])):
                truncated = json.loads(json.dumps(events))
                response = truncated[events.index(receipt)]["payload"]
                output = response["output"]
                if isinstance(output, str):
                    response["output"] = json.dumps(dict(json.loads(output), output=warning))
                else:
                    block = output[1]
                    block["text"] = json.dumps(dict(json.loads(block["text"]), output=warning))
                with self.subTest(stage=stage), self.assertRaisesRegex(TaskGraphError, "truncated native process receipt"):
                    prepare(truncated)

            # 从持久化原件删除整个进度调用后，即使重新计算摘要，仍不能与原回合匹配。
            shortened = [event for event in expected if event not in progress]
            path = self.root / "shortened.jsonl"
            self.append(path, *shortened)
            modified = dict(runs[0], path=path.name, sha256=sn.records.digest(path.read_bytes()))
            with self.assertRaises(TaskGraphError):
                verify_origin(self.root, dict(runs=[modified]), events, cwd=self.binding["workspace"])

            direct = self.command("check", "passed")
            duplicate = self.command("check", "passed again")
            path = self.root / "direct.jsonl"
            self.append(path, *direct)
            direct_run = dict(runs[0], command="check", path=path.name,
                              sha256=sn.records.digest(path.read_bytes()))
            for submitted, current in (([direct_run, *runs], [*direct, *events[1:-1]]),
                                       ([*runs, direct_run], [*events[1:-1], *direct])):
                with self.subTest(commands=[run["command"] for run in submitted]):
                    self.assertTrue(verify_origin(self.root, dict(runs=submitted), [start, *current, end],
                                                  cwd=self.binding["workspace"]))
                    with self.assertRaises(TaskGraphError):
                        verify_origin(self.root, dict(runs=submitted), [start, *current, *duplicate, end],
                                      cwd=self.binding["workspace"])

    def test_reused_process_number_selects_only_its_own_native_execution(self):
        turn = "work"
        start = dict(type="event_msg", payload=dict(type="task_started", turn_id=turn))
        end = dict(type="event_msg", payload=dict(type="task_complete", turn_id=turn))

        def completion(key, output):
            return dict(type="event_msg", payload=dict(type="item_completed", turn_id=turn, item=dict(
                type="CommandExecution", id=key, process_id="42", status="completed", exit_code=0,
                process_output_sha=native_processes.process_output_digest(output))))

        def launch(command):
            call, result = self.command(command, "")
            result["payload"]["output"] = json.dumps(dict(session_id=42, output="launch"))
            return call, result

        def poll(cid, code=0):
            call = dict(type="response_item", payload=dict(type="function_call", name="write_stdin",
                        call_id=cid, arguments=json.dumps(dict(session_id=42, chars=""))))
            result = dict(type="response_item", payload=dict(type="function_call_output", call_id=cid,
                          output=json.dumps(dict(exit_code=code, output=cid))))
            return call, result

        old = self.command("earlier", "old finished")
        old_exit = completion("old-execution", "old finished")
        current = launch("approved")
        current_exit = completion("current-execution", "current full output")
        current_poll = poll("current-poll")
        old_events = [old[0], old_exit, old[1]]
        current_events = [*current, current_exit, *current_poll]
        events = [start, *old_events, *current_events, end]
        self.assertEqual([("approved", start, *current_events, end)],
                         native_tools.approved_pairs(events, ["approved"]))
        foreground = self.command("foreground", "new foreground")
        foreground_exit = completion("foreground-execution", "new foreground")
        dispatch_contract.settle_native_events("codex", [start, *old_events, foreground[0], foreground_exit,
                                               foreground[1], end])
        foreground_start = dict(type="event_msg", payload=dict(type="item_started", turn_id=turn, item=dict(
            type="CommandExecution", id="foreground-execution", status="in_progress")))
        dispatch_contract.settle_native_events("codex", [start, *old_events, foreground[0], foreground_start,
                                               foreground[1], foreground_exit, end])

        # 进一步复用同一数值时，两个异步命令的执行原件和尾部消费也必须各自独立。
        latest = launch("latest")
        latest_exit = completion("latest-execution", "latest full output")
        latest_poll = poll("latest-poll")
        latest_events = [*latest, latest_exit, *latest_poll]
        self.assertEqual([("approved", start, *current_events, end), ("latest", start, *latest_events, end)],
                         native_tools.approved_pairs([start, *old_events, *current_events, *latest_events, end],
                                                     ["approved", "latest"]))

        for label, invalid in (
            ("overlap", [old[0], current[0], old_exit, old[1], current[1], current_exit, *current_poll]),
            ("duplicate-event", [*old_events, *current, old_exit, *current_poll]),
            ("missing-new-exit", [*old_events, *current, *current_poll]),
            ("wrong-new-exit", [*old_events, *current, current_exit, *poll("failed-poll", code=1)]),
            ("old-tail-after-new-launch", [*old_events, *current, *poll("old-poll"), current_exit, *current_poll]),
            ("unconsumed-first", [*current, current_exit, *latest_events]),
        ):
            with self.subTest(label=label), self.assertRaises(TaskGraphError):
                dispatch_contract.settle_native_events("codex", [start, *invalid, end])

    def test_reused_process_number_rejects_stale_running_polls(self):
        def event(kind, **fields):
            return dict(type="event_msg", payload=dict(type=kind, turn_id="work", **fields))

        def completion(key, output):
            return event("item_completed", item=dict(type="CommandExecution", id=key, process_id="42",
                         status="completed", exit_code=0, process_output_sha=native_processes.process_output_digest(output)))

        def poll(cid, status):
            call = dict(type="response_item", payload=dict(type="function_call", name="write_stdin", call_id=cid,
                         arguments=json.dumps(dict(session_id=42, chars=""))))
            result = dict(type="response_item", payload=dict(type="function_call_output", call_id=cid,
                          output=json.dumps(dict(status, output="poll"))))
            return [call, result]

        start, end = event("task_started"), event("task_complete")
        old = self.command("earlier", "old finished")
        old_events = [old[0], completion("old-execution", "old finished"), old[1]]
        current = self.command("approved", "")
        current[1]["payload"]["output"] = json.dumps(dict(session_id=42, output="launch"))
        current_exit = completion("current-execution", "current full output")
        running = poll("running", dict(session_id=42))
        tail = poll("tail", dict(exit_code=0))
        # 原生退出到达后仍可能收到本次执行此前产生的运行回执，直至尾部被消费。
        current_events = [*current, running[0], current_exit, running[1], *tail]
        valid = [start, *old_events, *current_events, end]
        self.assertEqual([("approved", start, *current_events, end)], native_tools.approved_pairs(valid, ["approved"]))
        # 在途旧进度与之后完成的尾部同属本实例。它不复活已消费状态，也不能从正式回执中删掉重叠调用。
        late_progress = [start, *old_events, *current, running[0], current_exit, *tail, running[1], end]
        dispatch_contract.settle_native_events("codex", late_progress)
        with self.assertRaises(TaskGraphError):
            native_tools.approved_pairs(late_progress, ["approved"])
        for invalid in (
            [start, *old_events, *poll("stale-old", dict(session_id=42)), *current_events, end],
            [start, *old_events, *current_events, *poll("stale-current", dict(session_id=42)), end],
        ):
            for verify in (lambda: dispatch_contract.settle_native_events("codex", invalid),
                           lambda: native_tools.approved_pairs(invalid, ["approved"])):
                with self.subTest(consumer=verify), self.assertRaises(TaskGraphError):
                    verify()

    def test_reused_process_number_accepts_independent_late_completion_only(self):
        def event(kind, **fields):
            return dict(type="event_msg", payload=dict(type=kind, turn_id="work", **fields))

        def completion(key, code=0):
            return event("item_completed", item=dict(type="CommandExecution", id=key, process_id="42",
                         status="completed" if code == 0 else "failed", exit_code=code,
                         process_output_sha=native_processes.process_output_digest("same output")))

        start, end = event("task_started"), event("task_complete")
        old = self.command("earlier", "same output")
        current = self.command("approved", "same output")
        old_exit, current_exit = completion("old-execution"), completion("current-execution")
        for old_events in ([old[0], old_exit, old[1]], [*old, old_exit]):
            for current_events in ([current[0], current_exit, current[1]], [*current, current_exit]):
                events = [start, *old_events, *current_events, end]
                with self.subTest(old=old_events, current=current_events):
                    dispatch_contract.settle_native_events("codex", events)
                    self.assertEqual([("approved", *current)], native_tools.approved_pairs(events, ["approved"]))
        for invalid in (
            [start, *old, old_exit, *current, old_exit, end],
            [start, *old, old_exit, *current, completion("current-execution", code=1), end],
            [start, *old, old_exit, *current, *self.command("competing", "same output"), current_exit, end],
            [start, *old, *current, old_exit, current_exit, end],
        ):
            with self.subTest(invalid=invalid), self.assertRaises(TaskGraphError):
                dispatch_contract.settle_native_events("codex", invalid)

    def test_process_number_reuse_across_complete_lifecycles(self):
        def event(turn, kind, **fields):
            return dict(type="event_msg", payload=dict(type=kind, turn_id=turn, **fields))

        def lifecycle(turn, name, asynchronous, started, early, *, pid=42, identity=None):
            launch, result = self.command(name, name)
            if asynchronous:
                result["payload"]["output"] = json.dumps(dict(session_id=pid, output="progress"))
            item = dict(type="CommandExecution", id=identity or name + "-execution", process_id=str(pid))
            begin = event(turn, "item_started", item=dict(item, status="in_progress"))
            completion = event(turn, "item_completed", item=dict(item, status="completed", exit_code=0,
                               process_output_sha=native_processes.process_output_digest(name)))
            poll = dict(type="response_item", payload=dict(type="function_call", name="write_stdin",
                        call_id=name + "-poll", arguments=json.dumps(dict(session_id=pid, chars=""))))
            drained = dict(type="response_item", payload=dict(type="function_call_output", call_id=name + "-poll",
                           output=json.dumps(dict(exit_code=0, output=name))))
            return [launch, *([begin] if started else []), *([completion] if early else []), result,
                    *([poll, drained] if asynchronous else []), *([] if early else [completion])]

        # 两个回合属于同一实例代次；各原生执行与其工具回执须在自己的生命周期内结算。
        for separate, old_async, old_started, old_early, new_async, new_started, new_early in product((False, True), repeat=7):
            with self.subTest(separate=separate, old=(old_async, old_started, old_early),
                              new=(new_async, new_started, new_early)):
                turn = "second" if separate else "first"
                old = lifecycle("first", "old", old_async, old_started, old_early)
                new = lifecycle(turn, "new", new_async, new_started, new_early)
                boundary = [event("first", "task_complete"), event(turn, "task_started")] if separate else []
                rows = [event("first", "task_started"), *old, *boundary, *new, event(turn, "task_complete")]
                settlement = native_processes.settle_stream("codex", list(dispatch_contract._codex_events(rows)))
                for name, events, asynchronous in (("old", old, old_async), ("new", new, new_async)):
                    owners = {events[0]["payload"]["call_id"]}
                    if asynchronous:
                        owners.add(name + "-poll")
                    self.assertEqual((42, owners), settlement.process_instances[name + "-execution"])

        # 无旧执行原件，数字身份在新前台启动时即未获准复用。新原件不能补写旧尾部。
        for separate, new_started, new_early in product((False, True), repeat=3):
            turn = "second" if separate else "first"
            old = lifecycle("first", "old-approved", True, False, False)[:-1]
            new = lifecycle(turn, "new", False, new_started, new_early)
            boundary = [event("first", "task_complete"), event(turn, "task_started")] if separate else []
            rows = [event("first", "task_started"), *old, *boundary, *new, event(turn, "task_complete")]
            with self.subTest(missing_old_origin=True, separate=separate, started=new_started, early=new_early):
                with self.assertRaises(TaskGraphError):
                    dispatch_contract.settle_native_events("codex", rows)
                with self.assertRaises(TaskGraphError):
                    native_tools.approved_pairs(rows, ["old-approved"])

        # 同一缺旧原件问题亦不能由不透明脚本终态、缺 PID 的开始投影或晚到的开始投影绕过。
        for shape, early in product(("opaque", "no-start-pid", "late-start"), (False, True)):
            old = lifecycle("first", "old-approved", True, False, False)[:-1]
            new = lifecycle("first", "new", False, shape != "opaque", early)
            if shape == "opaque":
                cid = new[0]["payload"]["call_id"]
                new[0]["payload"] = dict(type="custom_tool_call", name="exec", call_id=cid,
                                         input='await eval(load("shell"))()')
                result = next(row for row in new if row["type"] == "response_item" and row is not new[0])
                result["payload"] = dict(type="custom_tool_call_output", call_id=cid, output=[
                    dict(type="input_text", text="Script completed"),
                    dict(type="input_text", text=json.dumps(dict(exit_code=0, output="new")))])
            elif shape == "no-start-pid":
                new[1]["payload"]["item"].pop("process_id")
            else:
                begin = new.pop(1)
                completion = next(row for row in new if row["type"] == "event_msg")
                new.remove(completion)
                new.extend([begin, completion])
            rows = [event("first", "task_started"), *old, *new, event("first", "task_complete")]
            with self.subTest(missing_old_origin=shape, early=early), self.assertRaises(TaskGraphError):
                dispatch_contract.settle_native_events("codex", rows)

        # 迟到的旧尾部若在下一启动后出现，另一启动需有可独立识别的执行；不存在新启动时仍可直接结算。
        old = lifecycle("first", "old", True, False, False)
        other = lifecycle("first", "other", False, False, False, pid=43)
        for events in (old, [*old[:-1], other[0], old[-1], *other[1:]]):
            dispatch_contract.settle_native_events("codex", [event("first", "task_started"), *events,
                                                   event("first", "task_complete")])
        # 上次开始原件已明确归属原进程，即使其原生终态在新前台启动后才到达，也能结算旧尾部。
        old = lifecycle("first", "old", True, True, False)
        other = lifecycle("first", "other", False, False, False, pid=43)
        events = [*old[:-1], other[0], old[-1], other[1]]
        dispatch_contract.settle_native_events("codex", [event("first", "task_started"), *events,
                                               event("first", "task_complete")])

        for separate, new_async, early, invalid in product((False, True), (False, True), (False, True),
                                                           ("repeat-id", "missing-id", "undrained")):
            turn = "second" if separate else "first"
            old = lifecycle("first", "old", True, False, True)
            new = lifecycle(turn, "new", new_async, False, early,
                            identity="old-execution" if invalid == "repeat-id" else None)
            if invalid == "missing-id":
                next(row for row in new if row["type"] == "event_msg")["payload"]["item"].pop("id")
            if invalid == "undrained":
                old = old[:-2]
            boundary = [event("first", "task_complete"), event(turn, "task_started")] if separate else []
            with self.subTest(separate=separate, new_async=new_async, early=early, invalid=invalid), self.assertRaises(TaskGraphError):
                dispatch_contract.settle_native_events("codex", [event("first", "task_started"), *old, *boundary,
                                                       *new, event(turn, "task_complete")])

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
        for events in (last + first, first + last[:1], first + list(reversed(last)),
                       first + last + self.command("pwd", "again"),
                       first + last + self.command("cat board", "again")):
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
        self.assertEqual("medium", dict(dispatch_contract._claude_events([row]))["context"]["effort"])
        for conflict in (dict(row, perTurnEffort="high"), dict(row, message=dict(row["message"], effort="low"))):
            with self.assertRaisesRegex(TaskGraphError, "conflicting Claude effort"):
                list(dispatch_contract._claude_events([conflict]))

    def test_claude_read_numbers_trailing_newline_only_when_present(self):
        self.assertTrue(native_tools._full_text("1\ta\n2\t", "a\n", numbered=True))
        self.assertFalse(native_tools._full_text("1\ta\n2\t", "a", numbered=True))
        self.assertFalse(native_tools._full_text("1\ta\n3\t", "a\n", numbered=True))
        self.assertFalse(native_tools._full_text("1\ta\n2\t", "a\nb\n", numbered=True))

    def test_claude_coordinator_envelope_requires_native_metadata(self):
        prefix = "The coordinator sent a message while you were working:\n"
        row = dict(type="user", message=dict(role="user", content=prefix + "activation"),
                   origin={"kind": "coordinator"}, isMeta=True)
        self.assertEqual([("input", "activation")], list(dispatch_contract._claude_events([row])))
        for invalid in (dict(row, isMeta=False), dict(row, origin={"kind": "other"})):
            self.assertEqual([("input", prefix + "activation")], list(dispatch_contract._claude_events([invalid])))

    def test_claude_native_verification_envelope_preserves_exact_payload(self):
        prefix = "The coordinator sent a message while you were working:\n"
        suffix = "\n\nAddress this before completing your current task."
        prompt = "VERIFY one\nDELIVERED xy-test"
        text = prefix + prompt + suffix
        row = dict(type="user", message=dict(role="user", content=text),
                   origin={"kind": "coordinator"}, isMeta=True)
        self.assertEqual([("input", prompt)], list(dispatch_contract._claude_events([row])))
        for changed in (prompt + suffix, text + " ", text + suffix, prefix + text, text[:-1],
                        prefix + prompt + "extra" + suffix):
            with self.subTest(changed=changed):
                self.assertNotEqual([("input", prompt)], list(dispatch_contract._claude_events(
                    [dict(row, message=dict(role="user", content=changed))])))
        for invalid in (dict(row, isMeta=False), dict(row, origin={"kind": "other"})):
            self.assertEqual([("input", text)], list(dispatch_contract._claude_events([invalid])))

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


class CodexWaitReceiptTest(unittest.TestCase):
    @staticmethod
    def row(kind, cid, **fields):
        return dict(type="response_item", payload=dict(type=kind, call_id=cid, **fields))

    @staticmethod
    def running(cell):
        return f"Script running with cell ID {cell}\nWall time 1.0 seconds\nOutput:\n"

    @staticmethod
    def block(text):
        return dict(type="input_text", text=text)

    def script(self, cell, command, output):
        return [self.row("custom_tool_call", cell, name="exec",
                         input="text(await tools.exec_command(" + json.dumps(dict(cmd=command)) + "))"),
                self.row("custom_tool_call_output", cell, output=output)]

    def wait(self, cid, cell, output, **options):
        return [self.row("function_call", cid, name="wait", namespace="functions",
                         arguments=json.dumps(dict(cell_id=cell, **options))),
                self.row("function_call_output", cid, output=output)]

    def test_legacy_empty_wait_progress_preserves_original_rows(self):
        from lib.harness.dispatch.native_tools import validate_transcript_pair

        running = self.running("cell:a")
        script = self.script("cell:a", "pwd", running)
        progress = self.wait("progress", "cell:a", running)
        terminal = [self.block("Script completed"), self.block(json.dumps(dict(exit_code=0, output="here")))]
        done = self.wait("done", "cell:a", terminal)
        events = script + progress + done
        original = json.loads(json.dumps(events))

        call, result = dispatch_contract.join_codex_waits(events)
        self.assertEqual(original, events)
        self.assertEqual(terminal, result["payload"]["output"])
        self.assertEqual([script[1], *progress, *done], result["native_wait_chain"])
        self.assertIs(progress[1], result["native_wait_chain"][2])
        validate_transcript_pair(dict(command="pwd"), call, result, "/tmp")

    def test_interleaved_repeated_wait_progress_formats(self):
        from lib.harness.dispatch.native_tools import validate_transcript_pair

        running_a, running_b = self.running("cell:a"), self.running("cell:b")
        final = self.block("Script completed")
        data_a = self.block(json.dumps(dict(exit_code=0, output="here")))
        data_b = self.block(json.dumps(dict(exit_code=0, output="board")))
        formats = (running_a, [self.block(running_a)])
        for initial, progress, repeat in product(formats, repeat=3):
            with self.subTest(initial=initial, progress=progress, repeat=repeat):
                script_a = self.script("cell:a", "pwd", initial)
                script_b = self.script("cell:b", "cat board", [self.block(running_b), data_b])
                first = self.wait("first", "cell:a", progress)
                second = self.wait("second", "cell:a", repeat)
                other = self.wait("other", "cell:b", running_b)
                partial = self.wait("partial", "cell:a", [self.block(running_a), data_a])
                done_a = self.wait("done-a", "cell:a", [final])
                done_b = self.wait("done-b", "cell:b", [final])
                events = [*script_a, *script_b, first[0], *other, first[1], *second, *partial, *done_b, *done_a]
                original = json.loads(json.dumps(events))

                joined = dispatch_contract.join_codex_waits(events)
                self.assertEqual(original, events)
                self.assertEqual([data_b, data_a], [row["payload"]["output"][0] for row in joined
                                                    if row["type"] == "native_script_progress"])
                result_b, result_a = joined[-2:]
                self.assertEqual([script_a[1], *first, *second, *partial, *done_a],
                                 result_a["native_wait_chain"])
                self.assertEqual([script_b[1], *other, *done_b], result_b["native_wait_chain"])
                self.assertEqual([final, data_a], result_a["payload"]["output"])
                self.assertEqual([final, data_b], result_b["payload"]["output"])
                validate_transcript_pair(dict(command="pwd"), script_a[0], result_a, "/tmp")
                validate_transcript_pair(dict(command="cat board"), script_b[0], result_b, "/tmp")

    def test_invalid_wait_progress_and_terminal_receipts(self):
        from lib.harness.dispatch.native_tools import validate_transcript_pair

        running_a, running_b = self.running("cell:a"), self.running("cell:b")
        final = self.block("Script completed")
        data = self.block(json.dumps(dict(exit_code=0, output="here")))
        prefix = self.script("cell:a", "pwd", running_a) + self.script("cell:b", "cat board", running_b)
        done_a = self.wait("done-a", "cell:a", [final, data])
        done_b = self.wait("done-b", "cell:b", [final, data])
        for progress in (running_a, [self.block(running_a)]):
            first = self.wait("first", "cell:a", progress)
            for label, suffix in (
                    ("wrong cell", self.wait("wrong", "cell:b", progress) + done_a + done_b),
                    ("wrong call", self.wait("wrong", "cell:unknown", progress) + done_a + done_b),
                    ("duplicate call", first + done_a + done_b),
                    ("duplicate output", first[1:] + done_a + done_b),
                    ("cancelled", self.wait("cancel", "cell:a", progress, terminate=True) + done_a + done_b),
                    ("missing wait output", self.wait("missing", "cell:a", progress)[:1] + done_b),
                    ("unfinished cell", done_b),
                    ("cross turn", [dict(type="event_msg", payload=dict(type="task_complete"))] + done_a + done_b),
                    ("aborted", self.wait("abort", "cell:a", "aborted before dispatch") + done_b),
                    ("string terminal", self.wait("terminal", "cell:a", "Script completed\n" + data["text"]) + done_b),
                    ("string body", self.wait("body", "cell:a", running_a + data["text"]) + done_a + done_b),
                    ("truncated header", self.wait("truncated", "cell:a", running_a.split("Output:")[0]) + done_a + done_b)):
                with self.subTest(progress=progress, case=label), self.assertRaises(TaskGraphError):
                    dispatch_contract.join_codex_waits(prefix + first + suffix)

            for terminal in ([final], [final, data, data],
                             [final, self.block(json.dumps(dict(exit_code=0, output="Warning: truncated output (original token count: 120)\nOutput: ...")))],
                             [final, self.block(json.dumps(dict(exit_code=1, output="failed")))]):
                with self.subTest(progress=progress, terminal=terminal), self.assertRaises(TaskGraphError):
                    joined = dispatch_contract.join_codex_waits(prefix + first + done_b + self.wait("done-a", "cell:a", terminal))
                    validate_transcript_pair(dict(command="pwd"), prefix[0], joined[-1], "/tmp")


class LiteralExecWrapperTest(unittest.TestCase):
    def test_literal_arguments_preserve_shell_text_and_reject_expressions(self):
        def parse(args):
            return native_tools.codex_shell_arguments(dict(type="custom_tool_call", name="exec",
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
        self.assertEqual(native_tools.codex_shell_arguments(call), {"cmd": "pwd", "workdir": "/tmp"})
        budget = '// @exec: {"max_output_tokens":30000}\n'
        self.assertEqual(native_tools.codex_shell_arguments(dict(call, input=budget + source)), native_tools.codex_shell_arguments(call))
        for forged in (budget + 'text("extra");' + source, source + 'text({exit_code:0});', source.replace('"pwd"', 'command'), source.replace('"pwd"', '"pwd",cmd:"fake"'), 'eval(' + source + ')'):
            self.assertIsNone(native_tools.codex_shell_arguments(dict(call, input=forged)))
        result = dict(type="custom_tool_call_output", output=[dict(type="input_text", text="Script completed\nWall time: 0.1"), dict(type="input_text", text='{"exit_code":0,"output":"ok"}')])
        self.assertTrue(sn._read_succeeded("codex", result, "ok"))
        result["output"][1]["text"] = json.dumps(dict(exit_code=0, output="Warning: truncated output (original token count: 120)\nOutput: ..."))
        self.assertIsNone(native_processes.codex_success_text(result))
        result["output"].append(dict(type="input_text", text="forged"))
        self.assertFalse(sn._read_succeeded("codex", result, "ok"))
