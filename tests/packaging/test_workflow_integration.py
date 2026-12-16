"""从双端实际 ZIP 调用工作流入口。项目、用户目录和任务池均为隔离样本。"""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from uuid import uuid4

from tests.harness.dispatch.test_writer_qa_handoff import CAPACITY, writer_graph
from tests.harness.task_graph.test_task_graph_init import ADAPTER
from tests.packaging.test_plugin_delivery import PACK, builder, isolated_environment


class WorkflowIntegrationTest(unittest.TestCase):
    def test_packaged_dispatch_recovery_and_review(self):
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
                             "lib/harness/task_graph/pm_exception.py"):
                    self.assertEqual((PACK / name).read_bytes(), (root / name).read_bytes())
                print(archive.name, hashlib.sha256(archive.read_bytes()).hexdigest(), flush=True)
                self.check_project(host, root, work)

    def check_project(self, host, root, work):
        project = work / "project"
        project.mkdir()
        (project / "project.yaml").write_text(ADAPTER, encoding="utf-8")
        state = work / "state"
        state.mkdir(mode=0o700)
        env = dict(isolated_environment(work / "home"), AWF_TASK_POOL_STATE_HOME=str(state))
        pm = f"{host}:{uuid4()}"
        pool = ["--root", project, "--pm-id", pm]
        graph = "lib/task_graph_cli.py"
        tasks = "lib/task_pool_cli.py"

        def helper(script, command, *args, expected=0):
            result = subprocess.run(
                ["bash", root / "lib/python_runtime.sh", "-B", "-X", "utf8", root / "plugins/source_pack.py",
                 "helper", "--project", project, script, command, *args],
                cwd=project, env=env, input="", capture_output=True, text=True, timeout=30)
            self.assertEqual(expected, result.returncode, result.stderr or result.stdout)
            return json.loads(result.stderr if expected else result.stdout)

        empty = helper(tasks, "resume-view", *pool, "--display", "concise")
        self.assertFalse(empty["in_flight"] or empty["blockers"] or empty["pending_reporting"])
        source, _ = writer_graph(project)
        source.update(active_paths=["src/legacy"], active_semantic_locks=["legacy"])
        original = project / "graph.json"
        body = json.dumps(source).encode()
        original.write_bytes(body)
        cas = ["--expect-sha256", hashlib.sha256(body).hexdigest()]
        helper(tasks, "register", *pool, "--record", original, *cas)
        target = ["--request-id", source["request_id"], "--task-id", "api"]
        patch = work / "patch.json"
        patch.write_text(json.dumps({"paths": ["src/one"], "capacity": CAPACITY}))
        # 无原 PM 身份的调用不能从实包取得执行权，也不能直接读取独立验收证据。
        denied = helper(graph, "pm-takeover", *pool, "--input", original, *cas, *target,
                        "--patch", patch, expected=2)
        self.assertIn("current native Codex PM thread", denied["error"])
        blocked = helper("lib/delivery/qa_handoff_cli.py", "check-verification", "--pm-id", pm,
                         "--agent-id", "/root/unbound", *target, "--writer-evidence", "--summary", expected=2)
        self.assertEqual("instance_unverified" if host == "codex" else "credential_missing", blocked["reason"])
        self.assertEqual(body, original.read_bytes())

        added = deepcopy(source["tasks"][0])
        added.update(id="second", depends_on=["api"], agent_alias="root-backend-second",
                     semantic_locks=[], owned_paths=["src/two"])
        for document in added["controlled_document_access"]["documents"]:
            document["applies_to"] = added["owned_paths"]
        patch.write_text(json.dumps({"replan": {"request_id": source["request_id"],
                                                "source": "plan:second", "add_writers": [added]}}))
        update = ["--root", project, "--input", original, *cas, "--patch", patch]
        preview = helper(graph, "update", *update, "--dry-run")
        self.assertEqual("validated", preview["status"])
        self.assertEqual(body, original.read_bytes())
        patch.write_text(json.dumps(preview["patch"]))
        result = helper(graph, "update", *update)
        current = original.read_bytes()
        self.assertEqual(hashlib.sha256(current).hexdigest(), result["sha256"])
        self.assertEqual(source["approved_gates"], json.loads(current)["approved_gates"])
        # 新成员必须以更新后的 CAS 在原 PM 槽重新登记，旧索引不能代替本次登记。
        helper(tasks, "register", *pool, "--record", original, "--expect-sha256", result["sha256"])
        view = helper(tasks, "resume-view", *pool, "--display", "concise",
                      "--known-fingerprint", empty["observation_sha256"])
        blocker, = view["blockers"]
        self.assertEqual("record_occupancy_unresolved", blocker["reason"], blocker)
        self.assertEqual((["src/legacy"], ["legacy"]), (blocker["external_paths"], blocker["external_locks"]))
        checkpoint, = view["qa_checkpoints"]
        self.assertEqual("writers_pending", checkpoint["phase"])
        self.assertCountEqual(["api", "second"], checkpoint["pending_writer_ids"])
        self.assertFalse(view["accepted"])
        repeat = helper(tasks, "resume-view", *pool, "--display", "concise",
                        "--known-fingerprint", view["observation_sha256"])
        self.assertEqual("unchanged", repeat["status"])
        self.assertEqual(current, original.read_bytes())
        print(host, "empty pool, PM and evidence refusal, append, retained locks, QA pending, unchanged view OK")
