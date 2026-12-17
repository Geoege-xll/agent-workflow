"""私有首签事务的故障边界。真实模板、运行时及双宿主 CLI 由打包任务池用例覆盖。"""

from contextlib import nullcontext
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.harness.dispatch import managed_delivery, pool_index, pool_storage, resource_ledger, task_delivery, task_pool
from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError
from tests.harness.dispatch import test_delivery_recovery


class ManagedDeliveryTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.index = self.root / "index.json"
        owner = str(uuid4())
        self.pm = "codex:" + owner
        self.ref = {"host": "codex", "agent_id": "/root/worker"}
        self.file = task_delivery._file(self.index, self.ref)
        self.marker = self.file.with_suffix(".issued")
        target = {"record": str(self.root / "source"), "request_id": "request", "task_id": "worker"}
        self.event = {"status": "bound", "event": "creation", "run": {}, "target": target,
                      "agent_ref": self.ref, "native_creation_evidence": {"startup": {"thread_id": str(uuid4())}}}
        identity = {"target": target, "project": str(self.root), "role": "xy-backend", "source": {}, "agent_ref": self.ref,
                    "claim": {"previous_sha256": "1" * 64}}
        state = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {pool_storage.STATE_HOME_ENV: str(state)}))
        resource_ledger.initialize(self.root)
        with resource_ledger.connect(self.root, write=True) as conn:
            resource_ledger._registered(conn, target["record"], dict(
                owner=self.index.parent.name, sha="2" * 64, requests=["request"], leases=[], settled=False,
                executions=[["worker", "request", "writer", self.ref, "1" * 64]]))
        self.pack = {"task": {"id": "worker"}}
        self.task = {"agent_ref": self.ref, "claim_basis_sha256": "1" * 64}
        self.enterContext(patch.dict(os.environ, {"CODEX_THREAD_ID": owner}))
        self.enterContext(patch.object(pool_index, "delivery_index", side_effect=lambda *a, **k: nullcontext((self.index, {}))))
        self.enterContext(patch.object(task_delivery, "packaged_host", return_value="codex"))
        self.enterContext(patch.object(task_delivery, "_project", return_value=(identity, self.pack, self.pack)))
        self.enterContext(patch.object(task_delivery, "_pack_ref", return_value={"sha256": "2" * 64}))
        self.enterContext(patch.object(managed_delivery, "command",
                                       side_effect=lambda pm, grant: {"delivery_command": grant["commitment"]}))

    def issue(self):
        return task_delivery.issue_bound(self.root, self.pm, self.event, installed="codex")

    def status(self):
        return task_delivery.delivery_status(self.index, self.event["target"], self.task)

    def refresh(self):
        return task_delivery.refresh(self.root, self.pm, self.ref["agent_id"], "request", "worker",
                                     None, installed="codex")

    def accept(self, revision):
        thread = self.event["native_creation_evidence"]["startup"]["thread_id"]
        with patch.dict(os.environ, {"CODEX_THREAD_ID": thread}):
            return task_delivery.read_task(self.root, self.pm, self.ref["agent_id"], "request", "worker",
                                           None, installed="codex", role="xy-backend", delivery_sha256=revision)

    def test_commit_with_lost_response_recovers_only_in_current_call(self):
        issued = self.issue()["delivery_command"]
        key = json.loads(self.marker.read_bytes())["key"]
        save = task_pool._save

        def lose_response(path, value):
            save(path, value)
            raise OSError(f"private write to {path} with {key}")

        with patch.object(task_pool, "_save", side_effect=lose_response) as writes:
            result = self.accept(issued)
        self.assertEqual(1, writes.call_count)
        self.assertEqual(("verified", self.pack), (result["status"], result["task_pack"]))
        self.assertNotIn(key, json.dumps(result))
        self.assertEqual("read", self.status())
        accepted = self.file.read_bytes()
        with self.assertRaises(task_delivery.DeliveryError) as duplicate:
            self.accept(issued)
        self.assertEqual(("already_read", "read"), (duplicate.exception.reason, duplicate.exception.retained_state))
        self.assertEqual(accepted, self.file.read_bytes())

    def test_failed_write_or_persistent_sync_error_never_returns_a_pack(self):
        issued = self.issue()["delivery_command"]
        key = json.loads(self.marker.read_bytes())["key"]
        for owner, operation, state in ((task_pool, "_save", "issued"), (pool_storage, "sync_directory", "read")):
            with patch.object(owner, operation, side_effect=OSError(key)):
                with self.assertRaises(task_delivery.DeliveryError) as failure:
                    self.accept(issued)
            error = failure.exception.diagnostic()
            expected = (("acceptance_not_committed", "acceptance", "issued", "retry_bound_delivery")
                        if state == "issued" else
                        ("acceptance_unknown", "acceptance", "unknown", "recheck_original_bound_delivery"))
            self.assertEqual(expected,
                             (error["reason"], error["stage"], error["retained_state"], error["next_action"]))
            self.assertEqual(state, self.status())
            for private in (str(self.root), issued, key, self.pm, self.ref["agent_id"]):
                self.assertNotIn(private, json.dumps(error))

    def test_lost_ack_cannot_recover_a_changed_receipt_after_directory_sync(self):
        issued = self.issue()["delivery_command"]
        save, sync = task_pool._save, pool_storage.sync_directory
        calls = []

        def lose_ack(path, value):
            save(path, value)
            raise OSError("lost acknowledgement")

        def change_after_sync(path):
            sync(path)
            calls.append(path)
            if len(calls) == 2:
                changed = json.loads(self.file.read_bytes())
                changed["accepted"] = "0" * 64
                self.file.write_text(json.dumps(changed))

        with patch.object(task_pool, "_save", side_effect=lose_ack), \
                patch.object(pool_storage, "sync_directory", side_effect=change_after_sync):
            with self.assertRaises(task_delivery.DeliveryError) as failure:
                self.accept(issued)
        self.assertEqual([self.file.parent] * 2, calls)
        self.assertEqual("acceptance_unknown", failure.exception.reason)

    def test_interruption_during_first_issue_only_resumes_the_same_original_call(self):
        # 两个中断点分别只留下准备态，或同时留下准备态和待提交的授予内容。
        for interruption in (2, 3):
            with self.subTest(interruption=interruption):
                self.file.unlink(missing_ok=True)
                self.marker.unlink(missing_ok=True)
                save = pool_storage.save_json
                calls = 0

                def interrupt(path, value):
                    nonlocal calls
                    calls += 1
                    if calls == interruption:
                        raise OSError("interrupted publication")
                    save(path, value)

                with patch.object(pool_storage, "save_json", side_effect=interrupt):
                    self.assertEqual("blocked", self.issue()["delivery_status"])
                self.assertEqual("unavailable", self.status())
                with self.assertRaises(TaskGraphError):
                    task_delivery.unread_grant(self.index, self.ref)
                startup = self.event["native_creation_evidence"]["startup"]
                with patch.dict(startup, {"thread_id": str(uuid4())}):
                    self.assertEqual("blocked", self.issue()["delivery_status"])
                replay = self.issue()
                self.assertEqual("issued", self.status())
                self.assertEqual(replay["delivery_command"], self.refresh()["delivery_command"])
                self.assertEqual(replay["delivery_command"],
                                 task_delivery.unread_grant(self.index, self.ref)["commitment"])
                self.assertFalse(json.loads(self.marker.read_bytes())["key"] in json.dumps(replay))
                self.assertEqual("verified", self.accept(replay["delivery_command"])["status"])
                self.assertEqual("read", self.status())
                self.file.unlink()
                self.assertEqual("blocked", self.issue()["delivery_status"])

    def test_receipt_changes_lost_output_and_refreshed_grant_cannot_reopen_first_issue(self):
        issued = self.issue()["delivery_command"]
        before = self.file.read_bytes()
        for change in ({"accepted": "0" * 64}, {"commitment": "0" * 64}, {"authorization": "0" * 64}):
            pool_storage.save_json(self.file, {**json.loads(before), **change})
            self.assertEqual("unavailable", self.status())
            with self.assertRaises(TaskGraphError):
                self.accept(issued)
        self.file.write_bytes(before)
        original = self.marker.read_bytes()
        pool_storage.save_json(self.marker, {**json.loads(original), "key": "x" * 43})
        self.assertEqual("unavailable", self.status())
        with self.assertRaises(TaskGraphError):
            self.accept(issued)
        self.marker.write_bytes(original)
        self.accept(issued)
        self.assertEqual("read", self.status())
        with self.assertRaises(TaskGraphError):
            self.refresh()
        with self.assertRaises(TaskGraphError):
            self.accept(issued)
        accepted = self.file.read_bytes()
        pool_storage.save_json(self.file, {**json.loads(accepted), "accepted": None})
        self.assertEqual("unavailable", self.status())
        self.file.write_bytes(accepted)
        self.pack["task"]["task_revision"] = self.task["task_revision"] = 1
        with self.assertRaises(task_delivery.DeliveryError) as stale:
            self.accept(issued)
        self.assertEqual("revision_changed", stale.exception.reason)
        self.assertEqual(accepted, self.file.read_bytes())
        refreshed = self.refresh()["delivery_command"]
        self.assertNotEqual(issued, refreshed)
        with self.assertRaises(task_delivery.DeliveryError) as mismatch:
            self.accept(issued)
        self.assertEqual("delivery_mismatch", mismatch.exception.reason)
        self.assertEqual("issued", self.status())
        with self.assertRaises(TaskGraphError):
            task_delivery.unread_grant(self.index, self.ref)
        self.assertEqual("verified", self.accept(refreshed)["status"])
        self.assertEqual("read", self.status())


