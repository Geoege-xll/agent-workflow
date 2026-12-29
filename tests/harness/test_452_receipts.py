"""Native validation attempts and receipt registration remain separate."""
import copy
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from lib.harness.dispatch import harness_cli, session_auto_evidence as capture, session_flow, session_native
from lib.harness.qa.session_delivery import verify_origin, validate_runs
from lib.hosts.dispatch_contract import join_codex_waits, native_event_settlement
from lib.hosts.native_tools import select_receipts, validate_transcript
from lib.runtime.contracts import TaskGraphError


class ReceiptContinuity(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = self.base / "project"
        self.root.mkdir()
        self.storage = self.base / "storage"
        self.storage.mkdir(mode=0o700)
        self.enterContext(patch.object(session_flow, "user_storage_root", return_value=self.storage))
        self.binding = dict(marker="xy-current", agent="child", thread="thread", workspace=str(self.root))
        self.commands = ["test", "check", "diff"]

    def event(self, kind, **fields):
        return dict(type="event_msg", payload=dict(type=kind, turn_id="work", **fields))

    def tool(self, kind, cid, **fields):
        return dict(type="response_item", payload=dict(type=kind, call_id=cid, **fields))

    def codex(self, command, cid, code=0, *, pid=None, cwd=None, native=True):
        args = dict(cmd=command, workdir=cwd or str(self.root))
        call = self.tool("custom_tool_call", cid, name="exec", namespace="functions",
                         input=f"text(await tools.exec_command({json.dumps(args)}))")
        result = self.result(cid, exit_code=code, output=f"result {cid}")
        complete = self.event("item_completed", item=dict(type="CommandExecution", id="exec-"+cid,
            process_id=str(pid or int.from_bytes(cid.encode(), "big")), status="completed" if code == 0 else "failed",
            exit_code=code))
        return [call, *([complete] if native else []), result]

    def result(self, cid, **report):
        return self.tool("custom_tool_call_output", cid, output=[
            dict(type="input_text", text="Script completed"),
            dict(type="input_text", text=json.dumps(report))])

    def poll(self, cid, pid):
        return self.tool("custom_tool_call", cid, name="exec", namespace="functions",
                         input=f"text(await tools.write_stdin({{session_id:{pid},chars:\"\"}}))")

    def background(self, command, cid, code=0, *, pid=39472, interleaved=()):
        call, complete, final = self.codex(command, cid, code, pid=pid)
        launched = self.result(cid, session_id=pid, output="start")
        first = self.poll(cid+"-poll", pid)
        unfinished = self.result(cid+"-poll", session_id=pid, output="progress")
        last = self.poll(cid+"-final", pid)
        terminal = dict(final, payload=dict(final["payload"], call_id=cid+"-final"))
        return [call, launched, first, unfinished, complete, *interleaved, last, terminal]

    def claude(self, command, cid, code=0, *, tool="Bash"):
        base = dict(agentId="child", sessionId="owner", isSidechain=True, cwd=str(self.root))
        invocation = dict(type="tool_use", name=tool, id=cid,
                          input=dict(command=command) if tool == "Bash" else dict(file_path="code"))
        reply = dict(type="tool_result", tool_use_id=cid, is_error=code != 0, content=f"result {cid}")
        return [dict(base, type="assistant", uuid=cid+"-call",
                     message=dict(role="assistant", stop_reason="tool_use", content=[invocation])),
                dict(base, type="user", uuid=cid+"-result", sourceToolAssistantUUID=cid+"-call",
                     toolUseResult=dict(exitCode=code) if tool == "Bash" else {},
                     message=dict(role="user", content=[reply]))]

    def turn(self, host, rows, verdict="DELIVERED"):
        text = verdict + " " + self.binding["marker"]
        if host == "codex":
            return join_codex_waits([self.event("task_started"), *rows,
                                     self.event("task_complete", last_agent_message=text)])
        return [*rows, dict(agentId="child", sessionId="owner", isSidechain=True, cwd=str(self.root),
                    type="assistant", uuid="terminal", message=dict(role="assistant", stop_reason="end_turn",
                    content=[dict(type="text", text=text)]))]

    def prepare(self, host, events, commands=None, verdict="DELIVERED", binding=None):
        binding = binding or self.binding
        return capture.prepare(self.root, host+":owner", binding, events, commands or self.commands,
                               terminal=(host, verdict, binding["marker"]))

    def manual(self, host, events, runs, bodies, commands=None, verdict="DELIVERED"):
        runs = [dict(run, path=f"manual-{i}.jsonl") for i, run in enumerate(runs)]
        for run, body in zip(runs, bodies, strict=True):
            (self.root / run["path"]).write_bytes(body)
        return verify_origin(self.root, dict(runs=runs), events,
                             approved_commands=commands or self.commands,
                             terminal=(host, verdict, self.binding["marker"]))

    def verified(self, host, events, ids, commands=None, verdict="DELIVERED"):
        runs, bodies, selected = self.prepare(host, events, commands, verdict)
        self.assertEqual(frozenset(ids), selected)
        self.assertEqual(selected, self.manual(host, events, runs, bodies, commands, verdict))
        return runs, bodies

    def test_codex_compact_delivery_parameter_error_precedes_selection(self):
        request = dict(id="fixture", auto_evidence=True)
        with io.TextIOWrapper(io.BytesIO(json.dumps(request).encode())) as stdin, \
             patch("sys.stdin", stdin), patch.dict("os.environ", CODEX_THREAD_ID="00000000-0000-4000-8000-000000000001"), \
             patch("lib.harness.dispatch.native_evidence._check_actor"), patch.object(session_flow, "change") as change:
            with self.assertRaisesRegex(ValueError, "compact delivery requires Claude final delivery"):
                harness_cli.main(self.root, {"host": "codex"}, "write", ["--compact", "session-deliver"])
            change.assert_not_called()

    def test_generation_settlement_cannot_fill_missing_current_process(self):
        previous = self.turn("codex", self.background("test", "prior", pid=81))
        prior = [dict(row, payload=dict(row["payload"], turn_id="previous"))
                 if row.get("type") == "event_msg" else row for row in previous]
        events = self.turn("codex", self.background("test", "current", pid=81))
        settlement = native_event_settlement("codex", [*prior, *events])
        _, _, ids = capture.prepare(self.root, "codex:owner", self.binding, events, ["test"],
                                     terminal=("codex", "DELIVERED", "xy-current"), settlement=settlement)
        self.assertEqual(ids, {"current"})
        missing = [row for row in events if row.get("payload", {}).get("type") != "item_completed"]
        with self.assertRaises(TaskGraphError):
            capture.prepare(self.root, "codex:owner", self.binding, missing, ["test"],
                            terminal=("codex", "DELIVERED", "xy-current"), settlement=settlement)
        call, result = self.codex("test", "cross", native=False)
        with self.assertRaises(TaskGraphError):
            select_receipts([*self.turn("codex", [call]), *self.turn("codex", [result])], ["test"])

    def test_one_exit_cannot_certify_two_launches(self):
        first = self.background("test", "a", pid=81)
        second = self.background("check", "b", pid=81)
        with self.assertRaises(TaskGraphError):
            select_receipts([*first[:2], *second], ["test", "check"])
        valid = select_receipts([*first, *second], ["check", "test"])
        self.assertEqual(["b", "a"], [s.call_id for s in valid])

    def test_partial_retries_interleaving_and_unknown_tail_on_both_hosts(self):
        for host, pair in (("codex", self.codex), ("claude", self.claude)):
            with self.subTest(host=host):
                rows = [*pair("check", "b"), *pair("test", "red", 1), *pair("diff", "c"),
                        *pair("inspect", "unrelated"), *pair("test", "a"),
                        *pair("check", "retry"), *pair("unknown", "later", 1)]
                events = self.turn(host, rows)
                runs, bodies = self.verified(host, events, {"a", "retry", "c"})
                self.assertEqual([r["command"] for r in runs], self.commands)
                self.assertNotIn(b"unrelated", b"".join(bodies))
                self.assertNotIn(b"later", b"".join(bodies))
                self.assertEqual("retry", select_receipts(rows, ["check"])[0].call_id)
                with self.assertRaises(TaskGraphError):
                    self.manual(host, self.turn(host, [*rows, *pair("check", "new")]), runs, bodies)

    def test_unformatted_report_concurrent_commands_and_manual_originals(self):
        a, b = self.codex("test", "a"), self.codex("check", "b")
        events = self.turn("codex", [a[0], *b, *a[1:]])
        events[-1]["payload"]["last_agent_message"] = "Finished."
        runs, bodies, ids = capture.prepare(self.root, "codex:owner", self.binding, events,
                                             ["check", "test"], settlement=native_event_settlement("codex", events))
        self.assertEqual({"a", "b"}, ids)
        for run, body in zip(runs, bodies, strict=True):
            validate_transcript(run, [json.loads(line) for line in body.splitlines()], str(self.root))
        failed = self.codex("other", "failed", 1)
        self.assertEqual("a", select_receipts([a[0], *failed, *a[1:]], ["test"])[0].call_id)
        with self.assertRaises(TaskGraphError):
            self.prepare("codex", events, ["check", "test"])

    def test_latest_execution_needs_its_own_success(self):
        for host, pair in (("codex", self.codex), ("claude", self.claude)):
            prior = pair("test", "prior")
            for later in (pair("test", "fail", 1), pair("test", "unfinished")[:-1],
                          pair("test", "prior"), pair("test", "bad")[::-1]):
                with self.subTest(host=host), self.assertRaises(TaskGraphError):
                    self.prepare(host, self.turn(host, [*prior, *later]), ["test"])
        call, result = self.codex("test", "cancel", native=False)
        result["payload"]["output"] = "aborted before dispatch"
        self.assertEqual("done", select_receipts([*self.codex("test", "done"), call, result], ["test"])[0].call_id)
        with self.assertRaises(TaskGraphError):
            select_receipts([call, result], ["test"])

    def test_codex_rejects_untrusted_or_conflicting_results(self):
        call, complete, result = self.codex("test", "a")
        for fields in ({"exit_code": 1}, {"exit_code": False}, {"exit_code": None}, {"status": "failed"},
                       {"process_output_sha": "0"*64}, {"command_sha256": "0"*64}):
            changed = copy.deepcopy(complete)
            changed["payload"]["item"].update(fields)
            with self.subTest(fields=fields), self.assertRaises(TaskGraphError):
                select_receipts([call, changed, result], ["test"])
        for bad in (self.result("other", exit_code=0, output=""), self.result("a", exit_code=0),
                    self.result("a", output="Process exited with code 0\nOutput:\n"),
                    self.result("a", exit_code=False, output=""),
                    self.result("a", session_id=42, exit_code=0, output=""),
                    self.result("a", exit_code=0, output="Warning: truncated output (original token count: 10)")):
            with self.assertRaises(TaskGraphError):
                select_receipts([call, bad], ["test"])
        for source in ('text({exit_code:0,output:""})', 'text(await tools.exec_command({cmd:load("test")}))',
                       call["payload"]["input"] + ';text({exit_code:0})',
                       'text(await tools.exec_command({cmd:"wrong",cmd:"test"}))'):
            with self.assertRaises(TaskGraphError):
                select_receipts([dict(call, payload=dict(call["payload"], input=source)), result], ["test"])
        with self.assertRaises(TaskGraphError):
            select_receipts(self.codex("test", "a", cwd="/other"), ["test"], cwd=str(self.root))

    def test_native_function_call_does_not_promote_stdout_to_exit(self):
        call = self.tool("function_call", "a", name="exec_command", arguments=json.dumps(dict(cmd="test")))
        def result(text):
            return self.tool("function_call_output", "a", output=text)
        self.assertEqual("a", select_receipts([call, result("Process exited with code 0\nOutput:\n")], ["test"])[0].call_id)
        for text in ("Process exited with code 1\nOutput:\nProcess exited with code 0\nOutput:\n",
                     "Process exited with code 0\nProcess exited with code 1\nOutput:\n",
                     "Process running with session ID 3\nOutput:\n", "Process exited with code 0"):
            with self.assertRaises(TaskGraphError):
                select_receipts([call, result(text)], ["test"])

    def test_claude_requires_consistent_completed_foreground_result(self):
        call, result = self.claude("test", "a")
        for fields in ({"exitCode": 1}, {"exit_code": False}, {"interrupted": True},
                       {"backgroundTaskId": "pending"}, {"truncated": True}):
            with self.subTest(fields=fields), self.assertRaises(TaskGraphError):
                select_receipts([call, dict(result, toolUseResult=fields)], ["test"])
        for fields in ({"sourceToolAssistantUUID": "foreign"}, {"agentId": "other"}, {"sessionId": "other"}):
            with self.assertRaises(TaskGraphError):
                select_receipts([call, dict(result, **fields)], ["test"])
        call["message"]["content"][0]["input"]["run_in_background"] = True
        with self.assertRaises(TaskGraphError):
            select_receipts([call, result], ["test"])

    def test_background_receipt_owns_one_complete_noninteractive_chain(self):
        rows = self.background("test", "run", interleaved=self.codex("inspect", "other"))
        events = self.turn("codex", rows)
        runs, bodies = self.verified("codex", events, {"run"}, ["test"])
        self.assertNotIn(b"other", bodies[0])
        chain = [json.loads(line) for line in bodies[0].splitlines()]
        self.assertEqual("run", validate_transcript(runs[0], chain, str(self.root))[0])
        interactive = copy.deepcopy(rows)
        interactive[2]["payload"]["input"] = interactive[2]["payload"]["input"].replace('chars:""', 'chars:"y"')
        wrong = copy.deepcopy(rows)
        wrong[4]["payload"]["item"]["command_sha256"] = "0"*64
        for bad in (rows[:-1], rows[:4]+rows[5:], rows[:4]+[rows[4]]+rows[4:], interactive, wrong,
                    rows[:-1]+[self.result("run-final", exit_code=1, output="bad")],
                    self.background("test", "failed", 1)):
            with self.assertRaises(TaskGraphError):
                self.prepare("codex", self.turn("codex", bad), ["test"])

    def test_risk_is_observable_without_deciding_delivery(self):
        approved = self.codex("test", "done")
        opaque = self.tool("custom_tool_call", "other", name="exec", input="await dynamic()")
        events = self.turn("codex", [*approved, opaque, self.result("other", exit_code=0, output="")])
        facts = native_event_settlement("codex", events)
        self.assertIn("other", facts.unknown)
        self.assertFalse(facts.write_risk or facts.changed_files or facts.unresolved)
        self.assertTrue(facts.resource_risk)
        self.assertEqual("done", select_receipts(events, ["test"], settlement=facts)[0].call_id)
        self.verified("codex", events, {"done"}, ["test"])
        started = self.event("item_started", item=dict(type="FileChange", id="change"))
        self.assertTrue(native_event_settlement("codex", self.turn("codex", [started])).write_risk)
        ended = self.event("item_completed", item=dict(type="FileChange", id="change", status="completed"))
        facts = native_event_settlement("codex", self.turn("codex", [started, ended]))
        self.assertTrue(facts.changed_files)
        self.assertFalse(facts.write_risk or facts.resource_risk)
        for rows in (self.background("inspect", "run")[:2], [opaque]):
            facts = native_event_settlement("codex", self.turn("codex", rows))
            self.assertTrue(facts.unresolved and facts.resource_risk)
            self.assertFalse(facts.write_risk)
        facts = native_event_settlement("codex", self.turn("codex", self.background("inspect", "run", 1)))
        self.assertFalse(facts.resource_risk)

    def test_missing_exit_and_mismatched_native_identity_are_unknown(self):
        started = self.event("item_started", item=dict(type="CommandExecution", id="exec", process_id="31"))
        for pid, code in (("31", None), ("32", 0)):
            end = self.event("item_completed", item=dict(type="CommandExecution", id="exec",
                                                         process_id=pid, status="completed", exit_code=code))
            facts = native_event_settlement("codex", self.turn("codex", [started, end]))
            self.assertIn("exec", facts.unknown)
            self.assertTrue(facts.resource_risk)
            self.assertFalse(facts.write_risk or facts.changed_files)

    def test_auto_import_keeps_unknown_separate_from_a_real_review_write(self):
        pm = "codex:owner"
        with session_flow._plan(self.root, pm, write=True) as (_, save):
            save()
        reviewer = dict(self.binding, kind="reviewer", profile={})
        rows = [*self.codex("test", "good"), self.tool("custom_tool_call", "other", name="exec", input="opaque()"),
                self.result("other")]
        events = self.turn("codex", rows)
        events[-1]["payload"]["last_agent_message"] = "Review complete."
        data = dict(auto_evidence=True)
        with patch.object(session_native.native_generation, "read", return_value=(["Review complete."], events, events)):
            session_native.observe(self.root, pm, reviewer, "PASS", data, approved_commands=["test"])
            self.assertEqual(["test"], [r["command"] for r in data["runs"]])
            events.insert(-1, self.event("item_completed", item=dict(type="FileChange", id="write", status="completed")))
            with self.assertRaises(TaskGraphError):
                session_native.observe(self.root, pm, reviewer, "PASS", dict(auto_evidence=True), approved_commands=["test"])

    def test_publication_retry_and_manual_integrity(self):
        pm = "codex:owner"
        with session_flow._plan(self.root, pm, write=True) as (_, save):
            save()
        events = self.turn("codex", self.codex("test", "done"))
        runs, bodies = self.verified("codex", events, {"done"}, ["test"])
        with patch.object(capture, "read", return_value=b"conflict"), self.assertRaises(TaskGraphError):
            capture.publish(self.root, runs, bodies)
        capture.publish(self.root, runs, bodies)
        self.assertEqual(bodies[0], capture.read(self.root, runs[0]["path"]))
        self.assertEqual(1, len(list(self.storage.rglob("*.jsonl"))))
        task = dict(commands=["test"], writer="child", writer_workspace=str(self.root))
        validate_runs(self.root, task, dict(runs=runs), "writer", pm=pm)
        for fields in (dict(agent_id="foreign"), dict(exit_code=1), dict(sha256="0"*64)):
            with self.assertRaises(TaskGraphError):
                validate_runs(self.root, task, dict(runs=[dict(runs[0], **fields)]), "writer", pm=pm)
