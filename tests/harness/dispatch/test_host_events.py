"""Exercise shared host events using the real task-pool transitions and native-shaped fixtures."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.harness.dispatch import host_events, pool_cli, task_pool
from lib.harness.task_graph import cli, records
from lib.hosts.dispatch_contract import DEFAULT_DISPATCH, ManagedCreationDispatch
from tests.harness.dispatch import test_qa_settlement as qa_fixture
from tests.harness.dispatch import test_writer_qa_handoff as writer_fixture


CAPACITY = writer_fixture.CAPACITY
SLOT_FLAGS = tuple(value for key, number in CAPACITY.items()
                   for value in ("--" + key.replace("_", "-"), str(number)))


def codex_startup_fixture(directory, *, owner, workspace, agent, acknowledgment, role, call_id="call_fixture"):
    thread, turn = str(uuid4()), str(uuid4())
    path = directory / f"rollout-2026-12-05T08-00-00-{thread}.jsonl"
    spawn = {"parent_thread_id": owner, "depth": 1, "agent_path": agent, "agent_role": role}
    header = f"Message Type: NEW_TASK\nTask name: {agent}\nSender: /root\nPayload:\n"
    rows = [
        {"type": "session_meta", "payload": {"id": thread, "cwd": str(workspace), "agent_path": agent,
                                            "source": {"subagent": {"thread_spawn": spawn}}}},
        {"type": "event_msg", "payload": {"type": "task_started", "turn_id": turn}},
        {"type": "response_item", "payload": {"type": "agent_message", "author": "/root", "recipient": agent,
          "content": [{"type": "input_text", "text": header},
                      {"type": "encrypted_content", "encrypted_content": "gAAAAABFixtureCiphertext"}]}},
        {"type": "response_item", "payload": {"type": "message", "role": "assistant", "phase": "final_answer",
                                             "content": [{"type": "output_text", "text": acknowledgment}]}},
        {"type": "event_msg", "payload": {"type": "task_complete", "turn_id": turn,
                                         "last_agent_message": acknowledgment}},
    ]
    directory.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    activity = {"type": "event_msg", "timestamp": "2026-12-04T23:59:59.999Z",
                "payload": {"type": "item_completed", "thread_id": owner,
                            "item": {"type": "SubAgentActivity", "kind": "started", "id": call_id,
                                     "agent_path": agent, "agent_thread_id": thread}}}
    return path, activity


class HostEventsTest(unittest.TestCase):
    def fixture(self, case):
        fixture = case()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        return fixture

    def call(self, fixture, command, *flags, target=None, pm=None, scope=True):
        target = target or fixture.target
        pm = pm or fixture.pm
        args = [*command, "--root", str(fixture.root), "--pm-id", pm,
                "--request-id", target["request_id"]]
        if scope:
            args.extend(["--record", target["record"], "--task-id", target["task_id"]])
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(0, pool_cli.main([*args, *flags]), err.getvalue())
        return json.loads(out.getvalue())

    def unbound(self, *, second=False):
        fixture = self.fixture(writer_fixture.WriterQAHandoffTest)
        (fixture.root / "src/one").touch()
        if second:
            (fixture.root / "src/two").touch()
        source, _ = writer_fixture.writer_graph(fixture.root, second=second)
        fixture.original.write_text(json.dumps(source, ensure_ascii=False, indent=2) + "\n")
        return fixture

    def claim(self, fixture, *, target=None, register=False):
        current = records.digest(records.read_record(Path((target or fixture.target)["record"])))
        return self.call(fixture, ["claim"], "--expect-sha256", current,
                         *SLOT_FLAGS, *(["--register"] if register else []), target=target)

    def creation_flags(self, claimed):
        return ("--claim-sha256", claimed["previous_sha256"])

    def codex_creation(self, fixture, marker, *, role="xy-backend", refusal=None, call_id="call_fixture", terminal=True,
                       segment=None, task_name=None, message="opaque fixture"):
        suffix = f"_{segment}" if segment else ""
        path = fixture.native / f"rollout-2026-12-05T13-00-00-{fixture.owner}{suffix}.jsonl"
        name = task_name if task_name is not None else marker
        outcome = refusal if refusal is not None else json.dumps({"task_name": "/root/" + name})
        args = {"task_name": name, "fork_turns": "none", "message": message}
        if role is not None:
            args["agent_type"] = role
        metadata = {"id": fixture.owner, "cwd": str(fixture.root)}
        if segment:
            metadata.update(source="vscode", session_id=fixture.owner, history_mode="paginated",
                            history_base={"thread_id": str(uuid4()), "end_ordinal_exclusive": 42,
                                          "end_byte_offset": 4096})
        rows = [{"type": "session_meta", "payload": metadata},
                {"type": "response_item", "payload": {"type": "function_call", "namespace": "collaboration",
                 "name": "spawn_agent", "call_id": call_id, "arguments": json.dumps(args)}}]
        if terminal:
            rows.append({"type": "response_item", "payload": {"type": "function_call_output", "call_id": call_id,
                         "output": outcome}})
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        return ("--native-parent-log", str(path), "--native-call-id", call_id)

    def claude_creation(self, fixture, marker, *, role="xy-workflow:xy-backend", refusal=None, source=None):
        home = fixture.root.parent / "claude-projects"
        path = home / "fixture-project" / (fixture.owner + ".jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        call_id, assistant = "call_claude_fixture", str(uuid4())
        common = {"sessionId": fixture.owner, "cwd": str(fixture.root), "isSidechain": False}
        tool = {"type": "tool_use", "name": "Agent", "id": call_id,
                "input": {"description": marker, "subagent_type": role, "prompt": "opaque fixture"}}
        outcome = {"status": "async_launched", "agentId": fixture.agent, "description": marker}
        rows = [{**common, "type": "assistant", "uuid": assistant, "message": {"content": [tool]}},
                {**common, "type": "user", "sourceToolAssistantUUID": source or assistant, "parentUuid": assistant,
                 "message": {"content": [{"type": "tool_result", "tool_use_id": call_id, "is_error": bool(refusal)}]},
                 "toolUseResult": refusal or outcome}]
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        return home, ("--native-parent-log", str(path), "--native-call-id", call_id)

    def result(self, fixture, event, expected, refs=None, *flags, legacy=False):
        evidence = [arg for key, reference in (refs or {}).items()
                    for arg in ("--" + key.replace("_", "-"), reference["path"],
                                "--" + key.replace("_", "-") + "-sha256", reference["sha256"])]
        entry = [{"writer": "writer-to-qa", "qa": "settle-qa-result"}[event]] if legacy else ["host-event", event]
        return self.call(fixture, entry, "--expect-sha256", expected, *evidence, *flags)

    def test_creation_unknown_binding_and_concurrent_replay_preserve_original(self):
        fixture = self.unbound(second=True)
        claimed = self.claim(fixture, register=True)
        self.assertEqual(claimed, self.call(fixture, ["claim-receipt"]))
        flags = self.creation_flags(claimed)
        pending = self.call(fixture, ["host-event", "creation"], *flags)
        self.assertEqual(("waiting", "native_creation_unknown", True), (pending["status"], pending["reason"], pending["active"]))
        self.assertEqual(claimed["claimed_sha256"], fixture.sha)
        cli.publish_task_update(fixture.original, fixture.root, fixture.load(), records.read_record(fixture.original),
                                fixture.sha, {"tasks": {"second": {"append": {"acceptance_evidence": ["unrelated"]}}}})
        repeat = self.call(fixture, ["host-event", "creation"], *flags, "--known-fingerprint", pending["fingerprint"])
        self.assertEqual("unchanged", repeat["status"])
        resume = self.call(fixture, ["resume-view"], scope=False)
        self.assertEqual("creation", next(row["host_event"] for row in resume["in_flight"] if row["task_id"] == "api"))
        marker = pending["dispatch_marker"]
        native_flags = self.codex_creation(fixture, marker, terminal=False)
        early = self.call(fixture, ["host-event", "creation"], *flags, *native_flags)
        self.assertEqual("waiting", early["status"])
        self.assertTrue(early["active"])
        self.codex_creation(fixture, marker)

        def bind():
            return host_events.observe(fixture.root, fixture.pm, fixture.target, "creation",
                                       claim_sha256=claimed["previous_sha256"],
                                       native_parent_log=Path(native_flags[1]), native_call_id=native_flags[3],
                                       agent_id=None, definitely_not_created=False,
                                       capacity=None, policy=DEFAULT_DISPATCH)

        capture = records.publish
        writes = []

        def publish(*args, **kwargs):
            writes.append(1)
            return capture(*args, **kwargs)

        with patch.object(records, "publish", side_effect=publish), ThreadPoolExecutor(max_workers=2) as pool:
            left, right = pool.submit(bind), pool.submit(bind)
            first, duplicate = left.result(), right.result()
        self.assertEqual(1, len(writes))
        self.assertEqual(first, duplicate)
        self.assertEqual(("bound", "/root/" + marker, fixture.sha),
                         (first["status"], first["agent_ref"]["agent_id"], first["sha256"]))
        same = self.call(fixture, ["host-event", "creation"], *flags, "--known-fingerprint", first["fingerprint"])
        self.assertEqual("unchanged", same["status"])
        conflict = self.call(fixture, ["host-event", "creation"], *flags, *native_flags, "--agent-id", "/root/conflict")
        self.assertEqual("blocked", conflict["status"])
        self.assertEqual(fixture.sha, first["sha256"])

    def test_codex_resumed_parent_rollout_requires_its_own_metadata_and_unique_current_call(self):
        fixture = self.unbound()
        claimed = self.claim(fixture, register=True)
        flags = self.creation_flags(claimed)
        waiting = self.call(fixture, ["host-event", "creation"], *flags)
        marker = waiting["dispatch_marker"]
        segment = str(uuid4())
        native_flags = self.codex_creation(fixture, marker, segment=segment)
        path = Path(native_flags[1])
        before, body = fixture.sha, path.read_bytes()
        meta, call, result = body.splitlines(keepends=True)

        def observe(source=path):
            return self.call(fixture, ["host-event", "creation"], *flags,
                             "--native-parent-log", str(source), *native_flags[2:])

        foreign = path.with_name(path.name.replace(fixture.owner, str(uuid4()), 1))
        foreign.write_bytes(body)
        self.assertIn("original PM's dated", observe(foreign)["reason"])
        malformed = path.with_name(path.name.replace(segment, "bad-segment", 1))
        malformed.write_bytes(body)
        self.assertIn("original PM's dated", observe(malformed)["reason"])
        for field, value in (("id", segment), ("id", str(uuid4())), ("cwd", str(fixture.root.parent))):
            with self.subTest(field=field, value=value):
                row = json.loads(meta)
                row["payload"][field] = value
                path.write_bytes(json.dumps(row).encode() + b"\n" + call + result)
                denied = observe()
                self.assertEqual("blocked", denied["status"])
                self.assertIn("original PM and project", denied["reason"])
        for extra in (call, result):
            with self.subTest(extra=json.loads(extra)["payload"]["type"]):
                path.write_bytes(body + extra)
                denied = observe()
                self.assertEqual("blocked", denied["status"])
                self.assertIn("ambiguous", denied["reason"])
        path.write_bytes(body[:-1])
        partial = observe()
        self.assertEqual("waiting", partial["status"])
        self.assertIn("matching native creation call and result", partial["reason"])
        self.assertEqual(before, fixture.sha)
        path.write_bytes(body)
        bound = observe()
        self.assertEqual(("bound", "/root/" + marker), (bound["status"], bound["agent_ref"]["agent_id"]))
        self.assertEqual({"path": str(path), "call_id": native_flags[3], "call_sha256": records.digest(call),
                          "result_sha256": records.digest(result)}, bound["native_creation_evidence"])
        self.assertEqual(body, path.read_bytes())

    def test_released_attempt_replays_and_old_attempt_cannot_bind_after_new_claim(self):
        fixture = self.unbound()
        claimed = self.claim(fixture, register=True)
        flags = self.creation_flags(claimed)
        waiting = self.call(fixture, ["host-event", "creation"], *flags)
        marker = waiting["dispatch_marker"]
        save = task_pool._save

        def lose_release_response(path, body):
            if path.name.startswith("host-creation-release-"):
                raise OSError("interrupted after release CAS")
            return save(path, body)

        release = ("--definitely-not-created", *SLOT_FLAGS)
        bare = self.call(fixture, ["host-event", "creation"], *flags, *release)
        self.assertEqual(waiting, bare)
        transient = self.codex_creation(fixture, marker, refusal="native transport disconnected")
        self.assertEqual("waiting", self.call(fixture, ["host-event", "creation"], *flags, *transient, *release)["status"])
        role = "xy-unavailable-probe"
        refused = self.codex_creation(fixture, marker, role=role, refusal=f"unknown agent_type '{role}'")
        with patch.object(task_pool, "_save", side_effect=lose_release_response):
            done = self.call(fixture, ["host-event", "creation"], *flags, *refused, *release)
        self.assertEqual("released", done["status"], done)
        self.assertEqual(done, self.call(fixture, ["host-event", "creation"], *flags, *refused, *release))
        positive = self.codex_creation(fixture, marker)
        late = self.call(fixture, ["host-event", "creation"], *flags, *positive)
        self.assertEqual("native_creation_conflicts_with_release", late["reason"])
        next_claim = self.claim(fixture)
        self.assertEqual(claimed["prior_state"], next_claim["prior_state"])
        self.assertEqual(done["sha256"], next_claim["previous_sha256"])
        self.assertNotEqual(claimed["previous_sha256"], next_claim["previous_sha256"])
        stale = self.call(fixture, ["host-event", "creation"], *flags, *positive)
        self.assertEqual("blocked", stale["status"])
        stale_release = self.call(fixture, ["host-event", "creation"], *flags, *refused, *release)
        self.assertEqual("blocked", stale_release["status"])
        self.assertEqual(next_claim["claimed_sha256"], fixture.sha)
        new_flags = self.creation_flags(next_claim)
        mismatched = self.call(fixture, ["host-event", "creation"], *new_flags, *positive)
        self.assertEqual("blocked", mismatched["status"])
        new_marker = self.call(fixture, ["host-event", "creation"], *new_flags)["dispatch_marker"]
        new_result = self.call(fixture, ["host-event", "creation"], *new_flags, *self.codex_creation(fixture, new_marker))
        self.assertEqual("bound", new_result["status"])
        refused_new = self.codex_creation(fixture, new_marker, role=role, refusal=f"unknown agent_type '{role}'")
        current_conflict = self.call(fixture, ["host-event", "creation"], *new_flags, *refused_new, *release)
        self.assertEqual("native_creation_conflicts_with_binding", current_conflict["reason"])

    def test_original_codex_call_cannot_be_borrowed_by_an_unbound_sibling(self):
        fixture = self.unbound()
        first = self.claim(fixture, register=True)
        first_flags = self.creation_flags(first)
        (fixture.root / "src/other").touch()
        peer, _ = writer_fixture.writer_graph(fixture.root, light=True)
        task = peer["task"]
        task.update(id="other", request_id="request-other", owned_paths=["src/other"], semantic_locks=[])
        for document in task["controlled_document_access"]["documents"]:
            document["applies_to"] = task["owned_paths"]
        peer_path = fixture.root / "peer.json"
        peer_path.write_text(json.dumps(peer))
        other = {"record": str(peer_path), "request_id": task["request_id"], "task_id": task["id"]}
        second = self.claim(fixture, target=other, register=True)
        launch = self.call(fixture, ["host-event", "creation"], *first_flags)
        name = launch["fallback_task_name"]
        native_flags = self.codex_creation(fixture, launch["dispatch_marker"], task_name=name,
                                           message="gAAAAABFixtureCiphertext")
        bare = self.call(fixture, ["host-event", "creation"], *self.creation_flags(second),
                         "--agent-id", "/root/" + name, target=other)
        self.assertEqual(("waiting", True), (bare["status"], bare["active"]))
        wrong_task = self.call(fixture, ["host-event", "creation"], *self.creation_flags(second), *native_flags, target=other)
        self.assertEqual("blocked", wrong_task["status"], wrong_task)
        self.assertIn("claim marker", wrong_task["reason"])
        self.assertEqual(second["claimed_sha256"], records.digest(peer_path.read_bytes()))
        path = Path(native_flags[1])
        original = path.read_text()
        path.write_text(original.replace(fixture.owner, str(uuid4()), 1))
        wrong_parent = self.call(fixture, ["host-event", "creation"], *first_flags, *native_flags)
        self.assertIn("original PM and project", wrong_parent["reason"])
        path.write_text(original)
        actual = self.call(fixture, ["host-event", "creation"], *first_flags, *native_flags)
        self.assertEqual(("bound", "/root/" + name), (actual["status"], actual["agent_ref"]["agent_id"]))

    def test_codex_fallback_checks_the_full_marker_with_an_opaque_message(self):
        fixture = self.unbound()
        flags = self.creation_flags(self.claim(fixture, register=True))
        launch = self.call(fixture, ["host-event", "creation"], *flags)
        marker = launch["dispatch_marker"]
        name = launch["fallback_task_name"]
        slug = fixture.writer()["agent_alias"].replace("-", "_")
        self.assertEqual(f"{slug}_{marker}", name)
        native_flags = self.codex_creation(fixture, marker, task_name=name, message="gAAAAABFixtureCiphertext",
                                           segment=str(uuid4()))
        path = Path(native_flags[1])
        before = fixture.sha
        meta, call, result = path.read_text().splitlines(keepends=True)

        def observe():
            return self.call(fixture, ["host-event", "creation"], *flags, *native_flags)

        for edits, reason in (
            ({"task_name": f"{slug}_xyh_wrong", "message": marker}, "claim marker"),
            ({"task_name": name[:-1]}, "claim marker"),
            ({"task_name": name + "_other"}, "claim marker"),
            ({"task_name": f"unissued_{marker}"}, "dispatch name"),
            ({"fork_turns": "all"}, "fresh role"),
        ):
            with self.subTest(edits=edits):
                row = json.loads(call)
                args = json.loads(row["payload"]["arguments"])
                row["payload"]["arguments"] = json.dumps({**args, **edits})
                path.write_text(meta + json.dumps(row) + "\n" + result)
                blocked = observe()
                self.assertEqual("blocked", blocked["status"])
                self.assertIn(reason, blocked["reason"])
                self.assertEqual(before, fixture.sha)

        changed = json.loads(result)
        changed["payload"]["output"] = json.dumps({"task_name": "/root/" + marker})
        path.write_text(meta + call + json.dumps(changed) + "\n")
        self.assertEqual("waiting", observe()["status"])
        self.assertEqual(before, fixture.sha)

        duplicate = json.loads(call)
        duplicate["payload"]["call_id"] = "call_duplicate"
        legacy_args = {**json.loads(duplicate["payload"]["arguments"]), "task_name": marker}
        duplicate["payload"]["arguments"] = json.dumps(legacy_args)
        path.write_text(meta + call + result + json.dumps(duplicate) + "\n")
        self.assertIn("more than one Codex creation call", observe()["reason"])
        self.assertEqual(before, fixture.sha)

        path.write_text(meta + call + result)
        bound = observe()
        self.assertEqual(("bound", "/root/" + name), (bound["status"], bound["agent_ref"]["agent_id"]))
        self.assertEqual(bound, observe())

    def test_codex_short_name_requires_the_exact_start_activity_and_original_first_turn(self):
        fixture = self.unbound()
        flags = self.creation_flags(self.claim(fixture, register=True))
        launch = self.call(fixture, ["host-event", "creation"], *flags)
        marker = launch["dispatch_marker"]
        name = launch["native_arguments"]["task_name"]
        acknowledgment = launch["startup_acknowledgment"]
        self.assertEqual(fixture.writer()["agent_alias"].replace("-", "_"), name)
        self.assertEqual(f"## Native startup\nCodex startup claim: {marker}", acknowledgment)
        before = fixture.sha
        segment = str(uuid4())
        refused = self.codex_creation(fixture, marker, task_name=name, segment=segment,
                                      refusal="unknown agent_type 'xy-backend'")
        uncertain = self.call(fixture, ["host-event", "creation"], *flags, *refused,
                              "--definitely-not-created", *SLOT_FLAGS)
        self.assertEqual("waiting", uncertain["status"])
        self.assertIn("cannot establish noncreation", uncertain["reason"])
        self.assertEqual(before, fixture.sha)

        native_flags = self.codex_creation(fixture, marker, task_name=name, segment=segment,
                                           message="gAAAAABFixtureCiphertext")
        parent = Path(native_flags[1])
        meta, call, result = parent.read_text().splitlines(keepends=True)
        agent = "/root/" + name
        child, activity = codex_startup_fixture(fixture.native, owner=fixture.owner, workspace=fixture.root,
                                                agent=agent, acknowledgment=acknowledgment, role="xy-backend")
        child_body = child.read_text()
        activity_line = json.dumps(activity) + "\n"

        def observe(status, reason):
            outcome = self.call(fixture, ["host-event", "creation"], *flags, *native_flags)
            self.assertEqual(status, outcome["status"], outcome)
            self.assertIn(reason, outcome["reason"])
            self.assertEqual(before, fixture.sha)

        observe("waiting", "exact spawn call")
        parent.write_text(meta + call * 2)
        observe("blocked", "ambiguous")
        parent.write_text(meta + call + result + activity_line)
        observe("blocked", "out of order")
        parent.write_text(meta + call + activity_line * 2 + result)
        observe("blocked", "ambiguous")
        wrong_activity = json.loads(activity_line)
        wrong_activity["payload"]["item"]["id"] = "call_other"
        parent.write_text(meta + call + json.dumps(wrong_activity) + "\n" + result)
        observe("waiting", "exact spawn call")
        wrong_activity["payload"]["item"].update(id=native_flags[3], agent_path="/root/other")
        parent.write_text(meta + call + json.dumps(wrong_activity) + "\n" + result)
        observe("blocked", "returned child")
        parent.write_text(meta + call + activity_line + result)

        child.rename(child.with_name(child.stem + f"_{uuid4()}.jsonl"))
        observe("waiting", "original unsegmented")
        child.write_text(child_body)
        duplicate = child.with_name(child.name.replace("T08-00-00", "T08-00-01"))
        duplicate.write_text(child_body)
        observe("blocked", "more than one original child rollout")
        duplicate.unlink()

        meta, start, delivery, final, complete = child_body.splitlines(keepends=True)
        child.write_text(meta + start + delivery + final)
        observe("waiting", "first completed startup")
        for label, body, reason in (
            ("wrong root", meta.replace(str(fixture.root), str(fixture.root.parent)) + start + delivery + final + complete,
             "direct child and project"),
            ("wrong role", meta.replace('"xy-backend"', '"xy-web"') + start + delivery + final + complete,
             "different native role"),
            ("other sender", meta + start + delivery.replace('"/root"', '"/root/other"') + final + complete,
             "startup delivery"),
            ("extra delivery", meta + start + delivery * 2 + final + complete, "ambiguous"),
            ("tool call", meta + start + delivery
             + '{"type":"response_item","payload":{"type":"function_call"}}\n' + final + complete, "used a tool"),
            ("stale claim", meta + start + delivery + final.replace(marker, "xyh_old") + complete, "current claim"),
            ("other turn", meta + start + delivery + final
             + complete.replace(json.loads(complete)["payload"]["turn_id"], str(uuid4())), "first turn"),
            ("later turn", child_body + start, "ambiguous"),
            ("aborted", meta + start + delivery + '{"type":"event_msg","payload":{"type":"turn_aborted"}}\n',
             "turn was aborted"),
        ):
            with self.subTest(case=label):
                child.write_text(body)
                observe("blocked", reason)

        child.write_text(child_body)
        bound = self.call(fixture, ["host-event", "creation"], *flags, *native_flags)
        self.assertEqual(("bound", agent), (bound["status"], bound["agent_ref"]["agent_id"]))
        startup = bound["native_creation_evidence"]["startup"]
        self.assertEqual(str(child), startup["source"])
        self.assertEqual(activity["payload"]["item"]["agent_thread_id"], startup["thread_id"])
        self.assertEqual(records.digest(activity_line.encode()), startup["activity_sha256"])
        self.assertEqual(bound, self.call(fixture, ["host-event", "creation"], *flags, *native_flags))

    def test_marked_claim_requires_proof_for_binding_and_release_with_legacy_receipt_shape(self):
        fixture = self.unbound()

        task_pool.register(fixture.root, fixture.pm, str(fixture.original), fixture.sha, None)
        claim = task_pool.operate(fixture.root, fixture.pm, "claim", CAPACITY, target=fixture.target,
                                  expected=fixture.sha, policy=ManagedCreationDispatch("codex"))
        self.assertEqual("codex", fixture.writer()["native_creation_host"])
        self.assertEqual({"schema_version", "status", "target", "prior_state", "previous_sha256", "claimed_sha256"},
                         set(claim))
        before = fixture.sha
        with self.assertRaisesRegex(ValueError, "via host-event creation"):
            task_pool.bind(fixture.root, fixture.pm, claim, {"host": "codex", "agent_id": fixture.agent})
        with self.assertRaisesRegex(ValueError, "via host-event creation"):
            task_pool.operate(fixture.root, fixture.pm, "release", CAPACITY, receipt=claim, outcome="definitely_not_created")
        retained = task_pool.operate(fixture.root, fixture.pm, "release", CAPACITY, receipt=claim, outcome="unknown")
        self.assertEqual(("retained", before), (retained["status"], fixture.sha))
        flags = self.creation_flags(claim)
        marker = self.call(fixture, ["host-event", "creation"], *flags)["dispatch_marker"]
        native_flags = self.codex_creation(fixture, marker)
        bound = self.call(fixture, ["host-event", "creation"], *flags, *native_flags)
        self.assertEqual(("bound", "/root/" + marker), (bound["status"], bound["agent_ref"]["agent_id"]))

    def test_packaged_recover_keeps_unproven_legacy_claim_occupied(self):
        def invoke(fixture, command, *flags, code=0):
            out, err = StringIO(), StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                actual = pool_cli.main([command, "--root", str(fixture.root), "--pm-id", fixture.pm, *map(str, flags)])
            self.assertEqual(code, actual, err.getvalue() or out.getvalue())
            return json.loads((err if code else out).getvalue())

        for host in ("codex", "claude"):
            with self.subTest(host=host):
                fixture = self.unbound()
                fixture.pm = host + ":" + fixture.owner
                source = fixture.load()
                source["tasks"][0].update(state="RUNNING", claim_basis_sha256="a" * 64, claim_prior_state="DECLARED")
                fixture.original.write_text(json.dumps(source))
                before = fixture.sha
                task_pool.register(fixture.root, fixture.pm, str(fixture.original), before, None)
                receipt = fixture.write("unproven-claim.json", {"schema_version": 1, "status": "claimed",
                    "target": fixture.target, "previous_sha256": "a" * 64, "claimed_sha256": before, "prior_state": "DECLARED"})
                with task_pool._index(fixture.root, fixture.pm, create=False) as (index, _):
                    index_before = index.read_bytes()
                with patch.object(pool_cli, "packaged_host", return_value=host):
                    for _ in range(2):
                        rejected = invoke(fixture, "recover", "--receipt", receipt["path"], code=2)
                        self.assertIn("already retained in the original PM pool", rejected["error"])
                    flags = ("--record", fixture.original, "--request-id", fixture.request, "--task-id", "api")
                    self.assertIn("no recoverable original receipt", invoke(fixture, "claim-receipt", *flags, code=2)["error"])
                    self.assertIn("original claim receipt stored", invoke(fixture, "bind", "--receipt", receipt["path"],
                                  "--host", host, "--agent-id", fixture.agent, code=2)["error"])
                    self.assertIn("original claim receipt stored", invoke(fixture, "release", "--receipt", receipt["path"],
                                  "--outcome", "definitely_not_created", *SLOT_FLAGS, code=2)["error"])
                    row, = invoke(fixture, "view", "--record", fixture.original, "--query", "api")["tasks"]
                self.assertEqual(("RUNNING", True, before, index_before),
                                 (row["state"], row["active"], fixture.sha, index.read_bytes()))

                legacy = self.unbound()
                legacy.pm = host + ":" + legacy.owner
                claim = self.claim(legacy, register=True)
                saved = legacy.write("retained-claim.json", claim)
                self.assertNotIn("native_creation_host", legacy.writer())
                with patch.object(pool_cli, "packaged_host", return_value=host):
                    recovered = invoke(legacy, "recover", "--receipt", saved["path"])
                    self.assertEqual("recovered", recovered["status"])
                    self.assertEqual(claim, self.call(legacy, ["claim-receipt"]))
                    bound = invoke(legacy, "bind", "--receipt", saved["path"], "--host", host, "--agent-id", legacy.agent)
                self.assertEqual("bound", bound["status"])

    def test_codex_default_creation_needs_the_original_canonical_worker_source(self):
        missing = self.unbound()
        claim = self.creation_flags(self.claim(missing, register=True))
        marker = self.call(missing, ["host-event", "creation"], *claim)["dispatch_marker"]
        start = missing.sha
        wrong_named = self.codex_creation(missing, marker, role="xy-web")
        mismatch = self.call(missing, ["host-event", "creation"], *claim, *wrong_named)
        self.assertIn("different role", mismatch["reason"])
        generic = self.codex_creation(missing, marker, role=None)
        blocked = self.call(missing, ["host-event", "creation"], *claim, *generic)
        self.assertIn("original verified Codex role source", blocked["reason"])
        self.assertEqual(start, missing.sha)

        for selector in ("default", None):
            with self.subTest(selector=selector):
                fixture = self.unbound()
                source = {"root": str(fixture.root.parent), "version": "fixture", "manifest_sha256": "1" * 64}
                with patch.object(task_pool, "_codex_worker_source", return_value=source):
                    flags = self.creation_flags(self.claim(fixture, register=True))
                    marker = self.call(fixture, ["host-event", "creation"], *flags)["dispatch_marker"]
                    generic = self.codex_creation(fixture, marker, role=selector)
                    different = {**source, "manifest_sha256": "2" * 64}
                    before = fixture.sha
                    with patch.object(task_pool, "_codex_worker_source", return_value=different):
                        corrupted = self.call(fixture, ["host-event", "creation"], *flags, *generic)
                    self.assertIn("original verified Codex role source", corrupted["reason"])
                    self.assertEqual(before, fixture.sha)
                    bound = self.call(fixture, ["host-event", "creation"], *flags, *generic)
                self.assertEqual(("bound", "default", "xy-backend"),
                                 (bound["status"], bound["native_creation_evidence"]["selector"], fixture.writer()["role"]))

    def test_claude_native_parent_and_role_gate_binding_and_verified_refusal(self):
        fixture = self.unbound()
        fixture.host, fixture.pm, fixture.agent = "claude", "claude:" + fixture.owner, "fixture-child"
        flags = self.creation_flags(self.claim(fixture, register=True))
        before = fixture.sha
        marker = self.call(fixture, ["host-event", "creation"], *flags)["dispatch_marker"]
        home, wrong_link = self.claude_creation(fixture, marker, source=str(uuid4()))
        with patch.object(host_events, "_claude_projects", return_value=home):
            result = self.call(fixture, ["host-event", "creation"], *flags, *wrong_link)
            self.assertEqual("blocked", result["status"])
            _, wrong_role = self.claude_creation(fixture, marker, role="xy-workflow:xy-web")
            result = self.call(fixture, ["host-event", "creation"], *flags, *wrong_role)
            self.assertIn("different role", result["reason"])
            actual = Path(wrong_role[1])
            copy = fixture.root / actual.name
            copy.write_bytes(actual.read_bytes())
            mismatched = self.call(fixture, ["host-event", "creation"], *flags,
                                   "--native-parent-log", str(copy), *wrong_role[2:])
            self.assertEqual("blocked", mismatched["status"])
            self.assertEqual(before, fixture.sha)
            _, positive = self.claude_creation(fixture, marker)
            result = self.call(fixture, ["host-event", "creation"], *flags, *positive)
            self.assertEqual(("bound", fixture.agent), (result["status"], result["agent_ref"]["agent_id"]))

        rejected = self.unbound()
        rejected.host, rejected.pm = "claude", "claude:" + rejected.owner
        flags = self.creation_flags(self.claim(rejected, register=True))
        marker = self.call(rejected, ["host-event", "creation"], *flags)["dispatch_marker"]
        role = "xy-unavailable-probe"
        reason = f"Error: Agent type '{role}' not found. Available agents: xy-workflow:xy-backend"
        home, evidence = self.claude_creation(rejected, marker, role=role, refusal=reason)
        with patch.object(host_events, "_claude_projects", return_value=home):
            valid = self.call(rejected, ["host-event", "creation"], *flags, *evidence)
            self.assertEqual(("waiting", "release_original_claim"), (valid["status"], valid["next_action"]))
            done = self.call(rejected, ["host-event", "creation"], *flags, *evidence, "--definitely-not-created", *SLOT_FLAGS)
            self.assertEqual(("released", False), (done["status"], done["active"]))

    def claude_conflict(self, fixture, first, second):
        basic = {"cwd": str(fixture.root), "session_id": fixture.owner}
        launch = {**basic, "hook_event_name": "PostToolUse", "tool_name": "Agent", "tool_use_id": "matched-launch",
                  "tool_response": {"agentId": fixture.agent, "status": "async_launched"}}
        task_pool.observe_claude(launch, project_dir=str(fixture.root))
        parent = fixture.root / (fixture.owner + ".jsonl")
        child = parent.parent / fixture.owner / "subagents" / f"agent-{fixture.agent}.jsonl"
        stop = {**basic, "hook_event_name": "SubagentStop", "agent_id": fixture.agent,
                "transcript_path": str(parent), "agent_transcript_path": str(child)}
        for message in (first, second):
            task_pool.observe_claude({**stop, "last_assistant_message": message}, project_dir=str(fixture.root))

    def test_claude_writer_conflict_blocks_shared_and_existing_readiness(self):
        fixture = self.fixture(writer_fixture.WriterQAHandoffTest)
        fixture.start_claude()
        receipt = json.loads(Path(fixture.verification["path"]).read_bytes())
        receipt["checks"][0]["output"] = fixture.write("other-success.log", b"first native result\n")
        other = fixture.write("other-verification.json", receipt)
        marker = "## Build-verify\nWriter verification SHA-256: "
        self.claude_conflict(fixture, marker + other["sha256"], marker + fixture.verification["sha256"])
        before = fixture.sha
        refs = {"verification": fixture.verification}
        for legacy in (False, True):
            status = self.result(fixture, "writer", before, refs, legacy=legacy)
            self.assertIn("conflicting native completion", status["writer"]["reason"])
            self.assertEqual(("RUNNING", True, before), (status["writer"]["state"], status["writer"]["active"], fixture.sha))
            self.assertNotIn("qa", status)

    def test_claude_review_conflict_blocks_shared_and_existing_settlement(self):
        fixture = self.fixture(qa_fixture.QASettlementTest)
        fixture.start(claude=True)
        failed, passed = fixture.proof("first", fail=True), fixture.proof("second")
        self.claude_conflict(fixture, fixture.text(failed, verdict="FAIL"), fixture.text(passed))
        before = fixture.sha
        for legacy in (False, True):
            status = self.result(fixture, "qa", before, passed, legacy=legacy)
            self.assertEqual(("blocked", "RUNNING", True, before),
                             (status["status"], status["state"], status["active"], fixture.sha))
            self.assertIn("conflicting native completion", status["reason"])

    def test_codex_writer_early_result_and_replay_follow_current_capacity(self):
        fixture = self.fixture(writer_fixture.WriterQAHandoffTest)
        fixture.start()
        before = fixture.sha
        refs = {key: getattr(fixture, key) for key in ("verification", "scope", "standards")}
        path = fixture.rollout(completed=False)
        early = self.result(fixture, "writer", before, refs, "--codex-rollout", str(path))
        self.assertEqual(("waiting", before), (early["status"], fixture.sha), early)
        same = self.result(fixture, "writer", before, refs, "--codex-rollout", str(path),
                           "--known-fingerprint", early["fingerprint"])
        self.assertEqual("unchanged", same["status"])
        fixture.rollout()
        ready = self.result(fixture, "writer", before, refs, "--codex-rollout", str(path))
        self.assertEqual(("ready", "BUILD_VERIFIED", "await_claim_conditions"),
                         (ready["status"], ready["writer"]["state"], ready["next_action"]), ready)
        recovered = self.result(fixture, "writer", before, refs, "--known-fingerprint", ready["fingerprint"])
        self.assertEqual("unchanged", recovered["status"], recovered)
        current = fixture.sha
        claimable = self.result(fixture, "writer", before, refs, *SLOT_FLAGS, "--known-fingerprint", ready["fingerprint"])
        self.assertEqual(("ready", "claim_reviewer", current),
                         (claimable["status"], claimable["next_action"], fixture.sha), claimable)

    def test_verified_writer_failure_preserves_capacity_and_cannot_be_advanced(self):
        fixture = self.fixture(writer_fixture.WriterQAHandoffTest)
        fixture.start()
        current = fixture.sha
        evidence = json.loads(Path(fixture.verification["path"]).read_bytes())
        evidence["checks"][0]["exit_code"] = 7
        failed_ref = fixture.write("failed-verification.json", evidence)
        refs = {"verification": failed_ref}
        path = fixture.rollout(verification=failed_ref, completed=False)
        early = self.result(fixture, "writer", current, refs, "--codex-rollout", str(path))
        self.assertEqual("waiting", early["status"])
        fixture.rollout(verification=failed_ref)
        failure = self.result(fixture, "writer", current, refs, "--codex-rollout", str(path))
        self.assertEqual(("failed", "review_writer_failure", 7, current),
                         (failure["status"], failure["next_action"], failure["writer"]["failures"][0]["exit_code"],
                          fixture.sha), failure)
        replay = self.result(fixture, "writer", current, None, "--known-fingerprint", failure["fingerprint"])
        self.assertEqual("unchanged", replay["status"])
        self.assertTrue(failure["writer"]["active"])
        rollout = path.read_text()
        path.write_text(rollout.replace(failed_ref["sha256"], fixture.verification["sha256"]))
        conflict = self.result(fixture, "writer", current, {"verification": fixture.verification},
                               "--codex-rollout", str(path))
        self.assertEqual("blocked", conflict["status"], conflict)
        self.assertIn("conflicts with its recorded verification failure", conflict["reason"])
        self.assertEqual(current, fixture.sha)

    def test_codex_qa_labels_conflict_and_recovers_pass_from_original(self):
        fixture = self.fixture(qa_fixture.QASettlementTest)
        fixture.start()
        current = fixture.sha
        proof = fixture.proof("pass")
        rollout = fixture.rollout(fixture.text(proof), terminal=False)
        waiting = self.result(fixture, "qa", current, proof, "--codex-rollout", str(rollout))
        self.assertEqual("waiting", waiting["status"])
        fixture.rollout(fixture.text(proof))
        passed = self.result(fixture, "qa", current, proof, "--codex-rollout", str(rollout))
        self.assertEqual(("settled", "PASS", "prepare_batch_report"),
                         (passed["status"], passed["verdict"], passed["next_action"]), passed)
        sha = fixture.sha
        replay = self.result(fixture, "qa", current, None, "--known-fingerprint", passed["fingerprint"])
        self.assertEqual("unchanged", replay["status"], replay)
        fixture.rollout(fixture.text(proof, verdict="FAIL"))
        conflict = self.result(fixture, "qa", current, None, "--codex-rollout", str(rollout))
        self.assertEqual("blocked", conflict["status"])
        self.assertEqual(sha, fixture.sha)

    def test_codex_qa_settles_from_a_resumed_child_rollout(self):
        fixture = self.fixture(qa_fixture.QASettlementTest)
        fixture.start()
        current = fixture.sha
        proof = fixture.proof("pass")
        standard = fixture.rollout(fixture.text(proof))
        resumed = standard.with_name(f"{standard.stem}_{uuid4()}.jsonl")
        metadata, events = standard.read_bytes().split(b"\n", 1)
        row = json.loads(metadata)
        row["payload"].update(session_id=fixture.thread, history_mode="paginated",
                              history_base={"thread_id": fixture.thread, "end_ordinal_exclusive": 42,
                                            "end_byte_offset": 4096})
        resumed.write_bytes(json.dumps(row).encode() + b"\n" + events)
        passed = self.result(fixture, "qa", current, proof, "--codex-rollout", str(resumed))
        self.assertEqual(("settled", "PASS"), (passed["status"], passed["verdict"]), passed)

    def test_claude_foreground_and_stop_share_the_same_current_fail(self):
        fixture = self.fixture(qa_fixture.QASettlementTest)
        fixture.start(claude=True, light=True)
        current = fixture.sha
        proof = fixture.proof("fail", fail=True)
        marker = fixture.text(proof, verdict="FAIL")
        basic = {"cwd": str(fixture.root), "session_id": fixture.owner}
        parent = fixture.root / (fixture.owner + ".jsonl")
        child = parent.parent / fixture.owner / "subagents" / f"agent-{fixture.agent}.jsonl"
        stop = {**basic, "hook_event_name": "SubagentStop", "agent_id": fixture.agent,
                "transcript_path": str(parent), "agent_transcript_path": str(child), "last_assistant_message": marker}
        task_pool.observe_claude(stop, project_dir=str(fixture.root))
        early = self.result(fixture, "qa", current, proof)
        self.assertEqual("waiting", early["status"], early)
        event = {**basic, "hook_event_name": "PostToolUse", "tool_name": "Agent", "tool_use_id": "one-agent-call",
                 "tool_response": {"agentId": fixture.agent, "status": "completed", "content": marker}}
        task_pool.observe_claude(event, project_dir=str(fixture.root))
        failure = self.result(fixture, "qa", current, proof)
        self.assertEqual(("settled", "FAIL", "FAILED"), (failure["status"], failure["verdict"], failure["state"]), failure)
        sha = fixture.sha
        task_pool.observe_claude(stop, project_dir=str(fixture.root))
        same = self.result(fixture, "qa", current, None, "--known-fingerprint", failure["fingerprint"])
        self.assertEqual("unchanged", same["status"], same)
        self.assertEqual(sha, fixture.sha)

    def test_unreadable_writer_evidence_leaves_unrelated_admission_available(self):
        fixture = self.fixture(writer_fixture.WriterQAHandoffTest)
        fixture.start(second=True)
        path = fixture.rollout()
        Path(fixture.verification["path"]).write_bytes(b"damaged")
        original = fixture.sha
        blocked = self.result(fixture, "writer", original, {"verification": fixture.verification},
                              "--codex-rollout", str(path))
        self.assertEqual(("blocked", True, original), (blocked["status"], blocked["writer"]["active"], fixture.sha))
        other = self.claim(fixture, target={**fixture.target, "task_id": "second"})
        same = self.result(fixture, "writer", fixture.sha, {"verification": fixture.verification},
                           "--codex-rollout", str(path), "--known-fingerprint", blocked["fingerprint"])
        self.assertEqual("unchanged", same["status"])
        self.assertEqual(other["claimed_sha256"], fixture.sha)
        resume = self.call(fixture, ["resume-view"], scope=False)
        self.assertEqual("writer", next(row["host_event"] for row in resume["in_flight"] if row["task_id"] == "api"))
        foreign = self.call(fixture, ["host-event", "creation"], *self.creation_flags(other),
                            target={**fixture.target, "task_id": "second"}, pm="codex:" + str(uuid4()))
        self.assertEqual("blocked", foreign["status"])


if __name__ == "__main__":
    unittest.main()
