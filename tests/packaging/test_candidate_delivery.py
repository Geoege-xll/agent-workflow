"""候选编排合同：真实子进程复用构建器协议，不复制两个产品的载荷规则。"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]


class CandidateDeliveryTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="candidate-delivery-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.source = self.root / "source with spaces"
        for name in ("packaging", "product", "native_config", "plugins/maintenance"):
            (self.source / name).mkdir(parents=True)
        shutil.copyfile(ROOT / "packaging/build_candidates.py", self.source / "packaging/build_candidates.py")
        for name in ("__init__.py", "command_identity.py", "command_identity.json", "release_channels.py"):
            shutil.copyfile(ROOT / "product" / name, self.source / "product" / name)
        (self.source / "product/PLUGIN_VERSION").write_text("3.0.0-alpha.2\n", encoding="ascii")
        (self.source / "plugins/maintenance/component.json").write_text(json.dumps({
            "schema_version": 1, "product": "native-agent-config", "version": "3.0.0-alpha.2",
            "channel": "alpha", "cli_protocol": 1, "service_protocol": 2,
            "release_status": "unpublished", "artifact": {
                "name": "native-agent-config-3.0.0-alpha.2.zip", "sha256": "", "url": ""}}), encoding="utf-8")
        self.calls = self.root / "builder-calls.jsonl"
        self.environment = {**os.environ, "AWF_TEST_CALLS": str(self.calls)}
        # 夹具只实现既有 CLI/归档元数据协议。真实产品白名单、离线加载和可复现
        # 由各自的 delivery/packaging 测试负责，此处检查顺序、同源和失败传播。
        common = '''import argparse, hashlib, io, json, os, sys, zipfile
from pathlib import Path
parser = argparse.ArgumentParser()
parser.add_argument("--source", type=Path, required=True)
parser.add_argument("--output-dir", type=Path, required=True)
parser.add_argument("--host")
parser.add_argument("--local-source", action="store_true")
args = parser.parse_args()
args.output_dir.mkdir(parents=True)
with Path(os.environ["AWF_TEST_CALLS"]).open("a", encoding="utf-8") as stream:
    stream.write(json.dumps({"builder": Path(__file__).name, "source": str(args.source),
                             "host": args.host, "local_source": args.local_source,
                             "python": sys.executable, "no_bytecode": sys.dont_write_bytecode}) + "\\n")
def archive_bytes(files):
    # 候选编排器检查两产品身份同源；伪构建器也遵守真实JSON载荷协议。
    files = {"product/PLUGIN_VERSION": (args.source / "product/PLUGIN_VERSION").read_bytes(),
             **files, "product/command_identity.json": (args.source / "product/command_identity.json").read_bytes()}
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as package:
        for path, body in files.items():
            package.writestr(zipfile.ZipInfo(path, (1980, 1, 1, 0, 0, 0)), body)
    return buffer.getvalue()
def archive(name, files):
    (args.output_dir / name).write_bytes(archive_bytes(files))
'''
        plugin = '''version = (args.source / "product/PLUGIN_VERSION").read_text().strip()
mode = os.environ.get("AWF_CASE")
component = json.loads((args.source / "plugins/maintenance/component.json").read_text())
if mode == "wrong-component-version":
    component["version"] = "0.1.0-alpha.999"
if mode == "component-hash":
    component["artifact"]["sha256"] = "a" * 64
if mode == "frozen-sha":
    component["artifact"]["sha256"] = hashlib.sha256(archive_bytes({
        "BUILD.json": json.dumps({"version": version})})).hexdigest()
for host in ("codex", "claude", "antigravity"):
    record = json.dumps({"plugin_version": version, "host": host})
    stem = "xy-workflow-" + host + "-" + version
    descriptor = json.dumps(component)
    if mode == "component-host-mismatch" and host == "claude":
        descriptor = json.dumps({**component, "version": "0.1.0-alpha.999"})
    archive(stem + ".zip", {"sources.json": record, "plugins/maintenance/component.json": descriptor})
    local = "{}" if os.environ.get("AWF_CASE") == "local-mismatch" else record
    local_component = "{}" if mode == "component-local-mismatch" else descriptor
    prefix = "xy-workflow/" if host == "antigravity" else "plugins/xy-workflow/"
    archive(stem + "-local-source.zip", {prefix + "sources.json": local,
        prefix + "product/PLUGIN_VERSION": (args.source / "product/PLUGIN_VERSION").read_bytes(),
        prefix + "plugins/maintenance/component.json": local_component})
'''
        native = '''version = (args.source / "product/PLUGIN_VERSION").read_text().strip()
mode = os.environ.get("AWF_CASE")
if mode == "fail":
    print("构建器真实拒绝", file=sys.stderr)
    raise SystemExit(7)
if mode == "drift":
    (args.source / "product/PLUGIN_VERSION").write_text(version + "\\n\\n")
record_version = "0.1.0-alpha.999" if mode == "wrong-version" else version
native_files = {"BUILD.json": json.dumps({"version": record_version})}
if mode == "wrong-version-source":
    native_files["product/PLUGIN_VERSION"] = b"1.2.3"
archive("native-agent-config-" + version + ".zip", native_files)
if mode == "extra":
    archive("unexpected.zip", {"extra": "unexpected"})
'''
        (self.source / "packaging/build_plugin.py").write_text(common + plugin, encoding="utf-8")
        (self.source / "packaging/build_agent_config.py").write_text(common + native, encoding="utf-8")
        self.git("init", "--quiet")
        self.git("add", ".")
        self.git("-c", "user.name=候选测试", "-c", "user.email=candidate@example.invalid",
                 "commit", "--quiet", "-m", "fixture")

    def git(self, *arguments):
        return subprocess.check_output(["git", "-C", str(self.source), *arguments], stderr=subprocess.PIPE).decode().strip()

    def invoke(self, output, *, mode=None):
        environment = dict(self.environment)
        if mode:
            environment["AWF_CASE"] = mode
        return subprocess.run([sys.executable, "-B", str(self.source / "packaging/build_candidates.py"),
                               "--source", str(self.source), "--output-dir", str(output)],
                              cwd=self.root, env=environment, capture_output=True, text=True, timeout=15)

    def test_seven_independent_candidates_bind_source_versions_and_exact_checksums(self):
        for dirty in (False, True):
            with self.subTest(dirty=dirty):
                if dirty:
                    (self.source / "uncommitted.txt").write_text("未提交的真实源码字节\n", encoding="utf-8")
                self.calls.unlink(missing_ok=True)
                output = self.root / ("dirty-candidate" if dirty else "clean-candidate")
                result = self.invoke(output)
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)
                manifest = json.loads((output / "candidate-manifest.json").read_text())
                self.assertEqual(manifest, json.loads(result.stdout))
                self.assertEqual(self.git("rev-parse", "HEAD"), manifest["source"]["revision"])
                self.assertEqual(dirty, manifest["source"]["dirty"])
                self.assertRegex(manifest["source"]["tree_sha256"], r"^[a-f0-9]{64}$")
                self.assertEqual({"workflow": "3.0.0-alpha.2", "native-config": "3.0.0-alpha.2"}, manifest["versions"])
                self.assertEqual("alpha", manifest["channel"])
                self.assertEqual("BUILD_VERIFIED", manifest["status"])
                self.assertFalse(manifest["runtime_verified"])
                self.assertEqual({"products_are_independent": True, "mcp_required": False}, manifest["installation"])
                self.assertEqual("unpublished", manifest["maintenance_component"]["release_status"])
                self.assertEqual("3.0.0-alpha.2", manifest["maintenance_component"]["version"])
                self.assertFalse(manifest["maintenance_component"]["artifact_matches_candidate"])
                self.assertEqual(7, len(manifest["artifacts"]))
                self.assertEqual(6, sum(row["product"] == "workflow" for row in manifest["artifacts"]))
                for row in manifest["artifacts"]:
                    path = output / row["path"]
                    self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), row["sha256"])
                    self.assertEqual(row["sha256"] + "  " + path.name + "\n", path.with_suffix(".zip.sha256").read_text())
                self.assertEqual(7, len((output / "SHA256SUMS").read_text().splitlines()))
                summary = (output / "CANDIDATE.md").read_text()
                self.assertIn("runtime_verified=false", summary)
                self.assertIn("3.0.0-alpha.2", summary)
                self.assertEqual({"workflow": "product/PLUGIN_VERSION", "native-config": "product/PLUGIN_VERSION"},
                                 manifest["version_sources"])
                calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
                self.assertEqual(["build_plugin.py", "build_agent_config.py"], [row["builder"] for row in calls])
                self.assertEqual(["all", None], [row["host"] for row in calls])
                self.assertEqual([True, False], [row["local_source"] for row in calls])
                self.assertTrue(all(row["source"] == str(self.source) and row["python"] == sys.executable
                                    and row["no_bytecode"] for row in calls))
                self.assertEqual([], list(self.source.rglob("*.pyc")))

    def test_formal_versions_produce_stable_candidate_and_reject_mixed_descriptor_channel(self):
        # 同一编排协议同时验证正式版本，不删去上方历史 alpha 来源覆盖。
        (self.source / "product/PLUGIN_VERSION").write_text("3.0.1\n", encoding="ascii")
        path = self.source / "plugins/maintenance/component.json"
        descriptor = json.loads(path.read_text())
        descriptor.update(version="3.0.1", channel="stable")
        descriptor["artifact"]["name"] = "native-agent-config-3.0.1.zip"
        path.write_text(json.dumps(descriptor))
        result = self.invoke(self.root / "formal-candidate")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        manifest = json.loads(result.stdout)
        self.assertEqual("stable", manifest["channel"])
        self.assertEqual({"workflow": "3.0.1", "native-config": "3.0.1"}, manifest["versions"])
        self.assertIn("正式候选", (self.root / "formal-candidate/CANDIDATE.md").read_text())
        descriptor["channel"] = "alpha"
        path.write_text(json.dumps(descriptor))
        rejected = self.invoke(self.root / "mixed-descriptor")
        self.assertEqual(1, rejected.returncode, rejected.stdout + rejected.stderr)
        self.assertFalse((self.root / "mixed-descriptor/candidate-manifest.json").exists())

    def test_invalid_or_missing_shared_version_fails_before_building(self):
        path = self.source / "product/PLUGIN_VERSION"
        for version in ("03.0.0\n", "0.04.1\n", "0.4.01\n", "0.4.1-alpha.01\n",
                        "0.1.0-beta.1\n", "0.3.18", "0.3.18\n\n", None):
            with self.subTest(version=version):
                saved = path.read_bytes()
                if version is None:
                    path.unlink()
                else:
                    path.write_text(version, encoding="ascii")
                output = self.root / "rejected-version"
                result = self.invoke(output)
                self.assertEqual(1, result.returncode, result.stdout + result.stderr)
                self.assertFalse(output.exists())
                self.assertFalse(self.calls.exists())
                path.write_bytes(saved)
        outside = path.rename(self.root / "version")
        path.symlink_to(outside)
        result = self.invoke(self.root / "linked-version")
        self.assertEqual(1, result.returncode, result.stderr)
        self.assertIn("物理普通文件", result.stderr)
        self.assertFalse(self.calls.exists())

    def test_existing_or_in_source_output_is_never_overwritten(self):
        existing = self.root / "existing"
        existing.mkdir()
        sentinel = existing / "checked.zip"
        sentinel.write_bytes(b"preserve reviewed candidate")
        for output in (existing, self.source / "new-output"):
            with self.subTest(output=output):
                result = self.invoke(output)
                self.assertEqual(1, result.returncode, result.stdout + result.stderr)
                self.assertFalse(self.calls.exists())
                self.assertEqual(b"preserve reviewed candidate", sentinel.read_bytes())
        self.assertFalse((self.source / "new-output").exists())

    def test_builder_failures_source_drift_and_mixed_artifacts_do_not_emit_manifest(self):
        for mode in ("fail", "drift", "wrong-version", "wrong-version-source", "local-mismatch", "extra", "wrong-component-version",
                     "component-host-mismatch", "component-local-mismatch", "component-hash"):
            with self.subTest(mode=mode):
                output = self.root / mode
                result = self.invoke(output, mode=mode)
                self.assertEqual(1, result.returncode, result.stdout + result.stderr)
                self.assertFalse((output / "candidate-manifest.json").exists())
                self.assertFalse((output / "CANDIDATE.md").exists())
                if mode == "fail":
                    self.assertIn("构建器真实拒绝", result.stderr)
                # 恢复的是本例自己的临时夹具；不接触共享工作树或其他作者的源码。
                (self.source / "product/PLUGIN_VERSION").write_text("3.0.0-alpha.2\n", encoding="ascii")

    def test_frozen_offline_component_hash_matches_the_actual_standalone_zip(self):
        output = self.root / "frozen-offline"
        result = self.invoke(output, mode="frozen-sha")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        manifest = json.loads(result.stdout)
        native = next(row for row in manifest["artifacts"] if row["product"] == "native-config")
        self.assertTrue(manifest["maintenance_component"]["artifact_matches_candidate"])
        self.assertEqual(native["sha256"], manifest["maintenance_component"]["artifact_sha256"])



class CandidateRegistrationTest(unittest.TestCase):
    """通过真实 CLI 读取两层 ZIP、目录和宿主清单。所有状态均限于本例临时目录。"""

    def setUp(self):
        from unittest.mock import patch

        self.temporary = tempfile.TemporaryDirectory(prefix="candidate-registration-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.candidate = self.root / "frozen candidate"
        self.projects = {host: self.root / host for host in ("codex", "claude", "antigravity")}
        for directory in self.projects.values():
            directory.mkdir()
            (directory / "old-evidence").write_bytes(b"preserve")
        with patch.object(sys, "path", [str(ROOT / "packaging"), *sys.path]):
            import build_plugin
            from build_candidates import validate_component_binding
            from publish_plugin_sources import MANIFEST
        self.builder = build_plugin
        self.bind = validate_component_binding
        self.manifests = MANIFEST

    def freeze(self, *, missing_resource=None, extra_hook=None, version="0.3.18",
               include_antigravity_hooks=True, antigravity_matcher=None, antigravity_progress_events=None):
        from product.command_identity import load_identity

        builder = self.builder
        workflow_version = native_version = version
        identity = load_identity(ROOT)
        rows = []
        native = self.candidate / "native" / ("native-agent-config-" + native_version + ".zip")
        native.parent.mkdir(parents=True)
        native_files = {"product/PLUGIN_VERSION": (native_version + "\n").encode(),
                        "product/command_identity.json": (ROOT / "product/command_identity.json").read_bytes()}
        native_files["BUILD.json"] = builder.json_bytes({"name": "native-agent-config", "version": native_version,
            "files": {p: builder.digest(v) for p, v in native_files.items()}})
        builder.write_archive(native_files, native)
        rows.append({"path": native.relative_to(self.candidate).as_posix(), "kind": "standalone",
                     "product": "native-config", "version": native_version, "sha256": builder.digest(native.read_bytes())})
        descriptor = builder.json_bytes({"schema_version": 1, "product": "native-agent-config", "version": native_version,
            "channel": "stable", "cli_protocol": 1, "service_protocol": 2, "release_status": "unpublished",
            "artifact": {"name": native.name, "sha256": rows[0]["sha256"], "url": ""}})
        workflow = self.candidate / "workflow"
        workflow.mkdir()
        for host in self.projects:
            template = (ROOT / "platforms" / host / "plugin.json.in").read_text()
            native_manifest = template.replace("@PLUGIN_VERSION@", workflow_version).replace("@PLUGIN_NAME@", identity["plugin_name"])
            files = {p: (host + " fixture").encode() for p in builder.HOST_RESOURCE_TARGETS[host]}
            files.update({self.manifests[host]: native_manifest.encode(), "lib/python_runtime.sh": b"fixture\n",
                          "product/PLUGIN_VERSION": native_files["product/PLUGIN_VERSION"],
                          "product/command_identity.json": native_files["product/command_identity.json"],
                          "plugins/maintenance/component.json": descriptor})
            if host in ("codex", "claude"):
                hook_path = ROOT / ("platforms/codex/hooks/hooks.json" if host == "codex" else "platforms/claude/hooks.json")
                hooks = json.loads(hook_path.read_bytes())
                if host == "claude":
                    entry = "hooks/session_start.py"
                    files[entry] = (ROOT / "platforms/claude" / entry).read_bytes()
                    if extra_hook == "claude-entry-bytes":
                        files[entry] += b"\n# substituted entry\n"
                    if extra_hook == "claude-observer-command":
                        hooks["hooks"]["Stop"][0]["hooks"][0]["command"] = "other-handler"
                    if extra_hook == "claude-duplicate-group":
                        groups = hooks["hooks"]["PostToolUse"]
                        groups.append(groups[-1])
                    if extra_hook == "claude-pre-tool":
                        hooks["hooks"]["PreToolUse"] = [{
                            "matcher": "^(Agent|Bash|Write|Edit|MultiEdit|NotebookEdit|mcp__.*)$",
                            "hooks": hooks["hooks"]["UserPromptSubmit"][0]["hooks"],
                        }]
                    if extra_hook == "claude-prior-stop":
                        hooks["hooks"]["PreToolUse"] = hooks["hooks"].pop("UserPromptSubmit")
                        observer = {"type": "command", "command": hooks["hooks"]["PreToolUse"][0]["hooks"][0]["command"] + " observe-claude"}
                        hooks["hooks"]["PostToolUse"].append({"matcher": "^(Agent|Task)$", "hooks": [observer]})
                        hooks["hooks"]["SubagentStop"] = hooks["hooks"]["Stop"] = [{"hooks": [observer]}]
                if extra_hook == host + "-float-timeout":
                    hooks["hooks"]["Stop"][0]["hooks"][0]["timeout"] = 2.0
                if extra_hook == host:
                    hooks["hooks"]["Stop"][0]["hooks"].append({"type": "command", "command": "other-handler"})
                files["hooks/hooks.json"] = builder.json_bytes(hooks)
            elif include_antigravity_hooks:
                hooks = json.loads((ROOT / "platforms/antigravity/hooks.json").read_bytes())
                handoff, = hooks["xy-workflow-native-handoff"]["PreToolUse"]
                if antigravity_matcher is not None:
                    handoff["matcher"] = antigravity_matcher
                progress_key = "xy-workflow-native-progress"
                progress = hooks[progress_key]
                if antigravity_progress_events is not None:
                    observer, = progress["PreInvocation"]
                    progress = hooks[progress_key] = {event: [dict(observer)] for event in antigravity_progress_events}
                if extra_hook == host:
                    handoff["hooks"].append({"type": "command", "command": "other-handler"})
                if extra_hook == "antigravity-stop":
                    progress["Stop"].append({"type": "command", "command": "other-handler"})
                if extra_hook == "antigravity-stop-float-timeout":
                    progress["Stop"][0]["timeout"] = 10.0
                if extra_hook == "antigravity-undeclared-file":
                    files["hooks/undeclared.py"] = b"fixture\n"
                files["hooks.json"] = builder.json_bytes(hooks)
            else:
                for relative in ("hooks.json", "hooks/native_dispatch.py", "hooks/native_progress.py",
                                 "lib/hosts/antigravity_native_hook.py", "lib/hosts/antigravity_progress.py"):
                    files.pop(relative, None)
            if missing_resource and missing_resource[0] == host:
                del files[missing_resource[1]]
            files["sources.json"] = builder.json_bytes({"schema_version": 1, "host": host, "product": "workflow-core",
                "plugin_name": identity["plugin_name"], "plugin_version": workflow_version, "source_files": {},
                "payload_sha256": {p: builder.digest(v) for p, v in files.items()}})
            archive = workflow / f"xy-workflow-{host}-{workflow_version}.zip"
            builder.write_archive(files, archive)
            builder.local_source(archive, workflow, host)
            for kind, path in (("plugin", archive), ("local-source", archive.with_name(archive.stem + "-local-source.zip"))):
                rows.append({"path": path.relative_to(self.candidate).as_posix(), "kind": kind, "host": host,
                             "product": "workflow", "version": workflow_version, "sha256": builder.digest(path.read_bytes())})
        self.record = {"schema_version": 1, "status": "BUILD_VERIFIED", "runtime_verified": False, "channel": "stable",
            "versions": {"workflow": workflow_version, "native-config": native_version},
            "version_sources": {"workflow": "product/PLUGIN_VERSION", "native-config": "product/PLUGIN_VERSION"},
            "source": {"dirty": True, "revision": "a" * 40, "tree_sha256": "b" * 64}, "artifacts": rows,
            "maintenance_component": self.bind(descriptor, native, native_version)}
        self.pin = self.save_manifest()

    def save_manifest(self):
        body = self.builder.json_bytes(self.record)
        (self.candidate / "candidate-manifest.json").write_bytes(body)
        return hashlib.sha256(body).hexdigest()

    def invoke(self, *, pin=None, installed=None):
        args = [sys.executable, "-B", str(ROOT / "packaging/candidate_registration.py"),
                "--candidate-dir", str(self.candidate), "--manifest-sha256", pin or self.pin]
        for host, directory in self.projects.items():
            args.extend(["--" + host + "-project", str(directory)])
        if installed:
            args.extend(["--codex-installed-root", str(installed)])
        return subprocess.run(args, cwd=self.root, capture_output=True, text=True, timeout=20)

    def rejected(self, message, **kwargs):
        result = self.invoke(**kwargs)
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertEqual("", result.stdout)
        rejection = json.loads(result.stderr)
        self.assertEqual("rejected", rejection["status"])
        self.assertIn(message, rejection["error"])

    def test_verified_sources_supply_native_inputs_and_keep_maintenance_pending(self):
        from scripts.verify_claude_candidate import read_pin

        self.freeze()
        result = self.invoke()
        self.assertEqual(0, result.returncode, result.stderr)
        pending = json.loads(result.stdout)
        self.assertEqual("pending_independent_maintenance", pending["status"])
        self.assertEqual(self.pin, pending["manifest_sha256"])
        self.assertTrue(pending["source"]["dirty"])
        for key in ("installation_verified", "native_trust_verified", "runtime_verified"):
            self.assertIs(False, pending[key])
        requests = {request["host"]: request for request in pending["requests"]}
        self.assertEqual(set(self.projects), set(requests))
        for host, request in requests.items():
            self.assertEqual(str(self.projects[host]), request["test_project"])
            self.assertEqual(hashlib.sha256(Path(request["plugin_archive"]).read_bytes()).hexdigest(), request["plugin_sha256"])
            self.assertEqual(self.candidate / "workflow" / "local" / host,
                             Path(request["plugin_root"]).parents[1] if host != "antigravity" else Path(request["install_folder"]).parent)
            self.assertEqual([self.projects[host] / "old-evidence"], list(self.projects[host].iterdir()))
            if host in ("codex", "claude"):
                self.assertEqual("xy-workflow@xy-workflow-local", request["plugin_id"])
                self.assertEqual("xy-workflow-local", json.loads(Path(request["marketplace_manifest"]).read_bytes())["name"])
        # 真正的独立 Claude 核验器可读取这些字段。只将普通 pin 数据交给解析函数。
        codex = requests["codex"]
        codex_target = codex["registration_target"]
        self.assertEqual(str(self.projects["codex"] / ".codex/config.toml"), codex_target["config"])
        self.assertEqual({"xy-workflow@xy-workflow": {"enabled": False}, "xy-workflow@xy-workflow-local": {"enabled": True}},
                         codex_target["plugins"])
        self.assertEqual(["SessionStart", "Stop"], codex["native_review"]["events"])
        self.assertEqual(str(self.projects["antigravity"] / ".agents/plugins/xy-workflow"),
                         requests["antigravity"]["registration_target"]["plugin_directory"])
        agy = requests["antigravity"]
        self.assertEqual(["PreToolUse", "PreInvocation", "Stop"], agy["native_review"]["events"])
        declaration = Path(agy["plugin_root"]) / "hooks.json"
        self.assertEqual(hashlib.sha256(declaration.read_bytes()).hexdigest(), agy["native_review"]["declaration_sha256"])
        claude = requests["claude"]
        declaration = Path(claude["plugin_root"]) / "hooks/hooks.json"
        self.assertEqual({"SessionStart", "UserPromptSubmit", "PostToolUse", "Stop"},
                         set(json.loads(declaration.read_bytes())["hooks"]))
        self.assertEqual("user", claude["registration_target"]["scope"])
        self.assertEqual({"purpose": "optional_maintenance_evidence", "required_for_runtime": False},
                         claude["native_review"]["candidate_receipt"])
        (self.root / "pin.json").write_text(json.dumps(claude["candidate_pin"]))
        self.assertEqual(claude["plugin_sha256"], read_pin(self.root)["sha256"])
        self.assertEqual(claude["marketplace_path"], read_pin(self.root)["marketplace_path"])

    def test_stale_pin_changed_archive_or_unmatched_local_source_is_rejected(self):
        self.freeze()
        self.rejected("SHA-256", pin="0" * 64)
        self.record["versions"]["native-config"] = "0.3.17"
        self.rejected("同一版本", pin=self.save_manifest())
        self.record["versions"]["native-config"] = self.record["versions"]["workflow"]
        self.save_manifest()
        row = next(r for r in self.record["artifacts"] if r.get("host") == "codex" and r["kind"] == "local-source")
        path = self.candidate / row["path"]
        self.builder.write_archive({"wrong-market": b"old plugin"}, path)
        self.rejected("归档与冻结清单摘要不符")
        row["sha256"] = self.builder.digest(path.read_bytes())
        self.rejected("本地源与精确插件包不一致", pin=self.save_manifest())

    def test_directory_drift_and_ambiguous_target_are_rejected(self):
        self.freeze()
        project = self.projects["codex"]
        self.projects["codex"] = self.candidate / "workflow"
        self.rejected("重叠")
        self.projects["codex"] = project
        (project / ".codex").symlink_to(self.root, target_is_directory=True)
        self.rejected("登记目标路径含链接")
        (project / ".codex").unlink()
        plugin = self.candidate / "workflow/local/claude/plugins/xy-workflow"
        (plugin / "lib/python_runtime.sh").chmod(0o644)
        self.rejected("执行位或内容不符")

    def test_codex_existing_version_requires_identical_tree_or_explicit_upgrade(self):
        self.freeze()
        original = self.candidate / "workflow/local/codex/plugins/xy-workflow"
        installed = self.root / "installed"
        shutil.copytree(original, installed)

        def action():
            result = self.invoke(installed=installed)
            self.assertEqual(result.returncode, 0, result.stderr)
            request = next(r for r in json.loads(result.stdout)["requests"] if r["host"] == "codex")
            return request["installed_action"]

        self.assertEqual(action(), "reuse")
        entry = installed / "hooks/session_start.py"
        entry.write_bytes(b"changed")
        self.rejected("同版本载荷不同", installed=installed)
        self.assertEqual(entry.read_bytes(), b"changed")
        manifest = installed / self.manifests["codex"]
        saved = manifest.read_bytes()
        manifest.write_text("[]")
        self.rejected("来源或版本不一致", installed=installed)
        manifest.write_bytes(saved)
        for version in ("0.3.17", "0.3.19"):
            manifest.write_text(json.dumps(dict(json.loads(manifest.read_text()), version=version)))
            (installed / "product/PLUGIN_VERSION").write_text(version + "\n")
            if version == "0.3.17":
                self.assertEqual(action(), "upgrade")
            else:
                self.rejected("已安装版本较新", installed=installed)
        target = self.projects["codex"] / "plugins/xy-workflow"
        target.mkdir(parents=True)
        self.assertEqual(self.invoke().returncode, 0)
        shutil.copytree(original, target, dirs_exist_ok=True)
        (target / "extra").touch()
        self.rejected("同版本载荷不同")

    def test_codex_hook_discovery_is_not_runtime_evidence(self):
        from unittest.mock import patch
        with patch.object(sys, "path", [str(ROOT / "packaging"), *sys.path]):
            from candidate_registration import check_codex_hooks

        source = str(self.root / "hooks/hooks.json")
        plugin = "xy-workflow@sample"
        events = ["sessionStart", "stop"]
        hooks = [dict(pluginId=plugin, eventName=name, sourcePath=source, source="plugin",
                      handlerType="command", enabled=True, trustStatus="trusted", **{"async": False})
                 for name in events]
        def event(name, thread="pm", turn="t", **changes):
            run = dict(eventName=name, sourcePath=source, source="plugin", executionMode="sync",
                       handlerType="command", status="completed")
            return dict(method="hook/completed", params=dict(threadId=thread, turnId=turn, run={**run, **changes}))

        def check(rows, discovered=hooks):
            return check_codex_hooks(self.root, plugin, discovered, rows, thread_id="pm", turn_id="t")

        start, stop = map(event, events)
        self.assertEqual(check([start, event("stop", thread="child"), stop]), events)
        for rows in ([], [start], [stop, start], [start, start, stop], [start, event("stop", turn="old")],
                     [event("sessionStart", sourcePath="/other"), stop], [start, event("stop", status="failed")],
                     [start, event("stop", executionMode="async")], [start, event("stop", status="blocked"), stop]):
            with self.assertRaises(ValueError):
                check(rows)
        for changes in (dict(enabled=False), dict(pluginId="other"), dict(trustStatus="modified")):
            with self.assertRaises(ValueError):
                check([start, stop], [hooks[0], dict(hooks[1], **changes)])

    def test_extra_action_in_a_reviewed_hook_event_is_rejected(self):
        self.freeze(extra_hook="codex")
        self.rejected("Hook 声明不匹配")

    def test_registration_requires_integer_stop_timeout(self):
        for host in ("codex", "claude"):
            with self.subTest(host=host):
                self.candidate = self.root / ("float-timeout-" + host)
                self.freeze(extra_hook=host + "-float-timeout", version="0.4.1")
                self.rejected("Hook 声明不匹配")

    def test_previous_claude_stop_is_preview_only_for_previous_versions(self):
        from native_config.candidates.sources import load
        from native_config.contracts import ConfigError

        self.freeze(extra_hook="claude-prior-stop", version="0.4.0")
        load(self.candidate, self.pin)
        self.rejected("Hook 声明不匹配")
        self.candidate = self.root / "current-with-previous-stop"
        self.freeze(extra_hook="claude-prior-stop", version="0.4.1")
        with self.assertRaisesRegex(ConfigError, "Hook 事件或动作不匹配"):
            load(self.candidate, self.pin)

    def test_extra_action_in_claude_observer_is_rejected(self):
        self.freeze(extra_hook="claude")
        self.rejected("Hook 声明不匹配")

    def test_claude_pre_tool_is_preview_only_for_frozen_previous_version(self):
        from native_config.candidates.sources import load

        self.freeze(extra_hook="claude-pre-tool", version="0.4.51")
        hosts, _ = load(self.candidate, self.pin)
        self.assertIn("PreToolUse", json.loads(hosts["claude"]["hooks/hooks.json"][0])["hooks"])
        self.rejected("Hook 声明不匹配")

    def test_claude_preview_accepts_current_hooks(self):
        from native_config.candidates.sources import load
        self.freeze(version="0.4.52")
        hosts, _ = load(self.candidate, self.pin)
        declaration = json.loads(hosts["claude"]["hooks/hooks.json"][0])
        self.assertEqual({"SessionStart", "UserPromptSubmit", "PostToolUse", "Stop"}, set(declaration["hooks"]))
        result = self.invoke()
        self.assertEqual(0, result.returncode, result.stderr)

    def test_claude_preview_and_registration_reject_unreviewed_hook_declarations(self):
        from native_config.candidates.sources import load
        from native_config.contracts import ConfigError

        for change in ("claude", "claude-observer-command", "claude-duplicate-group", "claude-pre-tool",
                       "claude-float-timeout"):
            with self.subTest(change=change):
                self.candidate = self.root / ("invalid-" + change)
                self.freeze(extra_hook=change, version="0.4.52")
                self.rejected("Hook 声明不匹配")
                with self.assertRaisesRegex(ConfigError, "Hook 事件或动作不匹配"):
                    load(self.candidate, self.pin)

    def test_claude_current_entry_requires_the_packaged_source(self):
        from native_config.candidates.sources import load
        from native_config.contracts import ConfigError

        self.freeze(missing_resource=("claude", "hooks/session_start.py"))
        self.rejected("缺少宿主发现资源：hooks/session_start.py")
        with self.assertRaisesRegex(ConfigError, "缺少冻结的宿主 Hook 文件"):
            load(self.candidate, self.pin)

        self.candidate = self.root / "substituted-entry"
        self.freeze(extra_hook="claude-entry-bytes")
        self.rejected("Hook 入口与审阅源码字节不符")

    def test_extra_action_in_antigravity_native_handoff_is_rejected(self):
        self.freeze(extra_hook="antigravity")
        self.rejected("Hook 声明不匹配")

    def test_antigravity_preview_accepts_current_and_prior_frozen_declarations(self):
        from native_config.candidates.sources import load

        prior = {"antigravity_matcher": "^invoke_subagent$"}
        for name, options, events in (
            ("current", {}, {"PreToolUse", "PreInvocation", "Stop"}),
            ("prior-with-current-progress", prior, {"PreToolUse", "PreInvocation", "Stop"}),
            ("prior-without-stop", {**prior, "antigravity_progress_events": ("PreInvocation", "PostInvocation")},
             {"PreToolUse", "PreInvocation", "PostInvocation"}),
            ("prior-with-stop", {**prior, "antigravity_progress_events": ("PreInvocation", "PostInvocation", "Stop")},
             {"PreToolUse", "PreInvocation", "PostInvocation", "Stop"}),
            ("without-hooks", {"include_antigravity_hooks": False}, set()),
        ):
            with self.subTest(name=name):
                self.candidate = self.root / name
                self.freeze(**options)
                hosts, _ = load(self.candidate, self.pin)
                declaration = json.loads(hosts["antigravity"].get("hooks.json", (b"{}",))[0])
                self.assertEqual(events, {event for group in declaration.values() for event in group})
                if name.startswith("prior-"):
                    self.rejected("Hook 声明不匹配")

    def test_antigravity_preview_and_registration_reject_unreviewed_progress_declarations(self):
        from native_config.candidates.sources import load
        from native_config.contracts import ConfigError

        for change, options in (
            ("extra-stop-action", {"extra_hook": "antigravity-stop"}),
            ("float-stop-timeout", {"extra_hook": "antigravity-stop-float-timeout"}),
            ("missing-pre-invocation", {"antigravity_progress_events": ("PostInvocation", "Stop")}),
            ("wildcard-with-prior-progress", {"antigravity_progress_events": ("PreInvocation", "PostInvocation", "Stop")}),
        ):
            with self.subTest(change=change):
                self.candidate = self.root / change
                self.freeze(**options)
                self.rejected("Hook 声明不匹配")
                with self.assertRaisesRegex(ConfigError, "Hook 事件或动作不匹配"):
                    load(self.candidate, self.pin)

    def test_antigravity_candidate_with_an_undeclared_hook_file_is_rejected(self):
        self.freeze(extra_hook="antigravity-undeclared-file")
        self.rejected("未声明的 Hook 资源")

    def test_missing_native_resource_fails_even_when_archives_and_directories_match(self):
        self.freeze(missing_resource=("antigravity", "rules/AGENTS.md"))
        self.rejected("缺少宿主发现资源")


if __name__ == "__main__":
    unittest.main()
