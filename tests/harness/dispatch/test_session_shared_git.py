"""Shared new-file creation checks must not allow undoing an index or working-tree deletion."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from lib.delivery import worktree_cli
from lib.harness.dispatch import session_workspace as workspace, shared_workspace as shared
from lib.harness.task_graph.model import TaskGraphError


class SharedGitCreationTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.nested = self.root / "child"
        self.nested.mkdir()
        self.task = dict(id="a", paths=["child/new.txt"])
        self.head = "1" * 40

    def check_new(self):
        return shared._new_file(self.root, "child/new.txt", self.task["isolation"])

    def test_real_empty_nested_checkout_and_non_git_creation(self):
        for repo in (None, self.root, self.nested):
            if repo:
                worktree_cli.git(repo, "init", "-q")
            self.task["isolation"] = workspace.shared(self.root, self.task)
            self.check_new()

    def checkout(self, repo, *, tree=b"", index=b""):
        # Model read-only command results, without staging or committing anything.
        (repo / ".git").mkdir()
        (repo / "index-fixture").write_text("fixture")
        self.task["isolation"]["git"][str(repo.relative_to(self.root))] = dict(index="2" * 64, head=self.head)
        return {
            ("rev-parse", "--show-toplevel"): str(repo).encode(),
            ("rev-parse", "--verify", "--quiet", "HEAD^{commit}"): self.head.encode(),
            ("rev-parse", "--git-path", "index"): b"index-fixture",
            ("ls-files", "--stage", "-z"): index,
            ("ls-tree", "-r", "-z", self.head): tree,
        }

    def repositories(self):
        self.task["isolation"] = workspace.shared(self.root, self.task)
        self.outputs = {repo: self.checkout(repo) for repo in (self.root, self.nested)}
        self.enterContext(patch.object(worktree_cli, "git",
                                       side_effect=lambda repo, *args, **kw: self.outputs[repo][args]))

    def test_deleted_in_index_or_worktree_in_parent_and_nested_repos(self):
        self.repositories()
        for repo, name in ((self.root, "child/new.txt"), (self.nested, "new.txt")):
            for command, mode in ((("ls-tree", "-r", "-z", self.head), "100644 blob " + self.head),
                                  (("ls-files", "--stage", "-z"), "100644 " + self.head + " 0")):
                for path in (name, name.upper(), name + "/prior"):
                    with self.subTest(repo=repo, command=command, path=path):
                        self.outputs[repo][command] = (mode + "\t" + path + "\0").encode()
                        with self.assertRaisesRegex(TaskGraphError, "Git deletion"):
                            self.check_new()
                        self.outputs[repo][command] = b""

    def test_new_git_file_only_after_independent_nested_and_parent_proof(self):
        self.repositories()
        self.outputs[self.root][("ls-tree", "-r", "-z", self.head)] = (
            "160000 commit " + self.head + "\tchild\0").encode()
        self.outputs[self.nested][("ls-files", "--stage", "-z")] = (
            "100644 " + self.head + " 0\tother.txt\0").encode()
        self.check_new()
        self.task["isolation"]["git"].pop("child")
        with self.assertRaisesRegex(TaskGraphError, "missing Git evidence"):
            self.check_new()

    def test_missing_git_proof_or_late_index_change_blocks_creation(self):
        self.repositories()
        self.check_new()
        command = ("ls-files", "--stage", "-z")
        for result in (b"partial", ("100644 " + self.head + " 0\tnew.txt\0").encode()):
            self.outputs[self.nested][command] = result
            with self.assertRaises(TaskGraphError):
                self.check_new()
        self.outputs[self.nested][command] = b""
        self.outputs[self.nested][("rev-parse", "--git-path", "index")] = b"missing"
        with self.assertRaises(TaskGraphError):
            self.check_new()
        self.outputs[self.nested][("rev-parse", "--verify", "--quiet", "HEAD^{commit}")] = b""
        with self.assertRaisesRegex(TaskGraphError, "unverified Git HEAD"):
            self.check_new()
