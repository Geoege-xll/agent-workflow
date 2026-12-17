"""宿主隔离、原件和真实分批回执。仅使用合成项目与临时包。"""

from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest

from native_config.task_view import task_view
from plugins.task_view import _label, _project
from tests.harness.dispatch import test_batch_review, test_plugin_task_pool as pool


class ProjectViewTest(unittest.TestCase):
    def test_explicit_scope_and_redaction(self):
        for host in ("codex", "claude", "antigravity"):
            self.assertEqual("unavailable", task_view(host, None, None)["status"])
        for text in ["token-private", "sk-example", "x" * 120, "/home/private", "<script>"]:
            self.assertNotIn(text, _label(text))

    def test_packaged_query_only_reads_this_project_and_host(self):
        work = self.enterContext(tempfile.TemporaryDirectory())
        f = pool.PackagedTaskPoolTest()
        f.root = Path(work).resolve()
        f.plugins = {}
        for host in ("codex", "claude"):
            archive = pool.builder.build(pool.PACK, f.root / "archives", host)
            package = f.root / host
            package.mkdir()
            pool.builder.unpack_archive(archive, package)
            f.plugins[host] = package
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.register("codex", "one", "sensitive-brief")
        f.register("claude", "two", "sensitive-title")

        def snapshot():
            return {p: (p.stat().st_mtime_ns, sha256(p.read_bytes()).digest())
                    for p in f.workspace.rglob("*") if p.is_file()}

        before = snapshot()
        for host, request in (("codex", "one"), ("claude", "two")):
            view = task_view(host, f.project, f.plugins[host])
            self.assertEqual("ok", view["status"], view)
            task, = view["tasks"]
            self.assertEqual(request, task["request_id"])
            self.assertEqual(sha256(f.pm_ids[host].encode()).hexdigest()[:12], task["pm"])
            for value in ["sensitive", f.pm_ids[host], str(f.workspace)]:
                self.assertNotIn(value, json.dumps(view))
            self.assertEqual("empty", task_view(host, f.project / "src", f.plugins[host])["status"])
        self.assertEqual(before, snapshot())
        self.assertEqual("unavailable", task_view("codex", f.project, f.plugins["claude"])["status"])
        db, = f.data_root("codex").rglob("active.sqlite3")
        journal = db.with_name(db.name + "-wal")
        journal.touch(mode=0o600)
        self.assertEqual("unavailable", task_view("codex", f.project, f.plugins["codex"])["status"])
        self.assertFalse(db.with_name(db.name + "-shm").exists())
        journal.unlink()
        (f.project / "one.json").write_bytes(b"{")
        blocked = task_view("codex", f.project, f.plugins["codex"])
        self.assertEqual("blocked", blocked["status"])
        self.assertTrue(blocked["blockers"])

    def test_batch_and_final_are_separate_with_failed_review(self):
        review = test_batch_review.BatchReviewTest()
        self.addCleanup(review.doCleanups)
        review.setUp()
        review.start(second=False)
        f = review.f
        view = _project("codex", f.root)
        self.assertEqual("ok", view["status"], view)
        self.assertEqual({"batch", "final"}, {r["kind"] for r in view["qa"]})
        self.assertTrue(any(row["execution"] == "已绑定" for row in view["tasks"]))
        self.assertEqual("FAILED", review.settle(review.review("failure", fail=True))["state"])
        result = _project("codex", f.root)
        batch, = [q for q in result["qa"] if q["kind"] == "batch"]
        self.assertEqual((["api"], 1, 1, "FAILED"),
                         (batch["scope"], batch["rework"], batch["evidence"], batch["state"]))

    def test_batch_pass_must_remain_current_and_never_closes_request(self):
        review = test_batch_review.BatchReviewTest()
        self.addCleanup(review.doCleanups)
        review.setUp()
        review.start(second=False)
        f = review.f
        self.assertEqual("settled", review.settle(review.review("accepted"))["status"])
        result = _project("codex", f.root)
        batch, = [q for q in result["qa"] if q["kind"] == "batch"]
        final, = [q for q in result["qa"] if q["kind"] == "final"]
        self.assertEqual(("批次已通过", 1), (batch["state"], batch["evidence"]))
        self.assertEqual(0, final["evidence"])
        self.assertNotEqual("验收已通过", final["state"])
        (f.root / "src/one").write_text("changed after batch acceptance")
        changed = _project("codex", f.root)
        self.assertEqual("批次待复核", next(q["state"] for q in changed["qa"] if q["kind"] == "batch"))

    def test_final_pass_uses_the_original_receipt(self):
        review = test_batch_review.BatchReviewTest()
        self.addCleanup(review.doCleanups)
        review.setUp()
        review.start(second=False, batch=False)
        self.assertEqual("QA_PASSED", review.settle(review.review("combined"))["state"])
        final, = _project("codex", review.f.root)["qa"]
        self.assertEqual(("final", ["api"], "验收已通过", 1),
                         (final["kind"], final["scope"], final["state"], final["evidence"]))
