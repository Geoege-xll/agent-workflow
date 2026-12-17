"""在实际双端 ZIP 上检验普通 Full 检查点、持续追加和确认边界。"""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from lib.harness.task_graph.solution_confirmation import bind_decisions, decision_gates
from tests.harness.dispatch import test_batch_review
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
                route = "main-session-context.md" if host == "codex" else "agents/pm.md"
                for name in (route, f"platforms/{host}/references/pm-integration.md", "skills/xy-workflow/SKILL.md"):
                    self.assertIn("provide_exact_batch_scope", (plugin / name).read_text(), name)
                self.check_checkpoint(host, plugin, work)

    def check_checkpoint(self, host, plugin, work):
        # 用隔离原生事件夹具产生真实任务池和签收链。下列 helper 从解包目录启动，
        # 不继承外层 PM 的身份或安装源，只读取该夹具自己的登记。
        case = test_batch_review.BatchReviewTest()
        try:
            case.setUp()
            case.start(claude=host == "claude")
            f = case.f
            env = isolated_environment(work / "home")
            env["AWF_TASK_POOL_STATE_HOME"] = os.environ["AWF_TASK_POOL_STATE_HOME"]

            def helper(script, *args, expected=0):
                result = subprocess.run(
                    ["bash", plugin / "lib/python_runtime.sh", "-B", "-X", "utf8", plugin / "plugins/source_pack.py",
                     "helper", "--project", f.root, script, *args],
                    cwd=f.root, env=env, input="", capture_output=True, text=True, timeout=30)
                self.assertEqual(expected, result.returncode, result.stderr or result.stdout)
                return json.loads(result.stderr if expected else result.stdout)

            graph, pool = "lib/task_graph_cli.py", "lib/task_pool_cli.py"
            flags = ["--root", f.root, "--pm-id", f.pm]
            original = ["--input", f.original]
            before = f.sha
            # 非原 Codex PM 或 Claude Code 不会取得自动回收权限。
            self.assertNotIn("execution_recovery", helper(pool, "recover", *flags))
            self.assertEqual(before, f.sha)
            batch_id = case.qa["task_id"]
            self.assertNotEqual("qa", batch_id)
            self.assertTrue(helper(graph, "qa-ready", *original, "--task-id", batch_id)["qa_ready"])
            self.assertFalse(helper(graph, "qa-ready", *original)["qa_ready"])
            case.append("added")
            self.assertTrue(helper(graph, "qa-ready", *original, "--task-id", batch_id)["qa_ready"])
            checkpoint, = helper(pool, "resume-view", *flags)["qa_checkpoints"]
            self.assertEqual(("request", "qa"), (checkpoint["kind"], checkpoint["task_id"]))
            batch, = checkpoint["batch_reviews"]
            self.assertEqual((batch_id, ["api"], "pending"),
                             (batch["task_id"], batch["writer_ids"], batch["status"]))
            self.assertEqual(case.reviewer, batch["agent_ref"]["agent_id"])

            # 公共 update 不得替代有签收和原生完成证据的 settle-qa-result。
            current = f.sha
            patch = work / "patch.json"
            patch.write_text(json.dumps({"tasks": {batch_id: {"accept_batch": {}}}}))
            denied = helper(graph, "update", *original, "--root", f.root, "--expect-sha256", current,
                            "--patch", patch, expected=2)
            self.assertIn("native QA settlement", denied["error"])
            self.assertEqual(current, f.sha)
            proof = case.review("first")
            if host == "claude":
                case.claude_completed("[Audit result] PASS\nQA handoff SHA-256: " + proof["handoff"]["sha256"])
            self.assertEqual("batch", case.settle(proof)["stage"])
            self.assertFalse(helper(graph, "qa-ready", *original, "--task-id", batch_id)["qa_ready"])
            self.assertFalse(helper(graph, "qa-ready", *original)["qa_ready"])
            self.check_gates(helper, graph, work, f.root)
            print(host, "batch preserved on append, direct acceptance denied, final pending, gates OK", flush=True)

        finally:
            case.doCleanups()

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
