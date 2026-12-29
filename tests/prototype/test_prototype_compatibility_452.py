"""Isolated real historical tool snapshots, source continuity and native stop regression."""
from copy import deepcopy
from hashlib import sha256
import json
from http.client import HTTPResponse
import os
from pathlib import Path
import subprocess
import socket
import signal
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from lib.documents import prototype_file_entry as entry, prototype_review as review
from lib.documents.prototype_live import LiveSource, capture_live, register_live, resolve_live, require_current, inherit_unchanged_draft
from lib.documents.prototype_service import open_service, stop_service, service_status, verified_delivery, service_directory, _selected_revision
from lib.hosts import dispatch_contract, native_processes
from lib.hosts.native_tools import approved_pairs
from lib.prototype import feedback
from lib.runtime.contracts import TaskGraphError
from tests.prototype.test_prototype_workspace import (PACK, PROTOTYPE_RELATIVE, bind_requirement_documents,
                                                      tree_snapshot, write_valid_project)
from tests.prototype.test_prototype_live import empty_draft

FIXTURE = Path(__file__).parent / "fixtures/prototype-live-rc8-rc9.zip"


def historical_tool(tag):
    # RC9 nested release ZIP assets match 806fd63a; RC8 is their exact reverse
    # patch with the previously pinned static viewer digest. No live host data.
    with ZipFile(FIXTURE) as archive:
        files = {name.removeprefix(tag + "/"): archive.read(name) for name in archive.namelist()
                 if name.startswith(tag + "/")}
    version = files.pop("version.txt")
    identity = {"version": version.decode().strip(), "payload_sha256": review._payload(version, files, format_version=5)}
    return identity, {**{"tool/" + name: body for name, body in files.items()}, "tool/version.txt": version}


