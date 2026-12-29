"""Isolated offline maintenance, physical ownership and native decision acceptance."""

from contextlib import nullcontext
import errno
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4
import zipfile

from lib.harness.dispatch import plan_objects, private_storage, session_flow, write_guard
from lib.hosts import dispatch_contract
from lib.hosts.native_questions import Answer
from lib.hosts.native_tools import select_receipts
from lib.maintenance import authorization, filesystem, workflow
from lib.runtime import private_files, record_io as records
from lib.runtime.contracts import Fault, TaskGraphError, fault_details
from lib.runtime.platform_fs import directory_lock, directory_path_binding
from packaging.build_plugin import build
from plugins import runtime_store


ROOT = Path(__file__).resolve().parents[2]


class MaintenanceTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory(prefix="xy-maintenance-452-"))).resolve()
        self.data = self.home / "data"
        self.project = self.home / "project"
        self.project.mkdir()
        self.guard = self.home / "guards"
        self.enterContext(patch.object(session_flow, "user_storage_root", return_value=self.data))
        self.enterContext(patch.object(write_guard, "storage_root", return_value=self.guard))
        self.pm = "codex:" + str(uuid4())
        with session_flow._plan(self.project, self.pm, write=True) as (state, save):
            state["history"] = [{"delivery": {"content": "retained original"}}]
            state["current_note"] = "current"
            save()
        self.folder = session_flow.location(self.project, self.pm)
        self.plan_path = self.folder / "plan.json"

    def orphan(self, text="unpublished"):
        with directory_lock(self.folder):
            objects = plan_objects.PlanObjects(self.plan_path)
            key = objects.encode({"payload": text})
        return objects.folder / key

    def handoff(self, marker=None, *, register=True):
        path = self.folder / ((marker or "xy-" + "b" * 32) + ".activation.txt")
        if register:
            private_storage.store_handoff(path, b"unpublished activation", plan_folder=self.folder)
        else:
            private_storage.store_bytes(path, b"historical unknown original")
        return path

    def paths(self, plan):
        return {row["path"] for row in plan["objects"]}

    def test_private_record_limit_and_handoff_fail_before_publication(self):
        with self.assertRaises(TaskGraphError) as record:
            private_storage.json_body({"x": "x" * private_storage.MAX_INDEX_BYTES})
        self.assertEqual(str(Fault.SIZE), fault_details(record.exception)["code"])
        target = self.folder / ("xy-" + "c" * 32 + ".activation.txt")
        with self.assertRaises(TaskGraphError) as handoff:
            private_storage.store_handoff(target, b"x" * (private_storage.MAX_CODEX_HANDOFF_BYTES + 1), plan_folder=self.folder, native_limit=True)
        self.assertEqual(str(Fault.HANDOFF_SIZE), fault_details(handoff.exception)["code"])
        self.assertFalse(target.exists())
        long_activation = ("C+ activation: verify original role and Skills; read complete source.\n" * 540).encode()
        self.assertGreater(len(long_activation), 35_066)
        private_storage.store_handoff(target, long_activation, plan_folder=self.folder, native_limit=True)
        self.assertEqual(long_activation, target.read_bytes())
        from lib.runtime.safe_text import read_material
        self.assertEqual(long_activation, read_material(target))
        with session_flow._plan(self.project, self.pm, write=True) as (state, save):
            state["current_note"] = "大" * (2 * 1024 * 1024)
            save()
        self.assertEqual("大" * (2 * 1024 * 1024), private_storage.read_plan(self.plan_path)["current_note"])
        self.assertLessEqual(max(p.stat().st_size for p in (self.folder / "plan-objects").iterdir()),
                             private_storage.MAX_INDEX_BYTES)

    def test_preview_reclaims_only_verified_unreferenced_objects_and_handoffs(self):
        orphan = self.orphan()
        handoff = self.handoff()
        historical = self.handoff("xy-" + "a" * 32, register=False)
        pointer = self.plan_path.read_bytes()
        before = private_storage.read_plan(self.plan_path)
        preview = workflow.preview(self.data, "codex", "cleanup")
        self.assertIn(str(orphan), self.paths(preview))
        self.assertIn(str(handoff), self.paths(preview))
        self.assertNotIn(str(historical), self.paths(preview))
        self.assertEqual(preview["bytes"], sum(row["size"] for row in preview["objects"]))
        self.assertTrue(orphan.exists())
        with patch.object(authorization, "approve_desktop", return_value=None):
            result = workflow.apply_desktop(self.data, "codex", "cleanup")
        self.assertEqual(preview["bytes"], result["bytes"])
        self.assertEqual(preview["count"], result["count"])
        self.assertFalse(orphan.exists())
        self.assertFalse(handoff.exists())
        self.assertTrue(historical.exists())
        self.assertEqual(pointer, self.plan_path.read_bytes())
        self.assertEqual(before, private_storage.read_plan(self.plan_path))
        self.assertEqual([], workflow.preview(self.data, "codex", "cleanup")["objects"])
        print(f"maintenance cleanup removed {result['count']} exact objects / {result['bytes']} bytes")

    def test_current_history_and_active_generation_keep_originals(self):
        path = self.handoff()
        orphan = self.orphan()
        with session_flow._plan(self.project, self.pm, write=True) as (state, save):
            state["history"].append({"shared_activation_file": str(path)})
            state["tasks"]["A"] = {"status": "writing"}
            save()
        preview = workflow.preview(self.data, "codex", "cleanup")
        self.assertFalse(preview["objects"])
        self.assertEqual(str(Fault.BUSY), preview["retained"][0]["code"])
        with session_flow._plan(self.project, self.pm, write=True) as (state, save):
            state["tasks"]["A"]["status"] = "closed"
            save()
        preview = workflow.preview(self.data, "codex", "cleanup")
        self.assertIn(str(orphan), self.paths(preview))
        self.assertNotIn(str(path), self.paths(preview))
        self.assertTrue(path.exists())

    def test_unknown_and_corrupt_originals_are_preserved(self):
        orphan = self.orphan()
        other = orphan.parent / ("f" * 64)
        private_storage.store_bytes(other, b"bad content")
        preview = workflow.preview(self.data, "codex", "cleanup")
        self.assertEqual([], preview["objects"])
        self.assertTrue(orphan.exists() and other.exists())
        self.assertEqual(str(Fault.CORRUPT), preview["retained"][-1]["code"])

    def test_legacy_plan_read_only_and_no_orphan_inference(self):
        state = private_storage.read_plan(self.plan_path)
        legacy = self.data / "workflows" / records.digest(private_storage.json_body([str(self.project), self.pm]))
        self.assertEqual(legacy, self.folder)
        # A stale legacy copy at the same root is protected from ambiguous fallback.
        private_storage.store_bytes(self.plan_path, plan_objects.body(state))
        preview = workflow.preview(self.data, "codex", "cleanup")
        self.assertFalse(preview["objects"])
        self.assertTrue(preview["retained"])
        self.assertEqual(plan_objects.body(state), self.plan_path.read_bytes())

    def test_native_choice_is_bound_to_exact_plan_and_consumed_once(self):
        orphan = self.orphan()
        request = workflow.prepare_native(self.data, "codex", "cleanup", self.project, self.pm)
        with patch.object(authorization, "latest_input", return_value=("批准本次维护", {"current": "fake"})):
            with self.assertRaises(TaskGraphError) as rejected:
                workflow.apply_native(self.data, "codex", "cleanup", request["proposal"])
        self.assertEqual(str(Fault.AUTHORIZATION), fault_details(rejected.exception)["code"])
        self.assertTrue(orphan.exists())
        selection = Answer(records.json_digest(request["question"]), authorization.APPROVE, "native-call")
        with patch.object(authorization, "latest_input", return_value=(selection, {"current": "real-native-event"})):
            result = workflow.apply_native(self.data, "codex", "cleanup", request["proposal"])
            self.assertEqual("completed", result["status"])
            with self.assertRaises(TaskGraphError) as repeated:
                workflow.apply_native(self.data, "codex", "cleanup", request["proposal"])
        self.assertEqual(str(Fault.AUTHORIZATION), fault_details(repeated.exception)["code"])
        self.assertFalse(orphan.exists())

    def test_native_decision_rejects_scope_expansion_and_cross_root(self):
        self.orphan()
        request = workflow.prepare_native(self.data, "codex", "cleanup", self.project, self.pm)
        extra = self.orphan("later object")
        with patch.object(authorization, "observe_native") as observe:
            with self.assertRaises(TaskGraphError) as changed:
                workflow.apply_native(self.data, "codex", "cleanup", request["proposal"])
            observe.assert_not_called()
            other = self.home / "another-data"
            other.mkdir(mode=0o700)
            with self.assertRaises(OSError):
                workflow.apply_native(other, "codex", "cleanup", request["proposal"])
        self.assertEqual(str(Fault.CHANGED), fault_details(changed.exception)["code"])
        self.assertTrue(extra.exists())

    def test_link_replacement_after_dialog_never_deletes_foreign_file(self):
        orphan = self.orphan()
        outside = self.home / "foreign"
        outside.write_bytes(b"foreign")

        def swap(_):
            orphan.unlink()
            orphan.symlink_to(outside)

        with patch.object(authorization, "approve_desktop", side_effect=swap):
            with self.assertRaises(TaskGraphError) as changed:
                workflow.apply_desktop(self.data, "codex", "cleanup")
        self.assertEqual(str(Fault.CHANGED), fault_details(changed.exception)["code"])
        self.assertEqual(b"foreign", outside.read_bytes())
        self.assertTrue(orphan.is_symlink())

    def test_interruption_recovers_quarantine_without_replaying_deletion(self):
        orphan = self.orphan()
        before = orphan.read_bytes()
        original_unlink = os.unlink

        def fail_quarantine(name, *args, **kwargs):
            if name == "0" and kwargs.get("dir_fd") is not None:
                raise OSError(errno.EIO, "interrupted")
            return original_unlink(name, *args, **kwargs)

        with patch.object(authorization, "approve_desktop", return_value=None), patch.object(filesystem.os, "unlink", side_effect=fail_quarantine):
            with self.assertRaises(OSError):
                workflow.apply_desktop(self.data, "codex", "cleanup")
        transaction, = (self.data / workflow.MAINTENANCE).iterdir()
        self.assertFalse(orphan.exists())
        self.assertEqual([transaction.name], workflow.preview(self.data, "codex", "cleanup")["pending_transactions"])
        result = workflow.recover_cleanup(self.data, "codex", transaction.name)
        self.assertEqual([str(orphan)], result["restored"])
        self.assertEqual(before, orphan.read_bytes())
        self.assertEqual([], workflow.recover_cleanup(self.data, "codex", transaction.name)["restored"])
        self.assertEqual([], workflow.preview(self.data, "codex", "cleanup")["pending_transactions"])

    def test_cleanup_rejects_moved_isolation_or_transaction_and_keeps_original(self):
        for move_transaction in (False, True):
            with self.subTest(move_transaction=move_transaction):
                orphan = self.orphan(str(move_transaction))
                original = orphan.read_bytes()
                outside = self.home / ("moved-transaction" if move_transaction else "moved-quarantine")
                actual = filesystem.rename_no_replace
                def race(source, destination, source_fd, target_fd):
                    if source == orphan.name:
                        transaction = next((self.data / workflow.MAINTENANCE).iterdir())
                        moving = transaction if move_transaction else transaction / "quarantine"
                        moving.rename(outside)
                        moving.mkdir(mode=0o700)
                        if move_transaction:
                            (moving / "quarantine").mkdir(mode=0o700)
                        (moving / "foreign").write_bytes(b"user original")
                    return actual(source, destination, source_fd, target_fd)
                with patch.object(authorization, "approve_desktop", return_value=None), \
                        patch.object(filesystem, "rename_no_replace", side_effect=race):
                    with self.assertRaises((OSError, ValueError)) as failed:
                        workflow.apply_desktop(self.data, "codex", "cleanup")
                nonce = failed.exception.maintenance_transaction
                transaction = self.data / workflow.MAINTENANCE / nonce
                self.assertEqual(original, orphan.read_bytes())
                moved_transaction = outside if move_transaction else transaction
                moved_quarantine = outside / "quarantine" if move_transaction else outside
                self.assertTrue((moved_transaction / "journal.json").is_file())
                self.assertFalse((moved_transaction / "result.json").exists())
                self.assertFalse((transaction / "result.json").exists())
                self.assertFalse(list(moved_quarantine.iterdir()))
                moving = transaction if move_transaction else transaction / "quarantine"
                self.assertEqual(b"user original", (moving / "foreign").read_bytes())
                moving.rename(self.home / ("replacement-transaction" if move_transaction else "replacement-quarantine"))
                outside.rename(moving)
                self.assertEqual("reconciled", workflow.recover_cleanup(self.data, "codex", nonce)["status"])
                # 上一事务和原件已完整恢复，本子场景只移除自己的夹具数据。
                orphan.unlink()
                transaction.rename(self.home / ("finished-transaction" if move_transaction else "finished-quarantine"))

    def test_recovery_rejects_moved_quarantine_during_listing_or_link(self):
        for during_link in (False, True):
            with self.subTest(during_link=during_link):
                orphan = self.orphan(str(during_link))
                original = orphan.read_bytes()
                actual_unlink = os.unlink
                def interrupt(name, *args, **kwargs):
                    if name == "0" and kwargs.get("dir_fd") is not None:
                        raise OSError(errno.EIO, "interrupted")
                    return actual_unlink(name, *args, **kwargs)
                with patch.object(authorization, "approve_desktop", return_value=None), \
                        patch.object(filesystem.os, "unlink", side_effect=interrupt):
                    with self.assertRaises(OSError) as failed:
                        workflow.apply_desktop(self.data, "codex", "cleanup")
                nonce = failed.exception.maintenance_transaction
                transaction = self.data / workflow.MAINTENANCE / nonce
                quarantine = transaction / "quarantine"
                outside = self.home / ("moved-link" if during_link else "moved-list")
                directory_info = quarantine.stat()
                actual_list = os.listdir
                actual_link = os.link
                def move():
                    quarantine.rename(outside)
                    quarantine.mkdir(mode=0o700)
                    (quarantine / "foreign").write_bytes(b"user original")
                def list_race(fd):
                    names = actual_list(fd)
                    if not during_link and isinstance(fd, int) and os.path.samestat(os.fstat(fd), directory_info):
                        move()
                    return names
                def link_race(source, target, **kwargs):
                    actual_link(source, target, **kwargs)
                    if during_link and source == "0":
                        move()
                with patch.object(os, "listdir", side_effect=list_race), patch.object(os, "link", side_effect=link_race):
                    with self.assertRaises((OSError, ValueError)):
                        workflow.recover_cleanup(self.data, "codex", nonce)
                self.assertFalse(orphan.exists())
                self.assertEqual(original, (outside / "0").read_bytes())
                self.assertEqual(1, (outside / "0").stat().st_nlink)
                self.assertEqual(b"user original", (quarantine / "foreign").read_bytes())
                self.assertTrue((transaction / "journal.json").is_file())
                self.assertFalse((transaction / "result.json").exists())
                quarantine.rename(self.home / ("replacement-link" if during_link else "replacement-list"))
                outside.rename(quarantine)
                result = workflow.recover_cleanup(self.data, "codex", nonce)
                self.assertEqual([str(orphan)], result["restored"])
                self.assertEqual(original, orphan.read_bytes())
                orphan.unlink()

    def test_cleanup_result_and_native_proposal_movement_cannot_claim_completion(self):
        orphan = self.orphan()
        request = workflow.prepare_native(self.data, "codex", "cleanup", self.project, self.pm)
        proposal = self.data / workflow.MAINTENANCE / request["proposal"]
        moved_proposal = self.home / "moved-proposal"
        def move_proposal(*args):
            proposal.rename(moved_proposal)
            proposal.mkdir(mode=0o700)
            (proposal / "foreign").write_bytes(b"foreign")
            return {"observed": True}
        with patch.object(authorization, "observe_native", side_effect=move_proposal):
            with self.assertRaises((OSError, ValueError)):
                workflow.apply_native(self.data, "codex", "cleanup", request["proposal"])
        self.assertTrue(orphan.exists())
        self.assertFalse((moved_proposal / "consumed.json").exists())
        self.assertFalse((proposal / "consumed.json").exists())
        proposal.rename(self.home / "replacement-proposal")
        moved_proposal.rename(proposal)

        actual = private_files.rename_no_replace
        outside = self.home / "moved-result"
        def publish(source, target, source_fd, target_fd):
            actual(source, target, source_fd, target_fd)
            if target == "result.json":
                transaction = next(node for node in (self.data / workflow.MAINTENANCE).iterdir() if node != proposal)
                transaction.rename(outside)
                transaction.mkdir(mode=0o700)
                (transaction / "result.json").write_bytes(b"foreign result")
        with patch.object(authorization, "approve_desktop", return_value=None), \
                patch.object(private_files, "rename_no_replace", side_effect=publish):
            with self.assertRaises((OSError, ValueError)) as failed:
                workflow.apply_desktop(self.data, "codex", "cleanup")
        transaction = self.data / workflow.MAINTENANCE / failed.exception.maintenance_transaction
        self.assertTrue((outside / "journal.json").is_file())
        self.assertFalse((outside / "result.json").exists())
        self.assertEqual(b"foreign result", (transaction / "result.json").read_bytes())
        self.assertFalse(orphan.exists())  # 已完成单项删除，未提交整个事务结果。
        transaction.rename(self.home / "replacement-result")
        outside.rename(transaction)
        self.assertEqual([str(orphan)], workflow.recover_cleanup(self.data, "codex", transaction.name)["absent"])

    def test_cleanup_parent_relocation_during_kernel_move_restores_original(self):
        orphan = self.orphan()
        original = orphan.read_bytes()
        row = filesystem.file_row(self.data, orphan, effect="cleanup", recovery="none")
        quarantine = self.home / "quarantine"
        quarantine.mkdir(mode=0o700)
        moved = self.home / "moved-parent"
        actual = filesystem.rename_no_replace
        def race(source, target, source_fd, target_fd):
            if source == orphan.name:
                orphan.parent.rename(moved)
                orphan.parent.mkdir(mode=0o700)
            return actual(source, target, source_fd, target_fd)
        with directory_lock(self.data) as root_fd, directory_lock(quarantine) as qfd:
            with patch.object(filesystem, "rename_no_replace", side_effect=race):
                with self.assertRaises((OSError, ValueError)):
                    filesystem.remove_file(root_fd, self.data, row, qfd, "0",
                                           verify_quarantine=directory_path_binding(quarantine, qfd))
        self.assertEqual(original, (moved / orphan.name).read_bytes())
        self.assertFalse(list(quarantine.iterdir()))
        self.assertFalse(list(orphan.parent.iterdir()))

    def test_restore_parent_relocation_removes_only_new_recovery_link(self):
        orphan = self.orphan()
        original = orphan.read_bytes()
        row = filesystem.file_row(self.data, orphan, effect="cleanup", recovery="none")
        quarantine = self.home / "quarantine"
        quarantine.mkdir(mode=0o700)
        os.rename(orphan, quarantine / "0")
        moved = self.home / "moved-parent"
        actual = os.link

        def race(source, target, **kwargs):
            actual(source, target, **kwargs)
            orphan.parent.rename(moved)
            orphan.parent.mkdir(mode=0o700)
            orphan.write_bytes(b"concurrent")

        with directory_lock(self.data) as root_fd, directory_lock(quarantine) as qfd:
            with patch.object(filesystem.os, "link", side_effect=race):
                with self.assertRaises((OSError, ValueError)):
                    filesystem.restore_file(root_fd, self.data, row, qfd, "0",
                                            verify_quarantine=directory_path_binding(quarantine, qfd))
            self.assertFalse((moved / orphan.name).exists())
            self.assertEqual(original, (quarantine / "0").read_bytes())
            self.assertEqual(1, (quarantine / "0").stat().st_nlink)
            self.assertEqual(b"concurrent", orphan.read_bytes())
            orphan.parent.rename(self.home / "replacement")
            moved.rename(orphan.parent)
            filesystem.restore_file(root_fd, self.data, row, qfd, "0",
                                            verify_quarantine=directory_path_binding(quarantine, qfd))
        self.assertEqual(original, orphan.read_bytes())
        self.assertFalse((quarantine / "0").exists())

    def test_permission_parent_relocation_rolls_back_only_own_change(self):
        self.folder.chmod(0o500)
        row = filesystem.permission_row(self.data, self.folder)
        moved = self.home / "moved-folder"
        actual = os.fchmod
        def race(fd, mode):
            result = actual(fd, mode)
            if mode == 0o700:
                self.folder.rename(moved)
                self.folder.mkdir(mode=0o500)
            return result
        with directory_lock(self.data) as root_fd, patch.object(filesystem.os, "fchmod", side_effect=race):
            with self.assertRaises((OSError, ValueError)):
                filesystem.repair_permission(root_fd, self.data, row)
        self.assertEqual(0o500, stat.S_IMODE(moved.stat().st_mode))
        self.assertEqual(0o500, stat.S_IMODE(self.folder.stat().st_mode))
        moved.chmod(0o700)
        self.folder.chmod(0o700)

    def test_minimal_permissions_restore_only_known_directory(self):
        unknown = self.data / "unknown"
        unknown.mkdir(mode=0o500)
        self.folder.chmod(0o500)
        preview = workflow.preview(self.data, "codex", "permissions")
        self.assertEqual({str(self.folder)}, self.paths(preview))
        self.assertEqual(0o500, stat.S_IMODE(self.folder.stat().st_mode))
        with patch.object(authorization, "approve_desktop", return_value=None):
            result = workflow.apply_desktop(self.data, "codex", "permissions")
        self.assertEqual(1, result["count"])
        self.assertEqual(0o700, stat.S_IMODE(self.folder.stat().st_mode))
        self.assertEqual(0o500, stat.S_IMODE(unknown.stat().st_mode))
        unknown.chmod(0o700)

    def test_permissions_preserve_acl_and_guard_originals(self):
        self.folder.chmod(0o500)
        with patch.object(filesystem, "_extended_acl", return_value=True):
            preview = workflow.preview(self.data, "codex", "permissions")
        self.assertEqual([], preview["objects"])
        self.assertEqual(0o500, stat.S_IMODE(self.folder.stat().st_mode))
        self.folder.chmod(0o700)
        token = write_guard.acquire(self.project, self.pm + "/A/1/1", ["exclusive:database"])
        raw = (self.guard / "active.json").read_bytes()
        self.guard.chmod(0o500)
        with patch.object(authorization, "approve_desktop", return_value=None):
            result = workflow.guard_permissions("codex", interactive=True)
        self.assertEqual("completed", result["status"])
        self.assertEqual(raw, (self.guard / "active.json").read_bytes())
        self.assertTrue(write_guard.held(self.project, self.pm + "/A/1/1", token))

    def test_recover_preserves_exact_existing_plan(self):
        before = self.plan_path.read_bytes()
        result = workflow.recover_plan(self.data, "codex", self.project, self.pm, ROOT, "0" * 64)
        self.assertEqual("reconciled", result["status"])
        self.assertEqual(before, self.plan_path.read_bytes())
        other = self.home / "other-project"
        other.mkdir()
        with self.assertRaises(OSError):
            workflow.recover_plan(self.data, "codex", other, self.pm, ROOT, "0" * 64)


