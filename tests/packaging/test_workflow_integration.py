"""从双端实际 ZIP 调用工作流入口。使用隔离项目和用户目录。"""

import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
import sys

from tests.packaging.test_plugin_delivery import PACK, builder


def package_helper(case, root, project, env, script, command, *args, expected=0, native_home=None):
    prefix = [sys.executable, "-IB", root / "plugins/source_pack.py"]
    if native_home:
        # Keep source-level account lookups in the isolated fixture.
        launch = """
import pwd, sys
from types import SimpleNamespace
home, package, *args = sys.argv[1:]
pwd.getpwuid = lambda uid: SimpleNamespace(pw_dir=home)
sys.path.insert(0, package)
from plugins import source_pack
raise SystemExit(source_pack.main(args))
"""
        prefix = [sys.executable, "-IB", "-c", launch, native_home, root]
    prefix += ["helper", "--project", project, script]
    result = subprocess.run([*prefix, command, *args], cwd=project, env=env, input="",
                            capture_output=True, text=True, timeout=30)
    case.assertEqual(expected, result.returncode, result.stderr or result.stdout)
    return json.loads(result.stderr if expected else result.stdout)


class WorkflowIntegrationTest(unittest.TestCase):
    def test_session_workflow_sources_match(self):
        version, _ = builder.read_plugin_version(PACK)
        for host in ("codex", "claude"):
            with self.subTest(host=host), tempfile.TemporaryDirectory() as directory:
                work = Path(directory).resolve()
                archive = builder.build(PACK, work, host)
                root = work / host
                builder.unpack_archive(archive, root)
                metadata = json.loads((root / "sources.json").read_bytes())
                self.assertEqual(version, metadata["plugin_version"])
                self.assertFalse(metadata["runtime_verified"])
                for name in ("product/GLOBAL_CONSTRAINTS.md", "product/AGENT_SCHEMA.md",
                             "lib/harness/dispatch/session_flow.py"):
                    self.assertEqual((PACK / name).read_bytes(), (root / name).read_bytes())
                print(archive.name, hashlib.sha256(archive.read_bytes()).hexdigest(), flush=True)
