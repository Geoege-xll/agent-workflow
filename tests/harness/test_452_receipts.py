"""Native validation attempts and receipt registration remain separate."""
import copy
from hashlib import sha256
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.harness.dispatch.session_fixtures import compare_capture
from lib.harness.dispatch import harness_cli, session_auto_evidence as capture, session_flow, session_native
from lib.harness.qa.session_delivery import validate_runs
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
        return compare_capture(self.root, dict(runs=runs), events,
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
        self.assertTrue(native_event_settlement("codex", [*first[:2], *second]).resource_risk)
        self.assertFalse(native_event_settlement("codex", [*first, *second]).resource_risk)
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
                self.assertFalse(self.manual(host, self.turn(host, [*rows, *pair("check", "new")]), runs, bodies))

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

    def command_group(self, separator=";\n", command="inspect"):
        a, first, one = self.codex(command, "a", code=1)
        b, second, two = self.codex("read", "b")
        a["payload"]["input"] += separator + b["payload"]["input"]
        one["payload"]["output"].append(two["payload"]["output"][1])
        for event, cmd in ((first, command), (second, "read")):
            event["payload"]["item"]["command_sha256"] = sha256(cmd.encode()).hexdigest()
        return a, first, second, one

    def assert_protection(self, rows, pending):
        events = self.turn("codex", rows, "STOPPED")
        facts = native_event_settlement("codex", events)
        self.assertEqual(pending, facts.resource_risk, facts)
        with patch.object(session_native.native_generation, "read",
                          return_value=(["STOPPED xy-current"], events, events)):
            if pending:
                with self.assertRaises(TaskGraphError):
                    session_native.verify_protection(self.root, "codex:owner", self.binding, result="STOPPED")
            else:
                session_native.verify_protection(self.root, "codex:owner", self.binding, result="STOPPED")
        return facts

    def test_late_poll_belongs_to_its_launch_even_after_session_reuse(self):
        old, launched, poll, progress, end, *_ = self.background("old", "old", pid=7)
        new, live, _, _, stopped, *_ = self.background("write-board", "new", pid=7)
        self.assert_protection([old, launched, poll, end, progress], False)
        self.assert_protection([old, launched, end, poll, progress], True)
        for response in (progress, self.result("old-poll", exit_code=0, output="done")):
            for tail in ([response, new, live], [new, live, response]):
                with self.subTest(response=response, late=tail[-1] is response):
                    rows = [old, launched, poll, end, *tail]
                    facts = self.assert_protection(rows, True)
                    self.assertIn("new", facts.unresolved)
                    self.assert_protection([*rows, stopped], False)

    def test_foreign_command_cannot_exit_a_writer_using_the_same_number(self):
        for pid in (97, 13):
            writer, running, _, _, stopped, *_ = self.background("write-board", "writer", pid=pid)
            for other in (self.command_group(), self.codex("inspect", "helper", 1, pid=97)):
                with self.subTest(pid=pid, helper=other[0]):
                    rows = [writer, running, *other]
                    self.assertIn("writer", self.assert_protection(rows, True).unresolved)
                    self.assert_protection([*rows, stopped], False)
            for fields in (dict(call_id="other"), dict(command_sha256="0"*64)):
                wrong = copy.deepcopy(stopped)
                wrong["payload"]["item"].update(fields)
                self.assert_protection([writer, running, wrong], True)

    def test_projected_process_keeps_explicit_call_ownership(self):
        call, first, second, result = self.command_group()
        for cid in ("a", "other"):
            projected = []
            for event, cmd in ((first, "inspect"), (second, "read")):
                item = dict(event["payload"]["item"], command=["/bin/sh", "-c", cmd], call_id=cid)
                original = self.event("item_completed", thread_id="thread", item=item)
                row = session_native.native_generation._codex_child(1, original, execution_thread="thread")
                self.assertEqual(cid, row["payload"]["item"].get("call_id"))
                self.assertNotIn("command", row["payload"]["item"])
                projected.append(row)
            self.assert_protection([call, *projected, result], cid != "a")

    def test_individual_receipts_require_their_own_native_exit(self):
        for rows in (self.codex("test", "selected"), self.background("test", "selected")):
            end = next(row["payload"]["item"] for row in rows if row["type"] == "event_msg")
            end["call_id"] = "other"
            with self.assertRaises(TaskGraphError):
                select_receipts(rows, ["test"])
            end["call_id"] = "selected"
            self.assertEqual("selected", select_receipts(rows, ["test"])[0].call_id)

    def test_result_after_abort_allows_missing_turn_but_not_a_foreign_turn(self):
        call, end, result = self.codex("inspect", "helper", 1)
        prefix = [call, end, self.event("turn_aborted")]
        for fields in ({}, {"turn_id": "work"}, {"turn_id": "other"}):
            reply = dict(result, payload=dict(result["payload"], **fields))
            with self.subTest(fields=fields):
                self.assert_protection([*prefix, reply], fields.get("turn_id") == "other")
        self.assert_protection([*prefix, result, result], True)

    def test_newer_batch_failure_invalidates_only_its_command_until_a_direct_retry(self):
        good = self.codex("test", "ok")
        independent = self.codex("check", "check")
        for separator in (";", "; ", ";\n", "\n"):
            batch = self.command_group(separator, "test")
            rows = [*good, *independent, *batch]
            events = self.turn("codex", rows)
            self.assertFalse(native_event_settlement("codex", events).resource_risk)
            for command in ("test", "read"):
                with self.subTest(separator=separator, command=command):
                    with self.assertRaises(TaskGraphError):
                        select_receipts(events, [command])
                    with self.assertRaises(TaskGraphError):
                        self.prepare("codex", events, [command])
            self.verified("codex", events, {"check"}, ["check"])
            retried = self.turn("codex", [*rows, *self.codex("test", "retry")])
            self.verified("codex", retried, {"retry"}, ["test"])

    def started(self, end, **changes):
        item = dict(end["payload"]["item"], status="in_progress", exit_code=None)
        return self.event("item_started", item={**item, **changes})

    def test_batch_exit_requires_each_host_event_and_never_approves_a_run(self):
        for separator in (";", "; ", ";\n", "\n", " \t;\r\n  "):
            call, first, second, result = self.command_group(separator)
            a, b = self.started(first), self.started(second)
            for processes in ([first, second], [a, first, b, second], [a, b, second, first], [first, b, second]):
                with self.subTest(separator=separator, events=[p["payload"]["type"] for p in processes]):
                    events = self.turn("codex", [call, *processes, result])
                    self.assertFalse(native_event_settlement("codex", events).resource_risk)
                    for cmd in ("inspect", "read"):
                        with self.assertRaises(TaskGraphError):
                            self.prepare("codex", events, [cmd])

    def test_command_identity_survives_spacing_interleaving_and_late_exit(self):
        call, first, second, result = self.command_group(";", 'echo "));text(await tools.exec_command({"')
        source = call["payload"]["input"]
        call["payload"]["input"] = source.replace("text(await tools.exec_command({", "text ( await tools . exec_command ( {", 1)
        change = self.event("item_started", item=dict(type="FileChange", id="edit"))
        done = self.event("item_completed", item=dict(type="FileChange", id="edit", status="completed"))
        independent = self.codex("test", "approved")
        rows = [call, self.started(first), change, first, *independent, self.started(second), result]
        facts = native_event_settlement("codex", rows)
        self.assertTrue(facts.write_risk and facts.resource_risk)
        self.assertIn("exec-b", facts.unresolved)
        events = self.turn("codex", [*rows, done, second])
        facts = native_event_settlement("codex", events)
        self.assertTrue(facts.changed_files)
        self.assertFalse(facts.write_risk or facts.resource_risk)
        self.verified("codex", events, {"approved"}, ["test"])

    def test_host_identities_distinguish_reordered_exits_from_borrowed_evidence(self):
        call, first, second, result = self.command_group(";")
        for event, output in ((first, b"result a"), (second, b"result b")):
            event["payload"]["item"]["process_output_sha"] = sha256(output).hexdigest()
        self.assertFalse(native_event_settlement("codex", [call, second, first, result]).resource_risk)
        start = self.event("item_started", item=dict(type="CommandExecution", id="exec-a"))
        self.assertFalse(native_event_settlement("codex", [call, start, first, second, result]).resource_risk)
        other, _, reply = self.codex("inspect", "other", 1)
        for rows in ([call, other, first, reply, second, result],
                     [call, other, start, reply, first, second, result],
                     [call, other, start, second, result, first, reply],
                     [call, dict(first, payload=dict(first["payload"], turn_id="old")), second, result]):
            self.assertTrue(native_event_settlement("codex", self.turn("codex", rows)).resource_risk)

    def test_missing_or_inconsistent_process_evidence_keeps_protection(self):
        call, first, second, result = self.command_group()
        def changed(event, **fields):
            other = copy.deepcopy(event)
            other["payload"]["item"].update(fields)
            return other

        for bad in ([first], [second, first], [first, first], [first, second, second],
                    [self.started(first), second], [self.started(first), self.started(first), first, second],
                    [self.started(first, process_id="other"), first, second],
                    [self.started(first, command_sha256="0"*64), first, second],
                    [self.started(first, type="FileChange"), first, second],
                    [changed(first, exit_code=0, status="completed"), second],
                    [changed(first, status="completed"), second], [changed(first, exit_code=True), second],
                    [changed(first, exit_code=None), second], [changed(first, id=""), second],
                    [changed(first, process_id=second["payload"]["item"]["process_id"]), second],
                    [changed(first, command_sha256="0"*64), second],
                    [changed(first, process_output_sha="0"*64), second]):
            with self.subTest(processes=bad):
                events = self.turn("codex", [call, *bad, result], "STOPPED")
                self.assertTrue(native_event_settlement("codex", events).resource_risk)
                with patch.object(session_native.native_generation, "read",
                                  return_value=(["STOPPED xy-current"], events, events)), self.assertRaises(TaskGraphError):
                    session_native.verify_protection(self.root, "codex:owner", self.binding, result="STOPPED")

    def test_missing_or_opaque_command_results_do_not_prove_exit(self):
        call, first, second, result = self.command_group()
        blocks = result["payload"]["output"]
        def output(*parts):
            return self.tool("custom_tool_call_output", "a", output=list(parts))

        for bad in (output(*blocks[:-1]), output(*blocks, blocks[2]), output(blocks[0], blocks[2], blocks[1]),
                    output(dict(blocks[0], text="Script failed"), *blocks[1:]),
                    output(*blocks[:2], dict(blocks[2], text='{"session_id":98}')),
                    output(*blocks[:2], dict(blocks[2], text='{"exit_code":false}')),
                    output(*blocks[:2], dict(blocks[2], text='{"output":"Process exited with code 0"}')),
                    dict(result, payload=dict(result["payload"], call_id="foreign"))):
            with self.subTest(result=bad):
                self.assertTrue(native_event_settlement("codex", [call, first, second, bad]).resource_risk)
        for source in ("await dynamic()", call["payload"]["input"] + ";await dynamic()",
                       call["payload"]["input"].replace('"read"', 'load("read")')):
            opaque = dict(call, payload=dict(call["payload"], input=source))
            self.assertTrue(native_event_settlement("codex", [opaque, first, second, result]).resource_risk)

    def test_context_metadata_cannot_settle_or_impersonate_a_tool_result(self):
        call, first, second, result = self.command_group()
        context = dict(type="function_call_output", id="fco_context", name="create_thread", namespace="codex_app")
        for metadata in (context, dict(context, id="notice", name="other_notice", namespace="other_host")):
            notice = dict(type="response_item", payload=metadata)
            for rows in ([notice, call, first, second, result], [call, first, notice, second, result],
                         [call, first, second, result, notice]):
                self.assertFalse(native_event_settlement("codex", rows).resource_risk)
            self.assertTrue(native_event_settlement("codex", [call, first, second, notice]).resource_risk)
        for orphan in (dict(context, name="exec_command"), dict(context, call_id="missing"),
                       dict(context, output='{"exit_code":0}'), dict(context, namespace="functions")):
            rows = [call, first, second, result, dict(type="response_item", payload=orphan)]
            self.assertTrue(native_event_settlement("codex", rows).resource_risk)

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
