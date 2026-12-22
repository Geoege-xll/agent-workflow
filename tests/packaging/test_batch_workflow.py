"""在实际双端 ZIP 上检验需求、方案和原型确认边界。"""

import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from lib.harness.task_graph.solution_confirmation import bind_decisions, decision_gates
from tests.harness.integration.test_plugin_workflow_contract import visual_request
from tests.harness.task_graph.test_scheduler_boundaries import _writer_payload, page_receipt
from tests.packaging.test_plugin_delivery import PACK, builder, isolated_environment


class BatchWorkflowTest(unittest.TestCase):
    def test_packaged_checkpoints(self):
        for host in ("codex", "claude"):
            with self.subTest(host=host), tempfile.TemporaryDirectory() as folder:
                work = Path(folder).resolve()
                archive = builder.build(PACK, work, host)
                with archive.open("rb") as stream:
                    print(archive.name, hashlib.file_digest(stream, "sha256").hexdigest(), flush=True)
                plugin = work / host
                builder.unpack_archive(archive, plugin)
                project = work / "project"
                project.mkdir()

                def helper(script, *args):
                    from tests.packaging.test_workflow_integration import package_helper
                    return package_helper(self, plugin, project, isolated_environment(work / "home"), script, *args)

                self.check_gates(helper, "lib/task_graph_cli.py", work, project)

    def check_gates(self, helper, graph, work, project):
        target = work / "gates.json"

        def ready(data):
            target.write_text(json.dumps(data))
            return helper(graph, "ready", "--input", target)["ready"]

        data = _writer_payload()
        writer = data["tasks"][0]
        data["approved_gates"] = []
        self.assertEqual([], ready(data))
        data["approved_gates"].append("requirements_approved")
        writer["solution_decisions"] = [{"id": "retry", "content": "保留输入并允许手动重试"}]
        bind_decisions(writer)
        self.assertEqual([], ready(data))
        data["approved_gates"].extend(decision_gates(writer).values())
        self.assertEqual(["backend"], ready(data))
        visual, gate = visual_request("UI-Page", project)
        visual["approved_gates"].append(gate)
        self.assertNotIn("web", ready(visual))
        web = visual["tasks"][1]
        web["visual_approval"] = page_receipt(web, visual["requirements_fingerprint"])
        self.assertIn("web", ready(visual))
