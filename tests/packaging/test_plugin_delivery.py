"""官方插件的真实离线载荷回归，不以manifest解析代替宿主运行验收。"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlsplit
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import zipfile

from product.release_channels import parse_version


PACK = Path(__file__).resolve().parents[2]
_SPEC = importlib.util.spec_from_file_location("awf_plugin_builder", PACK / "packaging/build_plugin.py")
builder = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(builder)


def isolated_environment(root: Path) -> dict[str, str]:
    """隔离真实用户的中央运行时，避免候选命令被路由到本机活动包。"""
    # 夹具按场景指定自己的 PM 或子线程。继承调用方的会话 ID 会使模拟领取与首签身份冲突。
    environment = {key: value for key, value in os.environ.items()
                   if not key.startswith("AGENT_WORKFLOW_") and key not in {"PYTHONPATH", "CODEX_THREAD_ID"}}
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    environment.update(HOME=str(root.resolve()), CLAUDE_CONFIG_DIR=str(root / "claude-config"),
                       PLUGIN_DATA=str(root.resolve() / "codex-data"),
                       CLAUDE_PLUGIN_DATA=str(root.resolve() / "claude-data"),
                       PYTHONDONTWRITEBYTECODE="1")
    return environment


def package_helper(case, root, project, env, script, command, *args, expected=0, native_home=None):
    prefix = [sys.executable, "-IB", root / "plugins/source_pack.py"]
    if native_home:
        # Keep source-level account lookups in the isolated fixture.
        launch = """
import pwd, sys
from types import SimpleNamespace
home, package, *args = sys.argv[1:]
pwd.getpwuid = lambda uid: SimpleNamespace(pw_dir=home)
sys.path.insert(0, package)
from plugins import source_pack
raise SystemExit(source_pack.main(args))
"""
        prefix = [sys.executable, "-IB", "-c", launch, native_home, root]
    prefix += ["helper", "--project", project, script]
    result = subprocess.run([*prefix, command, *args], cwd=project, env=env, input="",
                            capture_output=True, text=True, timeout=30)
    case.assertEqual(expected, result.returncode, result.stderr or result.stdout)
    return json.loads(result.stderr if expected else result.stdout)


def probe_package(root: Path, host: str, source: str, *arguments: str) -> None:
    """只将解包根加入隔离解释器，避免工作树或本机插件补齐缺失的模块。"""
    bootstrap = """
import sys
from pathlib import Path
root = Path(sys.argv[1])
sys.path.insert(0, str(root))
from lib.hosts.factory import packaged_host
host = packaged_host(root, expected=sys.argv[2])
"""
    result = subprocess.run([sys.executable, "-ISB", "-c", bootstrap + source, root, host, *arguments],
                            cwd=root.parent, env=isolated_environment(root.parent / "home"),
                            capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise AssertionError(f"{host} package probe exited {result.returncode}\n{result.stdout}{result.stderr}")


class ArchiveModesTest(unittest.TestCase):
    def test_native_processes_in_runtime_whitelist(self):
        # 只替换宿主日志读取。未结束的写入保留保护，结束后仍不能把写过文件的角色当独立审核人。
        probe = """
from unittest import TestCase, mock
from lib.harness.dispatch import session_native
from lib.hosts import dispatch_contract, native_generation, native_processes
from lib.runtime.contracts import Fault, TaskGraphError

case = TestCase()
case.assertIs(session_native.native_event_settlement, dispatch_contract.native_event_settlement)
case.assertEqual(root / "lib/hosts/native_processes.py", Path(native_processes.__file__))
pm = host + ":fixture"
binding = dict(workspace=str(root.parent), kind="reviewer", agent="reviewer", profile={})
if host == "codex":
    change = dict(type="FileChange", id="edit")
    start = dict(type="event_msg", payload=dict(type="item_started", item=change))
    end = dict(type="event_msg", payload=dict(type="item_completed", item=dict(change, status="completed")))
else:
    start = dict(type="assistant", message=dict(role="assistant", content=[
        dict(type="tool_use", id="edit", name="Edit", input={})]))
    end = dict(type="user", message=dict(role="user", content=[
        dict(type="tool_result", tool_use_id="edit", is_error=False)]))

turns = ['{"verdict":"PASS"}']
with mock.patch.object(native_generation, "read") as read:
    read.return_value = (turns, [start], [start])
    with case.assertRaises(TaskGraphError) as pending:
        session_native.verify_protection(root, pm, binding)
    case.assertEqual(Fault.PENDING, pending.exception.code)
    events = [start, end]
    read.return_value = (turns, events, events)
    session_native.verify_protection(root, pm, binding)
    with case.assertRaisesRegex(TaskGraphError, "independent role changed files"):
        session_native.observe(root, pm, binding, result="PASS")
