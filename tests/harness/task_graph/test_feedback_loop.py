"""从公开图和池入口验证漏拆、虚假前置及首轮 QA 返工。"""

import copy
import json
from pathlib import Path
import subprocess
import sys
import unittest

from lib.harness.dispatch.continuation import new_responsibility_alias
from lib.harness.task_graph.records import read_record, digest


class FeedbackLoopTest(unittest.TestCase):
    def setUp(self):
        from tests.harness.dispatch.test_task_pool import TaskPoolTest
        from tests.harness.qa.test_foundation_qa import FoundationQATest
        self.pool = TaskPoolTest()
        self.pool.setUp()
        self.addCleanup(self.pool.doCleanups)
        self.fixture = FoundationQATest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.pool.root = self.fixture.root
        import tempfile
        self.pool.env["TMPDIR"] = tempfile.gettempdir()
        self.path = self.pool.root / "authority.json"
        self.request = self.fixture.source["request_id"]

    def update(self, patch, *, sha=None, code=0):
        return self.pool.graph_call("update", "--input", str(self.path), "--expect-sha256",
                                    sha or self.pool.sha(self.path), "--patch", "-", patch=patch, code=code)

    def current(self):
        return json.loads(read_record(self.path))

    def qa_ready(self):
        from tests.harness.dispatch.test_task_pool import PACK
        run = subprocess.run([sys.executable, "-B", str(PACK / "lib/task_graph_cli.py"),
                              "qa-ready", "--input", str(self.path)], cwd=self.pool.root,
                             env=self.pool.env, capture_output=True, check=True, text=True)
        return json.loads(run.stdout)["qa_ready"]

    def test_missing_writer_invalidates_accepted_scope_and_pool_waits_for_delivery(self):
        source = self.fixture.ordinary_source()
        writer = source["tasks"][1]
        writer["agent_ref"] = {"host": "codex", "agent_id": "original-feature"}
        receipt = {"revision": 1, "agent_ref": writer["agent_ref"]}
        writer.update(task_revision=1, revision_source="requirement:feature",
                      revision_ack={**receipt, "delivery_source": "native:send", "ack_source": "native:ack"},
                      revision_result={**receipt, "source": "build:feature"})
        source = self.fixture.start(self.fixture.freeze(source))
        _, _, old_review = self.fixture.evidence(source)
        self.pool.write(self.path, source)
        self.pool.reg(self.path)
        self.update({"tasks": {"qa": {"accept_request": old_review}}})
        self.assertTrue(self.qa_ready())
        old_sha = self.pool.sha(self.path)

        added = copy.deepcopy(source["tasks"][0])
        added.update(id="missing", agent_alias=new_responsibility_alias(added["module"], added["role"]) + "-missing",
                     owned_paths=["src/missing.py"], state="DECLARED", blocks=[], depends_on=[])
        for doc in added["controlled_document_access"]["documents"]:
            doc["applies_to"] = added["owned_paths"]
        patch = {"replan": {"request_id": self.request, "source": "plan:omitted-output", "add_writers": [added]}}
        self.update(patch, sha=old_sha)
        current = self.current()
        self.assertEqual(source["tasks"][:2], current["tasks"][:2])
        self.assertEqual("DECLARED", current["tasks"][2]["state"])
        self.assertNotIn("request_receipt", current["tasks"][2])
        self.assertEqual(source["tasks"][2]["agent_ref"], current["tasks"][2]["agent_ref"])
        self.update(patch, sha=old_sha, code=2)
        self.assertEqual(current, self.current())
        self.assertEqual(4, self.pool.reg(self.path)["task_count"])
        view = self.pool.call(["status", *self.pool.capacity])["admission"]
        self.assertEqual(["missing"], [item["task_id"] for item in view["candidates"]])
        self.assertFalse(self.qa_ready())
        self.update({"tasks": {"qa": {"accept_request": old_review}}}, code=2)
        claim = self.pool.claim(self.path, request=self.request, task_id="missing")
        self.pool.bind_source_writer(claim, "new-writer")
        (self.pool.root / "src/missing.py").write_text("output = 1\n", encoding="utf-8")
        self.update({"tasks": {"missing": {"set": {"state": "BUILD_VERIFIED"}}}})
        self.assertTrue(self.qa_ready())
        refreshed = self.fixture.freeze(self.current(), paths=["src/missing.py"], commit=True)
        scope = refreshed["tasks"][2]["qa_scope_ref"]
        self.update({"tasks": {"qa": {"freeze_qa_scope": scope}}})
        self.update({"tasks": {"qa": {"set": {"state": "QA"}}}})
        self.update({"tasks": {"qa": {"accept_request": old_review}}}, code=2)
        _, _, latest = self.fixture.evidence(self.current(), "with-new-writer")
        self.update({"tasks": {"qa": {"accept_request": latest}}})
        self.assertEqual(source["tasks"][:2], self.current()["tasks"][:2])

    def test_remove_false_prerequisite_releases_only_the_dependent_writer(self):
        source = self.fixture.ordinary_source()
        first, second = source["tasks"][:2]
        first["state"] = second["state"] = "DECLARED"
        self.pool.write(self.path, source)
        self.pool.reg(self.path)
        # 撤掉错误前置时，把原来遗漏的可观察结果一并写进这个 Writer 的正式交接。
        expected = ["从 feature 的公开入口读取返回值，同时检查原有调用者仍能取得该值"]
        changes = {second["id"]: {"depends_on": [], "acceptance_evidence": expected,
                                   "controlled_document_projection": second["controlled_document_projection"]}}
        patch = {"replan": {"request_id": self.request, "source": "build:independent-client", "change_writers": changes}}
        self.update(patch)
        current = self.current()
        self.assertEqual([], current["tasks"][0]["blocks"])
        self.assertEqual("build:independent-client", current["tasks"][1]["revision_source"])
        self.assertEqual("claimed", self.pool.claim(self.path, request=self.request, task_id=second["id"])["status"])
        handoff = self.pool.graph_call("task", "--input", str(self.path), "--task-id", second["id"])["task"]
        self.assertEqual(expected, handoff["acceptance_evidence"])
        self.assertEqual("build:independent-client", handoff["revision_source"])
        self.assertEqual(first["acceptance_evidence"], current["tasks"][0]["acceptance_evidence"])
        # 领取后的合同受保护；失败更新保留占用与整个原件。
        changes[second["id"]]["depends_on"] = [first["id"]]
        before = self.pool.sha(self.path)
        self.update(patch, code=2)
        self.assertEqual(before, self.pool.sha(self.path))

    def test_registered_active_scope_requires_same_binding_and_current_revision(self):
        source = self.fixture.ordinary_source()
        writer = source["tasks"][1]
        writer["state"] = "DECLARED"
        self.pool.write(self.path, source)
        registration = self.pool.call(["register", "--record", str(self.path)])
        self.assertEqual(registration["sha256"], self.pool.sha(self.path))
        target = ["--record", str(self.path), "--request-id", self.request, "--task-id", "feature"]
        claim = self.pool.call(["claim", *target, *self.pool.capacity])
        self.assertEqual(registration["sha256"], claim["previous_sha256"])

        def adjust(paths, *extra, code=0, pm=None):
            access = copy.deepcopy(writer["controlled_document_access"])
            for doc in access["documents"]:
                doc["applies_to"] = paths
            fields = {"owned_paths": paths, "controlled_document_access": access,
                      "controlled_document_projection": writer["controlled_document_projection"]}
            patch = {"replan": {"request_id": self.request, "source": "pm:expanded-feature",
                                "change_writers": {"feature": fields}}}
            return self.pool.graph_call("update", "--input", str(self.path), "--pm-id", pm or self.pool.pm,
                                        "--patch", "-", *extra, patch=patch, code=code)

        expanded = [*writer["owned_paths"], "src/added.py"]
        self.assertIn("bound claim", adjust(expanded, code=2)["error"])
        self.pool.bind_source_writer(claim, "original-feature")
        prior = self.current()
        basis = self.pool.sha(self.path)
        (self.pool.root / "src/escape").symlink_to(self.pool.work, target_is_directory=True)
        for path in ("src/escape/file", "../outside", ".git/config", ".env", "authority.json"):
            with self.subTest(path=path):
                adjust([*expanded, path], code=2)
        adjust(expanded, code=2, pm="codex:another-pm")
        adjust(expanded, "--expect-sha256", claim["previous_sha256"], code=2)
        self.assertEqual("validated", adjust(expanded, "--dry-run")["status"])
        self.assertEqual(basis, self.pool.sha(self.path))
        after = adjust(expanded)
        current = self.current()
        self.assertEqual(after["sha256"], self.pool.sha(self.path))
        self.assertEqual(prior["tasks"][0], current["tasks"][0])
        self.assertEqual(sorted(expanded), current["active_paths"])
        revised = current["tasks"][1]
        self.assertEqual(1, revised["task_revision"])
        self.assertEqual(prior["tasks"][1]["agent_ref"], revised["agent_ref"])
        self.assertEqual(claim["previous_sha256"], revised["claim_basis_sha256"])
        self.assertIn("retain", adjust(writer["owned_paths"], code=2)["error"])
        self.update({"tasks": {"feature": {"set": {"state": "BUILD_VERIFIED"}}}}, code=2)
        ack = {"revision": 1, "agent_ref": revised["agent_ref"]}
        self.update({"tasks": {"feature": {"ack_revision": {
            **ack, "delivery_source": "native:updated", "ack_source": "native:accepted"}}}})
        further = [*expanded, "src/more.py"]
        adjust(further)
        result = {"set": {"state": "BUILD_VERIFIED"}, "revision_result": {**ack, "source": "build:prior"}}
        self.update({"tasks": {"feature": result}}, code=2)
        self.assertFalse(self.qa_ready())
        self.assertEqual(1, self.current()["tasks"][1]["revision_history"][0]["ack"]["revision"])
        self.update({"tasks": {"feature": {"ack_revision": {
            **ack, "revision": 2, "delivery_source": "native:latest", "ack_source": "native:latest-ack"}}}})
        result["revision_result"].update(revision=2, source="build:latest")
        self.update({"tasks": {"feature": result}})
        self.assertTrue(self.qa_ready())

    def test_registered_expansion_observes_other_originals_and_active_paths(self):
        source = self.fixture.ordinary_source()
        writer = source["tasks"][1]
        writer["state"] = "DECLARED"
        source["active_paths"] = ["src/external"]
        self.pool.write(self.path, source)
        self.pool.reg(self.path)
        other = self.pool.record("other", path="src/held.py", state="RUNNING")
        self.pool.reg(other)
        self.pool.capacity[3] = "2"
        claim = self.pool.claim(self.path, request=self.request, task_id="feature")
        self.pool.bind_source_writer(claim, "original-feature")
        before = self.pool.sha(self.path)
        for name in ("src/held.py", "src/external/next"):
            paths = [*writer["owned_paths"], name]
            access = copy.deepcopy(writer["controlled_document_access"])
            for doc in access["documents"]:
                doc["applies_to"] = paths
            patch = {"replan": {"request_id": self.request, "source": "pm:busy",
                     "change_writers": {"feature": {"owned_paths": paths, "controlled_document_access": access,
                        "controlled_document_projection": writer["controlled_document_projection"]}}}}
            error = self.pool.graph_call("update", "--input", str(self.path), "--pm-id", self.pool.pm,
                                         "--patch", "-", patch=patch, code=2)
            self.assertRegex(error["error"], "occupancy conflict|dependencies, gates or locks")
            self.assertEqual(before, self.pool.sha(self.path))

    def test_invalid_added_writer_returns_json_error_without_changing_the_graph(self):
        source = self.fixture.ordinary_source()
        self.pool.write(self.path, source)
        before = self.path.read_bytes()
        for field, value in (("surface_kind", []), ("surface_kind", {}), ("input_contracts", None)):
            with self.subTest(field=field, value=value):
                item = copy.deepcopy(source["tasks"][0])
                item.update(id="invalid", state="DECLARED", blocks=[],
                            agent_alias=new_responsibility_alias(item["module"], item["role"]) + "-invalid")
                if value is None:
                    del item[field]
                else:
                    item[field] = value
                error = self.update({"replan": {"request_id": self.request, "source": "plan:additional-work",
                                                "add_writers": [item]}}, code=2)
                self.assertIn(field, error["error"])
                self.assertEqual(before, self.path.read_bytes())

    def test_first_delivery_returns_to_original_writer_from_formal_fail(self):
        source = self.fixture.ordinary_source()
        writer = source["tasks"][1]
        agent = {"host": "codex", "agent_id": "first-writer"}
        writer["agent_ref"] = agent
        self.pool.write(self.path, self.fixture.freeze(source))
        self.pool.reg(self.path)
        claim = self.pool.claim(self.path, request=self.request, task_id="qa")
        receipt = self.pool.work / "qa-claim.json"
        self.pool.write(receipt, claim)
        self.pool.call(["bind", "--receipt", str(receipt), "--host", "codex", "--agent-id", "original-reviewer"])
        _, result, refs = self.fixture.evidence(self.current())
        result.update(audit_result="FAIL", review_details={"findings": [{
            "severity": "P1", "blocking": True, "detail": "原功能没有返回承诺的值",
            "evidence_refs": ["diff:src/feature.py:21"], "owner_role": "xy-web",
            "next_step": "修正原功能并重新验证"}], "verification": []})
        evidence = Path(refs["handoff"]["path"])
        self.pool.write(evidence, result)
        refs["handoff"]["sha256"] = digest(evidence.read_bytes())
        self.update({"tasks": {"qa": {"set": {"state": "FAILED"}}}})
        rework = {"rework_from_qa": {**refs, "reviewer_id": "qa", "finding_index": 0, "affected_path": "src/feature.py"}}
        self.update({"tasks": {"feature": rework}})
        current = self.current()
        self.assertEqual(source["tasks"][0], current["tasks"][0])
        self.assertEqual((1, agent, "DECLARED"), tuple(current["tasks"][1][field] for field in (
            "task_revision", "agent_ref", "state")))
        self.assertIn(refs["handoff"]["sha256"], current["tasks"][1]["revision_source"])
        self.update({"tasks": {"feature": {"set": {"state": "RUNNING"}}}})
        self.update({"tasks": {"feature": {"ack_revision": {
            "revision": 1, "agent_ref": agent, "delivery_source": "native:fix", "ack_source": "native:ack"}}}})
        self.update({"tasks": {"feature": {"set": {"state": "BUILD_VERIFIED"}, "revision_result": {
            "revision": 1, "agent_ref": agent, "source": "build:repair"}}}})
        self.update({"tasks": {"feature": rework}}, code=2)
        self.update({"tasks": {"qa": {"freeze_qa_scope": self.current()["tasks"][2]["qa_scope_ref"]}}})
        self.update({"tasks": {"qa": {"set": {"state": "QA"}}}})
        _, _, fixed = self.fixture.evidence(self.current(), "accepted-repair")
        self.update({"tasks": {"qa": {"accept_request": fixed}}})
        reviewer = self.current()["tasks"][2]
        self.assertEqual("QA_PASSED", reviewer["state"])
        self.assertEqual({"host": "codex", "agent_id": "original-reviewer"}, reviewer["agent_ref"])


