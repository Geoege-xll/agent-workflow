"""受管任务签收和验证与原 PM 并发时的锁及恢复边界。"""

from contextlib import ExitStack
import errno
import fcntl
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from lib.harness.dispatch import pool_index, pool_storage, resource_ledger, task_delivery, task_pool
from lib.runtime.platform_fs import directory_lock
from tests.harness.dispatch import test_delivery_recovery, test_plugin_task_pool as packaged


class DeliveryContentionTest(unittest.TestCase):
    def setUp(self):
        self.case = test_delivery_recovery.DeliveryRecoveryTest()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()

    def test_busy_on_first_read_does_not_reject_identity_or_commit(self):
        before = self.case.grant.read_bytes()
        with pool_storage.pm_pool_lock(self.case.grant.parent, shared=True):
            with self.assertRaises(task_delivery.DeliveryError) as blocked:
                self.case.read()
        self.assertTrue(before == self.case.grant.read_bytes())
        self.assertEqual("pm_pool_busy", blocked.exception.reason)

    def test_release_during_wait_commits_once(self):
        # 先让真实 flock 返回忙，再释放原锁。避免用固定睡眠猜测测试进程启动时间。
        flock = fcntl.flock
        waits = []

        def release_on_conflict(fd, flags):
            try:
                return flock(fd, flags)
            except BlockingIOError:
                waits.append(flags)
                owner.close()
                raise

        with ExitStack() as owner, patch.object(task_pool, "_save", wraps=task_pool._save) as save:
            owner.enter_context(pool_storage.pm_pool_lock(self.case.grant.parent, shared=True))
            with patch.object(fcntl, "flock", side_effect=release_on_conflict):
                self.assertEqual("verified", self.case.read()["status"])
            self.assertEqual([fcntl.LOCK_EX | fcntl.LOCK_NB], waits)
            with self.assertRaises(task_delivery.DeliveryError) as replay:
                self.case.read()
            self.assertEqual("already_read", replay.exception.reason)
            self.assertEqual(1, save.call_count)

    def test_io_and_other_locks_are_not_pm_contention(self):
        slot = self.case.grant.parent
        with directory_lock(slot):
            with self.assertRaises(BlockingIOError) as busy:
                with pool_index.locked_index(self.case.f.root, self.case.f.pm, create=False):
                    self.fail("unexpected lock acquisition")
            self.assertIsInstance(busy.exception, pool_index.PMIndexBusy)
        before = self.case.grant.read_bytes()
        for failure in (PermissionError("private"), BlockingIOError(errno.EAGAIN, "private")):
            with patch.object(resource_ledger, "recover_slot", side_effect=failure):
                with self.assertRaises(task_delivery.DeliveryError) as rejected:
                    self.case.read()
                self.assertEqual("instance_unverified", rejected.exception.reason)
        with directory_lock(self.case.f.root):
            with self.assertRaises(BlockingIOError) as other:
                with pool_index.delivery_index(self.case.f.root, self.case.f.pm, shared=True):
                    with directory_lock(self.case.f.root):
                        self.fail("unexpected unrelated lock acquisition")
            self.assertNotIsInstance(other.exception, pool_index.PMIndexBusy)
        self.assertTrue(before == self.case.grant.read_bytes())


class PackagedContentionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = tempfile.TemporaryDirectory()
        cls.addClassCleanup(work.cleanup)
        cls.root = Path(work.name).resolve()
        cls.plugins = {}
        for host in ("codex", "claude"):
            archive = packaged.builder.build(packaged.PACK, cls.root / "archives", host)
            package = cls.root / host
            package.mkdir()
            packaged.builder.unpack_archive(archive, package)
            cls.plugins[host] = package

    def setUp(self):
        self.f = packaged.PackagedTaskPoolTest()
        self.f.root, self.f.plugins = self.root, self.plugins
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()

    def test_codex_worker_and_qa(self):
        self.check_host("codex")

    def test_claude_private_input_and_qa(self):
        self.check_host("claude")

    def check_host(self, host):
        f = self.f
        request = "delivery-contention"
        f.register(host, request, request, light=True, runnable=True)
        bound = f.creation(host, f.claim(host, f.locate(host, request)), "xy-backend")
        grant, = f.state.rglob("task-delivery-*.json")
        credential = bound.get("delivery_credential")
        thread = bound["native_creation_evidence"].get("startup", {}).get("thread_id")
        ids = ["--pm-id", f.pm_ids[host], "--agent-id", bound["agent_ref"]["agent_id"],
               "--request-id", request, "--task-id", bound["target"]["task_id"]]
        initial = grant.read_bytes()
        with pool_storage.pm_pool_lock(grant.parent, shared=True):
            # 复用双端夹具的实际命令与私有输入。writer_call 会把非零退出时的原 stderr
            # 交给断言；仅检查固定的公开诊断，不把命令、私有原件或凭据写入日志。
            with self.assertRaisesRegex(AssertionError, r'0 != 2 .*"reason":\s*"pm_pool_busy"'):
                f.writer_call(bound, credential, "task-read")
        self.assertTrue(initial == grant.read_bytes())
        accepted = f.writer_call(bound, credential, "task-read")
        self.assertEqual("verified", accepted["status"])
        saved = grant.stat()
        with pool_storage.pm_pool_lock(grant.parent, shared=True):
            self.assertIn("sha256", f.writer_call(bound, credential, "read-standards"))
            if host == "claude":
                self.assertTrue(f.writer_call(bound, credential, "task-read", "--recover-read")["recovered"])
                denied = f.invoke(host, packaged.POOL, "task-read", "--recover-read", "--root", f.project,
                                  *ids, credential="x" * 43, code=2)
                self.assertEqual("credential_unverified", denied["reason"])
            else:
                recovered = f.writer_call(bound, None, "task-refresh", "--recover-read")
                self.assertEqual("read", recovered["delivery_status"])
                restored = f.writer_call(bound, recovered["delivery_command"], "task-read")
                self.assertEqual({**accepted, "recovered": True}, restored)
                with self.assertRaisesRegex(AssertionError, r'0 != 2 .*"reason":\s*"already_read"'):
                    f.writer_call(bound, None, "task-read")
        command, = accepted["task_pack"]["task"]["verification_commands"]
        with pool_storage.pm_pool_lock(grant.parent):
            error = f.invoke(host, "lib/delivery/qa_handoff_cli.py", "run-verification", *ids,
                             "--check-command", command, credential=credential, thread=thread, code=2)
        self.assertEqual(("blocked", "pm_pool_busy", "pool_lock", "unchanged"),
                         tuple(error[key] for key in ("status", "reason", "stage", "retained_state")))
        self.assertTrue(error["next_action"] and error["recovery"])
        for private in (str(f.project), f.pm_ids[host], ids[3], credential or thread, command):
            self.assertNotIn(private, json.dumps(error))
        self.assertEqual((saved.st_ino, saved.st_mtime_ns), (grant.stat().st_ino, grant.stat().st_mtime_ns))
