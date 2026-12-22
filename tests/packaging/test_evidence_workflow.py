"""在隔离项目中运行双端 ZIP 的任务证据、文档和记忆入口。"""

from functools import partial
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from tests.harness.integration.test_plugin_workflow_contract import visual_request
from tests.harness.task_graph.test_task_graph_init import ADAPTER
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
                    self.check_project(work, root, host, env)

    def check_prototype(self, work, root, host, env):
        project = write_valid_project(work / "design")
        bind_requirement_documents(project)
        helper = partial(package_helper, self, root, project, env, native_home=work / "home")
        source, _ = visual_request("UI-Page")
        task = source["tasks"][0]
        page = task["owned_paths"][0]
        folder = (project / page).parent
        ignore = folder / ".gitignore"
        previous = b"personal-folder/" if host == "codex" else b""
        if previous:
            ignore.write_bytes(previous)
        prepared = helper("lib/prototype/feedback_cli.py", "prepare-delivery", "--root", project,
                          "--adapter", "project.yaml", "--pages", page)
        self.assertEqual("prepared", prepared["status"])
        self.assertIn(b".xy-prototype-entry/entry.js", (project / page).read_bytes())
        expected = (previous + b"\n" if previous else b"") + b"/.xy-prototype-entry/\n"
        self.assertEqual(expected, ignore.read_bytes())
        mount = folder / ".xy-prototype-entry"
        self.assertTrue(mount.resolve(strict=True).is_relative_to(work / "home"))

    def check_project(self, work, root, host, env):
        project = work / "project"
        project.mkdir()
        helper = partial(package_helper, self, root, project, env, native_home=work / "home")
        config = ADAPTER + "memory:\n  provider: agentmemory\n  isolation: strict\n  project_id: orders\n"
        (project / "project.yaml").write_text(config, encoding="utf-8")
        (project / "docs/standards").mkdir(parents=True)
        rule = project / "docs/standards/ORDERS.md"
        fact = "- `[orders-001] [hard]` Only archived orders may be exported."
        rule.write_text("# Orders\n\n" + fact + "\n", encoding="utf-8")
        query = work / "selection.json"
        selection = {"project_id": "orders", "line": 3,
                     "source": {"path": rule.relative_to(project).as_posix(),
                                "sha256": hashlib.sha256(rule.read_bytes()).hexdigest()}}
        screen = partial(helper, "lib/task_graph_cli.py", "memory-screen", "--root", project)
        self.assertEqual({"status": "skipped", "write": False}, screen())
        query.write_text(json.dumps(selection), encoding="utf-8")
        self.assertEqual({"status": "candidate", "write": False, "fact": fact, **selection},
                         screen("--input", query))
        rule.write_text("# Orders\n\n- 回归记录\n", encoding="utf-8")
        self.assertIn("fingerprint", screen("--input", query, expected=2)["error"])
