from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from lib.harness.dispatch import write_guard as guard
from lib.harness.task_graph.model import TaskGraphError


class WriteGuardTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = self.base / "workspace"
        self.root.mkdir()
        self.file = self.root / "user"
        self.file.write_text("keep")
        self.home = self.base / "guards"
        self.enterContext(patch.object(guard, "storage_root", return_value=self.home))
        self.enterContext(patch.dict(os.environ, PLUGIN_DATA="", CLAUDE_PLUGIN_DATA=""))

    def claim(self, name, files, locks=()):
        return guard.acquire(self.root, name, files, locks)

    def test_empty_parent_with_unknown_case_rules_stays_exclusive(self):
        (self.root / "src").mkdir()
        with patch.object(guard.admission_cli, "_directory_case_sensitive", return_value=None):
            self.claim("first", ["src/A"])
            self.assertTrue(guard.conflicts(self.root, ["src/B"]))
            with self.assertRaisesRegex(TaskGraphError, "conflict"):
                self.claim("second", ["src/B"])

    def test_cross_host_race_and_fencing(self):
        self.assertEqual([], guard.view(self.root))
        self.assertFalse(self.home.exists())

        def compete(owner):
            try:
                return owner, self.claim(owner, ["user", owner])
            except TaskGraphError as error:
                self.assertIn("conflict", str(error))
        with ThreadPoolExecutor(2) as workers:
            winners = list(filter(None, workers.map(compete, ("claude", "codex"))))
        self.assertEqual(1, len(winners))
        owner, token = winners[0]
        self.assertEqual(1, len(guard.view(self.root)))
        self.assertNotIn(token, str(guard.view(self.root)))
        guard.check(self.root, owner, token)
        with self.assertRaises(TaskGraphError):
            guard.release(self.root, owner, token, stopped=False)
        with self.assertRaises(TaskGraphError):
            guard.release(self.root, "unknown", token, stopped=True)
        guard.release(self.root, owner, token, stopped=True)
        self.claim(owner, ["user"])
        with self.assertRaises(TaskGraphError):
            guard.release(self.root, owner, token, stopped=True)

    def test_external_and_staged_changes(self):
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        token = self.claim("one", ["user"])
        subprocess.run(["git", "-C", str(self.root), "add", "user"], check=True)
        with self.assertRaisesRegex(TaskGraphError, "baseline"):
            guard.check(self.root, "one", token)
        guard.release(self.root, "one", token, stopped=True)
        token = self.claim("two", ["user"])
        self.file.write_text("external")
        with self.assertRaisesRegex(TaskGraphError, "baseline"):
            guard.check(self.root, "two", token)
        self.assertEqual("external", self.file.read_text())

    def test_semantic_and_path_boundaries(self):
        (self.root / "src").mkdir()
        (self.root / "alias").symlink_to(self.root / "src")
        self.claim("codex", ["src"], ["api"])
        for name in ("src/page", "alias/x", "../user", ".", ".git/index"):
            with self.assertRaises(TaskGraphError):
                self.claim("claude", [name])
        with self.assertRaises(TaskGraphError):
            self.claim("claude", ["user"], ["api"])
        self.claim("claude", ["user"])
        self.assertEqual(2, len(guard.view(self.root)))

    def test_preallocated_generation(self):
        token = "d" * 64
        self.assertEqual(token, guard.acquire(self.root, "codex", ["user"], token=token))
        self.file.write_text("changed")
        self.assertTrue(guard.held(self.root, "codex", token))
        with self.assertRaises(TaskGraphError):
            guard.acquire(self.root, "other", ["another"], token=token)
        guard.release(self.root, "codex", token, stopped=True)
        with self.assertRaises(TaskGraphError):
            guard.held(self.root, "codex", token)

    def test_damaged_guard(self):
        self.claim("codex", ["user"])
        (self.home / "active.json").write_text("{}")
        with self.assertRaises(TaskGraphError):
            self.claim("claude", ["user"])

    def test_legacy_occupancy(self):
        legacy = self.base / "claude"
        os.environ["CLAUDE_PLUGIN_DATA"] = str(legacy)
        key = hashlib.sha256(str(self.root).encode()).hexdigest()
        db = legacy / "task-pools/projects" / key / ".admission/active.sqlite3"
        db.parent.mkdir(parents=True)
        db.touch(mode=0o600)
        with sqlite3.connect(db) as conn:
            conn.executescript("CREATE TABLE pending(p); CREATE TABLE leases(p); CREATE TABLE executions(p); INSERT INTO leases VALUES(1)")
        conn.close()
        with self.assertRaisesRegex(TaskGraphError, "legacy workspace"):
            self.claim("codex", ["user"])
