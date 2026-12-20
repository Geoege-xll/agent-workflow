"""用真实登记、交付 CAS 和只读记忆入口检查长期项目资料的边界。"""

from pathlib import Path
import json
import os
import sys
import tempfile
import unittest
from unittest import mock
from uuid import uuid4

from lib.harness.qa import document_policy
from tests.harness.dispatch import test_task_pool
from tests.harness.qa import test_foundation_qa
from tests.harness.task_graph.test_task_graph_init import ADAPTER


class DocumentPolicyTest(unittest.TestCase):
    def setUp(self):
        app = self.app = test_task_pool.TaskPoolTest()
        app.setUp()
        self.addCleanup(app.doCleanups)
        self.root = app.root
        self.adapter = self.root / "project.yaml"
        self.config = ADAPTER.replace("docs/plans/", "docs/business/topics/") + """
memory:
  provider: agentmemory
  isolation: strict
  project_id: accounting
"""
        self.adapter.write_text(self.config)
        self.topics = self.root / "docs/business/topics"
        self.topics.mkdir(parents=True)
        self.topic = self.topics / "orders.md"
        self.body = """# 订单归档

- 主题 ID: orders
- 阶段: completed
- 模块: .
- 任务等级: Full
- 已验收版本: v1

## 需求与验收
归档后的订单保持可查询。

## 验收结果与当前已交付行为
已归档订单只能在归档页查询，不能再次付款。
第 1 轮回归 PASS

## 批准依据与必要证据
- 批准依据: 既有委托
- 验收证据: 既有回执
"""
        self.topic.write_text(self.body)

    def _check_early_acceptance(self, name):
        import json
        from tests.harness.dispatch.test_document_projection import decision

        record = self.app.record("orders", level="Full")
        graph = json.loads(record.read_bytes())
        graph["tasks"][0]["controlled_document_projection"] = decision(name)
        self.app.write(record, graph)
        self.app.reg(record)
        self.topic.write_text(self.body.replace("版本: v1", "版本: v2").replace("第 1 轮回归 PASS", ""))
        self.assertIn("preserve the accepted topic baseline", self.app.claim(record, expect=2)["error"])

    def test_selected_topic_deletion_remains_blocked_after_losing_file_identity(self):
        import json
        from tests.harness.dispatch.test_document_projection import decision

        record = self.app.record("orders", level="Full", path="docs/business/topics/orders.md")
        graph = json.loads(record.read_bytes())
        graph["tasks"][0]["controlled_document_projection"] = decision("docs/business/topics/Orders.md")
        self.app.write(record, graph)
        self.app.reg(record)
        self.topic.unlink()
        self.assertIn("preserve the accepted topic baseline", self.app.claim(record, expect=2)["error"])

    def test_legacy_draft_cannot_become_accepted_before_review(self):
        self.topic.write_text("# 历史稿")
        self._check_early_acceptance("docs/business/topics/orders.md")

    def test_topic_alias_cannot_advance_acceptance_before_review(self):
        if not self.topic.with_name("Orders.md").exists():
            self.skipTest("case-sensitive filesystem")
        self._check_early_acceptance("docs/business/topics/Orders.md")

    def test_project_inside_plans_requires_projection_instead_of_topic_metadata(self):
        from lib.harness.task_graph.records import digest
        index = self.topics / "PROJECT.md"
        index.write_text("# Project\n\n- [orders](orders.md)\n")
        path = index.relative_to(self.root)
        docs = {"project": str(path), "plans": str(self.topics.relative_to(self.root)),
                "standards_root": "docs/standards"}
        with self.assertRaisesRegex(ValueError, "outside authorized"):
            document_policy._changed(self.root, path, {}, docs, [])
        qa = {"task_type": "qa", "state": "QA_PASSED", "qa_projection": {"documents": [
            {"path": str(path), "projected_sha256": digest(index.read_bytes())}]}}
        document_policy._changed(self.root, path, {}, docs, [qa])

    def test_exact_topic_cannot_advance_acceptance_before_review(self):
        self._check_early_acceptance("docs/business/topics/orders.md")

    def test_custom_layout_checks_physical_delta_at_claim_and_completion(self):
        app = self.app
        old = self.topics / "previous.log"
        old.write_bytes(b"\xff")
        with (self.topics / "historical.zip").open("wb") as archive:
            archive.truncate(5 * 1024 * 1024)
        record = app.record("orders")
        output = self.topics / "disguised.md"
        rejected = app.graph_call("task", "--task-id", "orders", "--input", str(record),
                                  "--output", str(output), code=2)
        self.assertIn("Harness", rejected["error"])
        self.assertFalse(output.exists())
        app.reg(record)
        # 已有材料原样保留。另一个合法主题的事实变化不阻断当前请求。
        self.topic.write_text(self.body.replace("归档页查询", "归档页检索"))
        added = self.root / "docs/business/topics/deep/more"
        added.mkdir(parents=True)
        for leaf in ("random.log", "anything.png", "check.sh", ".hidden", "other.md"):
            with self.subTest(leaf=leaf):
                target = added / leaf
                target.write_text("# output\n")
                problem = app.claim(record, expect=2)["error"]
                self.assertIn("other.md" if leaf == "other.md" else leaf, problem)
                target.unlink()
        (added / "alias").symlink_to(old)
        self.assertIn("alias", app.claim(record, expect=2)["error"])
        (added / "alias").unlink()
        old.write_bytes(b"new")
        self.assertIn("previous.log", app.reg(record, expect=2)["error"])
        old.write_bytes(b"\xff")
        bound = app.bind_source_writer(app.claim(record), "orders-implementation")
        # 绕过专用入口，直接在旧主题追加逐轮明细。拒绝发布，原始 SHA 维持不变。
        self.topic.write_text(self.body + "\n## 第 41 轮回归结果\n- 退出码: 0\n")
        patch = {"tasks": {"orders": {"set": {"state": "BUILD_VERIFIED"},
                                      "append": {"acceptance_evidence": ["Build and smoke passed"]}}}}
        update = ("update", "--input", str(record), "--patch", "-", "--expect-sha256", bound["sha256"])
        self.assertIn("execution detail", app.graph_call(*update, patch=patch, code=2)["error"])
        self.assertEqual(bound["sha256"], app.sha(record))
        self.topic.write_text(self.body)
        self.assertTrue(app.graph_call(*update, patch=patch)["updated"])
        (added / "raw.txt").write_text("stdout: 1")
        self.assertIn("raw.txt", app.call(["closeout", "--request-id", "orders"], expect=2)["error"])

    def test_real_full_qa_pass_cannot_ignore_direct_pm_writes(self):
        from lib.documents import prototype_file_entry as delivery
        from lib.documents.prototype_review import selected_mount_data_dir
        from lib.harness.dispatch import task_pool
        from tests.prototype.test_prototype_workspace import PAGE_HTML, PROTOTYPE_CSS, bind_requirement_documents

        app = self.app
        fixture = test_foundation_qa.FoundationQATest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        app.root = fixture.root
        app.pm = "codex:" + str(uuid4())
        folder = app.root / "docs/standards/prototype"
        folder.mkdir(parents=True)
        page = folder / "settings.html"
        page.write_text(PAGE_HTML)
        (folder / "prototype.css").write_text(PROTOTYPE_CSS)
        bind_requirement_documents(app.root)
        data = app.work / "private"
        delivery.prepare_delivery(app.root, "project.yaml", [str(page.relative_to(app.root))], data_dir=data)
        candidate = fixture.start(fixture.freeze(fixture.ordinary_source()))
        record = app.root / "full.json"
        app.write(record, candidate)
        self.enterContext(mock.patch.object(tempfile, "tempdir", str(app.work)))
        with mock.patch.object(document_policy, "_inventory", self._legacy_inventory()):
            task_pool.register(app.root, app.pm, str(record), app.sha(record), None)
        # 无扩员时也能单独补充保护。后续真实验收发布仍要核对链接和其它文档。
        with selected_mount_data_dir(app.root, data):
            self._recover_mount("codex", record, folder / delivery.MOUNT, folder / ".gitignore", page,
                                interrupt=False)
        _, _, refs = fixture.evidence(candidate, "full")
        target = app.root / "docs/renamed.md"
        target.write_text("# QA report\n")
        patch = {"tasks": {"qa": {"accept_request": refs}}}
        sha = app.sha(record)
        args = ("update", "--input", str(record), "--expect-sha256", sha, "--patch", "-")
        self.assertIn("renamed.md", app.graph_call(*args, patch=patch, code=2)["error"])
        self.assertEqual(sha, app.sha(record))
        target.unlink()
        self.assertTrue(app.graph_call(*args, patch=patch)["updated"])

    def test_completion_targets_the_current_registration_even_with_unrelated_broken_index(self):
        app = self.app
        record = app.record("registered")
        app.reg(record)
        bound = app.bind_source_writer(app.claim(record), "original-writer")
        index, = app.state.rglob("index.json")
        probe = index.parent.parent / ("a" * 64)
        probe.mkdir(mode=0o700)
        patch = {"tasks": {"registered": {"set": {"state": "BUILD_VERIFIED"},
                                          "append": {"acceptance_evidence": ["Build and smoke passed"]}}}}

        def complete(path, code):
            return app.graph_call("update", "--input", str(path), "--expect-sha256", bound["sha256"],
                                  "--patch", "-", patch=patch, code=code)

        clone = self.root / "unregistered.json"
        clone.write_bytes(record.read_bytes())
        self.assertIn("registered original", complete(clone, 2)["error"])
        index.rename(missing := index.with_suffix(".missing"))
        self.assertIn("missing task pool index", complete(record, 2)["error"])
        missing.rename(index)
        index.parent.rename(slot := app.state / "hidden")
        self.assertIn("missing task pool index", app.reg(record, expect=2)["error"])
        self.assertFalse(index.parent.exists())
        slot.rename(index.parent)
        self.assertEqual(bound["sha256"], app.sha(record))
        self.assertTrue(complete(record, 0)["updated"])
        diagnostic = app.call(["recovery-diagnostics", "--all-pms"])
        self.assertEqual([probe.name], [item["pm"] for item in diagnostic["blockers"]])

    def test_baseline_is_required_and_adapter_changes_do_not_reset_it(self):
        app = self.app
        record = app.record("policy")
        app.reg(record)
        baseline, = app.state.rglob("document-baseline-*.json")
        original = baseline.read_bytes()
        self.adapter.unlink()
        self.assertIn("layout changed", app.claim(record, expect=2)["error"])
        self.adapter.write_text(ADAPTER)
        self.assertIn("layout changed", app.reg(record, expect=2)["error"])
        self.adapter.write_text(self.config)
        self.assertEqual(original, baseline.read_bytes())
        baseline.unlink()
        self.assertIn("restore the original", app.claim(record, expect=2)["error"])
        self.assertIn("restore the original", app.reg(record, expect=2)["error"])
        self.assertFalse(baseline.exists())
        self.adapter.unlink()
        fresh = app.record("other", path="src/other")
        app.reg(fresh)
        (self.root / "docs/disguised.md").write_text("test output")
        self.assertIn("outside authorized", app.claim(fresh, expect=2)["error"])

    def test_grants_preserve_only_authorized_documents_and_design_prototypes(self):
        app = self.app
        self.assertIn("Harness", app.reg(app.record("wrong", path="docs/business/topics/job.py"), expect=2)["error"])
        legal = app.record("legal", path="docs/business/topics/new.md")
        app.reg(legal)
        (self.topics / "new.md").write_text(self.body.replace("orders", "legal").replace("第 1 轮回归 PASS", ""))
        self.assertEqual("claimed", app.claim(legal)["status"])
        page = Path("docs/standards/prototype/checkout.html")
        target = self.root / page
        target.parent.mkdir(parents=True)
        target.write_text("<!doctype html><title>结账</title>")
        design = {"task_type": "writer", "role": "xy-uiux", "surface_kind": "design_ui",
                  "owned_paths": [page.as_posix()]}
        docs = {"standards_root": "docs/standards", "plans": "docs/business/topics", "project": "docs/PROJECT.md"}
        document_policy._changed(self.root, page, {}, docs, [design])
        with self.assertRaisesRegex(ValueError, "Harness"):
            document_policy._changed(self.root, page, {}, docs, [{**design, "design_mode": "standards_only"}])
        css = page.with_name("prototype.css")
        (self.root / css).write_text(".toolbar { display: flex }")
        document_policy._changed(self.root, css, {}, docs, [{**design, "owned_paths": [css.as_posix()]}])
        for name in ("docs/usage.md", "docs/PROJECT.md", "docs/ARCHITECTURE.md"):
            (self.root / name).write_text("# 订单说明\n\n归档订单可以搜索。")
            document_policy._changed(self.root, Path(name), {}, docs, [{"task_type": "writer", "owned_paths": [name]}])

    def test_prepared_prototype_is_checked_at_claim_on_both_hosts(self):
        from lib.documents import prototype_file_entry as delivery
        from lib.documents.prototype_review import selected_mount_data_dir
        from lib.harness.dispatch import task_pool
        from tests.harness.integration.test_plugin_workflow_contract import visual_request
        from tests.prototype.test_prototype_workspace import bind_requirement_documents, write_valid_project

        app = self.app
        for host, previous in (("codex", b"personal-folder/"), ("claude", None)):
            with self.subTest(host=host):
                base = app.work / host
                app.root = write_valid_project(base)
                bind_requirement_documents(app.root)
                app.pm = host + ":prototype-policy"
                source, _ = visual_request("UI-Page")
                task = source["tasks"][0]
                task.update(workflow_level="Light", state="DECLARED", blocks=[], goal="准备设置页",
                            input_contracts=["已确认设置页需求"], output_contracts=["可审阅原型"],
                            verification_commands=["检查设置页"], acceptance_evidence=["静态核验"])
                pack = {key: source[key] for key in ("schema_version", "standards_contract", "ui_contract")}
                pack.update(task=task, request_scope="prototype_only", approved_gates=["requirements_approved"])
                record = app.root / "prototype.json"
                app.write(record, pack)
                page = task["owned_paths"][0]
                folder = (app.root / page).parent
                ignore = folder / ".gitignore"
                if previous:
                    ignore.write_bytes(previous)
                app.reg(record)
                data = base / "private"
                result = delivery.prepare_delivery(app.root, "project.yaml", [page], data_dir=data)
                self.assertEqual("prepared", result["status"])
                expected = (previous + b"\n" if previous else b"") + b"/.xy-prototype-entry/\n"
                self.assertEqual(expected, ignore.read_bytes())
                target = {"record": str(record), "request_id": task["request_id"], "task_id": task["id"]}
                capacity = {"configured_subagents": 2, "configured_writers": 1, "host_available_subagents": 2}

                def claim():
                    return task_pool.operate(app.root, app.pm, "claim", capacity, target=target, expected=app.sha(record))

                with selected_mount_data_dir(app.root, data), mock.patch.object(tempfile, "tempdir", str(app.work)):
                    ignore.write_bytes(expected + b"*.log\n")
                    with self.assertRaisesRegex(ValueError, "gitignore"):
                        claim()
                    ignore.write_bytes(expected)
                    link = folder / delivery.MOUNT
                    original = link.readlink()
                    link.unlink()
                    link.symlink_to(base / "another-project")
                    with self.assertRaisesRegex(ValueError, "另一数据目录"):
                        claim()
                    link.unlink()
                    link.symlink_to(original)
                    self.assertEqual("claimed", claim()["status"])

    def test_backend_extension_preserves_active_claim_and_prepared_prototype(self):
        self._extend_backend(legacy=False)

    @unittest.skipUnless(sys.platform == "darwin", "Darwin volume identity")
    def test_device_renumbering_preserves_legacy_extension(self):
        self._extend_backend(legacy=True)

    def test_legacy_link_recovery_requires_current_original_pm_and_exact_review(self):
        self._extend_backend(legacy=True, swapped=True)

    @staticmethod
    def _legacy_inventory():
        # 仅模拟旧生产者的字段与重启前设备号，不改写已登记基线。
        inventory = document_policy._inventory

        def prior_volume(*args, **kwargs):
            files = inventory(*args, **kwargs)
            for item in files.values():
                item.pop("target_sha256", None)
                item["node"][0] += 1
            return files

        return prior_volume

    def _extend_backend(self, *, legacy, swapped=False):
        from lib.documents import prototype_file_entry as delivery
        from lib.documents.prototype_review import selected_mount_data_dir
        from lib.harness.dispatch import resource_ledger, state_contract, task_pool
        from tests.documents.test_design_standards_lifecycle import DesignStandardsLifecycleTest
        from tests.harness.dispatch.test_writer_qa_handoff import CAPACITY, writer_graph
        from tests.harness.task_graph.test_scheduler_boundaries import with_builtin_standards
        from tests.prototype.test_prototype_workspace import bind_requirement_documents, write_valid_project

        app = self.app
        for host in ("codex", "claude"):
            with self.subTest(host=host), mock.patch.object(tempfile, "tempdir", str(app.work)):
                base = app.work / host
                app.pm = host + ":" + str(uuid4())
                root = app.root = write_valid_project(base)
                (root / "src").mkdir()
                bind_requirement_documents(root)
                page = "docs/standards/prototype/settings.html"
                folder = (root / page).parent
                ignore, mount = folder / ".gitignore", folder / delivery.MOUNT
                data = base / "private"
                delivery.prepare_delivery(root, "project.yaml", [page], data_dir=data)
                graph, _ = writer_graph(root)
                first = graph["tasks"][0]
                first["agent_alias"] = "backend-1"
                if host == "codex":
                    # 已完成的免原型 UI 与纯后端请求应有相同的扩员行为。
                    ui = app.child(first)
                    ui.update(id="store", agent_alias="store-web", state="BUILD_VERIFIED", role="xy-web",
                              surface_kind="production_ui", audit_surfaces=["ui", "accessibility", "standards-conformance"],
                              ui_change=DesignStandardsLifecycleTest().fixture(production=True)["tasks"][1]["ui_change"],
                              semantic_locks=[])
                    graph["tasks"].append(ui)
                    graph["tasks"][1]["audit_surfaces"] = ui["audit_surfaces"]
                    graph.update(requirements_fingerprint="a" * 64,
                                 ui_contract={"prototype_paths": [str(folder.relative_to(root))]})
                    with_builtin_standards(graph)
                    graph["standards_contract"]["required_design_rule_ids"] = ["des-baseline-001"]
                request = graph["request_id"]
                if legacy:
                    first.update(task_revision=7, revision_source="approved revision",
                                 owned_paths=[f"src/piece{i}" for i in range(13)])
                    for doc in first["controlled_document_access"]["documents"]:
                        doc["applies_to"] = first["owned_paths"]
                record = root / "request.json"
                app.write(record, graph)
                if legacy:
                    with mock.patch.object(document_policy, "_inventory", self._legacy_inventory()):
                        task_pool.register(root, app.pm, str(record), app.sha(record), None)
                        original = task_pool.operate(root, app.pm, "claim", CAPACITY, expected=app.sha(record),
                                                     target=dict(record=str(record), request_id=request, task_id=first["id"]))
                        task_pool.bind(root, app.pm, original, {"host": host, "agent_id": "original-writer"})
                else:
                    app.reg(record)
                    original = app.claim(record, request=request, task_id=first["id"])
                baseline, = [p for p in app.state.rglob("document-baseline-*.json") if str(root) in p.read_text()]
                frozen = baseline.read_bytes()
                added = app.child(first)
                added.update(id="payroll", owned_paths=[f"src/payroll{i}" for i in range(5)], semantic_locks=[], module="src")
                if legacy:
                    del added["task_revision"], added["revision_source"]
                for key in ("agent_alias", "qa_scope", "controlled_document_access"):
                    added.pop(key)
                added["selected_standards"] = [leaf["path"] for leaf in graph["standards_contract"]["leaves"]
                                               if leaf["domain"] == "engineering"]
                patch = {"replan": {"request_id": request, "source": "approved addition", "add_writers": [added]}}
                update = ("update", "--input", str(record), "--expect-sha256", app.sha(record), "--patch", "-")
                review = app.graph_call(*update, "--dry-run", patch=patch)
                self.assertEqual("validated", review["status"], review)
                app.graph_call(*update, patch=review["patch"])
                reviewed = app.sha(record)
                if legacy:
                    if swapped:
                        with selected_mount_data_dir(root, data):
                            self._recover_mount(host, record, mount, ignore, root / page, interrupt=host == "codex")
                    self.assertEqual("registered", app.reg(record)["status"])
                    self.assertEqual(reviewed, app.sha(record))
                    app.capacity = ["--configured-subagents", "4", "--configured-writers", "2",
                                    "--host-available-subagents", "2"]
                    second = app.claim(record, request=request, task_id="payroll")
                    task_pool.bind(root, app.pm, second, {"host": host, "agent_id": "payroll-writer"})
                    finish = {"tasks": {"payroll": {"set": {"state": "BUILD_VERIFIED"},
                                                    "append": {"acceptance_evidence": ["Build and smoke passed"]}}}}
                    self.assertTrue(app.graph_call("update", "--input", str(record), "--expect-sha256",
                                                   app.sha(record), "--patch", "-", patch=finish)["updated"])
                    current = json.loads(record.read_bytes())["tasks"]
                    self.assertEqual(("RUNNING", 7), (current[0]["state"], current[0]["task_revision"]))
                    self.assertEqual("DECLARED", current[1]["state"])
                    resources = resource_ledger.inspect(root)
                    self.assertEqual([], resources["pending"])
                    lease, = [item for item in resources["leases"] if item["task"] == first["id"]]
                    self.assertEqual(first["owned_paths"], lease["paths"])
                    self.assertIn(first["id"], {item["task"] for item in resources["executions"]})
                    if swapped:
                        replacement = base / "replacement"
                        replacement.symlink_to(mount.readlink().with_name("mismatch"))
                        replacement.replace(mount)
                        self.assertIn("target changed", app.reg(record, expect=2)["error"])
                    self.assertEqual(frozen, baseline.read_bytes())
                    continue
                replacement = base / "replacement"
                replacement.write_bytes(ignore.read_bytes())
                replacement.chmod(ignore.stat().st_mode)
                replacement.replace(ignore)
                self.assertEqual("registered", app.reg(record)["status"])
                self.assertEqual(reviewed, app.sha(record))
                with state_contract.upgrade_guard(self.fail) as state:
                    self.assertEqual(0, state["unregistered_members"])
                    self.assertGreater(state["leases"], 0)
                    self.assertEqual(state["leases"], state["occupied_executions"])
                target = {"record": str(record), "task_id": "payroll", "request_id": request}

                def claim():
                    return task_pool.operate(root, app.pm, "claim", CAPACITY, target=target, expected=reviewed)

                original_target = mount.readlink()
                with selected_mount_data_dir(root, data):
                    replacement.symlink_to(original_target.with_name("mismatch"))
                    replacement.replace(mount)
                    with self.assertRaisesRegex(ValueError, "target changed"):
                        claim()
                    replacement.symlink_to(original_target)
                    replacement.replace(mount)
                    ignore.touch()
                    with selected_mount_data_dir(root, base / "other"), self.assertRaisesRegex(ValueError, "另一数据目录"):
                        claim()
                    self.assertEqual("registered", task_pool.register(root, app.pm, str(record), reviewed, None)["status"])
                    self.assertEqual("claimed", claim()["status"])
                    task_pool.bind(root, app.pm, original, {"host": host, "agent_id": "original-writer"})
                self.assertEqual(frozen, baseline.read_bytes())

    def _recover_mount(self, host, record, mount, ignore, page, *, interrupt):
        from contextlib import redirect_stdout, redirect_stderr
        from io import StringIO
        from lib.harness.dispatch import harness_cli, host_events, resource_ledger, task_pool

        app = self.app
        original = mount.readlink()
        target = app.work / "swap"

        def replace(link):
            target.symlink_to(link)
            target.replace(mount)

        def register(*flags, error=False):
            out, err = StringIO(), StringIO()
            with (redirect_stdout(out), redirect_stderr(err),
                  mock.patch.object(harness_cli, "_identity", return_value=app.pm)):
                code = harness_cli.main(app.root, {"host": host}, "write", [
                    "register", "--record", str(record), "--expect-sha256", app.sha(record), *flags])
            self.assertEqual(2 if error else 0, code, err.getvalue())
            return json.loads((err if error else out).getvalue())

        owner = app.pm.split(":")[1]
        log = record.parent / "fixture.jsonl"
        if host == "codex":
            log.write_text(json.dumps(dict(type="session_meta", payload=dict(id=owner, cwd=str(app.root)))) + "\n")

        def user(text):
            event = (dict(type="event_msg", payload=dict(type="user_message", message=text)) if host == "codex"
                     else dict(type="user", cwd=str(app.root), sessionId=owner, isSidechain=False,
                               uuid=str(uuid4()), message=dict(role="user", content=text)))
            with log.open("a") as stream:
                stream.write(json.dumps(event) + "\n")

        prior = resource_ledger.inspect(app.root)
        replace(original.with_name("mismatch"))
        self.assertIn("另一数据目录", register("--preview-mount", error=True)["error"])
        replace(original)
        self.assertIn("legacy", app.reg(record, expect=2)["error"])
        for path, expected in ((ignore, ".gitignore"), (page, "unchanged prepared page")):
            body = path.read_bytes()
            path.write_bytes(body + b"changed")
            self.assertIn(expected, register("--preview-mount", error=True)["error"])
            path.write_bytes(body)
        catalog = original / "catalog.js"
        catalog.rename(target)
        self.assertIn("入口未准备", register("--preview-mount", error=True)["error"])
        target.rename(catalog)
        # 只替换宿主发现、会话定位和当前线程判定。用户事件、相邻顺序、项目和真实登记走生产代码。
        with (mock.patch("lib.hosts.factory.packaged_host", return_value=host),
              mock.patch.object(host_events, "_prepared_parent", return_value=log),
              mock.patch.object(task_pool, "current_native_pm", return_value=False) as native):
            self.assertIn("native PM", register("--preview-mount", error=True)["error"])
            native.return_value = True
            user("确认恢复原型挂载保护")
            preview = register("--preview-mount")
            apply = ("--confirm-mount", preview["confirm_sha256"])
            self.assertIn("fresh", register(*apply, error=True)["error"])
            user(preview["user_message"])
            replace(original)
            self.assertIn("stale", register(*apply, error=True)["error"])
            self.assertEqual(prior, resource_ledger.inspect(app.root))
            preview = register("--preview-mount")
            apply = ("--confirm-mount", preview["confirm_sha256"])
            user(preview["user_message"])
            if interrupt:
                with mock.patch.object(resource_ledger, "finish", side_effect=OSError("interrupted")):
                    self.assertIn("interrupted", register(*apply, error=True)["error"])
                self.assertTrue(resource_ledger.inspect(app.root)["pending"])
            else:
                self.assertEqual(preview["confirm_sha256"], register(*apply)["mount_protection"])
            self.assertEqual("registered", register()["status"])
            register(*apply, error=True)

    def test_prototype_history_cannot_authorize_new_writes_or_unproven_links(self):
        from lib.documents import prototype_file_entry as delivery
        from lib.documents.prototype_review import selected_mount_data_dir
        from tests.prototype.test_prototype_workspace import bind_requirement_documents, write_valid_project

        root = write_valid_project(self.app.work / "old")
        bind_requirement_documents(root)
        page = "docs/standards/prototype/settings.html"
        prototype = Path(page).parent
        ignore, mount = root / prototype / ".gitignore", root / prototype / delivery.MOUNT
        data = self.app.work / "private"
        layout = document_policy._layout(root, [])
        delivery.prepare_delivery(root, "project.yaml", [page], data_dir=data)
        before = document_policy._inventory(root, initial=True, prototype=prototype)
        # 模拟旧版真实字段，绝不改池中的登记原件。
        link = (prototype / delivery.MOUNT).as_posix()
        before[link].pop("target_sha256")

        def check(baseline=before, tasks=()):
            document_policy._prepared_files(root, layout, baseline, document_policy._inventory(root), tasks)

        with selected_mount_data_dir(root, data):
            # 只有一个文件换号并不能证明重启。错配的旁证不取得等价性。
            old = before[link]["node"]
            with self.assertRaisesRegex(ValueError, "legacy.*target evidence"):
                check({**before, link: {"node": [old[0] + 1, *old[1:]]}})
            for missing in ({link}, {link, str(prototype / ".gitignore")}):
                with self.assertRaisesRegex(ValueError, "authorized design page"):
                    check({name: item for name, item in before.items() if name not in missing})
            original = ignore.read_bytes()
            mode = ignore.stat().st_mode
            ignore.write_bytes(original + b"*.log\n")
            with self.assertRaisesRegex(ValueError, "gitignore"):
                check()
            ignore.write_bytes(original)
            ignore.chmod(mode ^ 0o100)
            with self.assertRaisesRegex(ValueError, "gitignore"):
                check()
            ignore.chmod(mode)
            check()
            os.utime(mount, (1, 1), follow_symlinks=False)
            check()
            replacement = root / "replacement"
            replacement.symlink_to(mount.readlink())
            replacement.replace(mount)
            with self.assertRaisesRegex(ValueError, "legacy.*target evidence"):
                check()
            check(tasks=[{"task_type": "writer", "role": "xy-uiux", "surface_kind": "design_ui",
                          "owned_paths": [page]}])
            mount.unlink()
            with self.assertRaisesRegex(ValueError, "requires its managed mount"):
                check()

    def test_real_consumer_requires_refreshed_pm_standards_index(self):
        from tests.harness.dispatch.test_writer_qa_handoff import writer_graph

        app = self.app
        source, _ = writer_graph(self.root)
        contract = source["standards_contract"]
        index = self.root / contract["index_path"]
        original = index.read_text()
        record = self.root / "consumer.json"
        app.write(record, source)
        app.reg(record)

        def adopt():
            contract["index_fingerprint"] = app.sha(index)
            for task in source["tasks"]:
                for doc in task.get("controlled_document_access", {}).get("documents", []):
                    if doc["path"] == contract["index_path"]:
                        doc["content_fingerprint"] = contract["index_fingerprint"]
            app.write(record, source)

        def claim(code):
            return app.claim(record, request=source["request_id"], task_id="api", expect=code)

        index.write_text(original + "\n## 第 7 轮回归记录\n退出码: 0\n")
        adopt()
        self.assertIn("execution detail", claim(2)["error"])
        index.write_text(original + "\n工程变更遵守上方通用规范。\n")
        self.assertIn("refreshed project fingerprint", claim(2)["error"])
        adopt()
        # PM 更新合同后，以新的原件 SHA 同步当前登记。重登记仍核对最初的文档基线。
        self.assertEqual("registered", app.reg(record)["status"])
        self.assertEqual("claimed", claim(0)["status"])

    def test_memory_screen_extracts_only_proven_project_facts_without_writing(self):
        app = self.app
        self.assertEqual({"status": "skipped", "write": False}, app.graph_call("memory-screen"))
        query = self.root / "select.json"
        fact = "已归档订单只能在归档页查询，不能再次付款。"
        source = {"path": self.topic.relative_to(self.root).as_posix(), "sha256": app.sha(self.topic)}
        selected = {"project_id": "accounting", "source": source, "line": self.body.splitlines().index(fact) + 1}
        app.write(query, selected)
        before = list(self.root.rglob("*"))
        args = ("memory-screen", "--input", str(query))
        self.assertEqual({"status": "candidate", "write": False, "fact": fact, **selected}, app.graph_call(*args))
        self.assertEqual(before, list(self.root.rglob("*")))
        for override in ({"project_id": "another"}, {"source": None}, {"line": selected["line"] + 1},
                         {"source": {**source, "sha256": "0" * 64}}, {"line": 10},
                         {"source": {**source, "path": "../cross.md"}}, {"fact": "arbitrary free text"}):
            with self.subTest(override=override):
                app.write(query, {**selected, **override})
                self.assertTrue(app.graph_call(*args, code=2)["error"])
        app.write(query, selected)
        self.adapter.write_text(self.config.replace("strict", "shared"))
        self.assertIn("isolation", app.graph_call(*args, code=2)["error"])
