"""双端解包签收与单次证明故障边界。原生事件使用隔离夹具，不模拟宿主审批结果。"""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from lib.harness.dispatch import acceptance_slot, pool_storage, task_delivery, task_pool
from lib.harness.task_graph.model import TaskGraphError
from lib.hosts.handoff import project_scratch_base, validated_scratch_slot
from tests.harness.dispatch import test_agent_lifecycle, test_managed_delivery


class PackagedAcceptanceTest(test_agent_lifecycle.AgentLifecycleTest):
    def exercise(self, host, kind, **options):
        # 保留原两端创建与恢复检查；从实际解包命令验证业务只读角色也只改一次性槽。
        original = self.f.writer_call

        def call(bound, credential, action, *args):
            grant, = self.f.state.rglob("task-delivery-*.json")
            before = grant.read_bytes()
            value = json.loads(before)
            facts = value["facts"]
            slot = Path(facts["complete"]["path"]).with_name(".accept-" + facts["acceptance_slot"]["nonce"])
            self.assertTrue(value["pending_acceptance"])
            self.assertIsNone(value["accepted"])
            if slot.stat().st_size == 0:
                self.assertEqual("task-read", action)
                fresh = original(bound, credential, "task-refresh")
                if host == "codex":
                    self.assertTrue(fresh["delivery_command"] == bound["delivery_command"])
                else:
                    self.assertEqual("issued", fresh["delivery_status"])
                    self.assertNotIn("delivery_credential", fresh)
            result = original(bound, credential, action, *args)
            self.assertTrue(grant.read_bytes() == before)
            self.assertRegex(slot.read_text(), r"^[0-9a-f]{64}$")
            self.assertNotIn(slot.name, json.dumps(result))
            return result

        with patch.object(self.f, "writer_call", side_effect=call):
            super().exercise(host, kind, **options)

    def test_claude_design(self):
        self.exercise("claude", "writer", design=True)


class SlotFailureTest(unittest.TestCase):
    def setUp(self):
        case = self.case = test_managed_delivery.ManagedDeliveryTest()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.enterContext(patch.object(tempfile, "tempdir", str(case.root)))
        self.enterContext(patch.object(acceptance_slot, "supported", return_value=True))
        self.directory = project_scratch_base(case.root) / validated_scratch_slot("request")
        task_delivery._pack_ref.return_value.update(path=str(self.directory / "pack.json"))

    def issue(self):
        command = self.case.issue()["delivery_command"]
        slot, = self.directory.glob(".accept-*")
        return command, slot

    def test_no_private_write_then_verified_archive_and_cleanup_failure(self):
        case = self.case
        command, slot = self.issue()
        with patch.object(task_pool, "_save", side_effect=PermissionError):
            self.assertEqual("verified", case.accept(command)["status"])
            self.assertEqual("read", case.status())
            receipt = task_delivery._read(case.index, case.ref)
            with self.assertRaises(PermissionError):
                task_delivery.archive_acceptance(case.index, case.ref, receipt)
        self.assertTrue(slot.exists())
        unlink = os.unlink

        def deny_cleanup(path, **options):
            if path == slot.name:
                raise PermissionError
            unlink(path, **options)

        with patch.object(os, "unlink", side_effect=deny_cleanup):
            task_delivery.archive_acceptance(case.index, case.ref, receipt)
        self.assertTrue(slot.exists())
        self.assertTrue(receipt == json.loads(case.file.read_bytes()))
        task_delivery.archive_acceptance(case.index, case.ref, receipt)
        self.assertFalse(slot.exists())
        self.assertEqual("read", case.status())
        with self.assertRaisesRegex(TaskGraphError, "already_read"):
            case.accept(command)

    def test_denial_before_write_and_lost_response_after_write(self):
        case = self.case
        command, slot = self.issue()
        with patch.object(os, "write", side_effect=PermissionError):
            with self.assertRaisesRegex(TaskGraphError, "acceptance_not_committed"):
                case.accept(command)
        self.assertEqual("issued", case.status())
        self.assertEqual(command, case.refresh()["delivery_command"])
        with patch.object(os, "fsync", side_effect=OSError):
            with self.assertRaisesRegex(TaskGraphError, "acceptance_unknown"):
                case.accept(command)
        self.assertEqual("read", case.status())
        with self.assertRaisesRegex(TaskGraphError, "already_read"):
            case.accept(command)
        slot.unlink()
        self.assert_unavailable(command)

    def assert_unavailable(self, command):
        self.assertEqual("unavailable", self.case.status())
        for fn in (self.case.refresh, lambda: self.case.accept(command),
                   lambda: task_delivery.unread_grant(self.case.index, self.case.ref)):
            with self.assertRaises(TaskGraphError):
                fn()

    def test_truncation_replacement_and_link_are_never_issued(self):
        command, slot = self.issue()
        self.case.accept(command)
        slot.write_bytes(b"")
        self.assert_unavailable(command)
        moved = slot.rename(slot.with_suffix(".moved"))
        slot.symlink_to(moved)
        self.assert_unavailable(command)
        slot.unlink()
        slot.touch(mode=0o600)
        self.assert_unavailable(command)

    def test_partial_write_and_coarse_clock_do_not_deliver(self):
        command, slot = self.issue()
        write = os.write
        with patch.object(os, "write", side_effect=lambda fd, proof: write(fd, proof[:16])):
            with self.assertRaisesRegex(TaskGraphError, "acceptance_unknown"):
                self.case.accept(command)
        self.assert_unavailable(command)
        facts = json.loads(self.case.file.read_bytes())["facts"]
        slot.write_bytes(b"0" * 64)
        facts["acceptance_slot"]["created"] = slot.stat().st_ctime_ns
        with self.assertRaises(TaskGraphError):
            acceptance_slot.proof(facts)

    def test_revision_rejects_old_proof(self):
        case = self.case
        command, slot = self.issue()
        case.accept(command)
        proof = slot.read_bytes()
        case.pack["task"]["task_revision"] = case.task["task_revision"] = 1
        refreshed = case.refresh()["delivery_command"]
        self.assertFalse(slot.exists())
        current, = self.directory.glob(".accept-*")
        current.write_bytes(proof)
        self.assert_unavailable(refreshed)

    def test_preparation_interruption_reuses_original_slot(self):
        save = pool_storage.save_json

        def interrupt(path, value):
            if path == self.case.file:
                raise OSError("publication interrupted")
            save(path, value)

        with patch.object(pool_storage, "save_json", side_effect=interrupt):
            self.assertEqual("blocked", self.case.issue()["delivery_status"])
        existing, = self.directory.glob(".accept-*")
        command, slot = self.issue()
        self.assertEqual(existing, slot)
        self.assertEqual("verified", self.case.accept(command)["status"])
