"""在隔离项目中运行双端 ZIP 的任务证据、文档和记忆入口。"""

from functools import partial
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from tests.harness.dispatch.test_writer_qa_handoff import writer_graph
from tests.harness.integration.test_plugin_workflow_contract import visual_request
from tests.harness.task_graph.test_task_graph_init import ADAPTER
from tests.packaging.test_plugin_delivery import PACK, builder, isolated_environment
from tests.packaging.test_workflow_integration import package_helper
from tests.prototype.test_prototype_workspace import bind_requirement_documents, write_valid_project


CAPACITY = ("--configured-subagents", "2", "--configured-writers", "1", "--host-available-subagents", "2")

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
                             "lib/harness/qa/document_policy.py",
                             "lib/harness/qa/evidence_store.py"):
                    self.assertEqual(hashlib.sha256((PACK / name).read_bytes()).hexdigest(),
                                     metadata["payload_sha256"][name])
                state = work / "state"
                state.mkdir(mode=0o700)
                env = dict(isolated_environment(work / "home"), AWF_TASK_POOL_STATE_HOME=str(state),
                           TMPDIR=str(work))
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
        task.update(workflow_level="Light", state="DECLARED", blocks=[], goal="准备设置页",
                    input_contracts=["已确认设置页需求"], output_contracts=["可审阅原型"],
                    verification_commands=["检查设置页"], acceptance_evidence=["静态核验"])
        pack = {key: source[key] for key in ("schema_version", "standards_contract", "ui_contract")}
        pack.update(task=task, request_scope="prototype_only", approved_gates=["requirements_approved"])
        record = project / "prototype.json"
        record.write_bytes(json.dumps(pack).encode())
        page = task["owned_paths"][0]
        folder = (project / page).parent
        ignore = folder / ".gitignore"
        previous = b"personal-folder/" if host == "codex" else b""
        if previous:
            ignore.write_bytes(previous)
        common = ["--root", project, "--pm-id", f"{host}:{uuid4()}", "--record", record,
                  "--expect-sha256", hashlib.sha256(record.read_bytes()).hexdigest()]
        helper("lib/task_pool_cli.py", "register", *common)
        prepared = helper("lib/prototype/feedback_cli.py", "prepare-delivery", "--root", project,
                          "--adapter", "project.yaml", "--pages", page)
        self.assertEqual("prepared", prepared["status"])
        self.assertIn(b".xy-prototype-entry/entry.js", (project / page).read_bytes())
        expected = (previous + b"\n" if previous else b"") + b"/.xy-prototype-entry/\n"
        self.assertEqual(expected, ignore.read_bytes())
        mount = folder / ".xy-prototype-entry"
        original = mount.readlink()
        self.assertTrue(mount.resolve(strict=True).is_relative_to(work / "home"))

        def claim(code):
            return helper("lib/task_pool_cli.py", "claim", *common, "--request-id", task["request_id"],
                          "--task-id", task["id"], *CAPACITY, expected=code)

        # 同一个登记 SHA 下分别验证两种越权，再恢复原字节和原挂载，确认可以继续领取。
        ignore.write_bytes(expected + b"*.log\n")
        self.assertIn("gitignore", claim(2)["error"])
        ignore.write_bytes(expected)
        mount.unlink()
        mount.symlink_to(work / "foreign")
        self.assertIn("另一数据目录", claim(2)["error"])
        mount.unlink()
        mount.symlink_to(original)
        self.assertEqual("claimed", claim(0)["status"])
        print(host, "prepare-delivery, extra ignore and foreign mount rejected, restored claim OK", flush=True)

    def check_project(self, work, root, host, env):
        project = work / "project"
        project.mkdir()
        helper = partial(package_helper, self, root, project, env, native_home=work / "home")
        config = ADAPTER + "memory:\n  provider: agentmemory\n  isolation: strict\n  project_id: orders\n"
        (project / "project.yaml").write_text(config, encoding="utf-8")
        source, _ = writer_graph(project)
        original = project / "graph.json"
        body = json.dumps(source).encode()
        original.write_bytes(body)
        pm = f"{host}:{uuid4()}"
        pool = partial(helper, "lib/task_pool_cli.py")
        common = ["--root", project, "--pm-id", pm]
        register = [*common, "--record", original, "--expect-sha256", hashlib.sha256(body).hexdigest()]
        pool("register", *register)
        scope = ["--request-id", source["request_id"]]
        current = pool("resume-view", *common, *scope, "--display", "concise")
        self.assertFalse(current["accepted"])

        # 未绑定实例即使指定了产物也不能触发执行，恢复视图不能把空选择显示为通过。
        target = [*scope, "--task-id", "api"]
        denied = helper("lib/delivery/qa_handoff_cli.py", "run-verification", "--pm-id", pm,
                        "--agent-id", "/root/unbound", *target, "--artifact", "report.txt",
                        "--check-command", source["tasks"][0]["verification_commands"][0]["run"], expected=2)
        self.assertEqual("instance_unverified" if host == "codex" else "credential_missing", denied["reason"])
        missing = pool("evidence-view", *common, *target, expected=2)
        self.assertIn("no sealed verification captures", missing["error"])
        self.assertEqual("unchanged", pool("resume-view", *common, *scope, "--display", "concise",
                                           "--known-fingerprint", current["observation_sha256"])["status"])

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
        # 续办时不能拿当前材料重新建立登记基线，拒绝把执行记录混入规范。
        self.assertIn("execution detail", pool("register", *register, expected=2)["error"])
        self.assertEqual(body, original.read_bytes())
        rule.unlink()
        contract = source["standards_contract"]
        index = project / contract["index_path"]
        index.write_bytes(index.read_bytes() + "\n工程变更遵守上方通用规范。\n".encode())
        self.assertIn("refreshed project fingerprint", pool("claim", *register, *target, *CAPACITY,
                                                            expected=2)["error"])
        contract["index_fingerprint"] = hashlib.sha256(index.read_bytes()).hexdigest()
        for task in source["tasks"]:
            for doc in task.get("controlled_document_access", {}).get("documents", []):
                if doc["path"] == contract["index_path"]:
                    doc["content_fingerprint"] = contract["index_fingerprint"]
        original.write_bytes(json.dumps(source).encode())
        register[-1] = hashlib.sha256(original.read_bytes()).hexdigest()
        self.assertEqual("registered", pool("register", *register)["status"])
        self.assertEqual("claimed", pool("claim", *register, *target, *CAPACITY)["status"])
        print(host, "resume, unbound artifact refusal, missing evidence, memory candidate, stale source,"
              " document rejection, stale index rejected and refreshed STANDARDS claim OK", flush=True)
