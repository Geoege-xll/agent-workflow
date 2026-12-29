"""唯一验证入口的进程级合同；受控运行时只记录边界，测试仍由真实 unittest 执行。"""

import hashlib
import importlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
import zipfile


PACK = Path(__file__).resolve().parents[1]


def repository_targets(root=PACK):
    """独立枚举任意深度的源码测试，不把夹具工程里的示例测试当作仓库用例。"""
    tests = root / "tests"
    return {
        ".".join(path.relative_to(root).with_suffix("").parts)
        for path in tests.rglob("test_*.py")
        if not {"fixtures", "__pycache__"}.intersection(path.relative_to(tests).parts)
        and not path.is_symlink() and path.is_file()
    }


def repository_case_ids(modules):
    # 从定义类枚举，独立于入口的 loadTestsFromModule 和各模块的 load_tests。
    # 保留跳过项及不同夹具共用的方法，排除从其他模块引入的 TestCase。
    loader = unittest.TestLoader()
    for name in modules:
        module = importlib.import_module(name)
        for cls in vars(module).values():
            if isinstance(cls, type) and issubclass(cls, unittest.TestCase) and cls.__module__ == name:
                for method in loader.getTestCaseNames(cls):
                    yield f"{name}.{cls.__name__}.{method}"


class ValidationRunnerTest(unittest.TestCase):
    def setUp(self):
        # 入口必须能离开仓根执行。每例仅创建短命的最小协议夹具，不复制产品源码、
        # 运行时或依赖缓存；TemporaryDirectory 统一拥有并回收本例全部文件。
        self.temporary = tempfile.TemporaryDirectory(prefix="validation-runner-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.source = self.root / "source with spaces"
        self.source.mkdir()
        self.caller = self.root / "caller"
        self.caller.mkdir()
        (self.source / "scripts").mkdir()
        (self.source / "lib").mkdir()
        (self.source / "tests").mkdir()
        (self.source / "tests/__init__.py").write_text("", encoding="utf-8")
        for name in ("workflow", "prototype"):
            shutil.copyfile(PACK / f"scripts/test_{name}.sh", self.source / f"scripts/test_{name}.sh")
        self.runtime_calls = self.source / "runtime.calls"
        self.case_calls = self.source / "case.calls"
        runtime = (
            '#!/usr/bin/env bash\nset -euo pipefail\n'
            'printf "%s\\0" "$PWD" "$@" >> ' + shlex.quote(str(self.runtime_calls)) + '\n'
            'exec ' + shlex.quote(sys.executable) + ' "$@"\n'
        )
        (self.source / "lib/python_runtime.sh").write_text(runtime, encoding="utf-8")
        self.environment = {**os.environ, "AGENT_WORKFLOW_PYTHON": sys.executable}
        # 每个真实模块分配一个可记录的轻量用例，避免验证调度器时再次启动真实
        # 组件或读取项目数据；完整仓库入口的 --list 另行核对实际可导入的用例。
        for target in repository_targets():
            self.write_case(target, ("test_ok",))

    def write_case(self, module, methods, *, failing=False, class_name="ExampleTest"):
        body = '''import json
from pathlib import Path
import sys
import unittest

'''
        body += f'class {class_name}(unittest.TestCase):\n'
        for method in methods:
            body += f'''    def {method}(self):
        with Path({str(self.case_calls)!r}).open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({{"id": self.id(), "cwd": str(Path.cwd()),
                                     "python": sys.executable, "no_bytecode": sys.dont_write_bytecode,
                                     "utf8": sys.flags.utf8_mode}}) + "\\n")
'''
            if failing:
                body += '        self.fail("受控 unittest 失败，必须传回入口且不得重试")\n'
        path = self.source.joinpath(*module.split(".")).with_suffix(".py")
        path.parent.mkdir(parents=True, exist_ok=True)
        (path.parent / "__init__.py").touch()
        path.write_text(body, encoding="utf-8")
        return path

    def invoke(self, *arguments, entry=None):
        # 所有子进程均有总时限；失败输出由断言保留，父测试不重试或吞掉退出状态。
        return subprocess.run(
            ["bash", str(entry or self.source / "scripts/test_workflow.sh"), *arguments],
            cwd=self.caller, env=self.environment, capture_output=True, text=True, timeout=40,
        )

    def listed(self, *arguments, cases=False, entry=None):
        result = self.invoke("--list-cases" if cases else "--list", *arguments, entry=entry)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        return result.stdout.splitlines()

    def recorded_cases(self):
        if not self.case_calls.exists():
            return []
        return [json.loads(line) for line in self.case_calls.read_text(encoding="utf-8").splitlines()]

    def test_repository_tests_take_precedence_over_installed_tests_package(self):
        # 用普通空包模拟解释器环境中同名 tests 依赖。仓库入口必须从本仓加载
        # 测试模块，即使外部包自带 __init__.py，也不能影响 current 的目标解析。
        external = self.root / "external"
        (external / "tests").mkdir(parents=True)
        (external / "tests/__init__.py").write_text("", encoding="utf-8")
        self.environment["PYTHONPATH"] = str(external)
        target = "tests.test_validation_runner.ValidationRunnerTest.test_no_arguments_and_help_do_not_run_tests"
        result = self.invoke("--list", target, entry=PACK / "scripts/test_workflow.sh")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual([target], result.stdout.splitlines())

    def test_no_arguments_and_help_do_not_run_tests(self):
        for arguments in ((), ("--help",)):
            with self.subTest(arguments=arguments):
                result = self.invoke(*arguments)
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)
                self.assertIn("full", result.stdout)
                self.assertIn("--list", result.stdout)
                self.assertIn("plugin、native-config、prototype、plans、packaging", result.stdout)
                self.assertIn("xy-workflow", result.stdout)
                self.assertIn("Native Agent Config", result.stdout)
                self.assertEqual([], self.recorded_cases())

    def test_unknown_arguments_groups_and_nodes_reject_before_any_case(self):
        invalid = (
            "--unknown", "typo", "tests.test_missing", "tests.test_plugin_delivery.Missing",
            "tests.test_plugin_delivery.ExampleTest.missing",
            "tests.test_plugin_delivery.ExampleTest.setUp", "../tests/test_plugin_delivery.py",
        )
        for argument in invalid:
            with self.subTest(argument=argument):
                self.case_calls.unlink(missing_ok=True)
                result = self.invoke("plugin", argument)
                self.assertEqual(2, result.returncode, result.stdout + result.stderr)
                self.assertIn("error:", result.stderr)
                self.assertEqual([], self.recorded_cases())

    def test_groups_deduplicate_shared_targets_in_list_and_execution(self):
        selectors = ("packaging", "native-config", "packaging")
        expected = set(self.listed("packaging")) | set(self.listed("native-config"))
        self.assertCountEqual(expected, self.listed(*selectors))
        self.assertEqual([], self.recorded_cases())
        result = self.invoke(*selectors)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertCountEqual({target + ".ExampleTest.test_ok" for target in expected},
                              [row["id"] for row in self.recorded_cases()])

    def test_parent_target_suppresses_child_nodes_in_either_order(self):
        parent = "tests.packaging.test_plugin_delivery"
        child = "tests.test_plugin_delivery.ExampleTest.test_one"
        self.write_case(parent, ("test_one", "test_two"))
        for targets in ((parent, child), (child, parent)):
            with self.subTest(targets=targets):
                result = self.invoke("--list", *targets)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual([parent], result.stdout.splitlines())
        result = self.invoke(child, parent)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(2, len(self.recorded_cases()))

    def test_real_product_groups_collect_their_maintained_modules(self):
        # 只独立指定关键业务入口和允许共享的交集，完整范围由磁盘发现。
        required = {
            "plugin": {
                "tests.harness.dispatch.test_core_boundaries", "tests.harness.dispatch.test_pm_records",
                "tests.harness.dispatch.test_state451", "tests.harness.test_452_cleanup_boundary",
                "tests.harness.test_452_faults", "tests.harness.test_452_handoff_projection",
                "tests.harness.test_452_receipts", "tests.harness.test_session_storage_continuity",
            },
            "native-config": {"tests.native_config.test_native_config", "tests.native_config.test_plugin_console"},
            "prototype": {"tests.documents.test_document_safety", "tests.prototype.test_prototype_compatibility_452"},
            "plans": {"tests.documents.test_plan_and_shallow_docs", "tests.documents.test_document_relations"},
            "packaging": {"tests.packaging.test_candidate_delivery", "tests.packaging.test_source_freeze"},
        }
        owners = {}
        for group, expected in required.items():
            with self.subTest(group=group):
                modules = self.listed(group, entry=PACK / "scripts/test_workflow.sh")
                self.assertCountEqual(set(modules), modules)
                self.assertFalse(expected.difference(modules))
                for module in modules:
                    owners.setdefault(module, set()).add(group)
        self.assertEqual(repository_targets() - {"tests.test_validation_runner"}, set(owners))
        self.assertEqual({
            "tests.packaging.test_plugin_delivery": {"plugin", "packaging"},
            "tests.packaging.test_native_config_packaging": {"native-config", "packaging"},
            "tests.packaging.test_plugin_config_launcher": {"native-config", "packaging"},
            "tests.packaging.test_config_distribution": {"native-config", "packaging"},
        }, {module: groups for module, groups in owners.items() if len(groups) > 1})

    def test_ci_shards_cover_the_current_gate_exactly_once(self):
        entry = PACK / "scripts/test_workflow.sh"
        workflow = (PACK / ".github/workflows/release.yml").read_text(encoding="utf-8")
        self.assertIn("shard: [1, 2, 3, 4]", workflow)
        self.assertIn("current --shard ${{ matrix.shard }} 4", workflow)
        expected = repository_targets()
        expected_ids = set(repository_case_ids(expected))
        self.assertCountEqual(expected, self.listed("full", entry=entry))
        for selector in ("current", "full"):
            self.assertCountEqual(expected_ids, self.listed(selector, cases=True, entry=entry))
        modules, cases = set(), set()
        for index in range(1, 5):
            args = ("current", "--shard", str(index), "4")
            targets = self.listed(*args, entry=entry)
            ids = self.listed(*args, cases=True, entry=entry)
            self.assertTrue(targets)
            self.assertCountEqual(set(targets), targets)
            self.assertCountEqual(repository_case_ids(targets), ids)
            self.assertFalse(modules.intersection(targets))
            self.assertFalse(cases.intersection(ids))
            modules.update(targets)
            cases.update(ids)
        self.assertEqual(expected, modules)
        self.assertEqual(expected_ids, cases)
        self.assertNotEqual(0, self.invoke("--list", "current", "--shard", "0", "4", entry=entry).returncode)

    def test_current_gate_collects_every_repository_module_and_runs_each_case_once(self):
        selectors = ("current", "plugin", "native-config", "prototype", "plans", "packaging", "current")
        expected = repository_targets()
        for entry in (self.source / "scripts/test_workflow.sh", PACK / "scripts/test_workflow.sh"):
            with self.subTest(entry=entry):
                # 单独校验 CI 实际传入的 current；同时传入所有产品组会掩盖 current 遗漏的模块。
                listed = self.invoke("--list", "current", entry=entry)
                self.assertEqual(0, listed.returncode, listed.stderr)
                self.assertCountEqual(expected, listed.stdout.splitlines())
        # 在执行任何夹具前拒绝被有效父模块覆盖的错误子节点。
        rejected = self.invoke("current", "tests.test_pm_records.ExampleTest.missing")
        self.assertEqual(2, rejected.returncode, rejected.stdout + rejected.stderr)
        self.assertIn("未知测试方法", rejected.stderr)
        self.assertEqual([], self.recorded_cases())
        executed = self.invoke(*selectors)
        self.assertEqual(0, executed.returncode, executed.stdout + executed.stderr)
        self.assertCountEqual({target + ".ExampleTest.test_ok" for target in expected},
                              [case["id"] for case in self.recorded_cases()])

    def test_shards_keep_failures_skips_and_distinct_fixtures_in_their_defining_module(self):
        module = "tests.harness.test_452_receipts"
        path = self.write_case(module, ("test_ok",))
        with path.open("a", encoding="utf-8") as stream:
            stream.write("""
from tests.harness.dispatch.test_pm_records import ExampleTest as Imported

class OtherFixture(ExampleTest):
    def test_pending(self):
        self.skipTest("missing historical evidence")
""")
        failing = "tests.harness.dispatch.test_state451"
        self.write_case(failing, ("test_failure",), failing=True)
        failure = failing + ".ExampleTest.test_failure"
        pending = module + ".OtherFixture.test_pending"
        expected = {target + ".ExampleTest.test_ok" for target in repository_targets() - {failing}}
        expected.update({module + ".OtherFixture.test_ok", failure, pending})
        self.assertCountEqual(expected, self.listed("current", cases=True))
        self.assertEqual([], self.recorded_cases())
        collected = []
        for index in range(1, 5):
            args = ("current", "--shard", str(index), "4")
            ids = self.listed(*args, cases=True)
            collected.extend(ids)
            result = self.invoke(*args)
            self.assertEqual(1 if failure in ids else 0, result.returncode, result.stderr)
            self.assertEqual(pending in ids, f"SKIP {pending}  missing historical evidence" in result.stderr)
            self.assertCountEqual([name for name in ids if name != pending],
                                  [case["id"] for case in self.recorded_cases()])
            self.case_calls.unlink()
        self.assertCountEqual(expected, collected)

    def test_required_cases_cannot_disappear_or_skip_in_another_shard(self):
        module = "tests.harness.dispatch.test_pm_records"
        case = module + ".ExampleTest.test_ok"
        owner = self.write_case("tests.harness.test_452_receipts", ("test_ok",))
        with owner.open("a") as stream:
            stream.write(f"\nREQUIRED_CASES = ({case!r},)\n")
        path = self.write_case(module, ("test_ok",))
        with path.open("a") as stream:
            stream.write('\nExampleTest.test_ok = unittest.skip("blocked")(ExampleTest.test_ok)\n')
        index = next(n for n in range(1, 5) if case in self.listed("current", "--shard", str(n), "4", cases=True))
        result = self.invoke("current", "--shard", str(index), "4")
        self.assertEqual(1, result.returncode)
        self.assertIn("必测用例未通过：" + case, result.stderr)
        self.write_case(module, ("test_other",))
        result = self.invoke("current", "--shard", "1", "4")
        self.assertEqual(2, result.returncode)
        self.assertIn("必测用例未收集：" + case, result.stderr)

    def test_duplicate_id_in_module_rejected_before_sharding(self):
        module = "tests.harness.dispatch.test_pm_records"
        path = self.write_case(module, ("test_ok",))
        with path.open("a", encoding="utf-8") as stream:
            stream.write("\nDuplicate = ExampleTest\n")
        result = self.invoke("current", "--shard", "1", "4")
        self.assertEqual(2, result.returncode, result.stderr)
        self.assertIn("重复测试 ID：" + module + ".ExampleTest.test_ok", result.stderr)
        self.assertEqual([], self.recorded_cases())

    def test_retired_groups_are_rejected_before_collecting_cases(self):
        for group in ("codex", "claude", "antigravity", "hosts", "central", "service", "tui",
                      "pty", "ci", "legacy-ci"):
            with self.subTest(group=group):
                result = self.invoke(group)
                self.assertEqual(2, result.returncode, result.stdout + result.stderr)
                self.assertIn("未知测试组或节点", result.stderr)
        self.assertEqual([], self.recorded_cases())

    def test_selected_native_javascript_without_node_fails_before_any_case(self):
        # 提供入口真正需要的 Bash/dirname，但不提供 Node；解释器由受控
        # python_runtime 的绝对路径调用，避免测试依赖开发机 PATH 的偶然内容。
        binaries = self.root / "binaries-without-node"
        binaries.mkdir()
        for name in ("bash", "dirname"):
            (binaries / name).symlink_to(shutil.which(name))
        qualified = "tests.native_config.test_plugin_console"
        self.write_case(qualified, ("test_javascript",), class_name="ConsoleJavascriptTest")
        self.environment["PATH"] = str(binaries)
        for target in ("tests.test_plugin_console", qualified):
            with self.subTest(target=target):
                result = self.invoke(target)
                self.assertEqual(2, result.returncode, result.stdout + result.stderr)
                self.assertIn("需要已有 Node", result.stderr)
                self.assertEqual([], self.recorded_cases())

    def test_current_workflow_is_read_only_and_uses_current_gate_and_unique_candidates(self):
        # 只锁定产品和权限边界，不在测试里实现 YAML 解析器或一套发行系统。
        workflow = (PACK / ".github/workflows/release.yml").read_text(encoding="utf-8")
        for fragment in ("  pull_request:", "  push:", "branches: [main, 'codex/plugin-v3-*']",
                         "os: [ubuntu-latest, macos-26-intel]", "python-version: '3.11'",
                         "run: bash scripts/test_workflow.sh --list current",
                         "run: bash scripts/test_workflow.sh current", "    needs: validate",
                         "packaging/build_candidates.py", "command -v node", "overwrite: false",
                         "if-no-files-found: error", "candidate-manifest.json", "SHA256SUMS"):
            self.assertIn(fragment, workflow)
        for forbidden in ("contents: write", "pull_request_target", "workflow_dispatch", "GH_TOKEN",
                          "gh release", "packaging/build_release.py", "windows-latest", "test_workflow.sh ci"):
            self.assertNotIn(forbidden, workflow)
        self.assertIn("actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02", workflow)

    def test_plugin_publication_is_manual_main_only_and_writes_in_one_job(self):
        # 自动验证继续只读；发布必须显式触发、绑定 main 当前 SHA 与成功 push 附件。
        # 静态合同锁定权限/来源边界，publisher 的真实 Git 原子发布另有行为测试。
        workflow = (PACK / ".github/workflows/publish-plugins.yml").read_text(encoding="utf-8")
        for fragment in ("  workflow_dispatch:", "  contents: read", "  actions: read",
                         "cancel-in-progress: false", "    needs: verify-candidate",
                         "ref: ${{ github.sha }}", "persist-credentials: false",
                         'actions/workflows/release.yml/runs', '-f event=push -f status=success',
                         '-f head_sha="$GITHUB_SHA"', 'run["head_branch"] == "main"',
                         'run["conclusion"] == "success"',
                         'run["path"] == ".github/workflows/release.yml"',
                         'run["head_repository"]["full_name"] == repository',
                         '"product-candidate-" + os.environ["GITHUB_SHA"]',
                         'len(matches) != 1', 'matches[0]["expired"]',
                         'artifact.get("digest", "")', 'hashlib.sha256(body).hexdigest()',
                         "packaging/publish_plugin_sources.py", '--source-revision "$GITHUB_SHA"',
                         "--repository Geoege-xll/agent-workflow", "--channel stable --apply"):
            self.assertIn(fragment, workflow)
        self.assertEqual(2, workflow.count("github.ref == 'refs/heads/main'"))
        self.assertEqual(2, workflow.count("github.event_name == 'workflow_dispatch'"))
        self.assertEqual(1, workflow.count("contents: write"))
        before_publish, publish = workflow.split("\n  publish:\n", 1)
        self.assertNotIn("contents: write", before_publish)
        self.assertIn("contents: write", publish)
        for forbidden in ("  push:", "  pull_request:", "pull_request_target", "workflow_run:",
                          "inputs:", "github.event.inputs", "--force", "gh release", "tags: write",
                          "windows-latest", "git push", "packaging/build_candidates.py"):
            self.assertNotIn(forbidden, workflow)

    def publication_python_blocks(self):
        # 直接执行工作流中实际使用的校验块，避免测试复制过滤逻辑后两边一起假绿。
        workflow = (PACK / ".github/workflows/publish-plugins.yml").read_text(encoding="utf-8")
        blocks = re.findall(r"(?ms)^          python3 - <<'PY'\n(.*?)^          PY$", workflow)
        self.assertEqual(3, len(blocks))
        return [textwrap.dedent(block) for block in blocks]

    def invoke_publication_block(self, block, extra_environment=None):
        output = self.root / "publication-output"
        output.unlink(missing_ok=True)
        result = subprocess.run(
            [sys.executable, "-B", "-c", block], cwd=self.root,
            env={**self.environment, "RUNNER_TEMP": str(self.root), "GITHUB_OUTPUT": str(output),
                 "GITHUB_SHA": "a" * 40, "GITHUB_REPOSITORY": "Geoege-xll/agent-workflow",
                 **(extra_environment or {})},
            capture_output=True, text=True, timeout=10,
        )
        return result, output.read_text() if output.exists() else ""

    def test_publication_gate_rejects_unverified_runs_and_selects_latest_exact_source(self):
        block = self.publication_python_blocks()[0]
        valid = {"id": 21, "head_sha": "a" * 40, "head_branch": "main", "event": "push",
                 "status": "completed", "conclusion": "success", "path": ".github/workflows/release.yml",
                 "head_repository": {"full_name": "Geoege-xll/agent-workflow"}}
        path = self.root / "candidate-runs.json"
        # GitHub API 会分页；混入更新但非当前来源的 run 不能越过任何一个来源条件。
        path.write_text(json.dumps([{"workflow_runs": [valid]},
                                    {"workflow_runs": [{**valid, "id": 22},
                                                       {**valid, "id": 99, "event": "pull_request"}]}]))
        result, output = self.invoke_publication_block(block)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("run-id=22\n", output)
        changes = ({"head_sha": "b" * 40}, {"head_branch": "feature"}, {"event": "pull_request"},
                   {"status": "in_progress"}, {"conclusion": "failure"},
                   {"path": ".github/workflows/other.yml"},
                   {"head_repository": {"full_name": "other/repository"}})
        for change in changes:
            with self.subTest(change=change):
                path.write_text(json.dumps([{"workflow_runs": [{**valid, **change}]}]))
                result, output = self.invoke_publication_block(block)
                self.assertNotEqual(0, result.returncode)
                self.assertEqual("", output)

    def test_publication_gate_requires_unique_live_artifact_and_server_digest(self):
        block = self.publication_python_blocks()[1]
        valid = {"id": 123, "name": "product-candidate-" + "a" * 40,
                 "expired": False, "size_in_bytes": 10, "digest": "sha256:" + "c" * 64}
        path = self.root / "candidate-artifacts.json"
        path.write_text(json.dumps([{"artifacts": [valid]}]))
        result, output = self.invoke_publication_block(block)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("artifact-id=123\nartifact-digest=sha256:" + "c" * 64 + "\n", output)
        invalid = ([], [valid, valid], [{**valid, "name": "product-candidate-other"}],
                   [{**valid, "expired": True}], [{**valid, "size_in_bytes": 0}],
                   [{**valid, "digest": ""}], [{**valid, "digest": "sha256:invalid"}])
        for artifacts in invalid:
            with self.subTest(artifacts=artifacts):
                path.write_text(json.dumps([{"artifacts": artifacts}]))
                result, output = self.invoke_publication_block(block)
                self.assertNotEqual(0, result.returncode)
                self.assertEqual("", output)

    def test_publication_download_verifies_server_digest_before_safe_extraction(self):
        block = self.publication_python_blocks()[2]
        archive = self.root / "candidate.zip"
        extracted = self.root / "awf-verified-candidate"
        with zipfile.ZipFile(archive, "w") as stream:
            stream.writestr("workflow/package.zip", b"candidate")
        digest = "sha256:" + hashlib.sha256(archive.read_bytes()).hexdigest()
        result, _ = self.invoke_publication_block(block, {"ARTIFACT_DIGEST": digest})
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(b"candidate", (extracted / "workflow/package.zip").read_bytes())
        shutil.rmtree(extracted)
        result, _ = self.invoke_publication_block(block, {"ARTIFACT_DIGEST": "sha256:" + "0" * 64})
        self.assertNotEqual(0, result.returncode)
        self.assertFalse(extracted.exists())
        # 外层 artifact 即使服务端摘要正确，也不能在 publisher 校验前写出目标目录。
        for name in ("../escaped", "/absolute", "nested/../../escaped", "nested\\escaped"):
            with self.subTest(name=name):
                with zipfile.ZipFile(archive, "w") as stream:
                    stream.writestr(name, b"unsafe")
                digest = "sha256:" + hashlib.sha256(archive.read_bytes()).hexdigest()
                result, _ = self.invoke_publication_block(block, {"ARTIFACT_DIGEST": digest})
                self.assertNotEqual(0, result.returncode)
                self.assertFalse(extracted.exists())
                self.assertFalse((self.root / "escaped").exists())
        with zipfile.ZipFile(archive, "w") as stream:
            link = zipfile.ZipInfo("symlink")
            link.create_system = 3
            link.external_attr = 0o120777 << 16
            stream.writestr(link, "../escaped")
        digest = "sha256:" + hashlib.sha256(archive.read_bytes()).hexdigest()
        result, _ = self.invoke_publication_block(block, {"ARTIFACT_DIGEST": digest})
        self.assertNotEqual(0, result.returncode)
        self.assertFalse(extracted.exists())

    def test_packaging_group_covers_remote_publication_contract(self):
        listed = self.invoke("--list", "packaging", entry=PACK / "scripts/test_workflow.sh")
        self.assertEqual(0, listed.returncode, listed.stdout + listed.stderr)
        self.assertEqual(1, listed.stdout.splitlines().count("tests.packaging.test_plugin_source_publication"))

    def test_explicit_method_runs_only_that_case(self):
        module = "tests.packaging.test_plugin_delivery"
        self.write_case(module, ("test_one", "test_two"))
        method = module + ".ExampleTest.test_two"
        legacy = "tests.test_plugin_delivery.ExampleTest.test_two"
        result = self.invoke(legacy, method)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertEqual([method], [row["id"] for row in self.recorded_cases()])

    def test_moved_classes_resolve_and_validate_before_execution(self):
        module = "tests.packaging.test_plugin_delivery"
        self.write_case(module, ("test_one", "test_two"))
        qualified = module + ".ExampleTest"
        legacy = "tests.test_plugin_delivery.ExampleTest"

        rejected = self.invoke(qualified, legacy + ".test_missing")
        self.assertEqual(2, rejected.returncode, rejected.stdout + rejected.stderr)
        self.assertIn("未知测试方法", rejected.stderr)
        self.assertEqual([], self.recorded_cases())

        listed = self.invoke("--list", legacy, qualified, legacy + ".test_one")
        self.assertEqual(0, listed.returncode, listed.stderr)
        self.assertEqual([qualified], listed.stdout.splitlines())
        result = self.invoke(legacy, qualified, legacy + ".test_one")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertEqual([qualified + ".test_one", qualified + ".test_two"],
                         [row["id"] for row in self.recorded_cases()])

    def test_nested_harness_selectors_resolve_each_node_once(self):
        modules = (
            "tests.harness.dispatch.test_session_flow",
            "tests.harness.qa.test_qa_rule_routing",
            "tests.harness.qa.test_session_delivery",
            "tests.harness.project.test_profile_context",
            "tests.harness.project.test_project_discovery",
            "tests.harness.project.test_project_id_initialization",
            "tests.harness.dispatch.test_session_native",
            "tests.harness.dispatch.test_session_pm",
            "tests.harness.delivery.test_native_usage",
            "tests.harness.hosts.test_antigravity_dispatch_receipt",
            "tests.harness.runtime.test_selected_skills",
            "tests.harness.contracts.test_pm_dispatch_contract",
            "tests.harness.integration.test_reuse_metrics",
        )
        names = []
        for module in modules:
            basename = module.rsplit(".", 1)[1]
            names.extend(("tests." + basename, "tests.harness." + basename, module))
            self.write_case(module, ("test_one", "test_two"))
        for suffix, methods in (("", ("test_one", "test_two")),
                                (".ExampleTest", ("test_one", "test_two")),
                                (".ExampleTest.test_two", ("test_two",))):
            with self.subTest(suffix=suffix):
                nodes = [name + suffix for name in names]
                listed = self.invoke("--list", *nodes)
                self.assertEqual(0, listed.returncode, listed.stderr)
                self.assertEqual([module + suffix for module in modules], listed.stdout.splitlines())
                result = self.invoke(*nodes)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual([module + ".ExampleTest." + method for module in modules for method in methods],
                                 [row["id"] for row in self.recorded_cases()])
                self.case_calls.unlink()

        for name in names:
            result = self.invoke(*modules, name + ".ExampleTest.test_missing")
            self.assertEqual(2, result.returncode, result.stderr)
            self.assertIn("未知测试方法", result.stderr)
            self.assertEqual([], self.recorded_cases())

    def test_physical_source_root_and_existing_runtime_flags_from_other_cwd(self):
        alias = self.root / "source alias"
        alias.symlink_to(self.source, target_is_directory=True)
        target = "tests.test_plugin_delivery.ExampleTest.test_ok"
        result = self.invoke(target, entry=alias / "scripts/test_workflow.sh")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        invocation = self.runtime_calls.read_bytes().decode().split("\0")[:-1]
        self.assertEqual([str(self.source), "-B", "-X", "utf8", "-", target], invocation)
        [case] = self.recorded_cases()
        self.assertEqual(str(self.source), case["cwd"])
        self.assertEqual(sys.executable, case["python"])
        self.assertTrue(case["no_bytecode"])
        self.assertEqual(1, case["utf8"])
        self.assertEqual([], list(self.source.rglob("*.pyc")))

    def test_unittest_failure_is_nonzero_and_runs_once(self):
        self.write_case("tests.test_runner_failure", ("test_failure",), failing=True)
        result = self.invoke("tests.test_runner_failure")
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertIn("FAILED (failures=1)", result.stderr)
        self.assertIn("受控 unittest 失败", result.stderr)
        self.assertEqual(1, len(self.recorded_cases()))

    def test_runtime_failure_exit_status_is_preserved(self):
        (self.source / "lib/python_runtime.sh").write_text("exit 23\n", encoding="utf-8")
        result = self.invoke("plugin")
        self.assertEqual(23, result.returncode, result.stdout + result.stderr)
        self.assertEqual([], self.recorded_cases())

    def test_full_is_explicit_and_lists_each_existing_module_once(self):
        added = ("tests.documents.test_new_module", "tests.other.test_outside",
                 "tests.harness.dispatch.extra.test_unlisted")
        for target in added:
            self.write_case(target, ("test_ok",))
        expected = sorted(repository_targets(self.source), key=lambda target: (target.rsplit(".", 1)[-1], target))
        self.assertEqual(expected, self.listed("full", "plugin"))
        self.assertEqual(list(added), self.listed(*added))
        result = self.invoke("current", "--shard", "1", "4")
        self.assertEqual(2, result.returncode, result.stderr)
        self.assertIn("未归组", result.stderr)
        for target in added:
            self.assertIn(target, result.stderr)
        self.assertEqual([], self.recorded_cases())

    def test_discovery_excludes_fixture_trees_and_linked_test_files(self):
        hidden = ("tests.prototype.fixtures.test_data", "tests.harness.fixtures.test_fixture",
                  "tests.harness.fixtures.project.tests.test_example")
        for target in hidden:
            self.write_case(target, ("test_ok",))
        source = self.source / "tests/harness/fixtures/test_fixture.py"
        (self.source / "tests/prototype/test_link.py").symlink_to(source)
        excluded = (*hidden, "tests.prototype.test_link")

        for group in ("full", "current"):
            self.assertCountEqual(repository_targets(), self.listed(group))
        for target in (*excluded, "tests.test_example", "tests.test_link", "tests.harness.test_fixture"):
            with self.subTest(target=target):
                result = self.invoke("prototype", target)
                self.assertEqual(2, result.returncode, result.stdout + result.stderr)
        self.assertEqual([], self.recorded_cases())

    def test_discovery_excludes_linked_workflow_directories_at_either_level(self):
        module = "tests.harness.dispatch.test_session_flow"
        for relative in ("harness/dispatch", "harness"):
            with self.subTest(relative=relative):
                directory = self.source / "tests" / relative
                real = directory.rename(self.root / "linked-package")
                directory.symlink_to(real, target_is_directory=True)
                listed = self.invoke("--list", "full")
                self.assertEqual(0, listed.returncode, listed.stderr)
                self.assertNotIn(module, listed.stdout.splitlines())
                for selector in (module, "tests.workflow.dispatch.test_session_flow",
                                 "tests.workflow.test_session_flow", "tests.test_session_flow"):
                    rejected = self.invoke("plans", selector)
                    self.assertEqual(2, rejected.returncode, rejected.stderr)
                    self.assertEqual([], self.recorded_cases())
                directory.unlink()
                real.rename(directory)

    def test_same_name_in_two_directories_requires_qualified_selector(self):
        modules = ("tests.documents.test_same", "tests.harness.dispatch.test_same")
        for module in modules:
            self.write_case(module, ("test_ok",))
        harness_alias = "tests.harness.test_same"
        listed = self.invoke("--list", harness_alias)
        self.assertEqual(0, listed.returncode, listed.stderr)
        self.assertEqual([modules[1]], listed.stdout.splitlines())

        modules += ("tests.harness.qa.test_same",)
        self.write_case(modules[-1], ("test_ok",))
        self.assertCountEqual(repository_targets(self.source), self.listed("full"))
        rejected = self.invoke("--list", "current")
        self.assertEqual(2, rejected.returncode, rejected.stderr)
        for module in modules:
            self.assertIn(module, rejected.stderr)
        for ambiguous in ("tests.test_same", harness_alias):
            rejected = self.invoke(*modules, ambiguous)
            self.assertEqual(2, rejected.returncode, rejected.stdout + rejected.stderr)
            self.assertIn("名称有歧义", rejected.stderr)
            self.assertEqual([], self.recorded_cases())

        for removed in ("tests.workflow.dispatch.test_same", "tests.workflow.test_same.ExampleTest.test_ok"):
            result = self.invoke(*modules, removed)
            self.assertEqual(2, result.returncode, result.stdout + result.stderr)
            self.assertEqual([], self.recorded_cases())
        result = self.invoke(*modules, modules[1])
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertEqual([module + ".ExampleTest.test_ok" for module in modules],
                         [row["id"] for row in self.recorded_cases()])

    def test_same_basename_cannot_replace_a_missing_registered_module(self):
        original = self.source / "tests/harness/test_452_receipts.py"
        original.rename(original.parent / "dispatch" / original.name)
        self.assertEqual(["tests.harness.dispatch.test_452_receipts"], self.listed("tests.test_452_receipts"))
        rejected = self.invoke("plugin")
        self.assertEqual(2, rejected.returncode, rejected.stderr)
        self.assertIn("已登记测试模块缺失：tests.harness.test_452_receipts", rejected.stderr)
        self.assertEqual([], self.recorded_cases())

    def test_prototype_entry_runs_the_prototype_group(self):
        entry = PACK / "scripts/test_workflow.sh"
        ids = self.listed("prototype", cases=True, entry=entry)
        for case in (
            "test_prototype_compatibility_452.PrototypeCompatibility.test_rc8_legacy_and_current_reopen_preserve_anonymous_node_draft",
            "test_prototype_compatibility_452.PrototypeCompatibility.test_reopen_real_service_after_tool_migration_and_revision",
            "test_prototype_file_entry.PrototypeFileEntryTest.test_historical_mount_is_diagnosed_without_reading_or_rewriting_its_root",
        ):
            self.assertEqual(1, ids.count("tests.prototype." + case), case)
        result = self.invoke(entry=self.source / "scripts/test_prototype.sh")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        targets = [row["id"].rsplit(".", 2)[0] for row in self.recorded_cases()]
        self.assertCountEqual(self.listed("prototype", entry=entry), targets)

    def test_real_existing_node_runs_through_repository_entry(self):
        # 受控夹具只能证明调度边界；另经真实入口执行既有生产消费者，证明当前
        # 源根、真实 python_runtime.sh 和 unittest 节点能一起运行，而非仅录制 mock。
        target = "tests.test_qa_rule_routing.QaRuleRoutingTest.test_read_only_routes_reach_original_applicable_rules"
        result = self.invoke(target, entry=PACK / "scripts/test_workflow.sh")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("Ran 1 test", result.stderr)
        self.assertIn("OK", result.stderr)


if __name__ == "__main__":
    unittest.main()
