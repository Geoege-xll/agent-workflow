"""PM 登记、真实用户原文、跨会话引用及历史冻结提案。"""

import json
from pathlib import Path
import re
import subprocess
import unittest
from unittest.mock import patch

from lib.harness.dispatch import native_evidence, session_flow as flow, session_inception as inception
from lib.harness.dispatch import session_confirmation
from lib.harness.task_graph.model import TaskGraphError
from tests.harness.dispatch import test_session_inception as fixture
from tests.harness.dispatch.fixtures import ADAPTER
from tests.harness.dispatch.test_session_flow import NO_DOCS
from tests.harness.qa.test_session_delivery import DRAFT


class AuthorizationTest(unittest.TestCase):
    session = fixture.SessionInceptionTest.session
    turn = fixture.SessionInceptionTest.turn

    def setUp(self):
        fixture.SessionInceptionTest.setUp(self)
        self.enterContext(patch.object(flow, "user_storage_root", return_value=self.home / "private"))
        self.task.update(role="xy-backend", commands=["check"], controlled_document_projection=NO_DOCS)
        self.other = dict(self.task, id="task-b", goal="订单列表", paths=["src/b"])
        (self.root / "board").write_text("fixture")
        self.review = dict(id="audit", revision=1, goal=self.task["goal"], solution="核对现有实现",
                           acceptance="报告问题", paths=[], commands=["cat board"], inputs=["board"], reverify=True)

    def change(self, action, **data):
        return flow.change(self.root, self.pm, action, data)

    def state(self):
        with flow._plan(self.root, self.pm, write=False) as (state, _):
            return state

    def append(self, *items):
        owner = self.pm.split(":")[1]
        path, = (self.home / ".codex/sessions").rglob(f"*{owner}.jsonl")
        with path.open("a") as stream:
            for item in items:
                print(json.dumps(dict(type="response_item", payload=item)), file=stream)

    def append_claude(self, *rows):
        owner = self.pm.split(":")[1]
        path = self.home / ".claude/projects/test" / (owner + ".jsonl")
        with path.open("a") as stream:
            for row in rows:
                print(json.dumps(row), file=stream)

    def test_published_writer_examples_are_complete_proposals(self):
        guide = Path(__file__).resolve().parents[3] / "platforms/shared/skills/xy-workflow/references/runtime-records.md"
        section = guide.read_text().split("## Inception and dispatch", 1)[1]
        html, backend = re.findall(r"```json\n(.*?)\n\s*```", section, re.S)[:2]
        for host in ("codex", "claude"):
            for raw, text, role in ((html, "帮我保存到当前项目根目录 ride.html", "xy-web"),
                                    (backend, "请实现订单导出", "xy-backend")):
                self.session(host)
                request = json.loads(raw)
                for name in request["task"]["inputs"] + request["task"].get("document_paths", []):
                    source = self.root / name
                    source.parent.mkdir(parents=True, exist_ok=True)
                    source.write_text("fixture")
                if role == "xy-backend":
                    # Published update examples reference a real existing controlled topic and adapter.
                    (self.root / "project.yaml").write_text(ADAPTER)
                    (self.root / "docs/plans/orders.md").write_text(DRAFT)
                    (self.root / "docs/PROJECT.md").write_text("# 项目\n## 主题目录\n- [订单](plans/orders.md)\n")
                self.turn(text)
                proposal = self.change("propose", **request)
                self.assertEqual("direct", proposal["authorization"])
                self.assertEqual(role, proposal["scope"]["role"])

    def decision(self, proposal, **fields):
        return dict(dict(source="user-message-1", quote="按约定的范围实施", scope=proposal["digest"],
                         kind=proposal["decision_kind"], outcome="approve"), **fields)

    def test_ordinary_pm_registration_records_actual_user_text_per_scope(self):
        for host in ("codex", "claude"):
            self.session(host)
            text = "请只修改看板和订单列表，别提交。"
            self.turn(text)
            for spec in (self.task, self.other):
                proposal = self.change("propose", task=spec)
                self.assertNotIn("native_question", proposal)
                self.assertNotIn("independent_confirmation", proposal)
                self.change("authorize", id=spec["id"])
            state = self.state()
            decisions = []
            for task in state["tasks"].values():
                approval = task["approval"]
                inception.verify(self.root, self.pm, approval["scope"], approval)
                record = approval["event"]["decision_context"]["decision"]
                self.assertEqual(text, record["quote"])
                self.assertEqual(record["scope"], approval["digest"])
                decisions.append(record)
            self.assertEqual(decisions[0]["source"], decisions[1]["source"])
            self.assertEqual(2, len(set(state["consumed"])))

    def test_no_text_needs_evidence_and_never_uses_another_pm_identity(self):
        from lib.hosts.native_questions import Answer
        self.turn("批准看板")
        source = self.pm
        self.session("codex")
        proposal = self.change("propose", task=self.task)
        with self.assertRaisesRegex(TaskGraphError, "explicit decision"):
            self.change("authorize", id="task-a")
        with patch.object(native_evidence.pm_inputs, "latest_input",
                          return_value=(Answer("other", "暂不执行", "call"), {"current": "other"})):
            with self.assertRaises(TaskGraphError):
                self.change("authorize", id="task-a")
        decision = dict(source=source, reference="user-message-1", kind="ordinary",
                        scope=proposal["digest"], outcome="approve")
        for bad in (dict(source=" "), dict(reference=""), dict(scope="other"), dict(kind="architecture"),
                    dict(outcome="conditional"), dict(quote="two inputs"), dict(approved=True)):
            with self.subTest(bad=bad), self.assertRaises(TaskGraphError):
                self.change("authorize", id="task-a", decision=dict(decision, **bad))
        with self.assertRaises(ValueError):
            flow.change(self.root, source, "propose", dict(task=self.task))
        with patch.object(native_evidence.pm_inputs, "latest_input", side_effect=AssertionError):
            self.change("authorize", id="task-a", decision=decision)
            approval = self.state()["tasks"]["task-a"]["approval"]
            inception.verify_current_decision(self.root, self.pm, self.state()["tasks"]["task-a"], {})
        self.assertEqual(self.pm, approval["event"]["actor"])
        self.assertEqual(decision, approval["event"]["decision_context"]["decision"])
        approval["event"]["decision_context"]["decision"]["outcome"] = "withdraw"
        with self.assertRaises(TaskGraphError):
            inception.verify(self.root, self.pm, approval["scope"], approval)

    def test_maintenance_requires_actual_matching_native_selection_on_both_hosts(self):
        from lib.maintenance import authorization
        for host in ("codex", "claude"):
            self.session(host)
            self.turn(authorization.APPROVE)
            plan = dict(host=host, root=str(self.root), operation="preview", objects=[], bytes=0, revision="r1")
            question = authorization.native_question(plan, "nonce")
            proposal = self.change("propose", task=self.task)
            self.change("authorize", id="task-a", decision=self.decision(proposal))
            with self.assertRaises(TaskGraphError):
                authorization.observe_native(question, self.root, self.pm)
            if host == "codex":
                self.append(dict(type="function_call", call_id="call_m", name="request_user_input",
                                 arguments=json.dumps(dict(questions=[question]))),
                            dict(type="function_call_output", call_id="call_m", output=json.dumps(
                                dict(answers={question["id"]: dict(answers=[authorization.APPROVE])}))))
            else:
                meta = dict(sessionId=self.pm.split(":")[1], cwd=str(self.root), isSidechain=False,
                            entrypoint="cli", userType="external")
                call = dict(type="tool_use", id="native", name="AskUserQuestion", input=dict(questions=[question]))
                result = dict(type="tool_result", tool_use_id="native", content=authorization.APPROVE)
                self.append_claude(
                    dict(meta, type="assistant", uuid="ask", message=dict(role="assistant", content=[call])),
                    dict(meta, type="user", uuid="answer", parentUuid="ask", sourceToolAssistantUUID="ask",
                         message=dict(role="user", content=[result]),
                         toolUseResult=dict(answers={question["question"]: authorization.APPROVE})))
            self.assertTrue(authorization.observe_native(question, self.root, self.pm))
            with self.assertRaises(TaskGraphError):
                authorization.observe_native(authorization.native_question(plan, "other"), self.root, self.pm)
            self.change("propose", task=self.other)
            with self.assertRaises(TaskGraphError):
                self.change("authorize", id="task-b")

    def test_refusal_withdrawal_and_cancel_require_new_explicit_decision(self):
        for outcome in ("refuse", "withdraw"):
            self.session("codex")
            self.turn("原始委托")
            proposal = self.change("propose", task=self.task)
            denial = self.decision(proposal, outcome=outcome, quote="这项暂不执行")
            self.change("authorize", id="task-a", decision=denial)
            self.assertFalse(self.state()["tasks"])
            self.change("propose", task=self.task)
            for payload in ({}, dict(decision=dict(denial, outcome="approve"))):
                with self.assertRaises(TaskGraphError):
                    self.change("authorize", id="task-a", **payload)
            fresh = self.decision(proposal, source="user-message-2")
            self.change("authorize", id="task-a", decision=fresh)
            self.turn("取消")
            self.change("cancel", id="task-a")
            state = self.state()
            with self.assertRaises(TaskGraphError):
                inception.verify_current_decision(self.root, self.pm, state["tasks"]["task-a"], state["tasks"],
                                                   controls=state["decision_controls"])
            renewed = self.change("propose", task=dict(self.task, revision=2))
            for payload in ({}, dict(decision=dict(fresh, scope=renewed["digest"]))):
                with self.assertRaises(TaskGraphError):
                    self.change("authorize", id="task-a", **payload)
            self.change("authorize", id="task-a", decision=self.decision(renewed, source="user-message-3"))

    def test_changed_scope_cannot_reuse_old_authority(self):
        self.turn("仅修改 src/a")
        proposal = self.change("propose", task=self.task)
        changed = self.change("propose", task=dict(self.task, paths=["src/a", "src/b"]))
        self.assertNotEqual(proposal["digest"], changed["digest"])
        for payload in ({}, dict(decision=self.decision(proposal))):
            with self.assertRaises(TaskGraphError):
                self.change("authorize", id="task-a", **payload)
        self.assertFalse(self.state()["consumed"])
        self.change("authorize", id="task-a", decision=self.decision(changed, source="extended"))

    def test_high_impact_requires_its_specific_decision(self):
        self.turn("做看板")
        additional = dict(name="publish", reason="remote change", decision_scope="publish to remote",
                          options=["publish", "wait"], evidence=["current local result"], resume_condition="publish")
        spec = dict(self.task, commands=["git -C . push"], additional_business_confirmation=additional)
        proposal = self.change("propose", task=spec)
        self.assertEqual("high_impact", proposal["decision_kind"])
        for payload in ({}, dict(decision=self.decision(proposal, kind="ordinary"))):
            with self.assertRaises(TaskGraphError):
                self.change("authorize", id="task-a", **payload)
        with self.assertRaises(TaskGraphError):
            self.change("propose", tasks=[dict(self.task, commands=["git push"]), self.other])
        self.change("authorize", id="task-a", decision=self.decision(proposal, quote="批准推送本次修改"))

    def test_protected_exception_requires_explicit_record(self):
        from tests.harness.dispatch.test_session_protected import protected_task
        self.turn("更新看板")
        spec = dict(self.task, **protected_task(self.root))
        proposal = self.change("propose", task=spec)
        self.assertEqual("protected", proposal["decision_kind"])
        with self.assertRaises(TaskGraphError):
            self.change("authorize", id="task-a")
        self.change("authorize", id="task-a", decision=self.decision(proposal, quote="明确批准该目录例外"))

    def test_architecture_refusals_are_scoped_to_the_displayed_question(self):
        # A frozen 0.4.52 candidate references this test by name. The decision is now
        # tied to its actual target even when the old question is no longer displayed.
        from lib.documents.closeout_projection import _architecture_target
        from lib.skills.confirmation_questions import independent_confirmation
        from tests.harness.dispatch.test_document_projection import decision
        arch = "docs/ARCHITECTURE.md"
        (self.root / "project.yaml").write_text(ADAPTER)
        (self.root / "docs").mkdir()
        (self.root / arch).write_text("# 架构\n单一服务。\n")
        spec = dict(self.task, drafts={arch: "# 架构\n独立服务。\n"}, controlled_document_projection=decision(arch))
        for host in ("codex", "claude"):
            self.session(host)
            self.turn("批准任务")
            proposal = self.change("propose", task=spec)
            self.assertEqual("architecture", proposal["decision_kind"])
            document = proposal["architecture_decision"]
            with flow._plan(self.root, self.pm, write=True) as (state, save):
                old = state["proposals"]["task-a"]
                old.pop("decision_kind")
                old.update(anchor="historical", question_version=4)
                old["independent_confirmation"] = independent_confirmation(old, reasons=["架构正文"])
                save()
            self.change("propose", task=self.other)
            self.change("authorize", id="task-b", decision=self.decision(self.state()["proposals"]["task-b"],
                         source="other", outcome="refuse", quote="暂不更新订单列表"))
            record = self.decision(proposal, quote="批准这份完整架构正文")
            for payload in (dict(architecture_decision=document), dict(decision=record),
                            dict(architecture_decision=document, decision=dict(record, kind="ordinary")),
                            dict(architecture_decision=dict(document, targets={}), decision=record)):
                with self.assertRaises(TaskGraphError):
                    self.change("authorize", id="task-a", **payload)
            self.turn("先说别的事情")
            self.change("authorize", id="task-a", architecture_decision=document, decision=record)
            task = self.state()["tasks"]["task-a"]
            self.assertEqual(document["targets"][arch], _architecture_target(task)["sha256"])
            task["drafts"][arch] += "额外内容"
            with self.assertRaises(TaskGraphError):
                _architecture_target(task)

    def test_visual_decision_requires_current_delivery_and_own_scope(self):
        task = dict(id="prototype", status="awaiting_visual", ui="prototype_only", generation=1,
                    approval=dict(digest="scope"), prototype_stage={"plan": "approved"},
                    prototype_evidence={"demo.html": "page-1"}, delivery={"prototype_review": "review-1"})
        state = dict(consumed=[])
        def visual(phase, **fields):
            return session_confirmation.visual(self.root, self.pm, state, task, dict(phase=phase, **fields))
        with patch.object(session_confirmation, "_live", return_value={"review_id":"review-1"}), \
                patch("lib.harness.qa.session_delivery.delivery_current", return_value=True):
            preview = visual("preview")
            record = dict(source="review-message", quote="验收这个版本", kind="visual",
                          scope=preview["decision_scope"], outcome="approve")
            with self.assertRaises(TaskGraphError):
                visual("confirm", decision=dict(record, kind="ordinary"))
            task["generation"] += 1
            with self.assertRaises(TaskGraphError):
                visual("confirm", decision=record)
            preview = visual("preview")
            visual("confirm", decision=dict(record, scope=preview["decision_scope"]))
            session_confirmation.verify_visual(task)
            task["review"]["decision"]["outcome"] = "refuse"
            with self.assertRaises(TaskGraphError):
                session_confirmation.verify_visual(task)

    def test_proposal_rejects_external_inputs_before_authorization(self):
        self.turn("讨论星河看板")
        with self.assertRaisesRegex(TaskGraphError, "relative path"):
            self.change("propose", task=dict(self.task, inputs=["../outside"]))
        with self.assertRaisesRegex(TaskGraphError, "task.goal.*task.solution.*task.acceptance.*task.paths.*task.commands.*projection"):
            self.change("propose", task={"id": "sample"})
        self.assertFalse(self.state()["proposals"])

    def test_small_html_save_and_retry_on_both_hosts(self):
        name = "golden-monkey-cycling.html"
        task = dict(id="ride", revision=1, goal=name, solution="离线金丝猴骑行动画",
                    acceptance="打开后车轮持续转动", ui="direct", paths=[name],
                    commands=["node verify.cjs"], controlled_document_projection=NO_DOCS)
        for host in ("codex", "claude"):
            with self.subTest(host=host):
                self.session(host)
                self.turn("帮我写一个 金丝猴骑自行车行驶在高速公路的html")
                self.turn("帮我把这个保存成 HTML 文件")
                with self.assertRaisesRegex(TaskGraphError, "task object"):
                    self.change("propose", task="ride", paths=[name])
                self.assertFalse(self.state()["proposals"])
                self.turn("你帮我在项目跟路径 命名为 " + name)
                with patch.object(flow, "change", side_effect=TimeoutError), self.assertRaises(TimeoutError):
                    self.change("propose", task=task)

                view = flow.view(self.root, self.pm)
                for key in ("tasks", "proposals", "ready", "guards"):
                    self.assertEqual([], view[key])
                self.change("propose", task=task)
                proposal = self.change("propose", task=task)
                self.assertEqual("direct", proposal["authorization"])
                self.assertEqual("xy-web", proposal["scope"]["role"])
                self.assertEqual(proposal, self.change("propose", task=task))
                self.change("authorize", id="ride")
                self.assertEqual("queued", flow.view(self.root, self.pm)["tasks"][0]["status"])
                with self.assertRaises(TaskGraphError):
                    self.change("authorize", id="ride")
                self.assertEqual(["ride"], flow.view(self.root, self.pm)["ready"])
                options = dict(isolated_workspace=True, capacity=dict(host_available_subagents=1),
                               native_fields=["agent_type", "fork_turns"] if host == "codex" else ["subagent_type"])
                self.change("start", id="ride", **options)
                self.assertEqual("starting", flow.view(self.root, self.pm)["tasks"][0]["status"])
                started = self.state()["tasks"]["ride"]["binding"]
                self.assertEqual("xy-web", started["profile"]["role"])
                self.assertTrue({"xy-code-standards", "xy-build-verify", "xy-ui-design"}
                                <= set(started["profile"]["skills"]))
                with self.assertRaises(TaskGraphError):
                    self.change("start", id="ride", **options)
                self.assertEqual(started["marker"], self.state()["tasks"]["ride"]["binding"]["marker"])

    def test_new_html_authorization_protects_late_files_and_git_deletions(self):
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        for host, name in (("codex", "demo.html"), ("claude", "01.html")):
            self.session(host)
            task = dict(self.task, goal=name, paths=[name], role="xy-web", ui="direct")
            self.turn("请保存到项目根目录 " + name)
            self.assertEqual("direct", self.change("propose", task=task)["authorization"])
            self.change("authorize", id=task["id"])
            target = self.root / name
            target.write_text("preserve me")
            options = dict(id=task["id"], isolated_workspace=True, capacity=dict(host_available_subagents=1),
                           native_fields=["agent_type", "fork_turns"] if host == "codex" else ["subagent_type"])
            with self.assertRaisesRegex(TaskGraphError, "already exists"):
                self.change("start", **options)
            self.assertEqual("preserve me", target.read_text())
            subprocess.run(["git", "add", "--", name], cwd=self.root, check=True)
            target.unlink()
            with self.assertRaisesRegex(TaskGraphError, "Git deletion"):
                self.change("start", **options)
            self.assertFalse(target.exists())
            self.assertEqual("queued", self.state()["tasks"][task["id"]]["status"])

    def test_new_html_cannot_adopt_a_user_file_during_shared_reservation(self):
        from lib.harness.dispatch import shared_workspace
        name = "ride.html"
        self.turn("请保存到项目根目录 " + name)
        task = dict(self.task, paths=[name], goal=name, ui="direct", role="xy-web")
        self.change("propose", task=task)
        self.change("authorize", id=task["id"])
        reserve = shared_workspace.reserve

        def concurrent(*args):
            (self.root / name).write_text("late edit")
            return reserve(*args)

        with patch.object(shared_workspace, "reserve", concurrent), self.assertRaisesRegex(TaskGraphError, "already exists"):
            self.change("start", id=task["id"], capacity=dict(host_available_subagents=1),
                        native_fields=["agent_type", "fork_turns"])
        self.assertEqual("late edit", (self.root / name).read_text())
        self.assertFalse(flow.view(self.root, self.pm)["guards"])

    def test_read_only_reverify_and_consultation_never_grant_write_authority(self):
        for host in ("codex", "claude"):
            self.session(host)
            self.turn("对星河看板做一次只读复验")
            proposal = self.change("propose", task=self.review)
            self.assertEqual("direct", proposal["authorization"])
            self.change("authorize", id="audit")
            record = self.state()["tasks"]["audit"]
            self.assertEqual("xy-qa", record["role"])
            self.assertEqual([], record["paths"])
            for changed in (dict(inputs=["other"]), dict(commands=["other"]), dict(paths=["src"])):
                with self.assertRaises(TaskGraphError):
                    inception.verify(self.root, self.pm, dict(record["approval"]["scope"], **changed), record["approval"])

            self.turn("现在UI 风格还需要精细话打磨优化, 尤其是设置页面的 全是一片白, 没有分组;")
            consult = dict(id="advice", revision=1, role="xy-uiux", goal="设置页视觉层次与分组优化建议",
                           solution="核实现状", acceptance="给出可验证的建议", paths=[], inputs=["board"],
                           solution_consultation=True)
            self.assertEqual("direct", self.change("propose", task=consult)["authorization"])
            self.change("authorize", id="advice")
            advice = self.state()["tasks"]["advice"]
            self.assertEqual(("xy-uiux", "read_only", [], []),
                             (advice["role"], advice["task_type"], advice["paths"], advice["commands"]))
            for extra in (dict(paths=["src"]), dict(commands=["check"]), dict(task_type="writer")):
                with self.assertRaises(TaskGraphError):
                    inception.propose(self.root, self.pm, dict(consult, **extra))

    def test_ordered_batch_cannot_be_partially_consumed_or_reordered(self):
        self.turn("讨论看板和列表")
        specs = [self.task, self.other]
        proposal = self.change("propose", tasks=specs)
        self.turn("好，一起开工")
        for payload in (dict(id="task-a"), dict(ids=["task-a"]), dict(ids=["task-b", "task-a"]),
                        dict(ids=proposal["ids"], id="task-a")):
            with self.subTest(payload=payload), self.assertRaises(TaskGraphError):
                self.change("authorize", **payload)
        self.assertFalse(self.state()["tasks"])
        self.assertEqual(proposal, self.change("propose", tasks=specs))
        self.change("authorize", ids=proposal["ids"])
        saved = self.state()
        self.assertEqual(1, len(saved["consumed"]))
        self.assertEqual(set(proposal["ids"]), set(saved["tasks"]))
        for task in saved["tasks"].values():
            self.assertEqual(saved["consumed"][0], task["approval"]["key"])
            self.assertEqual(proposal["digest"], task["approval"]["batch"]["digest"])
        with self.assertRaises(TaskGraphError):
            self.change("authorize", ids=proposal["ids"])

    def test_explicit_additions_require_complete_ordered_goals_and_no_special_gates(self):
        self.turn("请追加星河看板、订单列表")
        specs = [dict(item, append=True) for item in (self.task, self.other)]
        for extra in (dict(append=False), dict(ui="direct"),
                      dict(solution_decisions=[dict(id="a", content="缓存订单")])):
            with self.assertRaises(TaskGraphError):
                self.change("propose", tasks=[specs[0], dict(specs[1], **extra)])
        proposal = self.change("propose", tasks=specs)
        self.assertEqual("direct", proposal["authorization"])
        self.change("authorize", ids=proposal["ids"])
        self.assertEqual(["task-a", "task-b"], flow.view(self.root, self.pm)["ready"])
