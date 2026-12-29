import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from lib.delivery.worktree_cli import git
from lib.harness.dispatch import session_workspace as ws
from lib.harness.task_graph.model import TaskGraphError


class WorkspaceTest(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root, self.work = folder / "root", folder / "work"
        self.root.mkdir()
        (self.root / "src").mkdir()
        (self.root / "src/user").write_text("uncommitted")
        (self.root / "docs").write_text("protected")
        (self.root / "other").write_text("unrelated")
        self.task = dict(id="A", paths=["src", "new/file"], inputs=["docs"])
        self.base = json.loads(json.dumps(ws.create(self.root, self.work, self.task)))

    def land(self):
        return ws.land(self.root, self.work, self.task, self.base)

    def test_shared_root_is_never_a_copy_landing_or_host_edit_target(self):
        snapshot = ws.shared(self.root, self.task)
        self.assertEqual(snapshot["root"], snapshot["workspace"])
        with self.assertRaises(TaskGraphError):
            ws.verify(self.root, self.task, snapshot)
        with patch.object(ws, "_install", side_effect=AssertionError("must not install")):
            with self.assertRaises(TaskGraphError):
                ws.land(self.root, self.root, self.task, snapshot)
            with self.assertRaises(TaskGraphError):
                ws.rebase(self.root, self.root, self.task, snapshot)
            with self.assertRaises(TaskGraphError):
                ws.land(self.root, self.root, self.task, self.base)
        self.assertEqual("uncommitted", (self.root / "src/user").read_text())
        self.assertFalse(ws._journal(self.work, self.base).exists())
        (self.root / "other").write_text("parallel task")
        self.assertEqual([], ws.verify(self.root, self.task, snapshot, readonly=True))
        (self.root / "docs").write_text("input changed")
        with self.assertRaisesRegex(TaskGraphError, "baseline"):
            ws.verify(self.root, self.task, snapshot, readonly=True)

    def test_covered_inputs_are_read_once_per_source_snapshot(self):
        scope = {"paths": ["src"], "inputs": ["src/user"]}
        with patch.object(ws, "_content", wraps=ws._content) as read:
            files, _ = ws._scan(self.root, scope)
        self.assertEqual({"src", "src/user"}, set(files))
        self.assertEqual(2, read.call_count)

    def test_landing_checks_private_copy_before_and_after_each_batch(self):
        (self.work / "src/user").write_text("updated")
        with patch.object(ws, "_scan", wraps=ws._scan) as scan:
            self.assertEqual(["src/user"], self.land())
        self.assertEqual(2, sum(call.args[0] == self.work for call in scan.call_args_list))

    def test_landing_rejects_same_content_copy_swap_during_install(self):
        path = self.work / "src/user"
        path.write_text("updated")
        install = ws._install
        def replace(*args):
            install(*args)
            tmp = self.work / "temp"
            tmp.write_bytes(path.read_bytes())
            tmp.replace(path)
        with patch.object(ws, "_install", replace), self.assertRaisesRegex(TaskGraphError, "landing verification"):
            self.land()
        journal = json.loads(ws._journal(self.work, self.base).read_text())
        self.assertNotIn("completed", journal)

    def test_verify_and_landing_protect_absent_input_aliases(self):
        self.task["inputs"] += ["src/Caf\u00e9", "src/locked/child"]
        self.work = self.work.with_name("protected-copy")
        self.base = ws.create(self.root, self.work, self.task)
        for name in ("src/CAFE\u0301", "src/locked"):
            with self.subTest(name=name):
                target = self.work / name
                target.write_text("created via a tool")
                with self.assertRaisesRegex(TaskGraphError, "unauthorized isolated change"):
                    ws.verify(self.work, self.task, self.base)
                with self.assertRaisesRegex(TaskGraphError, "unauthorized isolated change"):
                    self.land()
                self.assertFalse((self.root / name).exists())
                target.unlink()
        (self.work / "src/locked").mkdir()
        (self.work / "src/locked/other").write_text("approved")
        self.assertEqual(["src/locked/other"], self.land())

    def test_nested_checkout_does_not_copy_or_accept_git_metadata(self):
        git(self.root / "src", "init", "-q")
        self.work = self.work.with_name("nested")
        self.base = ws.create(self.root, self.work, self.task)
        marker = self.work / "src/.git"
        self.assertFalse(marker.exists())
        (self.work / "src/user").write_text("updated")
        marker.write_text("injected")
        with self.assertRaises(TaskGraphError):
            self.land()
        self.assertEqual("uncommitted", (self.root / "src/user").read_text())
        marker.unlink()
        self.assertEqual(["src/user"], self.land())
        self.assertTrue((self.root / "src/.git").is_dir())

    def test_protected_exception_cannot_create_directory_instead_of_file(self):
        from tests.harness.dispatch.test_session_protected import protected_task
        self.root = self.root.with_name("protected")
        self.work = self.work.with_name("isolated")
        self.task = protected_task(self.root)
        self.base = ws.create(self.root, self.work, self.task)
        self.assertTrue((self.work / "docs/STANDARDS.md").is_file())
        (self.work / "src/api.py").mkdir(parents=True)
        (self.work / "src/api.py/extra").write_text("out of scope")
        with self.assertRaises(TaskGraphError):
            self.land()
        self.assertFalse((self.root / "src").exists())

    def test_scoped_updates(self):
        self.assertFalse((self.work / "other").exists())
        ws.unchanged(self.root, self.task, self.base)
        (self.work / "src/user").rename(self.work / "src/change")
        (self.work / "new").mkdir()
        (self.work / "new/file").write_text("added")
        with self.assertRaises(TaskGraphError):
            ws.verify(self.work, self.task, self.base, readonly=True)
        self.assertEqual(["new/file", "src/change", "src/user"], self.land())
        self.assertEqual("uncommitted", (self.root / "src/change").read_text())
        self.assertEqual("unrelated", (self.root / "other").read_text())

    def test_partial_landing_retry(self):
        (self.work / "src/user").write_text("new")
        (self.work / "src/extra").write_text("added")
        original = ws._install
        def fail(*args):
            original(*args)
            raise OSError("interrupted")
        with patch.object(ws, "_install", fail), self.assertRaisesRegex(TaskGraphError, "interrupted"):
            self.land()
        self.assertEqual(["src/extra", "src/user"], self.land())
        self.assertEqual(["src/extra", "src/user"], self.land())
        self.assertEqual("new", (self.root / "src/user").read_text())

    def test_external_change_blocks_entire_batch(self):
        (self.work / "src/a").write_text("addition")
        (self.root / "src/user").write_text("modified externally")
        with self.assertRaises(TaskGraphError):
            self.land()
        self.assertFalse((self.root / "src/a").exists())

    def test_link_escape(self):
        (self.work / "src/leak").symlink_to(self.root / "other")
        with self.assertRaises(TaskGraphError):
            self.land()

    def test_read_only_inputs_and_unknown_files(self):
        (self.work / "extra").write_text("unapproved")
        with self.assertRaises(TaskGraphError):
            self.land()
        (self.work / "extra").unlink()
        (self.work / "docs").write_text("new")
        with self.assertRaises(TaskGraphError):
            self.land()

    def test_feedback_rebase_allows_only_the_exact_prepared_tag(self):
        from lib.documents.prototype_file_entry import prepared_page
        name = "src/settings.html"
        task = dict(id="ui", paths=[name], inputs=["docs"], rectifications={"review": {}})
        copy = self.work.parent / "ui"
        baseline = ws.create(self.root, copy, task)
        original = b"<!doctype html><html><head></head><body>Settings</body></html>"
        (copy / name).write_bytes(original)
        ws.land(self.root, copy, task, baseline)
        preparation = dict(before=ws.page_nodes(self.root, [name]))
        for changed in (original + b" ", prepared_page(original) + b" "):
            (self.root / name).write_bytes(changed)
            preparation["after"] = ws.page_nodes(self.root, [name])
            with self.assertRaises(TaskGraphError):
                ws.rebase(self.root, copy, task, baseline, preparation=preparation)
            self.assertEqual(original, (copy / name).read_bytes())
        (self.root / name).write_bytes(prepared_page(original))
        preparation["after"] = ws.page_nodes(self.root, [name])
        with self.assertRaises(TaskGraphError):
            ws.rebase(self.root, copy, task, baseline)
        updated = ws.rebase(self.root, copy, task, baseline, preparation=preparation)
        self.assertEqual(prepared_page(original), (copy / name).read_bytes())
        ws.unchanged(self.root, task, updated, workspace=copy)
        (copy / name).write_bytes(prepared_page(original).replace(b"Settings", b"Revised"))
        self.assertEqual([name], ws.land(self.root, copy, task, updated))

    def test_rebase_keeps_two_separate_landing_batches(self):
        with self.assertRaisesRegex(TaskGraphError, "completed landing"):
            ws.rebase(self.root, self.work, self.task, self.base)
        (self.work / "src/user").write_text("first")
        self.land()
        one = self.base
        self.base = ws.rebase(self.root, self.work, self.task, one)
        self.assertNotEqual(one["batch"], self.base["batch"])
        self.assertEqual([], ws.verify(self.work, self.task, self.base, readonly=True))
        (self.work / "src/user").write_text("second")
        self.assertEqual(["src/user"], self.land())
        with self.assertRaises(TaskGraphError):
            ws.land(self.root, self.work, self.task, one)
        self.assertEqual("second", (self.root / "src/user").read_text())

    def test_rebase_rejects_changed_task_or_drift(self):
        self.land()
        for task in (dict(self.task, id="B"), dict(self.task, paths=["other"])):
            with self.assertRaises(TaskGraphError):
                ws.rebase(self.root, self.work, task, self.base)
        for path in (self.root, self.work):
            (path / "src/user").write_text("changed")
            with self.assertRaisesRegex(TaskGraphError, "drift"):
                ws.rebase(self.root, self.work, self.task, self.base)

    def test_delivery_checks_scope_aliases_and_unrelated_siblings(self):
        task = dict(self.task, inputs=["src/Locked.txt", "docs"])
        for index, name in enumerate(("src/user", "src/new.txt", "new/file", "src/LOCKED.TXT",
                                      "src/locked.txt/child", "src-extra/file", "new/file-extra")):
            with self.subTest(name=name):
                work = self.work.with_name("scope-" + str(index))
                baseline = ws.create(self.root, work, task)
                target = work / name
                target.parent.mkdir(exist_ok=True, parents=True)
                target.write_text("update")
                if name in {"src/user", "src/new.txt", "new/file"}:
                    self.assertIn(name, ws.verify(work, task, baseline))
                else:
                    with self.assertRaises(TaskGraphError):
                        ws.land(self.root, work, task, baseline)
                    self.assertFalse((self.root / name).exists())

    def test_copy_identity_and_independence_at_delivery(self):
        other = self.work.with_name("other-copy")
        other_base = ws.create(self.root, other, self.task)
        (other / "src/user").write_text("independent")
        self.assertEqual(["src/user"], ws.verify(other, self.task, other_base))
        with self.assertRaises(TaskGraphError):
            ws.verify(other, self.task, self.base)
        self.assertEqual("uncommitted", (self.work / "src/user").read_text())
        self.work.rename(self.work.with_name("old-copy"))
        self.work.mkdir()
        with self.assertRaises(TaskGraphError):
            self.land()
        self.assertEqual("uncommitted", (self.root / "src/user").read_text())

    def test_links_and_directory_substitution_never_land(self):
        target = self.work / "src/user"
        target.unlink()
        target.symlink_to(self.root / "other")
        with self.assertRaises(TaskGraphError):
            self.land()
        target.unlink()
        target.mkdir()
        with self.assertRaises(TaskGraphError):
            self.land()
        self.assertEqual("uncommitted", (self.root / "src/user").read_text())
        self.assertEqual("unrelated", (self.root / "other").read_text())
