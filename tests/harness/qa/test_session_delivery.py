"""Exercise real session document projection with isolated source transcript fixtures."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from lib.delivery.worktree_cli import git
from lib.harness.qa import session_delivery as delivery
from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError
from tests.harness.dispatch.test_document_projection import decision
from tests.harness.task_graph.test_task_graph_init import ADAPTER


TOPIC = "docs/plans/export.md"
DRAFT = """# 订单导出
- 主题 ID: export
- 阶段: active
- 模块: order
- 任务等级: Full
- 已验收版本: none

## 需求与验收
可导出全部订单。
"""


class SessionDocumentTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        (self.root / "project.yaml").write_text(ADAPTER)
        self.topic = self.root / TOPIC
        self.topic.parent.mkdir(parents=True)
        self.index = self.root / "docs/PROJECT.md"
        self.index.write_text("# 项目\n## 主题目录\n")
        self.source = self.root / "orders"
        self.source.write_text("baseline")
        self.projection = dict(controlled_document_projection=dict(decision(TOPIC, index=True), change_type="added"))
        self.task = dict(id="export", goal="订单导出", revision=1, paths=["orders"],
                         writer="author", reviewer="audit", commands=["cat orders"],
                         drafts={TOPIC: DRAFT}, **self.projection)
        self.task["approval"] = dict(scope=deepcopy(self.task), digest="1" * 64)

    def test_static_prototype_check_binds_concrete_page_and_dependencies(self):
        from tests.prototype.test_prototype_workspace import write_valid_project, bind_requirement_documents
        project = write_valid_project(self.root)
        bind_requirement_documents(project)
        path = "docs/standards/prototype/settings.html"
        spec = dict(ui="prototype_only", paths=[path])
        first = delivery.prototype_evidence(project, spec)
        self.assertEqual([path], list(first))
        page = project / path
        page.write_text(page.read_text().replace("</body>", "<!-- updated -->\n</body>"))
        self.assertNotEqual(first, delivery.prototype_evidence(project, spec))
        page.write_text("<html>incomplete</html>")
        with self.assertRaises(TaskGraphError):
            delivery.prototype_evidence(project, spec)
        self.assertIsNone(delivery.prototype_evidence(project, dict(spec, ui="none")))

    def runs(self, actor):
        call = dict(type="function_call", name="exec_command", call_id=actor,
                    arguments=json.dumps(dict(cmd="cat orders", workdir=str(self.root))))
        result = dict(type="function_call_output", call_id=actor,
                      output=json.dumps(dict(exit_code=0, output=self.source.read_text())))
        events = [dict(type="response_item", payload=item) for item in (call, result)]
        body = "\n".join(map(json.dumps, events)).encode()
        path = actor + ".jsonl"
        (self.root / path).write_bytes(body)
        return dict(runs=[dict(command="cat orders", exit_code=0, path=path,
                               sha256=records.digest(body), agent_id=actor)])

    def accepted(self):
        delivery.prepare(self.root, self.task)
        self.source.write_text("verified")
        delivery.deliver(self.root, self.task, self.runs("author"))
        delivery.review(self.root, self.task, dict(self.runs("audit"), verdict="PASS"))
        return self.task["review"]["sha256"]

    def test_nested_repository_closure_and_independent_stale_index(self):
        git(self.root, "init", "-q")
        nested = self.root / "apps" / "client"
        nested.mkdir(parents=True)
        git(nested, "init", "-q")
        page = nested / "screen"
        page.write_text("before")
        (self.root / ".gitignore").write_text("apps/\n")
        self.task["paths"].append("apps")
        delivery.prepare(self.root, self.task)
        page.write_text("after")
        self.source.write_text("updated")
        delivery.deliver(self.root, self.task, self.runs("author"))
        frozen = self.task["delivery"]["repositories"]
        self.assertEqual({".": ["orders"], "apps/client": ["screen"]},
                         {r["path"]: r["changed_paths"] for r in frozen})
        self.assertTrue(all(len(r["diff_fingerprint"]) == 64 for r in frozen))
        self.assertFalse(any(".git/" in path for path in self.task["delivery"]["snapshot"]["files"]))
        delivery.review(self.root, self.task, dict(self.runs("audit"), verdict="PASS"))
        self.assertTrue(delivery.current(self.root, self.task))
        git(nested, "add", "--", "screen")
        self.assertFalse(delivery.current(self.root, self.task))
        self.assertFalse(delivery.delivery_current(self.root, self.task))

    def test_parent_gitlink_and_separate_git_directory(self):
        git(self.root, "init", "-q")
        child = self.root / "module"
        child.mkdir()
        git(child, "init", "-q", "--separate-git-dir", str(self.root / ".git" / "module-data"))
        (child / "entry").write_text("unchanged")
        length = len(git(self.root, "hash-object", "--stdin", stdin=b"").strip())
        git(self.root, "update-index", "--add", "--cacheinfo", "160000," + "1" * length + ",module")
        task = dict(paths=["module/entry"], inputs=["orders"])
        before = delivery.freeze(self.root, task)
        self.assertEqual({".", "module"}, set(before["bases"]))
        git(self.root, "update-index", "--cacheinfo", "160000," + "2" * length + ",module")
        self.assertNotEqual(before, delivery.freeze(self.root, task))
        (child / ".git").unlink()
        with self.assertRaises(TaskGraphError):
            delivery.freeze(self.root, task)
        with self.assertRaises(TaskGraphError):
            delivery.freeze(self.root, dict(paths=["module"]))

    def test_reviewer_rejects_omitted_repo_and_preserves_unrelated_index(self):
        git(self.root, "init", "-q")
        delivery.prepare(self.root, self.task)
        self.source.write_text("new")
        delivery.deliver(self.root, self.task, self.runs("author"))
        git(self.root, "add", "--", "project.yaml")
        self.assertTrue(delivery.delivery_current(self.root, self.task))
        self.task["delivery"]["repositories"].clear()
        with self.assertRaises(TaskGraphError):
            delivery.review(self.root, self.task, dict(self.runs("audit"), verdict="PASS"))

    def test_input_only_checkout_ref_change_invalidates_pass(self):
        inputs = self.root / "dependencies"
        inputs.mkdir()
        git(inputs, "init", "-q")
        self.task["inputs"] = ["dependencies"]
        self.accepted()
        self.assertTrue(delivery.reviewed(self.root, self.task))
        git(inputs, "symbolic-ref", "HEAD", "refs/heads/changed-input")
        self.assertFalse(delivery.reviewed(self.root, self.task))

    def test_unsupported_revision_or_unrelated_repository_rejected(self):
        git(self.root, "init", "-q")
        for ranges in ({".": "HEAD"}, {".": "1" * 40}, {"elsewhere": "2" * 40}):
            with self.assertRaises(TaskGraphError):
                delivery.freeze(self.root, dict(paths=["orders"], review_base_revisions=ranges))

    def test_commit_range_and_workspace_delta_are_both_reviewed(self):
        repo = delivery.repositories
        start, tip = "1" * 40, "2" * 40
        change = dict(base_revision=start, head_revision=tip, diff_fingerprint="3" * 64,
                      changed_paths=["orders/old"])
        with patch.object(repo, "scope", return_value=change):
            base = dict(head=tip, committed=repo._range(self.root, ["orders"], start, tip))
            row, = repo.closure({"client": base}, {}, {"client/orders/new": ["digest", 0]})
            self.assertEqual(["orders/new", "orders/old"], row["changed_paths"])
            self.assertEqual(start, row["base_revision"])
            self.assertEqual("3" * 64, row["committed_diff_fingerprint"])
            with self.assertRaises(TaskGraphError):
                repo._range(self.root, ["orders/new"], start, tip)

    def test_added_topic_requires_exact_draft_approval_and_current_review(self):
        digest = self.accepted()
        self.assertIsNone(self.task["document_baseline"][TOPIC])
        self.assertTrue(delivery.current(self.root, self.task))
        final = (DRAFT.replace("版本: none", "版本: v1") + "\n## 验收结果与当前已交付行为\n订单可导出。\n"
                 + "\n## 批准依据与必要证据\n- 批准依据: " + "1" * 64 + "\n- 验收证据: " + digest + "\n")
        self.topic.write_text(final)
        with self.assertRaisesRegex(TaskGraphError, "must match"):
            delivery.close(self.root, self.task, self.projection)
        self.assertTrue(delivery.reviewed(self.root, self.task))
        self.index.write_text("# 项目\n## 主题目录\n- [导出](plans/export.md)\n")
        for changed in (final.replace("全部订单", "任意数据"), final.replace("1" * 64, "2" * 64),
                        final.replace(digest, "a" * 64), final.replace(digest, digest + "0")):
            self.topic.write_text(changed)
            with self.assertRaises(TaskGraphError):
                delivery.close(self.root, self.task, self.projection)
        self.topic.write_text(final)
        delivery.close(self.root, self.task, self.projection)
        self.assertTrue(delivery.current(self.root, self.task))

    def test_missing_or_changed_draft_and_early_write(self):
        for task in (dict(self.task, drafts={}), dict(self.task, drafts={TOPIC: DRAFT + "changed"}),
                     dict(self.task, controlled_document_projection=decision(TOPIC))):
            with self.assertRaises(TaskGraphError):
                delivery.prepare(self.root, task)
        delivery.prepare(self.root, self.task)
        self.topic.write_text(DRAFT)
        with self.assertRaises(TaskGraphError):
            delivery.deliver(self.root, self.task, self.runs("author"))
        with self.assertRaises(TaskGraphError):
            delivery.prepare(self.root, self.task)

    def test_existing_topic_preserves_history(self):
        old = (DRAFT.replace("版本: none", "版本: v1") + "\n## 验收结果与当前已交付行为\n旧行为。\n"
               + "\n## 批准依据与必要证据\n- 批准依据: 用户委托\n- 验收证据: " + "a" * 64 + "\n")
        self.topic.write_text(old)
        self.index.write_text("# 项目\n## 主题目录\n- [导出](plans/export.md)\n")
        self.projection = dict(controlled_document_projection=decision(TOPIC))
        self.task.update(drafts={}, **self.projection)
        self.task["approval"]["scope"].update(drafts={}, **self.projection)
        digest = self.accepted()
        updated = old.replace("版本: v1", "版本: v2").replace("旧行为。", "新行为。\n旧行为。")
        self.topic.write_text(updated.replace("a" * 64, digest))
        with self.assertRaises(TaskGraphError):
            delivery.close(self.root, self.task, self.projection)
        self.topic.write_text(updated.rstrip() + " " + digest + "\n")
        delivery.close(self.root, self.task, self.projection)
        self.assertTrue(delivery.current(self.root, self.task))
