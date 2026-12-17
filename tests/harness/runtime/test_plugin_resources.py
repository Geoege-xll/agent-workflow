"""在独立物理安装与真实子进程中验证插件来源边界，不借源码 sys.path 补资源。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from lib.documents import prototype_templates
from lib.documents.standard_paths import BUILTIN_STANDARD_SOURCES
from tests.packaging.test_plugin_delivery import builder, isolated_environment


PACK = Path(__file__).resolve().parents[3]
ENGINEERING = next(iter(BUILTIN_STANDARD_SOURCES))
PLUGIN_ENV = "AGENT_WORKFLOW_PLUGIN_ROOT"
BRIDGE_ENV = (
    "AGENT_WORKFLOW_RUNTIME_BINDING", "AGENT_WORKFLOW_PROJECT_ROOT",
    "AGENT_WORKFLOW_CONFIG_PATH", "AGENT_WORKFLOW_CORE_ROOT",
)


class PluginResourcesTest(unittest.TestCase):
    def setUp(self):
        # /tmp 在 macOS 上是系统链接；夹具使用其物理位置，生产边界无需为测试放宽。
        temporary = tempfile.TemporaryDirectory(
            prefix="awf-plugin-resources-", dir=Path(tempfile.gettempdir()).resolve())
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.install = self.root / "installed"
        self.project = self.root / "project"
        self.project.mkdir()
        # 复制生产模块只用于创建独立安装夹具；子进程仅导入这个安装，不导入源码仓。
        shutil.copytree(PACK / "lib", self.install / "lib",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        originals = {
            relative: (PACK / relative).read_bytes() for relative in BUILTIN_STANDARD_SOURCES
        }
        # 身份解析和发行版本是独立包共用的纯合同；夹具必须携带真实产品依赖闭包。
        originals.update({"product/" + name: (PACK / "product" / name).read_bytes()
                          for name in ("__init__.py", "command_identity.py", "command_identity.json", "release_channels.py")})
        originals[ENGINEERING] += "\n<!-- 本次独立插件安装的规范字节 -->\n".encode()
        originals.update({
            "product/WORKFLOW.md": "插件工作流正文\r\n".encode(),
            "roles/xy-qa.md": "插件 QA 角色正文\n".encode(),
            "lib/runtime/plugin_resources.py": (self.install / "lib/runtime/plugin_resources.py").read_bytes(),
            "lib/documents/context_read.py": (self.install / "lib/documents/context_read.py").read_bytes(),
        })
        for relative, body in originals.items():
            target = self.install / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(body)
        self.originals = originals
        self.manifest = {
            "schema_version": 1,
            "files": {relative: hashlib.sha256(body).hexdigest() for relative, body in originals.items()},
        }
        self.manifest_path = self.install / "workflow-sources.json"
        self.write_manifest(self.manifest)
        # 项目中的同名来源与源码仓内容都故意不同，成功必须证明使用了插件字节。
        decoy = self.project / ENGINEERING
        decoy.parent.mkdir(parents=True)
        decoy.write_bytes(b"project-owned builtin decoy\n")
        (self.project / "project.yaml").write_bytes(b"actual project adapter\n")
        (self.install / "project.yaml").write_bytes(b"plugin adapter must never be used\n")
        self.environment = {
            key: value for key, value in os.environ.items()
            if not key.startswith("AGENT_WORKFLOW_") and key != "PYTHONPATH"
        }
        self.environment.update({PLUGIN_ENV: str(self.install), "PYTHONDONTWRITEBYTECODE": "1"})

    def write_manifest(self, value):
        self.manifest_path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")

    def invoke(self, code, *, environment=None):
        # -I 隔离用户site和PYTHONPATH；显式加入的只有独立安装根。cwd是实际项目，
        # 因此源码仓的当前目录、模块缓存或同名lib包均不能让测试偶然通过。
        script = ("import sys\nfrom pathlib import Path\nimport json, hashlib\n"
                  "sys.path.insert(0, sys.argv[1])\n"
                  "from lib.runtime import plugin_resources as resources\n" + code)
        return subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", "-c", script, str(self.install)],
            cwd=self.project, env=self.environment if environment is None else environment,
            capture_output=True, text=True, encoding="utf-8", timeout=15,
        )

    def assert_success(self, code, *, environment=None):
        result = self.invoke(code, environment=environment)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        return result

    def assert_rejected(self, code, message, *, environment=None):
        result = self.invoke(code, environment=environment)
        self.assertNotEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn(message, result.stderr)
        return result

    def test_no_environment_preserves_source_digests_catalog_and_unbounded_legacy_reader(self):
        environment = {key: value for key, value in self.environment.items() if key != PLUGIN_ENV}
        external = self.root / "legacy-explicit.md"
        external.write_bytes(b"legacy explicit path\n")
        self.assert_success(
            "from lib.runtime import task_sources\n"
            "from lib.harness.task_graph import records\n"
            "from lib.documents.validate_project_docs import builtin_standard_rule_catalog\n"
            "from lib.documents.context_read import read_page\n"
            "assert resources.plugin_root() is None\n"
            "assert task_sources.validate_task_source({}) is None\n"
            f"assert records.document_digest(Path.cwd(), {ENGINEERING!r}) == "
            f"hashlib.sha256((Path.cwd() / {ENGINEERING!r}).read_bytes()).hexdigest()\n"
            f"catalog = builtin_standard_rule_catalog(Path({str(PACK)!r}))\n"
            f"assert catalog[{ENGINEERING!r}]['content_fingerprint'] == "
            f"hashlib.sha256((Path({str(PACK)!r}) / {ENGINEERING!r}).read_bytes()).hexdigest()\n"
            f"assert read_page(Path({str(external)!r}))['text'] == 'legacy explicit path\\n'\n"
            # 旧source分页器在显式root下的绝对路径语义也不由插件修复顺带改写。
            f"assert read_page(Path({str(external)!r}), root=Path.cwd())['text'] == 'legacy explicit path\\n'\n",
            environment=environment,
        )

    def test_release_contract_imports_from_detached_product_closure(self):
        self.assert_success(
            "from product.release_channels import validate_channel\n"
            "assert validate_channel('3.0.1', 'stable') == 'stable'\n"
            "assert validate_channel('3.0.0-alpha.10', 'alpha') == 'alpha'\n")

    def test_builtin_digest_and_catalog_only_accept_current_installation_bytes(self):
        expected = self.manifest["files"][ENGINEERING]
        self.assert_success(
            "from lib.runtime import task_sources\n"
            "from lib.harness.task_graph import records\n"
            "from lib.documents.validate_project_docs import builtin_standard_rule_catalog\n"
            "assert resources.plugin_root() == Path(sys.argv[1])\n"
            "assert task_sources.validate_task_source({}) is None\n"
            f"assert records.document_digest(Path.cwd(), {ENGINEERING!r}) == {expected!r}\n"
            f"assert records.file_digest(Path.cwd(), {ENGINEERING!r}) != {expected!r}\n"
            # 故意传源码根：插件模式不能据此读取源码中的同名内置规则。
            f"catalog = builtin_standard_rule_catalog(Path({str(PACK)!r}))\n"
            f"assert catalog[{ENGINEERING!r}]['content_fingerprint'] == {expected!r}\n"
            f"assert hashlib.sha256(resources.read_builtin_source({ENGINEERING!r})).hexdigest() == {expected!r}\n",
        )
        alias = ".agent-workflow/" + ENGINEERING
        self.assert_rejected(f"resources.read_builtin_source({alias!r})\n", "不是精确的内置规范来源")
        self.assert_rejected(
            "from lib.harness.task_graph import records\n"
            f"records.document_digest(Path.cwd(), {alias!r})\n", "obsolete .agent-workflow document source")
        self.assert_rejected(
            "from lib.documents.context_read import read_page\n"
            f"read_page(Path({alias!r}), root=Path.cwd())\n", "拒绝项目同名替代")

    def test_context_reader_resolves_manifest_sources_and_keeps_project_adapter_local(self):
        self.assert_success(
            "from lib.documents.context_read import read_page\n"
            f"expected = resources.read_builtin_source({ENGINEERING!r}).decode()\n"
            f"for path in (Path({ENGINEERING!r}), "
            f"Path.cwd() / {ENGINEERING!r}, Path(sys.argv[1]) / {ENGINEERING!r}):\n"
            "    page = read_page(path, root=Path.cwd())\n"
            "    assert page['text'] == expected[:6000]\n"
            "    assert page['sha256'] == hashlib.sha256(expected.encode()).hexdigest()\n"
            "page = read_page(Path('product/WORKFLOW.md'), root=Path.cwd(), limit=3)\n"
            "assert page['text'] == '插件工'\n"
            "assert page['sha256'] == hashlib.sha256(resources.read_source('product/WORKFLOW.md')).hexdigest()\n"
            "assert read_page(Path('project.yaml'), root=Path.cwd())['text'] == 'actual project adapter\\n'\n"
            "assert resources.resource_path(Path('project.yaml'), Path.cwd()) is None\n",
        )

    def test_arbitrary_relative_missing_and_symlink_environment_roots_are_rejected(self):
        decoy = self.root / "other-install"
        decoy.mkdir()
        (decoy / "workflow-sources.json").write_bytes(self.manifest_path.read_bytes())
        alias = self.root / "installation-link"
        alias.symlink_to(self.install, target_is_directory=True)
        cases = (str(decoy), ".", "", str(self.root / "missing"), str(alias),
                 str(self.install / ".." / self.install.name), str(PACK))
        for supplied in cases:
            with self.subTest(root=supplied):
                self.assert_rejected("resources.plugin_root()\n", "插件根",
                                     environment={**self.environment, PLUGIN_ENV: supplied})

    def test_every_bridge_environment_key_is_rejected_even_when_empty(self):
        for key in BRIDGE_ENV:
            with self.subTest(key=key):
                self.assert_rejected("resources.plugin_root()\n", "不能与中央桥环境混用",
                                     environment={**self.environment, key: ""})

    def test_existing_pin_and_central_marker_never_enter_plugin_source_mode(self):
        self.assert_rejected(
            "from lib.runtime.task_sources import validate_task_source\n"
            "validate_task_source({'runtime_binding': {}}, root=Path.cwd())\n",
            "不能接管已有 runtime_binding",
        )
        marker = self.project / ".agent-workflow/runtime.json"
        marker.parent.mkdir()
        for linked in (False, True):
            with self.subTest(linked=linked):
                if linked:
                    marker.symlink_to(self.root / "missing-central-marker")
                else:
                    marker.write_bytes(b"{}\n")
                self.assert_rejected(
                    "from lib.runtime.task_sources import validate_task_source\n"
                    "validate_task_source({}, root=Path.cwd())\n",
                    "不能接管已有 runtime_binding",
                )
                marker.unlink()

    def test_manifest_shape_paths_and_digest_formats_are_strict(self):
        cases = [
            [], {}, {"schema_version": True, "files": self.manifest["files"]},
            {**self.manifest, "extra": "ignored"}, {"schema_version": 1, "files": []},
            {"schema_version": 1, "files": {}}, {"schema_version": 2, "files": {"file": "a" * 64}},
        ]
        cases.extend({"schema_version": 1, "files": {path: digest}} for path, digest in (
            ("../outside.md", "a" * 64), ("/outside.md", "a" * 64),
            ("product//WORKFLOW.md", "a" * 64), ("product/./WORKFLOW.md", "a" * 64),
            ("product\\WORKFLOW.md", "a" * 64), ("C:/outside.md", "a" * 64),
            ("product/WORKFLOW.md", "A" * 64), ("product/WORKFLOW.md", "a" * 63),
            ("product/WORKFLOW.md", 1), ("product/WORKFLOW.md\x00", "a" * 64),
        ))
        for value in cases:
            with self.subTest(value=value):
                self.write_manifest(value)
                self.assert_rejected("resources.plugin_root()\n", "插件来源清单")
        for invalid in ('{"schema_version":1,"schema_version":1,"files":{"x":"' + "a" * 64 + '"}}',
                        '{"schema_version":1,"files":{"x":"' + "a" * 64 + '","x":"' + "a" * 64 + '"}}',
                        '{broken'):
            with self.subTest(invalid=invalid):
                self.manifest_path.write_text(invalid, encoding="utf-8")
                self.assert_rejected("resources.plugin_root()\n", "插件来源清单损坏")

    def test_missing_manifest_symlink_and_hardlink_are_rejected(self):
        original = self.manifest_path.read_bytes()
        self.manifest_path.unlink()
        self.assert_rejected("resources.plugin_root()\n", "插件来源缺失或不符合安全读取要求")
        target = self.root / "manifest-copy.json"
        target.write_bytes(original)
        for linked in ("symbolic", "hard"):
            with self.subTest(linked=linked):
                if linked == "symbolic":
                    self.manifest_path.symlink_to(target)
                else:
                    os.link(target, self.manifest_path)
                self.assert_rejected("resources.plugin_root()\n", "插件来源清单损坏")
                self.manifest_path.unlink()

    def test_mutated_manifest_digest_and_mutated_file_never_fall_back_to_project(self):
        self.manifest["files"][ENGINEERING] = "0" * 64
        self.write_manifest(self.manifest)
        self.assert_rejected(f"resources.read_builtin_source({ENGINEERING!r})\n", "SHA-256 与清单不一致")
        self.manifest["files"][ENGINEERING] = hashlib.sha256(self.originals[ENGINEERING]).hexdigest()
        self.write_manifest(self.manifest)
        (self.install / ENGINEERING).write_bytes(b"damaged installed builtin\n")
        self.assert_rejected(
            "from lib.harness.task_graph.records import document_digest\n"
            f"document_digest(Path.cwd(), {ENGINEERING!r})\n", "SHA-256 与清单不一致",
        )

    def test_missing_manifest_builtin_cannot_be_replaced_by_same_project_path(self):
        del self.manifest["files"][ENGINEERING]
        self.write_manifest(self.manifest)
        self.assert_rejected(
            "from lib.harness.task_graph.records import document_digest\n"
            f"document_digest(Path.cwd(), {ENGINEERING!r})\n", "不在插件来源清单中",
        )
        self.assert_rejected(
            "from lib.documents.context_read import read_page\n"
            f"read_page(Path({ENGINEERING!r}), root=Path.cwd())\n", "拒绝项目同名替代",
        )

    def test_missing_manifest_authority_cannot_be_replaced_by_project_decoys(self):
        # 不能只保护三份builtin：工作流、角色以及其余platforms来源同样是插件权威。
        # 每个逻辑路径和既有别名都创建真实项目诱饵，防止测试只因文件缺失而通过。
        paths = ("product/WORKFLOW.md", "roles/xy-qa.md", "platforms/codex/references/pm-integration.md")
        for relative in paths:
            self.manifest["files"].pop(relative, None)
            installed = self.install / relative
            installed.parent.mkdir(parents=True, exist_ok=True)
            if not installed.exists():
                installed.write_bytes(b"installed authority omitted from manifest\n")
            for alias in (relative, ".agent-workflow/" + relative):
                decoy = self.project / alias
                decoy.parent.mkdir(parents=True, exist_ok=True)
                decoy.write_bytes(b"PROJECT DECOY AUTHORITY\n")
        self.write_manifest(self.manifest)
        for relative in paths:
            for path in (relative, ".agent-workflow/" + relative,
                         str(self.project / relative), str(self.install / relative)):
                with self.subTest(path=path):
                    result = self.assert_rejected(
                        "from lib.documents.context_read import read_page\n"
                        f"print(read_page(Path({path!r}), root=Path.cwd())['text'])\n",
                        "插件权威资源不在插件来源清单中；拒绝项目同名替代",
                    )
                    self.assertNotIn("PROJECT DECOY AUTHORITY", result.stdout)
        # 无插件声明的旧source模式不使用插件清单，也不新增命名空间保留规则。
        environment = {key: value for key, value in self.environment.items() if key != PLUGIN_ENV}
        self.assert_success(
            "from lib.documents.context_read import read_page\n"
            f"for relative in {paths!r}:\n"
            "    assert read_page(Path(relative), root=Path.cwd())['text'] == 'PROJECT DECOY AUTHORITY\\n'\n",
            environment=environment,
        )

    def test_missing_symlink_hardlink_and_symlink_parent_resources_are_rejected(self):
        target = self.install / ENGINEERING
        original = target.read_bytes()
        target.unlink()
        self.assert_rejected(f"resources.read_builtin_source({ENGINEERING!r})\n", "插件来源缺失")
        outside = self.root / "external-rule.md"
        outside.write_bytes(original)
        for linked in ("symbolic", "hard"):
            with self.subTest(linked=linked):
                if linked == "symbolic":
                    target.symlink_to(outside)
                else:
                    os.link(outside, target)
                self.assert_rejected(f"resources.read_builtin_source({ENGINEERING!r})\n", "安全读取要求")
                target.unlink()
        target.write_bytes(original)
        actual = target.parent.with_name("actual-references")
        target.parent.rename(actual)
        target.parent.symlink_to(actual, target_is_directory=True)
        self.assert_rejected(f"resources.read_builtin_source({ENGINEERING!r})\n", "安全读取要求")

    def test_source_path_is_exact_and_project_adapter_stays_project_owned_even_if_mislisted(self):
        self.manifest["files"]["project.yaml"] = hashlib.sha256(
            (self.install / "project.yaml").read_bytes()).hexdigest()
        self.write_manifest(self.manifest)
        self.assert_rejected("resources.read_source('project.yaml')\n", "项目适配器不能作为插件来源读取")
        for path in ("../project.yaml", ".agent-workflow/product/WORKFLOW.md", "roles/unknown.md"):
            with self.subTest(path=path):
                self.assert_rejected(f"resources.read_source({path!r})\n", "不在插件来源清单中")
        self.assert_rejected("resources.read_builtin_source('product/WORKFLOW.md')\n", "不是精确的内置规范")
        self.assert_success(
            "from lib.documents.context_read import read_page\n"
            "assert read_page(Path('project.yaml'), root=Path.cwd())['text'] == 'actual project adapter\\n'\n",
        )
        self.assert_success(
            "from lib.documents.validate_project_docs import validate\n"
            "errors = validate(Path(sys.argv[1]) / 'project.yaml', Path.cwd())\n"
            "assert len(errors) == 1 and '实际项目中的适配器' in errors[0], errors\n",
        )

    def test_project_leaf_requires_actual_project_boundary_and_rejects_links(self):
        leaf = self.project / "docs/standards/local.md"
        leaf.parent.mkdir(parents=True)
        leaf.write_bytes("项目工程规则\n".encode())
        outside = self.root / "outside-leaf.md"
        outside.write_bytes(b"private outside project\n")
        self.assert_success(
            "from lib.harness.task_graph.records import document_digest\n"
            "from lib.documents.context_read import read_page\n"
            "assert resources.resource_path(Path('docs/standards/local.md'), Path.cwd()) is None\n"
            "assert document_digest(Path.cwd(), 'docs/standards/local.md') == "
            "hashlib.sha256(Path('docs/standards/local.md').read_bytes()).hexdigest()\n"
            "assert read_page(Path('docs/standards/local.md'))['text'] == '项目工程规则\\n'\n",
        )
        self.assert_rejected(
            "from lib.documents.context_read import read_page\n"
            f"read_page(Path({str(outside)!r}), root=Path.cwd())\n", "必须位于实际项目根内",
        )
        self.assert_rejected(
            "from lib.harness.task_graph.records import document_digest\n"
            "document_digest(Path.cwd(), '../outside-leaf.md')\n", "root-relative",
        )
        (self.project / "linked-leaf.md").symlink_to(outside)
        self.assert_rejected(
            "from lib.documents.context_read import read_page\n"
            "read_page(Path('linked-leaf.md'), root=Path.cwd())\n", "安全读取要求",
        )


class SharedResourceEntryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory(prefix="awf-shared-resource-entry-")
        cls.addClassCleanup(temporary.cleanup)
        cls.fixture = Path(temporary.name).resolve()
        cls.installed = {}
        for host in builder.HOSTS:
            installed = cls.fixture / host
            installed.mkdir()
            builder.unpack_archive(builder.build(PACK, cls.fixture / "packages", host), installed)
            cls.installed[host] = installed

    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=self.fixture, prefix="case-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.home = self.root / "isolated-account"
        # 同时提供两端变量，验证入口按实体包身份选根。仅未接入的 AGY 仍使用隔离账户目录。
        self.environment = isolated_environment(self.home)
        self.storage = {
            "codex": Path(self.environment["PLUGIN_DATA"]),
            "claude": Path(self.environment["CLAUDE_PLUGIN_DATA"]),
            "antigravity": self.home / ".xy-workflow",
        }
        self.template_root = self.storage["codex"] / "templates/prototype"
        self.project = self.root / "project"
        self.project.mkdir()

    def invoke(self, host, *args, environment=None):
        install = self.installed[host]
        # CLI 不接收 home 覆盖。隔离账户查询可将意外回退限制在夹具内，实际数据根由入口解析。
        script = (
            "import pwd, runpy, sys\n"
            "from types import SimpleNamespace\n"
            "home, entry = sys.argv[1:3]\n"
            "pwd.getpwuid = lambda uid: SimpleNamespace(pw_dir=home)\n"
            "sys.argv = [entry, *sys.argv[3:]]\n"
            "runpy.run_path(entry, run_name='__main__')\n"
        )
        return subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", "-c", script, str(self.home),
             str(install / "plugins/source_pack.py"), *args],
            cwd=self.project, env=self.environment if environment is None else environment,
            capture_output=True, text=True, encoding="utf-8", timeout=30,
        )

    def receipt(self, host, action, command="prototype-templates", *arguments):
        result = self.invoke(host, command, action, *arguments)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def test_missing_native_data_never_uses_other_host_or_account_storage(self):
        for host, key in (("codex", "PLUGIN_DATA"), ("claude", "CLAUDE_PLUGIN_DATA")):
            environment = self.environment.copy()
            del environment[key]
            for command in ("prototype-templates", "document-resources"):
                with self.subTest(host=host, command=command):
                    result = self.invoke(host, command, "provision", environment=environment)
                    self.assertEqual(2, result.returncode, result.stdout + result.stderr)
                    self.assertIn(f"缺少宿主插件数据目录 {key}", result.stderr)
                    self.assertFalse(any(root.exists() for root in self.storage.values()))

    def test_safe_existing_data_root_stays_visible_with_private_resource_subdirectories(self):
        storage = self.storage["codex"]
        storage.mkdir()
        storage.chmod(0o755)
        sibling = storage / "local-candidates"
        sibling.mkdir()
        candidate = sibling / "example.txt"
        candidate.write_bytes(b"unrelated isolated fixture")
        self.assertEqual("not_provisioned", self.receipt("codex", "locate")["status"])
        self.assertEqual({sibling}, set(storage.iterdir()))

        for command in ("prototype-templates", "document-resources"):
            with self.subTest(command=command):
                self.assertEqual("ready", self.receipt("codex", "provision", command)["status"])
                self.assertEqual("ready", self.receipt("codex", "locate", command)["status"])
                self.assertEqual("not_provisioned", self.receipt("claude", "locate", command)["status"])
                self.assertFalse(self.storage["claude"].exists())
                self.assertEqual(0o755, storage.stat().st_mode & 0o777)
                self.assertEqual(b"unrelated isolated fixture", candidate.read_bytes())
        for managed in (storage / "templates", self.template_root, storage / "standards/docs"):
            self.assertEqual(0o700, managed.stat().st_mode & 0o777)
        self.template_root.chmod(0o755)
        result = self.invoke("codex", "prototype-templates", "locate")
        self.assertEqual(2, result.returncode, result.stdout + result.stderr)
        self.assertIn("unsafe owner or permissions for shared resource directory: prototype", result.stderr)

    def test_data_root_open_to_group_or_other_writes_is_rejected_without_changes(self):
        storage = self.storage["codex"]
        storage.mkdir()
        for mode in (0o775, 0o757):
            storage.chmod(mode)
            for action in ("locate", "provision"):
                with self.subTest(mode=oct(mode), action=action):
                    result = self.invoke("codex", "prototype-templates", action)
                    self.assertEqual(2, result.returncode, result.stdout + result.stderr)
                    self.assertIn("运行时所有者或权限错误", result.stderr)
                    self.assertEqual(mode, storage.stat().st_mode & 0o777)
                    self.assertEqual([], list(storage.iterdir()))

    def test_physical_packages_publish_verified_pair_in_separate_roots(self):
        pairs = set()
        for host, package in self.installed.items():
            with self.subTest(host=host):
                missing = self.receipt(host, "locate")
                self.assertEqual("not_provisioned", missing["status"])
                self.assertFalse(self.storage[host].exists())
                published = self.receipt(host, "provision")
                self.assertEqual("ready", published["status"])
                self.assertEqual(missing["pair_sha256"], published["pair_sha256"])
                self.assertEqual({"page.html", "prototype.css"}, set(published["assets"]))
                current = self.receipt(host, "locate")
                self.assertEqual("ready", current["status"])
                pairs.add((current["plugin_version"], current["pair_sha256"]))
                self.assertEqual(host, current["host"])
                self.assertEqual(str(package), current["plugin_root"])
                self.assertEqual(published["plugin_version"], current["plugin_version"])
                self.assertEqual(published["pair_sha256"], current["pair_sha256"])
                self.assertEqual(published["assets"], current["assets"])
                self.assertEqual(published["assets"], self.receipt(host, "provision")["assets"])
                for name, asset in current["assets"].items():
                    self.assertEqual(
                        self.storage[host] / "templates/prototype"
                        / (current["plugin_version"] + "-" + current["pair_sha256"]) / name,
                        Path(asset["path"]),
                    )
                    expected = (package / "templates/prototype" / name).read_bytes()
                    self.assertEqual(expected, Path(asset["path"]).read_bytes())
                    self.assertEqual(hashlib.sha256(expected).hexdigest(), asset["sha256"])
        self.assertEqual(1, len(pairs))
        self.assertEqual([], list(self.project.iterdir()))

    def test_shared_slot_rejects_links_extra_nodes_and_conflicts(self):
        published = self.receipt("codex", "provision")
        page = Path(published["assets"]["page.html"]["path"])
        original = page.read_bytes()
        page.unlink()
        decoy = self.project / "page.html"
        decoy.write_bytes(original)
        for kind in ("symlink", "hardlink", "fifo", "corrupt"):
            with self.subTest(kind=kind):
                if kind == "symlink":
                    page.symlink_to(decoy)
                elif kind == "hardlink":
                    os.link(decoy, page)
                elif kind == "fifo":
                    os.mkfifo(page)
                else:
                    page.write_bytes(b"x" + original[1:])
                    page.chmod(0o400)
                for action in ("locate", "provision"):
                    result = self.invoke("codex", "prototype-templates", action)
                    self.assertEqual(2, result.returncode, result.stdout + result.stderr)
                    self.assertIn("共享资源文件" if kind != "corrupt" else "content mismatch", result.stderr)
                    self.assertEqual("", result.stdout)
                self.assertEqual(original, decoy.read_bytes())
                page.unlink()
        page.write_bytes(original)
        page.chmod(0o400)
        (page.parent / "extra.js").touch()
        result = self.invoke("codex", "prototype-templates", "locate")
        self.assertEqual(2, result.returncode, result.stdout + result.stderr)
        self.assertIn("unexpected files", result.stderr)

    def test_missing_root_link_source_mismatch_and_extra_arguments_cannot_publish(self):
        for args in ((), ("locate", "--home", str(self.home)), ("provision", str(self.project))):
            result = self.invoke("codex", "prototype-templates", *args)
            self.assertEqual(2, result.returncode, result.stdout + result.stderr)
            self.assertIn("requires exactly locate or provision", result.stderr)
        wrong = self.invoke("codex", "prototype-templates", "provision",
                            environment={**self.environment, PLUGIN_ENV: str(self.installed["claude"])})
        self.assertEqual(2, wrong.returncode, wrong.stdout + wrong.stderr)
        self.assertIn("conflicts with this physical installation", wrong.stderr)
        self.assertFalse(self.storage["codex"].exists())
        self.storage["codex"].symlink_to(self.project, target_is_directory=True)
        for action in ("provision", "locate"):
            result = self.invoke("codex", "prototype-templates", action)
            self.assertEqual(2, result.returncode, result.stdout + result.stderr)
            self.assertIn("需要无链接的物理路径", result.stderr)
        self.assertEqual([], list(self.project.iterdir()))

    def test_packaged_tampering_is_rejected_even_after_valid_publication(self):
        published = self.receipt("antigravity", "provision")
        asset = self.installed["antigravity"] / "templates/prototype/prototype.css"
        original = asset.read_bytes()
        self.addCleanup(asset.write_bytes, original)
        asset.write_bytes(b"package-local decoy")
        result = self.invoke("antigravity", "prototype-templates", "locate")
        self.assertEqual(2, result.returncode, result.stdout + result.stderr)
        self.assertIn("source digest mismatch: templates/prototype/prototype.css", result.stderr)
        self.assertEqual(original, Path(published["assets"]["prototype.css"]["path"]).read_bytes())

    def test_concurrent_provision_never_observes_an_incomplete_pair(self):
        # 只有同端并发才会竞争同一发布锁，跨端同时成功不能证明同一槽位的完整性。
        with ThreadPoolExecutor(max_workers=3) as executor:
            results = list(executor.map(
                lambda _: self.invoke("codex", "prototype-templates", "provision"), range(3),
            ))
        for result in results:
            if result.returncode:
                self.assertEqual(2, result.returncode, result.stdout + result.stderr)
                self.assertIn("being provisioned", result.stderr)
            else:
                self.assertEqual("ready", json.loads(result.stdout)["status"])
        self.assertTrue(any(result.returncode == 0 for result in results))
        self.assertEqual(1, len(list(self.template_root.iterdir())))
        self.assertEqual("ready", self.receipt("codex", "locate")["status"])


    def test_document_resources_follow_host_storage_and_canonical_rule_links(self):
        command = "document-resources"
        storage = self.storage["codex"]
        missing = self.receipt("codex", "locate", command, "standards")
        self.assertEqual("not_provisioned", missing["status"])
        self.assertNotIn("templates", missing)
        self.assertFalse(storage.exists())
        malformed = self.invoke("codex", command, "provision", "--path", str(self.project))
        self.assertEqual(2, malformed.returncode, malformed.stdout + malformed.stderr)
        self.assertFalse(storage.exists())

        lifecycle = missing["standards"]["assets"]["plan-lifecycle.md"]
        pager = (
            "helper", "--project", str(self.project), "lib/documents/context_read.py",
            lifecycle["logical_path"], "--expect-sha256", lifecycle["sha256"],
        )
        bundled = self.invoke("codex", *pager, "--limit", "250")
        self.assertEqual(0, bundled.returncode, bundled.stdout + bundled.stderr)
        self.assertEqual(lifecycle["source_path"], json.loads(bundled.stdout)["path"])
        required = self.invoke("codex", *pager, "--require-shared-rule")
        self.assertEqual(2, required.returncode, required.stdout + required.stderr)
        self.assertIn("共享文档规则尚未准备", required.stderr)
        self.assertFalse(storage.exists())

        published = self.receipt("codex", "provision", command, "standards")
        self.assertEqual("ready", published["status"])
        self.assertFalse((storage / "templates").exists())
        self.assertEqual({"document-quality.md", "requirements-markdown.md", "plan-lifecycle.md", "closeout.md"},
                         set(published["standards"]["assets"]))
        for host, package in self.installed.items():
            with self.subTest(host=host):
                if host != "codex":
                    # 即使同版规则已由另一端准备，分页入口也不能借用另一端的文档。
                    unavailable = self.invoke(host, *pager, "--require-shared-rule")
                    self.assertEqual(2, unavailable.returncode, unavailable.stdout + unavailable.stderr)
                    self.assertIn("共享文档规则尚未准备", unavailable.stderr)
                    self.assertFalse(self.storage[host].exists())
                    self.assertEqual("ready", self.receipt(host, "provision", command, "standards")["status"])
                current = self.receipt(host, "locate", command, "standards")
                self.assertEqual("ready", current["status"])
                self.assertEqual(host, current["host"])
                self.assertEqual(str(package), current["plugin_root"])
                self.assertEqual(published["plugin_version"], current["plugin_version"])
                self.assertEqual(published["standards"]["sha256"], current["standards"]["sha256"])
                rules = current["standards"]["assets"]
                self.assertEqual(published["standards"]["assets"].keys(), rules.keys())
                for name, asset in rules.items():
                    relative = Path(published["standards"]["assets"][name]["path"]).relative_to(storage)
                    self.assertEqual(self.storage[host] / relative, Path(asset["path"]))
                    source = package / asset["logical_path"]
                    self.assertEqual(source, Path(asset["source_path"]))
                    body = source.read_bytes()
                    self.assertEqual(body, Path(asset["path"]).read_bytes())
                    self.assertEqual(hashlib.sha256(body).hexdigest(), asset["sha256"])
                requirements = rules["requirements-markdown.md"]
                link = "../../xy-workflow/references/plan-lifecycle.md"
                self.assertIn(link, Path(requirements["path"]).read_text(encoding="utf-8"))
                linked_rule = rules["plan-lifecycle.md"]
                self.assertEqual(Path(linked_rule["source_path"]),
                                 (Path(requirements["source_path"]).parent / link).resolve())
                first = self.invoke(host, *pager, "--require-shared-rule", "--limit", "250")
                self.assertEqual(0, first.returncode, first.stdout + first.stderr)
                first_page = json.loads(first.stdout)
                self.assertEqual(linked_rule["path"], first_page["path"])
                self.assertEqual(linked_rule["logical_path"], first_page["logical_path"])
                self.assertEqual(linked_rule["source_path"], first_page["source_path"])
                self.assertEqual(linked_rule["sha256"], first_page["sha256"])
                self.assertFalse(first_page["eof"])
                pages = [first_page["text"]]
                page = first_page
                while not page["eof"]:
                    previous = page["next_offset"]
                    result = self.invoke(host, *pager, "--require-shared-rule", "--offset", str(previous),
                                         "--limit", "24000")
                    self.assertEqual(0, result.returncode, result.stderr)
                    page = json.loads(result.stdout)
                    self.assertEqual(linked_rule["path"], page["path"])
                    self.assertEqual(linked_rule["sha256"], page["sha256"])
                    if not page["eof"]:
                        self.assertGreater(page["next_offset"], previous)
                    pages.append(page["text"])
                source_body = Path(linked_rule["source_path"]).read_bytes()
                self.assertEqual(source_body, "".join(pages).encode("utf-8"))

        path = Path(published["standards"]["assets"]["plan-lifecycle.md"]["path"])
        damaged = b"x" + path.read_bytes()[1:]
        path.chmod(0o600)
        path.write_bytes(damaged)
        path.chmod(0o400)
        for action in ("locate", "provision"):
            result = self.invoke("codex", command, action, "standards")
            self.assertEqual(2, result.returncode, result.stdout + result.stderr)
            self.assertIn("content mismatch: plan-lifecycle.md", result.stderr)
        for suffix in ((), ("--require-shared-rule",)):
            result = self.invoke("codex", *pager, *suffix)
            self.assertEqual(2, result.returncode, result.stdout + result.stderr)
            self.assertIn("content mismatch: plan-lifecycle.md", result.stderr)
        self.assertEqual(damaged, path.read_bytes())
        path.unlink()
        incomplete = self.invoke("codex", *pager)
        self.assertEqual(2, incomplete.returncode, incomplete.stdout + incomplete.stderr)
        self.assertIn("resource set is incomplete", incomplete.stderr)
        intact = self.invoke("claude", *pager, "--require-shared-rule")
        self.assertEqual(0, intact.returncode, intact.stdout + intact.stderr)
        self.assertTrue(Path(json.loads(intact.stdout)["path"]).is_relative_to(self.storage["claude"]))

    def test_document_rule_reads_only_the_exact_version_and_group_content(self):
        published = self.receipt("codex", "provision", "document-resources", "standards")
        assets = published["standards"]["assets"]
        selected = assets["document-quality.md"]
        sources = {asset["logical_path"]: asset["sha256"] for asset in assets.values()}
        version = published["plugin_version"]
        logical = selected["logical_path"]
        storage = self.storage["codex"]
        with patch.object(prototype_templates, "user_storage_root", return_value=storage):
            current = prototype_templates.read_document_rule(logical, version, sources)
            self.assertEqual((Path(selected["path"]), Path(selected["source_path"]).read_bytes()), current)
            self.assertIsNone(prototype_templates.read_document_rule(logical, "999.0.1", sources))
            moved_sources = {**sources, assets["closeout.md"]["logical_path"]: "a" * 64}
            self.assertIsNone(prototype_templates.read_document_rule(logical, version, moved_sources))
        self.assertEqual({Path(selected["path"]).parent}, set((storage / "standards/docs").iterdir()))

    def test_markdown_projects_keep_separate_facts_links_and_history(self):
        templates = self.receipt("codex", "provision", "document-resources", "templates")["templates"]["assets"]
        self.assertEqual({"PROJECT.md", "PLAN.md", "ARCHITECTURE.md", "STANDARDS.md"}, set(templates))
        self.assertFalse((self.storage["codex"] / "standards").exists())
        for host in ("claude", "antigravity"):
            missing = self.receipt(host, "locate", "document-resources", "templates")
            self.assertEqual("not_provisioned", missing["status"])
            self.assertEqual("ready", self.receipt(host, "provision", "document-resources", "templates")["status"])
            located = self.receipt(host, "locate", "document-resources", "templates")
            self.assertEqual("ready", located["status"])
            self.assertEqual(templates.keys(), located["templates"]["assets"].keys())
            for name, asset in located["templates"]["assets"].items():
                relative = Path(templates[name]["path"]).relative_to(self.storage["codex"])
                self.assertEqual(self.storage[host] / relative, Path(asset["path"]))
                body = Path(asset["source_path"]).read_bytes()
                self.assertEqual(body, Path(asset["path"]).read_bytes())
                self.assertEqual(hashlib.sha256(body).hexdigest(), asset["sha256"])
        project_template = Path(templates["PROJECT.md"]["path"])
        plan_template = Path(templates["PLAN.md"]["path"])
        project_source = project_template.read_text(encoding="utf-8")
        plan_source = plan_template.read_text(encoding="utf-8")
        snapshots = {}
        for host, name in (("codex", "alpha"), ("claude", "beta"), ("antigravity", "gamma")):
            project = self.root / name
            plans = project / "docs/plans"
            plans.mkdir(parents=True)
            index = project / "docs/PROJECT.md"
            plan = plans / "topic.md"
            historical = plans / "history.md"
            historical.write_text(f"# Historical facts for {name}\n", encoding="utf-8")
            index.write_text(project_source.replace("{{PROJECT_NAME}}", name) +
                             "\n- [Current topic](plans/topic.md#需求与验收)\n", encoding="utf-8")
            plan.write_text(plan_source.replace("stable-topic-id", name) +
                            "\n[Historical facts](history.md)\n", encoding="utf-8")
            snapshots.update({path: path.read_bytes() for path in (index, plan, historical)})
            validation = self.invoke(
                host, "helper", "--project", str(project), "lib/validate_project_docs.py",
                "--root", str(project), "--document", "docs/PROJECT.md", "--document", "docs/plans/topic.md",
            )
            self.assertEqual(0, validation.returncode, validation.stdout + validation.stderr)
            for path, before in snapshots.items():
                self.assertEqual(before, path.read_bytes())
        self.assertEqual(project_source, project_template.read_text(encoding="utf-8"))
        self.assertEqual(plan_source, plan_template.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