class FaultAndNativeTest(unittest.TestCase):
    def test_fault_classification_uses_type_and_errno(self):
        self.assertEqual(str(Fault.PERMISSION), fault_details(OSError(errno.EACCES, "unrelated text"))["code"])
        self.assertEqual(str(Fault.PENDING), fault_details(TaskGraphError("changed words", code=Fault.PENDING))["code"])

    def test_yielded_native_wait_pending_and_duplicate_commands(self):
        call = {"type": "response_item", "payload": {"type": "custom_tool_call", "call_id": "call1",
                "name": "exec", "input": 'text(await tools.exec_command({"cmd":"check"}))'}}
        yielded = {"type": "response_item", "payload": {"type": "custom_tool_call_output", "call_id": "call1",
                   "output": "Script running with cell ID x\nWall time 1.0 seconds\nOutput:\n"}}
        facts = dispatch_contract.native_event_settlement("codex", dispatch_contract.join_codex_waits([call, yielded]))
        self.assertIn("call1", facts.unresolved)
        result = {"type": "response_item", "payload": {"type": "custom_tool_call_output", "call_id": "call1",
                  "output": [{"type": "input_text", "text": "Script completed"},
                             {"type": "input_text", "text": '{"exit_code":0,"output":"ok"}'}]}}
        duplicate = {**call, "payload": {**call["payload"], "call_id": "call2"}}
        duplicate_result = {**result, "payload": {**result["payload"], "call_id": "call2"}}
        chosen, = select_receipts([call, result, duplicate, duplicate_result], ["check"])
        self.assertEqual((duplicate, duplicate_result), chosen.events)
        with self.assertRaises(TaskGraphError):
            select_receipts([call, result, call, result], ["check"])

    def test_runtime_cleanup_digest_only_cannot_authorize_and_preview_is_concrete(self):
        from argparse import Namespace
        with TemporaryDirectory(prefix="xy-runtime-cleanup-") as temporary:
            store = Path(temporary).resolve() / "runtime"
            store.mkdir(mode=0o700)
            active, old = "a" * 64, "b" * 64
            folder = store / old
            folder.mkdir(mode=0o700)
            file = folder / "verified"
            private_storage.store_bytes(file, b"old runtime")
            folder.chmod(0o500)
            state = dict(host="codex", active=active, previous=old, retained=[active, old], entries={})
            runtime_store._write_pointer(store, state)
            nodes = {folder, file}
            candidate = folder, {file}, {folder}, {path: runtime_store._stamp(path) for path in nodes}
            identity = "codex", None, None
            args = Namespace(command="preview-cleanup", sha256=active, backup_sha256=old)
            keep, candidates = {active: "active"}, {old: candidate}
            with patch.object(runtime_store, "_installed"), patch.object(runtime_store, "_backup"), \
                    patch.object(runtime_store, "_upgrade_guard", return_value=nullcontext({})), \
                    patch.object(runtime_store, "_cleanup_plan", return_value=(keep, candidates)), \
                    patch.object(runtime_store, "_collect") as collect:
                preview = runtime_store._verify_upgrade(args, identity, store, state)
                self.assertEqual(2, preview["cleanup"]["count"])
                self.assertEqual(len(b"old runtime"), preview["cleanup"]["bytes"])
                permissions = preview["cleanup"]["objects"][0]["permission_repairs"]
                self.assertEqual([str(folder)], [item["path"] for item in permissions])
                args.command = "verify-upgrade"
                args.expect_revision = preview["revision"]
                with self.assertRaises(runtime_store.RuntimeFault) as blocked:
                    runtime_store._verify_upgrade(args, identity, store, state)
                self.assertEqual(str(Fault.AUTHORIZATION), fault_details(blocked.exception)["code"])
                collect.assert_not_called()
                self.assertTrue(file.exists())
                self.assertEqual(0o500, stat.S_IMODE(folder.stat().st_mode))
                args._approved_cleanup = preview["revision"]  # Model the private native-approved invocation.
                self.assertEqual("verified", runtime_store._verify_upgrade(args, identity, store, state)["status"])
                self.assertEqual(0o700, stat.S_IMODE(folder.stat().st_mode))
                collect.assert_called_once()

    def test_missing_original_runtime_requires_exact_plan_origin_and_independent_copy(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            data = root / "data"
            data.mkdir(mode=0o700)
            copy = root / "copy"
            copy.mkdir(mode=0o700)
            original = root / "historical-cache"
            source = "a" * 64
            with patch.dict(os.environ, PLUGIN_DATA=str(data)), patch.object(runtime_store, "_fixed_source") as verify:
                with self.assertRaises(RuntimeError):
                    runtime_store.verify_retained_package(original, "codex", active=copy)
                verify.assert_not_called()
                with private_storage.offline_recovery("codex", data, copy, "b" * 64, {str(original): source}):
                    self.assertEqual(copy, runtime_store.verify_retained_package(original, "codex", active=copy))
                    verify.assert_called_once_with(copy, "codex", source)
                    original.mkdir(mode=0o700)
                    verify.side_effect = RuntimeError("changed original")
                    with self.assertRaisesRegex(RuntimeError, "changed original"):
                        runtime_store.verify_retained_package(original, "codex", active=copy)

    def test_runtime_cleanup_rejects_relocated_subdirectory_and_store(self):
        for root_move in (False, True):
            with self.subTest(root_move=root_move), TemporaryDirectory() as temporary:
                base = Path(temporary).resolve()
                store = base / "runtime"
                candidate = store / ("b" * 64)
                child = candidate / "child"
                child.mkdir(parents=True, mode=0o700)
                moving = store if root_move else candidate
                target = candidate if root_move else child
                originals = {candidate} if root_move else {candidate, child}
                if root_move:
                    child.rmdir()
                stamps = {path: runtime_store._stamp(path) for path in originals}
                expected = target.stat()
                moved = base / "outside"
                actual = filesystem.rename_no_replace

                def race(source, destination, source_fd, target_fd):
                    if source == target.name:
                        moving.rename(moved)
                        moving.mkdir(mode=0o700)
                        # A replacement at the current lexical path is unrelated.
                        replacement = moving / target.name
                        replacement.mkdir(mode=0o700)
                        (replacement / "user").write_bytes(b"foreign")
                    return actual(source, destination, source_fd, target_fd)

                with patch.object(filesystem, "rename_no_replace", side_effect=race):
                    with self.assertRaises((OSError, ValueError)):
                        runtime_store._remove(candidate, set(), originals, stamps)
                recovered = moved / target.name
                self.assertTrue(os.path.samestat(expected, recovered.stat()))
                self.assertEqual(b"foreign", (moving / target.name / "user").read_bytes())
                self.assertEqual([target.name], sorted(path.name for path in moved.iterdir()))

    def test_runtime_pointer_relocation_preserves_prior_state_and_foreign_root(self):
        with TemporaryDirectory() as temporary:
            base = Path(temporary).resolve()
            store = base / "runtime"
            store.mkdir(mode=0o700)
            old = {"host": "codex", "active": "a" * 64, "previous": None, "retained": ["a" * 64], "entries": {}}
            runtime_store._write_pointer(store, old)
            original = (store / "active.json").read_bytes()
            outside = base / "moved-runtime"
            actual = private_files.rename_exchange
            def race(source, target, source_fd, target_fd):
                actual(source, target, source_fd, target_fd)
                if not outside.exists():
                    store.rename(outside)
                    store.mkdir(mode=0o700)
                    (store / "active.json").write_bytes(b"foreign pointer")
            with patch.object(private_files, "rename_exchange", side_effect=race):
                with self.assertRaises((OSError, ValueError)):
                    runtime_store._write_pointer(store, {**old, "entries": {"pending": True}})
            self.assertEqual(original, (outside / "active.json").read_bytes())
            self.assertEqual(b"foreign pointer", (store / "active.json").read_bytes())
            self.assertEqual({"active.json", "initialized"}, {path.name for path in outside.iterdir()})

    def test_runtime_directory_isolation_preserves_competing_original_name(self):
        with TemporaryDirectory() as temporary:
            base = Path(temporary).resolve()
            store = base / "runtime"
            candidate = store / ("b" * 64)
            child = candidate / "child"
            child.mkdir(parents=True, mode=0o700)
            approved = child.stat()
            directories = {candidate, child}
            stamps = {path: runtime_store._stamp(path) for path in directories}
            moved = base / "outside"
            actual = filesystem.rename_no_replace

            def race(source, destination, source_fd, target_fd):
                result = actual(source, destination, source_fd, target_fd)
                if source == child.name:
                    candidate.rename(moved)
                    candidate.mkdir(mode=0o700)
                    (moved / child.name).mkdir(mode=0o700)
                    (moved / child.name / "user").write_bytes(b"replacement")
                return result

            with patch.object(filesystem, "rename_no_replace", side_effect=race):
                with self.assertRaises((OSError, ValueError)):
                    runtime_store._remove(candidate, set(), directories, stamps)
            self.assertEqual(b"replacement", (moved / child.name / "user").read_bytes())
            isolated, = [path for path in moved.iterdir() if path.name.startswith(".xy-cleanup-")]
            self.assertTrue(os.path.samestat(approved, isolated.stat()))
            self.assertFalse(list(candidate.iterdir()))

    def test_interrupted_runtime_root_quarantine_preserves_cleanup_index(self):
        from contextlib import ExitStack
        with TemporaryDirectory() as temporary:
            store = Path(temporary).resolve() / "runtime"
            store.mkdir(mode=0o700)
            active, old = "a" * 64, "b" * 64
            target = store / old
            target.mkdir(mode=0o700)
            file = target / "source"
            private_storage.store_bytes(file, b"verified runtime file")
            state = dict(host="codex", active=active, previous=old, retained=[active, old], entries={})
            runtime_store._write_pointer(store, state)
            candidate = target, {file}, {target}, {path: runtime_store._stamp(path) for path in (file, target)}
            original_rmdir = os.rmdir

            def interrupted(name, **options):
                if str(name).startswith(".xy-cleanup-root-"):
                    raise OSError(errno.EIO, "interrupted before root removal")
                return original_rmdir(name, **options)

            with patch.object(runtime_store, "_check_idle"), patch.object(os, "rmdir", side_effect=interrupted):
                with self.assertRaises(OSError):
                    runtime_store._collect(store, state, {}, {active: "active"}, {old: candidate})
            state = runtime_store._state(store, "codex")
            self.assertEqual([old], runtime_store._pending_cleanup(state))
            self.assertFalse(target.exists())
            with patch.object(runtime_store, "_check_idle"), ExitStack() as stack:
                remaining = runtime_store._remaining(store, old, "codex", state["entries"]["cleanup:" + old], stack)
                self.assertTrue(remaining[0].name.startswith(".xy-cleanup-root-"))
                updated = runtime_store._collect(store, state, state["entries"], {active: "active"}, {old: remaining})
            self.assertFalse(remaining[0].exists())
            self.assertEqual([], runtime_store._pending_cleanup(updated))


class PackagedMaintenanceTest(unittest.TestCase):
    def test_verified_independent_copy_runs_doctor_without_host_plugin(self):
        with TemporaryDirectory(prefix="xy-offline-package-") as temp:
            root = Path(temp).resolve()
            version = (ROOT / "product/PLUGIN_VERSION").read_text().strip()
            self.assertEqual("0.4.52", version)
            directory = root / "workflow"
            directory.mkdir()
            archive = build(ROOT, directory, "codex")
            extracted = root / "independent"
            extracted.mkdir(mode=0o700)
            with zipfile.ZipFile(archive) as package:
                package.extractall(extracted)
                metadata = package.read("sources.json")
                self.assertIn("skills/xy-maintenance/SKILL.md", package.namelist())
            artifact = {"path": archive.relative_to(root).as_posix(), "host": "codex", "kind": "plugin",
                        "product": "workflow", "version": version, "sha256": records.digest(archive.read_bytes())}
            manifest = {"schema_version": 1, "status": "BUILD_VERIFIED", "runtime_verified": False,
                        "source": {"dirty": True, "revision": "0" * 40, "tree_sha256": "0" * 64},
                        "versions": {"workflow": version, "native-config": version}, "channel": "stable",
                        "version_sources": dict.fromkeys(("workflow", "native-config"), "product/PLUGIN_VERSION"),
                        "artifacts": [artifact], "runtime_sources_sha256": {"codex": records.digest(metadata)}}
            manifest_path = root / "candidate-manifest.json"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            data = root / "data"
            data.mkdir(mode=0o700)
            invocation = [sys.executable, "-IBS", str(extracted / "plugins/maintenance/workflow_maintenance.py"),
                          "--host", "codex", "--manifest", str(manifest_path), "--manifest-sha256",
                          records.digest(manifest_path.read_bytes()), "--data-root", str(data), "doctor"]
            result = subprocess.run(invocation, cwd=root, capture_output=True, text=True, check=False)
            self.assertEqual(0, result.returncode, result.stderr + result.stdout)
            self.assertEqual("checked", json.loads(result.stdout)["status"])
            self.assertFalse(list(data.iterdir()))
            from tests.prototype.test_prototype_workspace import (PROTOTYPE_RELATIVE, bind_requirement_documents,
                                                                  tree_snapshot, write_valid_project)
            from lib.documents.prototype_file_entry import prepare_delivery
            project = write_valid_project(root / "review-fixture").resolve()
            bind_requirement_documents(project)
            page = (PROTOTYPE_RELATIVE / "settings.html").as_posix()
            private_review = root / "review-private"
            prepare_delivery(project, "project.yaml", [page], data_dir=private_review)
            before = (tree_snapshot(project), tree_snapshot(private_review), tree_snapshot(data))
            diagnosed = subprocess.run([*invocation[:-1], "prototype-doctor", "--project", str(project),
                                        "--adapter", "project.yaml", "--pages", page,
                                        "--review-data-dir", str(private_review)], cwd=root, capture_output=True,
                                       text=True, check=False)
            self.assertEqual(0, diagnosed.returncode, diagnosed.stderr + diagnosed.stdout)
            capability = json.loads(diagnosed.stdout)
            self.assertEqual("ready", capability["status"])
            self.assertEqual(5, capability["capabilities"]["format"])
            self.assertEqual(before, (tree_snapshot(project), tree_snapshot(private_review), tree_snapshot(data)))
            preflight = subprocess.run([*invocation[:-1], "runtime-preflight"], cwd=root, capture_output=True,
                                       text=True, check=False)
            self.assertEqual(0, preflight.returncode, preflight.stderr + preflight.stdout)
            self.assertEqual("compatible", json.loads(preflight.stdout)["status"])
            activated = subprocess.run([*invocation[:-1], "runtime-activate"], cwd=root, capture_output=True,
                                       text=True, check=False)
            self.assertEqual(0, activated.returncode, activated.stderr + activated.stdout)
            active = json.loads(activated.stdout)["active"]
            active_directory = data / "runtime" / active
            original = root / "preserved-original"
            active_directory.rename(original)
            restored = subprocess.run([*invocation[:-1], "runtime-restore"], cwd=root, capture_output=True,
                                      text=True, check=False)
            self.assertEqual(0, restored.returncode, restored.stderr + restored.stdout)
            self.assertEqual("restored", json.loads(restored.stdout)["status"])
            self.assertEqual((original / "codex/sources.json").read_bytes(), (active_directory / "codex/sources.json").read_bytes())
            self.assertTrue(original.is_dir())
            # Same advertised version with a new immutable source pin remains
            # independently selectable and retains the previous physical build.
            from packaging import build_plugin as builder
            updated_root = root / "updated"
            read_source = builder.read_source

            def changed_source(source, relative):
                body = read_source(source, relative)
                return body + b"\n# independent candidate revision\n" if relative == "plugins/source_pack.py" else body

            with patch.object(builder, "read_source", side_effect=changed_source):
                updated_archive = builder.build(ROOT, updated_root / "workflow", "codex")
            with zipfile.ZipFile(updated_archive) as updated_zip:
                updated_metadata = updated_zip.read("sources.json")
            updated_manifest = {**manifest, "artifacts": [{**artifact, "sha256": records.digest(updated_archive.read_bytes())}],
                                "runtime_sources_sha256": {"codex": records.digest(updated_metadata)}}
            updated_manifest_path = updated_root / "candidate-manifest.json"
            updated_manifest_path.write_text(json.dumps(updated_manifest), encoding="utf-8")
            second = subprocess.run([*invocation[:-1], "runtime-activate", "--candidate-manifest", str(updated_manifest_path),
                                     "--candidate-sha256", records.digest(updated_manifest_path.read_bytes())],
                                    cwd=root, capture_output=True, text=True, check=False)
            self.assertEqual(0, second.returncode, second.stderr + second.stdout)
            second_pin = json.loads(second.stdout)["active"]
            self.assertNotEqual(active, second_pin)
            self.assertTrue(active_directory.is_dir())
            self.assertTrue(runtime_store.maintenance_plan_compatible(data / "runtime", {"active": second_pin}, "codex", extracted))
            manifest_path.write_text("{}")
            rejected = subprocess.run(invocation, cwd=root, capture_output=True, text=True, check=False)
            self.assertEqual(1, rejected.returncode)
            self.assertEqual(str(Fault.CORRUPT), json.loads(rejected.stdout)["code"])
            print(f"maintenance offline package {archive.name}: {len(json.loads(metadata)['payload_sha256'])} verified payload files")


def load_tests(loader, standard_tests, pattern):
    from tests.harness.dispatch.test_pm_records import PMRecords
    standard_tests.addTests(loader.loadTestsFromTestCase(PMRecords))
    from tests.packaging.test_runtime_store import RuntimeStoreTest
    from tests.packaging.test_plugin_config_launcher import PluginConfigLauncherTest
    for case, names in (
        (RuntimeStoreTest, ("test_source_cleanup_scope_and_interrupted_pointer", "test_source_resume_partial_cleanup",
                             "test_source_resume_preserves_modified_files", "test_upgrade_serializes_with_plan_publication_and_checks_joint_review")),
        (PluginConfigLauncherTest, ("test_current_root_same_version_digest_conflict_is_readonly_even_with_matching_legacy_root",
                                    "test_real_zip_upgrade_registry_publish_failure_keeps_old_active_and_retries")),
    ):
        standard_tests.addTests(case(name) for name in names)
    return standard_tests


if __name__ == "__main__":
    unittest.main()
