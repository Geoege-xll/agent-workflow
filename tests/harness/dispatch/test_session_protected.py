"""会话任务复用真实项目规范、例外和上游边界。"""

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from lib.harness.dispatch import session_protected as protected
from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError
from tests.harness.task_graph.test_task_graph_init import ADAPTER, BUILTIN_ENGINEERING, MINI, PACK, decisions


def protected_task(root):
    (root / MINI).parent.mkdir(parents=True, exist_ok=True)
    (root / "project.yaml").write_text(ADAPTER)
    index = "docs/STANDARDS.md"
    (root / index).write_text("# 规范索引\n")
    (root / MINI).write_text("- Domain: engineering\n[eng-mini-001] [hard] 小程序边界\n")
    contract = decisions()["standards"]
    contract.update(index_path=index, root="docs/standards", index_fingerprint=records.file_digest(root, index),
                    protected_paths=[dict(path="src", rule_id="eng-mini-001", allowed_paths=["src/extensions"],
                                          direct_edit="forbidden_without_exception")])
    for leaf in contract["leaves"]:
        leaf["content_fingerprint"] = records.file_digest(
            PACK if leaf["path"] == BUILTIN_ENGINEERING else root, leaf["path"])
    sources = [dict(path=index, content_fingerprint=contract["index_fingerprint"], rule_ids=[]), *contract["leaves"]]
    documents = [dict(path=s["path"], mode="full", sections_or_queries=[], reason="核对工程边界",
                      content_fingerprint=s["content_fingerprint"], rule_ids=s["rule_ids"], applies_to=["src"])
                 for s in sources]
    return dict(paths=["src/api.py"], commands=["check"], standards_contract=contract,
                controlled_document_access=dict(adapter="project.yaml", documents=documents),
                standards_exceptions=[dict(rule_id="eng-mini-001", gate="exceptional:upstream-fix",
                                           reason="无扩展点，上游同步时需复核接口", rollback_plan="恢复接口快照",
                                           verification_commands=["check"], patch_surface=["src/api.py"])])


class SessionProtectedTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.guards = directory / "guards"
        self.enterContext(patch.object(protected.write_guard, "storage_root", return_value=self.guards))
        self.root = directory / "project"
        self.task = protected_task(self.root)

    def test_cross_host_inherits_only_protection_never_pm_plan_or_exception(self):
        import os
        from uuid import uuid4
        from lib.harness.dispatch import host_events, session_flow as flow
        from tests.harness.dispatch.session_fixtures import user_turn
        from tests.harness.dispatch.test_session_flow import NO_DOCS

        home = self.root.parent
        self.enterContext(patch.object(flow, "user_storage_root", return_value=home / "private"))
        self.enterContext(patch.object(host_events.native, "_codex_sessions", return_value=home / ".codex/sessions"))
        self.enterContext(patch.object(host_events, "_claude_projects", return_value=home / ".claude/projects"))
        task = dict(self.task, id="api", goal="修复接口", revision=1, solution="修复响应",
                    acceptance="验证响应", role="xy-backend", controlled_document_projection=NO_DOCS)
        for host, key in (("codex", "CODEX_THREAD_ID"), ("claude", "CLAUDE_CODE_SESSION_ID")):
            owner = str(uuid4())
            pm = host + ":" + owner
            with patch("lib.hosts.factory.packaged_host", return_value=host), patch.dict(os.environ, {key: owner}):
                user_turn(home, self.root, pm, "请修复接口")
                if host == "claude":
                    view = flow.view(self.root, pm)
                    self.assertEqual([], view["tasks"])
                    self.assertEqual(task["standards_contract"]["protected_paths"], view["inherited_protected_paths"])
                    omitted = dict(task, standards_exceptions=[],
                                   standards_contract=dict(task["standards_contract"], protected_paths=[]))
                    with self.assertRaisesRegex(TaskGraphError, "cannot weaken"):
                        flow.change(self.root, pm, "propose", dict(task=omitted))
                proposal = flow.change(self.root, pm, "propose", dict(task=task))
                with self.assertRaises(TaskGraphError):
                    flow.change(self.root, pm, "authorize", dict(id="api"))
                user_turn(home, self.root, pm, proposal["inception_reply"])
                self.assertEqual("queued", flow.change(self.root, pm, "authorize", dict(id="api"))["status"])

    def test_inheritance_tracks_project_identity_without_sharing_approval(self):
        protected.snapshot(self.root, self.task)
        self.assertFalse(self.guards.exists())
        protected.remember(self.root, self.task)
        self.assertEqual(self.task["standards_contract"]["protected_paths"], protected.inherited(self.root))
        file, = self.guards.glob("upstream-*.json")
        self.assertNotIn("upstream-fix", file.read_text())
        self.root = self.root.rename(self.root.with_name("renamed"))
        with self.assertRaisesRegex(TaskGraphError, "cannot weaken"):
            protected.snapshot(self.root, dict(paths=["SRC/api.py"]))
        copy = self.root.with_name("independent")
        copy.mkdir()
        self.assertEqual([], protected.inherited(copy))
        with self.assertRaises(TaskGraphError):
            protected.snapshot(self.root, dict(self.task, standards_exceptions=[]))
        protected.snapshot(self.root, self.task)

    def test_queued_writer_rechecks_more_restrictive_policy(self):
        protected.remember(self.root, self.task)
        narrower = deepcopy(self.task)
        narrower["standards_contract"]["protected_paths"][0]["allowed_paths"] = []
        token = protected.write_guard.acquire(self.root, "active", ["src/api.py"])
        with self.assertRaisesRegex(TaskGraphError, "affected writers"):
            protected.remember(self.root, narrower)
        protected.write_guard.release(self.root, "active", token=token, stopped=True)
        protected.remember(self.root, narrower)
        with self.assertRaisesRegex(TaskGraphError, "cannot weaken"):
            protected.snapshot(self.root, self.task)

    def test_nested_checkout_cannot_omit_parent_protection(self):
        protected.remember(self.root, self.task)
        child = self.root / "src"
        child.mkdir()
        with self.assertRaisesRegex(TaskGraphError, "parent project"):
            protected.check_inherited(child, dict(paths=["api.py"]))
        protected.check_inherited(child, dict(paths=["extensions/a.py"]))

    def test_parent_checkout_cannot_bypass_child_rules_with_file_or_directory_grant(self):
        parent = self.root.parent / "parent"
        (parent / "apps").mkdir(parents=True)
        child = self.root.rename(parent / "apps/client")
        protected.remember(child, self.task)
        for name in ("apps/client/src/api.py", "apps/client/src", "apps/client", "apps"):
            with self.subTest(name=name), self.assertRaisesRegex(TaskGraphError, "child project"):
                protected.check_inherited(parent, dict(paths=[name]))
        protected.check_inherited(parent, dict(paths=["apps/client/src/extensions/api.py",
                                                      "apps/client/docs", "apps/other/src/api.py"]))
        # Moving the checkout preserves the physical key. Damaged records outside
        # the selected sibling are not enumerated and cannot block its work.
        child.rename(parent / "apps/renamed")
        with self.assertRaisesRegex(TaskGraphError, "child project"):
            protected.check_inherited(parent, dict(paths=["apps/renamed/src/api.py"]))
        file, = self.guards.glob("upstream-*.json")
        file.write_text("{}")
        protected.check_inherited(parent, dict(paths=["apps/other"]))

    def test_missing_or_damaged_inheritance_fails_closed(self):
        protected.remember(self.root, self.task)
        file, = self.guards.glob("upstream-*.json")
        file.write_text("{}")
        with self.assertRaises(TaskGraphError):
            protected.inherited(self.root)
        file.unlink()
        with self.assertRaises(TaskGraphError):
            protected.check_inherited(self.root, self.task)

    def test_project_only_inputs_and_exception_snapshot(self):
        self.assertEqual(["docs/STANDARDS.md", MINI], protected.inputs(self.task))
        snapshot = protected.snapshot(self.root, self.task)
        self.assertEqual(["exceptional:upstream-fix"], snapshot["exception_gates"])
        self.assertEqual(records.file_digest(self.root, "project.yaml"), snapshot["standards_adapter_sha256"])

    def test_reading_existing_patch_target_does_not_make_it_readonly(self):
        path = self.task["paths"][0]
        (self.root / path).parent.mkdir()
        (self.root / path).write_text("original")
        docs = self.task["controlled_document_access"]["documents"]
        docs.append(dict(docs[0], path=path, content_fingerprint=records.file_digest(self.root, path)))
        protected.snapshot(self.root, self.task)
        self.assertNotIn(path, protected.inputs(self.task))

    def test_alternative_adapter_and_index_are_pinned(self):
        adapter = ".awf/project.yaml"
        (self.root / ".awf").mkdir()
        (self.root / "project.yaml").rename(self.root / adapter)
        with self.assertRaises(TaskGraphError):
            protected.snapshot(self.root, dict(paths=["src/api.py"]))
        self.task["adapter"] = adapter
        with self.assertRaises(TaskGraphError):
            protected.snapshot(self.root, self.task)
        self.task["controlled_document_access"]["adapter"] = adapter
        protected.snapshot(self.root, self.task)
        (self.root / "docs/STANDARDS.md").write_text("# new index")
        with self.assertRaises(TaskGraphError):
            protected.snapshot(self.root, self.task)

    def test_project_rules_without_index_cannot_be_silently_ignored(self):
        (self.root / "docs/STANDARDS.md").unlink()
        with self.assertRaises(TaskGraphError):
            protected.snapshot(self.root, dict(paths=["src/api.py"]))
        self.assertEqual({}, protected.snapshot(self.root, dict(paths=[], solution_consultation=True)))

    def test_only_extension_is_exempt(self):
        self.task["standards_exceptions"] = []
        self.task["paths"] = ["src/extensions/a.py"]
        self.assertEqual([], protected.snapshot(self.root, self.task)["exception_gates"])
        for path in ["src", "src/extensions2/a.py", "src/api.py", "Src/api.py"]:
            self.task["paths"] = [path]
            for doc in self.task["controlled_document_access"]["documents"]:
                doc["applies_to"] = [path]
            with self.subTest(path=path), self.assertRaises(TaskGraphError):
                protected.snapshot(self.root, self.task)

    def test_exception_scope_must_be_exact(self):
        for edit in [dict(verification_commands=["ignored"]), dict(gate="requirements_approved"),
                     dict(rollback_plan=" "), dict(patch_surface=["src"]),
                     dict(patch_surface=["src/api.py", "src/extensions/a.py"])]:
            task = deepcopy(self.task)
            task["paths"].append("src/extensions/a.py")
            task["standards_exceptions"][0].update(edit)
            with self.subTest(edit=edit), self.assertRaises(TaskGraphError):
                protected.snapshot(self.root, task)
        self.task["approval"] = protected.snapshot(self.root, self.task)
        (self.root / "src/api.py").mkdir(parents=True)
        with self.assertRaises(TaskGraphError):
            protected.check_patch_files(self.root, self.task)

    def test_parent_owner_needs_full_protected_intersection_and_directory_confirmation(self):
        from lib.harness.dispatch import session_inception
        (self.root / "src/core").mkdir(parents=True)
        self.task["paths"] = ["src"]
        policy = self.task["standards_contract"]["protected_paths"][0]
        policy.update(path="src/core", allowed_paths=["src/core/extensions"])
        exception = self.task["standards_exceptions"][0]
        exception["patch_surface"] = ["src/core/file"]
        with self.assertRaises(TaskGraphError):
            protected.snapshot(self.root, self.task)
        exception["patch_surface"] = ["src/core"]
        approval = protected.snapshot(self.root, self.task)
        self.assertEqual(["src/core"], approval["exception_directories"])
        plan = session_inception._plan(dict(self.task, id="A", goal="接口修复"), approval)
        self.assertIn("确认目录范围 src/core，批准例外 exceptional:upstream-fix", session_inception._reply(plan))
        protected.check_patch_files(self.root, dict(self.task, approval=approval))
        policy["allowed_paths"] = ["src/core"]
        self.task["standards_exceptions"] = []
        self.assertFalse(protected.snapshot(self.root, self.task)["exception_gates"])

    def test_omission_drift_and_advisory_cannot_authorize(self):
        with self.assertRaises(TaskGraphError):
            protected.snapshot(self.root, dict(paths=["src/api.py"]))
        (self.root / MINI).write_text("- Domain: engineering\n[eng-mini-001] [advisory] 可选\n")
        with self.assertRaises(TaskGraphError):
            protected.snapshot(self.root, self.task)
        for entry in (self.task["controlled_document_access"]["documents"][-1],
                      self.task["standards_contract"]["leaves"][-1]):
            entry["content_fingerprint"] = records.file_digest(self.root, MINI)
        with self.assertRaisesRegex(TaskGraphError, "hard rule"):
            protected.snapshot(self.root, self.task)

    def test_approved_boundary_survives_replacement_and_renaming(self):
        previous = [dict(approval=dict(scope=deepcopy(self.task)))]
        protected.check_history(self.task, previous)
        protected.check_history(dict(paths=["elsewhere"]), previous)
        for allowed in [["src/extensions", "src/api.py"], ["src"]]:
            self.task["standards_contract"]["protected_paths"][0]["allowed_paths"] = allowed
            with self.assertRaises(TaskGraphError):
                protected.check_history(self.task, previous)
        with self.assertRaises(TaskGraphError):
            protected.check_history(dict(paths=["SRC/api.py"]), previous)
