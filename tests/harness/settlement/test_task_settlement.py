"""只用request自有夹具验证原记录原子结算；原生模型观察由独立补验负责。"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from lib.harness.task_graph import records
from lib.harness.dispatch import task_pool
from lib.harness.dispatch.continuation import active, continuation
from lib.harness.task_graph.model import TaskGraphError, Task, validate_graph
from lib.harness.task_graph.cli import _execute, export_task_pack, pack_snapshot, replace_pack_task
from tests.harness.dispatch.test_agent_continuation import PACK, PYTHON
from tests.harness.dispatch.test_dispatch_admission import plugin_fixture, plugin_helper
from tests.harness.task_graph.test_task_graph_records import graph


class TaskSettlementTest(unittest.TestCase):
    def setUp(self):
        # 受管验证器来自已安装包，源码夹具应从本工作树解析模块和规范。
        # 实际插件用例另行加载刚构建的包，退出用例时恢复调用方环境。
        self.enterContext(patch.dict(os.environ))
        os.environ.pop("AGENT_WORKFLOW_PLUGIN_ROOT", None)
        self.temporary = tempfile.TemporaryDirectory(prefix="settlement-", dir=os.environ.get("AWF_TEST_SCRATCH"))
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.source = self.root / "record.json"
        self.accepted = self.root / "accepted-pack.json"
        self.evidence = self.root / "result.log"
        # 此处是明确标记的测试输入，不能被作为真实原生完成或模型运行证据。
        self.evidence.write_bytes(b"fixture native completion and verification output\n")

    def fixture(self, *, kind="evidence", light=False, downstream=False, omit_commands=False):
        payload = graph()
        task = payload["tasks"][0]
        if kind != "writer":
            task.pop("controlled_document_projection", None)
        task.update(task_type=kind, state="RUNNING", agent_ref={"host": "codex", "agent_id": "fixture-native-a"})
        if omit_commands:
            task.pop("verification_commands")
        payload.update(active_paths=["src/one", "external/"], active_semantic_locks=["api", "external-lock"])
        if downstream:
            other = copy.deepcopy(task)
            other.pop("controlled_document_projection", None)
            other.update(id="next", agent_alias="fixture-next", task_type="read_only", state="DECLARED",
                         depends_on=["api"], blocks=[])
            other.pop("agent_ref")
            task["blocks"] = ["next"]
            payload["tasks"].append(other)
        if light:
            payload = export_task_pack(payload, "api")
            payload["task"]["workflow_level"] = "Light"
        self.source.write_text(json.dumps(payload), encoding="utf-8")
        pack = copy.deepcopy(payload) if light else export_task_pack(payload, "api")
        self.accepted.write_text(json.dumps(pack), encoding="utf-8")
        return payload, self.settlement_patch(task)

    def settlement_patch(self, task):
        """仅为当前已冻结接受包构造结果夹具；不声称执行了真实原生模型。"""
        evidence = {"path": str(self.evidence), "sha256": records.digest(self.evidence.read_bytes())}
        sha = records.digest(self.accepted.read_bytes())
        reference = task["agent_ref"]
        verification = [{"command": command, "exit_code": 0, "evidence": evidence}
                        for command in task.get("verification_commands", [])]
        value = {"schema_version": 1, "agent_ref": reference,
                 "task_pack": {"path": str(self.accepted), "sha256": sha},
                 "completion": {"state": "completed", "agent_ref": reference, "task_pack_sha256": sha, "evidence": evidence},
                 "result": {"task_pack_sha256": sha, "evidence": [evidence]},
                 "verification": verification,
                 "retire": True}
        return {"tasks": {"api": {"settle": value}}}

    def first_dispatch(self, *, kind="evidence", light=False):
        """真实走claim、导出未绑定包和单独bind；原生create返回值只用明确夹具表示。

        这与从已绑定记录反造接受包不同：传给新实例的原字节在create之前已固定，
        后续绑定和交接评估不得改写它，也不能为补入创建后才有的ID要求重新接受。
        """
        from lib.harness.dispatch.admission_cli import admission
        payload = graph()
        task = payload["tasks"][0]
        if kind != "writer":
            task.pop("controlled_document_projection", None)
        task["task_type"] = kind
        if light:
            payload = export_task_pack(payload, "api")
            payload["task"]["workflow_level"] = "Light"
        self.source.write_text(json.dumps(payload), encoding="utf-8")
        manifest = {"schema_version": 1, "project_root": str(self.root),
                    "records": [{"path": str(self.source), "sha256": records.digest(self.source.read_bytes()),
                                 "execution_roots": {"api": str(self.root)}}],
                    "capacity": {"configured_subagents": 2, "configured_writers": 1,
                                 "host_available_subagents": 2}}
        claim = admission("claim", manifest, {"record": str(self.source), "request_id": task["request_id"], "task_id": "api"})
        self.assertEqual("claimed", claim["status"])
        command = [*PYTHON, str(PACK / "lib/task_graph_cli.py"), "task", "--input", str(self.source),
                   "--output", str(self.accepted), "--expect-sha256", "missing"]
        if not light:
            command.extend(["--task-id", "api"])
        exported = subprocess.run(command, text=True, capture_output=True, timeout=60)
        self.assertEqual(0, exported.returncode, exported.stdout + exported.stderr)
        accepted = records.decode(self.accepted.read_bytes())
        self.assertEqual("RUNNING", accepted["task"]["state"])
        self.assertNotIn("agent_ref", accepted["task"])
        # 本夹具没有调用宿主工具；该ID只模拟create成功之后可观察到的返回值。
        reference = {"host": "codex", "agent_id": "fixture-native-first-create"}
        current = records.decode(self.source.read_bytes())
        bound, _ = self.invoke(current, {"tasks": {"api": {"set": {"agent_ref": reference}}}})
        self.assertEqual(0, bound.returncode, bound.stderr)
        current = records.decode(self.source.read_bytes())
        task = current.get("task") or current["tasks"][0]
        return current, self.settlement_patch(task)

    def update(self, payload, patch):
        if "task" not in payload:
            return records.update(payload, patch, None, _execute)
        def validate(command, candidate):
            return _execute(command, replace_pack_task(payload, candidate["tasks"][0]))
        result = records.update(pack_snapshot(payload), patch, None, validate)
        return replace_pack_task(payload, result["tasks"][0])

    def invoke(self, payload, patch, *, command=None, environment=None, cwd=PACK, expected=None):
        """真正通过保护CLI的已有update传输新操作，失败必须留下完整原记录。"""
        self.source.write_text(json.dumps(payload), encoding="utf-8")
        before = self.source.read_bytes()
        result = subprocess.run([*(command or [*PYTHON, str(PACK / "lib/task_graph_cli.py")]),
                                 "update", "--input", str(self.source), "--expect-sha256", expected or records.digest(before),
                                 "--patch", "-"], input=json.dumps(patch), cwd=cwd, env=environment,
                                text=True, capture_output=True, check=False, timeout=60)
        return result, before

    def test_settlement_after_scratch_reset_keeps_exact_result_receipts(self):
        payload, _ = self.fixture(light=True)
        task = payload["task"]
        work = Path(records.scratch_workspace(self.root, task["request_id"])["scratch_dir"])
        logical = work / "original.json"
        self.source.rename(logical)
        initial = records.digest(logical.read_bytes())
        pm = "codex:settlement-recovery"
        task_pool.register(self.root, pm, str(logical), initial, None)
        shutil.rmtree(work)
        self.assertFalse(logical.exists())

        verification = Path(records.scratch_workspace(self.root, "settlement-result")["scratch_dir"])
        self.accepted = self.accepted.rename(verification / self.accepted.name)
        self.evidence = self.evidence.rename(verification / self.evidence.name)
        accepted, evidence = self.accepted.read_bytes(), self.evidence.read_bytes()
        command = [*PYTHON, str(PACK / "lib/task_graph_cli.py"), "update", "--root", str(self.root),
                   "--input", str(logical), "--expect-sha256", initial, "--patch", "-"]
        self_reference = self.settlement_patch(task)
        self_reference["tasks"]["api"]["settle"]["verification"][0]["evidence"] = {
            "path": str(logical), "sha256": initial,
        }
        rejected = subprocess.run(command, input=json.dumps(self_reference), capture_output=True, text=True, timeout=60)
        self.assertEqual(2, rejected.returncode, rejected.stdout + rejected.stderr)
        self.assertIn("physically independent", rejected.stderr)
        self.assertEqual(initial, records.digest(records.read_record(logical)))
        settled = subprocess.run(command, input=json.dumps(self.settlement_patch(task)), capture_output=True,
                                 text=True, timeout=60)
        self.assertEqual(0, settled.returncode, settled.stdout + settled.stderr)
        shutil.rmtree(verification)
        self.assertEqual((accepted, evidence), (records.read_record(self.accepted), records.read_record(self.evidence)))
        view = task_pool.view(self.root, pm, path=str(logical), query=None, capacity=None)
        self.assertEqual([], view["errors"])
        row, = view["tasks"]
        self.assertEqual(("RESULT_VERIFIED", False), (row["state"], row["active"]))
        self.assertEqual(json.loads(settled.stdout)["sha256"], records.digest(records.read_record(logical)))

    def test_both_result_types_settle_full_and_light_release_only_owned_activity(self):
        for kind in ("read_only", "evidence"):
            for light in (False, True):
                payload, patch = self.fixture(kind=kind, light=light)
                before = copy.deepcopy(payload)
                result, _ = self.invoke(payload, patch)
                self.assertEqual(0, result.returncode, result.stderr)
                updated = records.decode(self.source.read_bytes())
                task = updated.get("task") or updated["tasks"][0]
                self.assertEqual("RESULT_VERIFIED", task["state"])
                self.assertTrue(task["agent_retired"])
                self.assertEqual(before.get("task", before.get("tasks", [None])[0])["agent_ref"], task["agent_ref"])
                self.assertFalse(active(task))
                self.assertEqual("blocked", continuation(task, "codex", "idle")["action"])
                self.assertIn("RESULT_VERIFIED settlement:", task["acceptance_evidence"][-1])
                if not light:
                    self.assertEqual(["external/"], updated["active_paths"])
                    self.assertEqual(["external-lock"], updated["active_semantic_locks"])
                self.assertEqual(before, payload)

    def test_both_result_types_can_settle_full_and_light_without_declared_commands(self):
        for kind in ("read_only", "evidence"):
            for light in (False, True):
                with self.subTest(kind=kind, light=light):
                    payload, patch = self.fixture(kind=kind, light=light, omit_commands=True)
                    accepted, evidence = self.accepted.read_bytes(), self.evidence.read_bytes()
                    result, _ = self.invoke(payload, patch)
                    self.assertEqual(0, result.returncode, result.stderr)
                    updated = records.decode(self.source.read_bytes())
                    task = updated.get("task") or updated["tasks"][0]
                    self.assertEqual("RESULT_VERIFIED", task["state"])
                    self.assertNotIn("verification_commands", task)
                    self.assertEqual(accepted, self.accepted.read_bytes())
                    self.assertEqual(evidence, self.evidence.read_bytes())

    def test_omitted_commands_still_require_valid_settlement_evidence(self):
        invalid = (
            ("missing verification", lambda value: value.pop("verification"), "missing or unsupported fields"),
            ("null verification", lambda value: value.update(verification=None), "cover each current command"),
            ("undeclared command", lambda value: value["verification"].append({"command": "extra", "exit_code": 0,
             "evidence": value["completion"]["evidence"]}), "cover each current command"),
            ("missing completion evidence", lambda value: value["completion"].pop("evidence"), "settle.completion has missing"),
            ("missing result evidence", lambda value: value["result"].pop("evidence"), "settle.result has missing"),
            ("empty result evidence", lambda value: value["result"].update(evidence=[]), "non-empty evidence"),
        )
        for case, mutate, error in invalid:
            with self.subTest(case=case):
                payload, patch = self.fixture(omit_commands=True)
                mutate(patch["tasks"]["api"]["settle"])
                result, before = self.invoke(payload, patch)
                self.assertEqual(2, result.returncode, result.stdout + result.stderr)
                self.assertIn(error, result.stderr)
                self.assertEqual(before, self.source.read_bytes())

    def test_explicit_non_list_verification_commands_are_rejected(self):
        payload, _ = self.fixture(omit_commands=True)
        task = payload["tasks"][0]
        # 两份合同都显式声明无效值，直接验证记录层的结算校验。
        accepted = records.decode(self.accepted.read_bytes())
        accepted["task"]["verification_commands"] = None
        self.accepted.write_text(json.dumps(accepted), encoding="utf-8")
        patch = self.settlement_patch(task)
        task["verification_commands"] = None
        with self.assertRaisesRegex(TaskGraphError, "cover each current command"):
            self.update(payload, patch)

    def test_first_native_creation_accepts_pre_binding_pack_and_legitimate_closeout_metadata(self):
        for kind in ("read_only", "evidence"):
            for light in (False, True):
                with self.subTest(kind=kind, light=light):
                    self.accepted.unlink(missing_ok=True)
                    payload, change = self.first_dispatch(kind=kind, light=light)
                    accepted_bytes = self.accepted.read_bytes()
                    metadata = {"handoff_assessment": {"independent_qa": "not_required" if light else "required",
                                "documentation": "not_required", "reason": "当前只读结果的实际交接评估"},
                                "acceptance_evidence": ["已核实当前结果，完整证据保留在结果日志"]}
                    recorded, _ = self.invoke(payload, {"tasks": {"api": {"set": metadata}}})
                    self.assertEqual(0, recorded.returncode, recorded.stderr)
                    current = records.decode(self.source.read_bytes())
                    settled, _ = self.invoke(current, change)
                    self.assertEqual(0, settled.returncode, settled.stderr)
                    task = records.decode(self.source.read_bytes())
                    task = task.get("task") or task["tasks"][0]
                    self.assertEqual("RESULT_VERIFIED", task["state"])
                    self.assertEqual(metadata["acceptance_evidence"], task["acceptance_evidence"][:-1])
                    self.assertEqual(accepted_bytes, self.accepted.read_bytes())

    def test_pre_binding_acceptance_keeps_scope_approvals_and_completion_identity_strict(self):
        payload, change = self.first_dispatch()
        mutations = (
            lambda p, s: p["tasks"][0]["input_contracts"].append("未被原实例接受的新范围"),
            lambda p, s: p.update(approved_gates=[]),
            lambda p, s: s["completion"].update(agent_ref={"host": "codex", "agent_id": "other-native-instance"}),
        )
        for index, mutate in enumerate(mutations):
            current, patch_value = copy.deepcopy(payload), copy.deepcopy(change)
            mutate(current, patch_value["tasks"]["api"]["settle"])
            with self.subTest(index=index):
                rejected, before = self.invoke(current, patch_value)
                self.assertEqual(2, rejected.returncode, rejected.stdout + rejected.stderr)
                self.assertEqual(before, self.source.read_bytes())

    def test_bound_accepted_pack_cannot_claim_another_native_identity_or_drop_contract(self):
        for mutation in ("wrong-reference", "empty-task"):
            payload, change = self.fixture()
            pack = records.decode(self.accepted.read_bytes())
            if mutation == "wrong-reference":
                pack["task"]["agent_ref"] = {"host": "codex", "agent_id": "other-native-instance"}
            else:
                pack["task"] = {}
            self.accepted.write_text(json.dumps(pack), encoding="utf-8")
            sha = records.digest(self.accepted.read_bytes())
            value = change["tasks"]["api"]["settle"]
            value["task_pack"]["sha256"] = sha
            value["completion"]["task_pack_sha256"] = sha
            value["result"]["task_pack_sha256"] = sha
            with self.subTest(mutation=mutation):
                rejected, before = self.invoke(payload, change)
                self.assertEqual(2, rejected.returncode, rejected.stdout + rejected.stderr)
                self.assertEqual(before, self.source.read_bytes())

    def test_refuses_unknown_running_old_scope_unbound_and_failed_or_changed_evidence(self):
        mutations = (
            lambda p, s: s["completion"].update(state="running"),
            lambda p, s: s["completion"].update(state="unknown"),
            lambda p, s: s["completion"].update(agent_ref={"host": "codex", "agent_id": "other"}),
            lambda p, s: s.update(agent_ref={"host": "claude", "agent_id": "fixture-native-a"}),
            lambda p, s: s["completion"].update(task_pack_sha256="0" * 64),
            lambda p, s: s["result"].update(task_pack_sha256="0" * 64),
            lambda p, s: p["tasks"][0].pop("agent_ref"),
            lambda p, s: p["tasks"][0]["input_contracts"].append("new accepted scope"),
            lambda p, s: s["verification"][0].update(exit_code=1),
            lambda p, s: s.update(verification=[]),
            lambda p, s: s["task_pack"].update(sha256="0" * 64),
            lambda p, s: s["completion"]["evidence"].update(sha256="0" * 64),
            lambda p, s: s["result"].update(evidence=[]),
            lambda p, s: s.update(retire="true"),
            lambda p, s: p.update(approved_gates=[]),
            lambda p, s: p["standards_contract"].update(index_fingerprint="f" * 64),
        )
        for index, mutate in enumerate(mutations):
            payload, patch = self.fixture()
            mutate(payload, patch["tasks"]["api"]["settle"])
            with self.subTest(index=index), self.assertRaises((TaskGraphError, ValueError)):
                self.update(payload, patch)
        payload, patch = self.fixture()
        self.evidence.unlink()
        with self.assertRaises(ValueError):
            self.update(payload, patch)

    def test_safe_pack_read_rejects_links_duplicate_json_and_oversized_inputs(self):
        payload, patch = self.fixture()
        target = self.root / "pack-target.json"
        target.write_bytes(self.accepted.read_bytes())
        self.accepted.unlink()
        self.accepted.symlink_to(target)
        with self.assertRaises(ValueError):
            self.update(payload, patch)
        self.accepted.unlink()
        for body in (b'{"schema_version":2,"schema_version":2}', b"x" * (4 * 1024 * 1024 + 1), b"[]"):
            self.accepted.write_bytes(body)
            patch["tasks"]["api"]["settle"]["task_pack"]["sha256"] = records.digest(body)
            with self.subTest(body_size=len(body)), self.assertRaises(ValueError):
                self.update(payload, patch)

    def test_only_settle_can_enter_result_state_and_no_writer_or_qa_gate_is_bypassed(self):
        payload, patch = self.fixture()
        invalid = (
            {"tasks": {"api": {"set": {"state": "RESULT_VERIFIED"}}}},
            {"tasks": {"api": {**patch["tasks"]["api"], "set": {"state": "RUNNING"}}}},
            {**patch, "capacity": 20},
        )
        for change in invalid:
            with self.subTest(change=change), self.assertRaises(TaskGraphError):
                self.update(payload, change)
        for kind in ("writer", "qa"):
            payload, patch = self.fixture(kind=kind)
            with self.subTest(kind=kind), self.assertRaisesRegex(TaskGraphError, "read_only or evidence"):
                self.update(payload, patch)
            with self.assertRaisesRegex(TaskGraphError, "RESULT_VERIFIED"):
                validate_graph([Task("invalid", "request", task_type=kind, state="RESULT_VERIFIED")])

    def test_current_result_records_reject_legacy_writer_success_states_and_manual_completion(self):
        """3.0结果态通过身份/证据闭环产生，历史原文件仍保留为普通只读资料。"""
        for kind in ("read_only", "evidence"):
            for light in (False, True):
                for destination in ("BUILD_VERIFIED", "QA_SCOPE_READY", "QA", "RESULT_VERIFIED"):
                    payload, _ = self.fixture(kind=kind, light=light)
                    change = {"tasks": {"api": {"set": {"state": destination}}}}
                    rejected, before = self.invoke(payload, change)
                    self.assertEqual(2, rejected.returncode, rejected.stdout + rejected.stderr)
                    self.assertEqual(before, self.source.read_bytes())
                    if destination != "RESULT_VERIFIED":
                        task = payload.get("task") or payload["tasks"][0]
                        task["state"] = destination
                        with self.assertRaisesRegex(TaskGraphError, "RESULT_VERIFIED"):
                            _execute("validate", payload)


    def _assert_record_evidence_alias_rejected(self, alias: Path):
        """真实原CLI分别验证所有证据位置，拒绝发生在发布前且原文件字节不变。"""
        for field in ("task_pack", "completion", "result", "verification"):
            payload, patch = self.fixture(light=True)
            settle = patch["tasks"]["api"]["settle"]
            source = {"path": str(alias), "sha256": records.digest(self.source.read_bytes())}
            if field == "task_pack":
                settle["task_pack"] = source
                settle["completion"]["task_pack_sha256"] = source["sha256"]
                settle["result"]["task_pack_sha256"] = source["sha256"]
            elif field == "result":
                settle["result"]["evidence"] = [source]
            elif field == "verification":
                settle["verification"][0]["evidence"] = source
            else:
                settle["completion"]["evidence"] = source
            with self.subTest(field=field):
                rejected, before = self.invoke(payload, patch)
                self.assertEqual(2, rejected.returncode, rejected.stdout + rejected.stderr)
                self.assertIn("physically independent", rejected.stderr)
                self.assertEqual(before, self.source.read_bytes())
                self.assertFalse(list(self.root.glob(".*.workflow-*")))

    def test_publish_rejects_original_record_as_any_new_settlement_evidence(self):
        self._assert_record_evidence_alias_rejected(self.source)



    def test_evidence_changed_after_settlement_calculation_is_rejected_inside_publish_lock(self):
        """模拟计算成功到CAS之间的真实证据漂移，原记录和临时发布文件都须保留原状。"""
        payload, change = self.fixture(light=True)
        before = self.source.read_bytes()
        settled = self.update(payload, change)
        self.evidence.write_bytes(b"changed evidence after acceptance calculation\n")
        with self.assertRaisesRegex(TaskGraphError, "fingerprint changed"):
            records.publish(self.source, json.dumps(settled).encode("utf-8"), records.digest(before))
        self.assertEqual(before, self.source.read_bytes())
        self.assertFalse(list(self.root.glob(".*.workflow-*")))

    def test_independent_snapshots_survive_and_ordinary_publication_contract_is_unchanged(self):
        payload, patch = self.fixture(light=True)
        pack_bytes, log_bytes = self.accepted.read_bytes(), self.evidence.read_bytes()
        result, _ = self.invoke(payload, patch)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertEqual(pack_bytes, self.accepted.read_bytes())
        self.assertEqual(log_bytes, self.evidence.read_bytes())
        self.assertEqual(patch["tasks"]["api"]["settle"]["task_pack"]["sha256"], records.digest(self.accepted.read_bytes()))
        # 普通bytes/JSON和新文件不是结算协议；不以字节魔法更改publish API。
        ordinary = self.root / "ordinary.json"
        for body in (b"ordinary bytes\n", b'{"ordinary":true}', b'{"ordinary":false}',
                     b'{"schema_version":2,"task":{"id":"ordinary","state":"RUNNING","task_type":[]}}',
                     b'{"schema_version":2,"task":{"id":"ordinary","state":"RESULT_VERIFIED","task_type":[]}}'):
            expected = records.digest(ordinary.read_bytes()) if ordinary.exists() else "missing"
            self.assertTrue(records.publish(ordinary, body, expected))
            self.assertEqual(body, ordinary.read_bytes())
            self.assertFalse(records.publish(ordinary, body, records.digest(body)))
        exported = self.root / "completed-export.json"
        self.assertTrue(records.publish(exported, self.source.read_bytes(), "missing"))
        # 后续非结算更新不重查所有历史来源；本测试只删除自有日志模拟过期来源。
        completed = records.decode(self.source.read_bytes())
        completed["task"]["acceptance_evidence"].append("ordinary later evidence reference")
        self.evidence.unlink()
        self.assertTrue(records.publish(self.source, json.dumps(completed).encode("utf-8"),
                                        records.digest(self.source.read_bytes())))

    def test_completed_scope_change_requires_pending_and_retirement_does_not_complete_running(self):
        payload, patch = self.fixture()
        retired = self.update(payload, {"tasks": {"api": {"set": {"agent_retired": True}}}})
        self.assertTrue(active(retired["tasks"][0]))
        self.assertEqual(set(payload["active_paths"]), set(retired["active_paths"]))
        completed = self.update(retired, patch)
        with self.assertRaisesRegex(TaskGraphError, "pending state"):
            self.update(completed, {"tasks": {"api": {"append": {"input_contracts": ["new scope"]}}}})
        with self.assertRaisesRegex(TaskGraphError, "retired"):
            self.update(completed, {"tasks": {"api": {"set": {"state": "RUNNING"}}}})
        self.assertFalse(_execute("qa-ready", completed)["qa_ready"])

    def test_declared_expected_negative_control_and_observation_only_need_no_fake_shell_check(self):
        for commands in ([], [{"run": "fixture-negative", "expected": "demonstrate declared failure"}]):
            payload, patch = self.fixture()
            payload["tasks"][0]["verification_commands"] = commands
            self.accepted.write_text(json.dumps(export_task_pack(payload, "api")), encoding="utf-8")
            settle = patch["tasks"]["api"]["settle"]
            sha = records.digest(self.accepted.read_bytes())
            settle["task_pack"]["sha256"] = sha
            settle["completion"]["task_pack_sha256"] = sha
            settle["result"]["task_pack_sha256"] = sha
            settle["verification"] = [] if not commands else [{"command": "fixture-negative", "exit_code": 1,
                "expected": commands[0]["expected"], "evidence": settle["completion"]["evidence"]}]
            self.assertEqual("RESULT_VERIFIED", self.update(payload, patch)["tasks"][0]["state"])

    def test_source_cli_stale_cas_keeps_original_and_success_unblocks_downstream(self):
        from lib.harness.dispatch.admission_cli import admission

        payload, patch = self.fixture(downstream=True, omit_commands=True)
        (self.root / "src/one").mkdir(parents=True)
        (self.root / "external").mkdir()
        manifest = {"schema_version": 1, "project_root": str(self.root),
                    "records": [{"path": str(self.source), "sha256": records.digest(self.source.read_bytes()),
                                 "execution_roots": {"api": str(self.root), "next": str(self.root)}}],
                    "capacity": {"configured_subagents": 1, "configured_writers": 1, "host_available_subagents": 1}}
        waiting = admission("view", manifest)
        self.assertEqual(1, waiting["active_subagents"])
        self.assertEqual([], waiting["candidates"])
        next_task = next(item for item in waiting["waiting"] if item["task_id"] == "next")
        self.assertIn("record_gates_dependencies_locks_or_qa", next_task["reasons"])
        self.assertIn("thread_capacity", next_task["reasons"])
        failed, before = self.invoke(payload, patch, expected="0" * 64)
        self.assertEqual(2, failed.returncode)
        self.assertEqual(before, self.source.read_bytes())
        passed, _ = self.invoke(payload, patch)
        self.assertEqual(0, passed.returncode, passed.stderr)
        body = self.source.read_bytes()
        updated = records.decode(body)
        self.assertEqual("RESULT_VERIFIED", updated["tasks"][0]["state"])
        self.assertEqual(["external/"], updated["active_paths"])
        self.assertEqual(["external-lock"], updated["active_semantic_locks"])
        self.assertEqual(["next"], _execute("ready", updated)["ready"])
        manifest["records"][0]["sha256"] = records.digest(body)
        admitted = admission("view", manifest)
        self.assertEqual(0, admitted["active_subagents"])
        self.assertEqual(["next"], [candidate["task_id"] for candidate in admitted["candidates"]])

    def test_full_resume_after_writer_acceptance_stops_at_the_current_scope(self):
        from tests.harness.dispatch.test_writer_qa_handoff import WriterQAHandoffTest

        fixture = WriterQAHandoffTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.start()
        self.assertEqual("qa_scope_required", fixture.advance(codex_rollout=fixture.rollout(), scope=None)["qa"]["reason"])
        before = task_pool.resume_view(fixture.root, fixture.pm)
        checkpoint, = before["qa_checkpoints"]
        self.assertEqual(("qa_scope_required", "provide_exact_review_scope", []),
                         (checkpoint["phase"], checkpoint["next_action"], checkpoint["pending_writer_ids"]))
        self.assertEqual("build_verified", checkpoint["writers"][0]["phase"])
        self.assertEqual([], before["accepted"])
        self.assertEqual("ready", fixture.advance()["qa"]["status"])
        after = task_pool.resume_view(fixture.root, fixture.pm, known_fingerprint=before["observation_sha256"])
        self.assertEqual("qa_dispatch_pending", after["qa_checkpoints"][0]["phase"])
        self.assertEqual([], after["accepted"])
        self.assertIn("resume-view", task_pool.qa_reminder(fixture.root, fixture.pm))

    def test_pending_qa_read_report_survives_recovery_but_does_not_accept_or_unlock(self):
        from lib.harness.dispatch import task_delivery
        from tests.harness.dispatch.test_qa_settlement import QASettlementTest

        fixture = QASettlementTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.start()
        binding = {"status": "bound", "target": fixture.target, "agent_ref": fixture.reviewer()["agent_ref"]}
        grant = task_delivery.issue_bound(fixture.root, fixture.pm, binding, installed=None)

        def view():
            data = task_pool.resume_view(fixture.root, fixture.pm, request_id=fixture.target["request_id"])
            self.assertFalse(data["accepted"] or data["confirmed_reports"])
            row, = (item for item in data["in_flight"] if item["task_id"] == "qa")
            self.assertTrue(row["active"])
            return data["qa_checkpoints"][0]

        def stop(text):
            return task_pool.qa_reminder(fixture.root, fixture.pm, codex_stop={
                "last_assistant_message": text, "stop_hook_active": False})

        before = fixture.sha
        issued = view()
        self.assertEqual("task_read_pending", issued["phase"])
        self.assertFalse(issued["blocker_reported"])
        line = issued["blocker_report"]
        self.assertNotIn(str(fixture.root), line)
        self.assertNotIn(before, line)
        # 主会话直接给出当前完整报告，不应先强制它继续一轮才允许去重。
        self.assertEqual("", stop("实施验证已完成。\n" + line))
        self.assertTrue(view()["blocker_reported"])
        self.assertEqual("", stop("unrelated follow-up"))
        self.assertEqual(before, fixture.sha)

        # 私有签收改变了阶段，但不改写任务原件。复读前一行不能消除新的待办。
        task_delivery.read_task(fixture.root, fixture.pm, fixture.agent, fixture.target["request_id"], "qa",
                                grant["delivery_credential"], installed=None)
        self.assertEqual(before, fixture.sha)
        self.assertIn("resume-view", stop(line))
        current = view()
        self.assertEqual("qa_receipt_pending", current["phase"])
        self.assertFalse(current["blocker_reported"])
        self.assertNotEqual(line, current["blocker_report"])
        fixture.update({"tasks": {"qa": {"withdraw": {"reason": "fixture user request"}}}})
        self.assertEqual("", stop("status"))
        self.assertEqual("qa_unavailable", view()["phase"])

    def test_codex_stop_scopes_approvals_and_sources_to_the_pending_review(self):
        from lib.harness.dispatch import task_delivery
        from lib.harness.task_graph.solution_confirmation import bind_decisions, record_approvals
        from tests.harness.dispatch.test_qa_settlement import QASettlementTest

        fixture = QASettlementTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        source = fixture.fixture.ordinary_source()
        _, writer, qa = source["tasks"]
        other, reviewer = copy.deepcopy(writer), copy.deepcopy(qa)
        other.update(id="other", request_id="neighbor", agent_alias="other-writer", state="DECLARED",
                     depends_on=[], owned_paths=["src/other.py"])
        for document in other["controlled_document_access"]["documents"]:
            document["applies_to"] = other["owned_paths"]
        reviewer.update(id="other-qa", request_id="neighbor", agent_alias="other-reviewer", state="BLOCKED")
        source["tasks"][-1:-1] = [other, reviewer]
        qa["gates"].append("platform_security_prompt")
        source["approved_gates"].append("platform_security_prompt")

        def decision(task):
            task["solution_decisions"] = [{"id": "rule", "content": "Fixture choice"}]
            bind_decisions(task)
            return {"task_id": task["id"], "request_id": task["request_id"], **task["solution_decisions"][0]}

        current, neighbor = decision(writer), decision(other)
        record_approvals(source, [current], operation="approve_solutions")
        with patch.object(fixture.fixture, "ordinary_source", return_value=source):
            fixture.start()
        binding = {"status": "bound", "target": fixture.target, "agent_ref": fixture.reviewer()["agent_ref"]}
        task_delivery.issue_bound(fixture.root, fixture.pm, binding, installed=None)

        def view():
            result = task_pool.resume_view(fixture.root, fixture.pm, request_id=qa["request_id"])
            self.assertFalse(result["accepted"] or result["confirmed_reports"])
            row, = (item for item in result["in_flight"] if item["task_id"] == "qa")
            self.assertTrue(row["active"])
            self.assertEqual(binding["agent_ref"], row["agent_ref"])
            checkpoint, = result["qa_checkpoints"]
            self.assertEqual("task_read_pending", checkpoint["phase"])
            return checkpoint

        def stop(answer):
            before = fixture.sha
            notice = task_pool.qa_reminder(fixture.root, fixture.pm, codex_stop={
                "last_assistant_message": answer, "stop_hook_active": False})
            self.assertEqual(before, fixture.sha)
            return notice

        def review():
            return export_task_pack(fixture.load(), "qa", root=fixture.root,
                                    record_path=fixture.original)["qa_checkpoint_fingerprint"]

        def unchanged():
            self.assertEqual(initial, review())
            self.assertTrue(view()["blocker_reported"])
            self.assertEqual("", stop("unrelated question"))

        def changed(previous):
            self.assertIn("resume-view", stop(previous))
            checkpoint = view()
            self.assertFalse(checkpoint["blocker_reported"])
            line = checkpoint["blocker_report"]
            self.assertNotEqual(previous, line)
            self.assertEqual("", stop(line))
            self.assertTrue(view()["blocker_reported"])
            self.assertEqual("", stop("unrelated question"))
            return line

        initial = review()
        line = view()["blocker_report"]
        self.assertEqual("", stop(line))
        fixture.update({"approve_solutions": [{**neighbor, "source_ref": "fixture:neighbor"}]})
        unchanged()
        fixture.update({"revoke_solutions": [neighbor]})
        unchanged()
        # 排序扰动只用于只读观察。后续正式 replan 必须使用登记时的精确字节。
        registered = fixture.original.read_bytes()
        reordered = fixture.load()
        reordered["approved_gates"].reverse()
        try:
            fixture.write(fixture.original, reordered)
            unchanged()
        finally:
            fixture.write(fixture.original, registered)
        fixture.update({"replan": {"request_id": "neighbor", "source": "fixture:use-feature",
                                    "change_writers": {"other": {"depends_on": ["feature"]}}}})
        self.assertEqual(["other"], fixture.load()["tasks"][1]["blocks"])
        unchanged()

        # 审核人仍待签收，补入本项已有批准的来源，或改变审核人实际需要的门，都应重新报告。
        fixture.update({"approve_solutions": [{**current, "source_ref": "fixture:current"}]})
        updated = review()
        self.assertNotEqual(initial, updated)
        line = changed(line)
        without_gate = fixture.load()
        without_gate["approved_gates"].remove("platform_security_prompt")
        fixture.write(fixture.original, without_gate)
        self.assertNotEqual(updated, review())
        changed(line)

    def test_full_resume_uses_the_matching_independent_receipt_and_original_reviewer(self):
        from tests.harness.dispatch.test_qa_settlement import QASettlementTest

        for verdict in ("PASS", "FAIL"):
            with self.subTest(verdict=verdict):
                fixture = QASettlementTest()
                fixture.setUp()
                self.addCleanup(fixture.doCleanups)
                fixture.start()
                proof = fixture.proof("review", fail=verdict == "FAIL")
                path = fixture.rollout(fixture.text(proof, verdict=verdict))
                # 即使原生结果在磁盘上，未走原件收件也不得自行推断通过。
                before = task_pool.resume_view(fixture.root, fixture.pm)
                item, = before["qa_checkpoints"]
                self.assertEqual("qa_receipt_pending", item["phase"])
                self.assertEqual([], before["accepted"])
                self.assertEqual("settled", fixture.settle(proof, codex_rollout=path)["status"])
                result = task_pool.resume_view(fixture.root, fixture.pm)
                checkpoint, = result["qa_checkpoints"]
                self.assertEqual(fixture.agent, checkpoint["agent_ref"]["agent_id"])
                if verdict == "FAIL":
                    self.assertEqual("qa_failed", checkpoint["phase"])
                    self.assertEqual([], result["accepted"])
                    self.assertIn("resume-view", task_pool.qa_reminder(fixture.root, fixture.pm))
                    continue
                self.assertEqual("qa_passed", checkpoint["phase"])
                self.assertEqual(proof["handoff"], checkpoint["evidence"])
                self.assertEqual("", task_pool.qa_reminder(fixture.root, fixture.pm))
                (fixture.root / "src/foundation.py").write_text("outside the reviewed scope\n")
                revised = task_pool.resume_view(fixture.root, fixture.pm)
                self.assertEqual("qa_receipt_invalid", revised["qa_checkpoints"][0]["phase"])
                self.assertEqual([], revised["accepted"])
                # 恢复原文件后，另一份同请求 Writer 原件仍不能借用先前批次的验收。
                (fixture.root / "src/foundation.py").write_bytes(b"foundation-v1")
                self.assertEqual("", task_pool.qa_reminder(fixture.root, fixture.pm))
                extra = graph()
                extra.update(request_id=fixture.target["request_id"], active_paths=[], active_semantic_locks=[])
                extra["tasks"][0].update(request_id=extra["request_id"], state="BUILD_VERIFIED",
                                          agent_ref={"host": "codex", "agent_id": "/root/addition"})
                additional = fixture.root / "additional.json"
                ref = fixture.write(additional, extra)
                task_pool.register(fixture.root, fixture.pm, str(additional), ref["sha256"], None)
                unreviewed = task_pool.resume_view(fixture.root, fixture.pm)
                self.assertEqual([], unreviewed["accepted"])
                self.assertEqual("qa_receipt_invalid", unreviewed["qa_checkpoints"][0]["phase"])
                self.assertIn("resume-view", task_pool.qa_reminder(fixture.root, fixture.pm))

    def test_real_plugin_hook_retains_occupancy_until_existing_settle_releases_it(self):
        """实际包内 Hook 和正式任务池入口；用明确夹具代表宿主事件和证据。"""
        project = self.root / "project"
        project.mkdir()
        self.source = project / "record.json"
        # 资源节点真实存在，验证两个任务可以只因槽位不足而等待。
        (project / "src/one").mkdir(parents=True)
        (project / "src/two").mkdir()
        (project / "external").mkdir()
        unrelated = self.root / "other project"
        unrelated.mkdir()
        installed = plugin_fixture(self.root)
        (self.root / "pool").mkdir(mode=0o700)
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith("AGENT_WORKFLOW_") and key != "PYTHONPATH"}
        environment.update(TMPDIR=str(self.root), PLUGIN_ROOT=str(installed), PLUGIN_DATA=str(self.root / "codex-data"),
                           AWF_TASK_POOL_STATE_HOME=str(self.root / "pool"))
        from uuid import uuid4
        from tests.harness.dispatch.test_dispatch_admission import codex_user_role_fixture
        from tests.harness.dispatch.test_host_events import codex_startup_fixture

        native_session = str(uuid4())
        environment["CODEX_THREAD_ID"] = native_session
        pm_id = "codex:" + native_session
        capacity = ("--configured-subagents", "1", "--configured-writers", "1", "--host-available-subagents", "1")
        graph_cli = plugin_helper(installed, project, "lib/task_graph_cli.py")
        account = self.root / "native-home"
        environment.update(HOME=str(account), CODEX_HOME=str(account / ".codex"))
        roles = codex_user_role_fixture(installed, account / ".codex/agents")
        pool_cli = plugin_helper(installed, project, "lib/task_pool_cli.py", codex_roles=roles, native_home=account)
        hook_config = json.loads((installed / "hooks/hooks.json").read_bytes())
        closeout = hook_config["hooks"]["Stop"][0]["hooks"][0]["command"]

        def run(command, *args, payload=None, code=0, cwd=project, stdin=None):
            if payload is not None and not isinstance(payload, str):
                payload = json.dumps(payload)
            observed = subprocess.run([*command, *map(str, args)], cwd=cwd, env=environment,
                                      input=payload, stdin=stdin, text=True, capture_output=True, timeout=60)
            if code:
                self.assertFalse(observed.stdout, "rejected command emitted a result")
            self.assertEqual(code, observed.returncode, observed.stdout + observed.stderr)
            return observed.stdout if code == 0 else observed.stderr

        def pool(command, *args, payload=None, code=0):
            entry = (command,) if isinstance(command, str) else command
            return json.loads(run(pool_cli, *entry, "--root", project, "--pm-id", pm_id, *args,
                                  payload=payload, code=code))

        def sha():
            return records.digest(self.source.read_bytes())

        def hook(process_cwd=project, **overrides):
            event = {"hook_event_name": "Stop", "session_id": native_session, "turn_id": str(uuid4()),
                     "cwd": str(project), "stop_hook_active": False, "last_assistant_message": "UNTRUSTED COMPLETED"}
            event.update(overrides)
            return json.loads(run(["bash", "-c", closeout], payload=event, cwd=process_cwd))

        payload, _ = self.fixture(downstream=True)
        initial, next_task = payload["tasks"]
        reference = initial.pop("agent_ref")
        initial.update(state="DECLARED", blocks=[])
        next_task.update(depends_on=[], owned_paths=["src/two"], semantic_locks=["next"])
        for item in next_task["controlled_document_access"]["documents"]:
            item["applies_to"] = next_task["owned_paths"]
        payload.update(active_paths=["external/"], active_semantic_locks=["external-lock"])
        self.source.write_text(json.dumps(payload), encoding="utf-8")
        start = hook_config["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        started = json.loads(run(["bash", "-c", start], payload={"hook_event_name": "SessionStart",
            "session_id": native_session, "cwd": str(project), "source": "resume"}))
        self.assertIn(pm_id, started["hookSpecificOutput"]["additionalContext"])
        self.assertEqual({}, hook())
        self.assertFalse((self.root / "agent-workflow-request-scratch").exists())
        pool("register", "--record", self.source, "--expect-sha256", sha())
        target = ("--record", self.source, "--request-id", initial["request_id"])
        claimed = pool("claim", *target, "--task-id", initial["id"], "--expect-sha256", sha(), *capacity)
        self.accepted.unlink()
        self.assertEqual({}, hook())  # 只领取、未知原生创建结果，不触发结算。
        creation = (*target, "--task-id", initial["id"], "--claim-sha256", claimed["previous_sha256"])
        waiting = pool(("host-event", "creation"), *creation)
        name = waiting["native_arguments"]["task_name"]
        reference = {"host": "codex", "agent_id": "/root/" + name}
        folder = account / ".codex/sessions/2026/12/05"
        folder.mkdir(parents=True)
        parent = folder / f"rollout-2026-12-05T13-00-00-{native_session}.jsonl"
        _, activity = codex_startup_fixture(folder, owner=native_session, workspace=project,
            agent=reference["agent_id"], acknowledgment=waiting["startup_acknowledgment"], role=initial["role"])
        args = {"task_name": name, "agent_type": initial["role"], "fork_turns": "none"}
        rows = [{"type": "session_meta", "payload": {"cwd": str(project), "id": native_session}},
                {"type": "response_item", "payload": {"type": "function_call", "namespace": "collaboration",
                    "name": "spawn_agent", "call_id": "call_fixture", "arguments": json.dumps(args)}}, activity,
                {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "call_fixture",
                    "output": json.dumps({"task_name": reference["agent_id"]})}}]
        parent.write_text("".join(json.dumps(row) + "\n" for row in rows))
        bound = pool(("host-event", "creation"), *creation, "--native-parent-log", parent, "--native-call-id", "call_fixture")
        self.assertEqual(("bound", reference), (bound["status"], bound.get("agent_ref")))
        self.assertNotIn("delivery_credential", bound)
        self.assertNotIn("task_pack", bound)
        self.assertEqual("issued", bound["delivery_status"])
        delivery = shlex.split(bound["delivery_command"])
        waiting = pool("view", *capacity)["admission"]
        self.assertEqual(1, waiting["active_subagents"])
        self.assertEqual([], waiting["candidates"])
        pending = next(item for item in waiting["waiting"] if item["task_id"] == next_task["id"])
        self.assertEqual(["thread_capacity"], pending["reasons"])
        self.assertIn("not an admitted spawn candidate",
                      pool("claim", *target, "--task-id", next_task["id"], "--expect-sha256", sha(),
                           *capacity, code=2)["error"])
        before = self.source.read_bytes()
        reminder = hook()
        self.assertEqual("block", reminder["decision"])
        self.assertIn(pm_id, reminder["reason"])
        self.assertNotIn("UNTRUSTED COMPLETED", reminder["reason"])
        for event_overrides in (
            {"hook_event_name": "SubagentStop", "agent_id": reference["agent_id"]},
            {"agent_id": reference["agent_id"]}, {"session_id": reference["agent_id"]},
            {"session_id": "another-pm"}, {"stop_hook_active": True}, {"stop_hook_active": "false"},
        ):
            with self.subTest(event_overrides=event_overrides):
                self.assertEqual({}, hook(**event_overrides))
        self.assertEqual({}, hook(process_cwd=unrelated, cwd=str(unrelated)))
        self.assertEqual(before, self.source.read_bytes())

        # 缺失登记原件时报告查询失败，既不续行也不创建代用原件。
        displaced = self.source.with_name("displaced-record.json")
        self.source.rename(displaced)
        diagnostic = hook()
        self.assertEqual({"systemMessage"}, set(diagnostic))
        self.assertNotIn(str(self.source), diagnostic["systemMessage"])
        self.assertFalse(self.source.exists())
        displaced.rename(self.source)

        # 绑定只下发命令。PM 无权代领，即使已有完成证据，原实例取包前仍须保持占用。
        ids = ("--request-id", initial["request_id"], "--task-id", initial["id"])
        evidence = ("--completion", self.evidence, "--result", self.evidence, "--check", "0", self.evidence)
        self.assertNotIn("task_pack", run(delivery, code=2))
        blocked = pool("settle-result", *ids, *evidence, code=2)
        self.assertEqual(("blocked", True, "RUNNING"), (blocked["status"], blocked["active"], blocked["state"]))
        self.assertEqual(before, self.source.read_bytes())
        qa_cli = plugin_helper(installed, project, "lib/delivery/qa_handoff_cli.py")
        identity = ("--pm-id", pm_id, "--agent-id", reference["agent_id"], *ids)
        with patch.dict(environment, CODEX_THREAD_ID=activity["payload"]["item"]["agent_thread_id"]):
            unread = run(qa_cli, "run-verification", *identity, "--check-command", "false", code=2)
            self.assertIn("bound delivery unavailable", unread)
            delivered = json.loads(run(delivery))
            # 已签收的证据任务可以被识别，但不能当 Writer 或 Reviewer 使用。
            # 以可定位的文件充当 stdin，确保各入口不会偷读一行后再继续。
            for action, options, expected in (
                    ("run-verification", ("--check-command", "false"), "Writer or independent Reviewer"),
                    ("check-verification", ("--input", self.evidence, "--evidence-sha256", "0" * 64),
                     "Writer or independent Reviewer"),
                    ("compose", ("--input", self.source), "requires task_type qa")):
                with self.subTest(action=action), self.evidence.open("rb") as probe:
                    rejected = run(qa_cli, action, *identity, *options, stdin=probe, code=2)
                    self.assertEqual(0, probe.tell())
                    self.assertIn(expected, json.loads(rejected)["error"])
        self.assertIn("bound delivery unavailable",
                      run(qa_cli, "run-verification", *identity, "--check-command", "false", code=2))
        self.assertEqual("verified", delivered["status"])
        accepted = delivered["task_pack"]
        self.assertEqual(reference, accepted["task"]["agent_ref"])

        # 只在独立副本中注入失效字段，验证旧补丁入口不能绕过校验。正式验收使用池内交付原件。
        self.accepted.write_text(json.dumps(accepted), encoding="utf-8")
        accepted_bytes = self.accepted.read_bytes()
        # 原 PM 不能借旧式文件参数冒用子实例，也不能将离线组装当作已登记的正式验证。
        for action in ("run-verification", "check-verification", "compose"):
            with self.subTest(manual=action):
                denied = run(qa_cli, action, "--record", self.source, "--pm-id", pm_id,
                             "--agent-id", reference["agent_id"], "--task-pack", self.accepted,
                             "--task-pack-sha256", records.digest(accepted_bytes), code=2)
                self.assertIn("--task-id", denied)
        change = self.settlement_patch(accepted["task"])
        accepted["runtime_binding"] = {"unexpected": "old central record"}
        self.accepted.write_text(json.dumps(accepted), encoding="utf-8")
        rejected_change = copy.deepcopy(change)
        proof = rejected_change["tasks"]["api"]["settle"]
        wrong_sha = records.digest(self.accepted.read_bytes())
        proof["task_pack"]["sha256"] = wrong_sha
        proof["completion"]["task_pack_sha256"] = wrong_sha
        proof["result"]["task_pack_sha256"] = wrong_sha
        settle = ("update", "--input", self.source, "--expect-sha256", sha(), "--patch", "-")
        self.assertIn("runtime_binding", run(graph_cli, *settle, payload=rejected_change, code=2))
        self.assertEqual(before, self.source.read_bytes())
        self.accepted.write_bytes(accepted_bytes)
        preview = pool("settle-result", *ids, *evidence)
        self.assertEqual(("preview", True), (preview["status"], preview["active"]))
        self.assertEqual(delivered["pack_sha256"], preview["task_pack"]["sha256"])
        self.assertTrue({"--export-receipt", "--task-pack", "--task-pack-sha256"}.isdisjoint(preview["submit_args"]))
        self.assertEqual(before, self.source.read_bytes())
        published = pool("settle-result", *ids, "--accept-preview", payload=preview)
        self.assertEqual(("settled", False, sha()),
                         (published["status"], published["active"], published["record_sha256"]))
        self.assertEqual("RESULT_VERIFIED", records.decode(self.source.read_bytes())["tasks"][0]["state"])
        self.assertEqual({}, hook())  # 当前任务结算后，迟到 Stop 不触发再次结算。
        settled = self.source.read_bytes()
        run(graph_cli, *settle, payload=change, code=2)
        self.assertEqual(settled, self.source.read_bytes())
        after = pool("view", *capacity)["admission"]
        self.assertEqual(0, after["active_subagents"])
        self.assertEqual(0, after["active_writers"])
        self.assertEqual(["next"], [candidate["task_id"] for candidate in after["candidates"]], after)

        # 额外固定“名称规则未知”的文件边界，避免只在当前卷 pathconf 可用时通过。
        from lib.harness.dispatch import admission_cli
        data = {"schema_version": 1, "project_root": str(project),
                "records": [{"path": str(self.source), "sha256": sha(),
                             "execution_roots": {"api": str(project), "next": str(project)}}],
                "capacity": {"configured_subagents": 1, "configured_writers": 1, "host_available_subagents": 1}}
        with patch.object(admission_cli, "_directory_case_sensitive", return_value=None):
            unknown_names = admission_cli.admission("view", data)
        self.assertEqual(["next"], [candidate["task_id"] for candidate in unknown_names["candidates"]], unknown_names)
        claimed_next = pool("claim", *target, "--task-id", next_task["id"], "--expect-sha256", sha(), *capacity)
        self.assertEqual("claimed", claimed_next["status"])
        print("PLUGIN_SETTLEMENT: packaged Stop and pool; RESULT_VERIFIED; record slots 1->0; next claimed; native completion fixture",
              flush=True)

    def test_settlement_keeps_external_subtree_when_future_directory_names_are_unknown(self):
        """槽位释放不能解除保留的外部父树锁，空目录继续按未知名称规则保守等待。"""
        from lib.harness.dispatch import admission_cli
        project = self.root / "empty-project"
        project.mkdir()
        payload, change = self.fixture(downstream=True)
        settled, _ = self.invoke(payload, change)
        self.assertEqual(0, settled.returncode, settled.stdout + settled.stderr)
        manifest = {"schema_version": 1, "project_root": str(project),
                    "records": [{"path": str(self.source), "sha256": records.digest(self.source.read_bytes()),
                                 "execution_roots": {"api": str(project), "next": str(project)}}],
                    "capacity": {"configured_subagents": 1, "configured_writers": 1,
                                 "host_available_subagents": 1}}
        # 明确执行非Darwin的只读探测分支；这不是宣称在本机运行了真实Linux。
        # 空目录没有可观察名称，因此结果应为未知，不能为让候选通过假定其敏感。
        with patch.object(admission_cli.sys, "platform", "linux"):
            self.assertIsNone(admission_cli._directory_case_sensitive(project))
            projected = admission_cli.admission("view", manifest)
        diagnostic = json.dumps(projected, ensure_ascii=False, sort_keys=True)
        self.assertEqual(0, projected["active_subagents"], diagnostic)
        self.assertEqual(1, projected["remaining_subagent_slots"], diagnostic)
        self.assertEqual([], projected["candidates"], diagnostic)
        pending = next(item for item in projected["waiting"] if item["task_id"] == "next")
        self.assertEqual(["path_conflict"], pending["reasons"], diagnostic)
        self.assertEqual([], list(project.iterdir()))



class SettlementWorktreeConsumerTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ))
        os.environ.pop("AGENT_WORKFLOW_PLUGIN_ROOT", None)

    def test_native_registered_worktree_roots_use_physical_identity(self):
        """实际Git登记解析覆盖Unicode/空格、独立HEAD/index与登记物理身份。"""
        from lib.delivery.worktree_cli import DeliveryError, common_dir, create, git, head, linked, private_dir
        with tempfile.TemporaryDirectory(prefix="registered-worktree-", dir=os.environ.get("AWF_TEST_SCRATCH")) as raw:
            root = Path(raw).resolve()
            repo, worker = root / "主 仓库", root / "独立 工作树"
            repo.mkdir()
            git(repo, "init", "-b", "main")
            git(repo, "-c", "user.name=Workflow Fixture", "-c", "user.email=fixture@example.invalid",
                "commit", "--allow-empty", "-m", "task-owned registration fixture")
            base = head(repo)
            self.assertEqual(str(worker), create(repo, worker, base)["root"])
            self.assertTrue(linked(repo, str(worker)).samefile(worker))
            self.assertTrue(common_dir(repo).samefile(common_dir(worker)))
            self.assertFalse(private_dir(repo).samefile(private_dir(worker)))
            output = git(repo, "worktree", "list", "--porcelain", "-z")
            roots = [os.fsdecode(item[len(b"worktree "):]) for item in output.split(b"\0") if item.startswith(b"worktree ")]
            print(f"NATIVE_REGISTERED_WORKTREE: native={str(worker)!r} git_roots={roots!r}; physical identity verified", flush=True)
            # 以下全部为当前request自有Git资源；不靠伪造登记输出使正向通过。
            child = worker / "子目录"
            child.mkdir()
            other = root / "其他 仓库"
            other.mkdir()
            git(other, "init", "-b", "other")
            git(repo, "branch", "ordinary-branch")
            fake = root / "复制gitfile但未登记"
            fake.mkdir()
            (fake / ".git").write_bytes((worker / ".git").read_bytes())
            for invalid in (str(repo), str(child), "ordinary-branch", str(other), str(fake), str(worker) + os.sep + "."):
                with self.subTest(invalid=invalid), self.assertRaises(DeliveryError):
                    linked(repo, invalid)
            # 即使目录仍有真实旧登记，也不能共享主checkout的私有HEAD/index。
            gitfile = worker / ".git"
            original = gitfile.read_bytes()
            before = gitfile.stat()
            with gitfile.open("r+b") as stream:
                try:
                    stream.seek(0)
                    stream.write(f"gitdir: {private_dir(repo)}\n".encode("utf-8"))
                    stream.truncate()
                    stream.flush()
                    with self.assertRaisesRegex(DeliveryError, "distinct canonical root"):
                        linked(repo, str(worker))
                finally:
                    stream.seek(0)
                    stream.write(original)
                    stream.truncate()
                    stream.flush()
            after = gitfile.stat()
            self.assertEqual(original, gitfile.read_bytes())
            self.assertEqual((before.st_dev, before.st_ino, before.st_mode), (after.st_dev, after.st_ino, after.st_mode))
            self.assertTrue(linked(repo, str(worker)).samefile(worker))

    def test_actual_merge_check_accepts_result_dependency_but_keeps_writer_qa_gates(self):
        """复用已有真实Git/验证QA夹具，只增加本变更缺失的结果依赖消费者场景。"""
        from tests.harness.delivery.test_worktree_delivery import GitDeliveryTest
        from tests.harness.task_graph.test_scheduler_boundaries import v2_task
        from lib.delivery.worktree_cli import DeliveryError, merge_check
        fixture = GitDeliveryTest()
        try:
            fixture.setUp()
            dependency = v2_task({"id": "result", "request_id": "req", "task_type": "read_only",
                                  "state": "RESULT_VERIFIED", "depends_on": [], "blocks": ["a"],
                                  "gates": [], "owned_paths": [], "semantic_locks": []})
            fixture.tasks[0]["depends_on"] = ["result"]
            fixture.tasks.append(dependency)
            # 即使候选 Git 内容未变，新增前置依赖也改变 Writer 合同，必须由原
            # Reviewer 对当前合同重新生成任务包和回执，才允许隔离交付。
            with self.assertRaisesRegex(DeliveryError, "requires current accept_request evidence"):
                merge_check(fixture.repo, fixture.config, fixture.payload)
            original_reviewer = copy.deepcopy(fixture.qa_task["agent_ref"])
            fixture.refresh_candidate()
            self.assertEqual(original_reviewer, fixture.qa_task["agent_ref"])
            self.assertEqual("merge_ready", merge_check(fixture.repo, fixture.config, fixture.payload)["status"])
        finally:
            fixture.doCleanups()


if __name__ == "__main__":
    unittest.main()