"""
        relative = "lib/hosts/native_processes.py"
        old = "lib/harness/dispatch/native_processes.py"
        self.assertFalse((PACK / old).exists())
        for host in ("codex", "claude"):
            with self.subTest(host=host), tempfile.TemporaryDirectory() as directory:
                base = Path(directory).resolve()
                archive = builder.build(PACK, base, host)
                with zipfile.ZipFile(archive) as package:
                    self.assertEqual([relative], [name for name in package.namelist()
                                                  if Path(name).name == "native_processes.py"])
                    self.assertEqual((PACK / relative).read_bytes(), package.read(relative))
                builder.unpack_archive(archive, base / host)
                probe_package(base / host, host, probe)

    def test_malformed_doc_declaration_does_not_partially_sync_other_docs(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            (source / "plugins").mkdir()
            for relative in ("README.md", "plugins/INSTALL.md", "plugins/PLUGIN.md"):
                shutil.copyfile(PACK / relative, source / relative)
            readme = (source / "README.md").read_bytes()
            guide = source / "plugins/PLUGIN.md"
            original = guide.read_bytes()
            for malformed in (original.replace(b"# xy-workflow ", b"# ", 1),
                              b"\n" + original,
                              original.splitlines()[0] + b"\n" + original,
                              original.replace(b"\n## ", b"\n" + original.splitlines()[2] + b"\n## ", 1)):
                guide.write_bytes(malformed)
                with self.assertRaisesRegex(ValueError, r"plugins/PLUGIN\.md.*97\.2\.1"):
                    builder.version_documents(source, "97.2.1", sync=True)
                self.assertEqual(readme, (source / "README.md").read_bytes())
                self.assertEqual(malformed, guide.read_bytes())
            guide.write_bytes(original + b"\xff")
            with self.assertRaisesRegex(ValueError, r"plugins/PLUGIN\.md.*UTF-8"):
                builder.version_documents(source, "97.2.1", sync=True)
            self.assertEqual(readme, (source / "README.md").read_bytes())

    def test_doc_sync_stages_every_file_before_replacing_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            (source / "plugins").mkdir()
            originals = {}
            for relative in builder.DOC_VERSION_FIELDS:
                path = source / relative
                shutil.copyfile(PACK / relative, path)
                originals[path] = path.read_bytes()
            write_bytes = Path.write_bytes

            def fail_install_write(path, data):
                if path.name == "INSTALL.md":
                    raise PermissionError("read-only install directory")
                return write_bytes(path, data)

            with mock.patch.object(Path, "write_bytes", fail_install_write), self.assertRaises(PermissionError):
                builder.version_documents(source, "97.2.2", sync=True)
            self.assertEqual(originals, {path: path.read_bytes() for path in originals})

    def test_host_profile_rejects_layout_and_projection_overrides(self):
        relative = "platforms/antigravity/host_profile.json"
        original = (PACK / relative).read_bytes()
        # 直接走实际装配读取入口，保证包配置无法声明跨宿主、共享载荷或任意变换。
        cases = (
            ({"host": "codex"}, {}, "identity"),
            ({"manifest_target": ".codex-plugin/plugin.json"}, {}, "official manifest"),
            ({"extra": "unknown"}, {}, "unknown fields"),
            ({"role_projection": "codex-native-templates"}, {}, "role projection"),
            ({}, {"target": "product/WORKFLOW.md"}, "allowed layout"),
            ({}, {"source": "platforms/antigravity/../codex/plugin.json.in"}, "canonical relative"),
            ({}, {"source": "platforms/codex/hooks/hooks.json"}, "allowed root"),
            ({}, {"transform": "main-session-rules"}, "transform"),
        )
        with tempfile.TemporaryDirectory(prefix="awf-host-profile-") as temporary:
            source = Path(temporary)
            profile_path = source / relative
            profile_path.parent.mkdir(parents=True)
            for profile_changes, resource_changes, diagnostic in cases:
                with self.subTest(changes=(profile_changes, resource_changes)):
                    profile = json.loads(original)
                    profile.update(profile_changes)
                    profile["resources"][0].update(resource_changes)
                    profile_path.write_bytes(builder.json_bytes(profile))
                    with self.assertRaisesRegex(ValueError, diagnostic):
                        builder.load_host_profile(source, "antigravity")
            duplicate = json.loads(original)
            duplicate["resources"].append(duplicate["resources"][0])
            profile_path.write_bytes(builder.json_bytes(duplicate))
            with self.assertRaisesRegex(ValueError, "duplicated"):
                builder.load_host_profile(source, "antigravity")
            profile_path.unlink()
            profile_path.symlink_to(PACK / relative)
            with self.assertRaisesRegex(ValueError, "must not use symlinks"):
                builder.load_host_profile(source, "antigravity")
            profile_path.unlink()
            linked_profile = source / "linked-profile.json"
            linked_profile.write_bytes(original)
            os.link(linked_profile, profile_path)
            with self.assertRaisesRegex(ValueError, "single-link"):
                builder.load_host_profile(source, "antigravity")
            profile_path.unlink()
            profile_path.write_bytes(original.replace(b'"schema_version": 1,', b'"schema_version": 2, "schema_version": 1,'))
            with self.assertRaisesRegex(ValueError, "duplicate field"):
                builder.load_host_profile(source, "antigravity")

    def test_builder_accepts_stable_and_historical_alpha_through_shared_version_contract(self):
        # 在版本门禁之后停止，不重复装配三宿主；真实载荷与依赖闭包由统一冻结构建验证。
        for version in ("3.0.1", "3.0.0-alpha.10"):
            with self.subTest(version=version), \
                 mock.patch.object(builder, "read_source", return_value=(version + "\n").encode("ascii")), \
                 mock.patch.object(builder, "validate_business_confirmation_pack", side_effect=RuntimeError("reached-source-contract")):
                with self.assertRaisesRegex(RuntimeError, "reached-source-contract"):
                    builder.payload(PACK, "codex")
        for version in ("03.0.1", "3.0.1-beta.1", "3.0.1+local", "3.0.1-alpha.01"):
            with self.subTest(version=version), mock.patch.object(builder, "read_source", return_value=(version + "\n").encode("ascii")):
                with self.assertRaisesRegex(ValueError, "发行版本"):
                    builder.payload(PACK, "codex")

    def test_shared_archive_modes_preserve_root_and_prefixed_locked_resources(self):
        """同一权限权威同时覆盖ZIP写入、根启动器与带prefix的上游可执行文件。"""
        vendor = "third_party/selected-skills/playwright-cli/runtime/tool.sh"
        lock = json.dumps({"dependencies": {"playwright-cli": {"files": {"runtime/tool.sh": {"mode": 0o755}}}}}).encode()
        files = {"README.md": b"readme", "plugins/source_pack.py": b"entry", "plugins/xy-harness": b"harness",
                 "lib/python_runtime.sh": b"python", "plugins/maintenance/launcher.sh": b"launcher",
                 builder.SELECTED_LOCK: lock, vendor: b"tool"}
        expected = {name: 0o100644 for name in files}
        expected.update({name: 0o100755 for name in ("plugins/source_pack.py", "plugins/xy-harness",
                                                    "lib/python_runtime.sh", "plugins/maintenance/launcher.sh", vendor)})
        self.assertEqual(expected, builder.archive_modes(files))
        prefix = "plugins/xy-workflow/"
        local = {prefix + name: body for name, body in files.items()}
        local_modes = {prefix + name: mode for name, mode in expected.items()}
        unrelated = "plugins/another/plugins/xy-harness"
        local[unrelated] = b"unrelated"
        local_modes[unrelated] = 0o100644
        self.assertEqual(local_modes, builder.archive_modes(local))
        with tempfile.TemporaryDirectory(prefix="awf-archive-modes-") as temporary:
            target = Path(temporary) / "plugin.zip"
            builder.write_archive(local, target)
            with zipfile.ZipFile(target) as archive:
                self.assertEqual(local_modes, {entry.filename: entry.external_attr >> 16 for entry in archive.infolist()})

    def test_archive_modes_reject_permissions_outside_the_fixed_file_contract(self):
        for mode in (0o600, 0o777, 0o4755, True, "755"):
            with self.subTest(mode=mode):
                lock = json.dumps({"dependencies": {"playwright-cli": {"files": {"runtime/tool.sh": {"mode": mode}}}}}).encode()
                with self.assertRaisesRegex(ValueError, "644 or 755"):
                    builder.archive_modes({builder.SELECTED_LOCK: lock})


class GuidanceProjectionTest(unittest.TestCase):
    def test_guidance_stays_discoverable_without_unconditional_native_role_preload(self):
        optional = {"xy-web-guidance", "xy-apple-guidance", "xy-mobile-ui"}
        mobile_consumers = {"xy-uiux", "xy-apple", "xy-android", "xy-web", "xy-qa"}
        self.assertTrue(optional <= builder.CORE_SKILLS)
        for host in builder.HOSTS:
            envelope_path = "plugins/antigravity/plugin-context.md" if host == "antigravity" else "plugins/plugin-context.md"
            envelope_source = "platforms/antigravity/plugin-context.md" if host == "antigravity" else envelope_path
            envelope = (PACK / envelope_source).read_bytes()
            for skill in optional:
                # 走与实包相同的三端渲染入口，保留可发现 frontmatter 和完整共享正文。
                original = (PACK / "platforms/shared/skills" / skill / "SKILL.md").read_bytes()
                header, body = builder.split_frontmatter(builder.render_skill(original, envelope_path))
                self.assertIn(("name: " + skill + "\n").encode(), header)
                self.assertNotIn(b"disable-model-invocation: true", header)
                self.assertTrue(body.endswith(builder.split_frontmatter(original)[1]))
            for role, bound in builder.ROLE_SKILLS.items():
                self.assertTrue(optional.isdisjoint(bound))
                # 原生移动 UI 与微信小程序由对应角色按需引用，发现不会改变固定预载。
                role_source = (PACK / "roles" / (role + ".md")).read_bytes()
                self.assertEqual(role in mobile_consumers, b"`xy-mobile-ui`" in role_source)
                if host == "codex":
                    # Codex既有Shell生成器消费同一名称CLI，实际输出不能自动加新指导入口。
                    projected = subprocess.run([sys.executable, "-B", str(PACK / "lib/skills/role_skills.py"), role],
                                               capture_output=True, text=True, timeout=10)
                    self.assertEqual(0, projected.returncode, projected.stdout + projected.stderr)
                    self.assertEqual(list(bound), projected.stdout.splitlines())
                else:
                    header, _ = builder.split_frontmatter(builder.render_agent(role, role_source, envelope, host))
                    for skill in optional:
                        native = (builder.PLUGIN_NAME + ":" if host == "claude" else "skills/") + skill
                        self.assertNotIn(("  - " + native + "\n").encode(), header)


class PluginDeliveryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # 请求级验证可显式复用 scratch 内固定位置并保留真实包外证据；普通测试
        # 仍用既有临时目录。绝不把该入口当成本机插件安装或改写宿主配置。
        retained = os.environ.get("AGENT_WORKFLOW_DELIVERY_FIXTURE_ROOT")
        cls.temporary = None if retained else tempfile.TemporaryDirectory(prefix="awf-plugin-delivery-")
        cls.root = Path(retained if retained else cls.temporary.name).resolve()
        if retained:
            cls.root.mkdir(parents=True, exist_ok=True)
        cls.archives, cls.installed = {}, {}
        for host in builder.HOSTS:
            if retained:
                # 请求级真实交付沿正式单平台 CLI 入口构建，同一个 fixture 持有三端
                # 载荷及原始日志；不借 build_candidates 或安装宿主插件制造通过。
                command = ["bash", str(PACK / "lib/python_runtime.sh"), "-B", "-X", "utf8",
                           str(PACK / "packaging/build_plugin.py"), "--host", host,
                           "--output-dir", str(cls.root / "first")]
                built = subprocess.run(command, capture_output=True, text=True, timeout=120)
                with (cls.root / ("delivery-build-" + host + ".log")).open("a", encoding="utf-8") as log:
                    log.write(json.dumps({"command": command, "exit_code": built.returncode}, ensure_ascii=False) + "\n")
                    log.write(built.stdout + built.stderr + "\n")
                if built.returncode:
                    raise AssertionError(built.stdout + built.stderr)
                archive = Path(built.stdout.strip())
            else:
                archive = builder.build(PACK, cls.root / "first", host)
            installed = cls.root / "installed" / host
            installed.mkdir(parents=True, exist_ok=bool(retained))
            builder.unpack_archive(archive, installed)
            cls.archives[host], cls.installed[host] = archive, installed

    @classmethod
    def tearDownClass(cls):
        if cls.temporary is not None:
            cls.temporary.cleanup()

    def test_two_offline_builds_are_byte_identical(self):
        # 第二个输出目录及归档mtime不同，ZIP内固定元数据仍必须让字节完全相同。
        for host in builder.HOSTS:
            with self.subTest(host=host):
                second = builder.build(PACK, self.root / "second", host)
                self.assertEqual(self.archives[host].read_bytes(), second.read_bytes())
                expected = hashlib.sha256(second.read_bytes()).hexdigest()
                self.assertEqual(expected, second.with_suffix(".zip.sha256").read_text().split()[0])

    def test_native_manifest_shapes_use_only_documented_fields(self):
        allowed = {
            "codex": {"name", "version", "description", "author", "skills", "hooks", "mcpServers"},
            "claude": {"name", "version", "description", "author"},
            "antigravity": {"$schema", "name", "displayName", "version", "description", "author"},
        }
        for host, root in self.installed.items():
            with self.subTest(host=host):
                filename = {"codex": "native-agent-context.md", "claude": "pm.md",
                            "antigravity": "plugin-context.md"}[host]
                packaged = f"plugins/{host}/{filename}"
                physical = f"platforms/{host}/{filename}"
                metadata = json.loads((root / "sources.json").read_bytes())
                originals = json.loads((root / "workflow-sources.json").read_bytes())["files"]
                content = (PACK / physical).read_bytes()
                expected = hashlib.sha256(content).hexdigest()
                self.assertEqual(content, (root / packaged).read_bytes())
                self.assertEqual({"source": physical, "transform": "identity"}, metadata["projections"][packaged])
                self.assertEqual(expected, metadata["source_files"][physical])
                self.assertEqual(expected, metadata["source_files"][packaged])
                self.assertEqual(expected, metadata["payload_sha256"][packaged])
                self.assertEqual(expected, originals[packaged])
                manifest = json.loads((root / builder.MANIFESTS[host]).read_bytes())
                self.assertEqual(allowed[host], set(manifest))
                # 从真实宿主装配检查发现描述；界面显示名称由读者语言决定。
                descriptions = [manifest["description"]]
                for entry in [*root.glob("skills/*/SKILL.md"), *root.glob("agents/*.md")]:
                    header, _ = builder.split_frontmatter(entry.read_bytes())
                    description = re.search(r"(?m)^description: (.+(?:\n[ \t]+[^\n]+)*)", header.decode())
                    self.assertIsNotNone(description, entry)
                    descriptions.append(description[1])
                for agent_yaml in root.glob("skills/*/agents/openai.yaml"):
                    descriptions.extend(re.findall(r"(?m)^\s*short_description:\s*(.+)$", agent_yaml.read_text()))
                for value in descriptions:
                    self.assertRegex(value, "[a-zA-Z]")
                    self.assertNotRegex(value, r"[\u3400-\u9fff\uff00-\uffef]")
                self.assertNotIn("agents", manifest)
                # 版本格式由共用发行合同定义，三端清单、来源记录和包内版本都需匹配源码。
                version = (PACK / "product/PLUGIN_VERSION").read_bytes()
                parse_version(manifest["version"])
                self.assertEqual(version.decode("ascii").strip(), manifest["version"])
                self.assertEqual(manifest["version"], metadata["plugin_version"])
                self.assertEqual(version, (root / "product/PLUGIN_VERSION").read_bytes())
                self.assertFalse((root / "product/VERSION").exists())
                self.assertTrue((root / "skills/xy-workflow/SKILL.md").is_file())
                self.assertEqual(host != "codex", (root / "agents").exists())
                if host == "codex":
                    # 真实 CLI 0.167.0 遇到 portable 根清单会漏发现 Hook；禁止
                    # 构建再次同时输出两套入口，从而掩盖默认 PM 入口的缺失。
                    self.assertEqual(".codex-plugin/plugin.json", builder.MANIFESTS[host])
                    self.assertFalse((root / "plugin.json").exists())
                    self.assertEqual("./skills/", manifest["skills"])
                    self.assertEqual("./hooks/hooks.json", manifest["hooks"])
                    self.assertEqual("./.mcp.json", manifest["mcpServers"])
                if host == "antigravity":
                    self.assertIn("skills/xy-workflow/SKILL.md", (root / "rules/AGENTS.md").read_text())
                if host == "claude":
                    self.assertEqual({"agent": "pm"}, json.loads((root / "settings.json").read_bytes()))
                    header, _ = builder.split_frontmatter((root / "agents/pm.md").read_bytes())
                    self.assertNotIn(b"model:", header)
                    for role in builder.ROLE_SKILLS:
                        worker, instructions = builder.split_frontmatter((root / "agents" / (role + ".md")).read_bytes())
                        self.assertIn(b"SubagentHandback", instructions)
                        self.assertNotRegex(worker, rb"(?m)^(tools|permissionMode|hooks|mcpServers):")
                        self.assertIn(b"disallowedTools:\n  - Agent\n", worker)
                        if role == "xy-qa":
                            for tool in (b"Write", b"Edit", b"NotebookEdit"):
                                self.assertIn(b"  - " + tool + b"\n", worker)
                        else:
                            self.assertNotIn(b"  - Write\n", worker)
                    self.assertNotIn(b"tools:", header)
                    self.assertNotIn(b"permissionMode:", header)
                    self.assertNotIn(b"skills:", header)

    def test_packaged_first_party_instructions_use_english(self):
        # 验证模型实际读取的正文。引文、固定标记、旧链接和用户侧文档有自己的语言约定。
        literal = re.compile(r'<a id="[^"]+"></a>|\]\([^)]+\)|`[^`]+`|“[^”]+”')
        for host, root in self.installed.items():
            self.assertEqual([], list(root.glob("skills/xy-*/references/history/*.md")))
            paths = {
                *root.glob("skills/xy-*/**/*.md"), *root.glob("roles/*.md"),
                *root.glob("agents/*.md"), *root.glob("rules/*.md"),
                *root.glob("platforms/*/references/*.md"), *root.glob("platforms/*/WORKER_CONSTRAINTS.md"),
                *root.glob("plugins/**/plugin-context.md"), *root.glob("plugins/**/native-agent-context.md"),
                root / "main-session-context.md", root / "platforms/shared/HOOKS.md", root / "product/WORKFLOW.md",
                root / "product/AGENT_SCHEMA.md", root / "product/GLOBAL_CONSTRAINTS.md",
            }
            paths.update(root.glob("native-agent-templates/codex/*.toml"))
            for path in sorted(paths):
                with self.subTest(host=host, path=path.relative_to(root)):
                    body = path.read_text(encoding="utf-8")
                    if path.suffix == ".toml":
                        body = tomllib.loads(body)["developer_instructions"]
                    if path.name == "candidate-receipt.md":
                        body = body.partition("## 安装或更新候选")[0]
                    fenced = False
                    for number, line in enumerate(body.splitlines(), 1):
                        if line.lstrip().startswith("```"):
                            fenced = not fenced
                        elif not fenced and line != "资源绝对根是：__XY_WORKFLOW_PLUGIN_ROOT__":
                            self.assertNotRegex(literal.sub("", line), r"[\u3400-\u9fff]", f"{path.name}:{number}")

    def test_codex_preparation_templates_are_complete_non_discovered_and_digest_bound(self):
        # 检查真实 ZIP 解包产物：TOML 保留稳定引导，规范正文由当前领取来源供给。
        for host, root in self.installed.items():
            with self.subTest(host=host):
                candidate_root = root / "native-agent-templates/codex"
                if host != "codex":
                    self.assertFalse(candidate_root.exists())
                    self.assertFalse((root / builder.CODEX_NATIVE_CONTEXT).exists())
                    continue
                index = json.loads((root / builder.CODEX_NATIVE_INDEX).read_bytes())
                metadata = json.loads((root / "sources.json").read_bytes())
                originals = json.loads((root / "workflow-sources.json").read_bytes())["files"]
                self.assertEqual({"schema_version", "product", "host", "version", "templates"}, set(index))
                self.assertEqual((1, "xy-workflow", "codex", metadata["plugin_version"]),
                                 (index["schema_version"], index["product"], index["host"], index["version"]))
                self.assertEqual(sorted(builder.ROLE_SKILLS), [item["name"] for item in index["templates"]])
                self.assertEqual({"index.json", *(role + ".toml" for role in builder.ROLE_SKILLS)},
                                 {path.name for path in candidate_root.iterdir()})
                for item in index["templates"]:
                    self.assertEqual({"name", "description", "path", "sha256"}, set(item))
                    body = (root / item["path"]).read_bytes()
                    definition = tomllib.loads(body.decode("utf-8"))
                    self.assertEqual({"name", "description", "developer_instructions"}, set(definition))
                    self.assertEqual((item["name"], item["description"]),
                                     (definition["name"], definition["description"]))
                    self.assertEqual(item["sha256"], hashlib.sha256(body).hexdigest())
                    instructions = definition["developer_instructions"]
                    self.assertTrue(instructions.startswith("Codex managed role bootstrap v1: " + item["name"] + "\n"))
                    self.assertNotIn("__XY_WORKFLOW_PLUGIN_ROOT__", instructions)
                    self.assertNotIn("__XY_WORKFLOW_CODEX_ROLE__", instructions)
                    for canonical in ("roles/" + item["name"] + ".md",
                                      "platforms/codex/WORKER_CONSTRAINTS.md", builder.CODEX_NATIVE_CONTEXT):
                        expected = hashlib.sha256((root / canonical).read_bytes()).hexdigest()
                        self.assertEqual(expected, metadata["source_files"][canonical])
                        self.assertEqual(expected, originals[canonical])
                    projection = metadata["projections"][item["path"]]
                    self.assertEqual("codex-managed-role-bootstrap-v1", projection["transform"])
                    expected = (root / builder.CODEX_NATIVE_CONTEXT).read_text()
                    for token, resource in (("__XY_RUNTIME_SHA256__", "lib/python_runtime.sh"),
                                            ("__XY_ENTRY_SHA256__", "plugins/source_pack.py")):
                        expected = expected.replace(token, hashlib.sha256((root / resource).read_bytes()).hexdigest())
                    self.assertEqual(expected.replace(builder.CODEX_NATIVE_ROLE_PLACEHOLDER, item["name"]), instructions)
                    self.assertNotIn("```python", instructions)
                    self.assertEqual("roles/" + item["name"] + ".md", projection["source"])
                    self.assertEqual(item["sha256"], projection["projection_sha256"])
                    self.assertEqual(item["sha256"], metadata["payload_sha256"][item["path"]])
                    for canonical, expected in projection["dependencies"].items():
                        self.assertEqual(expected, hashlib.sha256((root / canonical).read_bytes()).hexdigest())
                self.assertEqual(hashlib.sha256((root / builder.CODEX_NATIVE_INDEX).read_bytes()).hexdigest(),
                                 metadata["payload_sha256"][builder.CODEX_NATIVE_INDEX])
                self.assertFalse((root / "agents").exists())
                self.assertFalse((root / "native_config").exists())

    def test_codex_template_encoding_preserves_literal_instruction_data(self):
        # 启动正文的引号、反斜杠和多行文本完整往返，不从角色源码扩展 TOML 权限字段。
        body = b'---\nname: xy-backend\ndescription: literal "quoted" role\n---\n\nvalue = "x"\\path\nsecond line\n'
        context = b'__XY_WORKFLOW_CODEX_ROLE__\nvalue = "x"\\path\nsecond line\n'
        description, encoded = builder.render_codex_native_template("xy-backend", body, context)
        definition = tomllib.loads(encoded.decode("utf-8"))
        self.assertEqual('literal "quoted" role', description)
        self.assertEqual({"name", "description", "developer_instructions"}, set(definition))
        self.assertEqual(context.decode().replace(builder.CODEX_NATIVE_ROLE_PLACEHOLDER, "xy-backend"),
                         definition["developer_instructions"])

    def test_packaged_tool_permissions_belong_to_each_native_host(self):
        # Inspect the host-discovered files in the unpacked distributables. An additional
        # handler or matcher changes the contract even if it never recognizes today's tools.
        def command_group(command, *, matcher=None, **options):
            group = {"hooks": [{"type": "command", "command": command, **options}]}
            if matcher is not None:
                group["matcher"] = matcher
            return group

        runner = 'bash "${PLUGIN_ROOT}/lib/python_runtime.sh"'
        claude_entry = ('bash "${CLAUDE_PLUGIN_ROOT}/lib/python_runtime.sh" -I -B -X utf8 '
                        '"${CLAUDE_PLUGIN_ROOT}/hooks/session_start.py"')
        hooks = {
            "codex": {
                "SessionStart": [command_group(runner + ' -I -B -X utf8 "${PLUGIN_ROOT}/hooks/session_start.py"',
                                               matcher="^(startup|resume|clear|compact)$",
                                               statusMessage="Loading Agent Workflow entry", additionalContextLimit=1800)],
                "Stop": [command_group(runner + ' -I -B -X utf8 "${PLUGIN_ROOT}/hooks/result_closeout.py"',
                                       timeout=2)],
            },
            "claude": {
                "SessionStart": [command_group(claude_entry, matcher="^(startup|resume|clear|compact|fork)$")],
                "UserPromptSubmit": [command_group(claude_entry)],
                "PostToolUse": [command_group(claude_entry, matcher="^ExitPlanMode$")],
                "Stop": [command_group(claude_entry + " quiet-stop", timeout=2)],
            },
        }
        for host, expected in hooks.items():
            with self.subTest(host=host):
                root = self.installed[host]
                self.assertFalse((root / "lib/harness/dispatch/session_claude_guard.py").exists())
                self.assertFalse((root / "hooks.json").exists())
                hook_dir = root / "hooks"
                entries = {p.name for p in hook_dir.iterdir()}
                files = {"hooks.json", "session_start.py"}
                if host == "codex":
                    files.add("result_closeout.py")
                self.assertEqual(files, entries)
                self.assertEqual({"hooks": expected}, json.loads((hook_dir / "hooks.json").read_bytes()))
                # 从实际分发目录运行已核对的命令，防止入口参数漂移或回退到会话提示。
                stop, = expected["Stop"][0]["hooks"]
                env = isolated_environment(self.root / (host + "-stop-home"))
                env["PLUGIN_ROOT" if host == "codex" else "CLAUDE_PLUGIN_ROOT"] = str(root)
                result = subprocess.run(["bash", "-c", stop["command"]], cwd=self.root, env=env,
                                        input=json.dumps({"hook_event_name": "Stop", "stop_hook_active": False,
                                                          "cwd": str(self.root),
                                                          "session_id": "01a22506-2713-7550-bc68-97093b6550ec"}),
                                        capture_output=True, text=True, timeout=stop["timeout"])
                self.assertEqual((0, "", ""), (result.returncode, result.stdout, result.stderr))
                if host == "claude":
                    entry = "hooks/session_start.py"
                    source = "platforms/claude/" + entry
                    self.assertEqual((PACK / source).read_bytes(), (root / entry).read_bytes())
                    fingerprint = hashlib.sha256((root / entry).read_bytes()).hexdigest()
                    provenance = json.loads((root / "sources.json").read_bytes())
                    self.assertEqual(fingerprint, provenance["source_files"][source])
                    self.assertEqual(fingerprint, provenance["payload_sha256"][entry])
                    self.assertEqual({"agent": "pm"}, json.loads((root / "settings.json").read_bytes()))

        root = self.installed["antigravity"]
        hooks = json.loads((root / "hooks.json").read_bytes())
        handoff = "xy-workflow-native-handoff"
        progress = "xy-workflow-native-progress"
        self.assertEqual({handoff, progress}, set(hooks))
        self.assertEqual({"PreToolUse"}, set(hooks[handoff]))
        self.assertEqual({"PreInvocation", "Stop"}, set(hooks[progress]))
        group, = hooks[handoff]["PreToolUse"]
        self.assertEqual(".*", group["matcher"])
        handler, = group["hooks"]
        self.assertEqual({"type": "command", "timeout": 20,
                          "command": "bash ./lib/python_runtime.sh -I -B -X utf8 ./hooks/native_dispatch.py"}, handler)
        for event in ("PreInvocation", "Stop"):
            observer, = hooks[progress][event]
            self.assertEqual({"type": "command", "timeout": 10,
                              "command": "bash ./lib/python_runtime.sh -I -B -X utf8 ./hooks/native_progress.py"}, observer)
        self.assertEqual({"native_dispatch.py", "native_progress.py"}, {p.name for p in (root / "hooks").iterdir()})
        stop, = hooks[progress]["Stop"]
        result = subprocess.run(stop["command"].split(), cwd=root, capture_output=True, text=True, timeout=stop["timeout"],
                                env=isolated_environment(self.root / "agy-hook-home"),
                                input=json.dumps({"hookEventName": "Stop", "executionNum": 0,
                                                  "terminationReason": "USER_CANCELED", "fullyIdle": True,
                                                  "continuationActive": False}))
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual({"decision": "allow"}, json.loads(result.stdout))

    def test_packaged_stop_reads_the_session_without_loading_dispatch_or_review(self):
        # Silence alone could also mean a broken module or an unrecognised event.
        for host in ("codex", "claude"):
            with self.subTest(host=host):
                probe_package(self.installed[host], host, """
