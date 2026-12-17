"""只在临时夹具验证记录工具；不接触真实项目、运行中任务或用户环境。"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from lib.harness.task_graph import records
from lib.harness.task_graph.cli import _execute
from tests.harness.task_graph.test_scheduler_boundaries import v2_graph, v2_task, with_builtin_standards


PACK = Path(__file__).resolve().parents[3]


def setUpModule():
    # 正式 runner 在已安装的包中启动。本模块及其 CLI 子进程检验源码树，
    # 不继承外层物理插件根和工程绑定；各反例仍显式传入待验证的来源。
    isolated = {key: value for key, value in os.environ.items() if not key.startswith("AGENT_WORKFLOW_")}
    unittest.enterModuleContext(patch.dict(os.environ, isolated, clear=True))


def graph():
    """真实使用原有规范、Writer 和请求级 QA 合同，不为测试放宽校验。"""
    document = {
        "mode": "full", "reason": "实现当前功能时遵守适用规范", "sections_or_queries": [],
        "content_fingerprint": "e" * 64, "applies_to": ["src/one"], "rule_ids": [],
    }
    return with_builtin_standards(v2_graph({
        "request_id": "request-1", "approved_gates": ["requirements_approved"],
        "active_paths": ["external/"], "active_semantic_locks": ["external-lock"], "capacity": 2,
        "standards_contract": {
            "index_path": "docs/STANDARDS.md", "root": "docs/standards", "index_fingerprint": "e" * 64,
            "required_engineering_rule_ids": ["eng-common-001"], "required_design_rule_ids": [],
            "leaves": [{"path": "docs/standards/GENERAL.md", "domain": "engineering",
                        "content_fingerprint": "e" * 64, "rule_ids": ["eng-common-001"]}],
            "protected_paths": [],
        },
        "tasks": [{
            "id": "api", "request_id": "request-1", "task_type": "writer", "role": "xy-backend",
            "surface_kind": "non_ui", "qa_scope": "request", "depends_on": [], "blocks": [],
            "gates": ["requirements_approved"], "owned_paths": ["src/one"], "semantic_locks": ["api"],
            "state": "DECLARED", "audit_surfaces": ["standards-conformance"],
            "goal": "实现当前模块已确认行为", "input_contracts": ["保留当前输入协议"],
            "acceptance_evidence": ["关键入口真实验证"],
            "verification_commands": ["project-scoped-build-and-smoke"],
            "output_contracts": ["可编译、可运行，并交独立 QA"],
            "controlled_document_access": {"adapter": "project.yaml", "documents": [
                {**copy.deepcopy(document), "path": "docs/STANDARDS.md"},
                {**copy.deepcopy(document), "path": "docs/standards/GENERAL.md", "rule_ids": ["eng-common-001"]},
            ]},
        }],
    }))


def isolated_graph(root: Path):
    """只构造原有隔离记录格式；对象 ID 是夹具数据，不冒充真实 Git／构建证据。"""
    source = graph()
    source["tasks"][0]["execution_workspace"] = {
        "root": str(root / "worker"), "base_revision": "a" * 40, "head_revision": None,
    }
    source["worktree_integrations"] = {"request-1": {
        "root": str(root / "integration"), "target_branch": "main", "target_base": "a" * 40,
        "head_revision": None, "verification": [],
    }}
    return source


class RecordUpdateTest(unittest.TestCase):
    def setUp(self):
        self.original = graph()
        self.assertEqual({"status": "valid"}, _execute("validate", self.original))

    def update(self, change, source=None, root=None):
        return records.update(source or self.original, change, root, lambda command, value: _execute(command, value, root=root))

    def test_approved_solution_and_previous_visual_gate_cannot_export_an_unfinished_prototype(self):
        from lib.harness.task_graph.cli import export_task_pack
        from tests.harness.integration.test_plugin_workflow_contract import visual_request
        from tests.harness.qa.test_foundation_qa import working_root
        project = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(working_root(project))
        graph, visual = visual_request("UI-Page", project)
        prototype, writer = graph["tasks"]
        writer.update(goal="实现订单交互", input_contracts=["当前原型"], output_contracts=["正式页面"],
                      acceptance_evidence=["交互核对"], verification_commands=["构建检查"])
        decision = {"id": "checkout", "content": "提交前显示确认步骤。"}
        from tests.harness.task_graph.test_scheduler_boundaries import page_receipt
        writer["visual_approval"] = page_receipt(writer, graph["requirements_fingerprint"])
        graph["approved_gates"].append(visual)
        prototype["state"] = "DECLARED"
        graph = self.update({"tasks": {"web": {"set": {"solution_decisions": [decision]}}}}, graph)
        graph = self.update({"approve_solutions": [{"request_id": writer["request_id"], "task_id": "web", **decision}]}, graph)
        self.assertNotIn("web", _execute("ready", graph)["ready"])
        with self.assertRaisesRegex(ValueError, "prerequisite delivery: prototype"):
            export_task_pack(graph, "web")
        graph["tasks"][0]["state"] = "BUILD_VERIFIED"
        # 领取成功已占用自己的锁，交接仍应成立，不能用第二次 ready 代替前置核对。
        graph = self.update({"tasks": {"web": {"set": {"state": "RUNNING"}}}}, graph)
        self.assertEqual("RUNNING", export_task_pack(graph, "web")["task"]["state"])

    def test_unapproved_foundation_stage_blocks_ordinary_feature_export_and_all_new_delivery_states(self):
        from lib.harness.task_graph.cli import export_task_pack
        from tests.harness.qa.test_foundation_qa import graph as foundation_graph
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            staged = foundation_graph(root)
            self.assertNotIn("feature", _execute("ready", staged, root=root)["ready"])
            with self.assertRaisesRegex(ValueError, "Foundation QA receipt"):
                export_task_pack(staged, "feature", root=root)
            for state in ("RUNNING", "QA", "QA_SCOPE_READY", "BUILD_VERIFIED"):
                with self.subTest(state=state), self.assertRaises(ValueError):
                    self.update({"tasks": {"feature": {"set": {"state": state}}}}, staged, root)

    def test_v2_rejects_old_or_inherited_context_and_module_drift(self):
        """版本/上下文声明是新合同边界，别名和模块根不能扩大精确写范围。"""
        for field, value in (("instance_policy", "reuse"), ("context_policy", "fork"),
                             ("module", "src/../outside"), ("module", "other")):
            source = copy.deepcopy(self.original)
            source["tasks"][0][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                _execute("validate", source)
        for version in (None, 1, True, "2"):
            source = copy.deepcopy(self.original)
            source["schema_version"] = version
            with self.subTest(version=version), self.assertRaisesRegex(ValueError, "schema_version"):
                _execute("validate", source)
        source = copy.deepcopy(self.original)
        other = v2_task({"id": "other", "request_id": "request-2", "task_type": "read_only",
                         "state": "DECLARED", "depends_on": [], "blocks": [], "gates": [],
                         "owned_paths": [], "semantic_locks": []})
        other.update(agent_alias=source["tasks"][0]["agent_alias"], role="xy-web")
        source["tasks"].append(other)
        with self.assertRaisesRegex(ValueError, "alias"):
            _execute("validate", source)

    def test_retirement_is_irreversible_blocks_execution_and_keeps_live_locks(self):
        """退役仅禁止调度；不能把仍可能运行的原生任务伪装为已结束并释放锁。"""
        running = self.update({"tasks": {"api": {"set": {"state": "RUNNING"}}}})
        retired = self.update({"tasks": {"api": {"set": {"agent_retired": True}}}}, running)
        self.assertEqual(running["active_paths"], retired["active_paths"])
        self.assertEqual(running["active_semantic_locks"], retired["active_semantic_locks"])
        with self.assertRaisesRegex(ValueError, "retired"):
            self.update({"tasks": {"api": {"set": {"agent_retired": False}}}}, retired)
        done = self.update({"tasks": {"api": {"set": {"state": "BUILD_VERIFIED"}}}}, retired)
        with self.assertRaisesRegex(ValueError, "retired"):
            self.update({"tasks": {"api": {"set": {"state": "RUNNING"}}}}, done)
        pending = self.update({"tasks": {"api": {"set": {"agent_retired": True}}}})
        self.assertEqual([], _execute("ready", pending)["ready"])

    def test_v2_general_is_only_a_project_supplement_and_full_cannot_waive_qa(self):
        """项目规则仍完整保留，但不能以GENERAL恢复schema 2已删除的内置底线替代。"""
        source = copy.deepcopy(self.original)
        source["standards_contract"]["leaves"] = [leaf for leaf in source["standards_contract"]["leaves"] if not leaf["path"].startswith("platforms/")]
        source["tasks"][0]["controlled_document_access"]["documents"] = [document for document in source["tasks"][0]["controlled_document_access"]["documents"] if not document["path"].startswith("platforms/")]
        with self.assertRaisesRegex(ValueError, "builtin engineering baseline"):
            _execute("validate", source)
        self.assertEqual({"status": "valid"}, _execute("validate", self.original))
        with self.assertRaisesRegex(ValueError, "cannot waive"):
            self.update({"tasks": {"api": {"set": {"handoff_assessment": {
                "independent_qa": "not_required", "documentation": "not_required", "reason": "范围很小",
            }}}}})

    def test_agent_binding_requires_observed_running_task_and_is_immutable(self):
        """原生身份只能补记到已运行任务；完成态引用可保留但不能换绑。"""
        reference = {"host": "codex", "agent_id": "/fixture/agent-a"}
        bind = {"tasks": {"api": {"set": {"agent_ref": reference}}}}
        self.assertNotIn("agent_ref", self.original["tasks"][0])
        with self.assertRaisesRegex(ValueError, "RUNNING|QA"):
            self.update(bind)
        with self.assertRaisesRegex(ValueError, "RUNNING|QA"):
            self.update({"tasks": {"api": {"set": {"state": "RUNNING", "agent_ref": reference}}}})
        running = self.update({"tasks": {"api": {"set": {"state": "RUNNING"}}}})
        bound = self.update(bind, running)
        self.assertEqual(reference, bound["tasks"][0]["agent_ref"])
        self.assertEqual(bound, self.update(bind, bound))
        completed = self.update({"tasks": {"api": {"set": {"state": "BUILD_VERIFIED"}}}}, bound)
        self.assertEqual(completed, self.update(bind, completed))
        for value in (None, {}, {"host": "codex", "agent_id": "/fixture/agent-b"},
                      {"host": "claude", "agent_id": reference["agent_id"]}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.update({"tasks": {"api": {"set": {"agent_ref": value}}}}, bound)
        with self.assertRaisesRegex(ValueError, "protected|unsupported"):
            self.update({"tasks": {"api": {"append": {"agent_ref": [reference]}}}}, running)

    def test_agent_reference_shape_and_active_identity_collision(self):
        """真实ID由PM核实；图拒绝不同任务共享同一宿主身份，包括历史记录。"""
        source = self.update({"tasks": {"api": {"set": {"state": "RUNNING"}}}})
        for reference in (None, [], {}, {"host": "other", "agent_id": "a"},
                          {"host": "codex", "agent_id": ""}, {"host": "codex", "agent_id": " a"},
                          {"host": "codex", "agent_id": "a\n"}, {"host": "codex", "agent_id": "a" * 257},
                          {"host": "codex", "agent_id": "a", "state": "idle"}):
            invalid = copy.deepcopy(source)
            invalid["tasks"][0]["agent_ref"] = reference
            with self.subTest(reference=reference), self.assertRaises(ValueError):
                _execute("validate", invalid)
        reference = {"host": "codex", "agent_id": "/fixture/agent-a"}
        source["tasks"][0]["agent_ref"] = reference
        source["tasks"].append(v2_task({"id": "read", "request_id": "request-1", "task_type": "read_only",
                                "state": "RUNNING", "depends_on": [], "blocks": [], "gates": [],
                                "owned_paths": [], "semantic_locks": []}))
        bind = {"tasks": {"read": {"set": {"agent_ref": reference}}}}
        with self.assertRaisesRegex(ValueError, "agent_ref.*tasks"):
            self.update(bind, source)
        source["tasks"][0]["state"] = "BUILD_VERIFIED"
        with self.assertRaisesRegex(ValueError, "agent_ref.*tasks"):
            self.update(bind, source)
        fresh = {"host": "codex", "agent_id": "/fixture/agent-new"}
        self.assertEqual(fresh, self.update({"tasks": {"read": {"set": {"agent_ref": fresh}}}}, source)["tasks"][1]["agent_ref"])
        # 历史任务引用不会自动授权一个尚未运行的新任务。
        source["tasks"][1]["state"] = "DECLARED"
        with self.assertRaisesRegex(ValueError, "RUNNING|QA"):
            self.update(bind, source)

    def test_explicit_qa_binding_preserves_existing_qa_barrier(self):
        source = copy.deepcopy(self.original)
        source["tasks"][0]["blocks"] = ["qa"]
        source["tasks"].append(v2_task({"id": "qa", "request_id": "request-1", "task_type": "qa",
                                "state": "DECLARED", "depends_on": ["api"], "blocks": [],
                                "gates": [], "owned_paths": [], "semantic_locks": []}))
        with self.assertRaisesRegex(ValueError, "QA barrier"):
            self.update({"tasks": {"qa": {"set": {"state": "QA"}}}}, source)
        source["tasks"][0]["state"] = "BUILD_VERIFIED"
        qa = self.update({"tasks": {"qa": {"set": {"state": "QA"}}}}, source)
        reference = {"host": "claude", "agent_id": "fixture-reviewer"}
        result = self.update({"tasks": {"qa": {"set": {"agent_ref": reference}}}}, qa)
        self.assertEqual(reference, result["tasks"][1]["agent_ref"])

    def test_state_updates_keep_external_locks_and_release_only_owned_locks(self):
        running = self.update({"tasks": {"api": {"set": {"state": "RUNNING"}}}, "capacity": 1})
        self.assertEqual(["external/", "src/one"], running["active_paths"])
        self.assertEqual(["api", "external-lock"], running["active_semantic_locks"])
        complete = self.update({"tasks": {"api": {"set": {"state": "BUILD_VERIFIED"}}}}, running)
        self.assertEqual(["external/"], complete["active_paths"])
        self.assertEqual(["external-lock"], complete["active_semantic_locks"])
        self.assertEqual("DECLARED", self.original["tasks"][0]["state"])
        self.assertEqual(self.original["tasks"][0]["verification_commands"], complete["tasks"][0]["verification_commands"])

    def test_scope_append_requires_explicit_complete_document_coverage(self):
        change = {"tasks": {"api": {"append": {"owned_paths": ["src/two"]}}}}
        with self.assertRaisesRegex(ValueError, "cover"):
            self.update(change)
        change["tasks"]["api"]["set"] = {"controlled_document_projection": self.original["tasks"][0]["controlled_document_projection"]}
        change["tasks"]["api"]["documents"] = {
            document["path"]: ["src/two"] for document in self.original["tasks"][0]["controlled_document_access"]["documents"]
        }
        updated = self.update(change)
        self.assertEqual(["src/one", "src/two"], updated["tasks"][0]["owned_paths"])
        self.assertEqual(updated, self.update(change, updated))

    def test_running_scope_and_lock_changes_cannot_claim_external_locks(self):
        running = self.update({"tasks": {"api": {"set": {"state": "RUNNING"}}}})
        for fields in ({"semantic_locks": ["external-lock"]}, {"owned_paths": ["external/new"]}):
            operation = {"append": fields}
            if "owned_paths" in fields:
                operation["documents"] = {
                    document["path"]: fields["owned_paths"] for document in self.original["tasks"][0]["controlled_document_access"]["documents"]
                }
            with self.subTest(fields=fields), self.assertRaisesRegex(ValueError, "blocked"):
                self.update({"tasks": {"api": operation}}, running)
        # 拒绝的补丁不修改原图；正常完成也只能释放原自有锁。
        completed = self.update({"tasks": {"api": {"set": {"state": "BUILD_VERIFIED"}}}}, running)
        self.assertEqual(["external-lock"], completed["active_semantic_locks"])
        allowed = self.update({"tasks": {"api": {"append": {"semantic_locks": ["new-own-lock"]}}}}, running)
        self.assertIn("new-own-lock", allowed["active_semantic_locks"])

    def test_qa_running_uses_existing_request_barrier_and_lock_checks(self):
        source = copy.deepcopy(self.original)
        source["tasks"][0]["blocks"] = ["qa"]
        source["tasks"].append(v2_task({
            "id": "qa", "request_id": "request-1", "task_type": "qa", "state": "DECLARED",
            "depends_on": ["api"], "blocks": [], "gates": [], "owned_paths": [], "semantic_locks": [],
        }))
        for state in ("RUNNING", "QA"):
            with self.subTest(state=state):
                source["tasks"][0]["state"] = "DECLARED"
                change = {"tasks": {"qa": {"set": {"state": state}}}}
                with self.assertRaisesRegex(ValueError, "QA barrier"):
                    self.update(change, source)
                source["tasks"][0]["state"] = "BUILD_VERIFIED"
                running = self.update(change, source)
                self.assertEqual("qa", running["tasks"][1]["task_type"])
                for field, value in (("semantic_locks", "external-lock"), ("owned_paths", "external/report")):
                    with self.subTest(field=field), self.assertRaisesRegex(ValueError, "blocked"):
                        self.update({"tasks": {"qa": {"append": {field: [value]}}}}, running)
                own = self.update({"tasks": {"qa": {"append": {
                    "semantic_locks": ["qa-review"], "owned_paths": ["qa-artifacts/"],
                }}}}, running)
                self.assertIn("qa-review", own["active_semantic_locks"])
                self.assertIn("qa-artifacts/", own["active_paths"])
                alternate = "QA" if state == "RUNNING" else "RUNNING"
                switched = self.update({"tasks": {"qa": {"set": {"state": alternate}}}}, own)
                self.assertEqual(own["active_paths"], switched["active_paths"])
                self.assertEqual(own["active_semantic_locks"], switched["active_semantic_locks"])
                # 锁释放独立于结论。正式 PASS 必须有原字节回执，单独的定向回归覆盖。
                with self.assertRaisesRegex(ValueError, "accept_request"):
                    self.update({"tasks": {"qa": {"set": {"state": "QA_PASSED"}}}}, switched)
                done = self.update({"tasks": {"qa": {"set": {"state": "DECLARED"}}}}, switched)
                self.assertEqual(["external/"], done["active_paths"])
                self.assertEqual(["external-lock"], done["active_semantic_locks"])

    def test_qa_readiness_does_not_replace_newly_unlocked_ready_tasks(self):
        source = copy.deepcopy(self.original)
        source["tasks"][0]["blocks"] = ["evidence", "read", "writer-b"]
        for task_id, kind in (("evidence", "evidence"), ("read", "read_only")):
            source["tasks"].append(v2_task({
                "id": task_id, "request_id": "request-1", "task_type": kind, "state": "DECLARED",
                "depends_on": ["api"], "blocks": [], "gates": [], "owned_paths": [], "semantic_locks": [],
            }))
        other = copy.deepcopy(self.original["tasks"][0])
        other.update(id="writer-b", request_id="request-b", depends_on=["api"],
                     owned_paths=["src/two"], semantic_locks=["api-b"])
        for document in other["controlled_document_access"]["documents"]:
            document["applies_to"] = ["src/two"]
        source["tasks"].append(other)
        updated = self.update({"tasks": {"api": {"set": {"state": "BUILD_VERIFIED"}}}, "capacity": 4}, source)
        self.assertTrue(_execute("qa-ready", updated)["qa_ready"])
        self.assertEqual(["evidence", "read", "writer-b"], _execute("ready", updated)["ready"])

    def test_scope_updates_keep_design_and_parallel_ownership_boundaries(self):
        with self.assertRaisesRegex(ValueError, "design"):
            self.update({"tasks": {"api": {"append": {"owned_paths": ["docs/standards/DESIGN_FOUNDATIONS.md"]}}}})
        other = copy.deepcopy(self.original["tasks"][0])
        other["id"] = "other"
        other["semantic_locks"] = ["other-lock"]
        other["owned_paths"] = ["src/two"]
        for doc in other["controlled_document_access"]["documents"]:
            doc["applies_to"] = ["src/two"]
        source = copy.deepcopy(self.original)
        source["tasks"].append(other)
        change = {"tasks": {"api": {
            "append": {"owned_paths": ["src/two"]},
            "documents": {document["path"]: ["src/two"] for document in self.original["tasks"][0]["controlled_document_access"]["documents"]},
        }}}
        with self.assertRaisesRegex(ValueError, "overlapping"):
            self.update(change, source)

    def test_approval_changes_and_false_qa_state_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "supports only"):
            self.update({"approved_gates": ["requirements_approved"]})
        for field in ("role", "gates", "qa_scope", "depends_on", "id"):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "protected"):
                self.update({"tasks": {"api": {"set": {field: []}}}})
        with self.assertRaisesRegex(ValueError, "QA_PASSED"):
            self.update({"tasks": {"api": {"set": {"state": "QA_PASSED"}}}})
        without_approval = copy.deepcopy(self.original)
        without_approval["approved_gates"] = []
        with self.assertRaisesRegex(ValueError, "blocked"):
            self.update({"tasks": {"api": {"set": {"state": "RUNNING"}}}}, without_approval)

    def test_completed_scope_change_does_not_reuse_old_completion(self):
        complete = self.update({"tasks": {"api": {"set": {"state": "BUILD_VERIFIED"}}}})
        change = {"tasks": {"api": {"append": {"verification_commands": ["new-target-build"]}}}}
        with self.assertRaisesRegex(ValueError, "pending state"):
            self.update(change, complete)
        change["tasks"]["api"]["set"] = {"state": "DECLARED"}
        self.assertEqual("DECLARED", self.update(change, complete)["tasks"][0]["state"])

    def test_completed_input_output_and_document_contract_changes_need_pending_state(self):
        complete = self.update({"tasks": {"api": {"set": {"state": "BUILD_VERIFIED"}}}})
        document = copy.deepcopy(complete["tasks"][0]["controlled_document_access"])
        document["documents"][0].update(mode="targeted", sections_or_queries=["新增适用规范章节"])
        for field, value in (("input_contracts", ["新的输入行为"]),
                             ("output_contracts", ["离线模式必须可运行"]),
                             ("semantic_locks", ["new-contract"]),
                             ("controlled_document_access", document)):
            with self.subTest(field=field):
                change = {"tasks": {"api": {"set": {field: value}}}}
                with self.assertRaisesRegex(ValueError, "pending state"):
                    self.update(change, complete)
                change["tasks"]["api"]["set"].update(state="DECLARED",
                    controlled_document_projection=complete["tasks"][0]["controlled_document_projection"])
                self.assertEqual("DECLARED", self.update(change, complete)["tasks"][0]["state"])
        # 添加真实结果的引用不是新增功能合同，不强制重编译，更不自动授权 QA PASS。
        evidenced = self.update({"tasks": {"api": {"set": {"acceptance_evidence": ["existing-build.log"]}}}}, complete)
        self.assertEqual("BUILD_VERIFIED", evidenced["tasks"][0]["state"])

    def test_completed_document_reason_only_update_preserves_evidence_and_completion(self):
        source = copy.deepcopy(self.original)
        source["tasks"][0].update(state="BUILD_VERIFIED", input_contracts=["existing-before-content-and-build.log"])
        document = copy.deepcopy(source["tasks"][0]["controlled_document_access"])
        document["documents"][0]["reason"] = "澄清读取用途；规则和功能要求均未改变"
        change = {"tasks": {"api": {"set": {"controlled_document_access": document}}}}
        updated = self.update(change, source)
        self.assertEqual("BUILD_VERIFIED", updated["tasks"][0]["state"])
        for field in ("input_contracts", "output_contracts", "verification_commands"):
            self.assertEqual(source["tasks"][0][field], updated["tasks"][0][field])
        self.assertEqual(source["standards_contract"], updated["standards_contract"])
        self.assertEqual(updated, self.update(change, updated))
        # 说明性例外不允许同时改变真实功能输入并继续使用旧完成态。
        change["tasks"]["api"]["set"]["output_contracts"] = ["新的业务行为"]
        with self.assertRaisesRegex(ValueError, "pending state"):
            self.update(change, source)

    def test_worktree_completion_and_integration_updates_keep_original_qa_barrier(self):
        with tempfile.TemporaryDirectory(prefix="workflow-record-head-") as raw:
            source = isolated_graph(Path(raw).resolve())
            running = self.update({"tasks": {"api": {"set": {"state": "RUNNING"}}}}, source)
            completed = self.update({"tasks": {"api": {
                "checkpoint": "b" * 40, "set": {"state": "BUILD_VERIFIED"},
            }}}, running)
            self.assertEqual("b" * 40, completed["tasks"][0]["execution_workspace"]["head_revision"])
            self.assertFalse(_execute("qa-ready", completed)["qa_ready"])
            check = {"command": "actual-selected-build-and-smoke", "exit_code": 0,
                     "log_ref": "fixture:existing-log", "head_revision": "c" * 40}
            integrated = self.update({"integrations": {"request-1": {
                "head_revision": "c" * 40, "verification": [check],
            }}}, completed)
            self.assertTrue(_execute("qa-ready", integrated)["qa_ready"])
            self.assertEqual("BUILD_VERIFIED", integrated["tasks"][0]["state"])
            self.assertEqual(source["approved_gates"], integrated["approved_gates"])
            # 新组合 head 不能自动改绑旧验证或变成新的 QA PASS。
            stale = self.update({"integrations": {"request-1": {"head_revision": "d" * 40}}}, integrated)
            self.assertEqual([check], stale["worktree_integrations"]["request-1"]["verification"])
            self.assertFalse(_execute("qa-ready", stale)["qa_ready"])
            failed = self.update({"integrations": {"request-1": {
                "verification": [{**check, "head_revision": "d" * 40, "exit_code": 1}],
            }}}, stale)
            self.assertFalse(_execute("qa-ready", failed)["qa_ready"])
            for name in ("root", "base_revision"):
                self.assertEqual(source["tasks"][0]["execution_workspace"][name],
                                 integrated["tasks"][0]["execution_workspace"][name])
            for name in ("root", "target_branch", "target_base"):
                self.assertEqual(source["worktree_integrations"]["request-1"][name],
                                 integrated["worktree_integrations"]["request-1"][name])

    def test_worktree_record_operations_reject_identity_changes_and_invalid_evidence(self):
        with tempfile.TemporaryDirectory(prefix="workflow-record-guard-") as raw:
            source = isolated_graph(Path(raw).resolve())
            before = copy.deepcopy(source)
            invalid = [
                {"tasks": {"api": {"checkpoint": "short-head"}}},
                {"tasks": {"api": {"checkpoint": {"root": "/other"}}}},
                {"tasks": {"api": {"set": {"execution_workspace": {}}}}},
                {"tasks": {"api": {"checkpoint": None, "set": {"state": "BUILD_VERIFIED"}}}},
                {"integrations": {"unknown": {"head_revision": "b" * 40}}},
                {"integrations": {"request-1": {"head_revision": "short-head"}}},
                {"integrations": {"request-1": {"verification": [{
                    "command": "build", "exit_code": True, "log_ref": "fixture:log", "head_revision": "c" * 40,
                }]}}},
            ]
            for field in ("root", "target_branch", "target_base"):
                invalid.append({"integrations": {"request-1": {field: "replacement"}}})
            for change in invalid:
                with self.subTest(change=change), self.assertRaises(ValueError):
                    self.update(change, source)
                self.assertEqual(before, source)
            with self.assertRaisesRegex(ValueError, "existing execution_workspace"):
                self.update({"tasks": {"api": {"checkpoint": "b" * 40}}})

    def test_refresh_selected_plan_reference_does_not_reset_build_or_adopt_standards(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw).resolve()
            (root / "plan.md").write_text("新的恢复检查点，不改变实现输入。", encoding="utf-8")
            source = copy.deepcopy(self.original)
            source["tasks"][0]["state"] = "BUILD_VERIFIED"
            source["tasks"][0]["controlled_document_access"]["documents"].append({
                **copy.deepcopy(source["tasks"][0]["controlled_document_access"]["documents"][0]), "path": "plan.md",
            })
            updated = self.update({"refresh_documents": ["plan.md"]}, source, root)
            self.assertEqual("BUILD_VERIFIED", updated["tasks"][0]["state"])
            self.assertEqual(source["standards_contract"], updated["standards_contract"])
            self.assertEqual(records.digest((root / "plan.md").read_bytes()), updated["tasks"][0]["controlled_document_access"]["documents"][-1]["content_fingerprint"])


class RecordPublicationTest(unittest.TestCase):
    def test_noop_stale_fingerprint_and_original_permissions(self):
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw).resolve() / "graph.json"
            path.write_bytes(b"old\n")
            path.chmod(0o640)
            info = path.stat()
            self.assertFalse(records.publish(path, b"old\n", records.digest(b"old\n")))
            self.assertEqual((info.st_ino, info.st_mtime_ns), (path.stat().st_ino, path.stat().st_mtime_ns))
            with self.assertRaisesRegex(ValueError, "fingerprint changed"):
                records.publish(path, b"new\n", "0" * 64)
            self.assertTrue(records.publish(path, b"new\n", records.digest(b"old\n")))
            self.assertEqual(0o640, stat.S_IMODE(path.stat().st_mode))

    def test_detected_external_edit_is_preserved_without_backup_or_lock_files(self):
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw).resolve() / "graph.json"
            path.write_bytes(b"old\n")
            fsync = os.fsync

            def edit_after_temporary_write(descriptor):
                fsync(descriptor)
                path.write_bytes(b"concurrent edit\n")

            with patch.object(records.os, "fsync", side_effect=edit_after_temporary_write):
                with self.assertRaisesRegex(ValueError, "changed before publication"):
                    records.publish(path, b"new\n", records.digest(b"old\n"))
            self.assertEqual(b"concurrent edit\n", path.read_bytes())
            self.assertEqual([path], list(path.parent.iterdir()))

    def test_atomic_replace_readers_and_failed_publication_keep_complete_graph(self):
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw).resolve() / "graph.json"
            path.write_bytes(b"old\n")
            replace = os.replace

            def observe(source, destination):
                self.assertEqual(b"old\n", records.read_record(path))
                self.assertEqual(1, path.stat().st_nlink)
                replace(source, destination)
                self.assertEqual(b"new\n", records.read_record(path))
                self.assertEqual(1, path.stat().st_nlink)

            with patch.object(records.os, "replace", side_effect=observe):
                self.assertTrue(records.publish(path, b"new\n", records.digest(b"old\n")))
            with patch.object(records.os, "replace", side_effect=OSError("interrupted before replacement")):
                with self.assertRaisesRegex(OSError, "interrupted"):
                    records.publish(path, b"later\n", records.digest(b"new\n"))
            self.assertEqual(b"new\n", records.read_record(path))
            self.assertEqual([path], list(path.parent.iterdir()))

    def test_cooperative_writer_lock_fails_closed_without_changing_graph(self):
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw).resolve() / "graph.json"
            path.write_bytes(b"old\n")
            with records._publication_lock(path):
                with self.assertRaisesRegex(ValueError, "busy or advisory locking"):
                    records.publish(path, b"new\n", records.digest(b"old\n"))
            self.assertEqual(b"old\n", path.read_bytes())
            self.assertEqual([path], list(path.parent.iterdir()))

    def test_link_targets_are_never_overwritten(self):
        for hard in (False, True):
            with self.subTest(hard=hard), tempfile.TemporaryDirectory() as raw:
                root = Path(raw).resolve()
                source = root / "source.json"
                source.write_bytes(b"private\n")
                target = root / "graph.json"
                os.link(source, target) if hard else target.symlink_to(source)
                with self.assertRaisesRegex(ValueError, "single-link"):
                    records.publish(target, b"new\n", records.digest(b"private\n"))
                self.assertEqual(b"private\n", source.read_bytes())


class RecordCliTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="workflow-records-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.source = self.root / "graph.json"
        self.source.write_text(json.dumps(graph(), ensure_ascii=False), encoding="utf-8")

    def invoke(self, *args, input=None, env=None, runtime=PACK):
        return subprocess.run(["bash", str(runtime / "lib/python_runtime.sh"), "-X", "utf8",
                               str(runtime / "lib/task_graph_cli.py"), *map(str, args)],
                              input=input, text=True, capture_output=True, check=False, timeout=15, env=env)

    def historical_qa_fixture(self, *, supplemental=False):
        from lib.delivery.qa_handoff_cli import _compose_receipt
        from lib.delivery.worktree_cli import git, head, scope
        from lib.harness.dispatch import task_pool
        from lib.harness.task_graph.cli import export_task_pack
        from tests.harness.qa.test_foundation_qa import graph as qa_graph, handoff, working_root

        state = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="historical-qa-state-"))).resolve()
        self.enterContext(patch.dict(os.environ, {"AWF_TASK_POOL_STATE_HOME": str(state)}))
        self.enterContext(working_root(self.root))
        source = qa_graph(self.root)
        source["tasks"][1]["state"] = "BUILD_VERIFIED"
        qa = source["tasks"][2]
        qa.pop("foundation_task_id")
        git(self.root, "init", "-b", "main")
        git(self.root, "config", "user.name", "QA Recovery Fixture")
        git(self.root, "config", "user.email", "fixture@example.invalid")
        git(self.root, "commit", "--allow-empty", "-m", "fixture baseline")
        base = head(self.root)
        git(self.root, "add", "--", "src")
        git(self.root, "commit", "-m", "fixture reviewed bytes")
        freeze = {"tasks": {"qa": {"freeze_qa_scope": {"repositories": [scope(self.root, base, head(self.root))]}}}}
        original = records.update(source, freeze, self.root, lambda cmd, value: _execute(cmd, value, root=self.root))
        self.source.write_text(json.dumps(original), encoding="utf-8")
        pm_id = "codex:fixture-parent"
        old_sha = records.digest(self.source.read_bytes())
        target = {"record": str(self.source), "request_id": qa["request_id"], "task_id": "qa"}
        task_pool.register(self.root, pm_id, str(self.source), old_sha, None)
        claimed = task_pool.operate(self.root, pm_id, "claim", {
            "configured_subagents": 2, "configured_writers": 1, "host_available_subagents": 2,
        }, target=target, expected=old_sha)
        reviewer = {"host": "codex", "agent_id": "/root/fixture_qa"}
        task_pool.bind(self.root, pm_id, claimed, reviewer)
        if supplemental:
            self.register_historical_supplement(pm_id, qa["request_id"])
            git(self.root, "add", "--", "src/extra.py")
            git(self.root, "commit", "-m", "fixture supplemental bytes")
            response = self.historical_update(
                {"freeze_qa_scope": {"repositories": [scope(self.root, base, head(self.root))]}})
            self.assertEqual(0, response.returncode, response.stderr)
        started = records.decode(self.source.read_bytes())
        pack = export_task_pack(started, "qa", root=self.root, require_current_qa=True, record_path=self.source)
        pack_ref = self.write_historical_source("bound-pack", pack)
        passed = handoff(pack, Path(pack_ref["path"]).read_bytes())
        coverage = passed["standards_policy_coverage"]
        decisions = {"task_pack_sha256": pack_ref["sha256"], "audit_result": "FAIL",
                     "review_method": passed["review_method"], "skill_evidence": passed["skill_evidence"],
                     "review_details": {"findings": [{"severity": "P1", "blocking": True,
                          "detail": "Feature output disagrees with the frozen fixture",
                          "evidence_refs": ["diff:feature"], "owner_role": "xy-web", "next_step": "Correct the feature"}],
                          "verification": []},
                     "path_groups": [{"paths": [row["path"]], "rule_ids": row["applicable_rule_ids"],
                                      "reason": row["reason"]} for row in coverage["path_checks"]],
                     "rule_groups": [{"rule_ids": [row["rule_id"]], "disposition": "pass",
                                      "evidence_refs": row["evidence_refs"]} for row in coverage["rule_checks"]]}
        failed = _compose_receipt(decisions, pack, passed["handoff_ref"])
        native = {"schemaVersion": 1, "thread": {"id": "fixture-native-qa", "status": {"type": "notLoaded"}},
                  "page": {"order": "newest_first"}, "turns": [{"id": "fixture-turn", "status": "completed", "error": None,
                      "items": [{"type": "agentMessage", "phase": "final_answer",
                                 "text": f"Review completed.\n\n```json\n{json.dumps(decisions)}\n```"}]}]}
        meta = {"type": "session_meta", "payload": {"id": "fixture-native-qa", "agent_path": reviewer["agent_id"],
                "source": {"subagent": {"thread_spawn": {"parent_thread_id": "fixture-parent", "depth": 1,
                                                          "agent_path": reviewer["agent_id"]}}}}}
        operation = {"pm_id": pm_id, "request_id": qa["request_id"], "task_pack": pack_ref,
                     "handoff": self.write_historical_source("reviewer-fail", failed),
                     "completion": self.write_historical_source("native-thread", native),
                     "codex_agent_evidence": self.write_historical_source("native-agent", meta)}
        return started, pack, native, passed, operation

    def register_historical_supplement(self, pm_id, request_id):
        from lib.harness.dispatch import task_pool
        from tests.harness.task_graph.test_task_graph import _builtin_standards_payload

        side_path = self.root / "supplemental.json"
        extra = "src/extra.py"
        contents = b"supplemental fixture output\n"
        (self.root / extra).write_bytes(contents)
        side = _builtin_standards_payload()
        side["request_id"] = request_id
        writer = side["tasks"][0]
        writer.update(id="extra", request_id=request_id, agent_alias="fixture-extra", owned_paths=[extra],
                      goal="Verify supplemental fixture", input_contracts=["Approved supplemental scope"],
                      output_contracts=["Runnable supplemental output"], verification_commands=["build-and-smoke"],
                      acceptance_evidence=[])
        for document in writer["controlled_document_access"]["documents"]:
            document["applies_to"] = [extra]
        side_path.write_text(json.dumps(side), encoding="utf-8")
        original = records.digest(side_path.read_bytes())
        target = {"record": str(side_path), "request_id": request_id, "task_id": writer["id"]}
        task_pool.register(self.root, pm_id, str(side_path), original, None)
        claimed = task_pool.operate(self.root, pm_id, "claim", {
            "configured_subagents": 2, "configured_writers": 1, "host_available_subagents": 2,
        }, target=target, expected=original)
        identity = {"host": "codex", "agent_id": "fixture-supplemental-writer"}
        task_pool.bind(self.root, pm_id, claimed, identity)
        claimed_writer, = records.decode(side_path.read_bytes())["tasks"]
        slot = Path(records.scratch_workspace(self.root, request_id)["scratch_dir"])
        self.addCleanup(shutil.rmtree, slot)
        output = slot / "supplemental-build.log"
        output.write_bytes(b"fixture build output\n")
        receipt = slot / "supplemental-build.json"
        receipt.write_text(json.dumps({"schema_version": 1, "request_id": request_id, "task_id": writer["id"],
            "agent_ref": identity, "revision": None, "claim_basis_sha256": claimed_writer["claim_basis_sha256"],
            "files": {extra: records.digest(contents)},
            "checks": [{"command": "build-and-smoke", "exit_code": 0,
                        "output": {"path": str(output), "sha256": records.digest(output.read_bytes())}}]}),
            encoding="utf-8")
        evidence = {"path": str(receipt), "sha256": records.digest(receipt.read_bytes())}
        result = self.invoke("update", "--root", self.root, "--input", side_path, "--patch", "-",
                             "--expect-sha256", records.digest(side_path.read_bytes()),
                             input=json.dumps({"tasks": {writer["id"]: {"set": {"state": "BUILD_VERIFIED"},
                                 "append": {"acceptance_evidence": ["Build verification receipt: " + json.dumps(evidence)]}}}}))
        self.assertEqual(0, result.returncode, result.stderr)

    def write_historical_source(self, name, body):
        path = self.root / f"{name}.json"
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        path.write_bytes(data)
        return {"path": str(path), "sha256": records.digest(data)}

    def historical_update(self, operation, expected=None, *, runtime=PACK, source=None):
        source = self.source if source is None else source
        return self.invoke("update", "--root", self.root, "--input", source, "--patch", "-", "--expect-sha256",
                           expected or records.digest(source.read_bytes()), runtime=runtime,
                           input=json.dumps({"tasks": {"qa": operation}}))

    def test_recover_historical_fail_releases_only_record_occupancy_and_retains_original_evidence(self):
        from lib.harness.dispatch import task_pool
        from lib.harness.qa.foundation import HISTORICAL_FAIL_PREFIX, current_request_receipt

        started, pack, _, _, proof = self.historical_qa_fixture()
        original = self.source.read_bytes()
        current = self.historical_update({"recover_historical_fail": proof})
        self.assertEqual(2, current.returncode, current.stderr)
        self.assertIn("ordinary result path", current.stderr)
        (self.root / "src/feature.py").write_bytes(b"later candidate")
        failure = self.historical_update({"set": {"state": "FAILED"}})
        self.assertEqual(2, failure.returncode, failure.stderr)
        self.assertIn("PM-frozen QA scope is stale", failure.stderr)
        self.assertEqual(original, self.source.read_bytes())
        actual = self.historical_update({"recover_historical_fail": proof})
        self.assertEqual(0, actual.returncode, actual.stderr)
        settled = records.decode(self.source.read_bytes())
        qa = settled["tasks"][2]
        reference = qa["acceptance_evidence"][-1]
        self.assertTrue(reference.startswith(HISTORICAL_FAIL_PREFIX))
        receipt = records.decode(reference[len(HISTORICAL_FAIL_PREFIX):])
        self.assertEqual("fixture-turn", receipt["native_turn_id"])
        self.assertEqual(records.digest(original), receipt["original_graph_sha256"])
        self.assertEqual(pack["qa_checkpoint_fingerprint"], receipt["checkpoint_fingerprint"])
        self.assertEqual("FAILED", qa["state"])
        self.assertEqual(started["tasks"][2]["agent_ref"], qa["agent_ref"])
        self.assertEqual(started["tasks"][2]["qa_scope_ref"], qa["qa_scope_ref"])
        self.assertEqual(started["tasks"][2]["qa_scope_fingerprint"], qa["qa_scope_fingerprint"])
        self.assertEqual(started["tasks"][:2], settled["tasks"][:2])
        self.assertFalse(current_request_receipt(settled, qa, root=self.root, record_path=self.source))
        self.assertFalse({"request_receipt", "qa_failed_pack_fingerprint", "qa_result_scope", "agent_retired"} & qa.keys())
        registered = task_pool.registered_tasks(self.root, proof["pm_id"])
        self.assertEqual("FAILED", next(row.task["state"] for row in registered if row.task["id"] == "qa"))
        settled_bytes = self.source.read_bytes()
        self.assertEqual(2, self.historical_update({"recover_historical_fail": proof}).returncode)
        self.assertEqual(settled_bytes, self.source.read_bytes())

    def test_recover_historical_fail_rejects_unattributed_or_nonexclusive_evidence_and_stale_cas(self):
        _, pack, native, passed, proof = self.historical_qa_fixture()
        (self.root / "src/feature.py").write_bytes(b"later candidate")
        original = self.source.read_bytes()
        hostile_native = copy.deepcopy(native)
        hostile_native["thread"]["id"] = "other-reviewer"
        active_native = copy.deepcopy(native)
        active_native["thread"]["status"] = {"type": "active", "activeFlags": []}
        later_turn = copy.deepcopy(native)
        later_turn["turns"].insert(0, {"id": "later-turn", "status": "inProgress", "items": []})
        unlinked = copy.deepcopy(native)
        unlinked["turns"][0]["items"][0]["text"] = "A different result was returned"
        for label, change, error in (
                ("wrong-request", {"request_id": "other-request"}, "original Codex Full Reviewer"),
                ("wrong-pm", {"pm_id": "codex:other-pm"}, "original Codex thread"),
                ("native-identity", {"completion": self.write_historical_source("wrong-native", hostile_native)}, "original Codex thread"),
                ("native-active", {"completion": self.write_historical_source("active-native", active_native)}, "original Codex thread"),
                ("later-turn", {"completion": self.write_historical_source("later-turn", later_turn)}, "latest completed Codex turn"),
                ("unlinked-result", {"completion": self.write_historical_source("unlinked-native", unlinked)}, "exact historical QA handoff"),
                ("PASS", {"handoff": self.write_historical_source("wrong-pass", passed)}, "requires FAIL"),
                ("self-evidence", {"completion": {"path": str(self.source), "sha256": records.digest(original)}}, "physically independent"),
                ("pack-content", {"task_pack": self.write_historical_source("wrong-pack", {**pack, "approved_gates": []})},
                 "identity or original-byte")):
            with self.subTest(label=label):
                response = self.historical_update({"recover_historical_fail": {**proof, **change}})
                self.assertEqual(2, response.returncode, response.stderr)
                self.assertIn(error, response.stderr)
                self.assertEqual(original, self.source.read_bytes())
        stale = self.historical_update({"recover_historical_fail": proof}, "0" * 64)
        self.assertIn("fingerprint differs", stale.stderr)
        mixed = self.historical_update({"recover_historical_fail": proof, "set": {"state": "QA_PASSED"}})
        self.assertIn("only operation", mixed.stderr)
        self.assertEqual(original, self.source.read_bytes())

    def historical_catalog_drift(self, passed):
        from lib.documents.standard_paths import BUILTIN_STANDARD_SOURCES

        # 子进程从自己的物理源包读内置规范，仅在隔离夹具内改变规则正文。
        runtime = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="historical-qa-runtime-"))).resolve()
        shutil.copytree(PACK / "lib", runtime / "lib", ignore=shutil.ignore_patterns("__pycache__"))
        (runtime / "packaging").mkdir()
        shutil.copyfile(PACK / "packaging/build_plugin.py", runtime / "packaging/build_plugin.py")
        for relative in BUILTIN_STANDARD_SOURCES:
            target = runtime / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(PACK / relative, target)
        checked_rule = next(row for row in passed["standards_policy_coverage"]["rule_checks"]
                            if row["domain"] == "engineering")
        source_path = checked_rule["source_path"]
        old_body = (runtime / source_path).read_bytes()
        severity = checked_rule["severity"]
        rule = checked_rule["rule_id"]
        new_severity = "advisory" if severity == "hard" else "hard"
        updated_body = old_body.replace(f"[{rule}] [{severity}]".encode(), f"[{rule}] [{new_severity}]".encode(), 1)
        self.assertNotEqual(old_body, updated_body)
        (runtime / source_path).write_bytes(updated_body)
        old_file = self.root / "original-engineering-rules.md"
        old_file.write_bytes(old_body)
        authority = {"path": str(old_file), "sha256": records.digest(old_body)}
        return runtime, source_path, old_file, old_body, updated_body, authority

    def test_historical_fail_requires_exact_original_authority_across_builtin_catalog_drift(self):
        from lib.harness.qa.foundation import HISTORICAL_FAIL_PREFIX

        started, pack, native, passed, proof = self.historical_qa_fixture()
        original = self.source.read_bytes()
        runtime, source_path, old_file, old_body, updated_body, authority = self.historical_catalog_drift(passed)
        proof_with_catalog = {**proof, "standards_sources": {source_path: authority}}

        for response in (
                self.invoke("validate", "--input", self.source, runtime=runtime),
                self.historical_update({"set": {"state": "FAILED"}}, runtime=runtime),
                self.historical_update({"recover_historical_fail": proof}, runtime=runtime),
                subprocess.run([sys.executable, "-B", str(runtime / "lib/delivery/qa_handoff_cli.py"), "validate",
                                "--input", proof["handoff"]["path"], "--task-pack", proof["task_pack"]["path"]],
                               capture_output=True, text=True, check=False, timeout=15)):
            self.assertEqual(2, response.returncode, response.stderr)
            self.assertIn("builtin standards fingerprint is stale", response.stderr)
        self.assertEqual(original, self.source.read_bytes())

        old_file.write_bytes(updated_body)
        changed_file = self.historical_update({"recover_historical_fail": proof_with_catalog}, runtime=runtime)
        self.assertEqual(2, changed_file.returncode, changed_file.stderr)
        self.assertIn("standards source fingerprint changed", changed_file.stderr)
        current_authority = {**authority, "sha256": records.digest(updated_body)}
        changed_fingerprint = self.historical_update({"recover_historical_fail": {
            **proof, "standards_sources": {source_path: current_authority}}}, runtime=runtime)
        self.assertEqual(2, changed_fingerprint.returncode, changed_fingerprint.stderr)
        self.assertIn("do not match the original frozen leaf", changed_fingerprint.stderr)
        old_file.write_bytes(old_body)

        copied_graph = self.root / "unregistered-copy.json"
        copied_graph.write_bytes(original)
        unregistered = self.historical_update({"recover_historical_fail": proof_with_catalog},
                                              runtime=runtime, source=copied_graph)
        self.assertEqual(2, unregistered.returncode, unregistered.stderr)
        self.assertIn("not registered", unregistered.stderr)
        different_graph = copy.deepcopy(started)
        different_graph["tasks"][2]["goal"] = "Review a different task contract"
        different_graph_bytes = json.dumps(different_graph).encode()
        self.source.write_bytes(different_graph_bytes)
        changed_graph = self.historical_update({"recover_historical_fail": proof_with_catalog}, runtime=runtime)
        self.assertEqual(2, changed_graph.returncode, changed_graph.stderr)
        self.assertIn("differs from the original frozen Reviewer contract", changed_graph.stderr)
        self.assertEqual(different_graph_bytes, self.source.read_bytes())
        self.source.write_bytes(original)

        changed_receipt = records.decode(Path(proof["handoff"]["path"]).read_bytes())
        changed_receipt["review_details"]["findings"][0]["detail"] += " and an invented observation"
        changed_native = copy.deepcopy(native)
        changed_native["thread"]["id"] = "other-reviewer"
        for field, evidence, expected_error in (
                ("handoff", changed_receipt, "exact historical QA handoff"),
                ("completion", changed_native, "original Codex thread")):
            with self.subTest(field=field):
                response = self.historical_update({"recover_historical_fail": {
                    **proof_with_catalog, field: self.write_historical_source(f"changed-{field}", evidence)}},
                    runtime=runtime)
                self.assertEqual(2, response.returncode, response.stderr)
                self.assertIn(expected_error, response.stderr)
                self.assertEqual(original, self.source.read_bytes())

        response = self.historical_update({"recover_historical_fail": proof_with_catalog}, runtime=runtime)
        self.assertEqual(0, response.returncode, response.stderr)
        settled = records.decode(self.source.read_bytes())
        qa = settled["tasks"][2]
        self.assertEqual("FAILED", qa["state"])
        self.assertEqual(started["tasks"][:2], settled["tasks"][:2])
        self.assertEqual(started["standards_contract"], settled["standards_contract"])
        receipt = records.decode(qa["acceptance_evidence"][-1][len(HISTORICAL_FAIL_PREFIX):])
        self.assertEqual(proof_with_catalog["standards_sources"], receipt["standards_sources"])
        self.assertEqual(records.digest(original), receipt["original_graph_sha256"])
        self.assertEqual(pack["qa_checkpoint_fingerprint"], receipt["checkpoint_fingerprint"])
        ordinary = self.invoke("validate", "--input", self.source, runtime=runtime)
        self.assertEqual(2, ordinary.returncode, ordinary.stderr)
        self.assertIn("builtin standards fingerprint is stale", ordinary.stderr)

    def test_historical_fail_rechecks_exact_registered_supplemental_writer_across_catalog_drift(self):
        from lib.harness.dispatch import task_pool
        from lib.harness.qa.foundation import HISTORICAL_FAIL_PREFIX
        from tests.harness.task_graph.test_task_graph import _builtin_standards_payload

        started, pack, native, passed, proof = self.historical_qa_fixture(supplemental=True)
        original = self.source.read_bytes()
        supplement, = pack["qa_supplemental_writers"]
        side = Path(supplement["record"]["path"])
        side_bytes = side.read_bytes()
        self.assertEqual(records.digest(side_bytes), supplement["record"]["sha256"])
        current = self.historical_update({"recover_historical_fail": proof})
        self.assertEqual(2, current.returncode, current.stderr)
        self.assertIn("ordinary result path", current.stderr)

        runtime, source_path, old_file, old_body, updated_body, authority = self.historical_catalog_drift(passed)
        missing_authority = self.historical_update({"recover_historical_fail": proof}, runtime=runtime)
        self.assertEqual(2, missing_authority.returncode, missing_authority.stderr)
        self.assertIn("builtin standards fingerprint is stale", missing_authority.stderr)
        proof = {**proof, "standards_sources": {source_path: authority}}
        recover = {"recover_historical_fail": proof}
        old_file.write_bytes(updated_body)
        invalid_authority = self.historical_update(recover, runtime=runtime)
        self.assertEqual(2, invalid_authority.returncode, invalid_authority.stderr)
        self.assertIn("standards source fingerprint changed", invalid_authority.stderr)
        old_file.write_bytes(old_body)

        def rejected(operation, expected):
            response = self.historical_update({"recover_historical_fail": operation}, runtime=runtime)
            self.assertEqual(2, response.returncode, response.stderr)
            self.assertIn(expected, response.stderr)
            self.assertEqual(original, self.source.read_bytes())

        side.unlink()
        rejected(proof, "supplemental.json")
        side.write_bytes(side_bytes)
        different = records.decode(side_bytes)
        different["tasks"][0]["claim_basis_sha256"] = "b" * 64
        side.write_text(json.dumps(different), encoding="utf-8")
        rejected(proof, "record fingerprint changed")
        side.write_bytes(side_bytes)

        for reference in supplement["evidence"]:
            original_path = Path(reference["path"])
            path = records.record_path(original_path, root=self.root)
            contents = path.read_bytes()
            with self.subTest(missing=original_path.name):
                path.unlink()
                try:
                    rejected(proof, original_path.name)
                finally:
                    path.write_bytes(contents)
                    path.chmod(0o600)
            with self.subTest(changed=original_path.name):
                path.write_bytes(contents + b"changed")
                rejected(proof, "fingerprint")
                path.write_bytes(contents)
        supplemental_file = self.root / "src/extra.py"
        contents = supplemental_file.read_bytes()
        supplemental_file.write_bytes(b"changed supplemental file")
        rejected(proof, "does not match the accepted Writer and files")
        supplemental_file.write_bytes(contents)

        for field, value, error in (
                ("record", {**supplement["record"], "path": str(side.with_name("unregistered.json"))}, "not registered"),
                ("task_id", "not-the-registered-writer", "does not match the registered original"),
                ("agent_ref", {"host": "codex", "agent_id": "wrong-native-writer"}, "differs from the original frozen Reviewer contract")):
            with self.subTest(mismatched=field):
                wrong_pack = {**pack, "qa_supplemental_writers": [{**supplement, field: value}]}
                if field == "task_id":
                    # Keep the forged projection internally consistent to exercise original-record checks.
                    wrong_pack["acceptance_targets"] = [
                        {**item, "writer_id": value} if item["writer_id"] == supplement["task_id"] else item
                        for item in pack["acceptance_targets"]]
                pack_ref = self.write_historical_source(f"wrong-supplemental-{field}-pack", wrong_pack)
                failure = records.decode(Path(proof["handoff"]["path"]).read_bytes())
                failure["handoff_ref"]["task_pack_sha256"] = pack_ref["sha256"]
                completion = copy.deepcopy(native)
                completion["turns"][0]["items"][0]["text"] = json.dumps(failure)
                rejected({**proof, "task_pack": pack_ref,
                          "handoff": self.write_historical_source(f"wrong-supplemental-{field}-fail", failure),
                          "completion": self.write_historical_source(f"wrong-supplemental-{field}-native", completion)}, error)

        # 另一个同请求、未参与冻结的原件仍受正常目录规范约束，恢复不读取它的内容。
        unrelated = _builtin_standards_payload()
        unrelated["request_id"] = proof["request_id"]
        unrelated["tasks"][0].update(id="unrelated", agent_alias="fixture-unrelated", request_id=proof["request_id"])
        unrelated_path = self.root / "unrelated.json"
        unrelated_path.write_text(json.dumps(unrelated), encoding="utf-8")
        unrelated_bytes = unrelated_path.read_bytes()
        task_pool.register(self.root, proof["pm_id"], str(unrelated_path), records.digest(unrelated_bytes), None)
        for path in (self.source, side, unrelated_path):
            response = self.invoke("validate", "--input", path, runtime=runtime)
            self.assertEqual(2, response.returncode, response.stderr)
            self.assertIn("builtin standards fingerprint is stale", response.stderr)
        unrelated_bytes = b"unreadable unrelated original"
        unrelated_path.write_bytes(unrelated_bytes)

        response = self.historical_update(recover, runtime=runtime)
        self.assertEqual(0, response.returncode, response.stderr)
        settled = records.decode(self.source.read_bytes())
        self.assertEqual("FAILED", settled["tasks"][2]["state"])
        self.assertEqual(started["tasks"][:2], settled["tasks"][:2])
        self.assertEqual(side_bytes, side.read_bytes())
        self.assertEqual(unrelated_bytes, unrelated_path.read_bytes())
        self.assertEqual(contents, supplemental_file.read_bytes())
        receipt = settled["tasks"][2]["acceptance_evidence"][-1]
        self.assertTrue(receipt.startswith(HISTORICAL_FAIL_PREFIX))
        self.assertEqual(proof["task_pack"], records.decode(receipt[len(HISTORICAL_FAIL_PREFIX):])["task_pack"])

    def test_solution_writer_cannot_deliver_before_its_prototype_and_unblock_a_downstream_task(self):
        from tests.harness.integration.test_plugin_workflow_contract import visual_request
        value, page_gate = visual_request("UI-Page", self.root)
        prototype, web = value["tasks"]
        prototype["state"] = "DECLARED"
        web["blocks"] = ["consumer"]
        value["tasks"].append(v2_task({"id": "consumer", "request_id": web["request_id"],
                                      "task_type": "read_only", "state": "DECLARED", "depends_on": ["web"],
                                      "blocks": [], "gates": [], "owned_paths": [], "semantic_locks": []}))
        choice = {"id": "confirm", "content": "提交前必须确认。"}
        from tests.harness.task_graph.test_scheduler_boundaries import page_receipt
        web["visual_approval"] = page_receipt(web, value["requirements_fingerprint"])
        value["approved_gates"].append(page_gate)
        value = records.update(value, {"tasks": {"web": {"set": {"solution_decisions": [choice]}}}}, None, _execute)
        value = records.update(value, {"approve_solutions": [
            {"request_id": web["request_id"], "task_id": "web", **choice}]}, None, _execute)
        self.source.write_text(json.dumps(value), encoding="utf-8")

        def update_state(task_id, state):
            return self.invoke("update", "--input", self.source, "--root", self.root, "--expect-sha256", records.digest(self.source.read_bytes()),
                               "--patch", "-", input=json.dumps({"tasks": {task_id: {"set": {"state": state}}}}))

        before = self.source.read_bytes()
        for state in ("RUNNING", "BUILD_VERIFIED", "QA_SCOPE_READY", "QA"):
            with self.subTest(state=state):
                denied = update_state("web", state)
                self.assertEqual(2, denied.returncode, denied.stderr)
                self.assertEqual(before, self.source.read_bytes())
        self.assertNotIn("consumer", _execute("ready", json.loads(self.source.read_bytes()))["ready"])
        # 用户的两项批准原已具备。仅当前置真实交付后，相同更新才能成功发布，
        # 正常依赖这一结果的普通任务才会从同一权威图进入 ready。
        for task_id in ("prototype", "web"):
            accepted = update_state(task_id, "BUILD_VERIFIED")
            self.assertEqual(0, accepted.returncode, accepted.stderr)
        self.assertIn("consumer", _execute("ready", json.loads(self.source.read_bytes()))["ready"])

    def test_ordinary_and_light_writer_require_gates_for_handoff_and_every_new_delivery(self):
        from lib.harness.task_graph.cli import export_task_pack
        full = graph()
        light = export_task_pack(full, "api")
        light["task"]["workflow_level"] = "Light"
        for data in (full, light):
            data["approved_gates"] = []
            self.source.write_text(json.dumps(data), encoding="utf-8")
            before = self.source.read_bytes()
            self.assertEqual([], _execute("ready", data)["ready"])
            args = [] if "task" in data else ["--task-id", "api"]
            self.assertEqual(2, self.invoke("task", "--input", self.source, *args).returncode)
            for state in ("RUNNING", "BUILD_VERIFIED", "QA_SCOPE_READY", "QA"):
                denied = self.invoke("update", "--input", self.source, "--expect-sha256", records.digest(before),
                                     "--patch", "-", input=json.dumps({"tasks": {"api": {"set": {"state": state}}}}))
                self.assertEqual(2, denied.returncode, (args, state, denied.stderr))
                self.assertEqual(before, self.source.read_bytes())

    def test_visual_gate_requires_its_page_receipt_and_rechecks_the_page_at_handoff_and_delivery(self):
        from tests.harness.qa.test_foundation_qa import working_root
        from tests.harness.integration.test_plugin_workflow_contract import visual_request

        self.enterContext(working_root(self.root))
        value, gate = visual_request("UI-Page", self.root)
        writer = value["tasks"][1]
        writer.update(goal="设置页", input_contracts=["历史已确认页面"], output_contracts=["生产页面"],
                      acceptance_evidence=["冒烟证据"], verification_commands=["build"])
        value["approved_gates"].append(gate)
        self.source.write_text(json.dumps(value))
        html = self.root / writer["ui_change"]["design_authority_refs"][0]["path"]
        original = html.read_bytes()
        def check(allowed):
            self.assertEqual(allowed, "web" in json.loads(self.invoke("ready", "--input", self.source).stdout)["ready"])
            self.assertEqual(0 if allowed else 2, self.invoke("task", "--input", self.source, "--task-id", "web").returncode)
        check(False)
        from tests.harness.task_graph.test_scheduler_boundaries import page_receipt
        writer["visual_approval"] = page_receipt(writer, value["requirements_fingerprint"])
        self.source.write_text(json.dumps(value))
        check(True)
        for content in (original.replace(b"Configure the project settings.", b"Change application settings."), None):
            if content is None:
                html.unlink()
            else:
                html.write_bytes(content)
            # 批准后仍须复核实物，结构查询继续可读。
            check(False)
            self.assertEqual(0, self.invoke("validate", "--input", self.source).returncode)
            for state in ("RUNNING", "BUILD_VERIFIED", "QA_SCOPE_READY", "QA"):
                before = self.source.read_bytes()
                rejected = self.invoke("update", "--input", self.source, "--patch", "-",
                                       "--expect-sha256", records.digest(before),
                                       input=json.dumps({"tasks": {"web": {"set": {"state": state}}}}))
                self.assertEqual(2, rejected.returncode, rejected.stderr)
                self.assertEqual(before, self.source.read_bytes())
        html.write_bytes(original)
        check(True)

    def test_visual_approval_rebinds_only_verified_page_after_real_prototype_rework(self):
        from lib.documents.validate_prototype_workspace import capture_selected_pages
        from lib.harness.task_graph.cli import export_task_pack
        from tests.harness.integration.test_plugin_workflow_contract import visual_request
        from tests.prototype.test_prototype_workspace import write_valid_project
        project = write_valid_project(self.root)
        value, gate = visual_request("UI-Page")
        prototype, web = value["tasks"]
        web.update(goal="设置页", input_contracts=["已批准设置页"], output_contracts=["生产设置页"],
                   acceptance_evidence=["冒烟检查"], verification_commands=["build"])
        self.source.write_text(json.dumps(value), encoding="utf-8")
        relative = "docs/standards/prototype"
        def fingerprint():
            return capture_selected_pages(project, relative, pages=["settings.html"],
                                          adapter="project.yaml")["pages"][0]["dependency_fingerprint"]
        def update(change, old_sha=None):
            return self.invoke("update", "--input", self.source, "--root", project, "--expect-sha256",
                               old_sha or records.digest(self.source.read_bytes()), "--patch", "-", input=json.dumps(change))
        def state(task_id, next_state):
            return update({"tasks": {task_id: {"set": {"state": next_state}}}})
        def stored():
            return json.loads(self.source.read_bytes())
        first = {"request_id": web["request_id"], "task_id": web["id"], "authority_id": "settings",
                 "path": relative + "/settings.html", "requirements_fingerprint": value["requirements_fingerprint"],
                 "previous_fingerprint": gate.split("@")[1], "dependency_fingerprint": fingerprint(),
                 "changed_scope": ["设置确认框"], "interactions": ["打开并关闭确认框"], "approval_ref": "user:settings/one"}
        before = self.source.read_bytes()
        for key, bad in (("request_id", "other"), ("task_id", "prototype"), ("authority_id", "wrong"),
                         ("path", "../settings.html"), ("requirements_fingerprint", "9"*64),
                         ("previous_fingerprint", "1"*64), ("dependency_fingerprint", "2"*64),
                         ("changed_scope", []), ("approval_ref", "")):
            result = update({"approve_visuals": [{**first, key: bad}]})
            self.assertEqual(2, result.returncode, (key, result.stderr))
            self.assertEqual(before, self.source.read_bytes())
        self.assertEqual(0, state("prototype", "DECLARED").returncode)
        self.assertEqual(2, update({"approve_visuals": [first]}).returncode)
        self.assertEqual(0, state("prototype", "BUILD_VERIFIED").returncode)
        approved = update({"approve_visuals": [first]})
        self.assertEqual(0, approved.returncode, approved.stderr)
        self.assertEqual(2, update({"approve_visuals": [first]}, records.digest(before)).returncode)
        self.assertIn("web", _execute("ready", stored(), root=project)["ready"])
        self.assertEqual(0, state("web", "RUNNING").returncode)
        self.assertEqual("RUNNING", export_task_pack(stored(), "web", root=project)["task"]["state"])
        self.assertEqual(0, state("web", "DECLARED").returncode)
        self.assertEqual(0, state("prototype", "DECLARED").returncode)
        self.assertNotIn("web", _execute("ready", stored(), root=project)["ready"])
        css = project / relative / "prototype.css"
        css.write_text(css.read_text() + "\nbutton { padding: 1rem; }\n")
        self.assertEqual(0, state("prototype", "BUILD_VERIFIED").returncode)
        before = self.source.read_bytes()
        self.assertNotIn("web", _execute("ready", stored(), root=project)["ready"])
        with self.assertRaisesRegex(ValueError, "stale visual"):
            export_task_pack(stored(), "web", root=project)
        for new_state in ("RUNNING", "BUILD_VERIFIED", "QA_SCOPE_READY", "QA"):
            self.assertEqual(2, state("web", new_state).returncode)
            self.assertEqual(before, self.source.read_bytes())
        second = {**first, "previous_fingerprint": first["dependency_fingerprint"],
                  "dependency_fingerprint": fingerprint(), "approval_ref": "user:settings/two"}
        self.assertNotEqual(first["dependency_fingerprint"], second["dependency_fingerprint"])
        approved = update({"approve_visuals": [second]})
        self.assertEqual(0, approved.returncode, approved.stderr)
        pack = export_task_pack(stored(), "web", root=project)
        self.assertEqual("user:settings/two", pack["task"]["visual_approval"]["pages"][0]["approval_ref"])
        self.assertNotIn("visual_approved:settings@" + first["dependency_fingerprint"], pack["approved_gates"])
        self.assertEqual(0, state("web", "BUILD_VERIFIED").returncode)

    def test_light_single_pack_validates_updates_and_retires_without_a_graph(self):
        """通过实际CLI走Light自包含交接、首绑和退役，不输出额外DAG或旁账。"""
        from lib.harness.task_graph.cli import export_task_pack
        value = export_task_pack(graph(), "api")
        task = value["task"]
        task.update(workflow_level="Light", goal="修复本模块一个已确认行为",
                    input_contracts=["当前授权范围"], acceptance_evidence=["关键入口冒烟"])
        for field in ("depends_on", "blocks", "qa_scope", "semantic_locks", "gates"):
            task.pop(field, None)
        value["approved_gates"] = []
        self.source.write_text(json.dumps(value), encoding="utf-8")
        result = self.invoke("task", "--input", self.source)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(value, json.loads(result.stdout))
        self.assertNotIn("tasks", json.loads(result.stdout))
        reference = {"host": "codex", "agent_id": "fixture-light"}
        for fields in ({"state": "RUNNING"}, {"agent_ref": reference}):
            result = self.invoke("update", "--input", self.source, "--expect-sha256",
                                 records.digest(self.source.read_bytes()), "--patch", "-",
                                 input=json.dumps({"tasks": {"api": {"set": fields}}}))
            self.assertEqual(0, result.returncode, result.stderr)
        query = ("continuation", "--input", self.source, "--task-id", "api", "--host", "codex", "--observed-state", "idle")
        result = self.invoke(*query)
        self.assertTrue(json.loads(result.stdout)["reuse_allowed"])
        result = self.invoke("update", "--input", self.source, "--expect-sha256",
                             records.digest(self.source.read_bytes()), "--patch", "-",
                             input=json.dumps({"tasks": {"api": {"set": {"agent_retired": True}}}}))
        self.assertEqual(0, result.returncode, result.stderr)
        result = self.invoke(*query)
        self.assertEqual("agent_retired", json.loads(result.stdout)["reason"])
        stored = json.loads(self.source.read_text(encoding="utf-8"))
        self.assertEqual("RUNNING", stored["task"]["state"])
        self.assertNotIn("depends_on", stored["task"])
        self.assertEqual({"graph.json"}, {path.name for path in self.root.iterdir()})

    def test_light_qa_single_pack_starts_and_recovers_without_full_barrier(self):
        """Light 独立 QA 不需要兄弟 Writer，但仍通过同一身份、批准与 CAS 边界。"""
        from lib.harness.task_graph.cli import export_task_pack
        value = export_task_pack(graph(), "api")
        task = value["task"]
        task.pop("controlled_document_projection", None)
        task.update(workflow_level="Light", task_type="qa", role="xy-qa")
        for field in ("depends_on", "blocks"):
            task.pop(field, None)

        def update(fields, expected=None):
            return self.invoke("update", "--input", self.source, "--expect-sha256",
                               expected or records.digest(self.source.read_bytes()), "--patch", "-",
                               input=json.dumps({"tasks": {"api": {"set": fields}}}))

        for state in ("DECLARED", "FAILED"):
            with self.subTest(state=state):
                task["state"] = state
                self.source.write_text(json.dumps(value), encoding="utf-8")
                before = self.source.read_bytes()
                result = update({"state": "RUNNING"})
                self.assertEqual(0, result.returncode, result.stderr)
                stored = json.loads(self.source.read_text(encoding="utf-8"))
                self.assertEqual(("RUNNING", "qa"), (stored["task"]["state"], stored["task"]["task_type"]))
                self.assertNotIn("tasks", stored)
                self.assertNotIn("depends_on", stored["task"])
                # 首次执行和失败恢复都不能以刚才成功的状态更新绕过旧字节 CAS。
                current = self.source.read_bytes()
                self.assertNotEqual(0, update({"state": "FAILED"}, records.digest(before)).returncode)
                self.assertEqual(current, self.source.read_bytes())
                reference = {"host": "codex", "agent_id": "fixture-light-qa"}
                self.assertEqual(0, update({"agent_ref": reference}).returncode)
                current = self.source.read_bytes()
                self.assertNotEqual(0, update({"agent_ref": {**reference, "agent_id": "other-qa"}}).returncode)
                self.assertEqual(current, self.source.read_bytes())

        # 同一完整 Light 包仍有合法身份、退役和批准门禁；不是直接修改状态文件。
        for case in ("missing-gate", "retired", "invalid-identity"):
            invalid = copy.deepcopy(value)
            invalid["task"]["state"] = "FAILED"
            if case == "missing-gate":
                invalid["approved_gates"] = []
            elif case == "retired":
                invalid["task"]["agent_retired"] = True
            else:
                invalid["task"]["agent_ref"] = {"host": "codex", "agent_id": ""}
            self.source.write_text(json.dumps(invalid), encoding="utf-8")
            before = self.source.read_bytes()
            with self.subTest(case=case):
                self.assertNotEqual(0, update({"state": "RUNNING"}).returncode)
                self.assertEqual(before, self.source.read_bytes())

    def test_export_projects_only_current_standards_approval_and_scope(self):
        from lib.harness.task_graph.cli import export_task_pack
        source = graph()
        source["ui_contract"] = {"prototype_paths": ["docs/standards/prototype"]}
        source["standards_contract"]["leaves"].append({"path": "docs/standards/DESIGN_FOUNDATIONS.md",
            "domain": "design", "content_fingerprint": "d" * 64, "rule_ids": ["des-unrelated"]})
        source["standards_contract"]["required_design_rule_ids"] = ["des-unrelated"]
        source["standards_contract"]["protected_paths"] = [{"path": "another-module/vendor", "rule_id": "eng-common-001",
            "direct_edit": "forbidden_without_exception", "allowed_paths": []}]
        source["approved_gates"].append("platform_security_prompt")
        source["tasks"].append(v2_task({"id": "sibling", "request_id": "other", "task_type": "read_only",
            "state": "DECLARED", "owned_paths": [], "depends_on": [], "blocks": [], "gates": [],
            "semantic_locks": [], "goal": "不应复制给当前实例的兄弟任务"}))
        result = export_task_pack(source, "api")
        self.assertNotIn("tasks", result)
        self.assertNotIn("ui_contract", result)
        self.assertEqual(["requirements_approved"], result["approved_gates"])
        self.assertEqual([], result["standards_contract"]["required_design_rule_ids"])
        self.assertEqual([], result["standards_contract"]["protected_paths"])
        self.assertTrue(all(leaf["domain"] == "engineering" for leaf in result["standards_contract"]["leaves"]))
        self.assertNotIn("兄弟任务", json.dumps(result, ensure_ascii=False))
        # 缺UI对象不削弱固定规范根/原型路径的写入保护。
        result["task"]["owned_paths"] = ["docs/standards/prototype/page.html"]
        with self.assertRaises(ValueError):
            _execute("validate", result)

    def test_qa_export_keeps_request_approval_and_protection_without_siblings(self):
        from lib.harness.task_graph.cli import export_task_pack
        source = graph()
        writer = source["tasks"][0]
        writer.update(state="BUILD_VERIFIED", blocks=["qa"])
        writer["gates"].append("exceptional:current-fix")
        writer["standards_exceptions"] = [{"rule_id": "eng-common-001", "gate": "exceptional:current-fix",
            "reason": "当前请求明确批准的受保护补丁", "patch_surface": ["src/one"],
            "rollback_plan": "恢复已保护版本", "verification_commands": ["current-build-and-smoke"]}]
        source["standards_contract"]["protected_paths"] = [
            {"path": path, "rule_id": "eng-common-001", "direct_edit": "forbidden_without_exception", "allowed_paths": []}
            for path in ("src/one", "other-module/vendor")]
        source["approved_gates"] += ["exceptional:current-fix", "exceptional:unrelated-fix"]
        source["tasks"] += [v2_task({"id": "qa", "request_id": "request-1", "task_type": "qa", "state": "QA",
            "depends_on": ["api"], "blocks": [], "gates": [], "owned_paths": [], "semantic_locks": [],
            "agent_ref": {"host": "codex", "agent_id": "current-qa"}}),
            v2_task({"id": "other", "request_id": "other-request", "task_type": "read_only", "state": "DECLARED",
            "depends_on": [], "blocks": [], "gates": ["exceptional:unrelated-fix"], "owned_paths": [],
            "additional_business_confirmation": {"name": "unrelated-fix", "reason": "用户明确要求此事单独确认",
                "decision_scope": "另一请求的处置方式", "options": ["保留", "返工"], "evidence": ["user:other/choice"],
                "resume_condition": "用户明确选择返工"}, "semantic_locks": [], "goal": "不属于当前审查的兄弟请求"})]
        result = export_task_pack(source, "qa")
        self.assertEqual("qa", result["task"]["id"])
        self.assertEqual(["requirements_approved", "exceptional:current-fix"], result["approved_gates"])
        self.assertEqual(["src/one"], [policy["path"] for policy in result["standards_contract"]["protected_paths"]])
        self.assertNotIn("兄弟请求", json.dumps(result, ensure_ascii=False))
        self.assertNotIn("tasks", result)

    def test_pack_cannot_import_parent_history_or_skip_minimum_verification(self):
        from lib.harness.task_graph.cli import export_task_pack
        value = export_task_pack(graph(), "api")
        value["task"].update(workflow_level="Light", goal="当前工作", input_contracts=["当前合同"],
                             acceptance_evidence=["当前证据"])
        for key in ("parent_history", "sibling_tasks", "fork_turns"):
            bad = copy.deepcopy(value)
            bad[key] = "all"
            with self.subTest(key=key), self.assertRaises(ValueError):
                _execute("validate", bad)
        value["task"]["verification_commands"] = []
        with self.assertRaisesRegex(ValueError, "verification_commands"):
            _execute("validate", value)

    def test_light_ui_copy_keeps_design_authority_without_full_confirmation(self):
        """真实CLI证明Light文案保留UI/规范边界，却无需Full确认、原型或QA图。"""
        from lib.harness.task_graph.cli import export_task_pack
        value = export_task_pack(graph(), "api")
        task = value["task"]
        task.update(workflow_level="Light", role="xy-web", surface_kind="production_ui",
                    goal="按当前已确认文案纠正保存按钮拼写", input_contracts=["当前保存按钮含义与行为不变"],
                    acceptance_evidence=["真实加载入口、键与占位符一致"], gates=[],
                    audit_surfaces=["standards-conformance", "ui", "accessibility"],
                    ui_change={"route": "UI-Conformance", "design_delta": "none",
                               "prototype_policy": "not_applicable", "prototype_decision": None,
                               "design_authority_refs": [{"kind": "production_baseline", "authority_id": "save-copy",
                                  "path": "src/one", "anchor": "save-label", "content_fingerprint": "a" * 64,
                                  "resolution_state": "resolved"}],
                               "affected_surfaces": ["save-label"], "justification": "只纠正明确拼写，不改变语义"})
        for field in ("qa_scope", "depends_on", "blocks"):
            task.pop(field, None)
        value["approved_gates"] = []
        value["ui_contract"] = {"prototype_paths": ["docs/standards/prototype"]}
        value["standards_contract"]["required_design_rule_ids"] = ["des-copy"]
        value["standards_contract"]["leaves"].append({"path": "docs/standards/DESIGN_FOUNDATIONS.md",
            "domain": "design", "content_fingerprint": "d" * 64, "rule_ids": ["des-copy"]})
        task["controlled_document_access"]["documents"].append({
            "path": "docs/standards/DESIGN_FOUNDATIONS.md", "mode": "full", "reason": "适用设计底线",
            "sections_or_queries": [], "content_fingerprint": "d" * 64, "rule_ids": ["des-copy"],
            "applies_to": task["owned_paths"],
        })
        value = with_builtin_standards({**value, "tasks": [task]})
        value.pop("tasks")
        self.source.write_text(json.dumps(value), encoding="utf-8")
        result = self.invoke("task", "--input", self.source)
        self.assertEqual(0, result.returncode, result.stderr)
        for defect in ("missing-authority", "unresolved", "missing-design", "non-ui", "design-change"):
            bad = copy.deepcopy(value)
            item = bad["task"]
            if defect == "missing-authority":
                item["ui_change"]["design_authority_refs"] = []
            elif defect == "unresolved":
                item["ui_change"]["design_authority_refs"][0]["resolution_state"] = "unknown"
            elif defect == "missing-design":
                item["controlled_document_access"]["documents"] = [document for document in item["controlled_document_access"]["documents"] if "/xy-ui-design/" not in document["path"] and "DESIGN_FOUNDATIONS" not in document["path"]]
            elif defect == "non-ui":
                item["surface_kind"] = "non_ui"
            else:
                item["ui_change"].update(route="UI-Patch", design_delta="changed")
            self.source.write_text(json.dumps(bad), encoding="utf-8")
            with self.subTest(defect=defect):
                rejected = self.invoke("task", "--input", self.source)
                self.assertEqual(2, rejected.returncode, rejected.stdout + rejected.stderr)
                self.assertNotIn("Traceback", rejected.stderr)

    def test_continuation_cli_is_read_only_and_requires_current_host_observation(self):
        """通过真实CLI验证schema 2图、绑定、CAS、当前观察及阻塞建议，查询不发布文件。"""
        query = ("continuation", "--input", self.source, "--task-id", "api", "--host", "codex")
        before = self.source.read_bytes()
        result = self.invoke(*query, "--observed-state", "idle")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("unbound", json.loads(result.stdout)["reason"])
        self.assertEqual(before, self.source.read_bytes())
        reference = {"host": "codex", "agent_id": "/fixture/agent-a"}
        for fields in ({"state": "RUNNING"}, {"agent_ref": reference}):
            result = self.invoke("update", "--input", self.source, "--expect-sha256",
                                 records.digest(self.source.read_bytes()), "--patch", "-",
                                 input=json.dumps({"tasks": {"api": {"set": fields}}}))
            self.assertEqual(0, result.returncode, result.stderr)
        before = self.source.read_bytes()
        for state in ("running", "idle", "cancelled", "missing", "unknown"):
            result = self.invoke(*query, "--observed-state", state)
            self.assertEqual(0, result.returncode, result.stderr)
            value = json.loads(result.stdout)
            self.assertEqual(state in {"running", "idle"}, value["reuse_allowed"])
            self.assertEqual(reference, value["agent_ref"])
            self.assertEqual("wait" if state == "running" else "followup" if state == "idle" else "blocked",
                             value["action"])
            self.assertEqual(before, self.source.read_bytes())
        result = self.invoke("continuation", "--input", self.source, "--task-id", "api", "--host", "claude",
                             "--observed-state", "idle")
        self.assertFalse(json.loads(result.stdout)["reuse_allowed"])
        self.assertEqual("host_mismatch", json.loads(result.stdout)["reason"])
        # 绑定走原 CAS：旧摘要与 append 绕过均拒写。
        for old_sha, operation in (("0" * 64, {"set": {"agent_ref": reference}}),
                                   (records.digest(before), {"append": {"agent_ref": [reference]}})):
            result = self.invoke("update", "--input", self.source, "--expect-sha256", old_sha,
                                 "--patch", "-", input=json.dumps({"tasks": {"api": operation}}))
            self.assertEqual(2, result.returncode)
            self.assertEqual(before, self.source.read_bytes())
        result = self.invoke(*query, "--observed-state", "idle", "--output", self.root / "forbidden.json")
        self.assertEqual(2, result.returncode)
        self.assertEqual({"graph.json"}, {p.name for p in self.root.iterdir()})
        completed = json.loads(before)
        completed["tasks"][0]["state"] = "BUILD_VERIFIED"
        self.source.write_text(json.dumps(completed), encoding="utf-8")
        result = self.invoke(*query, "--observed-state", "idle")
        self.assertEqual("task_not_active", json.loads(result.stdout)["reason"])

    def test_update_and_export_use_existing_validators_and_do_not_create_other_records(self):
        before = records.digest(self.source.read_bytes())
        result = self.invoke("update", "--input", self.source, "--expect-sha256", before, "--patch", "-",
                             input=json.dumps({"tasks": {"api": {"set": {"state": "RUNNING"}}}}))
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertTrue(json.loads(result.stdout)["updated"])
        target = self.root / "api-task.json"
        result = self.invoke("task", "--input", self.source, "--task-id", "api", "--output", target, "--expect-sha256", "missing")
        self.assertEqual(0, result.returncode, result.stderr)
        exported = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(json.loads(self.source.read_text(encoding="utf-8"))["tasks"][0], exported["task"])
        self.assertEqual(2, exported["schema_version"])
        self.assertNotIn("tasks", exported)
        self.assertEqual(graph()["standards_contract"], exported["standards_contract"])
        self.assertEqual({"graph.json", "api-task.json"}, {p.name for p in self.root.iterdir()})
        result = self.invoke("qa-ready", "--input", self.source)
        self.assertFalse(json.loads(result.stdout)["qa_ready"])

    def test_replan_preflight_groups_ouclearn_rejections_without_writing(self):
        from tests.harness.dispatch.test_task_pool import TaskPoolTest
        from tests.harness.task_graph.test_task_graph_init import ADAPTER

        pool = TaskPoolTest()
        pool.setUp()
        self.addCleanup(pool.doCleanups)
        original, patch_file = pool.root / "graph.json", pool.work / "replan-patch.json"
        request = "ouclearn-admin-pro-v6"
        source = graph()
        source["request_id"] = request
        current = source["tasks"][0]
        current["request_id"] = request
        (pool.root / "project.yaml").write_text(ADAPTER, encoding="utf-8")
        contract = source["standards_contract"]
        index = contract["index_path"]
        for path, body in ((index, "# Fixture standards\n"),
                           ("docs/standards/GENERAL.md", "[eng-common-001] [hard] Fixture rule\n")):
            target = pool.root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(body, encoding="utf-8")
            fingerprint = records.file_digest(pool.root, path)
            if path == index:
                contract["index_fingerprint"] = fingerprint
            for entry in contract["leaves"] + current["controlled_document_access"]["documents"]:
                if entry["path"] == path:
                    entry["content_fingerprint"] = fingerprint
        pool.write(original, source)
        pool.reg(original)
        claim_basis = pool.sha(original)
        self.assertEqual("claimed", pool.claim(original, request=request, task_id=current["id"])["status"])
        previous_sha, before = pool.sha(original), original.read_bytes()

        def pool_bytes():
            return {path.relative_to(pool.state).as_posix(): path.read_bytes() if path.is_file() else None
                    for path in pool.state.rglob("*")}

        pool_before = pool_bytes()
        self.assertTrue(any(path.endswith("/index.json") and claim_basis.encode() in body
                            for path, body in pool_before.items() if body))
        writer = copy.deepcopy(current)
        writer.update(id="pro-tailwind-entry", role="xy-web", module="admin-web", agent_alias="root-web",
                      owned_paths=["admin-web/src/tailwind.css"], qa_scope="task", audit_surfaces=[],
                      semantic_locks=[])
        access = writer["controlled_document_access"]
        access["documents"] = [{**access["documents"][0], "applies_to": writer["owned_paths"]}]
        correction = {"replan": {"request_id": request, "source": "audit:omitted-tailwind-entry",
                                 "add_writers": [writer]}}

        def invoke(value, *, preview=True, sha=previous_sha):
            pool.write(patch_file, value)
            args = ("update", "--root", pool.root, "--input", original, "--expect-sha256", sha,
                    "--patch", patch_file)
            return self.invoke(*args, *(("--dry-run",) if preview else ()), env=pool.env)

        # 原提交先后四次才暴露同一项的完整问题；预检一次指出四项。
        legacy = copy.deepcopy(correction)
        for message, change in (
            ("new task agent_alias must be admin-web-web", {"agent_alias": "admin-web-web-tailwind"}),
            ("qa_scope must be 'request'", {"qa_scope": "request"}),
            ("requires standards-conformance audit surface", {"audit_surfaces": ["standards-conformance"]}),
            ("requires at least one selected engineering standards leaf", {}),
        ):
            result = invoke(legacy, preview=False)
            self.assertEqual(2, result.returncode, result.stderr)
            self.assertIn(message, json.loads(result.stderr)["error"])
            legacy["replan"]["add_writers"][0].update(change)

        result = invoke(correction)
        self.assertEqual(2, result.returncode, result.stderr)
        blocked = json.loads(result.stderr)
        self.assertEqual(("blocked", previous_sha), (blocked["status"], blocked["sha256"]))
        self.assertNotIn("patch", blocked)
        self.assertEqual([("agent_alias", "error"), ("qa_scope", "error"), ("audit_surfaces", "normalized"),
                          ("controlled_document_access", "error")],
                         [(item["field"], item["status"]) for item in blocked["diagnostics"]])
        self.assertIn("requires at least one selected engineering standards leaf", blocked["diagnostics"][-1]["message"])
        self.assertEqual(before, original.read_bytes())
        self.assertEqual(pool_before, pool_bytes())
        self.assertEqual(correction, json.loads(patch_file.read_bytes()))
        mixed = invoke({**correction, "capacity": source["capacity"]})
        self.assertEqual(2, mixed.returncode, mixed.stderr)
        self.assertIn("exclusive replan", mixed.stderr)

        # 显式选叶，验证整理结果的摘要和覆盖来自原权威与新 Writer 的准确路径。
        for field in ("agent_alias", "qa_scope", "controlled_document_access"):
            del writer[field]
        writer["selected_standards"] = ["docs/standards/unknown.md"]
        unknown = invoke(correction)
        self.assertEqual(2, unknown.returncode, unknown.stderr)
        self.assertIn("leaf absent from standards", unknown.stderr)
        selected = [leaf["path"] for leaf in contract["leaves"]]
        writer["selected_standards"] = selected
        wrong_module = copy.deepcopy(correction)
        wrong_module["replan"]["add_writers"][0]["module"] = "other-module"
        denied = invoke(wrong_module)
        self.assertEqual(2, denied.returncode, denied.stderr)
        self.assertIn("owned_paths must stay inside module other-module", denied.stderr)

        result = invoke(correction)
        self.assertEqual(0, result.returncode, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(("validated", previous_sha), (report["status"], report["sha256"]))
        patch_to_submit = report["patch"]
        normalized = patch_to_submit["replan"]["add_writers"][0]
        self.assertEqual("admin-web-web", normalized["agent_alias"])
        self.assertEqual("request", normalized["qa_scope"])
        self.assertEqual(["standards-conformance"], normalized["audit_surfaces"])
        documents = normalized["controlled_document_access"]["documents"]
        self.assertEqual([index, *selected], [doc["path"] for doc in documents])
        self.assertEqual([contract["index_fingerprint"], *(leaf["content_fingerprint"] for leaf in contract["leaves"])],
                         [doc["content_fingerprint"] for doc in documents])
        self.assertTrue(all(doc["applies_to"] == writer["owned_paths"] for doc in documents))
        self.assertEqual(before, original.read_bytes())
        self.assertEqual(pool_before, pool_bytes())
        scope_added = {**normalized, "controlled_document_access": access, "selected_standards": selected}
        conflicting = copy.deepcopy(patch_to_submit)
        conflicting["replan"]["add_writers"] = [scope_added]
        self.assertIn("use either selected_standards or controlled_document_access", invoke(conflicting).stderr)

        unapproved = copy.deepcopy(patch_to_submit)
        unapproved["replan"]["add_writers"][0]["gates"] = []
        denied = invoke(unapproved, preview=False)
        self.assertEqual(2, denied.returncode, denied.stderr)
        self.assertIn("writer requires requirements_approved", denied.stderr)
        result = invoke(patch_to_submit, preview=False)
        self.assertEqual(0, result.returncode, result.stderr)
        current_sha = json.loads(result.stdout)["sha256"]
        self.assertEqual(current_sha, pool.sha(original))
        self.assertEqual(source["approved_gates"], json.loads(original.read_bytes())["approved_gates"])
        for preview in (True, False):
            stale = invoke(patch_to_submit, preview=preview)
            self.assertEqual(2, stale.returncode, stale.stderr)
            self.assertIn("graph fingerprint differs from --expect-sha256", stale.stderr)
            broader = invoke({"replan": {"request_id": request, "source": "unapproved broadening",
                                         "change_writers": {writer["id"]: {"owned_paths": ["admin-web"]}}}},
                             preview=preview, sha=current_sha)
            self.assertEqual(2, broader.returncode, broader.stderr)
            self.assertIn("replan can only narrow an existing Writer's ownership", broader.stderr)
        self.assertEqual(current_sha, pool.sha(original))

    def test_worktree_checkpoint_and_integration_update_run_through_installed_cli_contract(self):
        source = isolated_graph(self.root)
        self.source.write_text(json.dumps(source), encoding="utf-8")
        changes = [
            {"tasks": {"api": {"checkpoint": "b" * 40, "set": {"state": "BUILD_VERIFIED"}}}},
            {"integrations": {"request-1": {"head_revision": "c" * 40, "verification": [{
                "command": "existing-build-and-run", "exit_code": 0, "log_ref": "fixture:existing-log",
                "head_revision": "c" * 40,
            }]}}},
        ]
        for change in changes:
            with self.subTest(change=change):
                result = self.invoke("update", "--input", self.source,
                                     "--expect-sha256", records.digest(self.source.read_bytes()),
                                     "--patch", "-", input=json.dumps(change))
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertTrue(json.loads(result.stdout)["updated"])
        result = self.invoke("qa-ready", "--input", self.source)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertTrue(json.loads(result.stdout)["qa_ready"])
        self.assertEqual({"graph.json"}, {path.name for path in self.root.iterdir()})
        # 新接口仍走原 CAS 写入，不因是检查点记录而覆盖更新后的图。
        before = self.source.read_bytes()
        result = self.invoke("update", "--input", self.source, "--expect-sha256", "0" * 64,
                             "--patch", "-", input=json.dumps(changes[0]))
        self.assertEqual(2, result.returncode)
        self.assertEqual(before, self.source.read_bytes())

    def test_bad_update_changes_no_bytes_and_cannot_export_over_graph(self):
        before = self.source.read_bytes()
        result = self.invoke("update", "--input", self.source, "--expect-sha256", records.digest(before), "--patch", "-",
                             input='{"tasks":{"api":{"set":{"owned_paths":["../outside"]}}}}')
        self.assertEqual(2, result.returncode)
        self.assertEqual(before, self.source.read_bytes())
        result = self.invoke("task", "--input", self.source, "--task-id", "api", "--output", self.source, "--expect-sha256", records.digest(before))
        self.assertEqual(2, result.returncode)
        self.assertEqual(before, self.source.read_bytes())

    def test_malformed_record_options_and_duplicate_patch_keys_fail_cleanly(self):
        before = self.source.read_bytes()
        for content in ('{"capacity":1,"capacity":2}', '{"tasks":{"unknown":{"set":{"state":"RUNNING"}}}}'):
            with self.subTest(content=content):
                result = self.invoke("update", "--input", self.source, "--expect-sha256", records.digest(before), "--patch", "-", input=content)
                self.assertEqual(2, result.returncode)
                self.assertNotIn("Traceback", result.stderr)
                self.assertEqual(before, self.source.read_bytes())
        result = self.invoke("validate", "--input", self.source, "--output", self.root / "must-not-exist.json")
        self.assertEqual(2, result.returncode)
        self.assertFalse((self.root / "must-not-exist.json").exists())
        self.source.write_text("[]", encoding="utf-8")
        result = self.invoke("task", "--input", self.source, "--task-id", "api")
        self.assertEqual(2, result.returncode)
        self.assertNotIn("Traceback", result.stderr)

    def test_query_and_export_reject_the_same_duplicate_task_field(self):
        """同一份图即使两次写入相同的目标文字，各入口也应报告同一个重复字段。"""
        document = self.source.read_text(encoding="utf-8")
        goal = json.dumps(graph()["tasks"][0]["goal"], ensure_ascii=False)
        field = '"goal": ' + goal
        self.assertEqual(1, document.count(field))
        document = document.replace(field, field + ", " + field)
        self.source.write_text(document, encoding="utf-8")
        for args, stdin in [
            (("task", "--input", self.source, "--task-id", "api"), None),
            (("validate", "--input", self.source), None),
            (("ready",), document),
        ]:
            with self.subTest(command=args[0]):
                result = self.invoke(*args, input=stdin)
                self.assertEqual(2, result.returncode, result.stderr)
                self.assertEqual({"error": "duplicate JSON key: goal"}, json.loads(result.stderr))
                self.assertEqual("", result.stdout)

    def test_invalid_running_field_type_is_json_error_and_keeps_bytes(self):
        running = records.update(graph(), {"tasks": {"api": {"set": {"state": "RUNNING"}}}}, None, _execute)
        self.source.write_text(json.dumps(running), encoding="utf-8")
        before = self.source.read_bytes()
        for fields in ({"owned_paths": None}, {"state": []}, {"semantic_locks": 1}):
            with self.subTest(fields=fields):
                result = self.invoke("update", "--input", self.source, "--expect-sha256", records.digest(before),
                                     "--patch", "-", input=json.dumps({"tasks": {"api": {"set": fields}}}))
                self.assertEqual(2, result.returncode)
                self.assertIn("error", json.loads(result.stderr))
                self.assertEqual(before, self.source.read_bytes())

    def test_fingerprints_compare_only_the_selected_commands_declared_inputs(self):
        # 二者共用业务模块，但只有加载入口依赖文案。实际执行时保留命令、输出和
        # 退出码；helper 仅核对这次执行对应的文件，无法替代新的编译/真实资源加载。
        (self.root / "logic.py").write_text("def amount(): return 42\n", encoding="utf-8")
        catalog = self.root / "message.txt"
        catalog.write_text("原文", encoding="utf-8")
        scripts = {"logic": "from logic import amount\nassert amount() == 42\n",
                   "load": "from logic import amount\nfrom pathlib import Path\n"
                           "print(amount(), Path('message.txt').read_text(encoding='utf-8'))\n"}
        checks = []
        for name, body in scripts.items():
            script = name + "_check.py"
            (self.root / script).write_text(body, encoding="utf-8")
            inputs = [script, "logic.py"] + (["message.txt"] if name == "load" else [])
            checks.append({"run": f"python -B {script}", "expected": "退出 0", "inputs": inputs})
        graph_value = graph()
        graph_value["tasks"][0]["verification_commands"] = checks
        self.source.write_text(json.dumps(graph_value), encoding="utf-8")
        pack = self.root / "pack.json"
        exported = self.invoke("task", "--input", self.source, "--task-id", "api", "--output", pack,
                               "--expect-sha256", "missing")
        self.assertEqual(0, exported.returncode, exported.stderr)
        def compare(index, *extra):
            return self.invoke("fingerprints", "--root", self.root, "--input", pack,
                               "--check-command", checks[index]["run"], *extra)
        snapshots = []
        for i, name in enumerate(scripts):
            actual = subprocess.run([sys.executable, "-B", name + "_check.py"], cwd=self.root, check=True,
                                    text=True, capture_output=True)
            if name == "load":
                self.assertEqual("42 原文", actual.stdout.strip())
            capture = compare(i)
            self.assertEqual(0, capture.returncode, capture.stderr)
            snapshot = self.root / (name + ".json")
            snapshot.write_text(capture.stdout, encoding="utf-8")
            snapshots.append(snapshot)
        catalog.write_text("修订文案", encoding="utf-8")
        unchanged = compare(0, "--source", snapshots[0])
        self.assertEqual(0, unchanged.returncode, unchanged.stderr)
        self.assertTrue(json.loads(unchanged.stdout)["matched"])
        changed = compare(1, "--source", snapshots[1])
        self.assertEqual(1, changed.returncode, changed.stderr)
        self.assertEqual(["message.txt"], json.loads(changed.stdout)["changed"])
        self.assertEqual(2, compare(1, "--source", snapshots[0]).returncode)
        subprocess.run([sys.executable, "-m", "py_compile", "load_check.py"], cwd=self.root, check=True)
        loaded = subprocess.run([sys.executable, "-B", "load_check.py"], cwd=self.root, check=True,
                                capture_output=True, text=True)
        self.assertEqual("42 修订文案", loaded.stdout.strip())

    def test_fingerprints_accept_existing_receipt_fields_and_detect_stale_evidence(self):
        binary = self.root / "app.bin"
        binary.write_bytes(b"\x00\xffbuild-output")
        receipt = json.dumps({"artifact_sha256": {"app.bin": records.digest(binary.read_bytes())}, "unrelated": "do not scan"})
        before = self.source.read_bytes()
        result = self.invoke("fingerprints", "--root", self.root, "--select", "artifact_sha256", input=receipt)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertTrue(json.loads(result.stdout)["matched"])
        binary.write_bytes(b"changed build")
        result = self.invoke("fingerprints", "--root", self.root, "--select", "artifact_sha256", input=receipt)
        self.assertEqual(1, result.returncode)
        self.assertEqual(["app.bin"], json.loads(result.stdout)["changed"])
        self.assertEqual(before, self.source.read_bytes())

    def test_fingerprints_generate_only_selected_files_and_reject_traversal(self):
        result = self.invoke("fingerprints", "--root", self.root, input='["graph.json"]')
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual({"graph.json": records.digest(self.source.read_bytes())}, json.loads(result.stdout)["fingerprints"])
        result = self.invoke("fingerprints", "--root", self.root, input='["../private"]')
        self.assertEqual(2, result.returncode)
        # pin 分支不能扩大普通 file_digest 权限：符号／硬链接仍在真实 CLI 被拒绝。
        symbolic = self.root / "symbolic.json"
        symbolic.symlink_to(self.source)
        hard = self.root / "hard.json"
        os.link(self.source, hard)
        for relative in (symbolic.name, hard.name, self.source.name):
            with self.subTest(relative=relative):
                rejected = self.invoke("fingerprints", "--root", self.root, input=json.dumps([relative]))
                self.assertEqual(2, rejected.returncode)
        other = self.root / "other-project"
        other.mkdir()
        env = {**os.environ, "AGENT_WORKFLOW_PROJECT_ROOT": str(self.root)}
        for command in ("fingerprints", "scratch", "cleanup-scratch"):
            with self.subTest(command=command):
                rejected = self.invoke(command, "--root", other, input='["graph.json"]', env=env)
                self.assertEqual(2, rejected.returncode)
                self.assertIn("项目根", rejected.stderr)

    def test_scratch_workspace_reuses_deterministic_slot_and_cleans_up_at_closeout(self):
        first = self.invoke("scratch", "--root", self.root, "--request-id", "req-audit-01")
        self.assertEqual(0, first.returncode, first.stderr)
        self.addCleanup(lambda: self._remove_cli_scratch("req-audit-01"))
        payload1 = json.loads(first.stdout)
        self.assertFalse(payload1["reused"])
        self.assertEqual("req-audit-01", payload1["request_id"])
        scratch_dir = Path(payload1["scratch_dir"])
        self.assertTrue(scratch_dir.is_dir())
        (scratch_dir / "evidence.log").write_text("round 1\n", encoding="utf-8")
        readonly_dir = scratch_dir / "readonly-build"
        readonly_dir.mkdir()
        readonly_file = readonly_dir / "artifact.bin"
        readonly_file.write_bytes(b"readonly-artifact")
        readonly_file.chmod(0o444)
        readonly_dir.chmod(0o500)

        second = self.invoke("scratch", "--root", self.root, "--request-id", "req-audit-01")
        self.assertEqual(0, second.returncode, second.stderr)
        payload2 = json.loads(second.stdout)
        self.assertEqual(payload1["scratch_dir"], payload2["scratch_dir"])
        self.assertTrue(payload2["reused"])
        self.assertEqual("round 1\n", (scratch_dir / "evidence.log").read_text(encoding="utf-8"))

        cleanup_args = ("cleanup-scratch", "--root", self.root, "--request-id", "req-audit-01")
        preview = self.invoke(*cleanup_args, "--dry-run", "--keep", "evidence.log")
        self.assertEqual(0, preview.returncode, preview.stderr)
        preview_payload = json.loads(preview.stdout)
        self.assertEqual("metadata", preview_payload["snapshot_kind"])
        self.assertEqual(0, preview_payload["removed_files"])
        self.assertEqual(["evidence.log"], preview_payload["kept_files"])
        self.assertEqual(len(b"readonly-artifact"), preview_payload["planned_logical_bytes"])
        cleaned = self.invoke(*cleanup_args, "--keep", "evidence.log", "--expect-sha256", preview_payload["snapshot_sha256"])
        self.assertEqual(0, cleaned.returncode, cleaned.stderr)
        cleaned_payload = json.loads(cleaned.stdout)
        self.assertTrue(cleaned_payload["cleaned"])
        self.assertEqual(1, cleaned_payload["removed_files"])
        self.assertEqual(len(b"readonly-artifact"), cleaned_payload["removed_logical_bytes"])
        self.assertNotIn("reclaimed_bytes", cleaned_payload)
        self.assertEqual("round 1\n", (scratch_dir / "evidence.log").read_text(encoding="utf-8"))
        self.assertFalse(readonly_dir.exists())
        final_preview = self.invoke(*cleanup_args, "--dry-run")
        self.assertEqual(0, final_preview.returncode, final_preview.stderr)
        final = self.invoke(*cleanup_args, "--expect-sha256", json.loads(final_preview.stdout)["snapshot_sha256"])
        self.assertEqual(0, final.returncode, final.stderr)
        self.assertFalse(scratch_dir.exists())

        for bad_id in ("", " ", "\t"):
            with self.subTest(bad_id=bad_id):
                invalid = self.invoke("scratch", "--root", self.root, "--request-id", bad_id)
                self.assertEqual(2, invalid.returncode)
                self.assertIn("error", json.loads(invalid.stderr))

    def test_cleanup_options_are_scoped_and_deletion_requires_a_matching_preview(self):
        """真实 CLI 拒绝绕过预览，以及把删除选项误交给图操作／只读查询。"""
        scratch = self.invoke("scratch", "--root", self.root, "--request-id", "cli-contract")
        target = Path(json.loads(scratch.stdout)["scratch_dir"])
        self.addCleanup(lambda: self._remove_cli_scratch("cli-contract"))
        evidence = target / "keep.log"
        evidence.write_bytes(b"needed")
        args = ("cleanup-scratch", "--root", self.root, "--request-id", "cli-contract")
        invalid = (
            args,
            (*args, "--dry-run", "--expect-sha256", "0" * 64),
            ("cleanup-scratch", "--root", self.root, "--all", "--dry-run", "--keep", "keep.log"),
            (*args, "--all", "--dry-run"),
            ("cleanup-scratch", "--root", self.root, "--dry-run"),
        )
        for command in invalid:
            with self.subTest(command=command):
                result = self.invoke(*command)
                self.assertEqual(2, result.returncode, result.stdout)
                self.assertEqual(b"needed", evidence.read_bytes())
        for command in ("validate", "ready", "qa-ready", "capacity", "init", "update", "task", "fingerprints", "scratch", "continuation"):
            for option in (("--dry-run",), ("--keep", "keep.log")):
                if command == "update" and option == ("--dry-run",):
                    # 当前 CLI 同时允许 update 的独占 replan 预览；普通更新仍不能
                    # 借 dry-run 绕过 CAS 或进入写入。提供真实原件而不是空 stdin。
                    body = self.source.read_bytes()
                    result = self.invoke("update", "--input", self.source, "--root", self.root,
                                         "--expect-sha256", records.digest(body), "--patch", "-", "--dry-run",
                                         input=json.dumps({"tasks": {"api": {"append": {"acceptance_evidence": ["new"]}}}}))
                    self.assertEqual(2, result.returncode)
                    self.assertIn("exclusive replan", json.loads(result.stderr)["error"])
                    self.assertEqual(body, self.source.read_bytes())
                    continue
                with self.subTest(command=command, option=option):
                    result = self.invoke(command, *option)
                    self.assertEqual(2, result.returncode)
                    self.assertIn("only to cleanup-scratch", json.loads(result.stderr)["error"])
        preview = self.invoke(*args, "--dry-run")
        evidence.write_bytes(b"changed after preview")
        result = self.invoke(*args, "--expect-sha256", json.loads(preview.stdout)["snapshot_sha256"])
        self.assertEqual(2, result.returncode)
        failure = json.loads(result.stderr)
        self.assertEqual("failed", failure["status"])
        self.assertEqual(0, failure["removed_files"])
        self.assertEqual(0, failure["removed_logical_bytes"])
        self.assertEqual(b"changed after preview", evidence.read_bytes())

    def _remove_cli_scratch(self, request_id):
        """夹具也使用当前预览合同清理，避免留下本测试新建的请求目录。"""
        preview = records.cleanup_scratch(self.root, request_id, dry_run=True)
        records.cleanup_scratch(self.root, request_id, expected=preview["snapshot_sha256"])


class ScratchWorkspaceTest(unittest.TestCase):
    """真实文件系统回归：任务身份映射、目录替换及目录外数据保护。"""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="workflow-scratch-safety-")
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.project = self.home / "project"
        self.project.mkdir()
        temp_root_patch = patch.object(records.tempfile, "gettempdir", return_value=str(self.home))
        temp_root_patch.start()
        self.addCleanup(temp_root_patch.stop)

    def clean(self, request_id=None, *, remove_all=False, keep=()):
        preview = records.cleanup_scratch(self.project, request_id, remove_all=remove_all,
                                          keep=keep, dry_run=True)
        return records.cleanup_scratch(self.project, request_id, remove_all=remove_all,
                                       keep=keep, expected=preview["snapshot_sha256"])

    def test_cleanup_preserves_registered_writer_delivery_and_rechecks_each_original(self):
        from lib.harness.dispatch import task_pool
        from lib.harness.settlement.closeout import keep_scratch
        from lib.harness.task_graph.model import TaskGraphError
        from tests.harness.dispatch.test_writer_qa_handoff import WriterQAHandoffTest

        writer = WriterQAHandoffTest()
        writer.setUp()
        self.addCleanup(writer.doCleanups)
        command = "cat src/one"
        writer.start(checks=[command])
        proof = writer.run_delivery(command, "src/one")
        delivery = writer.advance(codex_rollout=writer.rollout(), scope=None)
        self.assertEqual("BUILD_VERIFIED", delivery["writer"]["state"], delivery)
        check, = proof["checks"]
        pack = Path(proof["task_pack"]["path"])
        self.assertFalse(pack.exists())
        self.assertTrue(records.record_path(pack).is_file())
        original = records.record_path(writer.original)
        source = writer.load()

        def kept():
            return keep_scratch(writer.scratch, [(original, source)], ())

        retained = (writer.verification, check["output"], check["run_evidence"])
        expected = {Path(ref["path"]).name for ref in retained}
        self.assertEqual(expected, set(kept()))
        for ref in (*retained, proof["task_pack"]):
            stored = records.record_path(Path(ref["path"]))
            with self.subTest(original=ref["path"]):
                before = stored.read_bytes()
                try:
                    stored.write_bytes(before + b" ")
                    with self.assertRaisesRegex(TaskGraphError, "fingerprint changed"):
                        kept()
                finally:
                    stored.write_bytes(before)

        evidence = source["tasks"][0]["acceptance_evidence"]
        prefix = task_pool.BUILD_VERIFICATION_PREFIX
        receipt = records.decode(evidence[-1].removeprefix(prefix))
        for field, replacement in (("task_pack", check["output"]), ("checks", []), ("files", {}),
                                   ("native_result", {})):
            with self.subTest(field=field):
                evidence[-1] = prefix + json.dumps({**receipt, field: replacement}, ensure_ascii=False, sort_keys=True)
                with self.assertRaisesRegex(TaskGraphError, "registered delivery"):
                    kept()

    def test_cleanup_preserves_supplemental_writer_receipt_and_independent_output(self):
        from lib.harness.settlement.closeout import keep_scratch

        fixture = RecordCliTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        (fixture.root / "src").mkdir()
        state = self.home / "state"
        state.mkdir(mode=0o700)
        self.enterContext(patch.dict(os.environ, {"AWF_TASK_POOL_STATE_HOME": str(state), "TMPDIR": str(self.home)}))
        fixture.register_historical_supplement("codex:fixture-parent", "scratch-supplement")
        original = fixture.root / "supplemental.json"
        source = records.decode(records.read_record(original))
        slot = Path(records.scratch_workspace(fixture.root, "scratch-supplement")["scratch_dir"])
        self.assertEqual(("supplemental-build.json", "supplemental-build.log"),
                         keep_scratch(slot, [(records.record_path(original), source)], ()))

    def test_existing_graph_ids_map_to_safe_distinct_directories(self):
        ids = ("需求-文档复用", "issue:123", "feature/reuse", "../escape", "CON", "r" * 129,
               "Request-A", "request-a")
        paths = []
        for request_id in ids:
            with self.subTest(request_id=request_id):
                payload = graph()
                payload["request_id"] = payload["tasks"][0]["request_id"] = request_id
                self.assertEqual("valid", _execute("validate", payload)["status"])
                allocated = records.scratch_workspace(self.project, request_id)
                self.assertEqual(request_id, allocated["request_id"])
                path = Path(allocated["scratch_dir"])
                self.assertEqual(Path(allocated["project_scratch_root"]), path.parent)
                self.assertEqual(path, Path(records.scratch_workspace(self.project, request_id)["scratch_dir"]))
                paths.append(path)
        self.assertEqual(len(ids), len({path.name for path in paths}))
        # 即便底层文件系统忽略大小写，不同请求也必须保留各自的文件。
        evidence = paths[-2] / "active.log"
        evidence.write_text("keep active request", encoding="utf-8")
        self.assertFalse(paths[-2].samefile(paths[-1]))
        self.clean(ids[-1])
        self.assertEqual("keep active request", evidence.read_text(encoding="utf-8"))

    def test_directory_swapped_before_open_never_follows_external_link(self):
        target = Path(records.scratch_workspace(self.project, "race")["scratch_dir"])
        nested = target / "build"
        nested.mkdir()
        external = self.home / "external"
        external.mkdir()
        victim = external / "important.txt"
        victim.write_bytes(b"keep outside data")
        original_open = records.os.open
        original_remove = records._remove_scratch_tree
        swapped = False
        applying = False
        preview = records.cleanup_scratch(self.project, "race", dry_run=True)

        def mark_apply(parent, name, relative, *args):
            nonlocal applying
            applying = applying or relative == "build"
            return original_remove(parent, name, relative, *args)

        def replace_before_open(name, flags, *args, **kwargs):
            nonlocal swapped
            if name == "build" and applying and not swapped:
                swapped = True
                nested.rename(self.home / "original-build")
                nested.symlink_to(external, target_is_directory=True)
            return original_open(name, flags, *args, **kwargs)

        with patch.object(records.os, "open", side_effect=replace_before_open), \
                patch.object(records, "_remove_scratch_tree", side_effect=mark_apply):
            with self.assertRaises((OSError, ValueError)):
                records.cleanup_scratch(self.project, "race", expected=preview["snapshot_sha256"])
        self.assertTrue(swapped)
        self.assertEqual(b"keep outside data", victim.read_bytes())

    def test_opened_directory_swap_keeps_traversal_on_original_identity(self):
        target = Path(records.scratch_workspace(self.project, "opened-race")["scratch_dir"])
        nested = target / "build"
        nested.mkdir()
        (nested / "owned.bin").write_bytes(b"task artifact")
        nested_identity = nested.stat().st_ino
        external = self.home / "external"
        external.mkdir()
        victim = external / "important.txt"
        victim.write_bytes(b"keep outside data")
        original_listdir = records.os.listdir
        original_remove = records._remove_scratch_tree
        swapped = False
        applying = False
        preview = records.cleanup_scratch(self.project, "opened-race", dry_run=True)

        def mark_apply(parent, name, relative, *args):
            nonlocal applying
            applying = applying or relative == "build"
            return original_remove(parent, name, relative, *args)

        def replace_before_listdir(descriptor):
            nonlocal swapped
            if applying and records.os.fstat(descriptor).st_ino == nested_identity and not swapped:
                swapped = True
                nested.rename(self.home / "original-build")
                nested.symlink_to(external, target_is_directory=True)
            return original_listdir(descriptor)

        with patch.object(records.os, "listdir", side_effect=replace_before_listdir), \
                patch.object(records, "_remove_scratch_tree", side_effect=mark_apply):
            with self.assertRaisesRegex(ValueError, "changed while cleaning"):
                records.cleanup_scratch(self.project, "opened-race", expected=preview["snapshot_sha256"])
        self.assertTrue(swapped)
        self.assertEqual(b"keep outside data", victim.read_bytes())

    def test_symlinks_and_hardlinks_never_change_external_contents_or_permissions(self):
        target = Path(records.scratch_workspace(self.project, "links")["scratch_dir"])
        external = self.home / "external"
        external.mkdir()
        victim = external / "important.txt"
        victim.write_bytes(b"keep outside data")
        victim.chmod(0o444)
        (target / "external-directory").symlink_to(external, target_is_directory=True)
        os.link(victim, target / "hardlink")
        if os.name == "nt":
            # Windows 原后端拒绝链接，不把 POSIX 解绑策略冒充为原生平台的保证。
            with self.assertRaises(records.ScratchCleanupError):
                self.clean("links")
        else:
            result = self.clean("links")
            self.assertEqual(len(b"keep outside data"), result["removed_logical_bytes"])
        self.assertEqual(b"keep outside data", victim.read_bytes())
        self.assertEqual(0o444, stat.S_IMODE(victim.stat().st_mode))
        if os.name != "nt":
            self.assertFalse(target.exists())
            self.assertFalse(self.clean("links")["cleaned"])

    def test_target_symlink_is_rejected_and_all_cleanup_preserves_other_projects(self):
        target = Path(records.scratch_workspace(self.project, "linked-target")["scratch_dir"])
        external = self.home / "external"
        external.mkdir()
        target.rmdir()
        target.symlink_to(external, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "not a link"):
            records.cleanup_scratch(self.project, "linked-target", dry_run=True)
        self.assertTrue(target.is_symlink())
        target.unlink()
        other_project = self.home / "other-project"
        other_project.mkdir()
        other = Path(records.scratch_workspace(other_project, "same-id")["scratch_dir"])
        (other / "keep.log").write_bytes(b"other project")
        own = Path(records.scratch_workspace(self.project, "own")["scratch_dir"])
        (own / "remove.log").write_bytes(b"own project")
        legacy = own.parent / "legacy-request"
        legacy.mkdir()
        (legacy / "keep.log").write_bytes(b"unadopted legacy data")
        self.assertTrue(self.clean(remove_all=True)["cleaned"])
        self.assertFalse(own.exists())
        self.assertEqual(b"unadopted legacy data", (legacy / "keep.log").read_bytes())
        self.assertEqual(b"other project", (other / "keep.log").read_bytes())

    def test_legacy_hash_shaped_id_is_never_adopted_or_cleaned(self):
        """旧 ID 可以恰好符合新哈希格式，迁移隔离必须依靠独立容器而非名称猜测。"""
        base = records._project_scratch_base(self.project)
        legacy = self.home / "agent-workflow-scratch" / base.name / records._validated_scratch_slot("current")
        legacy.mkdir(parents=True)
        evidence = legacy / "keep.log"
        evidence.write_bytes(b"unfinished legacy task")
        current = records.scratch_workspace(self.project, "current")
        self.assertFalse(current["reused"])
        self.assertFalse(legacy.samefile(current["scratch_dir"]))
        self.clean(remove_all=True)
        self.assertEqual(b"unfinished legacy task", evidence.read_bytes())

    def test_antigravity_handoff_only_previews_current_slot_and_preserves_external_pool(self):
        from lib.hosts.antigravity_handoff import ANTIGRAVITY_HANDOFF

        legacy = Path(records.scratch_workspace(self.project, "agy")["scratch_dir"])
        (legacy / "original.json").write_bytes(b"existing task")
        index = legacy.parent / "task-pools" / "pm" / "index.json"
        index.parent.mkdir(parents=True)
        index.write_bytes(b"existing index")

        def cleanup(**options):
            return records.cleanup_scratch(self.project, "agy", handoff=ANTIGRAVITY_HANDOFF, **options)

        # 当前 AGY 槽为空时也不得回查系统临时目录的同名请求。
        with self.assertRaisesRegex(records.ScratchCleanupError, "keep path must be an existing regular file"):
            cleanup(dry_run=True, keep=("original.json",))
        old_preview = records.cleanup_scratch(self.project, "agy", dry_run=True, keep=("original.json",))
        self.assertEqual(str(legacy), old_preview["target"])
        current = Path(records.scratch_workspace(self.project, "agy", handoff=ANTIGRAVITY_HANDOFF)["scratch_dir"])
        self.assertEqual(self.project / ".awf/agy-requests", current.parent)
        self.assertEqual(b"*\n", (current.parent / ".gitignore").read_bytes())
        (current / "original.json").write_bytes(b"current evidence")
        (current / "discard.log").write_bytes(b"temporary output")
        # 旧预览即使和当前槽有同名文件，也不能被当成另一物理目录的删除授权。
        with self.assertRaisesRegex(ValueError, "snapshot changed"):
            cleanup(expected=old_preview["snapshot_sha256"], keep=("original.json",))
        preview = cleanup(dry_run=True, keep=("original.json",))
        self.assertEqual(str(current), preview["target"])
        self.assertTrue(cleanup(expected=preview["snapshot_sha256"], keep=("original.json",))["cleaned"])
        self.assertEqual(b"current evidence", (current / "original.json").read_bytes())
        self.assertFalse((current / "discard.log").exists())
        self.assertEqual(b"existing task", (legacy / "original.json").read_bytes())
        self.assertEqual(b"existing index", index.read_bytes())

    @unittest.skipIf(os.name == "nt" or getattr(os, "geteuid", lambda: 0)() == 0,
                     "需要普通 POSIX 用户验证目录读取权限")
    def test_unreadable_directory_is_preserved_with_error(self):
        """无法安全打开时拒绝清理，不为绕过权限而恢复按路径 chmod 的竞态。"""
        target = Path(records.scratch_workspace(self.project, "unreadable")["scratch_dir"])
        nested = target / "restricted"
        nested.mkdir()
        evidence = nested / "keep.log"
        evidence.write_bytes(b"keep inaccessible artifacts")
        nested.chmod(0o100)
        try:
            with self.assertRaises(records.ScratchCleanupError) as failure:
                records.cleanup_scratch(self.project, "unreadable", dry_run=True)
            self.assertIsInstance(failure.exception.__cause__, PermissionError)
            self.assertEqual(0, failure.exception.report["removed_files"])
        finally:
            nested.chmod(0o700)
        self.assertEqual(b"keep inaccessible artifacts", evidence.read_bytes())

    def test_preview_is_read_only_missing_target_is_not_created_and_sample_is_bounded(self):
        """预览无需先分配资源，也不为读取只读目录扩权或把完整清单输出到终端。"""
        base = records._project_scratch_base(self.project)
        missing = records.cleanup_scratch(self.project, "missing", dry_run=True)
        self.assertFalse(missing["exists"])
        self.assertFalse(base.exists())
        self.assertEqual(0, missing["planned_logical_bytes"])
        applied = records.cleanup_scratch(self.project, "missing", expected=missing["snapshot_sha256"])
        self.assertFalse(applied["cleaned"])
        self.assertFalse(base.exists())
        target = Path(records.scratch_workspace(self.project, "preview")["scratch_dir"])
        for index in range(records.SCRATCH_SAMPLE_LIMIT + 3):
            (target / f"{index:02d}.bin").write_bytes(b"abc")
        target.chmod(0o500)
        before = target.stat()
        with patch.object(records.os, "fchmod", side_effect=AssertionError("preview must not chmod")):
            preview = records.cleanup_scratch(self.project, "preview", dry_run=True)
        after = target.stat()
        self.assertEqual((before.st_mode, before.st_mtime_ns, before.st_ctime_ns),
                         (after.st_mode, after.st_mtime_ns, after.st_ctime_ns))
        self.assertEqual(records.SCRATCH_SAMPLE_LIMIT + 3, preview["planned_files"])
        self.assertEqual(3 * preview["planned_files"], preview["planned_logical_bytes"])
        self.assertEqual(records.SCRATCH_SAMPLE_LIMIT, len(preview["candidate_sample"]))
        self.assertTrue(preview["candidate_sample_truncated"])
        self.assertEqual("metadata", preview["snapshot_kind"])
        self.assertEqual(0, preview["removed_files"])
        self.clean("preview")

    def test_keep_precise_nested_files_removes_siblings_and_restores_ancestor_modes(self):
        target = Path(records.scratch_workspace(self.project, "keep")["scratch_dir"])
        logs = target / "logs"
        logs.mkdir()
        evidence = logs / "accepted.log"
        evidence.write_bytes(b"complete evidence")
        (logs / "round.tmp").write_bytes(b"remove sibling")
        (target / "build.tmp").write_bytes(b"remove build")
        logs.chmod(0o500)
        target.chmod(0o500)
        keep = ("logs/accepted.log",)
        preview = records.cleanup_scratch(self.project, "keep", keep=keep, dry_run=True)
        self.assertEqual(2, preview["planned_files"])
        self.assertEqual(0, preview["planned_directories"])
        result = records.cleanup_scratch(self.project, "keep", keep=keep, expected=preview["snapshot_sha256"])
        self.assertEqual(b"complete evidence", evidence.read_bytes())
        self.assertEqual(["accepted.log"], sorted(path.name for path in logs.iterdir()))
        self.assertEqual(["logs"], sorted(path.name for path in target.iterdir()))
        self.assertEqual(0o500, stat.S_IMODE(logs.stat().st_mode))
        self.assertEqual(0o500, stat.S_IMODE(target.stat().st_mode))
        self.assertEqual(len(b"remove siblingremove build"), result["removed_logical_bytes"])
        self.clean("keep")

    def test_keep_rejects_missing_directories_links_and_unnormalized_paths_before_deletion(self):
        target = Path(records.scratch_workspace(self.project, "bad-keep")["scratch_dir"])
        ordinary = target / "ordinary.log"
        ordinary.write_bytes(b"must survive")
        (target / "directory").mkdir()
        external = self.home / "external"
        external.mkdir()
        (external / "outside.log").write_bytes(b"outside")
        (target / "linked").symlink_to(external, target_is_directory=True)
        (target / "file-link").symlink_to(ordinary)
        bad_paths = ("missing.log", "directory", "linked/outside.log", "file-link", ".", "../ordinary.log",
                     "./ordinary.log", "ordinary.log/", "/ordinary.log", "C:/ordinary.log", "a\\b",
                     "directory//file", "*.log", "[ordinary].log", "bad\0name")
        for keep_path in bad_paths:
            with self.subTest(keep=keep_path):
                with self.assertRaises(ValueError):
                    records.cleanup_scratch(self.project, "bad-keep", dry_run=True, keep=(keep_path,))
                self.assertEqual(b"must survive", ordinary.read_bytes())
                self.assertTrue((target / "linked").is_symlink())

    def test_snapshot_binds_request_keep_and_visible_metadata_changes(self):
        """只读预览的摘要绑定完整集合；任何可见变化都不能沿用旧删除许可。"""
        for mutation in ("new", "replacement", "append", "same-size", "keep-set", "other-target"):
            request_id = "changed-" + mutation
            target = Path(records.scratch_workspace(self.project, request_id)["scratch_dir"])
            evidence = target / "evidence.log"
            evidence.write_bytes(b"original")
            disposable = target / "disposable.tmp"
            disposable.write_bytes(b"scratch")
            preview = records.cleanup_scratch(self.project, request_id, dry_run=True)
            kwargs = {}
            if mutation == "new":
                (target / "late.log").write_bytes(b"late")
            elif mutation == "replacement":
                replacement = target / "replacement"
                replacement.write_bytes(b"new inode")
                replacement.replace(evidence)
            elif mutation == "append":
                with evidence.open("ab") as output:
                    output.write(b" appended")
            elif mutation == "same-size":
                before = evidence.stat()
                evidence.write_bytes(b"modified")
                # 明确制造可见 mtime 差异，不依赖文件系统的时钟粒度或 Windows ctime 语义。
                os.utime(evidence, ns=(before.st_atime_ns, before.st_mtime_ns + 1000000000))
            elif mutation == "keep-set":
                kwargs["keep"] = ("evidence.log",)
            else:
                request_id = "different-request"
                Path(records.scratch_workspace(self.project, request_id)["scratch_dir"]).joinpath("keep").write_bytes(b"other")
            with self.subTest(mutation=mutation), self.assertRaisesRegex(records.ScratchCleanupError, "snapshot changed") as failure:
                records.cleanup_scratch(self.project, request_id, expected=preview["snapshot_sha256"], **kwargs)
            self.assertEqual(0, failure.exception.report["removed_files"])
            self.assertEqual(b"scratch", disposable.read_bytes())
            self.assertTrue(evidence.exists())

    def test_inflight_new_file_is_preserved_and_failure_counts_successful_deletions(self):
        target = Path(records.scratch_workspace(self.project, "late-file")["scratch_dir"])
        (target / "00-first").write_bytes(b"first")
        (target / "01-next").write_bytes(b"next")
        preview = records.cleanup_scratch(self.project, "late-file", dry_run=True)
        original_unlink = records.os.unlink

        def add_after_unlink(name, **kwargs):
            original_unlink(name, **kwargs)
            if name == "00-first":
                (target / "new.log").write_bytes(b"do not adopt")

        with patch.object(records.os, "unlink", side_effect=add_after_unlink):
            with self.assertRaisesRegex(records.ScratchCleanupError, "entries changed") as failure:
                records.cleanup_scratch(self.project, "late-file", expected=preview["snapshot_sha256"])
        self.assertEqual(2, failure.exception.report["removed_files"])
        self.assertEqual(len(b"firstnext"), failure.exception.report["removed_logical_bytes"])
        self.assertEqual(b"do not adopt", (target / "new.log").read_bytes())
        self.assertFalse((target / "01-next").exists())

    def test_inflight_file_change_is_not_unlinked_and_failed_ancestors_restore_permissions(self):
        target = Path(records.scratch_workspace(self.project, "late-write")["scratch_dir"])
        (target / "00-first").write_bytes(b"first")
        next_file = target / "01-next"
        next_file.write_bytes(b"next")
        target.chmod(0o500)
        preview = records.cleanup_scratch(self.project, "late-write", dry_run=True)
        original_remove = records._remove_scratch_tree

        def write_before_remove(parent, name, relative, *args):
            if relative == "01-next":
                next_file.write_bytes(b"active writer")
            return original_remove(parent, name, relative, *args)

        with patch.object(records, "_remove_scratch_tree", side_effect=write_before_remove):
            with self.assertRaisesRegex(records.ScratchCleanupError, "entry changed") as failure:
                records.cleanup_scratch(self.project, "late-write", expected=preview["snapshot_sha256"])
        self.assertEqual(1, failure.exception.report["removed_files"])
        self.assertEqual(b"active writer", next_file.read_bytes())
        self.assertEqual(0o500, stat.S_IMODE(target.stat().st_mode))
        self.clean("late-write")

    def test_deletion_failures_report_exact_counts_including_post_delete_errors(self):
        for after_delete in (False, True):
            request_id = f"delete-error-{after_delete}"
            target = Path(records.scratch_workspace(self.project, request_id)["scratch_dir"])
            (target / "00-first").write_bytes(b"first")
            (target / "01-failure").write_bytes(b"failure")
            preview = records.cleanup_scratch(self.project, request_id, dry_run=True)
            original_unlink = records.os.unlink

            def fail(name, **kwargs):
                if name == "01-failure":
                    if after_delete:
                        original_unlink(name, **kwargs)
                    raise PermissionError("simulated delete/flush failure")
                original_unlink(name, **kwargs)

            with self.subTest(after_delete=after_delete), patch.object(records.os, "unlink", side_effect=fail):
                with self.assertRaises(records.ScratchCleanupError) as failure:
                    records.cleanup_scratch(self.project, request_id, expected=preview["snapshot_sha256"])
            report = failure.exception.report
            self.assertEqual("failed", report["status"])
            self.assertEqual(2 if after_delete else 1, report["removed_files"])
            self.assertEqual(len(b"firstfailure") if after_delete else len(b"first"), report["removed_logical_bytes"])
            self.assertEqual(not after_delete, (target / "01-failure").exists())

    @unittest.skipIf(os.name == "nt", "Windows 原后端明确拒绝硬链接")
    def test_multiple_hardlinks_allow_own_unlinks_and_preserve_a_retained_alias(self):
        target = Path(records.scratch_workspace(self.project, "hardlinks")["scratch_dir"])
        evidence = target / "keep.log"
        evidence.write_bytes(b"one inode")
        evidence.chmod(0o444)
        os.link(evidence, target / "00-alias")
        os.link(evidence, target / "01-alias")
        result = self.clean("hardlinks", keep=("keep.log",))
        self.assertEqual(2, result["removed_files"])
        self.assertEqual(2 * len(b"one inode"), result["removed_logical_bytes"])
        self.assertEqual(b"one inode", evidence.read_bytes())
        self.assertEqual(0o444, stat.S_IMODE(evidence.stat().st_mode))
        self.assertEqual(1, evidence.stat().st_nlink)

    def test_large_sparse_file_uses_metadata_without_content_reads_or_size_limit(self):
        target = Path(records.scratch_workspace(self.project, "large")["scratch_dir"])
        sparse = target / "large.bin"
        logical_size = 128 * 1024 * 1024 + 17
        with sparse.open("wb") as output:
            output.truncate(logical_size)
        # 文件确实大于旧条件删除 helper 的上限；清理不读取内容，因此不调用该 helper。
        with patch.object(records.os, "read", side_effect=AssertionError("cleanup must not read file contents")):
            preview = records.cleanup_scratch(self.project, "large", dry_run=True)
            result = records.cleanup_scratch(self.project, "large", expected=preview["snapshot_sha256"])
        self.assertEqual(logical_size, preview["planned_logical_bytes"])
        self.assertEqual(logical_size, result["removed_logical_bytes"])
        self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
