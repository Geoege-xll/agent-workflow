"""Exercise shared host events using the real task-pool transitions and native-shaped fixtures."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import hashlib
import json
import os
from pathlib import Path
import shlex
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.harness.dispatch import host_events, native_evidence, pool_cli, task_delivery, task_pool
from lib.harness.task_graph import cli, records, task_intent
from lib.hosts.dispatch_contract import DEFAULT_DISPATCH, ManagedCreationDispatch
from tests.harness.dispatch import test_qa_settlement as qa_fixture
from tests.harness.dispatch import test_writer_qa_handoff as writer_fixture


CAPACITY = writer_fixture.CAPACITY
SLOT_FLAGS = tuple(value for key, number in CAPACITY.items()
                   for value in ("--" + key.replace("_", "-"), str(number)))


def image_output(size=6_353_461):
    image = {"type": "input_image", "image_url": "data:image/png;base64,"}
    row = {"type": "response_item", "payload": {"type": "custom_tool_call_output",
           "output": [image, image.copy()], "call_id": "call_images"}}
    remaining = size - len(json.dumps(row)) - 1
    for item in row["payload"]["output"]:
        item["image_url"] += "A" * (remaining // 2)
    return (json.dumps(row) + " " * (remaining % 2) + "\n").encode()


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
    def test_only_recovery_followups_classify_direct_peer_notifications(self):
        path = "/root/worker"
        def delivery(sender="/root/peer", kind="MESSAGE"):
            header = f"Message Type: {kind}\nTask name: {path}\nSender: {sender}\nPayload:\n"
            return {"author": sender, "recipient": path, "content": [
                {"type": "input_text", "text": header},
                {"type": "encrypted_content", "encrypted_content": "fixture"}]}

        for flags in ({}, {"followup": True}, {"allow_peer": True}):
            with self.assertRaises(ValueError):
                host_events._codex_delivery(delivery(), path, **flags)
        flags = {"followup": True, "allow_peer": True}
        self.assertEqual("peer", host_events._codex_delivery(delivery(), path, **flags))
        for invalid in (delivery(path), delivery("/root/peer/child"), delivery(kind="NEW_TASK"),
                        dict(delivery(), recipient="/root/other"), dict(delivery(), author="/root/other")):
            with self.assertRaises(ValueError):
                host_events._codex_delivery(invalid, path, **flags)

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
            code = pool_cli.main([*args, *flags])
        outcome = json.loads((err if code else out).getvalue())
        self.assertFalse((out if code else err).getvalue())
        proof_flags = {"--native-parent-log", "--native-call-id", "--agent-id"}
        dispositions = {"--definitely-not-created", "--recover-invalid-startup", "--settle-terminal-startup"}
        if (command == ["host-event", "creation"] and proof_flags.intersection(flags)
                and dispositions.isdisjoint(flags)):
            if outcome["status"] == "bound" and "delivery_credential" in outcome:
                self.assertEqual(0, code)
                self.assertEqual("read_bound_task", outcome["next_action"])
            else:
                self.assertNotIn("delivery_credential", outcome)
                retry = (outcome["status"] == "waiting" and outcome["reason"] != "native_noncreation_verified"
                         or outcome.get("reason") == "pool_scope_busy")
                self.assertEqual((3 if retry else 2, retry), (code, outcome["retryable"]))
        else:
            self.assertEqual(0, code, err.getvalue())
        return outcome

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

    def assert_bound_replay(self, fixture, bound, flags, evidence):
        # 首次凭据只交给原实例。状态回查和带原件的重复观察都不得泄露、轮换或消费凭据。
        credential = bound.get("delivery_credential")
        self.assertTrue(credential)
        expected = {key: value for key, value in bound.items() if key != "delivery_credential"}
        current = self.call(fixture, ["host-event", "creation"], *flags)
        self.assertNotIn("delivery_credential", current.keys())
        self.assertEqual({k: v for k, v in expected.items() if k != "native_creation_evidence"}, current)

        def replay():
            observed = self.call(fixture, ["host-event", "creation"], *flags, *evidence)
            self.assertNotIn("delivery_credential", observed.keys())
            self.assertEqual({**expected, "delivery_status": "already_issued", "retryable": False,
                              "next_action": "recheck_original_bound_delivery"}, observed)

        replay()
        agent = bound["agent_ref"]["agent_id"]
        with self.assertRaisesRegex(ValueError, "bound delivery unavailable"):
            task_delivery.read_task(fixture.root, fixture.pm, agent + "_wrong", None, None, credential, installed=None)
        delivered = task_delivery.read_task(fixture.root, fixture.pm, agent, None, None, credential, installed=None)
        self.assertEqual(("verified", bound["agent_ref"]), (delivered["status"], delivered["agent_ref"]))
        replay()
        self.assertEqual(bound["record_sha256"], fixture.sha)

    @staticmethod
    def fallback_name(fixture, marker):
        slug = fixture.writer()["agent_alias"].replace("-", "_").replace(".", "_")
        return f"{slug}_{marker}"

    def codex_creation(self, fixture, marker, *, role="xy-backend", refusal=None, call_id="call_fixture", terminal=True,
                       segment=None, task_name=None, message="opaque fixture"):
        suffix = f"_{segment}" if segment else ""
        path = fixture.native / f"rollout-2026-12-05T13-00-00-{fixture.owner}{suffix}.jsonl"
        name = task_name if task_name is not None else self.fallback_name(fixture, marker)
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
        with patch.object(host_events, "_creation", side_effect=BlockingIOError):
            busy = self.call(fixture, ["host-event", "creation"], *flags, *native_flags)
            self.assertEqual(("pool_scope_busy", "retry_host_event"), (busy["reason"], busy["next_action"]))
        early = self.call(fixture, ["host-event", "creation"], *flags, *native_flags)
        self.assertEqual("waiting", early["status"])
        self.assertTrue(early["active"])
        self.assertNotIn("dispatch_marker", early)
        self.assertEqual(early, self.call(fixture, ["host-event", "creation"], *flags, *native_flags,
                                          "--known-fingerprint", early["fingerprint"]))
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
        self.assertEqual(("bound", "/root/" + self.fallback_name(fixture, marker), fixture.sha),
                         (first["status"], first["agent_ref"]["agent_id"], first["sha256"]))
        same = self.call(fixture, ["host-event", "creation"], *flags, "--known-fingerprint", first["fingerprint"])
        self.assertEqual("unchanged", same["status"])
        conflict = self.call(fixture, ["host-event", "creation"], *flags, *native_flags, "--agent-id", "/root/conflict")
        self.assertEqual("blocked", conflict["status"])
        self.assertEqual(fixture.sha, first["sha256"])

        # 绑定已持久化但尚未签发。失效观察不准首签，重新核对原调用时指纹相同也应能取到首签。
        stale = {**first, "run": {**first["run"], "claim_basis_sha256": "0" * 64}}
        denied = task_delivery.issue_bound(fixture.root, fixture.pm, stale, installed=None)
        self.assertEqual("blocked", denied["delivery_status"])
        self.assertNotIn("delivery_credential", denied)
        current = self.call(fixture, ["host-event", "creation"], *flags, *native_flags,
                            "--known-fingerprint", first["fingerprint"])
        self.assertTrue(current.get("delivery_credential"))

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
        self.assertEqual(("bound", "/root/" + self.fallback_name(fixture, marker)), (bound["status"], bound["agent_ref"]["agent_id"]))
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

    def invalid_startup_fixture(self, *, stepwise=False, managed=False, second=False):
        # run-verification 可从另一个已安装包启动。隔离夹具的项目、原角色和线程，
        # 避免把执行测试的外层插件当成样本里的原生来源。
        self.enterContext(patch.dict(os.environ))
        os.environ.pop("AGENT_WORKFLOW_PLUGIN_ROOT", None)
        os.environ.pop("CODEX_THREAD_ID", None)
        fixture = self.unbound(second=second)
        old = fixture.root.parent / "old-codex-package"
        script = 'import sys\nsys.exit("Codex managed role source is unavailable or does not match the original claim.")'
        template = 'native-agent-templates/codex/xy-backend.toml'
        instructions = f"Codex managed role bootstrap v1: xy-backend\n\n```python\n{script}\n```\n"
        resources = {
            "workflow-sources.json": "{}", "plugins/source_pack.py": "# old helper",
            "plugins/codex_worker.py": "# worker",
            "lib/python_runtime.sh": "# old selector", "roles/xy-backend.md": "# original role",
            "PLUGIN.md": "# original package instructions",
            "platforms/codex/WORKER_CONSTRAINTS.md": "# original Worker constraints",
            template: 'name = "xy-backend"\ndeveloper_instructions = ' + json.dumps(instructions),
            "plugins/host-adapter.json": json.dumps({"schema_version": 1, "host": "codex",
                "manifest_target": ".codex-plugin/plugin.json"}),
            ".codex-plugin/plugin.json": json.dumps({"name": "xy-workflow", "version": "3.1.6"}),
        }
        if managed:
            from lib.harness.dispatch import managed_delivery

            context = Path(__file__).resolve().parents[3] / "platforms/codex/native-agent-context.md"
            resources[managed_delivery.CONTEXT] = context.read_text()
            pins = {name: records.digest(resources[name].encode()) for name in managed_delivery.PINS.values()}
            fixed = managed_delivery.pinned_context(resources[managed_delivery.CONTEXT], pins)
            instructions = fixed.replace("__XY_WORKFLOW_CODEX_ROLE__", "xy-backend")
            resources[template] = 'name = "xy-backend"\ndeveloper_instructions = ' + json.dumps(instructions)
        digests = {}
        for relative, content in resources.items():
            path = old / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
            digests[relative] = records.digest(path.read_bytes())
        manifest = old / "sources.json"
        manifest.write_text(json.dumps({"schema_version": 1, "host": "codex", "product": "workflow-core",
            "plugin_name": "xy-workflow", "plugin_version": "3.1.6", "payload_sha256": digests}))
        source = {"root": str(old), "version": "3.1.6", "manifest_sha256": records.digest(manifest.read_bytes()),
                  "resources": {name: digests[name] for name in host_events._BOOTSTRAP_RESOURCES}}
        launch = {"host": "codex", "role": "xy-backend", "package": str(old),
                  "sources_sha256": source["manifest_sha256"], "role_definition_sha256": digests[template],
                  "native_arguments": {"agent_type": "xy-backend", "fork_turns": "none"}}
        task_pool.register(fixture.root, fixture.pm, str(fixture.original), fixture.sha, None)
        with (patch.object(task_pool, "_codex_worker_source", return_value=source),
              patch.object(host_events, "require_codex_user_role", return_value={"definition_sha256": digests[template]})):
            claim = task_pool.operate(fixture.root, fixture.pm, "claim", CAPACITY, target=fixture.target,
                                      expected=fixture.sha, policy=ManagedCreationDispatch("codex"),
                                      writer_launch=None if stepwise else launch)
        flags = self.creation_flags(claim)
        planned = self.call(fixture, ["host-event", "creation"], *flags)
        name, ack = planned["native_arguments"]["task_name"], planned["startup_acknowledgment"]
        parent_flags = self.codex_creation(fixture, planned["dispatch_marker"], task_name=name)
        parent = Path(parent_flags[1])
        child, activity = codex_startup_fixture(fixture.native, owner=fixture.owner, workspace=fixture.root,
                         agent="/root/" + name, acknowledgment=ack, role="xy-backend")
        rows = [json.loads(line) for line in child.read_text().splitlines()]
        turn = rows[1]["payload"]["turn_id"]
        thread = activity["payload"]["item"]["agent_thread_id"]
        identifiers = [str(fixture.root), fixture.pm, str(fixture.original), fixture.request, "api", claim["previous_sha256"]]
        shell = "python3 -I -B -X utf8 - " + " ".join(shlex.quote(value) for value in identifiers) + " <<'PY'\n" + script + "\nPY\n"
        tool = "call_bootstrap"
        error = "Codex managed role source is unavailable or does not match the original claim.\n"
        tool_output = json.dumps({"exit_code": 1, "output": error})
        tool_rows = [
            {"type": "response_item", "payload": {"type": "custom_tool_call", "call_id": tool, "name": "exec",
                "input": "const r=await tools.exec_command({cmd:`" + shell + "`});text(r);"}},
            {"type": "event_msg", "payload": {"type": "item_completed", "turn_id": turn, "thread_id": thread,
                "item": {"type": "CommandExecution", "command": ["/bin/zsh", "-lc", shell], "status": "failed",
                         "cwd": fixture.root.as_uri(), "exit_code": 1, "aggregated_output": error}}},
            {"type": "response_item", "payload": {"type": "custom_tool_call_output", "call_id": tool,
                "output": [{"type": "input_text", "text": "Script completed"}, {"type": "input_text", "text": tool_output}]}},
        ]
        write_rows = lambda path, items: path.write_text("".join(json.dumps(row) + "\n" for row in items))
        child_rows = rows[:3] + tool_rows + rows[3:]
        write_rows(child, child_rows)
        parent_rows = [json.loads(line) for line in parent.read_text().splitlines()]
        completion = {"type": "event_msg", "payload": {"type": "item_completed", "thread_id": fixture.owner,
            "item": {"type": "SubAgentActivity", "kind": "completed", "id": "subagent-completed-" + turn,
                     "agent_path": "/root/" + name, "agent_thread_id": thread}}}
        inventory_call = {"type": "response_item", "payload": {"type": "function_call", "namespace": "collaboration",
            "name": "list_agents", "call_id": "call_inventory", "arguments": "{}"}}
        inventory = {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "call_inventory",
            "output": json.dumps({"agents": [{"agent_name": "/root", "agent_status": "running"}]})}}
        parent_rows = parent_rows[:2] + [activity, parent_rows[2], completion, inventory_call, inventory]
        write_rows(parent, parent_rows)
        return fixture, claim, old, parent, parent_rows, child, child_rows, parent_flags, flags, write_rows

    def test_large_image_output_before_resumed_creation(self):
        fixture, _, _, parent, rows, child, handshake, native_flags, flags, write = self.invalid_startup_fixture(stepwise=True)
        write(child, handshake[:3] + handshake[-2:])
        images = image_output()
        self.assertEqual(6_353_461, len(images))
        meta, body = parent.read_bytes().split(b"\n", 1)
        parent.write_bytes(meta + b"\n" + images + body)

        def observe():
            return self.call(fixture, ["host-event", "creation"], *flags, *native_flags)

        segment = parent.with_name(parent.stem + f"_{uuid4()}.jsonl")
        conflict = images.replace(b"call_images", native_flags[3].encode()).replace(b"call_id", br"\u0063all_id")
        segment.write_bytes(meta + b"\n" + conflict)
        self.assertIn("ambiguous", observe()["reason"])
        segment.write_bytes(meta + b"\n")
        original = child.read_bytes()
        first, rest = original.split(b"\n", 1)
        child.write_bytes(first + b"\n" + images + rest)
        self.assertIn("tool before binding", observe()["reason"])
        child.write_bytes(original)
        result = observe()
        self.assertEqual("bound", result["status"], result.get("reason"))
        self.assertEqual(result, observe())
        with parent.open("r+b") as stream:
            stream.seek(len(meta) + 400_000)
            stream.write(b"B")
        self.assertIn("conflicts_with_binding", observe()["reason"])

    def test_child_record_and_file_budgets_are_independent(self):
        log = self.unbound().root / "large.jsonl"
        start = b'{"type":"response_item","payload":{"type":"custom_tool_call_output","image_url":"data:image/png;base64,'
        end = b'","call_id":"after"}}' + b"\n"
        digest = hashlib.sha256()
        with log.open("wb") as stream:
            stream.write(b'{}\n')
            digest.update(start)
            stream.write(start)
            remaining = 64 * 1024 * 1024 - len(start) - len(end)
            while remaining:
                block = b"A" * min(65536, remaining)
                digest.update(block)
                stream.write(block)
                remaining -= len(block)
            digest.update(end)
            stream.write(end)

        def read():
            return host_events._native_events(log, lambda i, row: row["payload"]["call_id"] if i else None,
                                              source="child")

        self.assertEqual([("after", digest.hexdigest())], read())
        with log.open("r+b") as stream:
            stream.seek(-1, os.SEEK_END)
            stream.write(b" ")
        with self.assertRaisesRegex(host_events.native.NativeResultPending, "still being written"):
            read()
        with log.open("ab") as stream:
            stream.write(b"\n")
        with self.assertRaisesRegex(host_events.TaskGraphError, "oversized record"):
            read()
        with log.open("ab") as stream:
            stream.truncate(128 * 1024 * 1024 + 1)
        with self.assertRaisesRegex(host_events.TaskGraphError, "read limit"):
            read()

    def test_bound_replay_checks_only_unchanged_acknowledged_prefix(self):
        fixture = self.unbound()
        log = fixture.root / "verified-prefix.jsonl"
        prefix = b'{"type":"metadata"}\n{"type":"completion"}\n'

        def read(replacement):
            log.write_bytes(prefix + b'{"type":"later-turn"}\n')
            def project(number, row):
                if number == 1:
                    log.write_bytes(replacement + b'{"type":"later-turn"}\n')
                    return ("complete", None)
                return None

            return host_events._native_events(log, project, source="child", stop_after=lambda _: True)

        self.assertEqual("complete", read(prefix)[0][0][0])
        with self.assertRaisesRegex(host_events.native.NativeResultPending, "prefix changed"):
            read(prefix.replace(b"metadata", b"tampered"))

    def test_parent_scan_continues_and_rejects_cross_segment_replay_with_forged_cursor(self):
        fixture, _, _, parent, rows, child, handshake, native_flags, flags, write = self.invalid_startup_fixture(stepwise=True)
        write(child, handshake[:3] + handshake[-2:])
        segments = [parent.with_name(parent.stem + f"_{uuid4()}.jsonl") for _ in range(17)]
        for segment in segments:
            write(segment, rows[:1])
        before = fixture.sha

        def observe():
            return self.call(fixture, ["host-event", "creation"], *flags, *native_flags)

        extra = segments[-1]
        write(extra, [rows[0], rows[3]])
        self.assertIn("ambiguous", observe()["reason"])
        write(extra, [rows[0], rows[1]])
        self.assertIn("ambiguous", observe()["reason"])
        self.assertEqual(before, fixture.sha)
        write(extra, rows[:1])
        padding = b'{"type":"event_msg","payload":{"type":"token_count"}}\n'
        with parent.open("ab") as output:
            output.write(padding * 15)
        with patch.object(native_evidence, "SCAN_ROWS", 6):
            for _ in range(5):
                result = observe()
                if result["status"] != "waiting":
                    break
                self.assertIn("checkpoint saved", result["reason"])
                self.assertEqual(before, fixture.sha)
            self.assertEqual("bound", result["status"], result)

        # 恶意推进到文件末尾，伪造无命中偏移，并转义 JSON 字段。调用和结果仍须被发现。
        with task_pool._index(fixture.root, fixture.pm, create=False) as (index, _):
            folder = index.parent / "codex-parent"
        cursor, = (p for p in folder.glob("cursor-*.json") if json.loads(p.read_bytes())["scope"]["path"] == str(extra))
        for duplicate in (rows[1], rows[2], rows[3]):
            line = json.dumps(duplicate).replace("function_call", r"\u0066unction_call").replace(
                "call_id", r"\u0063all_id").replace("SubAgentActivity", r"\u0053ubAgentActivity")
            extra.write_text(json.dumps(rows[0]) + "\n" + line + "\n")
            edited = json.loads(cursor.read_bytes())
            edited.update(end=extra.stat().st_size, locations=[0], sha256=records.digest(extra.read_bytes()))
            cursor.write_text(json.dumps(edited))
            self.assertIn("ambiguous", observe()["reason"])
            self.assertEqual(result["record_sha256"], fixture.sha)
        write(extra, rows[:1])
        self.assertEqual(result, observe())
        prefix = parent.read_bytes()
        for body in (prefix[:-len(padding)], prefix.replace(b"token_count", b"token_other")):
            parent.write_bytes(body)
            self.assertEqual("blocked", observe()["status"])
        parent.write_bytes(prefix)
        self.assertEqual(result, observe())
        backup = parent.with_suffix(".original")
        parent.rename(backup)
        parent.write_bytes(prefix)
        self.assertEqual("blocked", observe()["status"])
        backup.replace(parent)
        anchor, = folder.glob("binding-*.json")
        anchor.unlink()
        self.assertIn("lacks its original", observe()["reason"])

    def test_parent_append_during_observation_rechecks_new_calls_before_publication(self):
        fixture, _, _, parent, rows, child, handshake, native_flags, flags, write = self.invalid_startup_fixture(stepwise=True)
        write(child, handshake[:3] + handshake[-2:])
        project = host_events._codex_event

        def observe(extra):
            appended = False

            def append(*args):
                nonlocal appended
                result = project(*args)
                if result and result["kind"] == "result" and not appended:
                    with parent.open("a") as stream:
                        stream.write(json.dumps(extra) + "\n")
                    appended = True
                return result

            with patch.object(host_events, "_codex_event", side_effect=append):
                return self.call(fixture, ["host-event", "creation"], *flags, *native_flags)

        before = fixture.sha
        duplicate = observe(rows[3])
        self.assertEqual("blocked", duplicate["status"], duplicate)
        self.assertEqual(before, fixture.sha)
        write(parent, rows)
        normal = observe({"type": "event_msg", "payload": {"type": "token_count"}})
        self.assertEqual("bound", normal["status"], normal)

    def test_tool_free_commentary_can_recover_only_after_terminal_inventory(self):
        fixture, claim, _, parent, parents, child, rows, native_flags, flags, write = self.invalid_startup_fixture(stepwise=True)
        before = fixture.sha
        comment = {"type": "response_item", "payload": {"type": "message", "role": "assistant",
                   "phase": "commentary", "content": [{"type": "output_text", "text": "Waiting"}]}}
        text_only = rows[:3] + [comment] + rows[-2:]

        def recover():
            return self.call(fixture, ["host-event", "creation"], *flags, *native_flags,
                             "--recover-invalid-startup", "--expect-sha256", before, *SLOT_FLAGS)

        native_tool_events = [[{"type": "event_msg", "payload": {"type": kind}}] for kind in
                              ("exec_command_end", "view_image_tool_call", "exec_command_output_delta",
                               "dynamic_tool_call_response")]
        for extra in (rows[3:6], *native_tool_events, [{"type": "response_item", "payload": {"type": "function_call"}}], [rows[1]]):
            write(child, text_only[:4] + extra + text_only[4:])
            self.assertEqual("blocked", recover()["status"])
            self.assertEqual(before, fixture.sha)
        write(child, text_only[:-1])
        self.assertEqual("waiting", recover()["status"])
        write(child, text_only)
        write(parent, parents[:-2])
        self.assertIn(recover()["status"], {"blocked", "waiting"})
        self.assertEqual(before, fixture.sha)
        write(parent, parents)
        result = recover()
        self.assertEqual("released", result["status"], result)
        self.assertEqual("commentary_without_tools", result["startup_recovery_evidence"]["child"]["outcome"])
        self.assertEqual(1, len(task_intent.startup_recovery_history(fixture.writer())))

    def test_invalid_startup_requires_three_original_proofs_and_cas_then_preserves_attempt(self):
        fixture, claim, old, parent, parent_rows, child, child_rows, native_flags, flags, write_rows = self.invalid_startup_fixture(second=True)
        before, tool_child, original_parent = fixture.sha, child.read_bytes(), parent.read_bytes()

        def recover(expected=None):
            return self.call(fixture, ["host-event", "creation"], *flags, *native_flags,
                             "--recover-invalid-startup", "--expect-sha256", before if expected is None else expected, *SLOT_FLAGS)

        # 原绑定入口必须继续拒绝先运行了工具的首轮；新恢复不能冒充普通未创建。
        denied_bind = self.call(fixture, ["host-event", "creation"], *flags, *native_flags)
        self.assertEqual("blocked", denied_bind["status"], denied_bind)
        self.assertIn("original preparation source, revision and role", denied_bind["reason"])
        with task_pool._index(fixture.root, fixture.pm, create=False) as (index, _):
            persisted = {file: file.read_bytes() for file in index.parent.glob("*.json")}
        rejected = recover()
        self.assertEqual("blocked", rejected["status"], rejected)
        self.assertIn("tool before binding", rejected["reason"])
        self.assertEqual(("RUNNING", before, tool_child, original_parent),
                         (fixture.writer()["state"], fixture.sha, child.read_bytes(), parent.read_bytes()))
        self.assertEqual(claim, task_pool.claim_receipt(fixture.root, fixture.pm, fixture.target))
        self.assertEqual(persisted, {file: file.read_bytes() for file in index.parent.glob("*.json")})
        self.assertEqual("blocked", recover("0" * 64)["status"])

        # Continue proving CAS and terminal evidence with a tool-free transcript.
        comment = {"type": "event_msg", "payload": {"type": "item_completed", "item": {
            "type": "AgentMessage", "phase": "commentary", "content": [{"type": "Text", "text": "Waiting"}]}}}
        child_rows = child_rows[:3] + [comment] + child_rows[-2:]
        write_rows(child, child_rows)
        original_child = child.read_bytes()
        later_call = {**parent_rows[5], "payload": {**parent_rows[5]["payload"], "call_id": "call_later"}}
        agent = parent_rows[2]["payload"]["item"]["agent_path"]
        later_inventory = {**parent_rows[6], "payload": {**parent_rows[6]["payload"], "call_id": "call_later",
            "output": json.dumps({"agents": [{"agent_name": "/root"}, {"agent_name": agent}]})}}
        for name, rows in (("no terminal", parent_rows[:4]), ("no inventory", parent_rows[:5]),
                           ("duplicate spawn", parent_rows[:2] + parent_rows[1:]),
                           ("later parent activity", parent_rows + [parent_rows[2]]),
                           ("later inventory reappearance", parent_rows + [later_call, later_inventory])):
            with self.subTest(name=name):
                write_rows(parent, rows)
                self.assertIn(recover()["status"], {"waiting", "blocked"})
                self.assertEqual(before, fixture.sha)
        parent.write_bytes(original_parent)
        for name, rows in (("unfinished", child_rows[:-1]), ("later turn", child_rows + [child_rows[1]]),
                           ("unexpected tool", child_rows[:4] + [json.loads(tool_child.splitlines()[3])] + child_rows[4:]),
                           ("wrong cwd", [{**child_rows[0], "payload": {**child_rows[0]["payload"], "cwd": str(old)}}] + child_rows[1:])):
            with self.subTest(name=name):
                write_rows(child, rows)
                self.assertIn(recover()["status"], {"waiting", "blocked"})
                self.assertEqual(before, fixture.sha)
        child.write_bytes(original_child)
        segment = child.with_name(child.stem + f"_{uuid4()}.jsonl")
        segment.write_bytes(original_child)
        self.assertEqual("blocked", recover()["status"])
        segment.unlink()
        package_piece = old / "plugins/source_pack.py"
        body = package_piece.read_bytes()
        package_piece.write_bytes(body + b"\n# changed")
        self.assertEqual("blocked", recover()["status"])
        package_piece.write_bytes(body)
        fake = {"tasks": {"api": {"release_claim": {"previous_sha256": claim["previous_sha256"],
                   "prior_state": claim["prior_state"], "outcome": "created_unbound_terminal", "evidence_sha256": "1" * 64}}}}
        with self.assertRaisesRegex(ValueError, "current PM task pool"):
            cli.publish_task_update(fixture.original, fixture.root, fixture.load(), records.read_record(fixture.original),
                                    fixture.sha, fake)
        bogus = task_intent._startup_marker({"claim_sha256": "2" * 64, "evidence_sha256": "1" * 64})
        original_evidence = fixture.writer()["acceptance_evidence"]

        def raw_update(operation):
            with self.assertRaisesRegex(ValueError, "startup recovery history may only be published"):
                cli.publish_task_update(fixture.original, fixture.root, fixture.load(), records.read_record(fixture.original),
                    fixture.sha, {"tasks": {"api": operation}})

        raw_update({"append": {"acceptance_evidence": [bogus]}})
        raw_update({"revise": {"set": {"acceptance_evidence": [*original_evidence, bogus]}, "source": "mock"}})
        publish = records.publish

        def race(path, body, expected, **kwargs):
            operation = (kwargs.get("task_update") or {}).get("tasks", {}).get("api", {})
            if path == fixture.original and "release_claim" in operation:
                # 用同图另一任务的正式 CAS 同步推进原件和资源账本。裸写文件会让账本失配，
                # 后续即便使用新 SHA，也无法验证并发核销及旧证明保全。
                cli.publish_task_update(path, fixture.root, fixture.load(), records.read_record(path), expected,
                    {"tasks": {"second": {"append": {"acceptance_evidence": ["Concurrent Writer evidence"]}}}})
            return publish(path, body, expected, **kwargs)

        old_expected = before
        with patch.object(records, "publish", side_effect=race):
            interrupted = recover()
        self.assertEqual("blocked", interrupted["status"], interrupted)
        self.assertIn("record fingerprint changed", interrupted["reason"])
        self.assertNotEqual(old_expected, fixture.sha)
        self.assertEqual("RUNNING", fixture.writer()["state"])
        self.assertFalse(task_intent.startup_recovery_history(fixture.writer()))
        with task_pool._index(fixture.root, fixture.pm, create=False) as (index, _):
            old_prepared, = index.parent.glob("codex-startup-recovery-*.json")
            old_prepared_bytes = old_prepared.read_bytes()
            self.assertEqual(old_expected, json.loads(old_prepared_bytes)["before_sha256"])
        self.assertEqual("blocked", recover(old_expected)["status"])
        before = fixture.sha

        def direct_recover():
            return host_events.observe(fixture.root, fixture.pm, fixture.target, "creation",
                claim_sha256=claim["previous_sha256"], expected=before, recover_invalid_startup=True,
                native_parent_log=parent, native_call_id=native_flags[3], agent_id=None,
                definitely_not_created=False, capacity=CAPACITY, policy=DEFAULT_DISPATCH)

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.submit(direct_recover), pool.submit(direct_recover)
            done, concurrent = first.result(), second.result()
        self.assertEqual("released", done["status"], done)
        self.assertEqual(("created_unbound_terminal", claim["prior_state"], fixture.sha),
                         (done["outcome"], fixture.writer()["state"], done["sha256"]), done)
        self.assertEqual(done, concurrent)
        self.assertNotIn("agent_ref", fixture.writer())
        self.assertEqual(done, recover())
        history = task_intent.startup_recovery_history(fixture.writer())
        self.assertEqual(1, len(history))
        self.assertNotIn("startup_recovery_history", fixture.writer())
        raw_update({"set": {"acceptance_evidence": original_evidence}})
        raw_update({"revise": {"set": {"acceptance_evidence": original_evidence}, "source": "mock-remove"}})
        raw_update({"append": {"acceptance_evidence": [bogus]}})
        self.assertEqual(original_evidence, cli.export_current_task_pack(fixture.load(), "api", root=fixture.root,
                         record_path=fixture.original)["task"]["acceptance_evidence"])
        with task_pool._index(fixture.root, fixture.pm, create=False) as (index, _):
            archive = task_pool._startup_recovery_path(index, claim, history[0]["evidence_sha256"])
            archive_bytes = archive.read_bytes()
            self.assertEqual(claim, json.loads(archive_bytes)["claim"])
            self.assertNotEqual(old_prepared, archive)
            self.assertEqual(old_prepared_bytes, old_prepared.read_bytes())
            seal = task_pool._codex_worker_receipt(index, claim["target"])
            old_seal = seal.read_bytes()
        self.assertEqual(original_child, child.read_bytes())
        self.assertEqual(original_parent, parent.read_bytes())
        # 新领取使用新的 CAS 基线，旧 proof、源封印与终态可继续审计而不会核销新领取。
        archive.write_bytes(b"{}")
        with patch.object(host_events, "require_codex_user_role"), self.assertRaises(ValueError):
            task_pool.operate(fixture.root, fixture.pm, "claim", CAPACITY, target=fixture.target,
                              expected=fixture.sha, policy=ManagedCreationDispatch("codex"))
        archive.write_bytes(archive_bytes)
        new_source = {"root": str(fixture.root.parent / "new-candidate"), "manifest_sha256": "2" * 64}
        with (patch.object(pool_cli, "dispatch_policy", return_value=ManagedCreationDispatch("codex")),
              patch.object(task_pool, "_codex_worker_source", return_value=new_source),
              patch.object(host_events, "require_codex_user_role")):
            next_claim = self.claim(fixture)
        self.assertNotEqual(claim["previous_sha256"], next_claim["previous_sha256"])
        self.assertNotEqual(old_seal, seal.read_bytes())
        self.assertEqual(json.loads(old_seal), json.loads(archive_bytes)["evidence"]["source_seal"])
        self.assertEqual("blocked", recover()["status"])
        # 即使旧包及其历史 seal 仍保留，新领取也不能使用迟到的旧 claim。
        old_source = records.decode(old_seal)["source"]
        with self.assertRaisesRegex(ValueError, "source does not match the original claim"):
            task_pool.check_codex_worker_handoff(fixture.root, fixture.pm, fixture.target, claim["previous_sha256"],
                "xy-backend", {"host": "codex", "agent_id": agent}, fixture.original, fixture.sha,
                new_source, original_source=(old_source["root"], old_source["manifest_sha256"]))
        self.assertEqual(history, task_intent.startup_recovery_history(fixture.writer()))
        self.assertEqual(archive_bytes, archive.read_bytes())

    def test_original_pm_manually_withdraws_terminal_startup_after_impact_and_cas_review(self):
        fixture, claim, _, parent, rows, child, _, native_flags, flags, write = self.invalid_startup_fixture()
        before = fixture.sha
        args = [*flags, *native_flags, "--expect-sha256", before, *SLOT_FLAGS]
        target = fixture.target
        review = {"schema_version": 1, "pm_id": fixture.pm, "target": target,
                  "claim_sha256": claim["previous_sha256"], "child_sha256": records.digest(child.read_bytes()),
                  "impact": "Original PM reviewed the complete tool execution and checked effects."}
        impact = Path(fixture.write("impact.json", review)["path"])

        def settle(*extra):
            return self.call(fixture, ["host-event", "creation"], *args, "--settle-terminal-startup", str(impact),
                             "--impact-sha256", records.digest(impact.read_bytes()), *extra)

        self.assertEqual("blocked", self.call(fixture, ["host-event", "creation"], *args, "--recover-invalid-startup")["status"])
        original_rows = rows[:]
        inventory = json.loads(rows[-1]["payload"]["output"])
        agent = rows[2]["payload"]["item"]["agent_path"]
        inventory["agents"].append({"agent_name": agent, "agent_status": "running"})
        rows[-1] = {**rows[-1], "payload": {**rows[-1]["payload"], "output": json.dumps(inventory)}}
        write(parent, rows)
        self.assertEqual("waiting", settle()["status"])
        self.assertEqual(before, fixture.sha)

        inventory["agents"][-1]["agent_status"] = {"completed": json.loads(child.read_bytes().splitlines()[-1])["payload"]["last_agent_message"]}
        rows[-1]["payload"]["output"] = json.dumps(inventory)
        write(parent, rows)
        segment = parent.with_name(parent.stem + "_" + str(uuid4()) + ".jsonl")
        write(segment, original_rows[:1])
        spawn = {"type": "response_item", "payload": {"type": "function_call", "namespace": "collaboration",
                 "name": "spawn_agent", "call_id": "call_second", "arguments": json.dumps({
                     "task_name": "another_" + json.loads(child.read_bytes().splitlines()[-1])["payload"]["last_agent_message"].split()[-1]
                 })}}
        write(segment, original_rows[:1] + [spawn])
        repeated = settle()
        self.assertEqual("blocked", repeated["status"], repeated)
        self.assertIn("another creation", repeated["reason"])
        write(segment, original_rows[:1])
        prior = child.read_bytes()
        child_rows = [json.loads(line) for line in prior.splitlines()]
        write(child, child_rows[:4] + child_rows[-2:])
        review["child_sha256"] = records.digest(child.read_bytes())
        impact.write_text(json.dumps(review))
        self.assertIn("used a tool before binding", settle()["reason"])
        child.write_bytes(prior)
        review["child_sha256"] = records.digest(prior)
        impact.write_text(json.dumps(review))
        with task_pool._index(fixture.root, fixture.pm, create=False) as (index, _):
            files = {p: p.read_bytes() for p in index.parent.glob("*.json")}
        preview = settle()
        self.assertEqual("review_ready", preview["status"], preview)
        self.assertEqual(before, fixture.sha)
        self.assertEqual(files, {p: p.read_bytes() for p in index.parent.glob("*.json")})
        self.assertEqual("blocked", settle("--confirm-terminal-sha256", "0" * 64)["status"])
        self.assertEqual(before, fixture.sha)

        original_child = child.read_bytes()
        child.write_bytes(original_child + json.dumps({"type":"event_msg","payload":{"type":"task_started"}}).encode() + b"\n")
        self.assertEqual("blocked", settle("--confirm-terminal-sha256", preview["confirm_sha256"])["status"])
        child.write_bytes(original_child)

        result = settle("--confirm-terminal-sha256", preview["confirm_sha256"])
        self.assertEqual(("released", "WITHDRAWN", False), (result["status"], result["state"], result["active"]), result)
        saved = fixture.writer()
        self.assertNotIn("agent_ref", saved)
        self.assertEqual("created_unbound_terminal", saved["withdrawal"]["confirmation"]["outcome"])
        self.assertFalse(fixture.load()["active_paths"])
        self.assertEqual(result, settle("--confirm-terminal-sha256", preview["confirm_sha256"]))

    def test_original_pm_manually_withdraws_only_a_proven_terminal_tool_free_acknowledgment(self):
        fixture, claim, old, parent, parents, child, rows, native_flags, flags, write = self.invalid_startup_fixture()
        before = fixture.sha
        original = fixture.original.read_bytes()
        configuration = {"type": "response_item", "metadata": {"client_authored": False,
                         "harness_authored_configuration": True}, "payload": {
                             "type": "configuration_update", "reasoning": {"effort": "xhigh"}}}
        ack_rows = rows[:3] + [configuration] + rows[-2:]
        write(child, ack_rows)
        review = {"schema_version": 1, "pm_id": fixture.pm, "target": fixture.target,
                  "claim_sha256": claim["previous_sha256"], "child_sha256": records.digest(child.read_bytes()),
                  "impact": "Original PM verified the completed tool-free acknowledgment, no authorized continuation."}
        impact = Path(fixture.write("impact.json", review)["path"])
        args = [*flags, *native_flags, "--expect-sha256", before, *SLOT_FLAGS]

        def settle(*extra):
            review["child_sha256"] = records.digest(child.read_bytes())
            impact.write_text(json.dumps(review))
            return self.call(fixture, ["host-event", "creation"], *args, "--settle-terminal-startup", str(impact),
                             "--impact-sha256", records.digest(impact.read_bytes()), *extra)

        with task_pool._index(fixture.root, fixture.pm, create=False) as (index, _):
            files = {p: p.read_bytes() for p in index.parent.glob("*.json")}

        def unchanged():
            self.assertEqual((before, original), (fixture.sha, fixture.original.read_bytes()))
            self.assertEqual(files, {p: p.read_bytes() for p in index.parent.glob("*.json")})

        # The explicit reviewed settlement is separate from the commentary-only automatic release.
        automatic = self.call(fixture, ["host-event", "creation"], *args, "--recover-invalid-startup")
        self.assertEqual("blocked", automatic["status"], automatic)
        unchanged()
        malformed_config = {**configuration, "metadata": {"client_authored": True,
                                                            "harness_authored_configuration": True}}
        unsupported_activity = {"type": "event_msg", "payload": {"type": "exec_command_end"}}
        wrong_ack = {**rows[-2], "payload": {**rows[-2]["payload"], "content": [
            {"type": "output_text", "text": "Different claim"}]}}
        for label, body in (
            ("incomplete tool call", rows[:3] + [rows[3]] + rows[-2:]),
            ("orphan tool output", rows[:3] + [rows[-3]] + rows[-2:]),
            ("unclassified native activity", rows[:3] + [unsupported_activity] + rows[-2:]),
            ("untrusted reasoning update", rows[:3] + [malformed_config] + rows[-2:]),
            ("wrong claim acknowledgment", ack_rows[:-2] + [wrong_ack, ack_rows[-1]]),
            ("child still running", ack_rows[:-1]),
            ("later child turn", ack_rows + [rows[1]]),
        ):
            with self.subTest(case=label):
                write(child, body)
                self.assertIn(settle()["status"], {"blocked", "waiting"})
                unchanged()
        write(child, ack_rows)

        agent = parents[2]["payload"]["item"]["agent_path"]
        inventory = {"agents": [{"agent_name": "/root"}, {"agent_name": agent, "agent_status": "running"}]}
        running = {**parents[-1], "payload": {**parents[-1]["payload"], "output": json.dumps(inventory)}}
        wrong_terminal = {**parents[4], "payload": {**parents[4]["payload"],
                          "item": {**parents[4]["payload"]["item"], "agent_thread_id": str(uuid4())}}}
        later_call = {"type": "response_item", "payload": {"type": "function_call", "namespace": "collaboration",
                      "name": "followup_task", "call_id": "call_followup", "arguments": json.dumps({"target": agent})}}
        switched_arguments = json.loads(parents[1]["payload"]["arguments"]) | {"reasoning_effort": "low"}
        wrong_creation = {**parents[1], "payload": {**parents[1]["payload"],
                          "arguments": json.dumps(switched_arguments)}}
        for label, body in (
            ("no parent terminal", parents[:4]),
            ("no inventory", parents[:5]),
            ("running inventory", parents[:-1] + [running]),
            ("wrong terminal child", parents[:4] + [wrong_terminal] + parents[5:]),
            ("different creation arguments", parents[:1] + [wrong_creation] + parents[2:]),
            ("later parent continuation", parents + [later_call]),
        ):
            with self.subTest(case=label):
                write(parent, body)
                self.assertIn(settle()["status"], {"blocked", "waiting"})
                unchanged()
        write(parent, parents)
        source = old / "plugins/source_pack.py"
        original_source = source.read_bytes()
        source.write_bytes(original_source + b"\n# changed")
        self.assertEqual("blocked", settle()["status"])
        unchanged()
        source.write_bytes(original_source)
        review["claim_sha256"] = "1" * 64
        self.assertEqual("blocked", settle()["status"])
        unchanged()
        review["claim_sha256"] = claim["previous_sha256"]
        self.assertEqual("blocked", settle("--expect-sha256", "0" * 64)["status"])
        unchanged()

        # Both review and confirmation must use the identical original bytes and terminal evidence.
        preview = settle()
        self.assertEqual("review_ready", preview["status"], preview)
        unchanged()
        self.assertEqual("blocked", settle("--confirm-terminal-sha256", "0" * 64)["status"])
        unchanged()
        confirm = ("--confirm-terminal-sha256", preview["confirm_sha256"])
        write(parent, parents + [later_call])
        self.assertIn(settle(*confirm)["status"], {"blocked", "waiting"})
        unchanged()
        write(parent, parents)
        original_parent, original_child = parent.read_bytes(), child.read_bytes()
        result = settle(*confirm)
        self.assertEqual(("released", "WITHDRAWN", False),
                         (result["status"], result["state"], result["active"]), result)
        self.assertNotIn("agent_ref", fixture.writer())
        self.assertEqual("created_unbound_terminal", fixture.writer()["withdrawal"]["confirmation"]["outcome"])
        self.assertEqual(1, len(task_intent.startup_recovery_history(fixture.writer())))
        self.assertEqual((original_parent, original_child), (parent.read_bytes(), child.read_bytes()))
        self.assertEqual(records.digest(original_child), result["startup_recovery_evidence"]["child"]["source_sha256"])
        settled_sha = fixture.sha
        self.assertEqual(result, settle(*confirm))
        self.assertEqual(settled_sha, fixture.sha)

    def test_terminal_acknowledgment_review_cannot_withdraw_a_subsequently_bound_claim(self):
        fixture, claim, _, _, _, child, rows, native_flags, flags, write = self.invalid_startup_fixture(stepwise=True)
        write(child, rows[:3] + rows[-2:])
        before = fixture.sha
        review = {"schema_version": 1, "pm_id": fixture.pm, "target": fixture.target,
                  "claim_sha256": claim["previous_sha256"], "child_sha256": records.digest(child.read_bytes()),
                  "impact": "Original PM reviewed the completed acknowledgment."}
        impact = Path(fixture.write("impact.json", review)["path"])

        def settle(expected, *extra):
            return self.call(fixture, ["host-event", "creation"], *flags, *native_flags, "--expect-sha256", expected,
                             *SLOT_FLAGS, "--settle-terminal-startup", str(impact),
                             "--impact-sha256", records.digest(impact.read_bytes()), *extra)

        preview = settle(before)
        self.assertEqual("review_ready", preview["status"], preview)
        self.assertEqual(before, fixture.sha)
        bound = self.call(fixture, ["host-event", "creation"], *flags, *native_flags)
        self.assertEqual("bound", bound["status"], bound)
        bound_sha = fixture.sha
        for expected in (before, bound_sha):
            self.assertEqual("blocked", settle(expected, "--confirm-terminal-sha256", preview["confirm_sha256"])["status"])
            self.assertEqual((bound_sha, bound["agent_ref"]), (fixture.sha, fixture.writer()["agent_ref"]))

    def test_extra_startup_message_requires_original_send_and_explicit_terminal_review(self):
        fixture, claim, _, parent, parents, child, rows, native_flags, flags, write = self.invalid_startup_fixture(stepwise=True)
        before = fixture.sha
        original = fixture.original.read_bytes()
        agent = parents[2]["payload"]["item"]["agent_path"]
        name = agent.rsplit("/", 1)[-1]
        payload = rows[2]["payload"]
        header = payload["content"][0]["text"].replace("NEW_TASK", "MESSAGE")
        message = {"type": "response_item", "metadata": {"client_authored": False},
                   "payload": {**payload, "content": [{"type": "input_text", "text": header},
                       {"type": "encrypted_content", "encrypted_content": "gAAAAABOpaqueChild"}]}}
        configuration = {"type": "response_item", "metadata": {"client_authored": False,
                         "harness_authored_configuration": True}, "payload": {
                             "type": "configuration_update", "reasoning": {"effort": "xhigh"}}}
        delivered = rows[:3] + [message, configuration] + rows[-2:]
        ack_only = rows[:3] + rows[-2:]
        send_id = "call_extra"
        def send(target, call_id=send_id):
            return {"type": "response_item", "payload": {"type": "function_call", "namespace": "collaboration",
                    "name": "send_message", "call_id": call_id, "arguments": json.dumps({
                        "target": target, "message": "gAAAAABOpaqueParent"})}}

        activity = parents[2]["payload"]
        interaction = {"type": "event_msg", "payload": {**activity,
                       "item": {**activity["item"], "kind": "interacted", "id": send_id}}}
        output = {"type": "response_item", "payload": {"type": "function_call_output",
                  "call_id": send_id, "output": ""}}
        chain = [send(name), interaction, output]
        def insert(messages):
            return parents[:4] + messages + parents[4:]

        impact = fixture.scratch / "impact.json"
        review = {"schema_version": 1, "pm_id": fixture.pm, "target": fixture.target,
                  "claim_sha256": claim["previous_sha256"],
                  "impact": "PM checked the original attempt, extra send and tool-free completion."}

        def creation(*extra):
            return self.call(fixture, ["host-event", "creation"], *flags, *native_flags, *extra)

        def settle(*extra):
            impact.write_text(json.dumps({**review, "child_sha256": records.digest(child.read_bytes())}))
            return creation("--expect-sha256", before, *SLOT_FLAGS, "--settle-terminal-startup", str(impact),
                            "--impact-sha256", records.digest(impact.read_bytes()), *extra)

        def occupied():
            self.assertEqual(original, fixture.original.read_bytes())
            self.assertEqual(claim, task_pool.claim_receipt(fixture.root, fixture.pm, fixture.target))
            self.assertNotIn("agent_ref", fixture.writer())

        # 子端有额外消息时不得绑定。即便父端发送和子端完成竞态导致未落地，也不能自动放行。
        for child_rows, parent_rows in ((delivered, parents), (delivered, insert(chain)), (ack_only, insert(chain))):
            write(child, child_rows)
            write(parent, parent_rows)
            denied = creation()
            self.assertEqual(("blocked", "review_terminal_startup"), (denied["status"], denied["next_action"]), denied)
            self.assertIn("MESSAGE", denied["reason"])
            self.assertEqual("blocked", creation("--recover-invalid-startup", "--expect-sha256", before,
                                                 *SLOT_FLAGS)["status"])
            occupied()

        # 父请求已完整结束，子端未收到补发时，人工复核仍需精确 ACK 与零工具。
        raced = settle()
        self.assertEqual("review_ready", raced["status"], raced)
        self.assertIsNone(raced["startup_recovery_evidence"]["terminal"]["send_message"]["child_message_sha256"])
        occupied()
        write(child, delivered)
        bad_interaction = {"type": "event_msg", "payload": {**interaction["payload"], "item": {
            **interaction["payload"]["item"], "agent_thread_id": str(uuid4())}}}
        other_interaction = {"type": "event_msg", "payload": {**bad_interaction["payload"], "item": {
            **bad_interaction["payload"]["item"], "agent_path": "/root/other"}}}
        failed = {"type": "response_item", "payload": {**output["payload"], "output": "failed"}}
        for case, parent_rows in (
            ("orphan child delivery", parents),
            ("orphan activity", insert([interaction])),
            ("wrong target", insert([send("another"), interaction, output])),
            ("wrong call", insert([send(name, "call_other"), interaction, output])),
            ("wrong child thread", insert([send(name), bad_interaction, output])),
            ("duplicate interaction", insert([send(name), interaction, interaction, output])),
            ("same send also targets a sibling", insert(chain + [other_interaction])),
            ("missing result", insert(chain[:2])),
            ("unsuccessful send", insert(chain[:2] + [failed])),
            ("result before interaction", insert([send(name), output, interaction])),
            ("duplicate result", insert(chain + [output])),
            ("duplicate send", insert(chain * 2)),
            ("later short target", insert(chain) + [send(name, "call_later")]),
            ("later absolute target", insert(chain) + [send(agent, "call_later")]),
        ):
            with self.subTest(case=case):
                write(parent, parent_rows)
                self.assertEqual("blocked", settle()["status"])
                occupied()
        write(parent, insert(chain))
        wrong_sender = {**message, "payload": {**message["payload"], "author": "/root/other"}}
        for body in (rows[:3] + [wrong_sender] + rows[-2:], rows[:3] + [message, message] + rows[-2:],
                     rows[:3] + [message] + rows[3:], ack_only + [message], rows[:2] + [message] + rows[2:3] + rows[-2:]):
            write(child, body)
            self.assertEqual("blocked", settle()["status"])
            occupied()
        write(child, delivered)
        self.assertEqual("blocked", settle("--confirm-terminal-sha256", raced["confirm_sha256"])["status"])
        other_interaction["payload"]["item"]["id"] = "call_sibling"
        write(parent, insert(chain + [other_interaction]))
        preview = settle()
        self.assertEqual("review_ready", preview["status"], preview)
        proof = preview["startup_recovery_evidence"]["terminal"]["send_message"]
        self.assertEqual(send_id, proof["call_id"])
        self.assertEqual(records.digest((json.dumps(message) + "\n").encode()), proof["child_message_sha256"])
        self.assertNotIn("OpaqueParent", json.dumps(preview))
        confirm = ("--confirm-terminal-sha256", preview["confirm_sha256"])
        # 短名与绝对路径分别可证，但原始调用字节改变后不能复用预览。
        write(parent, insert([send(agent), interaction, output]))
        self.assertEqual("review_ready", settle()["status"])
        self.assertEqual("blocked", settle(*confirm)["status"])
        occupied()
        write(parent, insert(chain))
        result = settle(*confirm)
        self.assertEqual(("released", "WITHDRAWN", False), (result["status"], result["state"], result["active"]), result)
        self.assertEqual(result, settle(*confirm))
        self.assertFalse(fixture.load()["active_paths"])
        self.assertEqual([{"claim_sha256": claim["previous_sha256"], "evidence_sha256": preview["confirm_sha256"]}],
                         task_intent.startup_recovery_history(fixture.writer()))
        readback = self.call(fixture, ["host-event", "creation"], *flags)
        self.assertEqual(("released", "inspect_original"), (readback["status"], readback["next_action"]))

    def test_invalid_startup_recovery_rejects_current_bound_claim_even_with_terminal_evidence(self):
        fixture, claim, _, parent, rows, _, _, native_flags, flags, _ = self.invalid_startup_fixture()
        agent = rows[2]["payload"]["item"]["agent_path"]
        task_pool.bind(fixture.root, fixture.pm, claim, {"host": "codex", "agent_id": agent},
                       policy=ManagedCreationDispatch("codex"), check_observation=lambda current: None)
        before = fixture.sha
        outcome = self.call(fixture, ["host-event", "creation"], *flags, *native_flags,
                            "--recover-invalid-startup", "--expect-sha256", before, *SLOT_FLAGS)
        self.assertEqual("blocked", outcome["status"])
        self.assertEqual(before, fixture.sha)
        self.assertEqual(agent, fixture.writer()["agent_ref"]["agent_id"])

    def test_bound_writer_retained_source_requires_both_anchors_and_remains_read_only(self):
        fixture, claim, old, _, rows, _, _, _, _, _ = self.invalid_startup_fixture()
        agent = {"host": "codex", "agent_id": rows[2]["payload"]["item"]["agent_path"]}
        with task_pool._index(fixture.root, fixture.pm, create=False) as (index, data):
            self.assertIn("footprint", data["records"][str(fixture.original)])
            seal_path = task_pool._codex_worker_receipt(index, claim["target"])
            prep_path = task_pool._writer_preparation_path(index, task_pool._writer_preparation_sha(claim))
            seal_body = seal_path.read_bytes()
            old_source = records.decode(seal_body)["source"]
        reader = {**old_source, "root": str(old.parent / "current-reader"), "manifest_sha256": "1" * 64}
        anchors = (str(old), old_source["manifest_sha256"])
        pack = fixture.scratch / "retained-bound-pack.json"
        pack_sha = None

        def export():
            nonlocal pack_sha
            current = cli.export_current_task_pack(fixture.load(), "api", root=fixture.root, record_path=fixture.original)
            pack.write_text(json.dumps(current))
            pack_sha = records.digest(pack.read_bytes())

        def verify(**overrides):
            arguments = dict(root=fixture.root, pm_id=fixture.pm, target=fixture.target,
                claim_sha=claim["previous_sha256"], role="xy-backend", reference=agent, pack_path=pack,
                pack_sha=pack_sha, source=reader, original_source=anchors)
            return task_pool.check_codex_worker_handoff(**{**arguments, **overrides})

        export()
        with self.assertRaisesRegex(ValueError, "bound native child"):
            verify()
        task_pool.bind(fixture.root, fixture.pm, claim, agent,
                       policy=ManagedCreationDispatch("codex"), check_observation=lambda current: None)
        export()
        immutable = {path: path.read_bytes() for path in (index, fixture.original, seal_path, prep_path, pack,
                    *(p for p in old.rglob("*") if p.is_file()))}
        result = verify()
        self.assertEqual(("verified", old_source["manifest_sha256"], reader["manifest_sha256"], str(old),
                          reader["root"], agent, pack_sha, fixture.sha),
                         (result["status"], result["source_sha256"], result["reader_source_sha256"],
                          result["source_root"], result["reader_source_root"], result["agent_ref"],
                          result["pack_sha256"], result["record_sha256"]))
        # 未显式选择双锚时仍只能使用领取时的原 source；相同来源不得冒充双锚。
        with self.assertRaisesRegex(ValueError, "source does not match"):
            verify(original_source=None)
        normal = verify(source=old_source, original_source=None)
        self.assertEqual("verified", normal["status"])
        self.assertNotIn("reader_source_sha256", normal)
        for overrides, reason in (
            ({"source": old_source}, "separate original and current"),
            ({"original_source": (str(old) + "/.", anchors[1])}, "sealed root"),
            ({"original_source": (str(old), "2" * 64)}, "sealed root"),
            ({"claim_sha": "2" * 64}, "source does not match"),
            ({"reference": {"host": "codex", "agent_id": "/root/wrong"}}, "bound native child"),
            ({"role": "xy-qa"}, "bound native child"),
            ({"pack_sha": "2" * 64}, "pack digest mismatch"),
        ):
            with self.subTest(overrides=overrides), self.assertRaisesRegex(ValueError, reason):
                verify(**overrides)

        for path in (seal_path, prep_path, old / "sources.json", old / "plugins/source_pack.py",
                     old / "roles/xy-backend.md", old / "platforms/codex/WORKER_CONSTRAINTS.md"):
            with self.subTest(changed=path):
                body = path.read_bytes()
                path.write_bytes(b"{}")
                with self.assertRaises(ValueError):
                    verify()
                path.write_bytes(body)
        seal_path.unlink()
        with self.assertRaisesRegex(ValueError, "source does not match"):
            verify()
        seal_path.write_bytes(seal_body)
        seal_path.chmod(0o600)
        false_seal = records.decode(seal_body)
        false_seal["source"]["manifest_sha256"] = "2" * 64
        seal_path.write_text(json.dumps(false_seal))
        with self.assertRaisesRegex(ValueError, "named Writer preparation and role source"):
            verify(original_source=(str(old), "2" * 64))
        seal_path.write_bytes(seal_body)
        changed_pack = records.decode(pack.read_bytes())
        changed_pack["task"]["goal"] += " stale"
        pack.write_text(json.dumps(changed_pack))
        with self.assertRaisesRegex(ValueError, "current authoritative task"):
            verify(pack_sha=records.digest(pack.read_bytes()))
        pack.write_bytes(immutable[pack])
        self.assertEqual(result, verify())
        self.assertEqual(immutable, {path: path.read_bytes() for path in immutable})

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
        self.assertEqual(("blocked", False), (bare["status"], bare["retryable"]))
        self.assertIn("parent log and its call ID", bare["reason"])
        wrong_task = self.call(fixture, ["host-event", "creation"], *self.creation_flags(second), *native_flags, target=other)
        self.assertEqual("blocked", wrong_task["status"], wrong_task)
        self.assertIn("claim marker", wrong_task["reason"])
        self.assertEqual(second["claimed_sha256"], records.digest(peer_path.read_bytes()))
        path = Path(native_flags[1])
        original = path.read_text()
        path.write_text(original.replace(fixture.owner, str(uuid4()), 1))
        wrong_parent = self.call(fixture, ["host-event", "creation"], *first_flags, *native_flags)
        self.assertIn("original PM and project", wrong_parent["reason"])
        meta, call, result = original.splitlines(keepends=True)
        _, activity = codex_startup_fixture(fixture.native, owner=fixture.owner, workspace=fixture.root,
            agent="/root/" + name, acknowledgment=launch["startup_acknowledgment"], role="xy-backend")
        path.write_text(meta + call + json.dumps(activity) + "\n" + result)
        actual = self.call(fixture, ["host-event", "creation"], *first_flags, *native_flags)
        self.assertEqual(("bound", "/root/" + name), (actual["status"], actual["agent_ref"]["agent_id"]))

    def test_codex_fallback_checks_the_full_marker_with_an_opaque_message(self):
        fixture = self.unbound()
        self.enterContext(patch.object(host_events, "require_codex_dispatch_role", return_value={}))
        with patch.object(pool_cli, "dispatch_policy", return_value=ManagedCreationDispatch("codex")):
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
            ({"task_name": marker}, "dispatch name"),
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
        self.assertEqual("waiting", observe()["status"])
        child, activity = codex_startup_fixture(fixture.native, owner=fixture.owner, workspace=fixture.root,
            agent="/root/" + name, acknowledgment=launch["startup_acknowledgment"], role="xy-backend")
        path.write_text(meta + call + json.dumps(activity) + "\n" + result)
        original = child.read_text().splitlines(keepends=True)
        commentary = {"type": "response_item", "payload": {"type": "message", "role": "assistant",
                      "phase": "commentary", "content": [{"type": "output_text", "text": "Checking pack"}]}}
        child.write_text("".join(original[:3]) + json.dumps(commentary) + "\n" + "".join(original[3:]))
        rejected = observe()
        self.assertEqual("blocked", rejected["status"])
        self.assertIn("only the final acknowledgment", rejected["reason"])
        self.assertEqual(before, fixture.sha)
        for event, kind in (("item_started", "CommandExecution"), ("item_completed", "McpToolCall"),
                            ("exec_command_begin", None), ("view_image_tool_call", None),
                            ("exec_command_output_delta", None), ("dynamic_tool_call_response", None)):
            row = {"type": "event_msg", "payload": {"type": event, "item": {"type": kind}}}
            child.write_text("".join(original[:3]) + json.dumps(row) + "\n" + "".join(original[3:]))
            self.assertIn("native activity", observe()["reason"])
            self.assertEqual(before, fixture.sha)
        final_message = {"type": "event_msg", "payload": {"type": "item_completed", "item": {
            "type": "AgentMessage", "phase": "final_answer", "content": [{"type": "Text", "text": "wrong claim"}]}}}
        child.write_text("".join(original[:3]) + json.dumps(final_message) + "\n" + "".join(original[3:]))
        self.assertIn("native message differs", observe()["reason"])
        native_item = final_message["payload"]["item"]
        native_item["content"][0]["text"] = launch["startup_acknowledgment"]
        native_item["id"] = "msg_first"
        first = json.dumps(final_message) + "\n"
        native_item["id"] = "msg_second"
        child.write_text("".join(original[:3]) + first + json.dumps(final_message) + "\n" + "".join(original[3:]))
        self.assertIn("more than one final", observe()["reason"])
        child.write_text("".join(original))
        segment = child.with_name(child.stem + "_" + str(uuid4()) + ".jsonl")
        segment.write_text(original[0] + json.dumps({"type": "event_msg", "payload": {"type": "task_started"}}) + "\n")
        self.assertNotEqual("bound", observe()["status"])
        self.assertEqual(before, fixture.sha)
        segment.unlink()
        parent_segment = path.with_name(f"rollout-2026-12-05T14-00-00-{fixture.owner}_{uuid4()}.jsonl")
        contact = {"type": "response_item", "payload": {"type": "function_call", "namespace": "collaboration",
                   "name": "send_message", "call_id": "call_contact", "arguments": json.dumps({
                       "target": name, "message": "gAAAAABOpaque"})}}
        parent_segment.write_text(meta + json.dumps(contact) + "\n")
        self.assertIn("extra MESSAGE", observe()["reason"])
        self.assertEqual(before, fixture.sha)
        parent_segment.write_text(meta + json.dumps(contact).replace(name, "another_child") + "\n")
        bound = observe()
        self.assertEqual(("bound", "/root/" + name), (bound["status"], bound["agent_ref"]["agent_id"]))
        followup = {"type": "event_msg", "payload": {"type": "task_started", "turn_id": str(uuid4())}}
        tool = {"type": "response_item", "payload": {"type": "function_call", "call_id": "call_after_binding"}}
        with parent_segment.open("a") as stream:
            stream.write(json.dumps(contact) + "\n")
        child.write_text("".join(original) + json.dumps(followup) + "\n" + json.dumps(tool) + "\n")
        self.assertEqual(bound, observe())

    def test_startup_uses_registered_worktree_for_child_and_project_for_parent(self):
        fixture = self.unbound()
        root = fixture.root
        git = writer_fixture.git
        git(root, "init", "-b", "main")
        git(root, "add", "--", "docs")
        git(root, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "-m", "baseline")
        base = writer_fixture.head(root)
        work, integration = root.parent / "execution", root.parent / "integration"
        for dest in (work, integration):
            git(root, "worktree", "add", "--detach", str(dest), base)
        value = fixture.load()
        value["tasks"][0]["execution_workspace"] = {"root": str(work), "base_revision": base, "head_revision": None}
        value["worktree_integrations"] = {fixture.request: {"root": str(integration), "target_branch": "main",
                                           "target_base": base, "head_revision": None, "verification": []}}
        fixture.original.write_text(json.dumps(value))
        flags = self.creation_flags(self.claim(fixture, register=True))
        launch = self.call(fixture, ["host-event", "creation"], *flags)
        name = launch["native_arguments"]["task_name"]
        native_flags = self.codex_creation(fixture, launch["dispatch_marker"], task_name=name)
        parent = Path(native_flags[1])
        child, activity = codex_startup_fixture(fixture.native, owner=fixture.owner, workspace=work,
            agent="/root/" + name, acknowledgment=launch["startup_acknowledgment"], role="xy-backend")
        meta, call, result = parent.read_text().splitlines(keepends=True)
        parent.write_text(meta + call + json.dumps(activity) + "\n" + result)
        before = child.read_bytes()
        child.write_bytes(before.replace(str(work).encode(), str(root).encode()))
        self.assertEqual("blocked", self.call(fixture, ["host-event", "creation"], *flags, *native_flags)["status"])
        child.write_bytes(before)
        self.assertEqual("bound", self.call(fixture, ["host-event", "creation"], *flags, *native_flags)["status"])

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
            ("extra delivery", meta + start + delivery * 2 + final + complete, "one original delivery"),
            ("tool call", meta + start + delivery
             + '{"type":"response_item","payload":{"type":"function_call"}}\n' + final + complete, "used a tool"),
            ("stale claim", meta + start + delivery + final.replace(marker, "xyh_old") + complete, "current claim"),
            ("other turn", meta + start + delivery + final
             + complete.replace(json.loads(complete)["payload"]["turn_id"], str(uuid4())), "first turn"),
            ("later turn", child_body + start, "one ordered first turn"),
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
        self.assert_bound_replay(fixture, bound, flags, native_flags)

    def test_codex_startup_accepts_only_one_native_reasoning_update_before_the_first_answer(self):
        fixture = self.unbound()
        flags = self.creation_flags(self.claim(fixture, register=True))
        launch = self.call(fixture, ["host-event", "creation"], *flags)
        name = launch["native_arguments"]["task_name"]
        native_flags = self.codex_creation(fixture, launch["dispatch_marker"], task_name=name)
        parent = Path(native_flags[1])
        original_meta, call, result = parent.read_text().splitlines(keepends=True)
        child, activity = codex_startup_fixture(fixture.native, owner=fixture.owner, workspace=fixture.root,
            agent="/root/" + name, acknowledgment=launch["startup_acknowledgment"], role="xy-backend")
        parent.write_text(original_meta + call + json.dumps(activity) + "\n" + result)
        meta, start, delivery, final, complete = child.read_text().splitlines(keepends=True)
        before = fixture.sha

        def response(payload):
            return json.dumps({"type": "response_item", "payload": payload}) + "\n"

        def configuration(payload, metadata=None):
            if metadata is None:
                metadata = {"history_sequence": 8, "sampled_through_sequence": 0,
                            "client_authored": False, "harness_authored_configuration": True}
            return json.dumps({"type": "response_item", "payload": payload, "metadata": metadata}) + "\n"

        native_update = {"type": "configuration_update", "reasoning": {"effort": "xhigh"}}
        update = configuration(native_update)
        malformed = [configuration(native_update | {"tool": "exec_command"}),
                     configuration(native_update | {"reasoning": {"effort": "xhigh", "command": "echo wrong"}}),
                     configuration(native_update | {"reasoning": {"effort": "not-a-native-effort"}}),
                     configuration(native_update | {"reasoning": {"effort": ["xhigh"]}})]
        untrusted = [response(native_update),
                     configuration(native_update, {"client_authored": True, "harness_authored_configuration": True}),
                     configuration(native_update, {"client_authored": False, "harness_authored_configuration": 1})]
        for body, reason in [
            *((meta + start + delivery + item + final + complete, "only a native reasoning effort")
              for item in malformed),
            *((meta + start + delivery + item + final + complete, "native harness authorship")
              for item in untrusted),
            (meta + start + update + delivery + final + complete, "precede the first assistant answer"),
            (meta + start + delivery + final + update + complete, "precede the first assistant answer"),
            (meta + start + delivery + update * 2 + final + complete, "ambiguous"),
            (meta + start + delivery + update + response({"type": "function_call", "name": "exec_command"})
             + final + complete, "used a tool"),
        ]:
            with self.subTest(reason=reason):
                child.write_text(body)
                blocked = self.call(fixture, ["host-event", "creation"], *flags, *native_flags)
                self.assertEqual("blocked", blocked["status"], blocked)
                self.assertIn(reason, blocked["reason"])
                self.assertEqual(before, fixture.sha)

        child.write_text(meta + start + delivery + update + final + complete)
        bound = self.call(fixture, ["host-event", "creation"], *flags, *native_flags)
        self.assertEqual("bound", bound["status"], bound)
        self.assertEqual({"effort": "xhigh", "sha256": records.digest(update.encode())},
                         bound["native_creation_evidence"]["startup"]["configuration_update"])
        self.assert_bound_replay(fixture, bound, flags, native_flags)

    def test_codex_startup_accepts_only_the_original_parent_app_result_before_the_first_turn(self):
        for method, segment in (("create_thread", None),
                                ("send_message_to_thread", "00000000-0000-4000-8000-000000000001")):
            with self.subTest(method=method):
                fixture = self.unbound()
                flags = self.creation_flags(self.claim(fixture, register=True))
                launch = self.call(fixture, ["host-event", "creation"], *flags)
                before = fixture.sha
                name = launch["native_arguments"]["task_name"]
                agent = "/root/" + name
                native_flags = self.codex_creation(
                    fixture, launch["dispatch_marker"], task_name=name, segment=segment,
                )
                parent = Path(native_flags[1])
                parent_meta, call, result = parent.read_text().splitlines(keepends=True)
                if segment:
                    call = json.dumps(json.loads(call) | {"timestamp": "2026-12-04T23:59:50Z"}) + "\n"
                child, activity = codex_startup_fixture(
                    fixture.native, owner=fixture.owner, workspace=fixture.root, agent=agent,
                    acknowledgment=launch["startup_acknowledgment"], role="xy-backend",
                )
                child_meta, start, delivery, final, complete = child.read_text().splitlines(keepends=True)
                activity_line = json.dumps(activity) + "\n"
                parent_receipt = {"type": "response_item", "payload": {
                    "type": "function_call_output", "namespace": "codex_app", "name": method,
                    "id": "fco_" + uuid4().hex, "output": '{"threadId":"fixture"}',
                    "internal_chat_message_metadata_passthrough": {
                        "turn_id": str(uuid4()), "create_time": 1796520000.0,
                    },
                }}
                # 原生宿主会在子日志重新打上外层时间，保持回执对象及其 ID 不变。
                parent_line = json.dumps(parent_receipt | {"timestamp": "2026-12-04T23:58:00Z"}) + "\n"
                child_line = json.dumps(parent_receipt | {"timestamp": "2026-12-04T23:59:59Z"}) + "\n"
                child_complete = delivery + final + complete

                for label, parent_body, child_body in (
                    ("absent from parent", parent_meta + call + activity_line + result,
                     child_meta + child_line + start + child_complete),
                    ("parent result after spawn", parent_meta + call + parent_line + activity_line + result,
                     child_meta + child_line + start + child_complete),
                    ("changed payload", parent_meta + parent_line + call + activity_line + result,
                     child_meta + child_line.replace("fixture", "different") + start + child_complete),
                    ("duplicate parent result", parent_meta + parent_line * 2 + call + activity_line + result,
                     child_meta + child_line + start + child_complete),
                    ("parent result ID reused with altered payload",
                     parent_meta + parent_line + parent_line.replace("fixture", "different") + call + activity_line + result,
                     child_meta + child_line + start + child_complete),
                    ("duplicate child result", parent_meta + parent_line + call + activity_line + result,
                     child_meta + child_line * 2 + start + child_complete),
                    ("child result ID reused with altered payload",
                     parent_meta + parent_line + parent_line.replace("fixture", "different") + call + activity_line + result,
                     child_meta + child_line + child_line.replace("fixture", "different") + start + child_complete),
                    ("result inside the child turn", parent_meta + parent_line + call + activity_line + result,
                     child_meta + start + child_line + child_complete),
                    ("child tool before starting", parent_meta + parent_line + call + activity_line + result,
                     child_meta + child_line.replace('function_call_output', 'function_call') + start + child_complete),
                ):
                    with self.subTest(case=label):
                        parent.write_text(parent_body)
                        child.write_text(child_body)
                        blocked = self.call(fixture, ["host-event", "creation"], *flags, *native_flags)
                        self.assertEqual("blocked", blocked["status"], blocked)
                        self.assertEqual(before, fixture.sha)

                child.write_text(child_meta + child_line + start + child_complete)
                receipt_source = parent
                if segment:
                    later_name = "ffffffff-ffff-4fff-bfff-ffffffffffff"
                    receipt_source = parent.with_name(parent.name.replace(segment, later_name))
                    receipt_source.write_text(parent_meta + parent_line)
                    parent.write_text(parent_meta + parent_line + call + activity_line + result)
                    duplicate = self.call(fixture, ["host-event", "creation"], *flags, *native_flags)
                    self.assertEqual("blocked", duplicate["status"], duplicate)
                    self.assertEqual(before, fixture.sha)
                    parent.write_text(parent_meta + call + activity_line + result)
                    receipt_source.write_text(parent_meta.replace(str(fixture.root), str(fixture.root.parent)) + parent_line)
                    wrong_project = self.call(fixture, ["host-event", "creation"], *flags, *native_flags)
                    self.assertIn("original PM and project", wrong_project["reason"])
                    self.assertEqual(before, fixture.sha)
                    receipt_source.write_text(parent_meta + parent_line.replace("23:58:00Z", "23:59:55Z"))
                    after_call = self.call(fixture, ["host-event", "creation"], *flags, *native_flags)
                    self.assertIn("before the original parent call", after_call["reason"])
                    self.assertEqual(before, fixture.sha)
                    receipt_source.write_text(parent_meta + parent_line)
                else:
                    parent.write_text(parent_meta + parent_line + call + activity_line + result)
                bound = self.call(fixture, ["host-event", "creation"], *flags, *native_flags)
                self.assertEqual("bound", bound["status"], bound)
                self.assertEqual(agent, bound["agent_ref"]["agent_id"])
                self.assertEqual([{"path": str(receipt_source), "sha256": records.digest(parent_line.encode())}],
                                 bound["native_creation_evidence"]["startup"]["inherited_app_evidence"])

    def test_packaged_host_rejects_unmarked_binding_and_release_without_mutating_the_claim(self):
        fixture = self.unbound()
        claim = self.claim(fixture, register=True)
        self.assertNotIn("native_creation_host", fixture.writer())
        before = fixture.original.read_bytes()
        policy = ManagedCreationDispatch("codex")
        with self.assertRaisesRegex(ValueError, "original native host"):
            task_pool.bind(fixture.root, fixture.pm, claim, {"host": "codex", "agent_id": fixture.agent}, policy=policy)
        with self.assertRaisesRegex(ValueError, "original native host"):
            task_pool.operate(fixture.root, fixture.pm, "release", CAPACITY, receipt=claim,
                              outcome="definitely_not_created", policy=policy)
        with self.assertRaisesRegex(ValueError, "acknowledgment protocol"):
            policy.require_current_claim({"native_creation_host": "codex"}, claim)
        self.assertEqual(before, fixture.original.read_bytes())

    def test_current_fallback_requires_startup_and_native_release(self):
        fixture = self.unbound()

        task_pool.register(fixture.root, fixture.pm, str(fixture.original), fixture.sha, None)
        with patch.object(host_events, "require_codex_user_role"):
            claim = task_pool.operate(fixture.root, fixture.pm, "claim", CAPACITY, target=fixture.target,
                                      expected=fixture.sha, policy=ManagedCreationDispatch("codex"))
        self.assertEqual("codex", fixture.writer()["native_creation_host"])
        self.assertEqual(task_pool.CODEX_ACK, claim["dispatch_marker"])
        before = fixture.sha
        with self.assertRaisesRegex(ValueError, "via host-event creation"):
            task_pool.bind(fixture.root, fixture.pm, claim, {"host": "codex", "agent_id": fixture.agent})
        with self.assertRaisesRegex(ValueError, "via host-event creation"):
            task_pool.operate(fixture.root, fixture.pm, "release", CAPACITY, receipt=claim, outcome="definitely_not_created")
        retained = task_pool.operate(fixture.root, fixture.pm, "release", CAPACITY, receipt=claim, outcome="unknown")
        self.assertEqual(("retained", before), (retained["status"], fixture.sha))
        flags = self.creation_flags(claim)
        launch = self.call(fixture, ["host-event", "creation"], *flags)
        marker = launch["dispatch_marker"]
        native_flags = self.codex_creation(fixture, marker)
        pending = self.call(fixture, ["host-event", "creation"], *flags, *native_flags)
        self.assertEqual(("waiting", before), (pending["status"], fixture.sha))
        parent = Path(native_flags[1])
        rows = parent.read_text().splitlines(keepends=True)
        _, activity = codex_startup_fixture(fixture.native, owner=fixture.owner, workspace=fixture.root,
            agent="/root/" + self.fallback_name(fixture, marker), acknowledgment=launch["startup_acknowledgment"], role="xy-backend")
        parent.write_text(rows[0] + rows[1] + json.dumps(activity) + "\n" + rows[2])
        bound = self.call(fixture, ["host-event", "creation"], *flags, *native_flags)
        self.assertEqual(("bound", "/root/" + self.fallback_name(fixture, marker)), (bound["status"], bound["agent_ref"]["agent_id"]))

    def test_packaged_recover_keeps_unproven_claim_occupied(self):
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
                with patch.object(pool_cli, "packaged_host", return_value=host):
                    self.assertEqual("recovered", invoke(fixture, "recover")["status"])
                    with task_pool._index(fixture.root, fixture.pm, create=False) as (index, _):
                        index_before = index.read_bytes()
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
                    recovered = invoke(legacy, "recover")
                    self.assertEqual("recovered", recovered["status"])
                    self.assertEqual(claim, self.call(legacy, ["claim-receipt"]))
                    bound = invoke(legacy, "bind", "--receipt", saved["path"], "--host", host, "--agent-id", legacy.agent)
                self.assertEqual("bound", bound["status"])

    def test_codex_creation_only_accepts_the_original_named_role(self):
        fixture = self.unbound()
        claim = self.creation_flags(self.claim(fixture, register=True))
        marker = self.call(fixture, ["host-event", "creation"], *claim)["dispatch_marker"]
        start = fixture.sha
        for role in ("xy-web", "default", None):
            with self.subTest(role=role):
                event = self.codex_creation(fixture, marker, role=role)
                blocked = self.call(fixture, ["host-event", "creation"], *claim, *event)
                self.assertIn("different role", blocked["reason"])
                self.assertEqual(start, fixture.sha)
        event = self.codex_creation(fixture, marker)
        self.assertEqual("bound", self.call(fixture, ["host-event", "creation"], *claim, *event)["status"])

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

    def test_claude_foreground_completed_result_requires_consistent_marked_call_and_identity(self):
        fixture = self.unbound()
        fixture.host, fixture.pm, fixture.agent = "claude", "claude:" + fixture.owner, "fixture-child"
        flags = self.creation_flags(self.claim(fixture, register=True))
        before = fixture.sha
        marker = self.call(fixture, ["host-event", "creation"], *flags)["dispatch_marker"]
        role = "xy-workflow:xy-backend"
        home, evidence = self.claude_creation(fixture, marker, role=role)
        path = Path(evidence[1])
        call, result = map(json.loads, path.read_text().splitlines())
        call["message"]["role"] = "assistant"
        result["message"]["role"] = "user"
        del result["message"]["content"][0]["is_error"]
        # Claude Code 前台 Agent 的真实 completed 形态：返回 agentType，但不重复 description。
        output = {"status": "completed", "agentId": fixture.agent, "agentType": role, "totalToolUseCount": 0,
                  "content": [{"type": "text", "text": "READY"}]}
        result["toolUseResult"] = output

        def write_rows(*rows):
            path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

        def returned(**fields):
            return {**result, "toolUseResult": {**output, **fields}}

        def message_role(row, wrong):
            return {**row, "message": {**row["message"], "role": wrong}}

        tool = call["message"]["content"][0]
        older_call = {**call, "message": {**call["message"], "content": [
            {**tool, "input": {**tool["input"], "description": "xyh_old_claim"}}
        ]}}
        absent_returned_role = {**result, "toolUseResult": {
            key: value for key, value in output.items() if key != "agentType"
        }}
        # 所有负例均沿正式领取绑定入口检查，并在拒绝后核对原件摘要未改变。
        cases = (
            ("premature tool", (call, returned(totalToolUseCount=1)), "blocked"),
            ("boolean tool count", (call, returned(totalToolUseCount=False)), "blocked"),
            ("missing tool count", (call, returned(totalToolUseCount=None)), "blocked"),
            ("blocked response", (call, returned(content=[{"type": "text", "text": "Blocked"}])), "blocked"),
            ("missing response", (call, returned(content=[])), "blocked"),
            ("extra response", (call, returned(content=output["content"] * 2)), "blocked"),
            ("returned role differs", (call, returned(agentType="xy-workflow:xy-web")), "blocked"),
            ("returned role null", (call, returned(agentType=None)), "blocked"),
            ("returned marker differs", (call, returned(description="xyh_old_claim")), "blocked"),
            ("returned marker null", (call, returned(description=None)), "blocked"),
            ("legacy marker cannot override returned role",
             (call, returned(status="async_launched", description=marker, agentType="xy-workflow:xy-web")), "blocked"),
            ("returned marker and role both absent", (call, absent_returned_role), "waiting"),
            ("async missing repeated marker", (call, returned(status="async_launched")), "waiting"),
            ("wrong user message role", (call, message_role(result, "assistant")), "blocked"),
            ("wrong assistant message role", (message_role(call, "user"), result), "blocked"),
            ("old claim marker", (older_call, result), "blocked"),
            ("wrong session", (call, {**result, "sessionId": str(uuid4())}), "blocked"),
            ("wrong project", (call, {**result, "cwd": str(fixture.root.parent)}), "blocked"),
            ("wrong parent", (call, {**result, "parentUuid": str(uuid4())}), "blocked"),
            ("wrong source", (call, {**result, "sourceToolAssistantUUID": str(uuid4())}), "blocked"),
            ("sidechain result", (call, {**result, "isSidechain": True}), "blocked"),
            ("duplicate result", (call, result, result), "blocked"),
            ("duplicate call", (call, call, result), "blocked"),
            ("unpaired result", (result,), "waiting"),
        )
        with patch.object(host_events, "_claude_projects", return_value=home):
            for label, rows, expected in cases:
                with self.subTest(case=label):
                    write_rows(*rows)
                    observed = self.call(fixture, ["host-event", "creation"], *flags, *evidence)
                    self.assertEqual(expected, observed["status"], observed)
                    self.assertEqual(before, fixture.sha)

            write_rows(call, result)
            bound = self.call(fixture, ["host-event", "creation"], *flags, *evidence)
            self.assertEqual(("bound", fixture.agent), (bound["status"], bound["agent_ref"]["agent_id"]))
            self.assert_bound_replay(fixture, bound, flags, evidence)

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
        # 由同一个冻结命令实际产生成功和失败两份封存证据；仅改退出码会先被原日志校验拒绝。
        trigger = fixture.scratch / "fail-build"
        command = f"if test -f {shlex.quote(str(trigger))}; then echo failed; exit 7; fi; " + writer_fixture.BUILD["run"]
        with patch.dict(writer_fixture.BUILD, run=command):
            fixture.start()
            trigger.touch()
            failed_ref = fixture.make_verification("failed-verification.json")
        failed = records.decode(Path(failed_ref["path"]).read_bytes())["checks"][0]
        self.assertEqual(7, failed["exit_code"])
        self.assertIn("run_evidence", failed)
        current = fixture.sha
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