class PrototypeCompatibility(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="review-452-"))).resolve()
        self.project = write_valid_project(self.base / "project").resolve()
        bind_requirement_documents(self.project)
        self.data = self.base / "data"
        self.page = (PROTOTYPE_RELATIVE / "settings.html").as_posix()
        self.path = self.project / self.page
        self.path.write_text(self.path.read_text().replace("<main>", "<main data-prototype-page-content>"))
        self.original = self.path.read_bytes()
        self.prototype = self.path.parent
        self.plan = "docs/plans/settings.md"

    def install(self, tag, *, legacy=False):
        tool, tools = historical_tool(tag)
        capture = review.capture_tool
        with patch.object(review, "capture_tool", side_effect=lambda **kw: (tool, tools) if kw.get("format_version") == 5 else capture(**kw)):
            entry.prepare_delivery(self.project, "project.yaml", [self.page], data_dir=self.data, group="用户端/设置", legacy=legacy)
        return tool

    def args(self, name):
        return self.project, "project.yaml", self.plan, name, [self.page]

    def migration(self):
        command = ["python3", "-B", str(PACK / "lib/prototype/feedback_cli.py"), "migrate-delivery",
                   "--root", str(self.project), "--adapter", "project.yaml", "--pages", self.page,
                   "--data-dir", str(self.data)]
        result = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def test_rc8_legacy_and_current_reopen_preserve_anonymous_node_draft(self):
        old_tool = self.install("rc8", legacy=True)
        context, metadata, _, _ = capture_live(*self.args("old-rc8"), tool=old_tool, data_dir=self.data)
        register_live(self.project, context, data_dir=self.data)
        locator = next(item for item in metadata[self.page]["source_keys"].values() if item["type"] == "source")
        draft = empty_draft(context)
        draft["items"] = [{"id": "item-1", "number": 1, "operation": "modify", "target": {"scope": "node", "page": self.page,
                          "locator": locator}, "message": "保留旧意见", "req_ids": [], "reference_ids": []}]
        draft["nextItem"] = 2
        source = LiveSource(self.project, context, data_dir=self.data)
        result = source.save_draft(0, draft)
        old_store = self.data / context["project_id"] / "old-rc8" / "live" / context["review_id"]
        original_store = tree_snapshot(old_store)
        old_cache = tree_snapshot(self.data / "tools" / old_tool["payload_sha256"])
        before = self.path.read_bytes()
        self.assertIn(entry.LEGACY_ENTRY.encode(), before)
        self.assertEqual(old_tool, entry.require_prepared(self.project, "project.yaml", [self.page], data_dir=self.data)["tool"])
        self.assertEqual("RC8", entry.diagnose_delivery(self.project, "project.yaml", [self.page], data_dir=self.data)["capabilities"]["source"])
        migrated = self.migration()
        self.assertEqual("migrated", migrated["status"])
        self.assertNotEqual(old_tool, migrated["tool"])
        self.assertEqual(entry.prepared_page(self.original), self.path.read_bytes())
        self.assertEqual(original_store, tree_snapshot(old_store))
        self.assertEqual(old_cache, tree_snapshot(self.data / "tools" / old_tool["payload_sha256"]))
        self.assertEqual(result, source.read_draft())
        current, _, _, current_navigation = capture_live(*self.args("old-rc8"), tool=migrated["tool"], data_dir=self.data)
        with service_directory(current, self.data) as (_, fd), review._lock(fd):
            selected, _ = _selected_revision(*self.args("old-rc8"), current, current_navigation, fd, self.data, None)
        self.assertEqual(context, selected)
        # 旧定位用旧来源指纹复核，原稿正文一个字节都不需要回写。
        self.assertEqual(metadata, require_current(self.project, context, data_dir=self.data)[0])
        exported = {"schema_version": 5, "review": {key: context[key] for key in ("request_id", "review_id")}, "anchors": [],
                    "items": [{key: draft["items"][0][key] for key in ("id", "number", "operation", "target", "message")} ]}
        self.assertEqual("current", feedback.validate_feedback(self.project, "project.yaml", exported, data_dir=self.data)["status"])
        snapshot = tree_snapshot(self.project)
        self.assertEqual(migrated, self.migration())
        self.assertEqual(snapshot, tree_snapshot(self.project))
        # 实质修订改变旧指纹，不允许将同一来源键用于新正文；旧记录继续可取回。
        self.path.write_bytes(self.path.read_bytes().replace(b"<title>Settings</title>", b"<title>Changed</title>"))
        with self.assertRaises(ValueError):
            feedback.validate_feedback(self.project, "project.yaml", exported, data_dir=self.data)
        self.assertEqual(result, source.read_draft())
        entry.prepare_delivery(self.project, "project.yaml", [self.page], data_dir=self.data)
        current, _, _, _ = capture_live(*self.args("old-rc8"), tool=migrated["tool"], data_dir=self.data)
        self.assertNotEqual(context["review_id"], current["review_id"])
        register_live(self.project, current, data_dir=self.data)
        self.assertEqual({"revision": 0, "draft": None}, LiveSource(self.project, current, data_dir=self.data).read_draft())
        self.assertEqual(context, resolve_live(self.project, exported["review"], data_dir=self.data))

    def test_rc9_automatic_read_and_active_binding_prevents_migration(self):
        old = self.install("rc9")
        self.assertEqual("52e33a07949b72b0d80bc26d7904a7f512eae56290cfab631bd7351f1d8c8350", old["payload_sha256"])
        self.assertEqual(old, entry.prepare_delivery(self.project, "project.yaml", [self.page], data_dir=self.data)["tool"])
        context, _, _, _ = capture_live(*self.args("old-rc9"), tool=old, data_dir=self.data)
        register_live(self.project, context, data_dir=self.data)
        # 精确登记的实例即保护信号；测试不虚构一个HTTP成功或停止的进程。
        binding = {"instance": "a" * 48, "port": 12345}
        entry.publish_binding(self.project, "project.yaml", [self.page], context, binding, data_dir=self.data)
        original, stored = tree_snapshot(self.project), tree_snapshot(self.data)
        with self.assertRaisesRegex(ValueError, "仍有评审绑定"):
            entry.prepare_delivery(self.project, "project.yaml", [self.page], data_dir=self.data, migrate=True)
        self.assertEqual(original, tree_snapshot(self.project))
        self.assertEqual(stored, tree_snapshot(self.data))
        entry.withdraw_binding(self.project, {"context": context, **binding}, self.data)
        migrated = self.migration()
        self.assertNotEqual(old, migrated["tool"])
        portable = self.prototype / entry.VIEWER
        value = entry._catalog_payload((portable / "catalog.js").read_bytes())
        self.assertTrue(value["portable"])
        self.assertTrue(all(page["binding"] is None for page in value["pages"]))
        self.assertEqual([{"label": "用户端", "open": False}, {"label": "设置", "open": False}], value["pages"][0]["groups"])
        self.assertEqual(entry.prepared_page(self.original), self.path.read_bytes())
        self.assertEqual(context, resolve_live(self.project, {key: context[key] for key in ("request_id", "review_id")}, data_dir=self.data))

    def test_reopen_real_service_after_tool_migration_and_revision(self):
        try:
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
        except PermissionError:
            self.skipTest("host sandbox denies isolated loopback bind; source and selection verified separately")
        old = self.install("rc9")
        args = self.args("real-review")
        # 只使用隔离夹具的本机环回端口和本次真实会话；终止只由可信服务能力负责。
        first = open_service(*args, data_dir=self.data)
        self.addCleanup(stop_service, self.project, args[3], data_dir=self.data)
        self.assertEqual("ready", first["status"])
        self.assertEqual(first["review_id"], verified_delivery(self.project, "project.yaml", [self.page], data_dir=self.data)["review_id"])
        context = resolve_live(self.project, {"request_id": args[3], "review_id": first["review_id"]}, data_dir=self.data)
        self.assertEqual(old, context["tool"])
        source = LiveSource(self.project, context, data_dir=self.data)
        original = source.save_draft(0, empty_draft(context))
        stop_service(self.project, args[3], data_dir=self.data)
        self.migration()
        reopened = open_service(*args, data_dir=self.data)
        self.assertEqual(first["review_id"], reopened["review_id"])
        self.assertEqual(original, source.read_draft())
        self.assertEqual(reopened["review_id"], verified_delivery(self.project, "project.yaml", [self.page], data_dir=self.data)["review_id"])
        self.path.write_bytes(self.path.read_bytes().replace(b"<title>Settings</title>", b"<title>Changed</title>"))
        with self.assertRaises(ValueError):
            verified_delivery(self.project, "project.yaml", [self.page], data_dir=self.data)
        entry.prepare_delivery(self.project, "project.yaml", [self.page], data_dir=self.data)
        revised = open_service(*args, data_dir=self.data)
        self.assertNotEqual(reopened["review_id"], revised["review_id"])
        self.assertEqual(original, source.read_draft())

    def test_review_handler_transport_persists_and_reopens_real_historical_revision(self):
        from lib.documents.prototype_server import Handler, PrototypeServer
        old_tool = self.install("rc9")
        args = self.args("protocol-review")

        def select_server(tool):
            current, _, _, navigation = capture_live(*args, tool=tool, data_dir=self.data)
            with service_directory(current, self.data, create=True) as (_, fd), review._lock(fd):
                selected, navigation = _selected_revision(*args, current, navigation, fd, self.data, None)
                register_live(self.project, selected, data_dir=self.data)
            tools, _ = entry.read_tool_snapshot(self.data, selected["tool"])
            # Production state initialization and real HTTP handler run over a
            # connected socketpair. No TCP address is bound, nor is a ready
            # connection receipt or process identity fabricated.
            server = object.__new__(PrototypeServer)
            server._configure_review(LiveSource(self.project, selected, data_dir=self.data), tools, navigation)
            server.host = "127.0.0.1:1"
            server.origin = "http://" + server.host
            return server

        def request(server, method, path, *, body=None, origin=True, authorized=True, headers=()):
            values = [f"{method} {path} HTTP/1.0", "Host: " + server.host]
            if authorized:
                values.append("Authorization: Bearer " + server.token)
            if origin:
                values.append("Origin: " + server.origin)
            values.extend(headers)
            raw = b"" if body is None else json.dumps(body).encode()
            if body is not None:
                values.extend(["Content-Type: application/json", f"Content-Length: {len(raw)}"])
            client, peer = socket.socketpair()
            with client, peer:
                worker = threading.Thread(target=Handler, args=(peer, ("127.0.0.1", 1), server))
                worker.start()
                try:
                    client.settimeout(5)
                    client.sendall(("\r\n".join(values) + "\r\n\r\n").encode() + raw)
                    response = HTTPResponse(client)
                    response.begin()
                    payload = response.read()
                    return response.status, response.headers, payload
                finally:
                    client.shutdown(socket.SHUT_WR)
                    worker.join(timeout=7)
                    self.assertFalse(worker.is_alive())

        first = select_server(old_tool)
        initial = first.source.context
        self.assertEqual(old_tool, initial["tool"])
        status, _, payload = request(first, "GET", "/api/context?name=settings.html")
        self.assertEqual(200, status)
        self.assertEqual(initial, json.loads(payload)["context"])
        status, _, html = request(first, "GET", first.urls()["review_url"].removeprefix(first.origin), origin=False,
                                 authorized=False, headers=("Sec-Fetch-Dest: document", "Sec-Fetch-Mode: navigate", "Sec-Fetch-Site: none"))
        self.assertEqual(200, status)
        self.assertIn(b"prototype-browser-connection", html)
        self.assertEqual(403, request(first, "PUT", "/api/draft", body={"revision": 0, "draft": empty_draft(initial)}, authorized=False)[0])
        draft = empty_draft(initial)
        status, _, raw = request(first, "PUT", "/api/draft", body=dict(revision=0, draft=draft))
        self.assertEqual(200, status)
        saved = json.loads(raw)
        self.assertEqual(saved, LiveSource(self.project, initial, data_dir=self.data).read_draft())
        stop = "/_service/" + first.management + "/stop"
        self.assertEqual(403, request(first, "POST", stop, body={}, authorized=False)[0])
        self.assertEqual(200, request(first, "POST", stop, body={}, authorized=False, origin=False)[0])
        self.assertTrue(first.stopping.is_set())
        migrated = self.migration()["tool"]
        reopened = select_server(migrated)
        self.assertEqual(initial, reopened.source.context)
        status, _, raw = request(reopened, "GET", "/api/draft")
        self.assertEqual((200, saved), (status, json.loads(raw)))
        self.path.write_bytes(self.path.read_bytes().replace(b"<title>Settings</title>", b"<title>Changed</title>"))
        self.assertEqual(409, request(reopened, "GET", "/api/context?name=settings.html")[0])
        entry.prepare_delivery(self.project, "project.yaml", [self.page], data_dir=self.data)
        revised = select_server(migrated)
        self.assertNotEqual(initial["review_id"], revised.source.context["review_id"])
        self.assertEqual(saved, first.source.read_draft())
        self.assertEqual(200, request(revised, "GET", "/api/context?name=settings.html")[0])

    def test_default_historical_store_is_shared_by_request_read_status_and_stop(self):
        home = self.base / "home"
        self.data = home / ".codex/plugins/data/xy-workflow-rc8/prototype-reviews"
        default = home / ".codex/plugins/data/xy-workflow-current/prototype-reviews"
        old_tool = self.install("rc8", legacy=True)
        context, _, _, _ = capture_live(*self.args("historical-root"), tool=old_tool, data_dir=self.data)
        register_live(self.project, context, data_dir=self.data)
        reference = {key: context[key] for key in ("request_id", "review_id")}
        envelope = dict(schema_version=5, review=reference, anchors=[], items=[])
        process = subprocess.Popen([sys.executable, "-B", "-c", "import time; time.sleep(30)"])
        try:
            # A real live PID without the exact service instance must never be reported stopped.
            from lib.documents.prototype_live import replace_json
            with service_directory(context, self.data) as (_, fd):
                replace_json(fd, "connection.json", dict(schema_version=5, pid=process.pid, instance="a"*48,
                    port=1, token="b"*48, management="c"*48, context=context))
            with patch.object(Path, "home", return_value=home), patch.object(review, "default_data_dir", return_value=default):
                self.assertEqual(context, resolve_live(self.project, reference))
                self.assertEqual("current", feedback.validate_feedback(self.project, "project.yaml", envelope)["status"])
                with self.assertRaisesRegex(ValueError, "无法验证"):
                    service_status(self.project, reference["request_id"])
                with self.assertRaisesRegex(ValueError, "无法验证"):
                    stop_service(self.project, reference["request_id"])
                process.terminate(); process.wait(timeout=5)
                self.assertEqual("stopped", service_status(self.project, reference["request_id"])["status"])
                self.assertEqual("stopped", stop_service(self.project, reference["request_id"])["status"])
                self.assertFalse(default.exists())
                self.assertFalse((self.data / context["project_id"] / reference["request_id"] / "live" / "connection.json").exists())
        finally:
            if process.poll() is None: process.kill(); process.wait(timeout=5)

    def test_migration_real_sigkill_mid_publication_restores_then_retries(self):
        old = self.install("rc8", legacy=True)
        original = self.path.read_bytes()
        catalog = self.prototype / entry.MOUNT / "catalog.js"
        old_catalog = catalog.read_bytes()
        interrupted_staging = """
import os, signal, sys
from lib.documents import prototype_file_entry as entry
from lib.documents import prototype_publication as publication
actual = publication._stage
def interrupt(*args, **kwargs):
    actual(*args, **kwargs)
    os.kill(os.getpid(), signal.SIGKILL)
publication._stage = interrupt
entry.prepare_delivery(sys.argv[1], 'project.yaml', [sys.argv[2]], data_dir=sys.argv[3], migrate=True)
"""
        result = subprocess.run([sys.executable, "-B", "-c", interrupted_staging, str(self.project), self.page, str(self.data)],
                                cwd=PACK, capture_output=True)
        self.assertEqual(-signal.SIGKILL, result.returncode, result.stderr)
        self.assertEqual(original, self.path.read_bytes())
        self.assertEqual(old_catalog, catalog.read_bytes())
        entry.prepare_delivery(self.project, "project.yaml", [self.page], data_dir=self.data, legacy=True)
        self.assertFalse((self.prototype / entry.publication.JOURNAL).exists())
        script = """
import os, signal, sys
from lib.documents import prototype_file_entry as entry
from lib.documents import prototype_publication as publication
actual = publication._apply
def interrupt(row, target, staging):
    actual(row, target, staging)
    if row['name'] == 'settings.html':
        os.kill(os.getpid(), signal.SIGKILL)
publication._apply = interrupt
entry.prepare_delivery(sys.argv[1], 'project.yaml', [sys.argv[2]], data_dir=sys.argv[3], migrate=True)
"""
        interrupted = subprocess.run([sys.executable, "-B", "-c", script, str(self.project), self.page, str(self.data)],
                                     cwd=PACK, capture_output=True)
        self.assertEqual(-signal.SIGKILL, interrupted.returncode, interrupted.stderr)
        self.assertNotEqual(original, self.path.read_bytes())
        self.assertTrue((self.prototype / entry.publication.JOURNAL).is_dir())
        with self.assertRaisesRegex(ValueError, "迁移中断"):
            entry.require_prepared(self.project, "project.yaml", [self.page], data_dir=self.data)
        # Reopening the legacy producer first recovers its exact original publication under the lock.
        entry.prepare_delivery(self.project, "project.yaml", [self.page], data_dir=self.data, legacy=True)
        self.assertEqual(original, self.path.read_bytes())
        self.assertEqual(old_catalog, catalog.read_bytes())
        self.assertEqual(old, entry.require_prepared(self.project, "project.yaml", [self.page], data_dir=self.data)["tool"])
        self.assertEqual("migrated", self.migration()["status"])
        self.assertEqual(entry.prepared_page(self.original), self.path.read_bytes())
        self.assertFalse((self.prototype / entry.publication.JOURNAL).exists())

    def test_prepare_relocation_after_capture_prevents_external_publication(self):
        self.install("rc8", legacy=True)
        original = tree_snapshot(self.prototype)
        external = self.base / "outside"
        actual = entry.workspace.capture_selected_pages

        def race(*args, **kwargs):
            captured = actual(*args, **kwargs)
            self.prototype.rename(external)
            self.prototype.mkdir()
            (self.prototype / "user.txt").write_bytes(b"unrelated")
            return captured

        with patch.object(entry.workspace, "capture_selected_pages", side_effect=race):
            with self.assertRaises((OSError, ValueError)):
                entry.prepare_delivery(self.project, "project.yaml", [self.page], data_dir=self.data, migrate=True)
        self.assertEqual(original, tree_snapshot(external))
        self.assertEqual(b"unrelated", (self.prototype / "user.txt").read_bytes())
        self.assertEqual(["user.txt"], os.listdir(self.prototype))

    def test_publication_and_recovery_relocation_preserve_exact_originals(self):
        from lib.documents import prototype_publication as publication
        self.install("rc8", legacy=True)
        original = self.path.read_bytes()
        catalog = self.prototype / entry.MOUNT / "catalog.js"
        old_catalog = catalog.read_bytes()
        external = self.base / "outside"
        actual_apply = publication._apply

        def move():
            self.prototype.rename(external)
            self.prototype.mkdir()
            (self.prototype / "user.txt").write_bytes(b"unrelated")

        def restore_path():
            self.assertEqual(b"unrelated", (self.prototype / "user.txt").read_bytes())
            (self.prototype / "user.txt").unlink()
            self.prototype.rmdir()
            external.rename(self.prototype)

        def race(row, target, staging):
            actual_apply(row, target, staging)
            if row["name"] == self.path.name:
                move()

        with patch.object(publication, "_apply", side_effect=race):
            with self.assertRaises((OSError, ValueError)):
                entry.prepare_delivery(self.project, "project.yaml", [self.page], data_dir=self.data, migrate=True)
        self.assertEqual(original, (external / self.path.name).read_bytes())
        self.assertTrue((external / publication.JOURNAL).is_dir())
        self.assertFalse((external / publication.JOURNAL / publication.COMMIT).exists())
        restore_path()
        before = tree_snapshot(self.prototype)
        actual_validate = publication._validate

        def recover_race(*args, **kwargs):
            result = actual_validate(*args, **kwargs)
            move()
            return result

        with patch.object(publication, "_validate", side_effect=recover_race):
            with self.assertRaises((OSError, ValueError)):
                entry.prepare_delivery(self.project, "project.yaml", [self.page], data_dir=self.data, legacy=True)
        self.assertEqual(before, tree_snapshot(external))
        restore_path()
        entry.prepare_delivery(self.project, "project.yaml", [self.page], data_dir=self.data, legacy=True)
        self.assertEqual(original, self.path.read_bytes())
        self.assertEqual(old_catalog, catalog.read_bytes())
        self.assertEqual("migrated", self.migration()["status"])

    def test_atomic_exchange_preserves_competing_editor_bytes_and_link(self):
        from lib.documents import prototype_publication as publication
        fd = os.open(self.prototype, os.O_RDONLY | os.O_DIRECTORY)
        try:
            original = self.path.read_bytes()
            desired = original + b"<!-- ours -->"
            competitor = original + b"<!-- editor -->"
            actual = publication.rename_exchange
            def race(source, destination, source_fd, destination_fd):
                if destination == self.path.name:
                    replacement = self.prototype / "replacement"
                    replacement.write_bytes(competitor)
                    os.replace(replacement, self.path)
                return actual(source, destination, source_fd, destination_fd)
            with patch.object(publication, "rename_exchange", side_effect=race):
                with self.assertRaises(ValueError):
                    entry._cas(fd, self.path.name, original, desired)
            self.assertEqual(competitor, self.path.read_bytes())
            os.symlink("old-target", "test-link", dir_fd=fd)
            def race_link(source, destination, source_fd, destination_fd):
                if destination == "test-link":
                    os.symlink("editor-target", "replacement-link", dir_fd=fd)
                    os.replace("replacement-link", destination, src_dir_fd=fd, dst_dir_fd=fd)
                return actual(source, destination, source_fd, destination_fd)
            with patch.object(publication, "rename_exchange", side_effect=race_link):
                with self.assertRaises(ValueError):
                    entry._link_cas(fd, "test-link", "old-target", "ours")
            self.assertEqual("editor-target", os.readlink("test-link", dir_fd=fd))
        finally:
            os.close(fd)

    def test_harness_frozen_review_and_multifile_draft_keep_unchanged_page(self):
        from lib.harness.qa import session_delivery as delivery
        from lib.harness.dispatch.session_confirmation import _basis
        from lib.runtime import record_io as records
        second = self.path.with_name("details.html")
        second.write_bytes(self.original.replace(b"<title>Settings</title>", b"<title>Details</title>"))
        pages = [self.page, str(second.relative_to(self.project))]
        old_tool, tools = historical_tool("rc8")
        capture = review.capture_tool
        with patch.object(review, "capture_tool", side_effect=lambda **kw: (old_tool, tools) if kw.get("format_version") == 5 else capture(**kw)):
            entry.prepare_delivery(self.project, "project.yaml", pages, data_dir=self.data, legacy=True)
        args = (self.project, "project.yaml", self.plan, "multi-review", pages)
        old, metadata, _, _ = capture_live(*args, tool=old_tool, data_dir=self.data)
        register_live(self.project, old, data_dir=self.data)
        draft = empty_draft(old)
        for index, page in enumerate(pages, 1):
            locator = next(value for value in metadata[page]["source_keys"].values() if value["type"] == "source")
            draft["items"].append(dict(id=f"item-{index}", number=index, operation="modify", target=dict(scope="node", page=page, locator=locator),
                                       message=f"opinion {index}", req_ids=[], reference_ids=[]))
        draft["nextItem"] = 3
        old_source = LiveSource(self.project, old, data_dir=self.data)
        saved = old_source.save_draft(0, draft)
        with patch.object(review, "default_data_dir", return_value=self.data):
            task = dict(id="multi-review", goal="fixture", revision=1, generation=1, paths=pages, writer="author",
                        commands=["cat fixture"], ui="prototype_only", inputs=[self.plan], document_baseline={},
                        approval={"digest": "a"*64}, prototype_stage={"plan": self.plan})
            task["source_baseline"] = delivery._snapshot(self.project, task)
            task["git_bases"] = delivery._bases(self.project, task)
            task["prototype_evidence"] = delivery.prototype_evidence(self.project, task)
            call = {"type":"response_item", "payload":{"type":"function_call", "name":"exec_command", "call_id":"author",
                    "arguments":json.dumps({"cmd":"cat fixture", "workdir":str(self.project)})}}
            result = {"type":"response_item", "payload":{"type":"function_call_output", "call_id":"author",
                      "output":json.dumps({"exit_code":0,"output":"fixture"})}}
            body = b"\n".join(json.dumps(event).encode() for event in (call, result))
            (self.project / "receipt.jsonl").write_bytes(body)
            delivery.deliver(self.project, task, {"runs":[dict(command="cat fixture", exit_code=0, agent_id="author", path="receipt.jsonl", sha256=records.digest(body))]})
            task["delivery"]["prototype_review"] = old["review_id"]
            basis = _basis(task)
            task["visual_preview"] = dict(basis, instance="fixture-instance", anchor="fixture-preview")
            receipt = dict(basis, instance="fixture-instance", anchor="fixture-preview", event="fixture-confirmation")
            task["review"] = dict(receipt, sha256=records.json_digest(receipt))
            self.assertTrue(delivery.reviewed(self.project, task))
            entry.prepare_delivery(self.project, "project.yaml", pages, data_dir=self.data, migrate=True)
            self.assertTrue(delivery.reviewed(self.project, task))
            self.assertEqual(receipt, {k:v for k,v in task["review"].items() if k != "sha256"})
            self.path.write_bytes(self.path.read_bytes().replace(b"<title>Settings</title>", b"<title>Changed</title>"))
            self.assertFalse(delivery.reviewed(self.project, task))
            self.assertEqual({pages[1]}, set(delivery.preserved_visual_pages(self.project, task)))
            entry.prepare_delivery(self.project, "project.yaml", pages, data_dir=self.data)
            current, _, _, _ = capture_live(*args, data_dir=self.data)
            register_live(self.project, current, data_dir=self.data)
            inherit_unchanged_draft(self.project, current, old, data_dir=self.data)
            inherited = LiveSource(self.project, current, data_dir=self.data).read_draft()
            self.assertEqual(["item-2"], [item["id"] for item in inherited["draft"]["items"]])
            self.assertEqual(3, inherited["draft"]["nextItem"])
            self.assertEqual(saved, old_source.read_draft())
            lineage = self.data / current["project_id"] / current["request_id"] / "live" / current["review_id"] / "draft-lineage.json"
            self.assertEqual([pages[1]], json.loads(lineage.read_bytes())["pages"])

    def test_failed_migration_preserves_old_catalog_and_refuses_tampered_assets(self):
        old = self.install("rc9")
        viewer = self.prototype / entry.VIEWER / "file-page.js"
        original = viewer.read_bytes()
        viewer.write_bytes(b"user-customized")
        project, data = tree_snapshot(self.project), tree_snapshot(self.data)
        with self.assertRaisesRegex(ValueError, "已修改"):
            entry.prepare_delivery(self.project, "project.yaml", [self.page], data_dir=self.data, migrate=True)
        self.assertEqual(project, tree_snapshot(self.project))
        self.assertEqual(data, tree_snapshot(self.data))
        viewer.write_bytes(original)
        cache = self.data / "tools" / old["payload_sha256"] / "file-page.js"
        cache.chmod(0o600)
        cache.write_bytes(original + b"tampered")
        with self.assertRaisesRegex(ValueError, "摘要不匹配"):
            entry.require_prepared(self.project, "project.yaml", [self.page], data_dir=self.data)
        # 工具引用或原稿内的普通链接不能扩展本次所选目录。
        with self.assertRaises(ValueError):
            entry.prepare_delivery(self.project, "project.yaml", ["../other.html"], data_dir=self.data, migrate=True)


