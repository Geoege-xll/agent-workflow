"""真实签收、命令执行、持久化、交接与临时目录清理。宿主终态沿用隔离夹具。"""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.delivery import qa_handoff_cli
from lib.harness.dispatch import pool_cli, task_pool
from lib.harness.settlement import closeout
from lib.harness.task_graph import records
from tests.harness.dispatch import test_writer_outcomes as fixtures


class EvidenceStoreTest(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(tempfile, "tempdir", str(Path(temporary).resolve())))
        self.writer = fixtures.WriterOutcomeTest()
        self.addCleanup(self.writer.doCleanups)
        self.writer.setUp()
        self.f = self.writer.f

    def start(self, *commands, **options):
        f = self.f
        f.start(checks=list(commands), **options)
        self.token, self.delivery = f.read_delivery(f.target, f.agent)

    def execute(self, command, *args):
        return self.f.delivery_cli("api", self.token, "run-verification", "--check-command", command, *args)

    def view(self, sha=None, *, task="api", request=None, pm=None, root=None, expected=0):
        f = self.f
        options = ["evidence-view", "--root", str(root or f.root), "--pm-id", pm or f.pm,
                   "--request-id", request or f.request, "--task-id", task]
        if sha:
            options += ["--evidence-sha256", sha]
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = pool_cli.main(options)
        self.assertEqual(expected, code, err.getvalue())
        self.assertNotIn(self.token, out.getvalue() + err.getvalue())
        if expected:
            self.assertFalse(out.getvalue())
            return
        value = json.loads(out.getvalue())
        self.assertEqual("observed", value["status"])
        return value["attempts"]

    def test_41_attempts_survive_cleanup_without_project_writes_or_reruns(self):
        good, bad = "cat src/one", "printf 'failed check' >&2; exit 7"
        self.start(good, bad)
        f = self.f

        def tree(root):
            return {p.relative_to(root): (p.stat().st_size, p.stat().st_mtime_ns)
                    for p in root.rglob("*") if ".git" not in p.relative_to(root).parts}

        project = tree(f.root)
        runs = [self.execute(bad if i == 5 else good) for i in range(41)]
        refs = {run["evidence"]["sha256"] for run in runs}
        self.assertEqual(41, len(refs))
        preview = records.cleanup_scratch(f.root, f.request, dry_run=True)
        records.cleanup_scratch(f.root, f.request, expected=preview["snapshot_sha256"])
        self.assertFalse(f.scratch.exists())
        private = tree(task_pool.state_home())
        attempts = self.view()
        self.assertEqual(refs, {row["evidence_sha256"] for row in attempts})
        self.assertEqual(40, sum(row["status"] == "passed" for row in attempts))
        self.assertEqual(["failed"], [row["status"] for row in attempts if row["exit_code"] == 7])
        failed = runs[5]
        ref = failed["evidence"]
        detail, = self.view(ref["sha256"])
        self.assertEqual(b"failed check", Path(detail["retained"][failed["output"]["path"]]).read_bytes())
        self.assertEqual(ref, detail["evidence"])
        replay = f.delivery_cli("api", self.token, "check-verification", "--input", ref["path"],
                                "--evidence-sha256", ref["sha256"])
        self.assertEqual(("failed", 7), (replay["status"], replay["exit_code"]))
        self.assertEqual(private, tree(task_pool.state_home()))
        self.assertFalse(f.scratch.exists())
        self.assertEqual(project, tree(f.root))
        self.assertNotIn(ref["sha256"], json.dumps(self.delivery["task_pack"]))

    def test_selected_artifact_follows_writer_handoff_and_cleanup(self):
        command = r'''cat src/one && printf '\000\377' > "$AWF_VERIFICATION_ARTIFACT_DIR/report.bin"'''
        self.start(command, light=True, assessment="not_required")
        f = self.f
        run = self.execute(command, "--artifact", "report.bin", "--outcome", "no_change",
                           "--reason", "already present")
        sha = run["evidence"]["sha256"]
        self.assertEqual("BUILD_VERIFIED", self.writer.submit("api", run["writer_verification"])["writer"]["state"])
        source = [(records.record_path(f.original), f.load())]
        keeps = closeout.keep_scratch(f.scratch, source, ())
        preview = records.cleanup_scratch(f.root, f.request, keep=keeps, dry_run=True)
        records.cleanup_scratch(f.root, f.request, keep=keeps, expected=preview["snapshot_sha256"])
        item, = run["artifacts"]
        self.assertFalse(Path(item["path"]).exists())
        row, = self.view(sha)
        self.assertEqual([item], row["artifacts"])
        stored = Path(row["retained"][item["path"]])
        self.assertEqual(b"\x00\xff", stored.read_bytes())
        self.assertEqual(keeps, closeout.keep_scratch(f.scratch, source, ()))
        stored.write_bytes(b"changed")
        self.view(sha, expected=2)
        with self.assertRaisesRegex(ValueError, "fingerprint"):
            closeout.keep_scratch(f.scratch, source, ())

    def test_attempt_isolation_and_wrong_scope(self):
        command = 'cat src/one && printf x > "$AWF_VERIFICATION_ARTIFACT_DIR/report"'
        self.start(command, second=True)
        first, second = [self.execute(command, "--artifact", "report") for _ in range(2)]
        sha = first["evidence"]["sha256"]
        other = self.f.root.parent / "other"
        other.mkdir()
        for scope in ({"root": other}, {"request": "another-request"}, {"task": "second"},
                      {"pm": "codex:" + str(uuid4())}):
            self.view(sha, expected=2, **scope)
        record = records.record_path(Path(first["evidence"]["path"]))
        record.write_bytes(records.read_record(Path(second["evidence"]["path"])))
        self.view(sha, expected=2)
        self.assertEqual(1, len(self.view(second["evidence"]["sha256"])))
        record.unlink()
        self.view(sha, expected=2)

    def test_independent_qa_can_reopen_its_own_frozen_check_without_project_writes(self):
        command = "grep 'delivered fixture' src/one"
        review = 'cat src/one && wc -c < src/one > "$AWF_VERIFICATION_ARTIFACT_DIR/count"'
        self.start(command, reviewer_checks=[review])
        f = self.f
        run = self.execute(command, "--outcome", "no_change", "--reason", "already present")
        self.assertEqual("ready", self.writer.submit("api", run["writer_verification"])["qa"]["status"])
        token, _ = self.writer.bind("qa")
        before = f.sha
        result = f.delivery_cli("qa", token, "run-verification", "--check-command", review, "--artifact", "count")
        self.assertNotIn("writer_verification", result)
        preview = records.cleanup_scratch(f.root, f.request, dry_run=True)
        records.cleanup_scratch(f.root, f.request, expected=preview["snapshot_sha256"])
        ref = result["evidence"]
        row, = self.view(ref["sha256"], task="qa")
        self.assertEqual("passed", row["status"])
        count = Path(row["retained"][row["artifacts"][0]["path"]])
        self.assertEqual((f.root / "src/one").stat().st_size, int(count.read_text()))
        self.assertEqual((f.root / "src/one").read_bytes(), Path(row["retained"][row["output"]["path"]]).read_bytes())
        self.assertEqual(before, f.sha)
        self.view(ref["sha256"], expected=2)

    def test_unsafe_missing_and_foreign_artifacts_never_deliver(self):
        command = 'printf log && ln -s "$PWD/src/one" "$AWF_VERIFICATION_ARTIFACT_DIR/linked"'
        self.start(command)
        f = self.f
        args = ["qa-handoff", "run-verification", "--pm-id", f.pm, "--agent-id", f.agent,
                "--request-id", f.request, "--task-id", "api", "--check-command", command]
        for names in (["../outside"], ["/absolute"], ["path/file"], ["linked", "LINKED"]):
            argv = args + [arg for name in names for arg in ("--artifact", name)]
            with (patch("sys.argv", argv), patch("sys.stdin", StringIO(self.token + "\n")),
                  redirect_stderr(StringIO())):
                self.assertEqual(2, qa_handoff_cli.main())
        for name in ("linked", "missing"):
            result = self.execute(command, "--changed-path", "src/one", "--artifact", name)
            self.assertNotIn("writer_verification", result)
            self.assertEqual(("artifact_unavailable", 0), (result["status"], result["exit_code"]))
        self.assertEqual(2, len(self.view()))
        self.assertEqual("RUNNING", f.writer()["state"])
