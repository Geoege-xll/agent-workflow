"""Harness round trips on a physical temporary project with native turns."""
import json
import os
from pathlib import Path
import shlex
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.harness.dispatch import session_flow, session_workspace, shared_workspace, write_guard
from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError
from tests.harness.dispatch import test_session_native as native
from tests.harness.dispatch.session_fixtures import user_turn


class SharedWorkspaceTest(unittest.TestCase):
    def setUp(self):
        fixture = self.fixture = native.NativeSessionTest()
        self.addCleanup(fixture.doCleanups)
        with patch.object(native, "TemporaryDirectory", lambda: TemporaryDirectory(prefix="shared workspace ")):
            fixture.setUp()
        self.root, self.cli = fixture.root, fixture.cli
        self.board = self.root / "board"
        self.note = self.root / "unrelated"
        self.note.write_text("user notes")
        self.guard = lambda: write_guard.view(self.root)
        self.enterContext(patch.object(session_workspace, "create", side_effect=AssertionError("no copy")))
        self.enterContext(patch.object(session_workspace, "land", side_effect=AssertionError("no copy-back")))

    def approve(self, **changes):
        self.fixture.spec.update({"locks": ["ddl:board"], **changes})
        self.cli("propose", task=self.fixture.spec)
        self.cli("authorize")

    def reserve(self, name="A", *, joint=False, contract=False):
        options = dict(native_fields=["agent_type", "task_name", "fork_turns", "message", "model", "reasoning_effort"]) if contract else {}
        launch = self.cli("integrate" if joint else "start", id=name, default_workspace=True,
                          capacity={"host_available_subagents": 1}, **({"phase": "start"} if joint else {}), **options)
        self.assertEqual(launch["workspace"], str(self.root))
        self.assertTrue(launch["shared_workspace"])
        if launch["kind"] != "consultant":
            self.assertEqual(len(self.guard()), 1)
        self.marker = launch["marker"]
        return launch

    def spawn(self, launch, name="worker", *, ready=True, policy=None, role=None):
        f = self.fixture
        self.thread = str(uuid4())
        self.agent = "/root/" + name
        self.child = f.parent.with_name(f.parent.name.replace(f.owner, self.thread))
        args = dict(task_name=name, message=launch["prompt"], **launch["profile"]["native_arguments"])
        f.append(f.parent,
                 dict(type="response_item", payload=dict(type="function_call", namespace="collaboration",
                      name="spawn_agent", call_id=name, arguments=json.dumps(args))),
                 dict(type="event_msg", payload=dict(type="item_completed", thread_id=f.owner,
                      item=dict(type="SubAgentActivity", kind="started", id=name,
                                agent_path=self.agent, agent_thread_id=self.thread))))
        spawn = dict(parent_thread_id=f.owner, depth=1, agent_path=self.agent,
                     agent_role=role or args.get("agent_type", "default"))
        f.append(self.child, dict(type="session_meta", payload=dict(id=self.thread, cwd=str(self.root),
                 source=dict(subagent=dict(thread_spawn=spawn)))))
        if ready:
            self.turn("READY " + self.marker, policy=policy)

    def bind(self, name="A", *, joint=False, compact=False):
        if getattr(self, "legacy", False) and not joint:
            native.restore_legacy_binding(self.root, self.fixture.pm, name)
        self.bound = self.cli("integrate" if joint else "bind", id=name, agent=self.agent, thread=self.thread,
                              compact=compact, **({"phase": "bind"} if joint else {}))
        return self.bound

    def writer(self, **spec):
        self.approve(**spec)
        self.spawn(self.reserve())
        self.assertEqual(self.bind()["status"], "writing")

    def followup(self, target, message):
        return dict(type="response_item", payload=dict(type="function_call", namespace="collaboration",
                    name="followup_task", call_id=str(uuid4()), arguments=json.dumps(dict(target=target, message=message))))

    def interaction(self, call_id, *, stage="item_completed"):
        return dict(type="event_msg", payload=dict(type=stage, thread_id=self.fixture.owner,
                    item=dict(type="SubAgentActivity", kind="interacted", id=call_id,
                              agent_path=self.agent, agent_thread_id=self.thread)))

    def dispatch(self):
        return session_flow.parallel_turn(self.root, self.fixture.pm, ["dispatch", "A"])

    def assert_activation_message(self, bound, follow=None, *, agent=None, marker=None):
        if follow is None:
            prompt = bound["app_server_turn"]["input"][0]["text"]
            follow = json.loads(prompt[prompt.index("{"):])
        self.assertEqual(agent or self.agent, follow["target"])
        message = follow["message"]
        path = bound["instructions"]["activation_file"]
        payload = json.loads(message[message.index('{"scope":'):])
        self.assertEqual(path, payload["instructions"]["activation_file"])
        self.assertNotIn("first_read", payload["instructions"])
        self.assertIn("READY " + bound["marker"], message)
        self.assertIn("workspace " + str(self.root), message)
        self.assertEqual(marker or self.marker, bound["marker"])
        self.assertTrue(Path(path).is_file())
        prefix = "text(await tools.exec_command({cmd:"
        commands = [line for line in message.splitlines() if line.startswith(prefix)]
        self.assertEqual(1, len(commands))
        self.assertIn('// @exec: {"max_output_tokens":30000}\n' + commands[0], message)
        command, end = json.JSONDecoder().raw_decode(commands[0][len(prefix):])
        self.assertEqual(",max_output_tokens:30000}));", commands[0][len(prefix) + end:])
        self.assertEqual("cat -- " + shlex.quote(path), command)
        self.assertEqual(["cat", "--", path], shlex.split(command))
        self.assertEqual(2, message.count(path))
        return command

    def test_native_shared_activation_json_keeps_bound_path_with_spaces(self):
        self.contract_writer()
        self.assertIn(" ", str(self.root))
        self.assertIn(" ", self.bound["instructions"]["activation_file"])
        command = self.assert_activation_message(self.bound)
        parallel = self.dispatch()["cli_prompt"]
        follow, = json.loads(parallel[parallel.index('[{"target"'):])
        self.assertEqual(command, self.assert_activation_message(self.bound, follow))
        self.board.write_text("board")
        calls = self.command(command, Path(self.bound["instructions"]["activation_file"]).read_text())
        for path in self.bound["instructions"]["skill_files"]:
            calls.extend(self.command("cat -- " + shlex.quote(path), Path(path).read_text()))
        calls.extend(self.command("cat board", "board"))
        self.turn("DELIVERED " + self.marker, message=follow["message"], calls=calls)
        self.assertEqual("awaiting_qa", self.cli("deliver", auto_evidence=True)["status"])

    def test_parallel_dispatch_preserves_each_bound_activation_path(self):
        self.contract_writer()
        first, first_agent, first_marker = self.bound, self.agent, self.marker
        f = self.fixture
        user_turn(f.home, self.root, f.pm, "请追加订单明细")
        spec = dict(f.spec, id="B", goal="订单明细", locks=["ddl:details"], paths=["details"],
                    commands=["cat details"], append=True)
        self.cli("propose", id="B", task=spec)
        self.cli("authorize", id="B")
        fields = ["agent_type", "task_name", "fork_turns", "message", "model", "reasoning_effort"]
        launch = self.cli("start", id="B", default_workspace=True, native_fields=fields,
                          capacity={"host_available_subagents": 1})
        self.marker = launch["marker"]
        self.spawn(launch, launch["task_name"])
        second = self.bind("B")
        prompt = session_flow.parallel_turn(self.root, f.pm, ["dispatch", "A", "B"])["cli_prompt"]
        first_follow, second_follow = json.loads(prompt[prompt.index('[{"target"'):])
        self.assert_activation_message(first, first_follow, agent=first_agent, marker=first_marker)
        self.assert_activation_message(second, second_follow)
        self.assertNotIn(first["instructions"]["activation_file"], second_follow["message"])
        self.assertNotIn(second["instructions"]["activation_file"], first_follow["message"])

    def test_literal_native_task_contract_binds_a_single_tool_free_ready(self):
        self.approve()
        launch = self.reserve(contract=True)
        self.spawn(launch, launch["task_name"], ready=False)
        original = self.child.read_bytes()
        self.turn("READY")
        with self.assertRaisesRegex(TaskGraphError, "initial contract readiness"):
            self.bind()
        self.child.write_bytes(original)
        self.turn("READY " + self.marker)
        self.assertEqual("writing", self.bind()["status"])
        self.assertIn(launch["task_name"], self.dispatch()["cli_prompt"])

    def contract_writer(self, **spec):
        self.approve(**spec)
        launch = self.reserve(contract=True)
        self.spawn(launch, launch["task_name"])
        self.bind()
        return launch

    def test_parallel_dispatch_checks_direct_child_name_path_and_thread(self):
        launch = self.contract_writer()
        f = self.fixture
        opaque = "gAAAAA" + "a" * 240 + "=="
        f.append(f.parent, self.followup("/root/other/" + launch["task_name"], opaque))
        prompt = self.dispatch()["cli_prompt"]
        message = json.loads(prompt[prompt.index('[{"target"'):])[0]["message"]
        original = f.parent.read_bytes()
        with patch.object(session_flow.host_dispatch, "shared_turn") as turn:
            for target in (launch["task_name"], self.agent, self.thread):
                for kind, text in (("opaque", opaque), ("activation", message), ("plain", "continue"), ("empty", "")):
                    f.parent.write_bytes(original)
                    f.append(f.parent, self.followup(target, text))
                    with self.subTest(target=target, kind=kind), self.assertRaisesRegex(
                            TaskGraphError, "already dispatched"):
                        self.dispatch()
            turn.assert_not_called()

    def test_parallel_dispatch_rejects_orphan_native_interaction(self):
        self.contract_writer()
        f = self.fixture
        original = f.parent.read_bytes()
        with patch.object(session_flow.host_dispatch, "shared_turn") as turn:
            for stage in ("item_completed", "item_started"):
                f.parent.write_bytes(original)
                f.append(f.parent, self.interaction(str(uuid4()), stage=stage))
                with self.subTest(stage=stage), self.assertRaisesRegex(TaskGraphError, "already dispatched"):
                    self.dispatch()
            turn.assert_not_called()

    def test_parallel_dispatch_requires_complete_stable_parent_history(self):
        launch = self.contract_writer()
        f = self.fixture
        row = self.followup(launch["task_name"], "Read " + self.marker)
        original = f.parent.read_bytes()
        with patch.object(session_flow.host_dispatch, "shared_turn") as turn:
            f.parent.write_bytes(original + json.dumps(row).encode()[:-5])
            with self.assertRaises(TaskGraphError):
                self.dispatch()
            f.parent.write_bytes(original)
            metadata = session_flow.native_evidence.pm_inputs._pm_metadata

            def append_during_scan(*args):
                metadata(*args)
                f.append(f.parent, dict(type="event_msg", payload=dict(type="token_count")))

            with patch.object(session_flow.native_evidence, "_pm_metadata", side_effect=append_during_scan):
                with self.assertRaisesRegex(TaskGraphError, "stable"):
                    self.dispatch()
            turn.assert_not_called()

    def start_patch_review(self):
        self.delivered()
        self.spawn(self.reserve(), "reviewer")
        self.bind()

    def test_parallel_dispatch_distinguishes_calls_before_and_after_reuse_ready(self):
        launch = self.contract_writer()
        f = self.fixture
        writer = self.agent, self.thread, self.child
        self.start_patch_review()
        opaque = self.followup(launch["task_name"], "gAAAAA" + "a" * 240 + "==")
        f.append(f.parent, opaque, self.interaction(opaque["payload"]["call_id"]))
        self.turn("FAIL " + self.marker)
        self.cli("review", verdict="FAIL")
        self.cli("retry", rework_reason="明确重新开发以验证原生复用协议")
        self.agent, self.thread, self.child = writer
        again = self.cli("start", default_workspace=True, reuse_agent=self.agent,
                         capacity={"host_available_subagents": 1})
        self.marker = again["marker"]
        ready = self.followup(self.agent, again["prompt"])
        before_ready = f.parent.read_bytes()
        call_id = ready["payload"]["call_id"]
        handshake = (ready, self.interaction(call_id, stage="item_started"), self.interaction(call_id))
        f.append(f.parent, *handshake)
        self.turn("READY " + self.marker)
        self.bind()
        self.assertIn(self.marker, self.dispatch()["cli_prompt"])
        original = f.parent.read_bytes()
        for index in range(len(handshake) + 1):
            f.parent.write_bytes(before_ready)
            f.append(f.parent, *handshake[:index], self.interaction(str(uuid4())), *handshake[index:])
            with self.subTest(interaction=index), self.assertRaisesRegex(TaskGraphError, "already dispatched"):
                self.dispatch()
        for message in ("gAAAAA" + "b" * 240 + "==", "continue", ""):
            f.parent.write_bytes(original)
            f.append(f.parent, self.followup(launch["task_name"], message))
            with self.subTest(message=message[:8]), self.assertRaisesRegex(TaskGraphError, "already dispatched"):
                self.dispatch()

    def command(self, cmd, output):
        uid = str(uuid4())
        return [dict(type="response_item", payload=dict(type="function_call", name="exec_command", call_id=uid,
                     arguments=json.dumps(dict(cmd=cmd, workdir=str(self.root))))),
                dict(type="response_item", payload=dict(type="function_call_output", call_id=uid,
                     output=json.dumps(dict(exit_code=0, output=output))))]

    def turn(self, text, *, policy=None, activate=False, message=None, calls=()):
        turn = str(uuid4())
        events = [dict(type="event_msg", payload=dict(type="task_started", turn_id=turn))]
        if policy is not False:
            context = dict(turn_id=turn, cwd=str(self.root), sandbox_policy={"type": "read-only"},
                           approval_policy="never")
            context.update(policy or {})
            events.append(dict(type="turn_context", payload=context))
        activation_file = self.bound["instructions"].get("activation_file") if activate else None
        if activate and not activation_file:
            message = message or (self.bound["activation"] + "\n" + json.dumps(self.bound["scope"]))
        if message:
            events.append(dict(type="event_msg", payload=dict(type="user_message", message=message)))
        if activate:
            if activation_file:
                events.extend(self.command("cat -- " + shlex.quote(activation_file), Path(activation_file).read_text()))
            for file in self.bound["instructions"]["skill_files"]:
                events.extend(self.command("cat -- " + shlex.quote(file), Path(file).read_text()))
            for run in self.bound["instructions"].get("review_runs", []):
                events.extend(self.command("cat -- " + shlex.quote(run["path"]), Path(run["path"]).read_text()))
        events.extend(calls)
        events.append(dict(type="event_msg", payload=dict(type="task_complete", turn_id=turn,
                           last_agent_message=text)))
        self.fixture.append(self.child, *events)

    def edit(self, edits=None, **kwargs):
        if edits is None:
            edits = [dict(path="board", before=None, after="board")]
        self.turn("PATCH " + self.marker + "\n" + json.dumps(edits), activate=True, **kwargs)

    def apply(self):
        return self.cli("deliver", phase="patch")

    def runs(self, *, reviewer=False, prompt=None, report=None, standards=(), **kwargs):
        command = self.command("cat board", self.board.read_text())
        calls = []
        for path in standards:
            calls.extend(self.command("cat -- " + shlex.quote(path), (self.root / path).read_text()))
        calls.extend(command)
        verdict = self.fixture.terminal("PASS" if reviewer else "DELIVERED", self.marker, report)
        self.turn(verdict, message=prompt, activate=True, calls=calls, **kwargs)
        path = self.root / (str(uuid4()) + ".jsonl")
        self.fixture.append(path, *command)
        return [dict(command="cat board", agent_id=self.agent, exit_code=0,
                     path=path.name, sha256=records.digest(path.read_bytes()))]

    def delivered(self):
        self.board.write_text("board")
        self.assertEqual(self.cli("deliver", runs=self.runs())["status"], "awaiting_qa")
        self.assertFalse(self.guard())

    def test_malformed_rejection_keeps_current_delivery_for_review_only(self):
        self.writer(acceptance_items=["查看完整订单", "隐藏未授权字段"])
        self.delivered()
        self.spawn(self.reserve(), "reviewer")
        self.bind()
        with session_flow._plan(self.root, self.fixture.pm, write=False) as (state, _):
            before = state["tasks"]["A"]["delivery"]
        rows = [dict(task_id="A", item="查看完整订单", verdict="PASS", finding="已核对",
                     run_index=0, uncovered_reason=""),
                dict(task_id="A", item="隐藏未授权字段", verdict="UNCOVERED", finding="", run_index=None)]
        self.turn("SKILL_EVIDENCE " + json.dumps(dict(acceptance_results=rows)) + "\nFAIL " + self.marker)
        result = self.cli("review", verdict="FAIL")
        self.assertEqual("review_rejected", result["review_issue"])
        self.assertFalse(self.guard())
        with self.assertRaisesRegex(TaskGraphError, "unclassified rejection"):
            self.cli("retry")
        with session_flow._plan(self.root, self.fixture.pm, write=False) as (state, _):
            self.assertEqual(before, state["tasks"]["A"]["delivery"])
        self.assertEqual("awaiting_qa", self.cli("retry", review_only=True)["status"])
        with session_flow._plan(self.root, self.fixture.pm, write=False) as (state, _):
            self.assertEqual(before, state["tasks"]["A"]["delivery"])

    def test_native_direct_delivery_then_independent_review_and_close(self):
        self.writer()
        self.delivered()
        self.spawn(self.reserve(), "reviewer")
        self.assertEqual(self.bind()["status"], "reviewing")
        self.assertFalse(write_guard.conflicts(self.root, ["ddl:vehicles"]))
        self.assertEqual(self.cli("review", verdict="PASS", runs=self.runs(reviewer=True))["status"], "accepted")
        self.assertFalse(self.guard())
        self.cli("close", controlled_document_projection=native.NO_DOCS)
        self.assertEqual(self.cli("view")["tasks"][0]["status"], "closed")
        self.assertEqual(self.note.read_text(), "user notes")
        self.board.write_text("new user edit")
        self.assertEqual(self.cli("view")["tasks"][0]["status"], "recheck_required")

    def test_shared_prototype_prepares_and_reuses_the_same_writer_for_verified_feedback(self):
        self.prototype_round_trip(direct=True)

    def prototype_round_trip(self, *, direct):
        self.legacy = not direct
        from lib.documents import prototype_review, prototype_service as service, prototype_templates
        from lib.hosts import factory
        from product.release_channels import VERSION_SOURCE
        from tests.prototype.test_prototype_workspace import write_valid_project, bind_requirement_documents
        f = self.fixture
        self.root = f.root = write_valid_project(f.home / "design")
        bind_requirement_documents(self.root)
        f.owner = str(uuid4())
        f.pm = "codex:" + f.owner
        os.environ["CODEX_THREAD_ID"] = f.owner
        user_turn(f.home, self.root, f.pm, "请制作星河看板，仅制作原型")
        f.parent = next(f.logs.rglob("*" + f.owner + ".jsonl"))
        self.enterContext(patch.object(prototype_review, "default_data_dir", return_value=f.home / "reviews"))
        self.enterContext(patch.object(prototype_templates, "user_storage_root", return_value=f.home / "templates"))
        # No sockets or long-lived service in this test. Use real mount, context,
        # source, binding and feedback checks with only the service transport replaced.
        def launch(config, fd):
            context, *_ = service.capture_live(self.root, config["adapter"], config["plan"], config["request_id"],
                                               config["pages"], data_dir=Path(config["data_dir"]))
            connection = dict(schema_version=5, pid=99999, port=31337, instance=config["instance"],
                              token="a"*48, management="b"*48, context=context)
            service.replace_json(fd, "connection.json", connection)
            return connection
        self.enterContext(patch.object(service, "_launch", side_effect=launch))
        self.enterContext(patch.object(service, "_active", return_value=True))
        self.enterContext(patch.object(service, "_stop"))
        assets = {k: (factory.ROOT / "templates/prototype" / k).read_bytes() for k in ("page.html", "prototype.css")}
        prototype_templates.resolve_resources("templates", "prototype", (factory.ROOT / VERSION_SOURCE).read_text().strip(),
                                              assets, provision=True)
        plan = "docs/plans/settings.md"
        name = "docs/standards/prototype/new.html"
        page = self.root / name
        import subprocess
        from lib.harness.qa import session_delivery
        scope = dict(ui="prototype_only", role="xy-uiux", paths=[name])
        command = session_delivery.prototype_command(self.root, scope, "codex", shared=True)
        self.writer(role="xy-uiux", ui="prototype_only", paths=[name], commands=[command],
                    inputs=[plan, "docs/standards/prototype/prototype.css"])
        templates = self.bound["instructions"]["prototype_templates"]["assets"]
        calls = []
        for entry in templates.values():
            calls.extend(self.command("cat -- " + shlex.quote(entry["path"]), Path(entry["path"]).read_text()))
        body = assets["page.html"].decode().replace('data-prototype-plan-source=""',
                f'data-prototype-plan-source="{plan}"').replace('<span>尚未绑定需求文档</span>',
                '<a href="../../plans/settings.md" data-prototype-document="markdown" target="_blank" rel="noopener">需求</a>')
        body = body.replace('<div class="prototype-placeholder"><p>产品页面内容</p></div>', '<p>真实订单列表</p>')
        if direct:
            page.write_text(body)
        else:
            self.edit([dict(path=name, before=None, after=body)], calls=calls)

        def deliver(*, feedback=False):
            prompt = None if direct else self.apply()["verification_prompt"]
            if feedback:
                # Keep the test-only review mount selected for the second validation.
                from contextlib import chdir, redirect_stdout
                from io import StringIO
                from lib.documents import validate_prototype_workspace
                with chdir(self.root), redirect_stdout(StringIO()) as output:
                    self.assertEqual(validate_prototype_workspace.main(shlex.split(command)[6:]), 0)
                evidence = self.command(command, output.getvalue())
            else:
                result = subprocess.run(shlex.split(command), cwd=self.root, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                evidence = self.command(command, result.stdout)
            self.turn("DELIVERED " + self.marker, message=prompt, activate=direct,
                      calls=calls + evidence if direct else evidence)
            log = self.root / (self.marker + ".jsonl")
            f.append(log, *evidence)
            runs = [dict(command=command, agent_id=self.agent, exit_code=0,
                         path=log.name, sha256=records.digest(log.read_bytes()))]
            with self.assertRaises(TaskGraphError):
                self.cli("deliver", runs=[dict(runs[0], exit_code=1)])
            with self.assertRaises(TaskGraphError):
                self.cli("deliver", runs=[dict(runs[0], command="cat " + name)])
            result = self.cli("deliver", runs=runs)
            self.assertEqual(result["status"], "awaiting_preparation")
            self.assertEqual(result["canvas"], "prepared", result.get("preparation_error"))
            self.assertTrue((page.parent / "xy-viewer/catalog.js").is_file())
            self.assertIn("xy-viewer/entry.js", page.read_text())
            self.assertIn("xy-prototype-verify", result["runtime"]["skills_read"])
            self.assertEqual(result["runtime"]["skill_commands_verified"], ["xy-prototype-verify"])
            self.assertFalse(self.guard())
            return self.cli("visual", phase="prepare", plan=plan)

        prepared = deliver()
        self.assertEqual(prepared["status"], "awaiting_visual")
        reference = {k: prepared[k] for k in ("request_id", "review_id")}
        feedback = dict(schema_version=5, review=reference, anchors=[], items=[dict(id="item-1", number=1,
            operation="modify", target=dict(scope="page", page=name), message="补充说明")])
        retry = self.cli("retry", feedback=feedback, compact=direct)
        if direct:
            self.assertEqual((retry["review_id"], retry["change_count"]), (reference["review_id"], 1))
            self.assertNotIn("rectifications", retry)
        else:
            self.assertIn("rectifications", retry)
        again = self.cli("start", default_workspace=True, reuse_agent=self.agent, capacity={"host_available_subagents": 1})
        self.assertTrue(again["reuse"])
        self.marker = again["marker"]
        f.append(f.parent,
            dict(type="response_item", payload=dict(type="function_call", namespace="collaboration", name="followup_task",
                 call_id="follow", arguments=json.dumps(dict(target=self.agent, message=again["prompt"])))),
            dict(type="event_msg", payload=dict(type="item_completed", thread_id=f.owner, item=dict(type="SubAgentActivity",
                kind="interacted", id="follow", agent_path=self.agent, agent_thread_id=self.thread))))
        self.turn("READY " + self.marker)
        self.assertIn("rectifications", self.bind()["instructions"])
        if direct:
            calls = []
            page.write_text(page.read_text().replace("真实订单列表", "真实订单列表，补充说明"))
        else:
            self.edit([dict(path=name, before="真实订单列表", after="真实订单列表，补充说明")])
        updated = deliver(feedback=True)
        self.assertNotEqual(updated["review_id"], reference["review_id"])
        self.assertIn("真实订单列表，补充说明", page.read_text())

    def test_six_field_transport_inherits_permissions_and_delivers_direct_edits(self):
        self.approve()
        fields = ["agent_type", "task_name", "fork_turns", "message", "model", "reasoning_effort"]
        launch = self.cli("start", default_workspace=True, native_fields=fields,
                          capacity={"host_available_subagents": 1})
        self.marker = launch["marker"]

        def transport(response):
            turn = response["app_server_turn"]
            self.assertEqual(turn["threadId"], self.fixture.owner)
            self.assertEqual(turn["cwd"], str(self.root))
            self.assertEqual(set(turn), {"threadId", "cwd", "input"})
            self.assertEqual(response["cli_arguments"], ["--cd", str(self.root), "resume", self.fixture.owner])
            self.assertEqual(response["cli_prompt"], turn["input"][0]["text"])
            return json.loads(response["cli_prompt"][response["cli_prompt"].index("{"):])

        creation = transport(launch)
        self.assertEqual(creation, dict(launch["profile"]["native_arguments"],
                         task_name=launch["task_name"], message=launch["prompt"]))
        self.assertFalse(set(creation) - set(fields))
        self.spawn(launch, launch["task_name"])
        bound = self.bind()
        follow = transport(bound)
        self.assertEqual(follow["target"], self.agent)
        self.assertIn("READY " + self.marker, follow["message"])
        self.assertIn("workspace " + str(self.root), follow["message"])
        self.assertIn("cat -- " + shlex.quote(bound["instructions"]["activation_file"]), follow["message"])
        self.assertIn("instructions.activation_file", follow["message"])
        self.assertNotIn("first_read", follow["message"])
        self.assert_activation_message(bound, follow)
        self.assertIn("complete task handoff", follow["message"])
        parallel = self.dispatch()["cli_prompt"]
        self.assertEqual(follow, json.loads(parallel[parallel.index('[{"target"'):])[0])
        self.assertNotIn("controller_patch", bound)
        self.assertEqual(launch["required_context"], {"cwd": str(self.root)})
        activation = Path(bound["instructions"]["activation_file"]).read_text()
        self.assertNotIn("PATCH ", activation)
        self.assertIn("Edit directly", activation)
        self.board.write_text("board")
        calls = self.command("rg board .", "board") + self.command("cat board", "board")
        policy = dict(sandbox_policy={"type": "workspace-write", "writable_roots": ["/tmp"]},
                      approval_policy="on-request")
        self.turn("DELIVERED " + self.marker, message=follow["message"], activate=True,
                  policy=policy, calls=calls)
        self.assertTrue(self.guard())
        self.assertEqual(self.cli("deliver", auto_evidence=True)["status"], "awaiting_qa")
        self.assertFalse(self.guard())

    def test_fresh_writer_rejects_patch_even_with_valid_native_edits(self):
        self.writer()
        self.edit()
        for phase in ("patch", "controller_patch"):
            with self.assertRaisesRegex(TaskGraphError, "direct delivery"):
                self.cli("deliver", phase=phase)
        self.assertFalse(self.board.exists())
        self.assertTrue(self.guard())

    def test_direct_delivery_rejects_input_drift_and_retains_guard(self):
        source = self.root / "input.txt"
        source.write_text("original")
        self.writer(inputs=["input.txt"])
        self.board.write_text("board")
        source.write_text("changed")
        self.turn("DELIVERED " + self.marker, activate=True, calls=self.command("cat board", "board"))
        with self.assertRaisesRegex(TaskGraphError, "input changed"):
            self.cli("deliver", auto_evidence=True)
        self.assertTrue(self.guard())
        self.assertEqual(self.board.read_text(), "board")



    def test_shared_reviewer_reads_each_private_automatic_writer_run_before_fresh_checks(self):
        self.contract_writer()
        writer = self.agent
        self.board.write_text("board")
        self.runs()
        self.assertEqual("awaiting_qa", self.cli("deliver", auto_evidence=True)["status"])
        with session_flow._plan(self.root, self.fixture.pm, write=False) as (state, _):
            delivered = state["tasks"]["A"]["delivery"]["runs"]
        launch = self.reserve(contract=True)
        self.spawn(launch, launch["task_name"])
        bound = self.bind(compact=True)
        self.assert_activation_message(bound)
        review_runs = bound["instructions"]["review_runs"]
        self.assertEqual([dict(task_id="A", kind="writer", command=run["command"], agent_id=writer, exit_code=0,
                               path=run["path"], sha256=run["sha256"]) for run in delivered], review_runs)
        private = session_flow.location(self.root, self.fixture.pm)
        for run in review_runs:
            self.assertIn(run["path"], Path(bound["instructions"]["activation_file"]).read_text())
            self.assertNotIn(run["path"], bound["app_server_turn"]["input"][0]["text"])
            self.assertTrue(Path(run["path"]).is_absolute())
            self.assertTrue(Path(run["path"]).is_relative_to(private))
            self.assertEqual(run["sha256"], records.digest(Path(run["path"]).read_bytes()))
        with session_flow._plan(self.root, self.fixture.pm, write=False) as (state, _):
            self.assertEqual({r["path"]: r["sha256"] for r in review_runs},
                             state["tasks"]["A"]["binding"]["shared_review_files"])
        before = self.child.read_bytes()
        self.runs(reviewer=True)
        rows = [json.loads(line) for line in self.child.read_text().splitlines()]
        commands = {"cat -- " + shlex.quote(r["path"]) for r in review_runs}
        omitted = {r["payload"]["call_id"] for r in rows
                   if r.get("payload", {}).get("type") == "function_call"
                   and json.loads(r["payload"].get("arguments", "{}")).get("cmd") in commands}
        filtered = [r for r in rows if r.get("payload", {}).get("call_id") not in omitted]
        self.child.write_text("".join(json.dumps(row) + "\n" for row in filtered))
        with self.assertRaises(TaskGraphError):
            self.cli("review", verdict="PASS", auto_evidence=True)
        self.assertTrue(self.guard())
        self.child.write_bytes(before)
        self.runs(reviewer=True)
        self.assertEqual("accepted", self.cli("review", verdict="PASS", auto_evidence=True)["status"])

    def vehicle_writer(self, role="xy-web"):
        self.contract_writer(role=role, locks=["vehicle-catalog:development-db", "ddl:vehicles"])
        return "STOPPED " + self.marker

    def recover(self, pm=None):
        return session_flow.change(self.root, pm or self.fixture.pm, "recover", {})

    def blocked_pm(self):
        pm = "codex:" + str(uuid4())
        user_turn(self.fixture.home, self.root, pm, "请实现星河看板")
        self.assertEqual([], self.recover(pm)["retained"])
        with patch.dict(os.environ, CODEX_THREAD_ID=pm[6:]):
            session_flow.change(self.root, pm, "propose", dict(task=self.fixture.spec))
            session_flow.change(self.root, pm, "authorize", dict(id="A"))
        self.assertEqual([], session_flow.view(self.root, pm)["ready"])
        return pm

    def test_vehicle_catalog_web_explanation_then_independent_stop_after_upgrade(self):
        stop = self.vehicle_writer()
        owner = self.guard()[0]["owner"]
        self.board.write_text("uncommitted Web edits")
        self.turn("Checks complete. Server handoff pending.\n\n" + stop,
                  activate=True, calls=self.command("cat board", "uncommitted Web edits"))
        Path(self.bound["instructions"]["activation_file"]).unlink()
        with self.assertRaises(TaskGraphError):
            self.cli("stop")
        self.assertTrue(self.guard())
        self.turn(stop)
        with patch.object(session_flow.session_roles, "verify_profile", side_effect=AssertionError):
            self.assertEqual([owner], self.recover()["recovered"])
        self.assertEqual("failed", self.cli("view")["tasks"][0]["status"])
        self.assertEqual("uncommitted Web edits", self.board.read_text())
        self.assertFalse(self.guard())

    def test_vehicle_deleted_pm_preserves_plan_and_requires_exact_settled_child(self):
        stop = self.vehicle_writer("xy-backend")
        f = self.fixture
        pm = self.blocked_pm()
        plan = session_flow.location(self.root, f.pm) / "plan.json"
        saved = plan.read_bytes()
        with write_guard._transaction(self.root) as (_, rows):
            rows[0].update(paths=["board"], locks=["vehicle-catalog:development-db", "ddl:vehicles"])
        owner = self.guard()[0]["owner"]
        self.assertFalse(write_guard.conflicts(self.root, ["vehicle-catalog:development-db"]))
        self.assertEqual([owner], write_guard.conflicts(self.root, ["ddl:vehicles"]))
        self.assertIn("live rollout", self.recover(pm)["retained"][0]["reason"])
        f.parent.unlink()
        self.assertIn("STOPPED", self.recover(pm)["retained"][0]["reason"])
        child = self.child.read_bytes()
        self.child.unlink()
        self.assertIn("Codex child", self.recover(pm)["retained"][0]["reason"])
        for bad in (child.replace(f.owner.encode(), str(uuid4()).encode()),
                    child.replace(b"xy-backend", b"xy-web"),
                    child.replace(str(self.root).encode(), str(f.home).encode())):
            self.child.write_bytes(bad)
            self.turn(stop)
            self.assertFalse(self.recover(pm)["recovered"])
        self.child.write_bytes(child)
        self.turn(stop)
        stopped = self.child.read_bytes()
        f.append(self.child, dict(type="event_msg", payload=dict(type="task_started", turn_id="still-writing")))
        self.assertIn("still running", self.recover(pm)["retained"][0]["reason"])
        self.child.write_bytes(stopped)
        other = write_guard.acquire(self.root, "independent", ["sibling"])
        self.assertEqual([owner], self.recover(pm)["recovered"])
        self.assertEqual(saved, plan.read_bytes())
        self.assertFalse(self.cli("view")["ready"])
        self.assertTrue(write_guard.held(self.root, "independent", other))
        self.assertFalse(self.recover(pm)["recovered"])
        self.assertEqual(["A"], session_flow.view(self.root, pm)["ready"])

    def test_vehicle_archived_identity_and_evidence_change_under_guard(self):
        stop = self.vehicle_writer("xy-backend")
        f = self.fixture
        pm = self.blocked_pm()
        archive = f.logs.parent / "archived_sessions"
        archive.mkdir()
        f.parent.rename(archive / f.parent.name)
        self.child = self.child.rename(archive / self.child.name)
        self.turn(stop)
        baseline = self.child.read_bytes()
        release = write_guard.release
        def changed(*args, **kw):
            self.turn("late work")
            return release(*args, **kw)
        with patch.object(write_guard, "release", changed):
            self.assertIn("changed during recovery", self.recover(pm)["retained"][0]["reason"])
        self.assertTrue(self.guard())
        self.child.write_bytes(baseline)
        self.assertTrue(self.recover(pm)["recovered"])

    def test_vehicle_stop_without_historical_ready_never_grants_delivery(self):
        stop = self.vehicle_writer()
        metadata = self.child.read_bytes().splitlines(keepends=True)[0]
        self.child.write_bytes(metadata)
        self.turn("completed")
        self.assertFalse(self.recover()["recovered"])
        self.turn(stop)
        with self.assertRaises(TaskGraphError):
            self.cli("deliver", auto_evidence=True)
        self.assertEqual("failed", self.cli("stop")["status"])
        self.assertFalse(self.guard())

    def test_vehicle_stop_keeps_pending_process_replay_and_wrong_generation(self):
        stop = self.vehicle_writer()
        initial = self.child.read_bytes()
        calls = self.command("build", "")
        running = dict(calls[1]["payload"], output=json.dumps(dict(session_id=41, output="building")))
        for text, tools in (("READY xy-" + "0" * 32, []), ("STOPPED xy-" + "0" * 32, []), (stop, []),
                            ("partial", calls[:1]), ("build", [calls[0], dict(calls[1], payload=running)])):
            with self.subTest(text=text):
                self.child.write_bytes(initial)
                self.turn(text, calls=tools)
                self.turn(stop)
                self.assertTrue(self.recover()["retained"])
                self.assertTrue(self.guard())
        self.child.write_bytes(initial)
        wait = self.command("", "")
        wait[0]["payload"].update(name="write_stdin", arguments=json.dumps(dict(session_id=41, chars="")))
        self.turn("build", calls=[calls[0], dict(calls[1], payload=running), *wait])
        self.turn(stop)
        self.assertTrue(self.recover()["recovered"])

    def test_vehicle_work_in_progress_blocks_stop_and_direct_delivery(self):
        stop = self.vehicle_writer()
        self.board.write_text("board")
        initial = self.child.read_bytes()
        build = self.command("build", "")
        running = json.dumps(dict(session_id=91, output="building"))
        build[1]["payload"]["output"] = running
        custom = self.scripts([('let job=await tools.exec_command({cmd:"build"});text(job)', [running])])
        alias = self.scripts([("await eval(load('shell'))('build')", [running])])
        for calls in (build[:1], build, custom, alias):
            self.child.write_bytes(initial)
            self.turn("DELIVERED " + self.marker, activate=True, calls=calls + self.command("cat board", "board"))
            with self.assertRaisesRegex(TaskGraphError, "unfinished|still running"):
                self.cli("deliver", auto_evidence=True)
            self.turn(stop)
            self.assertTrue(self.recover()["retained"])
            self.assertTrue(self.guard())

    @staticmethod
    def scripts(scripts):
        calls = []
        for source, outputs in scripts:
            uid = str(uuid4())
            calls.extend([
                dict(type="response_item", payload=dict(type="custom_tool_call", name="exec", call_id=uid,
                                                        input=source)),
                dict(type="response_item", payload=dict(type="custom_tool_call_output", call_id=uid, output=[
                    dict(type="input_text", text=line) for line in ["Script completed", *outputs]]))])
        return calls

    def test_native_process_receipts_survive_equivalent_wrappers(self):
        stop = self.vehicle_writer()
        initial = self.child.read_bytes()
        done = json.dumps(dict(exit_code=0, output="ok"))
        running = json.dumps(dict(session_id=41, output="building"))
        build = 'text(await tools.exec_command({cmd:"build"}))'
        wait = 'await tools.write_stdin({session_id:41,chars:""})'
        for valid, scripts in (
                (False, [('const shell=tools; text(await shell["exec_command"]({cmd:"build"}))', [running])]),
                (False, [("const run=tools.exec_command; await run({})", [])]),
                (False, [("const run=tools.exec_command; text(await run({})); await run({})", [done])]),
                (False, [('// @exec: {"foo":1}\n' + build, [])]),
                (False, [(build, [running]), ("text(" + wait.replace("41", "42") + ")", [done])]),
                (True, [(build, [running]), ("const done=" + wait + ";text(done)", [done])]),
                (True, [(build, [running]), ("text(" + wait + ") // collect", [done])]),
                (True, [(build, [running]), ("const x=" + wait + "\ntext(x);" + build, [done, done])]),
                (True, [('text(await tools.exec_command( {cmd:"pwd"} ))', [done])]),
                (True, [(build + " // tools.exec_command(...)", [done])])):
            with self.subTest(scripts=scripts):
                self.child.write_bytes(initial)
                self.turn("work", calls=self.scripts(scripts))
                self.turn(stop)
                if not valid:
                    self.assertTrue(self.recover()["retained"])
                else:
                    with session_flow._plan(self.root, self.fixture.pm, write=False) as (state, _):
                        session_flow._verify_stop(self.root, self.fixture.pm, state["tasks"]["A"])

    def test_ordinary_script_output_is_not_an_acceptance_receipt_or_a_process(self):
        self.vehicle_writer()
        self.board.write_text("board")
        done = json.dumps(dict(exit_code=0, output="ok"))
        scripts = [
            ('text(await tools.exec_command({cmd:"cat board"}));text(await tools.exec_command({cmd:"cat unrelated"}))',
             [done, done]),
            ('text(await tools.apply_patch("document exec_command here"))', ["{}"]),
            (r'text(await tools.apply_patch("*** Begin Patch\n*** Add File: board\n+example of tools.exec_command({})\n*** End Patch"))',
             ["{}"]),
            ('text((await tools.exec_command({cmd:"cat -- unrelated"})).output)',
             [json.dumps(dict(session_id="report", status="complete"))])]
        calls = self.scripts(scripts)
        saved = self.child.read_bytes()
        self.turn("DELIVERED " + self.marker, activate=True, calls=calls)
        with self.assertRaises(TaskGraphError):
            self.cli("deliver", auto_evidence=True)
        self.child.write_bytes(saved)
        self.turn("DELIVERED " + self.marker, activate=True, calls=calls + self.command("cat board", "board"))
        self.assertEqual("awaiting_qa", self.cli("deliver", auto_evidence=True)["status"])

    def test_vehicle_local_stop_race_and_interrupted_release(self):
        self.turn(self.vehicle_writer())
        saved = self.child.read_bytes()
        release = write_guard.release

        def changed(*args, **kw):
            self.turn("late work")
            return release(*args, **kw)

        with patch.object(write_guard, "release", changed):
            self.assertIn("changed during recovery", self.recover()["retained"][0]["reason"])
            self.child.write_bytes(saved)
            with self.assertRaisesRegex(TaskGraphError, "changed during recovery"):
                self.cli("stop")
        self.assertTrue(self.guard())
        self.child.write_bytes(saved)
        with patch.object(write_guard, "release", side_effect=OSError("interrupted")), self.assertRaises(OSError):
            self.cli("stop")
        self.turn("late work")
        self.assertIn("STOPPED", self.recover()["retained"][0]["reason"])
        self.assertTrue(self.guard())
        self.assertTrue(self.recover()["retained"])
        self.assertEqual("writing", self.cli("view")["tasks"][0]["status"])


    def test_desktop_preamble_and_attributed_encrypted_stop(self):
        self.approve()
        launch = self.reserve(contract=True)
        self.spawn(launch, launch["task_name"], ready=False)
        f = self.fixture
        f.append(self.child, dict(type="turn_context", payload=dict(turn_id="auto-compact-0", cwd=str(self.root))),
                 dict(type="response_item", payload=dict(type="function_call_output", namespace="codex_app",
                      name="create_thread", output="inherited")))
        self.turn("READY " + self.marker)
        self.bind()
        envelope = "gAAAAA" + "a" * 240 + "=="
        launch_only = f.parent.read_bytes()
        call = dict(self.followup(self.agent, envelope), timestamp="2026-01-01T00:00:00Z")
        f.append(f.parent, dict(type="event_msg", payload=dict(type="task_started", turn_id="pm")),
                 call, self.interaction(call["payload"]["call_id"]))
        origin = dict(turn_id="child", parent_turn_id="pm", root_turn_id="pm", initiating_agent_path="/root")
        header = f"Message Type: NEW_TASK\nTask name: {self.agent}\nSender: /root\nPayload:\n"
        msg = dict(type="agent_message", author="/root", recipient=self.agent,
                   internal_chat_message_metadata_passthrough=dict(turn_id="child"),
                   content=[dict(type="input_text", text=header), dict(type="encrypted_content", encrypted_content=envelope)])
        initial = self.child.read_bytes()
        with_followup = f.parent.read_bytes()
        for change in (dict(author="/other"), dict(recipient="/wrong"), dict(content=msg["content"][:1]),
                       dict(internal_chat_message_metadata_passthrough=dict(turn_id="other")), {}):
            self.child.write_bytes(initial)
            f.append(self.child,
                     dict(type="event_msg", payload=dict(type="task_started", turn_id="child", root_turn_id="pm",
                                                         turn_attribution=origin)),
                     dict(type="turn_context", payload=dict(turn_id="child", root_turn_id="pm", cwd=str(self.root))),
                     dict(type="inter_agent_communication_metadata", payload=dict(trigger_turn=True)),
                     dict(type="response_item", timestamp="2026-01-01T00:00:01Z", payload={**msg, **change}),
                     dict(type="event_msg", payload=dict(type="task_complete", turn_id="child", root_turn_id="pm",
                                                         last_agent_message="STOPPED " + self.marker)))
            f.parent.write_bytes(launch_only)
            self.assertFalse(self.recover()["recovered"])
            f.parent.write_bytes(with_followup)
            self.assertEqual(bool(self.recover()["recovered"]), not change)

    def test_opaque_followup_needs_consistent_parent_turn(self):
        stop = self.vehicle_writer()
        f = self.fixture
        row = dict(self.followup(self.agent, "gAAAAA" + "a" * 240 + "=="), timestamp="2026-01-01T00:00:00Z")
        f.append(f.parent, dict(type="event_msg", payload=dict(type="task_started", turn_id="pm")),
                 row, self.interaction(row["payload"]["call_id"]))
        child = self.child.read_bytes()
        for root in ("other", "pm"):
            self.child.write_bytes(child)
            origin = dict(turn_id="child", parent_turn_id="pm", root_turn_id=root, initiating_agent_path="/root")
            f.append(self.child,
                     dict(type="event_msg", payload=dict(type="task_started", turn_id="child", root_turn_id="pm",
                                                         turn_attribution=origin)),
                     dict(type="turn_context", payload=dict(turn_id="child", root_turn_id=root, cwd=str(self.root),
                          sandbox_policy={"type": "read-only"}, approval_policy="never")),
                     dict(type="event_msg", timestamp="2026-01-01T01:00:00Z",
                          payload=dict(type="user_message", message="follow-up")),
                     dict(type="event_msg", payload=dict(type="task_complete", turn_id="child", root_turn_id=root,
                                                         last_agent_message=stop)))
            self.assertEqual(bool(self.recover()["recovered"]), root == "pm")

    def test_vehicle_followup_invalidates_direct_delivery(self):
        self.vehicle_writer()
        self.board.write_text("board")
        self.turn("DELIVERED " + self.marker, activate=True, calls=self.command("cat board", "board"))
        request = self.followup(self.agent, "new work")
        for row in (request, self.interaction(request["payload"]["call_id"])):
            self.fixture.append(self.fixture.parent, row)
            with self.assertRaisesRegex(TaskGraphError, "pending native follow-up"):
                self.cli("deliver", auto_evidence=True)
            self.assertTrue(self.guard())

    def test_vehicle_stop_does_not_ignore_new_native_input(self):
        self.turn(self.vehicle_writer())
        f = self.fixture
        child = self.child.read_bytes()
        f.append(self.child, dict(type="event_msg", payload=dict(type="user_message", message="new work")))
        self.assertIn("pending native input", self.recover()["retained"][0]["reason"])
        self.child.write_bytes(child)
        parent = f.parent.read_bytes()
        request = dict(self.followup(self.agent, "new work"), timestamp="2026-01-01T00:00:00Z")
        f.append(f.parent, request)
        self.assertIn("pending native follow-up", self.recover()["retained"][0]["reason"])
        f.append(f.parent, self.interaction(request["payload"]["call_id"]))
        self.assertTrue(self.recover()["retained"])
        self.assertTrue(self.guard())

        for message, hour, valid in (("new work", 0, False), ("gAAAAA" + "a" * 240 + "==", 1, False),
                                     ("new work", 1, True)):
            f.parent.write_bytes(parent)
            self.child.write_bytes(child)
            row = dict(self.followup(self.agent, message), timestamp=request["timestamp"])
            f.append(f.parent, row, self.interaction(row["payload"]["call_id"]))
            received = dict(type="event_msg", timestamp=f"2026-01-01T0{hour}:00:00Z",
                            payload=dict(type="user_message", message="new work"))
            self.turn("STOPPED " + self.marker, calls=[received])
            self.assertEqual(bool(self.recover()["recovered"]), valid)
            self.assertEqual(bool(self.guard()), not valid)

    def test_recover_only_verified_native_stop(self):
        from lib.harness.dispatch import session_flow
        self.writer()
        def reconcile():
            return session_flow.change(self.root, self.fixture.pm, "recover", {})["recovered"]
        self.assertFalse(reconcile())
        owner = self.guard()[0]["owner"]
        self.turn("STOPPED " + self.marker)
        self.assertEqual([owner], reconcile())
        self.assertFalse(self.guard())
        self.assertFalse(reconcile())

    def test_no_lock_recovery_reports_live_job_then_reconciles_exact_stop(self):
        self.approve(locks=[])
        launch = self.cli("start", default_workspace=True, capacity={"host_available_subagents": 1})
        self.marker = launch["marker"]
        self.spawn(launch)
        self.bind()
        self.assertFalse(self.guard())
        live = self.recover()
        self.assertFalse(live["recovered"])
        retained, = live["retained"]
        self.assertIn("STOPPED", retained["reason"])
        self.turn("STOPPED " + self.marker)
        with patch.object(session_flow.session_native, "stop_stamp", side_effect=["before", "changed"]):
            self.assertIn("changed", self.recover()["retained"][0]["reason"])
        self.assertEqual("writing", self.cli("view")["tasks"][0]["status"])
        self.assertEqual([retained["owner"]], self.recover()["recovered"])
        self.assertEqual("failed", self.cli("view")["tasks"][0]["status"])
        self.assertFalse(self.recover()["recovered"])

    def attributed_turn(self, turn, text, *messages):
        f = self.fixture
        origin = dict(turn_id=turn, parent_turn_id="pm", root_turn_id="pm", initiating_agent_path="/root")
        events = [dict(type="event_msg", payload=dict(type="task_started", turn_id=turn, root_turn_id="pm",
                                                     turn_attribution=origin)),
                  dict(type="turn_context", payload=dict(turn_id=turn, root_turn_id="pm", cwd=str(self.root)))]
        for i, body in enumerate(messages):
            call = self.followup(self.agent.removeprefix("/root/"), body)
            call["timestamp"] = f"2026-01-01T00:00:0{i}Z"
            if i:
                call["payload"]["name"] = "send_message"
            f.append(f.parent, call, self.interaction(call["payload"]["call_id"]))
            label = "MESSAGE" if i else "NEW_TASK"
            header = f"Message Type: {label}\nTask name: {self.agent}\nSender: /root\nPayload:\n"
            events.extend([
                dict(type="inter_agent_communication_metadata", payload=dict(trigger_turn=not i)),
                dict(type="response_item", timestamp=f"2026-01-01T00:00:0{i+1}Z",
                     payload=dict(type="agent_message", author="/root", recipient=self.agent,
                                  internal_chat_message_metadata_passthrough=dict(turn_id=turn),
                                  content=[dict(type="input_text", text=header), dict(type="input_text", text=body)]))])
        f.append(self.child, *events, dict(type="event_msg", payload=dict(
            type="task_complete", turn_id=turn, root_turn_id="pm", last_agent_message=text)))

    def test_two_in_turn_messages_are_bound_to_one_assignment(self):
        stop = self.vehicle_writer()
        self.fixture.append(self.fixture.parent, dict(type="event_msg", payload=dict(type="task_started", turn_id="pm")))
        self.attributed_turn("work", "working", "start", "update-one", "update-two")
        self.attributed_turn("end", stop, "stop")
        original = self.child.read_bytes()
        for before, after in ((b"update-one", b"update-two"), (b'"trigger_turn": false', b'"trigger_turn": true'),
                              (b"00:00:02Z", b"00:00:00Z"), (b"Message Type: MESSAGE", b"Message Type: NEW_TASK")):
            modified = original.replace(before, after, 1)
            self.assertNotEqual(original, modified)
            self.child.write_bytes(modified)
            self.assertTrue(self.recover()["retained"])
        self.child.write_bytes(original)
        self.assertTrue(self.recover()["recovered"])

    def test_dispatch_cancellation_requires_exact_native_pair_and_separate_stop(self):
        stop = self.vehicle_writer()
        f = self.fixture
        f.append(f.parent, dict(type="event_msg", payload=dict(type="task_started", turn_id="pm")))
        before = f.parent.read_bytes()
        child_before_work = self.child.read_bytes()
        self.attributed_turn("work", "working", "start", "update")
        child_before_stop = self.child.read_bytes()
        self.attributed_turn("end", stop, "stop")
        suffix = f.parent.read_bytes()[len(before):]
        child = self.child.read_bytes()

        for method in ("send_message", "followup_task"):
            call = self.followup(self.agent, "cancelled request")
            call["payload"]["name"] = method
            cid = call["payload"]["call_id"]
            cancelled = dict(type="response_item", payload=dict(type="function_call_output", call_id=cid,
                             output="aborted before dispatch"))

            def parent(*rows):
                f.parent.write_bytes(before)
                f.append(f.parent, *rows)
                with f.parent.open("ab") as stream:
                    stream.write(suffix)

            wrong_id = dict(cancelled, payload=dict(cancelled["payload"], call_id="another"))
            wrong_type = dict(cancelled, payload=dict(cancelled["payload"], type="custom_tool_call_output"))
            forged = dict(cancelled, payload=dict(cancelled["payload"], output="body: aborted before dispatch"))
            wrong_turn = dict(cancelled, payload=dict(cancelled["payload"],
                internal_chat_message_metadata_passthrough=dict(turn_id="other")))
            other_call = dict(call, payload=dict(call["payload"], arguments=json.dumps(
                dict(target="/root/other", message="cancelled request"))))
            other_interaction = self.interaction(cid)
            other_interaction["payload"]["item"].update(agent_path="/root/other", agent_thread_id=str(uuid4()))
            transition = dict(type="event_msg", payload=dict(type="task_complete", turn_id="pm"))
            next_turn = dict(type="event_msg", payload=dict(type="task_started", turn_id="next"))
            for reason, rows in (("missing", (call,)), ("duplicate call", (call, call, cancelled)),
                                 ("duplicate output", (call, cancelled, cancelled)),
                                 ("wrong ID", (call, wrong_id)), ("wrong type", (call, wrong_type)),
                                 ("forged body", (call, forged)), ("out of order", (cancelled, call)),
                                 ("wrong target", (other_call, call, cancelled)),
                                 ("interaction", (call, self.interaction(cid), cancelled)),
                                 ("interaction started", (call, self.interaction(cid, stage="item_started"), cancelled)),
                                 ("wrong interaction target", (call, other_interaction, cancelled)),
                                 ("wrong output turn", (call, wrong_turn)),
                                 ("cross turn", (call, transition, next_turn, cancelled))):
                with self.subTest(method=method, reason=reason):
                    parent(*rows)
                    self.assertTrue(self.recover()["retained"])
                    self.assertTrue(self.guard())

            f.parent.write_bytes(before)
            f.append(f.parent, call, cancelled)
            self.child.write_bytes(child_before_work)
            result = self.recover()
            self.assertIn("STOPPED", result["retained"][0]["reason"])
            self.assertTrue(self.guard())
            parent(call, cancelled)
            self.child.write_bytes(child_before_stop)
            self.assertTrue(self.recover()["retained"])
            self.assertTrue(self.guard())
            self.child.write_bytes(child)
            with session_flow._plan(self.root, f.pm, write=False) as (state, _):
                session_flow._verify_stop(self.root, f.pm, state["tasks"]["A"])
            self.assertTrue(self.guard())

        self.assertTrue(self.recover()["recovered"])
        self.assertFalse(self.guard())

    def test_attributed_zero_tool_refusal_needs_a_second_clean_stop(self):
        stop = self.vehicle_writer()
        self.fixture.append(self.fixture.parent, dict(type="event_msg", payload=dict(type="task_started", turn_id="pm")))
        self.attributed_turn("work", "Unable to proceed.\n" + stop, "start")
        self.assertTrue(self.recover()["retained"])
        self.attributed_turn("end", stop, "stop")
        self.assertTrue(self.recover()["recovered"])
        self.assertEqual("failed", self.cli("view")["tasks"][0]["status"])

    def test_compaction_only_repeats_identical_active_context_after_tools(self):
        self.contract_writer()
        self.board.write_text("board")
        initial = self.child.read_bytes()
        self.turn("DELIVERED " + self.marker, activate=True, calls=self.command("cat board", "board"))
        rows = [json.loads(line) for line in self.child.read_bytes()[len(initial):].splitlines()]
        context = rows[1]
        barrier = [dict(type="compacted", payload={}), dict(type="world_state", payload={})]
        for changes in (None, {"cwd": "/"}, {"model": "other"}, {"approval_policy": "on-request"},
                        {"turn_id": "other"}, {"permission_profile": "other"}, {}):
            self.child.write_bytes(initial)
            repeated = dict(context, payload={**context["payload"], **(changes or {})})
            self.fixture.append(self.child, *rows[:-1], *(barrier if changes is not None else []), repeated, rows[-1])
            if changes == {}:
                self.assertEqual("awaiting_qa", self.cli("deliver", auto_evidence=True)["status"])
            else:
                with self.assertRaisesRegex(TaskGraphError, "context"):
                    self.cli("deliver", auto_evidence=True)

    def test_yielded_script_keeps_wait_chain_and_requires_success(self):
        self.contract_writer()
        self.board.write_text("board")
        initial = self.child.read_bytes()
        source = 'const r=await tools.exec_command({cmd:"cat board"});store("r",r);text(r)'
        for cell, status in (("other", 0), ("cell:1", 1), ("cell:1", 0)):
            self.child.write_bytes(initial)
            call, result = self.scripts([(source, [json.dumps(dict(exit_code=status, output="board"))])])
            output = result["payload"]["output"]
            result["payload"]["output"] = "Script running with cell ID cell:1\nWall time 1.0 seconds\nOutput:\n"
            wait = dict(type="response_item", payload=dict(type="function_call", name="wait", call_id="wait",
                        arguments=json.dumps(dict(cell_id=cell))))
            done = dict(type="response_item", payload=dict(type="function_call_output", call_id="wait", output=output))
            self.turn("DELIVERED " + self.marker, activate=True, calls=[call, result, wait, done])
            if status or cell != "cell:1":
                with self.assertRaises(TaskGraphError):
                    self.cli("deliver", auto_evidence=True)
            else:
                self.assertEqual("awaiting_qa", self.cli("deliver", auto_evidence=True)["status"])

    def test_concurrent_cells_preserve_partial_receipts_and_never_share_completion(self):
        self.contract_writer()
        self.board.write_text("board")
        initial = self.child.read_bytes()
        first, second = self.scripts([
            ('text(await tools.exec_command({cmd:"cat board"}))', [json.dumps(dict(exit_code=0, output="board"))]),
        ])
        other, other_result = self.scripts([
            ('text(await tools.exec_command({cmd:"pwd"}))', [json.dumps(dict(exit_code=0, output=str(self.root)))]),
        ])

        def running(cell):
            return f"Script running with cell ID {cell}\nWall time 1.0 seconds\nOutput:\n"

        def wait(cid, cell, output, **options):
            return [dict(type="response_item", payload=dict(type="function_call", name="wait", call_id=cid,
                         arguments=json.dumps(dict(cell_id=cell, **options)))),
                    dict(type="response_item", payload=dict(type="function_call_output", call_id=cid, output=output))]

        final, data = second["payload"]["output"]
        second["payload"]["output"] = running("cell:a")
        other_final = other_result["payload"]["output"]
        other_result["payload"]["output"] = running("cell:b")
        partial = wait("partial", "cell:a", [dict(type="input_text", text=running("cell:a")), data])
        done = wait("finish-a", "cell:a", [final])
        other_done = wait("finish-b", "cell:b", other_final)
        prefix = [first, second, other, other_result]
        for valid, calls in (
                (False, prefix + partial + other_done),
                (False, prefix + partial + wait("finish-a", "cell:a", [final], terminate=True) + other_done),
                (False, prefix + wait("wrong", "cell:a", [dict(type="input_text", text=running("cell:b")), data]) + done + other_done),
                (False, prefix + partial + other_done + wait("partial", "cell:a", [final])),
                (True, prefix + partial + other_done + done)):
            with self.subTest(valid=valid, calls=len(calls)):
                self.child.write_bytes(initial)
                self.turn("DELIVERED " + self.marker, activate=True, calls=calls)
                if valid:
                    self.assertEqual("awaiting_qa", self.cli("deliver", auto_evidence=True)["status"])
                else:
                    with self.assertRaises(TaskGraphError):
                        self.cli("deliver", auto_evidence=True)

    def test_opaque_poll_never_proves_exit_from_a_progress_summary(self):
        stop = self.vehicle_writer()
        self.turn("pending", calls=self.scripts([
            ('text(await tools.exec_command({cmd:"check"}))', [json.dumps(dict(session_id=81))]),
            ('await eval(load("poll"))(1)', ['["summary",0]'])]))
        self.turn(stop)
        self.assertIn("unverifiable native process poll", self.recover()["retained"][0]["reason"])
        self.assertTrue(self.guard())

    def test_projected_polls_need_same_process_native_exit_even_on_failure(self):
        stop = self.vehicle_writer()
        initial = self.child.read_bytes()
        build = self.scripts([('text(await tools.exec_command({cmd:"check"}))', [json.dumps(dict(session_id=81))])])
        poll = self.scripts([('await eval(load("monitor"))(3)', ['["progress",null]'])])
        drain = self.scripts([('await eval(load("monitor"))(4)', ['["done",0]'])])
        for pid, code, status, valid in (("82", 0, "completed", False), ("81", None, "failed", False),
                                         ("81", 1, "completed", False), ("81", 1, "failed", True)):
            self.child.write_bytes(initial)
            self.turn("work", calls=build + poll)
            rows = [json.loads(line) for line in self.child.read_bytes()[len(initial):].splitlines()]
            done = dict(type="event_msg", payload=dict(type="item_completed", thread_id=self.thread,
                        turn_id=rows[0]["payload"]["turn_id"], item=dict(type="CommandExecution", id="native",
                        process_id=pid, status=status, exit_code=code)))
            if valid:
                # Even an authentic exit in a later turn cannot identify this opaque poll.
                self.turn("next", calls=[done])
                self.turn(stop)
                self.assertTrue(self.recover()["retained"])
            self.child.write_bytes(initial)
            # A message can arrive after the process exits, before its last
            # output is fetched. It cannot drain or settle a process.
            message = [dict(type="response_item", payload=dict(type="function_call",
                            call_id="msg", name="send_message", arguments="{}")),
                       dict(type="response_item", payload=dict(type="function_call_output",
                            call_id="msg", output=""))]
            if valid:
                extra = self.scripts([('await eval(load("monitor"))(5)', ["0"])])
                self.fixture.append(self.child, *rows[:-1], done, *message, *drain, *extra, rows[-1])
                self.turn(stop)
                self.assertTrue(self.recover()["retained"])
                self.child.write_bytes(initial)
            self.fixture.append(self.child, *rows[:-1], done, *message, *drain, rows[-1])
            self.turn(stop)
            self.assertEqual(bool(self.recover()["recovered"]), valid)
        self.assertEqual("failed", self.cli("view")["tasks"][0]["status"])

    def test_legacy_spawn_reports_missing_isolation_before_reserving(self):
        self.approve()
        with self.assertRaisesRegex(TaskGraphError, "fork_turns.*multi_agent_v2"):
            self.cli("start", default_workspace=True, native_fields=["agent_type", "fork_context", "message"],
                     capacity={"host_available_subagents": 1})
        self.assertFalse(self.guard())
        self.assertEqual("queued", self.cli("view")["tasks"][0]["status"])

    def test_bound_interruption_is_not_stop_or_delivery_but_allows_later_no_tool_stop(self):
        self.writer()
        uid = str(uuid4())
        self.fixture.append(self.child,
            dict(type="event_msg", payload=dict(type="task_started", turn_id=uid)),
            dict(type="turn_context", payload=dict(turn_id=uid, cwd=str(self.root),
                approval_policy="never", sandbox_policy={"type": "read-only"})),
            *self.command("cat -- board", "partial"),
            dict(type="event_msg", payload=dict(type="turn_aborted", turn_id=uid, reason="interrupted")))
        original = self.child.read_bytes()
        with self.assertRaises(TaskGraphError):
            self.cli("stop")
        self.edit()
        with self.assertRaises(TaskGraphError):
            self.apply()
        self.assertFalse(self.board.exists())
        for marker, calls in (("other", []), (self.marker, self.command("cat -- board", ""))):
            self.child.write_bytes(original)
            self.turn("STOPPED " + marker, calls=calls)
            with self.assertRaises(TaskGraphError):
                self.cli("stop")
            self.assertTrue(self.guard())
        self.child.write_bytes(original)
        self.turn("STOPPED " + self.marker)
        self.assertEqual(self.cli("stop")["status"], "failed")
        self.assertFalse(self.guard())

    def test_never_ready_child_stops_only_with_own_native_receipt(self):
        self.approve()
        self.spawn(self.reserve(), ready=False)
        for marker in ("wrong", self.marker):
            baseline = self.child.read_bytes()
            self.turn("STOPPED " + marker)
            args = dict(marker=self.marker, agent=self.agent, thread=self.thread)
            if marker == self.marker:
                with self.assertRaises(TaskGraphError):
                    self.cli("abandon", **dict(args, agent="/root/other"))
                self.assertTrue(self.guard())
                self.assertEqual(self.cli("abandon", **args)["status"], "queued")
            else:
                with self.assertRaises(TaskGraphError):
                    self.cli("abandon", **args)
                self.assertTrue(self.guard())
                self.child.write_bytes(baseline)
        self.assertFalse(self.guard())

    def test_missing_or_misplaced_turn_and_wrong_role_block_binding(self):
        self.approve()
        launch = self.reserve()
        self.spawn(launch, ready=False)
        before = self.child.read_bytes()
        for context in (False, dict(cwd=str(self.root.parent))):
            self.child.write_bytes(before)
            self.turn("READY " + self.marker, policy=context)
            with self.subTest(context=context), self.assertRaises(TaskGraphError):
                self.bind()
        self.child.write_bytes(before.replace(b"xy-backend", b"xy-qa"))
        self.turn("READY " + self.marker)
        with self.assertRaises(TaskGraphError):
            self.bind()
        self.assertTrue(self.guard())
        self.assertFalse(self.board.exists())

    def test_unbound_child_needs_terminal_stop_and_cannot_replay(self):
        self.approve()
        launch = self.reserve()
        self.spawn(launch)
        with self.assertRaises(TaskGraphError):
            self.apply()
        with self.assertRaises(TaskGraphError):
            self.cli("abandon", marker=self.marker)
        with self.assertRaises(TaskGraphError):
            self.cli("abandon", marker=self.marker, agent=self.agent, thread=self.thread)
        before = self.child.read_bytes()
        self.turn("STOPPED " + self.marker, calls=self.command("cat -- unrelated", "user notes"))
        with self.assertRaises(TaskGraphError):
            self.cli("abandon", marker=self.marker, agent=self.agent, thread=self.thread)
        self.child.write_bytes(before)
        self.assertTrue(self.guard())
        self.turn("STOPPED " + self.marker)
        self.cli("abandon", marker=self.marker, agent=self.agent, thread=self.thread)
        self.assertFalse(self.guard())
        old = self.marker
        self.assertNotEqual(self.reserve()["marker"], old)
        with self.assertRaises(TaskGraphError):
            self.bind()
        with self.assertRaises(TaskGraphError):
            self.cli("abandon", marker=old)
        self.assertTrue(self.guard())

    def test_never_created_reservation_can_be_abandoned(self):
        self.approve()
        self.reserve()
        self.cli("abandon", marker=self.marker)
        self.assertFalse(self.guard())
        self.assertEqual(self.cli("view")["ready"], ["A"])








    def test_reviewer_cannot_change_source_or_lose_bound_context(self):
        self.writer()
        self.start_patch_review()
        baseline = self.child.read_bytes()
        runs = self.runs(reviewer=True, policy=False)
        with self.assertRaises(TaskGraphError):
            self.cli("review", verdict="PASS", runs=runs)
        self.child.write_bytes(baseline)
        runs = self.runs(reviewer=True)
        self.board.write_text("changed after QA")
        with self.assertRaises(TaskGraphError):
            self.cli("review", verdict="PASS", runs=runs)
        self.assertTrue(self.guard())

    def test_qa_host_policy_change_never_substitutes_for_verified_stop(self):
        self.writer(locks=["exclusive-port"])
        self.delivered()
        self.legacy = False
        start = self.reserve(contract=True)
        self.assertNotIn("dispatch_policy", start)
        self.assertNotIn("sandboxPolicy", start["app_server_turn"])
        self.assertNotIn("approvalPolicy", start["app_server_turn"])
        self.spawn(start, start["task_name"])
        self.bind()
        self.turn("permission changed", policy=dict(sandbox_policy={"type": "workspace-write"}))
        with self.assertRaises(TaskGraphError):
            self.cli("stop")
        self.assertTrue(self.guard())
        self.turn("  STOPPED " + self.marker + "\n")
        self.cli("stop")
        self.assertFalse(self.guard())

    def test_qa_inherits_writable_parent_without_resume_and_requires_original_receipts(self):
        self.writer()
        self.delivered()
        f = self.fixture
        f.append(f.parent, dict(type="event_msg", payload=dict(type="task_started", turn_id="review")),
                 dict(type="turn_context", payload=dict(turn_id="review", cwd=str(self.root),
                      approval_policy="on-request", sandbox_policy={"type": "workspace-write"})))
        policy = dict(approval_policy="on-request", sandbox_policy={"type": "workspace-write"})
        start = self.reserve(contract=True)
        self.assertEqual({"cwd": str(self.root)}, start["required_context"])
        self.assertTrue(start["permission_scope"]["read_only"])
        self.spawn(start, start["task_name"], policy=policy)
        bound = self.bind()
        self.assertEqual({"threadId", "cwd", "input"}, set(bound["app_server_turn"]))
        runs = self.runs(reviewer=True, policy=policy)
        with self.assertRaises(TaskGraphError):
            self.cli("review", verdict="PASS", runs=[])
        self.assertEqual("accepted", self.cli("review", verdict="PASS", runs=runs)["status"])

    def test_host_write_permission_never_authorizes_a_reviewer_file_change(self):
        self.writer()
        self.delivered()
        policy = dict(approval_policy="on-request", sandbox_policy={"type": "workspace-write"})
        start = self.reserve(contract=True)
        self.spawn(start, start["task_name"], policy=policy)
        self.bind()
        runs = self.runs(reviewer=True, policy=policy)
        rows = [json.loads(line) for line in self.child.read_text().splitlines()]
        # Even a reverted edit with no net change in the snapshot disqualifies this reviewer.
        rows.insert(-1, dict(type="event_msg", payload=dict(
            type="item_completed", thread_id=self.thread, turn_id=rows[-1]["payload"]["turn_id"],
            item=dict(type="FileChange", id="patch", status="completed"))))
        self.child.write_text("".join(json.dumps(row) + "\n" for row in rows))
        with self.assertRaisesRegex(TaskGraphError, "independent Reviewer changed files"):
            self.cli("review", verdict="PASS", runs=runs)
        self.assertEqual(self.cli("view")["tasks"][0]["status"], "reviewing")
        self.assertTrue(self.guard())

    def test_unbound_reviewer_retains_guard_until_confirmed_stop(self):
        self.writer()
        self.delivered()
        start = self.reserve(contract=True)
        self.spawn(start, start["task_name"])
        self.assertTrue(self.guard())
        pending = self.recover()
        self.assertFalse(pending.get("next_actions"))
        self.assertTrue(pending["retained"])
        self.turn("STOPPED " + self.marker)
        step, = self.recover()["next_actions"]
        self.assertEqual(step, dict(action="abandon", data=dict(id="A", agent=self.agent,
                         thread=self.thread, marker=self.marker)))
        self.assertTrue(self.guard())
        self.assertEqual("awaiting_qa", self.cli(step["action"], **step["data"])["status"])
        self.assertFalse(self.guard())
        self.assertEqual(["A"], self.cli("view")["ready"])

    def test_shared_review_reserves_declared_command_lock_from_ready_to_receipt(self):
        self.writer(locks=["exclusive-port"])
        self.delivered()
        token = write_guard.acquire(self.root, "other", ["exclusive-port"])
        self.assertFalse(self.cli("view")["ready"])
        with self.assertRaisesRegex(TaskGraphError, "conflict"):
            self.reserve()
        write_guard.release(self.root, "other", token, stopped=True)
        self.assertEqual(self.cli("view")["ready"], ["A"])
        self.spawn(self.reserve(), "reviewer")
        self.bind()
        self.assertEqual(self.guard()[0]["locks"], ["exclusive-port"])
        with self.assertRaisesRegex(TaskGraphError, "conflict"):
            write_guard.acquire(self.root, "other", ["exclusive-port"])
        self.cli("review", verdict="PASS", runs=self.runs(reviewer=True))
        self.assertFalse(self.guard())


    def test_same_and_distinct_pm_share_reads_and_protect_active_writes(self):
        self.writer(inputs=["unrelated"])
        f = self.fixture

        def append(pm, name, target, inputs):
            goal = "订单明细" + name
            user_turn(f.home, self.root, pm, "请追加" + goal)
            spec = dict(f.spec, id=name, goal=goal, locks=["ddl:" + name.lower()], paths=[target], inputs=inputs,
                        commands=["cat " + target], append=True)
            self.cli("propose", id=name, task=spec)
            self.cli("authorize", id=name)
            return self.cli("start", id=name, default_workspace=True, capacity={"host_available_subagents": 4})

        append(f.pm, "B", "details", ["unrelated"])
        second = str(uuid4())
        with patch.dict(os.environ, CODEX_THREAD_ID=second):
            pm = "codex:" + second
            append(pm, "C", "more", ["unrelated"])
            append(pm, "D", "unrelated", [])
            append(pm, "E", "other", ["board"])
            self.assertEqual({t["id"] for t in self.cli("view")["tasks"]}, {"C", "D", "E"})
        self.assertEqual(len(self.guard()), 5)
        self.assertEqual({t["id"] for t in self.cli("view")["tasks"]}, {"A", "B"})
        self.board.write_text("board")
        self.assertEqual(self.cli("deliver", runs=self.runs())["status"], "awaiting_qa")
        self.assertEqual(len(self.guard()), 4)
        self.assertEqual(self.note.read_text(), "user notes")

    def test_current_native_item_results_required_after_shared_delivery(self):
        items = ["数据可见", "顺序正确"]
        self.writer(acceptance="\n".join(items), acceptance_items=items)
        self.start_patch_review()
        original = self.child.read_bytes()
        rows = [dict(task_id="A", item=item, verdict="PASS", run_index=0, finding=item + "已核对",
                     uncovered_reason="") for item in items]
        runs = self.runs(reviewer=True)
        with self.assertRaisesRegex(TaskGraphError, "acceptance results"):
            self.cli("review", verdict="PASS", runs=runs, acceptance_results=rows)
        self.assertTrue(self.guard())
        self.child.write_bytes(original)
        runs = self.runs(reviewer=True, report=dict(acceptance_results=rows))
        self.assertEqual(self.cli("review", verdict="PASS", runs=runs)["status"], "accepted")
        self.assertFalse(self.guard())

    def test_singleton_needs_native_result_even_when_pm_supplies_it(self):
        self.writer()
        self.start_patch_review()
        runs = self.runs(reviewer=True, report=dict(acceptance_results=[]))
        result = dict(task_id="A", item="检查结果", verdict="PASS", run_index=0,
                      finding="board checked", uncovered_reason="")
        with self.assertRaisesRegex(TaskGraphError, "acceptance results"):
            self.cli("review", verdict="PASS", runs=runs, acceptance_results=[result])
        self.assertTrue(self.guard())

    def joint_review(self, *, results=None, automatic=False, projection=None):
        f = self.fixture
        for name, path in (("A", "board"), ("B", "orders")):
            spec = dict(f.spec, locks=["runner-" + name])
            if name == "A" and projection:
                spec.update(projection)
            if name == "B":
                user_turn(f.home, self.root, f.pm, "请实现订单列表")
                spec = dict(spec, id=name, request_id="A", goal="订单列表", paths=[path], inputs=["board"])
            self.cli("propose", task=spec)
            self.cli("authorize", id=name)
            launch = self.reserve(name, contract=automatic)
            self.spawn(launch, launch["task_name"] if automatic else "writer" + name)
            self.bind(name)
            (self.root / path).write_text(path)
            runs = self.runs()
            self.cli("deliver", id=name, **(dict(auto_evidence=True) if automatic else dict(runs=runs)))
            launch = self.reserve(name, contract=automatic)
            self.spawn(launch, launch["task_name"] if automatic else "qa" + name)
            self.bind(name)
            runs = self.runs(reviewer=True)
            self.cli("review", id=name, verdict="PASS", **(dict(auto_evidence=True) if automatic else dict(runs=runs)))
        with self.assertRaisesRegex(TaskGraphError, "joint independent review"):
            self.cli("close", controlled_document_projection=native.NO_DOCS)
        launch = self.reserve(joint=True, contract=automatic)
        self.spawn(launch, launch["task_name"] if automatic else "joint")
        members = self.bind(joint=True)["scope"]["members"]
        self.assertEqual([m["scope"]["id"] for m in members], ["A", "B"])
        reads = {"board", "orders", "project.yaml"}
        if projection:
            reads.update(["docs/PROJECT.md", *projection["drafts"]])
        self.assertEqual(self.guard()[0]["locks"], ["runner-A", "runner-B"])
        report = dict(covered_audit_surfaces=["standards-conformance", "integration"])
        if results is not None:
            report["acceptance_results"] = results
        return self.runs(reviewer=True, report=report)

    def test_joint_review_has_exact_pre_projection_inputs_and_checked_absent_catalog(self):
        from tests.harness.dispatch.fixtures import ADAPTER
        from tests.harness.dispatch.test_document_projection import decision
        from tests.harness.qa.test_session_delivery import DRAFT, TOPIC
        (self.root / "project.yaml").write_text(ADAPTER)
        (self.root / TOPIC).parent.mkdir(parents=True)
        index = self.root / "docs/PROJECT.md"
        index.write_text("# 项目\n## 主题目录\n")
        draft = DRAFT.replace("订单导出", "星河看板").replace("可导出全部订单", "显示订单")
        plan = dict(decision(TOPIC, index=True), change_type="added")
        self.joint_review(automatic=True, projection=dict(drafts={TOPIC: draft}, controlled_document_projection=plan))
        a, b = self.bound["instructions"]["review_context"]
        self.assertEqual(a["document_baseline"], {TOPIC: None, "docs/PROJECT.md": records.digest(index.read_bytes())})
        self.assertEqual(a["approved_draft_sha256"], {TOPIC: records.digest(draft.encode())})
        self.assertEqual(a["adapter_sha256"], records.digest(ADAPTER.encode()))
        self.assertFalse(a["standards"]["index_present"])
        self.assertEqual(b["document_baseline"], {})
        self.assertFalse((self.root / TOPIC).exists())
        self.assertIn("pre-projection review", self.bound["cli_prompt"])
        self.assertEqual("accepted", self.cli("integrate", phase="review", verdict="PASS", auto_evidence=True)["status"])

    def test_shared_joint_reviewer_receives_and_reads_private_writer_and_reviewer_runs(self):
        self.joint_review(automatic=True)
        self.assert_activation_message(self.bound)
        runs = self.bound["instructions"]["review_runs"]
        self.assertEqual({("A", "writer"), ("A", "reviewer"), ("B", "writer"), ("B", "reviewer")},
                         {(r["task_id"], r["kind"]) for r in runs})
        self.assertEqual(4, len(runs))
        expected = []
        with session_flow._plan(self.root, self.fixture.pm, write=False) as (state, _):
            joint = state["tasks"]["A"]["integration"]["binding"]
            activation = Path(self.bound["instructions"]["activation_file"]).read_text()
            self.assertEqual(["A", "B"], [row["task_id"] for row in joint["review_changes"]])
            for change in joint["review_changes"]:
                name = change["task_id"]
                task = state["tasks"][name]
                path, = task["paths"]
                digest = records.digest(path.encode())
                self.assertEqual({"files": {path: dict(before=None, after=[digest, 0])},
                                  "task_id": name, "approval": task["approval"]["digest"],
                                  "repositories": task["delivery"]["repositories"]}, change)
                self.assertIn(digest, activation)
                for field, kind in (("delivery", "writer"), ("review", "reviewer")):
                    for run in task[field]["runs"]:
                        expected.append(dict(task_id=name, kind=kind, **{k: run[k] for k in
                                             ("command", "agent_id", "path", "sha256", "exit_code")}))
            self.assertEqual({r["path"]: r["sha256"] for r in expected},
                             state["tasks"]["A"]["integration"]["binding"]["shared_review_files"])
        self.assertCountEqual(expected, runs)
        private = session_flow.location(self.root, self.fixture.pm)
        for run in runs:
            self.assertTrue(Path(run["path"]).is_absolute())
            self.assertTrue(Path(run["path"]).is_relative_to(private))
            self.assertEqual(run["sha256"], records.digest(Path(run["path"]).read_bytes()))
        self.assertEqual("accepted", self.cli("integrate", phase="review", verdict="PASS", auto_evidence=True)["status"])

    def test_joint_singleton_member_missing_native_row_stays_pending(self):
        row = dict(task_id="A", item="检查结果", verdict="PASS", run_index=0,
                   finding="board checked", uncovered_reason="")
        runs = self.joint_review(results=[row])
        with self.assertRaisesRegex(TaskGraphError, "acceptance results"):
            self.cli("integrate", phase="review", verdict="PASS", runs=runs,
                     acceptance_results=[row, dict(row, task_id="B")])
        self.assertTrue(self.guard())

    def test_joint_review_holds_both_read_scopes_through_fresh_receipt(self):
        runs = self.joint_review()
        for path in ("board", "orders"):
            self.assertFalse(write_guard.conflicts(self.root, [path]))
        result = self.cli("integrate", phase="review", verdict="PASS", runs=runs)
        self.assertEqual(result["status"], "accepted")
        self.assertEqual(["A", "B"], [row["task_id"] for row in result["runtime"]["skill_evidence"]["acceptance_results"]])
        self.assertFalse(self.guard())
        for name in ("A", "B"):
            self.cli("close", id=name, controlled_document_projection=native.NO_DOCS)
        self.assertEqual(["closed", "closed"], [task["status"] for task in self.cli("view")["tasks"]])

    def test_joint_review_missing_guard_rejects_valid_native_receipt(self):
        runs = self.joint_review()
        with native.session_flow._plan(self.root, self.fixture.pm, write=False) as (state, _):
            guard = state["tasks"]["A"]["integration"]["guard"]
        write_guard.release(self.root, **guard, stopped=True)
        with self.assertRaisesRegex(TaskGraphError, "guard generation"):
            self.cli("integrate", phase="review", verdict="PASS", runs=runs)
        with native.session_flow._plan(self.root, self.fixture.pm, write=False) as (state, _):
            job = state["tasks"]["A"]["integration"]
            self.assertEqual(job["status"], "reviewing")
            self.assertNotIn("receipt", job)

    def start_reverification(self, *, contract=False, adapter="project.yaml", sources=(), surfaces=()):
        f = self.fixture
        self.board.write_text("board")
        spec = dict(id="A", revision=1, goal="星河看板", solution="复核现有内容", acceptance="检查结果",
                    paths=[], inputs=["board"], commands=["cat board"], locks=["exclusive-runner"], reverify=True)
        if adapter != "project.yaml":
            spec["adapter"] = adapter
        if surfaces:
            spec["audit_surfaces"] = list(surfaces)
        proposal = self.cli("propose", task=spec)
        user_turn(f.home, self.root, f.pm, proposal["inception_reply"])
        self.cli("authorize")
        launch = self.reserve(contract=contract)
        self.spawn(launch, launch["task_name"] if contract else "independent")
        self.assertEqual(self.guard()[0]["locks"], ["exclusive-runner"])
        self.assertEqual(self.bind()["status"], "reviewing")

    def test_shared_review_stop_after_tool_turn_explanation_requires_fresh_exact_receipt(self):
        self.start_reverification()
        stop = "STOPPED " + self.marker
        report = "Blocked on activation.\n\n" + stop
        calls = self.command("cat -- board", "board")
        original = self.child.read_bytes()
        for prior, tools, final in ((report, calls, None), (report, calls, stop + "wrong"),
                                    (stop, [], stop), (stop, calls, stop)):
            with self.subTest(prior=prior, final=final):
                self.child.write_bytes(original)
                self.turn(prior, calls=tools)
                if final:
                    self.turn(final)
                with self.assertRaises(TaskGraphError):
                    self.cli("stop")
                self.assertTrue(self.guard())
        self.child.write_bytes(original)
        self.turn(report, calls=calls)
        self.turn(stop)
        with self.assertRaises(TaskGraphError):
            self.cli("review", verdict="PASS", auto_evidence=True)
        self.assertTrue(self.guard())
        self.assertEqual(self.cli("stop")["status"], "failed")
        self.assertFalse(self.guard())
        with self.assertRaises(TaskGraphError):
            self.cli("stop")

    def test_shared_reverification_single_newline_stop_explanation(self):
        self.start_reverification(contract=True)
        stop = "STOPPED " + self.marker
        self.turn("Missing adapter.\n" + stop, calls=self.command("cat -- board", "board"))
        self.turn(stop)
        self.assertEqual(self.cli("stop")["status"], "failed")
        self.assertFalse(self.guard())

    def test_shared_reverification_discloses_only_verified_missing_catalog(self):
        (self.root / "project.yaml").write_text("docs:\n  standards: docs/STANDARDS.md\n  standards_root: docs/standards/\n  project: docs/PROJECT.md\n  plans: docs/plans/\n")
        self.start_reverification(contract=True)
        activation = Path(self.bound["instructions"]["activation_file"]).read_text()
        self.assertIn("Do not open the absent index", activation)
        self.assertIn("bound project adapter at project.yaml", activation)
        self.assertIn('"index_present": false', activation)
        self.cli("review", verdict="PASS", runs=self.runs(reviewer=True))
        self.assertEqual(self.cli("view")["tasks"][0]["status"], "reverified")
        index = self.root / "docs/STANDARDS.md"
        index.parent.mkdir(exist_ok=True)
        index.write_text("# New standards")
        self.assertEqual(self.cli("view")["tasks"][0]["status"], "recheck_required")
        self.assertEqual(self.cli("retry")["status"], "queued")

    def test_reverification_uses_selected_hidden_adapter(self):
        (self.root / ".awf").mkdir(exist_ok=True)
        (self.root / ".awf/project.yaml").write_text("docs:\n  standards: docs/STANDARDS.md\n  standards_root: docs/standards/\n  project: docs/PROJECT.md\n  plans: docs/plans/\n")
        self.start_reverification(contract=True, adapter=".awf/project.yaml")
        self.assertIn("bound project adapter at .awf/project.yaml",
                      Path(self.bound["instructions"]["activation_file"]).read_text())

    def test_reverification_rechecks_missing_catalog_before_pass(self):
        self.start_reverification(contract=True)
        self.assertIn("Do not probe adapter paths", Path(self.bound["instructions"]["activation_file"]).read_text())
        index = self.root / "docs/STANDARDS.md"
        index.parent.mkdir(exist_ok=True)
        index.write_text("# Changed")
        with self.assertRaisesRegex(TaskGraphError, "workspace baseline changed"):
            self.cli("review", verdict="PASS", runs=self.runs(reviewer=True))
        self.assertTrue(self.guard())

    def test_reverification_pins_index_selected_leaves_and_dependencies(self):
        index = "docs/STANDARDS.md"
        code, base = "docs/standards/API.md", "docs/standards/BASE.md"
        (self.root / code).parent.mkdir(parents=True)
        (self.root / index).write_text("[API](standards/API.md) [base](standards/BASE.md) [web](standards/DESIGN_APP.md)")
        (self.root / code).write_text("- Domain: engineering\n[eng-api] [hard] [common](BASE.md)")
        (self.root / base).write_text("- Domain: engineering\n[eng-base] [hard] API")
        sources = [index, code, base]
        self.start_reverification(contract=True, sources=sources)
        self.assertIn("xy-code-standards", [Path(p).parent.name for p in self.bound["instructions"]["skill_files"]])
        with session_flow._plan(self.root, self.fixture.pm, write=False) as (state, _):
            task = state["tasks"]["A"]
            self.assertEqual({str(self.root / p): records.file_digest(self.root, p) for p in sources},
                             task["binding"]["review_standards"])
        before = self.child.read_bytes()
        with self.assertRaisesRegex(TaskGraphError, "verification before project standards reads"):
            self.cli("review", verdict="PASS", runs=self.runs(reviewer=True, standards=sources[:-1]))
        self.child.write_bytes(before)
        result = self.cli("review", verdict="PASS", runs=self.runs(reviewer=True, standards=sources))
        self.assertEqual("reverified", result["status"])
        self.assertEqual("reverified", self.cli("view")["tasks"][0]["status"])
        (self.root / base).write_text("- Domain: engineering\n[eng-base] [hard] new API")
        self.assertEqual("recheck_required", self.cli("view")["tasks"][0]["status"])

    def test_read_only_reverification_keeps_input_guard_until_pass(self):
        self.start_reverification()
        self.cli("review", verdict="PASS", runs=self.runs(reviewer=True))
        self.assertEqual(self.cli("view")["tasks"][0]["status"], "reverified")
        self.assertFalse(self.guard())

    def test_consultant_reads_snapshot_without_reserving_business_resources(self):
        f = self.fixture
        spec = dict(f.consultation(), locks=["exclusive-runner"])
        write_guard.acquire(self.root, "other", spec["locks"])
        guards = self.guard()
        user_turn(f.home, self.root, f.pm, "请实现星河看板，先只读咨询")
        self.cli("propose", task=spec)
        self.cli("authorize")
        self.spawn(self.reserve(), "consultant")
        self.assertEqual(self.guard(), guards)
        self.assertEqual(self.bind()["status"], "consulting")
        self.assertEqual(self.guard(), guards)
        report = dict(facts=["board:1 shows board"], options=["Keep title"], tradeoffs=["No status"])
        self.turn("CONSULTATION " + json.dumps(report) + "\nCONSULTED " + self.marker,
                  activate=True, calls=self.command("cat -- board", self.board.read_text()))
        result = self.cli("consult")
        self.assertEqual(result["status"], "consulted")
        self.assertEqual(result["runtime"]["consultation"], report)
        self.assertEqual(result["runtime"]["consultation_reads"], ["board"])
        self.assertEqual(self.board.read_text(), "board")
        self.assertEqual(self.guard(), guards)
