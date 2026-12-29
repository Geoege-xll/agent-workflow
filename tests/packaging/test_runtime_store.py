"""在独立的插件数据目录用真实插件验证单端激活、隔离与在办版本保护。"""
import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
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


class RuntimePair:
    """Two independently pinned versions and private host roots for upgrade tests."""

    def __init__(self, case):
        self.case = case
        from tests.packaging.test_plugin_delivery import isolated_environment

        self.root = Path(case.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.env = isolated_environment(self.root)
        self.project = self.root / "project"
        self.project.mkdir()
        self.fixed = {}
        self.first = self.candidate("initial")
        self.second = self.candidate("updated")

    def data_root(self, host):
        return Path(self.env["PLUGIN_DATA" if host == "codex" else "CLAUDE_PLUGIN_DATA"])

    def candidate(self, label):
        from tests.packaging.test_plugin_delivery import builder

        directory = self.root / label
        (directory / "workflow").mkdir(parents=True)
        version = (ROOT / "product/PLUGIN_VERSION").read_text().strip()
        artifacts = []
        sources = {}
        read_source = builder.read_source

        def revision(source, relative):
            body = read_source(source, relative)
            if label == "updated" and relative == "plugins/source_pack.py":
                return body + b"\n# runtime revision\n"
            return body

        for host in ("codex", "claude"):
            # 更换真实 helper 字节并重建所有摘要，同一用户目录的七份角色必须仍可使用。
            with patch.object(builder, "read_source", revision):
                files = builder.payload(ROOT, host)
            sources[host] = digest(files["sources.json"])
            relative = f"workflow/xy-workflow-{host}-{version}.zip"
            archive = directory / relative
            builder.write_archive(files, archive)
            artifacts.append(dict(path=relative, host=host, version=version, kind="plugin",
                                  product="workflow", sha256=digest(archive.read_bytes())))
            if host not in self.fixed:
                self.fixed[host] = self.root / host
                self.fixed[host].mkdir()
                builder.unpack_archive(archive, self.fixed[host])
        path = directory / "candidate-manifest.json"
        versions = dict.fromkeys(("workflow", "native-config"), version)
        path.write_text(json.dumps(dict(
            schema_version=1, channel="alpha" if "-alpha." in version else "stable",
            status="BUILD_VERIFIED", runtime_verified=False, versions=versions, artifacts=artifacts,
            source=dict(dirty=True, revision="a" * 40, tree_sha256=digest(label.encode())),
            version_sources=dict.fromkeys(versions, "product/PLUGIN_VERSION"), runtime_sources_sha256=sources)))
        return path

    def cli(self, host, name, *args, native_confirmation=False):
        script = self.fixed[host] / "plugins" / name
        command = [sys.executable, "-IB", script, *args]
        if native_confirmation:
            self.case.assertEqual("runtime_store.py", name)
            # Only the test fixture substitutes the native desktop interaction.
            # The actual packaged preview, locks, archive and deletion run normally.
            bootstrap = ("import sys\nfrom unittest.mock import patch\n"
                         "sys.path.insert(0, sys.argv[1])\nfrom plugins import runtime_store\n"
                         "sys.argv = sys.argv[2:]\n"
                         "with patch('lib.maintenance.authorization._desktop_dialog', return_value=None):\n"
                         "    raise SystemExit(runtime_store.main())\n")
            command = [sys.executable, "-IB", "-c", bootstrap, str(self.fixed[host]), str(script), *args]
        result = subprocess.run(command,
                                env=self.env, cwd=self.root,
                                capture_output=True, text=True, timeout=60)
        self.case.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def activate(self, host, manifest):
        sha = digest(manifest.read_bytes())
        state = self.cli(host, "runtime_store.py", "activate", "--manifest", manifest, "--sha256", sha)
        self.case.assertEqual(sha, state["active"])
        selected = self.data_root(host) / "runtime" / sha
        self.case.assertEqual({host}, {entry.name for entry in selected.iterdir() if entry.is_dir()})
        return selected

    def resource(self, host, selected):
        receipt = self.cli(host, "source_pack.py", "resource", "product/WORKFLOW.md")
        self.case.assertEqual(Path(receipt["path"]), selected / host / "product/WORKFLOW.md")


class RuntimeStoreTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        environment = patch.dict(os.environ, HOME=str(self.base), XY_WORKFLOW_RUNTIME="/ignored",
                                 PLUGIN_DATA=str(self.base / "codex-data"),
                                 CLAUDE_PLUGIN_DATA=str(self.base / "claude-data"))
        environment.start()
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

    def test_upgrade_serializes_with_plan_publication_and_checks_joint_review(self):
        from lib.runtime.platform_fs import directory_lock
        root = self.store / ("a" * 64)
        source = root / "codex/lib/harness/dispatch/session_flow.py"
        source.parent.mkdir(parents=True)
        source.touch()
        from lib.harness.dispatch import private_storage
        project = self.base / "project"
        project.mkdir()
        pm = "codex:fixture"
        identity = [str(project), private_storage.node_identity(project), pm]
        name = digest(private_storage.json_body([str(project), pm]))
        folder = self.store.parent / "workflows" / name
        folder.mkdir(parents=True)
        path = folder / "plan.json"
        self.enterContext(patch("lib.harness.dispatch.write_guard.storage_root", return_value=self.base / "guards"))
        def guard():
            return runtime_store._upgrade_guard(self.store, root, None, {}, "codex")
        for task in (dict(status="starting"), dict(status="awaiting_qa"),
                     dict(status="accepted", integration=dict(status="reviewing"))):
            path.write_text(json.dumps(dict(identity=identity, tasks=dict(A=task))))
            path.chmod(0o600)
            with self.assertRaisesRegex(RuntimeError, "在途"), guard():
                self.fail("active plan allowed a switch")
        path.write_text(json.dumps(dict(identity=identity, tasks=dict(A=dict(status="closed")), history=[dict(status="writing")])))
        with guard(), self.assertRaises(BlockingIOError), directory_lock(self.store.parent, shared=True):
            self.fail("plan publication raced activation")
        with directory_lock(self.store.parent, shared=True), self.assertRaises(BlockingIOError), guard():
            self.fail("activation raced plan publication")
        path.write_text('{"tasks":{},"tasks":{}}')
        with self.assertRaisesRegex(RuntimeError, "duplicate JSON key"), guard():
            self.fail("corrupt plan allowed a switch")

    def test_source_shared_guard_compatibility(self):
        from lib.runtime.platform_fs import directory_lock
        folder = self.base / "protected"
        with runtime_store._check_shared_guards(folder):
            self.assertFalse(folder.exists())
            with self.assertRaises(BlockingIOError):
                with directory_lock(self.base, shared=True):
                    self.fail("first guard creation raced a downgrade")
        folder.mkdir(mode=0o700)
        record = folder / "active.json"
        record.write_text(json.dumps(dict(guards=[{"owner": "other"}], checksum="occupied")))
        record.chmod(0o600)
        with self.assertRaisesRegex(RuntimeError, "共享保护"):
            with runtime_store._check_shared_guards(folder):
                self.fail("active guards permit downgrade")
        record.write_text(json.dumps(dict(guards=[], checksum=digest(b"[]"))))
        with runtime_store._check_shared_guards(folder):
            self.assertTrue(record.is_file())

    def test_source_cleanup_scope_and_interrupted_pointer(self):
        from contextlib import ExitStack
        from lib.runtime import private_files
        self.store.mkdir(parents=True)
        active, old, other = ("a" * 64, "b" * 64, "c" * 64)
        state = dict(host="codex", active=active, previous=old, retained=[active, old, other], entries={})
        with patch.object(private_files, "rename_no_replace", side_effect=OSError("interrupted")), self.assertRaises(OSError):
            runtime_store._write_pointer(self.store, state)
        self.assertIsNone(runtime_store._state(self.store, "codex"))
        runtime_store._write_pointer(self.store, state)
        identity = ("codex", None, None)
        with ExitStack() as stack:
            for refs, reason in (({(str(self.store / old / "codex"), "digest")}, "referenced"),
                                 (set(), "unverified")):
                keep, remove = runtime_store._cleanup_plan(self.store, state, identity, refs, stack, old)
                self.assertEqual({active: "active", old: reason, other: "backup_required"}, keep)
                self.assertEqual({}, remove)
            with self.assertRaises(RuntimeError):
                runtime_store._removable(self.store, "../foreign", "codex", stack)
            with patch.object(runtime_store, "_removable", side_effect=BlockingIOError):
                keep, remove = runtime_store._cleanup_plan(self.store, state, identity, set(), stack, old)
                self.assertEqual("in_use", keep[old])
                self.assertEqual({}, remove)
            with patch.object(runtime_store, "_removable", return_value=(self.store / old, {}, {}, {})), \
                    patch.object(runtime_store, "_check_idle"), patch.object(runtime_store, "_remove") as delete:
                keep, remove = runtime_store._cleanup_plan(self.store, state, identity, set(), stack, old)
                updated = runtime_store._collect(self.store, state, {}, keep, remove)
                self.assertEqual(active, updated["active"])
                self.assertIsNone(updated["previous"])
                self.assertEqual({}, runtime_store._cleanup_plan(self.store, updated, identity, set(), stack, old)[1])
                delete.assert_not_called()

    def test_source_cleanup_isolated_lease_and_history(self):
        from contextlib import ExitStack
        active, old = "a" * 64, "b" * 64
        history = {"origin:history": {"proof": "historical"}}
        state = dict(host="codex", active=active, previous=old, retained=[active, old], entries=history)
        with ExitStack() as stack, patch.object(runtime_store, "_removable") as inspect, \
                patch.object(runtime_store, "_remaining") as resume:
            args = self.store, state, ("codex", None, None), (), stack, old
            for interrupted in (False, True):
                if interrupted:
                    state.update(previous=None, retained=[active], entries={**history, "cleanup:" + old: {}})
                keep, remove = runtime_store._cleanup_plan(*args, isolated_leases=1)
                self.assertEqual("isolated_leases", keep[old])
                self.assertEqual({}, remove)
                inspect.assert_not_called()
                resume.assert_not_called()
                # After verified stop the historical proof alone cannot pin the package.
                keep, remove = runtime_store._cleanup_plan(*args, isolated_leases=0)
                self.assertEqual({active: "active"}, keep)
                self.assertEqual({old}, set(remove))
                (resume if interrupted else inspect).assert_called_once()
                inspect.reset_mock()

    def test_source_resume_partial_cleanup(self):
        from contextlib import ExitStack
        active, old = "a" * 64, "b" * 64
        folder = self.store / old
        root = folder / "codex"
        root.mkdir(parents=True)
        files = {root / name for name in ("one", "two", "three")}
        for path in files:
            path.write_text(path.name)
        state = dict(host="codex", active=active, previous=old, retained=[active, old], entries={})
        runtime_store._write_pointer(self.store, state)
        dirs = {root, folder}
        candidate = folder, files, dirs, {path: runtime_store._stamp(path) for path in files | dirs}
        identity = ("codex", None, None)
        self.enterContext(patch.object(runtime_store, "_check_idle"))
        unlink = os.unlink

        def interrupt(name, **options):
            unlink(name, **options)
            # 只在旧运行时文件隔离后的实际删除边界中断，指针原件的交换不是清理对象。
            if str(name).startswith(".xy-cleanup-"):
                raise OSError("interrupted")

        with patch.object(os, "unlink", side_effect=interrupt), self.assertRaises(OSError):
            runtime_store._collect(self.store, state, {}, {active: "active"}, {old: candidate})
        state = runtime_store._state(self.store, "codex")
        self.assertEqual([active], state["retained"])
        self.assertEqual([old], runtime_store._pending_cleanup(state))
        self.assertEqual(2, len(list(root.iterdir())))

        def plan(refs=()):
            with ExitStack() as stack:
                return runtime_store._cleanup_plan(self.store, state, identity, refs, stack, old)

        self.assertEqual("referenced", plan([(str(root), "sha")])[0][old])
        extra = root / "user"
        extra.symlink_to(self.base)
        self.assertEqual("unverified", plan()[0][old])
        extra.unlink()
        publish = runtime_store._write_pointer

        def fail_final_publish(store, pointer, **kwargs):
            if not runtime_store._pending_cleanup(pointer):
                raise OSError("final publication interrupted")
            return publish(store, pointer, **kwargs)

        with ExitStack() as stack, patch.object(runtime_store, "_write_pointer", fail_final_publish):
            keep, remove = runtime_store._cleanup_plan(self.store, state, identity, (), stack, old)
            with self.assertRaisesRegex(OSError, "final publication interrupted"):
                runtime_store._collect(self.store, state, state["entries"], keep, remove)
        self.assertFalse(folder.exists())
        state = runtime_store._state(self.store, "codex")
        self.assertEqual([old], runtime_store._pending_cleanup(state))
        with ExitStack() as stack:
            keep, remove = runtime_store._cleanup_plan(self.store, state, identity, (), stack, old)
            runtime_store._collect(self.store, state, state["entries"], keep, remove)
        state = runtime_store._state(self.store, "codex")
        self.assertEqual({}, state["entries"])
        self.assertEqual({}, plan()[1])

    def test_source_resume_preserves_modified_files(self):
        from contextlib import ExitStack
        pin = "d" * 64
        folder = self.store / pin
        folder.mkdir(parents=True)
        path = folder / "file"
        path.write_text("original")
        receipt = runtime_store._cleanup_receipt("codex", (
            folder, {path}, {folder}, {node: runtime_store._stamp(node) for node in (folder, path)}))
        path.write_text("modified")
        with ExitStack() as stack, patch.object(runtime_store, "_check_idle"), self.assertRaises(RuntimeError):
            runtime_store._remaining(self.store, pin, "codex", receipt, stack)
        self.assertEqual("modified", path.read_text())

    def test_source_retained_call_resolves_only_active_runtime(self):
        self.store.mkdir(parents=True)
        current, old = "a" * 64, "b" * 64
        state = dict(host="codex", active=current, previous=old, retained=[current, old], entries={})
        runtime_store._write_pointer(self.store, state)
        root = self.store / old / "codex"
        root.mkdir(parents=True)
        (root / "sources.json").write_text("{}")
        with patch.object(runtime_store, "_host", return_value="codex"), \
                patch.object(runtime_store, "_installed", return_value="0.4.2") as verified:
            self.assertEqual(self.store / current / "codex", runtime_store.resolve_runtime(root))
            verified.assert_called_once_with(self.store, current, "codex")
            runtime_store._write_pointer(self.store, {**state, "retained": [current], "previous": None})
            with self.assertRaises(RuntimeError):
                runtime_store.resolve_runtime(root)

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

    def test_fixed_entry_without_peer(self):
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
        from contextlib import ExitStack
        with ExitStack() as stack:
            workers = [stack.enter_context(subprocess.Popen(
                [sys.executable, "-IB", script, *args, second], cwd=self.base,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE)) for _ in range(2)]
            for worker in workers:
                stdout, stderr = worker.communicate(timeout=120)
                self.assertEqual(0, worker.returncode, stderr)
                self.assertEqual({"active": second, "previous": pin, "removed": []}, json.loads(stdout))
        current = self.store / second / "codex"
        self.assertEqual(runtime_store.resolve_runtime(old), current)
        self.assertFalse((current.parent / "claude").exists())
        self.assertEqual(b"broken", legacy.read_bytes())
        runtime_store.verify_retained(old, "codex", sha)
        # 在已写完新指针、尚未交换旧指针时中断，不能误拦其他文件操作。
        pointer = self.store / "active.json"
        before = pointer.read_bytes()
        revision = self.command("preview-rollback", script=script)["revision"]

        def interrupt(staged, name, source_fd, target_fd):
            self.assertEqual(pointer.name, name)
            for fd in (source_fd, target_fd):
                self.assertTrue(os.path.samestat(self.store.stat(), os.fstat(fd)))
            self.assertEqual(dict(json.loads(before), active=pin, previous=second),
                             json.loads((self.store / staged).read_bytes()))
            raise OSError("interrupted pointer exchange")

        rollback = SimpleNamespace(command="rollback", expect_revision=revision)
        with patch("lib.runtime.private_files.rename_exchange", side_effect=interrupt) as exchange, \
             patch.object(sys, "path", sys.path.copy()), self.assertRaisesRegex(OSError, "interrupted pointer exchange"):
            runtime_store._change(rollback, ("codex", installed, sha))
        exchange.assert_called_once()
        self.assertFalse((self.store / exchange.call_args.args[0]).exists())
        self.assertEqual(before, pointer.read_bytes())
        self.assertEqual(current, runtime_store.resolve_runtime(installed))
        for package in (old, current):
            runtime_store.verify_retained(package, "codex", sha)

        # 上一代损坏时拒绝切换。修复后重试原预览，重复提交不能再切回去。
        item = old / "plugins/source_pack.py"
        body = item.read_bytes()
        item.write_bytes(body + b"\n")
        self.assertIn("文件校验失败", self.command("rollback", ok=False))
        self.assertEqual(before, pointer.read_bytes())
        self.assertEqual(second, self.command("status")["active"])
        with self.assertRaises(RuntimeError):
            runtime_store.verify_retained(old, "codex", sha)
        item.write_bytes(body)
        retry = ("rollback", "--expect-revision", revision)
        self.assertEqual({"active": pin, "previous": second}, self.command(*retry, script=script))
        restored = pointer.read_bytes()
        self.assertIn("预览已失效", self.command(*retry, script=script, ok=False))
        self.assertEqual(restored, pointer.read_bytes())
        self.assertEqual(old, runtime_store.resolve_runtime(installed))
        runtime_store.verify_retained(current, "codex", sha)
        item.unlink()
        item.symlink_to(current / "plugins/source_pack.py")
        with self.assertRaises(RuntimeError):
            runtime_store.resolve_runtime(installed)
        self.command("status", ok=False)

    def test_upgrade_requires_intact_rollback_target_without_active_sessions(self):
        route = RuntimePair(self)
        for host, entry in route.fixed.items():
            with self.subTest(host=host):
                first = route.activate(host, route.first)
                second = route.activate(host, route.second)
                pointer = second.parent / "active.json"
                before = pointer.read_bytes()
                (second / host / "plugins/source_pack.py").write_bytes(b"damaged")
                for action in ("preflight", "activate"):
                    error = self.command(action, "--manifest", route.first, "--sha256", first.name,
                                         script=entry / "plugins/runtime_store.py", env=route.env, ok=False)
                    self.assertIn("文件校验失败", error)
                    self.assertEqual(before, pointer.read_bytes())
                # 已验证的上一实体仍可显式回滚，即使当前包损坏。
                self.assertEqual(first.name, route.cli(host, "runtime_store.py", "rollback")["active"])
                route.resource(host, first)

    def test_real_cleanup_requires_preview_and_preserves_active_package(self):
        route = RuntimePair(self)
        backup = route.root / "offline-backup.zip"
        original = json.loads(route.first.read_bytes())
        with zipfile.ZipFile(backup, "w") as archive:
            archive.write(route.first, "candidate-manifest.json")
            for row in original["artifacts"]:
                archive.write(route.first.parent / row["path"], row["path"])
        backup_bytes = backup.read_bytes()
        for host, entry in route.fixed.items():
            with self.subTest(host=host):
                first = route.activate(host, route.first)
                second = route.activate(host, route.second)
                pointer = second.parent / "active.json"
                before = pointer.read_bytes()
                options = ("--sha256", second.name, "--backup", backup,
                           "--backup-sha256", first.name)
                preview = route.cli(host, "runtime_store.py", "preview-cleanup", *options)
                self.assertEqual([first.name], preview["remove"], preview)
                self.assertEqual(before, pointer.read_bytes())
                self.command("verify-upgrade", *options, "--expect-revision", "0" * 64,
                             script=entry / "plugins/runtime_store.py", env=route.env, ok=False)
                self.assertEqual(before, pointer.read_bytes())
                result = route.cli(host, "runtime_store.py", "verify-upgrade", *options,
                                   "--expect-revision", preview["revision"], native_confirmation=True)
                self.assertEqual("verified", result["status"])
                self.assertFalse(first.exists())
                state = json.loads(pointer.read_bytes())
                self.assertEqual(second.name, state["active"])
                self.assertIsNone(state["previous"])
                self.assertEqual([second.name], state["retained"])
                self.assertEqual([], runtime_store._pending_cleanup(state))
                route.resource(host, second)
                self.assertEqual(backup_bytes, backup.read_bytes())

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
