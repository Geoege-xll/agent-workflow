"""实现阶段切换为仅修改产品的回归，不执行 Agent 或真实业务写入。

行为测试证明既有调度字段支持正确替换后的任务、保留未受影响门禁，并拒绝
遗留原型依赖；安装测试证明完整规则抵达三端。自然语言输出顺序与用户意图
解释另由独立情境审查验证，不用字符串断言冒充宿主实际行为。
"""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

from tests.documents import test_design_standards_lifecycle as design_cases


PACK = Path(__file__).resolve().parents[2]


class ProductionOnlyRevisionTest(unittest.TestCase):
    def setUp(self) -> None:
        from tests.harness.qa.test_foundation_qa import working_root
        self.project = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(working_root(self.project))
        self.helper = design_cases.DesignStandardsLifecycleTest()

    def graph(self, *, required: bool = False) -> dict:
        """复用正式规范合同；不为直接产品修正虚构额外规范维护任务。"""
        payload = self.helper.fixture(production=True)
        payload["request_id"] = "visual-refresh"
        designer, writer = payload["tasks"]
        writer["depends_on"] = []
        writer["semantic_locks"] = []
        payload["tasks"] = [writer]
        writer["goal"] = "按用户明确要求修改实际界面，不同步原型"
        writer["input_contracts"] = ["当前用户明确选择直接修改产品；原型仅为历史参考"]
        if not required:
            return payload
        from tests.harness.task_graph.test_scheduler_boundaries import page_receipt, write_visual_page
        fingerprint = write_visual_page(self.project, "admin.html")
        designer.update(id="prototype", design_mode="prototype", state="BUILD_VERIFIED",
                        owned_paths=["docs/standards/prototype/admin.html"], blocks=["web"])
        for document in designer["controlled_document_access"]["documents"]:
            document["applies_to"] = designer["owned_paths"]
        writer["depends_on"] = ["prototype"]
        writer["ui_change"]["prototype_policy"] = "required"
        writer["ui_change"]["prototype_decision"]["selected_policy"] = "required"
        writer["ui_change"]["design_authority_refs"] = [{
            "kind": "prototype_contract", "authority_id": "admin",
            "path": "docs/standards/prototype/admin.html", "anchor": "contract",
            "content_fingerprint": fingerprint, "resolution_state": "resolved",
        }]
        writer["gates"].append("visual_approved:admin@" + fingerprint)
        writer["visual_approval"] = page_receipt(writer, payload["requirements_fingerprint"])
        payload["tasks"] = [designer, writer]
        return payload

    def test_replacement_is_ready_and_keeps_historical_policy_separate(self) -> None:
        previous = self.graph(required=True)
        historical = copy.deepcopy(previous)
        previous["approved_gates"].append(previous["tasks"][1]["gates"][-1])
        before = self.helper.invoke(previous, "ready")
        self.assertEqual({"ready": ["web"]}, json.loads(before.stdout), before.stderr)

        replacement = self.graph()
        replacement["requirements_fingerprint"] = "b" * 64
        decision = replacement["tasks"][0]["ui_change"]["prototype_decision"]
        decision.update(choice_ref="user:visual-refresh/production-only-revision",
                        requirement_fingerprint="b" * 64)
        current = self.helper.invoke(replacement, "ready")
        self.assertEqual(0, current.returncode, current.stderr)
        self.assertEqual({"ready": ["web"]}, json.loads(current.stdout))

        # 历史快照没有被伪造为新的用户批准；当前修正只需当前范围的生产 Writer。
        self.assertEqual("required", historical["tasks"][1]["ui_change"]["prototype_policy"])
        self.assertEqual(["web"], [task["id"] for task in replacement["tasks"]])
        waiting = self.helper.invoke(replacement, "qa-ready")
        self.assertEqual(0, waiting.returncode, waiting.stderr)
        self.assertFalse(json.loads(waiting.stdout)["qa_ready"])
        replacement["tasks"][0]["state"] = "BUILD_VERIFIED"
        ready = self.helper.invoke(replacement, "qa-ready")
        self.assertEqual(0, ready.returncode, ready.stderr)
        self.assertTrue(json.loads(ready.stdout)["qa_ready"], ready.stderr)

    def test_cutover_rejects_old_visual_authority_or_design_dependency(self) -> None:
        for defect in ("authority", "gate", "dependency"):
            with self.subTest(defect=defect):
                payload = self.graph()
                original = self.graph(required=True)
                writer = payload["tasks"][0]
                if defect == "authority":
                    writer["ui_change"]["design_authority_refs"] = original["tasks"][1]["ui_change"]["design_authority_refs"]
                elif defect == "gate":
                    writer["gates"] = original["tasks"][1]["gates"]
                else:
                    designer = original["tasks"][0]
                    writer["depends_on"] = [designer["id"]]
                    payload["tasks"].insert(0, designer)
                rejected = self.helper.invoke(payload, "ready")
                self.assertNotEqual(0, rejected.returncode)
                self.assertIn("waived_by_user", rejected.stderr)

    def test_production_only_does_not_waive_other_required_surface(self) -> None:
        payload = self.graph(required=True)
        unrelated = self.graph()["tasks"][0]
        unrelated.update(id="settings-fix", owned_paths=["apps/web/settings.ts"])
        unrelated["ui_change"]["affected_surfaces"] = ["settings"]
        unrelated["ui_change"]["prototype_decision"]["affected_surfaces"] = ["settings"]
        for document in unrelated["controlled_document_access"]["documents"]:
            document["applies_to"] = unrelated["owned_paths"]
        payload["tasks"].append(unrelated)
        # 同一快照内，明确跳过的独立表面可运行；没有批准的原型表面仍等待。
        result = self.helper.invoke(payload, "ready")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual({"ready": ["settings-fix"]}, json.loads(result.stdout))
        payload["approved_gates"].append(payload["tasks"][1]["gates"][-1])
        result = self.helper.invoke(payload, "ready")
        self.assertEqual({"ready": ["settings-fix", "web"]}, json.loads(result.stdout))

    def test_current_user_choice_scope_and_required_checks_remain_mandatory(self) -> None:
        for defect in ("missing-choice", "stale-requirement", "expanded-scope", "missing-ui-audit"):
            with self.subTest(defect=defect):
                payload = self.graph()
                writer = payload["tasks"][0]
                if defect == "missing-choice":
                    writer["ui_change"]["prototype_decision"] = None
                elif defect == "stale-requirement":
                    payload["requirements_fingerprint"] = "b" * 64
                elif defect == "expanded-scope":
                    writer["ui_change"]["affected_surfaces"].append("billing")
                else:
                    writer["audit_surfaces"].remove("accessibility")
                self.assertNotEqual(0, self.helper.invoke(payload).returncode)
        payload = self.graph()
        payload["approved_gates"] = []
        result = self.helper.invoke(payload, "ready")
        self.assertEqual({"ready": []}, json.loads(result.stdout))
