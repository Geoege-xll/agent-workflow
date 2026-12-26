"""只读反馈协议的行为用例：绑定真实来源，拒绝越界输入且不写回原型。"""

from __future__ import annotations

import copy
from functools import lru_cache
import zipfile
import json
import os
from pathlib import Path
from unittest import mock
import subprocess
import tempfile
import unittest
from urllib.parse import parse_qs, urlsplit

from lib.documents import validate_prototype_workspace as workspace
from lib.prototype import feedback
from tests.prototype.test_prototype_workspace import (
    PACK, PAGE_HTML, PROTOTYPE_RELATIVE, bind_requirement_documents,
    tree_snapshot, write_valid_project,
)


LEGACY_REVISION = "a99cd86356f5574fe99273b2cec323feea8a16af"


@lru_cache(maxsize=1)
def legacy_fixture():
    """CI直接读取固定真实旧包，不需要Git历史、旧安装或旧源码执行。"""
    with zipfile.ZipFile(Path(__file__).with_name("fixtures") / "prototype-review-v2.zip") as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    metadata = json.loads(entries["fixture.json"])
    if metadata["revision"] != LEGACY_REVISION: raise AssertionError("旧包来源提交不匹配")
    return metadata, entries


@lru_cache(maxsize=1)
def legacy_v3_fixture():
    """原3.0.2验收归档里的真实v3派生包及原源，不依赖新装配制造旧成功。"""
    with zipfile.ZipFile(Path(__file__).with_name("fixtures") / "prototype-review-v3.zip") as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    return json.loads(entries["fixture.json"]), entries


