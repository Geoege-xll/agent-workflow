"""精选依赖的独立来源、锁定、危险路径和显式更新边界。"""
from __future__ import annotations

import base64
import copy
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

from lib.skills import selected_skills as selected
from lib.skills.role_skills import CORE_SKILLS, ROLE_SKILLS, SELECTED_SKILLS, SELECTED_SKILL_ALIASES
from lib.skills import playwright_runtime as runtime
from lib.skills import modern_web_runtime as web_runtime
from lib.skills import apple_guidance as apple

PACK = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("selected_update", PACK / "scripts/update_selected_skills.py")
update = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(update)


class SelectedSkillsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.original_lock, cls.original_files = selected.snapshot(PACK)

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="awf-selected-skills-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.fixture = self.root / "fixture"
        self.lock = {"schema_version": 1, "dependencies": {}}
        # 最小来源夹具只服务拒绝合同；真实原版身份另由独立的固定闭包摘要断言。
        for name, spec in selected.SPECS.items():
            if name in {"agent-desktop", "impeccable", "playwright-cli", "modern-web-guidance", "ui-ux-pro-max"}:
                # 受版本约束的依赖需要真实的完整闭包，不能沿用普通 Git 技能的两文件夹具。
                self.lock["dependencies"][name] = copy.deepcopy(self.original_lock["dependencies"][name])
                prefix = selected.VENDOR + "/" + name + "/"
                for relative, body in self.original_files.items():
                    if relative.startswith(prefix):
                        path = self.fixture / relative
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_bytes(body)
                        record = self.lock["dependencies"][name]["files"][relative.removeprefix(prefix)]
                        path.chmod(record.get("mode", 0o644))
                continue
            files = {}
            for relative in {spec["license"], *spec["skills"].values()}:
                body = (name + ":" + relative + "\n中文\n").encode("utf-8")
                path = self.fixture / selected.VENDOR / name / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(body)
                files[relative] = {"sha256": hashlib.sha256(body).hexdigest(), "size": len(body)}
            self.lock["dependencies"][name] = {**copy.deepcopy(spec), "commit": "a" * 40, "files": files}
        self.write_lock()

    def write_lock(self):
        (self.fixture / selected.LOCK).write_text(json.dumps(self.lock), encoding="utf-8")

    def test_fixed_original_inventory_and_license_are_independently_identified(self):
        lock, files = selected.snapshot(PACK)
        # 期望由上游tree/blob核对调查得到，不从被测锁反推，防止删资产后同步改锁假绿。
        identities = {
            "grill-me": ("5863806dd4e15c63174bee4e7515a4256792ecfa", 4, 2484, "ef8ba82c13ec166f6d3a0793f80f2fc504d3248865a3cf2e0f9327e7d481f899", "0e7ac423bf2c6e223b7c5b156f8cf72da49d748e56a1641402c31f22ad07dbb5"),
            "impeccable": ("b49177d32788f2dc585c42831d845dacf1ebed2c", 52, 503082, "451c968891ac21e67d5812dee9ac96075e590edc9cb2ae6e742c2170a6cf5735", "02bb8c3b4e70190e3986c0404ad2fd8d639b4f534252d82379cc1b502b6d1812"),
        }
        for name, (commit, count, size, digest, license_digest) in identities.items():
            item = lock["dependencies"][name]
            self.assertEqual(commit, item["commit"])
            inventory = {p: r for p, r in item["files"].items() if p != "LICENSE"}
            self.assertEqual(count, len(inventory))
            self.assertEqual(size, sum(r["size"] for r in inventory.values()))
            serialized = "".join(r["sha256"] + "  " + p + "\n" for p, r in sorted(inventory.items())).encode()
            self.assertEqual(digest, hashlib.sha256(serialized).hexdigest())
            self.assertEqual(license_digest, item["files"]["LICENSE"]["sha256"])
        design = lock["dependencies"]["impeccable"]
        self.assertEqual("4.10.0", design["version"])
        self.assertEqual("518c9f7e69ca32d80221b3cd7e1a5f5755762e5e6d748137da101454caac0f44", design["archive_sha256"])
        self.assertEqual("01bf53e5d24d64e19e9e1c33b24c37cef0d314323df7bf678c6ba22d4528a115",
                         design["files"]["NOTICE.md"]["sha256"])
        explicit = files[selected.skill_path("grill-me")]
        self.assertIn(b"disable-model-invocation: true", explicit)
        self.assertNotIn("grill-me", CORE_SKILLS)
        self.assertEqual({"xy-grill-me", "xy-grilling", "xy-impeccable", "xy-playwright"}, set(SELECTED_SKILLS))
        self.assertTrue(all("xy-grilling" not in skills for skills in ROLE_SKILLS.values()))
        self.assertNotIn("xy-impeccable", ROLE_SKILLS["xy-uiux"])
        self.assertNotIn("xy-playwright", ROLE_SKILLS["xy-web"])
        playwright = lock["dependencies"]["playwright-cli"]
        self.assertEqual("261206400b18cd0629a8b45dd14ea5488fcf261f", playwright["commit"])
        self.assertEqual(192, len(playwright["files"]))
        self.assertEqual(19174557, sum(record["size"] for record in playwright["files"].values()))
        serialized = "".join(record["sha256"] + "  " + path.removeprefix("runtime/") + "\n"
                             for path, record in sorted(playwright["files"].items())).encode()
        self.assertEqual("db2563118ab78a9bd1263d8add4db28c775a78dd512789acf9cccda1148782bf", hashlib.sha256(serialized).hexdigest())
        for alias, canonical in SELECTED_SKILL_ALIASES.items():
            self.assertEqual(selected.skill_path(canonical), selected.skill_path(alias))

    def test_design_query_locks_only_the_selected_engine_and_topic(self):
        from lib.skills.ui_ux_pro_max import search

        dependency = self.lock["dependencies"]["ui-ux-pro-max"]
        self.assertEqual("2de1134dc4d1cfe112934611ae5803ae17a1bd7e", dependency["commit"])
        self.assertEqual("e01c12afa3c5ba4942eaa126651fb5d13537bee982eac4f2ca7185e0f6b4bd81", dependency["archive_sha256"])
        prefix = selected.VENDOR + "/ui-ux-pro-max/"
        expected = [selected.LOCK, prefix + selected.DESIGN_ENGINE, prefix + selected.DESIGN_ROOT + "/data/charts.csv"]
        verified = []
        with mock.patch.object(selected, "read_regular", wraps=selected.read_regular) as reads:
            answer = search(self.fixture, "chart", "time series trend", 1, lambda path, digest: verified.append(path))
        self.assertEqual("Line Chart", answer["results"][0]["Best Chart Type"])
        self.assertEqual(expected, verified)
        self.assertEqual(expected, [call.args[1] for call in reads.call_args_list])
        no_match = search(self.fixture, "chart", "zzqqaabbxxqq", 3, None)
        self.assertEqual((0, []), (no_match["count"], no_match["results"]))
        for relative in ("LICENSE", selected.DESIGN_ENGINE, selected.DESIGN_ROOT + "/data/data-provenance.json",
                         selected.DESIGN_ROOT + "/data/ux-guidelines.csv"):
            incomplete = copy.deepcopy(self.lock)
            del incomplete["dependencies"]["ui-ux-pro-max"]["files"][relative]
            with self.assertRaises(ValueError):
                selected.validate_lock(incomplete)

    def test_agent_desktop_release_is_fixed_and_runtime_pairs_are_required(self):
        lock = copy.deepcopy(self.original_lock)
        desktop = lock["dependencies"]["agent-desktop"]
        self.assertEqual("b0b7277bea09b770ef9d1fb45aad667bc432cd57", desktop["commit"])
        self.assertEqual("v1.3.1", desktop["release"]["tag"])
        self.assertEqual({"arm64": "9b7b7cfc74892eab46c2c85d6cb7dc4863bf8dab0a222cfcfb8ae4604c69c86c",
                          "x86_64": "469da10cfb68928c58caff88b92b30526e0ca895ac06bc86b7f533b1d9b309b3"},
                         {arch: asset["sha256"] for arch, asset in desktop["release"]["assets"].items()})
        self.assertEqual(10, len(desktop["files"]))
        body = self.original_files[selected.skill_path("agent-desktop")]
        self.assertEqual(9849, len(body))
        self.assertEqual("abd913be10552c028e461e0a45c20e3734a7a1e5251fc2f9ef6fd63fdd606a6e", hashlib.sha256(body).hexdigest())
        # 即使有人同步更新库存，缺 helper 或丢执行位都不能形成可构建的依赖闭包。
        helper = desktop["files"].pop("runtime/macos/arm64/agent-desktop-macos-helper")
        with self.assertRaisesRegex(ValueError, "both executable pairs"):
            selected.validate_lock(lock)
        desktop["files"]["runtime/macos/arm64/agent-desktop-macos-helper"] = {**helper, "mode": 0o644}
        with self.assertRaisesRegex(ValueError, "both executable pairs"):
            selected.validate_lock(lock)

    def test_missing_extra_tampered_symlink_hardlink_and_special_files_fail_closed(self):
        selected.snapshot(self.fixture)
        target = self.fixture / selected.skill_path("grilling")
        original = target.read_bytes()
        target.unlink()
        with self.assertRaisesRegex(ValueError, "inventory mismatch"):
            selected.snapshot(self.fixture)
        target.write_bytes(original + b"tampered")
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            selected.snapshot(self.fixture)
        target.unlink()
        external = self.root / "outside"
        external.write_bytes(original)
        target.symlink_to(external)
        with self.assertRaisesRegex(ValueError, "links/special"):
            selected.snapshot(self.fixture)
        target.unlink()
        target.hardlink_to(external)
        with self.assertRaisesRegex(ValueError, "links/special"):
            selected.snapshot(self.fixture)
        target.unlink()
        target.write_bytes(original)
        extra = self.fixture / selected.VENDOR / "extra"
        extra.write_bytes(b"unexpected")
        with self.assertRaisesRegex(ValueError, "inventory mismatch"):
            selected.snapshot(self.fixture)
        extra.unlink()
        import os
        os.mkfifo(extra)
        with self.assertRaisesRegex(ValueError, "links/special"):
            selected.snapshot(self.fixture)

    def test_lock_rejects_wrong_dependency_sources_paths_and_digest_shapes(self):
        for change in (lambda x: x.update(schema_version=True),
                       lambda x: x["dependencies"].pop("impeccable"),
                       lambda x: x["dependencies"]["impeccable"].update(repository="https://evil.invalid"),
                       lambda x: x["dependencies"]["impeccable"].update(commit="main"),
                       lambda x: x["dependencies"]["impeccable"].update(roots=["other"]),
                       lambda x: x["dependencies"]["impeccable"]["files"].pop("NOTICE.md"),
                       lambda x: x["dependencies"]["impeccable"]["files"].update({
                           "plugin/skills/impeccable/reference/setup.sh": {"size": 1, "sha256": "a" * 64}}),
                       lambda x: x["dependencies"]["impeccable"]["files"].update({"../outside": {"size": 0, "sha256": "a" * 64}}),
                       lambda x: x["dependencies"]["impeccable"]["files"].update({"plugin/skills/impeccable/reference/shape.md": {"size": True, "sha256": "a" * 64}})):
            lock = copy.deepcopy(self.lock)
            change(lock)
            with self.assertRaises(ValueError):
                selected.validate_lock(lock)
        for path in ("../x", "/x", "a//b", "a/./b", "a\\b", "C:/x", "a/../b", "a\x00b"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                selected.canonical(path)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            json.loads('{"schema_version":1,"schema_version":1}', object_pairs_hook=selected.unique_object)

    def test_chunked_read_preserves_utf8_full_coverage_and_rejects_bad_ranges(self):
        path = selected.skill_path("grilling")
        body = (self.fixture / path).read_bytes()
        digest = hashlib.sha256(body).hexdigest()
        offset, chunks = 0, []
        # 每页固定为一次锁读取和一次正文读取，跨 UTF-8 边界重组仍与原字节相同。
        with mock.patch.object(selected, "read_regular", wraps=selected.read_regular) as reads:
            while True:
                page = selected.read_selected_chunk(self.fixture, "grilling", offset, 4)
                self.assertEqual(offset, page["offset"])
                self.assertEqual(digest, page["sha256"])
                chunks.append(page["content"].encode())
                self.assertGreater(page["next_offset"], offset)
                offset = page["next_offset"]
                if page["eof"]:
                    break
            self.assertEqual([selected.LOCK, path] * len(chunks), [call.args[1] for call in reads.call_args_list])
        self.assertEqual(body, b"".join(chunks))
        page = selected.read_selected_chunk(self.fixture, "grilling", len(body), 4)
        self.assertTrue(page["eof"])
        self.assertEqual("", page["content"])
        for offset, length in ((-1, 12000), (len(body) + 1, 12000), (0, 0), (0, 16001), (body.index("中".encode()) + 1, 4)):
            with self.subTest(offset=offset, length=length), self.assertRaises(ValueError):
                selected.read_selected_chunk(self.fixture, "grilling", offset, length)

    def test_shared_impeccable_reference_read_recovers_only_missing_groups(self):
        home = self.root / "home"
        home.mkdir(mode=0o700)
        version_file = self.fixture / "product" / "PLUGIN_VERSION"
        version_file.parent.mkdir()
        version_file.write_text("3.1.4\n", encoding="ascii")
        item = selected.locked_dependency(self.fixture, "impeccable", None)
        reference = selected.SHARED_IMPECCABLE_REFERENCE
        source = f"{selected.VENDOR}/impeccable/{selected.IMPECCABLE_ROOT}/{reference}"
        original = self.original_files[source]

        def read(offset=0, length=12000):
            return selected.read_selected_chunk(self.fixture, "xy-impeccable", offset, length,
                                                reference=reference, shared_home=home)

        def locate(provision=False):
            return selected._resolve_shared_reference(self.fixture, item, provision=provision,
                                                       verify_source=None, home=home)[0]

        missing = locate()
        self.assertEqual("not_provisioned", missing["status"])
        self.assertEqual("packaged", read()["storage"]["kind"])
        self.assertFalse((home / ".xy-workflow").exists())
        published = locate(provision=True)
        self.assertEqual(published, locate(provision=True))
        physical = Path(published["reference"]["shared_path"])
        self.assertTrue(physical.is_relative_to(home / ".xy-workflow" / "skills"))
        self.assertEqual("b49177d32788f2dc585c42831d845dacf1ebed2c", published["upstream"]["commit"])
        self.assertEqual(self.original_files[f"{selected.VENDOR}/impeccable/LICENSE"],
                         Path(published["assets"]["LICENSE"]["path"]).read_bytes())
        self.assertEqual(self.original_files[f"{selected.VENDOR}/impeccable/NOTICE.md"],
                         Path(published["assets"]["NOTICE.md"]["path"]).read_bytes())
        pages, offset = [], 0
        while True:
            page = read(offset, 4096)
            self.assertEqual((source, hashlib.sha256(original).hexdigest(), offset, len(original)),
                             (page["path"], page["sha256"], page["offset"], page["total_bytes"]))
            self.assertEqual(("shared", str(physical), "3.1.4"),
                             (page["storage"]["kind"], page["storage"]["physical_path"],
                              page["storage"]["plugin_version"]))
            pages.append(page["content"].encode())
            offset = page["next_offset"]
            if page["eof"]:
                break
        self.assertEqual(original, b"".join(pages))

        version_file.write_text("3.1.5\n", encoding="ascii")
        self.assertEqual("packaged", read()["storage"]["kind"])
        peer = locate(provision=True)
        self.assertNotEqual(physical, Path(peer["reference"]["shared_path"]))
        self.assertEqual(original, physical.read_bytes())

        version_file.write_text("3.1.4\n", encoding="ascii")
        physical.chmod(0o600)
        physical.write_bytes(b"x" * len(original))
        physical.chmod(0o400)
        with self.assertRaisesRegex(ValueError, "content mismatch"):
            read()
        with self.assertRaisesRegex(ValueError, "content mismatch"):
            locate(provision=True)
        shutil.rmtree(physical.parent)
        self.assertEqual("packaged", read()["storage"]["kind"])
        self.assertEqual(published, locate(provision=True))
        self.assertEqual(original, physical.read_bytes())

    def test_playwright_archives_require_exact_graph_integrity_and_full_inventory(self):
        expected_item = copy.deepcopy(self.original_lock["dependencies"]["playwright-cli"])
        prefix = selected.VENDOR + "/playwright-cli/"
        expected_files = {path.removeprefix(prefix): body for path, body in self.original_files.items()
                          if path.startswith(prefix)}
        archives = []
        # clean checkout 只消费已提交的完整 vendor/lock。这里重新封装的是本地合成
        # tarball，不能冒充官方 npm 原始归档；仅将归档层的摘要/大小替换为合成值，
        # 原版文件字节、mode、包版本、精确依赖图及完整清单仍须全部通过生产验证器。
        for package in expected_item["packages"]:
            package_prefix = "runtime/node_modules/" + package["name"] + "/"
            archive = self.root / (package["name"].replace("/", "-") + ".tgz")
            with tarfile.open(archive, "w:gz") as stream:
                for path, record in sorted(expected_item["files"].items()):
                    if path.startswith(package_prefix):
                        entry = tarfile.TarInfo("package/" + path.removeprefix(package_prefix))
                        entry.size, entry.mode = record["size"], record["mode"]
                        stream.addfile(entry, io.BytesIO(expected_files[path]))
            raw = archive.read_bytes()
            package.update(compressed_bytes=len(raw), tarball_sha256=hashlib.sha256(raw).hexdigest(),
                           integrity="sha512-" + base64.b64encode(hashlib.sha512(raw).digest()).decode("ascii"))
            archives.append(archive)
        manifest = {"packages": expected_item["packages"], "files": [
            {"path": path.removeprefix("runtime/"), "sha256": record["sha256"], "bytes": record["size"]}
            for path, record in sorted(expected_item["files"].items())]}
        manifest_path = self.root / "synthetic-runtime-manifest.json"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        item, files = selected.load_playwright_archives(manifest, archives)
        self.assertEqual(expected_item, item)
        self.assertEqual(expected_files, files)
        self.assertEqual(192, len(files))
        output = self.root / "playwright-update-candidate"
        report = update.candidate("playwright-cli", item["commit"], archives, output, manifest_path)
        self.assertEqual([], report["changed"])
        self.assertEqual("unverified_local_archive", report["source_authenticity"])
        self.assertTrue(report["review_required"])
        self.assertFalse(report["upstream_scripts_executed"])
        expected_lock = copy.deepcopy(self.original_lock)
        expected_lock["dependencies"]["playwright-cli"] = expected_item
        self.assertEqual((expected_lock, self.original_files), selected.snapshot(output))
        for change in (lambda value: value["packages"][0].update(integrity="sha512-AAAA"),
                       lambda value: value["packages"][0].update(dependencies={"playwright": "latest"}),
                       lambda value: value["files"].pop(),
                       lambda value: value["files"][0].update(path="../outside")):
            invalid = copy.deepcopy(manifest)
            change(invalid)
            with self.assertRaises(ValueError):
                selected.load_playwright_archives(invalid, archives)
        with self.assertRaises(ValueError):
            selected.load_playwright_archives(manifest, [archives[0]] * 3)

    def test_playwright_launcher_forwards_only_fixed_entry_and_environment(self):
        import os
        current = Path.cwd()
        with mock.patch.object(runtime, "snapshot", return_value=(self.original_lock, {})), \
             mock.patch.object(runtime, "node_runtime", return_value=("/existing/node", "v22.0.0", True)), \
             mock.patch.dict(os.environ, {"PLAYWRIGHT_BROWSERS_PATH": "/existing/cache"}), \
             mock.patch.object(runtime.os, "execve") as execute:
            self.assertEqual(0, runtime.run(["--", "-s=owned-session", "open", "--browser=chromium", "http://127.0.0.1:1234"], PACK))
            node, arguments, environment = execute.call_args.args
            self.assertEqual("/existing/node", node)
            self.assertEqual([node, str(PACK / runtime.ENTRY), "-s=owned-session", "open", "--browser=chromium", "http://127.0.0.1:1234"], arguments)
            self.assertEqual("1", environment["NO_UPDATE_NOTIFIER"])
            self.assertEqual("1", environment["PLAYWRIGHT_SKIP_BROWSER_GC"])
            self.assertEqual("/existing/cache", environment["PLAYWRIGHT_BROWSERS_PATH"])
            self.assertEqual(current, Path.cwd())
        with mock.patch.object(runtime, "snapshot", return_value=(self.original_lock, {})), \
             mock.patch.object(runtime, "node_runtime", return_value=(None, None, False)), \
             mock.patch.object(runtime.os, "execve") as execute:
            with self.assertRaisesRegex(ValueError, "existing Node >=20"):
                runtime.run(["--version"], PACK)
            execute.assert_not_called()


    def archive(self, entries):
        path = self.root / "input.tar.gz"
        with tarfile.open(path, "w:gz") as stream:
            for name, data, kind in entries:
                entry = tarfile.TarInfo(name)
                entry.type = kind
                if kind == tarfile.REGTYPE:
                    entry.size = len(data)
                    stream.addfile(entry, io.BytesIO(data))
                else:
                    entry.linkname = "../outside"
                    stream.addfile(entry)
        return path

    def test_explicit_update_preserves_bytes_reports_unverified_origin_and_never_overwrites(self):
        lock, files = selected.snapshot(PACK)
        item = lock["dependencies"]["grill-me"]
        ref = item["commit"]
        prefix = selected.VENDOR + "/grill-me/"
        entries = [("skills-" + ref + "/" + path.removeprefix(prefix), body, tarfile.REGTYPE) for path, body in files.items() if path.startswith(prefix)]
        # 上游原始tar含闭包外AGENTS软链：只记录忽略，绝不解析或提取其目标。
        entries.append(("skills-" + ref + "/AGENTS.md", b"", tarfile.SYMTYPE))
        archive = self.archive(entries)
        output = self.root / "candidate"
        report = update.candidate("grill-me", ref, archive, output)
        self.assertEqual("unverified_local_archive", report["source_authenticity"])
        self.assertEqual(hashlib.sha256(archive.read_bytes()).hexdigest(), report["archive_sha256"])
        self.assertTrue(report["review_required"])
        self.assertEqual(1, report["ignored_nonclosure_links_or_special_entries"])
        self.assertFalse((output / "AGENTS.md").exists())
        self.assertFalse((self.root / "outside").exists())
        self.assertFalse(report["upstream_scripts_executed"])
        self.assertEqual([], report["changed"])
        candidate_lock, candidate_files = selected.snapshot(output)
        self.assertEqual(lock, candidate_lock)
        self.assertEqual(files, candidate_files)
        with self.assertRaisesRegex(ValueError, "new physical"):
            update.candidate("grill-me", ref, archive, output)

    def test_update_rejects_traversal_links_duplicate_paths_and_wrong_ref_before_output(self):
        ref = "a" * 40
        good = "skills-" + ref + "/LICENSE"
        for entries in ([('../outside', b'bad', tarfile.REGTYPE)],
                        [(good, b'bad', tarfile.SYMTYPE)],
                        [(good, b'bad', tarfile.LNKTYPE)],
                        [(good, b'bad', tarfile.FIFOTYPE)],
                        [(good, b'one', tarfile.REGTYPE), (good, b'two', tarfile.REGTYPE)],
                        [("skills-" + "b" * 40 + "/LICENSE", b'bad', tarfile.REGTYPE)]):
            archive = self.archive(entries)
            output = self.root / "rejected"
            with self.assertRaises(ValueError):
                update.candidate("grill-me", ref, archive, output)
            self.assertFalse(output.exists())
            self.assertFalse((self.root / "outside").exists())


class ModernWebProviderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lock, cls.files = selected.snapshot(PACK)

    def test_official_published_identity_complete_models_and_licenses(self):
        item = self.lock["dependencies"]["modern-web-guidance"]
        self.assertEqual("544c250575f7811d87fef8b1c064bc9571cbfb80", item["commit"])
        self.assertEqual("1.0.0", item["package"]["version"])
        self.assertEqual("bd7aa623ad10710a9ad6678fdbcc0b890c903c54fd6abfc126ff42de01f0e577", item["package"]["tarball_sha256"])
        self.assertEqual((280, 16503129), (len(item["files"]), sum(r["size"] for r in item["files"].values())))
        inventory = "".join(r["sha256"] + "  " + path + "\n" for path, r in sorted(item["files"].items()))
        self.assertEqual("b23044950246d5d8f28b00947e9fdecac86deef77d2b7ae0409a42a2327475b1", hashlib.sha256(inventory.encode()).hexdigest())
        prefix = selected.VENDOR + "/modern-web-guidance/"
        self.assertIn(b"Creative Commons Attribution 4.0", self.files[prefix + "runtime/README.md"])
        self.assertEqual("25181107e30dfdd5f884f25fa2e3a9df762027954873a7d2c27808e645f26b9e", item["files"]["runtime/THIRD_PARTY_NOTICES"]["sha256"])
        self.assertIn("xy-web-guidance", CORE_SKILLS)
        self.assertIn("xy-apple-guidance", CORE_SKILLS)
        for skills in ROLE_SKILLS.values():
            self.assertTrue({"xy-web-guidance", "xy-apple-guidance"}.isdisjoint(skills))
        self.assertNotIn("modern-web-guidance", SELECTED_SKILLS)
        for change in (lambda x: x["files"].pop("runtime/THIRD_PARTY_NOTICES"),
                       lambda x: x["package"].update(version="latest"),
                       lambda x: x["package"].update(gitHead="a" * 40)):
            invalid = copy.deepcopy(item)
            change(invalid)
            with self.assertRaises(ValueError):
                selected.validate_modern_web_package(invalid)

    def test_real_fixed_cli_search_and_retrieve_work_with_unreachable_proxy_and_no_telemetry(self):
        # 真正运行固定Node CLI而非doctor；坏代理不影响本地检索，无联网下载作为成功前提。
        environment = {**os.environ, "HTTP_PROXY": "http://127.0.0.1:1", "HTTPS_PROXY": "http://127.0.0.1:1",
                       "ALL_PROXY": "http://127.0.0.1:1", "DISABLE_TELEMETRY": "0", "ENABLE_FILE_LOGGING": "true"}
        command = [sys.executable, "-B", str(PACK / "lib/skills/modern_web_runtime.py"), "--"]
        searched = subprocess.run([*command, "search", "confirmation modal dialog"], env=environment,
                                  capture_output=True, text=True, timeout=40)
        self.assertEqual(0, searched.returncode, searched.stdout + searched.stderr)
        results = json.loads(searched.stdout)
        self.assertIn("dialog", {item["id"] for item in results})
        retrieved = subprocess.run([*command, "retrieve", "platform-controls-dismiss-dialog"], env=environment,
                                   capture_output=True, text=True, timeout=40)
        self.assertEqual(0, retrieved.returncode, retrieved.stdout + retrieved.stderr)
        self.assertIn("Guide for platform-controls-dismiss-dialog", retrieved.stdout)
        self.assertNotIn("Search failed", searched.stderr)

    def test_launcher_denies_unlocked_commands_injection_missing_node_and_timeout(self):
        with mock.patch.object(web_runtime, "snapshot", return_value=(self.lock, self.files)), \
             mock.patch.object(web_runtime, "node_runtime", return_value=("/existing/node", "v22.0.0", True)), \
             mock.patch.object(web_runtime.subprocess, "run") as execute:
            for arguments in (["install"], ["update"], ["legacy-scan", "."], ["set-baseline", "limited"],
                              ["search", "--eval"], ["list", "--choose"], ["search", "dialog", "--skill-version", "latest"]):
                with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                    web_runtime.run(arguments, PACK)
            execute.assert_not_called()

            execute.return_value.returncode = 7
            with mock.patch.dict(os.environ, {"NODE_OPTIONS": "--require=/unlocked.js", "NODE_PATH": "/unlocked", "DISABLE_TELEMETRY": "0"}):
                self.assertEqual(7, web_runtime.run(["--", "search", "modal dialog"], PACK))
            arguments = execute.call_args.args[0]
            self.assertEqual(["/existing/node", str(PACK / web_runtime.ENTRY), "search", "modal dialog", "--skill-version", "2026_11_09-5bcc021b"], arguments)
            environment = execute.call_args.kwargs["env"]
            self.assertEqual("1", environment["DISABLE_TELEMETRY"])
            self.assertEqual("false", environment["ENABLE_FILE_LOGGING"])
            self.assertNotIn("NODE_OPTIONS", environment)
            self.assertNotIn("NODE_PATH", environment)
            execute.side_effect = subprocess.TimeoutExpired(arguments, 30)
            with self.assertRaisesRegex(ValueError, "timed out"):
                web_runtime.run(["list"], PACK)
        with mock.patch.object(web_runtime, "snapshot", return_value=(self.lock, self.files)), \
             mock.patch.object(web_runtime, "node_runtime", return_value=(None, None, False)), \
             mock.patch.object(web_runtime.subprocess, "run") as execute:
            with self.assertRaisesRegex(ValueError, "existing Node >=22"):
                web_runtime.run(["list"], PACK)
            execute.assert_not_called()

    def test_explicit_modern_web_update_consumes_one_complete_reviewed_archive(self):
        # 这是受测离线更新路径的合成归档，不冒充registry原始tar；原版280文件全部保持。
        with tempfile.TemporaryDirectory(prefix="awf-modern-update-", dir=Path(tempfile.gettempdir()).resolve()) as temporary:
            root = Path(temporary)
            item = copy.deepcopy(self.lock["dependencies"]["modern-web-guidance"])
            archive = root / "synthetic.tgz"
            prefix = selected.VENDOR + "/modern-web-guidance/"
            with tarfile.open(archive, "w:gz") as stream:
                for path, record in sorted(item["files"].items()):
                    entry = tarfile.TarInfo("package/" + path.removeprefix("runtime/"))
                    entry.size, entry.mode = record["size"], record["mode"]
                    stream.addfile(entry, io.BytesIO(self.files[prefix + path]))
            raw = archive.read_bytes()
            item["package"].update(compressed_bytes=len(raw), tarball_sha256=hashlib.sha256(raw).hexdigest(),
                                   integrity="sha512-" + base64.b64encode(hashlib.sha512(raw).digest()).decode())
            manifest = {"package": item["package"], "files": item["files"]}
            manifest_path = root / "manifest.json"
            manifest_path.write_text(json.dumps(manifest))
            parsed, bodies = selected.load_modern_web_archive(manifest, archive)
            self.assertEqual(item, parsed)
            self.assertEqual({path.removeprefix(prefix): body for path, body in self.files.items() if path.startswith(prefix)}, bodies)
            output = root / "candidate"
            report = update.candidate("modern-web-guidance", item["commit"], archive, output, manifest_path)
            self.assertEqual([], report["changed"])
            self.assertEqual("unverified_local_archive", report["source_authenticity"])
            expected = copy.deepcopy(self.lock)
            expected["dependencies"]["modern-web-guidance"] = item
            self.assertEqual((expected, self.files), selected.snapshot(output))
            archive.write_bytes(raw + b"tampered")
            with self.assertRaisesRegex(ValueError, "integrity mismatch"):
                selected.load_modern_web_archive(manifest, archive)
            with self.assertRaisesRegex(ValueError, "one fixed official archive"):
                update.candidate("modern-web-guidance", item["commit"], archive, root / "rejected")
            for invalid in ({"package": None, "files": {}}, {"package": item["package"], "files": {"x": None}}):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    selected.load_modern_web_archive(invalid, archive)


class AppleGuidanceProviderTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="awf-apple-guidance-", dir=Path(tempfile.gettempdir()).resolve())
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.contents = self.root / "Xcode.app/Contents"
        self.developer = self.contents / "Developer"
        self.developer.mkdir(parents=True)
        self.resources = self.contents / apple.RESOURCE_DIRECTORY
        self.resources.mkdir(parents=True)
        self.version = self.contents / "version.plist"
        self.version.write_bytes(plistlib.dumps({"CFBundleShortVersionString": "27.2", "ProductBuildVersion": "27B52"}))
        for skill in apple.SKILLS:
            (self.resources / (skill + ".idechatprompttemplate")).write_text(
                "---\nname: " + skill + "\ndescription: fixture\n---\n官方夹具\n`references/example.md`\n", encoding="utf-8")
            (self.resources / (skill + "-ref-example.md.packaged")).write_text("参考正文\n中文ABC\n", encoding="utf-8")

    def test_check_only_reads_templates_and_version_then_complete_chunked_reference_is_bound(self):
        calls = []
        original = apple.read_regular
        def observe(root, relative, **kwargs):
            calls.append(relative)
            return original(root, relative, **kwargs)
        with mock.patch.object(apple, "read_regular", side_effect=observe), \
             mock.patch.object(apple.subprocess, "run") as execute:
            source, _, _ = apple.source_snapshot(self.developer)
            execute.assert_not_called()
        self.assertFalse(any(name.endswith(".packaged") for name in calls))
        self.assertEqual(("available", "27.2", "27B52", False), (source["status"], source["xcode_version"], source["xcode_build"], source["xcode_launched"]))
        for resource in ("SKILL.md", "references/example.md"):
            offset, chunks = 0, []
            while True:
                page = apple.read(self.developer, apple.SKILLS[0], resource, source["source_sha256"], offset, 4)
                self.assertEqual(source["source_sha256"], page["source_sha256"])
                chunks.append(page["content"])
                offset = page["next_offset"]
                if page["eof"]:
                    break
            physical_name = apple.SKILLS[0] + (".idechatprompttemplate" if resource == "SKILL.md" else "-ref-example.md.packaged")
            self.assertEqual((self.resources / physical_name).read_text(), "".join(chunks))
        with self.assertRaisesRegex(ValueError, "UTF-8"):
            apple.read(self.developer, apple.SKILLS[0], "references/example.md", source["source_sha256"], 1, 4)

    def test_rejects_missing_references_paths_links_oversize_and_unsupported_versions(self):
        reference = self.resources / (apple.SKILLS[0] + "-ref-example.md.packaged")
        original = reference.read_bytes()
        reference.unlink()
        with self.assertRaises(FileNotFoundError):
            apple.source_snapshot(self.developer)
        outside = self.root / "outside"
        outside.write_bytes(original)
        for link in (lambda: reference.symlink_to(outside), lambda: reference.hardlink_to(outside), lambda: os.mkfifo(reference)):
            link()
            with self.assertRaisesRegex(apple.SourceError, "links|single-link"):
                apple.source_snapshot(self.developer)
            reference.unlink()
        reference.write_bytes(b"x" * (apple.MAX_RESOURCE_BYTES + 1))
        with self.assertRaisesRegex(apple.SourceError, "bounded"):
            apple.source_snapshot(self.developer)
        reference.write_bytes(original)
        source = apple.source_snapshot(self.developer)[0]
        for resource in ("../version.plist", "/etc/passwd", "references/other.md", "references/../example.md"):
            with self.subTest(resource=resource), self.assertRaises(ValueError):
                apple.read(self.developer, apple.SKILLS[0], resource, source["source_sha256"], 0, 100)
        alias = self.root / "Alias.app"
        alias.symlink_to(self.root / "Xcode.app")
        with self.assertRaisesRegex(apple.SourceError, "links"):
            apple.source_snapshot(alias / "Contents/Developer")
        self.version.write_bytes(plistlib.dumps({"CFBundleShortVersionString": "28.0", "ProductBuildVersion": "28A1"}))
        with self.assertRaisesRegex(apple.SourceError, "outside the observed"):
            apple.source_snapshot(self.developer)

    def test_reference_and_xcode_version_changes_fail_before_mixing_content(self):
        source = apple.source_snapshot(self.developer)[0]
        reference = self.resources / (apple.SKILLS[0] + "-ref-example.md.packaged")
        original_identity = apple.file_identity(reference)
        reference.write_text("changed\n")
        with self.assertRaisesRegex(ValueError, "identity changed before read"):
            apple.read_bound(reference, original_identity)
        with self.assertRaisesRegex(apple.SourceError, "identity changed"):
            apple.read(self.developer, apple.SKILLS[0], "references/example.md", source["source_sha256"], 0, 100)
        source = apple.source_snapshot(self.developer)[0]
        self.version.write_bytes(plistlib.dumps({"CFBundleShortVersionString": "27.2", "ProductBuildVersion": "27B53"}))
        with self.assertRaisesRegex(apple.SourceError, "identity changed"):
            apple.read(self.developer, apple.SKILLS[0], "SKILL.md", source["source_sha256"], 0, 100)


if __name__ == "__main__":
    unittest.main()