class ManagedReplanTest(unittest.TestCase):
    def test_bound_delivery_needs_current_read_and_refresh_after_expansion(self):
        from lib.harness.dispatch import task_delivery
        from lib.harness.task_graph import cli
        from lib.harness.task_graph.model import TaskGraphError
        from tests.harness.dispatch.test_execution_slots import ExecutionSlotsTest
        import shlex

        slots = ExecutionSlotsTest()
        self.addCleanup(slots.doCleanups)
        slots.setUp()
        case, fixture = slots.case, slots.f
        writer = fixture.writer()
        paths = [*writer["owned_paths"], "src/extra"]
        access = copy.deepcopy(writer["controlled_document_access"])
        for doc in access["documents"]:
            doc["applies_to"] = paths
        changes = {"owned_paths": paths, "controlled_document_access": access,
                   "controlled_document_projection": writer["controlled_document_projection"]}
        patch = fixture.write("expand.json", {"replan": {"request_id": fixture.request, "source": "pm:feature",
                                                        "change_writers": {"api": changes}}})
        args = cli._parser().parse_args(["update", "--root", str(fixture.root), "--input", str(fixture.original),
                                         "--pm-id", fixture.pm, "--patch", patch["path"]])
        before = fixture.sha
        with self.assertRaises(TaskGraphError):
            cli._record_command(args)
        self.assertEqual(before, fixture.sha)
        prior = case.read()
        self.assertTrue(cli._record_command(args)["updated"])
        with self.assertRaises(task_delivery.DeliveryError) as denied:
            case.read()
        self.assertEqual("revision_changed", denied.exception.reason)
        refreshed = case.invoke(["task-refresh", *slots.pool, *case.scope[6:], "--agent-id", case.agent])
        case.delivery = shlex.split(refreshed["delivery_command"])[-1]
        revised = case.read()
        self.assertNotEqual(prior["pack_sha256"], revised["pack_sha256"])
        task = revised["task_pack"]["task"]
        self.assertEqual((case.ref, paths, 1), (task["agent_ref"], task["owned_paths"], task["task_revision"]))
        case.invoke(["task-ack", *slots.pool, *case.scope[6:], "--agent-id", case.agent,
                     "--revision", "1", "--ack-source", "native:test"])
        self.assertEqual(1, fixture.writer()["revision_ack"]["revision"])


