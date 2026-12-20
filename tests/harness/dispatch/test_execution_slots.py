"""Exercise Writer execution admission against a private pool and native-shaped PM/child rollouts."""

from collections import ChainMap
from concurrent.futures import ThreadPoolExecutor
from contextlib import chdir
from copy import copy, deepcopy
import json
from pathlib import Path
import shlex
from threading import Barrier
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from tests.harness.task_graph.test_scheduler_boundaries import no_document_change
from lib.delivery.worktree_cli import git, head, scope
from lib.harness.dispatch import execution_slots, host_events, pool_cli, qa_settlement, task_delivery, task_pool
from lib.harness.dispatch import writer_to_qa
from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError
from lib.hosts.dispatch_contract import ManagedCreationDispatch
from lib.hosts.handoff import project_scratch_name
from tests.harness.dispatch import test_delivery_recovery, test_host_events, test_writer_qa_handoff


def capacity(threads=6, writers=6, available=6):
    return ["--configured-subagents", str(threads), "--configured-writers", str(writers),
            "--host-available-subagents", str(available)]


class ExecutionSlotsTest(unittest.TestCase):
    def setUp(self):
        case = self.case = test_delivery_recovery.DeliveryRecoveryTest()
        self.addCleanup(case.doCleanups)
        self.command = "grep 'updated target' src/one"
        with patch.object(test_writer_qa_handoff, "CHECKS", [self.command]):
            case.setUp()
        self.f = case.f
        self.invoke = case.invoke
        self.pool = case.scope[:4]
        with task_pool._index(self.f.root, self.f.pm, create=False) as (index, _):
            self.index = index
            self.launch = task_pool.read_writer_preparation(index, case.claim)["launch"]
            seal = task_pool._codex_worker_receipt(index, self.f.target)
            self.source = records.decode(seal.read_bytes())["source"]
        self.enterContext(patch.object(task_pool, "_codex_worker_source", return_value=self.source))
        self.enterContext(patch.object(host_events, "_native_launch", return_value=self.launch))
        self.enterContext(patch.object(host_events, "dispatch_policy", return_value=ManagedCreationDispatch("codex")))

    def pending(self, name, *, path=None, lock=None):
        source, _ = test_writer_qa_handoff.writer_graph(self.f.root)
        source["request_id"] = name
        for task in source["tasks"]:
            task["request_id"] = name
        writer = source["tasks"][0]
        writer.update(agent_alias=name + "-backend", owned_paths=[path or "src/" + name],
                      semantic_locks=[lock or name])
        for document in writer["controlled_document_access"]["documents"]:
            document["applies_to"] = writer["owned_paths"]
        original = self.f.root / (name + ".json")
        original.write_text(json.dumps(source))
        version = ["--record", str(original), "--expect-sha256", records.digest(original.read_bytes())]
        self.invoke(["register", *self.pool, *version])
        return [*self.pool, *version, "--request-id", name, "--task-id", "api"]

    def prepare(self, scope, slots):
        return self.invoke(["prepare-writer", *scope, *slots, "--role", "xy-backend", "--selector", "xy-backend",
                            "--sources-sha256", self.launch["sources_sha256"], "--native-access", "available"])

    def bind_sibling(self, name):
        case = copy(self.case)
        case.f = copy(self.f)
        target = self.pending(name)
        prepared = self.prepare(target, capacity())
        case.scope = [*target[:6], *target[8:]]
        case.f.original, case.f.request = Path(target[5]), name
        case.f.target = prepared["target"]
        case.agent = "/root/" + prepared["native_arguments"]["task_name"]
        call = "call_" + uuid4().hex
        case.child, activity = test_host_events.codex_startup_fixture(
            self.f.native, owner=self.f.owner, workspace=self.f.root, agent=case.agent, call_id=call,
            acknowledgment=prepared["startup_acknowledgment"], role="xy-backend")
        case.children = [json.loads(row) for row in case.child.read_text().splitlines()]
        complete = deepcopy(activity)
        complete["payload"]["item"].update(kind="completed",
                                           id="subagent-completed-" + case.children[1]["payload"]["turn_id"])
        case.parents.extend([
            {"type": "response_item", "payload": {"type": "function_call", "namespace": "collaboration",
                "call_id": call, "name": "spawn_agent", "arguments": json.dumps(prepared["native_arguments"])}},
            activity,
            {"type": "response_item", "payload": {"type": "function_call_output", "call_id": call,
                "output": json.dumps({"task_name": case.agent})}},
            complete,
        ])
        case.write(case.parent, case.parents)
        bound = self.invoke(["host-event", "creation", *case.scope, "--claim-sha256", prepared["claim_sha256"],
                             "--native-parent-log", str(case.parent), "--native-call-id", call])
        case.ref = bound["agent_ref"]
        case.startup = bound["native_creation_evidence"]["startup"]
        case.delivery = task_delivery.unread_grant(self.index, case.ref)["commitment"]
        return case

    def finish_together(self, cases):
        # 所有实例共享原 PM，保留启动、续派、追加消息和各自完成事件。一次全量
        # list_agents 可供不同领取分别核实，不能只凭一个 sibling 完成而释放其它实例。
        agents = [{"agent_name": "/root", "agent_status": "running"}]
        for case in cases:
            start = len(case.parents)
            case.followup(message=True, inventory=False)
            for row in case.parents[start:]:
                if item := row["payload"].get("item"):
                    item.update(agent_path=case.agent, agent_thread_id=case.startup["thread_id"])
            agents.append({"agent_name": case.agent, "agent_status": {
                "completed": case.children[-1]["payload"]["last_agent_message"]}})
        self.case.parents.extend([
            {"type": "response_item", "payload": {"type": "function_call", "namespace": "collaboration",
                "name": "list_agents", "call_id": "call_last_inventory", "arguments": "{}"}},
            {"type": "response_item", "payload": {"type": "function_call_output",
                "call_id": "call_last_inventory", "output": json.dumps({"agents": agents})}},
        ])
        self.case.write(self.case.parent, self.case.parents)

    def release(self, case, *, error=False):
        return self.invoke(["release-execution", *case.scope, "--expect-sha256", case.f.sha], error=error)

    def resume(self, case, receipt, *flags, error=False):
        return self.invoke(["resume-execution", *case.scope, "--expect-sha256", case.f.sha,
                            "--execution-sha256", receipt["execution_sha256"], *flags], error=error)

    def view(self):
        return self.invoke(["view", *self.pool, *capacity()])

    def verified_turn(self, *, release_first=True):
        case, f = self.case, self.f
        git(f.root, "init", "-b", "main")
        git(f.root, "config", "user.name", "Fixture")
        git(f.root, "config", "user.email", "fixture@example.invalid")
        git(f.root, "add", "--", "src/one")
        git(f.root, "commit", "-m", "fixture baseline")
        base = head(f.root)
        case.read()
        f.agent = case.agent
        (f.root / "src/one").write_text("updated target\n")
        git(f.root, "add", "--", "src/one")
        git(f.root, "commit", "-m", "changed fixture")
        diff = f.write("scope.json", {"repositories": [scope(f.root, base, head(f.root))]})
        standards = f.write("standards.json", [{k: v for k, v in leaf.items() if k != "domain"}
                                              for leaf in f.load()["standards_contract"]["leaves"]])
        env = ChainMap({"CODEX_THREAD_ID": case.startup["thread_id"]}, task_delivery.os.environ)
        # 仅验证入口模拟 Codex 线程。原包在源码夹具签发，后续 QA 也沿用同一工程目录。
        scratch = project_scratch_name(f.root)

        def original_scratch(root):
            self.assertEqual(f.root, root)
            return scratch

        with (chdir(f.root), patch.object(task_delivery, "os", SimpleNamespace(environ=env)),
              patch("lib.hosts.handoff.project_scratch_name", original_scratch),
              patch("lib.harness.dispatch.pool_records.project_scratch_name", original_scratch),
              patch("lib.hosts.factory.packaged_host", return_value="codex")):
            result = f.delivery_cli("api", case.delivery, "run-verification", "--check-command", self.command,
                                    "--changed-path", "src/one")
        receipt = result["writer_verification"]
        pack = records.decode(records.read_record(Path(receipt["task_pack"]["path"]), root=f.root))
        receipt["self_review"] = test_writer_qa_handoff.self_check(pack, receipt)
        proof = f.write("verification.json", receipt)
        case.followup()
        answer = "## Build-verify\nWriter verification SHA-256: " + proof["sha256"]
        case.children[-2]["payload"]["content"][0]["text"] = answer
        case.children[-1]["payload"]["last_agent_message"] = answer
        inventory = case.parents[-1]["payload"]
        payload = json.loads(inventory["output"])
        payload["agents"][1]["agent_status"]["completed"] = answer
        inventory["output"] = json.dumps(payload)
        case.write(case.child, case.children)
        case.write(case.parent, case.parents)
        receipt = self.release(case) if release_first else None
        flags = []
        for name, ref in (("verification", proof), ("standards", standards), ("scope", diff)):
            flags.extend(["--" + name, ref["path"], "--" + name + "-sha256", ref["sha256"]])
        handed = self.invoke(["writer-to-qa", *case.scope, "--expect-sha256", f.sha,
                              "--codex-rollout", str(case.child), *flags])
        self.assertEqual("BUILD_VERIFIED", handed["writer"]["state"], handed)
        self.assertEqual("ready", handed["qa"]["status"], handed)
        if receipt:
            self.resume(case, receipt, *capacity(), error=True)
        return receipt, result["evidence"]

    def failed_review(self, run):
        f = copy(self.f)
        target = {**f.target, "task_id": "qa"}
        claim = task_pool.operate(f.root, f.pm, "claim", test_writer_qa_handoff.CAPACITY, target=target, expected=f.sha)
        f.agent, f.child = "/root/reviewer", str(uuid4())
        task_pool.bind(f.root, f.pm, claim, {"host": f.host, "agent_id": f.agent})
        token, accepted = f.read_delivery(target, f.agent)
        rules = [rule for leaf in accepted["task_pack"]["standards_contract"]["leaves"] for rule in leaf["rule_ids"]]
        finding = {"severity": "P1", "blocking": True, "owner_role": "xy-backend",
                   "detail": "The fixture needs another change", "next_step": "Fix the target",
                   "evidence_refs": ["file:src/one:1"]}
        decisions = f.write("review-decisions.json", {
            "audit_result": "FAIL", "verification_runs": [run],
            "review_method": {"selected": "host-native-review", "capability_evidence": ["fixture:review"]},
            "skill_evidence": {"skills_used": ["xy-qa-review"], "unavailable_required_skills": [],
                               "uncovered_audit_surfaces": []},
            "review_details": {"findings": [finding], "verification": []},
            "path_groups": [{"paths": ["src/one"], "rule_ids": rules, "reason": "actual change"}],
            "rule_groups": [{"rule_ids": rules, "severity": "hard", "disposition": "pass",
                             "evidence_refs": [run["path"]]}]})
        # 该 Reviewer 使用源码入口签发和签收。compose 在调用时从 factory 取宿主，
        # 不沿用外层 Codex 身份，但签发与回读必须定位同一项目的原始交接目录。
        scratch = project_scratch_name(f.root)
        with (chdir(f.root), patch("lib.hosts.factory.packaged_host", return_value=None),
              patch("lib.hosts.handoff.project_scratch_name", return_value=scratch),
              patch("lib.harness.dispatch.pool_records.project_scratch_name", return_value=scratch)):
            formal = f.delivery_cli("qa", token, "compose", "--input", decisions["path"])
        proof = f.write("review.json", formal)
        rollout = f.rollout(verification=proof)
        rollout.write_text(rollout.read_text().replace("## Build-verify\\nWriter verification SHA-256: ",
                                                      "[Audit result] FAIL\\nQA handoff SHA-256: "))
        return self.invoke(["settle-qa-result", *self.case.scope[:-1], "qa", "--expect-sha256", f.sha,
                            "--handoff", proof["path"], "--handoff-sha256", proof["sha256"],
                            "--codex-rollout", str(rollout)])

    def test_direct_acceptance_then_qa_rework_readmits_only_the_original_instance(self):
        case, f = self.case, self.f
        receipt, run = self.verified_turn()
        with (patch.object(task_delivery, "packaged_host", return_value=None),
              patch.object(pool_cli, "packaged_host", return_value=None)):
            failed = self.failed_review(run)
        self.assertEqual("FAILED", failed["state"], failed)
        action, = failed["rework"]
        f.update({"tasks": {"api": {"rework_from_qa": action["rework_from_qa"]}}})
        self.assertEqual("DECLARED", f.writer()["state"])
        self.resume(case, receipt, *capacity(), error=True)
        f.update({"tasks": {"api": {"set": {"state": "RUNNING"}}}})
        self.assertEqual(1, f.writer()["task_revision"])
        ids = [*self.pool, *case.scope[6:], "--agent-id", case.agent]
        self.assertEqual("execution_not_resumed", self.invoke(["task-refresh", *ids], error=True)["reason"])
        row = case.active_task()
        self.assertEqual((receipt["execution_sha256"], "resume_execution"),
                         (row["execution_sha256"], row["next_action"]))
        self.resume(case, receipt, *capacity(available=0), error=True)
        self.release(case, error=True)
        original = f.original.read_bytes()
        f.original.write_text(json.dumps({**f.load(), "approved_gates": []}))
        try:
            self.resume(case, receipt, *capacity(), error=True)
        finally:
            f.original.write_bytes(original)
        qa_receipt, = qa_settlement._failure_receipts(f.load()).values()
        identity = writer_to_qa._delivery_identity(f.root, f.pm, f.target, {**f.writer(), "task_revision": None})
        for path in (writer_to_qa._seal_path(self.index, identity),
                     qa_settlement._seal_path(self.index, qa_receipt["identity"])):
            with self.subTest(path=path):
                seal = path.read_bytes()
                path.write_bytes(b"{}")
                self.assertEqual(1, self.view()["admission"]["active_writers"])
                self.resume(case, receipt, *capacity(), error=True)
                path.write_bytes(seal)
        resumed = self.resume(case, receipt, *capacity())
        self.assertEqual((case.ref, "refresh_bound_task"), (resumed["agent_ref"], resumed["next_action"]))
        self.assertEqual(1, self.view()["admission"]["pending_resumes"])
        self.resume(case, receipt, *capacity(), error=True)
        refreshed = self.invoke(["task-refresh", *ids])
        self.assertEqual(case.ref, refreshed["agent_ref"])
        flag, case.delivery = shlex.split(refreshed["delivery_command"])[-2:]
        self.assertEqual("--delivery-sha256", flag)
        self.assertEqual(1, case.read()["task_pack"]["task"]["task_revision"])
        self.invoke(["task-ack", *ids, "--revision", "1", "--ack-source", "native:fixture"])
        self.release(case, error=True)
        case.followup()
        self.assertNotEqual(receipt["execution_sha256"], self.release(case)["execution_sha256"])

    def test_unsettled_revision_cannot_use_the_rework_resume_path(self):
        case = self.case
        case.read()
        case.followup()
        receipt = self.release(case)
        case.update({"tasks": {"api": {"revise": {"set": {"controlled_document_projection": no_document_change(), "goal": "A separate change"},
                                                   "source": "user:revision"}}}})
        self.assertEqual(1, self.view()["admission"]["active_writers"])
        self.resume(case, receipt, *capacity(), error=True)
        self.release(case, error=True)
        with self.assertRaises(TaskGraphError):
            execution_slots.require_resumed(self.index, self.f.target, case.ref)

    def test_six_claims_four_finished_only_active_keep_paths_and_semantic_locks(self):
        cases = [self.case, *(self.bind_sibling("worker-" + str(i)) for i in range(2, 7))]
        for case in cases:
            case.read()
        self.finish_together(cases[:4])
        originals = {case.f.original: case.f.original.read_bytes() for case in cases}
        waiting = [self.pending("queue-" + str(i)) for i in range(4)]
        self.pending("occupied-path", path="src/worker-5")
        self.pending("occupied-lock", lock="worker-6")
        self.assertFalse(self.view()["admission"]["candidates"])
        for case in cases[:4]:
            self.assertFalse(self.release(case)["execution_active"])
        self.assertEqual(originals, {p: p.read_bytes() for p in originals})
        current = self.view()
        projection = current["admission"]
        self.assertEqual((2, 2, 0), (projection["active_subagents"], projection["active_writers"],
                                     projection["unbound_claims"]))
        self.assertEqual([item[5] for item in waiting], [item["record"] for item in projection["candidates"]])
        denied = {item["request_id"]: item["reasons"] for item in projection["waiting"] if item["task_id"] == "api"}
        self.assertIn("path_conflict", denied["occupied-path"])
        self.assertIn("semantic_lock_conflict", denied["occupied-lock"])
        self.assertEqual(4, sum(row["active"] and not row["execution_active"] for row in current["tasks"]))
        self.assertEqual("prepared", self.prepare(waiting[0], capacity())["status"])
        intention = self.invoke(["claim", *waiting[1], *capacity(), "--prepare-only"])
        self.invoke(["claim", *waiting[1], *capacity(), "--preparation-id", intention["preparation_id"]])
        for item in waiting[2:]:
            self.assertEqual("claimed", self.invoke(["claim", *item, *capacity()])["status"])
        self.assertEqual(6, self.view()["admission"]["active_writers"])
        self.resume(self.case, self.case.active_task(), *capacity(), error=True)

    def test_abandon_requires_latest_terminal_and_never_overrides_resume(self):
        case = self.case
        case.read()
        case.followup(message=True)
        released = self.release(case)
        command = ["abandon", *self.pool, "--request-id", self.f.request, "--reason", "approved retirement"]
        preview = self.invoke(command)
        self.assertFalse(preview["qa_accepted"])
        signed = execution_slots._receipt_path(self.index, self.f.target)
        retained = signed.rename(signed.with_suffix(".held"))
        with self.assertRaises(TaskGraphError):
            execution_slots.require_resumed(self.index, self.f.target, case.ref)
        retained.rename(signed)
        previous = signed.read_bytes()
        stale = execution_slots.inspect_releases(self.f.root, self.f.pm)
        self.resume(case, released, *capacity())
        outstanding = signed.rename(signed.with_suffix(".held"))
        self.release(case, error=True)
        signed.write_bytes(previous)
        signed.chmod(0o600)
        self.assertEqual(1, self.view()["admission"]["pending_resumes"])
        self.release(case, error=True)
        self.resume(case, released, *capacity(), error=True)
        outstanding.replace(signed)
        with patch.object(execution_slots, "inspect_releases", return_value=stale):
            self.invoke([*command, "--confirm-sha256", preview["confirm_sha256"]], error=True)
        self.assertEqual(1, self.view()["admission"]["active_writers"])
        self.assertEqual("resumed", self.invoke(["inspect", *self.pool])["executions"][0]["slot"])

    def test_abandon_after_verified_release_fences_refresh_and_keeps_evidence(self):
        case = self.case
        case.read()
        case.followup(message=True)
        self.release(case)
        before = self.f.original.read_bytes()
        command = ["abandon", *self.pool, "--request-id", self.f.request, "--reason", "approved retirement"]
        token = self.invoke(command)["confirm_sha256"]
        applied = self.invoke([*command, "--confirm-sha256", token])
        self.assertEqual("abandoned", applied["status"])
        self.assertEqual([], self.invoke(["inspect", *self.pool])["executions"])
        self.assertEqual(before, self.f.original.read_bytes())
        with self.assertRaises(TaskGraphError):
            execution_slots.require_resumed(self.index, self.f.target, case.ref)

    def test_release_is_not_delivery_and_resume_consumes_exact_turn(self):
        case = self.case
        self.release(case, error=True)
        case.read()
        self.release(case, error=True)
        case.followup(message=True)
        before = self.f.original.read_bytes()
        reservation = self.invoke(["inspect", *self.pool])["executions"]
        preview = case.active_task()
        self.assertEqual("terminal_verified", preview["phase"])
        self.assertEqual(preview, case.active_task())
        self.assertEqual(reservation, self.invoke(["inspect", *self.pool])["executions"])
        self.assertEqual(1, self.view()["admission"]["active_writers"])
        self.assertFalse(execution_slots._receipt_path(self.index, self.f.target).exists())
        self.assertEqual(before, self.f.original.read_bytes())
        receipt = self.release(case)
        self.assertEqual(preview["execution_turn_id"], receipt["execution_turn_id"])
        self.assertEqual(receipt, self.release(case))
        row = case.active_task()
        self.assertEqual(("execution_released", "RUNNING", True, False, "read", "resume-execution"),
                         tuple(row[k] for k in ("phase", "state", "active", "execution_active", "delivery_status",
                                               "resume_entry")))
        self.assertEqual(receipt["execution_sha256"], row["execution_sha256"])
        self.assertNotIn(case.delivery, json.dumps(receipt))
        with self.assertRaises(TaskGraphError):
            execution_slots.require_resumed(self.index, self.f.target, case.ref)
        self.resume(case, receipt, *capacity(available=0), error=True)
        self.resume(case, {"execution_sha256": "f" * 64}, *capacity(), error=True)
        result = self.resume(case, receipt, *capacity())
        self.assertEqual(("followup_task", case.ref), (result["next_action"], result["agent_ref"]))
        execution_slots.require_resumed(self.index, self.f.target, case.ref)
        self.resume(case, receipt, *capacity(), error=True)
        self.release(case, error=True)
        self.assertEqual(1, self.view()["admission"]["pending_resumes"])
        case.followup()
        self.assertEqual(0, self.view()["admission"]["pending_resumes"])
        newer = self.release(case)
        self.assertNotEqual(newer["execution_sha256"], receipt["execution_sha256"])
        self.resume(case, receipt, *capacity(), error=True)
        self.assertEqual(before, self.f.original.read_bytes())

    def test_unproven_or_changed_terminal_and_grant_stay_occupied(self):
        case = self.case
        case.followup(inventory=False)
        self.release(case, error=True)
        case.read()
        case.write(case.parent, case.parents[:-1])
        self.release(case, error=True)
        case.followup()
        self.invoke(["release-execution", *case.scope, "--expect-sha256", "0" * 64], error=True)
        self.invoke(["release-execution", *case.scope[:3], "codex:" + str(uuid4()), *case.scope[4:],
                     "--expect-sha256", self.f.sha], error=True)
        receipt = self.release(case)
        for path, rows in ((case.child, [*case.children, {"type": "event_msg", "payload": {
                "type": "task_started", "turn_id": str(uuid4())}}]), (case.parent, case.parents[:-1])):
            with self.subTest(path=path):
                original = path.read_bytes()
                case.write(path, rows)
                self.assertEqual(1, self.view()["admission"]["active_writers"])
                self.assertTrue(case.active_task()["execution_active"])
                self.resume(case, receipt, *capacity(), error=True)
                path.write_bytes(original)
        for path in (case.grant, execution_slots._receipt_path(self.index, self.f.target)):
            with self.subTest(path=path):
                original = path.read_bytes()
                path.write_bytes(b"{}")
                self.assertEqual(1, self.view()["admission"]["active_writers"])
                self.release(case, error=True)
                path.write_bytes(original)

    def test_previous_completed_answer_does_not_override_latest_turn_or_running_inventory(self):
        case = self.case
        case.read()
        case.followup(inventory=False)
        prior = case.children[-1]["payload"]["last_agent_message"]
        case.followup()
        output = case.parents[-1]["payload"]
        inventory = json.loads(output["output"])
        for status in ("running", {"completed": "unrelated"}):
            inventory["agents"][-1]["agent_status"] = status
            output["output"] = json.dumps(inventory)
            case.write(case.parent, case.parents)
            self.release(case, error=True)
        inventory["agents"][-1]["agent_status"] = {"completed": prior}
        output["output"] = json.dumps(inventory)
        case.write(case.parent, case.parents)
        self.assertEqual(case.children[-1]["payload"]["turn_id"], self.release(case)["execution_turn_id"])

    def test_returned_lease_can_be_taken_but_cannot_be_resumed_through_conflict(self):
        case = self.case
        case.read()
        case.followup(inventory=False)
        receipt = self.release(case)
        self.assertFalse(receipt["file_protection"])
        contender = self.pending("contender", path="src/one")
        self.assertEqual("prepared", self.prepare(contender, capacity())["status"])
        failed = self.resume(case, receipt, *capacity(), error=True)
        self.assertIn("occupancy conflict", failed["error"])
        self.assertEqual(receipt["execution_sha256"], case.active_task()["execution_sha256"])
        with self.assertRaises(TaskGraphError):
            execution_slots.require_resumed(self.index, self.f.target, case.ref)

    def test_two_resumes_cannot_share_one_host_slot(self):
        cases = [self.case, self.bind_sibling("other")]
        for case in cases:
            case.read()
        self.finish_together(cases)
        receipts = [self.release(case) for case in cases]
        start = Barrier(2)

        def attempt(number):
            case = cases[number]
            start.wait(timeout=10)
            try:
                return execution_slots.change(
                    self.f.root, self.f.pm, case.f.target, case.f.sha, installed="codex",
                    execution_sha=receipts[number]["execution_sha256"],
                    capacity={"configured_subagents": 6, "configured_writers": 6, "host_available_subagents": 1}
                )["status"]
            except (TaskGraphError, BlockingIOError):
                return "denied"

        with ThreadPoolExecutor(max_workers=2) as workers:
            self.assertCountEqual(["execution_resumed", "denied"], workers.map(attempt, (0, 1)))
        view = self.view()["admission"]
        self.assertEqual((1, 1), (view["active_writers"], view["pending_resumes"]))
