"""同一个隔离项目下的多请求发布。真实签收、CAS、综合验收和恢复，宿主事件由夹具生成。"""

import json
from pathlib import Path
import unittest
from uuid import uuid4

from lib.delivery.worktree_cli import git, head, scope
from lib.harness.dispatch import resource_ledger, task_delivery, task_pool
from lib.harness.qa import foundation
from lib.harness.task_graph import records
from tests.harness.dispatch import test_acceptance_snapshot as acceptance, test_writer_qa_handoff as fixtures


class ReceiptHistoryTest(unittest.TestCase):
    def setUp(self):
        f = self.f = fixtures.WriterQAHandoffTest()
        self.addCleanup(f.doCleanups)
        f.setUp()
        git(f.root, "init", "-b", "main")
        git(f.root, "config", "user.name", "Fixture")
        git(f.root, "config", "user.email", "fixture@example.invalid")
        git(f.root, "commit", "--allow-empty", "-m", "baseline")

    def publish(self, request, names, *, review=True, revise=False):
        f = self.f
        f.request = request
        f.original = f.root / (request + ".json")
        f.target = {"record": str(f.original), "request_id": request, "task_id": "api"}
        f.scratch = Path(records.scratch_workspace(f.root, request)["scratch_dir"])
        graph, _ = fixtures.writer_graph(f.root)
        graph["request_id"] = request
        for task in graph["tasks"]:
            task.update(request_id=request, agent_alias=request + "-" + task["id"])
        writer, reviewer = graph["tasks"]
        command = "cat " + " ".join(names)
        writer.update(owned_paths=list(names), verification_commands=[command])
        for doc in writer["controlled_document_access"]["documents"]:
            doc["applies_to"] = writer["owned_paths"]
        reviewer["verification_commands"] = ["test -s src/one"]
        f.original.write_text(json.dumps(graph))
        task_pool.register(f.root, f.pm, str(f.original), f.sha, None)
        f.claim = task_pool.operate(f.root, f.pm, "claim", fixtures.CAPACITY, target=f.target, expected=f.sha)
        f.agent, f.child = "/root/writer-" + request, str(uuid4())
        task_pool.bind(f.root, f.pm, f.claim, {"host": f.host, "agent_id": f.agent})
        delivery = f.read_delivery(f.target, f.agent)
        if revise:
            fields = {"controlled_document_projection": fixtures.no_document_change(), "goal": "修订交付要求"}
            f.update({"tasks": {"api": {"revise": {"set": fields, "source": "user:revision"}}}})
            args = f.root, f.pm, f.agent, request, "api"
            token = task_delivery.refresh(*args, delivery[0], installed=None)["delivery_credential"]
            delivery = token, task_delivery.read_task(*args, token, installed=None)
            task_delivery.acknowledge(*args, token, 1, "fixture:revision", installed=None)
            self.assertEqual(1, f.writer()["task_revision"])
        base = head(f.root)
        for name in names:
            (f.root / name).write_text(request)
        git(f.root, "add", "--", *names)
        git(f.root, "commit", "-m", request)
        f.scope = f.write("scope.json", {"repositories": [scope(f.root, base, head(f.root))]})
        f.standards = f.write("standards.json", [{k: v for k, v in leaf.items() if k != "domain"}
                                                for leaf in graph["standards_contract"]["leaves"]])
        f.run_delivery(command, *names, delivery=delivery)
        case = acceptance.AcceptanceSnapshotTest()
        if not review:
            self.assertEqual("ready", f.advance(codex_rollout=f.rollout())["qa"]["status"])
            target = {**f.target, "task_id": "qa"}
            claim = task_pool.operate(f.root, f.pm, "claim", fixtures.CAPACITY, target=target, expected=f.sha)
            task_pool.bind(f.root, f.pm, claim, {"host": f.host, "agent_id": "/root/pending"})
            return
        case.complete_review(f, reviewer="/root/reviewer-" + request)
        return case

    def checkpoint(self, request):
        view = task_pool.resume_view(self.f.root, self.f.pm, request_id=request)
        self.assertTrue(view["qa_checkpoints"], view["blockers"])
        return view["qa_checkpoints"][0]

    def stop(self):
        return task_pool.qa_reminder(self.f.root, self.f.pm, codex_stop={"stop_hook_active": False})

    def test_partial_multiple_and_reverse_generations(self):
        f = self.f
        old = self.publish("zulu", ["src/one", "src/two"])
        original = f.original
        before = f.sha
        # 旧封存没有单独文件表，必须由原 Writer 交付复原。
        seal = records.decode(old.seal.read_bytes())
        seal.pop("accepted_files")
        seal.pop("native_sha256")
        seal.pop("accepted_standards")
        task_pool._save(old.seal, seal)
        self.publish("alpha", ["src/one"])
        two = f.root / "src/two"
        two.write_text("unreviewed")
        self.assertEqual("qa_receipt_invalid", self.checkpoint("zulu")["phase"])
        self.assertTrue(self.stop())
        two.write_text("zulu")
        self.publish("bravo", ["src/two"])
        self.publish("charlie", ["src/one"])
        for request in ("zulu", "alpha"):
            self.assertEqual("successor_snapshot", self.checkpoint(request).get("acceptance_basis"))
        self.assertFalse(self.stop())
        self.assertFalse(self.stop())
        self.assertEqual(before, records.digest(records.read_record(original)))
        graph = records.decode(records.read_record(original))
        self.assertFalse(foundation.current_request_receipt(graph, graph["tasks"][-1], root=f.root, record_path=original))
        one = f.root / "src/one"
        one.chmod(0o755)
        self.assertEqual("qa_receipt_invalid", self.checkpoint("zulu")["phase"])
        one.chmod(0o644)
        one.write_text("alpha")
        self.assertEqual("qa_receipt_invalid", self.checkpoint("charlie")["phase"])
        self.assertEqual("qa_receipt_invalid", self.checkpoint("zulu")["phase"])
        self.assertTrue(self.stop())

    def test_corruption_and_order(self):
        old = self.publish("first", ["src/one"])
        new = self.publish("second", ["src/one"])
        self.assertFalse(self.stop())
        for proof in (old.review, new.review):
            path = records.record_path(Path(proof["path"]))
            body = path.read_bytes()
            path.write_bytes(body + b" ")
            self.assertEqual("qa_receipt_invalid", self.checkpoint("first")["phase"])
            path.write_bytes(body)
        for case in (old, new):
            seal = records.decode(case.seal.read_bytes())
            for bad in ({"published_sha256": "a" * 64}, {"identity": {**seal["identity"], "pm_id": "codex:foreign"}},
                        {"native": {**seal["native"], "source": "/untrusted"}}):
                task_pool._save(case.seal, {**seal, **bad})
                self.assertEqual("qa_receipt_invalid", self.checkpoint("first")["phase"])
            task_pool._save(case.seal, seal)
        with resource_ledger.connect(self.f.root, write=True) as conn:
            conn.execute("DELETE FROM events WHERE path=? AND sha=?", (str(self.f.original), seal["published_sha256"]))
        self.assertEqual("qa_receipt_invalid", self.checkpoint("first")["phase"])
        self.assertTrue(self.stop())

    def test_revision_and_overlapping_third_delivery(self):
        names = ["src/one", "src/two", "src/three"]
        self.publish("old", names)
        self.publish("replacement", names, revise=True)
        self.publish("latest", names[:2])
        f = self.f
        view = task_pool.resume_view(f.root, f.pm)
        self.assertFalse(view["blockers"])
        self.assertEqual({"old", "replacement", "latest"}, {c["request_id"] for c in view["qa_checkpoints"]})
        for checkpoint in view["qa_checkpoints"]:
            request = checkpoint["request_id"]
            self.assertEqual("qa_passed", checkpoint["phase"])
            self.assertEqual(None if request == "latest" else "successor_snapshot", checkpoint.get("acceptance_basis"))
            self.assertEqual(checkpoint, self.checkpoint(request))
        self.assertFalse(self.stop())

    def test_active_review_is_not_a_successor(self):
        self.publish("first", ["src/one"])
        self.publish("second", ["src/one"], review=False)
        self.assertEqual("qa_receipt_invalid", self.checkpoint("first")["phase"])
        self.assertEqual("qa_receipt_pending", self.checkpoint("second")["phase"])
        self.assertTrue(self.stop())
