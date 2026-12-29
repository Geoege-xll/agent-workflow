"""维护入口的真实插件载荷合同；不把静态投影冒充模型路由前向验收。"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import runpy
from pathlib import Path
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
import zipfile

from lib.skills.role_skills import CORE_SKILLS, ROLE_SKILLS, SELECTED_SKILLS
from tests.packaging.test_plugin_delivery import PACK, builder, isolated_environment
from tests.packaging.test_runtime_store import build_pair


class PluginMaintenanceContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix="plugin-maintenance-")
        cls.root = Path(cls.temporary.name).resolve()
        cls.manifest, cls.pin = build_pair(cls.root)
        cls.archives = {row["host"]: cls.root / row["path"]
                        for row in json.loads(cls.manifest.read_bytes())["artifacts"]}
        cls.archives["antigravity"] = builder.build(PACK, cls.root / "workflow", "antigravity")
        cls.installed = {}
        for host, archive in cls.archives.items():
            target = cls.root / host
            target.mkdir()
            builder.unpack_archive(archive, target)
            cls.installed[host] = target

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def test_discoverable_base_and_conditional_guidance_keep_maintenance_and_worker_preloads_separate(self):
        # 期望名称独立于生产注册表：基础入口保持，条件指导增加可发现资源。
        # 精确集合也能捕捉旧入口被误删或其余入口被意外装配。
        base_skills = {
            "xy-build-verify", "xy-project-memory", "xy-plan", "xy-task-assessment", "xy-prototype-verify",
            "xy-qa-review", "xy-workflow", "xy-code-standards", "xy-ui-design",
        }
        conditional_guidance = {"xy-web-guidance", "xy-apple-guidance", "xy-mobile-ui"}
        selected_skills = {"xy-impeccable", "xy-playwright"}
        self.assertEqual(base_skills | conditional_guidance, set(CORE_SKILLS))
        self.assertEqual(selected_skills, set(SELECTED_SKILLS))
        on_demand = conditional_guidance | {"xy-config", "xy-maintenance"}
        self.assertEqual({"xy-web", "xy-backend", "xy-desktop", "xy-apple", "xy-android", "xy-uiux", "xy-qa"},
                         set(ROLE_SKILLS))
        for role, skills in ROLE_SKILLS.items():
            self.assertTrue(on_demand.isdisjoint(skills), role)
        common = base_skills | conditional_guidance | selected_skills | {"xy-config", "agent-desktop"}
        self.assertEqual({"codex", "claude", "antigravity"}, set(self.installed))
        for host, root in self.installed.items():
            with self.subTest(host=host):
                actual = {path.parent.name for path in (root / "skills").glob("*/SKILL.md")}
                self.assertEqual(common if host == "antigravity" else common | {"xy-maintenance"}, actual)
                if host == "antigravity":
                    self.assertFalse((root / "skills/xy-maintenance").exists())
                else:
                    self._check_workflow_maintenance(root, host)
                for role in ROLE_SKILLS:
                    self.assertEqual((PACK / "roles" / (role + ".md")).read_bytes(),
                                     (root / "roles" / (role + ".md")).read_bytes())
                    if host == "codex":
                        # Codex的原生生成器从名称CLI取得预载列表；运行实际包内入口，
                        # 不能以源码注册表未绑定就代替验证打包后仍按需选用的行为。
                        projected = subprocess.run([sys.executable, "-B", str(root / "lib/skills/role_skills.py"), role],
                            cwd=self.root, env=isolated_environment(self.root / "preload-scope"),
                            capture_output=True, text=True, timeout=10)
                        self.assertEqual(0, projected.returncode, projected.stdout + projected.stderr)
                        self.assertEqual(list(ROLE_SKILLS[role]), projected.stdout.splitlines(), role)
                    else:
                        # Claude/AGY核对三包fixture里的原生header，不读取正文来误判
                        # 按需选用说明；维护与条件指导入口均不得被自动预载。
                        header, _ = builder.split_frontmatter((root / "agents" / (role + ".md")).read_bytes())
                        for skill in on_demand:
                            self.assertNotIn(skill.encode(), header, role)
                        prefix = "xy-workflow:" if host == "claude" else "skills/"
                        for skill in ROLE_SKILLS[role]:
                            self.assertIn(("  - " + prefix + skill + "\n").encode(), header, role)

    def _check_workflow_maintenance(self, root, host):
        relative = "skills/xy-maintenance/SKILL.md"
        source = "plugins/maintenance/" + relative
        metadata = json.loads((root / "sources.json").read_bytes())
        self.assertEqual({"source": source, "transform": host + "-maintenance-explicit-v1"},
                         metadata["projections"][relative])
        skill = (root / relative).read_bytes()
        header, body = builder.split_frontmatter(skill)
        self.assertIn(b"name: xy-maintenance\n", header)
        self.assertEqual(host == "claude", b"disable-model-invocation: true\n" in header)
        self.assertNotRegex(header, rb"(?m)^(allowed-tools|context|agent|model):")
        self.assertIn(b'plugins/maintenance/workflow_maintenance.py" --host ' + host.encode() + b" --manifest ", body)
        self.assertEqual(builder.split_frontmatter((PACK / source).read_bytes())[1].replace(b"@HOST@", host.encode()),
                         body)
        self.assertEqual(hashlib.sha256(skill).hexdigest(), metadata["payload_sha256"][relative])

        # 只使用独立解包目录和本次构建的清单。未登记模块即使藏在子目录中也必须被拒绝。
        home = self.root / ("doctor-" + host)
        env = isolated_environment(home)
        data = Path(env["PLUGIN_DATA" if host == "codex" else "CLAUDE_PLUGIN_DATA"])
        data.mkdir(mode=0o700)
        command = [sys.executable, "-ISB", root / "plugins/maintenance/workflow_maintenance.py",
                   "--host", host, "--manifest", self.manifest, "--manifest-sha256", self.pin,
                   "--data-root", data, "doctor"]

        def doctor(expected):
            result = subprocess.run(command, cwd=home, env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(expected, result.returncode, result.stdout + result.stderr)
            return json.loads(result.stdout)

        checked = doctor(0)
        self.assertEqual(("checked", str(root), self.pin),
                         (checked["status"], checked["package"], checked["manifest_sha256"]))
        with tempfile.NamedTemporaryFile(dir=(root / source).parent, suffix=".py") as extra:
            rejected = doctor(1)
            self.assertEqual("original_invalid", rejected["code"])
            self.assertIn(Path(extra.name).name, rejected["detail"])
        self.assertEqual([], list(data.iterdir()))

    def test_host_metadata_is_explicit_only_and_maintenance_has_no_business_envelope(self):
        original = (PACK / "plugins/maintenance/skills/xy-config/SKILL.md").read_bytes()
        for host, root in self.installed.items():
            with self.subTest(host=host):
                loaded = (root / "skills/xy-config/SKILL.md").read_bytes()
                header, body = builder.split_frontmatter(loaded)
                # 直接检查实际发现目录中的官方字段与工具授权面；不是只对源文案断言。
                self.assertNotIn(b"allowed-tools:", header)
                self.assertNotIn(b"context:", header)
                self.assertNotIn(b"agent:", header)
                self.assertNotIn(b"model:", header)
                self.assertNotIn(b"@HOST@", loaded)
                self.assertNotIn(b"@INVOCATION@", loaded)
                self.assertIn(b"--host " + host.encode(), body)
                self.assertEqual(builder.render_maintenance_skill(original, host), loaded)
                # 从实际发现正文与主会话路由分别核对同一显式调用；测试期望独立于构建替换函数。
                actions = "open|browser|status|doctor|rebind" if host == "codex" else "open|browser|status|doctor"
                syntax = f"{builder.MAINTENANCE_INVOCATIONS[host]} [{actions}]".encode()
                self.assertIn(syntax, body)
                self.assertIn(syntax, (root / "main-session-context.md").read_bytes())
                self.assertIn(b"`open_model_settings` tool with an empty object", body)
                self.assertIn(b"shell action `open` only for the explicit `browser` invocation", body)
                adapter = "plugins/antigravity/plugin-context.md" if host == "antigravity" else "plugins/plugin-context.md"
                self.assertNotIn((root / adapter).read_bytes(), body)
                policy = root / "skills/xy-config/agents/openai.yaml"
                if host == "codex":
                    self.assertEqual((PACK / "plugins/maintenance/skills/xy-config/agents/openai.yaml").read_bytes(),
                                     policy.read_bytes())
                    self.assertIn(b"policy:\n  allow_implicit_invocation: false\n", policy.read_bytes())
                    self.assertNotIn(b"disable-model-invocation:", header)
                else:
                    self.assertIn(b"disable-model-invocation: true\n", header)
                    self.assertFalse(policy.exists())

    def test_main_entries_consume_only_the_short_route_and_defer_business_authority(self):
        original = (PACK / "plugins/main-session-context.md").read_bytes()
        for host, root in self.installed.items():
            with self.subTest(host=host):
                adapter = "plugins/antigravity/plugin-context.md" if host == "antigravity" else "plugins/plugin-context.md"
                expected = builder.render_main_context(original, host, adapter)
                self.assertEqual(expected, (root / "main-session-context.md").read_bytes())
                self.assertEqual(original, (root / "plugins/main-session-context.md").read_bytes())
                if host == "claude":
                    entry = (root / "agents/pm.md").read_bytes()
                elif host == "antigravity":
                    entry = (root / "rules/AGENTS.md").read_bytes()
                else:
                    # 在摘除业务权威的临时副本中运行真实 Hook，证明其载入路径只需短
                    # 主会话适配。它只提醒分支，不执行业务或维护命令。
                    authorities = [root / "product/WORKFLOW.md", root / "skills/xy-workflow/SKILL.md"]
                    for path in authorities:
                        path.rename(path.with_suffix(".temporarily-absent"))
                    try:
                        result = subprocess.run([sys.executable, "-B", str(root / "hooks/session_start.py")],
                            cwd=self.root, env=isolated_environment(self.root / "hook-scope"),
                            input='{"prompt":"实现 xy-config status"}', capture_output=True, text=True, timeout=10)
                    finally:
                        for path in authorities:
                            path.with_suffix(".temporarily-absent").rename(path)
                    self.assertEqual(0, result.returncode, result.stderr)
                    entry = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"].encode()
                self.assertIn(expected, entry)
                self.assertNotIn((root / adapter).read_bytes(), entry)
                # 原业务权威逐字节保留且仍可解析，普通业务调用继续消费既有门禁。
                self.assertEqual((PACK / "product/WORKFLOW.md").read_bytes(),
                                 (root / "product/WORKFLOW.md").read_bytes())

    def test_component_payload_is_a_closed_thin_whitelist_with_provenance(self):
        prefix = "plugins/maintenance/"
        common = {prefix + name for name in ("__init__.py", "launcher.sh", "launcher.py", "component_store.py",
                                             "component.json", "workflow_maintenance.py", "skills/xy-config/SKILL.md")}
        for host, root in self.installed.items():
            with self.subTest(host=host), zipfile.ZipFile(self.archives[host]) as archive:
                expected = common if host == "antigravity" else common | {prefix + "skills/xy-maintenance/SKILL.md"}
                metadata = json.loads((root / "sources.json").read_bytes())
                originals = json.loads((root / "workflow-sources.json").read_bytes())["files"]
                actual = {path.relative_to(root).as_posix() for path in (root / prefix).rglob("*")
                          if path.is_symlink() or not path.is_dir()}
                self.assertEqual(expected, actual)
                self.assertCountEqual(expected, [name for name in archive.namelist() if name.startswith(prefix)])
                # Codex 的显式调用策略只投影到发现目录，不重复放入组件目录。
                policy = prefix + "skills/xy-config/agents/openai.yaml"
                self.assertEqual(expected | ({policy} if host == "codex" else set()),
                                 {name for name in metadata["source_files"] if name.startswith(prefix)})
                for hashes in (metadata["payload_sha256"], originals):
                    self.assertEqual(expected, {name for name in hashes if name.startswith(prefix)})
                for relative in expected:
                    content = (root / relative).read_bytes()
                    self.assertEqual((PACK / relative).read_bytes(), content)
                    self.assertEqual(content, archive.read(relative))
                    mode = stat.S_IFREG | (0o755 if relative == prefix + "launcher.sh" else 0o644)
                    self.assertEqual(mode, archive.getinfo(relative).external_attr >> 16, relative)
                    self.assertEqual(mode, (root / relative).lstat().st_mode, relative)
                    digest = hashlib.sha256(content).hexdigest()
                    for hashes in (metadata["source_files"], metadata["payload_sha256"], originals):
                        self.assertEqual(digest, hashes[relative], relative)
                self.assertFalse((root / "native_config").exists())
                self.assertEqual([], list(root.rglob("*.zip")))
                settings = "mcp_config.json" if host == "antigravity" else ".mcp.json"
                registrations = {path.relative_to(root).as_posix() for path in root.rglob("*")
                                 if path.name in {"mcp.json", ".mcp.json", "mcp_config.json"}}
                self.assertEqual({settings}, registrations)

    def test_detached_packaged_readonly_commands_use_the_real_parser_without_writes_or_start(self):
        # 显式 API 注入只用于短命测试根；生产 Skill 不传这些隔离路径。真实打包
        # launcher 与 component_store 离开源码后运行，任何子进程调用都会立即失败。
        code = '''import json, runpy, sys
from pathlib import Path
module = runpy.run_path(sys.argv[1])
def forbidden(*args, **kwargs):
    raise AssertionError("只读命令不能启动独立组件")
report, status = module["run"](sys.argv[3:], component_root=Path(sys.argv[2]), invoke=forbidden)
print(json.dumps({"report": report, "exit": status}))
'''
        for host, root in self.installed.items():
            for action in ("status", "doctor"):
                with self.subTest(host=host, action=action):
                    absent = self.root / ("absent-component-" + host + "-" + action)
                    result = subprocess.run([sys.executable, "-I", "-B", "-c", code,
                        str(root / "plugins/maintenance/launcher.py"), str(absent), action, "--host", host],
                        cwd=self.root, env=isolated_environment(self.root / "readonly-home"),
                        capture_output=True, text=True, timeout=10)
                    self.assertEqual(0, result.returncode, result.stdout + result.stderr)
                    value = json.loads(result.stdout)
                    self.assertEqual(2, value["exit"])
                    self.assertEqual("preparation_required", value["report"]["state"])
                    self.assertEqual({"host": host, "scope": "global", "project": None}, value["report"]["location"])
                    self.assertIsNone(value["report"]["launch_file"])
                    self.assertFalse(absent.exists())

    def test_detached_launcher_binds_every_action_to_its_own_physical_plugin_root(self):
        # 使用真实打包 launcher 的解析和响应校验，只替换外部组件选择/调用。
        # 来源不可由用户输入，open/status/doctor 都以单个 argv 传递自身根；
        # 独立组件会据此执行来源摘要校验和服务身份绑定。
        code = '''import json, runpy, sys
from pathlib import Path
from types import SimpleNamespace
module = runpy.run_path(sys.argv[1])
calls = []
module["run"].__globals__["installed"] = lambda root, data: root / "component"
def invoke(command, **options):
    calls.append({"command": command, "shell": options.get("shell", False)})
    args = module["arguments"]([sys.argv[3], "--host", sys.argv[4]])
    data = module["descriptor"](Path(sys.argv[1]).with_name("component.json"))
    response = module["receipt"](args, data, "ok", "stopped")
    return SimpleNamespace(stdout=json.dumps(response), returncode=0)
report, status = module["run"]([sys.argv[3], "--host", sys.argv[4]], component_root=Path(sys.argv[2]), invoke=invoke)
print(json.dumps({"report": report, "exit": status, "calls": calls}))
'''
        for host, root in self.installed.items():
            for action in ("open", "status", "doctor"):
                with self.subTest(host=host, action=action):
                    absent = self.root / ("source-bound-component-" + host + "-" + action)
                    result = subprocess.run(["bash", str(root / "lib/python_runtime.sh"), "-B", "-X", "utf8", "-c", code,
                        str(root / "plugins/maintenance/launcher.py"), str(absent), action, host],
                        cwd=self.root, env=isolated_environment(self.root / "source-bound-home"),
                        capture_output=True, text=True, timeout=10)
                    self.assertEqual(0, result.returncode, result.stdout + result.stderr)
                    value = json.loads(result.stdout)
                    self.assertEqual(0, value["exit"], value)
                    self.assertEqual(1, len(value["calls"]))
                    command = value["calls"][0]["command"]
                    self.assertEqual(1, command.count("--preparation-source"))
                    self.assertEqual(str(root.resolve()), command[command.index("--preparation-source") + 1])
                    self.assertEqual(1, command.count("--data-dir"))
                    # 生命周期状态绑定组件版本与物理来源，不与项目配置根混同。
                    version = value["report"]["component"]["version"]
                    source_identity = "source-" + hashlib.sha256(str(root.resolve()).encode()).hexdigest()
                    state = absent / "state" / host / version / source_identity
                    self.assertEqual(str(state), command[command.index("--data-dir") + 1])
                    self.assertFalse(value["calls"][0]["shell"])
                    if action == "open":
                        self.assertTrue(state.is_dir())
                        self.assertEqual([], list(state.iterdir()))
                    else:
                        self.assertFalse(absent.exists())

    def test_real_launchers_share_inventory_keep_distinct_state_and_use_host_preferences(self):
        from native_config.server import read_connection

        home = self.root / "maintenance-home"
        home.mkdir()
        # 已启动过的 Claude 宿主有自己的配置根。保留这个前置条件，让本用例
        # 验证插件来源与偏好读写，首次创建的仍是该宿主中的偏好文件。
        (home / ".claude").mkdir(mode=0o700)
        storage = home / ".xy-workflow"
        inventory = storage / "components/native-agent-config"
        artifact = runpy.run_path(str(PACK / "packaging/build_agent_config.py"))["build"](PACK, self.root / "maintenance-component")
        component = self.installed["codex"] / "plugins/maintenance/component.json"
        self.assertEqual(json.loads(component.read_bytes())["artifact"]["sha256"], artifact["sha256"])
        preferences = {"codex": (".codex", {"model": "gpt-6", "effort": "high"}),
                       "claude": (".claude", {"model": "opus", "effort": "high"}),
                       "antigravity": (".gemini/config", {"model": "flash"})}
        owned_services = []

        def cleanup_service(runtime, pid):
            connection = runtime / "connection.json"
            if connection.is_file() and read_connection(runtime)["pid"] == pid:
                try:
                    os.kill(pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                deadline = time.monotonic() + 5
                while connection.exists() and time.monotonic() < deadline:
                    time.sleep(.02)

        def launch(root, host, action, *extra, expected=0):
            result = subprocess.run(
                ["bash", str(root / "plugins/maintenance/launcher.sh"), action, "--host", host, "--home", str(home), *extra],
                cwd=self.root, env=isolated_environment(home), capture_output=True, text=True, timeout=32)
            self.assertEqual(expected, result.returncode, result.stdout + result.stderr)
            return json.loads(result.stdout)

        def snapshot(root):
            return {str(path.relative_to(root)): (path.stat().st_mode, path.stat().st_mtime_ns,
                    path.read_bytes() if path.is_file() else None) for path in root.rglob("*")}

        try:
            for host, (config_root, expected) in preferences.items():
                with self.subTest(host=host):
                    root = self.installed[host]
                    descriptor = json.loads((root / "plugins/maintenance/component.json").read_bytes())
                    source = "source-" + hashlib.sha256(str(root.resolve()).encode()).hexdigest()
                    runtime = storage / "state/native-agent-config" / host / descriptor["version"] / source / "console"
                    before = snapshot(home)
                    if host == "codex":
                        self.assertEqual("preparation_required", launch(root, host, "status", expected=2)["state"])
                        self.assertEqual(before, snapshot(home))
                        self.assertFalse(storage.exists())
                        options = ("--prepare", "--artifact", artifact["artifact"])
                    else:
                        self.assertEqual("stopped", launch(root, host, "status")["state"])
                        self.assertEqual(before, snapshot(home))
                        options = ()
                    opened = launch(root, host, "open", "--no-browser", *options)
                    record = read_connection(runtime)
                    owned_services.append((runtime, record["pid"]))
                    self.assertEqual("ready", opened["state"])
                    self.assertTrue(Path(opened["launch_file"]).is_relative_to(runtime))
                    before = snapshot(home)
                    for action in ("status", "doctor"):
                        result = launch(root, host, action)
                        self.assertEqual(opened["console_url"], result["console_url"])
                        self.assertIsNone(result["launch_file"])
                    self.assertEqual(before, snapshot(home))

                    def request(method, route, body=None):
                        port = record["port"]
                        client = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                        try:
                            client.request(method, route, body=json.dumps(body) if body is not None else None,
                                           headers={"Authorization": "Bearer " + record["token"],
                                                    "Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json"})
                            response = client.getresponse()
                            self.assertEqual(200, response.status)
                            return json.loads(response.read())
                        finally:
                            client.close()

                    host_preference = home / config_root / "native-agent-config/dispatch-preferences.json"
                    self.assertFalse(host_preference.exists())
                    context = request("GET", "/api/context?host=" + host)
                    defaults = next(row for row in context["dispatch_preferences"]["targets"] if row["target"] == "*")
                    self.assertEqual({}, defaults["overrides"])
                    preview = request("POST", "/api/preview", {"host": host, "revision": context["revision"],
                        "dispatch_preferences": {"edits": {"*": expected}}})
                    self.assertEqual(expected, {row["field"]: row["after"] for row in preview["changes"]})
                    applied = request("POST", "/api/apply", {"preview_id": preview["preview_id"]})
                    self.assertTrue(applied["saved"], (applied.get("error_type"), applied["results"]))
                    self.assertTrue(host_preference.is_file())
                    reader = subprocess.run(
                        ["bash", str(root / "lib/python_runtime.sh"), "-B", "-X", "utf8", str(root / "plugins/source_pack.py"),
                         "dispatch-preferences", "--host", host, "--agent", "*", "--home", str(home)],
                        cwd=self.root, env=isolated_environment(home), capture_output=True, text=True, timeout=10)
                    self.assertEqual(0, reader.returncode, reader.stdout + reader.stderr)
                    self.assertEqual(expected, json.loads(reader.stdout)["preferences"])
            self.assertEqual({"artifacts", "prepare.lock", "registry.json", "versions"},
                             {path.name for path in inventory.iterdir()})
            self.assertEqual(1, len(list((inventory / "versions").iterdir())))
            self.assertEqual([], list(storage.rglob("dispatch-preferences.json")))
        finally:
            for runtime, pid in reversed(owned_services):
                cleanup_service(runtime, pid)

    def test_detached_rebind_inspects_current_fields_without_rewriting_custom_definitions(self):
        root = self.installed["codex"]
        case = self.root / "detached-rebind"
        case.mkdir()
        home = case / "home"
        home.mkdir()
        component_build = runpy.run_path(str(PACK / "packaging/build_agent_config.py"))["build"]
        artifact = component_build(PACK, case / "component-build")
        descriptor = json.loads((root / "plugins/maintenance/component.json").read_bytes())
        self.assertEqual(descriptor["artifact"]["sha256"], artifact["sha256"])
        probe = """import json, runpy, sys