class PrototypeFeedbackTest(unittest.TestCase):
    def setUp(self) -> None:
        # 每个用例只保有当前最小项目；夹具复用真实校验器合同，不复制任何业务原型。
        self.temporary = tempfile.TemporaryDirectory(prefix="prototype-feedback-")
        self.addCleanup(self.temporary.cleanup)
        self.project = write_valid_project(Path(self.temporary.name)).resolve()
        self.plan, _ = bind_requirement_documents(self.project)
        self.page = (PROTOTYPE_RELATIVE / "settings.html").as_posix()
        page = self.project / self.page
        page.write_text(page.read_text().replace("<main>", "<main data-prototype-page-content>").replace('data-contract-for="open-settings-dialog"',
                        'id="open-contract" data-contract-for="open-settings-dialog" data-interface-ref="settings.read"'), encoding="utf-8")
        self.data_dir = Path(self.temporary.name).resolve() / "review-data"

    def prepare(self, **kwargs):
        return feedback.prepare_review(self.project, "project.yaml", "docs/plans/settings.md", "review-1", data_dir=self.data_dir, **kwargs)

    def validate(self, value, adapter="project.yaml"):
        return feedback.validate_feedback(self.project, adapter, value, data_dir=self.data_dir)

    def envelope(self):
        return self.envelope_v4()

    def test_prepare_url_requirements_and_current_changes_are_read_only(self):
        before = tree_snapshot(self.project)
        ready = self.prepare()
        self.assertEqual("ready", ready["status"])
        context = ready["context"]
        self.assertEqual({"schema_version", "request_id", "adapter", "prototype_root", "plan_source",
                          "plan_sha256", "requirements", "pages", "project_id", "adapter_sha256",
                          "navigation_sha256", "tool", "review_id", "source_kind"}, set(context))
        self.assertEqual(["REQ-001"], context["requirements"])
        url = urlsplit(ready["review_url"])
        self.assertEqual("file", url.scheme)
        fragment = parse_qs(url.fragment, strict_parsing=True)
        self.assertEqual({"page"}, set(fragment))
        self.assertEqual(["settings.html"], fragment["page"])
        self.assertTrue(Path(ready["bundle_path"]).is_dir())
        envelope = self.envelope()
        envelope["items"].append({**envelope["items"][0], "id": "opinion-2", "number": 8})
        current = self.validate(envelope)
        self.assertEqual("current", current["status"])
        group = current["changes"][0]
        self.assertEqual(envelope["items"][0]["target"], group["target"])
        self.assertEqual("open-contract", group["interaction_id"])
        self.assertEqual(["settings.read"], group["interface_refs"])
        self.assertEqual([{key: value for key, value in item.items() if key != "target"} for item in envelope["items"]], group["items"])
        self.assertIn("批准", current["notice"])
        self.assertEqual(before, tree_snapshot(self.project))

    def test_closed_schema_types_sizes_and_duplicate_ids(self):
        for raw in ['{"schema_version":1,"schema_version":1}', '{"items":NaN}', '[1]', '"' + 'x' * 1048576 + '"']:
            with self.subTest(raw=raw[:60]), self.assertRaises(ValueError):
                feedback.parse_feedback(raw.encode())

    def test_stale_plan_page_and_transitive_resource_fail_without_rebinding(self):
        for path in (self.plan, self.project / PROTOTYPE_RELATIVE / "prototype.css",
                     self.project / self.page):
            value = self.envelope()
            old = path.read_bytes()
            path.write_bytes(old + b"\n ")
            before = tree_snapshot(self.project)
            with self.subTest(path=path.name), self.assertRaises(ValueError):
                self.validate(value)
            self.assertEqual(before, tree_snapshot(self.project))
            path.write_bytes(old)

    def test_explicit_adapter_plan_and_prototype_boundary_even_without_navigation(self):
        # 原校验器按需检查导航；反馈必须无条件核对显式 adapter/plans/prototype 根。
        page = self.project / self.page
        page.write_text(PAGE_HTML.replace('data-contract-for="open-settings-dialog"',
                        'id="open-contract" data-contract-for="open-settings-dialog" data-interface-ref="settings.read"'), encoding="utf-8")
        self.assertEqual("ready", self.prepare()["status"])
        for plan in ("project.yaml", "docs/standards/out.md", "../settings.md", "/settings.md", "docs//plans/settings.md"):
            with self.subTest(plan=plan), self.assertRaises(ValueError):
                feedback.prepare_review(self.project, "project.yaml", plan, "review-1", data_dir=self.data_dir)
        (self.project / "other.yaml").write_text("docs:\n  plans: docs/plans/\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            feedback.prepare_review(self.project, "other.yaml", "docs/plans/settings.md", "review-1", data_dir=self.data_dir)
        duplicate = self.project / "duplicate.yaml"
        duplicate.write_bytes((self.project / "project.yaml").read_bytes() + b"\ndocs: # duplicate\n  plans: docs/plans/\n")
        with self.assertRaisesRegex(feedback.FeedbackError, "必须包含唯一 docs 配置"):
            feedback.prepare_review(self.project, duplicate.name, "docs/plans/settings.md", "review-1", data_dir=self.data_dir)
        value = self.envelope()
        value["context"] = {"prototype_root": "docs/elsewhere/prototype"}
        with self.assertRaises(ValueError):
            self.validate(value)
        with self.assertRaises(ValueError):
            self.validate(self.envelope(), "other.yaml")

    def test_unknown_target_requirement_and_interaction_are_rejected(self):
        original = self.envelope()
        for target in ({"scope": "node", "page": self.page, "locator": {"type": "id", "id": "missing"}},
                       {"scope": "node", "page": self.page, "locator": {"type": "source", "key": "source-" + "0" * 64}},
                       {"scope": "node", "page": "docs/standards/prototype/index.html", "locator": {"type": "id", "id": "open-settings-dialog"}}):
            value = copy.deepcopy(original)
            value["items"][0]["target"] = target
            with self.subTest(target=target), self.assertRaises(ValueError):
                self.validate(value)
        page = self.project / self.page
        page.write_text(page.read_text().replace("</main>", '<p id="open-settings-dialog">重复</p></main>'), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.prepare()

    def test_path_nodes_and_old_binding_are_rejected(self):
        for node in (self.plan, self.project / "project.yaml"):
            old = node.read_bytes()
            node.unlink()
            node.symlink_to(self.project / self.page)
            try:
                with self.subTest(node=node.name), self.assertRaises(ValueError):
                    self.prepare()
            finally:
                node.unlink()
                node.write_bytes(old)
        (self.project / ".agent-workflow").mkdir()
        (self.project / ".agent-workflow/runtime.json").write_text("{}")
        with self.assertRaises(ValueError):
            self.prepare()

    def test_context_is_bounded_and_paths_are_canonical(self):
        for pages in ([self.page, self.page], ["settings.html"], ["docs/standards/prototype/../prototype/settings.html"]):
            with self.subTest(pages=pages), self.assertRaises(ValueError):
                self.prepare(pages=pages)
        value = self.envelope()
        value["review"]["request_id"] = "x" * 9000
        with self.assertRaises(ValueError):
            self.validate(value)
        self.plan.write_text("# 需求\n" + "\n".join(f"REQ-{i:04}: 需求" for i in range(2000)), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "8 KiB"):
            self.prepare()

    def test_declared_contract_references_have_exact_node_ownership(self):
        page = self.project / self.page
        body = page.read_text().replace('data-interface-ref="settings.read"', '')
        body = body.replace(
            '<td>Open dialog</td>', '<td data-interface-ref="settings.read">Open dialog</td>')
        body = body.replace('<main>', '<main data-interface-ref="outside.contract">')
        page.write_text(body, encoding="utf-8")
        value = self.envelope()
        self.assertEqual("current", self.validate(value)["status"])
        group = self.validate(value)["changes"][0]
        self.assertEqual(["settings.read"], group["interface_refs"])
        self.assertNotIn("outside.contract", group["interface_refs"])
        page.write_text(body.replace('id="open-contract"', ''), encoding="utf-8")
        group = self.validate(self.envelope())["changes"][0]
        self.assertNotIn("interaction_id", group)
        self.assertEqual(["settings.read"], group["interface_refs"])
        page.write_text(body.replace('id="open-settings-dialog"', 'id=" open-settings-dialog "'), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.prepare()

    def test_page_limit_and_requirement_projection_cannot_be_forged(self):
        index = self.project / PROTOTYPE_RELATIVE / "index.html"
        for number in range(16):
            name = f"screen-{number}.html"
            (index.parent / name).write_text(PAGE_HTML.replace("<main>", "<main data-prototype-page-content>"), encoding="utf-8")
            index.write_text(index.read_text().replace('</nav>', f'<a href="{name}">页面</a></nav>'), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.prepare()
        selected = [(PROTOTYPE_RELATIVE / f"screen-{number}.html").as_posix() for number in range(16)]
        ready = self.prepare(pages=selected)
        self.assertEqual(16, len(ready["context"]["pages"]))
        value = {"schema_version": 4, "review": {key: ready["context"][key] for key in ("request_id", "review_id")}, "anchors": [], "items": []}
        value["context"] = {"requirements": ["REQ-999"]}
        with self.assertRaises(ValueError):
            self.validate(value)

    def test_hardlinks_nested_duplicate_keys_and_read_races_fail_closed(self):
        # snapshot 的安全属性也必须贯穿新入口，不因文件字节相同就信任硬链接或换入节点。
        backup = self.project / "hardlink-plan.md"
        os.link(self.plan, backup)
        try:
            with self.assertRaises(ValueError):
                self.prepare()
        finally:
            backup.unlink()
        with self.assertRaises(ValueError):
            feedback.parse_feedback(b'{"schema_version":1,"context":{"adapter":"a","adapter":"b"},"items":[]}')
        original = workspace.capture_selected_pages

        def mutate_after_validation(*args, **kwargs):
            result = original(*args, **kwargs)
            self.plan.write_bytes(self.plan.read_bytes() + b"changed")
            return result

        with mock.patch.object(workspace, "capture_selected_pages", side_effect=mutate_after_validation):
            with self.assertRaises(ValueError):
                self.prepare()
        alias = self.project.parent / "linked-project"
        alias.symlink_to(self.project, target_is_directory=True)
        with self.assertRaises(ValueError):
            feedback.prepare_review(alias, "project.yaml", "docs/plans/settings.md", "review-1", data_dir=self.data_dir)

    def test_cli_real_process_and_structured_failures_preserve_files(self):
        before = tree_snapshot(self.project)
        input_file = Path(self.temporary.name).resolve() / "feedback.json"
        envelope = json.dumps(self.envelope(), ensure_ascii=False)
        invalid = '{"schema_version":1,"schema_version":1}'
        common = ["--root", str(self.project), "--adapter", "project.yaml", "--data-dir", str(self.data_dir)]
        path = "lib/prototype/feedback_cli.py"
        command = ["bash", str(PACK / "lib/python_runtime.sh"), "-B", "-X", "utf8", str(PACK / path)]
        result = subprocess.run([*command, "prepare", *common, "--plan", "docs/plans/settings.md",
                                 "--request-id", "review-1", "--pages", self.page],
                                cwd=self.project, capture_output=True, text=True)
        self.assertEqual(0, result.returncode, result.stderr + result.stdout)
        self.assertEqual("ready", json.loads(result.stdout)["status"])
        for body, exit_code, status in ((envelope, 0, "current"), (invalid, 1, "error")):
            input_file.write_text(body, encoding="utf-8")
            result = subprocess.run([*command, "validate", *common, "--input", str(input_file)],
                                    cwd=self.project, capture_output=True, text=True)
            self.assertEqual(exit_code, result.returncode, result.stdout + result.stderr)
            self.assertEqual(status, json.loads(result.stdout)["status"])
            self.assertEqual(body, input_file.read_text())
        self.assertEqual(before, tree_snapshot(self.project))

    def test_old_feedback_is_refused_before_any_storage_lookup_or_project_reread(self):
        from lib.documents import prototype_review as review

        for version, loader in ((2, legacy_fixture), (3, legacy_v3_fixture)):
            context = loader()[0]["context"]
            value = {"schema_version": version, "context": context, "items": []}
            if version == 3:
                value["anchors"] = []
            raw = json.dumps(value, ensure_ascii=False)
            markdown = feedback.MARKDOWN_PAYLOAD_HEADING + "\n```json\n" + raw + "\n```\n"
            with self.subTest(version=version), mock.patch.object(review, "_data_root", side_effect=AssertionError("读取了旧反馈数据根")):
                with self.assertRaisesRegex(ValueError, "仅支持当前版本4或5"):
                    self.validate(value)
                for body in (raw, markdown):
                    with self.assertRaisesRegex(ValueError, "仅支持当前版本4或5"):
                        feedback.parse_feedback(body.encode())
            input_path = Path(self.temporary.name).resolve() / "archived-feedback.json"
            input_path.write_text(raw, encoding="utf-8")
            command = ["bash", str(PACK / "lib/python_runtime.sh"), "-B", "-X", "utf8", str(PACK / "lib/prototype/feedback_cli.py"),
                       "validate", "--root", str(self.project), "--adapter", "project.yaml",
                       "--input", str(input_path), "--data-dir", str(self.data_dir)]
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(1, result.returncode, result.stdout + result.stderr)
            self.assertIn("仅支持当前版本4或5", result.stdout)
            self.assertEqual(raw, input_path.read_text())
        self.assertFalse(self.data_dir.exists())

    def envelope_v4(self, pages=None):
        ready = feedback.prepare_review(self.project, "project.yaml", "docs/plans/settings.md", "review-1",
                pages or [self.page], data_dir=self.data_dir)
        target = {"scope": "node", "page": self.page, "locator": {"type": "id", "id": "open-settings-dialog"}}
        return {"schema_version": 4, "review": {key: ready["context"][key] for key in ("request_id", "review_id")},
                "anchors": [{"id": "anchor-1", "number": 3, "target": target}],
                "items": [{"id": "opinion-1", "number": 7, "operation": "modify", "target": target,
                           "message": "实际修改意见", "reference_ids": ["anchor-1"], "after_text": "打开设置"}]}

    def test_v4_long_requirement_labels_keep_all_real_ids_and_validate(self):
        """真实 prepare/validate 保留28个REQ；标签长度不能再挤掉合法需求。"""
        requirements = [f"REQ-{number:03}" for number in range(1, 29)]
        self.plan.write_text("# 需求\n" + "\n".join(f"{req}: " + "长需求说明" * 150 for req in requirements), encoding="utf-8")
        ready = feedback.prepare_review(self.project, "project.yaml", "docs/plans/settings.md", "long-req",
                [self.page], data_dir=self.data_dir)
        self.assertEqual(4, ready["context"]["schema_version"])
        self.assertEqual(requirements, ready["context"]["requirements"])
        self.assertLessEqual(len(feedback._json_bytes(ready["context"])), 8192)
        value = {"schema_version": 4, "review": {key: ready["context"][key] for key in ("request_id", "review_id")}, "anchors": [], "items": []}
        current = self.validate(value)
        self.assertEqual({"status", "review", "anchors", "changes", "notice"}, set(current))
        self.assertEqual("current", current["status"])
        self.assertNotIn("长需求", json.dumps(current, ensure_ascii=False))

    def test_current_requirement_marker_scopes_new_live_and_offline_reviews_without_rebinding_old_v4(self):
        from lib.documents import prototype_live as live
        from lib.documents import prototype_review as review

        body = ("# 旧项目名称 REQ-901\n\n## 需求与验收\n- REQ-902 原合同\n"
                "```md\n<!--\n### 当前有效需求\n- REQ-903 围栏示例\n```\n"
                "### 当前有效需求\n- **REQ-001** 与 REQ-904 的关联\n"
                "保留 `<!--` 作为语法示例。\n<!--\n- REQ-908 已退役的定义\n"
                "~~~md\n- REQ-909 注释内围栏示例\n~~~\n-->\n"
                "<!-- REQ-910 内联旧引用 -->\n| REQ-002 设置访问 | 支持快捷键 |\n#### REQ-003 设置退出\n"
                "### 历史合同 REQ-905\n- REQ-906 旧要求\n"
                "## 方案与原型关联\n原型映射 REQ-907。\n").encode("utf-8")
        self.plan.write_bytes(body)
        args = (self.project, "project.yaml", "docs/plans/settings.md", "review-marker", [self.page])
        source = self.project / self.page
        source.write_text(source.read_text().replace('id="open-settings-dialog"',
                'id="open-settings-dialog" data-req-ids="REQ-906"'), encoding="utf-8")

        offline = feedback.prepare_review(*args, data_dir=self.data_dir)["context"]
        online, _, _, _ = live.capture_live(*args, data_dir=self.data_dir)
        live.register_live(self.project, online, data_dir=self.data_dir)
        historical = ["REQ-901", "REQ-902", "REQ-001", "REQ-904", "REQ-908", "REQ-910",
                      "REQ-002", "REQ-003", "REQ-905", "REQ-906", "REQ-907"]

        def historical_context(context):
            # 原 context4 将同名标题视作普通 Markdown；原工具清单与完整 plan SHA
            # 保持不动，仅按发布时的完整目录重建该历史修订的真实身份。
            old = {**context, "requirements": historical}
            old["review_id"] = review.review_id(old)
            return old

        tool, assets = review.capture_tool()
        _, _, files, navigation = review.capture_review(*args, tool=tool, data_dir=self.data_dir)
        old_offline = historical_context(offline)
        review.publish_bundle(old_offline, files, assets, navigation, data_dir=self.data_dir)
        old_online = historical_context(online)
        live.register_live(self.project, old_online, data_dir=self.data_dir)

        def envelope(context, version):
            return {"schema_version": version, "anchors": [], "items": [],
                    "review": {key: context[key] for key in ("request_id", "review_id")}}

        for context in (offline, online):
            previous = {**context, "schema_version": 3}
            del previous["source_kind"]
            previous["review_id"] = review.review_id(previous)
            with self.assertRaises(ValueError):
                if context is offline:
                    review.publish_bundle(previous, files, assets, navigation, data_dir=self.data_dir)
                else:
                    live.register_live(self.project, previous, data_dir=self.data_dir)

        item = {"id": "item-1", "number": 1, "operation": "modify", "message": "修改设置",
                "target": {"scope": "node", "page": self.page,
                           "locator": {"type": "id", "id": "open-settings-dialog"}}}
        for current, old, version in ((offline, old_offline, 4), (online, old_online, 5)):
            with self.subTest(version=version):
                self.assertEqual(["REQ-001", "REQ-002", "REQ-003"], current["requirements"])
                self.assertEqual(review.digest(body), current["plan_sha256"])
                self.assertEqual(current["plan_sha256"], old["plan_sha256"])
                self.assertNotEqual(current["review_id"], old["review_id"])
                self.assertEqual("current", self.validate(envelope(current, version))["status"])
                with self.assertRaises(ValueError):
                    self.validate({**envelope(old, version), "items": [item]})
                with self.assertRaisesRegex(ValueError, "需求关联"):
                    self.validate({**envelope(current, version), "items": [item]})
        self.assertEqual(body, self.plan.read_bytes())

        self.plan.write_bytes(body + "历史说明修订。\n".encode("utf-8"))
        changed, _, _, _ = live.capture_live(*args, data_dir=self.data_dir)
        self.assertEqual(online["requirements"], changed["requirements"])
        self.assertNotEqual(online["plan_sha256"], changed["plan_sha256"])
        for context, version in ((offline, 4), (old_offline, 4), (online, 5), (old_online, 5)):
            with self.subTest(version=version, review=context["review_id"]), self.assertRaises(ValueError):
                self.validate(envelope(context, version))

    def test_unnumbered_plan_preserves_identity_and_cannot_authorize_invented_ids(self):
        from lib.documents import prototype_live as live
        args = (self.project, "project.yaml", "docs/plans/settings.md", "plain-plan", [self.page])
        self.plan.write_text("## 需求与验收\n确认后保存，取消不写入。\n")
        context, _, _, _ = live.capture_live(*args, data_dir=self.data_dir)
        self.assertEqual(context["requirements"], [])
        prepared = feedback.prepare_review(*args, data_dir=self.data_dir)
        envelope = {
            "schema_version": 4, "review": {k: prepared["context"][k] for k in ("review_id", "request_id")},
            "anchors": [], "items": [{"id": "item-1", "number": 1, "operation": "modify",
                "message": "显示取消状态", "target": {"scope": "page", "page": self.page}}]}
        self.assertEqual("current", feedback.validate_feedback(self.project, "project.yaml", envelope,
                                                              data_dir=self.data_dir)["status"])
        envelope["items"][0]["req_ids"] = ["REQ-999"]
        with self.assertRaises(ValueError):
            feedback.validate_feedback(self.project, "project.yaml", envelope, data_dir=self.data_dir)
        self.plan.write_text("确认后保存，取消后询问。")
        revised, _, _, _ = live.capture_live(*args, data_dir=self.data_dir)
        self.assertNotEqual(context["review_id"], revised["review_id"])
        self.plan.write_text("  \n")
        with self.assertRaises(ValueError):
            live.capture_live(*args, data_dir=self.data_dir)

    def test_new_review_rejects_empty_duplicate_and_misplaced_current_requirements(self):
        from lib.documents import prototype_live as live

        args = (self.project, "project.yaml", "docs/plans/settings.md", "review-marker", [self.page])
        for markdown, reason in (
            ("## 需求与验收\n### 当前有效需求\n参见 REQ-900。\n### 历史\n- REQ-900\n", "至少定义一个 REQ ID"),
            ("## 需求与验收\n### 当前有效需求\n- REQ-001\n### 当前有效需求\n- REQ-002\n", "须唯一"),
            ("## 方案与原型关联\n### 当前有效需求\n- REQ-001\n", "直接属于"),
        ):
            self.plan.write_text(markdown, encoding="utf-8")
            with self.subTest(markdown=markdown), self.assertRaisesRegex(ValueError, reason):
                feedback.prepare_review(*args, data_dir=self.data_dir)
            with self.subTest(markdown=markdown), self.assertRaisesRegex(ValueError, reason):
                live.capture_live(*args, data_dir=self.data_dir)

    def test_review_rereads_fences_using_the_current_source_contract(self):
        from lib.documents import prototype_live as live
        from lib.documents import prototype_review as review

        # 较短的同类标记、混用另一种围栏或带文字的伪闭栏都不能暴露示例内容。
        self.plan.write_bytes(b"REQ-001\r\n   ````md\r\n~~~\r\n```\r\nREQ-900\r\n```\r\n`````\r\n"
                              b"REQ-002\r\n~~~md\r\n~~~~text\r\nREQ-901\r\n~~~\r\nREQ-003\r\n")
        args = (self.project, "project.yaml", "docs/plans/settings.md", "review-1", [self.page])
        source = self.project / self.page
        source.write_text(source.read_text().replace('id="open-settings-dialog"',
                'id="open-settings-dialog" data-req-ids="REQ-900"'), encoding="utf-8")

        offline = feedback.prepare_review(*args, data_dir=self.data_dir)["context"]
        current_live, _, _, _ = live.capture_live(*args, data_dir=self.data_dir)
        live.register_live(self.project, current_live, data_dir=self.data_dir)
        contexts = (offline, current_live)
        self.assertEqual(2, len({context["review_id"] for context in contexts}))

        for context, version in zip(contexts, (4, 5)):
            envelope = {"schema_version": version, "anchors": [], "items": [],
                        "review": {key: context[key] for key in ("request_id", "review_id")}}
            self.assertEqual("current", self.validate(envelope)["status"])
            with self.assertRaises(ValueError):
                self.validate({**envelope, "schema_version": 5 if version == 4 else 4})
            envelope["items"] = [{"id": "item-1", "number": 1, "operation": "modify", "message": "修改设置",
                    "target": {"scope": "node", "page": self.page, "locator": {"type": "id", "id": "open-settings-dialog"}}}]
            self.assertEqual(["REQ-001", "REQ-002", "REQ-003"], context["requirements"])
            with self.assertRaisesRegex(ValueError, "需求关联"):
                self.validate(envelope)
        # 即使重新计算内容哈希，也不能将离线修订登记为活动源；只改协议字段
        # 或新增来源字段而沿用旧review_id，必须在发布或草稿重读前被识别。
        with self.assertRaisesRegex(ValueError, "来源种类"):
            live.register_live(self.project, offline, data_dir=self.data_dir)
        with self.assertRaisesRegex(ValueError, "身份"):
            live.register_live(self.project, {**offline, "source_kind": "live"}, data_dir=self.data_dir)

    def test_valueless_requirement_mapping_matches_empty_attribute(self):
        source = self.project / self.page
        original = source.read_text()
        for attribute in ("data-req-ids", 'data-req-ids=""'):
            with self.subTest(attribute=attribute):
                body = original.replace('id="open-settings-dialog"', f'id="open-settings-dialog" {attribute}')
                source.write_text(body, encoding="utf-8")
                current = self.validate(self.envelope_v4())
                self.assertNotIn("req_ids", current["changes"][0])
                self.assertEqual(body, source.read_text())
        source.write_text(original.replace('data-contract-for="open-settings-dialog"', "data-contract-for"),
                          encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "invalid contract mapping target"):
            self.prepare()

    def test_v4_grouped_source_associations_and_only_referenced_cross_page_anchors(self):
        source = self.project / self.page
        source.write_text(source.read_text().replace('id="open-settings-dialog"', 'id="open-settings-dialog" data-req-ids="REQ-001"'), encoding="utf-8")
        other = (PROTOTYPE_RELATIVE / "other.html").as_posix()
        (self.project / other).write_bytes(source.read_bytes())
        value = self.envelope_v4([self.page, other])
        other_anchor = {"id": "anchor-2", "number": 9, "target": {**value["anchors"][0]["target"], "page": other}}
        unused = {"id": "anchor-3", "number": 10, "target": {"scope": "node", "page": self.page, "locator": {"type": "id", "id": "settings-dialog"}}}
        value["anchors"].extend([other_anchor, unused])
        value["items"][0]["reference_ids"].append("anchor-2")
        value["items"].append({**value["items"][0], "id": "opinion-9", "number": 49, "message": "保留第二条独立意见"})
        before = copy.deepcopy(value)
        current = self.validate(value)
        self.assertEqual(value, before)
        self.assertEqual(value["anchors"][:2], current["anchors"])
        self.assertEqual(1, len(current["changes"]))
        group = current["changes"][0]
        self.assertEqual(["REQ-001"], group["req_ids"])
        self.assertEqual("open-contract", group["interaction_id"])
        self.assertEqual(["settings.read"], group["interface_refs"])
        self.assertEqual([{key: entry for key, entry in item.items() if key != "target"} for item in value["items"]], group["items"])
        self.assertEqual(1, json.dumps(group).count('"target"'))
        value["items"] = []
        current = self.validate(value)
        self.assertEqual(value["anchors"], current["anchors"])
        self.assertEqual([], current["changes"])
        # 匿名节点沿同一个真实source键精确定位，不能在新分组投影中
        # 被误当作ID或自动获得邻近节点的需求/接口关联。
        from lib.documents.prototype_targets import capture_targets
        metadata = capture_targets(other, (self.project / other).read_bytes())
        source_key = next(key for key, locator in metadata["source_keys"].items() if locator["type"] == "source")
        anonymous = {"scope": "node", "page": other, "locator": {"type": "source", "key": source_key}}
        value["anchors"] = [{"id": "anchor-anonymous", "number": 15, "target": anonymous}]
        value["items"] = [{"id": "anonymous-change", "number": 55, "operation": "delete", "target": anonymous,
                           "message": "", "reference_ids": ["anchor-anonymous"]}]
        current = self.validate(value)
        self.assertEqual(value["anchors"], current["anchors"])
        self.assertEqual(anonymous, current["changes"][0]["target"])
        self.assertEqual({"target", "items"}, set(current["changes"][0]))

    def test_v4_closed_fields_numbers_text_and_markdown(self):
        value = self.envelope_v4()
        mutations = [
            lambda v: v.update(context={}), lambda v: v["review"].update(bundle_path="/tmp/forged"),
            lambda v: v["review"].update(review_id="0" * 63), lambda v: v["review"].update(request_id="../escape"),
            lambda v: v["items"][0].update(req_ids=[]), lambda v: v["items"][0].update(interaction_id="open-contract"),
            lambda v: v["items"][0].update(interface_refs=[]), lambda v: v["items"][0].update(before_text="旧摘录"),
            lambda v: v["items"][0].update(comparison={"before_text": "a", "after_text": "b"}),
            lambda v: v["items"][0].update(number=True), lambda v: v["items"][0].update(number=9007199254740992),
            lambda v: v["items"][0].update(reference_ids=[]), lambda v: v["items"][0].update(reference_ids=["missing"]),
            lambda v: v["items"][0].update(after_text=""), lambda v: v["items"][0].update(after_text="x" * 4001),
            lambda v: v["items"][0].update(message=""), lambda v: v["items"][0].update(message="x" * 4001),
            lambda v: v["items"][0].update(operation="delete"),
            lambda v: v["items"][0].update(target={"scope": "page", "page": self.page}),
            lambda v: v["items"].append(copy.deepcopy(v["items"][0])),
            lambda v: v["anchors"].append({**v["anchors"][0], "id": "other-anchor", "number": 4}),
            lambda v: v.update(items=v["items"] * 257),
        ]
        for mutate in mutations:
            bad = copy.deepcopy(value); mutate(bad)
            with self.subTest(mutate=mutate), self.assertRaises(ValueError): self.validate(bad)
        markdown = feedback.MARKDOWN_PAYLOAD_HEADING + "\n```json\n" + json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n```\n"
        self.assertEqual(value, feedback.parse_feedback(markdown.encode()))
        self.assertEqual("current", self.validate(feedback.parse_feedback(markdown.encode()))["status"])
        for raw in ("# 同义摘要\n" + markdown, markdown + "额外文字", markdown + markdown,
                    markdown.replace('"number":7', '"number":7,"number":8'),
                    markdown.replace('"number":7', '"number":NaN'), " " * (1024 * 1024 + 1)):
            with self.subTest(raw=raw[:50]), self.assertRaises(ValueError): feedback.parse_feedback(raw.encode())
        # 删除可以没有正文；无显式来源关联的页面/整体不凭需求目录猜测关联。
        item = value["items"][0]; del item["after_text"]; del item["reference_ids"]
        item.update(operation="delete", message="")
        self.assertEqual("current", self.validate(value)["status"])
        item.update(operation="add", message="新增页面模块", target={"scope": "page", "page": self.page})
        self.assertEqual({"target", "items"}, set(self.validate(value)["changes"][0]))
        item.update(operation="modify", target={"scope": "global"})
        self.assertEqual({"target", "items"}, set(self.validate(value)["changes"][0]))

    def test_v4_reference_project_missing_bundle_and_changed_sources_fail_closed(self):
        value = self.envelope_v4()
        for replacement in ({"request_id": "missing-request"}, {"review_id": "0" * 64}):
            bad = copy.deepcopy(value); bad["review"].update(replacement)
            with self.subTest(replacement=replacement), self.assertRaises((ValueError, OSError)): self.validate(bad)
        other = write_valid_project(Path(self.temporary.name) / "other").resolve()
        bind_requirement_documents(other)
        with self.assertRaises((ValueError, OSError)):
            feedback.validate_feedback(other, "project.yaml", value, data_dir=self.data_dir)
        for source in (self.plan, self.project / self.page, self.project / "project.yaml",
                       self.project / PROTOTYPE_RELATIVE / "index.html", self.project / PROTOTYPE_RELATIVE / "prototype.css"):
            original = source.read_bytes(); source.write_bytes(original + b"\n ")
            snapshot = tree_snapshot(self.project)
            with self.subTest(source=source.name), self.assertRaises(ValueError): self.validate(value)
            self.assertEqual(snapshot, tree_snapshot(self.project))
            source.write_bytes(original)
        with self.assertRaises(ValueError): self.validate(value, "other.yaml")
        for version in (2, 3):
            bad = copy.deepcopy(value); bad["schema_version"] = version
            with self.subTest(version=version), self.assertRaises(ValueError): self.validate(bad)


if __name__ == "__main__":
    unittest.main()
