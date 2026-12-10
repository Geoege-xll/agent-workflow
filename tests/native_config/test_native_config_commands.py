"""安全维护命令的纯读取、令牌边界与真实并发启动；所有根均显式使用临时目录。"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
import hashlib
import json
import os
from pathlib import Path
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import zipfile

from native_config import commands
from native_config.console import lifecycle
from native_config.console.lifecycle import (ConsoleLifecycleError, configuration_identity, open_console,
                                             process_lock, read_connection)
from native_config.transport import ROOT, service_version
from native_config.service import ModelService



class CandidateTrialTest(unittest.TestCase):
    def setUp(self):
        from tests.packaging.test_candidate_delivery import CandidateRegistrationTest
        self.fixture = CandidateRegistrationTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.freeze(include_antigravity_hooks=False)

    @property
    def arguments(self):
        arguments = ["--candidate-dir", str(self.fixture.candidate), "--manifest-sha256", self.fixture.pin]
        for host, path in self.fixture.projects.items():
            arguments.extend(["--" + host + "-project", str(path)])
        return arguments

    def cli(self, action, *arguments, code=0):
        command = [sys.executable, "-B", str(ROOT / "scripts/agent_config.py"), "candidate", action, *arguments]
        result = subprocess.run(command, cwd=self.fixture.root, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def test_preview_reports_residual_hooks_in_only_the_selected_project(self):
        projects = self.fixture.projects
        codex = projects["codex"] / "plugins/xy-workflow/hooks"
        agy = projects["antigravity"] / ".agents/plugins/xy-workflow"
        files = {codex / "hooks.json": b'{"hooks":{"PreToolUse":[]}}',
                 codex / "write_guard.py": b"old guard",
                 agy / "hooks.json": b'{"old":{}}',
                 agy / "hooks/guard_command.py": b"old command"}
        for path, body in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)
        requests = self.cli("preview", *self.arguments)["requests"]
        self.assertEqual(["SessionStart", "Stop"], requests["codex"]["pending_hook_events"])
        for host, state, paths in (("codex", "differs_from_candidate", [codex / "write_guard.py"]),
                                   ("antigravity", "unexpected", [agy / "hooks.json", agy / "hooks/guard_command.py"])):
            with self.subTest(host=host):
                observed = requests[host]["existing_plugin_hooks"]
                self.assertEqual(state, observed["declaration_state"])
                self.assertEqual(set(map(str, paths)), set(observed["retired_files_present"]))
        self.assertIsNone(requests["antigravity"]["hooks_sha256"])
        for path, body in files.items():
            self.assertEqual(body, path.read_bytes())

    def test_preview_reads_the_new_antigravity_hook_fingerprint_without_changing_project(self):
        self.fixture.candidate = self.fixture.root / "frozen with native hooks"
        self.fixture.freeze()
        row = next(row for row in self.fixture.record["artifacts"]
                   if row.get("host") == "antigravity" and row["kind"] == "plugin")
        with zipfile.ZipFile(self.fixture.candidate / row["path"]) as archive:
            declaration = archive.read("hooks.json")
        target = self.fixture.projects["antigravity"] / ".agents/plugins/xy-workflow/hooks.json"
        target.parent.mkdir(parents=True)
        target.write_bytes(declaration)

        review = self.cli("preview", *self.arguments)

        request = review["requests"]["antigravity"]
        fingerprint = hashlib.sha256(declaration).hexdigest()
        self.assertEqual(fingerprint, request["hooks_sha256"])
        self.assertEqual({"declaration_path": str(target), "declaration_state": "matches_candidate",
                          "declaration_sha256": fingerprint, "retired_files_present": []},
                         request["existing_plugin_hooks"])
        self.assertFalse(review["native_registration_verified"])
        self.assertFalse(review["native_trust_verified"])
        self.assertFalse(review["runtime_verified"])
        self.assertEqual(declaration, target.read_bytes())

    def test_preview_rejects_unapproved_antigravity_hook_actions_and_file_sets(self):
        for index, (options, message) in enumerate((
                ({"extra_hook": "antigravity"}, "Hook 事件或动作不匹配"),
                ({"extra_hook": "antigravity-undeclared-file"}, "未声明的 Hook 资源"),
                ({"missing_resource": ("antigravity", "hooks/native_dispatch.py")}, "缺少冻结的宿主 Hook 文件"))):
            with self.subTest(options=options):
                self.fixture.candidate = self.fixture.root / f"invalid-antigravity-{index}"
                self.fixture.freeze(**options)
                rejected = self.cli("preview", *self.arguments, code=1)
                self.assertIn(message, rejected["error"])

    def test_antigravity_hook_validator_rejects_retired_and_case_variant_paths(self):
        from native_config.candidates.sources import checked_hooks
        from native_config.contracts import ConfigError

        for path, message in (("hooks/write_guard.py", "已撤下"), ("Hooks.json", "未声明"),
                              ("HOOKS/undeclared.py", "未声明")):
            with self.subTest(path=path), self.assertRaisesRegex(ConfigError, message):
                checked_hooks("antigravity", {path: (b"{}", 0o644)})

    def test_cross_process_conflict_resume_and_exact_restore(self):
        import shutil
        review = self.cli("preview", *self.arguments)
        self.assertFalse(review["native_trust_verified"])
        trial = self.cli("trial-create", *self.arguments, "--confirm", review["preview_sha256"])
        root = Path(trial["trial_root"])
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        handle = ["--transaction", trial["transaction"], "--confirm", trial["confirm"]]
        # 下列文件全部属于刚创建的临时登记。每个 CLI 调用使用新进程。
        originals = {}
        for host in self.fixture.projects:
            target = root / host / "registration"
            originals[host] = (target.stat().st_ino, target.read_bytes())
            (root / host / "history-sentinel").write_bytes(b"existing session")
        changed = root / "claude/registration"
        changed.write_bytes(b"concurrent change")
        conflict = self.cli("trial-register", *handle, code=1)
        self.assertIn("claude", conflict["error"])
        self.assertEqual(b"concurrent change", changed.read_bytes())
        self.assertTrue((root / "codex/candidate.zip").is_file())
        changed.write_bytes(originals["claude"][1])
        # 模拟进程在 AGY 占有归档副本、保存旧记录之后退出。
        agy = root / "antigravity"
        (agy / "reserved.zip").rename(agy / "candidate.zip")
        (agy / "registration").rename(agy / "stable-record")
        for attempt in range(2):
            active = self.cli("trial-register", *handle)
            self.assertEqual(set(active["states"].values()), {"candidate"})
            self.assertFalse(active["native_registration_verified"])
        for host, project in self.fixture.projects.items():
            path = root / host
            self.assertNotEqual((path / "registration").read_bytes(), originals[host][1])
            self.assertEqual((project / "old-evidence").read_bytes(), b"preserve")
            row = next(item for item in self.fixture.record["artifacts"] if item.get("host") == host and item["kind"] == "plugin")
            self.assertEqual(hashlib.sha256((path / "candidate.zip").read_bytes()).hexdigest(), row["sha256"])
        for attempt in range(2):
            restored = self.cli("trial-restore", *handle)
            self.assertEqual(set(restored["states"].values()), {"original"})
            self.assertEqual(restored["cleanup"], "retained")
            self.assertIn("第三方文件", restored["cleanup_reason"])
        for host in self.fixture.projects:
            path = root / host
            state = path / "registration"
            self.assertEqual((state.stat().st_ino, state.read_bytes()), originals[host])
            self.assertFalse((path / "candidate.zip").exists())
            self.assertEqual((path / "history-sentinel").read_bytes(), b"existing session")

        for host in self.fixture.projects:
            (root / host / "history-sentinel").unlink()
        self.assertEqual(self.cli("trial-restore", *handle)["cleanup"], "trial_closed")
        self.assertFalse(root.exists())
        self.assertEqual(self.cli("trial-restore", *handle)["status"], "trial_absent")
        self.assertEqual(self.cli("trial-close", "--transaction", trial["transaction"], "--confirm",
                                  trial["close_receipt"])["status"], "trial_absent")

    def test_interrupted_copy_close_verifies_partial_bytes_and_preserves_foreign_data(self):
        from contextlib import redirect_stderr
        import io
        import shutil
        from native_config.candidates import maintenance
        from native_config.cli import parser
        review = self.cli("preview", *self.arguments)
        args = parser().parse_args(["candidate", "trial-create", *self.arguments, "--confirm", review["preview_sha256"]])
        observe = maintenance.object_id
        def stop_mid_copy(fd, name):
            observed = observe(fd, name)
            if name == "reserved.zip" and observed and observed[3] != hashlib.sha256(b"").hexdigest():
                writer = os.open(name, os.O_WRONLY | os.O_NOFOLLOW, dir_fd=fd)
                try:
                    os.ftruncate(writer, 17)
                finally:
                    os.close(writer)
                raise KeyboardInterrupt
            return observed
        trace = io.StringIO()
        with redirect_stderr(trace), mock.patch.object(maintenance, "object_id", side_effect=stop_mid_copy):
            with self.assertRaises(KeyboardInterrupt):
                maintenance.execute(args)
        receipt = json.loads(trace.getvalue().splitlines()[-1])
        root = Path(receipt["trial_root"])
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        handle = ["--transaction", receipt["transaction"], "--confirm", receipt["close_receipt"]]
        partial = root / "codex/reserved.zip"
        prefix = partial.read_bytes()
        partial.write_bytes(b"unrelated document")
        self.assertIn("codex", self.cli("trial-close", *handle, code=1)["error"])
        self.assertEqual(partial.read_bytes(), b"unrelated document")
        partial.write_bytes(prefix)
        self.assertEqual(self.cli("trial-close", *handle)["status"], "trial_closed")
        self.assertFalse(root.exists())
        self.assertEqual(self.cli("trial-close", *handle)["status"], "trial_absent")

    def test_close_recovers_create_interruptions_before_and_after_the_plan(self):
        from contextlib import redirect_stderr
        import io
        import shutil
        from native_config.candidates import maintenance
        from native_config.cli import parser

        preview = self.cli("preview", *self.arguments)
        args = parser().parse_args(["candidate", "trial-create", *self.arguments,
                                    "--confirm", preview["preview_sha256"]])
        mkdir, create, move = os.mkdir, maintenance.create_file, maintenance.move_owned

        def after_first_host(name, *arguments, **keywords):
            mkdir(name, *arguments, **keywords)
            if str(name).startswith(".allocate-"):
                raise KeyboardInterrupt

        def after_first_placeholder(fd, name, body):
            node = create(fd, name, body)
            if name.startswith(".allocate-"):
                raise KeyboardInterrupt
            return node

        def before_first_placeholder_move(handle, source, destination, expected):
            if destination == "registration":
                raise KeyboardInterrupt
            return move(handle, source, destination, expected)

        for owner, method, interrupt in ((os, "mkdir", after_first_host),
                                         (maintenance, "create_file", after_first_placeholder),
                                         (maintenance, "move_owned", before_first_placeholder_move)):
            with self.subTest(method=method):
                trace = io.StringIO()
                with redirect_stderr(trace), mock.patch.object(owner, method, side_effect=interrupt):
                    with self.assertRaises(KeyboardInterrupt):
                        maintenance.execute(args)
                receipt = json.loads(trace.getvalue().splitlines()[-1])
                root = Path(receipt["trial_root"])
                self.addCleanup(shutil.rmtree, root, ignore_errors=True)
                self.addCleanup(shutil.rmtree, root.with_name(root.name + ".closing"), ignore_errors=True)
                self.assertEqual(method == "move_owned", (root / "plan.json").is_file())
                private_host = next(root.glob(".allocate-*-codex"))
                unknown = private_host / "registration"
                unknown.write_bytes(b"")
                handle = ["--transaction", receipt["transaction"], "--confirm", receipt["close_receipt"]]
                self.assertIn("保留现场", self.cli("trial-close", *handle, code=1)["error"])
                self.assertEqual(b"", unknown.read_bytes())
                unknown.rename(self.fixture.root / ("preserved-" + method))
                self.assertEqual("trial_closed", self.cli("trial-close", *handle)["status"])
                self.assertEqual("trial_absent", self.cli("trial-close", *handle)["status"])

    def test_close_recovers_unpublished_plan_and_ready_at_every_write_stage(self):
        from contextlib import redirect_stderr
        import io
        import shutil
        from native_config.candidates import maintenance
        from native_config.cli import parser

        preview = self.cli("preview", *self.arguments)
        args = parser().parse_args(["candidate", "trial-create", *self.arguments,
                                    "--confirm", preview["preview_sha256"]])
        create = maintenance.create_file
        for metadata in ("plan.json", "ready"):
            for size in (0, 11, None):
                with self.subTest(metadata=metadata, size=size):
                    def interrupt(fd, name, body):
                        if name == metadata or name.endswith("-" + metadata):
                            create(fd, name, body[:size])
                            raise KeyboardInterrupt
                        return create(fd, name, body)

                    trace = io.StringIO()
                    with redirect_stderr(trace), mock.patch.object(maintenance, "create_file", side_effect=interrupt):
                        with self.assertRaises(KeyboardInterrupt):
                            maintenance.execute(args)
                    receipt = json.loads(trace.getvalue().splitlines()[-1])
                    root = Path(receipt["trial_root"])
                    self.addCleanup(shutil.rmtree, root, ignore_errors=True)
                    self.addCleanup(shutil.rmtree, root.with_name(root.name + ".closing"), ignore_errors=True)
                    final = root / metadata
                    self.assertFalse(final.exists())
                    prepared, = root.glob(f".allocate-*-{metadata}")
                    original = prepared.read_bytes()
                    handle = ["--transaction", receipt["transaction"], "--confirm", receipt["close_receipt"]]
                    final.write_bytes(b"foreign at official name")
                    self.assertIn("保留现场", self.cli("trial-close", *handle, code=1)["error"])
                    self.assertEqual(b"foreign at official name", final.read_bytes())
                    final.rename(self.fixture.root / f"foreign-{metadata}-{size}")
                    prepared.write_bytes(b"foreign in preparation slot")
                    self.assertIn("保留现场", self.cli("trial-close", *handle, code=1)["error"])
                    self.assertEqual(b"foreign in preparation slot", prepared.read_bytes())
                    prepared.write_bytes(original)
                    self.assertEqual("trial_closed", self.cli("trial-close", *handle)["status"])
                    self.assertEqual("trial_absent", self.cli("trial-close", *handle)["status"])

    def test_close_captures_exact_objects_and_recovers_after_same_name_replacement(self):
        import shutil
        from native_config.candidates import maintenance

        review = self.cli("preview", *self.arguments)
        for replaced in ("registration", "codex", "ready"):
            with self.subTest(replaced=replaced):
                trial = self.cli("trial-create", *self.arguments, "--confirm", review["preview_sha256"])
                root = Path(trial["trial_root"])
                closing = root.with_name(root.name + ".closing")
                self.addCleanup(shutil.rmtree, root, ignore_errors=True)
                self.addCleanup(shutil.rmtree, closing, ignore_errors=True)
                rename = maintenance._rename_directory_exclusive
                saved = ".saved-original"

                def replace_after_verification(fd, source, destination):
                    if source == replaced and destination.startswith(".remove-"):
                        os.rename(source, saved, src_dir_fd=fd, dst_dir_fd=fd)
                        if source == "codex":
                            os.mkdir(source, 0o700, dir_fd=fd)
                        else:
                            # ready 即使正文相同，仍然是未经核验的另一 inode。
                            body = trial["confirm"].encode() if source == "ready" else b"foreign"
                            maintenance.create_file(fd, source, body)
                    return rename(fd, source, destination)

                with mock.patch.object(maintenance, "_rename_directory_exclusive", side_effect=replace_after_verification):
                    with self.assertRaisesRegex(ValueError, "收口期间被替换"):
                        maintenance.close_trial(trial["transaction"], trial["close_receipt"])
                parent = next(closing.glob(".remove-*-codex")) if replaced == "registration" else closing
                new, old = parent / replaced, parent / saved
                self.assertNotEqual(new.stat().st_ino, old.stat().st_ino)
                foreign = self.fixture.root / ("preserved-" + replaced)
                new.rename(foreign)
                old.rename(new)
                self.assertEqual(self.cli("trial-close", "--transaction", trial["transaction"], "--confirm",
                                          trial["close_receipt"])["status"], "trial_closed")
                self.assertFalse(closing.exists())
                self.assertTrue(foreign.exists())

    def test_close_retries_after_capturing_the_empty_root(self):
        from native_config.candidates import maintenance

        review = self.cli("preview", *self.arguments)
        trial = self.cli("trial-create", *self.arguments, "--confirm", review["preview_sha256"])
        root = Path(trial["trial_root"])
        captured = root.with_name(root.name + ".remove-" + hashlib.sha256(
            trial["close_receipt"].encode("ascii")).hexdigest()[:32])
        rmdir = os.rmdir

        def interrupted(name, *, dir_fd=None):
            if name == captured.name:
                raise KeyboardInterrupt
            rmdir(name, dir_fd=dir_fd)

        with mock.patch.object(maintenance.os, "rmdir", side_effect=interrupted):
            with self.assertRaises(KeyboardInterrupt):
                maintenance.close_trial(trial["transaction"], trial["close_receipt"])
        try:
            handle = ["--transaction", trial["transaction"], "--confirm", trial["close_receipt"]]
            self.assertEqual("trial_closed", self.cli("trial-close", *handle)["status"])
            self.assertFalse(captured.exists())
            self.assertEqual("trial_absent", self.cli("trial-close", *handle)["status"])
        finally:
            if captured.exists():
                captured.rmdir()

    def test_preview_rejects_archive_target_and_snapshot_drift(self):
        review = self.cli("preview", *self.arguments)
        shared = [*self.arguments]
        shared[shared.index("--claude-project") + 1] = str(self.fixture.projects["codex"])
        self.assertEqual("rejected", self.cli("preview", *shared, code=1)["status"])
        config = self.fixture.projects["codex"] / ".codex/config.toml"
        config.parent.mkdir()
        config.write_text("# new configuration\n")
        rejected = self.cli("trial-create", *self.arguments, "--confirm", review["preview_sha256"], code=1)
        self.assertIn("快照", rejected["error"])
        self.assertEqual("rejected", self.cli("trial-restore", "--transaction", str(config.parent),
                                              "--confirm", "0" * 64, code=1)["status"])
        row = self.fixture.record["artifacts"][-1]
        (self.fixture.candidate / row["path"]).write_bytes(b"wrong archive")
        self.assertIn("SHA-256", self.cli("preview", *self.arguments, code=1)["error"])

    def test_only_explicit_native_observation_uses_official_queries(self):
        from native_config.candidates.hosts import observe_claude
        root = self.fixture.candidate
        project = self.fixture.projects["claude"]
        market = root / "workflow/local/claude"
        source = market / "plugins/xy-workflow"
        official = [[{"name": "xy-workflow-local", "source": "directory", "path": str(market),
                      "installLocation": str(market)}],
                    [{"id": "xy-workflow@xy-workflow-local", "version": "3.1.4", "folderVersion": "3.1.4",
                      "scope": "user", "enabled": True, "installPath": str(source), "readFromFolder": str(source)}]]
        manifest = ".claude-plugin/plugin.json"
        fixture = {manifest: ((source / manifest).read_bytes(), 0o644)}
        with mock.patch("subprocess.run", side_effect=[subprocess.CompletedProcess([], 0, json.dumps(rows).encode())
                                                       for rows in official]) as run:
            observed = observe_claude(root, project, self.fixture.root, "3.1.4", fixture)
        self.assertTrue(observed["registration_fields_match"])
        self.assertTrue(observed["native_manifest_bytes_match"])
        self.assertFalse(observed["native_trust_verified"])
        self.assertEqual([call.args[0][1:] for call in run.call_args_list],
                         [["plugin", "marketplace", "list", "--json"], ["plugin", "list", "--json"]])
        self.assertTrue(all(call.kwargs["cwd"] == project for call in run.call_args_list))


class SafeCommandTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name).resolve()
        self.data = self.root / "missing-data"
        self.home = self.root / "missing-home"
        self.project = self.root / "project"
        self.project.mkdir()

    def tearDown(self):
        self.temporary.cleanup()

    def execute(self, action, **kwargs):
        return commands.execute(action, self.data, home=self.home, **kwargs)

    def record(self, **changes):
        directory = self.data / "console"
        directory.mkdir(parents=True, mode=0o700)
        record = {"port": 12345, "token": "s" * 43, "pid": os.getpid(), "instance_id": "instance",
                  "protocol_version": 2, "service_version": service_version(),
                  "configuration_identity": configuration_identity(ModelService(self.data, home=self.home))}
        record.update(changes)
        target = directory / "connection.json"
        target.write_text(json.dumps(record))
        target.chmod(0o600)
        return target, record

    def snapshot(self):
        return {str(path.relative_to(self.root)): (path.stat().st_mode, path.read_bytes() if path.is_file() else None)
                for path in self.root.rglob("*")}

    def assert_read_only(self, action, expected, **kwargs):
        before = self.snapshot()
        # 快照验证字节和模式；主动禁止写操作及启动依赖，防止创建后删除绕过快照。
        with ExitStack() as stack:
            for name in ("mkdir", "chmod", "write_bytes", "write_text", "unlink", "rename", "replace"):
                stack.enter_context(mock.patch.object(Path, name, side_effect=AssertionError("只读命令发生写操作")))
            for target in ("native_config.commands.open_console", "native_config.console.lifecycle.process_lock", "subprocess.Popen",
                           "webbrowser.open", "native_config.service.ModelService.context",
                           "native_config.service.ModelService.catalog", "native_config.service.ModelService._capture"):
                stack.enter_context(mock.patch(target, side_effect=AssertionError("只读命令启动依赖")))
            result, exit_code = self.execute(action, **kwargs)
        self.assertEqual(result["state"], expected, result)
        self.assertEqual(self.snapshot(), before)
        self.assertIsNone(result["launch_file"])
        return result, exit_code

    def test_missing_status_and_doctor_do_not_create_any_roots(self):
        for action in ("status", "doctor"):
            result, code = self.assert_read_only(action, "stopped")
            self.assertEqual(code, 0)
            self.assertEqual(result["component"]["integrity"], "development_source")
            self.assertFalse(self.data.exists())
            self.assertFalse(self.home.exists())
            self.assertEqual(result["location"], {"host": "codex", "scope": "global", "project": None})

    def test_doctor_reports_invalid_preferences_without_starting_or_repairing(self):
        from native_config.preference_contract import preference_path
        target = preference_path("codex", self.home)
        target.parent.mkdir(parents=True)
        target.write_bytes(b'{"synthetic-private-marker":')
        result, code = self.assert_read_only("doctor", "error", project=str(self.project))
        self.assertEqual(code, 1)
        self.assertEqual(result["code"], "dispatch_preferences_invalid")
        self.assertEqual(result["service"]["state"], "stopped")
        issue = next(row for row in result["diagnostics"] if row["code"] == result["code"])
        self.assertEqual((issue["severity"], issue["source"]), ("error", str(target)))
        self.assertIn("恢复有效配置", issue["message"])
        self.assertNotIn("synthetic-private-marker", json.dumps(result))
        self.assertFalse(self.data.exists())

    def test_explicit_preparation_source_identity_and_invalid_source_are_read_only(self):
        from tests.native_config.test_native_preparation import make_source
        source = make_source(self.root / "plugin")
        # 记录来自无来源旧服务；即使配置根一致，也不能串用准备候选。
        target, record = self.record()
        for action in ("status", "doctor"):
            result, code = self.assert_read_only(action, "configuration_conflict", preparation_source=source)
            self.assertEqual(code, 1)
            self.assertTrue(result["native_preparation"]["supported"])
            if action == "doctor":
                report = result["native_role_upgrade"]
                self.assertFalse(report["runtime_verified"])
                self.assertEqual(report["package_version"], "3.0.4")
                self.assertEqual({row["reason"] for row in report["definitions"]}, {"missing_definition"})
            self.assertEqual(json.loads(target.read_text()), record)
        target.unlink()
        missing = self.root / "missing-plugin"
        result, code = self.assert_read_only("doctor", "stopped", preparation_source=missing)
        self.assertEqual(code, 0)
        self.assertFalse(result["native_preparation"]["supported"])
        self.assertTrue(any(row["code"] == "native_preparation_source_unavailable" for row in result["diagnostics"]))

    def test_open_fills_user_definitions_before_reusing_console_for_project(self):
        from tests.native_config.test_native_preparation import make_source, TEST_NAMES
        source = make_source(self.root / "plugin")
        opened = {"url": "http://127.0.0.1:12345/#token=" + "s" * 43,
                  "reused": True, "protocol_version": 2, "service_version": service_version()}

        project_agent = self.project / ".codex/agents/xy-web.toml"
        project_agent.parent.mkdir(parents=True)
        project_agent.write_text('name="xy-web"\ndescription="project"\ndeveloper_instructions="keep"\n')
        project_before = project_agent.read_bytes(), project_agent.stat().st_mtime_ns

        def inspect_open(*args, **kwargs):
            # 不模拟文件创建或 storage：控制台启动替身只验证真实创建已在调用前完成。
            parent = self.home / ".codex/agents"
            self.assertEqual({path.stem for path in parent.glob("*.toml")}, set(TEST_NAMES))
            self.assertEqual(project_before, (project_agent.read_bytes(), project_agent.stat().st_mtime_ns))
            return opened

        with mock.patch("native_config.commands.open_console", side_effect=inspect_open), \
             mock.patch("native_config.commands._private_launch_file", return_value="private-launch"):
            result, code = self.execute("open", preparation_source=source, project=str(self.project), no_browser=True)
            self.assertEqual((code, result["native_preparation"]["created"]), (0, 7), result)
            self.assertEqual(result["native_preparation"]["project_provided"], 0)
            self.assertEqual(result["native_preparation"]["project_role_conflicts"],
                             {"xy-web": [str(project_agent)]})
            self.assertTrue(result["service"]["reused"])
            before = {path: (path.read_bytes(), path.stat().st_mtime_ns)
                      for path in (self.home / ".codex/agents").glob("*.toml")}
            result, code = self.execute("open", preparation_source=source, project=str(self.project), no_browser=True)
            self.assertEqual((code, result["native_preparation"]["status"]), (0, "unchanged"))
            self.assertEqual(before, {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in before})

    def test_invalid_source_permission_and_conflict_refuse_start_without_raw_errors(self):
        from tests.native_config.test_native_preparation import make_source
        from native_config import storage
        from native_config.contracts import ConflictError
        source = make_source(self.root / "plugin")
        sensitive = "private-secret-do-not-expose"
        for failure in (PermissionError(sensitive), ConflictError(sensitive)):
            with self.subTest(error=type(failure).__name__), \
                 mock.patch.object(storage, "write_batch", side_effect=failure), \
                 mock.patch("native_config.commands.open_console") as opener:
                result, code = self.execute("open", preparation_source=source, no_browser=True)
            self.assertEqual(code, 1)
            self.assertEqual(result["code"], "native_preparation_permission_denied" if isinstance(failure, PermissionError) else "native_preparation_conflict")
            self.assertNotIn(sensitive, json.dumps(result))
            self.assertFalse(self.home.exists())
            opener.assert_not_called()
        (source / "roles/xy-web.md").unlink()
        with mock.patch("native_config.commands.open_console") as opener:
            result, code = self.execute("open", preparation_source=source, no_browser=True)
        self.assertEqual((code, result["code"]), (1, "native_preparation_source_unavailable"))
        opener.assert_not_called()
        self.assertFalse(self.home.exists())

    def test_other_hosts_never_create_codex_definitions(self):
        from tests.native_config.test_native_preparation import make_source
        source = make_source(self.root / "plugin")
        opened = {"url": "http://127.0.0.1:12345/#token=" + "s" * 43,
                  "reused": True, "protocol_version": 2, "service_version": service_version()}
        for host in ("claude", "antigravity"):
            with mock.patch("native_config.commands.open_console", return_value=opened), \
                 mock.patch("native_config.commands._private_launch_file", return_value="private-launch"), \
                 mock.patch.object(ModelService, "prepare_missing_builtins", side_effect=AssertionError("其他宿主补齐Codex文件")):
                result, code = self.execute("open", host=host, preparation_source=source, no_browser=True)
            self.assertEqual(code, 0, result)
            self.assertFalse(self.home.exists())

    def test_bad_records_and_version_conflicts_are_unchanged_and_sanitized(self):
        target, record = self.record(protocol_version=999)
        for action in ("status", "doctor", "open"):
            if action == "open":
                result, code = self.execute(action)
            else:
                result, code = self.assert_read_only(action, "incompatible_service")
            self.assertEqual(code, 1)
            self.assertEqual(result["code"], "incompatible_service")
            self.assertNotIn(record["token"], json.dumps(result))
            self.assertEqual(json.loads(target.read_text()), record)
        target.write_text('{"token":"' + record["token"] + '",bad')
        for action in ("status", "doctor"):
            result, code = self.assert_read_only(action, "invalid_record")
            self.assertEqual(code, 1)
            self.assertNotIn(record["token"], json.dumps(result))

    def test_configuration_conflict_and_public_directory_are_not_repaired(self):
        target, record = self.record(configuration_identity="other-home")
        for action in ("status", "doctor"):
            result, code = self.assert_read_only(action, "configuration_conflict")
            self.assertEqual(code, 1)
        target.parent.chmod(0o755)
        self.assert_read_only("status", "invalid_record")
        self.assertEqual(stat.S_IMODE(target.parent.stat().st_mode), 0o755)

    def test_older_record_from_another_configuration_is_preserved(self):
        target, record = self.record(service_version="0.0.0", instance_id="a" * 32,
                                     configuration_identity="b" * 64)
        with process_lock(target.parent / "service.lock"):
            pass
        before = self.snapshot()
        result, code = self.execute("open", no_browser=True)
        self.assertEqual((code, result["code"]), (1, "configuration_conflict"))
        self.assertNotIn(record["token"], json.dumps(result))
        self.assertEqual(self.snapshot(), before)

    def test_older_record_requires_the_existing_service_lock(self):
        target, record = self.record(service_version="0.0.0", instance_id="a" * 32)
        before = target.read_bytes()
        result, code = self.execute("open", no_browser=True)
        self.assertEqual((code, result["code"]), (1, "incompatible_service"))
        self.assertNotIn(record["token"], json.dumps(result))
        self.assertFalse((target.parent / "service.lock").exists())
        self.assertEqual(target.read_bytes(), before)

    def test_older_record_with_an_unidentified_listener_stays_private(self):
        departed = subprocess.Popen([sys.executable, "-B", "-c", "pass"])
        self.assertEqual(departed.wait(timeout=5), 0)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            listener.settimeout(1)
            target, record = self.record(service_version="0.0.0", instance_id="a" * 32,
                                         pid=departed.pid, port=listener.getsockname()[1])
            with process_lock(target.parent / "service.lock"):
                pass
            before = target.read_bytes()

            result, code = self.execute("open", no_browser=True)

            self.assertEqual((code, result["code"]), (1, "incompatible_service"))
            self.assertNotIn(record["token"], json.dumps(result))
            self.assertEqual(target.read_bytes(), before)
            peer, _ = listener.accept()
            with peer:
                peer.settimeout(1)
                self.assertEqual(peer.recv(4096), b"")

    def test_active_older_record_refuses_open_before_preparing_native_files(self):
        from tests.native_config.test_native_preparation import make_source
        source = make_source(self.root / "plugin")
        identity = configuration_identity(ModelService(self.data, home=self.home, preparation_source=source))
        target, record = self.record(service_version="0.0.0", instance_id="a" * 32,
                                     configuration_identity=identity)
        before = target.read_bytes()
        with process_lock(target.parent / "service.lock"):
            result, code = self.execute("open", preparation_source=source, no_browser=True)
        self.assertEqual((code, result["state"], result["code"]), (1, "incompatible_service", "incompatible_service"))
        self.assertNotIn(record["token"], json.dumps(result))
        self.assertEqual(target.read_bytes(), before)
        self.assertFalse(self.home.exists())

    def test_older_record_with_replaced_inode_is_preserved_even_when_bytes_match(self):
        target, record = self.record(service_version="0.0.0", instance_id="a" * 32)
        with process_lock(target.parent / "service.lock"):
            pass
        before = target.read_bytes()
        replacement = target.with_suffix(".replacement")
        replacement.write_bytes(before)
        replacement.chmod(0o600)
        replacement_identity = replacement.stat().st_ino

        @contextmanager
        def replace_before_lock(path, **options):
            if path == "service.lock":
                replacement.replace(target)
            with process_lock(path, **options) as info:
                yield info

        with mock.patch.object(lifecycle, "process_lock", replace_before_lock):
            result, code = self.execute("open", no_browser=True)
        self.assertEqual((code, result["code"]), (1, "incompatible_service"))
        self.assertNotIn(record["token"], json.dumps(result))
        self.assertEqual(target.stat().st_ino, replacement_identity)
        self.assertEqual(target.read_bytes(), before)

    def test_status_does_not_follow_connection_directory_symlink(self):
        self.data.mkdir()
        external = self.root / "other"
        external.mkdir()
        (self.data / "console").symlink_to(external, target_is_directory=True)
        result, code = self.assert_read_only("doctor", "invalid_record")
        self.assertEqual(code, 1)

    def test_dead_service_has_honest_read_only_state(self):
        self.record()
        with mock.patch("native_config.console.lifecycle._health", side_effect=ConnectionRefusedError):
            result, code = self.assert_read_only("status", "unreachable")
        self.assertEqual(code, 1)
        self.assertIsNone(result["console_url"])

    def test_read_only_status_requires_actual_health_identity_not_pid_or_port(self):
        target, record = self.record()
        health = {key: record[key] for key in ("protocol_version", "service_version", "instance_id", "configuration_identity")}
        with mock.patch("native_config.console.lifecycle._health", return_value=health):
            result, code = self.assert_read_only("status", "ready")
        self.assertEqual(code, 0)
        self.assertEqual(result["console_url"], "http://127.0.0.1:12345/")
        self.assertNotIn(record["token"], json.dumps(result))
        for key in health:
            wrong = {**health, key: "incorrect-identity"}
            with mock.patch("native_config.console.lifecycle._health", return_value=wrong):
                result, code = self.assert_read_only("status", "handshake_failed")
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(target.read_text()), record)

    def test_project_scope_is_selected_without_discovery_or_host_execution(self):
        result, code = self.assert_read_only("doctor", "stopped", project=str(self.project))
        self.assertEqual(code, 0)
        self.assertEqual(result["location"], {"host": "codex", "scope": "project", "project": str(self.project)})
        invalid, code = self.execute("status", project="relative")
        self.assertEqual(code, 2)
        self.assertEqual(invalid["code"], "invalid_arguments")

    def test_release_doctor_checks_manifest_bytes_and_full_closure(self):
        package = self.root / "release"
        package.mkdir()
        files = {}
        for relative in commands.REQUIRED_FILES:
            path = package / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("component " + relative)
            files[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
        manifest = package / "BUILD.json"
        manifest.write_text(json.dumps({"name": commands.PRODUCT, "version": service_version(),
                                        "third_party_dependencies": [], "files": files}))
        with mock.patch.object(commands, "ROOT", package):
            result, code = self.assert_read_only("doctor", "stopped")
            self.assertEqual(code, 0)
            self.assertEqual(result["component"]["integrity"], "verified")
            (package / "native_config/cli.py").write_text("tampered")
            result, code = self.assert_read_only("doctor", "error")
            self.assertEqual(code, 1)
            self.assertEqual(result["code"], "invalid_component")
            (package / "native_config/cli.py").write_text("component native_config/cli.py")
            (package / "unlisted.py").write_text("unexpected")
            result, code = self.assert_read_only("doctor", "error")
            self.assertEqual(code, 1)

    def test_open_browser_false_exception_and_no_browser_keep_private_link(self):
        (self.data / "console").mkdir(parents=True, mode=0o700)
        secret = "a" * 43
        authenticated = f"http://127.0.0.1:12345/#token={secret}&host=codex"
        opened = {"url": authenticated, "reused": True, "protocol_version": 2, "service_version": service_version()}
        for behavior in (False, RuntimeError("secret exception " + secret), True, "no_browser"):
            with mock.patch("native_config.commands.open_console", return_value=opened) as opener, \
                 mock.patch("native_config.console.lifecycle.webbrowser.open", side_effect=behavior if isinstance(behavior, Exception) else None,
                            return_value=behavior is True) as browser:
                result, code = self.execute("open", no_browser=behavior == "no_browser")
            self.assertEqual(result["state"], "ready")
            self.assertNotIn(secret, json.dumps(result))
            self.assertEqual(result["console_url"], "http://127.0.0.1:12345/")
            launch = Path(result["launch_file"])
            self.assertEqual(stat.S_IMODE(launch.stat().st_mode), 0o600)
            self.assertIn("token=" + secret, launch.read_text())
            self.assertIn("&amp;host=codex", launch.read_text())
            self.assertFalse(opener.call_args.kwargs["open_browser"])
            if behavior == "no_browser":
                self.assertEqual(code, 0)
                browser.assert_not_called()
                self.assertEqual(result["browser"]["state"], "not_requested")
            elif behavior is True:
                self.assertEqual(code, 0)
                self.assertEqual(result["browser"]["state"], "opened")
            else:
                self.assertEqual(code, 3)
                self.assertEqual(result["code"], "browser_failed")
                self.assertEqual(result["service"]["state"], "ready")

    def test_private_launch_file_rejects_nonprivate_or_linked_parent(self):
        directory = self.data / "console"
        directory.mkdir(parents=True, mode=0o755)
        directory.chmod(0o755)
        with self.assertRaises(ValueError):
            commands._private_launch_file(self.data, "http://127.0.0.1:12345/#token=private")
        self.assertEqual(list(directory.iterdir()), [])
        directory.rmdir()
        external = self.root / "external"
        external.mkdir(mode=0o700)
        directory.symlink_to(external, target_is_directory=True)
        with self.assertRaises(OSError):
            commands._private_launch_file(self.data, "http://127.0.0.1:12345/#token=private")
        self.assertEqual(list(external.iterdir()), [])

    def test_startup_exception_is_fixed_safe_json(self):
        with mock.patch("native_config.commands.open_console", side_effect=ValueError("token=secret-value")):
            result, code = self.execute("open")
        self.assertEqual(code, 1)
        self.assertEqual(result["code"], "startup_failed")
        self.assertNotIn("secret-value", json.dumps(result))

    def test_missing_private_link_does_not_discard_ready_service(self):
        opened = {"url": "http://127.0.0.1:12345/#token=" + "x" * 43, "reused": True,
                  "protocol_version": 2, "service_version": service_version()}
        with mock.patch("native_config.commands.open_console", return_value=opened), \
             mock.patch("native_config.commands._private_launch_file", side_effect=OSError("secret")):
            result, code = self.execute("open")
        self.assertEqual(code, 1)
        self.assertEqual(result["code"], "launch_file_failed")
        self.assertEqual(result["service"]["state"], "ready")
        self.assertEqual(result["state"], "ready")
        self.assertNotIn("secret", json.dumps(result))

    def test_launch_lock_wait_and_partial_line_share_finite_budget(self):
        directory = self.data / "console"
        directory.mkdir(parents=True, mode=0o700)
        with process_lock(directory / "launch.lock"):
            started = time.monotonic()
            with self.assertRaises(ConsoleLifecycleError) as caught:
                open_console(self.data, home=self.home, timeout=0.3)
            self.assertEqual(caught.exception.code, "launch_timeout")
            self.assertLess(time.monotonic() - started, 0.8)
        original = subprocess.Popen
        # 真实子进程写半行后睡眠；若仍使用 readline，该测试会挂到外层超时。
        owned = []
        def partial_child(*_args, **kwargs):
            child = original([sys.executable, "-B", "-c",
                              "import signal,sys,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);"
                              "sys.stdout.write('{');sys.stdout.flush();time.sleep(10)"], **kwargs)
            owned.append(child)
            return child
        with mock.patch("native_config.console.lifecycle.subprocess.Popen", side_effect=partial_child):
            started = time.monotonic()
            with self.assertRaises(ConsoleLifecycleError) as caught:
                open_console(self.data, home=self.home, timeout=0.4)
            self.assertEqual(caught.exception.code, "launch_timeout")
            self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(len(owned), 1)
        owned[0].wait(timeout=0.5)
        self.assertIsNotNone(owned[0].poll(), "启动超时后必须回收本次子进程")


class SafeCommandLoopbackTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name).resolve()
        self.data = self.root / "data"
        self.home = self.root / "home"
        self.home.mkdir()
        self.project = self.root / "project"
        self.project.mkdir()
        self.pid = None

    def tearDown(self):
        if self.pid is not None:
            try:
                os.kill(self.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            deadline = time.monotonic() + 5
            while (self.data / "console/connection.json").exists() and time.monotonic() < deadline:
                time.sleep(0.02)
        self.temporary.cleanup()

    def command(self, action, *extra):
        return [sys.executable, "-B", str(ROOT / "scripts/agent_config.py"), action,
                "--home", str(self.home), "--data-dir", str(self.data), *extra]

    def test_concurrent_first_open_uses_one_service_and_status_doctor_stay_read_only(self):
        first = subprocess.Popen(self.command("open", "--no-browser"), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        second = subprocess.Popen(self.command("open", "--no-browser", "--project", str(self.project)),
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        receipts = []
        try:
            for child in (first, second):
                stdout, stderr = child.communicate(timeout=12)
                self.assertEqual(child.returncode, 0, stderr.decode())
                receipts.append(json.loads(stdout))
            record = read_connection(self.data / "console")
            self.pid = record["pid"]
            self.assertEqual(sorted(item["service"]["reused"] for item in receipts), [False, True])
            self.assertEqual(len({item["console_url"] for item in receipts}), 1)
            for item in receipts:
                self.assertNotIn(record["token"], json.dumps(item))
                self.assertEqual(stat.S_IMODE(Path(item["launch_file"]).stat().st_mode), 0o600)
            before = {str(p): (p.read_bytes(), p.stat().st_mode) for p in self.data.rglob("*") if p.is_file()}
            for action in ("status", "doctor"):
                queried = subprocess.run(self.command(action, "--project", str(self.project)), capture_output=True, timeout=4)
                self.assertEqual(queried.returncode, 0, queried.stderr.decode())
                result = json.loads(queried.stdout)
                self.assertEqual(result["state"], "ready")
                self.assertNotIn(record["token"], queried.stdout.decode())
                self.assertIsNone(result["launch_file"])
            self.assertEqual(before, {str(p): (p.read_bytes(), p.stat().st_mode) for p in self.data.rglob("*") if p.is_file()})
            self.assertEqual(read_connection(self.data / "console")["pid"], self.pid)
        finally:
            for child in (first, second):
                if child.poll() is None:
                    child.kill()
                child.communicate(timeout=2)
            if self.pid is None:
                record = read_connection(self.data / "console")
                self.pid = record["pid"] if record else None

    @contextmanager
    def older_service(self):
        # 运行实际 serve、回环 HTTP 和服务锁。仅将连接记录的组件版本固定为旧版本。
        old_entry = ("import sys\nfrom native_config import server\nfrom native_config.cli import main\n"
                     "server.service_version = lambda: '0.0.0'\nraise SystemExit(main(sys.argv[1:]))")
        old_command = [sys.executable, "-B", "-c", old_entry, *self.command("serve")[3:]]
        old = subprocess.Popen(old_command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            lifecycle._startup_line(old, time.monotonic() + 5)
            yield old
        finally:
            if old.poll() is None:
                old.terminate()
            old.communicate(timeout=5)

    def test_old_service_survives_open_then_its_orphaned_record_is_recovered(self):
        directory = self.data / "console"
        target = directory / "connection.json"
        with self.older_service() as old:
            prior = read_connection(directory)
            prior_bytes = target.read_bytes()
            self.assertEqual(prior["service_version"], "0.0.0")
            blocked = subprocess.run(self.command("open", "--no-browser"), capture_output=True, timeout=5)
            self.assertEqual(blocked.returncode, 1)
            receipt = json.loads(blocked.stdout)
            self.assertEqual((receipt["code"], receipt["service"]["state"]), ("incompatible_service", "incompatible_service"))
            self.assertNotIn(prior["token"].encode(), blocked.stdout + blocked.stderr)
            self.assertIsNone(old.poll())
            self.assertEqual(lifecycle._health(prior, 1)["instance_id"], prior["instance_id"])
            self.assertEqual(target.read_bytes(), prior_bytes)

            # 模拟异常退出，服务锁随旧进程释放，连接记录仍在。
            old.kill()
            self.assertEqual(old.wait(timeout=5), -signal.SIGKILL)
            for action in ("status", "doctor"):
                diagnostic = subprocess.run(self.command(action), capture_output=True, timeout=5)
                self.assertEqual(diagnostic.returncode, 1)
                self.assertEqual(json.loads(diagnostic.stdout)["code"], "incompatible_service")
                self.assertNotIn(prior["token"].encode(), diagnostic.stdout + diagnostic.stderr)
                self.assertEqual(target.read_bytes(), prior_bytes)

            recovered = subprocess.run(self.command("open", "--no-browser"), capture_output=True, timeout=12)
            current = read_connection(directory)
            if current is not None and current["instance_id"] != prior["instance_id"]:
                self.pid = current["pid"]
            self.assertEqual(recovered.returncode, 0)
            result = json.loads(recovered.stdout)
            self.assertEqual(result["code"], "ready")
            self.assertFalse(result["service"]["reused"])
            self.assertNotEqual(current["instance_id"], prior["instance_id"])
            self.assertEqual(current["service_version"], service_version())
            self.assertEqual(lifecycle._health(current, 1)["instance_id"], current["instance_id"])
            for token in (prior["token"], current["token"]):
                self.assertNotIn(token.encode(), recovered.stdout + recovered.stderr)

    def test_active_old_instance_survives_replacement_of_its_named_service_lock(self):
        directory = self.data / "console"
        target = directory / "connection.json"
        named_lock = directory / "service.lock"
        original_lock = directory / "service-original.lock"
        with self.older_service() as old:
            prior = read_connection(directory)
            original_record = target.read_bytes()
            original_identity = named_lock.stat().st_ino
            named_lock.replace(original_lock)
            named_lock.touch(mode=0o600)
            self.assertNotEqual(named_lock.stat().st_ino, original_identity)
            self.assertEqual(original_lock.stat().st_ino, original_identity)
            with self.assertRaises(ConsoleLifecycleError) as held:
                with process_lock(original_lock, blocking=False):
                    self.fail("旧服务仍应持有原 inode 的独占锁")
            self.assertEqual(held.exception.code, "service_busy")
            self.assertEqual(lifecycle._health(prior, 1)["instance_id"], prior["instance_id"])

            blocked = subprocess.run(self.command("open", "--no-browser"), capture_output=True, timeout=12)
            current = read_connection(directory)
            if current is not None and current["instance_id"] != prior["instance_id"]:
                self.pid = current["pid"]  # 即使回归失败，也清理这个临时目录中新建的测试服务。
            self.assertNotIn(prior["token"].encode(), blocked.stdout + blocked.stderr)
            self.assertEqual(blocked.returncode, 1, "替换同名锁不能授权启动第二个服务")
            self.assertEqual(json.loads(blocked.stdout)["code"], "incompatible_service")
            self.assertEqual(target.read_bytes(), original_record)
            self.assertIsNone(old.poll())
            self.assertEqual(lifecycle._health(prior, 1)["instance_id"], prior["instance_id"])

    def test_health_probe_cannot_be_kept_alive_by_dripped_partial_headers(self):
        from native_config.console.lifecycle import _health
        listener = socket.socket()
        try:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
        except BaseException:
            listener.close()
            raise
        stopped = threading.Event()
        def drip():
            connection, _ = listener.accept()
            try:
                connection.recv(4096)
                while not stopped.wait(0.03):
                    connection.sendall(b"H")
            except OSError:
                pass
            finally:
                connection.close()
        thread = threading.Thread(target=drip)
        thread.start()
        try:
            started = time.monotonic()
            with self.assertRaises(TimeoutError):
                _health({"port": listener.getsockname()[1], "token": "x" * 43}, 0.2)
            self.assertLess(time.monotonic() - started, 0.6)
        finally:
            stopped.set()
            listener.close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
