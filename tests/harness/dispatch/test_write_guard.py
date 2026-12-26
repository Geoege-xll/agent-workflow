from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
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

    def test_historical_file_only_and_mixed_resources(self):
        page = "course-plan.html"
        with guard._transaction(self.root) as (root, rows):
            for owner, locks in (("old", ["prototype:course-plan"]), ("mixed", ["file:page", "ddl:course"])):
                rows.append(dict(root=str(root), node=guard.private_storage.node_identity(root),
                                 owner=owner, paths=[page], reads=[page], locks=locks, generation=owner))
        saved = (self.home / "active.json").read_bytes()
        self.assertFalse(guard.conflicts(self.root, ["prototype:course-plan", "file:page", "dev-db", "file:schema", "prototype:table"]))
        self.assertEqual(["mixed"], guard.conflicts(self.root, ["ddl:course"]))
        self.assertEqual([dict(owner="mixed", generation="mixed", locks=["ddl:course"])], guard.view(self.root))
        self.assertEqual(saved, (self.home / "active.json").read_bytes())

    def test_duplicate_generation_and_stop(self):
        token = guard.acquire(self.root, "one", ["ddl:a"])
        with self.assertRaises(TaskGraphError):
            guard.acquire(self.root, "two", ["ddl:b"], token=token)
        with self.assertRaises(TaskGraphError):
            guard.release(self.root, "one", token, stopped=False)
        self.assertTrue(guard.held(self.root, "one", token))
        guard.release(self.root, "one", token, stopped=True)
        with self.assertRaises(TaskGraphError):
            guard.held(self.root, "one", token)

    def test_concurrent_ddl_has_one_owner(self):
        def attempt(owner):
            try:
                guard.acquire(self.root, owner, ["ddl:course"])
                return True
            except TaskGraphError as exc:
                self.assertIn("conflict", str(exc))
                return False
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(1, sum(pool.map(attempt, ["codex", "claude"])))

    def test_moved_nested_project_and_damaged_ledger(self):
        prior = self.base / "prior"
        prior.mkdir()
        guard.acquire(prior, "one", ["ddl:schema"])
        self.assertFalse(guard.conflicts(self.root, ["ddl:schema"]))
        prior.rename(self.root / "nested")
        self.assertEqual(["one"], guard.conflicts(self.root, ["ddl:schema"]))
        (self.home / "active.json").write_text("{}")
        with self.assertRaises(TaskGraphError):
            guard.conflicts(self.root, ["ddl:schema"])
        self.assertFalse(guard.conflicts(self.root, ["prototype:course-plan"]))