class NativeRejectionCompatibility(unittest.TestCase):
    @staticmethod
    def event(kind, **fields):
        return {"type": "event_msg", "payload": {"type": kind, "turn_id": "work", **fields}}

    @staticmethod
    def row(kind, cid, **fields):
        return {"type": "response_item", "payload": {"type": kind, "call_id": cid, **fields}}

    @staticmethod
    def blocks(*values):
        return [{"type": "input_text", "text": value} for value in values]

    def test_apply_patch_preflight_rejection_is_settled_without_exit_or_write(self):
        row, event, blocks = self.row, self.event, self.blocks
        patch_text = "*** Begin Patch\n*** Update File: lib/demo.py\n@@\n-old\n+new\n*** End Patch"
        call = row("custom_tool_call", "patch", name="exec", input="text(await tools.apply_patch(" + json.dumps(patch_text) + "));\n")
        failed = row("custom_tool_call_output", "patch", output=blocks("Script failed\nWall time 0.0 seconds\nOutput:\n",
            "Script error:\napply_patch verification failed: Failed to find expected lines in lib/demo.py:\nold"))
        start, end = event("task_started"), event("task_complete")
        command = "python3 -B -m unittest approved"
        launch = row("custom_tool_call", "command", name="exec", input="text(await tools.exec_command(" + json.dumps({"cmd": command}) + "));\n")
        native = event("item_completed", item={"type": "CommandExecution", "id": "execution", "process_id": "42",
            "status": "completed", "exit_code": 0, "command_sha256": sha256(command.encode()).hexdigest(),
            "process_output_sha": native_processes.process_output_digest("OK")})
        exited = row("custom_tool_call_output", "command", output=blocks("Script completed", json.dumps({"exit_code": 0, "output": "OK"})))
        settled = [start, call, failed, launch, native, exited, end]
        facts = dispatch_contract.native_event_settlement("codex", settled)
        self.assertFalse(facts.changed_files)
        self.assertTrue(facts.unknown)  # opaque helper, not a failed approved check
        self.assertEqual(approved_pairs([start, launch, native, exited, end], [command]), approved_pairs(settled, [command]))
        # Actual Harness verify_origin consumer accepts only the older complete projection.
        from lib.harness.qa import session_delivery
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder).resolve()
            _, *events = deepcopy(approved_pairs(settled, [command])[0])
            for original_event in events:
                if original_event.get("payload", {}).get("item", {}).get("command_sha256"):
                    original_event["payload"]["item"].pop("command_sha256")
            transcript = project / "native.jsonl"
            body = b"\n".join(json.dumps(event).encode() for event in events)
            transcript.write_bytes(body)
            runs = {"runs": [dict(path=transcript.name, sha256=sha256(body).hexdigest(), command=command)]}
            self.assertEqual({"command"}, session_delivery.verify_origin(project, runs, settled, approved_commands=[command]))
            body = b"\n".join(json.dumps(event).encode() for event in events[:-1])
            transcript.write_bytes(body); runs["runs"][0]["sha256"] = sha256(body).hexdigest()
            with self.assertRaises(TaskGraphError):
                session_delivery.verify_origin(project, runs, settled, approved_commands=[command])
        cell = "isolated:patch"
        running = row("custom_tool_call_output", "patch", output=blocks(f"Script running with cell ID {cell}\nWall time 0.1 seconds\nOutput:\n"))
        wait = row("function_call", "wait", name="wait", namespace="functions", arguments=json.dumps({"cell_id": cell}))
        done = row("function_call_output", "wait", output=failed["payload"]["output"])
        joined = dispatch_contract.join_codex_waits([start, call, running, wait, done, launch, native, exited, end])
        facts = dispatch_contract.native_event_settlement("codex", joined)
        self.assertFalse(facts.changed_files)
        self.assertEqual(approved_pairs(settled, [command]), approved_pairs(joined, [command]))
        for invalid in (
                [start, call, running, wait, end],
                [start, call, running, wait, done, done, end],
                [start, call, event("item_completed", item={"type": "FileChange", "id": "changed", "status": "completed"}), failed, end],
                [start, {**call, "payload": {**call["payload"], "input": call["payload"]["input"] + launch["payload"]["input"]}}, failed, end],
                [start, call, failed, launch, {**native, "payload": {**native["payload"], "item": {**native["payload"]["item"], "command_sha256": "a" * 64}}}, exited, end],
                [start, call, failed, launch, native, native, exited, end]):
            with self.subTest(case=len(invalid)):
                observed = dispatch_contract.join_codex_waits(invalid)
                facts = dispatch_contract.native_event_settlement("codex", observed)
                self.assertTrue(facts.changed_files or facts.resource_risk)
                with self.assertRaises(TaskGraphError):
                    approved_pairs(observed, [command])


    def test_yielded_script_and_process_poll_require_independent_complete_exit(self):
        row, event, blocks = self.row, self.event, self.blocks
        command = "python3 -B -m unittest approved"
        start, end = event("task_started"), event("task_complete")
        call = row("custom_tool_call", "launch", name="exec", input="text(await tools.exec_command(" + json.dumps({"cmd": command}) + "))")
        header = "Script running with cell ID process:cell\nWall time 0.1 seconds\nOutput:\n"
        initial = row("custom_tool_call_output", "launch", output=blocks(header))
        wait = row("function_call", "wait", name="wait", namespace="functions", arguments=json.dumps({"cell_id": "process:cell"}))
        started = event("item_started", item={"type": "CommandExecution", "id": "execution", "process_id": "42",
            "status": "in_progress", "command_sha256": sha256(command.encode()).hexdigest()})
        running = row("function_call_output", "wait", output=blocks("Script completed", json.dumps({"session_id": 42, "output": ""})))
        poll = row("custom_tool_call", "poll", name="exec", input='text(await tools.write_stdin({session_id:42,chars:""}))')
        stopped = event("item_completed", item={"type": "CommandExecution", "id": "execution", "process_id": "42",
            "status": "completed", "exit_code": 0, "command_sha256": sha256(command.encode()).hexdigest(),
            "process_output_sha": native_processes.process_output_digest("OK")})
        final = row("custom_tool_call_output", "poll", output=blocks("Script completed", json.dumps({"exit_code": 0, "output": "OK"})))
        prefix = [start, call, started, initial, wait, running, poll]
        complete = dispatch_contract.join_codex_waits([*prefix, stopped, final, end])
        facts = dispatch_contract.native_event_settlement("codex", complete)
        self.assertFalse(facts.changed_files)
        self.assertEqual(command, approved_pairs(complete, [command])[0][0])
        for suffix in ([final, end], [stopped, end], [stopped, stopped, final, end], [stopped, final, final, end]):
            with self.subTest(suffix=len(suffix)), self.assertRaises(TaskGraphError):
                approved_pairs(dispatch_contract.join_codex_waits([*prefix, *suffix]), [command])


def load_tests(loader, standard_tests, pattern):
    from tests.prototype.test_prototype_review import PrototypeReviewTest
    standard_tests.addTest(PrototypeReviewTest("test_released_v2_and_v3_archives_require_explicit_identity_and_keep_original_html"))
    from tests.prototype.test_prototype_file_entry import PrototypeFileEntryTest
    for case in ("test_restore_portable_catalog_without_importing_dead_bindings",
                 "test_historical_mount_is_diagnosed_without_reading_or_rewriting_its_root",
                 "test_multifile_failure_restores_unchanged_output_and_preserves_user_edit"):
        standard_tests.addTest(PrototypeFileEntryTest(case))
    return standard_tests


if __name__ == "__main__":
    unittest.main()
