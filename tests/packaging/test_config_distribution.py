"""真实独立发行元数据：摘要从 ZIP 计算，published 必须核对下载字节。"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[2]
from product.command_identity import load_identity
from product.release_channels import compare_versions, validate_channel, version_channel, version_from_bytes


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


distribution = load("config_distribution_test", ROOT / "packaging/build_config_distribution.py")
builder = load("config_distribution_builder_test", ROOT / "packaging/build_agent_config.py")


class ConfigDistributionTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name).resolve()
        self.report = builder.build(ROOT, self.base)
        self.artifact = Path(self.report["artifact"])

    def tearDown(self):
        self.temporary.cleanup()

    def test_unpublished_uses_actual_zip_sha_and_has_no_download_url(self):
        report = distribution.assemble(self.artifact)
        self.assertEqual(report["release_status"], "unpublished")
        # 真实独立包必须跟随唯一版本源，不能让旧发行号把正确的新版本构建误判
        # 为失败；渠道仍由现有严格合同推导，不从待验证的 report 自证期望值。
        version = (ROOT / "product/PLUGIN_VERSION").read_text(encoding="ascii").strip()
        self.assertEqual((report["version"], report["channel"]), (version, version_channel(version)))
        self.assertEqual(report["artifact"]["url"], "")
        self.assertEqual(report["artifact"]["sha256"], hashlib.sha256(self.artifact.read_bytes()).hexdigest())
        self.assertEqual((report["cli_protocol"], report["service_protocol"]), (1, 2))

    def test_actual_standalone_zip(self):
        descriptor = distribution.store.descriptor(ROOT / "plugins/maintenance/component.json")
        self.assertEqual(descriptor, distribution.assemble(self.artifact))
        self.assertEqual("BUILD_VERIFIED", self.report["status"])
        self.assertEqual(descriptor["artifact"]["sha256"], self.report["sha256"])
        checkout = self.base / "unpacked"
        with zipfile.ZipFile(self.artifact) as archive:
            self.assertIsNone(archive.testzip())
            # 按消费端的独立清单核对成员，再逐项对照物理源码和包内 BUILD。
            self.assertCountEqual(distribution.store.RELEASE_PAYLOAD, archive.namelist())
            self.assertEqual(self.report["files"], len(archive.namelist()))
            digests = {}
            for entry in archive.infolist():
                name = entry.filename
                mode = 0o100755 if name in {"scripts/agent_config.sh", "scripts/python_runtime.sh"} else 0o100644
                self.assertEqual(mode, entry.external_attr >> 16, name)
                if name == "BUILD.json":
                    continue
                expected = builder.README.encode("utf-8") if name == "README.md" else (ROOT / name).read_bytes()
                self.assertEqual(expected, archive.read(entry), name)
                digests[name] = hashlib.sha256(expected).hexdigest()
            self.assertEqual({"name": "native-agent-config", "version": descriptor["version"],
                              "third_party_dependencies": [], "files": digests},
                             json.loads(archive.read("BUILD.json")))
            archive.extractall(checkout)

        home = self.base / "empty-home"
        home.mkdir()
        query = subprocess.run(
            [sys.executable, "-I", "-B", str(checkout / "native_config/preference_contract.py"),
             "--host", "codex", "--agent", "*", "--home", str(home)],
            cwd=checkout, env={"HOME": str(home)}, capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(0, query.returncode, query.stderr)
        preferences = json.loads(query.stdout)
        self.assertEqual("unconfigured", preferences["status"])
        self.assertIs(preferences["runtime_verified"], False)
        # 禁用环境导入路径和 site 包，核实实际加载文件位于刚展开的独立包。
        imported = subprocess.run(
            [sys.executable, "-E", "-S", "-B", "-c", "import native_config.preparation as p\nprint(p.__file__)"],
            cwd=checkout, env={"HOME": str(home)}, capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(0, imported.returncode, imported.stderr)
        self.assertEqual(checkout / "native_config/preparation.py", Path(imported.stdout.strip()).resolve())
        self.assertEqual([], list(home.iterdir()))

    def test_standalone_candidate_manifest_and_checksums_match_the_independent_build(self):
        # 独立构建器只生成 ZIP。通过实际候选入口核对它生成的清单和旁路摘要。
        output = self.base / "candidate"
        result = subprocess.run(
            [sys.executable, "-B", str(ROOT / "packaging/build_candidates.py"),
             "--source", str(ROOT), "--output-dir", str(output)],
            cwd=self.base, capture_output=True, text=True, timeout=300,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        manifest = json.loads((output / "candidate-manifest.json").read_bytes())
        self.assertEqual("BUILD_VERIFIED", manifest["status"])
        self.assertIs(manifest["runtime_verified"], False)
        row, = [item for item in manifest["artifacts"] if item["kind"] == "standalone"]
        digest = hashlib.sha256(self.artifact.read_bytes()).hexdigest()
        relative = "native/" + self.artifact.name
        self.assertEqual({"path": relative, "kind": "standalone", "product": "native-config",
                          "version": self.report["version"], "sha256": digest}, row)
        candidate = output / relative
        self.assertEqual(self.artifact.read_bytes(), candidate.read_bytes())
        self.assertEqual(f"{digest}  {candidate.name}\n", candidate.with_suffix(".zip.sha256").read_text())
        self.assertEqual([f"{digest}  {relative}"], [
            line for line in (output / "SHA256SUMS").read_text().splitlines() if line.endswith("  " + relative)
        ])
        binding = manifest["maintenance_component"]
        self.assertEqual("unpublished", binding["release_status"])
        self.assertIs(binding["artifact_matches_candidate"], True)
        self.assertEqual(digest, binding["artifact_sha256"])
        self.assertEqual(hashlib.sha256((ROOT / "plugins/maintenance/component.json").read_bytes()).hexdigest(),
                         binding["descriptor_sha256"])
        self.assertEqual(hashlib.sha256((ROOT / "packaging/build_agent_config.py").read_bytes()).hexdigest(),
                         manifest["builders_sha256"]["build_agent_config.py"])

    def test_standalone_rejects_missing_replaced_and_wrong_source_payloads(self):
        member = "native_config/preparation.py"
        other = self.base / "other"
        other.mkdir()
        invalid = other / self.artifact.name
        descriptor = distribution.store.descriptor(ROOT / "plugins/maintenance/component.json")
        version, digest = descriptor["version"], descriptor["artifact"]["sha256"]
        _, bodies = distribution.store.archive_payload(self.artifact, version, digest)
        for change, code in (("missing", "invalid_build_manifest"), ("replaced", "build_digest_mismatch")):
            with self.subTest(change=change):
                with zipfile.ZipFile(invalid, "w") as archive:
                    for name, body in bodies.items():
                        if name == member:
                            if change == "missing":
                                continue
                            body = b"# replaced\n"
                        archive.writestr(name, body)
                with self.assertRaises(distribution.store.ComponentError) as error:
                    distribution.assemble(invalid)
                self.assertEqual(code, error.exception.code)

        # 同版本的其它源码可有自洽的 BUILD，但不能替代当前组件描述所绑定的 ZIP。
        source = self.base / "different-source"
        with zipfile.ZipFile(self.artifact) as archive:
            archive.extractall(source)
        (source / member).write_bytes(bodies[member] + b"\n# other source\n")
        rebuilt = Path(builder.build(source, self.base / "rebuilt")["artifact"])
        self.assertEqual(version, distribution.assemble(rebuilt)["version"])
        with self.assertRaises(distribution.store.ComponentError) as error:
            distribution.store.archive_payload(rebuilt, version, digest)
        self.assertEqual("artifact_digest_mismatch", error.exception.code)

    def test_published_descriptor_requires_verified_download_from_reviewed_repo(self):
        url = "https://github.com/Geoege-xll/agent-workflow/releases/download/native-v" + self.report["version"] + "/" + self.artifact.name
        calls = []
        def fetch(data, destination):
            calls.append(data["artifact"]["url"])
            shutil.copyfile(self.artifact, destination)
        report = distribution.assemble(self.artifact, url=url, downloader=fetch)
        self.assertEqual(report["release_status"], "published")
        self.assertEqual(calls, [url])
        def tamper(data, destination):
            destination.write_bytes(b"not the release asset")
        with self.assertRaises(distribution.store.ComponentError):
            distribution.assemble(self.artifact, url=url, downloader=tamper)

    def test_arbitrary_mirror_repo_asset_name_and_insecure_url_are_rejected(self):
        for url in ("http://github.com/Geoege-xll/agent-workflow/releases/download/native-v1/" + self.artifact.name,
                    "https://github.com/attacker/repo/releases/download/native-v1/" + self.artifact.name,
                    "https://example.com/" + self.artifact.name,
                    "https://github.com/Geoege-xll/agent-workflow/releases/download/native-v1/wrong.zip"):
            with self.subTest(url=url), self.assertRaises(distribution.store.ComponentError):
                distribution.assemble(self.artifact, url=url)

    def test_unique_release_contract_strictly_matches_versions_channels_and_order(self):
        for version in ("0.3.18", "0.3.18-alpha.1"):
            self.assertEqual(version, version_from_bytes((version + "\n").encode("ascii")))
        for body in (b"0.3.18", b"0.3.18\n\n", b"0.3.18\r\n", b" 0.3.18\n", b"0.3.18 \n", b"\xff\n",
                     b"1" * 100 + b".0.0\n", b"03.0.0\n", b"0.3.18-alpha.0\n"):
            with self.subTest(body=body), self.assertRaises(ValueError):
                version_from_bytes(body)
        self.assertEqual("stable", version_channel("3.0.1"))
        self.assertEqual("alpha", version_channel("3.0.0-alpha.9"))
        for value in ("03.0.1", "3.00.1", "3.0.01", "3.0.1-alpha.0", "3.0.1-alpha.01",
                      "3.0.1-beta.1", "3.0.1+build.1", "3.0.1\n", None, 301):
            with self.subTest(value=value), self.assertRaises(ValueError):
                version_channel(value)
        for version, channel in (("3.0.1", "alpha"), ("3.0.1-alpha.1", "stable"), ("3.0.1", "beta")):
            with self.subTest(version=version, channel=channel), self.assertRaises(ValueError):
                validate_channel(version, channel)
        ordered = ("3.0.0-alpha.9", "3.0.0-alpha.10", "3.0.0", "3.0.1-alpha.1", "3.0.1", "3.1.0")
        for left, right in zip(ordered, ordered[1:]):
            self.assertEqual(-1, compare_versions(left, right))
            self.assertEqual(1, compare_versions(right, left))
            self.assertEqual(0, compare_versions(left, left))

    def test_stable_identity_is_pinned_without_inventing_legacy_market_or_aliases(self):
        identity = load_identity(ROOT)
        self.assertEqual("xy-workflow", identity["marketplaces"]["stable"])
        self.assertNotIn("legacy_marketplaces", identity)
        self.assertNotIn("legacy_plugin_name", identity)
        isolated = self.base / "identity-fixture"
        (isolated / "product").mkdir(parents=True)
        for mutate in (lambda item: item["marketplaces"].update(stable="unapproved"),
                       lambda item: item["marketplaces"].update(beta="xy-workflow-beta"),
                       lambda item: item.update(legacy_marketplaces={"stable": "agent-workflow"}),
                       lambda item: item["skill_aliases"].update({"xy-config": "other"})):
            value = json.loads((ROOT / "product/command_identity.json").read_bytes())
            mutate(value)
            (isolated / "product/command_identity.json").write_text(json.dumps(value))
            with self.subTest(value=value), self.assertRaises(ValueError):
                load_identity(isolated)

    def test_descriptor_rejects_mixed_or_unknown_channel_without_changing_published_source(self):
        descriptor = distribution.assemble(self.artifact)
        path = self.base / "descriptor.json"
        for channel in ("alpha", "beta", "local"):
            path.write_text(json.dumps({**descriptor, "channel": channel}))
            with self.subTest(channel=channel), self.assertRaises(distribution.store.ComponentError):
                distribution.store.descriptor(path)
        # 新共享模块是真实发行闭包的一部分，不能仅在源码 checkout 中碰巧可导入。
        _, bodies = distribution.store.archive_payload(self.artifact, self.report["version"])
        self.assertEqual(bodies["product/release_channels.py"], (ROOT / "product/release_channels.py").read_bytes())

    def test_redirects_allow_only_bounded_https_github_asset_hosts(self):
        handler = distribution.store.ReleaseRedirect()
        request = urllib.request.Request("https://github.com/Geoege-xll/agent-workflow/releases/download/v1/file.zip")
        redirected = handler.redirect_request(request, None, 302, "Found", {},
                                               "https://release-assets.githubusercontent.com/asset?signature=private")
        self.assertEqual(redirected.component_redirects, 1)
        for url in ("http://release-assets.githubusercontent.com/asset", "https://attacker.example/asset",
                    "https://user:password@github.com/asset", "https://github.com:444/asset",
                    "https://github.com/attacker/repo/releases/download/v1/file.zip"):
            with self.subTest(url=url), self.assertRaises(distribution.store.ComponentError):
                handler.redirect_request(request, None, 302, "Found", {}, url)
        request.component_redirects = 4
        with self.assertRaises(distribution.store.ComponentError):
            handler.redirect_request(request, None, 302, "Found", {}, "https://release-assets.githubusercontent.com/asset")

    def assert_download_timeout(self, data, destination, command, budget):
        # Observe the real process at creation. A timeout may occur before any
        # worker-side Python has executed, including imports and PID-file writes.
        workers = []
        spawn = subprocess.Popen

        def observe(*args, **kwargs):
            worker = spawn(*args, **kwargs)
            workers.append(worker)
            return worker

        started = time.monotonic()
        with patch.object(subprocess, "Popen", side_effect=observe), \
                self.assertRaisesRegex(distribution.store.ComponentError, "^download_timeout$"):
            distribution.store.download(data, destination, _budget=budget, _worker_command=command)
        self.assertLess(time.monotonic() - started, budget + 0.5)
        worker, = workers
        self.assertIsNotNone(worker.returncode)
        with self.assertRaises(ChildProcessError):
            os.waitpid(worker.pid, os.WNOHANG)

    def test_real_drip_headers_and_body_share_hard_total_budget_and_reap_only_download_worker(self):
        """真实 socket 持续滴入头部/正文；仅将 HTTPS 传输端点注入回环，下载代码保持原样。"""
        fixture = self.base / "loopback_worker.py"
        fixture.write_text('''import http.client,importlib.util,json,pathlib,sys,urllib.request
from unittest.mock import patch
spec=importlib.util.spec_from_file_location("download_store",sys.argv[1]);store=importlib.util.module_from_spec(spec);spec.loader.exec_module(store)
payload=json.load(sys.stdin)
class LoopbackConnection(http.client.HTTPConnection):
 def __init__(self,host,*,deadline,**options):
  super().__init__("127.0.0.1",int(sys.argv[2]),timeout=store.download_remaining(deadline))
try:
 with patch.object(store,"DeadlineHTTPSConnection",LoopbackConnection),patch.object(store.urllib.request,"getproxies",return_value={}):
  store.download_transfer(payload["data"],pathlib.Path(payload["destination"]),payload["deadline"])
 report,code={"code":"ok"},0
except store.ComponentError as error:report,code={"code":str(error)},1
print(json.dumps(report));raise SystemExit(code)
''')
        data = {"artifact": {"name": self.artifact.name,
                "url": "https://github.com/Geoege-xll/agent-workflow/releases/download/native-v" + self.report["version"] + "/" + self.artifact.name}}
        # A cold Python import on a shared runner must not stand in for a slow
        # HTTP response. Test startup separately, within the original short budget.
        self.assert_download_timeout(data, self.base / "startup.zip",
                                     [sys.executable, "-I", "-B", "-c", "import time; time.sleep(30)"], 0.4)
        budget = 2.0
        for mode in ("complete", "headers", "body", "redirect_headers", "redirect_chain"):
            with self.subTest(mode=mode):
                listener = socket.socket()
                listener.bind(("127.0.0.1", 0))
                listener.listen(4)
                listener.settimeout(budget * 2)
                port = listener.getsockname()[1]
                stopped = threading.Event()
                reached = threading.Event()
                received_close = threading.Event()
                def serve():
                    try:
                        if mode == "redirect_chain":
                            for redirect in ("https://release-assets.githubusercontent.com/asset",
                                             "https://objects.githubusercontent.com/asset"):
                                connection, _ = listener.accept()
                                with connection:
                                    connection.recv(4096)
                                    if stopped.wait(budget / 5):
                                        return
                                    connection.sendall(("HTTP/1.0 302 Found\r\nLocation: " + redirect +
                                                        "\r\nContent-Length: 0\r\n\r\n").encode())
                        connection, _ = listener.accept()
                        with connection:
                            connection.recv(4096)
                            reached.set()
                            if mode == "complete":
                                body = self.artifact.read_bytes()
                                connection.sendall(f"HTTP/1.0 200 OK\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body)
                                return
                            elif mode == "body":
                                connection.sendall(b"HTTP/1.0 200 OK\r\nContent-Length: 65536\r\n\r\n")
                            elif mode == "headers":
                                connection.sendall(b"HTTP/1.0 200 OK\r\nX-Slow: ")
                            else:
                                connection.sendall(b"HTTP/1.0 302 Found\r\nX-Slow: ")
                            while not stopped.wait(0.02):
                                connection.sendall(b"x")
                    except (BrokenPipeError, ConnectionResetError):
                        received_close.set()
                    except TimeoutError:
                        pass
                    finally:
                        listener.close()
                thread = threading.Thread(target=serve, daemon=True)
                thread.start()
                destination = self.base / (mode + ".zip")
                command = [sys.executable, "-I", "-B", str(fixture),
                           str(ROOT / "plugins/maintenance/component_store.py"), str(port)]
                try:
                    if mode == "complete":
                        distribution.store.download(data, destination, _budget=budget, _worker_command=command)
                        self.assertEqual(destination.read_bytes(), self.artifact.read_bytes())
                    else:
                        self.assert_download_timeout(data, destination, command, budget)
                        self.assertTrue(received_close.wait(1), "超时后下载连接仍未关闭")
                    self.assertTrue(reached.is_set(), "必须到达本场景的实际传输阶段")
                finally:
                    stopped.set()
                    thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
