"""精确维护旧领取。用真实隔离池，宿主事件由原生格式夹具提供。"""

from datetime import datetime, timezone
import time
import json
import shlex
import unittest
from unittest.mock import patch
import os

from lib.harness.dispatch import project_recovery, resource_ledger, state_contract, task_delivery, task_pool
from lib.harness.task_graph import records
from tests.harness.dispatch import test_execution_slots as slots, test_project_recovery as recovery


class LegacyRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.base = recovery.ProjectRecoveryTest()
        self.addCleanup(self.base.doCleanups)
        self.base.setUp()
        self.fixture = self.base.fixture
        self.case = self.fixture.case
        self.f = self.fixture.f
        self.command = self.base.command
        self.owner = records.digest(self.f.pm.encode())

    def scope(self, request=None, task="api"):
        return ["--owner-sha256", self.owner, "--request-id", request or self.f.request, "--task-id", task]

    def upgrade(self, expected=1):
        with state_contract.upgrade_guard(lambda *args: None) as summary:
            self.assertEqual(expected, summary["registrations"])

    def test_upgrade_after_legacy_release_and_continuation_requires_fence_and_preimage(self):
        # 6998 仅撤下实例和签收，保留创建宿主和投影。沿用真实发布事务及移交入口。
        detach = project_recovery._detach_task

        def legacy(task, before, hold):
            markers = {k: task[k] for k in ("native_creation_host", "writer_projection") if k in task}
            detach(task, before, hold)
            task.update(markers)

        self.fixture.prepare(self.fixture.pending("unbound"), slots.capacity())
        preview = self.command()
        self.base.message(preview["user_message"])
        with patch.object(project_recovery, "_detach_task", legacy):
            self.assertEqual("cleaned", self.command("--confirm-sha256", preview["confirm_sha256"])["status"])
        self.assertEqual("codex", self.f.writer()["native_creation_host"])
        self.upgrade(2)
        self.base.message("继续")
        result = self.command("--mode", "continue", "--request-id", self.f.request)
        self.assertEqual("continued", result["status"])
        before = self.f.original.read_bytes(), resource_ledger.inspect(self.f.root)
        self.upgrade(2)
        self.assertEqual(before, (self.f.original.read_bytes(), resource_ledger.inspect(self.f.root)))
        with self.assertRaises(task_delivery.DeliveryError):
            self.case.read()
        backup = self.fixture.index.with_name("recovery-" + self.case.initial + ".json")
        backup.rename(hidden := backup.with_suffix(".hidden"))
        with self.assertRaisesRegex(RuntimeError, "missing_detachment_original"):
            self.upgrade(2)
        hidden.rename(backup)
        with resource_ledger.connect(self.f.root, write=True) as conn:
            conn.execute("DELETE FROM operations WHERE digest LIKE 'fence:%'")
        with self.assertRaisesRegex(RuntimeError, "missing verified release"):
            self.upgrade(2)

    def test_upgrade_requires_detached_delivery_and_execution_until_release(self):
        self._revoke_resumed_writer()
        self.upgrade()
        for path in (self.case.grant, project_recovery.execution_slots._receipt_path(
                self.fixture.index, self.f.target)):
            path.rename(hidden := path.with_suffix(".hidden"))
            with self.assertRaises(RuntimeError):
                self.upgrade()
            hidden.rename(path)
        self.assertTrue(resource_ledger.inspect(self.f.root)["leases"])

    def test_select_one_claim_only_and_reject_widened_confirmation(self):
        self.case.read()
        self.fixture.finish_together([self.case])
        self.fixture.prepare(self.fixture.pending("other"), slots.capacity())
        before = resource_ledger.inspect(self.f.root)
        selected = self.scope()
        for incomplete in [selected[:2], selected[2:], selected[:-2]]:
            self.command(*incomplete, error=True)
        self.command(*selected, "--mode", "continue", error=True)
        self.assertEqual("blocked", self.command(*self.scope(task="unknown"))["status"])
        self.assertEqual("blocked", self.command(*selected[:1], "0"*64, *selected[2:])["status"])
        inspect = self.command(*selected, "--mode", "inspect")
        self.assertEqual("eligible", inspect["status"], inspect)
        self.assertNotIn(str(self.f.root), json.dumps(inspect))
        preview = self.command(*selected)
        self.assertEqual(before, resource_ledger.inspect(self.f.root))
        self.assertFalse(preview["automatic"])
        self.assertEqual("terminal", preview["records"][0]["tasks"][0]["reason"])
        confirm = ["--confirm-sha256", preview["confirm_sha256"]]
        self.base.message(preview["user_message"])
        for flags in [[], selected[2:4], self.scope("other"), [*selected, "--mode", "inspect"]]:
            self.command(*flags, *confirm, error=True)
        self.assertEqual(before, resource_ledger.inspect(self.f.root))
        result = self.command(*selected, *confirm)
        self.assertEqual("cleaned", result["status"])
        self.assertFalse(resource_ledger.inspect(self.f.root, self.f.request)["leases"])
        self.assertTrue(resource_ledger.inspect(self.f.root, "other")["leases"])
        self.assertTrue(self.case.grant.exists())
        self.command(*selected, *confirm, error=True)
        with self.assertRaises(task_delivery.DeliveryError):
            self.case.read()

    def test_confirmation_accepts_only_one_line_ending_and_rechecks_original_bytes(self):
        selected = self.scope()
        preview = self.command(*selected)
        confirm = ["--confirm-sha256", preview["confirm_sha256"]]
        message = preview["user_message"]
        before = resource_ledger.inspect(self.f.root)
        for text in (" " + message, message + " ", message + "\r", message + "\n\n",
                     message + "\r\n\n", message + "\n附文", message + "\t", "引用\n" + message):
            with self.subTest(suffix=repr(text[-6:])):
                self.base.message(text)
                self.command(*selected, *confirm, error=True)
        with self.base.path.open("a") as stream:
            stream.write(json.dumps(dict(type="event_msg", payload=dict(type="user_message",
                              message=message, images=["fixture"]))) + "\n")
        self.command(*selected, *confirm, error=True)
        self.base.message("重新查看")
        self.command(*selected)
        self.base.message(message + "\n")
        original = project_recovery._publish

        def change_input(*args):
            self.base.message(message + "\r\n")
            return original(*args)

        with patch.object(project_recovery, "_publish", side_effect=change_input):
            error = self.command(*selected, *confirm, error=True)
            self.assertIn("confirmation changed", error["error"])
        self.assertEqual(before, resource_ledger.inspect(self.f.root))
        self.command(*selected, *confirm, error=True)
        self.command(*selected)
        self.base.message(message + "\r\n")
        self.assertEqual("cleaned", self.command(*selected, *confirm)["status"])

    def test_native_exact_directive_one_use_after_registration(self):
        def message(text, timestamp=None, **extra):
            with self.base.path.open("a") as out:
                out.write(json.dumps(dict(type="event_msg", timestamp=timestamp or datetime.now(timezone.utc).isoformat(),
                    payload=dict(type="user_message", message=text, **extra))) + "\n")

        flags = [*self.scope(), "--mode", "detach", "--apply"]
        for text in ("强制解绑 api?", "强制解绑 ap", "强制解绑 api api", "强制解绑 api extra",
                     "引用 强制解绑 api", "释放 api"):
            message(text)
            self.command(*flags, error=True)
        message("强制解绑 api", timestamp="2020-01-01T00:00:00Z")
        self.command(*flags, error=True)
        # 账本事件精确到秒。同秒不假设授权晚于登记。
        time.sleep(1.01)
        message("强制解绑 api", sender="other")
        self.command(*flags, error=True)
        message("强制解绑 api")
        self.assertEqual("cleaned", self.command(*flags)["status"])
        self.command(*flags, error=True)

    def test_directive_rejects_duplicate_names_across_requests(self):
        self.fixture.prepare(self.fixture.pending("duplicate"), slots.capacity())
        time.sleep(1.01)
        with self.base.path.open("a") as out:
            out.write(json.dumps(dict(type="event_msg", timestamp=datetime.now(timezone.utc).isoformat(),
                payload=dict(type="user_message", message="释放 api"))) + "\n")
        self.command(*self.scope(), "--apply", error=True)
        self.assertEqual(2, len(resource_ledger.inspect(self.f.root)["leases"]))

    def test_batch_preview_freshness_and_exact_scope(self):
        self.fixture.prepare(self.fixture.pending("extra"), slots.capacity())
        self.fixture.prepare(self.fixture.pending("untouched"), slots.capacity())
        path = self.f.root / "targets.json"
        entries = [dict(owner_sha256=self.owner, request_id=r, task_id="api") for r in (self.f.request, "extra")]
        flags = ["--targets", str(path)]
        for invalid in ([], entries * 2, [dict(entries[0], wildcard=True)]):
            path.write_text(json.dumps(invalid))
            self.command(*flags, error=True)
        path.write_text(json.dumps(entries))
        self.command(*flags, *self.scope(), error=True)
        message = "确认已停写，授权本项目清理所列旧领取"
        self.base.message(message)
        self.assertEqual(message, self.command(*flags)["user_message"])
        self.command(*flags, "--apply", error=True)
        self.base.message(message + "？")
        self.command(*flags, "--apply", error=True)
        self.command(*flags)
        self.base.message("确认释放")
        path.write_text(json.dumps(entries[1:]))
        self.command(*flags, "--apply", error=True)
        path.write_text(json.dumps(entries))
        result = self.command(*flags, "--apply")
        self.assertEqual("cleaned", result["status"])
        self.assertEqual(2, len(result["records"]))
        self.assertTrue(resource_ledger.inspect(self.f.root, "untouched")["leases"])
        self.command(*flags, "--apply", error=True)

    def test_detach_protects_until_latest_turn_and_rejects_late_grant(self):
        self.case.read()
        original = self.f.original.read_bytes()
        flags = [*self.scope(), "--mode", "detach"]
        self.command("--mode", "detach", error=True)
        preview = self.command(*flags)
        self.assertEqual("stop_unverified", preview["records"][0]["tasks"][0]["reason"])
        self.base.message("确认解绑")
        result = self.command(*flags, "--apply")
        self.assertEqual("partial", result["status"])
        self.assertTrue(result["retained"][0]["management_revoked"])
        self.assertTrue(resource_ledger.inspect(self.f.root)["leases"])
        self.assertEqual(original, self.fixture.index.with_name("recovery-" + self.case.initial + ".json").read_bytes())
        self.assertTrue(self.case.grant.exists())
        with self.assertRaises(task_delivery.DeliveryError):
            self.case.read()
        self.case.invoke(self.case.creation, error=True)
        self.command(*flags, "--apply", error=True)
        self.assertEqual("stop_unverified", self.command(*flags)["retained"][0]["reason"])
        self.case.followup()
        released = self.command(*flags)
        self.assertEqual("cleaned", released["status"], released)
        self.assertTrue(released["automatic"])
        self.assertFalse(resource_ledger.inspect(self.f.root)["leases"])

    def _revoke_resumed_writer(self):
        case = self.case
        case.read()
        case.followup()
        receipt = self.fixture.release(case)
        self.fixture.resume(case, receipt, *slots.capacity())
        flags = [*self.scope(), "--mode", "detach"]
        self.command(*flags)
        self.base.message("确认解绑")
        self.assertEqual("partial", self.command(*flags, "--apply")["status"])
        args = [*self.scope(), "--mode", "recheck"]
        self.assertEqual("blocked", self.command(*args)["status"])
        return args

    def test_resumed_writer_requires_strict_successor_after_revocation(self):
        args = self._revoke_resumed_writer()
        case = self.case
        case.followup()
        case.write(case.child, case.children[:-2])
        self.assertEqual("blocked", self.command(*args)["status"])
        self.assertTrue(resource_ledger.inspect(self.f.root)["leases"])
        case.write(case.child, case.children)
        self.assertEqual("cleaned", self.command(*args)["status"])
        self.assertFalse(resource_ledger.inspect(self.f.root)["leases"])
        self.upgrade()
        self.assertEqual("blocked", self.command(*args)["status"])

    def test_resumed_orphan_checks_previous_events_before_releasing(self):
        args = self._revoke_resumed_writer()
        case = self.case
        completed = len(case.children) - 1
        case.followup()
        case.parent.unlink()
        changed = list(case.children)
        changed[completed] = dict(changed[completed], timestamp="2025-05-01T01:00:00Z")
        case.write(case.child, changed)
        self.assertEqual("blocked", self.command(*args)["status"])
        self.assertTrue(resource_ledger.inspect(self.f.root)["leases"])
        case.write(case.child, case.children)
        self.assertEqual("cleaned", self.command(*args)["status"])
        self.assertFalse(resource_ledger.inspect(self.f.root)["leases"])

    def test_missing_logs_need_two_distinct_kernel_observations_after_revocation(self):
        self.case.read()
        flags = [*self.scope(), "--mode", "detach"]
        self.command(*flags)
        self.base.message("确认解绑")
        self.command(*flags, "--apply")
        self.assertFalse(resource_ledger.inspect(self.f.root)["executions"])
        active = self.case.active_task()
        self.assertFalse(active["execution_active"])
        self.assertEqual("recheck_project_recovery", active["next_action"])
        self.assertTrue(active["file_protection"])
        self.fixture.prepare(self.fixture.pending("independent"), slots.capacity(1, 1, 1))
        self.case.parent.unlink()
        self.case.child.unlink()
        args = [*self.scope(), "--mode", "recheck"]
        self.command(*args, "--apply", error=True)
        with patch.object(project_recovery, "_boot_identity", return_value=None):
            status = self.command(*args)
            self.assertEqual("kernel_identity_unavailable", status["retained"][0]["evidence"]["isolation"])
        with patch.object(project_recovery, "_boot_identity", return_value="1"*64):
            self.assertEqual("recheck_project_recovery", self.inspect(*self.scope())["retained"][0]["evidence"]["isolation"])
            for _ in range(2):
                self.assertEqual("await_verified_kernel_restart",
                                 self.command(*args)["retained"][0]["evidence"]["isolation"])
        self.assertTrue(resource_ledger.inspect(self.f.root, self.f.request)["leases"])
        with patch.object(project_recovery, "_boot_identity", return_value="2"*64):
            self.assertEqual("cleaned", self.command(*args)["status"])
            self.assertEqual("blocked", self.command(*args)["status"])
        self.assertFalse(resource_ledger.inspect(self.f.root, self.f.request)["leases"])
        with self.assertRaises(task_delivery.DeliveryError):
            self.case.read()

    def test_archived_child_requires_unique_terminal_turn(self):
        self.case.read()
        self.case.parent.unlink()
        flags = [*self.scope(), "--mode", "detach"]
        self.command(*flags)
        self.base.message("确认解绑")
        self.command(*flags, "--apply")
        args = [*self.scope(), "--mode", "recheck"]
        archive = project_recovery.native._codex_sessions().parent / "archived_sessions"
        archive.mkdir()
        child = archive / self.case.child.name
        self.case.child.rename(child)
        self.assertEqual("blocked", self.command(*args)["status"])
        self.case.followup()
        self.case.parent.unlink()
        self.assertEqual("child_rollout_ambiguous",
                         self.command(*args)["retained"][0]["evidence"]["terminal_detail"])
        self.case.child.replace(child)
        self.assertEqual("cleaned", self.command(*args)["status"])
        self.assertFalse(resource_ledger.inspect(self.f.root)["leases"])

    def test_signed_revision_diagnostic_never_detaches_original_ack(self):
        case = self.case
        case.read()
        case.update({"tasks": {"api": {"revise": {"set": {
            "controlled_document_projection": slots.no_document_change(), "goal": "new scope"},
            "source": "user:revision"}}}})
        self.assertEqual("delivery_revision_mismatch", self.inspect(*self.scope())["retained"][0]["reason"])
        ids = [*self.fixture.pool, *case.scope[6:], "--agent-id", case.agent]
        refreshed = case.invoke(["task-refresh", *ids])
        case.delivery = shlex.split(refreshed["delivery_command"])[-1]
        case.read()
        case.invoke(["task-ack", *ids, "--revision", "1", "--ack-source", "native:fixture"])
        case.followup()
        before = resource_ledger.inspect(self.f.root)
        blocked, = self.inspect(*self.scope())["retained"]
        self.assertEqual("revised_writer", blocked["reason"], blocked)
        evidence = blocked["evidence"]
        self.assertTrue(evidence["revision_ack"] and evidence["terminal_verified"])
        self.assertEqual("unique", evidence["child"])
        self.assertFalse(evidence["initial_delivery"])
        self.assertEqual("blocked", self.command(*self.scope())["status"])
        self.assertEqual(before, resource_ledger.inspect(self.f.root))
        child = case.child.read_bytes()
        case.child.unlink()
        missing, = self.inspect(*self.scope())["retained"]
        self.assertEqual("child_rollout_missing", missing["reason"])
        self.assertNotIn(str(self.f.root), json.dumps(missing))
        case.child.write_bytes(child)
        case.parent.unlink()
        original = self.f.original.read_bytes()
        flags = [*self.scope(), "--mode", "detach"]
        preview = self.command(*flags)
        self.assertEqual("terminal", preview["records"][0]["tasks"][0]["reason"], preview)
        self.base.message(preview["user_message"])
        result = self.command(*flags, "--apply")
        self.assertEqual("cleaned", result["status"])
        self.assertFalse(result["qa_accepted"])
        self.assertEqual(original, self.fixture.index.with_name(
            "recovery-" + records.digest(original) + ".json").read_bytes())
        with self.assertRaises(task_delivery.DeliveryError):
            case.read()
        self.assertFalse(resource_ledger.inspect(self.f.root)["leases"])

    def test_active_and_recoverable_are_not_reported_as_all_cleaned(self):
        self.case.read()
        blocked = self.command()
        self.assertEqual("blocked", blocked["status"])
        self.fixture.prepare(self.fixture.pending("other"), slots.capacity())
        preview = self.command()
        self.assertEqual("preview", preview["status"])
        self.assertTrue(preview["retained"])
        self.base.message(preview["user_message"])
        result = self.command("--confirm-sha256", preview["confirm_sha256"])
        self.assertEqual("partial", result["status"])
        self.assertTrue(resource_ledger.inspect(self.f.root, self.f.request)["leases"])
        self.assertFalse(resource_ledger.inspect(self.f.root, "other")["leases"])

    def inspect(self, *scope):
        with patch.dict(os.environ, CODEX_THREAD_ID=self.base.owner):
            return self.case.invoke(["inspect-recovery", "--root", str(self.f.root),
                                     "--pm-id", self.base.pm, *scope])

    def test_orphan_requires_signed_post_startup_completion_and_stable_child(self):
        self.case.read()
        self.case.parent.unlink()
        selected = self.scope()
        self.assertEqual("blocked", self.inspect(*selected)["status"])
        self.case.followup()
        self.case.parent.unlink()
        before = resource_ledger.inspect(self.f.root)
        self.assertEqual("eligible", self.inspect(*selected)["status"])
        preview = self.command(*selected)
        self.assertFalse(preview["automatic"])
        self.base.message(preview["user_message"])
        confirm = ["--confirm-sha256", preview["confirm_sha256"]]
        self.case.write(self.case.child, [*self.case.children,
            dict(type="event_msg", payload=dict(type="task_started", turn_id="later"))])
        self.command(*selected, *confirm, error=True)
        self.assertEqual("blocked", self.inspect(*selected)["status"])
        self.assertEqual(before, resource_ledger.inspect(self.f.root))
        self.case.write(self.case.child, self.case.children)
        result = self.command(*selected, *confirm)
        self.assertEqual("cleaned", result["status"])
        self.assertFalse(resource_ledger.inspect(self.f.root)["leases"])

    def test_legacy_preparation_requires_explicit_confirmation_not_missing_modern_permit(self):
        legacy = self.fixture.pending("legacy")
        # 隔离夹具仅模拟旧签发器发布时的四字段正文，不回写准备证明或占用。
        dumps, store = json.dumps, task_pool._store_bytes

        def old_format(value, **options):
            if isinstance(value, dict) and "pending_launch_sha256" in value:
                value = {k: v for k, v in value.items() if k != "pending_launch_sha256"}
            return dumps(value, **options)

        def publish(path, body):
            if path.suffix != ".pending":
                store(path, body)

        with (patch.object(task_pool.json, "dumps", old_format), patch.object(task_pool, "_store_bytes", publish),
              patch.object(task_pool, "consume_launch_permit", return_value=None)):
            self.fixture.prepare(legacy, slots.capacity())
        self.fixture.prepare(self.fixture.pending("modern"), slots.capacity())
        with task_pool._index(self.f.root, self.f.pm, create=False) as (index, data):
            claim = data["records"][str(self.f.root / "modern.json")]["claims"]["api"]
            path = task_pool._writer_preparation_path(index, task_pool._writer_preparation_sha(claim))
            path.with_suffix(".pending").unlink()
        current = self.inspect(*self.scope("modern"))
        self.assertEqual("blocked", current["status"])
        self.assertEqual("launch_permit_unverified", current["retained"][0]["reason"])
        flags = self.scope("legacy")
        preview = self.command(*flags)
        self.assertEqual("preview", preview["status"], preview)
        self.assertTrue(preview["records"][0]["tasks"][0]["legacy_preparation"])
        self.assertFalse(preview["automatic"])
        self.base.message(preview["user_message"])
        cleaned = self.command(*flags, "--confirm-sha256", preview["confirm_sha256"])
        self.assertEqual("cleaned", cleaned["status"])
        self.assertFalse(resource_ledger.inspect(self.f.root, "legacy")["leases"])
        self.assertTrue(resource_ledger.inspect(self.f.root, "modern")["leases"])
