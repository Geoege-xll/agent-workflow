"""验证与重放按实际工作区定位文件，不依赖父目录恰好是 Git 仓库。"""

from pathlib import Path
import shlex
import unittest

from lib.delivery.worktree_cli import git
from lib.harness.qa import verification_evidence
from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError
from tests.harness.dispatch import test_writer_outcomes
from tests.harness.qa import test_qa_evidence_bundle


class WorkspaceScopeTest(unittest.TestCase):
    def setUp(self):
        self.case = test_qa_evidence_bundle.QAEvidenceBundleTest()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.root = self.case.fixture.root

    def _start(self, owned, command, *, parent_git=False):
        f = self.case.fixture
        f.start(owned=owned, checks=[command])
        self.command = command
        if not parent_git:
            # 通用夹具创建了根仓库，签收前移出临时项目，保留子仓的真实索引。
            (f.root / ".git").rename(f.root.parent / "fixture.git")

    def _run(self, *files):
        f = self.case.fixture
        token, _ = f.read_delivery(f.target, f.agent)
        changed = [arg for name in files for arg in ("--changed-path", name)]
        run = f.delivery_cli("api", token, "run-verification", "--check-command", self.command, *changed)
        self.assertEqual(("passed", 0, None), (run["status"], run["exit_code"], run["review"]), run)
        self.case.pack = run["writer_verification"]["task_pack"]
        snapshot = records.decode(Path(run["evidence"]["path"]).read_bytes())["snapshot"]
        self.assertEqual(str(self.root), snapshot["scope"]["workspace"])
        self.assertEqual(set(files), set(snapshot["scope"]["files"]))
        self.assertEqual(snapshot["scope"]["files"], run["writer_verification"]["files"])
        self.assertEqual(0, self.case._check(run)[0])
        return run

    def _stale(self, run):
        code, result = self.case._check(run)
        self.assertEqual(2, code, result)
        self.assertIn("scope", result["error"])
        self.assertEqual("verification_scope_changed", result["reason"])

    def test_monorepo_keeps_literal_paths_untracked_files_and_deletions(self):
        self._start(["src", "apps/a", "gone"], "test -s src/one && test -s 'apps/a/new [file]'", parent_git=True)
        module = self.root / "apps/a"
        module.mkdir(parents=True)
        (module / "new [file]").write_text("new")
        (module / ".gitignore").write_text("ignored\n")
        (module / "ignored").write_text("build")
        sibling = self.root / "apps/ab"
        sibling.mkdir()
        (sibling / "unrelated").write_text("other")
        # 构造未暂存删除和已暂存的整目录删除。
        deleted = self.root / "src/deleted"
        removed = self.root / "gone/file"
        removed.parent.mkdir()
        for path in (deleted, removed):
            path.write_text("tracked")
        git(self.root, "add", "--", "src/deleted", "gone/file")
        git(self.root, "commit", "-m", "tracked paths")
        deleted.unlink()
        removed.unlink()
        removed.parent.rmdir()
        git(self.root, "add", "-u", "--", "gone")
        run = self._run("src/one", "src/deleted", "gone/file", "apps/a/new [file]", "apps/a/.gitignore")
        for path in ("src/deleted", "gone/file"):
            self.assertIsNone(run["writer_verification"]["files"][path])
        (module / "ignored").write_text("new build")
        (sibling / "unrelated").unlink()
        self.assertEqual(0, self.case._check(run)[0])
        deleted.write_text("restored")
        self._stale(run)

    def test_git_children_with_same_names_nested_repository_and_no_parent_repository(self):
        self._start(["left team/service/src", "right team/service/src"],
                    "git -C 'left team/service' ls-files --error-unmatch src/shared && "
                    "grep 'right team' 'right team/service/src/shared'")
        for folder in ("left team/service", "right team/service", "left team/service/src/vendor"):
            repo = self.root / folder
            (repo / "src").mkdir(parents=True)
            git(repo, "init", "-b", "main")
            (repo / "src/shared").write_text(folder)
            git(repo, "add", "--", "src/shared")
            (repo / ".gitignore").write_text("ignored\n")
            (repo / "src/ignored").write_text("ignored")
        other = self.root / "unrelated"
        other.mkdir()
        (other / ".git").write_text("invalid repository marker")
        run = self._run("left team/service/src/shared", "right team/service/src/shared",
                        "left team/service/src/vendor/.gitignore", "left team/service/src/vendor/src/shared")
        self.assertFalse((self.root / ".git").exists())
        files = run["writer_verification"]["files"]
        self.assertNotEqual(files["left team/service/src/shared"], files["right team/service/src/shared"])
        (self.root / "left team/service/src/vendor/src/shared").write_text("changed")
        self._stale(run)

    def test_non_git_directory_replays_addition_removal_and_symlink_substitution(self):
        self._start(["plain", "missing"], "grep plain plain/deep/one")
        folder = self.root / "plain/deep"
        folder.mkdir(parents=True)
        file = folder / "one"
        file.write_text("plain")
        run = self._run("plain/deep/one", "missing")
        self.assertIsNone(run["writer_verification"]["files"]["missing"])
        extra = folder / "added"
        extra.write_text("new")
        self._stale(run)
        extra.unlink()
        file.unlink()
        self._stale(run)
        outside = self.root.parent / "outside"
        folder.rename(outside)
        (outside / "one").write_text("plain")
        folder.symlink_to(outside, target_is_directory=True)
        self._stale(run)

    def test_scope_rejects_escape_links_and_invalid_repository_markers(self):
        link = self.root / "linked"
        link.symlink_to(self.root.parent, target_is_directory=True)
        (self.root / "src/.git").symlink_to(self.root.parent)
        for owner in ("../outside", str(link), "linked", "linked/project", "src/.git", "src"):
            with self.subTest(owner=owner), self.assertRaises(TaskGraphError):
                verification_evidence._owned_scope(self.root, [owner])


class EmptyOperationScopeTest(unittest.TestCase):
    def test_only_verified_operation_with_no_owned_files_can_replay_in_full_review(self):
        case = test_writer_outcomes.WriterOutcomeTest()
        self.addCleanup(case.doCleanups)
        case.setUp()
        f = case.f
        setting = f.root.parent / "external setting"
        setting.write_text("off")
        name = shlex.quote(str(setting))
        command = (f'before=$(cat {name}) && printf on > {name} && after=$(cat {name}) && '
                   """test "$after" = on && printf '{"before":"%s","after":"%s","result":"applied"}' "$before" "$after" """)
        f.start(owned=[], checks=[command])
        token, _ = f.read_delivery(f.target, f.agent)
        run = f.delivery_cli("api", token, "run-verification", "--check-command", command, "--outcome", "operation")
        self.assertEqual("on", setting.read_text())
        result = case.submit("api", run["writer_verification"])
        self.assertEqual("ready", result["qa"]["status"], result)
        scope = case.independent_review([], [run["evidence"]])
        self.assertEqual([], scope["repositories"])
        self.assertEqual({"kind": "operation", "reviewed_paths": []}, scope["writer_outcomes"][0]["outcome"])
