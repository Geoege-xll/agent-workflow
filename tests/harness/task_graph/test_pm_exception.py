"""通过实际注册、启动失败核销、CLI 和归还路径验证 PM 例外。"""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.harness.dispatch import host_events, task_pool
from lib.harness.dispatch.continuation import new_responsibility_alias
from lib.harness.task_graph import cli, pm_exception, records, task_intent
from lib.hosts.dispatch_contract import ManagedCreationDispatch
from tests.harness.dispatch import test_host_events as native


class PMExceptionTest(unittest.TestCase):
    def setUp(self):
        case = native.HostEventsTest()
        self.addCleanup(case.doCleanups)
        (self.fixture, self.claim, _, self.parent, self.rows, child, rows, flags,
         basis, self.write) = case.invalid_startup_fixture(stepwise=True)
        # 复用真实恢复入口：没有工具、没有交付，只有异常首轮和已核实的终态。
        comment = {"type": "event_msg", "payload": {"type": "item_completed", "item": {
            "type": "AgentMessage", "phase": "commentary", "content": [{"type": "Text", "text": "Waiting"}]}}}
        self.write(child, rows[:3] + [comment] + rows[-2:])
        fixture = self.fixture
        self.input = fixture.root / "pm.json"
        self.options = {"paths": ["src/one"], "capacity": native.CAPACITY}
        self.recovery = lambda: case.call(fixture, ["host-event", "creation"], *basis, *flags,
            "--recover-invalid-startup", "--expect-sha256", fixture.sha, *native.SLOT_FLAGS)
        # 只替换测试宿主的身份和用户级角色观察。私有池、回执、原生消息、并发和 CAS 走生产实现。
        self.enterContext(patch.object(host_events, "_codex_user_role_directory", return_value=fixture.root / "roles"))
        self.preflight = self.enterContext(patch.object(host_events, "codex_role_preflight",
            return_value={"status": "blocked", "reason": "codex_role_definition_mismatch"}))

    def run_cli(self, *, source=False, expected=None, ok=True, task="api", returning=False, request=None):
        fixture = self.fixture
        argv = ["task_graph_cli.py", "pm-return" if returning else "pm-takeover", "--root", str(fixture.root),
                "--input", str(fixture.original), "--pm-id", fixture.pm, "--request-id", request or fixture.request,
                "--task-id", task, "--expect-sha256", expected or fixture.sha]
        if not returning:
            self.input.write_text(json.dumps(self.options))
            argv += ["--patch", str(self.input)]
        if source:
            argv += ["--source", str(self.parent)]
        before = fixture.sha
        out, err = StringIO(), StringIO()
        with (patch("sys.argv", argv), patch.object(pm_exception, "_current_owner", return_value=fixture.owner),
              redirect_stdout(out), redirect_stderr(err)):
            code = cli.main()
        self.assertEqual(0 if ok else 2, code, out.getvalue() + err.getvalue())
        if not ok or not source and not returning:
            self.assertEqual(before, fixture.sha)
        return json.loads((out if ok else err).getvalue())

    @staticmethod
    def user(text):
        return {"type": "event_msg", "payload": {"type": "user_message", "message": text}}

    def preview(self):
        self.assertEqual("released", self.recovery()["status"])
        result = self.run_cli()
        self.assertFalse(result["authorized"])
        return result["user_message"]

    def update(self, operation):
        fixture = self.fixture
        return cli.publish_task_update(fixture.original, fixture.root, fixture.load(),
            records.read_record(fixture.original), fixture.sha, {"tasks": {"api": operation}})

    def test_verified_exception_reserves_and_returns_without_delivery_or_inheritance(self):
        fixture = self.fixture
        message = self.preview()
        previous = fixture.sha
        self.write(self.parent, self.rows + [self.user(message)])
        admitted = self.run_cli(source=True)
        self.assertEqual(("pm_active", True, ["src/one"], False),
                         tuple(admitted[k] for k in ("status", "authorized", "paths", "qa_accepted")))
        self.assertNotIn("agent_ref", fixture.writer())
        self.assertEqual(["src/one"], fixture.load()["active_paths"])
        self.assertEqual(["api"], fixture.load()["active_semantic_locks"])
        resumed = task_pool.resume_view(fixture.root, fixture.pm, request_id=fixture.request)
        current = next(item for item in resumed["in_flight"] if item["task_id"] == "api")
        self.assertEqual(("pm_execution", "pm_return"), (current["phase"], current["next_action"]))
        self.assertFalse(cli._execute("qa-ready", fixture.load(), root=fixture.root)["qa_ready"])
        for op in ({"set": {"state": "BUILD_VERIFIED"}}, {"set": {"state": "QA_PASSED"}},
                   {"revise": {"source": "change", "set": {"goal": "new"}}},
                   {"set": {"agent_ref": {"host": "codex", "agent_id": "/root/alias"}}}):
            with self.subTest(op=op), self.assertRaises(ValueError):
                self.update(op)
        with self.assertRaisesRegex(ValueError, "PM exception"):
            cli.export_current_task_pack(fixture.load(), "api", root=fixture.root, record_path=fixture.original)
        self.run_cli(source=True, ok=False)
        self.run_cli(returning=True, expected=previous, ok=False)
        self.assertEqual(admitted["sha256"], fixture.sha)
        self.assertFalse(self.run_cli(returning=True)["authorized"])
        self.assertNotEqual(previous, fixture.sha)
        self.assertEqual([], fixture.load()["active_paths"])
        self.run_cli(source=True, ok=False)
        self.run_cli(returning=True, ok=False)
        self.update({"revise": {"source": "change", "set": {"goal": "new"}}})
        self.run_cli(source=True, ok=False)
        self.preflight.return_value = {"status": "matched"}
        with patch.object(task_pool, "_codex_worker_source", return_value=None):
            claim = task_pool.operate(fixture.root, fixture.pm, "claim", native.CAPACITY, target=fixture.target,
                                      expected=fixture.sha, policy=ManagedCreationDispatch("codex"))
        self.assertEqual("claimed", claim["status"])
        self.assertNotIn("pm_exception", fixture.writer())
        pack = cli.export_current_task_pack(fixture.load(), "api", root=fixture.root, record_path=fixture.original)
        self.assertNotIn("pm_return_sha256", pack["task"])
        self.run_cli(source=True, ok=False)

    def test_active_or_recoverable_or_unapproved_writer_has_no_exception(self):
        with self.assertRaises(ValueError):
            pm_exception._current_owner("claude:" + self.fixture.owner)
        self.run_cli(source=True, ok=False)
        message = self.preview()
        previous = self.fixture.sha
        self.preflight.return_value = {"status": "matched"}
        self.write(self.parent, self.rows + [self.user(message)])
        self.assertIn("regular Writer", self.run_cli(source=True, ok=False)["error"])
        self.preflight.return_value = {"status": "blocked", "reason": "codex_role_definition_mismatch"}
        self.run_cli(task="qa", source=True, ok=False)
        self.run_cli(request="unrelated", source=True, ok=False)
        self.options["paths"] = ["src/two"]
        self.run_cli(source=True, ok=False)
        self.options["paths"] = ["src/one"]
        for extra in ([self.user("继续")], [self.user("同意 PM 接手")], [self.user(message), self.user("撤回")],
                      [{"type": "response_item", "payload": {"type": "function_call_output", "output": message}}]):
            self.write(self.parent, self.rows + extra)
            self.assertIn("explicit user approval", self.run_cli(source=True, ok=False)["error"])
        self.assertEqual(previous, self.fixture.sha)
        self.write(self.parent, self.rows + [self.user(message)])
        self.options["capacity"] = {**native.CAPACITY, "configured_writers": 0}
        self.run_cli(source=True, ok=False)
        self.assertNotIn("pm_exception", self.fixture.writer())

    def test_registered_competitor_cannot_share_the_pm_scope(self):
        fixture = self.fixture
        self.write(self.parent, self.rows + [self.user(self.preview())])
        self.run_cli(source=True)
        source, _ = native.writer_fixture.writer_graph(fixture.root)
        source["request_id"] = "other-request"
        for item in source["tasks"]:
            item["request_id"] = "other-request"
        other = fixture.root / "other.json"
        other.write_text(json.dumps(source))
        task_pool.register(fixture.root, fixture.pm, str(other), records.digest(other.read_bytes()), None)
        view = task_pool.view(fixture.root, fixture.pm, path=str(other), query=None, capacity=native.CAPACITY)
        wait = next(item for item in view["admission"]["waiting"]
                    if item["request_id"] == "other-request" and item["task_id"] == "api")
        self.assertIn("path_conflict", wait["reasons"])
        self.assertIn("semantic_lock_conflict", wait["reasons"])
        self.run_cli(returning=True)

    def test_recovered_pm_requires_the_latest_decision_across_original_segments(self):
        # 先让原恢复入口封存带时间的库存回执，再产生用户决定。跨段的文件名
        # 不能用于排序，相同时刻即使用户措辞不同也无法判定哪个决定在后。
        self.rows[-1]["timestamp"] = "2026-12-05T00:01:00Z"
        self.write(self.parent, self.rows)
        message = self.preview()
        approval = {**self.user(message), "timestamp": "2026-12-05T00:02:00Z"}
        self.write(self.parent, self.rows + [approval])
        other = self.parent.with_name(f"{self.parent.stem}_{uuid4()}.jsonl")
        metadata = self.rows[0]
        withdrawn = {**self.user("撤回 PM 接手授权"), "timestamp": "2026-12-05T08:03:00+08:00"}
        for name, change, expected in (
            ("revoked", withdrawn, "explicit user approval"),
            ("equal instant", {**withdrawn, "timestamp": "2026-12-05T08:02:00+08:00"}, "latest PM decision"),
            ("missing time", self.user("撤回"), "native timestamps"),
            ("unknown timezone", {**withdrawn, "timestamp": "2026-12-05T00:03:00"}, "native timestamps"),
        ):
            with self.subTest(name=name):
                self.write(other, [metadata, change])
                self.assertIn(expected, self.run_cli(source=True, ok=False)["error"])
                self.assertNotIn("pm_exception", self.fixture.writer())
        self.write(other, [{**metadata, "payload": {**metadata["payload"], "cwd": "/wrong"}}])
        self.assertIn("wrong PM session", self.run_cli(source=True, ok=False)["error"])
        self.write(other, [metadata, withdrawn])
        with other.open("ab") as stream:
            stream.write(b'{"type":"event_msg"')
        self.assertIn("incomplete", self.run_cli(source=True, ok=False)["error"])

        # 原段明确批准后追加撤回，发生在首轮观察与发布之间也必须拒绝。
        earlier = {**withdrawn, "timestamp": "2026-12-05T00:01:30Z"}
        self.write(other, [metadata, earlier])
        publish = records.publish

        def concurrent_withdrawal(*args, **kwargs):
            self.write(other, [metadata, earlier, withdrawn])
            return publish(*args, **kwargs)

        with patch.object(records, "publish", side_effect=concurrent_withdrawal):
            self.assertIn("changed during admission", self.run_cli(source=True, ok=False)["error"])
        # 同一用户在恢复后重新明确授权，时间可判且晚于已核销终态。
        self.write(other, [metadata, earlier, withdrawn, {**approval, "timestamp": "2026-12-05T00:04:00Z"}])
        result = self.run_cli(source=True)
        self.assertEqual(("pm_active", True), (result["status"], result["authorized"]))
        self.run_cli(returning=True)


