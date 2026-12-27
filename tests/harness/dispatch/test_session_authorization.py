"""Native user turn provenance, retry, ordered batch intake and Claude native questions."""

import json
from pathlib import Path
import re
import subprocess
import unittest
from unittest.mock import patch

from lib.harness.dispatch import native_evidence, session_flow as flow, session_inception as inception
from lib.harness.task_graph.model import TaskGraphError
from tests.harness.dispatch import test_session_inception as fixture
from tests.harness.dispatch.test_session_flow import NO_DOCS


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
                self.turn(text)
                proposal = self.change("propose", **request)
                self.assertEqual("direct", proposal["authorization"])
                self.assertEqual(role, proposal["scope"]["role"])

    def test_proposal_survives_intervening_turns_and_control_uses_fresh_human_turn(self):
        for host in ("codex", "claude"):
            self.session(host)
            self.turn("讨论星河看板")
            self.change("propose", task=self.task)
            self.turn("现在进度如何？")
            self.turn("好的，按刚才说的方案开始吧")
            self.assertEqual("confirmed", self.change("propose", task=self.task)["authorization"])
            self.change("authorize", id="task-a")
            with self.assertRaises(TaskGraphError):
                self.change("authorize", id="task-a")
            self.turn("先把这个任务暂停一下")
            self.assertEqual("paused", self.change("pause", id="task-a")["status"])
            # Same consumed turn cannot immediately resume without a new human turn.
            with self.assertRaises(TaskGraphError):
                self.change("resume", id="task-a")
            self.turn("继续推进吧")
            self.assertEqual("queued", self.change("resume", id="task-a")["status"])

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

    def test_claude_cached_skill_upgrade_preserves_batch_anchor_and_consumes_once(self):
        self.session("claude")
        owner = self.pm.split(":")[1]
        path = self.home / ".claude/projects/test" / (owner + ".jsonl")

        def notice(key):
            skill = "xy-workflow:xy-workflow"
            meta = dict(sessionId=owner, cwd=str(self.root), isSidechain=False, entrypoint="cli",
                        promptId=key, userType="external")
            call = dict(type="tool_use", name="Skill", id=key, input=dict(skill=skill))
            result = dict(type="tool_result", tool_use_id=key, content="Launching skill: " + skill)
            with path.open("a") as stream:
                for record in (
                    dict(meta, type="assistant", uuid=key + "a", message=dict(role="assistant", content=[call])),
                    dict(meta, type="user", uuid=key + "b", parentUuid=key + "a", sourceToolAssistantUUID=key + "a",
                         message=dict(role="user", content=[result])),
                    dict(meta, type="user", uuid=key + "c", parentUuid=key + "b", sourceToolUseID=key,
                         isMeta=True, turnCompanion=True, message=dict(role="user",
                         content=f"Skill /{skill} is already loaded above; instructions unchanged.")),
                ):
                    print(json.dumps(record), file=stream)

        specs = [self.task, dict(self.other, request_id=self.task["id"])]
        self.turn("讨论需求")
        notice("historical")
        self.turn("先登记两个提案")
        with patch.object(native_evidence.pm_inputs, "_cached_skill_notice", return_value=False):
            proposal = self.change("propose", tasks=specs)
            self.turn("好，全部开始吧")
            notice("after-confirmation")
            with self.assertRaisesRegex(TaskGraphError, "missing trusted native PM user input"):
                self.change("authorize", ids=proposal["ids"])
        retry = self.change("propose", tasks=specs)
        self.assertEqual("confirmed", retry["authorization"])
        self.assertEqual(proposal["anchor"], retry["anchor"])
        notice("retry")
        self.assertEqual("queued", self.change("authorize", ids=proposal["ids"])["status"])
        self.assertEqual(1, len(self.state()["consumed"]))
        with self.assertRaises(TaskGraphError):
            self.change("authorize", ids=proposal["ids"])

    def test_retry_reproposes_without_losing_the_confirmation_or_consuming_it_twice(self):
        for host in ("codex", "claude"):
            self.session(host)
            self.turn("讨论看板")
            proposal = self.change("propose", task=self.review)
            self.turn("好，按这个范围检查吧")
            if host == "codex":
                self.append(dict(type="function_call_output", call_id="call_shell", output="failed"))
            with patch.object(flow.private_storage, "save_plan", side_effect=OSError("disk")):
                with self.assertRaisesRegex(OSError, "disk"):
                    self.change("authorize", id="audit")
            self.assertEqual([], self.state()["consumed"])
            retry = self.change("propose", task=self.review)
            self.assertEqual("confirmed", retry["authorization"])
            self.assertEqual(proposal["anchor"], retry["anchor"])
            self.change("authorize", id="audit")
            self.assertEqual(1, len(self.state()["consumed"]))
            with self.assertRaises(TaskGraphError):
                self.change("authorize", id="audit")

    def test_ambiguous_same_turn_proposal_is_rejected_and_scope_changes_are_recorded(self):
        self.turn("请实现星河看板")
        self.change("propose", task=self.task)
        with self.assertRaisesRegex(TaskGraphError, "ambiguous"):
            self.change("propose", task=dict(self.task, paths=["src/other"]))
        with self.assertRaisesRegex(TaskGraphError, "ambiguous"):
            self.change("authorize", id="task-a")
        self.turn("改成修改 src/other 吧")
        changed = self.change("propose", task=dict(self.task, paths=["src/other"]))
        self.assertIn("paths", changed["scope_changes"])
        self.assertNotIn("native_question", changed)
        self.change("authorize", id="task-a")
        self.assertEqual(["src/other"], self.state()["tasks"]["task-a"]["paths"])

    def test_old_pending_scope_survives_integration_history_and_tracks_changes(self):
        self.turn("请实现星河看板")
        self.change("propose", task=self.task)
        self.change("authorize", id=self.task["id"])
        with flow._plan(self.root, self.pm, write=True) as (state, save):
            state.pop("scope_index")
            state["tasks"][self.task["id"]]["status"] = "cancelled"
            state["history"].append(dict(integration=dict(status="failed")))
            save()
        self.turn("改为修改 src/b")
        changed = self.change("propose", task=dict(self.task, id="new", paths=["src/b"]))
        self.assertIn("paths", changed["scope_changes"])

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
        self.assertEqual("confirmed", self.change("propose", tasks=specs)["authorization"])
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

    def test_codex_omits_native_question_since_default_mode_disallows_request_user_input(self):
        self.session("codex")
        self.turn("讨论审计范围")
        proposal = self.change("propose", task=self.review)
        self.assertNotIn("native_question", proposal)
        self.turn("讨论批量任务")
        batch = self.change("propose", tasks=[self.task, self.other])
        self.assertNotIn("native_question", batch)

    def test_claude_ask_user_question_authorizes_single_ui_route_and_batch_and_rejects_spoofing(self):
        def answer_claude(question, selected, *, call_id="toolu_ask_1", asst_uuid="asst_q1",
                          user_uuid="user_q1", call_overrides=None, res_overrides=None):
            owner = self.pm.split(":")[1]
            meta = dict(sessionId=owner, cwd=str(self.root), isSidechain=False,
                        entrypoint="cli", userType="external")
            call = dict(meta, type="assistant", uuid=asst_uuid, message=dict(role="assistant", content=[
                dict(type="tool_use", id=call_id, name="AskUserQuestion", input=dict(questions=[question]))
            ]))
            if call_overrides:
                call.update(call_overrides)
            result = dict(meta, type="user", uuid=user_uuid, parentUuid=asst_uuid,
                          sourceToolAssistantUUID=asst_uuid,
                          message=dict(role="user", content=[
                              dict(type="tool_result", tool_use_id=call_id, is_error=False, content=selected)
                          ]),
                          toolUseResult=dict(answers={question["question"]: selected}))
            if res_overrides:
                result.update(res_overrides)
            self.append_claude(call, result)

        # 1. Single UI direct-development task via Claude AskUserQuestion
        self.session("claude")
        ui_task = dict(self.task, ui="direct")
        self.turn("讨论星河看板界面")
        proposal = self.change("propose", task=ui_task)
        q = proposal["native_question"]
        self.assertFalse(q["multiSelect"])
        self.assertEqual("确认立项（直接开发）", q["options"][0]["label"])
        answer_claude(q, q["options"][0]["label"])
        self.assertEqual("confirmed", self.change("propose", task=ui_task)["authorization"])
        self.assertEqual("queued", self.change("authorize", id=ui_task["id"])["status"])
        with self.assertRaises(TaskGraphError):
            self.change("authorize", id=ui_task["id"])

        # 2. Ordered batch proposal via Claude AskUserQuestion
        self.session("claude")
        self.turn("讨论看板和订单列表")
        specs = [self.task, self.other]
        proposal = self.change("propose", tasks=specs)
        q = proposal["native_question"]
        self.assertEqual("确认全部立项", q["options"][0]["label"])
        answer_claude(q, "确认全部立项", call_id="toolu_batch")
        self.assertEqual("queued", self.change("authorize", ids=proposal["ids"])["status"])
        with self.assertRaises(TaskGraphError):
            self.change("authorize", ids=proposal["ids"])

        # 3. Security negative controls for Claude AskUserQuestion (declined / spoofed / sidechain)
        for case in ("declined", "is_error", "changed_q", "wrong_parent", "wrong_source_asst",
                     "sidechain", "agent_id", "wrong_answer_key"):
            with self.subTest(claude_neg=case):
                self.session("claude")
                self.turn("讨论星河看板")
                proposal = self.change("propose", task=self.task)
                q = dict(proposal["native_question"])
                if case == "declined":
                    answer_claude(q, "暂不执行")
                elif case == "is_error":
                    answer_claude(q, "确认立项", res_overrides=dict(message=dict(role="user", content=[
                        dict(type="tool_result", tool_use_id="toolu_ask_1", is_error=True, content="cancelled")
                    ])))
                elif case == "changed_q":
                    answer_claude(dict(q, question="是否只讨论？"), "确认立项")
                elif case == "wrong_parent":
                    answer_claude(q, "确认立项", res_overrides=dict(parentUuid="other"))
                elif case == "wrong_source_asst":
                    answer_claude(q, "确认立项", res_overrides=dict(sourceToolAssistantUUID="other"))
                elif case == "sidechain":
                    answer_claude(q, "确认立项", res_overrides=dict(isSidechain=True))
                elif case == "agent_id":
                    answer_claude(q, "确认立项", res_overrides=dict(agentId="worker"))
                elif case == "wrong_answer_key":
                    answer_claude(q, "确认立项", res_overrides=dict(toolUseResult=dict(answers={"other": "确认立项"})))
                with self.assertRaises(TaskGraphError):
                    self.change("authorize", id=self.task["id"])
                self.assertFalse(self.state()["consumed"])
