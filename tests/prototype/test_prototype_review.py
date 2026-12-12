"""离线评审包与显式归档的真实文件系统回归，只使用显式临时 data-dir。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock
from urllib.parse import unquote, urlsplit

from lib.prototype import feedback
from lib.documents import prototype_review as review
from tests.prototype.test_prototype_feedback import legacy_fixture, legacy_v3_fixture
from lib.documents.prototype_targets import inject_source_targets
from tests.prototype.test_prototype_workspace import PACK, PROTOTYPE_RELATIVE, bind_requirement_documents, tree_snapshot, write_valid_project


class PrototypeReviewTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="prototype-review-")
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name).resolve()
        self.project = write_valid_project(self.base / "project").resolve()
        self.plan, _ = bind_requirement_documents(self.project)
        self.page = (PROTOTYPE_RELATIVE / "settings.html").as_posix()
        source = self.project / self.page
        source.write_text(source.read_text().replace("<main>", "<main data-prototype-page-content>"), encoding="utf-8")
        self.prototype = self.project / PROTOTYPE_RELATIVE
        self.data = self.base / "data"

    def prepare(self, **kwargs):
        return feedback.prepare_review(self.project, "project.yaml", "docs/plans/settings.md", "review-1", [self.page], data_dir=self.data, **kwargs)

    def validate(self, ready):
        return feedback.validate_feedback(self.project, "project.yaml", {"schema_version": 4,
            "review": {key: ready["context"][key] for key in ("request_id", "review_id")}, "anchors": [], "items": []}, data_dir=self.data)

    def archive_command(self, context):
        return ["bash", str(PACK / "lib/python_runtime.sh"), "-B", "-X", "utf8",
                str(PACK / "lib/prototype/feedback_cli.py"), "archive-inspect",
                "--data-dir", str(self.data), "--project-id", context["project_id"],
                "--request-id", context["request_id"], "--review-id", context["review_id"]]

    def test_released_v2_and_v3_archives_require_explicit_identity_and_keep_original_html(self):
        """真实发布 ZIP 原字节落盘；没有原物理项目也能显式只读检查，不重建旧反馈。"""
        for version, fixture_loader in ((2, legacy_fixture), (3, legacy_v3_fixture)):
            with self.subTest(version=version):
                fixture, entries = fixture_loader()
                context = fixture["context"]
                bundle = {name.removeprefix("bundle/"): body for name, body in entries.items() if name.startswith("bundle/")}
                with review._request_directory(context, self.data, create=True) as (request_path, request_fd):
                    descriptor = review._child(request_fd, context["review_id"])
                    try:
                        for name, body in bundle.items():
                            review._write_at(descriptor, name, body)
                        review._tree(descriptor, freeze=True)
                        os.fchmod(descriptor, 0o500)
                    finally:
                        os.close(descriptor)
                path = request_path / context["review_id"]
                before = tree_snapshot(self.data)
                command = self.archive_command(context)
                result = subprocess.run(command, text=True, capture_output=True)
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)
                opened = json.loads(result.stdout)
                self.assertEqual("archived", opened["status"])
                self.assertEqual(version, opened["schema_version"])
                self.assertEqual(context, opened["context"])
                self.assertEqual(path / "index.html", Path(unquote(urlsplit(opened["review_url"]).path)))
                self.assertEqual(bundle["index.html"], (path / "index.html").read_bytes())
                self.assertNotIn("changes", opened)
                self.assertEqual(before, tree_snapshot(self.data))
                for flag in ("--data-dir", "--project-id", "--request-id", "--review-id"):
                    index = command.index(flag)
                    absent = subprocess.run(command[:index] + command[index+2:], text=True, capture_output=True)
                    self.assertEqual(1, absent.returncode, absent.stdout + absent.stderr)
                for field, wrong in (("project_id", "a" * 64), ("request_id", "../other"), ("review_id", "f" * 64)):
                    identity = {key: context[key] for key in ("project_id", "request_id", "review_id")}
                    identity[field] = wrong
                    with self.assertRaises(ValueError):
                        review.inspect_archive(data_dir=self.data, **identity)
                with self.assertRaises(ValueError):
                    review.validate_bundle(context, data_dir=self.data, format_version=version)
                self.assertEqual(before, tree_snapshot(self.data))
                target = path / "index.html"
                manifest = path / "manifest.json"
                target.chmod(0o600); manifest.chmod(0o600)
                try:
                    target.write_bytes(bundle["index.html"] + b"changed")
                    identity = {key: context[key] for key in ("project_id", "request_id", "review_id")}
                    with self.assertRaises(ValueError):
                        review.inspect_archive(data_dir=self.data, **identity)
                    forged = json.loads(bundle["manifest.json"])
                    row = next(row for row in forged["files"] if row["path"] == "index.html")
                    row.update(size=len(target.read_bytes()), sha256=review.digest(target.read_bytes()))
                    manifest.write_bytes(review.json_bytes(forged))
                    with self.assertRaisesRegex(ValueError, "归档入口与固定工具不匹配"):
                        review.inspect_archive(data_dir=self.data, **identity)
                finally:
                    target.write_bytes(bundle["index.html"]); target.chmod(0o400)
                    manifest.write_bytes(bundle["manifest.json"]); manifest.chmod(0o400)


    def test_default_publication_and_feedback_ignore_conflicting_unreadable_history(self):
        args = (self.project, "project.yaml", "docs/plans/settings.md", "history-storage", [self.page])
        old = feedback.prepare_review(*args, data_dir=self.data)
        old_path = Path(old["bundle_path"])
        envelope = {"schema_version": 4,
                    "review": {key: old["context"][key] for key in ("request_id", "review_id")},
                    "anchors": [], "items": []}
        # 同名旧包故意破坏清单并保留迁移事务；默认必须完全不打开旧根。
        manifest = old_path / "manifest.json"
        manifest.chmod(0o600); manifest.write_bytes(b"unreadable/conflicting historical manifest")
        migrations = old_path.parent / "migrations" / "old-transaction"
        migrations.mkdir(parents=True); (migrations / "state.json").write_bytes(b"retained")
        before = tree_snapshot(self.data)
        current = self.base / "current"
        real_data_root = review._data_root

        def isolated(data_dir, *, create):
            self.assertEqual(current, review.selected_data_dir(data_dir), "默认流读取了非当前根")
            return real_data_root(data_dir, create=create)

        with (mock.patch.object(review, "default_data_dir", return_value=current),
              mock.patch.object(review, "_data_root", side_effect=isolated)):
            with self.assertRaisesRegex(ValueError, "没有找到精确"):
                feedback.validate_feedback(*args[:2], envelope)
            self.assertFalse(current.exists())
            new = feedback.prepare_review(*args)
            self.assertFalse(new["reused"])
            self.assertEqual(old["context"], new["context"])
            self.assertTrue(Path(new["bundle_path"]).is_relative_to(current))
            self.assertTrue(feedback.prepare_review(*args)["reused"])
            self.assertEqual("current", feedback.validate_feedback(*args[:2], envelope)["status"])
        self.assertEqual(before, tree_snapshot(self.data))

    def test_standalone_selected_page_has_no_index_or_tool_requirement(self):
        (self.prototype / "index.html").unlink()
        (self.prototype / "broken-unselected.html").write_text("unrelated unfinished business page")
        (self.prototype / "private-business.txt").write_text("not a render dependency")
        before = tree_snapshot(self.project)
        ready = self.prepare()
        bundle = Path(ready["bundle_path"])
        self.assertEqual("file", urlsplit(ready["review_url"]).scheme)
        self.assertEqual(before, tree_snapshot(self.project))
        self.assertFalse((bundle / "project" / PROTOTYPE_RELATIVE / "broken-unselected.html").exists())
        self.assertFalse((bundle / "project" / PROTOTYPE_RELATIVE / "private-business.txt").exists())
        self.assertTrue((bundle / "project" / self.page).is_file())
        original = (self.project / self.page).read_text()
        derived = (bundle / "project" / self.page).read_text()
        injection = '<script src="../../../../tool/page-shell.js" data-prototype-review-bridge="4"></script>'
        self.assertEqual(inject_source_targets(self.page, original.encode()).decode().replace("</body>", injection + "</body>"), derived)
        archive = review.inspect_archive(data_dir=self.data, **{key: ready["context"][key] for key in ("project_id", "request_id", "review_id")})
        self.assertEqual((4, "archived"), (archive["schema_version"], archive["status"]))
        self.assertEqual(bundle / "index.html", Path(unquote(urlsplit(archive["review_url"]).path)))
        self.assertEqual("current", self.validate(ready)["status"])
        self.assertTrue(self.prepare()["reused"])
        command = ["bash", str(PACK / "lib/python_runtime.sh"), "-B", "-X", "utf8",
                   str(PACK / "lib/documents/validate_prototype_workspace.py"), str(self.project),
                   PROTOTYPE_RELATIVE.as_posix(), "--standalone", "--page", "settings.html", "--adapter", "project.yaml", "--json"]
        result = subprocess.run(command, text=True, capture_output=True)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(ready["context"]["pages"], json.loads(result.stdout)["pages"])

    def test_existing_standalone_main_gets_only_derived_content_marker(self):
        """旧合法HTML不必改源；唯一main兼容只发生在项目外派生快照中。"""
        source = self.project / self.page
        original = source.read_bytes().replace(b" data-prototype-page-content", b"")
        source.write_bytes(original)
        before = tree_snapshot(self.project)
        ready = self.prepare()
        derived = (Path(ready["bundle_path"]) / "project" / self.page).read_bytes()
        self.assertEqual(1, derived.count(b" data-prototype-page-content"))
        self.assertIn(b"data-prototype-review-source=", derived)
        self.assertEqual("current", self.validate(ready)["status"])
        self.assertEqual(original, source.read_bytes())
        self.assertEqual(before, tree_snapshot(self.project))
        for invalid in (original.replace(b"</body>", b"<main>ambiguous</main></body>"), original.replace(b"<main>", b"<section>").replace(b"</main>", b"</section>")):
            source.write_bytes(invalid)
            with self.assertRaises(ValueError): self.prepare()
            self.assertEqual(invalid, source.read_bytes())

    def test_custom_navigation_groups_labels_and_script_safe_boot(self):
        index = self.prototype / "index.html"
        index.write_text('<!doctype html><title>旧业务入口</title><details open><summary>设置 &amp; 账号</summary>'
                         '<details><summary>离线</summary><a href="./settings.html#legacy-state">设置 &lt;/script&gt; 中文</a></details></details>'
                         '<script>customBusiness()</script>')
        ready = self.prepare()
        source = (Path(ready["bundle_path"]) / "index.html").read_text()
        self.assertIn('id="prototype-review-data"', source)
        self.assertIn('\\u003c/script\\u003e', source)
        start = source.index('id="prototype-review-data">') + len('id="prototype-review-data">')
        boot = json.loads(source[start:source.index('</script>', start)])
        entry = boot["pages"][0]
        self.assertEqual("设置 </script> 中文", entry["label"])
        self.assertEqual([{"label": "设置 & 账号", "open": True}, {"label": "离线", "open": False}], entry["groups"])
        self.assertEqual("project/" + self.page, entry["url"])
        self.assertNotIn("customBusiness()", source)
        index.write_text(index.read_text() + '<a href="settings.html">重复</a>')
        with self.assertRaises(ValueError): self.prepare()

    def test_tool_upgrade_is_new_bundle_and_old_feedback_does_not_need_cache(self):
        fixture = self.base / "tool-fixture"
        (fixture / "product").mkdir(parents=True)
        (fixture / "templates/prototype").mkdir(parents=True)
        (fixture / "product/PLUGIN_VERSION").write_bytes((PACK / "product/PLUGIN_VERSION").read_bytes())
        for name in review.TOOL_ASSETS:
            (fixture / "templates/prototype" / name).write_bytes((PACK / "templates/prototype" / name).read_bytes())
        with mock.patch.object(review, "TOOL_ROOT", fixture):
            old = self.prepare()
            old_source = (Path(old["bundle_path"]) / "index.html").read_bytes()
            for rejected in (b"10.2.1-fixture-next\n", b"10.2.1\r\n", b"10.2.1"):
                (fixture / "product/PLUGIN_VERSION").write_bytes(rejected)
                with self.assertRaises(ValueError):
                    self.prepare()
            (fixture / "product/PLUGIN_VERSION").write_bytes(b"10.2.1\n")
            with (fixture / "templates/prototype/workspace.js").open("ab") as stream: stream.write(b"\n// next fixture\n")
            new = self.prepare()
            self.assertNotEqual(old["context"]["tool"], new["context"]["tool"])
            self.assertNotEqual(old["bundle_path"], new["bundle_path"])
            self.assertEqual(old_source, (Path(old["bundle_path"]) / "index.html").read_bytes())
        shutil.rmtree(fixture)
        self.assertEqual("current", self.validate(old)["status"])
        self.plan.write_bytes(self.plan.read_bytes() + b"changed")
        with self.assertRaises(ValueError): self.validate(old)

    def test_corruption_unknown_files_and_forged_manifest_are_rejected(self):
        ready = self.prepare(); bundle = Path(ready["bundle_path"])
        target = bundle / "index.html"
        original = target.read_bytes()
        target.chmod(0o600); target.write_bytes(original + b"broken")
        with self.assertRaises(ValueError): self.prepare()
        with self.assertRaises(ValueError): self.validate(ready)
        manifest_path = bundle / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        for entry in manifest["files"]:
            if entry["path"] == "index.html":
                entry.update(size=target.stat().st_size, sha256=review.digest(target.read_bytes()))
        manifest_path.chmod(0o600); manifest_path.write_bytes(review.json_bytes(manifest))
        # 即使篡改者同时重算清单摘要，派生物仍须匹配真实来源与固定工具。
        with self.assertRaises(ValueError): self.validate(ready)
        target.write_bytes(original)
        for entry in manifest["files"]:
            if entry["path"] == "index.html": entry.update(size=len(original), sha256=review.digest(original))
        manifest_path.write_bytes(review.json_bytes(manifest))
        bundle.chmod(0o700); (bundle / "unexpected.txt").write_text("extra")
        with self.assertRaises(ValueError): self.validate(ready)

    def test_private_no_follow_paths_hardlinks_and_schema_one_fail_closed(self):
        alias = self.base / "data-alias"; alias.symlink_to(self.base, target_is_directory=True)
        with self.assertRaises(ValueError):
            feedback.prepare_review(self.project, "project.yaml", "docs/plans/settings.md", "r", [self.page], data_dir=alias)
        self.data.mkdir(mode=0o755); self.data.chmod(0o755)
        with self.assertRaises(ValueError): self.prepare()
        self.data.chmod(0o700)
        ready = self.prepare(); bundle = Path(ready["bundle_path"])
        with self.assertRaises(ValueError):
            feedback.validate_feedback(self.project, "project.yaml", {"schema_version": 1, "context": ready["context"], "items": []}, data_dir=self.data)
        body = bundle / "tool/workspace.js"
        os.link(body, self.base / "linked-tool")
        with self.assertRaises(ValueError): self.validate(ready)
        (self.base / "linked-tool").unlink()
        body.parent.chmod(0o700); original = body.read_bytes(); body.unlink(); body.symlink_to(self.project / self.page)
        with self.assertRaises(ValueError): self.prepare()
        body.unlink(); body.write_bytes(original)

    def test_concurrent_real_process_publication_and_retry_share_one_bundle(self):
        command = ["bash", str(PACK / "lib/python_runtime.sh"), "-B", "-X", "utf8", str(PACK / "lib/prototype/feedback_cli.py"),
                   "prepare", "--root", str(self.project), "--adapter", "project.yaml", "--plan", "docs/plans/settings.md",
                   "--request-id", "review-1", "--pages", self.page, "--data-dir", str(self.data)]
        def run(_): return subprocess.run(command, text=True, capture_output=True)
        with ThreadPoolExecutor(max_workers=3) as pool: results = list(pool.map(run, range(3)))
        paths = set()
        for result in results:
            if result.returncode:
                self.assertIn("正在发布", result.stdout, result.stderr)
                result = run(None)
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            paths.add(json.loads(result.stdout)["bundle_path"])
        self.assertEqual(1, len(paths))
        bundle = Path(paths.pop())
        self.assertEqual([bundle.name], [path.name for path in bundle.parent.iterdir() if path.is_dir()])
        self.assertEqual(0o500, bundle.stat().st_mode & 0o777)
        self.assertEqual(0o400, (bundle / "index.html").stat().st_mode & 0o777)

    def test_failed_publication_keeps_old_bundle_and_does_not_publish_partial(self):
        old = self.prepare(); old_bytes = (Path(old["bundle_path"]) / "index.html").read_bytes()
        self.plan.write_bytes(self.plan.read_bytes() + b"\nREQ-002: new source\n")
        original = review._write_at
        writes = 0
        def fail(*args, **kwargs):
            nonlocal writes
            writes += 1
            if writes == 2: raise OSError("fixture interruption")
            return original(*args, **kwargs)
        with mock.patch.object(review, "_write_at", side_effect=fail), self.assertRaises(OSError): self.prepare()
        parent = Path(old["bundle_path"]).parent
        self.assertEqual(1, len([path for path in parent.iterdir() if path.name.startswith(".building-")]))
        self.assertEqual(old_bytes, (Path(old["bundle_path"]) / "index.html").read_bytes())
        new = self.prepare()
        self.assertNotEqual(old["bundle_path"], new["bundle_path"])
        self.assertEqual("current", self.validate(new)["status"])

    def test_retired_migration_commands_preserve_project_and_transaction_files(self):
        candidate = self.prototype / "feedback.css"
        candidate.write_bytes((PACK / "templates/prototype/feedback.css").read_bytes())
        ready = self.prepare()
        transaction = Path(ready["bundle_path"]).parent / "migrations" / "old-transaction"
        transaction.mkdir(parents=True)
        (transaction / "state.json").write_text('{"status":"prepared"}')
        project_before, data_before = tree_snapshot(self.project), tree_snapshot(self.data)
        command = ["bash", str(PACK / "lib/python_runtime.sh"), "-B", "-X", "utf8",
                   str(PACK / "lib/prototype/feedback_cli.py")]
        for name in ("migration-preview", "migration-apply", "migration-recover"):
            with self.subTest(name=name):
                result = subprocess.run([*command, name, "--root", str(self.project), "--adapter", "project.yaml",
                                         "--data-dir", str(self.data)], capture_output=True, text=True)
                self.assertEqual(1, result.returncode, result.stdout + result.stderr)
                self.assertEqual("error", json.loads(result.stdout)["status"])
                self.assertIn("invalid choice", result.stdout)
        # 现行流也不会检查数据根中的旧事务，不能触发恢复或迁移。
        self.assertTrue(self.prepare()["reused"])
        self.assertEqual("current", self.validate(ready)["status"])
        self.assertEqual(project_before, tree_snapshot(self.project))
        self.assertEqual(data_before, tree_snapshot(self.data))

    def test_project_local_data_dir_is_rejected_without_creation(self):
        with self.assertRaises(ValueError):
            feedback.prepare_review(self.project, "project.yaml", "docs/plans/settings.md", "r", [self.page], data_dir=self.project / "private-data")
        self.assertFalse((self.project / "private-data").exists())


if __name__ == "__main__": unittest.main()
