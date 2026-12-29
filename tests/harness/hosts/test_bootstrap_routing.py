"""验证实际插件的主会话、业务资源与宿主调度入口之间的合同。"""

from hashlib import sha256
import json
import posixpath
import re
import unittest
from pathlib import Path

from lib.documents.markdown_headings import markdown_anchors, visible_markdown_lines
from lib.documents.markdown_links import document_links, prose_lines
from lib.skills.business_confirmation_policy import (
    HOST_INTEGRATIONS, read_instruction_contract, validate_execution_texts,
)
from tests.harness.dispatch import test_session_native as native
from tests.packaging.test_plugin_delivery import builder


PACK = Path(__file__).resolve().parents[3]


class PluginRoutingTest(unittest.TestCase):
    def test_claude_installation_leaves_auto_configuration_to_the_host(self):
        for entry in ("plugins/INSTALL.md", HOST_INTEGRATIONS["claude"]):
            with self.subTest(entry=entry):
                guide = (PACK / entry).read_text(encoding="utf-8")
                self.assertNotIn("--configure-source", guide)
                self.assertNotIn('"$defaults"', guide)
                self.assertNotIn("auto-mode config", guide)

    def test_first_claude_helper_links_to_the_official_install_receipts(self):
        # 真实模型先取通用包适配，再决定是否调用解释器。只在权限拒绝这一节补说明，
        # 会让首次正常路径先执行缓存代码；检查实际链接位置和两种外部登记的字段。
        package = builder.payload(PACK, "claude")
        entry = "skills/xy-workflow/SKILL.md"
        skill = package[entry].decode()
        first = re.search(r"\[host resource instructions\]\(([^)]+)\)", skill)
        self.assertIsNotNone(first)
        adapter_path = posixpath.normpath(posixpath.join(posixpath.dirname(entry), first.group(1)))
        self.assertEqual("plugins/plugin-context.md", adapter_path)
        adapter = package[adapter_path].decode()
        link = re.search(r"\[Claude PM integration\]\(([^)#]+)(?:#([^)]+))?\)", adapter)
        self.assertIsNotNone(link)
        self.assertLess(link.start(), adapter.index("bash <plugin-root>/lib/python_runtime.sh"))
        target = posixpath.normpath(posixpath.join(posixpath.dirname(adapter_path), link.group(1)))
        self.assertEqual(HOST_INTEGRATIONS["claude"], target)
        sections = re.split(r"(?m)^### (.+)$", package[target].decode())
        section = next(body for heading, body in zip(sections[1::2], sections[2::2])
                       if heading.casefold().replace(" ", "-") == (link.group(2) or "verify-the-installed-executable-source"))
        for field in ("claude plugin marketplace list --json", "https://github.com/Geoege-xll/agent-workflow.git",
                      "xy-workflow-claude-stable", "claude plugin list --json", "xy-workflow@xy-workflow",
                      "installPath", "version", "--plugin-dir"):
            self.assertIn(field, section)

    def test_claude_denial_examples_resolve_to_their_actual_helper_contracts(self):
        # 只验证拒绝后的说明能链接到正确的命令与副作用合同；模型是否遵从
        # 用户决定和宿主权限，仍须以发生拒绝的真实会话为准。
        page = PACK / HOST_INTEGRATIONS["claude"]
        links = dict(re.findall(r"\[([^]]+)\]\(([^)]+)\)", page.read_text(encoding="utf-8")))
        for label, filename in (("session protocol", "runtime-records.md"),
                                ("native handoff", "dispatch.md")):
            with self.subTest(contract=label):
                relative, anchor = links[label].split("#")
                target = (page.parent / relative).resolve()
                self.assertEqual(PACK / "platforms/shared/skills/xy-workflow/references" / filename, target)
                body = target.read_text(encoding="utf-8")
                headings = [heading.casefold().replace(" ", "-") for heading in re.findall(r"(?m)^#+ (.+)$", body)]
                self.assertIn(anchor, headings)
        self.assertIn("Preserve native denials and existing permission decisions", page.read_text())

    def test_business_routes_must_reach_their_installed_authorities(self):
        routes = {
            "plugins/main-session-context.md": ("@BUSINESS_ADAPTER@", "skills/xy-config/SKILL.md", "skills/xy-workflow/SKILL.md"),
            "plugins/plugin-context.md": ("platforms/<host>/references/pm-integration.md",),
            "platforms/antigravity/plugin-context.md": (HOST_INTEGRATIONS["antigravity"],),
        }
        for relative, anchors in routes.items():
            path = PACK / relative
            body = read_instruction_contract(PACK, relative)
            self.assertEqual([], validate_execution_texts(((path, body),)))
            for anchor in anchors:
                with self.subTest(path=relative, anchor=anchor):
                    # 将真实入口指向诱饵；即使正确文件仍存于包中，此调用链也必须报错。
                    redirected = body.replace(anchor, "other-package/entry.md")
                    self.assertTrue(validate_execution_texts(((path, redirected),)))

    def test_each_host_checks_its_own_dispatch_and_nested_agent_boundary(self):
        guards = {
            "codex": ('fork_turns: "none"', "nested delegation disabled"),
            "claude": ("SendMessage", "never delegate"),
            "antigravity": ("invoke_subagent", "role Agents never delegate"),
        }
        for host, relative in HOST_INTEGRATIONS.items():
            path = PACK / relative
            body = read_instruction_contract(PACK, relative)
            self.assertEqual([], validate_execution_texts(((path, body),)))
            for anchor in (*guards[host], "instance_policy: fresh", "context_policy: handoff_only"):
                with self.subTest(host=host, anchor=anchor):
                    self.assertTrue(validate_execution_texts(((path, body.replace(anchor, "removed")),)))

    def test_codex_role_and_intake_references_resolve_inside_current_package(self):
        package = builder.payload(PACK, "codex")
        path = HOST_INTEGRATIONS["codex"]
        adapter = package[path].decode()
        self.assertIn("session-view", package["hooks/session_start.py"].decode())
        links = {posixpath.normpath(posixpath.join(posixpath.dirname(path), link.raw))
                 for _, link in document_links(prose_lines(visible_markdown_lines(adapter)))}
        references = "platforms/shared/skills/xy-workflow/references/"
        for name, anchor in (("dispatch.md", "session-handoff"), ("runtime-records.md", "current-session-protocol")):
            resource = references + name
            self.assertIn(f"{resource}#{anchor}", links)
            self.assertIn(anchor, markdown_anchors(package[resource].decode()))
        self.assertIn("profile.native_arguments", package[references + "dispatch.md"].decode())
        self.assertIn("roles/xy-backend.md", package)
        self.assertIn("platforms/codex/WORKER_CONSTRAINTS.md", package)

        # 用项目默认模型和角色专属推理强度核对实际创建参数及其包内来源。
        fixture = native.NativeSessionTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.configured()
        fields = ["agent_type", "task_name", "fork_turns", "message", "model", "reasoning_effort"]
        launch = fixture.cli("start", compact=True, default_workspace=True, native_events=True,
                             native_fields=fields, capacity={"host_available_subagents": 1})
        binding = fixture.cli("view")["tasks"][0]["binding"]
        profile = binding["profile"]
        self.assertIn("roles/xy-apple.md", profile["resources"])
        for source, digest in profile["resources"].items():
            self.assertEqual(digest, sha256(package[source]).hexdigest(), source)
        self.assertEqual(dict(agent_type="xy-apple", fork_turns="none", model="example-1", reasoning_effort="high"),
                         profile["native_arguments"])
        parent, = launch["app_server_turn"]["input"]
        args = json.loads(parent["text"][parent["text"].index("{"):])
        self.assertEqual(set(fields), set(args))
        self.assertEqual(profile["native_arguments"], {k: args[k] for k in profile["native_arguments"]})
        self.assertEqual(launch["task_name"], args["task_name"])
        self.assertIn(binding["marker"], args["message"])
        self.assertFalse({"cli_prompt", "prompt", "cli_arguments"} & launch.keys())
        self.assertNotIn("native_arguments", launch["profile"])


if __name__ == "__main__":
    unittest.main()
