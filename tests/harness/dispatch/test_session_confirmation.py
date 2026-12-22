"""Business exceptions and visual decisions must come from a fresh native user turn."""
from copy import deepcopy
import unittest
from unittest.mock import patch

from lib.harness.dispatch import session_flow as flow, session_inception as inception, write_guard
from lib.harness.qa import session_delivery as delivery
from lib.harness.task_graph.model import TaskGraphError
from tests.harness.dispatch import test_session_inception as fixture
from tests.harness.dispatch.test_session_flow import NO_DOCS
from tests.harness.qa import test_session_delivery as delivery_fixture
from tests.prototype.test_prototype_workspace import write_valid_project, bind_requirement_documents


class ConfirmationTest(unittest.TestCase):
    session = fixture.SessionInceptionTest.session
    turn = fixture.SessionInceptionTest.turn

    def setUp(self):
        fixture.SessionInceptionTest.setUp(self)
        self.enterContext(patch.object(flow, "user_storage_root", return_value=self.home / "private"))
        self.enterContext(patch.object(write_guard, "storage_root", return_value=self.home / "guards"))
        self.question = dict(name="cache", reason="用户要求单独确认缓存", decision_scope="缓存位置",
                             options=["本地", "云端"], evidence=["设备存在剩余空间"], resume_condition="采用本地缓存")
        self.task.update(role="xy-backend", commands=["check"], controlled_document_projection=NO_DOCS)

    def test_native_confirmation_required_even_for_direct_or_solution_reply(self):
        for host in ("codex", "claude"):
            for text in ("确认立项", "按刚才这个方案开工", "确认立项，确认 cache，采用本地缓存"):
                self.session(host)
                self.turn("请实现星河看板")
                task = dict(self.task, additional_business_confirmation=self.question)
                proposal = flow.change(self.root, self.pm, "propose", {"task": task})
                self.assertEqual("needs_inception", proposal["authorization"])
                with self.assertRaises(TaskGraphError):
                    flow.change(self.root, self.pm, "authorize", {"id": "task-a"})
                self.turn(text)
                if text == proposal["inception_reply"]:
                    result = flow.change(self.root, self.pm, "authorize", {"id": "task-a"})
                    self.assertEqual("queued", result["status"])
                else:
                    with self.assertRaises(TaskGraphError):
                        flow.change(self.root, self.pm, "authorize", {"id": "task-a"})

    def test_confirmations_do_not_cross_scopes(self):
        self.turn("请实现星河看板")
        for bad in (None, {}, dict(self.question, evidence=[]), dict(self.question, approved=True),
                    dict(self.question, resume_condition="待定")):
            with self.assertRaises(TaskGraphError):
                inception.propose(self.root, self.pm, dict(self.task, additional_business_confirmation=bad))
        task = dict(self.task, additional_business_confirmation=self.question, append=True, ui="direct")
        plan = inception.propose(self.root, self.pm, task)
        self.assertEqual("确认追加，直接开发，确认 cache，采用本地缓存", plan["inception_reply"])
        self.turn(plan["inception_reply"])
        approval = inception.authorize(self.root, self.pm, task, plan)
        changed = deepcopy(task)
        changed["additional_business_confirmation"]["evidence"].append("待核对")
        with self.assertRaises(TaskGraphError):
            inception.verify(self.root, self.pm, changed, approval)

    def test_production_approval_covers_prototype_dependencies(self):
        self.root = write_valid_project(self.home)
        bind_requirement_documents(self.root)
        path = "docs/standards/prototype/settings.html"
        task = dict(self.task, ui="accepted_prototype", prototype=path)
        self.turn("请实施看板")
        proposal = inception.propose(self.root, self.pm, task)
        self.turn(proposal["inception_reply"])
        approval = inception.authorize(self.root, self.pm, task, proposal)
        css = (self.root / path).with_name("prototype.css")
        css.write_text(css.read_text() + "/* changed */")
        with self.assertRaises(TaskGraphError):
            inception.verify(self.root, self.pm, task, approval)

    def test_visual_closeout_never_waits_for_dependent_production_batches(self):
        from lib.harness.dispatch import session_integration
        for ui in ("prototype_first", "prototype_only"):
            design = dict(id="pages", request_id="order", ui=ui, status="accepted")
            tasks = {name: dict(id=name, request_id="order", status="queued", dependencies=["pages"])
                     for name in ("backend", "client")}
            tasks["pages"] = design
            session_integration.require_current(self.root, self.pm, tasks, design)
            with self.assertRaises(TaskGraphError):
                session_integration.require_current(self.root, self.pm, tasks, tasks["client"])

    def test_invalid_prototype_directory_rejected_before_reserving_writer(self):
        self.root = write_valid_project(self.home)
        bind_requirement_documents(self.root)
        self.turn("请制作星河看板，仅制作原型")
        task = dict(self.task, ui="prototype_only", role="xy-uiux", paths=["board.html"])
        with self.assertRaisesRegex(TaskGraphError, "prototype outside"):
            flow.change(self.root, self.pm, "propose", {"task": task})
        self.assertFalse(write_guard.view(self.root))
        task["paths"] = ["docs/standards/prototype/new.html"]
        proposal = flow.change(self.root, self.pm, "propose", {"task": task})
        self.assertEqual(proposal["authorization"], "direct")
        flow.change(self.root, self.pm, "authorize", {"id": task["id"]})
        adapter = self.root / "project.yaml"
        adapter.write_text(adapter.read_text().replace("docs/standards/", "docs/alternate/"))
        with self.assertRaisesRegex(TaskGraphError, "prototype outside"):
            flow.change(self.root, self.pm, "start", {
                "id": task["id"], "capacity": {"host_available_subagents": 1},
            })
        self.assertFalse(write_guard.view(self.root))

    def test_visual_confirmation_is_current_and_cannot_stand_for_qa(self):
        self.root = write_valid_project(self.home)
        bind_requirement_documents(self.root)
        path = "docs/standards/prototype/settings.html"
        self.source = self.root / path
        task = dict(self.task, ui="prototype_only", role="xy-uiux", paths=[path], commands=["cat orders"])
        self.turn("请制作星河看板，仅制作原型")
        proposal = inception.propose(self.root, self.pm, task)
        approval = inception.authorize(self.root, self.pm, task, proposal)
        task.update(status="awaiting_visual", generation=1, writer="author", approval=approval)
        delivery.prepare(self.root, task)
        task["prototype_evidence"] = delivery.prototype_evidence(self.root, task)
        delivery.deliver(self.root, task, delivery_fixture.SessionDocumentTest.runs(self, "author"))
        with flow._plan(self.root, self.pm, write=True) as (state, save):
            state["tasks"][task["id"]] = task
            save()

        def visual(phase):
            return flow.change(self.root, self.pm, "visual", dict(id=task["id"], phase=phase))

        preview = visual("preview")
        self.turn("确认立项")
        with self.assertRaises(TaskGraphError):
            visual("confirm")
        self.turn(preview["reply"])
        with self.assertRaises(TaskGraphError):
            visual("confirm")
        self.turn(visual("preview")["reply"])
        self.assertIn("visual_approval", visual("confirm"))
        with self.assertRaises(TaskGraphError):
            visual("confirm")
        for action, verb in (("pause", "暂停"), ("resume", "继续")):
            self.turn(verb + task["id"])
            flow.change(self.root, self.pm, action, dict(id=task["id"]))
        self.assertEqual("accepted", flow.view(self.root, self.pm)["tasks"][0]["status"])
        flow.change(self.root, self.pm, "close", dict(id=task["id"], controlled_document_projection=NO_DOCS))
        self.assertEqual("closed", flow.view(self.root, self.pm)["tasks"][0]["status"])
        css = self.source.with_name("prototype.css")
        css.write_text(css.read_text() + "/* changed */")
        self.assertEqual("recheck_required", flow.view(self.root, self.pm)["tasks"][0]["status"])