class ManagedOriginalTest(unittest.TestCase):
    def test_refresh_and_read_only_recheck_the_original_of_the_same_revision(self):
        # 沿用已绑定的受管夹具，不替换投影、签发或物理存储。只改变隔离池内的原件。
        case = test_delivery_recovery.DeliveryRecoveryTest()
        self.addCleanup(case.doCleanups)
        case.setUp()
        request = case.f
        initial = case.grant.read_bytes()
        facts = records.decode(initial)["facts"]
        logical = Path(facts["complete"]["path"])
        stored = records.record_path(logical, root=request.root)
        body = stored.read_bytes()
        self.assertEqual(facts["complete"]["sha256"], records.digest(body))
        self.assertNotEqual(logical, stored)

        def refresh():
            return task_delivery.refresh(request.root, request.pm, case.agent, request.request, "api",
                                         None, installed="codex")

        def reject(reason):
            for operation in (case.read, refresh):
                with self.assertRaises(task_delivery.DeliveryError) as rejected:
                    operation()
                detail = rejected.exception.diagnostic()
                self.assertEqual((reason, "unchanged"), (detail["reason"], detail["retained_state"]))
                self.assertTrue(detail["next_action"] and detail["recovery"])
                for private in (str(logical), str(request.root), request.pm, case.agent, case.delivery):
                    self.assertNotIn(private, json.dumps(detail))
                self.assertTrue(initial == case.grant.read_bytes())

        self.assertIn("delivery_command", refresh())
        self.assertTrue(initial == case.grant.read_bytes())
        stored.write_bytes(body + b" ")
        self.assertEqual(records.decode(body), records.decode(stored.read_bytes()))
        reject("original_pack_unavailable")
        with patch.object(case, "agent", "/root/another-child"):
            with self.assertRaises(task_delivery.DeliveryError) as masked:
                case.read()
            self.assertEqual("instance_unverified", masked.exception.reason)
        stored.write_bytes(body)
        # 缺少整个持久槽时，即使现图足以重算相同 SHA，也不能凭刷新重建留存包。
        parked = stored.parent.with_name("parked-original")
        stored.parent.rename(parked)
        reject("original_pack_unavailable")
        self.assertFalse(stored.parent.exists())
        parked.rename(stored.parent)
        graph = records.record_path(request.original, root=request.root)
        before = graph.read_bytes()
        changed = records.decode(before)
        changed["tasks"][0]["acceptance_evidence"].append("new verification requirement")
        graph.write_text(json.dumps(changed))
        reject("delivery_projection_changed")
        graph.write_bytes(before)
        self.assertEqual("verified", case.read()["status"])
        self.assertEqual(body, stored.read_bytes())
