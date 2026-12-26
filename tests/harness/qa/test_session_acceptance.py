"""Versioned item-level review, with legacy approvals and native run checks."""
from copy import deepcopy
import json
import unittest

from lib.harness.dispatch import session_flow as flow, session_native
from lib.harness.qa import session_acceptance as acceptance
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

    def test_v2_cannot_substitute_criteria_even_with_complete_results_for_the_substitute(self):
        expected = ["导出仅含选中行", "保留原列顺序"]
        unrelated = ["页面可打开", "按钮可点击"]
        single, multi = expected[0], "\n".join(expected)
        for text, items in ((single, unrelated), (single, unrelated[:1]), (single, expected),
                            (multi, expected[:1]), (multi, expected[::-1]), (multi, unrelated),
                            (multi, [expected[0], unrelated[1]]), (multi, expected + unrelated)):
            with self.subTest(text=text, items=items):
                spec = dict(self.scope, acceptance=text, acceptance_items=items)
                with self.assertRaisesRegex(TaskGraphError, "ordered acceptance_items"):
                    acceptance.admit(spec)
                rows = [dict(self.rows[0], item=item, finding="核对输出 " + item) for item in items]
                task = dict(spec, acceptance_version=2, reviewer=self.task["reviewer"])
                with self.assertRaisesRegex(TaskGraphError, "ordered acceptance_items"):
                    acceptance.verify(task, dict(self.report, acceptance_results=rows), self.runs)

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

    def test_new_multiline_and_inline_proposals_require_complete_list(self):
        fixture = self.session_fixture()
        fixture.turn("开发模块A")
        items = self.scope["acceptance_items"]
        for text in ("\n".join(items), "；".join(items), "、".join(items), "，".join(items),
                     "并且".join(items), "验收标准：1. 全部订单可见 2. 未授权字段隐藏",
                     "- [ ] 全部订单可见\n- [ ] 未授权字段隐藏", "（一）全部订单可见（二）未授权字段隐藏"):
            with self.subTest(text=text):
                for fields in ({"acceptance_items": items[:1]}, {"acceptance_items": items[::-1]},
                               {"acceptance_items": [text]}):
                    with self.assertRaisesRegex(TaskGraphError, "ordered acceptance_items"):
                        fixture.propose("A", acceptance=text, **fields)
                self.assertEqual(acceptance.admit(dict(self.scope, acceptance=text))["acceptance_version"], 2)
        for version in (None, 0, 1, 2, "legacy"):
            with self.assertRaises(TaskGraphError):
                fixture.propose("A", acceptance="；".join(items), acceptance_version=version)
        for text in ("支持导出和打印", "A及B", "可导入同时可导出"):
            with self.subTest(text=text):
                raw = dict(paths=["A"], commands=["check"], acceptance=text)
                self.assertEqual(len(acceptance.admit(raw)["acceptance_items"]), 2)
        for text in ("全部订单可见；未授权字段隐藏。", "全部订单可见。\n未授权字段隐藏！"):
            self.assertEqual(acceptance.admit(dict(self.scope, acceptance=text))["acceptance_items"], items)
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

    def test_symbol_separators_require_individual_items_even_in_markdown_and_mixed_lists(self):
        items = ["导出选中行", "保留原列顺序"]
        for joiner in ("+", "&", "/", "＋", "＆", "／", " /", "/ ", " &", " + ", " / ", "、", "；"):
            for text in (joiner.join(items), "`" + joiner.join(items) + "`"):
                with self.subTest(text=text):
                    raw = dict(id="A", role="xy-backend", paths=["a"], commands=["check"], acceptance=text)
                    for invalid in (dict(acceptance_items=[text]), dict(acceptance_items=items[:1]),
                                    dict(acceptance_items=items[::-1])):
                        with self.assertRaisesRegex(TaskGraphError, "ordered acceptance_items"):
                            flow._skill_scope(dict(raw, **invalid))
                    frozen = flow._skill_scope(raw)
                    self.assertEqual(frozen["acceptance_items"], items)
                    self.assertEqual(frozen["acceptance_version"], 2)
        for text in ("导出选中行+保留原列顺序\n不改变原表", "导出选中行/保留原列顺序；不改变原表"):
            with self.assertRaisesRegex(TaskGraphError, "ordered acceptance_items"):
                acceptance.admit(dict(self.scope, acceptance=text, acceptance_items=[text.splitlines()[0], "不改变原表"]))
            self.assertEqual(acceptance.admit(dict(self.scope, acceptance=text, acceptance_items=items + ["不改变原表"]))
                             ["acceptance_items"], items + ["不改变原表"])

    def test_unc_roots_are_literals_without_hiding_neighboring_criteria(self):
        items = ["完整 UNC 根 //server/share 的 lesson.md 解析为 //server/share/lesson.md", "拒绝 ../escape"]
        raw = dict(self.task, acceptance="\n".join(items), acceptance_items=items)
        task = acceptance.admit(raw)
        self.assertEqual(task["acceptance_items"], items)
        rows = [dict(self.rows[0], item=item) for item in items]
        self.assertEqual(acceptance.verify(task, dict(self.report, acceptance_results=rows), self.runs), self.report)
        for wrong in (items[:1], [raw["acceptance"]], items[::-1], ["完整 UNC 根", *items[1:]]):
            with self.subTest(wrong=wrong), self.assertRaises(TaskGraphError):
                acceptance.admit(dict(raw, acceptance_items=wrong))
        for sep in ("/", "//", "；", "+", "&", "／"):
            text = f"根 //server/share；A{sep}B"
            acceptance.admit(dict(raw, acceptance=text, acceptance_items=["根 //server/share", "A", "B"]))
            with self.assertRaises(TaskGraphError):
                acceptance.admit(dict(raw, acceptance=text, acceptance_items=["根 //server/share", f"A{sep}B"]))

    def test_chinese_text_at_unc_boundaries_does_not_absorb_another_list(self):
        for text, items in (("A/B和//server/share", ["A", "B", "//server/share"]),
                            ("A/B 和 `//server/share`", ["A", "B", "//server/share"]),
                            ("核实 //server/share和 A/B", ["核实 //server/share", "A", "B"])):
            with self.subTest(text=text):
                acceptance.admit(dict(self.task, acceptance=text, acceptance_items=items))
                with self.assertRaises(TaskGraphError):
                    acceptance.admit(dict(self.task, acceptance=text, acceptance_items=items[:2]))
        for join in ("和", "及", "并且", "同时", "且", "以及", "并", "；"):
            for root in ("根//server/share", "核实 `//server/share`", "访问 //server/共享/课程.md"):
                text = f"{root}{join}A/B"
                raw = dict(id="A", paths=["board"], commands=["cat board"], acceptance=text)
                items = [root.replace("`", ""), "A", "B"]
                with self.subTest(text=text):
                    self.assertEqual(acceptance.admit(raw)["acceptance_items"], items)
                    for wrong in ([text], [items[0], "A/B"], items[:2]):
                        with self.assertRaises(TaskGraphError):
                            acceptance.admit(dict(raw, acceptance_items=wrong))
                    frozen = acceptance.admit(dict(raw, acceptance_items=items))
                    self.assertEqual(frozen["acceptance_items"], items)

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

    def test_batch_cannot_hide_an_unlisted_multi_item_member(self):
        fixture = self.session_fixture()
        fixture.turn("开发模块A和模块B")
        one = dict(id="A", role="xy-backend", revision=1, goal="模块A", paths=["A"], commands=["check"],
                   solution="添加模块", acceptance="检查模块", controlled_document_projection=test_session_flow.NO_DOCS)
        two = dict(one, id="B", goal="模块B", paths=["B"], acceptance="显示结果\n隐藏私密字段")
        with self.assertRaisesRegex(TaskGraphError, "ordered acceptance_items"):
            flow.change(fixture.root, fixture.pm, "propose", {"tasks": [one, dict(two, acceptance_items=["显示结果"])]})
        with flow._plan(fixture.root, fixture.pm, write=False) as (state, _):
            self.assertEqual(state["proposals"], {})

        proposal = flow.change(fixture.root, fixture.pm, "propose", {"tasks": [one, two]})
        self.assertEqual(proposal["members"][1]["scope"]["acceptance_items"], two["acceptance"].splitlines())
        self.assertEqual([m["scope"]["acceptance_version"] for m in proposal["members"]], [2, 2])
        self.assertEqual(proposal["members"][0]["scope"]["acceptance_items"], ["检查模块"])

    def test_native_result_and_current_command_both_required(self):
        fixture = test_session_receipts.SessionReceiptTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.binding["kind"] = "reviewer"
        events = fixture.codex_evidence("injected", audit_surfaces=["standards-conformance"])
        calls = fixture.command("cat board", "verified")
        path = fixture.root / self.runs[0]["path"]
        fixture.append(path, *calls)
        self.runs[0]["sha256"] = session_native.records.digest(path.read_bytes())
        before = fixture.child.read_bytes()

        def observe(report, execution):
            fixture.child.write_bytes(before)
            fixture.turn("SKILL_EVIDENCE " + json.dumps(report) + "\nPASS first", *events, *execution)
            return session_native.observe(fixture.root, fixture.pm, fixture.binding, "PASS",
                                          dict(runs=self.runs, acceptance_results=self.rows))

        legacy = observe(self.report, calls)
        flow._audit_skills(fixture.profile, legacy)
        with self.assertRaisesRegex(TaskGraphError, "acceptance results"):
            flow._audit_skills(fixture.profile, legacy, self.task, self.runs)
        full = dict(self.report, acceptance_results=self.rows)
        with self.assertRaises(TaskGraphError):
            observe(full, [])
        runtime = observe(full, calls)
        flow._audit_skills(fixture.profile, runtime, self.task, self.runs)
        self.assertEqual(full, runtime["skill_evidence"])
        with self.assertRaises(TaskGraphError):
            flow._audit_skills(fixture.profile, dict(runtime, skills_read=[]), self.task, self.runs)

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

    def test_omitted_acceptance_derives_from_acceptance_items_and_trailing_period_normalized(self):
        fixture = self.session_fixture()
        fixture.turn("开发模块A")
        items = ["Returns greeting for non-empty name", "Raises ValueError on empty name"]
        task = dict(id="A", role="xy-backend", revision=1, goal="模块A", paths=["src/A"], commands=["check"],
                    solution="添加模块", acceptance_items=items,
                    controlled_document_projection=test_session_flow.NO_DOCS)
        proposal = flow.change(fixture.root, fixture.pm, "propose", {"task": task})
        self.assertEqual(proposal["scope"]["acceptance"], "\n".join(items))
        self.assertEqual(proposal["scope"]["acceptance_items"], items)
        # English trailing periods match explicit acceptance_items without friction.
        admitted = acceptance.admit(dict(self.scope, acceptance="\n".join(i + "." for i in items),
                                         acceptance_items=items))
        self.assertEqual(admitted["acceptance_items"], items)
        # Empty or mismatched acceptance_items remain rejected.
        with self.assertRaisesRegex(TaskGraphError, "ordered acceptance_items"):
            acceptance.admit(dict(self.scope, acceptance=items[0], acceptance_items=items))
