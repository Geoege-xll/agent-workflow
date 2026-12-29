"""双端离线包的项目适配器和组件身份。"""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from tests.packaging.test_plugin_delivery import PACK, builder, isolated_environment, package_helper


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class LifecycleIntegrationTest(unittest.TestCase):
    def test_projection_and_preparation(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory).resolve()
            # 受管验证将原包直接交给本次专属产物目录，普通 unittest 仅使用临时目录。
            archives = Path(os.environ.get("AWF_VERIFICATION_ARTIFACT_DIR", work))
            result = subprocess.run(
                ["bash", PACK / "lib/python_runtime.sh", "-B", "-X", "utf8",
                 PACK / "packaging/build_agent_config.py", "--output-dir", archives],
                cwd=work, text=True, capture_output=True, timeout=30)
            self.assertEqual(0, result.returncode, result.stderr)
            component = Path(json.loads(result.stdout)["artifact"])
            component_sha = digest(component)
            print(component.name, component_sha, flush=True)
            version, _ = builder.read_plugin_version(PACK)
            for host in ("codex", "claude"):
                with self.subTest(host=host):
                    archive = builder.build(PACK, archives, host)
                    print(archive.name, digest(archive), flush=True)
                    plugin = work / host
                    builder.unpack_archive(archive, plugin)
                    sources = json.loads((plugin / "sources.json").read_bytes())
                    self.assertFalse(sources["runtime_verified"])
                    self.assertEqual(version, sources["plugin_version"])
                    for name in ("product/GLOBAL_CONSTRAINTS.md", "product/AGENT_SCHEMA.md",
                                 "lib/harness/dispatch/session_flow.py"):
                        self.assertEqual((PACK / name).read_bytes(), (plugin / name).read_bytes())
                    descriptor = json.loads((plugin / "plugins/maintenance/component.json").read_bytes())
                    self.assertEqual(version, descriptor["version"])
                    self.assertEqual(component.name, descriptor["artifact"]["name"])
                    self.assertEqual(component_sha, descriptor["artifact"]["sha256"])
                    self.check_audit(host, plugin, work)

    def check_audit(self, host, plugin, work):
        project = work / (host + "-project")
        project.mkdir()
        home = work / (host + "-home")
        env = isolated_environment(home)
        env["TMPDIR"] = str(home)
        adapter = ".awf/project.yaml"
        applied = package_helper(self, plugin, project, env, "plugins/project_context.py",
                                 "apply", "--adapter", adapter)
        self.assertTrue(applied["created"])
        config = (project / adapter).read_text(encoding="utf-8")
        self.assertNotRegex(config, r"(?m)^\s*(?:max_concurrent_subagents|max_parallel_writers):")
