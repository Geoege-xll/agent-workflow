"""从三个发行包运行原调度入口。自然语言及宿主工具行为另由公共逐轮剧本验收。"""

from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.delivery.worktree_cli import git, head
from tests.harness.dispatch.test_dispatch_admission import plugin_helper
from tests.harness.qa.test_qa_handoff import qa_task_pack
from tests.packaging.test_plugin_delivery import PACK, builder, isolated_environment
from tests.harness.integration.test_plugin_workflow_contract import visual_request
from tests.harness.task_graph.test_task_graph_init import ADAPTER, BUILTIN_ENGINEERING, decisions
from tests.harness.task_graph.test_task_graph_records import graph as production_graph


def project_files(root: Path) -> dict:
    """包含目录和隐藏文件，确保提前创建空图、适配器目录或覆盖旧文件都能观察到。"""
    return {path.relative_to(root): path.read_bytes() if path.is_file() else None
            for path in root.rglob("*")}


class ConversationScopeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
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
        self.project = self.workspace / "settings"
        self.neighbor = self.workspace / "neighbor"
        for project in (self.project, self.neighbor):
            project.mkdir()
            (project / "project.yaml").write_text(ADAPTER, encoding="utf-8")
            (project / "settings.txt").write_text(project.name, encoding="utf-8")
        baseline = project_files(self.neighbor)
        self.addCleanup(lambda: self.assertEqual(baseline, project_files(self.neighbor)))

    def invoke(self, host, *args, value=None, code=0, helper="lib/task_graph_cli.py", entry_root=None):
        command = plugin_helper(self.packages[host], entry_root or self.project, helper)
        result = subprocess.run(
            [*command, *map(str, args)], cwd=self.neighbor, env=isolated_environment(self.workspace),
            input=json.dumps(value, ensure_ascii=False) if value is not None else None,
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(code, result.returncode, result.stdout + result.stderr)
        return json.loads(result.stdout if code == 0 else result.stderr)

    def codex_pool(self, command, *args, code=0):
        return self.invoke("codex", command, "--root", self.project, "--pm-id", "codex:scope-fixture",
                           *args, code=code, helper="lib/task_pool_cli.py")

    def test_codex_role_preflight_detects_same_version_definition_drift(self):
        package = self.packages["codex"]
        template = package / "native-agent-templates/codex/xy-backend.toml"
        current = template.read_text(encoding="utf-8")
        definition = self.workspace / "effective-role.toml"
        definition.write_text(current + 'model = "local-preference"\n', encoding="utf-8")
        args = ("codex-role-preflight", "--root", self.project, "--pm-id", "codex:fixture-pm", "--role", "xy-backend",
                "--definition", definition)
        helper = "lib/task_pool_cli.py"
        before = project_files(self.project)
        matched = self.invoke("codex", *args, helper=helper)
        self.assertEqual("matched", matched["status"])
        self.assertNotIn("local-preference", str(matched))

        old_instructions = current.replace("Codex managed role bootstrap v1:", "Older same-version instructions:", 1)
        definition.write_text(old_instructions, encoding="utf-8")
        blocked = self.invoke("codex", *args, helper=helper, code=2)
        self.assertEqual("codex_role_definition_mismatch", blocked["reason"])
        self.assertEqual(matched["plugin_version"], blocked["plugin_version"])
        self.assertEqual(matched["template_sha256"], blocked["template_sha256"])
        self.assertNotEqual(matched["definition_sha256"], blocked["definition_sha256"])
        self.assertEqual(blocked, self.invoke("codex", *args, helper=helper, code=2))
        self.assertEqual(before, project_files(self.project))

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
        web.write_bytes(b"# Web\n- Domain: engineering\n\n- [eng-web-keyboard] [hard] Verify keyboard focus.\n"
                        b"- [eng-web-motion] [advisory] Provide reduced motion when applicable.\n")
        choice = {"path": "docs/standards/WEB.md", "content_fingerprint": hashlib.sha256(web.read_bytes()).hexdigest(),
                  "rule_ids": ["eng-web-keyboard"]}
        current = self.workspace / "prospective-qa.json"
        args = ("preflight-standards", "--task-pack", current)
        helper = "lib/delivery/qa_handoff_cli.py"

        def check(host, code, expected):
            result = self.invoke(host, *args, helper=helper, value=[choice], code=code)
            self.assertIn(expected, result["error"] if code else result["status"])
            if code == 0:
                self.assertEqual(hashlib.sha256(current.read_bytes()).hexdigest(), result["task_pack_sha256"])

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
        web.write_bytes(web.read_bytes() + b"\nRevised.")
        check("codex", 2, "standards source is stale")

    def native_pm_entry(self, host, package):
        if host == "codex":
            hook = subprocess.run(
                ["bash", str(package / "lib/python_runtime.sh"), "-B", str(package / "hooks/session_start.py")],
                input=json.dumps({"hook_event_name": "SessionStart", "source": "startup",
                                  "session_id": "67ee8583-6acc-42ae-9311-94d11eb12832"}),
                cwd=self.project, check=True, capture_output=True, text=True, timeout=15,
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
        # 旧入口允许 PM 亲自完成单项审计。核对三宿主实际投影和随包的分流 Skill，
        # 包内领取、续派及结算由任务池用例验证，真实会话中的行为另按逐轮剧本取证。
        for host, package in self.packages.items():
            with self.subTest(host=host):
                entry = self.native_pm_entry(host, package)
                audit = next((paragraph for paragraph in entry.split("\n\n")
                              if "**Read-only audit intake.**" in paragraph), "")
                audit = " ".join(audit.split())
                self.assertRegex(audit, r"one bounded audit.*register and claim.*create a fresh native read-only reviewer"
                                        r".*bind the returned ID before substantive investigation or tests")
                self.assertIn("discussion, scope, authoritative status, dispatch and settlement", audit)
                self.assertIn("Recover registered originals for additions", audit)
                self.assertRegex(audit, r"capacity or permissions block dispatch.*keep the audit pending with its original"
                                        r".*apply the reporting rule")

                workflow = (package / "skills/xy-workflow/SKILL.md").read_text(encoding="utf-8")
                self.assertRegex(workflow, r"user adds scope, recover any registered original.*before further investigation")
                self.assertIn("register a separate original for each independent stream", workflow)
                self.assertIn("A progress question uses verified facts for the current task", workflow)
                self.assertIn("Substantive investigation and tests stay with the reviewer", workflow)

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

    def test_isolated_prototype_claim_checks_main_and_execution_worktree(self):
        # 三棵树都由临时仓库真实创建。设计任务在 worker 写文件，主树负责约束，
        # integration 仅作既有交付合同的目标；目录名本身不能证明工作树登记关系。
        git(self.project, "init", "-b", "main")
        git(self.project, "add", "project.yaml", "settings.txt")
        git(self.project, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "-m", "原型工作树夹具")
        base = head(self.project)
        worker = self.workspace / "worker"
        integration = self.workspace / "integration"
        for tree in (worker, integration):
            git(self.project, "worktree", "add", "--detach", str(tree), base)

        graph, _ = visual_request("UI-Page")
        prototype = graph["tasks"][0]
        request = prototype["request_id"]
        prototype.update(state="DECLARED", blocks=[], execution_workspace={
            "root": str(worker), "base_revision": base, "head_revision": None})
        graph.update(tasks=[prototype], request_scope={request: "prototype_only"}, worktree_integrations={
            request: {"root": str(integration), "target_branch": "main", "target_base": base,
                      "head_revision": None, "verification": []}})
        record = self.project / "prototype.json"
        record.write_text(json.dumps(graph), encoding="utf-8")
        original = record.read_bytes()
        original_sha = hashlib.sha256(original).hexdigest()
        manifest = self.workspace / "admission.json"
        descriptors = {
            "schema_version": 1, "project_root": str(self.project),
            "records": [{"path": str(record), "sha256": original_sha,
                         "execution_roots": {prototype["id"]: str(worker)}}],
            "capacity": {"configured_subagents": 1, "configured_writers": 1, "host_available_subagents": 1},
        }
        manifest.write_text(json.dumps(descriptors), encoding="utf-8")
        worker_manifest = self.workspace / "worker-admission.json"
        worker_manifest.write_text(json.dumps({**descriptors, "project_root": str(worker)}), encoding="utf-8")
        admission = "lib/dispatch_admission_cli.py"
        target = {"record": str(record), "request_id": request, "task_id": prototype["id"]}
        selection = ("--record", record, "--request-id", request, "--task-id", prototype["id"])
        claim = ("claim", *selection, "--expect-sha256", original_sha, "--configured-subagents", "1",
                 "--configured-writers", "1", "--host-available-subagents", "1")
        view = self.invoke("codex", "view", "--input", manifest, helper=admission)
        self.assertEqual([target], view["candidates"])
        worker_entry = {"entry_root": worker, "helper": admission}
        worker_view = self.invoke("codex", "view", "--input", worker_manifest, **worker_entry)
        self.assertEqual([target], worker_view["candidates"])
        self.codex_pool("register", "--record", record, "--expect-sha256", original_sha)

        for tree in (self.project, worker):
            with self.subTest(tree=tree.name):
                # 每次只改变一棵树。任一边界失配都必须拦住领取且保持现有原记录，
                # 包括路径本身没有软链接、实际页面却与业务文件共享 inode 的情况。
                adapter = tree / "project.yaml"
                adapter.write_text(ADAPTER.replace("docs/standards/", "docs/other/"), encoding="utf-8")
                rejected = self.codex_pool(*claim, code=2)
                self.assertIn("standards root", rejected["error"])
                if tree == self.project:
                    # 反过来从合法执行树发起调度，此时只有原主树漂移。每个入口都
                    # 必须定位同一个 Git 主树；将命令的项目参数改成 worker 不能越过校验。
                    rejected = self.invoke("codex", "ready", "--input", record, entry_root=worker, code=2)
                    self.assertIn("standards root", rejected["error"])
                    rejected = self.invoke("codex", "view", "--input", worker_manifest, **worker_entry, code=2)
                    self.assertIn("standards root", rejected["error"])
                adapter.write_text(ADAPTER, encoding="utf-8")
                page = tree / prototype["owned_paths"][0]
                page.parent.mkdir(parents=True)
                page.hardlink_to(tree / "settings.txt")
                rejected = self.codex_pool(*claim, code=2)
                self.assertIn("links", rejected["error"])
                page.unlink()
                page.symlink_to(tree / "settings.txt")
                rejected = self.invoke("codex", "ready", "--input", record, code=2)
                self.assertIn("links", rejected["error"])
                page.unlink()
                self.assertEqual(original, record.read_bytes())
        # 两棵树恢复后，原 SHA 仍可正常领取，证明负控没有损坏状态或永久封禁原型。
        receipt = self.codex_pool(*claim)
        self.assertEqual("claimed", receipt["status"])
        self.assertEqual(target, receipt["target"])
        self.assertEqual("RUNNING", json.loads(record.read_bytes())["tasks"][0]["state"])

    def test_admission_keeps_legacy_authority_with_its_own_request(self):
        # 同一项目可以同时接待已实施的旧请求与新原型请求。旧记录缺范围本身允许；
        # 把它改挂到受限的新请求之后，准入预览必须在领取前发现两份授权冲突。
        prototype_graph, _ = visual_request("UI-Page")
        prototype = prototype_graph["tasks"][0]
        prototype["blocks"] = []
        prototype_graph["tasks"] = [prototype]
        prototype_graph["request_scope"] = {prototype["request_id"]: "prototype_only"}
        design_path = self.project / "design.json"
        design_path.write_text(json.dumps(prototype_graph), encoding="utf-8")
        legacy = production_graph()
        record_path = self.project / "legacy.json"
        manifest_path = self.workspace / "manifest.json"
        manifest = {"schema_version": 1, "project_root": str(self.project),
                    "capacity": {"configured_subagents": 2, "configured_writers": 1,
                                 "host_available_subagents": 2}}
        task = legacy["tasks"][0]
        for request in (task["request_id"], prototype["request_id"]):
            legacy["request_id"] = task["request_id"] = request
            record_path.write_text(json.dumps(legacy), encoding="utf-8")
            manifest["records"] = [
                {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                 "execution_roots": {task_id: str(self.project)}}
                for path, task_id in ((design_path, prototype["id"]), (record_path, task["id"]))
            ]
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            before = project_files(self.project)
            if request == prototype["request_id"]:
                rejected = self.invoke("codex", "view", "--input", manifest_path, code=2,
                                       helper="lib/dispatch_admission_cli.py")
                self.assertIn("request_scope", rejected["error"])
            else:
                observed = self.invoke("codex", "view", "--input", manifest_path,
                                       helper="lib/dispatch_admission_cli.py")
                self.assertEqual([{"record": str(record_path), "request_id": request, "task_id": task["id"]}],
                                 observed["candidates"])
            self.assertEqual(before, project_files(self.project))

    def test_independent_request_claim_preserves_running_owner_and_rejects_replay(self):
        # PM 已经把三个明确的实施委托分别建图。只讨论 B 的轮次没有记录可领取；
        # 对自然语言的判断由宿主剧本验证，此处从现有正式发行包检查领取边界。
        source = self.project / "src"
        source.mkdir()
        (source / "fixture.txt").write_text("公开夹具", encoding="utf-8")
        paths = {name: self.project / f"{name}.json" for name in ("a", "b", "c")}
        capacity = ("--configured-subagents", "3", "--configured-writers", "3", "--host-available-subagents", "3")

        def claim(name, expected=None, *, code=0):
            version = expected if expected is not None else hashlib.sha256(paths[name].read_bytes()).hexdigest()
            return self.codex_pool("claim", "--record", paths[name], "--request-id", name, "--task-id", "api",
                                   "--expect-sha256", version, *capacity, code=code)

        for name, owned, lock in (("a", "src/settings", "settings"), ("b", "src/report", "report"),
                                  ("c", "src/settings", "settings")):
            record = production_graph()
            record.update(request_id=name, request_scope={name: "implementation"},
                          active_paths=[], active_semantic_locks=[])
            task = record["tasks"][0]
            task.update(request_id=name, owned_paths=[owned], semantic_locks=[lock])
            for document in task["controlled_document_access"]["documents"]:
                document["applies_to"] = [owned]
            # 独立委托 B 仍需自己的批准，不能从 A 借用同名门禁。
            if name == "b":
                record["approved_gates"] = []
            paths[name].write_text(json.dumps(record), encoding="utf-8")
            self.codex_pool("register", "--record", paths[name], "--expect-sha256",
                            hashlib.sha256(paths[name].read_bytes()).hexdigest())

        before = project_files(self.project)
        self.assertEqual("claimed", claim("a")["status"])
        active_a = paths["a"].read_bytes()
        pool_view = self.codex_pool("view", *capacity)
        self.assertEqual([], pool_view["errors"])
        view = pool_view["admission"]
        self.assertEqual([], view["candidates"])
        waiting = {row["request_id"]: row["reasons"] for row in view["waiting"]}
        self.assertIn("record_gates_dependencies_locks_or_qa", waiting["b"])
        self.assertIn("path_conflict", waiting["c"])
        self.assertIn("semantic_lock_conflict", waiting["c"])
        self.assertIn("not an admitted spawn candidate", claim("c", code=2)["error"])

        # B 独立取得批准后仅更改 B 的原记录；持有旧摘要和重新查询后的第二次领取都必须拒绝。
        authorized_b = json.loads(paths["b"].read_bytes())
        authorized_b["approved_gates"] = ["requirements_approved"]
        paths["b"].write_text(json.dumps(authorized_b), encoding="utf-8")
        approved_sha = hashlib.sha256(paths["b"].read_bytes()).hexdigest()
        receipt = claim("b", approved_sha)
        self.assertEqual({"record": str(paths["b"]), "request_id": "b", "task_id": "api"}, receipt["target"])
        claimed_b = paths["b"].read_bytes()
        self.assertEqual("RUNNING", json.loads(claimed_b)["tasks"][0]["state"])
        self.assertIn("fingerprint changed", claim("b", approved_sha, code=2)["error"])
        self.assertIn("not an admitted spawn candidate", claim("b", code=2)["error"])
        self.assertEqual(active_a, paths["a"].read_bytes())
        self.assertEqual(claimed_b, paths["b"].read_bytes())
        self.assertEqual("DECLARED", json.loads(paths["c"].read_bytes())["tasks"][0]["state"])
        before.update({Path("a.json"): active_a, Path("b.json"): claimed_b})
        self.assertEqual(before, project_files(self.project))

    def test_packaged_pool_parallel_or_resumed_standalone_audit_admission(self):
        # 离线只验证包内领取、绑定和结算。替身 ID、结果和容量输入不能证明主会话
        # 创建了实际实例，也不能替代普通会话中单独观察的用户可见更新。
        pool_state = self.workspace / "audit-pool"
        pool_state.mkdir(mode=0o700)
        self.enterContext(patch.dict(os.environ, {"AWF_TASK_POOL_STATE_HOME": str(pool_state),
                                                 "TMPDIR": str(self.workspace)}))
        before = project_files(self.project)

        def evidence(path):
            return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}

        package = self.packages["codex"]
        reference = (package / "skills/xy-workflow/references/dispatch.md").read_text()
        example = reference.split("#### Standalone read-only audit original", 1)[1]
        sample = example.split("```json\n", 1)[1].split("```", 1)[0]
        audit_pack = json.loads(sample.replace("<rules-sha256>", evidence(package / BUILTIN_ENGINEERING)["sha256"]))
        fixture_home = self.workspace / "native-fixture"
        session_dir = fixture_home / ".codex/sessions/2026/12/05"
        session_dir.mkdir(parents=True)

        def register(request, title, observed_scope):
            # 直接通过打包指引的示例创建原件，避免把只有文字描述或 Writer 字段的
            # 配置交给真实任务池。示例指纹使用同一个发行包的实际规则资源。
            pack = copy.deepcopy(audit_pack)
            pack["task"].update(id=request, request_id=request, agent_alias=f"fixture-{request}",
                                goal=title, input_contracts=[observed_scope])
            scratch = self.invoke("codex", "scratch", "--root", self.project, "--request-id", request)
            record = Path(scratch["scratch_dir"]) / f"{request}.json"
            record.write_text(json.dumps(pack), encoding="utf-8")
            self.assertEqual({"status": "valid"}, self.invoke("codex", "validate", "--input", record))
            pool("register", "--record", record, "--expect-sha256", evidence(record)["sha256"], "--title", title)
            return record

        def current_task(record):
            # 登记后由任务池从权威原件读取状态与指纹，scratch 路径只作登记定位。
            view = pool("view", "--record", record)
            self.assertEqual([], view["errors"])
            task, = view["tasks"]
            return task

        def observe_native_call(creation, role, marker):
            # 在隔离子进程仅替换系统账户目录，保持原包入口、调用匹配与绑定校验。
            # 夹具从不读写当前用户的真实 Codex rollout。
            call_id = f"call_{marker}"
            child = f"/root/{marker}"
            with parent_log.open("a", encoding="utf-8") as stream:
                arguments = {"task_name": marker, "fork_turns": "none", "agent_type": role}
                for row in (
                    {"type": "function_call", "namespace": "collaboration", "name": "spawn_agent",
                     "call_id": call_id, "arguments": json.dumps(arguments)},
                    {"type": "function_call_output", "call_id": call_id,
                     "output": json.dumps({"task_name": child})},
                ):
                    stream.write(json.dumps({"type": "response_item", "payload": row}) + "\n")
            launcher = (
                "import pwd, runpy, sys\n"
                "from types import SimpleNamespace\n"
                "home = sys.argv.pop(1)\n"
                "pwd.getpwuid = lambda uid: SimpleNamespace(pw_dir=home)\n"
                "sys.argv = sys.argv[1:]\n"
                "runpy.run_path(sys.argv[0], run_name='__main__')\n"
            )
            command = plugin_helper(package, self.project, "lib/task_pool_cli.py")
            observed = subprocess.run(
                [*command[:4], "-I", "-c", launcher, str(fixture_home),
                 *command[4:], "host-event", "creation", "--root", str(self.project), "--pm-id", f"codex:{owner}",
                 *map(str, creation), "--native-parent-log", str(parent_log), "--native-call-id", call_id],
                cwd=self.neighbor, env=isolated_environment(self.workspace),
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(0, observed.returncode, observed.stdout + observed.stderr)
            binding = json.loads(observed.stdout)
            agent = {"host": "codex", "agent_id": child}
            self.assertEqual(("bound", agent), (binding["status"], binding["agent_ref"]))
            return agent

        def dispatch(record, available):
            request = record.stem
            receipt = pool("claim", "--record", record, "--request-id", request, "--task-id", request,
                           "--expect-sha256", current_task(record)["sha256"], *capacity(available))
            self.assertEqual("claimed", receipt["status"])
            self.assertEqual(request, receipt["target"]["task_id"])
            accepted = record.parent / f"{request}-accepted.json"
            self.invoke("codex", "task", "--root", self.project, "--input", record, "--output", accepted,
                        "--expect-sha256", "missing")
            packed = json.loads(accepted.read_bytes())["task"]
            self.assertEqual(("read_only", "RUNNING", []), (packed["task_type"], packed["state"], packed["owned_paths"]))
            self.assertNotIn("agent_ref", packed)
            creation = ("--record", record, "--request-id", request, "--task-id", request,
                        "--claim-sha256", receipt["previous_sha256"])
            waiting = pool(("host-event", "creation"), *creation)
            self.assertEqual("waiting", waiting["status"])
            agent = observe_native_call(creation, packed["role"], waiting["dispatch_marker"])
            self.assertEqual(agent, current_task(record)["agent_ref"])
            return accepted, agent

        for slots in (1, 2):
            with self.subTest(slots=slots):
                owner = str(uuid4())
                parent_log = session_dir / f"rollout-2026-12-05T13-00-00-{owner}.jsonl"
                parent_log.write_text(json.dumps({"type": "session_meta", "payload": {
                    "id": owner, "cwd": str(self.project)}}) + "\n", encoding="utf-8")

                def pool(command, *args):
                    # host-event 的身份选项由 creation 子命令接收。
                    entry = (command,) if isinstance(command, str) else command
                    return self.invoke("codex", *entry, "--root", self.project, "--pm-id", f"codex:{owner}",
                                       *args, helper="lib/task_pool_cli.py")

                def capacity(available):
                    return ("--configured-subagents", str(slots), "--configured-writers", "1",
                            "--host-available-subagents", str(available))

                service = register(f"native-design-service-{slots}", "Native Design Service", "只审计设置服务和诊断入口")
                self.assertEqual([], pool("view", *capacity(0))["admission"]["candidates"])
                self.assertEqual("DECLARED", current_task(service)["state"])
                self.assertEqual([service.stem], [candidate["task_id"] for candidate in
                                                  pool("view", *capacity(slots))["admission"]["candidates"]])
                accepted, service_agent = dispatch(service, slots)
                web = register(f"native-design-web-{slots}", "Native Design Web", "只审计确认框和页面文案")
                admission = pool("view", *capacity(slots - 1))["admission"]
                if slots == 1:
                    self.assertEqual([], admission["candidates"])
                    wait = next(row for row in admission["waiting"] if row["task_id"] == web.stem)
                    self.assertEqual(["thread_capacity"], wait["reasons"])
                    result_path = service.parent / "service-result.log"
                    result_path.write_text("夹具中的服务审计发现、证据及原生完成观察", encoding="utf-8")
                    observation = evidence(result_path)
                    accepted_pack = evidence(accepted)
                    settlement = {"schema_version": 1, "agent_ref": service_agent, "task_pack": accepted_pack,
                                  "completion": {"state": "completed", "agent_ref": service_agent,
                                                 "task_pack_sha256": accepted_pack["sha256"], "evidence": observation},
                                  "result": {"task_pack_sha256": accepted_pack["sha256"], "evidence": [observation]},
                                  "verification": []}
                    self.invoke("codex", "update", "--root", self.project, "--input", service,
                                "--expect-sha256", current_task(service)["sha256"],
                                "--patch", "-", value={"tasks": {service.stem: {"settle": settlement}}})
                    self.assertEqual("RESULT_VERIFIED", current_task(service)["state"])
                    # 原件结算后仍由客户端报告真实空位。未释放宿主名额时不能补派。
                    self.assertEqual([], pool("view", *capacity(0))["admission"]["candidates"])
                    admission = pool("view", *capacity(1))["admission"]
                self.assertEqual([web.stem], [candidate["task_id"] for candidate in admission["candidates"]])
                _, web_agent = dispatch(web, 1)
                self.assertNotEqual(service_agent, web_agent)
                service_task = current_task(service)
                self.assertEqual(service_agent, service_task["agent_ref"])
                self.assertEqual("RESULT_VERIFIED" if slots == 1 else "RUNNING", service_task["state"])
                self.assertEqual(0, pool("view", *capacity(0))["admission"]["active_writers"])
        self.assertEqual(before, project_files(self.project))
