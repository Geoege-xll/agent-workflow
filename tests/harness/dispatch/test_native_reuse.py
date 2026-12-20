"""Cross-task PM admission with actual private grants, synthetic Codex rollouts and CAS."""

from copy import deepcopy
import os
import shlex
import unittest
from unittest.mock import patch

from lib.harness.dispatch import task_delivery, task_pool
from lib.harness.task_graph.model import TaskGraphError
from tests.harness.dispatch import test_execution_slots as slots


class UUIDProgressTest(unittest.TestCase):
    def test_uuid_progress_needs_complete_native_tool_boundary(self):
        from tests.harness.delivery.test_writer_native_receipts import CodexCompletedTurnTest, native

        case = CodexCompletedTurnTest()
        self.addCleanup(case.doCleanups)
        case.setUp()
        metadata = {"turn_id": case.turn}
        call = dict(type="function_call", status="completed", call_id="call-1",
                    internal_chat_message_metadata_passthrough=metadata)
        output = dict(type="function_call_output", call_id="call-1",
                      internal_chat_message_metadata_passthrough=metadata)
        progress = deepcopy(case.mirror)
        progress["item"].update(id="progress", content=[dict(type="Text", text="Working")])
        message = dict(case.message, id="progress", content=[dict(type="output_text", text="Working")])

        def check(*boundary):
            case.read(case.mirror, case.message, case.end)
            rows = case.path.read_text().splitlines()
            extra = [dict(type="event_msg", payload=progress), dict(type="response_item", payload=message)]
            extra.extend(dict(type="response_item", payload=item) for item in boundary)
            rows[2:2] = [slots.json.dumps(row) for row in extra]
            case.path.write_text("\n".join(rows) + "\n")
            return native.codex_completed_turn(case.path, case.owner, case.thread, case.project)

        self.assertEqual("OK", check(call, output)[0])
        for boundary in ((), (call,), (call, dict(output, call_id="wrong")),
                         (call, dict(output, internal_chat_message_metadata_passthrough={"turn_id": "other"}))):
            with self.assertRaises(native.NativeResultPending):
                check(*boundary)