class AntigravityReplanTest(unittest.TestCase):
    def test_created_child_can_bind_before_adding_its_new_dependent(self):
        from tests.harness.dispatch.test_native_dispatch_handoff import NativeDispatchHandoffTests
        fixture = NativeDispatchHandoffTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        api = fixture.tasks()["api"]
        added = copy.deepcopy(api)
        added.update(id="followup", state="DECLARED", depends_on=["api"], blocks=[],
                     agent_alias=new_responsibility_alias(api["module"], api["role"]) + "-followup",
                     owned_paths=["src/followup"], semantic_locks=[])
        for doc in added["controlled_document_access"]["documents"]:
            doc["applies_to"] = added["owned_paths"]

        def replan(correction, *, code=0):
            before = read_record(fixture.record)
            cli = Path(__file__).resolve().parents[3] / "lib/task_graph_cli.py"
            run = subprocess.run([sys.executable, "-B", str(cli), "update", "--root", str(fixture.root),
                                  "--input", str(fixture.record), "--expect-sha256", digest(before), "--patch", "-"],
                                 cwd=fixture.root, capture_output=True, text=True,
                                 input=json.dumps({"replan": {"request_id": api["request_id"],
                                                              "source": "plan:followup", **correction}}))
            self.assertEqual(code, run.returncode, run.stderr)
            if code:
                self.assertEqual(before, read_record(fixture.record))
            return json.loads(run.stderr if code else run.stdout)

        claim = fixture.first()
        fixture.native_event(claim, fixture.first_id)
        # 启动 A 后先改一个独立成员，允许同图有进展。只有会改变 A 最初完整包
        # 的新反向边须等待；失败更新与错误子身份都不能改写领取或释放名额。
        replan({"change_writers": {"staff": {"goal": "独立更新另一端的验收目标",
                                               "controlled_document_projection": api["controlled_document_projection"]}}})
        denied = replan({"add_writers": [added]}, code=2)
        self.assertIn("bind its child", denied["error"])
        self.assertEqual(claim["claim"], fixture.call("--task-id", "api", command="claim-receipt"))
        wrong = fixture.call("--bind-task-id", "api", "--agent-id", fixture.second_id, code=2)
        self.assertIn("no matching native", wrong["error"])
        bound = fixture.call("--bind-task-id", "api", "--agent-id", fixture.first_id)
        self.assertEqual(fixture.first_id, bound["bound"]["agent_ref"]["agent_id"])
        self.assertTrue(replan({"add_writers": [added]})["updated"])
        tasks = fixture.tasks()
        self.assertEqual(["followup"], tasks["api"]["blocks"])
        self.assertEqual(["api"], tasks["followup"]["depends_on"])
        self.assertEqual(fixture.first_id, tasks["api"]["agent_ref"]["agent_id"])