import io, json, os
from unittest.mock import patch
from lib.harness.dispatch import session_stop
from plugins.source_pack import run_hook
sid = "01a22506-2713-7550-bc68-97093b6550ec"
os.chdir(root)
os.environ.update(CODEX_THREAD_ID=sid, CLAUDE_CODE_SESSION_ID=sid, CLAUDE_PROJECT_DIR=str(Path.cwd()))
event = dict(hook_event_name="Stop", stop_hook_active=False, cwd=str(Path.cwd()), session_id=sid)
sys.stdin = io.TextIOWrapper(io.BytesIO(json.dumps(event).encode()))
sys.argv = ["stop"] + (["quiet-stop"] if host == "claude" else [])
original, observed = session_stop.stop_diagnostics, []
def observe(project, pm):
    result = original(project, pm)
    observed.append((project, pm, result))
    return result
with patch.object(session_stop, "stop_diagnostics", observe):
    try:
        run_hook("session_start.py" if host == "claude" else "result_closeout.py")
    except SystemExit as exc:
        assert exc.code == 0
assert observed == [(Path.cwd(), host + ":" + sid, frozenset())], observed
assert "lib.harness.dispatch.session_flow" not in sys.modules
assert not any(name.startswith("lib.harness.qa.") for name in sys.modules)
""")

    def test_claude_post_tool_exposes_only_successful_plan_receipts(self):
        root = self.installed["claude"]
        hooks = json.loads((root / "hooks/hooks.json").read_bytes())["hooks"]
        handler, = hooks["PostToolUse"][0]["hooks"]
        env = isolated_environment(self.root / "claude-plan-home")
        env.update(CLAUDE_PLUGIN_ROOT=str(root), CLAUDE_PROJECT_DIR=str(self.root))
        plan = "导出已选订单\n"
        event = dict(hook_event_name="PostToolUse", tool_name="ExitPlanMode", tool_use_id="toolu_plan",
                     session_id="01a22506-2713-7550-bc68-97093b6550ec", cwd=str(self.root),
                     tool_response=dict(isAgent=False, plan=plan))

        def run(**changes):
            result = subprocess.run(["bash", "-c", handler["command"]], cwd=self.root, env=env,
                                    input=json.dumps(dict(event, **changes)), capture_output=True, text=True, timeout=15)
            self.assertEqual(0, result.returncode, result.stderr)
            return result.stdout

        self.assertEqual("", run(is_error=True))
        self.assertEqual("", run(agent_id="worker"))
        self.assertEqual("", run(tool_use_id="invalid reference"))
        output = json.loads(run())["hookSpecificOutput"]
        self.assertEqual("PostToolUse", output["hookEventName"])
        self.assertNotIn("permissionDecision", output)
        for fact in (event["tool_use_id"], "claude:" + event["session_id"], hashlib.sha256(plan.encode()).hexdigest()):
            self.assertIn(fact, output["additionalContext"])

    def test_codex_hooks_package_entry_and_result_closeout_under_native_trust(self):
        root = self.installed["codex"]
        hooks = json.loads((root / "hooks/hooks.json").read_bytes())["hooks"]
        start = hooks["SessionStart"][0]
        self.assertNotIn("fork", start["matcher"])
        handler, = hooks["Stop"][0]["hooks"]
        self.assertEqual("command", handler["type"])
        self.assertFalse(handler.get("async", False))
        self.assertIn("${PLUGIN_ROOT}/hooks/result_closeout.py", handler["command"])
        metadata = json.loads((root / "sources.json").read_bytes())
        expected = hashlib.sha256((root / "hooks/result_closeout.py").read_bytes()).hexdigest()
        self.assertEqual(expected, metadata["source_files"]["platforms/codex/hooks/result_closeout.py"])
        self.assertEqual(expected, metadata["payload_sha256"]["hooks/result_closeout.py"])
        for host in ("claude", "antigravity"):
            self.assertFalse((self.installed[host] / "hooks/result_closeout.py").exists())
        env = {**isolated_environment(self.root / "hook-home"), "PLUGIN_ROOT": str(root)}
        run_start, = start["hooks"]
        result = subprocess.run(["bash", "-c", run_start["command"]],
                                cwd=self.root, env=env,
                                input='{"source":"startup"}', capture_output=True, text=True, timeout=15)
        self.assertEqual(0, result.returncode, result.stderr)
        output = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertEqual("SessionStart", output["hookEventName"])
        self.assertIn(str(root / "skills/xy-workflow/SKILL.md"), output["additionalContext"])
        self.assertIn("session-propose", output["additionalContext"])
        self.assertIn("session-authorize", output["additionalContext"])
        self.assertIn("independent QA", output["additionalContext"])
        self.assertNotIn("requirements_approved", output["additionalContext"])
        self.assertLessEqual(len(output["additionalContext"].encode("utf-8")), run_start["additionalContextLimit"] * 4)
        self.assertFalse((Path(env["PLUGIN_DATA"]) / "task-pools").exists())
        self.assertTrue(metadata["hook_trust_required"])

    def test_codex_session_start_exposes_only_current_root_identity(self):
        root = self.installed["codex"]
        command = ["bash", str(root / "lib/python_runtime.sh"), "-I", "-B", "-X", "utf8",
                   str(root / "hooks/session_start.py")]
        with mock.patch.dict(os.environ, CODEX_THREAD_ID="01a22506-2713-7550-bc68-97093b6550ec"):
            env = isolated_environment(self.root / "hook-home")
            self.assertNotIn("CODEX_THREAD_ID", env)
        session_id = "01a22506-2713-7550-bc68-97093b6550ed"
        env["CODEX_THREAD_ID"] = session_id
        transcript = self.root / "session-start-transcript.jsonl"
        transcript.write_text("unrelated history must not be routed to the model", encoding="utf-8")
        project = self.root / "codex-hook-project"
        project.mkdir()
        event = {"hook_event_name": "SessionStart", "source": "startup", "session_id": session_id,
                 "transcript_path": str(transcript), "cwd": str(project),
                 "model": "fixture-model", "permission_mode": "default"}

        def context(payload):
            result = subprocess.run(command, cwd=project, env=env, input=payload,
                                    capture_output=True, text=True, timeout=15)
            self.assertEqual(0, result.returncode, result.stderr)
            output = json.loads(result.stdout)["hookSpecificOutput"]
            self.assertEqual("SessionStart", output["hookEventName"])
            return output["additionalContext"]

        baseline = context("")
        self.assertNotIn("/plugins/xy-harness", baseline)
        identity = f"Current Codex PM session identity: codex:{session_id}\n"
        cwd = json.dumps(str(project.resolve()))
        native_only = None
        start, = json.loads((root / "hooks/hooks.json").read_bytes())["hooks"]["SessionStart"]
        limit = start["hooks"][0]["additionalContextLimit"] * 4
        for source in ("startup", "resume", "clear", "compact"):
            with self.subTest(source=source):
                current = context(json.dumps({**event, "source": source}))
                size = len(current.encode("utf-8"))
                print(f"Codex SessionStart {source}: {size}/{limit} bytes", flush=True)
                self.assertLessEqual(size, limit)
                self.assertIn("JSON on stdin only", current)
                self.assertIn("session-authorize", current)
                self.assertIn("PM decides", current)
                self.assertIn("independent QA", current)
                self.assertIn("session-pm-check report TASK", current)
                self.assertIn("session-propose", current)
                self.assertIn("session-deliver", current)
                self.assertIn("session-review", current)
                self.assertIn("session-close", current)
                native = f"{identity}Native SessionStart source: {source}. Physical working directory: {cwd}.\n\n"
                self.assertEqual(1, current.count(native))
                if native_only is None:
                    native_only = current.replace(native, "", 1)
                self.assertEqual(native_only, current.replace(native, "", 1))
                call, = (line for line in current.splitlines() if line.startswith("/bin/bash -p "))
                record, = (Path(env["PLUGIN_DATA"]) / "sessions").glob("*.json")
                self.assertEqual(["/bin/bash", "-p", str(root / "plugins/xy-harness"),
                                  "read", "--session-data", str(record), "--compact", "session-view"],
                                 shlex.split(call))

        rejected = {
            "legacy": '{"source":"startup"}',
            "malformed": "{",
            "non_object": "[]",
            "other_event": json.dumps({**event, "hook_event_name": "PreToolUse"}),
            "subagent": json.dumps({**event, "hook_event_name": "SubagentStart", "agent_id": session_id}),
            "mixed_envelope": json.dumps({**event, "agent_type": "xy-backend"}),
            "child_transcript": json.dumps({**event, "agent_transcript_path": str(transcript)}),
            "missing_cwd": json.dumps({key: value for key, value in event.items() if key != "cwd"}),
            "different_cwd": json.dumps({**event, "cwd": str(root)}),
            "relative_cwd": json.dumps({**event, "cwd": "."}),
            "fork": json.dumps({**event, "source": "fork"}),
            "invalid_id": json.dumps({**event, "session_id": "not-a-session"}),
            "nil_id": json.dumps({**event, "session_id": "00000000-0000-0000-0000-000000000000"}),
            "duplicate_id": json.dumps(event)[:-1] + f',"session_id":"{session_id}"}}',
            "oversized": json.dumps({**event, "model": "x" * 20_000}),
        }
        for name, payload in rejected.items():
            with self.subTest(rejected=name):
                self.assertEqual(baseline, context(payload))

    def test_antigravity_preserves_authority_with_its_recorded_adapter_and_native_body_budget(self):
        # 原生 CLI 已证明旧通用适配会让主技能超过 24KB；核对每个实际发现技能
        # 的完整源正文、真实适配来源和字节预算，不能靠删掉流程末尾通过校验。
        root = self.installed["antigravity"]
        adapter_path = "plugins/antigravity/plugin-context.md"
        adapter = (PACK / "platforms/antigravity/plugin-context.md").read_bytes()
        self.assertIn("continuous coverage of the required range".encode("utf-8"), adapter)
        self.assertIn("resume at the missing lines".encode("utf-8"), adapter)
        self.assertIn("skip already covered content".encode("utf-8"), adapter)
        metadata = json.loads((root / "sources.json").read_bytes())
        self.assertEqual(adapter, (root / adapter_path).read_bytes())
        self.assertEqual(hashlib.sha256(adapter).hexdigest(), metadata["source_files"][adapter_path])
        for skill in builder.CORE_SKILLS:
            relative = f"skills/{skill}/SKILL.md"
            original = (PACK / "platforms/shared" / relative).read_bytes()
            header, original_body = builder.split_frontmatter(original)
            generated = (root / relative).read_bytes()
            # 从发现目录实际解引用，避免把项目 cwd、其它宿主或同名插件当作适配来源。
            generated_header, generated_body = builder.split_frontmatter(generated)
            self.assertEqual(header, generated_header)
            self.assertTrue(generated_body.endswith(original_body))
            locator = generated_body.removesuffix(original_body)
            self.assertNotIn(adapter, locator)
            targets = re.findall(rb"\]\(([^)]+)\)", locator)
            self.assertEqual(1, len(targets))
            self.assertEqual(root / adapter_path,
                             ((root / relative).parent / targets[0].decode()).resolve())
            self.assertEqual(adapter_path, metadata["projections"][relative]["adapter"])
            self.assertLessEqual(len(builder.split_frontmatter(generated)[1].strip()), 24_000)

    def test_antigravity_rejects_native_truncation_before_creating_an_archive(self):
        # 模拟实际进入发现目录的正文增长；UTF-8 中文按字节计数，不能把字符数误当预算。
        # 使用真实构建路径验证会在创建输出目录前失败，避免产生可安装的残缺候选。
        read_source = builder.read_source
        def oversized_skill(source, relative):
            original = read_source(source, relative)
            if relative == "platforms/shared/skills/xy-workflow/SKILL.md":
                return original + ("中" * 8_000).encode("utf-8")
            return original
        output = self.root / "oversized-antigravity-output"
        with mock.patch.object(builder, "read_source", side_effect=oversized_skill):
            with self.assertRaisesRegex(ValueError, "Antigravity skill body exceeds 24000 bytes"):
                builder.build(PACK, output, "antigravity")
        self.assertFalse(output.exists())

    def test_builder_rejects_an_undocumented_codex_agents_field(self):
        root = self.installed["codex"]
        manifest = json.loads((root / builder.MANIFESTS["codex"]).read_bytes())
        manifest["agents"] = "./agents/"
        with self.assertRaisesRegex(ValueError, "undocumented"):
            builder.validate_manifest("codex", manifest, "3.0.0-alpha.1")

    def test_package_has_no_external_links_installers_or_paused_delivery_assets(self):
        # 根层仅保留公开文档校验 helper 和两个启动依赖。
        public_root = {
            "__init__.py", "python_runtime.sh",
            "validate_project_docs.py",
        }
        self.assertEqual(public_root, {path.name for path in (PACK / "lib").iterdir()
                                       if path.is_file() and path.suffix in {".py", ".sh"}})
        for host, archive in self.archives.items():
            with self.subTest(host=host), zipfile.ZipFile(archive) as files:
                self.assertEqual(public_root, {Path(path).name for path in files.namelist()
                                               if Path(path).parent == Path("lib") and not path.endswith("/")})
                for entry in files.infolist():
                    name = entry.filename
                    self.assertFalse(stat.S_ISLNK(entry.external_attr >> 16), name)
                    self.assertNotIn("..", Path(name).parts)
                    self.assertFalse(name.startswith("/"), name)
                    self.assertNotIn("windows", name.casefold())
                    # 原版Playwright完整闭包允许其精确vendor/node_modules根，不能放行任意依赖目录。
                    playwright_runtime = name.startswith("third_party/selected-skills/playwright-cli/runtime/node_modules/")
                    if not playwright_runtime:
                        self.assertNotIn("node_modules", name)
                        self.assertNotIn("npm", name.casefold())
                    self.assertNotIn("npx", name.casefold())
                    self.assertNotIn(name, {"package.json", "package-lock.json", "manager/cli.py", "manager/tui.py"})
                    self.assertFalse(name.startswith(("lib/install/", "packaging/", ".github/")), name)
                    self.assertFalse(Path(name).name.startswith("setup_"), name)
                self.assertIn("lib/documents/safe_documents.py", files.namelist())
                self.assertIn("lib/documents/validate_prototype_workspace.py", files.namelist())
                # 业务项目可以没有工作流源码。每个宿主的离线包都要带上按需使用的架构模板，
                # 以及两条 Markdown 命令实际导入的共用模块，避免本仓测试通过但安装后缺文件。
                for relative in ("templates/docs/ARCHITECTURE.md", "lib/documents/markdown_headings.py",
                                 "lib/documents/markdown_links.py"):
                    self.assertEqual((PACK / relative).read_bytes(), files.read(relative))
                # C+ 会话调度、交付与原型模块在三个包中保持一致，AGY 取证代码只随其宿主交付。
                for relative in ("lib/harness/dispatch/session_flow.py", "lib/harness/dispatch/session_roles.py",
                                 "lib/harness/dispatch/session_native.py", "lib/harness/dispatch/session_workspace.py",
                                 "lib/harness/dispatch/native_tools.py", "lib/hosts/native_processes.py",
                                 "lib/harness/dispatch/session_skills.py",
                                 "lib/harness/dispatch/session_auto_evidence.py",
                                 "lib/harness/dispatch/write_guard.py", "lib/harness/qa/session_delivery.py",
                                 "lib/harness/qa/projection.py",
                                 "lib/prototype/review_assembly.py"):
                    self.assertEqual((PACK / relative).read_bytes(), files.read(relative))
                agy_dispatch = "lib/hosts/antigravity_dispatch.py"
                if host == "antigravity":
                    self.assertEqual((PACK / agy_dispatch).read_bytes(), files.read(agy_dispatch))
                else:
                    self.assertNotIn(agy_dispatch, files.namelist())
                # 文档和明确模板闭包进入三端包，不能依靠开发仓补齐反馈依赖。
                self.assertNotIn("lib/documents/prototype_feedback.py", files.namelist())
                self.assertNotIn("lib/documents/prototype_feedback_cli.py", files.namelist())
                for relative in ("lib/prototype/__init__.py", "lib/prototype/feedback.py",
                                 "lib/prototype/feedback_cli.py",
                                 "lib/documents/prototype_handoff.py",
                                 "lib/documents/prototype_review.py",
                                 "templates/prototype/feedback.js", "templates/prototype/feedback.css",
                                 "platforms/shared/skills/xy-ui-design/references/prototype-feedback.md"):
                    self.assertIn(relative, files.namelist())
                # 插件只分发真实宿主入口，已下线的项目注入模板不能夹带在 platforms 载荷中。
                self.assertFalse(any(Path(name).match("platforms/*/AGENTS.*.tpl") for name in files.namelist()))
                self.assertNotIn("lib/documents/requirement_html.py", files.namelist())
                self.assertFalse(any(name.startswith("lib/vendor/answer-me-with-html/") for name in files.namelist()))
                self.assertFalse(any(name.startswith(("plugin_runtime/", "native_config/", "manager/")) for name in files.namelist()))
                expected_tools = {"index.html", "workspace.css", "workspace.js", "feedback.css", "feedback.js",
                                  "page-shell.js", "review-state.js", "review-camera.js", "THIRD_PARTY_NOTICES.txt"}
                self.assertEqual(expected_tools, set(builder.PROTOTYPE_V4_TOOL_ASSETS))
                expected_live = {"delivery.html", "review.html", "live-workspace.js", "live-connection.js",
                                 "canvas-host.js", "file-entry.js", "file-delivery.js", "file-page.js",
                                 "canvas-presentation.js", "live.css", "workspace.css", "review-state.js",
                                 "review-camera.js", "feedback.js", "feedback.css", "page-shell.js",
                                 "THIRD_PARTY_NOTICES.txt", "tool-theme.css", "solid-glass-LICENSE.txt"}
                self.assertEqual(expected_live, set(builder.PROTOTYPE_LIVE_TOOL_ASSETS))
                self.assertEqual(expected_tools | expected_live, set(builder.PROTOTYPE_TOOL_ASSETS))
                self.assertEqual(21, len(builder.PROTOTYPE_TOOL_ASSETS))
                self.assertEqual({"templates/" + name for name in builder.TEMPLATE_FILES},
                                 {name for name in files.namelist() if name.startswith("templates/")})
                # 三端工具、来源定位核心与上游许可按字节同源；许可不是仅有一个空文件名。
                for name in expected_tools | expected_live:
                    relative = "templates/prototype/" + name
                    self.assertEqual((PACK / relative).read_bytes(), files.read(relative))
                self.assertIn("lib/documents/prototype_targets.py", files.namelist())
                self.assertIn(b"MIT License", files.read("templates/prototype/THIRD_PARTY_NOTICES.txt"))
                self.assertIn(b"Copyright (c) 2026 DeepLethe", files.read("templates/prototype/solid-glass-LICENSE.txt"))
                self.assertIn(b"Permission is hereby granted", files.read("templates/prototype/solid-glass-LICENSE.txt"))
                for script in ("scripts/plugin_service.py", "scripts/agent_config.py", "scripts/agent_config.sh"):
                    self.assertNotIn(script, files.namelist())
                target = "mcp_config.json" if host == "antigravity" else ".mcp.json"
                relative = f"platforms/{host}/model-settings.mcp.json"
                self.assertEqual({target}, {"mcp.json", ".mcp.json", "mcp_config.json"}.intersection(files.namelist()))
                self.assertEqual((PACK / relative).read_bytes(), files.read(target))
                self.assertEqual({"source": relative, "transform": "identity"},
                                 json.loads(files.read("sources.json"))["projections"][target])

    def repository_source(self, relative, metadata):
        # 宿主旧包键只用于安装后读取原文。核对仓库字节或重建夹具时，沿原样投影回到物理源码。
        if relative in builder.PACKAGED_HOST_ORIGINALS:
            projection = metadata["projections"][relative]
            self.assertEqual("identity", projection["transform"], relative)
            return projection["source"]
        return relative

    def copy_core_sources(self, source):
        source.mkdir()
        originals = set()
        for root in self.installed.values():
            metadata = json.loads((root / "sources.json").read_bytes())
            originals.update(self.repository_source(relative, metadata) for relative in metadata["source_files"])
            originals.update(metadata["validation_sources"])
        for relative in originals:
            target = source / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            original = PACK / relative
            target.write_bytes(original.read_bytes())
            target.chmod(stat.S_IMODE(original.stat().st_mode))

    def test_version_bump_rejects_stale_docs_and_syncs_all_hosts(self):
        source = self.root / "version-docs-source"
        self.copy_core_sources(source)
        authority = source / "product/PLUGIN_VERSION"
        previous = authority.read_text(encoding="ascii").strip()
        version = "97.2.1-alpha.4" if previous != "97.2.1-alpha.4" else "97.2.2-alpha.1"
        authority.write_text(version + "\n", encoding="ascii")
        fields = {"README.md": ("本源码为 **xy-workflow ",),
                  "plugins/INSTALL.md": ("本页对应 `xy-workflow ",),
                  "plugins/PLUGIN.md": ("# xy-workflow ", "本包为 `xy-workflow ")}
        original = {}
        expected = {}
        for relative, prefixes in fields.items():
            path = source / relative
            history = f"\n## 历史示例\n{prefixes[0]}{previous}\nNative Agent Config {previous}\n".encode()
            original[relative] = path.read_bytes() + history
            path.write_bytes(original[relative])
            expected[relative] = original[relative]
            for prefix in prefixes:
                expected[relative] = expected[relative].replace((prefix + previous).encode(), (prefix + version).encode(), 1)

        cli = [sys.executable, "-B", str(PACK / "packaging/build_plugin.py"), "--source", str(source)]
        output = self.root / "version-docs-packages"
        for host in builder.HOSTS:
            with self.subTest(host=host):
                failed = subprocess.run([*cli, "--host", host, "--output-dir", str(output)], capture_output=True, text=True)
                self.assertNotEqual(0, failed.returncode)
                for relative in fields:
                    self.assertIn(relative + ":", failed.stderr)
                self.assertIn(f"实际 {previous}，期望 {version}", failed.stderr)
                self.assertFalse(output.exists())
                self.assertEqual(original, {name: (source / name).read_bytes() for name in fields})

        subprocess.run([*cli, "--sync-version-docs"], check=True, capture_output=True)
        self.assertEqual(expected, {name: (source / name).read_bytes() for name in fields})
        # 同步文档不会重绑组件。旧描述须单独拒绝，再在夹具内提供同版本的未发布描述。
        with self.assertRaisesRegex(ValueError, "组件描述"):
            builder.validate_maintenance_descriptor(source, version)
        component = source / "plugins/maintenance/component.json"
        data = json.loads(component.read_bytes())
        data.update(version=version, channel="alpha", release_status="unpublished",
                    artifact={"name": f"native-agent-config-{version}.zip", "sha256": "", "url": ""})
        component.write_bytes(builder.json_bytes(data))
        subprocess.run([*cli, "--host", "all", "--output-dir", str(output)], check=True, capture_output=True)
        for host in builder.HOSTS:
            with self.subTest(host=host), zipfile.ZipFile(output / f"xy-workflow-{host}-{version}.zip") as archive:
                metadata = json.loads(archive.read("sources.json"))
                self.assertNotIn("README.md", metadata["source_files"])
                self.assertEqual(hashlib.sha256(expected["README.md"]).hexdigest(),
                                 metadata["validation_sources"]["README.md"])
                self.assertEqual(version, json.loads(archive.read(builder.MANIFESTS[host]))["version"])
                self.assertEqual(expected["plugins/INSTALL.md"], archive.read("INSTALL.md"))
                for guide in ("README.md", "PLUGIN.md"):
                    self.assertEqual(expected["plugins/PLUGIN.md"], archive.read(guide))

    def test_default_core_builds_with_configuration_service_sources_physically_absent(self):
        # 只用已声明来源构成独立源码夹具；不复制服务、网页、manager或服务启动脚本。
        source = self.root / "core-only-source"
        self.copy_core_sources(source)
        self.assertFalse((source / "plugin_runtime").exists())
        self.assertEqual([source / builder.PREFERENCE_SOURCE],
                         list((source / "native_config").rglob("*")))
        self.assertFalse((source / "manager").exists())
        self.assertFalse((source / "scripts/plugin_service.py").exists())
        # 在已声明模板根放入未登记脚本，证明真实构建不会因目录中新增文件而
        # 扩大工具闭包；不复制或扫描业务计划与任何用户未跟踪资料。
        (source / "templates/prototype/unlisted-tool.js").write_bytes(b"unlisted template must stay outside the package\n")
        # 在隔离夹具中模拟旧 checkout 残留。即使工作树中存在旧版本源，也不能进任何插件。
        (source / "product/VERSION").write_text("2.1.3\n")
        for host in builder.HOSTS:
            with self.subTest(host=host):
                archive = builder.build(source, self.root / "core-only-build", host)
                with zipfile.ZipFile(archive) as files:
                    metadata = json.loads(files.read("sources.json"))
                    self.assertEqual("workflow-core", metadata["product"])
                    self.assertNotIn("model_service_included", metadata)
                    self.assertIn("lib/harness/dispatch/harness_cli.py", files.namelist())
                    self.assertIn(builder.PREFERENCE_PROJECTION, files.namelist())
                    self.assertNotIn("product/VERSION", files.namelist())
                    self.assertNotIn("product/VERSION", metadata["source_files"])
                    self.assertNotIn("templates/prototype/unlisted-tool.js", files.namelist())
                    self.assertFalse(any(name.startswith("native_config/") for name in files.namelist()))

    def test_local_sources_have_complete_payloads_and_real_relative_marketplace_targets(self):
        output = self.root / "local-source-output"
        for host, archive in self.archives.items():
            with self.subTest(host=host):
                emitted = builder.local_source(archive, output, host)
                if host == "antigravity":
                    plugin = emitted
                else:
                    index = emitted / (".agents/plugins/marketplace.json" if host == "codex" else ".claude-plugin/marketplace.json")
                    manifest = json.loads(index.read_bytes())
                    source = manifest["plugins"][0]["source"]
                    relative = source["path"] if isinstance(source, dict) else source
                    self.assertTrue(relative.startswith("./"))
                    plugin = (emitted / relative).resolve()
                    self.assertTrue(plugin.is_relative_to(emitted))
                with zipfile.ZipFile(archive) as package:
                    for relative in package.namelist():
                        self.assertEqual(package.read(relative), (plugin / relative).read_bytes(), relative)
                self.assertTrue((plugin / builder.MANIFESTS[host]).is_file())
                source_zip = archive.with_name(archive.stem + "-local-source.zip")
                self.assertTrue(source_zip.is_file())
                with zipfile.ZipFile(archive) as package, zipfile.ZipFile(source_zip) as distribution:
                    prefix = plugin.relative_to(output / "local" / host)
                    expected = prefix / builder.MANIFESTS[host]
                    self.assertIn(expected.as_posix(), distribution.namelist())
                    # 分发源是第二次 ZIP 封装。逐项核对其载荷、模式和实际解包后的权限。
                    for entry in package.infolist():
                        name = entry.filename
                        item = distribution.getinfo((prefix / name).as_posix())
                        self.assertEqual(entry.external_attr >> 16, item.external_attr >> 16, name)
                        self.assertEqual(package.read(entry), distribution.read(item), name)
                        self.assertEqual(stat.S_IMODE(entry.external_attr >> 16),
                                         stat.S_IMODE((plugin / name).stat().st_mode), name)
                    # 两份移动端参考源自 ehmo；主包与本地安装源均须带齐原作者 MIT 全文。
                    license_path = "skills/xy-impeccable/platform-design-skills-LICENSE.txt"
                    original_sha = "1126322e2cc8d165adc4c792eeb195717de2bcc7b39be1ce77959d78e87ef685"
                    self.assertEqual(original_sha, hashlib.sha256(package.read(license_path)).hexdigest())
                    self.assertEqual(package.read(license_path), distribution.read((prefix / license_path).as_posix()))
                    # 主包、解包目录与继续发布所需的本地源 ZIP 都必须带齐两对执行位。
                    for arch in ("arm64", "x86_64"):
                        for binary in ("agent-desktop", "agent-desktop-macos-helper"):
                            relative = f"{builder.SELECTED_VENDOR}/agent-desktop/runtime/macos/{arch}/{binary}"
                            self.assertEqual(0o100755, package.getinfo(relative).external_attr >> 16)
                            self.assertEqual(0o100755, distribution.getinfo((prefix / relative).as_posix()).external_attr >> 16)
                            self.assertEqual(0o755, stat.S_IMODE((plugin / relative).stat().st_mode))
                with self.assertRaises(FileExistsError):
                    builder.local_source(archive, output, host)

    @unittest.skipUnless(shutil.which("claude"), "Claude CLI unavailable; local marketplace validation pending")
    def test_claude_native_validator_accepts_the_complete_local_marketplace(self):
        market = builder.local_source(self.archives["claude"], self.root / "claude-marketplace-output", "claude")
        result = subprocess.run([shutil.which("claude"), "plugin", "validate", str(market)],
                                cwd=self.root, env=isolated_environment(self.root / "marketplace-check"),
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_source_manifest_matches_actual_unmodified_authority(self):
        for host, root in self.installed.items():
            with self.subTest(host=host):
                sources = json.loads((root / "workflow-sources.json").read_bytes())
                self.assertEqual({"schema_version", "files"}, set(sources))
                self.assertEqual(1, sources["schema_version"])
                metadata = json.loads((root / "sources.json").read_bytes())
                # 验收按需导入快照。仅遍历清单无法发现漏装，隔离导入还要排除开发仓兜底。
                snapshot = "lib/harness/qa/session_delivery.py"
                self.assertEqual(metadata["source_files"][snapshot], sources["files"][snapshot])
                probe = ("import sys; sys.path.insert(0, sys.argv[1]); "
                         "from lib.harness.qa import session_delivery; "
                         "print(session_delivery.__file__)")
                imported = subprocess.run(
                    ["bash", str(root / "lib/python_runtime.sh"), "-I", "-B", "-X", "utf8", "-c", probe, str(root)],
                    cwd=self.root, env=isolated_environment(self.root), capture_output=True, text=True, timeout=60)
                self.assertEqual(0, imported.returncode, imported.stderr)
                self.assertEqual(root / snapshot, Path(imported.stdout.strip()))
                for relative, expected in sources["files"].items():
                    physical = self.repository_source(relative, metadata)
                    packaged = (root / relative).read_bytes()
                    self.assertEqual((PACK / physical).read_bytes(), packaged, relative)
                    self.assertEqual(expected, hashlib.sha256(packaged).hexdigest(), relative)
                self.assertFalse(metadata["runtime_verified"])
                self.assertEqual("workflow-core", metadata["product"])
                self.assertNotIn("model_service_included", metadata)
                self.assertEqual({builder.PREFERENCE_SOURCE},
                                 {name for name in metadata["source_files"] if name.startswith("native_config/")})
                self.assertFalse(any(name.startswith(("plugin_runtime/", "manager/"))
                                     for name in metadata["source_files"]))
                self.assertTrue(metadata["pending_acceptance"])

    def test_packaged_session_flow_imports_in_isolation(self):
        project = self.root / "session-project"
        project.mkdir(exist_ok=True)
        for host, root in self.installed.items():
            with self.subTest(host=host):
                python = ["bash", str(root / "lib/python_runtime.sh"), "-I", "-B", "-X", "utf8"]
                env = isolated_environment(self.root)
                # 在已解包的独立环境核对当前导入，并确认退役的转发模块不可发现。
                probe = """
