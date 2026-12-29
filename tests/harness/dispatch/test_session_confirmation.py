"""PM records business exceptions and visual decisions against the actual frozen objects."""
from copy import deepcopy
import unittest
from unittest.mock import patch

from tests.harness.dispatch.session_fixtures import pm_decision
from lib.harness.dispatch import session_flow as flow, session_inception as inception, write_guard
from lib.harness.qa import session_delivery as delivery
from lib.harness.task_graph.model import TaskGraphError
from tests.harness.dispatch import test_session_inception as fixture
from tests.harness.dispatch.test_session_flow import NO_DOCS
from tests.harness.qa import test_session_delivery as delivery_fixture
from tests.prototype.test_prototype_workspace import write_valid_project, bind_requirement_documents


class ConfirmationTest(unittest.TestCase):
    session = fixture.SessionInceptionTest.session
    turn = fixture.SessionInceptionTest.turn

    def setUp(self):
        fixture.SessionInceptionTest.setUp(self)
        self.enterContext(patch.object(flow, "user_storage_root", return_value=self.home / "private"))
        self.enterContext(patch.object(write_guard, "storage_root", return_value=self.home / "guards"))
        self.question = dict(name="cache", reason="用户要求单独确认缓存", decision_scope="缓存位置",
                             options=["本地", "云端"], evidence=["设备存在剩余空间"], resume_condition="采用本地缓存")
        self.task.update(role="xy-backend", commands=["check"], controlled_document_projection=NO_DOCS)

    def prototype_runs(self, actor, workspace, command):
        import json
        from lib.harness.task_graph import records
        runs = delivery_fixture.SessionDocumentTest.runs(self, actor)
        run = runs["runs"][0]
        transcript = self.root / run["path"]
        call, response = map(json.loads, transcript.read_text().splitlines())
        call["payload"]["arguments"] = json.dumps(dict(cmd=command, workdir=str(workspace)))
        transcript.write_text(json.dumps(call) + "\n" + json.dumps(response))
        run.update(command=command, sha256=records.digest(transcript.read_bytes()))
        return runs

    def test_shared_proposal_resolves_only_adapter_and_pins_page_check(self):
        self.root = write_valid_project(self.home)
        (self.root / "project.yaml").unlink()
        bind_requirement_documents(self.root, adapter=".awf/project.yaml")
        task = dict(self.task, paths=["docs/standards/prototype/settings.html"], commands=[], ui="prototype_only")
        del task["revision"], task["role"]
        for host in ("codex", "claude"):
            self.session(host)
            self.turn("请制作星河看板，仅制作原型")
            with patch("lib.hosts.dispatch_contract.claude_prototype_prefix", return_value=["/trusted"]):
                scope = flow.change(self.root, self.pm, "propose", {"task": task})["scope"]
            self.assertEqual(".awf/project.yaml", scope["adapter"])
            self.assertEqual("xy-uiux", scope["role"])
            self.assertEqual(1, scope["revision"])
            self.assertIn("--page settings.html", scope["commands"][0])
            with self.assertRaisesRegex(TaskGraphError, "--writer-copy"):
                delivery.require_prototype_command(self.root, scope, host, shared=False)
            self.assertIn("--adapter .awf/project.yaml", scope["commands"][0])
            with self.assertRaisesRegex(TaskGraphError, "inside standards_contract"):
                flow.change(self.root, self.pm, "propose", {"task": dict(task, protected_paths=[])})

    def test_cat_only_prototype_does_not_reserve_a_writer(self):
        self.root = write_valid_project(self.home)
        bind_requirement_documents(self.root)
        name = "docs/standards/prototype/settings.html"
        task = dict(self.task, role="xy-uiux", paths=[name], commands=["cat " + name], ui="prototype_only")
        self.turn("请制作星河看板，仅制作原型")
        proposal = flow.change(self.root, self.pm, "propose", {"task": task})
        flow.change(self.root, self.pm, "authorize", {"id": task["id"], "decision": pm_decision(proposal)})
        with self.assertRaisesRegex(TaskGraphError, "expected approved xy-prototype-verify command"):
            flow.change(self.root, self.pm, "start", dict(id=task["id"], capacity={"host_available_subagents": 1}))
        self.assertFalse(write_guard.view(self.root))

    def test_prototype_command_is_bound_to_package_workspace_adapter_and_all_pages(self):
        self.root = write_valid_project(self.home)
        bind_requirement_documents(self.root)
        base = "docs/standards/prototype/"
        task = dict(role="xy-uiux", ui="prototype_first", paths=[base + n for n in
                    ("one.html", "two.html", "prototype.css")])
        with patch("lib.hosts.dispatch_contract.claude_prototype_prefix", side_effect=lambda root: ["/trusted", "."]):
            for host in ("codex", "claude"):
                for shared in (True, False):
                    expected = delivery.prototype_command(self.root, task, host, shared=shared)
                    self.assertEqual("--writer-copy" in expected, not shared)
                    self.assertEqual(expected.startswith("/trusted "), host == "claude" and shared)
                    self.assertTrue(expected.endswith("--page one.html --page two.html"))
                    check = lambda **kw: delivery.require_prototype_command(
                        self.root, dict(task, **kw), host, shared=shared)
                    self.assertEqual(check(commands=[expected]), expected)
                    for invalid in ("cat " + base + "one.html", expected.partition(" ")[2],
                                    expected.replace("project.yaml", "other.yaml"),
                                    expected.replace("docs/standards", "elsewhere"),
                                    expected.removesuffix(" --page two.html"), expected + " --page three.html",
                                    expected + " || true", expected + " --writer-copy" if shared else
                                    expected.replace(" --writer-copy", "")):
                        with self.subTest(host=host, shared=shared, invalid=invalid), self.assertRaises(TaskGraphError):
                            check(commands=[invalid])
                    with self.assertRaises(TaskGraphError):
                        check(commands=[expected, "cat one"], skill_commands={"xy-prototype-verify": "cat one"})

    def test_business_confirmation_freezes_snapshot_and_consumes_decision(self):
        for host in ("codex", "claude"):
            self.session(host)
            text = "采用本地缓存，直接开始实现星河看板"
            self.turn(text)
            task = dict(self.task, additional_business_confirmation=self.question)
            proposal = flow.change(self.root, self.pm, "propose", {"task": task})
            self.assertEqual("high_impact", proposal["decision_kind"])
            self.assertEqual(self.question, proposal["scope"]["additional_business_confirmation"])
            self.assertIn("cache", proposal["business_question"])
            with self.assertRaises(TaskGraphError):
                flow.change(self.root, self.pm, "authorize", {"id": "task-a"})
            decision = dict(kind="high_impact", scope=proposal["digest"], outcome="approve",
                            source=self.pm + "#cache", quote=text)
            payload = dict(id="task-a", decision=decision)
            self.assertEqual("queued", flow.change(self.root, self.pm, "authorize", payload)["status"])
            with self.assertRaises(TaskGraphError):
                flow.change(self.root, self.pm, "authorize", payload)
            with flow._plan(self.root, self.pm, write=False) as (state, _):
                approved = state["tasks"]["task-a"]["approval"]
                self.assertEqual(decision, approved["event"]["decision_context"]["decision"])
                self.assertEqual([approved["key"]], state["consumed"])

    def test_confirmations_do_not_cross_scopes(self):
        self.turn("请实现星河看板")
        for bad in (None, {}, dict(self.question, evidence=[]), dict(self.question, approved=True),
                    dict(self.question, resume_condition="待定")):
            with self.assertRaises(TaskGraphError):
                inception.propose(self.root, self.pm, dict(self.task, additional_business_confirmation=bad))
        task = dict(self.task, additional_business_confirmation=self.question, append=True, ui="direct")
        plan = inception.propose(self.root, self.pm, task)
        self.assertTrue(plan["scope"]["append"])
        self.assertEqual("direct", plan["scope"]["ui"])
        text = "追加看板并直接开发，缓存留在本机"
        self.turn(text)
        decision = dict(source=self.pm + "#append", kind="high_impact", scope=plan["digest"],
                        outcome="approve", quote=text)
        other = dict(task, append=False)
        with self.assertRaises(TaskGraphError):
            inception.authorize(self.root, self.pm, other, inception.propose(self.root, self.pm, other),
                                decision=decision)
        approval = inception.authorize(self.root, self.pm, task, plan, decision=decision)
        changed = deepcopy(task)
        changed["additional_business_confirmation"]["evidence"].append("待核对")
        with self.assertRaises(TaskGraphError):
            inception.verify(self.root, self.pm, changed, approval)

    def test_production_approval_covers_prototype_dependencies(self):
        self.root = write_valid_project(self.home)
        bind_requirement_documents(self.root)
        path = "docs/standards/prototype/settings.html"
        task = dict(self.task, ui="accepted_prototype", prototype=path)
        self.turn("请实施看板")
        proposal = inception.propose(self.root, self.pm, task)
        self.turn("已验收设置页面原型和样式，按这一版实施看板")
        approval = inception.authorize(self.root, self.pm, task, proposal, decision=pm_decision(proposal))
        css = (self.root / path).with_name("prototype.css")
        from lib.harness.dispatch import session_workspace
        for spec in (task, dict(paths=[], members=[dict(scope=task)])):
            scope = session_workspace._scope(self.root, spec)
            self.assertIn(path, scope["review_standards"])
            self.assertIn(str(css.relative_to(self.root)), scope["review_standards"])
            self.assertTrue(scope["review_standards"].keys() <= set(scope["inputs"]))
        css.write_text(css.read_text() + "/* changed */")
        with self.assertRaises(TaskGraphError):
            inception.verify(self.root, self.pm, task, approval)

    def test_visual_closeout_never_waits_for_dependent_production_batches(self):
        from lib.harness.dispatch import session_integration
        for ui in ("prototype_first", "prototype_only"):
            design = dict(id="pages", request_id="order", ui=ui, status="accepted")
            tasks = {name: dict(id=name, request_id="order", status="queued", dependencies=["pages"])
                     for name in ("backend", "client")}
            tasks["pages"] = design
            session_integration.require_current(self.root, self.pm, tasks, design)
            with self.assertRaises(TaskGraphError):
                session_integration.require_current(self.root, self.pm, tasks, tasks["client"])

    def test_invalid_prototype_directory_rejected_before_reserving_writer(self):
        self.root = write_valid_project(self.home)
        bind_requirement_documents(self.root)
        self.turn("请制作星河看板，仅制作原型")
        task = dict(self.task, ui="prototype_only", role="xy-uiux", paths=["board.html"])
        with self.assertRaisesRegex(TaskGraphError, "prototype outside"):
            flow.change(self.root, self.pm, "propose", {"task": task})
        self.assertFalse(write_guard.view(self.root))
        task["paths"] = ["docs/standards/prototype/new.html"]
        proposal = flow.change(self.root, self.pm, "propose", {"task": task})
        self.assertEqual(proposal["decision_kind"], "ordinary")
        flow.change(self.root, self.pm, "authorize", {"id": task["id"], "decision": pm_decision(proposal)})
        adapter = self.root / "project.yaml"
        adapter.write_text(adapter.read_text().replace("docs/standards/", "docs/alternate/"))
        with self.assertRaisesRegex(TaskGraphError, "prototype outside"):
            flow.change(self.root, self.pm, "start", {
                "id": task["id"], "capacity": {"host_available_subagents": 1},
            })
        self.assertFalse(write_guard.view(self.root))

    def test_new_page_requires_pinned_template_pair_and_visible_canvas(self):
        from lib.documents import prototype_templates
        from lib.hosts import factory
        from product.release_channels import VERSION_SOURCE
        self.root = write_valid_project(self.home)
        bind_requirement_documents(self.root)
        name = "docs/standards/prototype/new.html"
        style = "docs/standards/prototype/prototype.css"
        plan = "docs/plans/settings.md"
        task = dict(self.task, ui="prototype_first", role="xy-uiux", paths=[name, style],
                    inputs=[plan], commands=["cat orders"])
        self.enterContext(patch.object(prototype_templates, "user_storage_root", return_value=self.home / "templates"))
        with self.assertRaisesRegex(TaskGraphError, "preserve existing"):
            delivery.prototype_templates(self.root, task)
        (self.root / style).unlink()
        with self.assertRaisesRegex(TaskGraphError, "provision"):
            delivery.prototype_templates(self.root, task)
        assets = {key: (factory.ROOT / "templates/prototype" / key).read_bytes()
                  for key in ("page.html", "prototype.css")}
        version = (factory.ROOT / VERSION_SOURCE).read_text().strip()
        pair = prototype_templates.resolve_resources("templates", "prototype", version, assets, provision=True)
        task["prototype_templates"] = delivery.prototype_templates(self.root, task)
        self.assertEqual(pair["sha256"], task["prototype_templates"]["sha256"])
        pin = task["prototype_templates"]
        located = delivery.bound_templates(pin)
        self.assertEqual(set(located), {"host", "plugin_root", "plugin_version", "pair_sha256", "assets", "status"})
        self.assertEqual(located["pair_sha256"], pair["sha256"])
        self.assertEqual(located["assets"], pair["assets"])
        self.assertEqual(located["plugin_root"], str(factory.ROOT))
        for field in ("version", "sha256", "css"):
            with self.subTest(field=field), self.assertRaises(TaskGraphError):
                delivery.bound_templates({**pin, field: "changed"})
        with patch.object(prototype_templates, "user_storage_root", return_value=self.home / "other-host"):
            with self.assertRaisesRegex(TaskGraphError, "provision"):
                delivery.bound_templates(pin)
        delivery.prepare(self.root, task)
        (self.root / style).write_bytes(assets["prototype.css"])
        page = self.root / name
        html = (assets["page.html"].decode().replace('data-prototype-plan-source=""',
                f'data-prototype-plan-source="{plan}"').replace('<span>尚未绑定需求文档</span>',
                '<a href="../../plans/settings.md" data-prototype-document="markdown" target="_blank" rel="noopener">需求</a>')
                .replace('<div class="prototype-placeholder"><p>产品页面内容</p></div>', '<p>真实订单列表</p>'))
        page.write_text(html)
        self.assertEqual(plan, delivery.stage_prototype(self.root, task)["plan"])
        self.assertEqual(task["prototype_templates"], delivery.prototype_templates(self.root, task))
        for before, after in [('prototype-stage', 'custom-stage'), ('prototype-frame', 'custom-frame'),
                              ('class="prototype-stage"', 'class="prototype-stage" hidden'),
                              ('data-prototype-page-content', 'data-prototype-page-content hidden'),
                              ('真实订单列表', '产品页面内容'), ('href="prototype.css"', 'href="other.css"')]:
            with self.subTest(after=after), self.assertRaises(TaskGraphError):
                page.write_text(html.replace(before, after))
                delivery.stage_prototype(self.root, task)
        page.write_text(html)
        (self.root / style).write_text("body{}")
        with self.assertRaisesRegex(TaskGraphError, "stylesheet"):
            delivery.stage_prototype(self.root, task)

        (self.root / style).write_bytes(assets["prototype.css"])
        # Exercise the real proposal, guarded bind and isolated landing. Only the
        # host event observer is substituted. Native evidence is covered separately.
        for host in ("codex", "claude"):
            self.session(host)
            name = f"docs/standards/prototype/{host}.html"
            task = dict(self.task, id=host, ui="prototype_only", role="xy-uiux", paths=[name],
                        inputs=[plan, style])
            task["commands"] = [delivery.prototype_command(self.root, task, host, shared=False)]
            def change(action, **data):
                return flow.change(self.root, self.pm, action, dict(id=host, **data))
            self.turn("请制作星河看板，仅制作原型")
            proposal = change("propose", task=task)
            change("authorize", decision=pm_decision(proposal))
            launch = change("start", isolated_workspace=True, native_fields=["agent_type", "fork_turns", "subagent_type", "isolation", "cwd", "model", "reasoning_effort", "effort"],
                            capacity={"host_available_subagents": 1})
            from pathlib import Path
            workspace = Path(launch["workspace"])
            with patch.object(flow.session_native, "observe", return_value={}):
                change("bind", agent="artist")
                (workspace / name).write_text(html)
                self.source = workspace / name
                runs = self.prototype_runs("artist", workspace, task["commands"][0])
                self.assertEqual("awaiting_preparation", change("deliver", **runs)["status"])
                self.assertFalse(write_guard.view(self.root))

    def test_shared_prepared_page_stays_in_place_and_reuses_only_exact_pm_transform(self):
        from lib.documents import prototype_file_entry, prototype_review
        from lib.harness.dispatch import session_workspace as ws, shared_workspace as shared
        self.root = write_valid_project(self.home)
        bind_requirement_documents(self.root)
        self.enterContext(patch.object(prototype_review, "default_data_dir", return_value=self.home / "reviews"))
        name = "docs/standards/prototype/settings.html"
        page = self.root / name
        page.write_text(page.read_text().replace("<main>", "<main data-prototype-page-content>"))
        original = page.read_bytes()
        task = dict(id="settings", goal="设置", revision=1, ui="prototype_only", paths=[name],
                    inputs=["docs/plans/settings.md", "docs/standards/prototype/prototype.css"],
                    source_baseline={"files": {name: ["existing", 0]}}, binding=dict(kind="writer"))
        shared.reserve(self.root, task, None)
        previous = dict(baseline=task["isolation"], preparation=dict(before=ws.page_nodes(self.root, [name])))
        before = delivery.stage_prototype(self.root, task)
        prototype_file_entry.prepare_delivery(self.root, "project.yaml", [name])
        after = previous["preparation"]["after"] = ws.page_nodes(self.root, [name])
        prepared = page.read_bytes()
        self.assertEqual(prototype_file_entry.prepared_page(original), prepared)
        with patch.object(ws, "_scan", side_effect=AssertionError("no worktree copy")):
            self.assertEqual(before, delivery.stage_prototype(self.root, task))
        asset = page.parent / "xy-viewer/file-page.js"
        asset.unlink()
        self.assertEqual(before, delivery.stage_prototype(self.root, task))
        self.assertFalse(asset.exists())
        with self.assertRaises(TaskGraphError):
            delivery.prototype_evidence(self.root, task, managed=True)
        prototype_file_entry.prepare_delivery(self.root, "project.yaml", [name])
        self.assertTrue(asset.is_file())
        with self.assertRaises(TaskGraphError):
            shared.reserve(self.root, task, previous)
        task["rectifications"] = {"review": {"review_id": "bound"}}
        shared.reserve(self.root, task, previous)
        self.assertEqual(after[name], task["isolation"]["nodes"][name])
        self.assertEqual(prepared, page.read_bytes())
        page.write_bytes(prepared.replace(b"</body>", b"<!-- extra -->\n</body>"))
        with self.assertRaisesRegex(TaskGraphError, "prepared prototype changed"):
            shared.reserve(self.root, task, previous)
        previous["preparation"]["after"] = ws.page_nodes(self.root, [name])
        with self.assertRaisesRegex(TaskGraphError, "unexpected prototype change"):
            shared.reserve(self.root, task, previous)
        mount = page.parent / ".xy-prototype-entry"
        mount.rename(page.parent / ".prior-entry")
        with patch.object(ws, "_scan", side_effect=AssertionError("no worktree copy")):
            with self.assertRaises(TaskGraphError):
                delivery.stage_prototype(self.root, task)

    def test_visual_feedback_requeues_only_current_authorized_changes(self):
        task, _, _, _, _, ready = self._prepared_visual()
        key = task["id"]
        ref = {k: ready[k] for k in ("request_id", "review_id")}
        feedback = dict(schema_version=5, review=ref, anchors=[], items=[dict(id="item-1", number=1,
            operation="modify", target=dict(scope="page", page=task["paths"][0]), message="补充说明")])
        def retry(**kwargs):
            return flow.change(self.root, self.pm, "retry", dict(id=key, **kwargs))
        for invalid in ({}, dict(feedback={**feedback, "items": []}),
                        dict(feedback={**feedback, "schema_version": 4}),
                        dict(feedback={**feedback, "review": {**ref, "request_id": "other"}}),
                        dict(feedback=feedback, paths=["other"])):
            with self.subTest(fields=list(invalid)), self.assertRaises(TaskGraphError):
                retry(**invalid)
        result = retry(feedback=feedback)
        self.assertEqual("queued", result["status"])
        self.assertEqual(ref, result["rectifications"]["review"])
        with flow._plan(self.root, self.pm, write=False) as (state, _):
            queued = state["tasks"][key]
            self.assertEqual(queued["approval"], state["history"][-1]["approval"])
            self.assertEqual(queued["idle_writer"], state["history"][-1]["idle_writer"])
            self.assertNotIn("visual_preview", queued)
            self.assertNotIn("review", queued)
        with self.assertRaises(TaskGraphError):
            retry(feedback=feedback)
        with flow._plan(self.root, self.pm, write=True) as (state, save):
            state["tasks"][key]["status"] = "failed"
            save()
        self.assertEqual(result["rectifications"], retry()["rectifications"])
        self.assertFalse(write_guard.view(self.root))

    def _prepared_visual(self):
        self.root = write_valid_project(self.home)
        bind_requirement_documents(self.root)
        path = "docs/standards/prototype/settings.html"
        self.source = self.root / path
        from lib.documents import prototype_review, prototype_service
        from lib.harness.dispatch import session_workspace
        self.enterContext(patch.object(prototype_review, "default_data_dir", return_value=self.home / "reviews"))
        self.source.write_text(self.source.read_text().replace("<main>", "<main data-prototype-page-content>"))
        plan = "docs/plans/settings.md"
        from tests.harness.dispatch.test_document_projection import decision
        topic = self.root / plan
        original = (topic.read_text().replace("已验收版本：none", "已验收版本：v1")
                    .replace("暂无基线。", "旧行为。").replace("本夹具不授予批准。", "- 批准依据：用户委托\n- 验收证据：" + "a" * 64))
        topic.write_text(original)
        (self.root / "docs/PROJECT.md").write_text("# 项目\n## 主题目录\n- [设置](plans/settings.md)\n")
        projection = dict(controlled_document_projection=decision(plan))
        task = dict(self.task, ui="prototype_only", role="xy-uiux", paths=[path], **projection,
                    inputs=[plan, "docs/plans/settings.html", "docs/standards/prototype/prototype.css"])
        self.turn("请制作星河看板，仅制作原型")
        task["commands"] = [delivery.prototype_command(self.root, task, "codex", shared=False)]
        proposal = inception.propose(self.root, self.pm, task)
        approval = inception.authorize(self.root, self.pm, task, proposal, decision=pm_decision(proposal))
        workspace = self.home / "isolated"
        task.update(status="writing", generation=1, writer="author", writer_workspace=str(workspace), approval=approval, depends_on_versions={},
                    binding=dict(kind="writer", profile={"mode": "named"}, workspace=str(workspace)))
        delivery.prepare(self.root, task)
        task["isolation"] = session_workspace.create(self.root, workspace, task)
        with flow._plan(self.root, self.pm, write=True) as (state, save):
            state["tasks"][task["id"]] = task
            save()

        def visual(phase, **kwargs):
            return flow.change(self.root, self.pm, "visual", dict(id=task["id"], phase=phase, **kwargs))

        runs = self.prototype_runs("author", workspace, task["commands"][0])
        with patch.object(flow.session_native, "observe", return_value={}):
            receipt = flow.change(self.root, self.pm, "deliver", dict(id=task["id"], **runs))
        self.assertEqual("awaiting_preparation", receipt["status"])
        with self.assertRaises(TaskGraphError):
            visual("preview")
        with self.assertRaises(TaskGraphError):
            visual("prepare", plan="docs/plans/other.md")
        self.assertEqual(receipt["canvas"], "prepared")
        self.assertTrue((self.source.parent / "xy-viewer/entry.js").is_file())
        self.assertTrue((self.source.parent / ".xy-prototype-entry").is_symlink())
        self.assertIn(b'xy-viewer/entry.js', self.source.read_bytes())
        self.assertEqual("stopped", prototype_service.service_status(self.root, task["id"])["status"])
        with patch.object(prototype_service, "open_service", side_effect=OSError("offline")):
            with self.assertRaisesRegex(TaskGraphError, "offline"):
                visual("prepare", plan=plan)
        self.assertFalse(write_guard.view(self.root))
        self.addCleanup(prototype_service.stop_service, self.root, task["id"])
        ready = visual("prepare", plan=plan)
        self.assertEqual("awaiting_visual", ready["status"])
        self.assertEqual([self.source.as_uri()], ready["delivery_urls"])
        return task, plan, projection, original, visual, ready

    def visual_decision(self, preview, text):
        self.turn(text)
        return dict(kind="visual", source=self.pm + "#" + preview["review_id"], outcome="approve",
                    quote=text, scope=preview["decision_scope"])

    def test_unique_visual_acceptance_requires_user_decision_and_accepts_natural_reply(self):
        task, _, _, _, visual, _ = self._prepared_visual()
        preview = visual("preview")
        self.assertEqual("visual", preview["decision_kind"])
        with self.assertRaises(TaskGraphError):
            visual("confirm")
        record = self.visual_decision(preview, "这版原型挺好，确认通过，继续吧")
        self.turn("另一个需求稍后讨论")
        self.assertEqual(preview["decision_scope"], visual("preview")["decision_scope"])
        self.assertEqual("accepted", visual("confirm", decision=record)["status"])
        with flow._plan(self.root, self.pm, write=False) as (state, _):
            review = state["tasks"][task["id"]]["review"]
            self.assertEqual(record, review["decision"])
            self.assertEqual(1, state["consumed"].count(review["event"]))
        with self.assertRaises(TaskGraphError):
            visual("confirm", decision=record)

    def test_visual_confirmation_is_current_and_cannot_stand_for_qa(self):
        from lib.documents import prototype_service
        from lib.harness.dispatch import session_workspace
        task, plan, projection, original, visual, ready = self._prepared_visual()
        topic = self.root / plan
        old = visual("preview")
        self.assertEqual(old["review_url"], ready["review_url"])
        prototype_service.stop_service(self.root, task["id"])
        old_record = self.visual_decision(old, "原型验收通过")
        with self.assertRaises(TaskGraphError):
            visual("confirm", decision=old_record)
        reopened = visual("prepare", plan=plan)
        self.assertNotEqual(old["review_url"], reopened["review_url"])
        with self.assertRaises(TaskGraphError):
            visual("confirm", decision=old_record)
        # Existing managed pages are copied without their external mount on subsequent revisions.
        isolated = self.home / "revised"
        session_workspace.create(self.root, isolated, task)
        self.assertEqual(plan, delivery.stage_prototype(isolated, task)["plan"])
        preview = visual("preview")
        self.assertNotEqual(old["decision_scope"], preview["decision_scope"])
        with self.assertRaises(TaskGraphError):
            visual("confirm", decision=old_record)
        record = self.visual_decision(preview, "确认这版原型没问题")
        digest = visual("confirm", decision=record)["visual_approval"]
        with self.assertRaises(TaskGraphError):
            visual("confirm", decision=record)
        prototype_service.stop_service(self.root, task["id"])
        for action, msg in (("pause", "先暂停一下这个任务"), ("resume", "继续推进刚才的任务")):
            self.turn(msg)
            flow.change(self.root, self.pm, action, dict(id=task["id"]))
        self.assertEqual("accepted", flow.view(self.root, self.pm)["tasks"][0]["status"])
        flow.change(self.root, self.pm, "documents", dict(id=task["id"], **projection))
        updated = original.replace("版本：v1", "版本：v2").replace("旧行为。", "新增原型。旧行为。").rstrip() + " " + digest + "\n"
        topic.write_text(updated.replace("打开设置。", "擅改范围。"))
        with self.assertRaises(TaskGraphError):
            flow.change(self.root, self.pm, "close", dict(id=task["id"], **projection))
        topic.write_text(updated)
        with self.assertRaisesRegex(TaskGraphError, "historical delivery"):
            flow.change(self.root, self.pm, "close", dict(id=task["id"], **projection))
        self.assertEqual("documenting", flow.view(self.root, self.pm)["tasks"][0]["status"])
        topic.write_text(updated.replace("新增原型。旧行为。", "新增原型。\n\n旧行为。"))
        flow.change(self.root, self.pm, "close", dict(id=task["id"], **projection))
        self.assertFalse(write_guard.view(self.root))
        self.assertEqual("closed", flow.view(self.root, self.pm)["tasks"][0]["status"])
        css = self.source.with_name("prototype.css")
        css.write_text(css.read_text() + "/* changed */")
        self.assertEqual("recheck_required", flow.view(self.root, self.pm, recheck=True)["tasks"][0]["status"])
