"""双端离线包的非写入任务派发、占用恢复和组件身份。"""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from uuid import uuid4

from tests.packaging.test_plugin_delivery import PACK, builder, isolated_environment
from tests.packaging.test_workflow_integration import package_helper


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class LifecycleIntegrationTest(unittest.TestCase):
    def test_projection_and_preparation(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory).resolve()
            # 受管验证将原包直接交给本次专属产物目录，普通 unittest 仅使用临时目录。
            archives = Path(os.environ.get("AWF_VERIFICATION_ARTIFACT_DIR", work))
            result = subprocess.run(
                ["bash", PACK / "lib/python_runtime.sh", "-B", "-X", "utf8",
                 PACK / "packaging/build_agent_config.py", "--output-dir", archives],
                cwd=work, text=True, capture_output=True, timeout=30)
            self.assertEqual(0, result.returncode, result.stderr)
            component = Path(json.loads(result.stdout)["artifact"])
            component_sha = digest(component)
            print(component.name, component_sha, flush=True)
            version, _ = builder.read_plugin_version(PACK)
            for host in ("codex", "claude"):
                with self.subTest(host=host):
                    archive = builder.build(PACK, archives, host)
                    print(archive.name, digest(archive), flush=True)
                    plugin = work / host
                    builder.unpack_archive(archive, plugin)
                    sources = json.loads((plugin / "sources.json").read_bytes())
                    self.assertFalse(sources["runtime_verified"])
                    self.assertEqual(version, sources["plugin_version"])
                    descriptor = json.loads((plugin / "plugins/maintenance/component.json").read_bytes())
                    self.assertEqual(version, descriptor["version"])
                    self.assertEqual(component.name, descriptor["artifact"]["name"])
                    self.assertEqual(component_sha, descriptor["artifact"]["sha256"])
                    self.check_audit(host, plugin, work)

    def check_audit(self, host, plugin, work):
        project = work / (host + "-project")
        project.mkdir()
        home = work / (host + "-home")
        env = isolated_environment(home)
        state = home / "state"
        state.mkdir(mode=0o700)
        env.update(AWF_TASK_POOL_STATE_HOME=str(state), TMPDIR=str(home))
        adapter = ".awf/project.yaml"
        applied = package_helper(self, plugin, project, env, "plugins/project_context.py",
                                 "apply", "--adapter", adapter)
        self.assertTrue(applied["created"])
        config = (project / adapter).read_text(encoding="utf-8")
        self.assertNotRegex(config, r"(?m)^\s*(?:max_concurrent_subagents|max_parallel_writers):")
        # 直接消费随包派发示例，核对 PM 取得的合同、模板和 helper 在独立目录能配合使用。
        dispatch = (plugin / "skills/xy-workflow/references/dispatch.md").read_text(encoding="utf-8")
        section = dispatch.split("#### Standalone read-only audit original", 1)[1]
        example = section.split("```json", 1)[1].split("```", 1)[0]
        rules = plugin / "platforms/shared/skills/xy-code-standards/references/rules.md"
        source = json.loads(example.replace("<rules-sha256>", digest(rules)))
        task = source["task"]
        task["controlled_document_access"]["adapter"] = adapter
        task["input_contracts"] = ["Audit the isolated project adapter only"]
        original = project / "audit.json"
        original.write_text(json.dumps(source), encoding="utf-8")
        before = digest(original)
        selector = "xy-workflow:xy-qa" if host == "claude" else "xy-qa"
        definition = []
        if host == "codex":
            # 沿用项目原有的角色目录夹具，只读候选模板，不向真实用户目录写角色。
            definition = ["--role-definition", work / "codex-user-agents/xy-qa.toml"]
        target = ["--root", project, "--pm-id", f"{host}:{uuid4()}", "--record", original,
                  "--request-id", task["request_id"], "--task-id", task["id"]]

        def prepare(*options, expected=0):
            return package_helper(
                self, plugin, project, env, "lib/task_pool_cli.py", "prepare-agent", *target,
                "--expect-sha256", before, "--role", task["role"], "--selector", selector,
                "--sources-sha256", digest(plugin / "sources.json"), "--native-access", "available",
                *definition, *options, expected=expected, native_home=home)

        # 只给当前观察。宿主无余量不可越过准入，出现一个可用名额也无需另填项目配额。
        denied = prepare("--register", "--host-available-subagents", "0", expected=2)
        self.assertEqual("claim", denied["phase"], denied)
        self.assertNotIn("native_arguments", denied)
        self.assertEqual(before, digest(original))
        prepared = prepare("--host-available-subagents", "1")
        self.assertEqual("invoke_native_once", prepared["next_action"])
        self.assertEqual(digest(original), prepared["record_sha256"])
        pack = json.loads(Path(prepared["task_pack"]["path"]).read_bytes())
        self.assertEqual("read_only", pack["task"]["task_type"])
        self.assertNotIn("agent_ref", pack["task"])
        native = prepared["native_arguments"]
        if host == "codex":
            self.assertEqual((selector, "none"), (native["agent_type"], native["fork_turns"]))
            self.assertEqual(prepared["startup_acknowledgment"], native["message"].partition("\n")[2])
        else:
            self.assertEqual((selector, prepared["dispatch_marker"]), (native["subagent_type"], native["description"]))
        recovered = prepare("--recover", "--host-available-subagents", "0")
        self.assertEqual({**prepared, "next_action": "verify_original_native_call"}, recovered)
        self.assertEqual(digest(original), prepared["record_sha256"])
        print(host, "read-only admission, zero capacity refusal and original claim recovery OK", flush=True)
