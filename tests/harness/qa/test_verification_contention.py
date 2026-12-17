"""在真实验证命令返回后制造锁争用，检查 CLI 诊断、原件和执行次数。"""

from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
from threading import Timer
import unittest
from unittest.mock import patch

from lib.delivery import qa_handoff_cli
from lib.harness.dispatch import pool_index, pool_records, pool_storage, task_pool
from lib.harness.qa import evidence_store, verification_evidence
from lib.harness.task_graph import records
from lib.runtime.platform_fs import directory_lock
from tests.harness.dispatch import test_writer_qa_handoff as fixtures


class VerificationContentionTest(unittest.TestCase):
    command = "printf x >> executions && printf original"
    artifact_command = command + ' && printf result > "$AWF_VERIFICATION_ARTIFACT_DIR/report.bin"'

    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(tempfile, "tempdir", str(Path(temporary).resolve())))
        self.f = f = fixtures.WriterQAHandoffTest()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.start(checks=[self.command, self.artifact_command])
        self.token, _ = f.read_delivery(f.target, f.agent)
        self.slot = task_pool._project_pool(f.root) / records.digest(f.pm.encode())
        self.initial = f.sha

    def blocked(self, *, artifact=False):
        f = self.f
        args = ["qa-handoff", "run-verification", "--pm-id", f.pm, "--agent-id", f.agent,
                "--request-id", f.request, "--task-id", "api", "--check-command",
                self.artifact_command if artifact else self.command,
                "--changed-path", "src/one"]
        if artifact:
            args.extend(["--artifact", "report.bin"])
        out, err = StringIO(), StringIO()
        with (patch("sys.argv", args), patch("sys.stdin", StringIO(self.token + "\n")),
              redirect_stdout(out), redirect_stderr(err)):
            self.assertEqual(2, qa_handoff_cli.main())
        self.assertFalse(out.getvalue())
        self.assertNotIn(self.token, err.getvalue())
        return json.loads(err.getvalue())

    def assert_timeout(self, *, artifact=False, log_preserved=True):
        with patch.object(pool_index, "DELIVERY_LOCK_SECONDS", 0.1):
            issue = self.blocked(artifact=artifact)
        self.assertEqual("verification_capture_busy", issue["reason"])
        self.assertEqual(("capture", "unknown", "inspect_verification_evidence"),
                         (issue["stage"], issue["retained_state"], issue["next_action"]))
        self.assertEqual("x", (self.f.root / "executions").read_text())
        output, = self.f.scratch.glob("verification-run-*.log")
        self.assertEqual(b"original", output.read_bytes())
        retained = records.record_path(output, root=self.f.root)
        self.assertEqual(log_preserved, output != retained)
        self.assertEqual(b"original", retained.read_bytes())
        self.assertEqual(self.initial, self.f.sha)

    def assert_unsealed(self):
        with self.assertRaisesRegex(ValueError, "no sealed"):
            evidence_store.view(self.f.root, self.f.pm, self.f.request)

    def contend_bucket(self, suffix, *, release_after=1):
        preserve = task_pool.preserve_original

        def hold_original(root, path, sha, **options):
            if path.suffix != suffix:
                return preserve(root, path, sha, **options)
            # 只控制抢锁时机，仍用真实目录和保全实现。延后释放防止旧的无限等待挂住测试。
            bucket = pool_records._original_groups(path, owner=root)[0].bucket()
            with pool_storage.state_directory(bucket, create=True), ExitStack() as owner:
                owner.enter_context(directory_lock(bucket))
                release = Timer(release_after, owner.close)
                release.start()
                try:
                    return preserve(root, path, sha, **options)
                finally:
                    release.cancel()
                    release.join()

        return patch.object(task_pool, "preserve_original", hold_original)

    def test_log_bucket_timeout_keeps_only_scratch_output(self):
        with self.contend_bucket(".log"):
            self.assert_timeout(log_preserved=False)
        self.assert_unsealed()

    def test_artifact_bucket_timeout_keeps_output_without_publication(self):
        with self.contend_bucket(".bin"):
            self.assert_timeout(artifact=True)
        artifact, = self.f.scratch.glob("verification-run-*.artifacts/report.bin")
        self.assertEqual(b"result", artifact.read_bytes())
        self.assert_unsealed()

    def test_receipt_bucket_timeout_never_authorizes_scratch_receipt(self):
        f = self.f
        with self.contend_bucket(".json"):
            self.assert_timeout()
        receipt, = f.scratch.glob("verification-run-*.json")
        self.assertEqual(receipt, records.record_path(receipt, root=f.root))
        ref = {"path": str(receipt), "sha256": records.digest(receipt.read_bytes())}
        with self.assertRaisesRegex(ValueError, "missing its original capture receipt"):
            evidence_store.read_capture(f.root, f.pm, f.request, ref)
        self.assert_unsealed()

    def test_short_bucket_hold_allows_one_sealed_run(self):
        f = self.f
        with self.contend_bucket(".log", release_after=0.1):
            result = f.delivery_cli("api", self.token, "run-verification", "--check-command", self.command)
        self.assertEqual("passed", result["status"])
        attempt, = evidence_store.view(f.root, f.pm, f.request)["attempts"]
        self.assertEqual(result["evidence"]["sha256"], attempt["evidence_sha256"])
        self.assertEqual("x", (f.root / "executions").read_text())

    def test_reauthorization_timeout_does_not_replay_or_publish(self):
        execute = verification_evidence._execute
        with ExitStack() as locks:
            def hold_after_command(*args):
                result = execute(*args)
                locks.enter_context(directory_lock(self.slot))
                return result

            with (patch.object(verification_evidence, "_execute", hold_after_command),
                  patch.object(task_pool, "write_observation_receipt",
                               side_effect=AssertionError("must stop at reauthorization"))):
                self.assert_timeout()
        self.assert_unsealed()

    def test_inventory_timeout_preserves_log_without_receipt(self):
        with directory_lock(self.f.root):
            self.assert_timeout()
        self.assertFalse(list(self.f.scratch.glob("verification-run-*.json")))
        self.assert_unsealed()

    def test_seal_requires_exclusive_lock_and_keeps_unpublished_receipt(self):
        seal = evidence_store.seal

        def seal_with_reader(*args):
            with directory_lock(self.slot, shared=True):
                return seal(*args)

        with patch.object(evidence_store, "seal", seal_with_reader):
            self.assert_timeout()
        receipt, = self.f.scratch.glob("verification-run-*.json")
        self.assertNotEqual(receipt, records.record_path(receipt, root=self.f.root))
        self.assert_unsealed()

    def test_concurrent_reader_releases_before_receipt_deadline(self):
        f = self.f
        write = task_pool.write_observation_receipt

        def write_with_reader(*args, **kwargs):
            # 读锁贯穿两次授权，写回执必须等待它释放，且不能重启子进程。
            release = Timer(0.1, reader.close)
            release.start()
            try:
                return write(*args, **kwargs)
            finally:
                release.join()

        with (ExitStack() as reader, patch.object(task_pool, "write_observation_receipt", write_with_reader)):
            reader.enter_context(directory_lock(self.slot, shared=True))
            result = f.delivery_cli("api", self.token, "run-verification", "--check-command", self.command)
        self.assertEqual("passed", result["status"])
        ref = result["evidence"]
        with directory_lock(self.slot, shared=True):
            checked = f.delivery_cli("api", self.token, "check-verification", "--input", ref["path"],
                                     "--evidence-sha256", ref["sha256"])
            attempt, = evidence_store.view(f.root, f.pm, f.request)["attempts"]
        self.assertEqual("passed", checked["status"])
        self.assertEqual(ref["sha256"], attempt["evidence_sha256"])
        self.assertEqual("x", (f.root / "executions").read_text())

    def test_wrong_binding_fails_before_command_even_with_reader(self):
        self.f.agent = "/root/foreign"
        with directory_lock(self.slot, shared=True):
            issue = self.blocked()
        self.assertEqual("credential_unverified", issue["reason"])
        self.assertFalse((self.f.root / "executions").exists())
        self.assert_unsealed()

    def test_changed_scope_after_command_remains_stale(self):
        f = self.f
        execute = verification_evidence._execute

        def change_after_command(*args):
            result = execute(*args)
            (f.root / "src/one").write_text("changed")
            return result

        with patch.object(verification_evidence, "_execute", change_after_command):
            result = f.delivery_cli("api", self.token, "run-verification", "--check-command", self.command,
                                    "--changed-path", "src/one")
        self.assertEqual(("stale", "verification_scope_changed"), (result["status"], result["reason"]))
        self.assertNotIn("writer_verification", result)
        self.assertEqual("x", (f.root / "executions").read_text())
