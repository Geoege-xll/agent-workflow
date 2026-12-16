"""在隔离用户目录用真实插件验证双端发布与保留。"""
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
import zipfile

from plugins import runtime_store

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "plugins/runtime_store.py"


def digest(body):
    return hashlib.sha256(body).hexdigest()


def build_pair(base: Path) -> tuple[Path, str]:
    """只构建两个被测宿主，沿用实际归档模式及来源索引。"""
    builder = runpy.run_path(str(ROOT / "packaging/build_plugin.py"))
    candidate = runpy.run_path(str(ROOT / "packaging/build_candidates.py"))
    version = (ROOT / "product/PLUGIN_VERSION").read_text().strip()
    rows = []
    sources = {}
    for host in ("codex", "claude"):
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
        environment = patch.dict(os.environ, HOME=str(self.base), XY_WORKFLOW_RUNTIME="/ignored")
        environment.start()
        self.addCleanup(environment.stop)
        self.store = self.base / ".xy-workflow/runtime"

    def command(self, *args, script=CLI, ok=True):
        result = subprocess.run([sys.executable, "-IB", script, *args], text=True, capture_output=True,
                                cwd=self.base, timeout=120)
        self.assertEqual(0 if ok else 1, result.returncode, result.stderr)
        if ok:
            return json.loads(result.stdout)
        self.assertIn("运行时操作失败", result.stderr)

    def test_activation_retention_and_atomic_rollback(self):
        path, pin = build_pair(self.base)
        self.assertEqual({"active": None}, self.command("status"))
        self.assertFalse(self.store.exists())
        manifest = json.loads(path.read_bytes())
        installed = self.base / "installed"
        builder = runpy.run_path(str(ROOT / "packaging/build_plugin.py"))
        builder["unpack_archive"](self.base / manifest["artifacts"][0]["path"], installed)
        self.assertEqual(runtime_store.resolve_runtime(installed), installed)
        script = installed / "plugins/runtime_store.py"
        args = ["activate", "--manifest", path, "--sha256"]
        self.command(*args, "0" * 64, ok=False)
        self.assertEqual(self.command(*args, pin, script=script)["active"], pin)
        old = self.store / pin / "codex"
        self.assertEqual(old, runtime_store.resolve_runtime(installed))
        sha = manifest["runtime_sources_sha256"]["codex"]
        runtime_store.verify_retained(installed, "codex", sha)
        with self.assertRaises(RuntimeError):
            runtime_store.verify_retained(old, "claude", sha)

        # 即使手工重新固定了清单，也不能把一个宿主的完整 ZIP 当作另一个宿主。
        claude = self.base / manifest["artifacts"][1]["path"]
        original = claude.read_bytes()
        claude.write_bytes((self.base / manifest["artifacts"][0]["path"]).read_bytes())
        self.command(*args, pin, ok=False)
        manifest["artifacts"][1]["sha256"] = digest(claude.read_bytes())
        manifest["runtime_sources_sha256"]["claude"] = sha
        swapped = json.dumps(manifest).encode()
        original_manifest = path.read_bytes()
        path.write_bytes(swapped)
        self.command(*args, digest(swapped), ok=False)
        self.assertEqual(pin, self.command("status")["active"])
        claude.write_bytes(original)

        # 同版本另一份清单同时由两个进程激活，不得丢失回滚锚点。
        path.write_bytes(original_manifest + b"\n")
        second = digest(path.read_bytes())
        workers = [subprocess.Popen([sys.executable, "-IB", CLI, *args, second], cwd=self.base,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(2)]
        for worker in workers:
            stdout, stderr = worker.communicate(timeout=120)
            self.assertEqual(0, worker.returncode, stderr)
            self.assertEqual({"active": second, "previous": pin}, json.loads(stdout))
        current = self.store / second / "codex"
        self.assertEqual(runtime_store.resolve_runtime(old), current)
        self.assertEqual(runtime_store.resolve_runtime(self.store / pin / "claude"), self.store / second / "claude")
        runtime_store.verify_retained(old, "codex", sha)
        # 中途失败保留当前双端，损坏的上一代不可回滚。
        with patch.object(runtime_store.os, "replace", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                runtime_store._change(type("Args", (), {"command": "rollback"})())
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
        item.unlink()
        item.symlink_to(current / "plugins/source_pack.py")
        with self.assertRaises(RuntimeError):
            runtime_store.resolve_runtime(installed)
        self.command("status", ok=False)

    def test_store_symlink_and_archive_escape(self):
        self.store.parent.mkdir()
        self.store.symlink_to(self.base)
        self.command("status", ok=False)
        with self.assertRaises(RuntimeError):
            runtime_store.resolve_runtime(ROOT)
        archive = self.base / "escape.zip"
        with zipfile.ZipFile(archive, "w") as stream:
            entry = zipfile.ZipInfo("../outside")
            entry.external_attr = 0o100644 << 16
            stream.writestr(entry, b"blocked")
        with self.assertRaises(RuntimeError):
            runtime_store._unpack(archive.read_bytes(), self.base / "inside")
        self.assertFalse((self.base / "outside").exists())
