"""Session transitions with actual native user logs, session storage and shared guards."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.harness.dispatch import host_events, session_flow as flow, write_guard
from lib.harness.qa import session_delivery
from lib.harness.task_graph.model import TaskGraphError
from lib.runtime.contracts import Fault
from tests.harness.dispatch.session_fixtures import pm_decision, user_turn


NO_DOCS = dict(project_docs_update="not_required", project_index_update="not_required",
               change_type="none", affected_features=[], reason="No durable changes")


class SessionFlowTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = self.home / "project"
        (self.root / "src").mkdir(parents=True)
        # The read-only case probe needs an existing name on non-Darwin filesystems.
        # Neither of the independently reserved targets A and B exists yet.
        (self.root / "src" / "existing.py").touch()
        owner = str(uuid4())
        self.pm = "codex:" + owner
        self.enterContext(patch.dict(os.environ, CODEX_THREAD_ID=owner, CODEX_HOME=str(self.home / ".codex"), PLUGIN_DATA="", CLAUDE_PLUGIN_DATA=""))
        self.enterContext(patch("lib.hosts.factory.packaged_host", return_value="codex"))
        self.enterContext(patch.object(host_events.native, "_codex_sessions", return_value=self.home / ".codex/sessions"))
        self.enterContext(patch.object(flow, "user_storage_root", return_value=self.home / "private"))
        self.enterContext(patch.object(write_guard, "storage_root", return_value=self.home / "guards"))
        self.enterContext(patch.object(flow.session_native, "stop_stamp", return_value="original-native-stamp"))
        self.enterContext(patch.object(flow.session_native, "verify_protection", autospec=True))
        self.observe = self.enterContext(patch.object(flow.session_native, "observe", autospec=True,
            return_value=dict(report={}, protection_stamp="original-native-stamp")))
        for method in ("prepare", "validate_runs", "deliver", "review", "close", "current", "delivery_current"):
            self.enterContext(patch.object(session_delivery, method, autospec=True, return_value=True))

        session_delivery.review.side_effect = lambda root, task, data: task.update(review={"sha256": "a" * 64})

    def test_missing_proposal_envelope_is_not_a_native_evidence_failure(self):
        state = {"tasks": {}, "proposals": {}}
        with self.assertRaisesRegex(TaskGraphError, "session-start requires.*native_fields"):
            flow._transition(self.root, self.pm, state, "start", {"task_id": "probe"}, self.fail)
        for payload in ({"id": "probe", "reverify": True}, {"task": None}, {"task": []}):
            with self.subTest(payload=payload), self.assertRaisesRegex(TaskGraphError, "session-propose expects"):
                flow._intake(self.root, self.pm, state, "propose", payload)
        with self.assertRaisesRegex(TaskGraphError, "session-propose requires task.id"):
            flow._intake(self.root, self.pm, state, "propose", {"task": {}})
        self.assertEqual(state, {"tasks": {}, "proposals": {}})

    def test_reverify_reports_forbidden_implementation_fields(self):
        spec = dict(id="verify", revision=1, goal="复验", solution="核对输出",
                    acceptance="逐项核对导出内容；逐项核对格式", reverify=True,
                    paths=[], inputs=["src"], commands=["check"])
        fields = dict(acceptance_items=["内容", "格式"], dependencies=[],
                      document_paths=[], controlled_document_projection=NO_DOCS)
        for extra in ({key: value} for key, value in fields.items()):
            with self.subTest(fields=list(extra)), self.assertRaisesRegex(
                    TaskGraphError, "omit non-read-only reverification fields: " + next(iter(extra))):
                flow._intake(self.root, self.pm, {"tasks": {}}, "propose",
                             {"task": {**spec, **extra}})
        with self.assertRaisesRegex(TaskGraphError,
                "omit non-read-only reverification fields: " + ", ".join(sorted(fields))):
            flow._intake(self.root, self.pm, {"tasks": {}}, "propose",
                         {"task": {**spec, **fields}})
        for extra in (dict(paths=["src"]), dict(inputs=[]), dict(commands=[]),
                      dict(role="xy-backend"), dict(reverify=False)):
            with self.subTest(extra=extra), self.assertRaises(TaskGraphError):
                flow._intake(self.root, self.pm, {"tasks": {}}, "propose",
                             {"task": {**spec, **extra}})

    def test_stop_turn_targets_bound_instance_and_checks_workspace_identity(self):
        from contextlib import nullcontext
        binding = dict(codex_resume=True, agent="worker", thread="thread", kind="writer",
                       workspace=str(self.home / "original"), marker="xy-marker")
        from lib.harness.dispatch import session_workspace
        folder = Path(binding["workspace"])
        folder.mkdir()
        state = dict(tasks={"A": dict(status="stopping", binding=binding,
                                     isolation=dict(workspace=session_workspace._id(folder)))})
        with patch.object(flow, "_plan", return_value=nullcontext((state, None))):
            for kind, status in (("writer", "stopping"), ("reviewer", "reviewing")):
                binding["kind"] = kind
                state["tasks"]["A"]["status"] = status
                turn = flow.parallel_turn(self.root, self.pm, ["stop", "A"])
                self.assertEqual(turn["cwd"], binding["workspace"])
                self.assertEqual(set(turn), {"threadId", "input", "cwd"})
                self.assertEqual(self.pm.partition(":")[2], turn["threadId"])
                text = turn["input"][0]["text"]
                payload = json.loads(text[text.index("{"):])
                self.assertEqual(binding["agent"], payload["target"])
                self.assertIn(binding["marker"], payload["message"])
            with self.assertRaises(TaskGraphError):
                flow.parallel_turn(self.root, self.pm, ["stop", "A", "B"])
            with self.assertRaises(TaskGraphError):
                flow.parallel_turn(self.root, self.pm, ["stop", "A"], native_events=True)
            state["tasks"]["A"]["status"] = "closed"
            with self.assertRaises(TaskGraphError):
                flow.parallel_turn(self.root, self.pm, ["stop", "A"])
            state["tasks"]["A"]["status"] = "reviewing"
            folder.rename(self.home / "original-retained")
            folder.mkdir()
            with self.assertRaisesRegex(TaskGraphError, "identity changed"):
                flow.parallel_turn(self.root, self.pm, ["stop", "A"])

    def test_read_permissions_previews_the_frozen_launch_without_reserving(self):
        self.ready("A")
        path = flow.location(self.root, self.pm) / "plan.json"
        before = path.read_bytes()
        result = flow.permissions(self.root, self.pm)
        self.assertEqual(before, path.read_bytes())
        self.assertEqual("unverified", result["host_access"])
        scope, = result["dispatch"]
        self.assertEqual(["check"], scope["commands"])
        self.assertFalse(scope["read_only"])
        self.assertEqual(scope, self.start("A")["permission_scope"])

    def test_unavailable_feedback_does_not_expand_or_block_required_permissions(self):
        with patch.object(flow.session_feedback, "destination", side_effect=ValueError):
            plan = flow.permissions(self.root, self.pm, prepare=True)
        self.assertIsNone(plan["optional_feedback_directory"])
        self.assertEqual([plan["session"], plan["shared_guard"]], plan["writable_roots"])

    def shared_parallel_writers(self):
        for name in ("A", "B"):
            self.ready(name)
            self.change("start", name, native_fields=["fork_turns", "task_name"],
                        capacity={"host_available_subagents": 2})
            self.change("bind", name, agent="writer-" + name, thread="thread-" + name)

    def test_shared_parallel_dispatch_preserves_independent_authority_and_inherited_permissions(self):
        self.shared_parallel_writers()
        guards = write_guard.view(self.root)
        result = flow.parallel_turn(self.root, self.pm, ["dispatch", "A", "B"])
        turn = result["app_server_turn"]
        self.assertEqual(set(turn), {"threadId", "input", "cwd"})
        self.assertEqual(["--cd", str(self.root), "resume", self.pm.partition(":")[2]], result["cli_arguments"])
        prompt = result["cli_prompt"]
        self.assertEqual(prompt, turn["input"][0]["text"])
        self.assertIn("before waiting for any target", prompt)
        self.assertNotIn("timeout_ms", prompt)
        resident = flow.parallel_turn(self.root, self.pm, ["dispatch", "A", "B"], native_events=True)
        self.assertNotIn("timeout_ms", resident["cli_prompt"])
        messages = json.loads(prompt[prompt.index('[{"target"'):])
        self.assertEqual(["writer-A", "writer-B"], [row["target"] for row in messages])
        with flow._plan(self.root, self.pm, write=False) as (state, _):
            for name, other, row in zip(("A", "B"), ("B", "A"), messages):
                task = state["tasks"][name]
                self.assertIn(task["binding"]["shared_activation_file"], row["message"])
                self.assertNotIn(state["tasks"][other]["binding"]["shared_activation_file"], row["message"])
                self.assertIn(json.dumps(task["approval"]["scope"], ensure_ascii=False), row["message"])
                self.assertNotIn("src/" + other, row["message"])
        self.assertEqual(guards, write_guard.view(self.root))

    def test_shared_parallel_dispatch_rejects_invalid_batch_before_parent_turn(self):
        self.shared_parallel_writers()
        with patch.object(flow.host_dispatch, "codex_parallel_turn") as turn:
            for args in (["dispatch", "A", "A"], ["dispatch", "A", "missing"], ["probe", "A", "B"]):
                with self.subTest(args=args), self.assertRaises(TaskGraphError):
                    flow.parallel_turn(self.root, self.pm, args)
                turn.assert_not_called()

    def test_shared_parallel_dispatch_rejects_changed_activation_file(self):
        self.shared_parallel_writers()
        with flow._plan(self.root, self.pm, write=False) as (state, _):
            file = Path(state["tasks"]["B"]["binding"]["shared_activation_file"])
        file.write_text("changed authority")
        with patch.object(flow.host_dispatch, "codex_parallel_turn") as turn:
            with self.assertRaises(TaskGraphError):
                flow.parallel_turn(self.root, self.pm, ["dispatch", "A", "B"])
            turn.assert_not_called()

    def test_shared_parallel_turn_is_read_only_and_rejects_stopped_writer(self):
        self.shared_parallel_writers()
        path = flow.location(self.root, self.pm) / "plan.json"
        before = path.read_bytes()
        self.observe.reset_mock()
        first = flow.parallel_turn(self.root, self.pm, ["dispatch", "A", "B"])
        self.assertEqual(first, flow.parallel_turn(self.root, self.pm, ["dispatch", "A", "B"]))
        self.assertEqual(before, path.read_bytes())
        self.observe.assert_not_called()
        self.change("stop", "A")
        with patch.object(flow.host_dispatch, "codex_parallel_turn") as turn:
            with self.assertRaisesRegex(TaskGraphError, "writing task"):
                flow.parallel_turn(self.root, self.pm, ["dispatch", "A", "B"])
            turn.assert_not_called()
        self.assertEqual({"A": "failed", "B": "writing"}, self.status())

    def test_shared_parallel_dispatch_rechecks_live_guard_and_project_baseline(self):
        self.shared_parallel_writers()
        with patch.object(flow.host_dispatch, "codex_parallel_turn") as turn:
            path = self.root / "src/B"
            path.write_text("concurrent edit")
            with self.assertRaises(TaskGraphError):
                flow.parallel_turn(self.root, self.pm, ["dispatch", "A", "B"])
            path.unlink()
            with flow._plan(self.root, self.pm, write=False) as (state, _):
                guard = state["tasks"]["B"]["guard"]
            write_guard.release(self.root, **guard, stopped=True)
            with self.assertRaisesRegex(TaskGraphError, "stale write guard"):
                flow.parallel_turn(self.root, self.pm, ["dispatch", "A", "B"])
            turn.assert_not_called()

    def test_shared_parallel_dispatch_rejects_duplicate_native_identity(self):
        from contextlib import nullcontext
        from copy import deepcopy
        self.shared_parallel_writers()
        with flow._plan(self.root, self.pm, write=False) as (original, _):
            original = deepcopy(original)
        with patch.object(flow.host_dispatch, "codex_parallel_turn") as turn:
            for key in ("agent", "thread"):
                state = deepcopy(original)
                state["tasks"]["B"]["binding"][key] = state["tasks"]["A"]["binding"][key]
                with self.subTest(key=key), patch.object(flow, "_plan", return_value=nullcontext((state, None))):
                    with self.assertRaisesRegex(TaskGraphError, "distinct identities"):
                        flow.parallel_turn(self.root, self.pm, ["dispatch", "A", "B"])
                turn.assert_not_called()

    def turn(self, text):
        user_turn(self.home, self.root, self.pm, text)

    def change(self, action, name, **data):
        return flow.change(self.root, self.pm, action, {"id": name, **data})

    def propose(self, name, **options):
        task = dict(id=name, role="xy-backend", revision=1, goal="模块" + name, locks=["ddl:" + name.lower()], paths=["src/" + name], commands=["check"],
                    solution="添加模块", acceptance="检查模块", controlled_document_projection=NO_DOCS)
        return flow.change(self.root, self.pm, "propose", {"task": {**task, **options}})

    def ready(self, name, **options):
        self.turn("开发模块" + name)
        proposal = self.propose(name, **options)
        self.change("authorize", name, decision=pm_decision(proposal))

    def start(self, name, total=3):
        return self.change("start", name, isolated_workspace=True, native_fields=["agent_type", "fork_turns"], capacity=dict(configured_subagents=total, host_available_subagents=2))

    def launch(self, name, agent):
        self.start(name)
        self.change("bind", name, agent=agent)

    def pass_review(self, name):
        # Simulate the bound Reviewer's successful run in these state-machine
        # fixtures. Transcript provenance is exercised in test_session_native.
        with flow._plan(self.root, self.pm, write=False) as (state, _):
            task = state["tasks"][name]
        criterion, = task["acceptance_items"]
        command, = task["commands"]
        self.observe.return_value["report"]["acceptance_results"] = [
            dict(task_id=name, item=criterion, verdict="PASS", run_index=0,
                 finding="Module check completed successfully.", uncovered_reason="")]
        runs = [dict(agent_id=task["reviewer"], command=command, exit_code=0, sha256="c" * 64, path=name + ".jsonl")]
        return self.change("review", name, verdict="PASS", runs=runs)

    def test_existing_plan_read_requires_private_directory_and_original_file(self):
        with self.assertRaisesRegex(TaskGraphError, "missing original session directory"):
            with flow._plan(self.root, self.pm, write=False, require_existing=True):
                self.fail("no original session")
        with flow._plan(self.root, self.pm, write=True):
            pass
        with self.assertRaisesRegex(TaskGraphError, "missing original session plan"):
            with flow._plan(self.root, self.pm, write=False, require_existing=True):
                self.fail("empty directory is not a plan")
        self.ready("A")
        with flow._plan(self.root, self.pm, write=False, require_existing=True) as (state, _):
            self.assertEqual(state["tasks"]["A"]["status"], "queued")

    def status(self, *, recheck=False):
        return {task["id"]: task["status"] for task in flow.view(self.root, self.pm, recheck=recheck)["tasks"]}

    def test_shared_writers_exclude_overlapping_paths_and_recheck_user_changes(self):
        options = dict(native_fields=["fork_turns"], capacity={"host_available_subagents": 3})
        for name in ("A", "B"):
            self.ready(name, paths=["src/existing.py"], locks=["prototype:course-plan"])
        self.change("start", "A", **options)
        for status in ("starting", "writing"):
            with self.subTest(status=status), self.assertRaisesRegex(TaskGraphError, "overlapping active Writer: A"):
                self.change("start", "B", **options)
            view = flow.view(self.root, self.pm)
            rows = {row["id"]: row for row in view["tasks"]}
            self.assertEqual(status, rows["A"]["status"])
            self.assertEqual("queued", rows["B"]["status"])
            self.assertEqual(["A"], rows["B"]["waiting_on"])
            self.assertNotIn("B", view["ready"])
            if status == "starting":
                self.change("bind", "A", agent="writer-a", thread="a")
        self.assertFalse(write_guard.view(self.root))
        self.change("stop", "A")
        self.assertIn("B", flow.view(self.root, self.pm)["ready"])
        self.change("start", "B", **options)
        (self.root / "src/existing.py").write_text("user change")
        with self.assertRaisesRegex(TaskGraphError, "baseline changed"):
            self.change("bind", "B", agent="writer-b", thread="b")
        self.assertEqual("user change", (self.root / "src/existing.py").read_text())

    def test_joint_summary_is_reused_only_inside_one_view(self):
        self.ready("A")
        self.ready("B", request_id="A")
        with patch.object(flow.session_integration, "_summary", wraps=flow.session_integration._summary) as summary:
            rows = flow.view(self.root, self.pm)["tasks"]
            self.assertEqual(1, summary.call_count)
            self.assertEqual([["A", "B"]] * 2, [row["integration"]["members"] for row in rows])
            flow.view(self.root, self.pm)
            self.assertEqual(2, summary.call_count)

    def test_joint_shared_reviewer_cannot_use_a_replacement_guard(self):
        for name in ("A", "B"):
            self.ready(name, request_id="A")
            self.launch(name, name.lower())
            self.change("deliver", name)
            self.launch(name, "qa-" + name)
            self.pass_review(name)
        with flow._plan(self.root, self.pm, write=True) as (state, save):
            for task in state["tasks"].values():
                task.update(source_baseline=dict(files={}, adapter=None), document_baseline={},
                            delivery=dict(repositories=[], runs=[], changed=[], snapshot=dict(files={})))
                task["review"]["runs"] = []
            save()
        self.change("integrate", "A", phase="start", native_fields=["fork_turns"],
                    capacity={"host_available_subagents": 1})
        self.change("integrate", "A", phase="bind", agent="joint", thread="thread")
        with flow._plan(self.root, self.pm, write=False) as (state, _):
            original = state["tasks"]["A"]["integration"]["guard"]
        write_guard.release(self.root, **original, stopped=True)
        token = write_guard.acquire(self.root, original["owner"], ["ddl:a", "ddl:b"])
        self.observe.reset_mock()
        for verdict in ("PASS", "FAIL"):
            with self.assertRaisesRegex(TaskGraphError, "stale write guard"):
                self.change("integrate", "A", phase="review", verdict=verdict, runs=[])
        self.observe.assert_not_called()
        self.assertTrue(write_guard.held(self.root, original["owner"], token))
        with flow._plan(self.root, self.pm, write=False) as (state, _):
            self.assertEqual("reviewing", state["tasks"]["A"]["integration"]["status"])

    def test_codex_review_packet_is_private_bound_and_never_replaces_evidence(self):
        # 原生夹具提供 Writer 和独立 QA 各自的命令回执。
        # 本测试类的通用状态机 mock 不适用于原件完整性；暂时恢复它们。
        from tests.harness.dispatch.test_session_native import NativeSessionTest
        self.doCleanups()
        fixture = NativeSessionTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.start_worker()
        (fixture.workspace / "board").write_text("board")
        writer, = fixture.finish("DELIVERED")
        fixture.cli("deliver", runs=[writer])
        reply = fixture.launch("reviewer", contract=True, compact_review=True, codex_resume=True,
                               native_fields=["agent_type", "fork_turns", "task_name"])
        import shutil
        self.addCleanup(shutil.rmtree, fixture.workspace.parent.parent)
        file = Path(reply["instructions"]["review_packet"])
        self.assertEqual(file.parent, fixture.workspace.parent)
        self.assertEqual(0, file.stat().st_mode & 0o077)
        original = file.read_bytes()
        packet = json.loads(original)
        self.assertEqual(packet["marker"], fixture.marker)
        self.assertEqual(packet["approval"]["scope"], reply["scope"])
        transcript = fixture.root / writer["path"]
        self.assertEqual(packet["native_transcript_paths"], [str(transcript)])
        self.assertNotIn("history", packet)
        call = json.loads(transcript.read_bytes().splitlines()[0])["payload"]["call_id"]
        self.assertEqual(dict(writer, call_id=call), packet["delivery"]["runs"][0])
        runs = fixture.finish("PASS", extra_reads=[str(transcript)])
        with self.assertRaises(TaskGraphError):
            fixture.cli("review", verdict="PASS", runs=[writer])
        file.write_bytes(original + b" ")
        with self.assertRaisesRegex(TaskGraphError, "review packet changed"):
            fixture.cli("review", verdict="PASS", runs=runs)
        self.assertEqual("reviewing", fixture.cli("view")["tasks"][0]["status"])
        file.write_bytes(original)
        receipt = transcript.read_bytes()
        transcript.write_bytes(receipt + b"changed")
        with self.assertRaises(TaskGraphError):
            fixture.cli("review", verdict="PASS", runs=runs)
        transcript.write_bytes(receipt)
        self.assertEqual("accepted", fixture.cli("review", verdict="PASS", runs=runs)["status"])

    def test_direct_native_cwd_is_checked_before_guard_acquisition(self):
        self.ready("A")
        launch = self.change("start", "A", isolated_workspace=True,
                             native_fields=["agent_type", "fork_turns", "cwd"],
                             capacity=dict(host_available_subagents=1))
        self.assertEqual({"cwd": launch["workspace"]}, launch["workspace_arguments"])
        self.assertNotIn("cli_arguments", launch)
        path = Path(launch["workspace"]) / "src/A"
        path.write_text("unbound write")
        with self.assertRaisesRegex(TaskGraphError, "isolated workspace changed"):
            self.change("bind", "A", agent="worker-a")
        self.assertFalse(write_guard.view(self.root))
        self.assertFalse((self.root / "src/A").exists())

    def test_skill_requirements_are_bound_to_scope_and_cannot_grant_commands(self):
        self.turn("开发模块A")
        with self.assertRaises(TaskGraphError):
            self.propose("A", skill_commands={"xy-build-verify": "different"})
        with self.assertRaises(TaskGraphError):
            self.propose("A", audit_surfaces=["ui", "ui"])
        proposal = self.propose("A", required_skills=["xy-mobile-ui"], audit_surfaces=["ui"])
        self.assertEqual(["xy-code-standards"], proposal["scope"]["qa_required_skills"])
        self.assertEqual(["standards-conformance", "ui"], proposal["scope"]["audit_surfaces"])
        self.change("authorize", "A", decision=pm_decision(proposal))
        with flow._plan(self.root, self.pm, write=True) as (state, save):
            state["tasks"]["A"]["required_skills"] = []
            save()
        with self.assertRaises(TaskGraphError):
            self.start("A")

    def test_design_standards_writer_uses_only_selected_leaves_without_prototype(self):
        from tests.harness.dispatch.fixtures import ADAPTER
        (self.root / "project.yaml").write_text(ADAPTER)
        self.turn("开发模块A")
        for path in ("docs/standards", "docs/standards/prototype/a.html", "src/A"):
            with self.assertRaises(TaskGraphError):
                self.propose("A", role="xy-uiux", paths=[path], design_mode="standards_only")
        proposal = self.propose("A", role="xy-uiux", paths=["docs/standards/DESIGN_APP.md"], design_mode="standards_only")
        self.change("authorize", "A", decision=pm_decision(proposal))
        self.assertEqual(["xy-ui-design"], self.start("A")["profile"]["skills"])

    def test_adding_unapproved_skill_after_inception_is_rejected(self):
        self.ready("A")
        with flow._plan(self.root, self.pm, write=True) as (state, save):
            state["tasks"]["A"]["required_skills"] = ["xy-mobile-ui"]
            save()
        with self.assertRaises(TaskGraphError):
            self.start("A")

    def test_skill_claims_cannot_replace_independent_acceptance_results(self):
        self.ready("A")
        self.launch("A", "writer")
        self.change("deliver", "A")
        self.launch("A", "reviewer")
        self.observe.return_value["report"] = dict(
            skills_used=["xy-qa-review", "xy-code-standards"], covered_audit_surfaces=["standards-conformance"],
            unavailable_required_skills=[], uncovered_audit_surfaces=[])
        run = dict(agent_id="reviewer", command="check", exit_code=0, sha256="c" * 64, path="A.jsonl")
        with self.assertRaisesRegex(TaskGraphError, "acceptance results"):
            self.change("review", "A", verdict="PASS", runs=[run])
        session_delivery.review.assert_not_called()
        self.assertEqual("reviewing", self.status()["A"])
        self.assertEqual("accepted", self.pass_review("A")["status"])

    def test_role_inference_is_frozen_before_authorization(self):
        from lib.skills import role_selection
        self.turn("开发模块A")
        task = dict(id="A", revision=1, goal="模块A", paths=["index.html"], commands=["check"],
                    solution="添加模块", acceptance="检查模块", controlled_document_projection=NO_DOCS)
        proposal = flow.change(self.root, self.pm, "propose", {"task": task})
        self.assertEqual("xy-web", proposal["scope"]["role"])
        with patch.object(role_selection, "_engineering", side_effect=AssertionError("must not infer again")):
            self.change("authorize", "A", decision=pm_decision(proposal))
            start = self.start("A")
        self.assertEqual("xy-web", start["profile"]["role"])
        with patch.object(flow.session_roles, "resolve", return_value=dict(start["profile"], role="xy-backend")):
            with self.assertRaisesRegex(TaskGraphError, "configuration changed"):
                self.change("bind", "A", agent="changed")
        self.assertFalse(write_guard.view(self.root))

    def test_discuss_add_parallel_then_promote_with_free_capacity(self):
        self.ready("A")
        self.launch("A", "a")
        self.turn("讨论模块B")
        proposal = self.propose("B", append=True)
        self.assertEqual({"A": "writing"}, self.status())
        self.assertEqual(1, len(write_guard.view(self.root)))
        self.turn("按这个方案追加")
        self.change("authorize", "B", decision=pm_decision(proposal))
        self.launch("B", "b")
        self.ready("C")
        with self.assertRaisesRegex(TaskGraphError, "slot"):
            self.start("C", total=2)
        self.assertEqual({"A": "writing", "B": "writing", "C": "queued"}, self.status())
        self.assertEqual(2, len(write_guard.view(self.root)))
        self.change("deliver", "A")
        self.start("C", total=2)
        self.change("bind", "C", agent="c")
        self.assertEqual({"A": "awaiting_qa", "B": "writing", "C": "writing"}, self.status())

    def test_host_owns_slots_and_project_can_limit_writers(self):
        self.ready("A")
        self.start("A")
        self.ready("B")
        options = dict(isolated_workspace=True, native_fields=["fork_turns"],
                       capacity=dict(host_available_subagents=1))
        self.change("start", "B", **options)
        with flow._plan(self.root, self.pm, write=False) as (state, _):
            marker = state["tasks"]["B"]["binding"]["marker"]
        self.change("abandon", "B", marker=marker)
        with patch.object(flow.session_roles, "_verified_material",
                          wraps=flow.session_roles._verified_material) as material:
            bound = self.change("bind", "A", agent="a")
            material.assert_called_once()
            self.assertIn(bound["instructions"]["role_text"], bound["activation"])
        options["capacity"]["configured_writers"] = 1
        with self.assertRaisesRegex(TaskGraphError, "slot"):
            self.change("start", "B", **options)
        options["capacity"]["configured_writers"] = 2
        launch = self.change("start", "B", **options)
        self.assertEqual("injected", launch["profile"]["mode"])
        self.assertEqual({"fork_turns": "none"}, launch["profile"]["native_arguments"])
        self.assertEqual({"A": "writing", "B": "starting"}, self.status())

    def test_project_writer_limit_does_not_block_independent_review(self):
        self.ready("A")
        self.launch("A", "a")
        self.change("deliver", "A")
        self.ready("B")
        self.launch("B", "b")
        launch = self.change("start", "A", isolated_workspace=True, native_fields=["agent_type", "fork_turns"],
                             capacity=dict(host_available_subagents=1, configured_writers=1))
        self.assertEqual("reviewer", launch["kind"])
        self.assertEqual("xy-qa", launch["profile"]["native_arguments"]["agent_type"])

    def test_reconcile_before_scheduling_blocked_writer(self):
        self.ready("A")
        self.launch("A", "a")
        self.ready("B", paths=["src/A"], locks=["ddl:a"])
        status = flow.view(self.root, self.pm)
        self.assertEqual([], status["ready"])
        action = next(r for r in status["tasks"] if r["id"] == "B")["next_action"]
        self.assertEqual("recover", action["action"])
        self.observe.side_effect = TaskGraphError("missing stop evidence")
        result = flow.change(self.root, self.pm, **action)
        self.assertEqual("missing stop evidence", result["retained"][0]["reason"])
        self.assertEqual([], result["ready"])
        self.observe.side_effect = None
        self.assertEqual(["B"], flow.change(self.root, self.pm, **action)["ready"])

    def test_conflict_and_resume_wait_for_stop(self):
        self.ready("A")
        self.launch("A", "a")
        self.ready("B", paths=["src/A"], locks=["ddl:a"])
        self.observe.side_effect = TaskGraphError("missing stop evidence")
        with self.assertRaisesRegex(TaskGraphError, "conflict"):
            self.start("B")
        self.turn("暂停A")
        self.change("pause", "A")
        with self.assertRaisesRegex(TaskGraphError, "conflict"):
            self.start("B")
        self.assertEqual({"A": "stopping", "B": "queued"}, self.status())
        self.assertEqual(1, len(write_guard.view(self.root)))
        with self.assertRaisesRegex(TaskGraphError, "late"):
            self.change("deliver", "A")
        self.observe.side_effect = TaskGraphError("missing stop evidence")
        with self.assertRaisesRegex(TaskGraphError, "missing stop evidence"):
            self.change("stop", "A")
        self.assertEqual(1, len(write_guard.view(self.root)))
        self.observe.side_effect = None
        self.change("stop", "A")
        self.assertFalse(write_guard.view(self.root))
        self.start("B")
        token = write_guard.acquire(self.root, "other", ["ddl:a"])
        with self.assertRaisesRegex(TaskGraphError, "conflict"):
            self.change("bind", "B", agent="b")
        write_guard.release(self.root, "other", token, stopped=True)
        self.change("bind", "B", agent="b")
        self.turn("继续A")
        self.change("resume", "A")
        self.turn("取消B")
        self.change("cancel", "B")
        self.assertEqual({"A": "queued", "B": "stopping"}, self.status())
        self.change("stop", "B")
        self.launch("A", "a2")
        self.assertEqual({"A": "writing", "B": "cancelled"}, self.status())
        with self.assertRaisesRegex(TaskGraphError, "late"):
            self.change("deliver", "B")

    def test_resume_retains_delivery_and_review_without_a_new_writer(self):
        self.ready("A")
        self.launch("A", "a")
        self.change("deliver", "A")
        for phase in ("awaiting_qa", "accepted"):
            self.turn("暂停A")
            self.change("pause", "A")
            self.turn("继续A")
            self.change("resume", "A")
            self.assertEqual(phase, self.status()["A"])
            if phase == "awaiting_qa":
                self.launch("A", "qa")
                self.pass_review("A")
        session_delivery.prepare.assert_called_once()
        self.assertFalse(write_guard.view(self.root))

    def test_request_decision_cannot_diverge_between_members(self):
        choice = [dict(id="cache", content="本地缓存")]
        self.turn("讨论模块A")
        a = self.propose("A", solution_decisions=choice)
        self.turn("批准模块A采用本地缓存")
        self.change("authorize", "A", decision=pm_decision(a))
        self.turn("讨论模块B")
        with self.assertRaisesRegex(TaskGraphError, "conflicting solution"):
            self.propose("B", request_id="A", solution_decisions=[dict(id="cache", content="云缓存")])
        b = self.propose("B", request_id="A", solution_decisions=choice)
        self.assertEqual(a["solution_gates"], b["solution_gates"])
        self.assertIn("cache", b["prior_decisions"])
        self.assertEqual(a["digest"], b["prior_decisions"]["cache"]["digest"])
        self.turn("模块B沿用本地缓存")
        self.change("authorize", "B", decision=pm_decision(b))

    def test_qa_dependency_waits_only_after_independent_writer(self):
        self.ready("A")
        self.ready("B", qa_dependencies=["A"])
        self.launch("B", "web")
        self.change("deliver", "B")
        self.assertFalse(write_guard.view(self.root))
        with self.assertRaisesRegex(TaskGraphError, "dependency"):
            self.start("B")
        self.launch("A", "api")
        self.change("deliver", "A")
        self.launch("A", "qa")
        self.pass_review("A")
        self.assertEqual("reviewer", self.start("B")["kind"])
        session_delivery.current.return_value = False
        with self.assertRaisesRegex(TaskGraphError, "dependency"):
            self.change("bind", "B", agent="qa2")

    def test_separate_qa_and_stale_dependency(self):
        self.ready("A")
        self.launch("A", "a")
        self.ready("B", dependencies=["A"])
        with self.assertRaisesRegex(TaskGraphError, "dependency"):
            self.start("B")
        self.change("deliver", "A")
        with self.assertRaises(TaskGraphError):
            self.change("close", "A", controlled_document_projection=NO_DOCS)
        self.assertEqual("reviewer", self.start("A")["kind"])
        with self.assertRaisesRegex(TaskGraphError, "fresh"):
            self.change("bind", "A", agent="a")
        self.change("bind", "A", agent="reviewer")
        self.pass_review("A")
        session_delivery.review.assert_called_once()
        self.change("close", "A", controlled_document_projection=NO_DOCS)
        session_delivery.close.assert_called_once()
        self.launch("B", "b")
        session_delivery.current.return_value = False
        self.assertEqual("closed", self.status()["A"])
        self.assertEqual("recheck_required", self.status(recheck=True)["A"])
        self.assertEqual("closed", self.status()["A"])
        with self.assertRaisesRegex(TaskGraphError, "dependency"):
            self.change("deliver", "B")
        self.assertEqual(1, len(write_guard.view(self.root)))
        self.change("stop", "B")
        self.assertEqual("failed", self.status()["B"])
        self.assertFalse(write_guard.view(self.root))

    def test_stale_release_cannot_land_an_isolated_change(self):
        self.ready("A")
        self.launch("A", "writer")
        with flow._plan(self.root, self.pm, write=False) as (state, _):
            binding = state["tasks"]["A"]["binding"]
        (Path(binding["workspace"]) / "src/A").write_text("new")
        self.observe.return_value = dict(write_pending=True)
        release = dict(marker="stale", evidence="host confirmed stop")
        with self.assertRaisesRegex(TaskGraphError, "current handoff"):
            self.change("deliver", "A", release=release)
        target = self.root / "src/A"
        self.assertFalse(target.exists())
        self.assertTrue(write_guard.view(self.root))
        release["marker"] = binding["marker"]
        self.assertEqual("awaiting_qa", self.change("deliver", "A", release=release)["status"])
        self.assertEqual("new", target.read_text())
        self.assertFalse(write_guard.view(self.root))

    def test_isolated_reviewer_can_stop_after_writer_releases_ddl(self):
        self.ready("A", locks=["ddl:orders"])
        self.launch("A", "writer")
        self.change("deliver", "A")
        self.launch("A", "reviewer")
        self.assertFalse(write_guard.view(self.root))
        self.assertEqual("failed", self.change("stop", "A")["status"])

    def test_reviewer_failure_requires_new_execution(self):
        self.ready("A")
        self.launch("A", "a")
        self.change("deliver", "A")
        self.launch("A", "qa")
        finding = "模块A未返回预期结果"
        self.observe.return_value = dict(report={"finding": finding}, finding=finding)
        rejected = self.change("review", "A", verdict="FAIL", report={"finding": finding})
        self.assertEqual("failed", rejected["status"])
        session_delivery.review.assert_not_called()
        self.change("retry", "A", rework_reason=finding)
        self.start("A")
        with self.assertRaisesRegex(TaskGraphError, "fresh"):
            self.change("bind", "A", agent="qa")
        self.change("bind", "A", agent="a2")
        self.assertEqual("writing", self.status()["A"])

    def test_recovery_after_guard_created_before_handoff(self):
        self.ready("A")
        self.launch("A", "a")
        self.ready("B")
        self.start("B")
        with patch.object(write_guard, "held", side_effect=OSError("interrupted")), self.assertRaises(OSError):
            self.change("bind", "B", agent="b")
        self.assertTrue(flow.view(self.root, self.pm)["interrupted"])
        self.assertEqual(2, len(write_guard.view(self.root)))
        self.change("bind", "B", agent="b")
        self.assertFalse(flow.view(self.root, self.pm)["interrupted"])
        self.assertEqual(2, len(write_guard.view(self.root)))
        self.assertEqual({"A": "writing", "B": "writing"}, self.status())

    def test_recover_verified_stop_before_release_preserves_other_writer(self):
        self.ready("A")
        self.launch("A", "a")
        self.ready("B")
        self.launch("B", "b")
        other = write_guard.conflicts(self.root, ["ddl:b"])
        with patch.object(write_guard, "release", side_effect=OSError("interrupted")), self.assertRaises(OSError):
            self.change("stop", "A")
        self.assertEqual({"A": "failed", "B": "writing"}, self.status())
        self.assertTrue(flow.view(self.root, self.pm)["interrupted"])
        self.assertEqual(2, len(write_guard.view(self.root)))
        self.observe.reset_mock()
        self.change("retry", "A")
        self.observe.assert_not_called()
        self.assertFalse(flow.view(self.root, self.pm)["interrupted"])
        self.assertFalse(write_guard.conflicts(self.root, ["ddl:a"]))
        self.assertEqual(other, write_guard.conflicts(self.root, ["ddl:b"]))
        self.assertEqual({"A": "queued", "B": "writing"}, self.status())

    def test_recover_after_release_never_unlocks_replacement_generation(self):
        self.ready("A")
        self.launch("A", "a")
        owner, = write_guard.conflicts(self.root, ["ddl:a"])
        release = write_guard.release

        def interrupt_after_release(*args, **kwargs):
            release(*args, **kwargs)
            raise OSError("interrupted after release")

        with patch.object(write_guard, "release", interrupt_after_release), self.assertRaises(OSError):
            self.change("stop", "A")
        self.assertFalse(write_guard.view(self.root))
        replacement = write_guard.acquire(self.root, owner, ["ddl:a"])
        guard_file = write_guard.storage_root() / "active.json"
        guard_bytes = guard_file.read_bytes()
        pending_plan = flow.location(self.root, self.pm) / "plan.json"
        pending_bytes = pending_plan.read_bytes()
        guard_file.write_bytes(b'{"guards": [], "checksum": "wrong"}')
        with self.assertRaisesRegex(TaskGraphError, "damaged write guards"):
            self.change("retry", "A")
        self.assertEqual(pending_bytes, pending_plan.read_bytes())
        guard_file.write_bytes(guard_bytes)
        guard_node = guard_file.stat()
        self.change("retry", "A")
        self.assertTrue(write_guard.held(self.root, owner, replacement))
        self.assertEqual(guard_bytes, guard_file.read_bytes())
        self.assertEqual(guard_node.st_ino, guard_file.stat().st_ino)
        self.assertEqual(guard_node.st_mtime_ns, guard_file.stat().st_mtime_ns)
        self.assertFalse(flow.view(self.root, self.pm)["interrupted"])
        self.assertNotIn("A", flow.view(self.root, self.pm)["ready"])
        self.ready("B")
        self.assertEqual(["B"], flow.view(self.root, self.pm)["ready"])
        release(self.root, owner, replacement, stopped=True)
        self.assertIn("A", flow.view(self.root, self.pm)["ready"])

    def test_replacing_cancelled_request_requires_fresh_scope_and_instance(self):
        self.ready("A")
        self.launch("A", "a")
        self.turn("取消A")
        self.change("cancel", "A")
        with self.assertRaises(TaskGraphError):
            self.propose("A", revision=2)
        self.change("stop", "A")
        self.turn("讨论模块A")
        with self.assertRaises(TaskGraphError):
            self.propose("A")
        proposal = self.propose("A", revision=2, paths=["src/a2"])
        self.assertEqual("ordinary", proposal["decision_kind"])
        with flow._plan(self.root, self.pm, write=False) as (state, _):
            previous = state["tasks"]["A"]["approval"]
            consumed = list(state["consumed"])
        with self.assertRaisesRegex(TaskGraphError, "explicit decision"):
            self.change("authorize", "A")
        old = previous["event"]["decision_context"]["decision"]
        with self.assertRaisesRegex(TaskGraphError, "new decision"):
            self.change("authorize", "A", decision=dict(old, scope=proposal["digest"]))
        stale = dict(source="turn-2", scope=proposal["digest"], kind=proposal["decision_kind"],
                     outcome="approve", quote="批准修改 src/a2")
        proposal = self.propose("A", revision=2, paths=["src/a3"])
        with self.assertRaisesRegex(TaskGraphError, "scope"):
            self.change("authorize", "A", decision=stale)
        decision = dict(source="turn-3", scope=proposal["digest"], kind=proposal["decision_kind"],
                        outcome="approve", quote="批准修改 src/a3")
        with self.assertRaises(TaskGraphError) as missing:
            self.change("authorize", "A", decision=dict(decision, source=""))
        self.assertEqual(Fault.AUTHORIZATION, missing.exception.code)
        with flow._plan(self.root, self.pm, write=False) as (state, _):
            self.assertEqual(consumed, state["consumed"])
            self.assertEqual(previous, state["tasks"]["A"]["approval"])
        self.change("authorize", "A", decision=decision)
        with flow._plan(self.root, self.pm, write=False) as (state, _):
            approval = state["tasks"]["A"]["approval"]
            self.assertEqual(decision, approval["event"]["decision_context"]["decision"])
            self.assertEqual(["src/a3"], approval["scope"]["paths"])
            self.assertNotEqual(previous["key"], approval["key"])
            self.assertEqual([*consumed, approval["key"]], state["consumed"])
            self.assertEqual(previous, state["history"][-1]["approval"])
        with self.assertRaises(TaskGraphError):
            self.change("authorize", "A")
        self.start("A")
        with self.assertRaisesRegex(TaskGraphError, "fresh"):
            self.change("bind", "A", agent="a")
        self.change("bind", "A", agent="a2")
        self.assertEqual(2, flow.view(self.root, self.pm)["tasks"][0]["revision"])

    def test_pm_authorizes_only_named_pending_proposal(self):
        self.turn("开发模块A和模块B")
        a = self.propose("A")
        b = self.propose("B")
        self.assertFalse(self.status())
        self.assertFalse(write_guard.view(self.root))
        with self.assertRaisesRegex(TaskGraphError, "pending proposal"):
            self.change("authorize", "C")
        self.change("authorize", "B", decision=pm_decision(b, "开发模块A和模块B"))
        self.assertEqual({"B": "queued"}, self.status())
        self.assertEqual(["A"], flow.view(self.root, self.pm)["proposals"])
        self.change("authorize", "A", decision=pm_decision(a, "开发模块A和模块B"))
        with flow._plan(self.root, self.pm, write=False) as (state, _):
            self.assertFalse(state["proposals"])
            for name, proposal in (("A", a), ("B", b)):
                approval = state["tasks"][name]["approval"]
                decision = approval["event"]["decision_context"]["decision"]
                self.assertEqual(proposal["digest"], decision["scope"])
                self.assertEqual("开发模块A和模块B", decision["quote"])
                self.assertTrue(decision["source"])

    def test_pm_projection_stays_protected_until_successful_close(self):
        from tests.harness.dispatch.test_document_projection import decision
        from tests.harness.dispatch.fixtures import ADAPTER

        self.enterContext(patch.object(session_delivery, "reviewed", return_value=True))
        (self.root / "project.yaml").write_text(ADAPTER)
        (self.root / "docs").mkdir()
        (self.root / "docs/PROJECT.md").write_text("before")
        projection = dict(controlled_document_projection=decision(index=True))
        self.ready("A", **projection)
        session_delivery.prepare.side_effect = lambda root, task: task.update(document_baseline={"docs/PROJECT.md": {}})
        self.launch("A", "a")
        self.change("deliver", "A")
        self.launch("A", "qa")
        self.pass_review("A")
        with self.assertRaises(TaskGraphError):
            self.change("close", "A", **projection)
        self.change("documents", "A", **projection)
        session_delivery.close.side_effect = TaskGraphError("pending documentation")
        with self.assertRaisesRegex(TaskGraphError, "pending documentation"):
            self.change("close", "A", **projection)
        self.assertEqual("documenting", self.status()["A"])
        self.assertFalse(write_guard.view(self.root))
        session_delivery.close.side_effect = None
        self.change("close", "A", **projection)
        self.assertFalse(write_guard.view(self.root))

    def test_parallel_writer_landing_rejects_sibling_scope_and_preserves_live_guard(self):
        from lib.harness.dispatch import session_workspace

        for name in ("A", "B"):
            self.ready(name)
            self.launch(name, name.lower())
        guards = write_guard.view(self.root)
        self.assertEqual(2, len(guards))
        self.assertEqual({("ddl:a",), ("ddl:b",)}, {tuple(row["locks"]) for row in guards})
        with flow._plan(self.root, self.pm, write=False) as (state, _):
            tasks = {name: state["tasks"][name] for name in ("A", "B")}
        workspaces = {name: Path(task["writer_workspace"]) for name, task in tasks.items()}
        self.assertNotEqual(workspaces["A"], workspaces["B"])
        outside = workspaces["A"] / "src/B"
        outside.write_text("outside A")
        with self.assertRaises(TaskGraphError):
            session_workspace.land(self.root, workspaces["A"], tasks["A"], tasks["A"]["isolation"])
        self.assertFalse((self.root / "src/B").exists())
        self.assertEqual(guards, write_guard.view(self.root))
        outside.unlink()
        for name, workspace in workspaces.items():
            (workspace / "src" / name).write_text(name)
        for name in ("B", "A"):
            task = tasks[name]
            session_workspace.land(self.root, workspaces[name], task, task["isolation"])
            self.change("deliver", name)
            self.assertEqual(name, (self.root / "src" / name).read_text())
            if name == "B":
                self.assertFalse((self.root / "src/A").exists())
                self.assertEqual("writing", self.status()["A"])
                self.assertEqual([guards[0]], write_guard.view(self.root))
        self.assertFalse(write_guard.view(self.root))
        self.assertEqual({"A": "awaiting_qa", "B": "awaiting_qa"}, self.status())

    def test_propose_rejects_writable_path_locked_by_readonly_inputs(self):
        self.turn("请实现模块A")
        for inputs in (["src/A"], ["src"]):
            with self.subTest(inputs=inputs), self.assertRaisesRegex(TaskGraphError, "read-only task.inputs"):
                self.propose("A", inputs=inputs)
        # A read-only input strictly inside a writable parent directory remains permitted.
        proposal = self.propose("A", paths=["src"], inputs=["src/existing.py"])
        self.assertEqual("ordinary", proposal["decision_kind"])


class LargeSessionPlanTest(unittest.TestCase):
    """容量回归走真实交付与独立审核入口，原生事件仍由现有临时工程夹具提供。"""

    def test_delivery_crosses_legacy_limit_and_remains_reviewable(self):
        from copy import deepcopy
        from lib.harness.dispatch import private_storage, session_auto_evidence
        from lib.harness.task_graph import records
        from plugins import runtime_store
        from tests.harness.dispatch.test_shared_workspace import SharedWorkspaceTest

        harness = SharedWorkspaceTest()
        self.addCleanup(harness.doCleanups)
        harness.setUp()
        root, pm = harness.root, harness.fixture.pm
        bulk = root / "bulk"
        bulk.mkdir()
        harness.contract_writer(paths=["board", "bulk"])
        harness.board.write_text("board")
        harness.runs()
        self.assertEqual("awaiting_qa", harness.cli("deliver", auto_evidence=True)["status"])
        self.assertFalse(harness.guard())
        launch = harness.reserve(contract=True)
        harness.spawn(launch, launch["task_name"])
        harness.bind()
        harness.runs(reviewer=True)
        self.assertEqual("accepted", harness.cli("review", verdict="PASS", auto_evidence=True)["status"])
        harness.cli("close", controlled_document_projection=NO_DOCS)
        harness.board.write_text("second revision")
        user_turn(harness.fixture.home, root, pm, "按原范围继续第二版看板")
        proposal = harness.cli("propose", task=dict(harness.fixture.spec, revision=2))
        harness.cli("authorize", decision=pm_decision(proposal))
        launch = harness.reserve(contract=True)
        harness.spawn(launch, launch["task_name"])
        harness.bind()
        path = flow.location(root, pm) / "plan.json"
        legacy_limit = private_storage.MAX_INDEX_BYTES

        # 用真实归档任务扩展历史夹具至旧上限附近，保留当前 Writer 的全部原生绑定。
        with flow._plan(root, pm, write=True) as (state, save):
            archive = deepcopy(state["history"][0])
            encode = lambda value: json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
            count = (legacy_limit - len(encode(state)) - 8192) // (len(encode(archive)) + 2)
            state["history"].extend(deepcopy(archive) for _ in range(count))
            self.assertLess(len(encode(state)), legacy_limit)
            self.assertGreater(len(encode(state)), legacy_limit - 100_000)
            history = deepcopy(state["history"])
            legacy = encode(state)
        # 仅隔离夹具模拟尚未迁移的旧在途计划。读操作不改变原件或绑定。
        path.with_name(path.name + ".committed").unlink()
        private_storage.store_bytes(path, legacy)
        self.assertLess(path.stat().st_size, legacy_limit)
        with flow._plan(root, pm, write=False, require_existing=True) as (loaded, _):
            self.assertEqual(history, loaded["history"])
        self.assertEqual(legacy, path.read_bytes())
        harness.fixture.content = "finished revision"
        harness.board.write_text(harness.fixture.content)
        for index in range(420):
            (bulk / (f"{index:04d}-" + "source-" * 27)).write_text("source")
        harness.runs()
        before = path.read_bytes()
        original_guard = harness.guard()
        # 在完成全部依赖后注入提交指针发布失败。同一个原生回执可安全重试。
        store = private_storage.store_bytes
        def interrupt(target, data):
            if target == path:
                raise OSError("injected commit interruption")
            store(target, data)
        with patch.object(private_storage, "store_bytes", side_effect=interrupt):
            with self.assertRaisesRegex(OSError, "injected commit interruption"):
                harness.cli("deliver", auto_evidence=True)
        self.assertEqual(before, path.read_bytes())
        self.assertEqual(original_guard, harness.guard())
        self.assertEqual("awaiting_qa", harness.cli("deliver", auto_evidence=True)["status"])
        self.assertLess(path.stat().st_size, 4096)
        self.assertFalse(harness.guard())
        self.assertEqual([], harness.recover()["retained"])
        self.assertEqual("awaiting_qa", harness.cli("view")["tasks"][0]["status"])
        with self.assertRaisesRegex(RuntimeError, "存在在途派发"):
            runtime_store._check_workflows(path.parent.parent.parent)
        with flow._plan(root, pm, write=False, require_existing=True) as (state, _):
            self.assertEqual(history, state["history"])
            self.assertIn(harness.agent, state["agents"])
            self.assertEqual(harness.agent, state["tasks"]["A"]["writer"])
            self.assertEqual(421, len(state["tasks"]["A"]["delivery"]["changed"]))
            delivered = state["tasks"]["A"]["delivery"]

        launch = harness.reserve(contract=True)
        harness.spawn(launch, launch["task_name"])
        bound = harness.bind(compact=True)
        reference = bound["instructions"]["review_handoff"]
        self.assertNotIn("review_runs", bound["instructions"])
        folder = Path(reference["path"]).parent
        required = private_storage.review_handoff_files(folder, harness.marker, reference, required_only=True)
        all_pages = private_storage.review_handoff_files(folder, harness.marker, reference)
        manifest = json.loads(Path(reference["path"]).read_text())
        run_section, = [section for section in manifest["sections"] if section["field"] == "review_runs"]
        review_run, = json.loads(b"".join(Path(page["path"]).read_bytes().replace(b"\n", b"")
                                        for page in run_section["pages"]))
        self.assertEqual(delivered["runs"][0]["path"], review_run["path"])
        self.assertEqual(delivered["runs"][0]["sha256"], review_run["sha256"])
        self.assertEqual(review_run["sha256"], records.digest(Path(review_run["path"]).read_bytes()))
        self.assertTrue(set(required) < set(all_pages))
        oversized_body = b"x" * (legacy_limit + 1)
        oversized_evidence = Path(review_run["path"]).with_name("1-" + records.digest(oversized_body) + ".jsonl")
        private_storage.store_bytes(oversized_evidence, oversized_body)
        with self.assertRaisesRegex(ValueError, "exceeds safe read size"):
            session_auto_evidence.read(root, oversized_evidence)
        oversized_evidence.unlink()
        # 原始大包不靠庞大内联字段，独立核验读取必读页和真实 Writer 回执。
        original_page = next(name for name in all_pages if name not in required and name != reference["path"])
        original_body = Path(original_page).read_bytes()
        harness.runs(reviewer=True, extra_reads=[*required, review_run["path"]])
        Path(original_page).write_bytes(original_body + b"changed")
        with self.assertRaisesRegex(TaskGraphError, "changed review handoff page"):
            harness.cli("review", verdict="PASS", auto_evidence=True)
        Path(original_page).write_bytes(original_body)
        self.assertEqual("accepted", harness.cli("review", verdict="PASS", auto_evidence=True)["status"])
        harness.cli("close", controlled_document_projection=NO_DOCS)
        runtime_store._check_workflows(path.parent.parent.parent)
        self.assertFalse(harness.guard())
        harness.board.write_text("later drift")
        self.assertEqual("closed", harness.cli("view")["tasks"][0]["status"])
        closed = path.read_bytes()
        self.assertEqual("recheck_required", flow.view(root, pm, recheck=True)["tasks"][0]["status"])
        self.assertEqual(closed, path.read_bytes())
        self.assertEqual("closed", harness.cli("close", controlled_document_projection=NO_DOCS)["status"])
        with self.assertRaisesRegex(TaskGraphError, "closed document decision differs"):
            harness.cli("close", controlled_document_projection=dict(NO_DOCS, reason="new reason"))
        user_turn(harness.fixture.home, root, pm, "按原范围继续第三版看板")
        proposal = harness.cli("propose", task=dict(harness.fixture.spec, revision=3))
        harness.cli("authorize", decision=pm_decision(proposal))
        with flow._plan(root, pm, write=False, require_existing=True) as (state, _):
            self.assertEqual("queued", state["tasks"]["A"]["status"])
            self.assertEqual(history, state["history"][:-1])
            self.assertEqual("closed", state["history"][-1]["status"])
            self.assertEqual(delivered, state["history"][-1]["delivery"])
        # 另一 PM 只能凭已归档的原 Writer 停止证据恢复冲突资源，不能改原计划。
        launch = harness.reserve(contract=True)
        harness.spawn(launch, launch["task_name"])
        harness.bind()
        owner, = harness.guard()
        blocked_pm = harness.blocked_pm()
        original = path.read_bytes()
        self.assertLess(len(original), 4096)
        self.assertIn("live rollout", harness.recover(blocked_pm)["retained"][0]["reason"])
        harness.fixture.parent.unlink()
        harness.turn("STOPPED " + harness.marker)
        self.assertEqual([owner["owner"]], harness.recover(blocked_pm)["recovered"])
        self.assertEqual(original, path.read_bytes())
        self.assertFalse(harness.guard())
