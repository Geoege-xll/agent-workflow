"""用独立的真实原件桶核对限时取锁、旧调用和持久原件保护。"""

from contextlib import contextmanager, ExitStack
import os
from pathlib import Path
import tempfile
from threading import Timer
from time import monotonic
import unittest
from unittest.mock import patch

from lib.harness.dispatch import pool_records, pool_storage
from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError
from lib.runtime.platform_fs import DirectoryLockBusy, directory_lock


class OriginalDeadlineTest(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory(dir=os.environ.get("AWF_TEST_SCRATCH")))
        work = Path(temporary).resolve()
        self.root = work / "project"
        self.root.mkdir()
        state = work / "state"
        state.mkdir(mode=0o700)
        self.enterContext(patch.dict(os.environ, {pool_storage.STATE_HOME_ENV: str(state)}))
        self.enterContext(patch.object(tempfile, "tempdir", str(work)))
        scratch = records.scratch_workspace(self.root, "original-deadline")
        self.source = Path(scratch["scratch_dir"]) / "receipt.json"
        self.body = b'{"original":true}'
        self.source.write_bytes(self.body)
        self.sha = records.digest(self.body)
        self.bucket = pool_records._original_groups(self.source, owner=self.root)[0].bucket()

    @contextmanager
    def hold_bucket(self, seconds):
        # 即使退化为永久阻塞，定时释放也能使超时断言失败并结束用例。
        with pool_storage.state_directory(self.bucket, create=True), ExitStack() as owner:
            owner.enter_context(directory_lock(self.bucket))
            release = Timer(seconds, owner.close)
            release.start()
            try:
                yield
            finally:
                release.cancel()
                release.join()

    def test_short_hold_allows_preservation_and_rejects_conflicting_digest(self):
        with self.hold_bucket(0.1):
            pool_records.preserve_original(self.root, self.source, self.sha, lock_deadline=monotonic() + 2)
        stored = records.record_path(self.source, root=self.root)
        self.assertNotEqual(self.source, stored)
        self.assertEqual(self.body, stored.read_bytes())
        with self.assertRaisesRegex(TaskGraphError, "durable original changed"):
            pool_records.preserve_original(self.root, self.source, records.digest(b"other"),
                                           lock_deadline=monotonic() + 2)
        self.assertEqual(self.body, stored.read_bytes())

    def test_timeout_leaves_no_slot_and_legacy_caller_can_retry(self):
        with self.hold_bucket(1):
            deadline = monotonic() + 0.05
            with self.assertRaises(DirectoryLockBusy):
                pool_records.preserve_original(self.root, self.source, self.sha, lock_deadline=deadline)
            self.assertGreaterEqual(monotonic(), deadline)
            self.assertEqual([], list(self.bucket.iterdir()))
            self.assertEqual(self.source, records.record_path(self.source, root=self.root))
            self.assertEqual(self.body, self.source.read_bytes())

        # 旧结算调用没有时限，等待桶锁释放后仍应完整保全同一份回执。
        receipt = {"path": str(self.source), "sha256": self.sha}
        graph = self.source.with_name("graph.json")
        graph.write_bytes(b"{}")
        with self.hold_bucket(0.1):
            pool_records.preserve_receipts(self.root, graph, {"task": {"request_receipt": receipt}})
        stored = records.record_path(self.source, root=self.root)
        self.assertNotEqual(self.source, stored)
        self.assertEqual(self.body, stored.read_bytes())