class WriterProjectionTest(unittest.TestCase):
    def test_qa_only_additions_preserve_accepted_writers_but_not_changed_contracts(self):
        from lib.harness.dispatch.writer_to_qa import _accepted_pack
        from lib.runtime.task_sources import PLUGIN_ENV
        from tests.harness.qa.test_foundation_qa import FoundationQATest

        # 正式 runner 来自已安装的原包，夹具验证当前源树。隔离安装根以免把
        # 两个物理来源混用，仍由项目本身核对实际内置规范及其字节指纹。
        self.enterContext(patch.dict(os.environ))
        os.environ.pop(PLUGIN_ENV, None)
        fixture = FoundationQATest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        root, graph = fixture.root, fixture.ordinary_source()
        contract = graph["standards_contract"]
        leaf = contract["leaves"][0]
        # 两个 Writer 共同选读一项；另一项虽在原叶中，却未被选读，QA 也要补录。
        shared, existing, new = "eng-common-008", "eng-common-002", "eng-common-009"
        leaf["rule_ids"].extend([shared, existing])
        contract["protected_paths"] = [{"path": "src", "allowed_paths": ["src"],
            "direct_edit": "forbidden_without_exception", "rule_id": shared}]
        for task in graph["tasks"][:2]:
            task["agent_ref"] = {"host": "codex", "agent_id": task["id"] + "-writer"}
            task["controlled_document_access"]["documents"][0]["rule_ids"].append(shared)
        source = fixture.freeze(graph)
        basis = records.digest(json.dumps(source).encode())
        task_intent.apply_control(source["tasks"][2], "claim",
            {"previous_sha256": basis, "native_creation_host": "codex"}, record_sha=basis)
        source = fixture.update(source, "qa", {"set": {"agent_ref": {"host": "codex", "agent_id": "reviewer"}}})
        pack, failure, refs = fixture.evidence(source)
        failure.update(audit_result="FAIL", review_details={"findings": [{
            "severity": "P1", "blocking": True, "owner_role": "pm", "detail": "补录同源漏选规范",
            "evidence_refs": ["diff:current"], "next_step": "原 Reviewer 复验"}], "verification": []})
        coverage = failure["standards_policy_coverage"]
        change = coverage["path_checks"][0]
        for rule in (existing, new):
            self.assertNotIn(rule, coverage["task_pack_rule_ids"])
            change["applicable_rule_ids"] = [*change["applicable_rule_ids"], rule]
            coverage["rule_checks"].append({"rule_id": rule, "source_path": leaf["path"], "source_anchor": rule,
                "source_fingerprint": leaf["content_fingerprint"], "domain": "engineering", "severity": "hard",
                "disposition": "pass", "affected_paths": [change["path"]], "evidence_refs": ["diff:current"],
                "not_applicable_reason": "", "exception_ref": ""})
        body = json.dumps(failure).encode()
        (root / "stage-handoff.json").write_bytes(body)
        refs["handoff"]["sha256"] = records.digest(body)
        failed = fixture.update(source, "qa", {"set": {"state": "FAILED"}})
        before = [cli.export_task_pack(failed, writer, root=root) for writer in pack["qa_checkpoint"]["writer_ids"]]
        updated = records.update(failed, {"supplement_qa_standards": {"reviewer_id": "qa", **refs}},
                                 root, lambda command, value: cli._execute(command, value, root=root))
        prefix = records.QA_STANDARDS_SUPPLEMENT_PREFIX
        receipt = records.decode(updated["tasks"][2]["acceptance_evidence"][-1][len(prefix):])
        self.assertEqual({leaf["path"]: [new]}, receipt["added_rules"])
        reviewer = cli.export_task_pack(updated, "qa", root=root)
        self.assertIn(new, reviewer["standards_contract"]["leaves"][0]["rule_ids"])
        reviewed = fixture.start(fixture.freeze(updated))
        _, _, passed = fixture.evidence(reviewed, "recheck")
        settled = fixture.update(reviewed, "qa", {"accept_request": passed})
        self.assertEqual("QA_PASSED", settled["tasks"][2]["state"])
        forged = prefix + json.dumps({**receipt, "added_rules": {leaf["path"]: [existing]}})
        with self.assertRaisesRegex(ValueError, "QA supplement receipts"):
            fixture.update(updated, "qa", {"append": {"acceptance_evidence": [forged]}})

        def verify(value, accepted):
            task = next(t for t in value["tasks"] if t["id"] == accepted["task"]["id"])
            _accepted_pack(root, root / "authority.json", SimpleNamespace(source=value), task, accepted, replay=True)

        for original in before:
            current = cli.export_task_pack(updated, original["task"]["id"], root=root)
            self.assertEqual(json.dumps(original), json.dumps(current))
            self.assertEqual(leaf, current["standards_contract"]["leaves"][0])
            original["task"]["state"] = "RUNNING"
            verify(updated, original)
            verify(settled, original)
        accepted = next(item for item in before if item["task"]["id"] == "foundation")
        legacy = deepcopy(updated)
        receipt.pop("added_rules")
        legacy["tasks"][2]["acceptance_evidence"][-1] = prefix + json.dumps(receipt)
        with self.assertRaisesRegex(ValueError, "accepted Writer pack differs"):
            verify(legacy, accepted)
        for field, replacement in (("input_contracts", ["changed"]), ("semantic_locks", ["extra"]),
                                   ("agent_ref", {"host": "codex", "agent_id": "another-writer"}),
                                   ("task_revision", 1)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                changed = deepcopy(updated)
                changed["tasks"][0][field] = replacement
                if field == "task_revision":
                    changed["tasks"][0]["revision_source"] = "changed solution"
                verify(changed, accepted)
        for kind in ("selected", "required", "protected", "fingerprint"):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                changed = deepcopy(updated)
                rules = changed["standards_contract"]
                if kind == "selected":
                    changed["tasks"][0]["controlled_document_access"]["documents"][0]["rule_ids"].append(new)
                    self.assertIn(new, cli.export_task_pack(changed, "foundation", root=root)[
                        "standards_contract"]["leaves"][0]["rule_ids"])
                elif kind == "required":
                    rules["required_engineering_rule_ids"].append(shared)
                elif kind == "protected":
                    rules["protected_paths"][0]["rule_id"] = new
                    self.assertIn(new, cli.export_task_pack(changed, "foundation", root=root)[
                        "standards_contract"]["leaves"][0]["rule_ids"])
                else:
                    rules["leaves"][0]["content_fingerprint"] = "0" * 64
                verify(changed, accepted)

    def test_downstream_addition_keeps_managed_handoff_with_its_original_authority(self):
        fixture = native.writer_fixture.WriterQAHandoffTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        source, _ = native.writer_fixture.writer_graph(fixture.root)
        added = deepcopy(source["tasks"][0])
        added.update(id="integrate", state="DECLARED", depends_on=["api"], blocks=[],
                     agent_alias=new_responsibility_alias(added["module"], added["role"]) + "-integrate",
                     owned_paths=["src/other"], semantic_locks=[])
        for doc in added["controlled_document_access"]["documents"]:
            doc["applies_to"] = added["owned_paths"]
        for host in ("codex", "claude"):
            with self.subTest(host=host):
                graph = deepcopy(source)
                writer = graph["tasks"][0]
                basis = records.digest(json.dumps(graph).encode())
                task_intent.apply_control(writer, "claim",
                    {"previous_sha256": basis, "native_creation_host": host}, record_sha=basis)
                writer["agent_ref"] = {"host": host, "agent_id": "original-writer"}
                before = cli.export_current_task_pack(graph, "api", root=fixture.root)
                updated = records.update(graph, {"replan": {"request_id": fixture.request,
                    "source": "plan:new-consumer", "add_writers": [added]}}, fixture.root,
                    lambda command, value: cli._execute(command, value, root=fixture.root))
                self.assertEqual(["integrate"], updated["tasks"][0]["blocks"])
                self.assertEqual(["api"], updated["tasks"][-1]["depends_on"])
                current = cli.export_current_task_pack(updated, "api", root=fixture.root)
                self.assertEqual(json.dumps(before), json.dumps(current))
                for field in ("agent_ref", "gates", "semantic_locks", "owned_paths", "depends_on"):
                    self.assertEqual(writer[field], current["task"][field])
                legacy = deepcopy(updated)
                legacy["tasks"][0].pop("writer_projection")
                self.assertEqual(["integrate"], cli.export_current_task_pack(
                    legacy, "api", root=fixture.root)["task"]["blocks"])
                updated["tasks"][0]["blocks"] = []
                with self.assertRaisesRegex(ValueError, "blocks/depends_on mismatch"):
                    cli.export_current_task_pack(updated, "api", root=fixture.root)
