"""只用本 request 的临时数据验证聚合、原记录 CAS 与真实插件同包消费者。"""

from __future__ import annotations

import copy
import importlib.util
import json
import os
from pathlib import Path
import importlib.util
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from lib.harness.dispatch import admission_cli as cli
from lib.harness.task_graph import records
from lib.runtime.platform_fs import directory_lock
from tests.harness.task_graph.test_task_graph_records import graph


PACK = Path(__file__).resolve().parents[3]
# 非 Windows 源码入口沿唯一解释器wrapper；插件用其真实载荷入口。
PYTHON = ["bash", str(PACK / "lib/python_runtime.sh"), "-B", "-X", "utf8"]


def plugin_fixture(root: Path) -> Path:
    """真实离线构建并解包当前候选；不调用安装器，不生成中央pin或用户配置。"""
    spec = importlib.util.spec_from_file_location("p7_plugin_builder", PACK / "packaging/build_plugin.py")
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    archive = builder.build(PACK, root / "archives", "codex")
    installed = root / "installed-plugin"
    installed.mkdir()
    builder.unpack_archive(archive, installed)
    return installed


def codex_user_role_fixture(installed: Path, directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    for template in (installed / "native-agent-templates/codex").glob("*.toml"):
        destination = directory / template.name
        if not destination.exists():
            destination.write_bytes(template.read_bytes())
    return directory


def plugin_helper(installed: Path, project: Path, helper: str, *, codex_roles: Path | None = None,
                  native_home: Path | None = None) -> list[str]:
    """只执行真实包内白名单入口，不依赖源码cwd或旧中央桥。"""
    if (codex_roles is None and helper == "lib/task_pool_cli.py"
            and (installed / "native-agent-templates/codex").is_dir()):
        codex_roles = codex_user_role_fixture(installed, installed.parent / (installed.name + "-user-agents"))
    if codex_roles is not None or native_home is not None:
        script = """
import sys
from pathlib import Path
package, user_roles, native_home, *args = sys.argv[1:]
if native_home:
    import pwd
    from types import SimpleNamespace
    pwd.getpwuid = lambda uid: SimpleNamespace(pw_dir=native_home)
sys.path.insert(0, package)
from lib.harness.dispatch import host_events
from plugins import source_pack
if user_roles:
    host_events._codex_user_role_directory = lambda: Path(user_roles)
raise SystemExit(source_pack.main(args))
"""
        return [sys.executable, "-I", "-B", "-X", "utf8", "-c", script, str(installed),
                str(codex_roles or ""), str(native_home or ""),
                "helper", "--project", str(project), helper]
    return [sys.executable, "-B", "-X", "utf8", str(installed / "plugins/source_pack.py"),
            "helper", "--project", str(project), helper]



class AdmissionModuleTest(unittest.TestCase):
    def test_retired_imports_are_unavailable(self):
        for name in ("lib.dispatch_admission", "lib.task_graph", "lib.documents.prototype_feedback",
                     "lib.documents.prototype_feedback_cli"):
            with self.subTest(module=name):
                self.assertIsNone(importlib.util.find_spec(name))


class AdmissionTest(unittest.TestCase):
    def setUp(self):
        # 使用任务既有 scratch 分配入口，多个用例在同一 request 夹具内复用；
        # unittest 的清理由夹具所有者负责，不触碰真实项目、HOME 或宿主配置。
        self.temporary = tempfile.TemporaryDirectory(prefix="admission-", dir=os.environ.get("AWF_TEST_SCRATCH"))
        self.addCleanup(self.temporary.cleanup)
        self.workspace = Path(self.temporary.name).resolve()
        self.project = self.workspace / "project"
        self.project.mkdir()
        # 独立 one/two 资源的共同父目录真实存在，才能核实该父目录的名称规则；
        # 未创建的中间目录应保守占子树，不能靠原夹具隐含“未来目录继承”来并行。
        (self.project / "src").mkdir()
        (self.project / "src/name-rule-fixture.txt").write_text("fixture\n")
        self.manifest = {"schema_version": 1, "project_root": str(self.project), "records": [],
                         "capacity": {"configured_subagents": 4, "configured_writers": 3,
                                      "host_available_subagents": 4}}
        self.environment = {key: value for key, value in os.environ.items() if not key.startswith("AGENT_WORKFLOW_")}
        self.environment["PYTHONDONTWRITEBYTECODE"] = "1"
        state = self.workspace / "admission-state"
        state.mkdir(mode=0o700)
        self.environment["AWF_TASK_POOL_STATE_HOME"] = str(state)
        self.environment_patch = patch.dict(os.environ, self.environment, clear=True)
        self.environment_patch.start()
        self.addCleanup(self.environment_patch.stop)

    def add_record(self, name, *, state="DECLARED", owned="src/one", lock="api", level="Full", task_type="writer", approved=True):
        value = graph()
        value.update(active_paths=[], active_semantic_locks=[])
        task = value["tasks"][0]
        task.update(request_id=name, state=state, owned_paths=[owned], semantic_locks=[lock] if lock else [])
        for document in task["controlled_document_access"]["documents"]:
            document["applies_to"] = [owned]
        if task_type != "writer":
            task.pop("controlled_document_projection", None)
            task.update(task_type=task_type, role="xy-qa" if task_type == "qa" else "xy-backend", owned_paths=[], semantic_locks=[])
            task["controlled_document_access"] = {"adapter": "project.yaml", "documents": []}
            task["audit_surfaces"] = []
        if not approved:
            value["approved_gates"] = []
        if state == "RUNNING":
            value.update(active_paths=list(task["owned_paths"]), active_semantic_locks=list(task["semantic_locks"]))
        if level == "Light":
            from lib.harness.task_graph.cli import export_task_pack
            value = export_task_pack(value, task["id"])
            value["task"]["workflow_level"] = "Light"
            # Light 只保留原单包字段；测试复用导出的合同数据，不复制 Full 请求检查点。
            value.pop("qa_checkpoint", None)
            value.pop("qa_checkpoint_fingerprint", None)
            value.pop("acceptance_targets", None)
        path = self.project / f"{name}.json"
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        self.manifest["records"].append({"path": str(path), "sha256": records.digest(path.read_bytes()),
                                         "execution_roots": {task["id"]: str(self.project)}})
        return path

    def refresh(self, path):
        next(item for item in self.manifest["records"] if item["path"] == str(path))["sha256"] = records.digest(path.read_bytes())

    def modify(self, path, change):
        value = json.loads(path.read_bytes())
        change(value)
        path.write_text(json.dumps(value), encoding="utf-8")
        self.refresh(path)

    def key(self, path):
        value = json.loads(path.read_bytes())
        task = value.get("task") or value["tasks"][0]
        return {"record": str(path), "request_id": task["request_id"], "task_id": task["id"]}

    def test_explicit_admission_cannot_supply_registered_history_authority(self):
        from tests.harness.dispatch.test_task_pool import HISTORICAL_ENGINEERING_SHA, freeze_engineering_source

        path = self.add_record("historical", owned="src/history")
        self.modify(path, lambda source: freeze_engineering_source(source, HISTORICAL_ENGINEERING_SHA))
        before = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "builtin standards fingerprint is stale"):
            cli.admission("view", self.manifest)
        descriptor, = self.manifest["records"]
        descriptor["historical_records"] = [[str(path), descriptor["sha256"]]]
        with self.assertRaisesRegex(ValueError, "record descriptor requires exactly"):
            cli.admission("claim", self.manifest, self.key(path))
        self.assertEqual(before, path.read_bytes())

    def test_running_a_conflicting_b_waits_and_independent_c_advances_without_gate_leak(self):
        self.add_record("a", state="RUNNING")
        b = self.add_record("b", owned="src/one/sub", lock="different")
        c = self.add_record("c", owned="src/two", lock="other")
        denied = self.add_record("d", owned="src/three", lock="third", approved=False)
        before = set(self.project.iterdir())
        result = cli.admission("view", self.manifest)
        self.assertEqual([self.key(c)], result["candidates"])
        waiting = {row["record"]: row["reasons"] for row in result["waiting"]}
        self.assertIn("path_conflict", waiting[str(b)])
        self.assertIn("record_gates_dependencies_locks_or_qa", waiting[str(denied)])
        self.assertEqual((1, 1), (result["active_subagents"], result["active_writers"]))
        self.assertEqual(before, set(self.project.iterdir()))
        self.assertFalse(records._project_scratch_base(self.project).exists())

    def test_candidates_reserve_resources_and_writer_limit_leaves_read_only_and_light_qa_slots(self):
        a = self.add_record("a", level="Light")
        self.add_record("b", owned="src/other", lock="api")
        read_only = self.add_record("c", task_type="read_only")
        qa = self.add_record("d", level="Light", task_type="qa")
        self.manifest["capacity"]["configured_writers"] = 1
        result = cli.admission("view", self.manifest)
        self.assertEqual([self.key(a), self.key(read_only), self.key(qa)], result["candidates"])
        self.assertIn("semantic_lock_conflict", result["waiting"][0]["reasons"])
        self.assertIn("writer_capacity", result["waiting"][0]["reasons"])

    def test_reader_scope_does_not_take_writer_paths_or_waive_explicit_locks(self):
        writer = self.add_record("writer")
        reader = self.add_record("reader", task_type="read_only")
        evidence = self.add_record("evidence", task_type="evidence")
        self.modify(reader, lambda row: row["tasks"][0].update(owned_paths=["src/one"]))
        self.modify(evidence, lambda row: row["tasks"][0].update(owned_paths=["src/one"], semantic_locks=["api"]))
        claim = cli.admission("claim", self.manifest, self.key(writer))
        self.assertEqual("claimed", claim["status"])
        self.refresh(writer)
        result = cli.admission("view", self.manifest)
        self.assertIn(self.key(reader), result["candidates"])
        waiting = next(row for row in result["waiting"] if row["record"] == str(evidence))
        self.assertEqual(["semantic_lock_conflict"], waiting["reasons"])
        cli.admission("claim", self.manifest, self.key(reader))
        self.assertEqual([], json.loads(reader.read_bytes())["active_paths"])

    def test_explicit_claim_uses_real_occupancy_instead_of_neighbor_suggestions(self):
        for index in range(5):
            task = self.add_record(f"active-{index}", state="RUNNING", owned=f"src/{index}", lock=f"lock-{index}")
            self.modify(task, lambda row: row["tasks"][0].update(agent_ref={"host": "codex", "agent_id": f"/root/w{index}"}))
        self.add_record("independent-qa", task_type="qa", state="RUNNING")
        neighbor = self.add_record("a-materialweb", owned="src/admin", lock="admin")
        lookup = self.add_record("lookup", owned="src/lookup", lock="lookup")
        self.manifest["capacity"] = {"host_available_subagents": 3, "configured_writers": 6}
        view = cli.admission("view", self.manifest)
        self.assertEqual((6, 5), (view["active_subagents"], view["active_writers"]))
        self.assertEqual([self.key(neighbor)], view["candidates"])
        pending = next(row for row in view["waiting"] if row["record"] == str(lookup))
        self.assertEqual(["writer_capacity"], pending["projected_reasons"])
        original = neighbor.read_bytes()
        result = cli.admission("claim", self.manifest, self.key(lookup))
        self.assertEqual("claimed", result["status"])
        self.assertEqual(original, neighbor.read_bytes())
        self.refresh(lookup)
        with self.assertRaisesRegex(ValueError, "not an admitted"):
            cli.admission("claim", self.manifest, self.key(neighbor))
        self.manifest["capacity"] = {"host_available_subagents": 2}
        view = cli.admission("view", self.manifest)
        self.assertEqual([], view["candidates"])
        self.assertEqual(["thread_capacity"], next(row["reasons"] for row in view["waiting"]
                                                   if row["record"] == str(neighbor)))
        self.manifest["capacity"] = {"host_available_subagents": 3}
        self.assertEqual("claimed", cli.admission("claim", self.manifest, self.key(neighbor))["status"])

    def test_missing_neighbor_baseline_cannot_reserve_an_unissued_claim(self):
        from lib.harness.dispatch import task_pool
        from lib.harness.qa import document_policy

        pm = "claude:pool-owner"
        neighbor = self.add_record("a-materialweb", owned="src/admin", lock="admin")
        lookup = self.add_record("lookup", owned="src/lookup", lock="lookup")
        capacity = {"host_available_subagents": 1}
        for path in (neighbor, lookup):
            task_pool.register(self.project, pm, str(path), records.digest(path.read_bytes()), None)
        with task_pool._index(self.project, pm, create=False) as (_, pool):
            baseline, _ = document_policy._location(self.project, pool, str(neighbor),
                                                    pool["records"][str(neighbor)], "a-materialweb")
        baseline.rename(baseline.with_suffix(".unavailable"))
        original = neighbor.read_bytes()
        with self.assertRaisesRegex(ValueError, "missing or changed document baseline"):
            task_pool.operate(self.project, pm, "claim", capacity, target=self.key(neighbor),
                              expected=records.digest(original))
        claim = task_pool.operate(self.project, pm, "claim", capacity, target=self.key(lookup),
                                  expected=records.digest(lookup.read_bytes()))
        self.assertEqual("claimed", claim["status"])
        self.assertEqual(original, neighbor.read_bytes())
        self.assertFalse(baseline.exists())

    def test_optional_limits_retain_real_host_and_configured_constraints(self):
        from lib.harness.task_graph.cli import _execute
        self.assertEqual({"capacity": 7}, _execute("capacity", {"host_available_subagents": 7}))
        self.assertEqual({"capacity": 2}, _execute("capacity", {"host_available_subagents": 7, "active_writers": 1,
                                                               "configured_writers": 3}))
        self.manifest["capacity"] = {"host_available_subagents": 0}
        self.add_record("writer")
        self.assertEqual(["thread_capacity"], cli.admission("view", self.manifest)["waiting"][0]["reasons"])

    def test_actual_light_qa_claim_preserves_original_qa_scope_metadata(self):
        """Light QA同一完整包可领取；临时就绪投影不删除正式审查范围。"""
        path = self.add_record("qa-request", level="Light", task_type="qa")
        before = json.loads(path.read_bytes())
        self.assertIn("reviewed_ui_changes", before)
        # 先证明错误QA范围不能被临时投影静默删除；拒绝时原记录字节保持。
        self.modify(path, lambda value: value.update(reviewed_ui_changes=["forged-ui-scope"]))
        invalid = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "record helper rejected"):
            cli.admission("claim", self.manifest, self.key(path))
        self.assertEqual(invalid, path.read_bytes())
        path.write_text(json.dumps(before), encoding="utf-8")
        self.refresh(path)
        result = cli.admission("claim", self.manifest, self.key(path))
        self.assertEqual("claimed", result["status"])
        after = json.loads(path.read_bytes())
        self.assertEqual("qa", after["task"]["task_type"])
        self.assertEqual(before["reviewed_ui_changes"], after["reviewed_ui_changes"])
        self.assertEqual("RUNNING", after["task"]["state"])

    def test_light_claim_and_handoff_require_the_same_bound_solution_as_ready(self):
        pending = self.add_record("pending", level="Light")
        other = self.add_record("other", owned="src/two", lock="two", level="Light")
        decision = {"id": "refund", "content": "退款必须回到原支付账户。"}
        self.modify(pending, lambda value: value["task"].update(solution_decisions=[decision]))
        self.assertEqual([self.key(other)], cli.admission("view", self.manifest)["candidates"])
        with self.assertRaisesRegex(ValueError, "not an admitted"):
            cli.admission("claim", self.manifest, self.key(pending))
        command = [*PYTHON, str(PACK / "lib/task_graph_cli.py")]
        export = subprocess.run([*command, "task", "--input", str(pending)], capture_output=True, text=True)
        self.assertEqual(2, export.returncode, export.stderr)
        approval = {"request_id": "pending", "task_id": "api", **decision}
        result = subprocess.run([*command, "update", "--input", str(pending), "--expect-sha256",
                                 records.digest(pending.read_bytes()), "--patch", "-"],
                                input=json.dumps({"approve_solutions": [approval]}), capture_output=True, text=True)
        self.assertEqual(0, result.returncode, result.stderr)
        # 同一正文、同名任务复制到另一请求，不能用旧门领取。之后把两包放回同一
        # 请求，同时声明不同正文，则跨记录准入必须指出冲突。
        granted = json.loads(pending.read_bytes())["approved_gates"]
        def replay(value):
            value["task"]["solution_decisions"] = [decision]
            value["approved_gates"] = granted
        self.modify(other, replay)
        self.refresh(pending)
        self.assertEqual([self.key(pending)], cli.admission("view", self.manifest)["candidates"])
        # 两份独立权威对同一请求/正文原先都已批准。只撤回其中一份后，另一份旧
        # 批准不能通过联合领取；第三个不依赖此决定的流程仍可执行。
        self.modify(other, lambda value: value["task"].update(request_id="pending"))
        separate = self.add_record("separate", owned="src/third", lock="third", level="Light")
        for operation in ("revoke_solutions", "approve_solutions"):
            change = subprocess.run([*command, "update", "--input", str(pending), "--expect-sha256",
                                     records.digest(pending.read_bytes()), "--patch", "-"],
                                    input=json.dumps({operation: [approval]}), capture_output=True, text=True)
            self.assertEqual(0, change.returncode, change.stderr)
            self.refresh(pending)
            if operation == "revoke_solutions":
                self.assertEqual([self.key(separate)], cli.admission("view", self.manifest)["candidates"])
                with self.assertRaisesRegex(ValueError, "not an admitted"):
                    cli.admission("claim", self.manifest, self.key(other))
        self.assertEqual("claimed", cli.admission("claim", self.manifest, self.key(pending))["status"])
        self.refresh(pending)
        self.modify(other, lambda value: value["task"].update(
            request_id="pending", solution_decisions=[{**decision, "content": "退款发至账户余额。"}]))
        result = cli.admission("view", self.manifest)
        self.assertEqual([self.key(separate)], result["candidates"])
        self.assertIn("solution_content_conflict", next(row["reasons"] for row in result["waiting"]
                                                       if row["record"] == str(other)))
        self.assertEqual("claimed", cli.admission("claim", self.manifest, self.key(separate))["status"])

    def test_registered_light_full_solution_guards_original_publish_and_handoff(self):
        from lib.harness.task_graph.solution_confirmation import bind_decisions, decision_gates
        light = self.add_record("same", level="Light")
        original = self.add_record("b", owned="src/two", lock="other")
        other_dir = self.project / "full"
        other_dir.mkdir()
        full = original.rename(other_dir / original.name)
        self.manifest["records"][-1]["path"] = str(full)
        choice = {"id": "refund", "content": "退回原账户"}
        def declare(payload):
            task = payload.get("task") or payload["tasks"][0]
            task.update(request_id="same", solution_decisions=[choice])
            bind_decisions(task)
            payload["approved_gates"].extend(decision_gates(task).values())
        for path in (light, full):
            self.modify(path, declare)
        cli_path = [*PYTHON, str(PACK / "lib/task_graph_cli.py")]
        def command(path, operation, *extra, body=None):
            return subprocess.run([*cli_path, operation, "--input", str(path), *extra],
                                  input=json.dumps(body) if body is not None else None,
                                  capture_output=True, text=True)
        approval = {"request_id": "same", "task_id": "api", **choice}
        def update(path, patch):
            return command(path, "update", "--expect-sha256", records.digest(path.read_bytes()), "--patch", "-", body=patch)
        initial = {path: path.read_bytes() for path in (light, full)}
        # 旧 update 已占用另一目录时，首次登记不能越过该锁或提前发布任何成员。
        with records._publication_lock(full):
            with self.assertRaisesRegex(ValueError, "busy"):
                cli.admission("bind-solutions", self.manifest)
        with patch("lib.harness.task_graph.shared_solution_records.os.replace", side_effect=OSError("cannot publish membership")):
            with self.assertRaisesRegex(OSError, "cannot publish"):
                cli.admission("bind-solutions", self.manifest)
        self.assertEqual(initial, {path: path.read_bytes() for path in (light, full)})
        self.assertEqual(1, cli.admission("bind-solutions", self.manifest)["changed_decisions"])
        self.assertEqual(initial, {path: path.read_bytes() for path in (light, full)})
        # 同一清单重复登记无副作用。原单包旧入口直接撤回后，未被写入的 Full 也无法使用旧门。
        self.assertEqual(0, cli.admission("bind-solutions", self.manifest)["changed_decisions"])
        # 注册后，Light 的旧单文件更新还要取得 Full 所在的另一目录锁。
        with records._publication_lock(full):
            refused = update(light, {"revoke_solutions": [approval]})
            self.assertEqual(2, refused.returncode, refused.stderr)
            self.assertIn("busy", refused.stderr)
        result = update(light, {"revoke_solutions": [approval]})
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(initial[full], full.read_bytes())
        self.assertEqual([], json.loads(command(full, "ready").stdout)["ready"])
        self.assertEqual(2, command(full, "task", "--task-id", "api").returncode)
        self.assertEqual(2, update(full, {"tasks": {"api": {"set": {"state": "RUNNING"}}}}).returncode)
        self.refresh(light)
        with self.assertRaisesRegex(ValueError, "not an admitted"):
            cli.admission("claim", self.manifest, self.key(full))
        result = update(light, {"approve_solutions": [{**approval, "source_ref": "user:refund-confirmed"}]})
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("user:refund-confirmed", json.loads(light.read_bytes())["solution_approval_sources"].values())
        self.refresh(light)
        self.assertEqual("claimed", cli.admission("claim", self.manifest, self.key(full))["status"])
        saved = light.read_bytes()
        for patch_body in ({"revoke_solutions": [approval]},
                           {"tasks": {"api": {"set": {"solution_decisions": [{**choice, "content": "改为余额"}]}}}}):
            refused = update(light, patch_body)
            self.assertEqual(2, refused.returncode, refused.stderr)
            self.assertIn("running or delivered", refused.stderr)
            self.assertEqual(saved, light.read_bytes())
        # 模拟 PM 归档该副本、从当前调度清单移出。登记的成员仍须回读；无关项目工作
        # 可继续，不能因为同一目录的一个请求暂时缺档而让其它请求的领取也失败。
        independent = self.add_record("independent", owned="src/third", lock="independent", level="Light")
        full.rename(full.with_suffix(".archived"))
        self.manifest["records"] = [entry for entry in self.manifest["records"] if entry["path"] != str(full)]
        self.assertEqual([self.key(independent)], cli.admission("view", self.manifest)["candidates"])
        self.assertEqual("claimed", cli.admission("claim", self.manifest, self.key(independent))["status"])
        self.assertEqual(2, command(light, "task").returncode)

    def test_capacity_one_skips_revoked_shared_writer_inside_full_record(self):
        from lib.harness.task_graph.solution_confirmation import bind_decisions, decision_gates
        full = self.add_record("full")
        light = self.add_record("light", level="Light", owned="src/peer", lock="peer")
        choice = {"id": "payment", "content": "款项原路退回"}
        for path in (full, light):
            value = json.loads(path.read_bytes())
            writer = value.get("task") or value["tasks"][0]
            writer["request_id"] = "shared-request"
            if path == full:
                # 两个 Writer 的原图容量为 1。第一个按 ID 排在前面，第二个使用
                # 独立路径、语义锁和合同，撤回邻居的方案后仍应取得这个名额。
                independent = copy.deepcopy(writer)
                independent.update(id="z-independent", agent_alias="fixture-independent",
                                   owned_paths=["src/independent"], semantic_locks=["independent"])
                for doc in independent["controlled_document_access"]["documents"]:
                    doc["applies_to"] = list(independent["owned_paths"])
                value["tasks"].append(independent)
                value["capacity"] = 1
                self.manifest["records"][0]["execution_roots"]["z-independent"] = str(self.project)
            writer["solution_decisions"] = [choice]
            bind_decisions(writer)
            value["approved_gates"].extend(decision_gates(writer).values())
            path.write_text(json.dumps(value), encoding="utf-8")
            self.refresh(path)
        self.assertEqual("bound", cli.admission("bind-solutions", self.manifest)["status"])
        entry = [*PYTHON, str(PACK / "lib/task_graph_cli.py")]
        def ready():
            result = subprocess.run([*entry, "ready", "--input", str(full)], capture_output=True, text=True)
            self.assertEqual(0, result.returncode, result.stderr)
            return json.loads(result.stdout)["ready"]
        self.assertEqual(["api"], ready())
        revoked = subprocess.run([*entry, "update", "--input", str(light), "--expect-sha256",
                                  records.digest(light.read_bytes()), "--patch", "-"],
                                 input=json.dumps({"revoke_solutions": [
                                     {"request_id": "shared-request", "task_id": "api", **choice}]}),
                                 capture_output=True, text=True)
        self.assertEqual(0, revoked.returncode, revoked.stderr)
        self.refresh(light)
        self.assertEqual(["z-independent"], ready())
        self.manifest["capacity"].update(configured_writers=1, configured_subagents=1)
        key = {"record": str(full), "request_id": "shared-request", "task_id": "z-independent"}
        self.assertEqual([key], cli.admission("view", self.manifest)["candidates"])
        self.assertEqual("claimed", cli.admission("claim", self.manifest, key)["status"])

    def test_unbound_claim_reserves_the_native_slot_before_agent_creation(self):
        a = self.add_record("a")
        self.add_record("b", owned="src/two", lock="other")
        self.manifest["capacity"].update(configured_subagents=8, configured_writers=8, host_available_subagents=1)
        cli.admission("claim", self.manifest, self.key(a))
        self.refresh(a)
        held = cli.admission("view", self.manifest)
        self.assertEqual([], held["candidates"])
        self.assertEqual(1, held["unbound_claims"])
        self.assertEqual(0, held["remaining_subagent_slots"])

    def test_claim_duplicate_unknown_and_confirmed_failure_release_use_original_state_and_sha(self):
        path = self.add_record("a", level="Light", state="READY")
        key = self.key(path)
        receipt = cli.admission("claim", self.manifest, key)
        self.assertEqual("RUNNING", json.loads(path.read_bytes())["task"]["state"])
        self.assertNotIn("agent_ref", json.loads(path.read_bytes())["task"])
        with self.assertRaisesRegex(ValueError, "fingerprint changed"):
            cli.admission("claim", self.manifest, key)
        self.refresh(path)
        with self.assertRaisesRegex(ValueError, "not an admitted"):
            cli.admission("claim", self.manifest, key)
        held = path.read_bytes()
        malformed = {**receipt, "prior_state": []}
        with self.assertRaisesRegex(ValueError, "invalid prior_state"):
            cli.admission("release", self.manifest, receipt=malformed, outcome="definitely_not_created")
        # 已领取的名额不依赖本轮候选排序，也不依赖新的宿主空位。
        self.manifest["capacity"]["host_available_subagents"] = 0
        with patch.object(cli.admission_rules, "select_candidates", side_effect=AssertionError("unexpected ranking")):
            retained = cli.admission("release", self.manifest, receipt=receipt, outcome="unknown")
            self.assertEqual(held, path.read_bytes())
            result = cli.admission("release", self.manifest, receipt=receipt, outcome="definitely_not_created")
        self.assertEqual("retained", retained["status"])
        self.assertEqual("READY", result["state"])
        self.assertEqual("READY", json.loads(path.read_bytes())["task"]["state"])
        with self.assertRaises(ValueError):
            cli.admission("release", self.manifest, receipt=receipt, outcome="definitely_not_created")

    def test_direct_unknown_managed_codex_release_recognizes_its_receipt(self):
        from lib.hosts.dispatch_contract import CODEX_ACK, ManagedCreationDispatch

        path = self.add_record("retained", level="Light")
        policy = ManagedCreationDispatch("codex")
        receipt = cli.admission("claim", self.manifest, self.key(path), policy=policy, pool_operation=True,
                                prepare_claim=lambda _: None)
        self.refresh(path)
        before = path.read_bytes()
        for marker in (CODEX_ACK, CODEX_ACK + ":writer:" + "a" * 64):
            observation = cli.admission("release", self.manifest, receipt={**receipt, "dispatch_marker": marker},
                                        outcome="unknown", policy=policy)
            self.assertEqual("retained", observation["status"])
        with self.assertRaisesRegex(ValueError, "unexpected AGY"):
            cli.admission("release", self.manifest, receipt={**receipt, "dispatch_marker": CODEX_ACK + ":bad"},
                          outcome="unknown", policy=policy)
        with self.assertRaisesRegex(ValueError, "current PM task pool"):
            cli.admission("release", self.manifest, receipt={**receipt, "dispatch_marker": CODEX_ACK},
                          outcome="definitely_not_created", policy=policy)
        self.assertEqual(before, path.read_bytes())

    def test_release_checks_related_qa_and_native_identity_without_ranking_candidates(self):
        original = self.add_record("release", level="Light")
        receipt = cli.admission("claim", self.manifest, self.key(original))
        self.refresh(original)
        held = original.read_bytes()
        first = self.add_record("qa-one", level="Light", task_type="qa")
        second = self.add_record("qa-two", level="Light", task_type="qa")
        for path in (first, second):
            self.modify(path, lambda source: source["task"].update(request_id="release"))
        with self.assertRaisesRegex(ValueError, "one QA task per request"):
            cli.admission("release", self.manifest, receipt=receipt, outcome="definitely_not_created")
        self.manifest["records"].pop()
        writer = self.add_record("peer", level="Light")
        reference = {"host": "codex", "agent_id": "same-instance"}
        for path in (first, writer):
            self.modify(path, lambda source: source["task"].update(request_id="release", state="RUNNING", agent_ref=reference))
        with self.assertRaisesRegex(ValueError, "agent_ref is shared"):
            cli.admission("release", self.manifest, receipt=receipt, outcome="definitely_not_created")
        self.assertEqual(held, original.read_bytes())

    def test_sha_change_bound_or_retired_claim_cannot_release_or_spawn_again(self):
        path = self.add_record("a")
        key = self.key(path)
        receipt = cli.admission("claim", self.manifest, key)
        self.modify(path, lambda value: value["tasks"][0].update(agent_ref={"host": "codex", "agent_id": "/fixture/a"}))
        # 原生创建已成功但后续绑定/发布失败都不能被当作“确定未创建”自动释放。
        with self.assertRaisesRegex(ValueError, "release requires"):
            cli.admission("release", self.manifest, receipt=receipt, outcome="definitely_not_created")
        self.assertEqual([], cli.admission("view", self.manifest)["candidates"])
        self.modify(path, lambda value: value["tasks"][0].update(agent_retired=True))
        result = cli.admission("view", self.manifest)
        self.assertEqual(1, result["active_writers"])
        self.assertIn("agent_retired", result["waiting"][0]["reasons"])

    def test_duplicate_sources_handoff_packs_agent_identity_and_forged_validation_are_rejected(self):
        # 原 pin 的 ready 必须先完成完整校验，坏 schema/tasks 不可先触发物理
        # owned_paths 投影；此处调用真实校验 helper，只监测投影边界是否被进入。
        for invalid in ("schema_version", "tasks"):
            with self.subTest(invalid_before_resource_projection=invalid):
                self.manifest["records"] = []
                broken = self.add_record("invalid")
                self.modify(broken, lambda value: value.update({invalid: 1 if invalid == "schema_version" else None}))
                with patch.object(cli, "_resource_identity", side_effect=AssertionError("invalid contract reached projection")) as projection:
                    with self.assertRaisesRegex(ValueError, "record helper rejected"):
                        cli.admission("view", self.manifest)
                    projection.assert_not_called()
        self.manifest["records"] = []
        path = self.add_record("a", state="RUNNING")
        other = self.add_record("b", state="BUILD_VERIFIED", owned="src/two", lock="other")
        self.manifest["records"].append(copy.deepcopy(self.manifest["records"][0]))
        with self.assertRaisesRegex(ValueError, "duplicate authoritative"):
            cli.admission("view", self.manifest)
        self.manifest["records"].pop()
        for source in (path, other):
            self.modify(source, lambda value: value["tasks"][0].update(agent_ref={"host": "codex", "agent_id": "/same"}))
        with self.assertRaisesRegex(ValueError, "shared across"):
            cli.admission("view", self.manifest)
        self.manifest["records"][0]["validated"] = True
        with self.assertRaisesRegex(ValueError, "requires exactly"):
            cli.admission("view", self.manifest)
        self.manifest["records"][0].pop("validated")
        from lib.harness.task_graph.cli import export_task_pack
        self.modify(path, lambda value: None)
        path.write_text(json.dumps(export_task_pack(json.loads(path.read_bytes()), "api")))
        self.refresh(path)
        with self.assertRaisesRegex(ValueError, "Full handoff"):
            cli.admission("view", self.manifest)

    def test_all_record_sha_rechecked_under_lock_and_failed_publish_keeps_claim(self):
        a = self.add_record("a")
        self.add_record("b", owned="src/two", lock="other")
        query = cli._query
        def drift_after_ready(payload, root, command):
            result = query(payload, root, command)
            if command == "ready" and payload.get("tasks", [{}])[0].get("request_id") == "b":
                # 最后一条记录已真实就绪后，较早读取的 A 发生字节漂移；初始
                # ready 不能被当作已领取，仍须在原协作锁内拒绝后续 CAS。
                a.write_bytes(a.read_bytes() + b"\n")
            return result
        with patch.object(cli, "_query", side_effect=drift_after_ready), self.assertRaisesRegex(ValueError, "changed during"):
            cli.admission("claim", self.manifest, self.key(a))
        self.assertEqual("DECLARED", json.loads(a.read_bytes())["tasks"][0]["state"])
        self.refresh(a)
        receipt = cli.admission("claim", self.manifest, self.key(a))
        self.refresh(a)
        original_payload = json.loads(a.read_bytes())
        binding_patch = {"tasks": {"api": {"set": {"agent_ref": {"host": "codex", "agent_id": "/fixture/observed"}}}}}
        with self.assertRaisesRegex(ValueError, "fingerprint differs"):
            cli._helper(original_payload, self.project,
                        ["update", "--input", str(a), "--root", str(self.project), "--patch", "-",
                         "--expect-sha256", receipt["previous_sha256"]], json.dumps(binding_patch).encode())
        self.assertNotIn("agent_ref", json.loads(a.read_bytes())["tasks"][0])
        self.assertEqual("RUNNING", json.loads(a.read_bytes())["tasks"][0]["state"])
        # 用真实记录的父目录发布锁制造 CAS 发布失败，验证不会偷偷释放已有领取。
        with directory_lock(self.project, "taskgraph"), self.assertRaisesRegex(ValueError, "helper rejected"):
            cli.admission("release", self.manifest, receipt=receipt, outcome="definitely_not_created")
        self.assertEqual("RUNNING", json.loads(a.read_bytes())["tasks"][0]["state"])

    def test_project_claim_lock_rejects_concurrent_writer_without_blocking_view(self):
        path = self.add_record("a")
        manifest = self.workspace / "manifest.json"
        manifest.write_text(json.dumps(self.manifest))
        with cli._project_lock(self.project):
            # 使用真实另一个进程竞争同一短锁，不能用进程内嵌套模拟领取互斥。
            competing = subprocess.run([*PYTHON, str(PACK / "lib/dispatch_admission_cli.py"), "claim", "--input", str(manifest),
                                        "--record", str(path), "--request-id", "a", "--task-id", "api"],
                                       env=self.environment, cwd=self.project, capture_output=True, text=True, timeout=30)
            self.assertEqual(2, competing.returncode, competing.stdout + competing.stderr)
            self.assertEqual([self.key(path)], cli.admission("view", self.manifest)["candidates"])

    def test_lost_update_result_retains_real_published_claim_without_automatic_retry(self):
        path = self.add_record("a")
        run = subprocess.run
        updates = []
        def lose_result(command, *args, **kwargs):
            result = run(command, *args, **kwargs)
            if "update" in command:
                updates.append(command)
                # 实际子进程已经完成原 CAS，模拟调用者未收到其结果的边界。
                # 这里不是把 mock 当原生启动：只验证真实磁盘发布后的未知结果。
                raise subprocess.TimeoutExpired(command, 120)
            return result
        with patch.object(cli.subprocess, "run", side_effect=lose_result), self.assertRaisesRegex(ValueError, "inspect original record"):
            cli.admission("claim", self.manifest, self.key(path))
        self.assertEqual(1, len(updates))
        self.assertEqual("RUNNING", json.loads(path.read_bytes())["tasks"][0]["state"])
        self.refresh(path)
        self.assertEqual([], cli.admission("view", self.manifest)["candidates"])

    def test_full_qa_uses_existing_request_barrier_and_shared_thread_capacity(self):
        path = self.add_record("a", state="RUNNING")
        def append_qa(value):
            from tests.harness.task_graph.test_scheduler_boundaries import v2_task
            value["tasks"].append(v2_task({"id": "qa", "request_id": "a", "task_type": "qa", "state": "DECLARED",
                "depends_on": [], "blocks": [], "gates": [], "owned_paths": [], "semantic_locks": []}))
        self.modify(path, append_qa)
        self.manifest["records"][0]["execution_roots"]["qa"] = str(self.project)
        qa_key = {"record": str(path), "request_id": "a", "task_id": "qa"}
        self.assertEqual([], cli.admission("view", self.manifest)["candidates"])
        self.modify(path, lambda value: value["tasks"][0].update(state="BUILD_VERIFIED"))
        self.modify(path, lambda value: value.update(active_paths=[], active_semantic_locks=[]))
        self.assertEqual([qa_key], cli.admission("view", self.manifest)["candidates"])
        claimed = cli.admission("claim", self.manifest, qa_key)
        self.assertEqual("claimed", claimed["status"])
        self.refresh(path)
        self.assertEqual(1, cli.admission("view", self.manifest)["active_subagents"])
        self.assertEqual(0, cli.admission("view", self.manifest)["active_writers"])

    def test_actual_cli_rejects_same_request_duplicate_qa_before_any_claim(self):
        """复现两个合法空owned/locks的QA；真实核心校验先拒绝，view/claim均不写记录。"""
        from tests.harness.task_graph.test_scheduler_boundaries import v2_task
        path = self.add_record("a", state="BUILD_VERIFIED")
        def append_reviewers(value):
            for task_id in ("qa1", "qa2"):
                value["tasks"].append(v2_task({"id": task_id, "request_id": "a", "task_type": "qa",
                    "state": "DECLARED", "depends_on": [], "blocks": [], "gates": [],
                    "owned_paths": [], "semantic_locks": []}))
        self.modify(path, append_reviewers)
        self.manifest["records"][0]["execution_roots"].update(qa1=str(self.project), qa2=str(self.project))
        manifest = self.workspace / "duplicate-reviewers.json"
        manifest.write_text(json.dumps(self.manifest), encoding="utf-8")
        before = path.read_bytes()
        for command, task_id in (("view", None), ("claim", "qa1"), ("claim", "qa2")):
            arguments = [*PYTHON, str(PACK / "lib/dispatch_admission_cli.py"), command, "--input", str(manifest)]
            if task_id:
                arguments.extend(["--record", str(path), "--request-id", "a", "--task-id", task_id])
            rejected = subprocess.run(arguments, env=self.environment, cwd=self.project,
                                      capture_output=True, text=True, timeout=30)
            self.assertEqual(2, rejected.returncode, rejected.stdout + rejected.stderr)
            self.assertIn("one QA task per request", rejected.stderr)
            self.assertEqual(before, path.read_bytes())

    def test_cross_record_qa_identity_stays_unique_including_history_and_requests_remain_independent(self):
        original = self.add_record("original-review", level="Light", task_type="qa")
        second = self.add_record("second-review", level="Light", task_type="qa")
        self.assertEqual([self.key(original), self.key(second)], cli.admission("view", self.manifest)["candidates"])
        self.modify(second, lambda value: value["task"].update(request_id="original-review"))
        for state in ("DECLARED", "RUNNING", "QA_PASSED", "FAILED"):
            self.modify(original, lambda value: value["task"].update(state=state))
            before = (original.read_bytes(), second.read_bytes())
            for command in ("view", "claim"):
                with self.subTest(state=state, command=command), self.assertRaisesRegex(ValueError, "one QA task per request"):
                    cli.admission(command, self.manifest, self.key(second) if command == "claim" else None)
            self.assertEqual(before, (original.read_bytes(), second.read_bytes()))

    def test_original_reviewer_delta_review_preserves_identity_and_idempotent_running_update(self):
        """复查更新同一QA，不能重新claim或换绑；既有失败恢复及幂等状态语义保留。"""
        path = self.add_record("review", level="Light", task_type="qa")
        self.assertEqual("claimed", cli.admission("claim", self.manifest, self.key(path))["status"])
        reference = {"host": "codex", "agent_id": "fixture-original-reviewer"}
        def update(fields):
            return subprocess.run([*PYTHON, str(PACK / "lib/task_graph_cli.py"), "update", "--input", str(path),
                "--expect-sha256", records.digest(path.read_bytes()), "--patch", "-"],
                input=json.dumps({"tasks": {"api": {"set": fields}}}), env=self.environment,
                cwd=self.project, capture_output=True, text=True, timeout=30)
        for fields in ({"agent_ref": reference}, {"state": "RUNNING", "agent_ref": reference},
                       {"state": "FAILED"}, {"state": "RUNNING"}, {"state": "QA"}):
            observed = update(fields)
            self.assertEqual(0, observed.returncode, observed.stdout + observed.stderr)
        before = path.read_bytes()
        rejected = update({"agent_ref": {**reference, "agent_id": "another-reviewer"}})
        self.assertEqual(2, rejected.returncode, rejected.stdout + rejected.stderr)
        self.assertEqual(before, path.read_bytes())
        self.refresh(path)
        self.assertEqual([], cli.admission("view", self.manifest)["candidates"])
        with self.assertRaisesRegex(ValueError, "not an admitted"):
            cli.admission("claim", self.manifest, self.key(path))
        self.assertEqual(reference, json.loads(path.read_bytes())["task"]["agent_ref"])

    def test_actual_git_scopes_share_reviewer_across_worktrees_but_not_other_repositories(self):
        """以真实Git共同目录投影身份，同名request跨仓独立、跨worktree仍属同请求。"""
        from lib.harness.dispatch.admission import select_candidates
        def git(root, *arguments):
            return subprocess.run(["git", "-C", str(root), *arguments], check=True,
                                  capture_output=True, text=True).stdout.strip()
        git(self.project, "init", "-q")
        git(self.project, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "--allow-empty", "-qm", "fixture")
        worktree = self.workspace / "review-worktree"
        git(self.project, "worktree", "add", "--detach", "-q", str(worktree), "HEAD")
        other = self.workspace / "independent-project"
        other.mkdir()
        git(other, "init", "-q")
        path = self.add_record("shared-request", level="Light", task_type="qa")
        original = json.loads(path.read_bytes())
        views = []
        for index, root in enumerate((self.project, worktree, other)):
            source = root / f"review-{index}.json"
            source.write_text(json.dumps(original), encoding="utf-8")
            manifest = {**self.manifest, "project_root": str(root), "records": [{"path": str(source),
                "sha256": records.digest(source.read_bytes()), "execution_roots": {"api": str(root)}}]}
            views.append(cli._load(manifest)[1][0])
        self.assertEqual(views[0].semantic_scope, views[1].semantic_scope)
        self.assertNotEqual(views[0].semantic_scope, views[2].semantic_scope)
        with self.assertRaisesRegex(ValueError, "one QA task per request"):
            select_candidates(tuple(views[:2]), self.manifest["capacity"])
        admitted = select_candidates((views[0], views[2]), self.manifest["capacity"])
        self.assertEqual(2, len(admitted["candidates"]))

    def test_actual_source_cli_and_invalid_schema_return_json_exit_two(self):
        path = self.add_record("a")
        manifest = self.workspace / "manifest.json"
        manifest.write_text(json.dumps(self.manifest))
        result = subprocess.run([*PYTHON, str(PACK / "lib/dispatch_admission_cli.py"), "claim", "--input", str(manifest),
                                 "--record", str(path), "--request-id", "a", "--task-id", "api"],
                                env=self.environment, cwd=self.project, capture_output=True, text=True, timeout=30)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertEqual("claimed", json.loads(result.stdout)["status"])
        manifest.write_text("[]")
        failed = subprocess.run([*PYTHON, str(PACK / "lib/dispatch_admission_cli.py"), "claim", "--input", str(manifest)],
                                env=self.environment, capture_output=True, text=True, timeout=30)
        self.assertEqual(2, failed.returncode)
        self.assertIn("error", json.loads(failed.stderr))

    def test_source_commands_cannot_claim_start_or_bind_a_codex_default_task(self):
        path = self.add_record("default-probe", task_type="evidence")
        self.modify(path, lambda payload: payload["tasks"][0].update(role="default"))
        before = path.read_bytes()
        manifest = self.workspace / "manifest.json"
        manifest.write_text(json.dumps(self.manifest))
        pool_state = self.workspace / "pool-state"
        pool_state.mkdir(mode=0o700)
        environment = {**self.environment, "AWF_TASK_POOL_STATE_HOME": str(pool_state)}

        rejected = subprocess.run([*PYTHON, str(PACK / "lib/dispatch_admission_cli.py"), "claim", "--input", str(manifest),
                                   "--record", str(path), "--request-id", "default-probe", "--task-id", "api"],
                                  cwd=self.project, env=environment, capture_output=True, text=True, timeout=30)
        self.assertEqual(2, rejected.returncode, rejected.stdout + rejected.stderr)
        self.assertIn("verified Codex package", json.loads(rejected.stderr)["error"])

        for fields, issue in (({"state": "RUNNING"}, "native creation claim"),
                              ({"agent_ref": {"host": "codex", "agent_id": "fixture"}}, "native creation first binding")):
            with self.subTest(fields=fields):
                patch = {"tasks": {"api": {"set": fields}}}
                rejected = subprocess.run(
                    [*PYTHON, str(PACK / "lib/task_graph_cli.py"), "update", "--input", str(path),
                     "--expect-sha256", records.digest(before), "--patch", "-"],
                    cwd=self.project, env=environment, input=json.dumps(patch), capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(2, rejected.returncode, rejected.stdout + rejected.stderr)
                self.assertIn(issue, json.loads(rejected.stderr)["error"])
                self.assertEqual(before, path.read_bytes())

    def test_actual_worktree_roots_separate_paths_but_share_semantic_locks(self):
        def git(*args):
            subprocess.run(["git", "-C", str(self.project), *args], check=True, capture_output=True)
        git("init", "-q")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "--allow-empty", "-qm", "fixture")
        head = subprocess.check_output(["git", "-C", str(self.project), "rev-parse", "HEAD"], text=True).strip()
        roots = []
        for name in ("worker-a", "worker-b", "integration-a", "integration-b"):
            root = self.workspace / name
            git("worktree", "add", "--detach", "-q", str(root), head)
            roots.append(root)
        a = self.add_record("a", state="RUNNING")
        b = self.add_record("b", lock="other")
        for path, root, integration in ((a, roots[0], roots[2]), (b, roots[1], roots[3])):
            def bind(value):
                request_id = value["tasks"][0]["request_id"]
                value["tasks"][0]["execution_workspace"] = {"root": str(root), "base_revision": head, "head_revision": None}
                value["worktree_integrations"] = {request_id: {"root": str(integration), "target_branch": "main",
                    "target_base": head, "head_revision": None, "verification": []}}
            self.modify(path, bind)
            next(item for item in self.manifest["records"] if item["path"] == str(path))["execution_roots"]["api"] = str(root)
        self.assertEqual([self.key(b)], cli.admission("view", self.manifest)["candidates"])
        other_entry = copy.deepcopy(self.manifest)
        other_entry["project_root"] = str(roots[0])
        manifest = self.workspace / "worktree-entry.json"
        manifest.write_text(json.dumps(other_entry))
        git_root = Path(cli._git_identity(self.project))
        git_names = set(git_root.iterdir())
        # 同 Git 项目从另一个 worktree 进入也必须命中同一临界区；锁本身
        # 仍位于系统 scratch，不能把 .git 当成新的资源账本或状态目录。
        with cli._project_lock(self.project) as scope:
            self.assertEqual(scope, cli._git_identity(roots[0]))
            competing = subprocess.run([*PYTHON, str(PACK / "lib/dispatch_admission_cli.py"), "claim", "--input", str(manifest),
                                        "--record", str(b), "--request-id", "b", "--task-id", "api"],
                                       env=self.environment, cwd=roots[0], capture_output=True, text=True, timeout=30)
            self.assertEqual(2, competing.returncode, competing.stdout + competing.stderr)
        self.assertEqual(git_names, set(git_root.iterdir()))
        self.modify(b, lambda value: value["tasks"][0].update(semantic_locks=["api"]))
        result = cli.admission("view", self.manifest)
        self.assertEqual([], result["candidates"])
        self.assertIn("semantic_lock_conflict", result["waiting"][1]["reasons"])
        other_entry["records"] = copy.deepcopy(self.manifest["records"])
        self.assertEqual([], cli.admission("view", other_entry)["candidates"])
        self.manifest["records"][1]["execution_roots"]["api"] = str(self.project)
        with self.assertRaisesRegex(ValueError, "differs from original"):
            cli.admission("view", self.manifest)

    def test_native_name_equivalence_conflicts_for_existing_and_not_yet_created_resources(self):
        """使用当前真实卷判断大小写别名，覆盖不存在叶以及不存在中间目录。"""
        existing = self.project / "CaseArea"
        existing.mkdir()
        leaf = existing / "Existing.py"
        leaf.write_text("fixture\n")
        insensitive = (self.project / "casearea/existing.PY").exists()
        for first, second in (("CaseArea/Existing.py", "casearea/existing.PY"),
                              ("CaseArea/NotYet/New.py", "casearea/notyet/NEW.PY")):
            with self.subTest(first=first, second=second):
                self.manifest["records"] = []
                self.add_record("a", state="RUNNING", owned=first, lock="")
                candidate = self.add_record("b", owned=second, lock="")
                projected = cli.admission("view", self.manifest)
                if insensitive:
                    self.assertEqual([], projected["candidates"])
                    self.assertIn("path_conflict", projected["waiting"][1]["reasons"])
                else:
                    self.assertEqual([self.key(candidate)], projected["candidates"])

    def test_sensitive_names_stay_distinct_and_unknown_future_names_lock_the_existing_parent(self):
        """只验证已核实规则的映射合同，不把注入的策略冒充敏感卷实机验收。"""
        first = self.project / "NotYet/One.py"
        second = self.project / "notyet/ONE.PY"
        with patch.object(cli, "_directory_case_sensitive", return_value=True):
            self.assertFalse(cli._resource_identity(first, {}).overlaps(cli._resource_identity(second, {})))
        with patch.object(cli, "_directory_case_sensitive", return_value=None):
            self.assertTrue(cli._resource_identity(first, {}).overlaps(
                cli._resource_identity(self.project / "independent/new.py", {})))
        # 大小写规则不能证明未创建 Unicode 名称的卷规范化规则；保守占住现有父树。
        with patch.object(cli, "_directory_case_sensitive", return_value=True):
            self.assertTrue(cli._resource_identity(self.project / "新文件.py", {}).overlaps(
                cli._resource_identity(first, {})))

    def test_future_directory_children_do_not_inherit_the_existing_parents_case_rule(self):
        """仅第一不存在分量的父规则已知，未来目录内的 Foo/foo 必须保守冲突。"""
        with patch.object(cli, "_directory_case_sensitive", return_value=True):
            first = cli._resource_identity(self.project / "FutureCaseDir214/Foo.py", {})
            second = cli._resource_identity(self.project / "FutureCaseDir214/foo.py", {})
            self.assertTrue(first.overlaps(second))
            # 敏感父目录内不同的第一分量仍独立，不能粗锁整个项目。
            other = cli._resource_identity(self.project / "futureCaseDir214/Foo.py", {})
            self.assertFalse(first.overlaps(other))


    def test_worktree_qa_uses_its_original_request_integration_root(self):
        """QA 不伪造 writer-only execution_workspace，从请求集成记录选择审查树。"""
        from tests.harness.task_graph.test_scheduler_boundaries import v2_task
        def git(*arguments):
            return subprocess.run(["git", "-C", str(self.project), *arguments], check=True,
                                  capture_output=True, text=True).stdout.strip()
        git("init", "-q")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "--allow-empty", "-qm", "fixture")
        head = git("rev-parse", "HEAD")
        for request_id in ("a", "b"):
            writer = self.workspace / (request_id + "-writer")
            integration = self.workspace / (request_id + "-integration")
            for execution in (writer, integration):
                git("worktree", "add", "--detach", "-q", str(execution), head)
            path = self.add_record(request_id, state="BUILD_VERIFIED", owned="src/" + request_id, lock="")
            def bind(value):
                value["tasks"][0]["execution_workspace"] = {"root": str(writer), "base_revision": head, "head_revision": head}
                value["tasks"].append(v2_task({"id": "qa", "request_id": request_id, "task_type": "qa", "state": "DECLARED",
                    "depends_on": [], "blocks": [], "gates": [], "owned_paths": [], "semantic_locks": []}))
                value["worktree_integrations"] = {request_id: {"root": str(integration), "target_branch": "main",
                    "target_base": head, "head_revision": head,
                    "verification": [{"command": "fixture-key-entry", "exit_code": 0,
                                      "log_ref": "fixture-contract-only", "head_revision": head}]}}
            self.modify(path, bind)
            next(item for item in self.manifest["records"] if item["path"] == str(path))["execution_roots"] = {
                "api": str(writer), "qa": str(integration)}
        projected = cli.admission("view", self.manifest)
        self.assertEqual(["qa", "qa"], [item["task_id"] for item in projected["candidates"]])
        qa = projected["candidates"][0]
        claimed = cli.admission("claim", self.manifest, qa)
        self.assertEqual("claimed", claimed["status"])
        original = json.loads(Path(qa["record"]).read_bytes())
        self.assertNotIn("execution_workspace", original["tasks"][1])
        self.assertEqual("RUNNING", original["tasks"][1]["state"])
        self.refresh(Path(qa["record"]))
        self.manifest["records"][0]["execution_roots"]["qa"] = str(self.project)
        with self.assertRaisesRegex(ValueError, "differs from original"):
            cli.admission("view", self.manifest)



    def test_actual_plugin_helper_views_current_record_and_claim_requires_the_pm_pool(self):
        installed = plugin_fixture(self.workspace)
        path = self.add_record("a")
        manifest = self.workspace / "plugin-manifest.json"
        manifest.write_text(json.dumps(self.manifest), encoding="utf-8")
        command = plugin_helper(installed, self.project, "lib/dispatch_admission_cli.py")
        pool_state = self.workspace / "pool-state"
        pool_state.mkdir(mode=0o700)
        self.environment.update(AWF_TASK_POOL_STATE_HOME=str(pool_state), PLUGIN_DATA=str(pool_state / "codex"))
        def invoke(*arguments, environment=None):
            return subprocess.run([*command, *arguments, "--input", str(manifest)], cwd=self.project,
                                  env=self.environment if environment is None else environment,
                                  text=True, capture_output=True, timeout=60)
        observed = invoke("view")
        self.assertEqual(0, observed.returncode, observed.stdout + observed.stderr)
        self.assertEqual([self.key(path)], json.loads(observed.stdout)["candidates"])
        before = path.read_bytes()
        for value in (None, {}, {"core_version": "2.1.4", "content_id": "0" * 64, "manifest_sha256": "0" * 64}):
            self.modify(path, lambda payload: payload.update(runtime_binding=value))
            manifest.write_text(json.dumps(self.manifest), encoding="utf-8")
            rejected = invoke("view")
            self.assertEqual(2, rejected.returncode, rejected.stdout + rejected.stderr)
            self.assertIn("runtime_binding", rejected.stderr)
        path.write_bytes(before)
        self.refresh(path)
        manifest.write_text(json.dumps(self.manifest), encoding="utf-8")
        for name in ("AGENT_WORKFLOW_RUNTIME_BINDING", "AGENT_WORKFLOW_PROJECT_ROOT",
                     "AGENT_WORKFLOW_CONFIG_PATH", "AGENT_WORKFLOW_CORE_ROOT"):
            with self.subTest(central_environment=name):
                rejected = invoke("view", environment={**self.environment, name: "legacy-context"})
                self.assertEqual(2, rejected.returncode, rejected.stdout + rejected.stderr)
                self.assertIn("central", rejected.stderr)
                self.assertEqual(before, path.read_bytes())
        marker = self.project / ".agent-workflow/runtime.json"
        marker.parent.mkdir()
        marker.write_bytes(b"{}")
        rejected = invoke("view")
        self.assertEqual(2, rejected.returncode, rejected.stdout + rejected.stderr)
        self.assertIn("central", rejected.stderr)
        self.assertEqual(before, path.read_bytes())
        marker.unlink()
        marker.parent.rmdir()
        target = ("--record", str(path), "--request-id", "a", "--task-id", "api")
        rejected = invoke("claim", *target)
        self.assertEqual(2, rejected.returncode, rejected.stdout + rejected.stderr)
        self.assertIn("PM task pool", rejected.stderr)
        self.assertEqual(before, path.read_bytes())

        pool = plugin_helper(installed, self.project, "lib/task_pool_cli.py")
        # 用同一个原件和包走登记池，证明独立入口的拒绝不影响合法领取。
        claimed = subprocess.run(
            [*pool, "claim", "--root", str(self.project), "--pm-id", "codex:admission-fixture", *target,
             "--register", "--expect-sha256", records.digest(before), "--configured-subagents", "4",
             "--configured-writers", "3", "--host-available-subagents", "4"],
            cwd=self.project, env=self.environment,
            text=True, capture_output=True, timeout=60,
        )
        self.assertEqual(0, claimed.returncode, claimed.stdout + claimed.stderr)
        self.assertEqual("claimed", json.loads(claimed.stdout)["status"])
        self.assertNotIn("runtime_binding", json.loads(path.read_bytes()))
        # 准入可以单独调用记录子进程。即使旧命令薄入口仍完整，也必须复核迁移后的实现。
        self.refresh(path)
        manifest.write_text(json.dumps(self.manifest), encoding="utf-8")
        implementation = installed / "lib/harness/task_graph/cli.py"
        implementation.write_bytes(implementation.read_bytes() + b"\n# modified test fixture\n")
        direct = subprocess.run(
            [sys.executable, "-I", "-B", str(installed / "lib/dispatch_admission_cli.py"),
             "view", "--input", str(manifest)],
            cwd=self.project, env={**self.environment, "AGENT_WORKFLOW_PLUGIN_ROOT": str(installed)},
            text=True, capture_output=True, timeout=60,
        )
        self.assertEqual(2, direct.returncode, direct.stdout + direct.stderr)
        self.assertIn("SHA-256", direct.stderr)
        print("PLUGIN_ADMISSION: actual packaged view and pool claim; standalone claim and old bindings rejected; "
              "native creation unverified", flush=True)

    def test_old_binding_never_calls_bridge_or_manager_even_without_plugin_environment(self):
        path = self.add_record("a")
        self.modify(path, lambda payload: payload.update(runtime_binding={"unexpected": "old core"}))
        # 应在本地资源守卫明确拒绝；禁止启动任何记录helper或访问旧中央内容库。
        with patch.object(cli.subprocess, "run", side_effect=AssertionError("helper must not start")):
            # 非Git项目身份查询也是只读进程，因此只直接进入同包调用边界做负控。
            with self.assertRaisesRegex(ValueError, "runtime_binding"):
                cli._invocation(json.loads(path.read_bytes()), self.project, ["ready"])

    def test_unlisted_external_activity_reserves_unknown_subtrees_and_semantic_resources(self):
        path = self.add_record("a", owned="unknown-child/future.py", lock="external-lock")
        self.modify(path, lambda payload: payload.update(active_paths=["unknown-child/other.py"],
                                                         active_semantic_locks=["external-lock"]))
        with patch.object(cli, "_directory_case_sensitive", return_value=None):
            observed = cli.admission("view", self.manifest)
        self.assertEqual([], observed["candidates"])
        self.assertIn("path_conflict", observed["waiting"][0]["reasons"])
        self.assertIn("semantic_lock_conflict", observed["waiting"][0]["reasons"])


    def test_two_real_claim_processes_cannot_allocate_the_same_record_twice(self):
        """同一快照由两个真实进程并发领取，仅一个原记录CAS可成功。"""
        path = self.add_record("a")
        manifest = self.workspace / "racing-manifest.json"
        manifest.write_text(json.dumps(self.manifest), encoding="utf-8")
        command = [*PYTHON, str(PACK / "lib/dispatch_admission_cli.py"), "claim", "--input", str(manifest),
                   "--record", str(path), "--request-id", "a", "--task-id", "api"]
        processes = [subprocess.Popen(command, cwd=self.project, env=self.environment,
                                      text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(2)]
        observations = [(process, *process.communicate(timeout=45)) for process in processes]
        self.assertEqual([0, 2], sorted(process.returncode for process in processes), observations)
        successes = [json.loads(stdout) for process, stdout, _ in observations if process.returncode == 0]
        self.assertEqual(1, len(successes))
        self.assertEqual("claimed", successes[0]["status"])
        task = json.loads(path.read_bytes())["tasks"][0]
        self.assertEqual("RUNNING", task["state"])
        self.assertNotIn("agent_ref", task)
        print("CLAIM_RACE: two actual processes, one CAS claim, no native agent created", flush=True)


if __name__ == "__main__":
    unittest.main()
