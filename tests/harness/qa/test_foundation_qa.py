"""在真实原字节交接与临时目录上验证 Foundation 两检查点，身份均为测试夹具。"""
from __future__ import annotations

import copy
from contextlib import contextmanager
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from lib.harness.qa import foundation as foundation_qa
from lib.harness.task_graph import records
from lib.harness.task_graph.cli import _execute, _verify_ui_scope, export_task_pack
from tests.harness.task_graph.test_scheduler_boundaries import v2_task, with_builtin_standards
from tests.harness.task_graph.test_task_graph import _builtin_standards_payload
from lib.documents.validate_project_docs import builtin_standard_rule_catalog

REPO = Path(__file__).resolve().parents[3]


def setUpModule():
    # 本组验证源码图和源码 CLI，不能把外层签收包的物理根传给另一份源码。
    # 仅在夹具内隔离并恢复，插件本身仍须逐次校验实体根。
    unittest.enterModuleContext(patch.dict(os.environ))
    os.environ.pop("AGENT_WORKFLOW_PLUGIN_ROOT", None)


@contextmanager
def working_root(root):
    """生产入口按真实cwd确定项目，夹具也沿用相同路径，不注入中央桥环境。"""
    previous = Path.cwd()
    os.chdir(root)
    try:
        yield
    finally:
        os.chdir(previous)


