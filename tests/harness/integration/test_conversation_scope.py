"""从三个发行包运行原调度入口。自然语言及宿主工具行为另由公共逐轮剧本验收。"""

from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from tests.harness.qa.test_qa_handoff import qa_task_pack
from tests.packaging.test_plugin_delivery import PACK, builder, isolated_environment
from tests.harness.integration.test_plugin_workflow_contract import visual_request
from tests.harness.task_graph.test_task_graph_init import ADAPTER, BUILTIN_ENGINEERING, decisions


def project_files(root: Path) -> dict:
    """包含目录和隐藏文件，确保提前创建空图、适配器目录或覆盖旧文件都能观察到。"""
    return {path.relative_to(root): path.read_bytes() if path.is_file() else None
            for path in root.rglob("*")}


class ConversationScopeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # 源码夹具不能借用启动验证器的安装根。发行包子进程仍通过自身入口定位物理来源。
        cls.enterClassContext(patch.dict(os.environ))
        os.environ.pop("AGENT_WORKFLOW_PLUGIN_ROOT", None)
        temporary = tempfile.TemporaryDirectory(prefix="awf-conversation-scope-")
        cls.addClassCleanup(temporary.cleanup)
        cls.root = Path(temporary.name).resolve()
        cls.packages = {}
        for host in builder.HOSTS:
            archive = builder.build(PACK, cls.root / "archives", host)
            installed = cls.root / host
            installed.mkdir()
            builder.unpack_archive(archive, installed)
            cls.packages[host] = installed

    def setUp(self):
        # 调用进程的 cwd 是含同名文件的相邻项目，所有 project 参数显式指向本项目。
        # 两个项目的初始内容有意不同，可以发现误用 cwd 或跨项目写入。
        temporary = tempfile.TemporaryDirectory(dir=self.root)
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name)
        self.pm = "codex:" + str(uuid4())
        self.project = self.workspace / "settings"
        self.neighbor = self.workspace / "neighbor"
        for project in (self.project, self.neighbor):
            project.mkdir()
            (project / "project.yaml").write_text(ADAPTER, encoding="utf-8")
            (project / "settings.txt").write_text(project.name, encoding="utf-8")
        baseline = project_files(self.neighbor)
        self.addCleanup(lambda: self.assertEqual(baseline, project_files(self.neighbor)))

    def invoke(self, host, *args, value=None, code=0, helper="lib/task_graph_cli.py", entry_root=None):
        env = isolated_environment(self.workspace)
        command = [sys.executable, "-IB", self.packages[host] / "plugins/source_pack.py",
                   "helper", "--project", entry_root or self.project, helper]
        result = subprocess.run(
            [*command, *map(str, args)], cwd=self.neighbor, env=env,
            input=json.dumps(value, ensure_ascii=False) if value is not None else None,
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(code, result.returncode, result.stdout + result.stderr)
        return json.loads(result.stdout if code in (0, 1) else result.stderr)

    def test_prospective_qa_checks_known_web_sources_and_clauses_before_dispatch(self):
        pack = qa_task_pack()
        pack["task"].pop("agent_ref")
        pack["task"]["state"] = "DECLARED"
        contract = pack["standards_contract"]
        index = self.project / contract["index_path"]
        web = self.project / contract["root"] / "WEB.md"
        web.parent.mkdir(parents=True)
        index.write_bytes(b"# Standards\n")
        contract["index_fingerprint"] = hashlib.sha256(index.read_bytes()).hexdigest()
        # 正例的冻结规则必须来自当时真实可读的规范。旧夹具的全 f SHA 与文件
        # 无关，严格预检理应拒绝；下方独立保留旧摘要反例，不放宽产品校验。
        general = self.project / contract["leaves"][0]["path"]
        general.write_bytes(b"# General standards\n- Domain: engineering\n\n"
                            b"- [eng-source-boundary] [hard] Preserve source boundaries.\n")
        stale_fingerprint = contract["leaves"][0]["content_fingerprint"]
        self.assertEqual("f" * 64, stale_fingerprint)
        contract["leaves"][0]["content_fingerprint"] = hashlib.sha256(general.read_bytes()).hexdigest()
        web.write_bytes(b"# Web\n- Domain: engineering\n\n- [eng-web-keyboard] [hard] Verify keyboard focus.\n"
                        b"- [eng-web-motion] [advisory] Provide reduced motion when applicable.\n")
        choice = {"path": "docs/standards/WEB.md", "content_fingerprint": hashlib.sha256(web.read_bytes()).hexdigest(),
                  "rule_ids": ["eng-web-keyboard"]}
        current = self.workspace / "prospective-qa.json"
        args = ("preflight-standards", "--task-pack", current)
        helper = "lib/delivery/qa_handoff_cli.py"

        def check(host, code, expected):
            result = self.invoke(host, *args, helper=helper, value=[choice], code=code)
            if code == 2:
                self.assertIn(expected, result["error"])
            else:
                self.assertEqual(hashlib.sha256(current.read_bytes()).hexdigest(), result["task_pack_sha256"])
                if code == 1:
                    self.assertEqual("needs_review", result["status"])
                    self.assertTrue(any(expected in issue.get("detail", "") for issue in result["issues"]), result)
                else:
                    self.assertEqual(expected, result["status"])

        for host in self.packages:
            with self.subTest(host=host):
                fixture = copy.deepcopy(pack)
                current.write_text(json.dumps(fixture), encoding="utf-8")
                check(host, 2, "omits applicable standards source")
                leaf = {**choice, "domain": "engineering", "rule_ids": ["eng-web-motion"]}
                fixture["standards_contract"]["leaves"].append(leaf)
                current.write_text(json.dumps(fixture), encoding="utf-8")
                check(host, 2, "omits applicable standards rules")
                leaf["rule_ids"] = choice["rule_ids"]
                current.write_text(json.dumps(fixture), encoding="utf-8")
                check(host, 0, "matched")
                fixture["standards_contract"]["leaves"][0]["content_fingerprint"] = stale_fingerprint
                current.write_text(json.dumps(fixture), encoding="utf-8")
                check(host, 1, "prospective QA standards source is stale: docs/standards/GENERAL.md")
                fixture["standards_contract"]["leaves"][0]["content_fingerprint"] = contract["leaves"][0]["content_fingerprint"]
                current.write_text(json.dumps(fixture), encoding="utf-8")
        web.write_bytes(web.read_bytes() + b"\nRevised.")
        check("codex", 2, "standards source is stale")

    def native_pm_entry(self, host, package):
        if host == "codex":
            hook = subprocess.run(
                ["bash", str(package / "lib/python_runtime.sh"), "-B", str(package / "hooks/session_start.py")],
                input=json.dumps({"hook_event_name": "SessionStart", "source": "startup",
                                  "session_id": "67ee8583-6acc-42ae-9311-94d11eb12832"}),
                cwd=self.project, env=isolated_environment(self.workspace), check=True,
                capture_output=True, text=True, timeout=15,
            )
            return json.loads(hook.stdout)["hookSpecificOutput"]["additionalContext"]
        entry_path = "agents/pm.md" if host == "claude" else "rules/AGENTS.md"
        return (package / entry_path).read_text(encoding="utf-8")

    def test_native_pm_entries_distinguish_discussion_assessment_and_execution(self):
        # 三个宿主通过不同入口交付 PM 指令，Codex 的文本取自实际启动 Hook。
        # 核对用户授予不同权限时，实际打包入口能否到达正确的共享分支。
        # 模型的自然语言判断与宿主执行由配套剧本取证。
        selectors = {"codex": "$xy-workflow:xy-task-assessment",
                     "claude": "/xy-workflow:xy-task-assessment",
                     "antigravity": "/xy-task-assessment"}
        for host, package in self.packages.items():
            with self.subTest(host=host):
                paragraphs = self.native_pm_entry(host, package).splitlines()
                discussion = next((line for line in paragraphs if "**Conversation-only discussion.**" in line), "")
                assessment = next((line for line in paragraphs if "**Explicit assessment.**" in line), "")
                delegated = next((line for line in paragraphs if "**Delegated work.**" in line), "")
                self.assertIn("Ordinary discussion needs no assessment Skill", discussion)
                self.assertIn("provisional Small, Light or Full", discussion)
                self.assertRegex(assessment, r"explicit request to clarify requirements, stress-test or assess a proposal"
                                             r".*`xy-task-assessment`.*requires an explicit commission for this request")
                self.assertRegex(delegated, r"`xy-task-assessment` before deciding Small, Light or Full"
                                            r".*valid decisions for the same request.*Classify clear work directly")
                self.assertIn("When Small needs managed dispatch, use the existing Light single-task pack", delegated)
                integration = (package / f"platforms/{host}/references/pm-integration.md").read_text(encoding="utf-8")
                selector = f"`{selectors[host]}`"
                self.assertRegex(integration, r"Ordinary discussion stays in the conversation\."
                                              r".*explicit request to clarify requirements, stress-test or assess a proposal"
                                              rf".*{re.escape(selector)}.*does not authorize implementation")
                self.assertRegex(integration, rf"For every delegated implementation, use [^\n]*{re.escape(selector)} before classification")
                self.assertIn("Standalone read-only audits", integration)
                workflow = (package / "skills/xy-workflow/SKILL.md").read_text(encoding="utf-8")
                self.assertRegex(workflow, r"\*\*Explicit assessment\.\*\*.*\]\(\.\./xy-task-assessment/SKILL\.md\)"
                                           r".*requires an explicit commission for this request")
                self.assertIn("references/implementation-and-qa.md#progress-and-worker-reports", workflow)

    def test_packaged_task_assessment_selection_is_pm_only(self):
        for host, package in self.packages.items():
            assessment = (package / "skills/xy-task-assessment/SKILL.md").read_text(encoding="utf-8")
            with self.subTest(host=host, surface="catalog description"):
                self.assertRegex(assessment.split("---", 2)[1], r"(?m)^description: .*main PM session only\b")
            selection = (package / "skills/xy-workflow/references/skill-selection.md").read_text(encoding="utf-8")
            with self.subTest(host=host, surface="shared selection policy"):
                self.assertRegex(selection, r"Select `xy-task-assessment` only in the main PM session\b")

    def test_native_pm_entries_route_first_and_added_audit_scope(self):
        for host, package in self.packages.items():
            with self.subTest(host=host):
                assessment = (package / "skills/xy-task-assessment/SKILL.md").read_text(encoding="utf-8")
                self.assertIn("requires native read-only dispatch even for one bounded stream", assessment)
                self.assertIn("When the assessment needs substantive read-only investigation or test execution, "
                              "use the authorized native dispatch route", assessment)

    def test_native_pm_entries_keep_routine_results_in_the_background(self):
        # 核对三宿主实际入口中的静默、介入与收尾条款。模型是否遵守由逐轮剧本取证。
        for host, package in self.packages.items():
            with self.subTest(host=host):
                entry = self.native_pm_entry(host, package)
                if host == "codex":
                    config = json.loads((package / "hooks/hooks.json").read_bytes())
                    limit = config["hooks"]["SessionStart"][0]["hooks"][0]["additionalContextLimit"]
                    # 按 Codex 约 4 字节/token 的阈值检查，不遗漏 Hook 加入的物理路径与会话身份。
                    self.assertLessEqual(len(entry.encode("utf-8")), limit * 4)
                paragraph = next((part for part in entry.split("\n\n")
                                  if part.startswith("**Quiet reporting.**")), "")
                reporting = " ".join(paragraph.split())
                self.assertIn("bound identity, current task, scope, revision and permissions", reporting)
                self.assertIn("Verify and settle ordinary results and dispatch eligible work in the background", reporting)
                self.assertRegex(reporting, r"Update the user promptly.*must decide, authorize or help.*"
                                            r"authorized work cannot proceed.*current commitment")
                self.assertIn("Answer direct progress questions from verified facts", reporting)
                self.assertIn("Keep live work active", reporting)
                self.assertRegex(reporting, r"final user report.*every scoped deliverable.*outcome and verification.*"
                                            r"open work, risk or user action")
                self.assertNotIn("As the next action, send a separate message in the user conversation", entry)

    def test_native_pm_final_report_format_stays_out_of_worker_defaults(self):
        # 检查启动入口实际可用的指向，以及每个宿主真正交付给 Worker 的原生定义。
        reference = "product/WORKFLOW.md#pm-final-report-format"
        for host, package in self.packages.items():
            with self.subTest(host=host):
                entry = self.native_pm_entry(host, package)
                self.assertIn(f"In the PM's final user report, follow `{reference}`", entry)
                workflow = (package / "product/WORKFLOW.md").read_text(encoding="utf-8")
                self.assertIn('id="pm-final-report-format"', workflow)
                for role in builder.ROLE_SKILLS:
                    native_path = (f"native-agent-templates/codex/{role}.toml" if host == "codex"
                                   else f"agents/{role}.md")
                    instructions = (package / native_path).read_text(encoding="utf-8")
                    self.assertNotIn(reference, instructions, native_path)
                    self.assertNotIn("改了什么或发现了什么", instructions, native_path)

    def test_scope_is_checked_before_init_can_publish_a_production_task(self):
        # 客户端只把已解析的 PM 决定交给 init，不能用虚构的词表解析用户消息。
        # 对照组复用相同生产任务，只有本次请求的交付范围不同。
        proposal = decisions()
        proposal["standards"]["leaves"] = proposal["standards"]["leaves"][:1]
        proposal["standards"]["required_engineering_rule_ids"] = ["eng-common-005"]
        proposal["tasks"][0]["selected_standards"] = [BUILTIN_ENGINEERING]
        for host in self.packages:
            target = self.project / f"{host}.json"
            init = ("init", "--root", self.project, "--output", target)
            before = project_files(self.project)
            for restricted in ("discussion_only", "prototype_only"):
                with self.subTest(host=host, scope=restricted):
                    self.invoke(host, *init, value={**proposal, "request_scope": restricted}, code=2)
                    self.assertEqual(before, project_files(self.project))
            with self.subTest(host=host, scope="implementation"):
                self.invoke(host, *init, value={**proposal, "request_scope": "implementation"})
                graph = json.loads(target.read_bytes())
                self.assertEqual({proposal["request_id"]: "implementation"}, graph["request_scope"])
                self.assertEqual([], graph["approved_gates"])
                self.assertEqual([], self.invoke(host, "ready", "--input", target)["ready"])
                # 同意进入实施范围仍可能有待确认的需求。待决图可以查询，但正式
                # Writer 交接必须拒绝，且这个只读尝试不能替 PM 改写批准记录。
                pending = target.read_bytes()
                rejected = self.invoke(host, "task", "--input", target, "--task-id", "api", code=2)
                self.assertIn("requirements_approved", rejected["error"])
                self.assertEqual(pending, target.read_bytes())
                # 正式 init 消费 PM 已核实的需求批准。用另一个输出做同输入正对照，
                # 两个样本只有该门的批准事实不同；不编辑先前的待决图。
                approved = self.project / f"{host}-approved.json"
                self.invoke(host, "init", "--root", self.project, "--output", approved,
                            value={**proposal, "request_scope": "implementation",
                                   "approved_gates": ["requirements_approved"]})
                self.assertEqual(["api"], self.invoke(host, "ready", "--input", approved)["ready"])
                pack = self.invoke(host, "task", "--input", approved, "--task-id", "api")
                self.assertEqual("implementation", pack["request_scope"])
                self.assertEqual(["requirements_approved"], pack["approved_gates"])
                # Small 受管派发沿用这条 Light 路径。对照组只替换等级，验证 schema 未扩展。
                pack["task"]["workflow_level"] = "Light"
                self.invoke(host, "validate", value=pack)
                attempted_small = {**pack, "task": {**pack["task"], "workflow_level": "Small"}}
                rejected = self.invoke(host, "validate", value=attempted_small, code=2)
                self.assertIn("workflow_level", rejected["error"])
                for restricted in ("discussion_only", "prototype_only"):
                    self.invoke(host, "validate", value={**pack, "request_scope": restricted}, code=2)

    def test_accepted_prototype_ends_without_production_writer_or_qa(self):
        graph, gate = visual_request("UI-Page")
        prototype = graph["tasks"][0]
        graph["tasks"] = [prototype]
        graph["request_id"] = prototype["request_id"]
        graph["request_scope"] = {prototype["request_id"]: "prototype_only"}
        prototype.update(design_mode="prototype", blocks=[], goal="交付设置页原型",
                         input_contracts=["仅原型交付"], output_contracts=["可点击的设置页"],
                         acceptance_evidence=["原型静态核验结果"], verification_commands=["执行原型静态核验"])
        record = self.workspace / "prototype.json"
        for host in self.packages:
            with self.subTest(host=host):
                before = project_files(self.project)
                prototype["state"] = "DECLARED"
                graph["approved_gates"] = ["requirements_approved"]
                self.assertEqual(["prototype"], self.invoke(host, "ready", value=graph)["ready"])
                prototype["state"] = "BUILD_VERIFIED"
                graph["approved_gates"].append(gate)
                self.assertEqual([], self.invoke(host, "ready", value=graph)["ready"])
                self.assertFalse(self.invoke(host, "qa-ready", value=graph)["qa_ready"])
                record.write_text(json.dumps(graph), encoding="utf-8")
                pack = self.invoke(host, "task", "--input", record, "--task-id", prototype["id"])
                self.assertEqual("prototype_only", pack["request_scope"])
                # 同一原型与同一份页面确认，向仅原型图中误加生产任务必须被正式入口拒绝。
                widened, _ = visual_request("UI-Page")
                widened.update(request_scope=graph["request_scope"], approved_gates=graph["approved_gates"])
                self.invoke(host, "ready", value=widened, code=2)
                self.assertEqual(before, project_files(self.project))

    def test_implementation_waits_for_current_page_and_preserves_other_requests_scope(self):
        graph, gate = visual_request("UI-Page", self.project)
        prototype, writer = graph["tasks"]
        other = copy.deepcopy(prototype)
        other.update(id="report", agent_alias="fixture-report", request_id="req-report", blocks=[],
                     owned_paths=["docs/standards/prototype/report.html"])
        # 原 UI 夹具仅服务图级 ready。此处要经真实单包消费，还需提供当前接收者
        # 完整的目标、合同和验证约定，避免图可调度却没有可供交接的任务。
        writer.update(goal="实现已确认的提醒设置页", input_contracts=["采用当前冻结设计"],
                      output_contracts=["设置页支持切换提醒"], acceptance_evidence=["对应交互验证结果"],
                      verification_commands=["执行设置页测试"])
        for rule in other["controlled_document_access"]["documents"]:
            rule["applies_to"] = other["owned_paths"]
        graph["request_id"] = other["request_id"]
        graph["request_scope"] = {writer["request_id"]: "implementation", other["request_id"]: "discussion_only"}
        path = self.workspace / "requests.json"
        for host in self.packages:
            with self.subTest(host=host):
                before = project_files(self.project)
                for approvals in ([gate], ["requirements_approved"],
                                  ["requirements_approved", gate.replace("settings@", "report@")],
                                  ["requirements_approved", "visual_approved:settings@" + "f" * 64]):
                    graph["approved_gates"] = approvals
                    self.assertEqual([], self.invoke(host, "ready", value=graph)["ready"], approvals)
                from tests.harness.task_graph.test_scheduler_boundaries import page_receipt
                writer["visual_approval"] = page_receipt(writer, graph["requirements_fingerprint"])
                graph["approved_gates"] = ["requirements_approved", gate]
                self.assertEqual(["web"], self.invoke(host, "ready", value=graph)["ready"])
                # A 的任务使用 A 的许可；图顶层 B 的只讨论范围不能覆盖 A 的单包。
                path.write_text(json.dumps(graph), encoding="utf-8")
                pack = self.invoke(host, "task", "--input", path, "--task-id", writer["id"])
                self.assertEqual("implementation", pack["request_scope"])
                self.assertEqual(writer["request_id"], pack["task"]["request_id"])
                self.assertEqual({"status": "valid"}, self.invoke(host, "validate", value=pack))
                # 若 B 随后获准做原型，同一个图级 requirements_approved 无法分别证明
                # A/B 的需求批准。即便 B 已交付，仍应拒绝这张共享门禁的候选图。
                combined = copy.deepcopy(graph)
                combined["request_scope"][other["request_id"]] = "prototype_only"
                combined["tasks"].append(other)
                rejected = self.invoke(host, "ready", value=combined, code=2)
                self.assertIn("shared approval gates", rejected["error"])
                self.assertEqual(before, project_files(self.project))

    def test_prototype_path_in_project_cannot_resolve_to_neighbor(self):
        # 设计合同里页路径合法，但目录实际指向平级项目。真实适配器和文件系统
        # 必须一起约束准入，避免仅原型任务获得另一个项目的同名页面。
        graph, _ = visual_request("UI-Page")
        prototype = graph["tasks"][0]
        prototype.update(state="DECLARED", blocks=[])
        graph["tasks"] = [prototype]
        graph["request_scope"] = {prototype["request_id"]: "prototype_only"}
        standards = self.project / "docs/standards"
        standards.mkdir(parents=True)
        (standards / "prototype").symlink_to(self.neighbor, target_is_directory=True)
        before = project_files(self.project)
        rejected = self.invoke("codex", "ready", value=graph, code=2)
        self.assertIn("prototype_only", rejected["error"])
        self.assertEqual(before, project_files(self.project))
