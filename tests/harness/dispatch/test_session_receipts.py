"""PM-recorded reports, optional host imports and original command evidence."""
from itertools import product
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.harness.dispatch import session_native as sn
from lib.harness.task_graph.model import TaskGraphError
from lib.hosts import native_tools, host_events, native_generation
from lib.hosts import dispatch_contract, native_processes
from tests.harness.dispatch.session_fixtures import user_turn
from tests.harness.dispatch.test_session_native import assert_native_facts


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
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), CODEX_HOME=str(self.home / ".codex"),
                                     CLAUDE_CONFIG_DIR=str(self.home / ".claude"),
                                     PLUGIN_DATA="", CLAUDE_PLUGIN_DATA=""))
        self.enterContext(patch.object(host_events, "_codex_sessions", return_value=self.home / ".codex/sessions"))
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
        spawn = dict(parent_thread_id=self.owner, depth=1, agent_path=self.agent)
        self.append(self.child, dict(type="session_meta", payload=dict(
            id=self.thread, cwd=self.binding["workspace"], source=dict(subagent=dict(thread_spawn=spawn)))))

    def turn(self, text, *extra):
        turn = str(uuid4())
        self.append(self.child, dict(type="event_msg", payload=dict(type="task_started", turn_id=turn)),
                    *extra, dict(type="event_msg", payload=dict(type="task_complete",
                                 turn_id=turn, last_agent_message=text)))

    def test_codex_parent_turn_uses_requested_workspace_and_host_policy(self):
        turn = dispatch_contract.codex_turn("codex:" + self.owner, self.root, "literal")
        self.assertEqual(self.owner, turn["threadId"])
        self.assertEqual(str(self.root), turn["cwd"])
        self.assertEqual(set(turn), {"threadId", "cwd", "input"})
        self.assertEqual([dict(type="text", text="literal")], turn["input"])

    def test_pm_reports_need_no_rollout_and_cannot_change_actor_or_verdict(self):
        pm = "codex:" + self.owner
        self.binding.update(kind="reviewer")
        report = dict(agent=self.agent, verdict="PASS", finding="checked board")
        self.assertEqual(dict(source="pm", agent=self.agent), sn.observe(self.root, pm, self.binding))
        observed = sn.observe(self.root, pm, self.binding, "PASS", {"report": report})
        self.assertEqual(dict(source="pm", agent=self.agent, report=report), observed)
        for data in (dict(auto_evidence="yes"), dict(report={}), dict(report=dict(report, agent="worker")),
                     dict(report=dict(report, verdict="FAIL")), dict(auto_evidence=True, runs=[])):
            with self.subTest(data=data), self.assertRaises(TaskGraphError):
                sn.observe(self.root, pm, self.binding, "PASS", data)
        self.assertFalse(list(self.home.rglob("*.jsonl")))

    def test_consultation_requires_facts_options_and_tradeoffs(self):
        self.binding.update(kind="consultant")
        report = dict(facts=["board shows orders"], options=["keep layout"], tradeoffs=["little space"])
        pm = "codex:" + self.owner
        for key in report:
            for value in (None, "text", [], [" "], [1]):
                with self.subTest(field=key, value=value), self.assertRaises(TaskGraphError):
                    sn.observe(self.root, pm, self.binding, "CONSULTED", dict(report=dict(report, **{key: value})))
        observed = sn.observe(self.root, pm, self.binding, "CONSULTED", dict(report=report))
        self.assertEqual(report, observed["consultation"])
        self.codex()
        self.turn(json.dumps(report))
        self.assertEqual(report, sn.observe(self.root, pm, self.binding, "CONSULTED")["consultation"])

    def test_review_objection_requires_a_finding_and_preserves_original_text(self):
        self.binding["kind"] = "reviewer"
        self.codex()
        self.turn("Orders missing from board\nFAIL first")
        observed = sn.observe(self.root, self.pm, self.binding, "FAIL")
        self.assertEqual("Orders missing from board", observed["finding"])
        with self.assertRaisesRegex(TaskGraphError, "objection"):
            sn.observe(self.root, self.pm, self.binding, "FAIL", dict(report={"finding": " "}))
        self.turn("FAIL")
        with self.assertRaisesRegex(TaskGraphError, "conflicts"):
            sn.observe(self.root, self.pm, self.binding, "PASS")

    def test_imported_report_cannot_override_current_marker_or_conflict_with_pm(self):
        self.binding.update(kind="reviewer", marker="xy-" + "a" * 32)
        self.codex()
        report = dict(verdict="PASS", agent=self.agent, finding="checked")
        for text in ("PASS xy-" + "b" * 32, "FAIL " + self.binding["marker"]):
            self.turn(json.dumps(report) + "\n" + text)
            with self.assertRaisesRegex(TaskGraphError, "conflicts"):
                sn.observe(self.root, self.pm, self.binding, "PASS")
        self.turn(json.dumps(report))
        with self.assertRaisesRegex(TaskGraphError, "conflicts"):
            sn.observe(self.root, self.pm, self.binding, "PASS",
                       dict(auto_evidence=True, report=dict(report, finding="other")))
        self.assertEqual(report, sn.observe(self.root, self.pm, self.binding, "PASS")["report"])

    def test_offline_recovery_requires_current_role_and_explicit_outcome(self):
        self.codex()
        self.binding["kind"] = "reviewer"
        for text in ("checked", "PASS old", "DELIVERED first", "PASS first with explanation"):
            self.turn(text)
            with self.subTest(text=text), self.assertRaises(TaskGraphError):
                sn.recovery_result(self.root, self.pm, self.binding)
        self.turn("Orders missing\nFAIL first")
        self.assertEqual("FAIL", sn.recovery_result(self.root, self.pm, self.binding))
        self.turn("The report changed")
        with self.assertRaisesRegex(TaskGraphError, "original outcome changed"):
            sn.observe(self.root, self.pm, self.binding, "FAIL", dict(original_outcome=True))

    def test_shared_qa_inherits_host_permissions_and_stops_need_a_unique_generation(self):
        self.binding.update(kind="reviewer", shared_workspace=True, workspace=str(self.root))
        self.codex()
        context = dict(type="turn_context", payload=dict(cwd=str(self.root), sandbox_policy={"type": "workspace-write"}))
        self.turn(json.dumps(dict(verdict="PASS")), context)
        self.assertEqual("PASS", sn.observe(self.root, self.pm, self.binding, "PASS")["report"]["verdict"])
        self.turn("STOPPED first")
        sn.verify_protection(self.root, self.pm, self.binding, result="STOPPED")
        archive = self.home / ".codex/archived_sessions"
        archive.mkdir()
        (archive / self.child.name).write_bytes(self.child.read_bytes())
        with self.assertRaisesRegex(TaskGraphError, "ambiguous"):
            sn.verify_protection(self.root, self.pm, self.binding, result="STOPPED")

    def test_missing_or_changed_runtime_blocks_delivery_without_preventing_stop(self):
        # Automatic receipt capture needs this child's original work. A subsequent
        # stop proves release only and cannot stand in for the missing command.
        self.codex()

        def capture():
            sn.observe(self.root, self.pm, self.binding, "DELIVERED",
                       dict(auto_evidence=True), approved_commands=["cat board"])

        with self.assertRaises(TaskGraphError):
            capture()
        self.turn("Checked another file", *self.command("cat other", "other"))
        with self.assertRaises(TaskGraphError):
            capture()
        self.turn("STOPPED first")
        sn.verify_protection(self.root, self.pm, self.binding, result="STOPPED")
        with self.assertRaises(TaskGraphError):
            capture()

    def test_import_requires_original_child_parent_and_workspace(self):
        self.codex()
        self.turn(json.dumps(dict(verdict="PASS")))
        meta, *rows = [json.loads(line) for line in self.child.read_text().splitlines()]
        for key, value in (("id", self.owner), ("cwd", str(self.root)), ("parent_thread_id", str(uuid4())),
                           ("agent_path", "/root/another")):
            changed = json.loads(json.dumps(meta))
            target = changed["payload"]
            if key not in ("cwd", "id"):
                target = target["source"]["subagent"]["thread_spawn"]
            target[key] = value
            self.child.write_bytes(b"")
            self.append(self.child, changed, *rows)
            with self.subTest(key=key), self.assertRaises(TaskGraphError):
                sn.observe(self.root, self.pm, self.binding, "PASS")

    def test_codex_reviewer_and_consultant_cannot_import_write_as_read_only(self):
        self.codex()
        write = dict(type="event_msg", payload=dict(type="item_completed", thread_id=self.thread,
                     item=dict(type="FileChange", id="changed", status="completed")))
        for kind, result in (("reviewer", "PASS"), ("consultant", "CONSULTED")):
            self.binding["kind"] = kind
            self.turn(json.dumps(dict(facts=["changed"], options=["undo"], tradeoffs=["delay"])), write)
            with self.subTest(kind=kind), self.assertRaisesRegex(TaskGraphError, "changed files"):
                sn.observe(self.root, self.pm, self.binding, result)

    def test_wrong_execution_thread_never_supplies_evidence(self):
        self.codex()
        item = dict(type="CommandExecution", id="run", status="completed", exit_code=0)
        self.turn("done", dict(type="event_msg", payload=dict(type="item_completed",
                  thread_id=self.owner, item=item)))
        with self.assertRaisesRegex(TaskGraphError, "execution thread"):
            native_generation.read(self.root, self.pm, self.binding)


    def claude(self):
        self.pm = "claude:" + self.owner
        user_turn(self.home, self.root, self.pm, "start")
        data = self.home / ".claude/plugins/data/xy-workflow-inline"
        data.mkdir(parents=True)
        self.enterContext(patch.dict(os.environ, CLAUDE_PLUGIN_DATA=str(data)))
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

        def child(text):
            self.append(self.child, event("assistant", dict(type="text", text=text), True))

        return child, event

    def test_claude_report_needs_one_successful_same_agent_delivery(self):
        _, event = self.claude()

        def handback(text, cid):
            call = event("assistant", dict(type="tool_use", id=cid, name="SubagentHandback",
                                           input=dict(message=text)), True)
            call["message"]["stop_reason"] = "tool_use"
            result = event("user", dict(type="tool_result", tool_use_id=cid, content="ack"), True)
            result.update(sourceToolAssistantUUID=call["uuid"], toolUseResult=dict(success=True))
            return call, result

        call, ack = handback("Orders missing\nFAIL first", "toolu_report")
        for rows in ([call], [call, dict(ack, agentId="another")],
                     [call, dict(ack, sourceToolAssistantUUID="another")],
                     [call, dict(ack, toolUseResult=None)], [call, dict(ack, toolUseResult=dict(success=False))],
                     [call, dict(ack, message=dict(ack["message"], content=[dict(
                         ack["message"]["content"][0], is_error=True)]))],
                     [call, ack, call, ack]):
            self.child.write_bytes(b"")
            self.append(self.child, *rows)
            with self.assertRaises(TaskGraphError):
                sn.observe(self.root, self.pm, self.binding, "FAIL")
        self.child.write_bytes(b"")
        self.append(self.child, call, ack)
        self.assertEqual("Orders missing", sn.observe(self.root, self.pm, self.binding, "FAIL")["finding"])
        self.append(self.child, *handback("STOPPED first", "toolu_stop"))
        sn.observe(self.root, self.pm, self.binding, "STOPPED")

    def test_claude_write_or_background_activity_cannot_prove_independent_review_or_stop(self):
        self.binding["kind"] = "reviewer"
        child, event = self.claude()
        for name, args in (("Write", {}), ("Bash", dict(run_in_background=True)), ("Agent", {})):
            call = event("assistant", dict(type="tool_use", id="work", name=name, input=args), True)
            call["message"]["stop_reason"] = "tool_use"
            result = event("user", dict(type="tool_result", tool_use_id="work", is_error=False), True)
            self.child.write_bytes(b"")
            self.append(self.child, call, result)
            if name == "Write":
                child(json.dumps(dict(verdict="PASS")))
                with self.assertRaisesRegex(TaskGraphError, "changed files"):
                    sn.observe(self.root, self.pm, self.binding, "PASS")
            else:
                child("STOPPED first")
                with self.assertRaisesRegex(TaskGraphError, "protected resources"):
                    sn.observe(self.root, self.pm, self.binding, "STOPPED")


    def command(self, cmd, output):
        cid = str(uuid4())
        args = dict(cmd=cmd, workdir=self.binding["workspace"])
        return [dict(type="response_item", payload=dict(type="function_call", name="exec_command",
                     call_id=cid, arguments=json.dumps(args))),
                dict(type="response_item", payload=dict(type="function_call_output", call_id=cid,
                     output=json.dumps(dict(exit_code=0, output=output))))]

    def test_foreground_receipt_reconciles_command_exit_and_output(self):
        call, result = self.command("pwd", "here")
        item = dict(type="CommandExecution", id="process", process_id="42", status="completed",
                    exit_code=0, command_sha256=sn.records.digest(b"pwd"),
                    process_output_sha=native_processes.process_output_digest("here"))

        def events(**changes):
            completion = dict(type="event_msg", payload=dict(type="item_completed", item=dict(item, **changes)))
            return [call, completion, result]

        self.assertEqual([("pwd", call, result)], native_tools.approved_pairs(events(), ["pwd"]))
        for change in (dict(exit_code=False), dict(exit_code=1, status="failed"),
                       dict(command_sha256="0" * 64), dict(process_output_sha="0" * 64)):
            with self.subTest(change=change), self.assertRaises(TaskGraphError):
                native_tools.select_receipts(events(**change), ["pwd"])
        # A terminated process can release a resource even if the command failed.
        assert_native_facts("codex", events(exit_code=1, status="failed"))

    def test_unrelated_incomplete_calls_block_release_but_do_not_certify_a_command(self):
        approved = self.command("check", "ok")
        other = self.command("other", "running")
        for pending in (other[:1], other[1:], other + other, [dict(other[0], payload=dict(
                        other[0]["payload"], name="spawn_agent")), other[1]]):
            events = [*pending, *approved]
            self.assertEqual([("check", *approved)], native_tools.approved_pairs(events, ["check"]))
            with self.assertRaises(TaskGraphError):
                assert_native_facts("codex", events)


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

            valid = [pair, [*unrelated, *pair], [*pair, *unrelated], [*duplicate, *pair], [*failed, *pair]]
            invalid = [[*pair, *failed], [*pair, duplicate[0]]]
            self.assertEqual([("check", *duplicate)], approved_pairs(pair + duplicate, ["check"]))
            with self.assertRaises(TaskGraphError):
                verify(pair + duplicate)
            if host == "codex":
                native_pair = [start, pair[0], began, done, pair[1]]
                valid.append([*native_pair, end])
                with self.assertRaises(TaskGraphError):
                    verify([*native_pair, *duplicate, end])
                cancelled = self.command("check", "")
                cancelled[1]["payload"]["output"] = "aborted before dispatch"
                valid.append([*cancelled, *pair])
            for index, events in enumerate(valid):
                with self.subTest(host=host, valid=index):
                    self.assertEqual([("check", *pair)], approved_pairs(events, ["check"]))
                    self.assertTrue(verify(events))
            for index, events in enumerate(invalid):
                with self.subTest(host=host, duplicate=index):
                    with self.assertRaises(TaskGraphError):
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
        from lib.harness.qa.session_delivery import verify_origin
        self.codex()
        old, current = self.command("check", "earlier"), self.command("check", "current")
        self.turn("progress", *old)
        self.turn("Finished checking", *current)
        _, events, _ = native_generation.read(self.root, self.pm, self.binding)
        for label, pair in (("old", old), ("current", current)):
            path = self.root / (label + ".jsonl")
            self.append(path, *pair)
            data = dict(runs=[dict(command="check", path=path.name, sha256=sn.records.digest(path.read_bytes()))])
            if label == "old":
                with self.assertRaises(TaskGraphError):
                    verify_origin(self.root, data, events, cwd=self.binding["workspace"])
            else:
                self.assertTrue(verify_origin(self.root, data, events, cwd=self.binding["workspace"]))

    def test_approved_command_before_dispatch_cancellation_is_not_execution(self):
        from lib.harness.dispatch.native_tools import approved_pairs, validate_transcript_pair
        cancelled = self.command("pwd", "")
        cancelled[1]["payload"]["output"] = "aborted before dispatch"
        success = self.command("pwd", "here")
        events = cancelled + success
        assert_native_facts("codex", events)
        selected = approved_pairs(events, ["pwd"])
        self.assertEqual([("pwd", *success)], selected)
        validate_transcript_pair(dict(command="pwd"), *success, self.binding["workspace"])
        with self.assertRaises(TaskGraphError):
            approved_pairs(cancelled, ["pwd"])
        cancelled[1]["payload"]["output"] = json.dumps(dict(exit_code=1, output="failed"))
        with self.assertRaises(TaskGraphError):
            approved_pairs(success + cancelled, ["pwd"])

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

            # A distinct unknown process does not substitute any approved poll or exit.
            foreign = [start, *command, *poll("foreign", pid=43), terminal[0], completion, terminal[1], end]
            facts = dispatch_contract.native_event_settlement("codex", foreign)
            self.assertTrue(facts.resource_risk)
            self.assertEqual(ids, prepare(foreign)[2])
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
                with self.subTest(stage=stage), self.assertRaises(TaskGraphError):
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
        def lifecycle(name):
            call, result = self.command(name, "")
            result["payload"]["output"] = json.dumps(dict(session_id=42, output=name))
            poll, exit_row = self.command("unused", "done")
            poll["payload"].update(name="write_stdin", arguments=json.dumps(dict(session_id=42, chars="")))
            item = dict(type="CommandExecution", process_id="42", id=name,
                        command_sha256=sn.records.digest(name.encode()))
            start = dict(type="event_msg", payload=dict(type="item_started", item=dict(item, status="in_progress")))
            done = dict(type="event_msg", payload=dict(type="item_completed", item=dict(item, status="completed",
                        exit_code=0, process_output_sha=native_processes.process_output_digest(name + "done"))))
            return [call, start, result, poll, done, exit_row]

        old, current = lifecycle("older"), lifecycle("approved")
        selections = native_tools.select_receipts(old + current, ["approved", "older"])
        self.assertEqual([tuple(current), tuple(old)], [selection.events for selection in selections])
        assert_native_facts("codex", old + current)
        for rows in (old + current[:-2] + current[-1:], old + current[:4] + [old[4], current[-1]],
                     old + current[:3] + old[3:] + current[3:], old[:3] + current + old[3:],
                     old + current[:4] + [current[4], *current[4:]]):
            with self.subTest(ids=[r["payload"].get("call_id") for r in rows]), self.assertRaises(TaskGraphError):
                native_tools.select_receipts(rows, ["older", "approved"])

    def test_foreground_command_cannot_span_two_turns(self):
        call, output = self.command("pwd", "here")
        for kind in ("task_started", "task_complete", "turn_aborted"):
            boundary = dict(type="event_msg", payload=dict(type=kind, turn_id="turn"))
            with self.subTest(kind=kind), self.assertRaises(TaskGraphError):
                native_tools.select_receipts([call, boundary, output], ["pwd"])

    def test_origin_matches_each_approved_command_regardless_of_completion_order(self):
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
        self.assertTrue(verify(last + first))
        for events in (first + last[:1], first + list(reversed(last)),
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
            self.assertIsNone(native_processes.codex_success_text(last[1]["payload"]))
            with self.assertRaises(TaskGraphError):
                verify(first + last)

    def test_claude_receipt_requires_same_actor_workspace_and_visible_output(self):
        _, event = self.claude()
        call = event("assistant", dict(type="tool_use", name="Bash", id="one", input=dict(command="pwd")), True)
        reply = dict(type="tool_result", tool_use_id="one", is_error=False, content="here")
        result = event("user", reply, True)
        result["parentUuid"] = call["uuid"]
        self.assertEqual([("pwd", call, result)], native_tools.approved_pairs([call, result], ["pwd"]))
        for changes in (dict(agentId="other"), dict(sessionId="other"), dict(isSidechain=False),
                        dict(parentUuid="another"), dict(cwd=str(self.root)),
                        dict(toolUseResult={"backgroundTaskId": "live"}), dict(toolUseResult={"interrupted": True}),
                        dict(toolUseResult={"exitCode": False}), dict(toolUseResult={"truncated": True})):
            with self.subTest(changes=changes), self.assertRaises(TaskGraphError):
                native_tools.select_receipts([call, dict(result, **changes)], ["pwd"], cwd=self.binding["workspace"])
        for content in (None, "<persisted-output>missing", "Warning: truncated output (original)", []):
            changed = dict(result, message=dict(result["message"], content=[dict(reply, content=content)]))
            with self.subTest(content=content), self.assertRaises(TaskGraphError):
                native_tools.select_receipts([call, changed], ["pwd"])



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
                self.assertEqual([script_a[0], script_b[0]], joined[:-2])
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
                    ("cancelled", self.wait("cancel", "cell:a", progress, terminate=True) + done_a + done_b),
                    ("missing wait output", self.wait("missing", "cell:a", progress)[:1] + done_b),
                    ("unfinished cell", done_b),
                    ("cross turn", done_b + [dict(type="event_msg", payload=dict(type="task_complete"))] + done_a),
                    ("aborted", self.wait("abort", "cell:a", "aborted before dispatch") + done_b),
                    ("wrong cell", self.wait("wrong", "cell:a", running_b) + done_a + done_b),
                    ("string terminal", self.wait("terminal", "cell:a", "Script completed") + done_b),
                    ("truncated header", self.wait("truncated", "cell:a", running_a.split("Output:")[0]) + done_a + done_b)):
                with self.subTest(progress=progress, case=label):
                    joined = dispatch_contract.join_codex_waits(prefix + first + suffix)
                    with self.assertRaises(TaskGraphError):
                        native_tools.select_receipts(joined, ["pwd"])
                    self.assertEqual("cat board", native_tools.select_receipts(joined, ["cat board"])[0].command)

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
        self.assertEqual("ok", native_processes.codex_success_text(result))
        result["output"][1]["text"] = json.dumps(dict(exit_code=0, output="Warning: truncated output (original token count: 120)\nOutput: ..."))
        self.assertIsNone(native_processes.codex_success_text(result))
        result["output"].append(dict(type="input_text", text="forged"))
        self.assertIsNone(native_processes.codex_success_text(result))
