"""验证规则入口的适用范围，以及实际交接、调度和资源释放的边界。"""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

from lib.documents.markdown_headings import atx_section_bounds, heading_ranges, visible_markdown_lines
from lib.documents.markdown_links import document_links, prose_lines
from lib.harness.task_graph.model import TaskGraphError
from tests.harness.dispatch import test_shared_workspace as shared
from tests.skill_contract_helpers import read_contract


PACK = Path(__file__).resolve().parents[3]


class RuleBoundaryContractTest(unittest.TestCase):
    def test_standalone_audit_exits_before_implementation_acceptance(self) -> None:
        skills = PACK / "platforms/shared/skills"
        closeout = skills / "xy-workflow/references/closeout.md"
        qa = skills / "xy-qa-review/SKILL.md"
        for source in (PACK / "product/WORKFLOW.md", skills / "xy-workflow/SKILL.md", qa):
            with self.subTest(source=source.relative_to(PACK)):
                body = source.read_text()
                heading = "Select the review branch" if source == qa else "Standalone read-only audit"
                start, end = atx_section_bounds(body, heading)
                branch = body[start:end]
                if source == qa:
                    audit = re.search(r"(?m)^- [^\n]*audit-only[^\n]*(?:\n  [^\n]+)*", branch)
                    self.assertIsNotNone(audit)
                    branch = audit.group()
                branch = " ".join(branch.split())
                self.assertRegex(branch, r"(?i)(?:conclusion|findings).*?\bstop\b")
                self.assertRegex(branch, r"(?i)(?:no |do not )[^.]*BUILD_VERIFIED[^.]*implementation QA PASS")
                self.assertRegex(branch, r"(?i)(?:authorized fixes|fixes are authorized|separate .*repair)")
                self.assertNotRegex(branch, r"\bsession-(?:deliver|review|retry|documents|close)\b")
                for term in ("independent", "re-review", "mandatory", "standards", "Full", "Light"):
                    self.assertIn(term, branch)
                if source == qa:
                    self.assertRegex(branch, r"(?i)do not [^.]*projection[^.]*commit[^.]*memory")
                else:
                    self.assertIn("scope", branch)
                    self.assertIn("handoff", branch)
                if source.name == "WORKFLOW.md":
                    self.assertRegex(branch, r"(?i)do not audit [^.]*report")
                    self.assertIn("independent QA barrier", branch)
                links = document_links(prose_lines(visible_markdown_lines(body)))
                self.assertIn(closeout, {(source.parent / link.raw.partition("#")[0]).resolve()
                                         for _, link in links if "://" not in link.raw})

        # 共享收口里的登记命令适用于实施验收，不能把独立审计报告再送去审核。
        body = closeout.read_text()

        def section(title):
            ranges = heading_ranges(body, (title,), outline=False, subtree=True)
            return " ".join("".join(body[start:end] for start, end in ranges).split())

        acceptance = section("Session closeout")
        for command in ("session-deliver", "session-review", "session-documents", "session-close"):
            self.assertIn("write " + command, acceptance)
        boundary = section("Verification evidence and delivery boundaries")
        self.assertRegex(boundary, r"(?i)read-only audits [^.]*not enter [^.]*implementation closeout")

    def test_workflow_python_examples_use_the_shared_runtime_selector(self) -> None:
        # 搜索真正被加载的角色/规则/Skill，避免安装脚本修好后某个低频模式仍
        # 指示 Agent 直接调用系统旧解释器。允许跨行空白，不依赖特定换行排版。
        sources = [* (PACK / "roles").glob("*.md"), * (PACK / "product").glob("*.md"),
                   * (PACK / "platforms/shared/skills").rglob("*.md")]
        for source in sources:
            with self.subTest(source=source.relative_to(PACK)):
                self.assertNotRegex(source.read_text(), r"\bpython3\s+(?:-B\s+)?agent_workflow/lib/\S+\.py")

    def test_native_bug_steps_do_not_unconditionally_dispatch_qa(self) -> None:
        for relative in ("product/WORKFLOW.md", "platforms/shared/skills/xy-workflow/SKILL.md"):
            with self.subTest(source=relative):
                # 从真正入口展开显式路由；未链接的修复步骤无法通过此断言。
                body = read_contract(PACK / relative)
                match = re.search(r"native_bug_fix:\n(?P<steps>.*?)```", body, re.DOTALL)
                self.assertIsNotNone(match)
                steps = re.findall(r"^\s+- (\S+)$", match["steps"], re.MULTILINE)
                self.assertNotIn("request_unified_qa", steps)
                self.assertEqual("assess_task_level_closeout", steps[-1])
                # 仍保留按等级进入既有 QA 的明确指令，不能为了省步骤整体取消 QA。
                after = " ".join(body[match.end():match.end() + 600].split())
                self.assertIn("Light", after)
                self.assertIn("Full", after)
                self.assertIn("`request_unified_qa`", after)

    def test_only_bound_work_can_dispatch_and_only_current_handoff_can_release(self) -> None:
        flow = shared.SharedWorkspaceTest()
        self.addCleanup(flow.doCleanups)
        flow.setUp()
        flow.approve()
        first = flow.reserve(contract=True)
        original = flow.guard()
        with self.assertRaises(TaskGraphError):
            flow.dispatch()
        with self.assertRaises(TaskGraphError):
            flow.cli("deliver")
        cancelled = dict(marker=first["marker"], evidence="Host declined creation before any work was sent")
        with self.assertRaises(TaskGraphError):
            flow.cli("abandon", release=dict(cancelled, marker="xy-" + "0" * 32))
        self.assertEqual(original, flow.guard())
        self.assertEqual("queued", flow.cli("abandon", release=cancelled)["status"])
        self.assertFalse(flow.guard())

        current = flow.reserve(contract=True)
        protected = flow.guard()
        self.assertNotEqual(first["marker"], current["marker"])
        self.assertNotEqual(original[0]["generation"], protected[0]["generation"])
        with self.assertRaises(TaskGraphError):
            flow.cli("abandon", release=cancelled)
        flow.spawn(current, current["task_name"], ready=False)
        with self.assertRaises(TaskGraphError):
            flow.cli("bind", agent=flow.agent, thread=flow.fixture.owner)
        self.assertEqual(protected, flow.guard())
        bound = flow.bind()
        text = flow.dispatch()["app_server_turn"]["input"][0]["text"]
        follow, = json.loads(text[text.index("["):])
        self.assertEqual(flow.agent, follow["target"])
        self.assertEqual(current["marker"], bound["marker"])
        self.assertIn(current["marker"], follow["message"])
        self.assertNotIn(first["marker"], follow["message"])
        for invalid in (cancelled, dict(marker=current["marker"], evidence="")):
            with self.subTest(release=invalid):
                with self.assertRaises(TaskGraphError):
                    flow.cli("stop", release=invalid)
                self.assertEqual(protected, flow.guard())
                self.assertEqual("writing", flow.cli("view")["tasks"][0]["status"])
        flow.delivered()

    def test_role_standards_paths_are_shallow_and_design_is_surface_scoped(self) -> None:
        backend = (PACK / "roles/xy-backend.md").read_text()
        self.assertNotIn("docs.standards_root/engineering", backend)
        self.assertIn("Use xy-code-standards/references/rules.md as the engineering baseline", backend)
        for role in ("xy-web", "xy-apple", "xy-android", "xy-desktop"):
            with self.subTest(role=role):
                body = " ".join((PACK / "roles" / f"{role}.md").read_text().split())
                self.assertIn("production_ui", body)
                self.assertIn("non_ui does not preload design rules", body)
                self.assertIn("xy-code-standards/references/rules.md", body)

    def test_document_noop_depends_on_unchanged_recorded_facts(self) -> None:
        for relative in ("product/WORKFLOW.md", "product/AGENT_SCHEMA.md",
                         "platforms/shared/skills/xy-workflow/SKILL.md"):
            with self.subTest(source=relative):
                body = " ".join(read_contract(PACK / relative).split())
                # 在依赖升级类别对应的同一句规则内要求条件，避免别处虽然提到评估，
                # 具体分支却仍无条件覆盖评估结果。
                match = re.search(r"dependency upgrades,.*?`change_type: none`(?P<condition>[^.]+)\.", body)
                self.assertIsNotNone(match)
                self.assertIn("only when", match["condition"])
                self.assertIn("unchanged", match["condition"])

    def test_fingerprint_refresh_does_not_itself_grant_or_revoke_user_intent(self) -> None:
        workflow = " ".join((PACK / "product/WORKFLOW.md").read_text().split())
        self.assertIn("not automatically another user confirmation", workflow)
        self.assertIn("retain the original user approval and scope", workflow)
        self.assertIn("The verifier never grants approval or judges semantic equivalence", workflow)
        self.assertIn("uncertain equivalence or material changes require", workflow)
