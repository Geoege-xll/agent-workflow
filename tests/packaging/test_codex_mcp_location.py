"""Codex 本地市场 MCP 启动边界。只使用隔离用户目录及本地构建。"""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tests.packaging.test_plugin_config_launcher import ROOT, builder, launcher, plugin_builder, store


class CodexMcpLocationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.base = Path(tmp.name).resolve()
        cls.profile = cls.base / "profile"
        cls.config = cls.profile / "config.toml"
        identity = plugin_builder.IDENTITY
        name, market = identity["plugin_name"], identity["marketplaces"]["local"]
        cls.version = (ROOT / "product/PLUGIN_VERSION").read_text().strip()
        component = builder.build(ROOT, cls.base)
        cls.artifact = Path(component["artifact"])
        read = plugin_builder.read_source

        def source(root, relative):
            body = read(root, relative)
            if relative == "plugins/maintenance/component.json":
                descriptor = json.loads(body)
                descriptor["artifact"]["sha256"] = component["sha256"]
                return json.dumps(descriptor).encode()
            return body

        with patch.object(plugin_builder, "read_source", source):
            archive = plugin_builder.build(ROOT, cls.base, "codex")
        cls.origin = plugin_builder.local_source(archive, cls.base, "codex") / "plugins" / name
        cls.source = cls.profile / "plugins/cache" / market / name / cls.version
        plugin_builder.unpack_archive(archive, cls.source)
        cls.data = cls.profile / "plugins/data" / f"{name}-{market}"
        cls.data.mkdir(mode=0o700, parents=True)
        cls.entry = (f'[marketplaces.{market}]\nsource_type="local"\nsource={json.dumps(str(cls.origin.parents[1]))}\n'
                     f'[plugins."{name}@{market}"]\nenabled=true\n')
        cls.config.write_text(cls.entry)
        cls.env = {"HOME": str(cls.base), "PATH": os.defpath}

    def locate(self, source=None, **values):
        with patch.dict(os.environ, {**self.env, **values}, clear=True):
            return launcher._codex_mcp_location(source or self.source, self.version)

    def test_refuse_conflicts_missing_enablement_and_foreign_source(self):
        self.assertEqual((self.data, {"CODEX_HOME": str(self.profile), "PLUGIN_DATA": str(self.data)}),
                         self.locate())
        for key in ("CODEX_HOME", "PLUGIN_DATA", "PLUGIN_ROOT"):
            with self.subTest(key=key), self.assertRaises(launcher.ComponentError):
                self.locate(**{key: str(self.base)})
        with self.assertRaises(launcher.ComponentError):
            self.locate(self.origin)
        for text in (self.entry.replace("true", "false"), self.entry.replace("local", "unknown"), ""):
            self.config.write_text(text)
            try:
                with self.assertRaises(launcher.ComponentError):
                    self.locate()
            finally:
                self.config.write_text(self.entry)

    def test_links_and_source_drift_are_rejected(self):
        for path in (self.data, self.config, self.origin / "sources.json"):
            backup = path.with_name(path.name + ".saved")
            path.rename(backup)
            try:
                path.symlink_to(backup)
                with self.assertRaises(launcher.ComponentError):
                    self.locate()
            finally:
                path.unlink()
                backup.rename(path)
        source = self.origin / "sources.json"
        original = source.read_bytes()
        try:
            source.write_bytes(original + b"\n")
            with self.assertRaises(launcher.ComponentError):
                self.locate()
        finally:
            source.write_bytes(original)

    def test_isolated_stdio_without_hook_environment(self):
        info = store.descriptor(self.source / "plugins/maintenance/component.json")
        store.prepare(self.data / "components" / store.PRODUCT, info, self.artifact)
        initialize = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                      "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                                 "clientInfo": {"name": "test-client", "version": "1"}}}
        result = subprocess.run([sys.executable, "-IB", self.source / "plugins/maintenance/launcher.py",
                                 "mcp", "--host", "codex"], cwd=self.source, env=self.env,
                                input=json.dumps(initialize) + "\n", capture_output=True, text=True, timeout=20)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("serverInfo", json.loads(result.stdout)["result"])
        self.assertFalse((self.base / ".codex").exists())
