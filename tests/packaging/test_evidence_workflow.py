"""在隔离项目中运行双端 ZIP 的原型交付和记忆筛选边界。"""

from functools import partial
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from lib.documents.knowledge import screen_memory
from tests.harness.dispatch.fixtures import ADAPTER
from tests.packaging.test_plugin_delivery import PACK, builder, isolated_environment
from tests.packaging.test_workflow_integration import package_helper
from tests.prototype.test_prototype_workspace import bind_requirement_documents, write_valid_project


class PackagedEvidenceTest(unittest.TestCase):
    def test_request_evidence_and_knowledge_boundaries(self):
        for host in ("codex", "claude"):
            with self.subTest(host=host), tempfile.TemporaryDirectory() as directory:
                work = Path(directory).resolve()
                root = work / host
                archive = builder.build(PACK, work, host)
                builder.unpack_archive(archive, root)
                print(archive.name, hashlib.sha256(archive.read_bytes()).hexdigest(), flush=True)
                metadata = json.loads((root / "sources.json").read_bytes())
                self.assertFalse(metadata["runtime_verified"])
                for name in ("lib/documents/knowledge.py", "lib/documents/prototype_file_entry.py",
                             "lib/harness/qa/session_delivery.py"):
                    self.assertEqual(hashlib.sha256((PACK / name).read_bytes()).hexdigest(),
                                     metadata["payload_sha256"][name])
                env = dict(isolated_environment(work / "home"), TMPDIR=str(work))
                with self.subTest(scenario="prototype"):
                    self.check_prototype(work, root, host, env)
                with self.subTest(scenario="knowledge"):
                    self.check_project(work, root, env)

    def check_prototype(self, work, root, host, env):
        project = write_valid_project(work / "design")
        bind_requirement_documents(project)
        helper = partial(package_helper, self, root, project, env, native_home=work / "home")
        page = "docs/standards/prototype/settings.html"
        folder = (project / page).parent
        ignore = folder / ".gitignore"
        previous = b"personal-folder/" if host == "codex" else b""
        if previous:
            ignore.write_bytes(previous)
        prepared = helper("lib/prototype/feedback_cli.py", "prepare-delivery", "--root", project,
                          "--adapter", "project.yaml", "--pages", page)
        self.assertEqual("prepared", prepared["status"])
        self.assertIn(b"xy-viewer/entry.js", (project / page).read_bytes())
        expected = (previous + b"\n" if previous else b"") + b"/.xy-prototype-entry/\n"
        self.assertEqual(expected, ignore.read_bytes())
        mount = folder / ".xy-prototype-entry"
        self.assertTrue(mount.resolve(strict=True).is_relative_to(work / "home"))

    def check_project(self, work, root, env):
        project = work / "project"
        project.mkdir()
        config = ADAPTER + "memory:\n  provider: agentmemory\n  isolation: strict\n  project_id: orders\n"
        (project / "project.yaml").write_text(config, encoding="utf-8")
        (project / "docs/standards").mkdir(parents=True)
        rule = project / "docs/standards/ORDERS.md"
        fact = "- `[orders-001] [hard]` Only archived orders may be exported."
        rule.write_text("# Orders\n\n" + fact + "\n", encoding="utf-8")
        selection = {"project_id": "orders", "line": 3,
                     "source": {"path": rule.relative_to(project).as_posix(),
                                "sha256": hashlib.sha256(rule.read_bytes()).hexdigest()}}
        self.assertEqual({"status": "skipped", "write": False}, screen_memory(project, {}))
        self.assertEqual({"status": "candidate", "write": False, "fact": fact, **selection},
                         screen_memory(project, selection))
        helper = partial(package_helper, self, root, project, env, native_home=work / "home")
        empty = work / "empty-selection.json"
        empty.write_text("{}\n", encoding="utf-8")
        self.assertEqual({"status": "skipped", "write": False},
                         helper("lib/documents/knowledge.py", "memory-screen", "--root", project, "--input", empty))
        candidate = work / "selection.json"
        candidate.write_text(json.dumps(selection) + "\n", encoding="utf-8")
        self.assertEqual({"status": "candidate", "write": False, "fact": fact, **selection},
                         helper("lib/documents/knowledge.py", "memory-screen", "--root", project, "--input", candidate))
        rule.write_text("# Orders\n\n- 回归记录\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "fingerprint"):
            screen_memory(project, selection)
        helper("lib/documents/knowledge.py", "memory-screen", "--root", project, "--input", candidate, expected=2)
