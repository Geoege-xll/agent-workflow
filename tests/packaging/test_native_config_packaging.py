"""独立包离线、可复现和脱离工作流源码后的真实入口验收。"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
from pathlib import Path
import runpy
import selectors
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.parse import parse_qs, urlencode, urlsplit
import zipfile

ROOT = Path(__file__).resolve().parents[2]


class StandalonePackageTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name).resolve()
        self.children = []
        self.home = self.base / "isolated-home"
        self.project = self.base / "plain-project"
        self.state = self.base / "state"
        self.home.mkdir()
        self.project.mkdir()
        self.native_file = self.project / ".codex" / "agents" / "reviewer.toml"
        self.native_file.parent.mkdir(parents=True)
        self.before = (b'name = "reviewer"\ndescription = "native reviewer"\nmodel = "gpt-old"\n'
                       b'developer_instructions = "Preserve the native body"\n')
        self.native_file.write_bytes(self.before)
        self.user_files = {}
        for host, relative, model in (("claude", ".claude/agents/user-scout.md", "sonnet"),
                                      ("antigravity", ".gemini/config/agents/user-scout.md", "flash")):
            path = self.home / relative
            path.parent.mkdir(parents=True)
            path.write_text("---\nname: user-scout\ndescription: native scout\nmodel: " + model + "\n---\nKeep user native body.\n")
            self.user_files[host] = path
        self.plugin = self.home / ".claude/plugins/cache/local-kit/1.0"
        (self.plugin / ".claude-plugin").mkdir(parents=True)
        (self.plugin / "agents").mkdir()
        (self.plugin / ".claude-plugin/plugin.json").write_text('{"name":"local-kit"}')
        (self.plugin / "agents/plugin-scout.md").write_text("---\nname: plugin-scout\ndescription: read only native scout\nmodel: sonnet\n---\nKeep plugin body.\n")
        (self.home / ".claude/plugins/installed_plugins.json").write_text(json.dumps({
            "version": 2, "plugins": {"local-kit@local": [{"scope": "user", "installPath": str(self.plugin)}]}}))
        (self.home / ".claude/settings.json").write_text('{"enabledPlugins":{"local-kit@local":true}}')

    def tearDown(self):
        for child in self.children:
            if child.poll() is None:
                child.terminate()
            child.communicate(timeout=6)
        self.temporary.cleanup()

    def build(self, directory):
        result = subprocess.run([sys.executable, "-B", str(ROOT / "packaging/build_agent_config.py"),
                                 "--output-dir", str(directory)], cwd=self.base,
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["status"], "BUILD_VERIFIED")
        return Path(report["artifact"])

    def unpack(self):
        archive = self.build(self.base / "build")
        installed = self.base / "independent-installed"
        with zipfile.ZipFile(archive) as package:
            package.extractall(installed)
        return installed

    def command(self, installed, mode, *extra):
        # 只交付独立包路径；当前目录没有任何工作流模块，PYTHONPATH 也不参与导入。
        return ["bash", str(installed / "scripts/agent_config.sh"), mode,
                "--data-dir", str(self.state), "--home", str(self.home), "--host", "codex",
                "--project", str(self.project), *extra]

    def test_detached_candidate_trial_with_seven_production_archives(self):
        candidate = self.base / "frozen"
        build = subprocess.run([sys.executable, "-B", str(ROOT / "packaging/build_candidates.py"),
                                "--source", str(ROOT), "--output-dir", str(candidate)], cwd=self.base,
                               capture_output=True, text=True, timeout=300)
        self.assertEqual(0, build.returncode, build.stderr)
        manifest_bytes = (candidate / "candidate-manifest.json").read_bytes()
        manifest = json.loads(manifest_bytes)
        self.assertEqual(len(manifest["artifacts"]), 7)
        component = next(row for row in manifest["artifacts"] if row["kind"] == "standalone")
        installed = self.base / "detached-candidate-component"
        with zipfile.ZipFile(candidate / component["path"]) as archive:
            archive.extractall(installed)
        projects = {host: self.base / ("trial-project-" + host) for host in ("codex", "claude", "antigravity")}
        inputs = ["--candidate-dir", str(candidate), "--manifest-sha256", hashlib.sha256(manifest_bytes).hexdigest()]
        for host, path in projects.items():
            path.mkdir()
            (path / "session-sentinel").write_bytes(b"preserve")
            inputs.extend(["--" + host + "-project", str(path)])

        def call(action, *arguments):
            result = subprocess.run(["bash", str(installed / "scripts/agent_config.sh"), "candidate", action, *arguments],
                                    cwd=self.base, capture_output=True, text=True, timeout=120)
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            return json.loads(result.stdout)

        preview = call("preview", *inputs)
        self.assertEqual(preview["status"], "pending_native_review")
        self.assertEqual(preview["requests"]["codex"]["pending_hook_events"], ["SessionStart", "Stop"])
        agy_row = next(row for row in manifest["artifacts"]
                       if row.get("host") == "antigravity" and row["kind"] == "plugin")
        with zipfile.ZipFile(candidate / agy_row["path"]) as archive:
            hook_declaration = archive.read("hooks.json")
        self.assertEqual(json.loads((ROOT / "platforms/antigravity/hooks.json").read_bytes()),
                         json.loads(hook_declaration))
        self.assertEqual(hashlib.sha256(hook_declaration).hexdigest(),
                         preview["requests"]["antigravity"]["hooks_sha256"])
        self.assertFalse(preview["native_registration_verified"])
        self.assertFalse(preview["native_trust_verified"])
        self.assertFalse(preview["runtime_verified"])
        for host, request in preview["requests"].items():
            for kind, archive in request["archives"].items():
                item = next(row for row in manifest["artifacts"] if row.get("host") == host and row["kind"] == kind)
                self.assertEqual(archive["sha256"], item["sha256"])
        trial = call("trial-create", *inputs, "--confirm", preview["preview_sha256"])
        root = Path(trial["trial_root"])
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        handle = ["--transaction", trial["transaction"], "--confirm", trial["confirm"]]
        self.assertEqual(set(call("trial-register", *handle)["states"].values()), {"candidate"})
        restored = call("trial-restore", *handle)
        self.assertEqual(restored["cleanup"], "trial_closed", restored)
        self.assertFalse(root.exists())
        self.assertFalse(root.with_name(root.name + ".closing").exists())
        self.assertFalse(restored["runtime_verified"])
        for path in projects.values():
            self.assertEqual([p.name for p in path.iterdir()], ["session-sentinel"])
            self.assertEqual((path / "session-sentinel").read_bytes(), b"preserve")

    def test_detached_preference_reader_matches_source_for_all_hosts(self):
        installed = self.unpack()
        relative = "native_config/preference_contract.py"
        self.assertEqual((ROOT / relative).read_bytes(), (installed / relative).read_bytes())
        self.assertEqual((ROOT / "product/command_identity.json").read_bytes(),
                         (installed / "product/command_identity.json").read_bytes())
        # 独立包从包外读取同一显式 home；查询不需要 data-dir 或服务。宿主间仅
        # 根位置不同，内容与逐字段继承均由唯一合同负责，不在打包器另写解析。
        for host, suffix in (("codex", ".codex"), ("claude", ".claude"), ("antigravity", ".gemini/config")):
            with self.subTest(host=host):
                path = self.home / suffix / "native-agent-config/dispatch-preferences.json"
                path.parent.mkdir(parents=True)
                path.write_text(json.dumps({"schema_version": 1, "host": host,
                    "defaults": {"model": "inherit"}, "agents": {}, "projects": {str(self.project): {
                        "defaults": {"model": "inherit"}, "agents": {}}}}))
                before = path.read_bytes()
                arguments = ["--host", host, "--agent", "*", "--home", str(self.home),
                             "--project", str(self.project)]
                values = []
                for source in (installed / relative, ROOT / relative):
                    result = subprocess.run([sys.executable, "-I", "-B", str(source), *arguments],
                        cwd=self.base, capture_output=True, text=True, timeout=8)
                    self.assertEqual(0, result.returncode, result.stderr)
                    values.append(json.loads(result.stdout))
                self.assertEqual(values[0], values[1])
                self.assertEqual({"model": "inherit"}, values[0]["preferences"])
                self.assertFalse(values[0]["runtime_verified"])
                self.assertEqual(before, path.read_bytes())
        self.assertFalse(self.state.exists())

    def test_reproducible_offline_payload_and_shell_queries_have_no_http_prerequisite(self):
        first, second = self.build(self.base / "first"), self.build(self.base / "second")
        self.assertEqual(first.read_bytes(), second.read_bytes())
        with zipfile.ZipFile(first) as package:
            names = package.namelist()
            store = runpy.run_path(str(ROOT / "plugins/maintenance/component_store.py"))
            self.assertEqual(store["RELEASE_PAYLOAD"], set(names))
            self.assertEqual(len(names), len(set(names)))
            shared_assets = {"templates/prototype/tool-theme.css", "templates/prototype/solid-glass-LICENSE.txt"}
            self.assertTrue(all(name.startswith(("native_config/", "scripts/")) or name in shared_assets | {"product/PLUGIN_VERSION", "README.md", "BUILD.json", "product/command_identity.json", "product/command_identity.py", "product/release_channels.py", "product/__init__.py"} for name in names))
            # 独立产品只携带相同物理源的主题和完整许可，不借主题把原型工具带入包中。
            self.assertEqual(shared_assets, {name for name in names if name.startswith("templates/")})
            for name in shared_assets:
                self.assertEqual(package.read(name), (ROOT / name).read_bytes())
            self.assertIn(b"Copyright (c) 2026 DeepLethe", package.read("templates/prototype/solid-glass-LICENSE.txt"))
            self.assertIn(b"Permission is hereby granted", package.read("templates/prototype/solid-glass-LICENSE.txt"))
            self.assertFalse(any(name.startswith(("lib/", "manager/", "plugin_runtime/", "plugins/")) for name in names))
            self.assertEqual(package.read("scripts/python_runtime.sh"), (ROOT / "lib/python_runtime.sh").read_bytes())
            self.assertNotIn("native_config/VERSION", names)
            self.assertEqual(package.read("product/PLUGIN_VERSION"), (ROOT / "product/PLUGIN_VERSION").read_bytes())
            self.assertIn("native_config/activation.py", names)
            self.assertIn("native_config/activation_codecs.py", names)
            self.assertIn("native_config/preparation.py", names)
            self.assertIn("native_config/console/browser_sessions.py", names)
            record = json.loads(package.read("BUILD.json"))
            self.assertEqual(record["third_party_dependencies"], [])
            for name, digest in record["files"].items():
                self.assertEqual(hashlib.sha256(package.read(name)).hexdigest(), digest)
            installed = self.base / "installed"
            package.extractall(installed)
        environment = dict(os.environ)
        environment.pop("PYTHONPATH", None)
        before_environment = {key: environment.get(key) for key in ("HOME", "CODEX_HOME", "PATH")}
        listed = subprocess.run(self.command(installed, "list"), cwd=self.base, env=environment,
                                capture_output=True, text=True, timeout=8)
        self.assertEqual(listed.returncode, 0, listed.stderr)
        context = json.loads(listed.stdout)
        self.assertNotIn("native_preparation", context)
        self.assertEqual(len(context["roles"]), 1)
        role = context["roles"][0]["role"]
        self.assertTrue(role.startswith("agent_"))
        resolved = subprocess.run(self.command(installed, "resolve", "--role", role), cwd=self.base,
                                  env=environment, capture_output=True, text=True, timeout=8)
        self.assertEqual(resolved.returncode, 0, resolved.stderr)
        self.assertEqual(json.loads(resolved.stdout)["role"], role)
        self.assertFalse(self.state.exists(), "脚本只读查询不能创建HTTP连接或中央状态")
        self.assertEqual({key: environment.get(key) for key in before_environment}, before_environment)
        self.assertEqual(self.native_file.read_bytes(), self.before)
        # 直接入口在旧默认 Python 上必须明确指出可行动的 shell 入口。
        default_python = shutil.which("python3")
        if default_python:
            version = subprocess.run([default_python, "-c", "import sys;print(sys.version_info >= (3,11))"],
                                     capture_output=True, text=True, timeout=4)
            if version.stdout.strip() == "False":
                old = subprocess.run([default_python, str(installed / "scripts/agent_config.py"), "--help"],
                                     capture_output=True, text=True, timeout=4)
                self.assertEqual(old.returncode, 2)
                self.assertIn("agent_config.sh", old.stderr)

    def read_line(self, child):
        with selectors.DefaultSelector() as selector:
            selector.register(child.stdout, selectors.EVENT_READ)
            self.assertTrue(selector.select(8), "独立包入口无响应")
        line = child.stdout.readline()
        self.assertTrue(line, child.stderr.read().decode() if child.poll() is not None else "缺少响应")
        return json.loads(line)

    def send(self, child, message):
        child.stdin.write(json.dumps(message).encode() + b"\n")
        child.stdin.flush()

    def test_extracted_package_real_http_save_and_optional_stdio_share_same_core(self):
        installed = self.unpack()
        environment = dict(os.environ)
        environment.pop("PYTHONPATH", None)
        server = subprocess.Popen(self.command(installed, "serve", "--idle-timeout", "0"), cwd=self.base,
                                  env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.children.append(server)
        started = self.read_line(server)
        parsed = urlsplit(started["url"])
        launch = parse_qs(parsed.fragment)
        self.assertEqual(launch["host"], ["codex"])
        self.assertEqual(launch["project"], [str(self.project)])
        headers = {"Authorization": "Bearer " + launch["token"][0],
                   "Origin": f"http://127.0.0.1:{parsed.port}", "Content-Type": "application/json"}

        def api(method, path, data=None, expected=200):
            connection = http.client.HTTPConnection("127.0.0.1", parsed.port, timeout=4)
            try:
                connection.request(method, path, body=json.dumps(data) if data else None, headers=headers)
                response = connection.getresponse()
                raw = response.read()
                self.assertEqual(response.status, expected, raw)
                return json.loads(raw)
            finally:
                connection.close()

        context = api("GET", "/api/context?" + urlencode({"host": "codex", "scope": "project", "project": str(self.project)}))
        role = context["roles"][0]["role"]
        plan = api("POST", "/api/preview", {"host": "codex", "scope": "project", "project": str(self.project),
                   "revision": context["revision"], "edits": {role: {"model": "future-model", "effort": "ultra"}}})
        self.assertEqual(self.native_file.read_bytes(), self.before)
        saved = api("POST", "/api/apply", {"preview_id": plan["preview_id"]})
        self.assertTrue(saved["saved"])
        self.assertFalse(saved["effect"]["runtime_verified"])
        self.assertIn(b'model = "future-model"', self.native_file.read_bytes())
        self.assertIn(b'model_reasoning_effort = "ultra"', self.native_file.read_bytes())
        self.assertIn(b"Preserve the native body", self.native_file.read_bytes())
        # 同一已解压服务覆盖另两平台的用户定义，并真实拒绝插件来源写入。
        for host, model in (("claude", "opus"), ("antigravity", "pro")):
            native_context = api("GET", "/api/context?" + urlencode({"host": host, "scope": "global"}))
            user = next(row for row in native_context["roles"] if row["origin"] == "user")
            if host == "claude":
                plugin = next(row for row in native_context["roles"] if row["origin"] == "plugin")
                self.assertFalse(plugin["writable"])
                denied = api("POST", "/api/preview", {"host": host, "scope": "global",
                    "revision": native_context["revision"], "edits": {plugin["role"]: {"model": "opus"}}}, expected=400)
                self.assertEqual(denied["error"]["code"], "invalid_request")
            user_before = self.user_files[host].read_bytes()
            plan = api("POST", "/api/preview", {"host": host, "scope": "global",
                       "revision": native_context["revision"], "edits": {user["role"]: {"model": model}}})
            self.assertEqual(self.user_files[host].read_bytes(), user_before)
            outcome = api("POST", "/api/apply", {"preview_id": plan["preview_id"]})
            self.assertTrue(outcome["saved"])
            saved_user = next(row for row in outcome["context"]["roles"] if row["role"] == user["role"])
            self.assertEqual(saved_user["overrides"]["model"], model)
            self.assertNotEqual(self.user_files[host].read_bytes(), user_before)
            reset = api("POST", "/api/preview", {"host": host, "scope": "global",
                        "revision": outcome["context"]["revision"], "reset": True})
            reset_result = api("POST", "/api/apply", {"preview_id": reset["preview_id"]})
            self.assertTrue(reset_result["saved"])
            self.assertNotIn(b"model:", self.user_files[host].read_bytes())
            self.assertIn(b"Keep user native body.", self.user_files[host].read_bytes())
        self.assertIn(b"model: sonnet", (self.plugin / "agents/plugin-scout.md").read_bytes())
        # 网页先独立启动并完成保存，随后才手动开启可选 MCP。
        mcp = subprocess.Popen(self.command(installed, "mcp"), cwd=self.base, env=environment,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.children.append(mcp)
        self.send(mcp, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "isolated-test", "version": "1"}}})
        self.assertEqual(self.read_line(mcp)["result"]["serverInfo"]["name"], "native-agent-config")
        self.send(mcp, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.send(mcp, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tools = self.read_line(mcp)["result"]["tools"]
        self.assertEqual({tool["name"] for tool in tools}, {"get_model_preferences", "resolve_subagent", "open_console"})
        resolver = next(tool for tool in tools if tool["name"] == "resolve_subagent")
        self.assertNotIn("enum", resolver["inputSchema"]["properties"]["role"])
        self.send(mcp, {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "get_model_preferences"}})
        preferences = self.read_line(mcp)["result"]["structuredContent"]
        self.assertEqual(preferences["roles"][0]["overrides"]["model"], "future-model")
        self.send(mcp, {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "open_console"}})
        opened = self.read_line(mcp)["result"]
        self.assertIs(opened["isError"], False)
        # 私有启动片段供上面的 HTTP 客户端使用；两种 MCP 回执只交付同一服务的公开地址和状态。
        public = {"url": f"http://127.0.0.1:{parsed.port}/", "reused": True,
                  "protocol_version": started["protocol_version"], "service_version": started["service_version"]}
        self.assertFalse(launch["token"][0] in json.dumps(opened), "MCP 回执包含私有启动令牌")
        self.assertEqual(opened["structuredContent"], public)
        text_block, = opened["content"]
        self.assertEqual(text_block["type"], "text")
        self.assertEqual(json.loads(text_block["text"]), public)
        mcp.stdin.close()
        mcp.stdin = None
        self.assertEqual(mcp.wait(timeout=5), 0)
        self.assertIsNone(server.poll())
        server.terminate()
        self.assertEqual(server.wait(timeout=5), 0)
        self.assertFalse((self.state / "console/connection.json").exists())
        self.assertFalse((self.project / ".awf").exists())
        self.assertFalse((self.project / ".agent-workflow").exists())

    def test_missing_version_and_workflow_dependency_are_rejected(self):
        source = self.base / "source"
        # 负向边界在版本与导入审查处即应拒绝；仅构造最小输入，避免复制真实源码树。
        (source / "native_config").mkdir(parents=True)
        version = source / "product/PLUGIN_VERSION"
        saved_version = (ROOT / "product/PLUGIN_VERSION").read_bytes()

        def attempt():
            return subprocess.run([sys.executable, "-B", str(ROOT / "packaging/build_agent_config.py"),
                                   "--source", str(source), "--output-dir", str(self.base / "invalid")],
                                  capture_output=True, text=True, timeout=8)

        # 补齐真实必要身份闭包后，拒绝必须来自依赖审查，不能被缺 JSON 提前遮蔽。
        (source / "product").mkdir()
        for name in ("__init__.py", "command_identity.py", "command_identity.json", "release_channels.py"):
            shutil.copyfile(ROOT / "product" / name, source / "product" / name)
        (source / "native_config/VERSION").write_bytes(saved_version)
        self.assertNotEqual(attempt().returncode, 0)
        payload = runpy.run_path(str(ROOT / "packaging/build_agent_config.py"))["payload"]
        with self.assertRaisesRegex(FileNotFoundError, "PLUGIN_VERSION"):
            payload(source)
        version.write_bytes(saved_version)
        for dependency in ("import manager", "from product.release_channels import *", "from product import command_identity",
                           "from product.command_identity import *", "from .product.command_identity import load_identity",
                           "from ..product.command_identity import load_identity", "from . import missing_module",
                           "from .missing_module import value", "import native_config.missing_module"):
            with self.subTest(dependency=dependency):
                (source / "native_config/cli.py").write_text(dependency + "\n")
                # CLI 有意隐藏内部错误；在公开构建函数边界验证真实拒绝原因。
                with self.assertRaisesRegex(ValueError, "独立核心包含非标准库或工作流依赖"):
                    payload(source)
        self.assertFalse((self.base / "invalid").exists())

    def test_current_abi_rejects_incomplete_or_mixed_layout_with_valid_build(self):
        """摘要自洽仍不足以执行当前包；构建核验与读取 ZIP 都要求当前 ABI。"""
        store = runpy.run_path(str(ROOT / "plugins/maintenance/component_store.py"))
        archive = self.build(self.base / "build")
        with zipfile.ZipFile(archive) as package:
            complete = {name: package.read(name) for name in package.namelist()}
        version = complete["product/PLUGIN_VERSION"].decode("ascii").strip()
        # 每次移除一个实际运行资源或加入一个旧模块。重算 BUILD 与 ZIP 摘要，
        # 让拒绝来自布局校验。无需启动或修改任何用户组件。
        rejected = self.base / "incomplete.zip"
        missing = ("native_config/web/connection.js", "native_config/web/native-definitions.js",
                   "native_config/web/mcp-connection.js", "native_config/mcp_view.py",
                   "native_config/plugin_ui.py", "native_config/claude_forms.py",
                   "native_config/console/browser_sessions.py", "native_config/console/lifecycle.py",
                   "native_config/candidates/__init__.py", "native_config/candidates/maintenance.py",
                   "native_config/models/__init__.py", "native_config/models/catalog.py",
                   "native_config/transport.py", "templates/prototype/tool-theme.css",
                   "templates/prototype/solid-glass-LICENSE.txt")
        layouts = {name: {path: body for path, body in complete.items() if path != name} for name in missing}
        layouts["mixed"] = {**complete, "native_config/browser_sessions.py":
                            complete["native_config/console/browser_sessions.py"]}
        for case, bodies in layouts.items():
            with self.subTest(case=case):
                manifest = json.loads(complete["BUILD.json"])
                manifest["files"] = {name: hashlib.sha256(body).hexdigest()
                                     for name, body in bodies.items() if name != "BUILD.json"}
                bodies["BUILD.json"] = json.dumps(manifest, sort_keys=True).encode()
                with self.assertRaisesRegex(store["ComponentError"], "invalid_build_manifest"):
                    store["checked_build"](bodies, version)
                with zipfile.ZipFile(rejected, "w") as package:
                    for name, body in bodies.items():
                        package.writestr(name, body)
                digest = hashlib.sha256(rejected.read_bytes()).hexdigest()
                with self.assertRaisesRegex(store["ComponentError"], "invalid_build_manifest"):
                    store["archive_payload"](rejected, version, digest)

    def test_official_stdio_launch_uses_only_the_checked_component(self):
        from tests.packaging.test_plugin_delivery import builder

        def snapshot():
            return {path: (path.stat().st_mode, path.read_bytes() if path.is_file() else None)
                    for root in (self.home, self.project) for path in root.rglob("*")}

        version = (ROOT / "product/PLUGIN_VERSION").read_text().strip()
        resource = "ui://native-agent-config/model-settings-v1.html"
        mime = "text/html;profile=mcp-app"
        commands = {}
        descriptors = []
        for host in ("codex", "claude", "antigravity"):
            archive = builder.build(ROOT, self.base / "plugin-archives", host)
            plugin = self.base / (host + " plugin with spaces")
            builder.unpack_archive(archive, plugin)
            target = "mcp_config.json" if host == "antigravity" else ".mcp.json"
            server, = json.loads((plugin / target).read_bytes())["mcpServers"].values()
            options = [arg.replace("${CLAUDE_PLUGIN_ROOT}", str(plugin)).replace("${PLUGIN_ROOT}", str(plugin))
                       for arg in server["args"]]
            command = [server["command"], *options, "--home", str(self.home), "--project", str(self.project)]
            cwd = plugin / server["cwd"] if "cwd" in server else self.base
            commands[host] = (command, cwd)
            descriptors.append((plugin / "plugins/maintenance/component.json").read_bytes())

        before = snapshot()
        for host, (command, cwd) in commands.items():
            with self.subTest(host=host, state="missing"):
                result = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=8)
                self.assertEqual((2, ""), (result.returncode, result.stdout), result.stderr)
                self.assertIn("preparation_required", result.stderr)
        command, cwd = commands["codex"]
        unexpected = subprocess.run([*command, "--prepare"], cwd=cwd,
                                    capture_output=True, text=True, timeout=8)
        self.assertEqual((1, ""), (unexpected.returncode, unexpected.stdout))
        self.assertIn("invalid_arguments", unexpected.stderr)
        self.assertEqual(before, snapshot())

        # 仅测试显式准备一次正确的独立 ZIP。之后每个清单都必须从同一私有库存
        # 找到组合候选的确切字节，且打开协议不能启动浏览器或创建数据目录。
        standalone = self.build(self.base / "standalone")
        data = json.loads(descriptors[0])
        self.assertTrue(all(body == descriptors[0] for body in descriptors))
        self.assertEqual((version, hashlib.sha256(standalone.read_bytes()).hexdigest()),
                         (data["version"], data["artifact"]["sha256"]))
        store = runpy.run_path(str(ROOT / "plugins/maintenance/component_store.py"))
        component = store["prepare"](self.home / ".xy-workflow/components/native-agent-config", data, standalone)
        before = snapshot()
        for host, (command, cwd) in commands.items():
            with self.subTest(host=host, state="ready"):
                capabilities = ({"elicitation": {"form": {}}} if host == "claude" else
                                {"extensions": {"io.modelcontextprotocol/ui": {"mimeTypes": [mime]}}})
                child = subprocess.Popen(command, cwd=cwd, stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                self.children.append(child)
                self.send(child, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                    "protocolVersion": "2025-11-25", "capabilities": capabilities,
                    "clientInfo": {"name": "isolated-packaging", "version": "1"}}})
                self.assertEqual({"name": "native-agent-config", "version": version},
                                 self.read_line(child)["result"]["serverInfo"])
                self.send(child, {"jsonrpc": "2.0", "method": "notifications/initialized"})
                self.send(child, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
                tools = {tool["name"]: tool for tool in self.read_line(child)["result"]["tools"]}
                self.assertIn("open_model_settings", tools)
                self.assertNotIn("open_console", tools)
                if host != "claude":
                    self.assertEqual(resource, tools["open_model_settings"]["_meta"]["ui"]["resourceUri"])
                    self.send(child, {"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": resource}})
                    content, = self.read_line(child)["result"]["contents"]
                    self.assertEqual((resource, mime), (content["uri"], content["mimeType"]))
                    self.assertIn("<html", content["text"])
                self.assertEqual((b"", b""), child.communicate(timeout=8))
                self.assertEqual(0, child.returncode)
        self.assertEqual(before, snapshot())

        script = component / "scripts/agent_config.py"
        script.write_bytes(script.read_bytes() + b"\n# changed after verification\n")
        command, cwd = commands["codex"]
        tampered = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=8)
        self.assertEqual((1, ""), (tampered.returncode, tampered.stdout))
        self.assertIn("digest_mismatch", tampered.stderr)

    def test_detached_package_consumes_session_and_exact_static_resource_closure(self):
        """包外真实 HTTP 消费派生会话、页面脚本及共享主题与完整许可闭包。"""
        installed = self.unpack()
        environment = dict(os.environ)
        environment.pop("PYTHONPATH", None)
        server = subprocess.Popen(self.command(installed, "serve", "--idle-timeout", "0"),
            cwd=self.base, env=environment, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.children.append(server)
        started = self.read_line(server)
        parsed = urlsplit(started["url"])
        origin = f"http://127.0.0.1:{parsed.port}"

        def request(method, path, headers, data=None):
            connection = http.client.HTTPConnection("127.0.0.1", parsed.port, timeout=4)
            try:
                connection.request(method, path, body=json.dumps(data) if data is not None else None,
                                   headers=headers)
                response = connection.getresponse()
                return response.status, response.read()
            finally:
                connection.close()

        headers = {"Authorization": "Bearer " + parse_qs(parsed.fragment)["token"][0],
                   "Origin": origin, "Content-Type": "application/json"}
        status, raw = request("POST", "/api/session", headers, {})
        self.assertEqual(status, 200, raw)
        session = json.loads(raw)
        headers["Authorization"] = "Bearer " + session["session_token"]
        status, raw = request("GET", "/api/context?" + urlencode({"host": "codex", "scope": "project",
                              "project": str(self.project)}), headers)
        self.assertEqual(status, 200, raw)
        self.assertEqual(json.loads(raw)["host"], "codex")
        # 静态资源通过公开 HTTP 路由读取；不能只看 ZIP 名称就声称浏览器可加载。
        for name in ("index.html", "console.css", "console.js", "connection.js", "native-definitions.js"):
            with self.subTest(resource=name):
                path = "/" if name == "index.html" else "/" + name
                status, body = request("GET", path, {})
                self.assertEqual(status, 200, body)
                self.assertEqual(body, (ROOT / "native_config/web" / name).read_bytes())
        for name in ("tool-theme.css", "solid-glass-LICENSE.txt"):
            with self.subTest(shared_resource=name):
                status, body = request("GET", "/" + name, {})
                self.assertEqual(status, 200, body)
                self.assertEqual(body, (ROOT / "templates/prototype" / name).read_bytes())
        status, body = request("GET", "/", {})
        self.assertEqual(status, 200, body)
        self.assertIn(b'href="/tool-theme.css"', body)
        # 路由白名单不能扩成 templates 目录发布，也不接受替代搜索路径。
        for path in ("/templates/prototype/tool-theme.css", "/tool-theme.css/", "/solid-glass-shell.css"):
            with self.subTest(unlisted_resource=path):
                self.assertEqual(404, request("GET", path, {})[0])
        # 同一包外进程运行 doctor，证实共享资产在当前 ABI 必要文件及 BUILD 摘要中。
        checked = subprocess.run(self.command(installed, "doctor"), cwd=self.base, env=environment,
                                 capture_output=True, text=True, timeout=8)
        self.assertEqual(checked.returncode, 0, checked.stderr)
        self.assertEqual(json.loads(checked.stdout)["component"]["integrity"], "verified")
        # 独立包缺主题时，不能从工作流源码或其他版本兜底并谎报组件就绪。
        (installed / "templates/prototype/tool-theme.css").unlink()
        self.assertEqual(404, request("GET", "/tool-theme.css", {})[0])
        missing = subprocess.run(self.command(installed, "doctor"), cwd=self.base, env=environment,
                                 capture_output=True, text=True, timeout=8)
        self.assertNotEqual(missing.returncode, 0, missing.stdout)
        self.assertEqual(self.native_file.read_bytes(), self.before)

    def test_identity_content_pin_rejects_safe_but_unapproved_changes(self):
        """唯一数据声明经规范化 pin 约束；安全形状不能放宽插件、别名或旧角色权限。"""
        from product.command_identity import load_identity
        source = self.base / "identity-source"
        (source / "product").mkdir(parents=True)
        identity = source / "product/command_identity.json"
        approved = json.loads((ROOT / "product/command_identity.json").read_bytes())
        identity.write_text(json.dumps(approved, sort_keys=True))
        self.assertEqual(load_identity(source), approved)
        for field, value in (("schema_version", True), ("plugin_name", "other-plugin"),
                             ("skill_aliases", {**approved["skill_aliases"], "xy-impeccable": "grill-me"}),
                             ("managed_roles", approved["managed_roles"][:-1] + ["xy-unknown"]),
                             ("legacy_plugin_name", "other-legacy"),
                             ("marketplaces", {"alpha": "other-alpha", "local": "xy-workflow-local"})):
            with self.subTest(field=field):
                identity.write_text(json.dumps({**approved, field: value}))
                with self.assertRaises(ValueError):
                    load_identity(source)
        identity.write_text('{"schema_version":1,"schema_version":1}')
        with self.assertRaises(ValueError):
            load_identity(source)
        identity.unlink()
        identity.symlink_to(ROOT / "product/command_identity.json")
        with self.assertRaises(ValueError):
            load_identity(source)

    def test_disabled_workflow_recovers_by_reopening_extracted_independent_package(self):
        """停用后关闭服务，真实执行解压包给出的 open 命令并恢复；不借工作流源码导入。"""
        installed = self.unpack()
        user_config = self.home / ".codex/config.toml"
        user_config.parent.mkdir(parents=True)
        user_config.write_text('[marketplaces."xy-workflow-alpha"]\nsource_type="git"\n'
                               'source="https://github.com/Geoege-xll/agent-workflow.git"\n'
                               'ref="xy-workflow-codex-alpha"\n'
                               '[plugins."xy-workflow@xy-workflow-alpha"]\nenabled=true\n')
        target = self.project / ".codex/config.toml"
        original = (b'# Preserve native preferences\nmodel = "existing-model"\n'
                    b'[plugins."unrelated@market"]\nenabled = true\n')
        target.write_bytes(original)
        environment = dict(os.environ)
        environment.pop("PYTHONPATH", None)
        connection_path = self.state / "console/connection.json"
        record = None

        def stop():
            nonlocal record
            if record is None:
                return
            # PID 仅取本测试独立状态根的连接记录；不搜索或回收本机其他用户服务。
            try:
                os.kill(record["pid"], signal.SIGTERM)
            except ProcessLookupError:
                pass
            deadline = time.monotonic() + 6
            while connection_path.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertFalse(connection_path.exists(), "本测试独立服务应完成关闭及连接清理")
            connection = http.client.HTTPConnection("127.0.0.1", record["port"], timeout=1)
            try:
                with self.assertRaises(OSError):
                    connection.connect()
            finally:
                connection.close()
            record = None

        def start(command):
            nonlocal record
            result = subprocess.run(command, cwd=self.base, env=environment,
                                    capture_output=True, text=True, timeout=12)
            # 即使 open 返回失败也保留自有 PID，以便 finally 真正关闭可能已启动的服务。
            if connection_path.exists():
                record = json.loads(connection_path.read_text())
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            opened = json.loads(result.stdout)
            self.assertEqual(opened["state"], "ready")
            self.assertEqual(Path(opened["component"]["root"]), installed)
            self.assertEqual(opened["component"]["source"], "release")
            self.assertFalse(opened["service"]["reused"])

        def api(method, path, data=None):
            connection = http.client.HTTPConnection("127.0.0.1", record["port"], timeout=4)
            try:
                headers = {"Authorization": "Bearer " + record["token"],
                           "Origin": f'http://127.0.0.1:{record["port"]}', "Content-Type": "application/json"}
                connection.request(method, path, body=json.dumps(data) if data is not None else None, headers=headers)
                response = connection.getresponse()
                raw = response.read()
                self.assertEqual(response.status, 200, raw)
                return json.loads(raw)
            finally:
                connection.close()

        query = "/api/context?" + urlencode({"host": "codex", "scope": "project", "project": str(self.project)})
        try:
            start(self.command(installed, "open", "--no-browser"))
            context = api("GET", query)
            recovery = context["workflow_activation"]["recovery"]["open_command"]
            self.assertEqual(Path(shlex.split(recovery)[1]), installed / "scripts/agent_config.sh")
            for state in ("disabled", "enabled", "inherit"):
                before = target.read_bytes()
                plan = api("POST", "/api/preview", {"host": "codex", "scope": "project",
                           "project": str(self.project), "revision": context["revision"],
                           "workflow_activation": {"state": state}})
                self.assertEqual(target.read_bytes(), before)
                outcome = api("POST", "/api/apply", {"preview_id": plan["preview_id"]})
                self.assertTrue(outcome["saved"])
                self.assertFalse(outcome["effect"]["runtime_verified"])
                context = outcome["context"]
                self.assertEqual(context["workflow_activation"]["state"], state)
                self.assertEqual(self.native_file.read_bytes(), self.before)
                self.assertIn(b'model = "existing-model"', target.read_bytes())
                self.assertIn(b'[plugins."unrelated@market"]\nenabled = true', target.read_bytes())
                if state == "disabled":
                    stop()
                    # 页面命令必须自行携带原配置根与状态根，消费者只关闭浏览器打开行为；
                    # 手工补根参数会掩盖停用后重开到错误配置位置的恢复缺陷。
                    start(shlex.split(recovery) + ["--no-browser"])
                    context = api("GET", query)
                    self.assertEqual(context["workflow_activation"]["state"], "disabled")
            self.assertEqual(context["workflow_activation"]["effective_state"], "enabled")
        finally:
            stop()

    def test_thin_plugin_prepares_real_zip_outside_repository_and_reuses_safe_service(self):
        """真实源码包只通过显式 ZIP 进入独立根；插件目录始终没有配置核心或网页。"""
        archive = self.build(self.base / "release")
        hosts = ("codex", "claude", "antigravity")
        from tests.packaging.test_plugin_delivery import builder
        thins = {}
        for host in hosts:
            # 当前 Codex open 会真实校验模板、规范投影与双摘要后自动补齐，
            # 仅手工复制 launcher 的旧夹具已不满足消费者合同。复用现有真实
            # 插件构建器交付完整来源，不模拟自动准备，也不放宽源验证。
            plugin_archive = builder.build(ROOT, self.base / "plugin-archives", host)
            plugin_root = self.base / (host + " standalone plugin with spaces")
            plugin_root.mkdir()
            # doctor 会核对精选资源的执行位。与本地市场共用解包器，避免 extractall 丢失权限。
            builder.unpack_archive(plugin_archive, plugin_root)
            thins[host] = plugin_root / "plugins/maintenance"
            # 三个明确物理插件根共享同一真实组件。-I 子进程在包外运行，
            # 完整薄插件仍不包含独立配置核心/网页，也不复制整个源码树。
        with zipfile.ZipFile(archive) as package:
            version = package.read("product/PLUGIN_VERSION").decode("ascii").strip()
        from product.release_channels import version_channel
        component = {"schema_version": 1, "product": "native-agent-config", "version": version,
                     "channel": version_channel(version), "cli_protocol": 1, "service_protocol": 2, "release_status": "unpublished",
                     "artifact": {"name": archive.name, "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(), "url": ""}}
        descriptors = {}
        for host in thins:
            # 本地独立 ZIP 的离线描述仅通过已存在的测试 API 注入；放在插件
            # 外部，保持真实插件归档的来源文件、双摘要和固定描述字节原样。
            descriptors[host] = self.base / (host + "-offline-component.json")
            descriptors[host].write_text(json.dumps(component))
        component_root = self.base / "independent user components"
        environment = dict(os.environ)
        environment.pop("PYTHONPATH", None)
        before_environment = {key: environment.get(key) for key in ("HOME", "CODEX_HOME", "PATH")}
        # API 依赖注入只选择临时组件根；生产 CLI 不提供替换 descriptor/root 的参数。
        harness = ("import json,sys;from pathlib import Path;sys.path.insert(0,sys.argv[1]);import launcher;"
                   "result,code=launcher.run(json.loads(sys.argv[2]),component_root=Path(sys.argv[3]),"
                   "descriptor_path=Path(sys.argv[4]));print(json.dumps(result));raise SystemExit(code)")

        # 受管验证进程绑定原领取包。仅隔离启动器的子进程，避免 doctor 误用外层实体根。
        for key in ("AGENT_WORKFLOW_PLUGIN_ROOT", "PLUGIN_DATA", "CLAUDE_PLUGIN_DATA"):
            environment.pop(key, None)
        for host in ("codex", "claude"):
            (self.base / (host + "-data")).mkdir(mode=0o700)

        def launch(action, *extra, host="codex"):
            scoped = environment.copy()
            if host in ("codex", "claude"):
                scoped["PLUGIN_DATA" if host == "codex" else "CLAUDE_PLUGIN_DATA"] = str(self.base / (host + "-data"))
            args = [action, "--host", host, "--home", str(self.home), "--project", str(self.project), *extra]
            result = subprocess.run([sys.executable, "-I", "-B", "-c", harness, str(thins[host]), json.dumps(args),
                                     str(component_root), str(descriptors[host])], cwd=self.base, env=scoped,
                                    capture_output=True, text=True, timeout=45)
            return result, json.loads(result.stdout)

        # 插件状态按组件版本和明确物理来源隔离；原生配置根仍由 --home 唯一定位。
        state_paths = {host: component_root / "state" / host / version /
                       ("source-" + hashlib.sha256(str(thins[host].parents[1].resolve()).encode()).hexdigest())
                       for host in hosts}
        connection_paths = {host: state_paths[host] / "console/connection.json" for host in hosts}
        connection_path = connection_paths["codex"]
        pids = {}
        try:
            result, missing = launch("open", "--no-browser")
            self.assertEqual((result.returncode, missing["state"]), (2, "preparation_required"))
            self.assertFalse(component_root.exists())
            result, opened = launch("open", "--prepare", "--artifact", str(archive), "--no-browser")
            if connection_path.exists():
                pids["codex"] = json.loads(connection_path.read_text())["pid"]
            self.assertEqual(result.returncode, 0, (result.stderr, opened))
            self.assertEqual((opened["state"], opened["service"]["reused"]), ("ready", False))
            self.assertNotIn("token=", json.dumps(opened))
            launch_file = Path(opened["launch_file"])
            self.assertTrue(launch_file.is_file())
            self.assertEqual(launch_file.stat().st_mode & 0o777, 0o600)
            self.assertIn("#token=", launch_file.read_text())
            self.assertEqual(opened["component"]["source"], "release")
            result, reused = launch("open", "--no-browser")
            self.assertEqual((result.returncode, reused["service"]["reused"]), (0, True), reused)
            self.assertEqual(opened["console_url"], reused["console_url"])
            self.assertEqual(json.loads(connection_path.read_text())["pid"], pids["codex"])
            # 连续从三个不同物理插件入口真实打开，组件只安装一份；宿主状态
            # 各有来源绑定，不能要求用户先停止另一宿主的控制台才能打开本宿主。
            for host in hosts[1:]:
                result, other = launch("open", "--no-browser", host=host)
                if connection_paths[host].exists():
                    pids[host] = json.loads(connection_paths[host].read_text())["pid"]
                self.assertEqual((result.returncode, other["state"]), (0, "ready"), (host, other, result.stderr))
                self.assertFalse(other["service"]["reused"])
            self.assertEqual(len(set(pids.values())), 3)
            identities = [json.loads(path.read_text())["configuration_identity"] for path in connection_paths.values()]
            self.assertEqual(len(set(identities)), 3)
            self.assertFalse((component_root / "state/console").exists())
            for host in hosts:
                result, repeated = launch("open", "--no-browser", host=host)
                self.assertEqual((result.returncode, repeated["state"], repeated["service"]["reused"]), (0, "ready", True), (host, repeated))
                self.assertEqual(json.loads(connection_paths[host].read_text())["pid"], pids[host])
            before = {str(path.relative_to(component_root)): (path.stat().st_mode, path.read_bytes() if path.is_file() else None)
                      for path in component_root.rglob("*")}
            for host in hosts:
                for action in ("status", "doctor"):
                    result, readonly = launch(action, host=host)
                    self.assertEqual((result.returncode, readonly["state"]), (0, "ready"), (host, readonly))
                    self.assertIsNone(readonly["launch_file"])
                    self.assertNotIn("token=", json.dumps(readonly))
                    if action == "doctor":
                        self.assertEqual(readonly["component"]["integrity"], "verified")
                        self.assertEqual(readonly["service"]["state"], "ready")
                        self.assertIn("configuration_scope", {item["code"] for item in readonly["diagnostics"]})
                        self.assertNotIn("task_recovery", readonly)
            # 启动器的隔离不能削弱独立 CLI：手工复用同一 data-dir 却换来源，
            # 仍必须明确拒绝，而非复用旧服务或悄悄重新绑定现有连接记录。
            independent = Path(opened["component"]["root"]) / "scripts/agent_config.sh"
            for action in ("open", "status"):
                command = ["bash", str(independent), action, "--host", "codex", "--home", str(self.home),
                           "--project", str(self.project), "--data-dir", str(state_paths["codex"]),
                           "--preparation-source", str(thins["claude"].parents[1])]
                if action == "open":
                    command.append("--no-browser")
                conflict = subprocess.run(command, cwd=self.base, env=environment, capture_output=True, text=True, timeout=15)
                response = json.loads(conflict.stdout)
                self.assertEqual((conflict.returncode, response["code"]), (1, "configuration_conflict"), response)
            after = {str(path.relative_to(component_root)): (path.stat().st_mode, path.read_bytes() if path.is_file() else None)
                     for path in component_root.rglob("*")}
            self.assertEqual(after, before)
            self.assertTrue(all(not (thin / "native_config").exists() for thin in thins.values()))
            self.assertFalse((self.project / ".awf").exists())
            self.assertFalse((self.project / "AGENTS.md").exists())
            self.assertEqual(self.native_file.read_bytes(), self.before)
            self.assertEqual({key: environment.get(key) for key in before_environment}, before_environment)
        finally:
            # 只回收本测试独立根记录的真实服务，绝不探测或终止本机已有用户服务。
            # 兼容断言失败时的旧单 state 路径，仅清理本测试临时根内真正启动的
            # 子服务，不扫描用户目录，也不迁移或关闭任何生产旧控制台。
            cleanup_paths = [*connection_paths.values(), component_root / "state/console/connection.json"]
            for path in cleanup_paths:
                if not path.exists():
                    continue
                pid = json.loads(path.read_text())["pid"]
                try:
                    os.kill(pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                deadline = time.monotonic() + 5
                while path.exists() and time.monotonic() < deadline:
                    time.sleep(0.05)


if __name__ == "__main__":
    unittest.main()
