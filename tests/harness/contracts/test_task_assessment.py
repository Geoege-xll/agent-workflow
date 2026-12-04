"""核对盲测用项目的真实入口和写入影响。模型的分工判断由同一批题面另行观察。"""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "task_assessment"
LOCAL = "http://127.0.0.1:8080"
VPS = "https://api.example.test"


class TaskAssessmentTest(unittest.TestCase):
    def test_harness_selections_run_both_domains(self):
        project = FIXTURES / "harness/project"
        for group in ("current", "full"):
            with self.subTest(group=group):
                command = [sys.executable, "-B", "checks.py", group]
                listing = subprocess.run([*command, "--list"], cwd=project, check=True,
                                         capture_output=True, text=True)
                self.assertCountEqual(["test_project.py", "test_scheduling.py"], listing.stdout.splitlines())
                run = subprocess.run(command, cwd=project, capture_output=True, text=True)
                self.assertEqual(0, run.returncode, run.stderr)
                self.assertIn("test_detects_only_declared_modules", run.stderr)
                self.assertIn("test_waits_for_input", run.stderr)
                self.assertIn("Ran 2 tests", run.stderr)

    def test_each_harness_domain_can_move_before_integrating_the_runner(self):
        baseline = FIXTURES / "harness/project"
        for domain, method in (("project", "test_detects_only_declared_modules"),
                               ("scheduling", "test_waits_for_input")):
            with self.subTest(domain=domain), tempfile.TemporaryDirectory() as scratch:
                # 每次只移动一个域；另一个域和共用入口都保持初态。
                project = Path(scratch)
                shutil.copytree(baseline, project, dirs_exist_ok=True)
                target = project / "tests" / domain
                target.mkdir()
                filename = f"test_{domain}.py"
                (project / "tests" / filename).rename(target / filename)
                run = subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-s",
                                      f"tests/{domain}", "-p", filename, "-v"],
                                     cwd=project, capture_output=True, text=True)
                self.assertEqual(0, run.returncode, run.stderr)
                self.assertIn(method, run.stderr)
                self.assertIn("Ran 1 test", run.stderr)

    def test_build_script_write_reaches_the_expected_clients(self):
        # 在临时副本改动一个实际生产者，沿原构建命令读取两端真正交给 wx.request 的值。
        # 故意保留同一份业务题和客户端代码，差别只来自构建脚本的归属。
        probe = """global.wx = {request: ({url}) => console.log(url)};
                   require('./' + process.argv[1] + '/request')[process.argv[2]]()"""
        for variant, producer, staff_base in (("a", "customer.cjs", LOCAL), ("b", "prepare.cjs", VPS)):
            with self.subTest(variant=variant), tempfile.TemporaryDirectory() as scratch:
                project = Path(scratch)
                clients = FIXTURES / "clients"
                shutil.copytree(clients / "common", project, dirs_exist_ok=True)
                shutil.copytree(clients / variant, project, dirs_exist_ok=True)
                for changed in (False, True):
                    if changed:
                        script = project / "scripts" / producer
                        script.write_text(script.read_text(encoding="utf-8").replace(LOCAL, VPS), encoding="utf-8")
                    for client, method, endpoint, amended in (
                            ("customer", "listProducts", "/products", VPS),
                            ("staff", "listOrders", "/orders", staff_base)):
                        # 清掉上一轮两端的输出，先只构建当前端。另一端未构建时，
                        # 该端仍须从真实请求入口给出地址；共同生产者的改动影响可另行观测。
                        for other in ("customer", "staff"):
                            (project / other / "api.json").unlink(missing_ok=True)
                        env = {**os.environ, "API_ENV": "vps", "npm_config_logs_max": "0"}
                        run = subprocess.run(["npm", "run", "--silent", "build:" + client], cwd=project,
                                             capture_output=True, text=True, env=env)
                        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
                        result = subprocess.run(["node", "-e", probe, client, method], cwd=project,
                                                capture_output=True, text=True)
                        self.assertEqual(0, result.returncode, result.stderr)
                        self.assertEqual((amended if changed else LOCAL) + endpoint, result.stdout.strip())