def graph(root):
    result = _builtin_standards_payload()
    result["request_id"] = "req-boundaries"
    writer = result["tasks"][0]
    writer.update(id="foundation", state="BUILD_VERIFIED", role="xy-web", surface_kind="production_ui",
                  owned_paths=["src/foundation.py"], blocks=["feature"],
                  goal="建立已批准UI基础", input_contracts=["冻结设计"], output_contracts=["可复用组件"],
                  acceptance_evidence=["build:foundation-log"], verification_commands=["build-and-smoke"],
                  audit_surfaces=["ui", "accessibility", "standards-conformance"],
                  ui_change={"route": "UI-Conformance", "design_delta": "none", "prototype_policy": "not_applicable",
                             "prototype_decision": None, "design_authority_refs": [{"kind": "controlled_document",
                             "authority_id": "accepted", "path": "docs/ui.md", "anchor": "ui",
                             "content_fingerprint": records.digest(b"approved ui"), "resolution_state": "resolved"}],
                             "affected_surfaces": ["shared"], "justification": "依照已批准权威建立基础"})
    for doc in writer["controlled_document_access"]["documents"]:
        doc["applies_to"] = writer["owned_paths"]
    with_builtin_standards(result)
    result["standards_contract"]["required_design_rule_ids"] = ["des-baseline-001"]
    result["ui_contract"] = {"prototype_paths": ["docs/standards/prototype"]}
    feature = copy.deepcopy(writer)
    feature.update(id="feature", agent_alias="fixture-feature", state="DECLARED", depends_on=["foundation"],
                   blocks=[], owned_paths=["src/feature.py"])
    feature["ui_change"]["affected_surfaces"] = ["page"]
    for doc in feature["controlled_document_access"]["documents"]:
        doc["applies_to"] = feature["owned_paths"]
    qa = v2_task({"id": "qa", "request_id": result["request_id"], "task_type": "qa", "state": "DECLARED",
                  "foundation_task_id": "foundation", "depends_on": [], "blocks": [], "gates": [],
                  "owned_paths": [], "semantic_locks": [], "audit_surfaces": ["ui", "accessibility"]})
    result["tasks"].extend([feature, qa])
    for relative, body in (("src/foundation.py", b"foundation-v1"), ("src/feature.py", b"feature-v1"),
                           ("docs/ui.md", b"approved ui")):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    for leaf in result["standards_contract"]["leaves"]:
        path = root / leaf["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((REPO / leaf["path"]).read_bytes())
    _execute("validate", result)
    return result


def required_prototype_graph(root: Path, requirement_sha: str) -> tuple[dict, dict]:
    """以同一份真实设置页和工程规范建立普通 Full 图，包含共享基础、原型及其生产消费者。"""
    from lib.documents.validate_prototype_workspace import capture_selected_pages
    from tests.prototype.test_prototype_workspace import PROTOTYPE_RELATIVE
    source = graph(root)
    source["tasks"][2].pop("foundation_task_id")
    feature = source["tasks"][1]
    prototype = PROTOTYPE_RELATIVE.as_posix()
    page = capture_selected_pages(root, prototype, pages=["settings.html"], adapter="project.yaml")["pages"][0]
    fingerprint = page["dependency_fingerprint"]
    gate = f"visual_approved:settings@{fingerprint}"
    source["requirements_fingerprint"] = requirement_sha
    source["approved_gates"].append(gate)
    feature.update(state="BUILD_VERIFIED", depends_on=["foundation", "prototype"], gates=["requirements_approved", gate])
    feature["ui_change"].update(route="UI-Page", design_delta="changed", prototype_policy="required",
        prototype_decision={"source": "requirements_confirmation_user_choice", "choice_ref": "user:settings/prototype",
            "requirement_fingerprint": source["requirements_fingerprint"], "affected_surfaces": ["page"],
            "selected_policy": "required", "recommended_policy": "required", "recommendation_reason": "核对界面交互"},
        design_authority_refs=[{"kind": "prototype_contract", "authority_id": "settings", "path": page["path"],
            "anchor": "page-design-and-interaction-contract", "content_fingerprint": fingerprint, "resolution_state": "resolved"}])
    from tests.harness.task_graph.test_scheduler_boundaries import page_receipt
    feature["visual_approval"] = page_receipt(feature, requirement_sha)
    designer = copy.deepcopy(source["tasks"][0])
    designer.update(id="prototype", role="xy-uiux", surface_kind="design_ui", agent_alias="fixture-prototype",
                    blocks=["feature"], owned_paths=[page["path"]])
    designer.pop("ui_change")
    for doc in designer["controlled_document_access"]["documents"]:
        doc["applies_to"] = designer["owned_paths"]
    source["tasks"].append(designer)
    return source, page


def handoff(pack, body, *, scope_ref=None, include_runs=True):
    """构造完整规则覆盖结果，复用生产校验器验证，而非mock掉QA语义检查。"""
    task = pack["task"]
    coverage = {key: copy.deepcopy(pack["standards_contract"][key]) for key in
                ("index_path", "root", "index_fingerprint", "required_engineering_rule_ids", "required_design_rule_ids")}
    rules = [rule for leaf in pack["standards_contract"]["leaves"] for rule in leaf["rule_ids"]]
    scope_ref = scope_ref or task.get("qa_scope_ref")
    if scope_ref:
        paths = [path for repo in scope_ref["repositories"] for path in repo["changed_paths"]]
    else:
        paths = [path for writer in pack["reviewed_ui_changes"] for path in writer["owned_paths"]]
        scope_ref = {"repositories": [{"path": ".", "base_revision": "base", "head_revision": "head",
                                       "diff_fingerprint": "d" * 64, "changed_paths": paths}]}
    catalog = builtin_standard_rule_catalog(REPO)
    coverage.update(task_pack_rule_ids=rules,
                    path_checks=[{"path": path, "applicable_rule_ids": rules, "reason": "审查当前生产实现"} for path in paths],
                    rule_checks=[])
    for leaf in pack["standards_contract"]["leaves"]:
        for rule in leaf["rule_ids"]:
            definition = catalog[leaf["path"]]["rules"][rule]
            coverage["rule_checks"].append({"rule_id": rule, "source_path": leaf["path"],
                 "source_fingerprint": leaf["content_fingerprint"], "source_anchor": rule,
                 "domain": leaf["domain"], "severity": definition, "disposition": "pass",
                 "affected_paths": paths, "evidence_refs": ["diff:current"], "not_applicable_reason": "", "exception_ref": ""})
    from tests.harness.qa.acceptance_fixtures import stage_details
    return {**(stage_details(pack, body) if include_runs else {}), "schema_version": 2, "audit_result": "PASS", "handoff_ref": {
        "request_id": task["request_id"], "task_id": task["id"], "agent_alias": task["agent_alias"],
        "agent_ref": task["agent_ref"], "task_pack_sha256": records.digest(body)},
        "skill_evidence": {"skills_used": ["xy-qa-review"], "unavailable_required_skills": [], "uncovered_audit_surfaces": []},
        "review_method": {"selected": "internal-xy-qa-procedure", "external_skill": None,
                          "capability_evidence": ["capability:native-unavailable", "capability:skill-unavailable"],
                          "fallback_reason": "missing", "scope_ref": copy.deepcopy(scope_ref)},
        "standards_policy_coverage": coverage}


class FoundationQATest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="foundation-qa-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.cwd = working_root(self.root)
        self.cwd.__enter__()
        self.addCleanup(self.cwd.__exit__, None, None, None)
        self.source = graph(self.root)

    def update(self, source, task_id, operation):
        return records.update(source, {"tasks": {task_id: operation}}, self.root,
                              lambda command, value: _execute(command, value, root=self.root))

    def start(self, source):
        started = self.update(source, "qa", {"set": {"state": "QA"}})
        if "agent_ref" not in started["tasks"][2]:
            started = self.update(started, "qa", {"set": {"agent_ref": {"host": "codex", "agent_id": "original-reviewer"}}})
        return started

    def evidence(self, source, label="stage"):
        pack = export_task_pack(source, "qa", root=self.root)
        body = json.dumps(pack, ensure_ascii=False).encode()
        result = handoff(pack, body)
        references = {}
        for field, content in (("task_pack", body), ("handoff", json.dumps(result).encode())):
            path = self.root / f"{label}-{field}.json"
            path.write_bytes(content)
            references[field] = {"path": str(path), "sha256": records.digest(content)}
        return pack, result, references

    def passed_foundation(self):
        started = self.start(self.source)
        _, _, references = self.evidence(started)
        return self.update(started, "qa", {"accept_foundation": references})

    def ordinary_source(self):
        """沿用同一真实规范和两个 Writer，移除可选阶段以覆盖普通 Full 入口。"""
        source = copy.deepcopy(self.source)
        source["tasks"][2].pop("foundation_task_id")
        source["tasks"][1]["state"] = "BUILD_VERIFIED"
        return source

    def freeze(self, source, paths=None, *, commit=False):
        """在临时真实 Git 仓库预先冻结候选差异，回执仅复用已冻结范围。"""
        from lib.delivery.worktree_cli import git, head, scope
        if not (self.root / ".git").exists():
            git(self.root, "init", "-b", "main")
            git(self.root, "config", "user.name", "Ordinary QA Fixture")
            git(self.root, "config", "user.email", "workflow-fixture@example.invalid")
            git(self.root, "commit", "--allow-empty", "-m", "fixture baseline")
            self.base_revision = head(self.root)
            commit = True
        if commit:
            git(self.root, "add", "--", *(paths or ["src/foundation.py", "src/feature.py"]))
            git(self.root, "commit", "-m", "fixture Writer candidate")
        fixed_scope = {"repositories": [scope(self.root, self.base_revision, head(self.root))]}
        return self.update(source, "qa", {"freeze_qa_scope": fixed_scope})

    def test_ordinary_final_acceptance_requires_current_bytes_and_reopens_only_affected_review(self):
        source = self.start(self.freeze(self.ordinary_source()))
        old_pack, _, old_refs = self.evidence(source, "ordinary-original")
        self.assertEqual({"kind": "request", "writer_ids": ["feature", "foundation"]}, old_pack["qa_checkpoint"])
        with self.assertRaisesRegex(ValueError, "accept_request"):
            self.update(source, "qa", {"set": {"state": "QA_PASSED"}})
        with self.assertRaisesRegex(ValueError, "only operation"):
            self.update(source, "qa", {"accept_request": old_refs, "set": {"state": "FAILED"}})
        wrong = copy.deepcopy(old_refs)
        wrong["handoff"]["sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "fingerprint changed"):
            self.update(source, "qa", {"accept_request": wrong})
        failed = self.update(source, "qa", {"set": {"state": "FAILED"}})
        with self.assertRaisesRegex(ValueError, "current checkpoint"):
            self.update(self.start(failed), "qa", {"accept_request": old_refs})
        result = self.update(source, "qa", {"accept_request": old_refs})
        reviewer = result["tasks"][2]
        self.assertEqual("QA_PASSED", reviewer["state"])
        self.assertTrue(foundation_qa.current_request_receipt(result, reviewer))
        outside = copy.deepcopy(result["tasks"][1])
        outside.update(id="outside", agent_alias="outside-writer", request_id="other-request",
                       semantic_locks=[], owned_paths=["src/outside.py"], depends_on=["feature"])
        for document in outside["controlled_document_access"]["documents"]:
            document["applies_to"] = outside["owned_paths"]
        unrelated = copy.deepcopy(result)
        unrelated["tasks"][1]["blocks"] += ["outside"]
        unrelated["tasks"].append(outside)
        unrelated = self.update(unrelated, "outside", {"set": {"state": "DECLARED"},
            "append": {"verification_commands": ["check-other-request"]}})
        self.assertEqual(reviewer, unrelated["tasks"][2])
        self.assertTrue(foundation_qa.current_request_receipt(unrelated, unrelated["tasks"][2]))

        # 即使返工还原为相同构建态，本轮已作废的包也不得在同一 Reviewer 上重放。
        rework = self.update(unrelated, "feature", {"set": {"state": "DECLARED"},
            "append": {"verification_commands": ["check-updated-contract"]}})
        self.assertEqual("DECLARED", rework["tasks"][2]["state"])
        self.assertNotIn("request_receipt", rework["tasks"][2])
        self.assertEqual(reviewer["agent_ref"], rework["tasks"][2]["agent_ref"])
        complete = self.update(rework, "feature", {"set": {"state": "BUILD_VERIFIED"}})
        reopened = self.start(self.freeze(complete))
        new_pack, _, new_refs = self.evidence(reopened, "ordinary-reopened")
        self.assertNotEqual(old_pack["qa_checkpoint_fingerprint"], new_pack["qa_checkpoint_fingerprint"])
        with self.assertRaisesRegex(ValueError, "current checkpoint"):
            self.update(reopened, "qa", {"accept_request": old_refs})
        self.assertEqual("QA_PASSED", self.update(reopened, "qa", {"accept_request": new_refs})["tasks"][2]["state"])

    def test_ordinary_cli_cas_rejects_changed_sources_and_excludes_legacy_pass_from_ready(self):
        source = self.start(self.ordinary_source())
        scoped = self.freeze(source)
        source_body = json.dumps(source).encode()
        graph_path = self.root / "graph.json"
        graph_path.write_bytes(source_body)
        cli = [sys.executable, str(REPO / "lib/task_graph_cli.py"), "update", "--input", str(graph_path)]
        freeze_patch = {"tasks": {"qa": {"freeze_qa_scope": scoped["tasks"][2]["qa_scope_ref"]}}}
        frozen = subprocess.run([*cli, "--expect-sha256", records.digest(source_body), "--patch", "-"],
                                input=json.dumps(freeze_patch), capture_output=True, text=True, check=False)
        self.assertEqual(0, frozen.returncode, frozen.stderr)
        source_body = graph_path.read_bytes()
        source = records.decode(source_body)
        self.assertEqual(scoped, source)
        _, _, refs = self.evidence(source, "ordinary-cli")
        patch = {"tasks": {"qa": {"accept_request": refs}}}
        pending = self.update(source, "qa", patch["tasks"]["qa"])
        changed = self.root / "src/feature.py"
        changed.write_bytes(b"post-review mutation")
        with self.assertRaisesRegex(ValueError, "PM-frozen QA scope is stale"):
            records.publish(graph_path, json.dumps(pending).encode(), records.digest(source_body))
        self.assertEqual(source_body, graph_path.read_bytes())
        changed.write_bytes(b"feature-v1")
        command = [*cli, "--expect-sha256", records.digest(source_body), "--patch", "-"]
        accepted = subprocess.run(command, input=json.dumps(patch), capture_output=True, text=True, check=False)
        self.assertEqual(0, accepted.returncode, accepted.stderr)
        saved = records.decode(graph_path.read_bytes())
        self.assertEqual("QA_PASSED", saved["tasks"][2]["state"])
        saved["tasks"][2]["blocks"] = ["after-qa"]
        saved["tasks"].append(v2_task({"id": "after-qa", "request_id": "other", "task_type": "read_only",
            "state": "DECLARED", "depends_on": ["qa"], "blocks": [], "gates": [], "owned_paths": [],
            "semantic_locks": []}))
        self.assertIn("after-qa", _execute("ready", saved)["ready"])
        saved["tasks"][2].pop("request_receipt")
        self.assertEqual({"status": "valid"}, _execute("validate", saved))
        self.assertNotIn("after-qa", _execute("ready", saved)["ready"])

    def test_ordinary_scope_must_be_frozen_before_pass_and_cover_exact_diff(self):
        source = self.ordinary_source()
        # 故意使用目录所有权，验证采样依据是已冻结的具体文件而非整个目录。
        for writer in source["tasks"][:2]:
            writer["owned_paths"] = ["src"]
            for document in writer["controlled_document_access"]["documents"]:
                document["applies_to"] = ["src"]
        unfrozen = self.start(source)
        _, _, refs = self.evidence(unfrozen, "ordinary-missing-scope")
        with self.assertRaisesRegex(ValueError, "PM-frozen qa_scope_ref"):
            self.update(unfrozen, "qa", {"accept_request": refs})
        started = self.freeze(unfrozen)
        pack, _, refs = self.evidence(started, "ordinary-scope")
        fixed_scope = pack["task"]["qa_scope_ref"]
        with self.assertRaisesRegex(ValueError, "only operation"):
            self.update(started, "qa", {"accept_request": refs, "freeze_qa_scope": fixed_scope})
        with self.assertRaisesRegex(ValueError, "protected"):
            self.update(started, "qa", {"set": {"qa_scope_ref": fixed_scope}})
        for key, value in (("changed_paths", ["src/feature.py"]), ("diff_fingerprint", "1" * 64),
                           ("base_revision", "wrong-base"), ("head_revision", "wrong-head")):
            with self.subTest(field=key):
                draft_scope = copy.deepcopy(fixed_scope)
                draft_scope["repositories"][0][key] = value
                body = Path(refs["task_pack"]["path"]).read_bytes()
                wrong = json.dumps(handoff(pack, body, scope_ref=draft_scope)).encode()
                target = self.root / "ordinary-wrong-handoff.json"
                target.write_bytes(wrong)
                wrong_refs = {**refs, "handoff": {"path": str(target), "sha256": records.digest(wrong)}}
                with self.assertRaisesRegex(ValueError, "complete PM-frozen scope_ref"):
                    self.update(started, "qa", {"accept_request": wrong_refs})
        (self.root / "src/.DS_Store").write_bytes(b"cache")
        (self.root / "src/cache-link").symlink_to(self.root / "irrelevant")
        self.assertEqual(pack, export_task_pack(started, "qa", root=self.root))
        accepted = self.update(started, "qa", {"accept_request": refs})
        self.assertEqual("QA_PASSED", accepted["tasks"][2]["state"])
        changed = self.root / "src/feature.py"
        changed.write_bytes(b"new candidate")
        refrozen = self.freeze(accepted, ["src/feature.py"], commit=True)
        self.assertEqual("DECLARED", refrozen["tasks"][2]["state"])
        self.assertEqual(started["tasks"][2]["agent_ref"], refrozen["tasks"][2]["agent_ref"])
        resumed = self.start(refrozen)
        with self.assertRaisesRegex(ValueError, "current checkpoint"):
            self.update(resumed, "qa", {"accept_request": refs})
        updated_pack, _, new_refs = self.evidence(resumed, "ordinary-scope-update")
        self.assertNotEqual(fixed_scope, updated_pack["task"]["qa_scope_ref"])
        self.assertEqual("QA_PASSED", self.update(resumed, "qa", {"accept_request": new_refs})["tasks"][2]["state"])

    def test_supplemental_writer_uses_same_pool_original_and_accepted_untracked_bytes(self):
        from lib.harness.dispatch import task_pool
        from lib.delivery.review_target import compare_target
        from lib.delivery.worktree_cli import git, head

        area = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        state = area / "state"
        state.mkdir(mode=0o700)
        self.enterContext(patch.dict(os.environ, {task_pool.STATE_HOME_ENV: str(state), "TMPDIR": str(area)}))
        self.enterContext(patch.object(tempfile, "tempdir", str(area)))
        source = self.start(self.ordinary_source())
        request = source["request_id"]
        slot = Path(records.scratch_workspace(self.root, request)["scratch_dir"])
        pm = "codex:supplemental-review"
        qa_path = slot / "review.json"
        side_path = slot / "side.json"
        writer_ref = {"host": "codex", "agent_id": "supplemental-writer"}
        extra = "src/extra.py"
        git(self.root, "init", "-b", "main")
        git(self.root, "config", "user.name", "QA Fixture")
        git(self.root, "config", "user.email", "fixture@example.invalid")
        git(self.root, "add", "--", "src", "docs", "platforms")
        git(self.root, "commit", "-m", "fixture baseline")
        (self.root / extra).write_bytes(b"untracked supplemental bytes\n")
        self.assertEqual(b"?? src/extra.py\n", git(self.root, "status", "--porcelain=v1", "--", extra))
        files = {extra: records.digest((self.root / extra).read_bytes())}

        def reference(path):
            return {"path": str(path), "sha256": records.digest(records.read_record(path, root=self.root))}

        def register(path, value):
            path.write_text(json.dumps(value), encoding="utf-8")
            task_pool.register(self.root, pm, str(path), reference(path)["sha256"], None)

        # 两份登记原件保留独立身份；附加 Writer 的原领取、构建回执和输出都是本夹具可重读的字节。
        side = _builtin_standards_payload()
        side["request_id"] = request
        writer = side["tasks"][0]
        writer.update(id="extra", request_id=request, agent_alias="fixture-extra", owned_paths=[extra],
                      state="BUILD_VERIFIED", agent_ref=writer_ref, claim_basis_sha256="a" * 64,
                      claim_prior_state="DECLARED", goal="验证补充模块", input_contracts=["已确认的实现范围"],
                      output_contracts=["可运行的补充模块"], verification_commands=["build-and-smoke"],
                      acceptance_evidence=[])
        for document in writer["controlled_document_access"]["documents"]:
            document["applies_to"] = [extra]
        log = slot / "supplemental-build.log"
        log.write_bytes(b"fixture build output\n")
        receipt = slot / "supplemental-build.json"
        receipt.write_text(json.dumps({"schema_version": 1, "request_id": request, "task_id": writer["id"],
            "agent_ref": writer_ref, "revision": None, "claim_basis_sha256": writer["claim_basis_sha256"],
            "files": files, "checks": [{"command": writer["verification_commands"][0],
                                        "exit_code": 0, "output": reference(log)}]}), encoding="utf-8")
        writer["acceptance_evidence"].append("Build verification receipt: " + json.dumps(reference(receipt)))
        register(qa_path, source)
        register(side_path, side)

        def invoke(path, operation=None, *, success=True):
            command = [sys.executable, "-B", str(REPO / "lib/task_graph_cli.py")]
            if operation is None:
                command.extend(["task", "--task-id", "qa"])
            else:
                command.extend(["update", "--expect-sha256", reference(path)["sha256"], "--patch", "-"])
            result = subprocess.run([*command, "--root", str(self.root), "--input", str(path)], cwd=self.root,
                                    input=json.dumps({"tasks": {"qa": operation}}) if operation else None,
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(0 if success else 2, result.returncode, result.stdout + result.stderr)
            return json.loads(result.stdout) if success else result.stderr

        tip = head(self.root)
        full_patch = git(self.root, "diff", "--no-index", "--binary", "--no-ext-diff", "--no-textconv",
                         "--", os.devnull, extra, allowed=(1,))
        scope_ref = {"repositories": [{"path": ".", "base_revision": tip, "head_revision": tip,
                      "changed_paths": [extra], "diff_fingerprint": records.digest(full_patch)}]}
        invoke(qa_path, {"freeze_qa_scope": scope_ref})
        pack = invoke(qa_path)
        native = compare_target(pack["task"], {}, {"kind": "uncommitted", "repository": "."}, self.root)
        self.assertEqual("needs-evidence", native["status"])
        self.assertEqual([extra], native["observed"]["changed_paths"])
        proof, = pack["qa_supplemental_writers"]
        self.assertEqual((writer["id"], writer_ref, None, files, reference(side_path)),
                         (proof["task_id"], proof["agent_ref"], proof["revision"], proof["files"], proof["record"]))
        self.assertIn(reference(receipt), proof["evidence"])
        self.assertIn(reference(log), proof["evidence"])
        self.assertEqual([], pack["task"]["owned_paths"])
        self.assertEqual(source["tasks"][2]["agent_ref"], pack["task"]["agent_ref"])
        clone_path = area / "unregistered-copy.json"
        clone_path.write_bytes(records.read_record(qa_path, root=self.root))
        invoke(clone_path, success=False)

        pack_path = slot / "supplemental-review-pack.json"
        handoff_path = slot / "supplemental-review-handoff.json"
        pack_path.write_text(json.dumps(pack), encoding="utf-8")
        handoff_path.write_text(json.dumps(handoff(pack, pack_path.read_bytes())), encoding="utf-8")
        accept = {"accept_request": {"task_pack": reference(pack_path), "handoff": reference(handoff_path)}}
        original = records.read_record(qa_path, root=self.root)
        for target in (log, receipt, self.root / extra):
            with self.subTest(replaced=target.name):
                before = target.read_bytes()
                target.write_bytes(before + b"changed")
                invoke(qa_path, accept, success=False)
                self.assertEqual(original, records.read_record(qa_path, root=self.root))
                target.write_bytes(before)
        invoke(qa_path, accept)
        accepted = records.decode(records.read_record(qa_path, root=self.root))
        self.assertTrue(foundation_qa.current_request_receipt(accepted, accepted["tasks"][2], root=self.root,
                                                             record_path=qa_path))

    def test_ordinary_required_prototype_uses_page_dependency_fingerprint(self):
        from tests.prototype.test_prototype_workspace import PROTOTYPE_RELATIVE, write_valid_project

        self.root = write_valid_project(self.root).resolve()
        source, page = required_prototype_graph(self.root, "c" * 64)
        fingerprint = page["dependency_fingerprint"]
        prototype = PROTOTYPE_RELATIVE.as_posix()
        started = self.start(self.freeze(source, ["src/foundation.py", "src/feature.py", page["path"]]))
        _, _, refs = self.evidence(started, "ordinary-required-prototype")
        self.assertNotEqual(fingerprint, records.file_digest(self.root, page["path"]))
        self.assertEqual("QA_PASSED", self.update(started, "qa", {"accept_request": refs})["tasks"][2]["state"])
        css = self.root / prototype / "prototype.css"
        css.write_bytes(css.read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "prototype dependency fingerprint is stale"):
            self.update(started, "qa", {"accept_request": refs})

    def test_foundation_with_required_page_rechecks_dependency_digest_at_both_checkpoints(self):
        """基础设施本身采用已批准原型时，要用页面依赖摘要完成两个检查点。"""
        from tests.prototype.test_prototype_workspace import write_valid_project
        self.root = write_valid_project(self.root).resolve()
        source, page = required_prototype_graph(self.root, "f" * 64)
        source["tasks"][2]["foundation_task_id"] = "feature"
        started = self.start(source)
        stage, _, stage_refs = self.evidence(started, "adopted-stage")
        self.assertEqual("foundation", stage["qa_checkpoint"]["kind"])
        self.assertNotEqual(page["dependency_fingerprint"], records.file_digest(self.root, page["path"]))
        passed = self.update(started, "qa", {"accept_foundation": stage_refs})
        final = self.start(passed)
        final_pack, _, final_refs = self.evidence(final, "adopted-final")
        self.assertEqual("request", final_pack["qa_checkpoint"]["kind"])
        accepted = self.update(final, "qa", {"accept_request": final_refs})
        self.assertTrue(foundation_qa.current_request_receipt(accepted, accepted["tasks"][2], root=self.root))
        css = (self.root / page["path"]).parent / "prototype.css"
        css.write_bytes(css.read_bytes() + b"\n")
        self.assertFalse(foundation_qa.valid_receipt(accepted, accepted["tasks"][2], root=self.root))
        self.assertFalse(foundation_qa.current_request_receipt(accepted, accepted["tasks"][2], root=self.root))
        with self.assertRaisesRegex(ValueError, "prototype dependency fingerprint is stale"):
            self.update(started, "qa", {"accept_foundation": stage_refs})

    def test_isolated_foundation_uses_approved_page_and_replays_targeted_plan_after_qa(self):
        """主树保留旧样式，当前设计、采用者和组合候选均带真实获准页面；最终投影保留两套回执。"""
        from lib.delivery.worktree_cli import create, git, head, scope
        from tests.prototype.test_prototype_workspace import write_valid_project
        outside = self.root
        self.root = write_valid_project(outside).resolve()
        self.enterContext(working_root(self.root))
        (self.root / "project.yaml").write_bytes((REPO / "project.yaml").read_bytes())
        source, page = required_prototype_graph(self.root, "f" * 64)
        foundation, feature, qa, designer = source["tasks"]
        qa["foundation_task_id"] = feature["id"]
        name = "docs/plans/checkout.md"
        plan = self.root / name
        plan.parent.mkdir()
        plan.write_text("# 结算\n- 主题 ID: checkout\n- 阶段: active\n- 模块: checkout\n- 任务等级: Full\n- 已验收版本: v1\n"
                        "## 需求与验收\n保留输入。\n## 验收结果与当前已交付行为\n已有行为。\n"
                        "## 批准依据与必要证据\n- 批准依据: 用户已确认\n- 验收证据: 首次交付\n")
        feature["controlled_document_access"]["documents"].append({
            "path": name, "mode": "targeted", "sections_or_queries": ["需求与验收"], "reason": "核对结算范围",
            "content_fingerprint": records.digest(plan.read_bytes()), "applies_to": feature["owned_paths"], "rule_ids": []})
        css = str(Path(page["path"]).parent / "prototype.css")
        approved_css = (self.root / css).read_bytes()
        (self.root / css).write_bytes(approved_css + b"/* original main */")
        git(self.root, "init", "-b", "main")
        git(self.root, "config", "user.name", "Isolated Fixture")
        git(self.root, "config", "user.email", "fixture@example.invalid")
        git(self.root, "add", "project.yaml", "docs", "src", "platforms")
        git(self.root, "commit", "-m", "project baseline")
        base = head(self.root)
        create(self.root, outside / "foundation", base)
        foundation["execution_workspace"] = {"root": str(outside / "foundation"), "base_revision": base, "head_revision": base}
        design_root = outside / "prototype"
        create(self.root, design_root, base)
        (design_root / css).write_bytes(approved_css)
        designer["owned_paths"].append(css)
        git(design_root, "add", css)
        git(design_root, "commit", "-m", "approve new styles with page")
        design_head = head(design_root)
        designer["execution_workspace"] = {"root": str(design_root), "base_revision": base, "head_revision": design_head}
        feature_root = outside / "feature"
        create(self.root, feature_root, design_head)
        (feature_root / "src/feature.py").write_text("validated = True")
        git(feature_root, "add", "src/feature.py")
        git(feature_root, "commit", "-m", "deliver approved feature")
        tip = head(feature_root)
        feature["execution_workspace"] = {"root": str(feature_root), "base_revision": design_head, "head_revision": tip}
        integration = outside / "candidate"
        create(self.root, integration, tip)
        source["worktree_integrations"] = {source["request_id"]: {"root": str(integration), "target_branch": "main",
            "target_base": base, "head_revision": tip, "verification": [{"command": "fixture-smoke", "log_ref": "fixture:smoke",
            "exit_code": 0, "head_revision": tip}]}}
        current = self.start(source)
        for kind in ("foundation", "request"):
            pack, _, refs = self.evidence(current, "isolated-" + kind)
            body = Path(refs["task_pack"]["path"]).read_bytes()
            result = json.dumps(handoff(pack, body, scope_ref={"repositories": [scope(self.root, base, tip)]})).encode()
            Path(refs["handoff"]["path"]).write_bytes(result)
            refs["handoff"]["sha256"] = records.digest(result)
            current = self.update(current, "qa", {"accept_" + kind: refs})
            if kind == "foundation":
                current = self.start(current)
        self.assertTrue(foundation_qa.current_request_receipt(current, current["tasks"][2], root=self.root))
        changed_root = copy.deepcopy(current)
        changed_root["tasks"][1]["execution_workspace"]["root"] = str(outside)
        self.assertFalse(foundation_qa.valid_receipt(changed_root, changed_root["tasks"][2], root=self.root))
        (integration / css).write_bytes(approved_css + b"/* post-review drift */")
        self.assertFalse(foundation_qa.valid_receipt(current, current["tasks"][2], root=self.root))
        (integration / css).write_bytes(approved_css)
        reviewed = outside / "reviewed-checkout.md"
        reviewed.write_bytes((integration / name).read_bytes())
        (integration / name).write_text(reviewed.read_text().replace("已有行为。", "设置通过验收。\n\n已有行为。")
                                      .replace("首次交付", "首次交付 " + refs["handoff"]["sha256"]))
        git(integration, "add", name)
        git(integration, "commit", "-m", "record accepted behavior")
        registration = {"adapter": "project.yaml", "head_revision": head(integration), "documents": [{
            "path": name, "reviewed": {"path": str(reviewed), "sha256": records.digest(reviewed.read_bytes())},
            "projected_sha256": records.digest((integration / name).read_bytes())}]}
        projected = self.update(current, "qa", {"record_qa_projection": registration})
        self.assertEqual(current["tasks"][2]["foundation_receipt"], projected["tasks"][2]["foundation_receipt"])
        self.assertEqual(current["tasks"][2]["request_receipt"], projected["tasks"][2]["request_receipt"])
        self.assertTrue(foundation_qa.current_request_receipt(projected, projected["tasks"][2], root=self.root))

    def test_foundation_unblocks_original_deadlock_without_releasing_feature_early(self):
        from lib.harness.task_graph.model import qa_ready
        from lib.harness.task_graph.cli import _tasks
        self.assertFalse(qa_ready(_tasks(self.source), self.source["request_id"]))
        self.assertTrue(qa_ready(_tasks(self.source), self.source["request_id"], writer_ids={"foundation"}))
        self.assertTrue(_execute("qa-ready", self.source)["qa_ready"])
        self.assertNotIn("feature", _execute("ready", self.source)["ready"])
        started = self.start(self.source)
        self.assertNotIn("feature", _execute("ready", started)["ready"])
        failed = self.update(started, "qa", {"set": {"state": "FAILED"}})
        self.assertNotIn("feature", _execute("ready", failed)["ready"])
        with self.assertRaisesRegex(ValueError, "accept_request"):
            self.update(started, "qa", {"set": {"state": "QA_PASSED"}})
        with self.assertRaisesRegex(ValueError, "protected"):
            self.update(started, "qa", {"set": {"foundation_receipt": {}}})

    def test_two_checkpoints_keep_one_node_and_original_reviewer(self):
        passed = self.passed_foundation()
        qa = passed["tasks"][2]
        self.assertEqual("DECLARED", qa["state"])
        self.assertEqual("original-reviewer", qa["agent_ref"]["agent_id"])
        self.assertNotIn("agent_retired", qa)
        self.assertIn("feature", _execute("ready", passed)["ready"])
        self.assertFalse(_execute("qa-ready", passed)["qa_ready"])
        with self.assertRaisesRegex(ValueError, "QA barrier"):
            self.start(passed)
        completed = self.update(passed, "feature", {"set": {"state": "BUILD_VERIFIED"}})
        final = self.start(completed)
        with self.assertRaisesRegex(ValueError, "current checkpoint"):
            self.update(final, "qa", {"accept_request": {field: qa["foundation_receipt"][field] for field in ("task_pack", "handoff")}})
        pack, _, refs = self.evidence(final, "final")
        self.assertEqual({"kind": "request", "writer_ids": ["feature", "foundation"]}, pack["qa_checkpoint"])
        self.assertEqual(2, len(pack["reviewed_ui_changes"]))
        accepted = self.update(final, "qa", {"accept_request": refs})
        self.assertEqual("QA_PASSED", accepted["tasks"][2]["state"])
        self.assertEqual(3, len(accepted["tasks"]))
        self.assertEqual(qa["agent_ref"], accepted["tasks"][2]["agent_ref"])
        reopened = self.update(accepted, "foundation", {"append": {"acceptance_evidence": ["build:foundation-recheck"]}})
        self.assertEqual("DECLARED", reopened["tasks"][2]["state"])
        self.assertNotIn("foundation_receipt", reopened["tasks"][2])
        self.assertNotIn("request_receipt", reopened["tasks"][2])

    def test_final_foundation_solution_change_preserves_stage_and_blocks_dependents(self):
        """先拿到两个真实回执，再改变功能方案，主动更新和直接读取都须失效。"""
        from lib.harness.task_graph.solution_confirmation import bind_decisions
        from lib.harness.task_graph.cli import _verify_solution_scope
        for writer in self.source["tasks"][:2]:
            writer["solution_decisions"] = [{"id": "retry", "content": "用户手动重试"}]
            bind_decisions(writer)
        gate = self.source["tasks"][0]["gates"][-1]
        self.source["approved_gates"].append(gate)
        self.source["solution_approval_sources"] = {gate: "fixture:explicit-reply"}
        stage = self.start(self.source)
        stage_pack, _, refs = self.evidence(stage)
        row = stage_pack["reviewed_solution_decisions"][0]
        self.assertEqual(["foundation"], row["writer_ids"])
        self.assertEqual("fixture:explicit-reply", row["source_ref"])
        passed = self.update(stage, "qa", {"accept_foundation": refs})
        completed = self.update(passed, "feature", {"set": {"state": "BUILD_VERIFIED"}})
        final = self.start(completed)
        pack, _, refs = self.evidence(final, "final-solution")
        self.assertEqual([{**row, "writer_ids": ["feature", "foundation"]}], pack["reviewed_solution_decisions"])
        _verify_solution_scope(pack, final)
        dropped = copy.deepcopy(pack)
        del dropped["reviewed_solution_decisions"]
        with self.assertRaisesRegex(ValueError, "authoritative"):
            _verify_solution_scope(dropped, final)
        accepted = self.update(final, "qa", {"accept_request": refs})
        qa = accepted["tasks"][2]
        self.assertTrue(foundation_qa.current_request_receipt(accepted, qa))
        qa["blocks"] = ["after"]
        accepted["tasks"].append(v2_task({"id": "after", "request_id": "other", "task_type": "read_only",
            "state": "DECLARED", "depends_on": ["qa"], "blocks": [], "gates": [], "owned_paths": [],
            "semantic_locks": []}))
        self.assertIn("after", _execute("ready", accepted)["ready"])
        (self.root / "src/feature.py").write_text("feature-v2")
        self.assertFalse(foundation_qa.current_request_receipt(accepted, qa))
        self.assertNotIn("after", _execute("ready", accepted)["ready"])
        changed = self.update(accepted, "feature", {"set": {"state": "DECLARED", "solution_decisions": [
            {"id": "fallback", "content": "返回账号登录"}]}})
        self.assertEqual("DECLARED", changed["tasks"][2]["state"])
        self.assertNotIn("request_receipt", changed["tasks"][2])
        self.assertEqual(qa["foundation_receipt"], changed["tasks"][2]["foundation_receipt"])
        self.assertFalse(_execute("qa-ready", changed)["qa_ready"])
        self.assertNotIn("after", _execute("ready", changed)["ready"])

    def test_index_only_uses_unchanged_accepted_qa_authority(self):
        from lib.harness.settlement.closeout import full_qa_blocker
        from tests.harness.dispatch.test_document_projection import decision
        source = self.ordinary_source()
        (self.root / "project.yaml").write_bytes((REPO / "project.yaml").read_bytes())
        topic = "docs/plans/orders.md"
        plan = self.root / topic
        plan.parent.mkdir(exist_ok=True)
        accepted = (REPO / "templates/docs/PLAN.md").read_text().replace("已验收版本: `none`", "已验收版本: `v1`")
        plan.write_text(accepted + "\n## 批准依据与必要证据\n\n- 批准依据: 原需求\n- 验收证据: 原始订单验收\n")
        sha = records.digest(plan.read_bytes())
        index = self.root / "docs/PROJECT.md"
        reviewed = self.root / "index-before.md"
        index.write_text("# Project\n")
        reviewed.write_bytes(index.read_bytes())
        writer = source["tasks"][0]
        writer["controlled_document_projection"] = decision(index=True)
        writer["controlled_document_access"]["documents"].append({
            "path": topic, "mode": "targeted", "reason": "核对已验收订单主题",
            "sections_or_queries": ["需求与验收"], "content_fingerprint": sha,
            "applies_to": writer["owned_paths"], "rule_ids": []})
        active = self.start(self.freeze(source))
        _, _, refs = self.evidence(active, "index")
        graph = self.update(active, "qa", {"accept_request": refs})
        self.assertEqual("required_plan_projection_pending", full_qa_blocker(self.root, graph, graph["tasks"][2]))

        def project(line):
            index.write_text("# Project\n\n" + line + "\n")
            return self.update(graph, "qa", {"record_qa_projection": {
                "adapter": "project.yaml", "documents": [{"path": "docs/PROJECT.md",
                    "reviewed": {"path": str(reviewed), "sha256": records.digest(reviewed.read_bytes())},
                    "projected_sha256": records.digest(index.read_bytes())}]}})

        for line in ("扩大权限", "- [other](plans/other.md)", "- [orders](plans/orders.md)\n未审内容"):
            with self.assertRaisesRegex(ValueError, "verified plan"):
                project(line)
        result = project("- [orders](plans/orders.md)")
        self.assertIsNone(full_qa_blocker(self.root, result, result["tasks"][2]))
        self.assertEqual(sha, records.digest(plan.read_bytes()))
        plan.write_text(accepted)
        with self.assertRaisesRegex(ValueError, "verified plan"):
            project("- [orders](plans/orders.md)")

    def test_pm_projection_replays_ordinary_receipt_and_rejects_contract_edits(self):
        self.check_plan_projection(staged=False, adopted=True)

    def test_staged_pm_projection_replays_same_document_as_qa_authority(self):
        self.check_plan_projection(staged=True, adopted=True)

    def test_staged_pm_only_plan_uses_git_object_from_accepted_final_pack(self):
        self.check_plan_projection(staged=True, adopted=False)

    def check_plan_projection(self, *, staged, adopted):
        """对同一原主题执行真实单树收口，包括阶段/最终受审权威和完全 PM 专有的 Git 计划。"""
        from lib.delivery.worktree_cli import git, head
        name = "docs/plans/topic.md"
        plan = self.root / name
        plan.parent.mkdir(exist_ok=True)
        template = (REPO / "templates/docs/PLAN.md").read_text()
        # 沿用实际模板的生命周期字段和受审章节。在提交前放入夹具自己的具体权限规则，
        # 使两种篡改都能改变本次审查的业务内容，且不依赖模板里给作者的写作提示。
        reviewed_rule = "只有项目管理员可以修改设置。"
        changed_rule = "所有项目成员都可以修改设置。"
        heading = "## 需求与验收\n"
        self.assertEqual(1, template.count(heading))
        reviewed = template.replace(heading, f"{heading}\n{reviewed_rule}\n", 1)
        plan.write_text(reviewed)
        (self.root / "project.yaml").write_bytes((REPO / "project.yaml").read_bytes())
        git(self.root, "init", "-b", "main")
        git(self.root, "config", "user.name", "Projection Fixture")
        git(self.root, "config", "user.email", "fixture@example.invalid")
        git(self.root, "add", name, "project.yaml")
        git(self.root, "commit", "-m", "existing PM plan")
        self.base_revision = head(self.root)
        source = self.source if staged else self.ordinary_source()
        source["requirements_fingerprint"] = "a" * 64
        if adopted:
            for writer in source["tasks"][:2]:
                writer["controlled_document_access"]["documents"].append({
                    "path": name, "mode": "targeted", "reason": "核对受审主题的当前需求",
                    "sections_or_queries": ["需求与验收"], "content_fingerprint": records.digest(plan.read_bytes()),
                    "applies_to": writer["owned_paths"], "rule_ids": []})
        if staged:
            stage = self.start(source)
            _, _, original_stage = self.evidence(stage, "projected-stage")
            passed = self.update(stage, "qa", {"accept_foundation": original_stage})
            started = self.start(self.update(passed, "feature", {"set": {"state": "BUILD_VERIFIED"}}))
        else:
            started = self.start(self.freeze(source, commit=True))
        _, _, refs = self.evidence(started, "projected")
        accepted = self.update(started, "qa", {"accept_request": refs})
        previous = self.root / "reviewed-plan.md"
        previous.write_text(reviewed)
        snapshot = {"path": str(previous), "sha256": records.digest(previous.read_bytes())}
        after = reviewed.replace("已验收版本: `none`", "已验收版本: `local-v1`").replace(
            template.split("## 验收结果与当前已交付行为\n\n")[1].split("\n")[0], "两项已交付行为经 QA 核实。")
        after += "\n## 批准依据与必要证据\n\n- 批准依据: requirements_approved@" + "a" * 64
        after += "\n- 验收证据: " + refs["handoff"]["sha256"] + "\n"
        def projection():
            entry = {"path": name, "reviewed": snapshot, "projected_sha256": records.digest(plan.read_bytes())}
            return {"record_qa_projection": {"adapter": "project.yaml", "documents": [entry]}}
        plan.write_text(after)
        updated = self.update(accepted, "qa", projection())
        self.assertEqual(accepted["tasks"][2]["request_receipt"], updated["tasks"][2]["request_receipt"])
        self.assertTrue(foundation_qa.current_request_receipt(updated, updated["tasks"][2]))
        if staged:
            self.assertEqual(accepted["tasks"][2]["foundation_receipt"], updated["tasks"][2]["foundation_receipt"])
            self.assertTrue(foundation_qa.valid_receipt(updated, updated["tasks"][2]))
        tampered_after = after.replace(reviewed_rule, changed_rule, 1)
        self.assertNotEqual(after, tampered_after)
        plan.write_text(tampered_after)
        self.assertFalse(foundation_qa.current_request_receipt(updated, updated["tasks"][2]))
        with self.assertRaisesRegex(ValueError, "changed reviewed"):
            self.update(accepted, "qa", projection())
        # 即便攻击者使伪造前像与伪造后像业务文字相同、并自行重填两份字节 SHA，
        # 原图实际采用的文档或原提交仍须匹配；文档差异合法本身不能代替此前审查。
        tampered_before = reviewed.replace(reviewed_rule, changed_rule, 1)
        self.assertNotEqual(reviewed, tampered_before)
        previous.write_text(tampered_before)
        snapshot["sha256"] = records.digest(previous.read_bytes())
        with self.assertRaises(ValueError):
            self.update(accepted, "qa", projection())

    def test_untracked_pm_plan_can_be_bound_without_writer_permission(self):
        self.check_untracked_pm_plan(staged=False)

    def test_untracked_pm_plan_can_be_frozen_at_final_foundation_checkpoint(self):
        self.check_untracked_pm_plan(staged=True)

    def check_untracked_pm_plan(self, *, staged):
        """非提交中的 PM 草稿先在已有冻结步骤取前像，受审业务范围和所有权保持各自来源。"""
        from types import SimpleNamespace
        from lib.harness.settlement.closeout import accepted as closeout_status

        plan = self.root / "docs/plans/untracked.md"
        plan.parent.mkdir()
        historical = "历史发布记录保留 [已退役证据](missing-archive.md) 和摘要 " + "f" * 64
        plan.write_text((REPO / "templates/docs/PLAN.md").read_text()
                        .replace("## 需求与验收\n", "## 需求与验收\n\n" + historical + "\n"))
        (self.root / "project.yaml").write_bytes((REPO / "project.yaml").read_bytes())
        original = plan.read_bytes()
        source = self.source if staged else self.ordinary_source()
        source["requirements_fingerprint"] = "a" * 64
        if staged:
            stage = self.start(source)
            _, _, refs = self.evidence(stage, "pre-baseline-stage")
            passed = self.update(stage, "qa", {"accept_foundation": refs})
            source = self.update(passed, "feature", {"set": {"state": "BUILD_VERIFIED"}})
        frozen = self.freeze(source)
        name = str(plan.relative_to(self.root))
        fixed = frozen["tasks"][2]["qa_scope_ref"]
        frozen = self.update(frozen, "qa", {"freeze_qa_scope": {"scope_ref": fixed, "projection_paths": [name]}})
        self.assertEqual({name: records.digest(original)}, frozen["tasks"][2]["qa_projection_baselines"])
        self.assertNotIn(name, fixed["repositories"][0]["changed_paths"])
        self.assertTrue(all(name not in task["owned_paths"] for task in frozen["tasks"]))
        active = self.start(frozen)
        _, _, refs = self.evidence(active, "first-pm-baseline")
        def closeout(graph):
            snapshot = SimpleNamespace(source=graph, external_occupancy=False)
            return closeout_status(self.root, [(snapshot, task) for task in graph["tasks"]])

        plan.write_text("未验收的内容替换")
        with self.assertRaisesRegex(ValueError, "baseline changed"):
            self.update(active, "qa", {"accept_request": refs})
        plan.write_bytes(original)
        accepted = self.update(active, "qa", {"accept_request": refs})
        self.assertTrue(foundation_qa.current_request_receipt(accepted, accepted["tasks"][2]))
        with self.subTest("closeout must wait for selected plan"):
            self.assertEqual("required_plan_projection_pending", closeout(accepted))
        before = self.root / "untracked-original.md"
        before.write_bytes(original)
        delivered = original.decode().replace("已验收版本: `none`", "已验收版本: `v1`")
        placeholder = delivered.split("## 验收结果与当前已交付行为\n\n")[1].split("\n")[0]
        delivered = delivered.replace(placeholder, "已验证失败后可重试。")
        delivered += "\n## 批准依据与必要证据\n\n- 批准依据: requirements_approved@" + "a" * 64
        delivered += "\n- 验收证据: " + refs["handoff"]["sha256"]
        proof = self.root / "docs/proof.md"
        artifact = self.root / "docs/release.sql"
        artifact.write_bytes(b"current bytes\n")
        current_sha = records.digest(artifact.read_bytes())
        def projection(graph, evidence):
            plan.write_text(f"{delivered} {evidence}\n")
            entry = {"path": name, "reviewed": {"path": str(before), "sha256": records.digest(original)},
                     "projected_sha256": records.digest(plan.read_bytes())}
            return self.update(graph, "qa", {"record_qa_projection": {
                "adapter": "project.yaml", "documents": [entry]}})

        proof.write_text(f"[本轮 SQL](release.sql) SHA256={current_sha}\n")
        with self.assertRaisesRegex(ValueError, "accepted request"):
            projection(active, "[证据](../proof.md)")
        for declaration, expected in (
            ("[SQL](/tmp/release.sql)", "proof.md:1.*相对"),
            ("[SQL](missing.sql)", "proof.md:1.*目标不存在"),
            ("[SQL][evidence]\n\n[evidence]: missing.sql", "proof.md:1.*目标不存在"),
            ("[SQL](release.sql) SHA256=" + records.digest(b"old bytes"), "proof.md:1.*SHA256"),
        ):
            with self.subTest(expected=expected):
                proof.write_text(declaration + "\n")
                with self.assertRaisesRegex(ValueError, expected):
                    projection(accepted, "[证据](../proof.md)")
        proof.write_text(f"[本轮 SQL](release.sql) SHA256={current_sha}\n")
        updated = projection(accepted, "[证据](../proof.md)")
        self.assertTrue(foundation_qa.current_request_receipt(updated, updated["tasks"][2]))
        self.assertEqual(accepted["tasks"][2]["request_receipt"], updated["tasks"][2]["request_receipt"])
        self.assertIn(historical, plan.read_text())
        self.assertIsNone(closeout(updated))
        artifact.write_bytes(b"changed since projection\n")
        self.assertFalse(foundation_qa.current_request_receipt(updated, updated["tasks"][2]))

    def test_old_wrong_and_failed_handoff_cannot_release_features(self):
        started = self.start(self.source)
        pack, result, refs = self.evidence(started)
        for change in ("fail", "identity", "scope", "byte"):
            payload, references = copy.deepcopy(result), copy.deepcopy(refs)
            if change == "fail":
                payload["audit_result"] = "FAIL"
            elif change == "identity":
                payload["handoff_ref"]["agent_ref"]["agent_id"] = "other"
            elif change == "scope":
                references["task_pack"]["sha256"] = "a" * 64
            else:
                payload["handoff_ref"]["task_pack_sha256"] = "b" * 64
            body = json.dumps(payload).encode()
            path = self.root / f"wrong-{change}.json"
            path.write_bytes(body)
            references["handoff"] = {"path": str(path), "sha256": records.digest(body)}
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.update(started, "qa", {"accept_foundation": references})
        (self.root / "src/foundation.py").write_text("edited-after-pack")
        with self.assertRaisesRegex(ValueError, "current checkpoint"):
            self.update(started, "qa", {"accept_foundation": refs})

    def test_checkpoint_scope_rejects_omitted_ui_mixed_phase_and_wrong_id(self):
        started = self.start(self.source)
        pack = export_task_pack(started, "qa")
        self.assertEqual(["foundation"], pack["qa_checkpoint"]["writer_ids"])
        _verify_ui_scope(pack, started)
        for kind in ("missing-ui", "mixed", "wrong-id"):
            invalid = copy.deepcopy(pack)
            if kind == "missing-ui":
                invalid["reviewed_ui_changes"] = []
            elif kind == "mixed":
                invalid["qa_checkpoint"]["kind"] = "request"
            else:
                invalid["qa_checkpoint"]["writer_ids"] = ["feature"]
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                _verify_ui_scope(invalid, started)
        for reference in ("feature-does-not-exist", "qa"):
            invalid = copy.deepcopy(self.source)
            invalid["tasks"][2]["foundation_task_id"] = reference
            with self.assertRaises(ValueError):
                _execute("validate", invalid)

    def test_foundation_rework_and_evidence_change_invalidate_but_feature_does_not(self):
        passed = self.passed_foundation()
        original = passed["tasks"][2]["foundation_receipt"]["checkpoint_fingerprint"]
        changed = self.update(passed, "feature", {"append": {"acceptance_evidence": ["build:new-feature"]}})
        (self.root / "src/feature.py").write_text("unrelated feature edit")
        self.assertEqual(original, foundation_qa.fingerprint(changed, changed["tasks"][2]))
        self.assertIn("feature", _execute("ready", changed)["ready"])
        for operation in ({"set": {"state": "RUNNING"}}, {"append": {"acceptance_evidence": ["build:changed-foundation"]}}):
            rework = self.update(passed, "foundation", operation)
            self.assertNotIn("foundation_receipt", rework["tasks"][2])
            self.assertNotIn("feature", _execute("ready", rework)["ready"])
        (self.root / "src/foundation.py").write_text("foundation-v2")
        self.assertNotIn("feature", _execute("ready", passed)["ready"])

    def test_receipt_file_and_authority_replacement_invalidate(self):
        passed = self.passed_foundation()
        receipt = passed["tasks"][2]["foundation_receipt"]
        evidence = Path(receipt["handoff"]["path"])
        old = evidence.read_bytes()
        evidence.write_bytes(old + b" ")
        self.assertNotIn("feature", _execute("ready", passed)["ready"])
        evidence.write_bytes(old)
        (self.root / "docs/ui.md").write_text("new authority")
        self.assertNotIn("feature", _execute("ready", passed)["ready"])

    def test_worktree_stage_and_final_require_current_integration_evidence(self):
        source = copy.deepcopy(self.source)
        for task in source["tasks"][:2]:
            task["execution_workspace"] = {"root": str(self.root / task["id"]), "base_revision": "a" * 40,
                                            "head_revision": "b" * 40 if task["state"] == "BUILD_VERIFIED" else None}
        record = {"root": str(self.root / "integration"), "target_branch": "main", "target_base": "a" * 40,
                  "head_revision": "c" * 40, "verification": []}
        source["worktree_integrations"] = {source["request_id"]: record}
        self.assertFalse(_execute("qa-ready", source)["qa_ready"])
        record["verification"] = [{"command": "integration-smoke", "exit_code": 0, "log_ref": "logs/integration",
                                    "head_revision": "c" * 40}]
        self.assertTrue(_execute("qa-ready", source)["qa_ready"])
        record["head_revision"] = "d" * 40
        self.assertFalse(_execute("qa-ready", source)["qa_ready"])
        record["verification"][0]["head_revision"] = "d" * 40
        for directory in (self.root / "foundation", self.root / "integration"):
            (directory / "src").mkdir(parents=True)
            (directory / "src/foundation.py").write_text("foundation-v1")
            (directory / "docs").mkdir()
            (directory / "docs/ui.md").write_bytes((self.root / "docs/ui.md").read_bytes())
        started = self.start(source)
        _, _, refs = self.evidence(started, "worktree-stage")
        passed = self.update(started, "qa", {"accept_foundation": refs})
        stage_fingerprint = passed["tasks"][2]["foundation_receipt"]["checkpoint_fingerprint"]
        # 正常feature集成推进只改全局HEAD，不应废弃基础设施内容相同的阶段回执。
        passed["worktree_integrations"][source["request_id"]]["head_revision"] = "e" * 40
        self.assertEqual(stage_fingerprint, foundation_qa.fingerprint(passed, passed["tasks"][2]))
        passed["tasks"][1]["state"] = "BUILD_VERIFIED"
        passed["tasks"][1]["execution_workspace"]["head_revision"] = "f" * 40
        self.assertFalse(_execute("qa-ready", passed)["qa_ready"])
        passed["worktree_integrations"][source["request_id"]]["verification"][0]["head_revision"] = "e" * 40
        self.assertTrue(_execute("qa-ready", passed)["qa_ready"])
        # 组合候选错误改动Foundation本身则必须撤回阶段放行，不受全局HEAD豁免。
        (self.root / "integration/src/foundation.py").write_text("wrong combined foundation")
        self.assertFalse(foundation_qa.valid_receipt(passed, passed["tasks"][2]))


    def test_delivered_staged_receipts_survive_worktree_cleanup_only_with_original_evidence(self):
        """清理后只认真实合并、原合同和两份回执；尚未合并或替换阶段原档均不得放行。"""
        from lib.delivery.worktree_cli import create, git, head, scope
        git(self.root, "init", "-b", "main")
        git(self.root, "config", "user.name", "Foundation Fixture")
        git(self.root, "config", "user.email", "fixture@example.invalid")
        git(self.root, "add", "src", "docs", "platforms")
        git(self.root, "commit", "-m", "fixture baseline")
        base = head(self.root)
        checkout = tempfile.TemporaryDirectory(prefix="foundation-worktrees-")
        self.addCleanup(checkout.cleanup)
        outside = Path(checkout.name).resolve()
        integration = outside / "candidate"
        create(self.root, integration, base)
        source = copy.deepcopy(self.source)
        for writer in source["tasks"][:2]:
            path = outside / writer["id"]
            create(self.root, path, base)
            relative = writer["owned_paths"][0]
            (path / relative).write_text("verified-" + writer["id"])
            git(path, "add", relative)
            git(path, "commit", "-m", writer["id"])
            git(integration, "merge", "--no-edit", head(path))
            writer["execution_workspace"] = {"root": str(path), "base_revision": base,
                "head_revision": head(path) if writer["state"] == "BUILD_VERIFIED" else None}
        tip = head(integration)
        source["worktree_integrations"] = {source["request_id"]: {"root": str(integration), "target_base": base,
            "target_branch": "main", "head_revision": tip, "verification": [{"head_revision": tip,
            "command": "fixture-smoke", "log_ref": "fixture:probe", "exit_code": 0}]}}
        active = self.start(source)
        _, _, stage_refs = self.evidence(active, "real-stage")
        passed = self.update(active, "qa", {"accept_foundation": stage_refs})
        passed["tasks"][1]["execution_workspace"]["head_revision"] = head(outside / "feature")
        passed["tasks"][1]["state"] = "BUILD_VERIFIED"
        final = self.start(passed)
        pack, _, refs = self.evidence(final, "real-final")
        body = Path(refs["task_pack"]["path"]).read_bytes()
        result = json.dumps(handoff(pack, body, scope_ref={"repositories": [scope(self.root, base, tip)]})).encode()
        Path(refs["handoff"]["path"]).write_bytes(result)
        refs["handoff"]["sha256"] = records.digest(result)
        accepted = self.update(final, "qa", {"accept_request": refs})
        qa = accepted["tasks"][2]
        for path in (integration, outside / "feature", outside / "foundation"):
            git(self.root, "worktree", "remove", str(path))
        self.assertFalse(foundation_qa.valid_receipt(accepted, qa))
        git(self.root, "merge", "--ff-only", tip)
        self.assertTrue(foundation_qa.current_request_receipt(accepted, qa))
        self.assertTrue(foundation_qa.valid_receipt(accepted, qa))
        refreshed = records.update(accepted, {"capacity": 3}, self.root, _execute)
        self.assertEqual(qa, refreshed["tasks"][2])
        Path(stage_refs["handoff"]["path"]).write_text("retired evidence")
        self.assertFalse(foundation_qa.current_request_receipt(accepted, qa))

    def test_receipt_publication_rechecks_independent_bytes(self):
        started = self.start(self.source)
        _, _, refs = self.evidence(started)
        passed = self.update(started, "qa", {"accept_foundation": refs})
        target = self.root / "graph.json"
        before = json.dumps(started).encode()
        target.write_bytes(before)
        after = json.dumps(passed).encode()
        records.publish(target, after, records.digest(before))
        self.assertEqual(passed, records.decode(target.read_bytes()))
        target.write_bytes(before)
        Path(refs["handoff"]["path"]).write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "unchanged independent"):
            records.publish(target, after, records.digest(before))

    def test_readonly_release_verification_requires_current_receipt_and_exact_git_scope(self):
        from lib.harness.dispatch import task_pool

        passed = self.passed_foundation()
        final = self.start(self.update(passed, "feature", {"set": {"state": "BUILD_VERIFIED"}}))
        _, handoff_value, refs = self.evidence(final, "release")
        accepted = self.update(final, "qa", {"accept_request": refs})
        scratch = Path(records.scratch_workspace(self.root, final["request_id"])["scratch_dir"])
        graph = scratch / "release-graph.json"
        graph.write_text(json.dumps(accepted))
        graph_bytes = graph.read_bytes()
        registered = task_pool.register(self.root, "codex:release-verification", str(graph),
                                        records.digest(graph_bytes), None)
        self.assertNotEqual(str(graph), registered["storage_path"])
        frozen = handoff_value["review_method"]["scope_ref"]
        proof = Path(refs["handoff"]["path"])
        proof_bytes = proof.read_bytes()
        entry = [sys.executable, "-B", str(REPO / "lib/delivery/qa_handoff_cli.py"), "verify-release",
                 "--record", str(graph), "--request-id", final["request_id"]]

        def verify(scope):
            result = subprocess.run(entry, cwd=self.root, input=json.dumps(scope), capture_output=True, text=True)
            self.assertEqual(graph_bytes, records.read_record(graph))
            return result.returncode, json.loads(result.stdout)

        self.assertEqual((0, {"status": "verified", "handoff_sha256": refs["handoff"]["sha256"]}), verify(frozen))
        self.assertEqual(proof_bytes, proof.read_bytes())
        shutil.rmtree(scratch)
        self.assertFalse(graph.exists())
        self.assertEqual((0, {"status": "verified", "handoff_sha256": refs["handoff"]["sha256"]}), verify(frozen))
        different = copy.deepcopy(frozen)
        different["repositories"][0]["head_revision"] = "f" * 40
        self.assertEqual((2, {"status": "rejected", "reason": "release_scope_mismatch"}), verify(different))
        proof.write_bytes(proof_bytes + b"\n")
        self.assertEqual((2, {"status": "rejected", "reason": "release_receipt_not_current"}), verify(frozen))
        self.assertEqual(proof_bytes + b"\n", proof.read_bytes())

    def test_foundation_receipt_after_current_scratch_is_removed(self):
        from lib.harness.dispatch import task_pool

        started = self.start(self.source)
        before = json.dumps(started).encode()
        expected = records.digest(before)
        pm = "codex:foundation-recovery"
        with tempfile.TemporaryDirectory(prefix="foundation-scratch-") as scratch, patch.object(tempfile, "tempdir", scratch):
            folder = Path(records.scratch_workspace(self.root, started["request_id"])["scratch_dir"])
            logical = folder / "original.json"
            logical.write_bytes(before)
            registered = task_pool.register(self.root, pm, str(logical), expected, None)
            self.assertNotEqual(str(logical), registered["storage_path"])
            shutil.rmtree(folder)
        self.assertFalse(logical.exists())

        _, _, sources = self.evidence(started)
        accepted = self.update(started, "qa", {"accept_foundation": sources})
        receipt = accepted["tasks"][2]["foundation_receipt"]
        changed = copy.deepcopy(accepted)
        changed["tasks"][2]["foundation_receipt"]["handoff"] = {
            "path": str(records.record_path(logical)), "sha256": expected,
        }
        with self.assertRaisesRegex(ValueError, "unchanged independent"):
            records.publish(logical, json.dumps(changed).encode(), expected, root=self.root)
        handoff_path = Path(sources["handoff"]["path"])
        handoff_bytes = handoff_path.read_bytes()
        handoff_path.unlink()
        with self.assertRaisesRegex(ValueError, "missing record"):
            records.publish(logical, json.dumps(accepted).encode(), expected, root=self.root)
        self.assertEqual(before, records.read_record(logical))
        handoff_path.write_bytes(handoff_bytes)
        records.publish(logical, json.dumps(accepted).encode(), expected, root=self.root,
                        task_update={"tasks": {"qa": {"accept_foundation": sources}}})
        saved = records.decode(records.read_record(logical))
        self.assertEqual(receipt, saved["tasks"][2]["foundation_receipt"])
        self.assertTrue(foundation_qa.valid_receipt(saved, saved["tasks"][2], root=self.root))

    def test_actual_cli_export_update_and_admission_preserve_stage_boundary(self):
        """跨真实进程跑现有入口，证明派发聚合不会在临时read_only投影中丢失阶段门禁。"""
        from lib.harness.dispatch import admission_cli as admission
        path = self.root / "graph.json"
        path.write_text(json.dumps(self.source))
        command = [sys.executable, "-B", str(REPO / "lib/task_graph_cli.py")]
        viewed = subprocess.run([*command, "qa-ready", "--input", str(path)], capture_output=True, text=True)
        self.assertEqual(0, viewed.returncode, viewed.stderr)
        self.assertTrue(json.loads(viewed.stdout)["qa_ready"])
        manifest = {"schema_version": 1, "project_root": str(self.root),
                    "records": [{"path": str(path), "sha256": records.digest(path.read_bytes()),
                    "execution_roots": {task["id"]: str(self.root) for task in self.source["tasks"]}}],
                    "capacity": {"configured_subagents": 4, "configured_writers": 3, "host_available_subagents": 4}}
        result = admission.admission("view", manifest)
        self.assertEqual(["qa"], [item["task_id"] for item in result["candidates"]])
        claimed = admission.admission("claim", manifest, result["candidates"][0])
        self.assertEqual("claimed", claimed["status"])
        current = records.decode(path.read_bytes())
        bound = self.update(current, "qa", {"set": {"agent_ref": {"host": "codex", "agent_id": "original-reviewer"}}})
        path.write_text(json.dumps(bound))
        exported = subprocess.run([*command, "task", "--input", str(path), "--task-id", "qa"],
                                  capture_output=True, text=True)
        self.assertEqual(0, exported.returncode, exported.stderr)
        self.assertEqual("foundation", json.loads(exported.stdout)["qa_checkpoint"]["kind"])
        _, _, refs = self.evidence(bound)
        patch = self.root / "patch.json"
        patch.write_text(json.dumps({"tasks": {"qa": {"accept_foundation": refs}}}))
        updated = subprocess.run([*command, "update", "--input", str(path), "--patch", str(patch),
                                   "--expect-sha256", records.digest(path.read_bytes()), "--root", str(self.root)],
                                  capture_output=True, text=True)
        self.assertEqual(0, updated.returncode, updated.stderr)
        manifest["records"][0]["sha256"] = records.digest(path.read_bytes())
        result = admission.admission("view", manifest)
        self.assertEqual(["feature"], [item["task_id"] for item in result["candidates"]])