from pathlib import Path
plugin, case, archive = (Path(value) for value in sys.argv[1:4])
module = runpy.run_path(str(plugin / "plugins/maintenance/launcher.py"))
component_root = case / "component"
data = module["descriptor"](plugin / "plugins/maintenance/component.json")
if sys.argv[4] == "prepare-fixture":
    target = module["prepare"](component_root, data, archive)
    sys.path.insert(0, str(target))
    from native_config.service import ModelService
    service = ModelService(case / "data", home=case / "home", preparation_source=plugin)
    print(json.dumps(service.prepare_missing_builtins()))
else:
    report, code = module["run"](["rebind", "--host", sys.argv[4], "--home", str(case / "home"),
                                  *sys.argv[5:]], component_root=component_root)
    print(json.dumps(report))
    raise SystemExit(code)
"""
        def invoke(*arguments, expected=0):
            result = subprocess.run([sys.executable, "-I", "-B", "-c", probe, str(root), str(case),
                                     artifact["artifact"], *arguments], cwd=case, text=True,
                                    capture_output=True, timeout=30)
            self.assertEqual(expected, result.returncode, result.stdout + result.stderr)
            return json.loads(result.stdout)

        self.assertGreater(invoke("prepare-fixture")["created"], 0)
        definition = home / ".codex/agents/xy-backend.toml"
        current = definition.read_bytes()
        # 当前包生成的引导不再固化路径。去掉组件创建标记后，即使正文相同也不得接管。
        self.assertNotIn(str(root).encode(), current)
        unmanaged = current.split(b"\n", 1)[1]
        modified = current.replace(b"Codex managed role bootstrap", b"Customized bootstrap")
        for body, reason in ((current, "current_definition"), (unmanaged, "unmanaged_definition"),
                             (modified, "unknown_managed_template")):
            definition.write_bytes(body)
            preview = invoke("codex")["native_rebind"]
            self.assertEqual({"status", "inspection"}, set(preview))
            self.assertEqual("checked", preview["status"])
            rows = {item["role"]: item["reason"] for item in preview["inspection"]["definitions"]}
            self.assertEqual(reason, rows["xy-backend"])
            self.assertEqual(body, definition.read_bytes())

        for other in ("claude", "antigravity"):
            self.assertEqual("invalid_arguments", invoke(other, expected=2)["code"])
        self.assertEqual("invalid_arguments", invoke("codex", "--confirm", "b" * 64, expected=2)["code"])
        self.assertEqual(modified, definition.read_bytes())

    def test_launcher_version_source_slots_preserve_legacy_ready_and_share_cross_project(self):
        # 运行两个真实打包物理入口，只替换独立组件选择/进程边界。旧连接记录代表
        # 仍在服务的旧版本：启动器不得为打开新组件重写、迁移或删除它们。
        # fake组件仅模拟自己的open写连接；只读命令主动禁止mkdir以防隐式修复。
        code = '''import json, runpy, sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
root = Path(sys.argv[3])
legacy = [root / "state/console/connection.json", root / "state/codex/console/connection.json"]
for path in legacy:
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"state": "ready", "service_version": "0.1.4", "instance_id": "legacy-live"}))
legacy_before = [(path.read_bytes(), path.stat().st_mtime_ns) for path in legacy]
projects = [root.parent / "project-a", root.parent / "project-b"]
for project in projects:
    project.mkdir()
home = root.parent / "isolated-native-home"
calls = []
def snapshot():
    return {str(path.relative_to(root)): (path.stat().st_mode, path.stat().st_mtime_ns,
            path.read_bytes() if path.is_file() else None) for path in root.rglob("*")}
def launch(source, version, action, project):
    module = runpy.run_path(source)
    data = module["descriptor"](Path(source).with_name("component.json"))
    data["version"] = version
    data["artifact"]["name"] = "native-agent-config-" + version + ".zip"
    module["run"].__globals__["packaged_descriptor"] = lambda source: data
    module["run"].__globals__["installed"] = lambda component_root, selected: component_root / "component"
    argv = [action, "--host", "codex", "--home", str(home), "--project", str(project)]
    if action == "open":
        argv.append("--no-browser")
    args = module["arguments"](argv)
    def invoke(command, **options):
        state = Path(command[command.index("--data-dir") + 1])
        calls.append({"action": action, "version": version, "source": str(Path(source).resolve().parents[2]),
                      "project": str(project), "command": command, "slot": str(state)})
        if action == "open":
            (state / "console").mkdir(parents=True, exist_ok=True)
            (state / "console/connection.json").write_text(json.dumps({"state": "ready", "service_version": version}))
        response = module["receipt"](args, data, "ready", "ready")
        response["service"] = {"state": "ready", "reused": True}
        return SimpleNamespace(stdout=json.dumps(response), returncode=0)
    before = snapshot()
    if action == "open":
        report, status = module["run"](argv, component_root=root, invoke=invoke)
    else:
        with mock.patch.object(Path, "mkdir", side_effect=AssertionError("只读入口创建目录")):
            report, status = module["run"](argv, component_root=root, invoke=invoke)
        assert snapshot() == before, "只读入口改动状态目录"
    assert status == 0 and report["state"] == "ready", report
# 同组件同来源跨项目复用；同host更换组件版本、或同版本更换物理来源必须分流。
# 当前槽位使用本次真实打包的描述版本，明确固定的 0.1.4 仅作为历史连接夹具。
current_version = json.loads(Path(sys.argv[1]).with_name("component.json").read_bytes())["version"]
launch(sys.argv[1], current_version, "status", projects[0])
launch(sys.argv[1], current_version, "doctor", projects[0])
launch(sys.argv[1], current_version, "open", projects[0])
launch(sys.argv[1], current_version, "open", projects[1])
launch(sys.argv[1], "0.1.4", "open", projects[0])
launch(sys.argv[2], current_version, "open", projects[0])
assert legacy_before == [(path.read_bytes(), path.stat().st_mtime_ns) for path in legacy], "旧ready记录被改动"
assert not home.exists(), "生命周期分流不能复制真实配置根"
print(json.dumps({"calls": calls, "legacy_preserved": True, "home_unchanged": True}))
'''
        component_root = self.root / "slot-lifecycle-components"
        result = subprocess.run(["bash", str(self.installed["codex"] / "lib/python_runtime.sh"),
            "-B", "-X", "utf8", "-c", code,
            str(self.installed["codex"] / "plugins/maintenance/launcher.py"),
            str(self.installed["claude"] / "plugins/maintenance/launcher.py"), str(component_root)],
            cwd=self.root, env=isolated_environment(self.root / "slot-lifecycle-home"),
            capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertTrue(report["legacy_preserved"])
        self.assertTrue(report["home_unchanged"])
        calls = report["calls"]
        self.assertEqual(len(calls), 6)
        self.assertEqual({row["slot"] for row in calls[:4]}, {calls[0]["slot"]})
        self.assertEqual(len({calls[index]["slot"] for index in (2, 4, 5)}), 3)
        for row in calls:
            source_identity = "source-" + hashlib.sha256(row["source"].encode()).hexdigest()
            self.assertEqual(Path(row["slot"]), component_root / "state/codex" / row["version"] / source_identity)
            self.assertEqual(row["command"][row["command"].index("--home") + 1], str(self.root / "isolated-native-home"))
            self.assertEqual(row["command"][row["command"].index("--project") + 1], row["project"])

    def test_antigravity_budget_includes_maintenance_and_rejects_its_own_overflow(self):
        root = self.installed["antigravity"]
        actual = list((root / "skills").glob("*/SKILL.md"))
        self.assertEqual(CORE_SKILLS | SELECTED_SKILLS | {"xy-config", "agent-desktop"},
                         {path.parent.name for path in actual})
        for path in actual:
            self.assertLessEqual(len(builder.split_frontmatter(path.read_bytes())[1].strip()), 24_000)
        read_source = builder.read_source
        def oversized(source, relative):
            body = read_source(source, relative)
            return body + ("中" * 8_001).encode() if relative == builder.MAINTENANCE_SKILL else body
        output = self.root / "oversized-maintenance"
        with mock.patch.object(builder, "read_source", side_effect=oversized):
            with self.assertRaisesRegex(ValueError, "skills/xy-config/SKILL.md"):
                builder.build(PACK, output, "antigravity")
        self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
