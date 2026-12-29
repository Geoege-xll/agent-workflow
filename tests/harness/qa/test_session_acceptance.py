"""Versioned item-level review, with legacy approvals and native run checks."""
from copy import deepcopy
import json
import unittest

from tests.harness.dispatch.session_fixtures import compare_capture
from lib.harness.dispatch import session_flow as flow, session_native
from lib.harness.qa import session_acceptance as acceptance, session_delivery
from lib.harness.task_graph.model import TaskGraphError
from tests.harness.dispatch import test_session_receipts, test_session_flow


class SessionAcceptanceTest(unittest.TestCase):
    def setUp(self):
        self.scope = dict(id="A", paths=["board"], commands=["cat board"],
                          acceptance_items=["全部订单可见", "未授权字段隐藏"])
        self.task = dict(self.scope, reviewer="/root/api")
        self.runs = [dict(agent_id=self.task["reviewer"], command="cat board", exit_code=0,
                          path="run.jsonl", sha256="a" * 64)]
        self.rows = [dict(task_id="A", item=item, verdict="PASS", finding="核对输出 " + item,
                          run_index=0, uncovered_reason="") for item in self.task["acceptance_items"]]
        self.report = dict(skills_used=["xy-qa-review"], covered_audit_surfaces=["standards-conformance"],
                           unavailable_required_skills=[], uncovered_audit_surfaces=[])

    def session_fixture(self):
        fixture = test_session_flow.SessionFlowTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        return fixture

    def test_admission_freezes_items_and_rejects_changed_or_nonproduction_scope(self):
        fixture = self.session_fixture()
        items = self.scope["acceptance_items"]
        fixture.ready("A", acceptance="\n".join(items), acceptance_items=items)
        with flow._plan(fixture.root, fixture.pm, write=False) as (state, _):
            task = state["tasks"]["A"]
        self.assertEqual(task["approval"]["scope"]["acceptance_items"], self.scope["acceptance_items"])
        self.assertEqual(task["approval"]["scope"]["acceptance_version"], 2)
        with self.assertRaises(TaskGraphError):
            flow._verify(fixture.root, fixture.pm, {k: v for k, v in task.items() if k != "acceptance_version"})
        task["acceptance_items"].reverse()
        with self.assertRaises(TaskGraphError):
            flow._verify(fixture.root, fixture.pm, task)
        for items in (None, [], ["A", "A"], ["  "], ["x", {}], "A"):
            with self.assertRaises(TaskGraphError):
                flow._skill_scope(dict(self.scope, acceptance_items=items))
        for overrides in (dict(reverify=True), dict(solution_consultation=True), dict(ui="prototype_only"),
                          dict(ui="prototype_first"), dict(design_mode="standards_only")):
            with self.assertRaises(TaskGraphError):
                acceptance.validate(dict(self.scope, **overrides))

    def test_frozen_explicit_criteria_are_the_review_contract(self):
        expected = ["导出仅含选中行", "保留原列顺序"]
        task = acceptance.admit(dict(self.task, acceptance="导出及保留顺序", acceptance_items=expected))
        rows = [dict(self.rows[0], item=item) for item in expected]
        self.assertEqual(acceptance.verify(task, dict(self.report, acceptance_results=rows), self.runs), self.report)
        for wrong in (rows[:1], rows[::-1], [dict(rows[0], item="页面可打开"), rows[1]]):
            with self.assertRaises(TaskGraphError):
                acceptance.verify(task, dict(self.report, acceptance_results=wrong), self.runs)

    def test_v2_exact_single_and_multi_items_bind_their_own_evidence(self):
        expected = ["导出仅含选中行", "保留原列顺序"]
        for items in (expected[:1], expected):
            text = "；".join(items) + "。"
            task = acceptance.admit(dict(self.task, acceptance=text, acceptance_items=items))
            self.assertEqual(task["acceptance_items"], items)
            rows = [dict(self.rows[0], item=item, finding="核对输出 " + item) for item in items]
            self.assertEqual(acceptance.verify(task, dict(self.report, acceptance_results=rows), self.runs),
                             self.report)
            for wrong in (rows[:-1], [dict(rows[0], item="页面可打开"), *rows[1:]]):
                with self.assertRaises(TaskGraphError):
                    acceptance.verify(task, dict(self.report, acceptance_results=wrong), self.runs)

    def test_new_proposals_preserve_prose_and_explicit_items(self):
        fixture = self.session_fixture()
        fixture.turn("开发模块A")
        items = self.scope["acceptance_items"]
        for version in (None, 0, 1, 2, "legacy"):
            with self.assertRaises(TaskGraphError):
                fixture.propose("A", acceptance="；".join(items), acceptance_version=version)
        for text in ("支持导出和打印", "A及B", "可导入同时可导出", "导出选中行/保留原列顺序；不改变原表"):
            with self.subTest(text=text):
                raw = dict(paths=["A"], commands=["check"], acceptance=text)
                self.assertEqual(acceptance.admit(raw)["acceptance_items"], [text])
                self.assertEqual(acceptance.admit(dict(raw, acceptance_items=items))["acceptance_items"], items)
        self.assertEqual(fixture.status(), {})
        phrases = ["并发请求仅成功一次", "数据同步以及确认结果，保持顺序"]
        fixture.ready("A", acceptance="\n".join(phrases), acceptance_items=phrases)
        self.assertEqual(fixture.status(), {"A": "queued"})

    def test_single_criterion_requires_v2_results_and_rejects_retired_v1(self):
        fixture = self.session_fixture()
        fixture.ready("A", acceptance="并发请求仅成功一次")
        with flow._plan(fixture.root, fixture.pm, write=False) as (state, _):
            task = state["tasks"]["A"]
        self.assertEqual(task["acceptance_version"], 2)
        self.assertEqual(task["acceptance_items"], ["并发请求仅成功一次"])
        self.assertEqual(task["approval"]["scope"]["acceptance_items"], task["acceptance_items"])
        with self.assertRaisesRegex(TaskGraphError, "acceptance results"):
            acceptance.verify(task, self.report, [])
        with self.assertRaisesRegex(TaskGraphError, "unsupported acceptance version"):
            acceptance.verify(dict(self.task, acceptance="检查结果", acceptance_version=1), self.report, self.runs)

    def test_punctuation_and_unc_paths_are_not_acceptance_grammar(self):
        items = ["完整 UNC 根 //server/share 的 lesson.md 解析为 //server/share/lesson.md", "拒绝 ../escape"]
        for joiner in ("+", "&", "/", "＋", "＆", "／", "、", "；", "和", "及"):
            text = joiner.join(items)
            raw = dict(self.task, acceptance=text)
            raw.pop("acceptance_items")
            self.assertEqual(acceptance.admit(raw)["acceptance_items"], [text])
            task = acceptance.admit(dict(raw, acceptance_items=items))
            rows = [dict(self.rows[0], item=item) for item in items]
            self.assertEqual(acceptance.verify(task, dict(self.report, acceptance_results=rows), self.runs), self.report)
        raw = dict(self.task, acceptance="\n".join(items))
        raw.pop("acceptance_items")
        self.assertEqual(acceptance.admit(raw)["acceptance_items"], items)

    def test_paths_urls_and_technical_names_are_single_but_still_need_real_result(self):
        for text in ("读取 src/board.py", "读取 docs/PROJECT.md", "解析 /api/v1/orders", "读取 ./app/main.ts",
                     "检查 `https://example.test/orders?sort=id&limit=3`", "C++17 编译完成", "支持 CI/CD",
                     "读取 AT&T 数据", "保持 I/O 性能", "验证 UI/UX", "并发请求只写入一次"):
            with self.subTest(text=text):
                task = acceptance.admit(dict(id="A", paths=["board"], commands=["cat board"], acceptance=text))
                self.assertEqual(task["acceptance_items"], [text])
                task["reviewer"] = self.task["reviewer"]
                report = dict(self.report, acceptance_results=[dict(self.rows[0], item=text)])
                self.assertEqual(acceptance.verify(task, report, self.runs), self.report)
                for wrong in (self.report, dict(self.report, acceptance_results=[]),
                              dict(self.report, acceptance_results=self.rows[:1])):
                    with self.assertRaises(TaskGraphError):
                        acceptance.verify(task, wrong, self.runs)
                with self.assertRaises(TaskGraphError):
                    acceptance.verify(task, report, [])
                with self.assertRaises(TaskGraphError):
                    acceptance.verify(dict(task, acceptance_items=[]), report, self.runs)
                with self.assertRaises(TaskGraphError):
                    acceptance.verify(dict(task, acceptance_items=["另一个结果"]), report, self.runs)

    def test_batch_freezes_each_members_explicit_or_line_based_criteria(self):
        fixture = self.session_fixture()
        fixture.turn("开发模块A和模块B")
        one = dict(id="A", role="xy-backend", revision=1, goal="模块A", paths=["A"], commands=["check"],
                   solution="添加模块", acceptance="检查模块", controlled_document_projection=test_session_flow.NO_DOCS)
        two = dict(one, id="B", goal="模块B", paths=["B"], acceptance="显示结果\n隐藏私密字段")
        proposal = flow.change(fixture.root, fixture.pm, "propose", {"tasks": [one, two]})
        self.assertEqual(proposal["members"][1]["scope"]["acceptance_items"], two["acceptance"].splitlines())
        self.assertEqual([m["scope"]["acceptance_version"] for m in proposal["members"]], [2, 2])
        self.assertEqual(proposal["members"][0]["scope"]["acceptance_items"], ["检查模块"])

    def test_native_result_and_current_command_both_required(self):
        fixture = test_session_receipts.SessionReceiptTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.binding["kind"] = "reviewer"
        fixture.codex()
        calls = fixture.command("cat board", "verified")
        path = fixture.root / self.runs[0]["path"]
        fixture.append(path, *calls)
        self.runs[0]["sha256"] = session_native.records.digest(path.read_bytes())
        task = dict(self.task, reviewer_workspace=fixture.binding["workspace"])
        data = dict(runs=self.runs)

        fixture.turn(json.dumps(self.report), *calls)
        incomplete = session_native.observe(fixture.root, fixture.pm, fixture.binding, "PASS", data)
        with self.assertRaisesRegex(TaskGraphError, "acceptance results"):
            flow._audit_review(task, incomplete, self.runs)
        full = dict(self.report, acceptance_results=self.rows)
        fixture.turn(json.dumps(full), *calls)
        runtime = session_native.observe(fixture.root, fixture.pm, fixture.binding, "PASS", data)
        self.assertEqual(full, runtime["report"])
        flow._audit_review(task, runtime, self.runs)
        with self.assertRaisesRegex(TaskGraphError, "independent Reviewer runs"):
            flow._audit_review(task, runtime, [])
        session_delivery.validate_runs(fixture.root, task, data, "reviewer")
        self.assertTrue(compare_capture(fixture.root, data, calls, cwd=task["reviewer_workspace"]))
        with self.assertRaises(TaskGraphError):
            compare_capture(fixture.root, data, [], cwd=task["reviewer_workspace"])
        path.write_bytes(path.read_bytes() + b"changed")
        with self.assertRaises(TaskGraphError):
            session_delivery.validate_runs(fixture.root, task, data, "reviewer")

    def test_pm_supplied_report_must_match_reviewer_and_verdict(self):
        binding = dict(agent=self.task["reviewer"], kind="reviewer", profile={})
        report = dict(agent=binding["agent"], verdict="PASS", acceptance_results=self.rows)
        runtime = session_native.observe(None, None, binding, "PASS", dict(report=report))
        self.assertEqual("pm", runtime["source"])
        self.assertEqual(report, runtime["report"])
        flow._audit_review(self.task, runtime, self.runs)
        for invalid in (dict(report, agent="writer"), dict(report, verdict="FAIL"), {}):
            with self.subTest(report=invalid), self.assertRaises(TaskGraphError):
                session_native.observe(None, None, binding, "PASS", dict(report=invalid))

    def test_missing_duplicate_wrong_or_uncovered_rows_never_pass(self):
        first, second = self.rows
        for changed in ([], [first], [first, first], [second, first], [first, second, first],
                        [first, dict(second, task_id="B")], [first, dict(second, verdict="FAIL")],
                        [first, dict(second, finding=" ")], [first, dict(second, run_index=False)],
                        [first, dict(second, run_index=-1)], [first, dict(second, run_index=1)],
                        [first, dict(second, uncovered_reason="未执行")],
                        [first, dict(second, verdict="UNCOVERED", run_index=None)],
                        [first, dict(second, verdict="UNCOVERED", run_index=None, uncovered_reason="缺访问")]):
            with self.subTest(rows=changed), self.assertRaises(TaskGraphError):
                acceptance.verify(self.task, dict(self.report, acceptance_results=changed), self.runs)
        for changed in (dict(agent_id="wrong"), dict(command="other"), dict(exit_code=1), dict(sha256="bad")):
            with self.subTest(run=changed), self.assertRaises(TaskGraphError):
                acceptance.verify(self.task, dict(self.report, acceptance_results=self.rows),
                                  [dict(self.runs[0], **changed)])

    def test_rejection_validates_every_field_before_classification(self):
        first, second = self.rows
        uncovered = dict(second, verdict="UNCOVERED", finding="", run_index=None, uncovered_reason="缺访问")
        failed = dict(second, verdict="FAIL", finding="未授权字段仍可见", run_index=None)

        def classify(rows):
            report = dict(self.report, acceptance_results=rows)
            original = deepcopy(report)
            result = acceptance.rejection(self.task, {"finding": "SKILL_EVIDENCE " + json.dumps(report)})
            self.assertEqual(report, original)
            return result

        self.assertEqual("evidence_gap", classify([first, uncovered]))
        self.assertEqual("implementation_defect", classify([first, failed]))
        self.assertEqual("implementation_defect", classify([first, dict(failed, run_index=0)]))
        for valid in (uncovered, failed):
            for key in valid:
                with self.subTest(verdict=valid["verdict"], missing=key):
                    self.assertEqual("review_rejected", classify([first, {k: v for k, v in valid.items() if k != key}]))
            for invalid in (dict(valid, unknown="extra"), dict(valid, task_id="B"), dict(valid, item="wrong"),
                            dict(valid, verdict="UNKNOWN"), dict(valid, finding=[]), dict(valid, uncovered_reason=[]),
                            dict(valid, run_index=False), dict(valid, run_index=-1), dict(valid, run_index=1),
                            dict(valid, run_index="0"), dict(valid, run_index=0.0)):
                with self.subTest(row=invalid):
                    self.assertEqual("review_rejected", classify([first, invalid]))
            for invalid_pass in (dict(first, finding=" "), dict(first, run_index=None),
                                 dict(first, run_index=True), dict(first, uncovered_reason="gap")):
                self.assertEqual("review_rejected", classify([invalid_pass, valid]))
        self.assertEqual("review_rejected", classify([first, dict(uncovered, uncovered_reason=" ")]))
        self.assertEqual("review_rejected", classify([first, dict(uncovered, run_index=0)]))
        self.assertEqual("review_rejected", classify([first, dict(failed, finding=" ")]))
        self.assertEqual("review_rejected", classify([first, dict(failed, uncovered_reason="gap")]))
        for rows in ([], [first], [first, first], [uncovered, first], self.rows):
            self.assertEqual("review_rejected", classify(rows))
        self.assertEqual("review_rejected", classify([dict(first, verdict="FAIL", run_index=None),
                                                     dict(uncovered, uncovered_reason="")]))

    def test_joint_rejection_checks_member_index_and_all_rows_before_classification(self):
        other = dict(self.scope, id="B", commands=["cat extra"])
        job = dict(members=[dict(scope=self.scope), dict(scope=other)],
                   reviewer=self.task["reviewer"], commands=["cat board", "cat extra"])
        second = [dict(row, task_id="B", run_index=1) for row in self.rows]
        second[-1].update(verdict="UNCOVERED", run_index=None, uncovered_reason="缺访问")

        def classify(rows):
            return acceptance.rejection(job, {"finding": "SKILL_EVIDENCE " + json.dumps(
                dict(self.report, acceptance_results=rows))})

        self.assertEqual("evidence_gap", classify(self.rows + second))
        self.assertEqual("review_rejected", classify(self.rows + [dict(second[0], run_index=0), second[1]]))
        concrete = dict(second[-1], verdict="FAIL", finding="字段泄漏", uncovered_reason="", run_index=1)
        self.assertEqual("implementation_defect", classify(self.rows + [second[0], concrete]))
        self.assertEqual("review_rejected", classify(self.rows + [second[0], dict(concrete, run_index=0)]))

    def test_joint_review_uses_frozen_member_order_and_member_commands(self):
        other = dict(self.scope, id="B", commands=["cat extra"])
        job = dict(members=[dict(scope=self.scope), dict(scope=other)],
                   reviewer="/root/api", commands=["cat board", "cat extra"])
        runs = self.runs + [dict(self.runs[0], command="cat extra", sha256="b" * 64)]
        rows = self.rows + [dict(row, task_id="B", run_index=1) for row in self.rows]
        report = dict(self.report, acceptance_results=rows)
        original = deepcopy(report)
        self.assertEqual(acceptance.verify(job, report, runs), self.report)
        self.assertEqual(report, original)
        for changed in (rows[:2], rows[2:] + rows[:2], rows[:-1] + [dict(rows[-1], run_index=0)]):
            with self.assertRaises(TaskGraphError):
                acceptance.verify(job, dict(report, acceptance_results=changed), runs)

    def test_omitted_acceptance_derives_from_explicit_items(self):
        fixture = self.session_fixture()
        fixture.turn("开发模块A")
        items = ["Returns greeting for non-empty name", "Raises ValueError on empty name"]
        task = dict(id="A", role="xy-backend", revision=1, goal="模块A", paths=["src/A"], commands=["check"],
                    solution="添加模块", acceptance_items=items,
                    controlled_document_projection=test_session_flow.NO_DOCS)
        proposal = flow.change(fixture.root, fixture.pm, "propose", {"task": task})
        self.assertEqual(proposal["scope"]["acceptance"], "\n".join(items))
        self.assertEqual(proposal["scope"]["acceptance_items"], items)
        # Explicit items retain their exact wording independently of prose punctuation.
        admitted = acceptance.admit(dict(self.scope, acceptance="\n".join(i + "." for i in items),
                                         acceptance_items=items))
        self.assertEqual(admitted["acceptance_items"], items)
        # An empty list cannot authorize acceptance.
        with self.assertRaises(TaskGraphError):
            acceptance.admit(dict(self.scope, acceptance=items[0], acceptance_items=[]))
