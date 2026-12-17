"""在隔离 HOME 内测试固定宿主入口、真实包和原池跨切换续办。"""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from uuid import uuid4

from tests.harness.dispatch import test_plugin_task_pool as pool


def digest(body):
    return hashlib.sha256(body).hexdigest()


class RuntimeRoutingTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="awf-routing-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.fixture = pool.PackagedTaskPoolTest()
        self.fixture.root = self.root
        self.fixed = {}
        self.fixture.plugins = self.fixed.copy()
        self.first = self.candidate("initial")
        self.second = self.candidate("updated")
        self.fixture.plugins.update(self.fixed)
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()

    def candidate(self, label):
        directory = self.root / label
        (directory / "workflow").mkdir(parents=True)
        version = (pool.PACK / "product/PLUGIN_VERSION").read_text().strip()
        artifacts = []
        sources = {}
        read_source = pool.builder.read_source

        def revision(source, relative):
            body = read_source(source, relative)
            if label == "updated" and relative == "plugins/source_pack.py":
                return body + b"\n# runtime revision\n"
            return body

        for host in ("codex", "claude"):
            # 更换真实 helper 字节并重建所有摘要，同一用户目录的七份角色必须仍可使用。
            with mock.patch.object(pool.builder, "read_source", revision):
                files = pool.builder.payload(pool.PACK, host)
            sources[host] = digest(files["sources.json"])
            relative = f"workflow/xy-workflow-{host}-{version}.zip"
            archive = directory / relative
            pool.builder.write_archive(files, archive)
            artifacts.append(dict(path=relative, host=host, version=version, kind="plugin",
                                  product="workflow", sha256=digest(archive.read_bytes())))
            if host not in self.fixed:
                self.fixed[host] = self.root / host
                self.fixed[host].mkdir()
                pool.builder.unpack_archive(archive, self.fixed[host])
        path = directory / "candidate-manifest.json"
        versions = dict.fromkeys(("workflow", "native-config"), version)
        path.write_text(json.dumps(dict(
            schema_version=1, channel="alpha" if "-alpha." in version else "stable",
            status="BUILD_VERIFIED", runtime_verified=False, versions=versions, artifacts=artifacts,
            source=dict(dirty=True, revision="a" * 40, tree_sha256=digest(label.encode())),
            version_sources=dict.fromkeys(versions, "product/PLUGIN_VERSION"), runtime_sources_sha256=sources)))
        return path

    def cli(self, host, name, *args):
        result = subprocess.run([sys.executable, "-IB", self.fixed[host] / "plugins" / name, *args],
                                env=self.fixture.env, cwd=self.fixture.workspace,
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def activate(self, host, manifest):
        sha = digest(manifest.read_bytes())
        state = self.cli(host, "runtime_store.py", "activate", "--manifest", manifest, "--sha256", sha)
        self.assertEqual(sha, state["active"])
        selected = self.fixture.data_root(host) / "runtime" / sha
        self.assertEqual({host}, {entry.name for entry in selected.iterdir() if entry.is_dir()})
        return selected

    def resource(self, host, selected):
        receipt = self.cli(host, "source_pack.py", "resource", "product/WORKFLOW.md")
        self.assertEqual(Path(receipt["path"]), selected / host / "product/WORKFLOW.md")

    def test_switch_and_rollback_with_original_claims(self):
        fixture = self.fixture
        # Claude 已签发但还没签收。Codex 仅完成领取，绑定仍须验证原准备和真实格式的日志。
        claude = fixture.register("claude", "issued", "issued", runnable=True, light=True)
        bound = fixture.creation("claude", fixture.claim("claude", fixture.locate("claude", "issued")), "xy-backend")
        old = fixture.register("codex", "prepared", "prepared", runnable=True)
        flags = fixture.prepare_writer_flags("codex", old)
        prepared = fixture.prepare_writer("codex", flags)
        target = prepared["target"]
        scope = ("--record", old, "--request-id", target["request_id"], "--task-id", target["task_id"])
        claim = fixture.pool("codex", "claim-receipt", *scope)
        first_claude = self.activate("claude", self.first)
        self.assertFalse((fixture.data_root("codex") / "runtime").exists())
        first_codex = self.activate("codex", self.first)
        current = self.activate("codex", self.second)
        self.resource("codex", current)
        self.resource("claude", first_claude)

        self.assertNotEqual((current / "codex/plugins/source_pack.py").read_bytes(),
                            (first_codex / "codex/plugins/source_pack.py").read_bytes())
        roles = list(fixture.codex_roles.glob("*.toml"))
        self.assertEqual(len(roles), 7)
        for role in roles:
            self.assertEqual(role.read_bytes(), (current / "codex/native-agent-templates/codex" / role.name).read_bytes())

        credential = bound["delivery_credential"]
        original = self.fixed["claude"] / "roles/xy-backend.md"
        body = original.read_bytes()
        before = pool.digest(claude)
        original.write_bytes(body + b"changed")
        refused = fixture.invoke("claude", pool.POOL, "task-read", "--root", fixture.project,
                                 "--pm-id", fixture.pm_ids["claude"], "--agent-id", bound["agent_ref"]["agent_id"],
                                 "--request-id", "issued", "--task-id", bound["target"]["task_id"],
                                 credential=credential, code=2)
        self.assertEqual(refused["status"], "blocked")
        self.assertEqual(pool.digest(claude), before)
        original.write_bytes(body)
        received = fixture.writer_call(bound, credential, "task-read")
        self.assertEqual(received["source_root"], str(self.fixed["claude"]))
        fixture.verify_writer(bound, credential, received)

        # 原生日志夹具仅重定向账户目录，按实际生效包执行 host-event。
        fixture.plugins["codex"] = current / "codex"
        recovered = fixture.prepare_writer("codex", flags, "--recover")
        self.assertEqual(prepared["task_pack"], recovered["task_pack"])
        created = fixture.creation("codex", claim, "xy-backend")
        self.assertEqual(created["delivery_status"], "issued")
        accepted = fixture.writer_call(created, None, "task-read")
        self.assertEqual(accepted["source_root"], str(self.fixed["codex"]))
        proof, message = fixture.verify_writer(created, None, accepted)
        fixture.publish_writer(created, proof, message)

        # 后续仍从同一个安装入口登记新请求；回滚后新领取也能继续按它的原来源签收。
        updated_claude = self.activate("claude", self.second)
        fresh = fixture.register("claude", "fresh", "fresh", light=True)
        sha = pool.digest(updated_claude / "claude/sources.json")
        prepared = fixture.prepare_writer("claude", fixture.prepare_writer_flags("claude", fresh, source_sha=sha))
        self.assertEqual(prepared["status"], "prepared")
        # 另一 PM 仅完成分步领取，回滚前没有准备证明、原生绑定或已签发授权。
        previous_pm = fixture.pm_ids["claude"]
        fixture.pm_ids["claude"] = "claude:" + str(uuid4())
        pending = fixture.register("claude", "stepwise", "stepwise", light=True)
        held = fixture.claim("claude", fixture.locate("claude", "stepwise"))
        self.assertNotIn("dispatch_marker", held)
        before = pool.digest(pending)
        self.cli("codex", "runtime_store.py", "rollback")
        self.resource("codex", first_codex)
        self.resource("claude", updated_claude)
        self.cli("claude", "runtime_store.py", "rollback")
        self.resource("claude", first_claude)
        self.resource("codex", first_codex)
        self.assertFalse((fixture.workspace / ".xy-workflow/runtime").exists())
        role = updated_claude / "claude/roles/xy-backend.md"
        body = role.read_bytes()
        role.write_bytes(body + b"changed")
        fields = ("--root", fixture.project, "--pm-id", fixture.pm_ids["claude"],
                  "--claim-sha256", held["previous_sha256"], "--record", pending,
                  "--request-id", "stepwise", "--task-id", held["target"]["task_id"])
        # 未提交原生日志的 creation 查询以状态字段报告阻断，查询本身仍正常返回。
        denied = fixture.invoke("claude", pool.POOL, "host-event", "creation", *fields)
        self.assertEqual(denied["status"], "blocked")
        self.assertEqual(before, pool.digest(pending))
        self.assertTrue(fixture.locate("claude", "stepwise")["active"])
        role.write_bytes(body)
        fixture.plugins["claude"] = first_claude / "claude"
        resumed = fixture.creation("claude", held, "xy-backend")
        fixture.plugins["claude"] = self.fixed["claude"]
        received = fixture.writer_call(resumed, resumed["delivery_credential"], "task-read")
        self.assertEqual((received["source_root"], received["source_sha256"]), (str(updated_claude / "claude"), sha))
        fixture.pm_ids["claude"] = previous_pm
        self.assertEqual(fixture.locate("claude", "fresh")["state"], "RUNNING")
