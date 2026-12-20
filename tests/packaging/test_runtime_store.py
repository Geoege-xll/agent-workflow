"""在独立的插件数据目录用真实插件验证单端激活、隔离与在办版本保护。"""
import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4
import zipfile

from plugins import runtime_store

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "plugins/runtime_store.py"


def digest(body):
    return hashlib.sha256(body).hexdigest()


def build_pair(base: Path, hosts=("codex", "claude")) -> tuple[Path, str]:
    """只构建指定被测宿主，沿用实际归档模式及来源索引。"""
    builder = runpy.run_path(str(ROOT / "packaging/build_plugin.py"))
    candidate = runpy.run_path(str(ROOT / "packaging/build_candidates.py"))
    version = (ROOT / "product/PLUGIN_VERSION").read_text().strip()
    rows = []
    sources = {}
    for host in hosts:
        path = builder["build"](ROOT, base / "workflow", host)
        with zipfile.ZipFile(path) as archive:
            sources[host] = digest(archive.read("sources.json"))
        rows.append({"host": host, "path": path.relative_to(base).as_posix(), "product": "workflow",
                     "kind": "plugin", "version": version, "sha256": digest(path.read_bytes())})
    manifest = base / "candidate-manifest.json"
    manifest.write_bytes(candidate["json_bytes"]({
        "schema_version": 1, "status": "BUILD_VERIFIED", "runtime_verified": False,
        "channel": candidate["version_channel"](version), "source": candidate["source_state"](ROOT),
        "versions": dict.fromkeys(("workflow", "native-config"), version),
        "version_sources": dict.fromkeys(("workflow", "native-config"), "product/PLUGIN_VERSION"),
        "runtime_sources_sha256": sources, "artifacts": rows,
    }))
    return manifest, digest(manifest.read_bytes())


class RuntimeStoreTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        environment = patch.dict(os.environ, HOME=str(self.base), XY_WORKFLOW_RUNTIME="/ignored",
                                 PLUGIN_DATA=str(self.base / "codex-data"),
                                 CLAUDE_PLUGIN_DATA=str(self.base / "claude-data"))
        environment.start()
        os.environ.pop("AWF_TASK_POOL_STATE_HOME", None)
        self.addCleanup(environment.stop)
        self.store = self.base / "codex-data/runtime"

    def command(self, action, *args, script=CLI, ok=True, env=None, host="codex"):
        if script == CLI:
            args = ("--host", host, *args)
        result = subprocess.run([sys.executable, "-IB", script, action, *args], text=True, capture_output=True,
                                cwd=self.base, timeout=120, env=env)
        self.assertEqual(0 if ok else 1, result.returncode, result.stderr)
        if ok:
            return json.loads(result.stdout)
        self.assertIn("运行时操作失败", result.stderr)
        return result.stderr

    def test_process_ownership_requires_observable_idle_state(self):
        # cwd 引导不一定携带包路径，旧相对脚本切到项目后也不能靠当前 cwd 判断归属。
        with patch.object(runtime_store, "_working_directories", return_value={100: self.store / "codex"}):
            with self.assertRaises(BlockingIOError):
                runtime_store._check_idle(self.store)
        with patch.object(runtime_store, "_working_directories", return_value={100: self.base}):
            unrelated = f"{os.getpid()} cli\n1234567 python /other/source_pack.py --changed-path plugins/runtime_store.py"
            with patch.object(runtime_store, "_process_output", return_value=unrelated.encode()):
                runtime_store._check_idle(self.store)
            for command in (b"python plugins/source_pack.py --worker-data", b"python -c ... codex-worker --role xy-qa"):
                with patch.object(runtime_store, "_process_output", return_value=b"1234567 " + command):
                    with self.assertRaises(BlockingIOError):
                        runtime_store._check_idle(self.store)
            with patch.object(runtime_store, "_process_output", return_value=b""):
                with self.assertRaises(RuntimeError):
                    runtime_store._check_idle(self.store)

    def test_fixed_entry_without_peer_or_pool(self):
        manifest, pin = build_pair(self.base, hosts=("claude",))
        installed = self.base / "installed"
        builder = runpy.run_path(str(ROOT / "packaging/build_plugin.py"))
        builder["unpack_archive"](self.base / json.loads(manifest.read_bytes())["artifacts"][0]["path"], installed)
        script = installed / "plugins/runtime_store.py"
        env = {key: value for key, value in os.environ.items() if not key.startswith("AGENT_WORKFLOW_")}
        data = Path(env["CLAUDE_PLUGIN_DATA"])
        Path(env["PLUGIN_DATA"]).write_bytes(b"broken")
        resource = "product/WORKFLOW.md"

        def route():
            return subprocess.run([sys.executable, "-IB", installed / "plugins/source_pack.py", "resource", resource],
                                  cwd=self.base, env=env, capture_output=True, text=True, timeout=60)

        env.pop("CLAUDE_PLUGIN_DATA")
        missing = route()
        self.assertEqual(2, missing.returncode, missing.stderr)
        self.assertIn("CLAUDE_PLUGIN_DATA", missing.stderr)
        env["CLAUDE_PLUGIN_DATA"] = str(data)
        first = route()
        self.assertEqual(0, first.returncode, first.stderr)
        self.assertEqual(str(installed / resource), json.loads(first.stdout)["path"])
        self.assertFalse(data.exists())
        self.assertIn("不能跨宿主", self.command("status", "--host", "codex", script=script, env=env, ok=False))
        args = ("--manifest", manifest, "--sha256", pin)
        self.assertEqual("compatible", self.command("preflight", *args, script=script, env=env)["status"])
        self.assertFalse(data.exists())
        self.assertEqual(pin, self.command("activate", *args, script=script, env=env)["active"])
        active = route()
        self.assertEqual(0, active.returncode, active.stderr)
        directory = data / "runtime" / pin
        self.assertEqual(str(directory / "claude" / resource), json.loads(active.stdout)["path"])
        self.assertFalse((directory / "codex").exists())
        self.assertFalse((data / "task-pools").exists())
        (data / "runtime/active.json").unlink()
        self.assertEqual(2, route().returncode)

    def test_first_activation_requires_trusted_source_and_intact_local_deliveries(self):
        from tests.harness.dispatch.test_runtime_routing import RuntimeRoutingTest

        route = RuntimeRoutingTest()
        self.addCleanup(route.doCleanups)
        route.setUp()
        fixture = route.fixture
        for host in ("codex", "claude"):
            data = fixture.data_root(host)
            state = data / "task-pools"
            with self.subTest(host=host), patch.dict(fixture.env):
                fixture.env.pop("AWF_TASK_POOL_STATE_HOME", None)
                fixture.env.pop("CLAUDE_PLUGIN_DATA" if host == "codex" else "PLUGIN_DATA", None)
                fixture.register(host, host, host, runnable=True)
                bound = fixture.creation(host, fixture.claim(host, fixture.locate(host, host)), "xy-backend")
                self.assertEqual("read_bound_task", bound["next_action"])
                marker, = state.rglob("*.issued")

                def call(action, manifest=None, *, ok=False, script=route.fixed[host] / "plugins/runtime_store.py"):
                    args = ("--manifest", manifest, "--sha256", digest(manifest.read_bytes())) if manifest else ()
                    return self.command(action, *args, env=fixture.env, script=script, ok=ok, host=host)

                pointer = data / "runtime/active.json"
                # 独立入口没有原固定包身份。同版本但摘要不同的候选不能给未登记的入口授信。
                self.assertIn("受信清单", call("activate", route.second, script=CLI))
                role = route.fixed[host] / "roles/xy-backend.md"
                saved = role.read_bytes()
                role.write_bytes(saved + b"changed")
                self.assertIn("文件校验失败", call("preflight", route.first))
                role.write_bytes(saved)
                # 直接安装未激活时，允许新工具按独立记录核准旧固定入口，错误摘要仍拒绝。
                args = ("--manifest", route.second, "--sha256", digest(route.second.read_bytes()),
                        "--origin-root", route.fixed[host], "--origin-sha256")
                self.command("preflight", *args, "0" * 64, host=host, env=fixture.env, ok=False)
                origin_sha = digest((route.fixed[host] / "sources.json").read_bytes())
                result = self.command("preflight", *args, origin_sha, host=host, env=fixture.env)
                self.assertEqual(1, result["registrations"])
                self.assertFalse(pointer.exists())
                call("activate", route.first, ok=True)
                entries = json.loads(pointer.read_bytes())["entries"]
                self.assertIn(str(route.fixed[host]), entries)
                proof, = [value["proof"] for key, value in entries.items() if key.startswith("origin:")]
                self.assertEqual(proof["root"], str(route.fixed[host]))
                self.assertEqual(len(proof["resources"]), 4 if host == "codex" else 0)
                call("activate", route.second, ok=True)
                unchanged = pointer.read_bytes()
                grant = marker.with_suffix(".json")
                grant.rename(hidden := grant.with_suffix(".hidden"))
                self.assertIn("incomplete delivery", call("rollback"))
                hidden.rename(grant)
                value = json.loads(grant.read_bytes())
                complete = value["facts"]["complete"]
                # 同一宿主的其他项目仍要完整核验。原授权仅缺一次性槽时可切换，不能补签或释放。
                peer = fixture.workspace / ("peer-" + host)
                peer.mkdir()
                (peer / "project.yaml").write_bytes((fixture.project / "project.yaml").read_bytes())
                with patch.object(fixture, "project", peer):
                    fixture.register(host, "other", "other")
                slot = Path(complete["path"]).with_name(".accept-" + value["facts"]["acceptance_slot"]["nonce"])
                if host == "claude" and os.getuid() != 0:
                    grant.parent.chmod(0o500)
                    try:
                        fixture.writer_call(bound, bound["delivery_credential"], "task-read")
                    finally:
                        grant.parent.chmod(0o700)
                    self.assertEqual(64, slot.stat().st_size)
                self.assertEqual(0, call("preflight", route.first, ok=True)["missing_acceptance_slots"])
                slot.write_bytes(b"0" * 64)
                call("preflight", route.first)  # 现存错误证明仍然拒绝，不能当作已丢失。
                if host == "codex":
                    scratch = slot.parents[2]
                    self.assertEqual(fixture.workspace, scratch.parent)
                    scratch.rename(scratch.with_suffix(".absent"))
                else:
                    slot.unlink()
                before = grant.read_bytes(), marker.read_bytes()
                stats = call("preflight", route.first, ok=True)
                self.assertEqual((2, 1, 1, 1, 1), tuple(stats[k] for k in (
                    "registrations", "fixed_entry_claims", "occupied_executions", "leases", "missing_acceptance_slots")))
                view = fixture.pool(host, "resume-view", "--request-id", host)
                row, = view["in_flight"]
                self.assertTrue(row["active"])
                self.assertEqual("unavailable", row["delivery_status"])
                self.assertEqual(before, (grant.read_bytes(), marker.read_bytes()))
                self.assertFalse(slot.exists())
                # scratch 标识含宿主前缀，沿用绑定包的读取器核验原定位与储存槽的关系。
                path = fixture.stored_record(host, complete["path"])
                self.assertTrue(path.is_relative_to(state))
                path.rename(hidden := path.with_suffix(".missing"))
                self.assertIn("delivery task pack", call("preflight", route.first))
                hidden.rename(path)
                saved = path.read_bytes()
                path.write_bytes(saved + b" ")
                self.assertIn("delivery task pack", call("activate", route.first))
                path.write_bytes(saved)
                self.assertEqual(unchanged, pointer.read_bytes())
                if host == "claude":
                    self.check_formal_pack(call, pointer, marker)
                call("rollback", ok=True)
                self.assertEqual(before, (grant.read_bytes(), marker.read_bytes()))

    def check_formal_pack(self, call, pointer, marker):
        unchanged = pointer.read_bytes()
        # Claude 的未读交付不能只凭 complete 通过。即便完整包正常，也须独立核查 formal。
        marker.rename(hidden := marker.with_suffix(".missing"))
        self.assertIn("incomplete delivery", call("rollback"))
        hidden.rename(marker)
        grant = marker.with_suffix(".json")
        saved = grant.read_bytes()
        value = json.loads(saved)
        value["facts"]["formal"]["sha256"] = "0" * 64
        grant.write_text(json.dumps(value))
        self.assertIn("delivery task pack", call("rollback"))
        self.assertEqual(unchanged, pointer.read_bytes())
        grant.write_bytes(saved)

    def test_activation_retention_and_atomic_rollback(self):
        path, pin = build_pair(self.base)
        self.assertEqual({"active": None}, self.command("status"))
        self.assertFalse(self.store.exists())
        manifest = json.loads(path.read_bytes())
        installed = self.base / "installed"
        builder = runpy.run_path(str(ROOT / "packaging/build_plugin.py"))
        builder["unpack_archive"](self.base / manifest["artifacts"][0]["path"], installed)
        legacy = self.base / ".xy-workflow/runtime/active.json"
        legacy.parent.mkdir(parents=True)
        legacy.write_bytes(b"broken")
        self.assertEqual(runtime_store.resolve_runtime(installed), installed)
        self.assertFalse(self.store.parent.exists())
        script = installed / "plugins/runtime_store.py"
        args = ["activate", "--manifest", path, "--sha256"]
        self.assertEqual("compatible", self.command("preflight", *args[1:], pin)["status"])
        self.assertFalse(self.store.exists())
        self.command(*args, "0" * 64, ok=False)
        self.assertEqual(self.command(*args, pin, script=script)["active"], pin)
        old = self.store / pin / "codex"
        self.assertEqual(old, runtime_store.resolve_runtime(installed))
        sha = manifest["runtime_sources_sha256"]["codex"]
        runtime_store.verify_retained(installed, "codex", sha)
        with self.assertRaises(RuntimeError):
            runtime_store.verify_retained(old, "claude", sha)

        self.assertFalse((old.parent / "claude").exists())
        with patch.dict(os.environ, CLAUDE_PLUGIN_DATA=str(self.store.parent)):
            # 即使两个变量被错误地指向同一物理根，对端也不能使用或覆盖本端指针。
            self.assertIn("指针无效", self.command("status", host="claude", ok=False))
        self.assertIn("不能跨宿主", self.command("status", "--host", "claude", script=script, ok=False))

        # 本端 ZIP 不能由对端冒充，即使手工重新固定了候选清单也不行。
        codex = self.base / manifest["artifacts"][0]["path"]
        claude = self.base / manifest["artifacts"][1]["path"]
        original = codex.read_bytes()
        codex.write_bytes(claude.read_bytes())
        self.command(*args, pin, ok=False)
        manifest["artifacts"][0]["sha256"] = digest(codex.read_bytes())
        manifest["runtime_sources_sha256"]["codex"] = manifest["runtime_sources_sha256"]["claude"]
        swapped = json.dumps(manifest).encode()
        original_manifest = path.read_bytes()
        path.write_bytes(swapped)
        self.command(*args, digest(swapped), ok=False)
        self.assertEqual(pin, self.command("status")["active"])
        codex.write_bytes(original)

        # 另一端缺包且数据目录损坏时，仍允许本端切换和回滚。
        claude.unlink()
        Path(os.environ["CLAUDE_PLUGIN_DATA"]).write_bytes(b"broken")
        # 同版本另一份清单同时由两个进程激活，不得丢失回滚锚点。
        local = json.loads(original_manifest)
        local["artifacts"] = local["artifacts"][:1]
        local["runtime_sources_sha256"].pop("claude")
        path.write_bytes(json.dumps(local).encode())
        second = digest(path.read_bytes())
        workers = [subprocess.Popen([sys.executable, "-IB", script, *args, second], cwd=self.base,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(2)]
        for worker in workers:
            stdout, stderr = worker.communicate(timeout=120)
            self.assertEqual(0, worker.returncode, stderr)
            self.assertEqual({"active": second, "previous": pin}, json.loads(stdout))
        current = self.store / second / "codex"
        self.assertEqual(runtime_store.resolve_runtime(old), current)
        self.assertFalse((current.parent / "claude").exists())
        self.assertEqual(b"broken", legacy.read_bytes())
        runtime_store.verify_retained(old, "codex", sha)
        # 中途失败保留本端当前版本，损坏的上一代不可回滚。
        with patch.object(runtime_store.os, "replace", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                runtime_store._change(type("Args", (), {"command": "rollback"})(), ("codex", None, None))
        self.assertEqual(second, self.command("status")["active"])
        item = old / "plugins/source_pack.py"
        body = item.read_bytes()
        item.write_bytes(body + b"\n")
        self.command("rollback", ok=False)
        with self.assertRaises(RuntimeError):
            runtime_store.verify_retained(old, "codex", sha)
        item.write_bytes(body)
        self.assertEqual(pin, self.command("rollback")["active"])
        self.assertTrue(current.is_dir())
        self.exercise_pool_upgrade(old, pin, second, args)
        item.unlink()
        item.symlink_to(current / "plugins/source_pack.py")
        with self.assertRaises(RuntimeError):
            runtime_store.resolve_runtime(installed)
        self.command("status", ok=False)

    def test_upgrade_requires_intact_rollback_target_even_with_empty_pool(self):
        from tests.harness.dispatch.test_runtime_routing import RuntimeRoutingTest

        route = RuntimeRoutingTest()
        self.addCleanup(route.doCleanups)
        route.setUp()
        for host, entry in route.fixed.items():
            with self.subTest(host=host):
                first = route.activate(host, route.first)
                second = route.activate(host, route.second)
                pointer = second.parent / "active.json"
                before = pointer.read_bytes()
                (second / host / "plugins/source_pack.py").write_bytes(b"damaged")
                for action in ("preflight", "activate"):
                    error = self.command(action, "--manifest", route.first, "--sha256", first.name,
                                         script=entry / "plugins/runtime_store.py", env=route.fixture.env, ok=False)
                    self.assertIn("文件校验失败", error)
                    self.assertEqual(before, pointer.read_bytes())
                # 已验证的上一实体仍可显式回滚，即使当前包损坏。
                self.assertEqual(first.name, route.cli(host, "runtime_store.py", "rollback")["active"])
                route.resource(host, first)

    def exercise_pool_upgrade(self, old, pin, second, args):
        from tests.harness.dispatch import test_task_pool
        from tests.harness.dispatch.test_dispatch_admission import plugin_helper

        fixture = test_task_pool.TaskPoolTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        # 原实体领取，切换只核验本端原来源。源码夹具和正式包分别通过各自入口定位同一池。
        fixture.state = self.store.parent / "task-pools"
        fixture.env.pop("AWF_TASK_POOL_STATE_HOME", None)
        self.enterContext(patch.dict(os.environ, AWF_TASK_POOL_STATE_HOME=str(fixture.state)))
        path = fixture.record("codex", path="src/codex")
        helper = plugin_helper(old, fixture.root, "lib/task_pool_cli.py")
        scope = ["--root", str(fixture.root), "--pm-id", f"codex:{uuid4()}",
                 "--record", str(path), "--expect-sha256", fixture.sha(path)]
        for operation in (["register"], ["claim", "--request-id", "codex", "--task-id", "codex", *fixture.capacity]):
            result = subprocess.run([*helper, *operation, *scope], cwd=fixture.root, env=fixture.env,
                                    text=True, capture_output=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
        before = {file: file.read_bytes() for file in fixture.state.rglob("*") if file.is_file()}
        pointer = self.store / "active.json"
        saved = pointer.read_bytes()
        self.assertEqual(1, self.command("preflight", *args[1:], second)["registrations"])
        self.assertEqual(saved, pointer.read_bytes())
        original = path.read_bytes()
        path.write_bytes(original + b" ")
        self.assertIn("fingerprint", self.command(*args, second, ok=False))
        self.assertEqual(saved, pointer.read_bytes())
        path.write_bytes(original)
        self.assertEqual(second, self.command(*args, second)["active"])
        saved = pointer.read_bytes()
        seal, = fixture.state.rglob("codex-worker-*.json")
        seal.rename(hidden := seal.with_suffix(".hidden"))
        self.assertIn("source seal", self.command("rollback", ok=False))
        self.assertEqual(saved, pointer.read_bytes())
        hidden.rename(seal)
        self.assertEqual(pin, self.command("rollback")["active"])
        self.assertEqual(before, {file: file.read_bytes() for file in fixture.state.rglob("*") if file.is_file()})

    def test_data_root_requires_host_variable_and_safe_physical_path(self):
        base = self.store.parent
        # Codex 兼容投影可与官方变量相同，但不能成为缺失时的回退。
        with patch.dict(os.environ, CLAUDE_PLUGIN_DATA=str(base)):
            self.assertEqual(base, runtime_store.plugin_data_root("codex"))
            os.environ.pop("PLUGIN_DATA")
            self.assertIn("PLUGIN_DATA", self.command("status", ok=False))
        with patch.dict(os.environ):
            os.environ.pop("CLAUDE_PLUGIN_DATA")
            self.assertIn("CLAUDE_PLUGIN_DATA", self.command("status", host="claude", ok=False))
        self.assertFalse(base.exists())
        base.symlink_to(self.base)
        for invalid in ("", ".", "/", str(self.base / ".xy-workflow"), str(base), str(base / "child"),
                        f"{base}/../outside"):
            with self.subTest(invalid=invalid), patch.dict(os.environ, PLUGIN_DATA=invalid):
                with self.assertRaises(RuntimeError):
                    runtime_store.plugin_data_root("codex")
        base.unlink()
        base.mkdir()
        base.chmod(0o777)
        with patch.dict(os.environ, PLUGIN_DATA=str(base / "unsafe-child")):
            self.command("status", ok=False)
        self.command("status", ok=False)

    def test_store_symlink_and_archive_escape(self):
        self.store.parent.mkdir()
        self.store.symlink_to(self.base)
        self.command("status", ok=False)
        with self.assertRaises(RuntimeError):
            runtime_store._store("codex")
        archive = self.base / "escape.zip"
        with zipfile.ZipFile(archive, "w") as stream:
            entry = zipfile.ZipInfo("../outside")
            entry.external_attr = 0o100644 << 16
            stream.writestr(entry, b"blocked")
        with self.assertRaises(RuntimeError):
            runtime_store._unpack(archive.read_bytes(), self.base / "inside")
        self.assertFalse((self.base / "outside").exists())
