"""运行时选择和宿主工作副本隔离的行为回归，只操作临时项目。"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from lib.project.project_discovery import DiscoveryOverrides, ModuleOverride, discover_project


PACK = Path(__file__).resolve().parents[3]


class PythonRuntimeSelectionTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="workflow-python-runtime-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.environment = dict(os.environ)
        for key in ("AGENT_WORKFLOW_PYTHON", "HOMEBREW_PREFIX", "BASH_ENV"):
            self.environment.pop(key, None)
        self.environment["PYTHONDONTWRITEBYTECODE"] = "1"
        self.environment["PATH"] = str(self.bin)
        self.calls = self.root / "calls"

    def interpreter(self, name: str | Path, *, supported: bool = True) -> Path:
        # 旧解释器桩明确拒绝版本探测；有效桩交给当前测试解释器执行真实 Python，
        # 因而这里验证选择结果及参数转发，而不是检查脚本是否包含某个版本字符串。
        target = self.bin / name
        target.parent.mkdir(parents=True, exist_ok=True)
        body = ("exec " + shlex.quote(sys.executable) + ' "$@"\n') if supported else "exit 1\n"
        target.write_text("#!/bin/sh\n" + body, encoding="utf-8")
        target.chmod(0o755)
        return target

    def simulated_python(self, name: str | Path, version: tuple[int, int, int]) -> Path:
        # 仅为 -c 用例模拟不同解释器。执行选择器给出的真实探针，文件名不决定报告的版本。
        target = self.interpreter(name)
        probe = (
            f"import sys\nsys.version_info = {version!r}\n"
            "sys.hexversion = int.from_bytes(bytes((*sys.version_info, 0xf0)), 'big')\n"
            "exec(sys.argv[-1])\n"
        )
        target.write_text(
            "#!/bin/sh\n"
            f'printf "%s\\n" "$0" >> {shlex.quote(str(self.calls))}\n'
            f'exec {shlex.quote(sys.executable)} -I -S -B -c {shlex.quote(probe)} "$@"\n',
            encoding="utf-8",
        )
        return target

    def run_runtime(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["/bin/bash", str(PACK / "lib/python_runtime.sh"), *arguments],
            cwd=self.root, env=self.environment, text=True, capture_output=True, check=False,
        )

    def test_old_default_falls_back_to_supported_versioned_python(self) -> None:
        self.interpreter("python3", supported=False)
        self.interpreter("python3.11", supported=True)
        result = self.run_runtime("-c", "import sys; print(sys.argv[1])", "参数含 空格")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("参数含 空格\n", result.stdout)

    def test_supported_default_does_not_need_a_versioned_binary(self) -> None:
        self.interpreter("python3", supported=True)
        result = self.run_runtime("-c", "print('selected')")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("selected\n", result.stdout)

    def test_newest_actual_version_wins_and_aliases_are_probed_once(self) -> None:
        default = self.simulated_python("python3", (3, 11, 9))
        latest = self.simulated_python("python3.14", (3, 14, 10))
        older = self.simulated_python("python3.19", (3, 14, 2))
        (self.bin / "python3.15").symlink_to(latest)
        self.environment["PATH"] = f"{self.bin}:{self.bin}"
        result = self.run_runtime("-c", "import os; print(os.environ['AGENT_WORKFLOW_PYTHON'])")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(str(latest) + "\n", result.stdout)
        self.assertCountEqual(self.calls.read_text().splitlines(), map(str, (default, latest, older, latest)))

    def test_homebrew_prefix_and_unlinked_future_versions(self) -> None:
        self.interpreter("python3", supported=False)
        for hint, location in (
            ("env", "bin/python3.17"),
            ("brew", "opt/python@3.16/bin/python3.16"),
            ("env", "opt/python/libexec/bin/python3"),
        ):
            with self.subTest(hint=hint, location=location):
                prefix = self.root / ("Homebrew " + location.split("/")[-1])
                target = self.interpreter(prefix / location)
                self.environment.pop("HOMEBREW_PREFIX", None)
                self.environment["PATH"] = str(self.bin)
                if hint == "env":
                    self.environment["HOMEBREW_PREFIX"] = str(prefix)
                else:
                    # 只用 brew 的实际位置定位前缀，不能执行 PATH 中的包管理命令。
                    self.simulated_python(prefix / "bin/brew", (3, 17, 0))
                    self.environment["PATH"] += ":" + str(prefix / "bin")
                result = self.run_runtime("-c", "import os; print(os.environ['AGENT_WORKFLOW_PYTHON'])")
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual(str(target) + "\n", result.stdout)
                self.assertFalse(self.calls.exists())

    def test_automatic_selection_ignores_shell_functions_relative_path_and_non_python_names(self) -> None:
        for target in (self.root / "python3", self.root / "relative/python3.16", self.root / "broken/python3.18",
                       self.bin / "python3.18-config", self.bin / "python3.17;false"):
            self.simulated_python(target, (3, 18, 0))
        selected = self.interpreter("python3.15")
        self.environment["PATH"] = f"::.:relative:{self.root}/b*n:{self.bin}"
        result = subprocess.run(
            ["/bin/bash", "-c",
             'set -euf -o pipefail; shopt -s failglob; python3() { exit 9; }; type() { exit 9; }; '
             'source "$1"; workflow_select_python; shopt -q failglob; [[ $- == *f* ]]; '
             'cd /; "$AGENT_WORKFLOW_PYTHON" -c "import os; print(os.environ[\'AGENT_WORKFLOW_PYTHON\'])"',
             "source-test", str(PACK / "lib/python_runtime.sh")],
            cwd=self.root, env=self.environment, text=True, capture_output=True, check=False,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(str(selected) + "\n", result.stdout)
        self.assertFalse(self.calls.exists())

    def test_isolated_probe_and_cli_preserve_stdin_and_working_directory(self) -> None:
        self.interpreter("python3")
        (self.root / "sitecustomize.py").write_text("open('unexpected', 'w').close()\n")
        self.environment["PYTHONPATH"] = str(self.root)
        for path in ("lib/python_runtime.sh", "scripts/python_runtime.sh"):
            with self.subTest(path=path):
                result = subprocess.run(
                    ["/bin/bash", str(PACK / path), "-I", "-S", "-B", "-X", "utf8", "-c",
                     "import os, sys; f=sys.flags; print(f.isolated, f.no_site, f.dont_write_bytecode, "
                     "f.utf8_mode, os.getcwd(), input())"],
                    cwd=self.root, env=self.environment, input="中文 输入\n", text=True, capture_output=True,
                )
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual(f"1 1 1 1 {self.root} 中文 输入\n", result.stdout)
                self.assertFalse((self.root / "unexpected").exists())

    def test_direct_cli_imports_do_not_create_bytecode_artifacts(self) -> None:
        self.interpreter("python3", supported=True)
        self.environment.pop("PYTHONDONTWRITEBYTECODE", None)
        (self.root / "local_dependency.py").write_text("value = 7\n")
        script = self.root / "inspect.py"
        script.write_text("import local_dependency\nprint(local_dependency.value)\n")
        result = self.run_runtime(str(script))
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("7\n", result.stdout)
        self.assertFalse((self.root / "__pycache__").exists())

    def test_explicit_runtime_with_spaces_is_preserved(self) -> None:
        target = self.interpreter("python with spaces", supported=True)
        self.simulated_python("python3", (3, 19, 0))
        self.environment["AGENT_WORKFLOW_PYTHON"] = str(target)
        result = self.run_runtime("-c", "print('explicit')")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("explicit\n", result.stdout)
        self.assertFalse(self.calls.exists())

    def test_explicit_command_resolves_only_the_named_file_without_shell_overrides(self) -> None:
        selected = self.interpreter("python3")
        other = self.simulated_python("python3.18", (3, 18, 0))
        self.environment["AGENT_WORKFLOW_PYTHON"] = "python3"
        result = subprocess.run(
            ["/bin/bash", "-c",
             'python3() { exit 9; }; type() { exit 9; }; hash -p "$2" python3; '
             'source "$1" && workflow_select_python && echo "$AGENT_WORKFLOW_PYTHON"',
             "source-test", str(PACK / "lib/python_runtime.sh"), str(other)],
            cwd=self.root, env=self.environment, text=True, capture_output=True, check=False,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(str(selected) + "\n", result.stdout)
        self.assertFalse(self.calls.exists())

    def test_unsupported_explicit_runtime_does_not_silently_fall_back(self) -> None:
        self.interpreter("python3")
        for target in (self.root / "missing", self.bin, self.interpreter("failed", supported=False),
                       self.simulated_python("old", (3, 10, 16)), "/usr/bin/true"):
            with self.subTest(target=target):
                self.environment["AGENT_WORKFLOW_PYTHON"] = str(target)
                result = self.run_runtime("-c", "print('must not run')")
                self.assertEqual(2, result.returncode)
                self.assertIn("Python >= 3.11", result.stderr)
                self.assertEqual("", result.stdout)

    def test_relative_explicit_runtime_is_fixed_before_child_changes_directory(self) -> None:
        target = self.interpreter("relative-python", supported=True)
        self.environment["AGENT_WORKFLOW_PYTHON"] = os.path.relpath(target, PACK)
        result = subprocess.run(
            ["/bin/bash", "-c", 'source lib/python_runtime.sh && workflow_select_python && cd / && "$AGENT_WORKFLOW_PYTHON" -c "print(42)"'],
            cwd=PACK, env={**self.environment, "PATH": self.environment["PATH"] + ":/usr/bin:/bin"},
            text=True, capture_output=True, check=False,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("42\n", result.stdout)

    def test_no_supported_runtime_fails_without_executing_the_command(self) -> None:
        self.interpreter("python3", supported=False)
        result = self.run_runtime("-c", "print('must not run')")
        self.assertEqual(2, result.returncode)
        self.assertIn("Python >= 3.11", result.stderr)
        self.assertEqual("", result.stdout)

    def test_utf8_inline_helper_uses_supported_runtime_in_an_ascii_locale(self) -> None:
        self.interpreter("python3", supported=False)
        self.interpreter("python3.11", supported=True)
        # 故意关闭环境隐式 UTF-8：验证规则给出的进程级参数确实生效，
        # 中文内联源码、含空格路径与文件内容均能往返，且不修改父进程环境。
        self.environment.update(LC_ALL="C", PYTHONCOERCECLOCALE="0", PYTHONUTF8="0")
        parent_environment = dict(os.environ)
        output = self.root / "任务 graph.json"
        helper = (
            "import json, sys\nfrom pathlib import Path\n"
            "path = Path(sys.argv[1])\n"
            "path.write_text(json.dumps({'说明': '中文任务'}, ensure_ascii=False), encoding='utf-8')\n"
            "assert json.loads(path.read_text(encoding='utf-8'))['说明'] == '中文任务'\n"
            "print(sys.flags.utf8_mode)\n"
        )
        result = subprocess.run(
            ["/bin/bash", str(PACK / "lib/python_runtime.sh"), "-X", "utf8", "-", str(output)],
            input=helper.encode("utf-8"), env=self.environment, capture_output=True, check=False,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(b"1\n", result.stdout)
        self.assertEqual({"说明": "中文任务"}, json.loads(output.read_text(encoding="utf-8")))
        self.assertEqual(parent_environment, dict(os.environ))

    def documented_scheduler(self, stage: str = "ready") -> str:
        # 直接执行派发文档中的示例，避免另写一份正确脚本、却漏掉文档示例回归。
        # 正式发布的插件从物理包执行。一次夹具只构建一份；每次调用仍重新校验来源。
        from tests.harness.dispatch.package_fixtures import plugin_fixture
        if not hasattr(self, "installed"):
            self.installed = plugin_fixture(self.root)
            # 宿主数据目录独立于项目和插件，避免读取开发机的运行时选择。
            data = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
            self.environment["PLUGIN_DATA"] = str(data / "codex-data")
        # run-verification 会导出外层插件根。示例子进程必须核验自己的物理夹具，
        # 不继承外层包的身份，也不改变验证器及真实插件的来源检查。
        self.environment["AGENT_WORKFLOW_PLUGIN_ROOT"] = str(self.installed)
        # 调度场景只借用系统目录里的 Bash 和 Git，解释器固定为当前测试提供的入口。
        self.environment["AGENT_WORKFLOW_PYTHON"] = str(self.bin / "python3")
        self.environment["PATH"] = str(self.bin) + ":/usr/bin:/bin"
        self.environment["workflow_graph"] = str(self.root / "当前 graph.json")
        body = (PACK / "platforms/shared/skills/xy-workflow/references/dispatch.md").read_text(
            encoding="utf-8"
        )
        examples = [block for block in re.findall(r"```bash\n(.*?)```", body, re.DOTALL)
                    if "task_graph_cli.py validate" in block and "&&" in block and "workflow_graph" in block]
        self.assertEqual(1, len(examples), "应有一个可复用的受保护调度示例")
        return examples[0].replace("<plugin-root>", str(self.installed)).replace("<absolute-project>", str(self.root)).replace("task_graph_cli.py ready", f"task_graph_cli.py {stage}")

    def run_scheduler_example(self, command: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["/bin/bash", "-c", command], cwd=self.root, env=self.environment,
            text=True, capture_output=True, check=False,
        )

    def test_failed_producer_does_not_validate_a_stale_snapshot(self) -> None:
        self.interpreter("python3", supported=True)
        command = self.documented_scheduler()
        graph = Path(self.environment["workflow_graph"])
        graph.write_text("stale snapshot", encoding="utf-8")
        # 文件存在不能替代生成成功；若校验误执行，会产生额外错误并覆盖退出码。
        producer = "bash " + shlex.quote(str(self.installed / "lib/python_runtime.sh")) + " -X utf8 -c 'raise SystemExit(7)'"
        result = self.run_scheduler_example(producer + " &&\n" + command)
        self.assertEqual(7, result.returncode, result.stdout + result.stderr)
        self.assertEqual("", result.stdout + result.stderr)
        self.assertEqual("stale snapshot", graph.read_text(encoding="utf-8"))

    def test_missing_or_invalid_snapshot_never_runs_a_second_query(self) -> None:
        self.interpreter("python3", supported=True)
        for stage in ("ready", "qa-ready"):
            for content in (None, "{broken JSON"):
                with self.subTest(stage=stage, content=content):
                    command = self.documented_scheduler(stage)
                    graph = Path(self.environment["workflow_graph"])
                    if content is None:
                        graph.unlink(missing_ok=True)
                    else:
                        graph.write_text(content, encoding="utf-8")
                    result = self.run_scheduler_example(command)
                    self.assertEqual(2, result.returncode, result.stdout + result.stderr)
                    self.assertEqual("", result.stdout)
                    self.assertEqual(1, result.stderr.count("cannot read task graph JSON"))

    def test_documented_chain_queries_only_the_current_stage_after_validation(self) -> None:
        self.interpreter("python3", supported=True)
        # 只读任务无需生产规范合同，用最小合法图隔离命令依赖语义；不伪造 Writer。
        # 禁用隐式 UTF-8，并让任务 ID 真的包含中文，覆盖 CLI 输出而非仅内联生成。
        self.environment.update(LC_ALL="C", PYTHONCOERCECLOCALE="0", PYTHONUTF8="0")
        from tests.harness.task_graph.test_scheduler_boundaries import v2_graph
        payload = v2_graph({
            "tasks": [{"id": "中文任务", "request_id": "req-helper", "task_type": "read_only",
                       "owned_paths": [], "state": "DECLARED", "depends_on": [], "blocks": [],
                       "gates": [], "semantic_locks": []}],
            "request_id": "req-helper", "capacity": 1, "approved_gates": [],
            "active_paths": [], "active_semantic_locks": [],
        })
        for stage in ("ready", "qa-ready"):
            with self.subTest(stage=stage):
                command = self.documented_scheduler(stage)
                graph = Path(self.environment["workflow_graph"])
                graph.write_text(json.dumps(payload), encoding="utf-8")
                result = self.run_scheduler_example(command)
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)
                outputs = [json.loads(line) for line in result.stdout.splitlines()]
                self.assertEqual(2, len(outputs), outputs)
                self.assertEqual({"status": "valid"}, outputs[0])
                expected = {"ready": ["中文任务"]} if stage == "ready" else {
                    "qa_ready": False, "request_id": "req-helper"}
                self.assertEqual(expected, outputs[1])

    def test_documented_diagnostic_resolves_an_existing_runtime_without_path_guesses(self) -> None:
        self.interpreter("python3", supported=False)
        self.interpreter("python3.11", supported=True)
        self.documented_scheduler()
        # 调度示例夹具会加入系统目录来提供 Git 等工具。诊断命令只需要从 PATH 找到 Bash，
        # 因此单独提供 Bash 并隔离系统目录，确保版本回退只在本用例控制的 Python 候选中进行。
        (self.bin / "bash").symlink_to("/bin/bash")
        self.environment.pop("AGENT_WORKFLOW_PYTHON")
        self.environment["PATH"] = str(self.bin)
        body = (PACK / "platforms/shared/skills/xy-workflow/references/dispatch.md").read_text(
            encoding="utf-8"
        )
        diagnostic = next(block for block in re.findall(r"```bash\n(.*?)```", body, re.DOTALL)
                          if "print(sys.executable)" in block)
        result = self.run_scheduler_example(diagnostic.replace("<plugin-root>", str(self.installed)))
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertEqual(str(Path(sys.executable)) + "\n", result.stdout)



class HostWorkspaceDiscoveryTest(unittest.TestCase):
    def test_explicit_role_override_remains_available_without_scanning_host_files(self) -> None:
        with tempfile.TemporaryDirectory(prefix="workflow-host-override-") as temporary:
            project = Path(temporary)
            exceptional = project / ".agents" / "intentional-module"
            exceptional.mkdir(parents=True)
            (exceptional / "package.json").write_text("not valid JSON")
            # 明确路由是用户给定的独立事实，不等于授权重新扫描宿主目录或推断命令。
            profile = discover_project(project, DiscoveryOverrides(module_roles=(
                ModuleOverride(".agents/intentional-module", "xy-backend"),
            )))
            self.assertEqual([".agents/intentional-module"], [module.root for module in profile.modules])
            self.assertEqual((), profile.modules[0].verification_commands)

    def test_root_and_nested_host_copies_are_not_business_modules(self) -> None:
        with tempfile.TemporaryDirectory(prefix="workflow-host-discovery-") as temporary:
            project = Path(temporary)
            (project / "app").mkdir()
            (project / "app/package.json").write_text('{"dependencies":{"react":"19"}}')
            # 每个副本都包含真实可识别的业务清单；无效 JSON 还验证扫描器确实没有
            # 进入宿主管理目录，而不是先读取文件、再从最终模块列表中过滤。
            for host in (".claude", ".codex", ".agents", ".backups", ".recovery", ".runtime", ".local", ".pnpm-store"):
                for prefix in (project, project / "app"):
                    copied = prefix / host / "worktrees" / "unfinished"
                    copied.mkdir(parents=True)
                    (copied / "go.mod").write_text("module example.test/copy\n")
                    (copied / "package.json").write_text("not valid JSON")
            profile = discover_project(project)
            self.assertEqual(["app"], [module.root for module in profile.modules])
