"""首次交付前追加需求，使用真实文件与私有签收，宿主终态由现有夹具提供。"""

from copy import deepcopy
import unittest

from lib.delivery.worktree_cli import git, head, scope
from lib.harness.dispatch import task_delivery, task_pool
from lib.harness.qa import writer_outcome
from lib.harness.task_graph import records
from tests.harness.dispatch import test_writer_outcomes as fixtures
from tests.harness.task_graph.test_scheduler_boundaries import no_document_change


class RevisionBaselineTest(unittest.TestCase):
    def setUp(self):
        self.flow = fixtures.WriterOutcomeTest()
        self.addCleanup(self.flow.doCleanups)
        self.flow.setUp()
        f = self.f = self.flow.f
        self.command = "cat src/one"
        f.start(checks=[self.command], owned=["src/one", "src/absent"])
        self.token, self.initial = f.read_delivery(f.target, f.agent)
        self.file = f.root / "src/one"

    def revise(self, number):
        f = self.f
        fields = {"controlled_document_projection": no_document_change(), "goal": f"Append feature {number}"}
        f.update({"tasks": {"api": {"revise": {"set": fields, "source": f"user:append-{number}"}}}})
        args = f.root, f.pm, f.agent, f.request, "api"
        self.token = task_delivery.refresh(*args, self.token, installed=None)["delivery_credential"]
        task_delivery.read_task(*args, self.token, installed=None)
        task_delivery.acknowledge(*args, self.token, number, f"fixture:revision-{number}", installed=None)

    def submit(self, *paths, diff=None):
        options = [arg for path in paths for arg in ("--changed-path", path)]
        run = self.f.delivery_cli("api", self.token, "run-verification", "--check-command", self.command, *options)
        return self.flow.submit("api", run["writer_verification"], diff=diff)["writer"]

    def test_two_accepted_revisions_keep_the_unsubmitted_change(self):
        f = self.f
        base = head(f.root)
        self.file.write_text("written before revision one\n")
        git(f.root, "add", "--", "src/one")
        git(f.root, "commit", "-m", "fixture change")
        diff = f.write("delta.json", {"repositories": [scope(f.root, base, head(f.root))]})
        self.revise(1)
        self.revise(2)
        self.assertEqual("RUNNING", self.submit("src/one", "src/absent")["state"])
        result = self.submit("src/one", diff=diff)
        self.assertEqual("BUILD_VERIFIED", result["state"], result)

    def test_reverting_the_change_is_not_a_new_delivery(self):
        original = self.file.read_bytes()
        self.file.write_text("unsubmitted\n")
        self.revise(1)
        self.file.write_bytes(original)
        self.assertEqual("RUNNING", self.submit("src/one")["state"])

    def test_unrelated_or_unaccepted_grant_cannot_supply_a_before_image(self):
        f = self.f
        index = task_pool._project_pool(f.root) / records.digest(f.pm.encode()) / "index.json"
        grant = task_delivery._read(index, f.identity)
        self.file.write_text("other work\n")
        for case in ("agent", "thread", "unread", "gap", "path", "missing"):
            with self.subTest(case=case):
                previous = deepcopy(grant)
                facts = deepcopy(grant["facts"])
                facts["revision"] = [1, None]
                task = dict(self.initial["task_pack"]["task"], task_revision=1)
                if case == "agent":
                    facts["identity"]["agent_ref"]["agent_id"] = "different"
                elif case == "thread":
                    facts["thread"] = "different"
                elif case == "unread":
                    previous["accepted"] = None
                elif case == "gap":
                    task["task_revision"] = 2
                elif case == "path":
                    task["owned_paths"] = ["src/one"]
                else:
                    previous["facts"].pop("writer_files")
                writer_outcome.capture_baseline(f.root, task, facts, previous)
                self.assertEqual(records.file_digest(f.root, "src/one"), facts["writer_files"]["files"]["src/one"][0])
