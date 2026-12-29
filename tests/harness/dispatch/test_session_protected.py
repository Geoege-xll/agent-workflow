"""会话任务复用真实项目规范、例外和上游边界。"""

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.harness.dispatch.session_fixtures import pm_decision
from lib.harness.dispatch import session_protected as protected
from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError
from tests.harness.dispatch.fixtures import ADAPTER, BUILTIN_ENGINEERING, MINI, PACK, decisions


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
        self.root = directory / "project"
        self.task = protected_task(self.root)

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

    def test_custom_adapter_uses_only_selected_sources_and_dependencies(self):
        docs = self.root / "docs"
        (docs / "knowledge").mkdir()
        (docs / "standards").rename(docs / "knowledge/standards")
        (docs / "STANDARDS.md").rename(docs / "knowledge/STANDARDS.md")
        (self.root / "project.yaml").write_text(ADAPTER.replace("docs/", "docs/knowledge/"))
        contract = self.task["standards_contract"]
        contract.update(index_path="docs/knowledge/STANDARDS.md", root="docs/knowledge/standards")
        documents = self.task["controlled_document_access"]["documents"]
        for entry in [*documents, *contract["leaves"]]:
            entry["path"] = entry["path"].replace("docs/", "docs/knowledge/")
        plan = "docs/knowledge/plans/service.md"
        (self.root / plan).parent.mkdir()
        (self.root / plan).write_text("已确认接口")
        documents.append(dict(documents[0], path=plan, content_fingerprint=records.file_digest(self.root, plan)))
        before = protected.snapshot(self.root, self.task)
        (docs / "knowledge/standards/DESIGN_WEB.md").write_text("另一个范围")
        self.assertEqual(before, protected.snapshot(self.root, self.task))
        (self.root / plan).unlink()
        with self.assertRaisesRegex(TaskGraphError, "controlled document missing: " + plan):
            protected.snapshot(self.root, self.task)

    def test_no_index_keeps_notes_and_checks_applicable_design_rules(self):
        (self.root / "docs/STANDARDS.md").unlink()
        (self.root / MINI).write_text("保留的历史说明")
        design = self.root / "docs/standards/DESIGN_APP.md"
        design.write_text("已确认的设计参数")
        task = dict(paths=["app/Panel.vue"], ui="direct")
        self.assertEqual({}, protected.snapshot(self.root, task))
        design.write_text("- Domain: design\n[design-app-001] [hard] 顶栏布局\n")
        self.assertEqual({}, protected.snapshot(self.root, dict(paths=["api/handler.py"])))
        with self.assertRaisesRegex(TaskGraphError, "design standards require a standards index"):
            protected.snapshot(self.root, task)
        with self.assertRaisesRegex(TaskGraphError, "design standards require a standards index"):
            protected.review_catalog(self.root, dict(audit_surfaces=["ui"]))
        self.assertFalse((self.root / "docs/STANDARDS.md").exists())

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

    def test_reverification_rejects_unindexed_or_duplicate_applicable_rules(self):
        task = dict(reverify=True, audit_surfaces=["code"])
        index = self.root / "docs/STANDARDS.md"
        index.write_text(f"[mini](standards/{Path(MINI).name})")
        tree = (self.root / MINI).parent
        extra = tree / "GUARD.md"
        extra.write_text("Historical note")
        (tree / "DESIGN_APP.md").write_text("- Domain: design\n[des-001] [hard] UI")
        self.assertEqual(set(protected.review_catalog(self.root, task)["sources"]),
                         {"docs/STANDARDS.md", MINI})
        extra.write_bytes((self.root / MINI).read_bytes())
        with self.assertRaisesRegex(TaskGraphError, "not linked"):
            protected.review_catalog(self.root, task)
        index.write_text(index.read_text() + " [guard](standards/GUARD.md)")
        with self.assertRaisesRegex(TaskGraphError, "duplicate standards rule ID eng-mini-001"):
            protected.review_catalog(self.root, task)
        extra.write_bytes((PACK / BUILTIN_ENGINEERING).read_bytes())
        with self.assertRaisesRegex(TaskGraphError, "duplicate standards rule ID"):
            protected.review_catalog(self.root, task)

    def test_reverification_custom_design_domain_and_cross_domain_dependency(self):
        from lib.harness.dispatch import session_flow, session_skills, session_workspace
        adapter = ".awf/project.yaml"
        (self.root / ".awf").mkdir()
        (self.root / adapter).write_text(ADAPTER.replace("docs/", "docs/ui/"))
        tree = self.root / "docs/ui/standards"
        tree.mkdir(parents=True)
        index = tree.parent / "STANDARDS.md"
        index.write_text("[UI](standards/DESIGN_APP.md) [API](standards/MISSING.md)")
        task = session_flow._skill_scope(dict(id="qa", role="xy-qa", reverify=True, adapter=adapter,
            paths=[], inputs=["board"], commands=["cat board"], audit_surfaces=["design-standards"]))
        self.assertEqual(["xy-ui-design"], session_skills.groups(task, "xy-qa", "reviewer")["required"])
        with self.assertRaisesRegex(TaskGraphError, "DESIGN_APP.md"):
            protected.review_catalog(self.root, task)
        leaf = tree / "DESIGN_APP.md"
        leaf.write_text("- Domain: design\n[des-app] [hard] [tokens](TOKENS.md)")
        with self.assertRaisesRegex(TaskGraphError, "TOKENS.md"):
            protected.review_catalog(self.root, task)
        (tree / "TOKENS.md").write_text("[app](DESIGN_APP.md)")
        (self.root / "board").write_text("board")
        isolated = self.root.parent / "isolated"
        snapshot = session_workspace.create(self.root, isolated, task)
        self.assertEqual({"STANDARDS.md", "DESIGN_APP.md", "TOKENS.md"},
                         {p.name for p in isolated.rglob("*.md")})
        index.write_text("[UI](standards/DESIGN_APP.md)")
        with self.assertRaisesRegex(TaskGraphError, "workspace baseline changed"):
            session_workspace.unchanged(self.root, task, snapshot)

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

    def test_propose_auto_derives_standards_contract_and_freezes_digests(self):
        from lib.harness.dispatch import session_flow
        from tests.harness.dispatch.test_session_flow import NO_DOCS
        from tests.harness.dispatch.test_session_inception import SessionInceptionTest

        design_leaf = self.root / "docs/standards/DESIGN_APP.md"
        design_leaf.write_text("- Domain: design\n[des-app-001] [hard] 保持一致间距\n")
        (self.root / "docs/STANDARDS.md").write_text(
            f"# 规范索引\n- [工程](standards/{Path(MINI).name})\n- [设计](standards/DESIGN_APP.md)\n"
        )
        # Non-UI backend derives engineering only (project + builtin).
        eng_spec = dict(paths=["src/api.py"], commands=["check"], role="xy-backend")
        contract, access = protected.derive_standards(self.root, eng_spec)
        self.assertEqual("docs/STANDARDS.md", contract["index_path"])
        self.assertEqual("docs/standards", contract["root"])
        self.assertIn("eng-mini-001", contract["required_engineering_rule_ids"])
        self.assertEqual([], contract["required_design_rule_ids"])
        self.assertIn(BUILTIN_ENGINEERING, {leaf["path"] for leaf in contract["leaves"]})
        self.assertIn(MINI, {leaf["path"] for leaf in contract["leaves"]})
        self.assertNotIn("docs/standards/DESIGN_APP.md", {leaf["path"] for leaf in contract["leaves"]})
        protected.snapshot(self.root, dict(eng_spec, standards_contract=contract, controlled_document_access=access))

        # Production UI derives both engineering and design domains.
        ui_spec = dict(paths=["web/App.tsx"], commands=["check"], role="xy-web", ui="direct")
        ui_contract, ui_access = protected.derive_standards(self.root, ui_spec)
        self.assertIn("eng-mini-001", ui_contract["required_engineering_rule_ids"])
        self.assertIn("des-app-001", ui_contract["required_design_rule_ids"])
        protected.snapshot(self.root, dict(ui_spec, standards_contract=ui_contract, controlled_document_access=ui_access))

        # Prototype designer derives design domain only.
        proto_spec = dict(paths=["docs/standards/prototype/home.html"], commands=["check"],
                          role="xy-uiux", ui="prototype_only")
        proto_contract, proto_access = protected.derive_standards(self.root, proto_spec)
        self.assertEqual([], proto_contract["required_engineering_rule_ids"])
        self.assertIn("des-app-001", proto_contract["required_design_rule_ids"])
        protected.snapshot(self.root, dict(proto_spec, standards_contract=proto_contract,
                                           controlled_document_access=proto_access))

        # Partial or exception-bearing specs are never silently auto-derived.
        self.assertIsNone(protected.derive_standards(self.root, dict(eng_spec, standards_contract=contract)))
        self.assertIsNone(protected.derive_standards(self.root, dict(eng_spec, controlled_document_access=access)))
        self.assertIsNone(protected.derive_standards(self.root, dict(eng_spec, standards_exceptions=[{"gate": "exceptional:x"}])))

        # End-to-end session-propose freezes derived contract and still rejects later drift.
        fixture = SessionInceptionTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.enterContext(patch.object(session_flow, "user_storage_root", return_value=fixture.home / "private"))
        (fixture.root / MINI).parent.mkdir(parents=True, exist_ok=True)
        (fixture.root / "project.yaml").write_text(ADAPTER)
        (fixture.root / "docs/STANDARDS.md").write_text(f"# 索引\n- [工程](standards/{Path(MINI).name})\n")
        (fixture.root / MINI).write_text("- Domain: engineering\n[eng-mini-001] [hard] 工程边界\n")
        fixture.turn("请实现问候接口")
        proposal = session_flow.change(fixture.root, fixture.pm, "propose", {
            "task": dict(id="greet", goal="问候接口", role="xy-backend", solution="实现问候工具",
                         acceptance="返回标准问候语", paths=["src/greet.py"], commands=["check"],
                         controlled_document_projection=NO_DOCS)
        })
        self.assertEqual("ordinary", proposal["decision_kind"])
        self.assertIn("standards_contract", proposal["scope"])
        self.assertIn("controlled_document_access", proposal["scope"])
        self.assertIn("eng-mini-001", proposal["scope"]["standards_contract"]["required_engineering_rule_ids"])
        # Drift after proposal is still caught strictly on authorize.
        (fixture.root / MINI).write_text("- Domain: engineering\n[eng-mini-001] [hard] 已篡改\n")
        with self.assertRaisesRegex(TaskGraphError, "fingerprint changed"):
            session_flow.change(fixture.root, fixture.pm, "authorize", {"id": "greet", "decision": pm_decision(proposal)})
