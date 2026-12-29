"""受管文件交付独立责任：真实目录、精确标签、窄依赖例外和条件发布负控。"""
from __future__ import annotations

import os
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from lib.documents import prototype_file_entry as entry
from lib.documents import prototype_review as review
from lib.documents import validate_prototype_workspace as workspace
from lib.documents.prototype_targets import inject_source_targets, capture_targets
from tests.prototype.test_prototype_live import live_fixture
from tests.prototype.test_prototype_workspace import bind_requirement_documents, tree_snapshot, write_valid_project


def _prepare_until_catalog(project, page, data, interrupt):
    """保留真实暂存和前序交换，在私有目录的 catalog 发布前注入故障。"""
    apply = entry.publication._apply

    def publish(row, target, staging):
        if (row["side"], row["kind"], row["name"]) == ("delivery", "file", "catalog.js"):
            interrupt()
        return apply(row, target, staging)

    with mock.patch.object(entry.publication, "_apply", publish):
        entry.prepare_delivery(project, "project.yaml", [page], data_dir=data)


class PrototypeFileEntryTest(unittest.TestCase):
    def setUp(self):
        # 夹具直接导入工作树源码，不能把外层验证器的实体包当成源码根。
        self.enterContext(mock.patch.dict(os.environ))
        os.environ.pop("AGENT_WORKFLOW_PLUGIN_ROOT", None)
        self.base, self.project, self.page, self.data = live_fixture()
        self.prototype = (self.project / self.page).parent

    def prepare(self, pages=None):
        return entry.prepare_delivery(self.project, "project.yaml", pages or [self.page], data_dir=self.data)

    def test_restore_portable_catalog_without_importing_dead_bindings(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            project = write_valid_project(home / "fixture").resolve()
            bind_requirement_documents(project)
            page = project / self.page
            second = page.with_name("other.html")
            second.write_bytes(page.read_bytes())
            both = [self.page, str(second.relative_to(project))]
            old = home / ".codex/plugins/data/xy-workflow-old/prototype-reviews"
            new = home / ".claude/plugins/data/xy-workflow-local/prototype-reviews"
            entry.prepare_delivery(project, "project.yaml", both, data_dir=old, group="业务/设置")
            link = page.parent / entry.MOUNT
            viewer = page.parent / entry.VIEWER
            original = second.read_bytes()
            shutil.rmtree(old)
            with mock.patch.object(Path, "home", return_value=home):
                def repair():
                    entry.prepare_delivery(project, "project.yaml", [self.page], data_dir=new)

                script = viewer / "file-page.js"
                before = script.read_bytes()
                script.write_bytes(b"local edit")
                with self.assertRaises(entry.PreparationError):
                    repair()
                self.assertEqual(script.read_bytes(), b"local edit")
                script.write_bytes(before)
                old_link = os.readlink(link)
                original_apply = entry.publication._apply
                def fail_page(row, target, staging):
                    if row["name"] == entry.MOUNT:
                        raise ValueError("interrupted")
                    return original_apply(row, target, staging)
                with mock.patch.object(entry.publication, "_apply", side_effect=fail_page):
                    with self.assertRaisesRegex(ValueError, "interrupted"):
                        repair()
                self.assertEqual(os.readlink(link), old_link)
                repair()
                self.assertFalse(old.exists())
                self.assertEqual(link.resolve(), new / review.project_id(project) / "delivery")
                link.unlink()
                repair()
                value = entry.require_prepared(project, "project.yaml", both, data_dir=new)
                self.assertEqual([p["path"] for p in value["pages"]], both)
                self.assertTrue(all(p["binding"] is None and len(p["groups"]) == 2 for p in value["pages"]))
                self.assertEqual(original, second.read_bytes())

    def test_historical_mount_is_diagnosed_without_reading_or_rewriting_its_root(self):
        from lib.prototype.feedback import validate_feedback
        from lib.documents.prototype_live import capture_live, register_live
        from lib.documents.prototype_service import open_service, service_status, stop_service

        with tempfile.TemporaryDirectory(prefix="prototype-old-mount-") as directory:
            base = Path(directory).resolve()
            project = write_valid_project(base / "project").resolve()
            bind_requirement_documents(project)
            page = project / self.page
            page.write_text(page.read_text().replace("<main>", "<main data-prototype-page-content>"))
            legacy, current = base / "legacy-review-root", base / "current-review-root"
            args = (project, "project.yaml", "docs/plans/settings.md", "preserved-history", [self.page])
            entry.prepare_delivery(project, "project.yaml", [self.page], data_dir=legacy)
            old_context, _, _, _ = capture_live(*args, data_dir=legacy)
            register_live(project, old_context, data_dir=legacy)
            value = {"schema_version": 5, "review": {key: old_context[key] for key in ("request_id", "review_id")},
                     "anchors": [], "items": []}
            mount = page.parent / entry.MOUNT
            old_link = os.readlink(mount)
            old_catalog = Path(old_link) / "catalog.js"
            old_catalog.write_bytes(b"unreadable historical catalog")
            project_before, archive_before = tree_snapshot(project), tree_snapshot(legacy)
            real = review._data_root

            def selected(data_dir, *, create):
                self.assertEqual(current, review.selected_data_dir(data_dir), "跨根读取历史挂载")
                return real(data_dir, create=create)

            with (mock.patch.object(review, "default_data_dir", return_value=current),
                  mock.patch.object(review, "_data_root", side_effect=selected)):
                for operation in (
                    lambda: entry.require_prepared(project, "project.yaml", [self.page]),
                    lambda: entry.prepare_delivery(project, "project.yaml", [self.page]),
                    lambda: open_service(*args),
                    lambda: workspace.capture_selected_pages(project, str(Path(self.page).parent), pages=[Path(self.page).name], adapter="project.yaml"),
                ):
                    with self.subTest(operation=operation), self.assertRaisesRegex(ValueError, "另一数据目录"):
                        operation()
                # 无法获准读取历史挂载时不得将实际历史服务误报成 stopped。
                for operation in (lambda: validate_feedback(project, "project.yaml", value),
                                  lambda: service_status(project, args[3]), lambda: stop_service(project, args[3])):
                    with self.assertRaisesRegex(ValueError, "另一数据目录"):
                        operation()
                self.assertFalse(current.exists())
            self.assertEqual(old_link, os.readlink(mount))
            self.assertEqual(project_before, tree_snapshot(project))
            self.assertEqual(archive_before, tree_snapshot(legacy))

    def test_official_counterpart_preserves_physical_mount_and_exact_review(self):
        from lib.documents.prototype_live import capture_live, register_live

        with tempfile.TemporaryDirectory(prefix="prototype-host-switch-") as directory:
            home = Path(directory).resolve()
            project = write_valid_project(home / "fixture").resolve()
            bind_requirement_documents(project)
            page = project / self.page
            page.write_text(page.read_text().replace("<main>", "<main data-prototype-page-content>"))
            previous = home / ".claude/plugins/data/xy-workflow/prototype-reviews"
            current = home / ".codex/plugins/data/xy-workflow/prototype-reviews"
            entry.prepare_delivery(project, "project.yaml", [self.page], data_dir=previous)
            args = (project, "project.yaml", "docs/plans/settings.md", "cross-host", [self.page])
            context, _, _, _ = capture_live(*args, data_dir=previous)
            register_live(project, context, data_dir=previous)
            link = page.parent / entry.MOUNT
            old = (os.readlink(link), link.lstat().st_ino)
            with (mock.patch.object(Path, "home", return_value=home),
                  mock.patch.object(review, "default_data_dir", return_value=current)):
                self.assertEqual(previous, entry.prepared_delivery(project, "project.yaml", [self.page])[1])
                self.assertEqual(previous, review.request_data_dir(project, "cross-host",
                                 review_id=context["review_id"], live=True))
                workspace.capture_selected_pages(project, str(Path(self.page).parent),
                                                pages=[Path(self.page).name], adapter="project.yaml")
                entry.prepare_delivery(project, "project.yaml", [self.page])
                self.assertFalse(current.exists())
                with self.assertRaisesRegex(ValueError, "另一数据目录"):
                    entry.prepare_delivery(project, "project.yaml", [self.page], data_dir=current)
            self.assertEqual(old, (os.readlink(link), link.lstat().st_ino))

    def test_exact_tag_ignores_comment_example_and_preserves_original_source_keys(self):
        body = ('<!doctype html><html><head><!--' + entry.ENTRY + '-->' + entry.ENTRY + '</head><body><main data-prototype-page-content><p>中文匿名节点</p></main></body></html>').encode()
        self.assertTrue(entry.entry_present(body))
        metadata = capture_targets(self.page, body)
        rendered = entry.strip_entry(inject_source_targets(self.page, body))
        self.assertIn(b"<!--" + entry.ENTRY.encode() + b"-->", rendered)
        for key in metadata["source_keys"]: self.assertIn(key.encode(), rendered)
        self.assertFalse(entry.entry_present(rendered))
        self.assertFalse(entry.entry_present(("<!--" + entry.ENTRY + "-->").encode()))
        for bad in (entry.ENTRY.replace('charset="utf-8"', 'charset="UTF-8"'), '<script>1</script>' + entry.ENTRY,
                    entry.ENTRY + entry.ENTRY):
            with self.assertRaises(entry.PreparationError): entry.entry_present(bad.encode())

    def test_presentation_uses_declared_frame_without_guessing(self):
        self.assertEqual({"platform": "", "display": "", "viewport": None, "plan_source": "", "groups": None}, entry.presentation(b"<body><div></div></body>"))
        declared = b'<body data-prototype-platform="ios" data-prototype-display="fixed"><div class="prototype-frame" style="--prototype-frame-width:390px;--prototype-frame-height:844px"></div></body>'
        self.assertEqual({"width": 390, "height": 844}, entry.presentation(declared)["viewport"])
        for invalid in (b"-1px", b"99999px", b"100%", b"var(--width)"):
            self.assertIsNone(entry.presentation(declared.replace(b"390px", invalid))["viewport"])

    def test_delivery_groups_preserve_old_registration_and_explicit_hierarchy(self):
        def register(group=None):
            entry.prepare_delivery(self.project, "project.yaml", [self.page], data_dir=self.data, group=group)
            value = entry.require_prepared(self.project, "project.yaml", [self.page], data_dir=self.data)
            return [item["label"] for item in value["pages"][0]["groups"]]

        # 旧稿一轮显式归组即可。随后单页重新登记和更新工具均不能丢掉已确认的层级。
        self.assertEqual(["用户端", "订单"], register("用户端/订单"))
        first = (self.project / self.page).read_bytes()
        self.assertEqual(["用户端", "订单"], register())
        self.assertEqual(first, (self.project / self.page).read_bytes())
        self.assertEqual([], register(""))
        file = self.project / self.page
        file.write_bytes(first.replace(b"<body", '<body data-prototype-group="门店/订单"'.encode(), 1))
        self.assertEqual(["门店", "订单"], register())
        with self.assertRaisesRegex(ValueError, "冲突"):
            register("用户端/订单")

    def test_prepare_idempotence_trusted_mount_catalog_binding_and_fingerprint(self):
        self.prepare()
        before = tree_snapshot(self.project)
        self.assertEqual("prepared", self.prepare()["status"])
        self.assertEqual(before, tree_snapshot(self.project))
        catalog = entry.require_prepared(self.project, "project.yaml", [self.page], data_dir=self.data)
        self.assertEqual({"schema_version", "project_id", "directory_sha256", "tool", "pages"}, set(catalog))
        self.assertEqual(1, (self.project / self.page).read_text().count(entry.ENTRY))
        with review.selected_mount_data_dir(self.project, self.data):
            source = workspace.capture_selected_pages(self.project, str(Path(self.page).parent), pages=[Path(self.page).name], adapter="project.yaml")
        self.assertFalse(any(entry.MOUNT in name for name in source["files"]))
        fingerprint = source["pages"][0]["dependency_fingerprint"]
        context = {"project_id": catalog["project_id"], "request_id": "public-binding", "review_id": "f" * 64}
        entry.publish_binding(self.project, "project.yaml", [self.page], context, {"instance": "a" * 48, "port": 43210}, data_dir=self.data)
        with review.selected_mount_data_dir(self.project, self.data):
            current = workspace.capture_selected_pages(self.project, str(Path(self.page).parent), pages=[Path(self.page).name], adapter="project.yaml")
        self.assertEqual(fingerprint, current["pages"][0]["dependency_fingerprint"])
        text = (self.prototype / entry.MOUNT / "catalog.js").read_text()
        for forbidden in ("token", "management", str(self.project), "argv", "active_request"):
            self.assertNotIn(forbidden, text)
        self.assertFalse(any(path.suffix == ".html" for path in (self.data / catalog["project_id"] / "delivery").iterdir()))

    @staticmethod
    def historical_file_tool(version):
        """构造已冻结17项schema的有界测试输入，不把它冒称历史发行运行时。"""
        _, captured = review.capture_tool(format_version=5)
        # 这是旧发布schema的fixture数据，独立于当前LIVE名单；今后当前包再新增资产
        # 不能悄悄进入历史测试输入，也不能靠引用生产私有常量掩盖历史名单被改动。
        historical_names = (
            "delivery.html", "review.html", "live-workspace.js", "live-connection.js",
            "canvas-host.js", "live.css", "workspace.css", "review-state.js", "review-camera.js",
            "feedback.js", "feedback.css", "page-shell.js", "THIRD_PARTY_NOTICES.txt",
            "file-entry.js", "file-delivery.js", "file-page.js", "canvas-presentation.js",
        )
        tools = {"tool/" + name: captured["tool/" + name] for name in historical_names}
        raw_version = (version + "\n").encode()
        tools["tool/version.txt"] = raw_version
        assets = {name.removeprefix("tool/"): body for name, body in tools.items()
                  if name != "tool/version.txt"}
        # 真实3.0.5 helper→当前helper的原字节升级另有发行证据；此处执行生产发布/
        # 验证路径，专门保护封闭名单、version/catalog绑定、完整摘要与补偿边界。
        return {"version": version, "payload_sha256": review._payload(raw_version, assets, format_version=5)}, tools

    def verify_current_mount(self):
        fd = workspace._open_root(self.prototype, "受管历史工具负控")
        try:
            return entry.verify_mount(fd, self.project, str(Path(self.page).parent), expected_data_dir=self.data)
        finally:
            os.close(fd)

    def test_old_file_tool_schema_is_diagnosed_without_rewriting_original(self):
        self.prepare()
        catalog = self.verify_current_mount()
        published = Path(os.readlink(self.prototype / entry.MOUNT))
        original_catalog = (published / "catalog.js").read_bytes()
        original_links = {name: os.readlink(published / name) for name in ("entry.js", "shell.js", "assets")}
        for version in ("3.0.4", "3.0.5"):
            with self.subTest(version=version):
                tool, tools = self.historical_file_tool(version)
                # Construct the exact old tool closure in the fixture; the production
                # prepare path cannot publish or upgrade that format anymore.
                cache = entry._publish_cache(self.data, tool, tools)
                try:
                    (published / "catalog.js").write_bytes(entry._catalog_bytes({**catalog, "tool": tool}))
                    for name, destination in (("entry.js", cache / "file-entry.js"), ("shell.js", cache / "shell.js"), ("assets", cache)):
                        path = published / name
                        path.unlink(); path.symlink_to(destination)
                    before, cache_before = tree_snapshot(self.project), tree_snapshot(self.data)
                    with self.assertRaisesRegex(entry.PreparationError, "不是当前格式"):
                        self.verify_current_mount()
                    with self.assertRaisesRegex(entry.PreparationError, "不是当前格式"):
                        self.prepare()
                    self.assertEqual(before, tree_snapshot(self.project))
                    self.assertEqual(cache_before, tree_snapshot(self.data))
                finally:
                    (published / "catalog.js").write_bytes(original_catalog)
                    for name, target in original_links.items():
                        path = published / name
                        path.unlink(); path.symlink_to(target)

    def test_file_tool_schema_never_accepts_missing_unknown_or_tampered_assets(self):
        """当前闭包缺主题、出现未知项或摘要改变均保持拒绝。"""
        self.prepare()
        original = (self.project / self.page).read_bytes()
        cache = self.prototype / entry.MOUNT / "assets"
        for missing in (("tool-theme.css",), ("tool-theme.css", "solid-glass-LICENSE.txt")):
            saved = {name: ((cache / name).read_bytes(), (cache / name).stat().st_mode & 0o777) for name in missing}
            try:
                for name in missing: (cache / name).unlink()
                with self.subTest(missing=missing), self.assertRaises(entry.PreparationError):
                    self.verify_current_mount()
            finally:
                for name, (body, mode) in saved.items():
                    (cache / name).write_bytes(body); (cache / name).chmod(mode)
        for name, body in (("unknown.js", b"unknown"), ("file-page.js", b"changed"), ("shell.js", b"changed"), ("version.txt", b"3.0.6\n")):
            path = cache / name
            before = path.read_bytes() if path.exists() else None
            mode = path.stat().st_mode & 0o777 if path.exists() else None
            try:
                if mode is not None: path.chmod(0o600)
                path.write_bytes(body)
                with self.subTest(changed=name), self.assertRaises(entry.PreparationError):
                    self.verify_current_mount()
            finally:
                if before is None: path.unlink()
                else: path.write_bytes(before); path.chmod(mode)
        self.assertEqual(original, (self.project / self.page).read_bytes())

    def test_tampering_mount_cache_tag_and_hardlink_rejected_without_source_mutation(self):
        self.prepare()
        original = (self.project / self.page).read_bytes()
        mount = self.prototype / entry.MOUNT
        destination = os.readlink(mount)
        try:
            mount.unlink(); mount.symlink_to(self.prototype)
            with self.assertRaises(entry.PreparationError): entry.require_prepared(self.project, "project.yaml", [self.page], data_dir=self.data)
        finally:
            mount.unlink(); mount.symlink_to(destination)
        cache_file = mount / "assets" / "file-page.js"
        body = cache_file.read_bytes(); mode = cache_file.stat().st_mode & 0o777
        try:
            cache_file.chmod(0o600); cache_file.write_bytes(body + b"\nchanged")
            with self.assertRaises(entry.PreparationError): entry.require_prepared(self.project, "project.yaml", [self.page], data_dir=self.data)
        finally: cache_file.write_bytes(body); cache_file.chmod(mode)
        try:
            (self.project / self.page).write_bytes(original.replace(b'charset="utf-8"></script>', b'charset="UTF-8"></script>', 1))
            before = tree_snapshot(self.project)
            with self.assertRaises(ValueError): self.prepare()
            self.assertEqual(before, tree_snapshot(self.project))
        finally: (self.project / self.page).write_bytes(original)
        linked = self.base / "file-core-negative-hardlink"
        try:
            os.link(self.project / self.page, linked)
            with self.assertRaises(ValueError): entry.require_prepared(self.project, "project.yaml", [self.page], data_dir=self.data)
        finally: linked.unlink(missing_ok=True)

    def test_portable_delivery_has_no_live_bindings_and_preserves_business_home(self):
        self.prepare()
        home = self.prototype / "index.html"
        before = home.read_bytes() if home.exists() else None
        try:
            home.unlink(missing_ok=True)
            self.prepare()
            self.assertFalse(home.exists())
            home.write_bytes(b"business home")
            self.prepare()
            self.assertEqual(b"business home", home.read_bytes())
            viewer = self.prototype / entry.VIEWER
            self.assertFalse(viewer.is_symlink())
            self.assertTrue(all(f.is_file() and not f.is_symlink() for f in viewer.iterdir()))
            raw = (viewer / "catalog.js").read_bytes()
            catalog = json.loads(raw[len(entry.CATALOG_PREFIX):-3])
            self.assertTrue(catalog["portable"])
            self.assertTrue(all(page["binding"] is None for page in catalog["pages"]))
            for key in (b"review_id", b"request_id", b"instance", b"127.0.0.1", str(self.base).encode()):
                self.assertNotIn(key, raw)
            tool = viewer / "file-page.js"
            original = tool.read_bytes()
            tool.unlink()
            with self.assertRaises(entry.PreparationError):
                entry.require_prepared(self.project, "project.yaml", [self.page], data_dir=self.data)
            self.prepare()
            self.assertEqual(original, tool.read_bytes())
            try:
                tool.write_bytes(b"local edits")
                with self.assertRaises(entry.PreparationError):
                    self.prepare()
                self.assertEqual(b"local edits", tool.read_bytes())
            finally:
                tool.write_bytes(original)
        finally:
            if before is not None:
                home.write_bytes(before)
            else:
                home.unlink(missing_ok=True)

    def test_mixed_catalog_only_shares_prepared_pages_and_rejects_viewer_swap(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            project = write_valid_project(base / "project").resolve()
            bind_requirement_documents(project)
            page = project / self.page
            page.write_text(page.read_text().replace("<main>", "<main data-prototype-page-content>"))
            other = page.with_name("details.html")
            other.write_bytes(page.read_bytes())
            paths = [self.page, other.relative_to(project).as_posix()]
            data = base / "private"
            viewer = page.parent / entry.VIEWER
            entry.prepare_delivery(project, "project.yaml", paths, data_dir=data, legacy=True)
            self.assertFalse(viewer.exists())
            original = page.read_bytes()
            self.assertIn(entry.LEGACY_ENTRY.encode(), original)
            catalog = page.parent / entry.MOUNT / "catalog.js"
            previous = catalog.read_bytes()
            apply = entry.publication._apply
            competing = []

            def swap(row, target, staging):
                apply(row, target, staging)
                if (row["side"], row["kind"], row["name"]) == ("project", "viewer", entry.VIEWER):
                    self.assertTrue((viewer / "catalog.js").is_file())
                    viewer.rename(base / "moved")
                    shutil.copytree(base / "moved", viewer)
                    (viewer / "entry.js").write_bytes(b"concurrent edit")
                    competing.append(tree_snapshot(viewer))

            with mock.patch.object(entry.publication, "_apply", swap):
                with self.assertRaises(ValueError):
                    entry.prepare_delivery(project, "project.yaml", paths[:1], data_dir=data)
            self.assertEqual(1, len(competing))
            self.assertEqual(competing[0], tree_snapshot(viewer))
            self.assertEqual(original, page.read_bytes())
            self.assertEqual(original, other.read_bytes())
            self.assertEqual(previous, catalog.read_bytes())
            # 由竞争者移走自己的目录，再从旧页续接。重试也不能改动竞争者的文件。
            viewer.rename(base / "competing")
            entry.prepare_delivery(project, "project.yaml", paths[:1], data_dir=data)
            self.assertEqual(competing[0], tree_snapshot(base / "competing"))
            self.assertFalse((page.parent / entry.publication.JOURNAL).exists())
            self.assertEqual(entry.prepared_page(original), page.read_bytes())
            self.assertEqual(original, other.read_bytes())
            self.assertEqual(2, len(entry.require_prepared(project, "project.yaml", paths, data_dir=data)["pages"]))
            def shared():
                raw = (viewer / "catalog.js").read_bytes()
                return [p["name"] for p in json.loads(raw[len(entry.CATALOG_PREFIX):-3])["pages"]]
            self.assertEqual([page.name], shared())
            other.write_bytes(entry.prepared_page(original))
            with self.assertRaises(entry.PreparationError):
                entry.require_prepared(project, "project.yaml", paths, data_dir=data)
            other.write_bytes(original)
            entry.prepare_delivery(project, "project.yaml", paths[1:], data_dir=data)
            self.assertEqual([page.name, other.name], shared())
            viewer.rename(base / "lost")
            new = page.with_name("new.html")
            new.write_bytes(entry.strip_entry(original))
            entry.prepare_delivery(project, "project.yaml", [new.relative_to(project).as_posix()], data_dir=data)
            self.assertEqual([page.name, other.name, new.name], shared())
            entry.require_prepared(project, "project.yaml", paths, data_dir=data)

    def test_dangling_legacy_mount_repairs_only_the_selected_project(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            project = write_valid_project(base).resolve()
            bind_requirement_documents(project)
            page = project / self.page
            original = page.read_bytes()
            page.write_bytes(entry.prepared_page(original, legacy=True))
            mount = page.parent / entry.MOUNT
            data = base / "private"
            target = data / review.project_id(project) / "delivery"
            mount.symlink_to(target)
            before = tree_snapshot(project)
            for options in (dict(data_dir=base / "foreign"), dict(data_dir=data, legacy=True)):
                with self.subTest(options=options), self.assertRaises(entry.PreparationError):
                    entry.prepare_delivery(project, "project.yaml", [self.page], **options)
                self.assertEqual(before, tree_snapshot(project))
            self.assertFalse((base / "foreign").exists())
            viewer = page.parent / entry.VIEWER
            journal = page.parent / entry.publication.JOURNAL
            originals = tree_snapshot(page), tree_snapshot(mount)
            interrupt = mock.Mock(side_effect=ValueError("interrupted"))
            with self.assertRaisesRegex(ValueError, "interrupted"):
                _prepare_until_catalog(project, self.page, data, interrupt)
            interrupt.assert_called_once_with()
            self.assertEqual(originals, (tree_snapshot(page), tree_snapshot(mount)))
            self.assertFalse(viewer.exists())
            self.assertFalse(journal.exists())
            self.assertEqual([], list(target.iterdir()))

            # 进程直接退出时没有异常收尾，下一次准备只能靠落盘日志恢复。
            crash = """
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from tests.prototype.test_prototype_file_entry import _prepare_until_catalog
_prepare_until_catalog(Path(sys.argv[2]), sys.argv[3], Path(sys.argv[4]), lambda: os._exit(73))
"""
            stopped = subprocess.run([sys.executable, "-IB", "-c", crash, Path(__file__).resolve().parents[2],
                                      project, self.page, data], cwd=base, capture_output=True, timeout=30)
            self.assertEqual(73, stopped.returncode, stopped.stderr)
            self.assertTrue(journal.is_dir())
            self.assertTrue((viewer / "catalog.js").is_file())
            self.assertFalse((target / "catalog.js").exists())
            self.assertEqual(originals, (tree_snapshot(page), tree_snapshot(mount)))
            with self.assertRaises(entry.PreparationError):
                entry.require_prepared(project, "project.yaml", [self.page], data_dir=data)

            entry.prepare_delivery(project, "project.yaml", [self.page], data_dir=data)
            self.assertFalse(journal.exists())
            self.assertEqual(target, mount.readlink())
            self.assertEqual(entry.prepared_page(original), page.read_bytes())
            entry.require_prepared(project, "project.yaml", [self.page], data_dir=data)
            recovered = tree_snapshot(project), tree_snapshot(target)
            entry.prepare_delivery(project, "project.yaml", [self.page], data_dir=data)
            self.assertEqual(recovered, (tree_snapshot(project), tree_snapshot(target)))

            foreign = write_valid_project(base / "foreign-project")
            bind_requirement_documents(foreign)
            ((foreign / self.page).parent / entry.MOUNT).symlink_to(target)
            unrelated = tree_snapshot(foreign)
            with self.assertRaises(entry.PreparationError):
                entry.prepare_delivery(foreign, "project.yaml", [self.page], data_dir=data)
            self.assertEqual(unrelated, tree_snapshot(foreign))
            self.assertFalse((data / review.project_id(foreign)).exists())
            self.assertEqual(recovered, (tree_snapshot(project), tree_snapshot(target)))

    def test_legacy_entry_upgrade_preserves_exact_business_bytes(self):
        self.prepare()
        path = self.project / self.page
        original = path.read_bytes()
        legacy = original.replace(entry.ENTRY.encode(), entry.LEGACY_ENTRY.encode(), 1)
        self.assertEqual(entry.strip_entry(original), entry.strip_entry(legacy))
        self.assertEqual(original, entry.prepared_page(legacy))
        path.write_bytes(legacy)
        try:
            self.prepare()
            self.assertEqual(original, path.read_bytes())
        finally:
            path.write_bytes(original)

    def test_cas_conflict_does_not_overwrite_user_bytes(self):
        fd = workspace._open_root(self.prototype, "条件写入负控")
        try:
            original = review._read_at(fd, Path(self.page).name)
            with self.assertRaisesRegex(ValueError, "用户修改已保留"):
                entry._cas(fd, Path(self.page).name, original + b"wrong expected", b"must not write")
            self.assertEqual(original, review._read_at(fd, Path(self.page).name))
        finally: os.close(fd)

    def test_open_requires_explicit_preparation_and_page_bindings_merge(self):
        from lib.documents.prototype_service import open_service
        self.prepare()
        path = self.project / self.page
        source = path.read_bytes()
        try:
            path.write_bytes(entry.strip_entry(source))
            before = tree_snapshot(self.project)
            with self.assertRaises(entry.PreparationError) as caught:
                open_service(self.project, "project.yaml", "docs/plans/settings.md", "not-prepared", [self.page], data_dir=self.data)
            self.assertEqual("preparation_required", caught.exception.code)
            self.assertEqual(before, tree_snapshot(self.project))
        finally: path.write_bytes(source)
        details = str(Path(self.page).with_name("details.html"))
        self.prepare([details])
        value = entry.require_prepared(self.project, "project.yaml", [self.page, details], data_dir=self.data)
        for page, request, digit in ((self.page, "page-a", "a"), (details, "page-b", "b")):
            context = {"project_id": value["project_id"], "request_id": request, "review_id": digit * 64}
            entry.publish_binding(self.project, "project.yaml", [page], context, {"instance": digit * 48, "port": 43210}, data_dir=self.data)
        merged = entry.require_prepared(self.project, "project.yaml", [self.page, details], data_dir=self.data)
        self.assertEqual({self.page: "page-a", details: "page-b"}, {page["path"]: page["binding"]["request_id"] for page in merged["pages"]})
        entry.withdraw_binding(self.project, dict(context=context, instance="f" * 48), self.data)
        self.assertEqual(merged, entry.require_prepared(self.project, "project.yaml", [details], data_dir=self.data))
        entry.withdraw_binding(self.project, dict(context=context, instance="b" * 48), self.data)
        result = entry.require_prepared(self.project, "project.yaml", [details], data_dir=self.data)
        bindings = {page["path"]: page["binding"] for page in result["pages"]}
        self.assertIsNone(bindings[details])
        self.assertEqual(bindings[self.page]["request_id"], "page-a")

    def test_multifile_failure_restores_unchanged_output_and_preserves_user_edit(self):
        details = str(Path(self.page).with_name("details.html"))
        self.prepare([self.page, details])
        paths = [self.project / page for page in (self.page, details)]
        originals = [path.read_bytes() for path in paths]
        catalog_path = self.prototype / entry.MOUNT / "catalog.js"
        old_catalog = catalog_path.read_bytes()
        real_apply = entry.publication._apply
        try:
            first = entry.strip_entry(originals[0]).replace(b"<title>Settings</title>", b"<title>Transaction</title>")
            second = entry.strip_entry(originals[1])
            paths[0].write_bytes(first); paths[1].write_bytes(second)
            user_edit = second + b"\n<!-- user concurrent edit -->"
            def fail_second(row, target, staging):
                if row["name"] == paths[1].name:
                    paths[1].write_bytes(user_edit)
                    raise ValueError("预定负控：第二原稿发生并发修改")
                return real_apply(row, target, staging)
            with mock.patch.object(entry.publication, "_apply", side_effect=fail_second):
                with self.assertRaisesRegex(ValueError, "预定负控"): self.prepare([self.page, details])
            self.assertEqual(first, paths[0].read_bytes())
            self.assertEqual(user_edit, paths[1].read_bytes())
            self.assertEqual(old_catalog, catalog_path.read_bytes())
        finally:
            for path, original in zip(paths, originals): path.write_bytes(original)

    def test_prepared_source_is_consumable_by_v4_without_copying_file_entry(self):
        from lib.prototype.feedback import prepare_review, validate_feedback
        self.prepare()
        before = (self.project / self.page).read_bytes()
        ready = prepare_review(self.project, "project.yaml", "docs/plans/settings.md", "prepared-v4", [self.page], data_dir=self.data)
        context = ready["context"]
        with review._request_directory(context, self.data, create=False) as (_, fd):
            bundle = review._read_at(fd, context["review_id"] + "/project/" + self.page)
        self.assertNotIn(entry.ENTRY.encode(), bundle)
        self.assertIn(b"data-prototype-review-source=", bundle)
        self.assertEqual(before, (self.project / self.page).read_bytes())
        self.assertEqual("current", validate_feedback(self.project, "project.yaml", {"schema_version": 4,
            "review": {key: context[key] for key in ("request_id", "review_id")}, "anchors": [], "items": []}, data_dir=self.data)["status"])
        path = self.project / self.page
        try:
            # 同provider原地验证无tag公开prepare；以旧装配的identity-strip投影比较
            # 完整派生字节，证明兼容分支没有为新入口改变原本无tag的V4输出。
            path.write_bytes(entry.strip_entry(before))
            legacy = prepare_review(self.project, "project.yaml", "docs/plans/settings.md", "untagged-v4", [self.page], data_dir=self.data)
            tool, tools = review.capture_tool()
            current, _, files, navigation = review.capture_review(self.project, "project.yaml", "docs/plans/settings.md", "untagged-v4", [self.page], tool=tool, data_dir=self.data)
            with mock.patch.object(entry, "strip_entry", side_effect=lambda value: value):
                unchanged = review._assemble(current, files, tools, navigation)
            self.assertEqual(unchanged["project/" + self.page], (Path(legacy["bundle_path"]) / "project" / self.page).read_bytes())
            self.assertEqual("current", validate_feedback(self.project, "project.yaml", {"schema_version": 4,
                "review": {key: current[key] for key in ("request_id", "review_id")}, "anchors": [], "items": []}, data_dir=self.data)["status"])
        finally: path.write_bytes(before)

    def test_directory_digest_and_public_field_bounds_fail_closed(self):
        self.prepare()
        path = self.prototype / entry.MOUNT / "catalog.js"
        raw = path.read_bytes()
        value = json.loads(raw[len(entry.CATALOG_PREFIX):-3])
        expected = hashlib.sha256((self.prototype.as_uri() + "/").encode("utf-8")).hexdigest()
        self.assertEqual(expected, value["directory_sha256"])
        try:
            for change in ({"directory_sha256": "f" * 64}, {"token": "not-public"}):
                path.write_bytes(entry.CATALOG_PREFIX + review.json_bytes({**value, **change}) + b");\n")
                with self.assertRaises(entry.PreparationError): entry.require_prepared(self.project, "project.yaml", [self.page], data_dir=self.data)
            for size, accepted in ((1, True), (16384, True), (0, False), (16385, False), (True, False)):
                registered = next(page for page in value["pages"] if page["path"] == self.page)
                page = {**registered, "label": "长" * 1024, "viewport": {"width": size, "height": size}}
                path.write_bytes(entry.CATALOG_PREFIX + review.json_bytes({**value, "pages": [page]}) + b");\n")
                if accepted:
                    # Valid catalog fields still require an identical portable projection.
                    valid = entry._catalog_bytes({**value, "pages": [page]})
                    self.assertEqual(valid, path.read_bytes())
                    with self.assertRaisesRegex(entry.PreparationError, "catalog.js"):
                        entry.require_prepared(self.project, "project.yaml", [self.page], data_dir=self.data)
                else:
                    with self.assertRaises(entry.PreparationError): entry.require_prepared(self.project, "project.yaml", [self.page], data_dir=self.data)
        finally: path.write_bytes(raw)

    def test_catalog_display_projection_preserves_original_live_navigation_identity(self):
        from lib.documents.prototype_live import capture_live
        self.prepare()
        tool, _ = review.capture_tool(format_version=5)
        before, _, files, navigation = capture_live(self.project, "project.yaml", "docs/plans/settings.md", "display-projection", [self.page], tool=tool, data_dir=self.data)
        source = files[self.page]
        try:
            # 只改变file目录的纯展示投影，同tool、同原稿字节下不得改变旧live5的
            # canonical导航/修订；HTTP startup和feedback继续使用原五字段页面合同。
            with mock.patch.object(entry, "presentation", return_value={"platform": "ios", "display": "fixed", "groups": None,
                    "viewport": {"width": 390, "height": 844}, "plan_source": ""}):
                self.prepare()
            after, _, new_files, new_navigation = capture_live(self.project, "project.yaml", "docs/plans/settings.md", "display-projection", [self.page], tool=tool, data_dir=self.data)
            self.assertEqual(source, new_files[self.page])
            self.assertEqual(before, after)
            self.assertEqual(navigation, new_navigation)
            self.assertEqual({"name", "path", "url", "label", "groups"}, set(navigation[0]))
            self.assertEqual(review.digest(review.json_bytes(navigation)), before["navigation_sha256"])
        finally: self.prepare()

    def test_delivery_directory_exceeds_review_batch_and_merges_across_prepares(self):
        from lib.documents.prototype_live import capture_live
        self.prepare()
        catalog_path = self.prototype / entry.MOUNT / "catalog.js"
        original_catalog = catalog_path.read_bytes()
        portable_path = self.prototype / entry.VIEWER / "catalog.js"
        original_portable = portable_path.read_bytes()
        source = entry.strip_entry((self.project / self.page).read_bytes())
        generated = []
        try:
            # 在同provider原地创建真实的18个具体页，仅为目录范围负控；没有复制源树、
            # 工具载荷或独立环境。名字独占本节点，收尾仅删除正文仍与本测试相符的文件。
            for number in range(18):
                path = self.prototype / f"delivery-bound-{number:02d}.html"
                self.assertFalse(path.exists())
                path.write_bytes(source); generated.append(path)
            pages = [path.relative_to(self.project).as_posix() for path in generated]
            self.prepare(pages[:17])
            self.prepare(pages[17:])
            value = entry.require_prepared(self.project, "project.yaml", pages, data_dir=self.data)
            self.assertTrue(set(pages) <= {page["path"] for page in value["pages"]})
            self.assertGreater(len(value["pages"]), 16)
            self.assertLessEqual(len(catalog_path.read_bytes()), review.MAX_MANIFEST_BYTES)
            with self.assertRaises(ValueError):
                capture_live(self.project, "project.yaml", "docs/plans/settings.md", "review-limit", pages[:17], data_dir=self.data)
            # 生产序列化在任何换名前拒绝超过原字节预算的目录，原可读目录保持完整。
            current = catalog_path.read_bytes()
            with entry._delivery(self.project, self.data) as (_, fd):
                with mock.patch.object(review, "MAX_MANIFEST_BYTES", len(current) - 1):
                    with self.assertRaisesRegex(ValueError, "字节限额"): entry._write_catalog(fd, value)
            self.assertEqual(current, catalog_path.read_bytes())
        finally:
            catalog_path.write_bytes(original_catalog)
            portable_path.write_bytes(original_portable)
            for path in generated:
                if entry.strip_entry(path.read_bytes()) == source: path.unlink()


if __name__ == "__main__": unittest.main()