class NativeReuseTest(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture = slots.ExecutionSlotsTest()
        self.addCleanup(fixture.doCleanups)
        helpers = slots.test_host_events.HostEventsTest
        original = helpers.unbound

        def isolated_pool(test, **kwargs):
            case = original(test, **kwargs)
            data = case.root.parent / "state"
            (data / "task-pools").mkdir(mode=0o700)
            os.environ[task_pool.STATE_HOME_ENV] = str(data / "task-pools")
            os.environ["PLUGIN_DATA"] = str(data)
            return case

        with patch.object(helpers, "unbound", isolated_pool):
            fixture.setUp()
        _, self.first_run = fixture.verified_turn(release_first=False)
        self.case = fixture.case
        self.f = fixture.f
        self.scope = fixture.pending("second")

    def test_unfinished_request_requires_qa_and_retains_original(self):
        result = self.fixture.prepare(self.scope, slots.capacity())
        self.assertEqual("prepared", result["status"])
        self.assertIn("native_arguments", result)

    def test_completed_request_reuses_thread_with_new_grant_and_retains_history(self):
        from lib.hosts.handoff import validated_scratch_slot
        scratch = self.f.scratch.parent / validated_scratch_slot("second")
        self.assertFalse(scratch.exists())
        old = self.case.grant.read_bytes()
        with patch("lib.harness.settlement.closeout.accepted", return_value=None):
            result = self.fixture.prepare(self.scope, slots.capacity())
            self.assertEqual("bound", result["status"], result)
            self.assertEqual("followup_task", result["next_action"], result)
            self.assertTrue(scratch.is_dir())
            self.assertEqual(self.case.ref, result["agent_ref"])
            self.assertNotIn("native_arguments", result)
            other = self.fixture.prepare(self.fixture.pending("third"), slots.capacity())
            self.assertEqual("prepared", other["status"])
        self.assertEqual(old, self.case.grant.read_bytes())
        with self.assertRaises(TaskGraphError):
            self.case.read()
        digest = shlex.split(result["delivery_command"])[-1]
        self.assertNotEqual(digest, self.case.delivery)
        with patch.dict(os.environ, {"CODEX_THREAD_ID": self.case.startup["thread_id"]}):
            from plugins.codex_worker import _claim_source
            args = slots.SimpleNamespace(pm_id=self.f.pm, request_id="second", task_id="api",
                                         plugin_data=str(self.fixture.index.parents[4]), agent_id=self.case.agent,
                                         role="xy-backend", delivery_sha256=digest)
            pointer = self.case.grant.with_suffix(".current")
            original = pointer.read_bytes()
            with slots.chdir(self.fixture.source["root"]):
                self.assertEqual(self.fixture.source, _claim_source(self.f.root, args)[0])
                for generation in ("../outside", "original", "0" * 64):
                    pointer.write_text(slots.json.dumps({"generation": generation}))
                    with self.assertRaises((ValueError, OSError)):
                        _claim_source(self.f.root, args)
                pointer.write_bytes(original)
            def read(value):
                return task_delivery.read_task(self.f.root, self.f.pm, self.case.agent, "second", "api",
                                               None, installed="codex", role="xy-backend", delivery_sha256=value)
            with self.assertRaises(TaskGraphError):
                read(self.case.delivery)
            self.assertEqual("second", read(digest)["task_pack"]["task"]["request_id"])
            with self.assertRaises(TaskGraphError):
                read(digest)
        with task_pool._index(self.f.root, self.f.pm, create=False) as (index, _):
            saved = task_delivery._read(index, self.case.ref, historical_claim=self.case.claim["previous_sha256"])
            self.assertEqual(self.case.delivery, saved["commitment"])

    def test_changed_preferences_or_later_turn_require_new_creation(self):
        with patch("lib.harness.settlement.closeout.accepted", return_value=None):
            args = self.fixture.launch["native_arguments"]
            original = deepcopy(args)
            args["model"] = "other"
            self.assertEqual("prepared", self.fixture.prepare(self.scope, slots.capacity())["status"])
            args.clear()
            args.update(original)
            self.case.children.append({"type": "event_msg", "payload": {"type": "task_started", "turn_id": "later"}})
            self.case.write(self.case.child, self.case.children)
            result = self.fixture.prepare(self.fixture.pending("later"), slots.capacity())
            self.assertEqual("prepared", result["status"])

    def test_two_claims_reserve_the_idle_instance_only_once(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from lib.harness.dispatch import host_events

        other = self.fixture.pending("third")
        start = Barrier(2)
        def prepare(scope):
            args = dict(zip(scope[::2], scope[1::2]))
            target = {"record": args["--record"], "request_id": args["--request-id"], "task_id": "api"}
            start.wait(timeout=10)
            return host_events.prepare_agent(self.f.root, self.f.pm, target, args["--expect-sha256"],
                    {"host_available_subagents": 4}, role="xy-backend", selector="xy-backend",
                    definition=None, source_sha=self.fixture.launch["sources_sha256"], access="available",
                    native_fields=[], claude_version=None, register=False, title=None, recover=False)

        with patch("lib.harness.settlement.closeout.accepted", return_value=None), ThreadPoolExecutor(2) as workers:
            results = list(workers.map(prepare, (self.scope, other)))
        for number, result in enumerate(results):
            if result["status"] == "blocked":
                # 无等待池锁可能返回 EAGAIN。只重试未发布的领取，检查成功者已独占原 ID。
                self.assertEqual("claim", result["phase"])
                self.assertIn("Resource temporarily unavailable", result["reason"])
                results[number] = self.fixture.prepare((self.scope, other)[number], slots.capacity())
        self.assertCountEqual(["prepared", "bound"], [result["status"] for result in results])
        self.assertEqual(1, sum(bool(result.get("reuse")) for result in results))
        self.assertEqual(2, self.fixture.view()["admission"]["active_writers"])

    def test_lower_level_claim_cannot_ignore_available_reuse(self):
        from lib.hosts.dispatch_contract import ManagedCreationDispatch
        args = dict(zip(self.scope[::2], self.scope[1::2]))
        target = {"record": args["--record"], "request_id": "second", "task_id": "api"}
        with (patch("lib.harness.settlement.closeout.accepted", return_value=None),
              self.assertRaisesRegex(TaskGraphError, "requires prepare-agent")):
            task_pool.operate(self.f.root, self.f.pm, "claim", {"host_available_subagents": 4},
                              target=target, expected=args["--expect-sha256"], policy=ManagedCreationDispatch("codex"))

    def test_same_graph_serial_writer_keeps_independent_original(self):
        from tests.harness.dispatch.test_batch_review import BatchReviewTest

        BatchReviewTest.append(self, "extra")
        target = [*self.case.scope[:-1], "extra", "--expect-sha256", self.f.sha]
        result = self.fixture.prepare(target, slots.capacity())
        self.assertEqual("bound", result["status"], result)
        first, second = [task for task in self.f.load()["tasks"] if task["task_type"] == "writer"]
        self.assertEqual(first["agent_ref"], second["agent_ref"])
        self.assertEqual(first["claim_basis_sha256"], second["native_predecessor"])
        self.assertNotEqual(first["claim_basis_sha256"], second["claim_basis_sha256"])
        self.assertEqual(1, self.fixture.view()["admission"]["active_subagents"])


    def test_rework_then_append(self):
        from tests.harness.dispatch.test_batch_review import BatchReviewTest
        case, f = self.case, self.f
        base = slots.git(f.root, "rev-list", "--max-parents=0", "HEAD").decode().strip()
        runs = {"api": self.first_run}

        def append(key):
            BatchReviewTest.append(self, key)
            result = self.fixture.prepare([*case.scope[:-1], key, "--expect-sha256", f.sha], slots.capacity())
            self.assertEqual("bound", result["status"], result)
            self.assertEqual(case.ref, result["agent_ref"])
            return shlex.split(result["delivery_command"])[-1]

        def read(key, digest):
            with patch.dict(os.environ, {"CODEX_THREAD_ID": case.startup["thread_id"]}):
                return task_delivery.read_task(f.root, f.pm, case.agent, f.request, key, None,
                    installed="codex", role="xy-backend", delivery_sha256=digest)["task_pack"]

        def finish(key, digest, path, command):
            pack = read(key, digest)
            if key == "api":
                self.fixture.invoke(["task-ack", *self.fixture.pool, *case.scope[6:], "--agent-id", case.agent,
                                     "--revision", "1", "--ack-source", "native:fixture"])
            (f.root / path).write_text("updated target " + key)
            slots.git(f.root, "add", path)
            slots.git(f.root, "commit", "-m", "update " + key)
            env = slots.ChainMap({"CODEX_THREAD_ID": case.startup["thread_id"]}, task_delivery.os.environ)
            scratch = slots.project_scratch_name(f.root)
            with (slots.chdir(f.root), patch.object(task_delivery, "os", slots.SimpleNamespace(environ=env)),
                  patch("lib.hosts.handoff.project_scratch_name", return_value=scratch),
                  patch("lib.harness.dispatch.pool_records.project_scratch_name", return_value=scratch)):
                result = f.delivery_cli(key, digest, "run-verification", "--check-command", command, "--changed-path", path)
            runs[key] = result["evidence"]
            receipt = result["writer_verification"]
            receipt["self_review"] = slots.test_writer_qa_handoff.self_check(pack, receipt)
            proof = f.write(key + "-verification.json", receipt)
            case.followup()
            answer = "## Build-verify\nWriter verification SHA-256: " + proof["sha256"]
            case.children[-2]["payload"]["content"][0]["text"] = answer
            case.children[-1]["payload"]["last_agent_message"] = answer
            inventory = case.parents[-1]["payload"]
            payload = slots.json.loads(inventory["output"])
            payload["agents"][1]["agent_status"]["completed"] = answer
            inventory["output"] = slots.json.dumps(payload)
            case.write(case.child, case.children)
            case.write(case.parent, case.parents)
            diff = f.write(key + "-scope.json", {"repositories": [slots.scope(f.root, base, slots.head(f.root))]})
            standards = f.write("standards.json", [{k: v for k, v in leaf.items() if k != "domain"}
                                for leaf in f.load()["standards_contract"]["leaves"]])
            flags = []
            for name, ref in (("verification", proof), ("standards", standards), ("scope", diff)):
                flags.extend(["--" + name, ref["path"], "--" + name + "-sha256", ref["sha256"]])
            handed = self.fixture.invoke(["writer-to-qa", *case.scope[:-1], key, "--expect-sha256", f.sha,
                                          "--codex-rollout", str(case.child), *flags])
            self.assertEqual("BUILD_VERIFIED", handed["writer"]["state"], handed)

        second = append("two")
        finish("two", second, "src/two", "test -s src/two")
        review = BatchReviewTest()
        review.f, review.runs = slots.copy(f), runs
        review.reviewer, review.thread = "/root/reviewer", str(slots.uuid4())
        scratch = slots.project_scratch_name(f.root)
        with (slots.chdir(f.root), patch.object(task_delivery, "packaged_host", return_value=None),
              patch.object(slots.pool_cli, "packaged_host", return_value=None),
              patch("lib.hosts.factory.packaged_host", return_value=None),
              patch("lib.hosts.handoff.project_scratch_name", return_value=scratch),
              patch("lib.harness.dispatch.pool_records.project_scratch_name", return_value=scratch)):
            review.bind_reviewer({"qa": {"target": {**f.target, "task_id": "qa"}}})
            failed = review.settle(review.review("failed", fail=True))
        action, = failed["rework"]
        self.assertEqual("api", action["task_id"])
        f.update({"tasks": {"api": {"rework_from_qa": action["rework_from_qa"]}}})
        f.update({"tasks": {"api": {"set": {"state": "RUNNING"}}}})
        refreshed = self.fixture.invoke(["task-refresh", *self.fixture.pool, *case.scope[6:], "--agent-id", case.agent])
        revised = shlex.split(refreshed["delivery_command"])[-1]
        with self.assertRaises(TaskGraphError):
            case.read()
        finish("api", revised, "src/one", self.fixture.command)
        third = append("three")
        for key, digest in (("two", second), ("api", revised)):
            with self.assertRaises(TaskGraphError):
                read(key, digest)
        with task_pool._index(f.root, f.pm, create=False) as (index, _):
            for row in f.load()["tasks"]:
                if row["id"] in ("api", "two"):
                    grant = task_delivery._read(index, case.ref, historical_claim=row["claim_basis_sha256"])
                    self.assertEqual(row["id"], grant["facts"]["identity"]["target"]["task_id"])
                    self.assertTrue(grant["accepted"])
        a, b, c = [row for row in f.load()["tasks"] if row["task_type"] == "writer"]
        self.assertEqual(a["claim_basis_sha256"], b["native_predecessor"])
        self.assertEqual(b["claim_basis_sha256"], c["native_predecessor"])
        self.assertEqual(1, self.fixture.view()["admission"]["active_writers"])
        finish("three", third, "src/three", "test -s src/three")
        self.assertEqual(0, self.fixture.view()["admission"]["active_writers"])


class SerialBatchTest(unittest.TestCase):
    """Real QA packs and settlements. Synthetic Claude package and native events."""

    def test_two_batches_keep_separate_grants_and_final_reviewer(self):
        from lib.delivery.worktree_cli import head, scope
        from lib.harness.dispatch import native_reuse, qa_settlement
        from lib.hosts.dispatch_contract import ManagedCreationDispatch
        from tests.harness.dispatch import test_batch_review as batch

        review = batch.BatchReviewTest()
        self.addCleanup(review.doCleanups)
        review.setUp()
        f = review.f
        policy = ManagedCreationDispatch("claude")
        # 旧 Claude 包沿用私有首签。能力探测仍读取真实清单并核对字节摘要，
        # 缺失清单不能代表不支持一次性签收槽。
        package = f.root.parent / "claude-fixture"
        package.mkdir()
        manifest = b'{"plugin_version":"fixture","payload_sha256":{}}'
        self.enterContext(patch.object(task_delivery, "PACKAGE", package))
        (package / "sources.json").write_bytes(manifest)
        digest = batch.fixture.records.digest(manifest)
        launch = {"role": "xy-qa", "host": "claude", "native_arguments": {}, "package": str(package),
                  "sources_sha256": digest}
        source = {"source_root": str(package), "source_sha256": digest, "plugin_version": "fixture"}
        agent = "fixture-reviewer"
        ref = {"host": "claude", "agent_id": agent}
        original_source = task_delivery.claim_source
        self.enterContext(patch.object(task_pool, "current_native_pm", return_value=True))

        def claim_source(*args, **kwargs):
            return source if args[4] == "claude" else original_source(*args, **kwargs)

        self.enterContext(patch.object(task_delivery, "claim_source", claim_source))

        def start_batch(result):
            target = review.qa = result["qa"]["target"]
            claim = task_pool.operate(f.root, f.pm, "claim", batch.fixture.CAPACITY, target=target,
                                      expected=f.sha, policy=policy, writer_launch=launch)
            with task_pool._index(f.root, f.pm, create=False) as (index, data):
                prior = task_pool.read_writer_preparation(index, claim).get("reuse")
            if hasattr(review, "token"):
                self.assertEqual(ref, prior["agent_ref"])
                issued = native_reuse.deliver(f.root, f.pm, claim, policy, prior)
                self.assertEqual("SendMessage", issued["next_action"], issued)
                self.assertNotEqual(review.token, issued["delivery_credential"])
                with self.assertRaises(TaskGraphError):
                    task_delivery.read_task(f.root, f.pm, agent, f.request, target["task_id"],
                                            review.token, installed="claude")
            else:
                self.assertIsNone(prior)
                task_pool.arm_claude_observation(f.root, f.pm, target, f.sha)
                task_pool.bind(f.root, f.pm, claim, ref, policy=policy, check_observation=lambda task: None)
                issued = task_delivery.issue_bound(f.root, f.pm, {"status": "bound", "target": target,
                    "agent_ref": ref, "native_creation_evidence": {"fixture": True}}, installed="claude")
            review.token = issued["delivery_credential"]
            f.agent = agent
            review.pack = task_delivery.read_task(f.root, f.pm, agent, f.request, target["task_id"],
                                                  review.token, installed="claude")["task_pack"]

        def accept(name):
            read = task_delivery.read_task
            def claude_reader(*args, **kwargs):
                return read(*args, **{**kwargs, "installed": "claude"})
            with patch.object(task_delivery, "read_task", claude_reader):
                proof = review.review(name)
            marker = "[Audit result] PASS\nQA handoff SHA-256: " + proof["handoff"]["sha256"]
            if name == "first":
                review.claude_completed(marker)
            else:
                parent = f.root / f"{f.owner}.jsonl"
                task_pool.observe_claude({"hook_event_name": "SubagentStop", "cwd": str(f.root),
                    "session_id": f.owner, "agent_id": agent, "transcript_path": str(parent),
                    "agent_transcript_path": str(f.root / f.owner / "subagents" / f"agent-{agent}.jsonl"),
                    "last_assistant_message": marker}, project_dir=str(f.root))
            result = qa_settlement.settle(f.root, f.pm, review.qa, f.sha, **proof, installed="claude")
            self.assertEqual("settled", result["status"], result)

        review.bind_reviewer = start_batch
        review.start(second=False, claude=True)
        accept("first")
        review.append("two")
        previous = head(f.root)
        advance = f.advance

        def finish(**kwargs):
            task_pool.arm_claude_observation(f.root, f.pm, f.target, f.sha)
            review.claude_completed("## Build-verify\nWriter verification SHA-256: " + f.verification["sha256"])
            return advance(codex_rollout=None, scope=None)

        with patch.object(f, "advance", finish):
            review.second_writer()
        second = f.write("two-scope.json", {"batch_writer_ids": ["two"],
                         "scope_ref": {"repositories": [scope(f.root, previous, head(f.root))]}})
        ready = f.advance(scope=second, capacity=batch.fixture.CAPACITY)
        self.assertIn("target", ready.get("qa", {}), ready)
        start_batch(ready)
        accept("second")
        self.assertEqual(["passed", "passed"], [row["status"] for row in review.checkpoint()["batch_reviews"]])
        final = f.advance(capacity=batch.fixture.CAPACITY)["qa"]["target"]
        claim = task_pool.operate(f.root, f.pm, "claim", batch.fixture.CAPACITY, target=final,
                                  expected=f.sha, policy=policy, writer_launch=launch)
        with task_pool._index(f.root, f.pm, create=False) as (index, data):
            self.assertNotIn("reuse", task_pool.read_writer_preparation(index, claim))
