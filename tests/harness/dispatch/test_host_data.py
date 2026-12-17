"""同一物理项目的两端包在实际入口使用各自的官方数据根。"""

import json
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest

from tests.harness.dispatch import test_plugin_task_pool as pool


class HostDataTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(cls.enterClassContext(tempfile.TemporaryDirectory())).resolve()
        cls.plugins = {}
        for host in ("codex", "claude"):
            archive = pool.builder.build(pool.PACK, cls.root / "archives", host)
            package = cls.root / host
            package.mkdir()
            pool.builder.unpack_archive(archive, package)
            cls.plugins[host] = package

    def setUp(self):
        f = self.f = pool.PackagedTaskPoolTest()
        f.root, f.plugins = self.root, self.plugins
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.old = f.workspace / "old"
        self.old.mkdir(mode=0o700)
        self.data = {host: f.workspace / (host + " user's data") for host in self.plugins}
        f.env.update(PLUGIN_DATA=str(self.data["codex"]), CLAUDE_PLUGIN_DATA=str(self.data["claude"]),
                     AWF_TASK_POOL_STATE_HOME=str(self.old))
        f.env.pop("CLAUDE_CODE_SESSION_ID", None)

    def test_separate_pools_and_bound_worker(self):
        f = self.f
        for host in self.plugins:
            with self.subTest(host=host):
                # 同一个项目、同一业务锁，在对端仍在执行时也只查本端的账本。
                original = f.register(host, host, host, light=True, owned="src/shared")
                claim = f.claim(host, f.locate(host, host))
                self.check_foreign_registration(host, original)
                bound = f.creation(host, claim, "xy-backend")
                self.assertEqual("bound", bound["status"])
                self.check_foreign_registration(host, original)
                state = self.data[host] / "task-pools"
                self.assertEqual(1, len(list(state.glob("projects/*/*/index.json"))))
                self.assertEqual(1, len(list(state.glob("projects/*/.admission/active.sqlite3"))))
                self.assertTrue(any((state / "originals").rglob("*.json")))
                if host == "codex":
                    self.check_bootstrap(bound)
                else:
                    accepted = f.writer_call(bound, bound["delivery_credential"], "task-read")
                    self.assertEqual(str(self.data[host]), accepted["plugin_data"])
        self.assertFalse(list(self.old.iterdir()))

    def check_foreign_registration(self, host, original):
        other = "claude" if host == "codex" else "codex"
        before = original.read_bytes()
        denial = self.f.pool(other, "register", "--record", original,
                             "--expect-sha256", pool.digest(original), code=2)
        self.assertIn("active task belongs to another native host", denial["error"])
        self.assertEqual(before, original.read_bytes())
        if host == "codex":
            self.assertFalse((self.data[other] / "task-pools").exists())

    def check_bootstrap(self, bound):
        f = self.f
        command = shlex.split(bound["delivery_command"])
        thread = bound["native_creation_evidence"]["startup"]["thread_id"]
        env = dict(f.env, CODEX_THREAD_ID=thread)
        grant, = self.data["codex"].rglob("task-delivery-*.json")
        original = grant.read_bytes()
        env["PLUGIN_DATA"] = str(self.data["claude"])
        rejected = subprocess.run(command, cwd=f.workspace, env=env, capture_output=True, timeout=45)
        self.assertEqual((2, b""), (rejected.returncode, rejected.stdout))
        self.assertEqual("instance_unverified", json.loads(rejected.stderr)["reason"])
        self.assertEqual(original, grant.read_bytes())
        # 普通工具 Shell 没有 Hook 变量。首签和输出丢失后的原实例恢复均从原命令取值。
        env.pop("PLUGIN_DATA")
        # 原授权即使连同整个私有目录一起换位，也不能用替换路径的命令签收。
        moved = self.data["codex"].rename(f.workspace / "moved")
        try:
            redirected = list(command)
            redirected[redirected.index("--plugin-data") + 1] = str(moved)
            rejected = subprocess.run(redirected, cwd=f.workspace, env=env, capture_output=True, timeout=45)
            self.assertEqual((2, b""), (rejected.returncode, rejected.stdout))
            self.assertEqual("instance_unverified", json.loads(rejected.stderr)["reason"])
        finally:
            moved.rename(self.data["codex"])
        self.assertEqual(original, grant.read_bytes())
        for recover in (False, True):
            if recover:
                refreshed = f.writer_call(bound, None, "task-refresh", "--recover-read")
                command = shlex.split(refreshed["delivery_command"])
            result = subprocess.run(command, cwd=f.workspace, env=env, capture_output=True, timeout=45)
            self.assertEqual(0, result.returncode, result.stderr)
            accepted = json.loads(result.stdout)
            self.assertEqual(("verified", str(self.data["codex"]), recover),
                             (accepted["status"], accepted["plugin_data"], accepted.get("recovered", False)))

    def test_missing_unsafe_or_other_host_does_not_initialize_storage(self):
        f = self.f
        alias = f.workspace / "alias"
        alias.symlink_to(self.old)
        for host, key in (("codex", "PLUGIN_DATA"), ("claude", "CLAUDE_PLUGIN_DATA")):
            other = "claude" if host == "codex" else "codex"
            for value, pm in ((None, host), ("relative", host), (str(alias), host),
                              (str(f.project / "unsafe"), host), (str(self.data[host]), other)):
                with self.subTest(host=host, value=value, pm=pm):
                    env = dict(f.env, CODEX_THREAD_ID=f.pm_ids["codex"].partition(":")[2])
                    if value is None:
                        env.pop(key)
                    else:
                        env[key] = value
                    command = [sys.executable, "-IB", self.plugins[host] / "plugins/source_pack.py",
                               "harness", "write", "--pm-id", f.pm_ids[pm], "prepare-permissions"]
                    result = subprocess.run(command, cwd=f.project, env=env, capture_output=True, timeout=45)
                    self.assertEqual((2, b""), (result.returncode, result.stdout), result.stderr)
                    self.assertNotIn(b"Traceback", result.stderr)
                    self.assertFalse(list(self.old.iterdir()))
                    self.assertFalse((f.project / "unsafe").exists())
                    self.assertFalse(any((path / "task-pools").exists() for path in self.data.values()))

    def test_prototype_review_and_resource_caches_use_host_data(self):
        f = self.f
        # 测试账户也要隔离，确保路径回归不会写入开发者主目录。模板走真实发布入口，
        # 评审读取其默认目录，独立配置显式 home 保留旧位置且不创建目录。
        script = """
import json, pwd, sys
from pathlib import Path
from types import SimpleNamespace
plugin, home, *args = sys.argv[1:]
pwd.getpwuid = lambda uid: SimpleNamespace(pw_dir=home)
sys.path.insert(0, plugin)
if args:
    from plugins import source_pack
    raise SystemExit(source_pack.main(args))
from lib.documents.prototype_review import default_data_dir
from lib.runtime.platform_fs import user_storage_root
print(json.dumps([str(default_data_dir()), str(user_storage_root(Path(home)))]))
"""
        for host, package in self.plugins.items():
            with self.subTest(host=host):
                def invoke(*args):
                    result = subprocess.run([sys.executable, "-IB", "-c", script, package, f.workspace, *args],
                                            env=f.env, cwd=f.project, capture_output=True, timeout=45)
                    self.assertEqual(0, result.returncode, result.stderr)
                    return json.loads(result.stdout)

                root = self.data[host]
                legacy = f.workspace / ".xy-workflow"
                self.assertEqual([str(root / "prototype-reviews"), str(legacy)], invoke())
                self.assertEqual("not_provisioned", invoke("prototype-templates", "locate")["status"])
                assets = invoke("prototype-templates", "provision")["assets"]
                self.assertTrue(assets)
                for entry in assets.values():
                    path = Path(entry["path"])
                    self.assertTrue(path.is_relative_to(root / "templates/prototype") and path.is_file())
                self.assertFalse(legacy.exists())
