"""双端用户事件在未登记且无原实例凭据的项目上立项。"""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.harness.dispatch import host_events, session_inception as inception
from lib.harness.task_graph.model import TaskGraphError
from tests.harness.dispatch.session_fixtures import user_turn


class SessionInceptionTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = self.home / "project"
        self.root.mkdir()
        self.enterContext(patch.object(host_events.native, "_codex_sessions", return_value=self.home / ".codex/sessions"))
        self.enterContext(patch.object(host_events, "_claude_projects", return_value=self.home / ".claude/projects"))
        self.host = self.enterContext(patch("lib.hosts.factory.packaged_host", return_value="codex"))
        self.enterContext(patch("lib.harness.dispatch.private_storage.legacy_project_dir", side_effect=AssertionError))
        self.task = dict(id="task-a", goal="星河看板", revision=1, paths=["src/a"], solution="新增看板",
                         acceptance="列出当日数据")
        self.session("codex")

    def session(self, host):
        owner = str(uuid4())
        self.pm = host + ":" + owner
        self.host.return_value = host
        variable = "CODEX_THREAD_ID" if host == "codex" else "CLAUDE_CODE_SESSION_ID"
        self.enterContext(patch.dict(os.environ, {variable: owner}))

    def turn(self, text):
        user_turn(self.home, self.root, self.pm, text)

    def test_natural_direct_and_addition(self):
        for host in ("codex", "claude"):
            self.session(host)
            for append, text in ((False, "请实现星河看板"), (True, "请追加星河看板")):
                task = dict(self.task, append=append)
                self.turn(text)
                plan = inception.propose(self.root, self.pm, task)
                self.assertEqual("direct", plan["authorization"])
                approval = inception.authorize(self.root, self.pm, task, plan)
                self.assertEqual(plan["anchor"], approval["key"])
                self.turn("再讨论其他事项")
                inception.verify(self.root, self.pm, task, approval)
                for field, value in (("paths", ["doc/"]), ("goal", "变更"), ("revision", 2),
                                     ("locks", ["db"]), ("dependencies", ["a"]), ("documents", ["doc/a"])):
                    with self.assertRaises(TaskGraphError):
                        inception.verify(self.root, self.pm, dict(task, **{field: value}), approval)

    def test_confirmation_only_after_exact_proposal(self):
        for host in ("claude", "codex"):
            self.session(host)
            for text in ("同事说请实现星河看板", "先不要开发星河看板", "写计划", "讨论星河看板", "等我批准"):
                self.turn(text)
                plan = inception.propose(self.root, self.pm, self.task)
                self.assertEqual("needs_inception", plan["authorization"])
                with self.assertRaises(TaskGraphError):
                    inception.authorize(self.root, self.pm, self.task, plan)
            self.turn("按刚才这个方案开工")
            with self.assertRaises(TaskGraphError):
                inception.authorize(self.root, self.pm, dict(self.task, paths=["src/b"]), plan)
            inception.authorize(self.root, self.pm, self.task, plan)
            self.turn("按刚才这个方案开工")
            with self.assertRaises(TaskGraphError):
                inception.authorize(self.root, self.pm, self.task, plan)

    def test_external_skill_sources_require_specific_proposal_and_cannot_be_swapped(self):
        task = dict(self.task, skill_sources={"custom": {"path": "/custom/SKILL.md", "sha256": "a"*64}})
        self.turn("请实现星河看板")
        plan = inception.propose(self.root, self.pm, task)
        self.assertEqual("needs_inception", plan["authorization"])
        with self.assertRaises(TaskGraphError):
            inception.authorize(self.root, self.pm, task, plan)
        self.turn("按刚才这个方案开工")
        with self.assertRaises(TaskGraphError):
            inception.authorize(self.root, self.pm, dict(task, skill_sources={}), plan)
        inception.authorize(self.root, self.pm, task, plan)

    def test_route_or_intake_alone_cannot_confirm_material_decision(self):
        for host in ("codex", "claude"):
            for ui, partial in (("direct", "直接开发"), ("none", "确认添加任务")):
                self.session(host)
                self.turn("请实现星河看板")
                spec = dict(self.task, ui=ui, solution_decisions=[dict(id="cache", content="离线可读")])
                plan = inception.propose(self.root, self.pm, spec)
                self.turn(partial)
                with self.assertRaises(TaskGraphError):
                    inception.authorize(self.root, self.pm, spec, plan)
                new = inception.propose(self.root, self.pm, spec)
                self.turn(new["inception_reply"])
                inception.authorize(self.root, self.pm, spec, new)

    def test_material_solution_requires_current_content_and_confirmation(self):
        self.turn("请实现星河看板")
        choice = dict(id="offline", content="网络异常时显示上次同步结果")
        spec = dict(self.task, solution_decisions=[choice])
        plan = inception.propose(self.root, self.pm, spec)
        self.assertTrue(plan["solution_gates"]["offline"].startswith("solution_approved:offline@"))
        self.assertEqual("needs_inception", plan["authorization"])
        with self.assertRaises(TaskGraphError):
            inception.authorize(self.root, self.pm, spec, plan)
        self.turn("按刚才这个方案开工")
        approval = inception.authorize(self.root, self.pm, spec, plan)
        choice["content"] = "网络异常时清空列表"
        with self.assertRaises(TaskGraphError):
            inception.verify(self.root, self.pm, spec, approval)

    def test_upstream_exception_requires_exact_approval_in_session_flow(self):
        from lib.harness.dispatch import session_flow as flow, write_guard
        from tests.harness.dispatch.test_session_flow import NO_DOCS
        from tests.harness.dispatch.test_session_protected import protected_task

        self.enterContext(patch.object(flow, "user_storage_root", return_value=self.home / "private"))
        self.enterContext(patch.object(write_guard, "storage_root", return_value=self.home / "guards"))
        task = dict(self.task, **protected_task(self.root), role="xy-backend",
                    controlled_document_projection=NO_DOCS,
                    solution_decisions=[dict(id="offline", content="网络异常时显示上次同步结果")])
        expected = "确认立项，同意上述方案，批准例外 exceptional:upstream-fix"
        for host in ("codex", "claude"):
            self.session(host)
            for answer in ("确认立项", "按刚才这个方案开工", "确认立项，同意上述方案",
                           expected.replace("upstream-fix", "other"), expected):
                with self.subTest(host=host, answer=answer):
                    self.turn("请实现星河看板")
                    plan = flow.change(self.root, self.pm, "propose", {"task": task})
                    self.assertEqual("needs_inception", plan["authorization"])
                    self.assertEqual(expected, plan["inception_reply"])
                    with self.assertRaises(TaskGraphError):
                        flow.change(self.root, self.pm, "authorize", {"id": task["id"]})
                    self.turn(answer)
                    if answer != expected:
                        with self.assertRaises(TaskGraphError):
                            flow.change(self.root, self.pm, "authorize", {"id": task["id"]})
                        continue
                    queued = flow.change(self.root, self.pm, "authorize", {"id": task["id"]})
                    self.assertEqual("queued", queued["status"])
            self.turn("请追加其他接口")
            omitted = dict(task, id="new-task", goal="其他接口", append=True, standards_exceptions=[],
                           standards_contract=dict(task["standards_contract"], protected_paths=[]))
            with self.assertRaisesRegex(TaskGraphError, "protected path"):
                flow.change(self.root, self.pm, "propose", {"task": omitted})
            index = self.root / task["standards_contract"]["index_path"]
            original = index.read_bytes()
            index.write_bytes(original + b"changed\n")
            with self.assertRaisesRegex(TaskGraphError, "standards index"):
                flow.change(self.root, self.pm, "start", {"id": task["id"]})
            index.write_bytes(original)

    def test_ui_choice_and_actual_accepted_page(self):
        self.turn("请实现星河看板")
        for ui in ("unresolved", "prototype_only", "prototype_first"):
            with self.assertRaises(TaskGraphError):
                inception.propose(self.root, self.pm, dict(self.task, ui=ui))
        task = dict(self.task, ui="direct")
        plan = inception.propose(self.root, self.pm, task)
        with self.assertRaises(TaskGraphError):
            inception.authorize(self.root, self.pm, task, plan)
        self.turn("直接开发")
        inception.authorize(self.root, self.pm, task, plan)
        self.turn("请先做星河看板原型，验收后再开发")
        proto = dict(self.task, ui="prototype_first", paths=["mock.html"])
        inception.authorize(self.root, self.pm, proto, inception.propose(self.root, self.pm, proto))
        page = self.root / "mock.html"
        page.write_text("<main>approved</main>")
        task = dict(self.task, ui="accepted_prototype", prototype="mock.html")
        plan = inception.propose(self.root, self.pm, task)
        self.turn("验收原型并按方案开发")
        approval = inception.authorize(self.root, self.pm, task, plan)
        page.write_text("<main>changed</main>")
        with self.assertRaises(TaskGraphError):
            inception.verify(self.root, self.pm, task, approval)