import importlib.util
import sys
sys.path.insert(0, sys.argv[1])
from lib.harness.dispatch.session_flow import permissions
from lib.harness.task_graph.model import TaskGraphError, exclusive_locks
for name in ("lib.dispatch_admission", "lib.task_graph", "lib.documents.prototype_feedback"):
    assert importlib.util.find_spec(name) is None
"""
                imported = subprocess.run([*python, "-c", probe, str(root)], cwd=project, env=env,
                                          capture_output=True, text=True, timeout=60)
                self.assertEqual(0, imported.returncode, imported.stderr)

    def test_dispatch_reader_is_identical_to_its_only_standard_library_source(self):
        expected = (PACK / builder.PREFERENCE_SOURCE).read_bytes()
        for host, root in self.installed.items():
            with self.subTest(host=host):
                actual = (root / builder.PREFERENCE_PROJECTION).read_bytes()
                self.assertEqual(expected, actual)
                metadata = json.loads((root / "sources.json").read_bytes())
                projection = metadata["projections"][builder.PREFERENCE_PROJECTION]
                digest = hashlib.sha256(expected).hexdigest()
                self.assertEqual({"source": builder.PREFERENCE_SOURCE, "transform": "identity",
                                  "source_sha256": digest, "projection_sha256": digest}, projection)
                self.assertEqual(digest, metadata["source_files"][builder.PREFERENCE_SOURCE])
        for body in (b"from .service import ConfigService", b"import native_config.server", b"import lib.role_models",
                     b"from product.command_identity import load_identity"):
            with self.subTest(forbidden_import=body):
                with self.assertRaisesRegex(ValueError, "standard library|relative imports"):
                    builder.validate_preference_reader(body)

    def test_detached_dispatch_preferences_use_same_source_without_http_or_configuration_writes(self):
        # 三宿主均离开源码执行真正投影与 wrapper；fixture 只写显式隔离 home，
        # 缺失、继承与损坏负控共享同一个根。有效结果与源包入口逐字段一致。
        base = self.root / "dispatch-preferences"
        home, project = base / "home", base / "project"
        project.mkdir(parents=True)
        suffixes = {"codex": ".codex", "claude": ".claude", "antigravity": ".gemini/config"}
        for host, root in self.installed.items():
            with self.subTest(host=host):
                arguments = ["dispatch-preferences", "--host", host, "--agent", "*",
                             "--project", str(project), "--home", str(home)]
                command = [sys.executable, "-I", "-B", str(root / "plugins/source_pack.py"), *arguments]
                env = isolated_environment(base)
                def query(argv):
                    return subprocess.run(argv, cwd=base, env=env, capture_output=True, text=True, timeout=10)
                missing = query(command)
                self.assertEqual(0, missing.returncode, missing.stderr)
                self.assertEqual({"schema_version", "host", "agent", "status", "configured", "preferences",
                                  "sources", "runtime_verified"}, set(json.loads(missing.stdout)))
                self.assertFalse(json.loads(missing.stdout)["configured"])
                path = home / suffixes[host] / "native-agent-config/dispatch-preferences.json"
                self.assertFalse(path.parent.exists())
                path.parent.mkdir(parents=True)
                document = {"schema_version": 1, "host": host, "defaults": {"model": "inherit"},
                            "agents": {"agent-workflow:xy-qa": {"model": "ignored-agent-model"}} if host == "codex" else {},
                            "projects": {str(project): {"defaults": {"model": "inherit"}, "agents": {}}}}
                path.write_text(json.dumps(document))
                before = path.read_bytes()
                result = query(command)
                source = query([sys.executable, "-I", "-B", str(PACK / "plugins/source_pack.py"), *arguments])
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual(0, source.returncode, source.stderr)
                self.assertEqual(json.loads(source.stdout), json.loads(result.stdout))
                value = json.loads(result.stdout)
                self.assertEqual({"model": "inherit"}, value["preferences"])
                self.assertEqual("project_default", value["sources"]["model"])
                self.assertFalse(value["runtime_verified"])
                self.assertEqual(before, path.read_bytes())
                path.write_text('{"secret_fixture":"must-never-echo"}')
                rejected = query(command)
                self.assertNotEqual(0, rejected.returncode)
                self.assertEqual("invalid_preferences", json.loads(rejected.stdout)["error"]["code"])
                self.assertNotIn("must-never-echo", rejected.stdout + rejected.stderr)
                path.unlink()
        self.assertFalse(any(path.name in {"launch.json", "token", "service.json"} for path in base.rglob("*")))

    def test_dispatch_reader_keeps_central_context_and_project_boundaries(self):
        root = self.installed["codex"]
        base = self.root / "dispatch-boundaries"
        project = base / "project"
        project.mkdir(parents=True)
        command = [sys.executable, "-I", "-B", str(root / "plugins/source_pack.py"), "dispatch-preferences",
                   "--host", "codex", "--agent", "*", "--home", str(base / "home")]
        env = isolated_environment(base)
        linked = base / "linked-parent"
        linked.symlink_to(base, target_is_directory=True)
        for target, changed in ((root, {}), (project, {"AGENT_WORKFLOW_CORE_ROOT": str(root)}),
                                (project, {"AGENT_WORKFLOW_PLUGIN_ROOT": str(base)}),
                                (linked / "project", {})):
            with self.subTest(target=target, environment=changed):
                result = subprocess.run([*command, "--project", str(target)], cwd=base,
                    env={**env, **changed}, capture_output=True, text=True, timeout=10)
                self.assertEqual(2, result.returncode, result.stdout + result.stderr)
        marker = project / ".agent-workflow/runtime.json"
        marker.parent.mkdir()
        marker.write_text("{}")
        result = subprocess.run([*command, "--project", str(project)], cwd=base, env=env,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(2, result.returncode, result.stdout + result.stderr)

    def test_retired_integration_option_rejects_before_creating_output(self):
        # 旧调用不能静默构建另一个产品；参数预校验失败也不能留下半套安装载荷。
        output = self.root / "retired-integration-output"
        result = subprocess.run([sys.executable, "-B", str(PACK / "packaging/build_plugin.py"),
                                 "--with-model-service", "--output-dir", str(output)],
                                cwd=self.root, env=isolated_environment(self.root / "retired-option"),
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(2, result.returncode)
        self.assertIn("unrecognized arguments", result.stderr)
        self.assertFalse(output.exists())

    def test_detached_resource_entry_uses_packaged_authority_without_project_bridge(self):
        project = self.root / "resource-project"
        project.mkdir(exist_ok=True)
        mobile = "platforms/shared/skills/xy-mobile-ui"
        resources = (
            "product/WORKFLOW.md",
            "platforms/shared/skills/xy-workflow/references/skill-selection.md",
            f"{mobile}/SKILL.md", f"{mobile}/references/mobile-rules.md",
            f"{mobile}/references/apple.md", f"{mobile}/references/android.md",
            f"{mobile}/references/wechat-miniprogram.md",
            f"{mobile}/references/sources.md",
        )
        for host, root in self.installed.items():
            for relative in resources:
                with self.subTest(host=host, resource=relative):
                    result = subprocess.run([sys.executable, "-B", str(root / "plugins/source_pack.py"),
                                             "resource", relative],
                                            cwd=project, env=isolated_environment(self.root / "home"),
                                            capture_output=True, text=True, timeout=15)
                    self.assertEqual(0, result.returncode, result.stderr)
                    resource = json.loads(result.stdout)
                    self.assertEqual(str(root / relative), resource["path"])
                    original = (PACK / relative).read_bytes()
                    self.assertEqual(hashlib.sha256(original).hexdigest(), resource["sha256"])
                    self.assertFalse(resource["runtime_verified"])
                    if "/references/" in relative:
                        # 发现入口与规范资源共用同根引用；源路径可解析之外，发现路径也要保留原文。
                        self.assertEqual(original, (root / relative.removeprefix("platforms/shared/")).read_bytes())
                    self.assertEqual([], list(project.iterdir()))

            retired = subprocess.run([sys.executable, "-B", str(root / "plugins/source_pack.py"),
                                      "resource", ".agent-workflow/product/WORKFLOW.md"],
                                     cwd=project, env=isolated_environment(self.root / "home"),
                                     capture_output=True, text=True, timeout=15)
            self.assertEqual(2, retired.returncode, retired.stdout + retired.stderr)
            self.assertIn("not an original packaged source", retired.stderr)

    def test_detached_selected_skill_failures_reject_before_any_script(self):
        from lib.skills.selected_skills import VENDOR, skill_path
        root = self.installed["codex"]
        command = [sys.executable, "-B", str(root / "plugins/source_pack.py"), "selected-skills", "check"]
        target = root / skill_path("impeccable")
        original = target.read_bytes()
        extra = root / VENDOR / "unexpected-file"
        environment = isolated_environment(self.root / "selected-rejection")
        def rejected():
            result = subprocess.run(command, cwd=self.root, env=environment, capture_output=True, text=True, timeout=20)
            self.assertEqual(2, result.returncode, result.stdout + result.stderr)
        try:
            target.unlink()
            rejected()
            target.write_bytes(original + b"tampered")
            rejected()
            target.unlink()
            target.symlink_to(root / skill_path("playwright-cli"))
            rejected()
            target.unlink()
            target.write_bytes(original)
            extra.write_bytes(b"not in upstream inventory")
            rejected()
            extra.unlink()
            result = subprocess.run([sys.executable, "-B", str(root / "plugins/source_pack.py"), "resource", "../outside"], cwd=self.root, env=environment, capture_output=True, text=True, timeout=20)
            self.assertEqual(2, result.returncode, result.stdout + result.stderr)
        finally:
            target.unlink(missing_ok=True)
            target.write_bytes(original)
            extra.unlink(missing_ok=True)

    def test_detached_desktop_runtime_rejects_lost_executable_modes(self):
        from lib.skills.selected_skills import DESKTOP_BINARIES, DESKTOP_MACOS_TARGETS, VENDOR
        root = self.installed["codex"]
        command = [sys.executable, "-B", str(root / "plugins/source_pack.py")]
        environment = isolated_environment(self.root / "desktop-mode-rejection")
        for arch in DESKTOP_MACOS_TARGETS:
            for binary in DESKTOP_BINARIES:
                relative = f"{VENDOR}/agent-desktop/runtime/macos/{arch}/{binary}"
                target = root / relative
                with self.subTest(arch=arch, binary=binary):
                    self.assertEqual(0o755, stat.S_IMODE(target.stat().st_mode))
                    try:
                        # 保留原字节与锁，仅撤掉文件执行位，证明摘要相同仍会被两个入口拒绝。
                        target.chmod(0o644)
                        for arguments in (("selected-skills", "check"), ("resource", relative)):
                            result = subprocess.run([*command, *arguments], cwd=self.root, env=environment,
                                                    capture_output=True, text=True, timeout=20)
                            self.assertEqual(2, result.returncode, result.stdout + result.stderr)
                            self.assertIn("selected skill mode mismatch: " + relative, result.stderr)
                    finally:
                        target.chmod(0o755)

    def test_detached_selected_read_requires_its_locked_source_without_probing_other_files(self):
        from lib.skills.selected_skills import LOCK, skill_path
        root = self.installed["codex"]
        command = [sys.executable, "-B", str(root / "plugins/source_pack.py"), "selected-skills"]
        environment = isolated_environment(self.root / "selected-scoped-read")

        def invoke(*args):
            return subprocess.run([*command, *args], cwd=self.root, env=environment,
                                  capture_output=True, text=True, timeout=20)

        # 两条真实入口面对同一损坏安装时有不同范围。读 Impeccable 仍可用，显式 check 拒绝缺项。
        unrelated = root / skill_path("playwright-cli")
        original = unrelated.read_bytes()
        try:
            unrelated.unlink()
            page = invoke("read", "xy-impeccable")
            self.assertEqual(0, page.returncode, page.stdout + page.stderr)
            self.assertEqual(skill_path("impeccable"), json.loads(page.stdout)["path"])
            self.assertEqual(2, invoke("check").returncode)
        finally:
            unrelated.write_bytes(original)

        relative = skill_path("impeccable")
        target, lock, manifest = root / relative, root / LOCK, root / "sources.json"
        document, raw_lock, provenance = target.read_bytes(), lock.read_bytes(), manifest.read_bytes()
        try:
            target.unlink()
            self.assertEqual(2, invoke("read", "xy-impeccable").returncode)
            target.write_bytes(b"x" + document[1:])
            result = invoke("read", "xy-impeccable")
            self.assertEqual(2, result.returncode)
            self.assertIn("selected skill digest mismatch", result.stderr)
            target.write_bytes(document)
            # 即使 JSON 语义不变，替换锁原字节也会破坏其与当前发行清单的绑定。
            lock.write_bytes(raw_lock + b"\n")
            result = invoke("read", "xy-impeccable")
            self.assertEqual(2, result.returncode)
            self.assertIn(LOCK, result.stderr)
            lock.write_bytes(raw_lock)
            altered = json.loads(provenance)
            del altered["payload_sha256"][relative]
            manifest.write_text(json.dumps(altered), encoding="utf-8")
            result = invoke("read", "xy-impeccable")
            self.assertEqual(2, result.returncode)
            self.assertIn(relative, result.stderr)
        finally:
            target.write_bytes(document)
            lock.write_bytes(raw_lock)
            manifest.write_bytes(provenance)

        arguments = ("read", "xy-impeccable", "--reference")
        for invalid in ("../LICENSE", "reference/../SKILL.md", "reference/missing.md", "scripts/impeccable"):
            self.assertEqual(2, invoke(*arguments, invalid).returncode)
        reference = "reference/layout.md"
        target = (root / relative).parent / reference
        document = target.read_bytes()
        try:
            target.unlink()
            self.assertEqual(2, invoke(*arguments, reference).returncode)
            target.write_bytes(b"x" + document[1:])
            result = invoke(*arguments, reference)
            self.assertEqual(2, result.returncode)
            self.assertIn("selected skill digest mismatch", result.stderr)
        finally:
            target.write_bytes(document)

        for name, change in (
                ("lib/skills/role_skills.py", b'\nSELECTED_SKILL_ALIASES["xy-impeccable"] = "unused"\n'),
                ("product/command_identity.py", b'\nraise RuntimeError("tampered identity module ran")\n'),
                ("product/command_identity.json", b"\n")):
            with self.subTest(source=name):
                source = root / name
                original = source.read_bytes()
                try:
                    # 被篡改的是实际 Python 别名/身份来源，目标和锁仍保持合法，不能误读另一篇原文。
                    source.write_bytes(original + change)
                    result = invoke("read", "xy-impeccable")
                    self.assertEqual(2, result.returncode, result.stdout + result.stderr)
                    self.assertIn("selected skill package source digest mismatch: " + name, result.stderr)
                    self.assertEqual("", result.stdout)
                finally:
                    source.write_bytes(original)

    def test_detached_topic_query_uses_the_locked_engine_and_selected_data(self):
        project = self.root / "design-query-project"
        project.mkdir()
        expected = (("chart", "trend over time", "Best Chart Type", "Line Chart"),
                    ("ux", "error summary form validation", "Issue", "Focusable Error Summary"),
                    ("typography", "accessible readable dashboard", "Font Pairing Name", "Dashboard Data"),
                    ("style", "Minimalism & Swiss Style", "Style ID", "minimalism-and-swiss-style"),
                    ("color", "SaaS dashboard", "Product Type", "Micro SaaS"))
        for host, root in self.installed.items():
            entry = ["bash", str(root / "lib/python_runtime.sh"), "-B", "-X", "utf8",
                     str(root / "plugins/source_pack.py"), "selected-skills", "query"]
            env = isolated_environment(self.root / (host + "-query-home"))
            def invoke(*args):
                return subprocess.run([*entry, *args], cwd=project, env=env, capture_output=True, text=True, timeout=20)

            for domain, keywords, field, value in expected:
                with self.subTest(host=host, topic=domain):
                    result = invoke(domain, keywords, "--max-results", "1")
                    self.assertEqual(0, result.returncode, result.stderr)
                    answer = json.loads(result.stdout)
                    self.assertEqual((domain, 1, value), (answer["domain"], answer["count"], answer["results"][0][field]))
                    self.assertEqual(hashlib.sha256((root / answer["source"]["path"]).read_bytes()).hexdigest(),
                                     answer["source"]["sha256"])
            for extra in ("--persist", "--design-system", "--preview"):
                self.assertEqual(2, invoke("chart", "time series", extra).returncode)
        self.assertEqual([], list(project.iterdir()))

        # 分别篡改已交付的适配器、上游函数、实际选中的数据；三者都必须先于执行/输出拒绝。
        # 读另一专题时只依赖它自己的 CSV，语料缺损也不能启动其它设计方法替代。
        vendor = root / "third_party/selected-skills/ui-ux-pro-max/src/ui-ux-pro-max"
        for target in (root / "lib/skills/ui_ux_pro_max.py", vendor / "scripts/core.py", vendor / "data/charts.csv"):
            body = target.read_bytes()
            try:
                target.write_bytes(body + b"\n")
                result = invoke("chart", "time series")
                self.assertEqual((2, ""), (result.returncode, result.stdout))
                self.assertIn(target.name, result.stderr)
                if target.suffix == ".csv":
                    self.assertEqual(0, invoke("ux", "form validation").returncode)
            finally:
                target.write_bytes(body)

    def test_selected_skills_are_complete_detached_and_do_not_register_upstream_hooks(self):
        """真实三端载荷消费同一原文，连续读取覆盖全部字节，绝不执行原版脚本。"""
        from lib.skills.selected_skills import DESKTOP_SKILL_ROOT, LOCK, VENDOR, snapshot, skill_path
        _, originals = snapshot(PACK)
        project = self.root / "selected-skills-project"
        project.mkdir()
        # 包外最小原始布局夹具只验证CLI消费，不冒称当前机器的Apple官方资源证据。
        from lib.skills.apple_guidance import RESOURCE_DIRECTORY, SKILLS
        apple_contents = self.root / "apple-layout-fixture/Xcode.app/Contents"
        apple_developer = apple_contents / "Developer"
        apple_developer.mkdir(parents=True)
        apple_resources = apple_contents / RESOURCE_DIRECTORY
        apple_resources.mkdir(parents=True)
        (apple_contents / "version.plist").write_bytes(plistlib.dumps({
            "CFBundleShortVersionString": "27.2", "ProductBuildVersion": "27B52"}))
        for native in SKILLS:
            (apple_resources / (native + ".idechatprompttemplate")).write_text(
                "---\nname: " + native + "\n---\n`references/example.md`\n", encoding="utf-8")
            (apple_resources / (native + "-ref-example.md.packaged")).write_text("官方布局夹具引用\n", encoding="utf-8")
        for host, root in self.installed.items():
            with self.subTest(host=host):
                self.assertEqual((PACK / LOCK).read_bytes(), (root / LOCK).read_bytes())
                metadata = json.loads((root / "sources.json").read_bytes())
                for relative, body in originals.items():
                    self.assertEqual(body, (root / relative).read_bytes())
                    self.assertEqual(hashlib.sha256(body).hexdigest(), metadata["source_files"][relative])
                from lib.skills.role_skills import SELECTED_SKILL_ALIASES
                for alias, canonical in SELECTED_SKILL_ALIASES.items():
                    adapter_path = "plugins/selected-skills/" + alias + "/SKILL.md"
                    adapter = (PACK / adapter_path).read_bytes()
                    target = "skills/" + alias + "/SKILL.md"
                    self.assertEqual(adapter, (root / target).read_bytes())
                    self.assertEqual({"source": adapter_path, "transform": "identity"},
                                     metadata["projections"][target])
                    self.assertFalse((root / "skills" / canonical).exists())
                desktop = originals[skill_path("agent-desktop")]
                self.assertEqual(desktop, (root / DESKTOP_SKILL_ROOT / "SKILL.md").read_bytes())
                self.assertTrue((root / DESKTOP_SKILL_ROOT / "LICENSE").is_file())
                self.assertEqual(set((root / DESKTOP_SKILL_ROOT / "references").iterdir()),
                                 {root / name.removeprefix(VENDOR + "/agent-desktop/") for name in originals
                                  if name.startswith(f"{VENDOR}/agent-desktop/{DESKTOP_SKILL_ROOT}/references/")})
                for target in (root / DESKTOP_SKILL_ROOT).rglob("*"):
                    if target.is_file():
                        relative = target.relative_to(root).as_posix()
                        source = VENDOR + "/agent-desktop/" + ("LICENSE" if target.name == "LICENSE" else relative)
                        self.assertEqual(originals[source], target.read_bytes())
                        self.assertEqual({"source": source, "transform": "identity"}, metadata["projections"][relative])
                self.assertFalse((root / "skills/xy-agent-desktop").exists())
                adapter = (root / "skills/xy-impeccable/SKILL.md").read_bytes()
                header, _ = builder.split_frontmatter(adapter)
                self.assertNotIn(b"hooks:", header)
                for hooks in root.rglob("hooks.json"):
                    self.assertNotIn(b"impeccable", hooks.read_bytes())
                self.assertFalse((root / "skills/xy-taste").exists())
                self.assertFalse((root / VENDOR / "taste").exists())
                self.assertFalse((root / VENDOR / "impeccable/plugin/skills/impeccable/scripts").exists())
                self.assertFalse((root / "skills/xy-impeccable/scripts").exists())
                command = ["bash", str(root / "lib/python_runtime.sh"), "-B", "-X", "utf8", str(root / "plugins/source_pack.py")]
                environment = isolated_environment(self.root / "selected-home")
                checked = subprocess.run([*command, "selected-skills", "check"], cwd=project, env=environment, capture_output=True, text=True, timeout=20)
                self.assertEqual(0, checked.returncode, checked.stdout + checked.stderr)
                self.assertFalse(json.loads(checked.stdout)["upstream_scripts_executed"])
                # 包外真实启动固定官方CLI，不依赖全局旧版；doctor不启动或安装browser。
                version = subprocess.run([*command, "xy-playwright", "--", "--version"], cwd=project, env=environment, capture_output=True, text=True, timeout=20)
                self.assertEqual(0, version.returncode, version.stdout + version.stderr)
                self.assertEqual("0.1.24", version.stdout.strip())
                diagnosis = subprocess.run([*command, "xy-playwright", "--", "doctor"], cwd=project, env=environment, capture_output=True, text=True, timeout=20)
                self.assertEqual(0, diagnosis.returncode, diagnosis.stdout + diagnosis.stderr)
                ready = json.loads(diagnosis.stdout)
                self.assertEqual("0.1.24", ready["cli"]["version"])
                self.assertTrue(ready["node"]["ready"])
                self.assertFalse(ready["browser"]["runtime_verified"])
                self.assertFalse(ready["upstream_browser_launched"])
                self.assertEqual((PACK / "product/release_channels.py").read_bytes(),
                                 (root / "product/release_channels.py").read_bytes())
                for skill in ("xy-web-guidance", "xy-apple-guidance"):
                    self.assertTrue((root / "skills" / skill / "SKILL.md").is_file())
                web_read = subprocess.run([*command, "selected-skills", "read", "modern-web-guidance"],
                                          cwd=project, env=environment, capture_output=True, text=True, timeout=20)
                self.assertEqual(0, web_read.returncode, web_read.stdout + web_read.stderr)
                page = json.loads(web_read.stdout)
                self.assertTrue(page["eof"])
                self.assertEqual(originals[skill_path("modern-web-guidance")], page["content"].encode())
                web_search = subprocess.run([*command, "xy-web-guidance", "--", "search", "confirmation modal dialog"],
                                            cwd=project, env=environment, capture_output=True, text=True, timeout=40)
                self.assertEqual(0, web_search.returncode, web_search.stdout + web_search.stderr)
                self.assertIn("dialog", {row["id"] for row in json.loads(web_search.stdout)})
                apple_check = subprocess.run([*command, "apple-skills", "check", "--developer-dir", str(apple_developer)],
                                             cwd=project, env=environment, capture_output=True, text=True, timeout=20)
                self.assertEqual(0, apple_check.returncode, apple_check.stdout + apple_check.stderr)
                apple_source = json.loads(apple_check.stdout)
                self.assertFalse(apple_source["xcode_launched"])
                apple_read = subprocess.run([*command, "apple-skills", "read", "--developer-dir", str(apple_developer),
                                             "--skill", SKILLS[0], "--resource", "references/example.md",
                                             "--expect-source-sha256", apple_source["source_sha256"]],
                                            cwd=project, env=environment, capture_output=True, text=True, timeout=20)
                self.assertEqual(0, apple_read.returncode, apple_read.stdout + apple_read.stderr)
                self.assertEqual("官方布局夹具引用\n", json.loads(apple_read.stdout)["content"])
                design_path = skill_path("impeccable")
                for reference in (None, "reference/craft-floor.md"):
                    expected_path = str(Path(design_path).parent / reference) if reference else design_path
                    arguments = ["selected-skills", "read", "xy-impeccable"]
                    if reference:
                        arguments.extend(("--reference", reference))
                    expected = originals[expected_path]
                    chunks, offset = [], 0
                    while True:
                        result = subprocess.run([*command, *arguments, "--offset", str(offset), "--length", "8000"],
                                                cwd=project, env=environment, capture_output=True, text=True, timeout=20)
                        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
                        page = json.loads(result.stdout)
                        self.assertEqual((expected_path, offset, len(expected), hashlib.sha256(expected).hexdigest()),
                                         (page["path"], page["offset"], page["total_bytes"], page["sha256"]))
                        chunks.append(page["content"].encode("utf-8"))
                        offset = page["next_offset"]
                        if page["eof"]:
                            break
                    self.assertEqual(expected, b"".join(chunks))
                self.assertEqual([], list(project.iterdir()))

    def test_detached_awf_prototype_navigation_fingerprints_and_visual_gate(self):
        """真实独立包从空项目创建 .awf，原型证据继续约束原有视觉门禁。"""
        from tests.prototype.test_prototype_workspace import (
            INDEX_HTML, PROTOTYPE_CSS, PAGE_HTML, bind_requirement_documents, tree_snapshot,
        )

        for host, root in self.installed.items():
            with self.subTest(host=host):
                project = self.root / ("prototype-awf-" + host)
                project.mkdir()
                base = ["bash", str(root / "lib/python_runtime.sh"), "-B", "-X", "utf8",
                        str(root / "plugins/source_pack.py"), "helper", "--project", str(project)]

                def invoke(helper, *arguments):
                    return subprocess.run([*base, helper, *map(str, arguments)], cwd=project,
                                          env=isolated_environment(self.root / "prototype-context"),
                                          capture_output=True, text=True, timeout=15)

                applied = invoke("plugins/project_context.py", "apply", "--adapter", ".awf/project.yaml")
                self.assertEqual(0, applied.returncode, applied.stdout + applied.stderr)
                self.assertTrue(json.loads(applied.stdout)["created"])
                prototype = project / "docs/standards/prototype"
                prototype.mkdir(parents=True)
                for name, body in (("index.html", INDEX_HTML), ("prototype.css", PROTOTYPE_CSS),
                                   ("settings.html", PAGE_HTML)):
                    (prototype / name).write_text(body, encoding="utf-8")
                source, historical = bind_requirement_documents(project, adapter=".awf/project.yaml")
                # 当前项目概况由这次原型交付维护，不能要求空项目 apply 自动创建文档。
                # 没有实际验收基线，因此不把 active 需求冒写成 PROJECT 的已交付链接。
                (project / "docs/PROJECT.md").write_text(
                    "# 原型导航测试项目\n\n## 当前项目\n验证设置页原型交付。\n\n"
                    "## 当前已验收基线\n当前原型尚未验收。\n", encoding="utf-8")
                self.assertFalse((project / "project.yaml").exists())
                # 角色的标准文档校验与原型校验消费同一已选适配器；包内原样角色
                # 通过真实 helper 执行，不能只改示例文字却仍借用源码根配置。
                role = (root / "roles/xy-uiux.md").read_text(encoding="utf-8")
                self.assertIn("--adapter <selected-project-adapter>", role)
                self.assertNotIn("validate_project_docs.py .agent-workflow/project.yaml", role)
                checked_docs = invoke("lib/validate_project_docs.py", ".awf/project.yaml", project)
                self.assertEqual(0, checked_docs.returncode, checked_docs.stdout + checked_docs.stderr)
                before = tree_snapshot(project)
                arguments = [project, "docs/standards/prototype", "--adapter", ".awf/project.yaml", "--json"]
                first = invoke("lib/documents/validate_prototype_workspace.py", *arguments)
                self.assertEqual(0, first.returncode, first.stdout + first.stderr)
                fingerprint = json.loads(first.stdout)["pages"][0]["dependency_fingerprint"]
                same = invoke("lib/documents/validate_prototype_workspace.py", *arguments,
                              "--expect", "settings.html=" + fingerprint)
                self.assertEqual(0, same.returncode, same.stderr)
                self.assertEqual(before, tree_snapshot(project))
                # Markdown 与历史页继续安全导航，但不进入页面的画面依赖闭包。
                source.write_bytes(source.read_bytes() + b"\nupdated requirements progress")
                historical.write_bytes(historical.read_bytes() + b"\nretained historical note")
                unchanged = invoke("lib/documents/validate_prototype_workspace.py", *arguments,
                                   "--expect", "settings.html=" + fingerprint)
                self.assertEqual(0, unchanged.returncode, unchanged.stderr)
                missing_adapter = invoke("lib/documents/validate_prototype_workspace.py",
                                         project, "docs/standards/prototype", "--json")
                self.assertEqual(1, missing_adapter.returncode)
                self.assertIn("--adapter", missing_adapter.stderr)
                retired = invoke("lib/documents/requirement_html.py", "render")
                self.assertEqual(2, retired.returncode)
                self.assertIn("invalid choice", retired.stderr)
                (prototype / "prototype.css").write_text(PROTOTYPE_CSS + "\nbody { color: red; }", encoding="utf-8")
                stale = invoke("lib/documents/validate_prototype_workspace.py", *arguments,
                               "--expect", "settings.html=" + fingerprint)
                self.assertEqual(1, stale.returncode)
                self.assertIn("fingerprint mismatch", stale.stderr)
                self.assertFalse((project / "project.yaml").exists())
                self.assertFalse((project / ".agent-workflow").exists())

    def test_detached_live_open_reads_same_source_and_validates_feedback_five(self):
        """三端实际包外准备file入口与同页引导；HTTP装桥，不复制业务HTML。"""
        from tests.prototype.test_prototype_workspace import tree_snapshot

        project = self.root / "live-project"
        project.mkdir(exist_ok=True)
        adapter, plan = ".awf/project.yaml", "docs/plans/live.md"
        page = "docs/standards/prototype/live.html"
        prototype = project / "docs/standards/prototype"
        prototype.mkdir(parents=True, exist_ok=True)
        source_plan = project / plan
        source_plan.parent.mkdir(parents=True, exist_ok=True)
        source_plan.write_text("# 包外交付需求\n\nREQ-001：查看同一原稿。\n", encoding="utf-8")
        data = self.root / "live-data"
        feedback = self.root / "live-feedback.json"
        for host, root in self.installed.items():
            with self.subTest(host=host):
                base = ["bash", str(root / "lib/python_runtime.sh"), "-B", "-X", "utf8",
                        str(root / "plugins/source_pack.py")]

                def invoke(*arguments, expected=0):
                    command = [*base, *map(str, arguments)]
                    result = subprocess.run(command, cwd=project,
                        env=isolated_environment(self.root / "live-context"),
                        capture_output=True, text=True, timeout=30)
                    # CLI公开URL携带首次连接fragment；证据保留原始退出码和其余输出，
                    # 但认证片段不能进入可共享日志。测试在内存中消费完整可信结果。
                    output = re.sub(r"#token=[A-Za-z0-9_-]+", "#token=<redacted>", result.stdout + result.stderr)
                    with (self.root / ("delivery-live-" + host + ".log")).open("a", encoding="utf-8") as log:
                        log.write(json.dumps({"command": command, "exit_code": result.returncode}, ensure_ascii=False) + "\n" + output + "\n")
                    self.assertEqual(expected, result.returncode, output)
                    return json.loads(result.stdout)

                def helper(*arguments):
                    return invoke("helper", "--project", project, *arguments)

                helper("plugins/project_context.py", "apply", "--adapter", adapter)
                for name in ("page.html", "prototype.css"):
                    resource = invoke("resource", "templates/prototype/" + name)
                    body = Path(resource["path"]).read_bytes()
                    self.assertEqual(hashlib.sha256(body).hexdigest(), resource["sha256"])
                    (prototype / ("live.html" if name == "page.html" else name)).write_bytes(body)
                concrete = project / page
                html = concrete.read_text(encoding="utf-8").replace(
                    'data-prototype-plan-source=""', 'data-prototype-plan-source="' + plan + '"').replace(
                    '<span>尚未绑定需求文档</span>',
                    '<a data-prototype-document="markdown" href="../../plans/live.md" target="_blank" rel="noopener">需求</a>')
                concrete.write_text(html, encoding="utf-8")
                self.assertFalse((prototype / "index.html").exists())
                # 新交付明确走 standalone；旧默认 index 校验仍保留给历史工作区，
                # 不通过复制一个通用目录或工具到项目来满足旧分支。
                verified = helper("lib/documents/validate_prototype_workspace.py", project,
                    "docs/standards/prototype", "--adapter", adapter, "--standalone", "--json", "--page", "live.html")
                self.assertEqual([page], [entry["path"] for entry in verified["pages"]])
                arguments = ("lib/prototype/feedback_cli.py", "open", "--root", project,
                    "--adapter", adapter, "--plan", plan, "--request-id", "live-packaged", "--pages", page, "--data-dir", data)
                # 未准备不能默默改原稿；这条负控与随后真实prepare/open共享同一项目和数据根。
                unprepared = invoke("helper", "--project", project, *arguments, expected=1)
                self.assertEqual("preparation_required", unprepared["error"]["code"])
                prepared = helper("lib/prototype/feedback_cli.py", "prepare-delivery", "--root", project,
                    "--adapter", adapter, "--pages", page, "--data-dir", data)
                self.assertEqual("prepared", prepared["status"])
                prepared_source = concrete.read_bytes()
                self.assertTrue((prototype / ".xy-prototype-entry").is_symlink())
                self.assertIn(b'xy-viewer/entry.js', prepared_source)
                # 同一次准备必须幂等，不改变用户业务字节或重复插入活动标签。
                self.assertEqual("prepared", helper("lib/prototype/feedback_cli.py", "prepare-delivery",
                    "--root", project, "--adapter", adapter, "--pages", page, "--data-dir", data)["status"])
                self.assertEqual(prepared_source, concrete.read_bytes())
                before = tree_snapshot(project)
                try:
                    ready = helper(*arguments)
                    self.assertEqual("ready", ready["status"])
                    delivery, review_url = urlsplit(ready["delivery_url"]), urlsplit(ready["review_url"])
                    self.assertEqual("file", delivery.scheme)
                    self.assertEqual(concrete.as_uri(), ready["delivery_url"])
                    self.assertEqual([concrete.as_uri()], ready["delivery_urls"])
                    self.assertFalse(delivery.fragment or review_url.fragment or review_url.query)
                    self.assertFalse(urlsplit(ready.get("http_delivery_url", "")).fragment)
                    self.assertEqual("http", review_url.scheme)
                    self.assertEqual("127.0.0.1", review_url.hostname)
                    self.assertTrue(review_url.path.startswith("/_entry-review/"))
                    self.assertTrue(review_url.path.endswith("/" + ready["review_id"] + "/live.html"))
                    origin = review_url.scheme + "://" + review_url.netloc
                    # 使用真实file URI公开入口读取源，再消费受管经典入口、目录和唯一shell；
                    # 真实浏览器装配由Web作者生产工具证据覆盖，不把字节检查称为浏览器通过。
                    with urlopen(ready["delivery_url"], timeout=10) as response:
                        self.assertEqual(prepared_source, response.read())
                    mount = prototype / ".xy-prototype-entry"
                    self.assertEqual((root / "templates/prototype/file-entry.js").read_bytes(), (mount / "entry.js").read_bytes())
                    shell_script = (mount / "shell.js").read_text(encoding="utf-8")
                    shell_prefix = "window.XYFileDeliveryEntry.receiveShell("
                    self.assertTrue(shell_script.startswith(shell_prefix))
                    projected_shell = json.loads(shell_script[len(shell_prefix):].removesuffix(";\n").removesuffix(")"))
                    self.assertEqual((root / "templates/prototype/delivery.html").read_text(encoding="utf-8").replace('"/assets/', '"assets/'), projected_shell)
                    public = (mount / "catalog.js").read_text(encoding="utf-8")
                    prefix = "window.XYFileDeliveryEntry.receiveCatalog("
                    self.assertTrue(public.startswith(prefix))
                    catalog = json.loads(public[len(prefix):].removesuffix(";\n").removesuffix(")"))
                    self.assertEqual({"schema_version", "project_id", "directory_sha256", "tool", "pages"}, set(catalog))
                    # 目录绑定必须来自当前真实file位置；拷贝页面沿旧挂载不能借原项目的绑定进入评审。
                    self.assertEqual(hashlib.sha256((prototype.as_uri() + "/").encode("utf-8")).hexdigest(), catalog["directory_sha256"])
                    self.assertEqual([page], [entry["path"] for entry in catalog["pages"]])
                    binding = catalog["pages"][0]["binding"]
                    self.assertEqual({"request_id", "review_id", "instance", "origin"}, set(binding))
                    self.assertEqual(ready["review_id"], binding["review_id"])
                    self.assertEqual(origin, binding["origin"])
                    self.assertNotIn("token", public)

                    def read_http(path, *, navigation=False):
                        headers = {"Sec-Fetch-Dest": "document", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "none"} if navigation else {}
                        with urlopen(Request(origin + path, headers=headers), timeout=10) as response:
                            body = response.read()
                            self.assertEqual(200, response.status)
                            if navigation:
                                self.assertEqual("no-store", response.headers["Cache-Control"])
                                self.assertEqual("no-referrer", response.headers["Referrer-Policy"])
                                self.assertEqual("nosniff", response.headers["X-Content-Type-Options"])
                                self.assertEqual("DENY", response.headers["X-Frame-Options"])
                                self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
                                self.assertEqual("same-origin", response.headers["Cross-Origin-Opener-Policy"])
                        # 内容cap不进入日志；摘要只证明本次真实HTTP返回与字节身份。
                        with (self.root / ("delivery-live-" + host + ".log")).open("a", encoding="utf-8") as log:
                            log.write(json.dumps({"http_status": 200, "bytes": len(body),
                                "sha256": hashlib.sha256(body).hexdigest()}, ensure_ascii=False) + "\n")
                        return body

                    self.assertEqual({"status": "ready"}, json.loads(read_http("/health")))
                    boots = []
                    # 普通fetch形态不能取得引导秘密；只有明确顶层document/navigate被接受。
                    with self.assertRaises(HTTPError) as denied:
                        read_http(review_url.path)
                    self.assertEqual(403, denied.exception.code)
                    for route in ("/review/live.html", review_url.path):
                        shell = read_http(route, navigation=route == review_url.path).decode("utf-8")
                        connections = re.findall(r'<script type="application/json" id="prototype-browser-connection">(.*?)</script>', shell, re.S)
                        self.assertEqual(1 if route == review_url.path else 0, len(connections))
                        if connections:
                            connection = json.loads(connections[0])
                            self.assertEqual({"schema_version", "review_id", "token"}, set(connection))
                            self.assertEqual(ready["review_id"], connection["review_id"])
                            self.assertTrue(connection["token"])
                        matches = re.findall(r'<script type="application/json" id="prototype-review-data">(.*?)</script>', shell, re.S)
                        self.assertEqual(1, len(matches))
                        boot = json.loads(matches[0])
                        self.assertEqual({"schema_version", "context", "pages"}, set(boot))
                        self.assertEqual(5, boot["schema_version"])
                        # 外层实时引导仍为 v5。内部 v4 上下文必须标明来源，以便导入时复验正确的导航摘要。
                        self.assertEqual((4, "live"), (boot["context"]["schema_version"], boot["context"]["source_kind"]))
                        self.assertEqual(ready["review_id"], boot["context"]["review_id"])
                        self.assertEqual([page], [entry["path"] for entry in boot["pages"]])
                        self.assertIn('sandbox="allow-scripts"', shell)
                        self.assertNotIn("allow-same-origin", shell)
                        self.assertIn('href="/assets/tool-theme.css"', shell)
                        boots.append(boot)
                    self.assertTrue(boots[0] == boots[1])
                    content_url = urlsplit(boots[0]["pages"][0]["url"])
                    served = read_http(content_url.path).decode("utf-8")
                    self.assertIn("产品页面内容", served)
                    self.assertIn('data-prototype-review-bridge="5"', served)
                    self.assertNotIn('<script src="xy-viewer/entry.js"', re.sub(r'<!--.*?-->', '', served, flags=re.S))
                    self.assertNotIn('data-prototype-review-bridge="5"', concrete.read_text(encoding="utf-8"))
                    self.assertNotIn("tool-theme.css", served)
                    self.assertNotIn("tool-theme.css", concrete.read_text(encoding="utf-8"))
                    for name in builder.PROTOTYPE_LIVE_TOOL_ASSETS:
                        packaged = (root / "templates/prototype" / name).read_bytes()
                        self.assertEqual((PACK / "templates/prototype" / name).read_bytes(), packaged)
                        self.assertEqual(packaged, (mount / "assets" / name).read_bytes())
                        if name not in {"delivery.html", "review.html"}:
                            self.assertEqual(packaged, read_http("/assets/" + name))
                    self.assertTrue(helper(*arguments)["reused"])
                    feedback.write_text(json.dumps({"schema_version": 5,
                        "review": {"request_id": "live-packaged", "review_id": ready["review_id"]},
                        "anchors": [], "items": [{"id": "item1", "number": 1, "operation": "modify",
                            "target": {"scope": "global"}, "message": "包外验证"}]}, ensure_ascii=False), encoding="utf-8")
                    current = helper("lib/prototype/feedback_cli.py", "validate", "--root", project,
                        "--adapter", adapter, "--input", feedback, "--data-dir", data)
                    self.assertEqual("current", current["status"])
                    self.assertEqual("包外验证", current["changes"][0]["items"][0]["message"])
                    # 用户级磁盘中的HTML只能是固定工具模板；不能把活动业务原稿改名落盘。
                    for stored in data.rglob("*.html"):
                        self.assertIn(stored.name, {"delivery.html", "review.html"})
                        self.assertEqual((PACK / "templates/prototype" / stored.name).read_bytes(), stored.read_bytes())
                    self.assertEqual(before, tree_snapshot(project))
                finally:
                    stopped = helper("lib/prototype/feedback_cli.py", "stop", "--root", project,
                        "--request-id", "live-packaged", "--data-dir", data)
                    self.assertEqual("stopped", stopped["status"])

    def test_detached_feedback_prepare_validate_rejects_stale_unknown_and_central_binding(self):
        """三宿主独立包消费真实模板；反馈复核只能产生交接，不能改项目权威。"""
        from tests.prototype.test_prototype_workspace import tree_snapshot

        # 同一最小项目依次消费三端载荷，不复制业务项目、用户配置或旧宿主环境。
        project = self.root / "feedback-project"
        project.mkdir(exist_ok=True)
        adapter = ".awf/project.yaml"
        plan = "docs/plans/feedback.md"
        page = "docs/standards/prototype/feedback.html"
        prototype = project / "docs/standards/prototype"
        prototype.mkdir(parents=True, exist_ok=True)
        source = project / plan
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("# 反馈需求\n\nREQ-001：查看当前状态。\n", encoding="utf-8")
        common_feedback = None
        current_cli = "lib/prototype/feedback_cli.py"
        legacy_cli = "lib/documents/prototype_feedback_cli.py"

        for host, root in self.installed.items():
            with self.subTest(host=host):
                base = ["bash", str(root / "lib/python_runtime.sh"), "-B", "-X", "utf8",
                        str(root / "plugins/source_pack.py")]

                def invoke(*arguments):
                    command = [*base, *map(str, arguments)]
                    result = subprocess.run(command, cwd=project,
                                            env=isolated_environment(self.root / "feedback-context"),
                                            capture_output=True, text=True, timeout=20)
                    # 完整保留三端每次真实 helper 的命令、退出码与原始输出，包含
                    # 预期拒绝的负例；请求级 fixture 保留时，QA 可直接复核原日志。
                    with (self.root / ("delivery-feedback-" + host + ".log")).open("a", encoding="utf-8") as log:
                        log.write(json.dumps({"command": command, "exit_code": result.returncode}, ensure_ascii=False) + "\n")
                        log.write(result.stdout + result.stderr + "\n")
                    return result

                def helper(*arguments):
                    return invoke("helper", "--project", project, *arguments)

                applied = helper("plugins/project_context.py", "apply", "--adapter", adapter)
                self.assertEqual(0, applied.returncode, applied.stdout + applied.stderr)
                # 必须由物理安装的 resource 解析器取得模板及摘要，项目同名路径
                # 和源码树不能让独立载荷缺失时偶然通过。复制仅构成这次最小项目。
                for name in ("page.html", "prototype.css"):
                    relative = "templates/prototype/" + name
                    located = invoke("resource", relative)
                    self.assertEqual(0, located.returncode, located.stdout + located.stderr)
                    resource = json.loads(located.stdout)
                    self.assertEqual(str(root / relative), resource["path"])
                    body = Path(resource["path"]).read_bytes()
                    self.assertEqual(hashlib.sha256(body).hexdigest(), resource["sha256"])
                    (prototype / ("feedback.html" if name == "page.html" else name)).write_bytes(body)
                # 新项目只有具体页面和业务 CSS，不先复制 index 或通信脚本来掩盖
                # 包外 prepare 的真实依赖缺失；旧薄目录由已有导航分支独立覆盖。
                self.assertFalse((prototype / "index.html").exists())
                concrete = project / page
                html = concrete.read_text(encoding="utf-8").replace(
                    'data-prototype-plan-source=""', 'data-prototype-plan-source="' + plan + '"')
                html = html.replace('<span>尚未绑定需求文档</span>',
                    '<a data-prototype-document="markdown" href="../../plans/feedback.md" '
                    'target="_blank" rel="noopener">需求</a>')
                html = html.replace('<div class="prototype-placeholder">',
                                    '<div id="feedback-state" data-req-ids="REQ-001" class="prototype-placeholder">')
                concrete.write_text(html, encoding="utf-8")
                before = tree_snapshot(project)
                command = ("prepare", "--root", project,
                           "--adapter", adapter, "--plan", plan, "--request-id", "feedback-packaged",
                           "--pages", page, "--data-dir", self.root / "review-data")
                prepared = helper(current_cli, *command)
                self.assertEqual(0, prepared.returncode, prepared.stdout + prepared.stderr)
                ready = json.loads(prepared.stdout)
                self.assertEqual("ready", ready["status"])
                self.assertEqual(before, tree_snapshot(project))
                self.assertEqual(adapter, ready["context"]["adapter"])
                self.assertEqual(plan, ready["context"]["plan_source"])
                self.assertEqual([page], [item["path"] for item in ready["context"]["pages"]])
                self.assertEqual(["REQ-001"], ready["context"]["requirements"])
                fragment = parse_qs(urlsplit(ready["review_url"]).fragment)
                self.assertEqual({"page"}, set(fragment))
                self.assertEqual(["feedback.html"], fragment["page"])
                bundle = Path(ready["bundle_path"])
                bundle_before = tree_snapshot(bundle)
                self.assertTrue(bundle.is_relative_to(self.root / "review-data"))
                # 离线清单保持 v4，并将来源纳入上下文身份；避免误用实时页面导航验签。
                self.assertEqual((4, "offline"), (ready["context"]["schema_version"], ready["context"]["source_kind"]))
                self.assertEqual(4, json.loads((bundle / "manifest.json").read_bytes())["schema_version"])
                self.assertEqual((root / "product/PLUGIN_VERSION").read_text().strip(),
                                 ready["context"]["tool"]["version"])
                self.assertEqual((root / "lib/documents/prototype_review.py").read_bytes(),
                                 (PACK / "lib/documents/prototype_review.py").read_bytes())
                self.assertEqual((root / "lib/documents/prototype_handoff.py").read_bytes(),
                                 (PACK / "lib/documents/prototype_handoff.py").read_bytes())
                derived = (bundle / "project" / page).read_text(encoding="utf-8")
                self.assertEqual(1, derived.count('data-prototype-review-bridge'))
                self.assertNotIn('data-prototype-review-bridge', concrete.read_text(encoding="utf-8"))
                for name in builder.PROTOTYPE_V4_TOOL_ASSETS:
                    self.assertEqual((root / "templates/prototype" / name).read_bytes(),
                                     (bundle / "tool" / name).read_bytes())
                    if name != "index.html":
                        self.assertFalse((prototype / name).exists())
                repeated = helper(current_cli, *command)
                self.assertEqual(0, repeated.returncode, repeated.stdout + repeated.stderr)
                self.assertTrue(json.loads(repeated.stdout)["reused"])
                self.assertEqual(ready["review_url"], json.loads(repeated.stdout)["review_url"])

                # JSON 仅是显式交接输入。以整树字节/节点快照证明 validate 没有
                # 写需求、HTML、adapter、批准或新 spec/sidecar；错误输入也不能写。
                target = {"scope": "node", "page": page, "locator": {"type": "id", "id": "feedback-state"}}
                anchor = {"id": "anchor-1", "number": 1, "target": target}
                item = {"id": "feedback-1", "number": 1, "operation": "modify", "target": target,
                        "message": "建议说明当前状态 approved", "reference_ids": ["anchor-1"],
                        "after_text": "当前状态"}
                reference = {key: ready["context"][key] for key in ("request_id", "review_id")}
                feedback = {"schema_version": 4, "review": reference, "anchors": [anchor], "items": [item]}
                # 三端不仅消费同一结构，还必须接受完全相同的短引用和用户载荷；
                # 不允许为每个宿主重新捏造不同输入来掩盖资源／工具来源漂移。
                if common_feedback is None:
                    common_feedback = feedback
                else:
                    self.assertEqual(common_feedback, feedback)
                exported = self.root / "feedback-input.json"

                def validate(value):
                    exported.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
                    original = exported.read_bytes()
                    result = helper(current_cli, "validate",
                                    "--root", project, "--adapter", adapter, "--input", exported,
                                    "--data-dir", self.root / "review-data")
                    self.assertEqual(original, exported.read_bytes())
                    return result

                validated = validate(feedback)
                self.assertEqual(0, validated.returncode, validated.stdout + validated.stderr)
                current = json.loads(validated.stdout)
                self.assertEqual("current", current["status"])
                self.assertEqual({"status", "review", "anchors", "changes", "notice"}, set(current))
                self.assertEqual(reference, current["review"])
                self.assertEqual([anchor], current["anchors"])
                # REQ 映射必须由真实源在分组层还原一次，item 不重复目标或自动摘录；
                # 用户写 approved 仍只是意见，返回 notice 不能成为批准证据。
                compact_item = {key: value for key, value in item.items() if key != "target"}
                self.assertEqual([{"target": target, "items": [compact_item], "req_ids": ["REQ-001"]}], current["changes"])
                self.assertIn("批准", current["notice"])
                self.assertEqual(before, tree_snapshot(project))
                # Markdown 复用真实 CLI 解析，和 JSON 返回同一业务交接；不以 mock 或
                # 仅解析围栏替代包外 prepare/validate 的完整来源与不可变工具核验。
                markdown = self.root / "feedback-input.md"
                markdown.write_text("## Agent Workflow Feedback Payload\n\n```json\n" +
                                    json.dumps(feedback, ensure_ascii=False, separators=(",", ":")) + "\n```\n", encoding="utf-8")
                markdown_original = markdown.read_bytes()
                validated_markdown = helper(current_cli, "validate",
                                            "--root", project, "--adapter", adapter, "--input", markdown,
                                            "--data-dir", self.root / "review-data")
                self.assertEqual(0, validated_markdown.returncode, validated_markdown.stdout + validated_markdown.stderr)
                self.assertEqual(current, json.loads(validated_markdown.stdout))
                self.assertEqual(markdown_original, markdown.read_bytes())
                self.assertEqual(before, tree_snapshot(project))
                unknown = json.loads(json.dumps(feedback))
                unknown["items"][0]["approved"] = True
                rejected = validate(unknown)
                self.assertEqual(1, rejected.returncode, rejected.stdout + rejected.stderr)
                self.assertEqual("error", json.loads(rejected.stdout)["status"])
                self.assertIn("未知字段", json.loads(rejected.stdout)["error"]["message"])
                legacy_rejected = helper(legacy_cli, "validate")
                self.assertEqual(2, legacy_rejected.returncode)
                self.assertIn("invalid choice", legacy_rejected.stderr)
                denied = helper("lib/prototype/feedback.py")
                self.assertEqual(2, denied.returncode)
                self.assertIn("invalid choice", denied.stderr)
                self.assertEqual(before, tree_snapshot(project))
                # 短引用缺包不能从外部 context 或 latest 回退；未知源 ID 也不能
                # 靠合法 review_id 获得 current。真实 CLI 覆盖包外安全读取入口。
                missing = json.loads(json.dumps(feedback))
                missing["review"]["review_id"] = "0" * 64
                rejected = validate(missing)
                self.assertNotEqual(0, rejected.returncode, rejected.stdout + rejected.stderr)
                wrong_source = json.loads(json.dumps(feedback))
                wrong_source["items"][0]["target"]["locator"]["id"] = "missing-source-node"
                rejected = validate(wrong_source)
                self.assertNotEqual(0, rejected.returncode, rejected.stdout + rejected.stderr)
                self.assertEqual(before, tree_snapshot(project))
                # 新投影模块必须由实际物理包提供；暂时移除后必须拒绝，而非隐式
                # 回到开发仓导入。原字节仅驻内存，finally 恢复同一个包文件。
                handoff = root / "lib/documents/prototype_handoff.py"
                handoff_body = handoff.read_bytes()
                try:
                    handoff.unlink()
                    missing_module = validate(feedback)
                    self.assertNotEqual(0, missing_module.returncode,
                                        missing_module.stdout + missing_module.stderr)
                finally:
                    handoff.write_bytes(handoff_body)
                # 需求字节变化即使没有改变页面画面依赖，也必须让旧反馈失败。
                original_plan = source.read_bytes()
                source.write_bytes(original_plan + "\n修订需求字节。\n".encode())
                changed = tree_snapshot(project)
                stale = validate(feedback)
                self.assertNotEqual(0, stale.returncode, stale.stdout + stale.stderr)
                self.assertEqual("error", json.loads(stale.stdout)["status"])
                self.assertEqual(changed, tree_snapshot(project))
                source.write_bytes(original_plan)
                # 原型公共依赖变化由既有算法重算，不能只信任 context 声明。
                css = prototype / "prototype.css"
                original_css = css.read_bytes()
                css.write_bytes(original_css + b"\nbody { color: red; }\n")
                changed = tree_snapshot(project)
                stale = validate(feedback)
                self.assertNotEqual(0, stale.returncode, stale.stdout + stale.stderr)
                self.assertEqual("error", json.loads(stale.stdout)["status"])
                self.assertEqual(changed, tree_snapshot(project))
                css.write_bytes(original_css)
                marker = project / ".agent-workflow/runtime.json"
                marker.parent.mkdir(exist_ok=True)
                marker.write_text("{}\n", encoding="utf-8")
                central = helper(current_cli, *command)
                self.assertNotEqual(0, central.returncode)
                self.assertIn("original pinned runtime", central.stderr)
                marker.unlink()
                marker.parent.rmdir()
                self.assertFalse((project / "project.yaml").exists())
                self.assertEqual(bundle_before, tree_snapshot(bundle))

    def test_packaged_interpreter_selector_locates_an_existing_supported_python(self):
        project = self.root / "interpreter-project"
        project.mkdir()
        for host, root in self.installed.items():
            with self.subTest(host=host):
                result = subprocess.run(["bash", str(root / "lib/python_runtime.sh"), "-B", "-X", "utf8",
                                         str(root / "plugins/source_pack.py"), "resource", "product/WORKFLOW.md"],
                                        cwd=project, env=isolated_environment(self.root / "home"),
                                        capture_output=True, text=True, timeout=15)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual(str(root / "product/WORKFLOW.md"), json.loads(result.stdout)["path"])
                self.assertEqual([], list(project.iterdir()))

    @unittest.skipUnless(shutil.which("claude"), "Claude Code CLI unavailable; actual host validation pending")
    def test_claude_native_plugin_validator_without_model_task(self):
        home = self.root / "claude-validator-home"
        home.mkdir(exist_ok=True)
        result = subprocess.run([shutil.which("claude"), "plugin", "validate", str(self.installed["claude"])],
                                cwd=home, env=isolated_environment(home), capture_output=True, text=True, timeout=30)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    @unittest.skipUnless(shutil.which("claude"), "Claude Code CLI unavailable; actual inventory discovery pending")
    def test_claude_native_inventory_discovers_skills_workers_and_main_entry(self):
        home = self.root / "claude-inventory-home"
        home.mkdir(exist_ok=True)
        result = subprocess.run([shutil.which("claude"), "--plugin-dir", str(self.installed["claude"]),
                                 "plugin", "details", "xy-workflow"],
                                cwd=home, env=isolated_environment(home), capture_output=True, text=True, timeout=30)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        # guidance 已纳入当前可发现技能，原生清单必须与唯一产品声明完整一致，
        # 不能继续硬编码旧的 13 项，也不能仅凭总数正确就漏验实际名称。
        skills = sorted(builder.CORE_SKILLS | builder.SELECTED_SKILLS | {builder.CONFIG_SKILL, "agent-desktop"})
        self.assertIn("Skills (" + str(len(skills)) + ")  " + ", ".join(skills), result.stdout)
        self.assertIn("xy-config", result.stdout)
        self.assertIn("Agents (8)", result.stdout)
        self.assertIn("pm", result.stdout)
        self.assertRegex(result.stdout, r"MCP servers \(1\)[^\n]*model-settings")

    def test_codex_native_local_marketplace_requires_supported_isolation(self):
        # 当前CLI没有--plugin-dir式临时加载入口；不能为测试覆盖宿主根变量，
        # 也不能将插件写入用户真实cache。因此该原生验收条件明确留为未覆盖。
        self.skipTest("native Codex isolation requires an official temporary-plugin entry; HOME/CODEX_HOME overrides are forbidden")

    def test_modified_canonical_source_is_rejected_before_helper_runs(self):
        root = self.root / "tampered"
        shutil.copytree(self.installed["codex"], root)
        (root / "product/WORKFLOW.md").write_bytes(b"changed authority\n")
        result = subprocess.run([sys.executable, "-B", str(root / "plugins/source_pack.py"),
                                 "resource", "product/WORKFLOW.md"],
                                cwd=self.root, env=isolated_environment(self.root / "home"),
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(2, result.returncode)
        self.assertIn("digest mismatch", result.stderr)

    def test_packaged_host_binding_requires_matching_entry_and_unique_native_manifest(self):
        from lib.harness.task_graph.model import TaskGraphError
        from lib.hosts.factory import packaged_host

        package = self.installed["codex"]
        entry = package / builder.HOST_ADAPTER_ENTRY
        provenance = package / "sources.json"
        entry_body, provenance_body = entry.read_bytes(), provenance.read_bytes()
        extra_manifest = package / builder.MANIFESTS["claude"]
        host_marker = json.loads(entry_body)
        host_marker["host"] = "claude"
        mismatched = builder.json_bytes(host_marker)
        command = [sys.executable, "-I", "-B", str(package / "plugins/source_pack.py"),
                   "resource", "product/WORKFLOW.md"]

        def run():
            return subprocess.run(command, cwd=self.root, env=isolated_environment(self.root / "home"),
                                  capture_output=True, text=True, timeout=30)

        try:
            self.assertEqual(0, run().returncode)
            # 即使更新了载荷摘要，生成入口也不能声明与实体包来源不同的宿主。
            entry.write_bytes(mismatched)
            metadata = json.loads(provenance_body)
            metadata["payload_sha256"][builder.HOST_ADAPTER_ENTRY] = hashlib.sha256(mismatched).hexdigest()
            provenance.write_bytes(builder.json_bytes(metadata))
            # 运行时先拒绝清单不一致，独立核对适配器仍能区分两种身份错误。
            rejected = run()
            self.assertEqual((2, ""), (rejected.returncode, rejected.stdout))
            self.assertIn("宿主清单不一致", rejected.stderr)
            with self.assertRaisesRegex(TaskGraphError, "entry does not match"):
                packaged_host(package)
            entry.write_bytes(entry_body)
            provenance.write_bytes(provenance_body)

            extra_manifest.parent.mkdir()
            extra_manifest.write_bytes((self.installed["claude"] / builder.MANIFESTS["claude"]).read_bytes())
            rejected = run()
            self.assertEqual((2, ""), (rejected.returncode, rejected.stdout))
            self.assertIn("宿主清单不一致", rejected.stderr)
            with self.assertRaisesRegex(TaskGraphError, "unique native manifest"):
                packaged_host(package)
        finally:
            entry.write_bytes(entry_body)
            provenance.write_bytes(provenance_body)
            if extra_manifest.exists():
                extra_manifest.unlink()
                extra_manifest.parent.rmdir()


if __name__ == "__main__":
    unittest.main()
