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
from tests.harness.dispatch.session_fixtures import user_turn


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
        self.enterContext(patch.object(flow.private_storage, "legacy_project_dir", side_effect=AssertionError))
        audit = dict(skills_used=["xy-qa-review"], covered_audit_surfaces=["standards-conformance"],
                     unavailable_required_skills=[], uncovered_audit_surfaces=[])
        self.observe = self.enterContext(patch.object(flow.session_native, "observe", autospec=True,
            return_value=dict(skills_read=["xy-qa-review"], skill_evidence=audit)))
        for method in ("prepare", "validate_runs", "deliver", "review", "close", "current", "delivery_current"):
            self.enterContext(patch.object(session_delivery, method, autospec=True, return_value=True))

        session_delivery.review.side_effect = lambda root, task, data: task.update(review={"sha256": "a" * 64})

    def test_stop_turn_retains_bound_workspace_and_checks_history(self):
        from contextlib import nullcontext
        binding = dict(codex_resume=True, agent="worker", thread="thread", kind="writer",
                       workspace=str(self.home / "original"), marker="xy-marker")
        from lib.harness.dispatch import session_workspace
        folder = Path(binding["workspace"])
        folder.mkdir()
        state = dict(tasks={"A": dict(status="stopping", binding=binding,
                                     isolation=dict(workspace=session_workspace._id(folder)))})
        with patch.object(flow, "_plan", return_value=nullcontext((state, None))), \
                patch.object(flow.session_native, "_codex", return_value=(["READY xy-marker"], [], [])) as history:
            turn = flow.parallel_turn(self.root, self.pm, ["stop", "A"])
            history.assert_called_once_with(self.root, self.pm.partition(":")[2],
                                            "worker", "thread", binding, stopping=True)
            self.assertEqual(turn["cwd"], binding["workspace"])
            self.assertEqual(turn["runtimeWorkspaceRoots"], [binding["workspace"]])
            self.assertEqual(turn["sandboxPolicy"]["type"], "workspaceWrite")
            self.assertIn("STOPPED xy-marker", turn["input"][0]["text"])
            self.assertIn("Never wait before sending", turn["input"][0]["text"])
            binding["kind"] = "reviewer"
            state["tasks"]["A"]["status"] = "reviewing"
            qa = flow.parallel_turn(self.root, self.pm, ["stop", "A"])
            self.assertEqual(qa["cwd"], binding["workspace"])
            self.assertEqual(qa["runtimeWorkspaceRoots"], [binding["workspace"]])
            self.assertEqual(qa["sandboxPolicy"], dict(type="readOnly", networkAccess=False))
            with self.assertRaises(TaskGraphError):
                flow.parallel_turn(self.root, self.pm, ["stop", "A", "B"])
        with patch.object(flow, "_plan", return_value=nullcontext((state, None))), \
                patch.object(flow.session_native, "_codex", side_effect=TaskGraphError("cwd drift")):
            with self.assertRaises(TaskGraphError):
                flow.parallel_turn(self.root, self.pm, ["stop", "A"])

        with patch.object(flow, "_plan", return_value=nullcontext((state, None))), \
                patch.object(flow.session_native, "_codex", return_value=(["STOPPED xy-marker"], [], [])):
            with self.assertRaisesRegex(TaskGraphError, "existing stop"):
                flow.parallel_turn(self.root, self.pm, ["stop", "A"])
            with self.assertRaises(TaskGraphError):
                flow.parallel_turn(self.root, self.pm, ["stop", "A"], native_events=True)
            folder.rename(self.home / "original-retained")
            folder.mkdir()
            with self.assertRaisesRegex(TaskGraphError, "identity changed"):
                flow.parallel_turn(self.root, self.pm, ["stop", "A"])

    def test_unavailable_feedback_does_not_expand_or_block_required_permissions(self):
        with patch.object(flow.session_feedback, "destination", side_effect=ValueError):
            plan = flow.permissions(self.root, self.pm, prepare=True)
        self.assertIsNone(plan["optional_feedback_directory"])
        self.assertEqual([plan["session"], plan["shared_guard"]], plan["writable_roots"])

    def turn(self, text):
        user_turn(self.home, self.root, self.pm, text)

    def change(self, action, name, **data):
        return flow.change(self.root, self.pm, action, {"id": name, **data})

    def propose(self, name, **options):
        task = dict(id=name, role="xy-backend", revision=1, goal="模块" + name, paths=["src/" + name], commands=["check"],
                    solution="添加模块", acceptance="检查模块", controlled_document_projection=NO_DOCS)
        return flow.change(self.root, self.pm, "propose", {"task": {**task, **options}})

    def ready(self, name, **options):
        self.turn("开发模块" + name)
        self.propose(name, **options)
        self.change("authorize", name)

    def start(self, name, total=3):
        return self.change("start", name, isolated_workspace=True, native_fields=["agent_type", "fork_turns"], capacity=dict(configured_subagents=total, host_available_subagents=2))

    def launch(self, name, agent):
        self.start(name)
        self.change("bind", name, agent=agent)

    def status(self):
        return {task["id"]: task["status"] for task in flow.view(self.root, self.pm)["tasks"]}

    def test_codex_review_packet_is_private_bound_and_never_replaces_evidence(self):
        self.ready("A")
        self.launch("A", "writer")
        self.change("deliver", "A")
        with flow._plan(self.root, self.pm, write=True) as (state, save):
            state["tasks"]["A"].update(
                git_bases={}, source_baseline={"files": {"src/A": None}},
                delivery={"runs": [{"path": "writer.jsonl", "sha256": "a"*64}]})
            save()
        launch = self.change("start", "A", isolated_workspace=True, codex_resume=True,
                             native_fields=["agent_type", "fork_turns", "task_name"],
                             capacity=dict(host_available_subagents=1))
        reply = self.change("bind", "A", agent="qa", thread=str(uuid4()), _compact_codex_bind=True)
        file = Path(reply["instructions"]["review_packet"])
        self.assertEqual(file.parent, Path(launch["workspace"]).parent)
        self.assertEqual(0, file.stat().st_mode & 0o077)
        original = file.read_bytes()
        packet = json.loads(original)
        self.assertEqual(packet["marker"], launch["marker"])
        self.assertEqual(packet["approval"]["scope"], reply["scope"])
        self.assertEqual(packet["native_transcript_paths"], [str(self.root/"writer.jsonl")])
        self.assertNotIn("history", packet)
        file.write_bytes(original + b" ")
        with self.assertRaisesRegex(TaskGraphError, "review packet changed"):
            self.change("review", "A", verdict="PASS")
        self.assertEqual("reviewing", self.status()["A"])
        file.write_bytes(original)
        self.change("review", "A", verdict="PASS")
        session_delivery.validate_runs.assert_called()
        session_delivery.review.assert_called_once()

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
        self.assertEqual(["standards-conformance", "ui"], proposal["scope"]["audit_surfaces"])
        self.change("authorize", "A")
        with flow._plan(self.root, self.pm, write=True) as (state, save):
            state["tasks"]["A"]["required_skills"] = []
            save()
        with self.assertRaises(TaskGraphError):
            self.start("A")

    def test_design_standards_writer_uses_only_selected_leaves_without_prototype(self):
        from tests.harness.task_graph.test_task_graph_init import ADAPTER
        (self.root / "project.yaml").write_text(ADAPTER)
        self.turn("开发模块A")
        for path in ("docs/standards", "docs/standards/prototype/a.html", "src/A"):
            with self.assertRaises(TaskGraphError):
                self.propose("A", role="xy-uiux", paths=[path], design_mode="standards_only")
        self.propose("A", role="xy-uiux", paths=["docs/standards/DESIGN_APP.md"], design_mode="standards_only")
        self.change("authorize", "A")
        self.assertEqual(["xy-ui-design"], self.start("A")["profile"]["skills"])

    def test_adding_unapproved_skill_after_inception_is_rejected(self):
        self.ready("A")
        with flow._plan(self.root, self.pm, write=True) as (state, save):
            state["tasks"]["A"]["required_skills"] = ["xy-mobile-ui"]
            save()
        with self.assertRaises(TaskGraphError):
            self.start("A")

    def test_skill_coverage_does_not_accept_unsupported_pass(self):
        profile = dict(skill_groups=dict(default=["xy-qa-review"], required=["xy-mobile-ui"]),
                       audit_surfaces=["standards-conformance"])
        runtime = self.observe.return_value
        with self.assertRaises(TaskGraphError):
            flow._audit_skills(profile, runtime)
        runtime["skills_read"].append("xy-mobile-ui")
        runtime["skill_evidence"]["skills_used"].append("xy-mobile-ui")
        flow._audit_skills(profile, runtime)
        for key in ("uncovered_audit_surfaces", "unavailable_required_skills"):
            with self.assertRaises(TaskGraphError):
                flow._audit_skills(profile, dict(runtime, skill_evidence={
                    **runtime["skill_evidence"], key: ["missing"]}))

    def test_role_inference_is_frozen_before_authorization(self):
        self.turn("开发模块A")
        task = dict(id="A", revision=1, goal="模块A", paths=["src/A"], commands=["check"],
                    solution="添加模块", acceptance="检查模块", controlled_document_projection=NO_DOCS)
        with patch.object(flow.session_roles, "_engineering", return_value="xy-web"):
            proposal = flow.change(self.root, self.pm, "propose", {"task": task})
        self.assertEqual("xy-web", proposal["scope"]["role"])
        self.change("authorize", "A")
        with patch.object(flow.session_roles, "_engineering", side_effect=AssertionError):
            start = self.start("A")
        self.assertEqual("xy-web", start["profile"]["role"])
        with patch.object(flow.session_roles, "resolve", return_value={}):
            with self.assertRaisesRegex(TaskGraphError, "configuration changed"):
                self.change("bind", "A", agent="changed")
        self.assertFalse(write_guard.view(self.root))

    def test_discuss_add_parallel_then_promote_with_free_capacity(self):
        self.ready("A")
        self.launch("A", "a")
        self.turn("讨论模块B")
        self.propose("B", append=True)
        with self.assertRaises(TaskGraphError):
            self.change("authorize", "B")
        self.assertEqual({"A": "writing"}, self.status())
        self.assertEqual(1, len(write_guard.view(self.root)))
        self.turn("按这个方案追加")
        self.change("authorize", "B")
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

    def test_only_unbound_launches_reserve_reported_free_slots(self):
        self.ready("A")
        self.start("A")
        self.ready("B")
        options = dict(isolated_workspace=True, native_fields=["fork_turns"],
                       capacity=dict(host_available_subagents=1))
        with self.assertRaisesRegex(TaskGraphError, "slot"):
            self.change("start", "B", **options)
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

    def test_conflict_and_resume_wait_for_stop(self):
        self.ready("A")
        self.launch("A", "a")
        self.ready("B", paths=["src/A"])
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
        token = write_guard.acquire(self.root, "other", ["src/A"])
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
                self.change("review", "A", verdict="PASS")
        session_delivery.prepare.assert_called_once()
        self.assertFalse(write_guard.view(self.root))

    def test_request_decision_cannot_diverge_between_members(self):
        choice = [dict(id="cache", content="本地缓存")]
        self.turn("讨论模块A")
        a = self.propose("A", solution_decisions=choice)
        self.turn(a["inception_reply"])
        self.change("authorize", "A")
        self.turn("讨论模块B")
        with self.assertRaisesRegex(TaskGraphError, "conflicting solution"):
            self.propose("B", request_id="A", solution_decisions=[dict(id="cache", content="云缓存")])
        b = self.propose("B", request_id="A", solution_decisions=choice)
        self.assertEqual(a["solution_gates"], b["solution_gates"])
        self.assertIn("cache", b["prior_decisions"])
        self.assertNotIn("同意上述方案", b["inception_reply"])
        self.turn(b["inception_reply"])
        self.change("authorize", "B")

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
        self.change("review", "A", verdict="PASS")
        session_delivery.review.assert_called_once()
        self.change("close", "A", controlled_document_projection=NO_DOCS)
        session_delivery.close.assert_called_once()
        self.launch("B", "b")
        session_delivery.current.return_value = False
        self.assertEqual("recheck_required", self.status()["A"])
        with self.assertRaisesRegex(TaskGraphError, "dependency"):
            self.change("deliver", "B")
        self.assertEqual(1, len(write_guard.view(self.root)))
        self.change("stop", "B")
        self.assertEqual("failed", self.status()["B"])
        self.assertFalse(write_guard.view(self.root))

    def test_reviewer_failure_requires_new_execution(self):
        self.ready("A")
        self.launch("A", "a")
        self.change("deliver", "A")
        self.launch("A", "qa")
        self.change("review", "A", verdict="FAIL")
        session_delivery.review.assert_not_called()
        self.change("retry", "A")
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
        with patch.object(write_guard, "check", side_effect=OSError("interrupted")), self.assertRaises(OSError):
            self.change("bind", "B", agent="b")
        self.assertTrue(flow.view(self.root, self.pm)["interrupted"])
        self.assertEqual(2, len(write_guard.view(self.root)))
        self.change("bind", "B", agent="b")
        self.assertFalse(flow.view(self.root, self.pm)["interrupted"])
        self.assertEqual(2, len(write_guard.view(self.root)))
        self.assertEqual({"A": "writing", "B": "writing"}, self.status())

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
        self.propose("A", revision=2, paths=["src/a2"])
        self.turn("按刚才这个方案开工")
        self.change("authorize", "A")
        self.start("A")
        with self.assertRaisesRegex(TaskGraphError, "fresh"):
            self.change("bind", "A", agent="a")
        self.change("bind", "A", agent="a2")
        self.assertEqual(2, flow.view(self.root, self.pm)["tasks"][0]["revision"])

    def test_competing_proposals_invalidate_ambiguous_confirmation(self):
        self.turn("讨论模块A和模块B")
        self.propose("A")
        with self.assertRaises(TaskGraphError):
            self.propose("B")
        self.turn("按这个方案开发")
        with self.assertRaises(TaskGraphError):
            self.change("authorize", "A")
        self.assertFalse(self.status())
        self.assertFalse(write_guard.view(self.root))
        self.ready("B")
        self.assertEqual({"B": "queued"}, self.status())

    def test_pm_projection_stays_protected_until_successful_close(self):
        from tests.harness.dispatch.test_document_projection import decision
        from tests.harness.task_graph.test_task_graph_init import ADAPTER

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
        self.change("review", "A", verdict="PASS")
        with self.assertRaises(TaskGraphError):
            self.change("close", "A", **projection)
        self.change("documents", "A", **projection)
        session_delivery.close.side_effect = TaskGraphError("pending documentation")
        with self.assertRaisesRegex(TaskGraphError, "pending documentation"):
            self.change("close", "A", **projection)
        self.assertEqual("documenting", self.status()["A"])
        with self.assertRaisesRegex(TaskGraphError, "conflict"):
            write_guard.acquire(self.root, "other-session", ["docs/PROJECT.md"])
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
        self.assertEqual({("src/A",), ("src/B",)}, {tuple(row["paths"]) for row in guards})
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
