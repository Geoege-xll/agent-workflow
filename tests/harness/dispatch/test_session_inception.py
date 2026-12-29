"""双端用户事件在未登记且无原实例凭据的项目上立项与快照冻结。"""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.harness.dispatch import host_events, session_inception as inception
from lib.harness.task_graph.model import TaskGraphError
from tests.harness.dispatch.session_fixtures import pm_decision, user_turn


class SessionInceptionTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = self.home / "project"
        self.root.mkdir()
        self.enterContext(patch("lib.harness.dispatch.write_guard.storage_root", return_value=self.home / "guards"))
        self.enterContext(patch.object(host_events.native, "_codex_sessions", return_value=self.home / ".codex/sessions"))
        self.enterContext(patch.object(host_events, "_claude_projects", return_value=self.home / ".claude/projects"))
        self.host = self.enterContext(patch("lib.hosts.factory.packaged_host", return_value="codex"))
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

    def test_only_linked_claude_skill_companion_preserves_real_user_turn(self):
        self.session("claude")
        owner = self.pm.split(":")[1]
        self.turn("请实现星河看板")
        path = self.home / ".claude/projects/test" / (owner + ".jsonl")

        def actor():
            from lib.hosts.pm_inputs import latest_input
            return latest_input(self.root, "claude", owner)

        initial = actor()

        def row(kind, uid, **fields):
            return dict(type=kind, uuid=uid, sessionId=owner, cwd=str(self.root), isSidechain=False,
                        message=dict(role=kind, content=[fields.pop("block")]), **fields)

        call = row("assistant", "a", block=dict(type="tool_use", id="s", name="Skill"))
        result = row("user", "b", parentUuid="a", sourceToolAssistantUUID="a",
                     block=dict(type="tool_result", tool_use_id="s"))
        companion = row("user", "c", parentUuid="b", sourceToolUseID="s", isMeta=True, turnCompanion=True,
                        block=dict(type="text", text="Base directory for this skill: /tmp/test"))
        original = path.read_text()

        def append(*rows):
            path.write_text(original + "".join(json.dumps(r) + "\n" for r in rows))

        append(call, result, companion)
        self.assertEqual(initial, actor())
        for chain in [(companion,), (call, result, companion, companion),
                      (call, result, dict(companion, sourceToolUseID="other")),
                      (call, result, dict(companion, parentUuid="other")),
                      (call, result, dict(companion, turnCompanion=False))]:
            append(*chain)
            self.assertIsNone(actor()[0])

    def assert_ordinary_record(self, proposal, approval, text):
        event = approval["event"]
        self.assertEqual(self.pm, event["actor"])
        self.assertEqual(event["current"], approval["key"])
        decision = event["decision_context"]["decision"]
        self.assertEqual(proposal["digest"], decision["scope"])
        self.assertEqual(("ordinary", "approve", text), (decision["kind"], decision["outcome"], decision["quote"]))
        self.assertEqual("fixture-user", decision["source"])
        inception.verify(self.root, self.pm, proposal["scope"], approval)

    def test_natural_language_instructions_and_constraints_authorize_without_rigid_keywords(self):
        for host in ("codex", "claude"):
            self.session(host)
            for text, ui, paths in (
                ("允许本次使用工作流，直接开发，不用做原型。保留已有未提交改动，完成两个入口的筛选区修改和回归验证。", "direct", ["src/a"]),
                ("我在当前会话明确授权使用 xy-workflow 插件，重新派工并完成全部35个正式HTML原型的精修，仅修改原型，不修改生产代码，不提交推送。直接开始，不要再反复让我确认。", "prototype_only", ["mock.html"]),
                ("好，按刚才讨论的方案直接动手吧", "none", ["src/a"]),
            ):
                with self.subTest(host=host, ui=ui):
                    self.turn(text)
                    spec = dict(self.task, ui=ui, paths=paths)
                    proposal = inception.propose(self.root, self.pm, spec)
                    self.assertEqual("ordinary", proposal["decision_kind"])
                    approval = inception.authorize(self.root, self.pm, spec, proposal, decision=pm_decision(proposal, text))
                    self.assert_ordinary_record(proposal, approval, text)

    def test_natural_direct_and_addition(self):
        for host in ("codex", "claude"):
            self.session(host)
            for append, text in ((False, "请实现星河看板"), (True, "请追加星河看板")):
                task = dict(self.task, append=append)
                self.turn(text)
                plan = inception.propose(self.root, self.pm, task)
                self.assertEqual("ordinary", plan["decision_kind"])
                approval = inception.authorize(self.root, self.pm, task, plan, decision=pm_decision(plan, text))
                self.assert_ordinary_record(plan, approval, text)
                self.turn("再讨论其他事项")
                inception.verify(self.root, self.pm, task, approval)
                for field, value in (("paths", ["doc/"]), ("goal", "变更"), ("revision", 2),
                                     ("locks", ["db"]), ("dependencies", ["a"]), ("documents", ["doc/a"])):
                    with self.assertRaises(TaskGraphError):
                        inception.verify(self.root, self.pm, dict(task, **{field: value}), approval)

    def test_authorization_requires_unchanged_snapshot_and_scoped_user_decision(self):
        for host in ("claude", "codex"):
            self.session(host)
            self.turn("讨论星河看板")
            plan = inception.propose(self.root, self.pm, self.task)
            text = "行，开始做吧"
            self.turn(text)
            with self.assertRaises(TaskGraphError):
                inception.authorize(self.root, self.pm, dict(self.task, paths=["src/b"]), plan, decision=pm_decision(plan))
            wrong = dict(kind="ordinary", outcome="approve", source="prior-session", reference="user-42",
                         scope="another-proposal")
            with self.assertRaises(TaskGraphError):
                inception.authorize(self.root, self.pm, self.task, plan, decision=wrong)
            approval = inception.authorize(self.root, self.pm, self.task, plan, decision=pm_decision(plan, text))
            self.assert_ordinary_record(plan, approval, "行，开始做吧")

    def test_external_skill_sources_cannot_be_swapped_after_proposal(self):
        task = dict(self.task, skill_sources={"custom": {"path": "/custom/SKILL.md", "sha256": "a" * 64}})
        self.turn("请按自定义规范实现星河看板")
        plan = inception.propose(self.root, self.pm, task)
        self.assertEqual("ordinary", plan["decision_kind"])
        with self.assertRaises(TaskGraphError):
            inception.authorize(self.root, self.pm, dict(task, skill_sources={}), plan, decision=pm_decision(plan))
        approval = inception.authorize(self.root, self.pm, task, plan, decision=pm_decision(plan))
        with self.assertRaises(TaskGraphError):
            inception.verify(self.root, self.pm, dict(task, skill_sources={}), approval)

    def test_material_solution_freezes_content_and_rejects_mutation(self):
        self.turn("请实现星河看板，网络异常时显示上次同步结果")
        choice = dict(id="offline", content="网络异常时显示上次同步结果")
        spec = dict(self.task, solution_decisions=[choice])
        plan = inception.propose(self.root, self.pm, spec)
        self.assertTrue(plan["solution_gates"]["offline"].startswith("solution_approved:offline@"))
        approval = inception.authorize(self.root, self.pm, spec, plan, decision=pm_decision(plan))
        choice["content"] = "网络异常时清空列表"
        with self.assertRaises(TaskGraphError):
            inception.verify(self.root, self.pm, spec, approval)

    def test_upstream_exception_preserves_protected_boundaries_and_standards_pins(self):
        from lib.harness.dispatch import session_flow as flow, write_guard
        from tests.harness.dispatch.test_session_flow import NO_DOCS
        from tests.harness.dispatch.test_session_protected import protected_task

        self.enterContext(patch.object(flow, "user_storage_root", return_value=self.home / "private"))
        self.enterContext(patch.object(write_guard, "storage_root", return_value=self.home / "guards"))
        task = dict(self.task, **protected_task(self.root), role="xy-backend",
                    controlled_document_projection=NO_DOCS,
                    solution_decisions=[dict(id="offline", content="网络异常时显示上次同步结果")])
        for host in ("codex", "claude"):
            self.session(host)
            text = "请实现星河看板，并批准上游受保护目录例外，网络异常时显示上次同步结果"
            self.turn(text)
            plan = flow.change(self.root, self.pm, "propose", {"task": task})
            self.assertEqual("protected", plan["decision_kind"])
            self.assertEqual(["exceptional:upstream-fix"], plan["exception_gates"])
            with self.assertRaises(TaskGraphError):
                flow.change(self.root, self.pm, "authorize", {"id": task["id"]})
            decision = dict(source=self.pm + "#upstream-fix", kind="protected", scope=plan["digest"],
                            outcome="approve", quote=text)
            queued = flow.change(self.root, self.pm, "authorize", dict(id=task["id"], decision=decision))
            self.assertEqual("queued", queued["status"])
            with flow._plan(self.root, self.pm, write=False) as (state, _):
                old = dict(state["tasks"][task["id"]], status="closed")
            prior = old["approval"]["scope"]
            omitted_keys = {"controlled_document_projection", "standards_contract", "controlled_document_access"}
            retry = {k: v for k, v in prior.items() if k not in omitted_keys}
            for change in ({"paths": ["other.py"]}, {"solution_decisions": []}):
                with self.assertRaisesRegex(TaskGraphError, "five decision fields"):
                    flow._writer_defaults(self.root, self.pm, dict(retry, **change), old)
            restored = dict(retry)
            flow._writer_defaults(self.root, self.pm, restored, old)
            for key in omitted_keys:
                self.assertEqual(prior[key], restored[key])
                self.assertIsNot(prior[key], restored[key])
            self.turn("请追加其他接口")
            omitted = dict(task, id="new-task", goal="其他接口", append=True, standards_exceptions=[])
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
        inception.authorize(self.root, self.pm, task, plan, decision=pm_decision(plan))
        self.turn("先做星河看板原型，验收后再开发")
        proto = dict(self.task, ui="prototype_first", paths=["mock.html"])
        plan = inception.propose(self.root, self.pm, proto)
        inception.authorize(self.root, self.pm, proto, plan, decision=pm_decision(plan))
        page = self.root / "mock.html"
        page.write_text("<main>approved</main>")
        task = dict(self.task, ui="accepted_prototype", prototype="mock.html")
        plan = inception.propose(self.root, self.pm, task)
        self.turn("这版原型可以了，开始开发吧")
        approval = inception.authorize(self.root, self.pm, task, plan, decision=pm_decision(plan))
        page.write_text("<main>changed</main>")
        with self.assertRaises(TaskGraphError):
            inception.verify(self.root, self.pm, task, approval)

    def test_plan_capacity_is_separate_from_ordinary_private_records(self):
        from lib.harness.dispatch import private_storage, session_flow as flow
        from lib.runtime import safe_text

        self.enterContext(patch.object(flow, "user_storage_root", return_value=self.home / "private"))
        with flow._plan(self.root, self.pm, write=True) as (state, _):
            state["history"].append({"snapshot": "中文" * 750_000})
        path = flow.location(self.root, self.pm) / "plan.json"
        legacy = json.dumps(state, sort_keys=True, ensure_ascii=False).encode()
        private_storage.store_bytes(path, legacy)
        self.assertGreater(len(legacy), private_storage.MAX_INDEX_BYTES)
        with flow._plan(self.root, self.pm, write=False, require_existing=True) as (loaded, _):
            self.assertEqual(state, loaded)
        self.assertEqual(legacy, path.read_bytes())
        for reader in (private_storage.read_private_bytes, safe_text.read_file):
            with self.assertRaisesRegex(ValueError, "exceeds safe read size"):
                reader(path)
        with flow._plan(self.root, self.pm, write=True) as (_, save):
            save()
        self.assertEqual(state, private_storage.read_plan(path))
        self.assertLess(path.stat().st_size, private_storage.MAX_INDEX_BYTES)
        self.assertTrue(all(file.stat().st_size <= private_storage.MAX_INDEX_BYTES
                            for file in (path.parent / "plan-objects").iterdir()))
        with self.assertRaisesRegex(TaskGraphError, "private record exceeds"):
            private_storage.json_body(state)

    def test_plan_read_write_limit_and_atomic_failure_preserve_original(self):
        from lib.harness.dispatch import private_storage

        path = self.home / "plan.json"
        state = {"history": ["中文", '"quotes"']}
        private_storage.save_plan(path, state)
        original = path.read_bytes()
        self.assertEqual(state, private_storage.read_plan(path))
        private_storage.save_plan(path, state)
        self.assertEqual(original, path.read_bytes())
        with patch.object(os, "replace", side_effect=OSError("injected replacement failure")):
            with self.assertRaisesRegex(OSError, "injected replacement failure"):
                private_storage.save_plan(path, {"history": state["history"] + ["new"]})
        self.assertEqual(original, path.read_bytes())
        self.assertEqual(state, private_storage.read_plan(path))
        self.assertEqual([], list(self.home.glob(".private-write-*")))
        # 真实兼容上限先核对字节数；稀疏文件无需分配大量测试数据。
        oversized = self.home / "oversized.json"
        with oversized.open("wb") as stream:
            stream.truncate(private_storage.MAX_PLAN_BYTES + 1)
        oversized.chmod(0o600)
        with self.assertRaisesRegex(TaskGraphError, f"safe size limit of {private_storage.MAX_PLAN_BYTES} bytes"):
            private_storage.read_plan(oversized)
        self.assertEqual(0o600, path.stat().st_mode & 0o777)

    def test_plan_reader_retains_file_privacy_and_safe_json(self):
        from lib.harness.dispatch import private_storage

        path = self.home / "plan.json"
        self.assertIsNone(private_storage.read_plan(path))
        private_storage.save_plan(path, {"history": []})
        path.chmod(0o644)
        with self.assertRaisesRegex(TaskGraphError, "must be private"):
            private_storage.read_plan(path)
        path.chmod(0o600)
        alias = self.home / "alias.json"
        alias.symlink_to(path)
        with self.assertRaisesRegex(ValueError, "single-link regular file"):
            private_storage.read_plan(alias)
        alias.unlink()
        os.link(path, alias)
        with self.assertRaisesRegex(ValueError, "single-link regular file"):
            private_storage.read_plan(path)
        alias.unlink()
        path.write_bytes(b'{"history": [], "history": []}')
        with self.assertRaisesRegex(TaskGraphError, "duplicate JSON key"):
            private_storage.read_plan(path)
        path.write_bytes(b'[]')
        with self.assertRaisesRegex(TaskGraphError, "must be a JSON object"):
            private_storage.read_plan(path)
        with self.assertRaisesRegex(TaskGraphError, "must be a JSON object"):
            private_storage.save_plan(path, [])
        self.assertEqual(b'[]', path.read_bytes())
