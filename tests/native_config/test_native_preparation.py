"""原生准备的真实隔离文件事务：不读取或改写运行者的宿主配置。"""

from __future__ import annotations

from dataclasses import replace
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import time
import tomllib
import unittest
from unittest import mock

from native_config import preparation, storage
from native_config.contracts import ConfigError, ConflictError
from native_config.server import configuration_identity
from native_config.service import ModelService, _Plan


TEST_NAMES = ("xy-web", "xy-desktop", "xy-backend", "xy-apple", "xy-android", "xy-uiux", "xy-qa")


def make_source(root, names=TEST_NAMES, *, version="3.0.4", role_body="角色正文", managed=False):
    """最小真实双摘要源包；测试修改后须显式重签，避免绕过完整性检查。"""
    root.mkdir(parents=True)
    files = {"roles/source.md": b"canonical role\n", "product/ROLES.yaml": b"roles: canonical\n",
             "platforms/codex/WORKER_CONSTRAINTS.md": b"constraints\n", "plugins/codex/native-agent-context.md": b"context\n",
             ".codex-plugin/plugin.json": json.dumps({"name": "xy-workflow", "version": version}).encode()}
    if managed:
        files["plugins/codex/native-agent-context.md"] = (
            "Codex managed role bootstrap v1: __XY_WORKFLOW_CODEX_ROLE__\n" + role_body).encode()
    entries, projections = [], {}
    dependencies = {name: hashlib.sha256(files[name]).hexdigest() for name in
                    ("product/ROLES.yaml", "platforms/codex/WORKER_CONSTRAINTS.md", "plugins/codex/native-agent-context.md")}
    for name in names:
        files["roles/" + name + ".md"] = b"canonical role\n"
        instructions = (files["plugins/codex/native-agent-context.md"].decode().replace("__XY_WORKFLOW_CODEX_ROLE__", name)
                        if managed else "资源绝对根是：" + preparation.PLACEHOLDER + "\n" + role_body)
        document = {"name": name, "description": "角色 " + name, "developer_instructions": instructions}
        body = ("\n".join(key + " = " + json.dumps(value, ensure_ascii=False) for key, value in document.items()) + "\n").encode()
        relative = "native-agent-templates/codex/" + name + ".toml"
        files[relative] = body
        entries.append({"name": name, "description": document["description"], "path": relative,
                        "sha256": hashlib.sha256(body).hexdigest()})
        projections[relative] = {"source": "roles/" + name + ".md", "transform": "codex-managed-role-bootstrap-v1" if managed else "codex-native-template-v1",
                                 "adapter": "plugins/codex/native-agent-context.md", "dependencies": dependencies,
                                 "source_sha256": hashlib.sha256(files["roles/" + name + ".md"]).hexdigest(),
                                 "projection_sha256": hashlib.sha256(body).hexdigest()}
    files[preparation.INDEX] = json.dumps({"schema_version": 1, "product": "xy-workflow", "host": "codex",
                                           "version": version, "templates": entries}).encode()
    canonical = {key: hashlib.sha256(value).hexdigest() for key, value in files.items()
                 if not key.startswith("native-agent-templates/") and key != ".codex-plugin/plugin.json"}
    projections[preparation.INDEX] = {"source": "product/ROLES.yaml", "transform": "codex-native-template-index-v1",
                                      "source_sha256": canonical["product/ROLES.yaml"],
                                      "projection_sha256": hashlib.sha256(files[preparation.INDEX]).hexdigest(),
                                      "dependencies": {entry["path"]: entry["sha256"] for entry in entries}}
    files["workflow-sources.json"] = json.dumps({"schema_version": 1, "files": canonical}).encode()
    files["sources.json"] = json.dumps({"schema_version": 1, "plugin_name": "xy-workflow", "plugin_version": version,
                                        "host": "codex", "product": "workflow-core",
                                        "source_files": canonical, "projections": projections,
                                        "payload_sha256": {key: hashlib.sha256(value).hexdigest() for key, value in files.items()}}).encode()
    for relative, body in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    return root


class NativePreparationTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name).resolve()
        self.source = make_source(self.root / 'plugin "quoted"')
        self.home = self.root / "isolated-home"
        self.project = self.root / "project"
        self.project.mkdir()
        self.service = ModelService(self.root / "data", home=self.home, preparation_source=self.source)

    def tearDown(self):
        self.temporary.cleanup()

    def context(self, project=False):
        return self.service.context("codex", "project" if project else "global", str(self.project) if project else None)

    def test_recovery_command_reopens_same_source_bound_service(self):
        from native_config.cli import parser
        command = self.context(project=True)["workflow_activation"]["recovery"]["open_command"]
        # 用真正的 CLI 参数解析器重建实例，覆盖带引号的路径与来源修订共同参与身份的情况。
        args = parser().parse_args(shlex.split(command)[2:])
        recovered = ModelService(args.data_dir, args.home, preparation_source=args.preparation_source)
        self.assertEqual(configuration_identity(recovered), configuration_identity(self.service))
        self.assertEqual(args.project, str(self.project))

    def plan(self, service=None, project=None):
        """构造内部未发布计划，以真实来源和清单测试既有 guard 的并发拒绝。"""
        service = service or self.service
        state = service._capture("codex", "project" if project is not None else "global", project)
        return _Plan(state, preparation.missing_plan(state.preparation, state, service.host_roots["codex"]),
                     time.monotonic(), "native_preparation")

    def test_first_creation_native_edit_and_second_open_preserves_bytes_and_mtime(self):
        context = self.context()
        self.assertEqual(context["roles"], [])
        self.assertNotIn("native_preparation", context)
        self.assertFalse(self.home.exists())
        receipt = self.service.prepare_missing_builtins()
        self.assertEqual(receipt["created"], 7)
        context = self.context()
        self.assertEqual({row["name"] for row in context["roles"]}, set(TEST_NAMES))
        for row in context["roles"]:
            self.assertEqual(row["overrides"], {})
            document = tomllib.loads(Path(row["source_path"]).read_text())
            self.assertEqual(set(document), {"name", "description", "developer_instructions"})
            self.assertIn(str(self.source), document["developer_instructions"])
        agent = context["roles"][0]
        edit = self.service.preview({"host": "codex", "revision": context["revision"],
                                     "edits": {agent["role"]: {"model": "gpt-test", "effort": "high"}}})
        self.assertTrue(self.service.apply(edit["preview_id"])["saved"])
        before = {path: (hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns)
                  for path in (self.home / ".codex/agents").glob("*.toml")}
        with mock.patch.object(storage, "write_batch", side_effect=AssertionError("幂等补齐不应进入写事务")):
            self.assertEqual(self.service.prepare_missing_builtins()["status"], "unchanged")
        self.assertEqual(before, {path: (hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns)
                                  for path in before})
        self.assertEqual(tomllib.loads(Path(agent["source_path"]).read_text())["model"], "gpt-test")

    def test_project_same_name_definition_does_not_replace_managed_user_definition(self):
        project_agent = self.project / ".codex/agents/xy-web.toml"
        project_agent.parent.mkdir(parents=True)
        project_agent.write_text('name="xy-web"\ndescription="project"\ndeveloper_instructions="project body"\nmodel="project-model"\n')
        before = project_agent.read_bytes(), project_agent.stat().st_mtime_ns
        receipt = self.service.prepare_missing_builtins(project=self.project)
        self.assertEqual((receipt["created"], receipt["project_provided"], receipt["preserved"]), (7, 0, 0))
        self.assertEqual(receipt["project_role_conflicts"], {"xy-web": [str(project_agent)]})
        context = self.context(project=True)
        same = {row["origin"]: row for row in context["roles"] if row["name"] == "xy-web"}
        self.assertEqual(set(same), {"user", "project"})
        self.assertEqual({role["definition_status"] for role in same.values()}, {"ambiguous"})
        self.assertEqual(same["project"]["overrides"]["model"], "project-model")
        self.assertTrue((self.home / ".codex/agents/xy-web.toml").is_file())
        with mock.patch.object(storage, "write_batch", side_effect=AssertionError("已有用户级定义不应重复写入")):
            second = self.service.prepare_missing_builtins(project=self.project)
        self.assertEqual((second["created"], second["project_provided"], second["preserved"]), (0, 0, 7))
        self.assertEqual(second["project_role_conflicts"], receipt["project_role_conflicts"])
        self.assertEqual(before, (project_agent.read_bytes(), project_agent.stat().st_mtime_ns))
        self.assertEqual(len(list(project_agent.parent.glob("*.toml"))), 1)

    def test_project_scope_never_writes_a_shared_user_role_directory(self):
        self.home.mkdir()
        with self.assertRaisesRegex(ValueError, "用户与项目共用原生角色目录"):
            self.service.prepare_missing_builtins(project=self.home)
        self.assertFalse((self.home / ".codex/agents").exists())

        old = make_source(self.root / "3.0.6", version="3.0.6")
        ModelService(self.root / "data", home=self.home, preparation_source=old).prepare_missing_builtins()
        user_role = self.home / ".codex/agents/xy-web.toml"
        before = user_role.read_bytes()
        self.assertIn("xy-web", self.service.rebind_builtins()["roles"])
        preview = self.service.rebind_builtins(self.home)
        self.assertEqual(preview["roles"], [])
        row = next(row for row in preview["inspection"]["definitions"] if row["role"] == "xy-web")
        self.assertEqual((row["reason"], row["project_definitions"]), ("project_definition", [str(user_role)]))
        self.assertEqual(self.service.rebind_builtins(self.home, confirm=preview["revision"])["status"], "unchanged")
        self.assertEqual(user_role.read_bytes(), before)

    def test_many_project_conflicts_fit_public_receipts_and_report_omissions(self):
        agents = self.project / ".codex/agents"
        agents.mkdir(parents=True)
        for index in range(300):
            filename = f"{index:03d}-" + "long-path-" * 22 + ".toml"
            (agents / filename).write_text('name="xy-web"\ndescription="legacy"\ndeveloper_instructions="legacy"\n')

        opening = self.service.prepare_missing_builtins(project=self.project)
        rebind = self.service.rebind_builtins(self.project)
        row = next(row for row in rebind["inspection"]["definitions"] if row["role"] == "xy-web")
        self.assertEqual(row["reason"], "current_definition")
        listed = opening["project_role_conflicts"]["xy-web"]
        self.assertEqual(row["project_definitions"], listed)
        omitted = opening["project_role_conflicts_omitted"]["xy-web"]
        self.assertEqual(row["project_definitions_omitted"], omitted)
        self.assertEqual(len(listed) + omitted, 300)
        self.assertLess(len(json.dumps(opening)), 64 * 1024)
        self.assertLess(len(json.dumps(rebind)), 64 * 1024)

    def test_project_name_addition_or_removal_invalidates_same_plan(self):
        project_agent = self.project / ".codex/agents/xy-web.toml"
        project_agent.parent.mkdir(parents=True)
        body = 'name="xy-web"\ndescription="project"\ndeveloper_instructions="keep"\n'
        for change in ("addition", "removal"):
            with self.subTest(change=change):
                if change == "removal":
                    project_agent.write_text(body)
                plan = self.plan(project=self.project)
                if change == "addition":
                    project_agent.write_text(body)
                else:
                    project_agent.unlink()
                with self.assertRaises(ConflictError):
                    self.service._apply_plan(plan)
                self.assertFalse(self.home.exists(), "项目同名变化必须在任何用户目录创建前拒绝")
                if project_agent.exists():
                    project_agent.unlink()

    def test_project_name_race_after_user_directory_creation_is_rejected(self):
        project_agent = self.project / ".codex/agents/xy-web.toml"
        project_agent.parent.mkdir(parents=True)
        original = storage._rename_directory_exclusive

        def race(parent, source, destination):
            original(parent, source, destination)
            if destination == "agents":
                project_agent.write_text('name="xy-web"\ndescription="project"\ndeveloper_instructions="keep"\n')

        with mock.patch.object(storage, "_rename_directory_exclusive", side_effect=race):
            with self.assertRaises(ConflictError):
                self.service.prepare_missing_builtins(project=self.project)
        self.assertFalse((self.home / ".codex/agents/xy-web.toml").exists())
        self.assertEqual(list((self.home / ".codex/agents").glob("*.toml")), [])
        self.assertTrue(project_agent.is_file())

    def test_same_name_elsewhere_and_occupied_target_are_preserved_across_source_upgrade(self):
        parent = self.home / ".codex/agents"
        parent.mkdir(parents=True)
        custom = parent / "custom.toml"
        custom.write_text('name="xy-web"\ndescription="existing"\ndeveloper_instructions="keep"\nmodel="saved"\nmodel_reasoning_effort="high"\n')
        occupied = parent / "xy-backend.toml"
        occupied.write_text('name="other"\ndescription="existing"\ndeveloper_instructions="keep"\n')
        before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in (custom, occupied)}
        self.assertEqual(self.service.prepare_missing_builtins()["created"], 5)
        source2 = make_source(self.root / "next-plugin")
        next_service = ModelService(self.root / "data", home=self.home, preparation_source=source2)
        with mock.patch.object(storage, "write_batch", side_effect=AssertionError("来源升级不能重写现有定义")):
            self.assertEqual(next_service.prepare_missing_builtins()["status"], "unchanged")
        self.assertEqual(before, {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in before})
        self.assertFalse((parent / "xy-web.toml").exists())

    def test_cli_rebind_removed_cache_stale_confirmation_and_byte_preservation(self):
        old = make_source(self.root / "3.0.6", version="3.0.6")
        previous = ModelService(self.root / "data", home=self.home, preparation_source=old)
        previous.prepare_missing_builtins()
        shutil.rmtree(old)
        parent = self.home / ".codex/agents"
        own = parent / "xy-backend.toml"
        extras = ('model = "personal" # 保留\nmodel_reasoning_effort = "high"\n'
                  '[extras]\nnotes = """\ndeveloper_instructions = "保留"\n"""\n'
                  + 'old = ' + json.dumps(str(old)) + '\n').encode()
        own.write_bytes(own.read_bytes() + extras)
        # 伪造文字仍保留正确的来源行和创建标记，完整旧模板摘要必须能区分。
        custom = parent / "xy-qa.toml"
        custom.write_bytes(custom.read_bytes().replace("角色正文".encode(), "私人正文".encode()))
        project_agent = self.project / ".codex/agents/xy-web.toml"
        project_agent.parent.mkdir(parents=True)
        project_agent.write_bytes((parent / "xy-web.toml").read_bytes())
        protected = {path: path.read_bytes() for path in (custom, project_agent)}
        before = {path: path.read_bytes() for path in parent.glob("*.toml")}
        script = Path(__file__).resolve().parents[2] / "scripts/agent_config.sh"
        command = ["bash", str(script), "rebind", "--host", "codex", "--home", str(self.home),
                   "--project", str(self.project), "--data-dir", str(self.root / "data"),
                   "--preparation-source", str(self.source)]

        def run(*flags, expected=0):
            result = subprocess.run(command + list(flags), capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
            return json.loads(result.stdout)

        preview = run()["native_rebind"]
        self.assertEqual(set(preview["roles"]), set(TEST_NAMES) - {"xy-qa"})
        evidence = {role["role"]: role for role in preview["inspection"]["definitions"]}
        self.assertEqual(evidence["xy-web"]["project_definitions"], [str(project_agent)])
        self.assertEqual(before, {path: path.read_bytes() for path in before})
        self.assertFalse((self.root / "data").exists())
        own.write_bytes(own.read_bytes() + b"# concurrent\n")
        rejected = run("--confirm", preview["revision"], expected=1)
        self.assertEqual(rejected["code"], "native_rebind_conflict")
        self.assertIn(str(old), tomllib.loads(own.read_text())["developer_instructions"])
        fresh = run()["native_rebind"]
        self.assertEqual(run("--confirm", fresh["revision"])["native_rebind"]["status"], "applied")
        self.assertIn(str(self.source), tomllib.loads(own.read_text())["developer_instructions"])
        self.assertIn(str(self.source), tomllib.loads((parent / "xy-web.toml").read_text())["developer_instructions"])
        self.assertTrue(own.read_bytes().endswith(extras + b"# concurrent\n"))
        self.assertEqual(protected, {path: path.read_bytes() for path in protected})
        self.assertEqual(run()["native_rebind"]["roles"], [])

    def test_doctor_and_rebind_preview_report_same_static_role_eligibility_without_writes(self):
        old = make_source(self.root / "3.0.6", version="3.0.6")
        ModelService(self.root / "data", home=self.home, preparation_source=old).prepare_missing_builtins()
        shutil.rmtree(old)
        agents = self.home / ".codex/agents"
        (agents / "xy-qa.toml").write_bytes((agents / "xy-qa.toml").read_bytes().replace(
            "角色正文".encode(), "私人正文".encode()))
        (agents / "xy-android.toml").chmod(0o400)
        (agents / "xy-desktop.toml").write_bytes(next(item.body for item in preparation.load(self.source).candidates
                                                    if item.name == "xy-desktop"))
        (agents / "xy-uiux.toml").unlink()
        (agents / "xy-web.toml").unlink()
        for name in ("first-uiux", "second-uiux"):
            (agents / f"{name}.toml").write_text(
                'name="xy-uiux"\ndescription="user role"\ndeveloper_instructions="user body"\n')
        project_agents = self.project / ".codex/agents"
        project_agents.mkdir(parents=True)
        for name in ("xy-web", "xy-apple", "xy-desktop"):
            (project_agents / f"{name}.toml").write_text(
                f'name="{name}"\ndescription="项目角色"\ndeveloper_instructions="保留项目角色"\n')
        # 独立组件的外部显式来源只作静态数据，旧路径或自报摘要不授予执行候选代码的权力。
        marker = self.root / "must-not-execute"
        untrusted = self.source / "plugins/source_pack.py"
        untrusted.parent.mkdir(exist_ok=True)
        untrusted.write_text(f'from pathlib import Path\nPath({str(marker)!r}).touch()\n')

        def files():
            return {path: (path.read_bytes(), path.stat().st_mtime_ns, path.stat().st_mode)
                    for tree in (agents, project_agents) for path in tree.glob("*.toml")}

        before = files()
        from native_config.commands import execute
        options = {"home": self.home, "preparation_source": self.source}
        doctor, code = execute("doctor", self.root / "data", "codex", str(self.project), **options)
        self.assertEqual(0, code, doctor)
        inspection = doctor["native_role_upgrade"]
        self.assertEqual(hashlib.sha256((self.source / "sources.json").read_bytes()).hexdigest(),
                         inspection["package_sha256"])
        self.assertFalse(inspection["runtime_verified"])
        rows = {row["role"]: row for row in inspection["definitions"]}
        self.assertEqual({
            "xy-web": "missing_definition", "xy-desktop": "current_definition",
            "xy-backend": "rebind_available", "xy-apple": "rebind_available",
            "xy-android": "read_only_definition", "xy-uiux": "ambiguous_definition",
            "xy-qa": "unknown_managed_template",
        }, {role: row["reason"] for role, row in rows.items()})
        self.assertEqual(rows["xy-web"]["project_definitions"], [str(project_agents / "xy-web.toml")])
        self.assertEqual(rows["xy-apple"]["project_definitions"], [str(project_agents / "xy-apple.toml")])
        self.assertEqual(rows["xy-desktop"]["project_definitions"], [str(project_agents / "xy-desktop.toml")])
        self.assertEqual(("3.0.6", "missing"), (rows["xy-backend"]["previous_version"],
                                              rows["xy-backend"]["previous_source"]))
        preview, code = execute("rebind", self.root / "data", "codex", str(self.project), **options)
        self.assertEqual(0, code, preview)
        self.assertEqual({"xy-backend", "xy-apple"}, set(preview["native_rebind"]["roles"]))
        self.assertEqual(inspection, preview["native_rebind"]["inspection"])
        self.assertEqual(before, files())
        self.assertFalse(marker.exists())
        self.assertFalse((self.root / "data").exists())

    def test_changed_release_template_requires_independent_historical_digest(self):
        old = make_source(self.root / "3.0.6", ("xy-uiux",), version="3.0.6", role_body="旧版规范正文")
        previous = ModelService(self.root / "data", home=self.home, preparation_source=old)
        previous.prepare_missing_builtins()
        template_sha = hashlib.sha256((old / "native-agent-templates/codex/xy-uiux.toml").read_bytes()).hexdigest()
        shutil.rmtree(old)
        target = self.home / ".codex/agents/xy-uiux.toml"
        # 夹具中的旧版与当前模板内容不同，实际发行表也不会认证测试夹具。
        self.assertEqual(self.service.rebind_builtins()["roles"], [])
        with mock.patch.dict(preparation._RELEASE_TEMPLATES, {"3.0.6": {"xy-uiux": template_sha}}):
            preview = self.service.rebind_builtins()
            self.assertEqual(preview["roles"], ["xy-uiux"])
            self.service.rebind_builtins(confirm=preview["revision"])
        self.assertEqual(tomllib.loads(target.read_text())["developer_instructions"],
                         "资源绝对根是：" + str(self.source) + "\n角色正文")

    def test_quoted_managed_toml_key_is_diagnosed_and_preserved(self):
        from native_config.commands import execute

        old = make_source(self.root / "3.0.3", ("xy-backend", "xy-qa"), version="3.0.3")
        ModelService(self.root / "data", home=self.home, preparation_source=old).prepare_missing_builtins()
        shutil.rmtree(old)
        role = self.home / ".codex/agents/xy-backend.toml"
        original = role.read_bytes()
        quoted = original.replace(b'developer_instructions = ', b'"developer_instructions" = ', 1)
        self.assertNotEqual(quoted, original)
        self.assertEqual(tomllib.loads(original.decode()), tomllib.loads(quoted.decode()))
        role.write_bytes(quoted)
        edited = role.with_name("xy-qa.toml")
        edited.write_bytes(edited.read_bytes().replace("角色正文".encode(), "用户修改".encode()))
        before = {path: path.read_bytes() for path in (role, edited)}

        def inspect(action, **kwargs):
            result, code = execute(action, self.root / "data", home=self.home,
                                   preparation_source=self.source, **kwargs)
            self.assertEqual(0, code, result)
            return result

        diagnosis = inspect("doctor")["native_role_upgrade"]
        preview = inspect("rebind")["native_rebind"]
        self.assertEqual(diagnosis, preview["inspection"])
        self.assertEqual([], preview["roles"])
        facts = {item["role"]: item for item in diagnosis["definitions"]}
        self.assertEqual(facts["xy-backend"], {"role": "xy-backend", "reason": "definition_format_unsupported",
                                             "previous_source": "missing", "previous_version": "3.0.3"})
        self.assertEqual("unknown_managed_template", facts["xy-qa"]["reason"])
        self.assertEqual("missing_definition", facts["xy-web"]["reason"])
        self.assertEqual("unchanged", inspect("rebind", confirm=preview["revision"])["state"])
        self.assertEqual(before, {path: path.read_bytes() for path in before})

    def register_codex_local_candidate(self, source):
        market = self.root / "registered-local-market"
        declaration = market / ".agents/plugins/marketplace.json"
        declaration.parent.mkdir(parents=True)
        declaration.write_text(json.dumps({"name": "xy-workflow-local", "plugins": [
            {"name": "xy-workflow", "source": {"source": "local", "path": "./plugins/xy-workflow"}}]}))
        registered = market / "plugins/xy-workflow"
        shutil.copytree(source, registered)
        config = self.home / ".codex/config.toml"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text('[marketplaces.xy-workflow-local]\nsource_type = "local"\nsource = '
                          + json.dumps(str(market)) + '\n[plugins."xy-workflow@xy-workflow-local"]\nenabled = true\n')
        return config, registered / ".codex-plugin/plugin.json"

    def test_registered_local_rebind_requires_matching_verified_provenance(self):
        name = "xy-backend"
        cache = self.home / ".codex/plugins/cache"
        candidate = make_source(cache / "xy-workflow-local/xy-workflow/3.1.6", (name,), version="3.1.6")
        alternate = make_source(self.root / "alternate", (name,), version="3.1.6", role_body="另一个候选正文")
        _, manifest = self.register_codex_local_candidate(alternate)
        registered = manifest.parent.parent
        self.assertEqual(manifest.read_bytes(), (candidate / ".codex-plugin/plugin.json").read_bytes())
        service = ModelService(self.root / "data", home=self.home, preparation_source=candidate)

        def observe():
            state = service._capture("codex")
            return preparation.registered_local_rebind(state.preparation, state.activation, self.home / ".codex")

        self.assertIsNotNone(preparation.capture(registered))
        self.assertIsNone(observe())
        shutil.copytree(candidate, registered, dirs_exist_ok=True)
        matched = observe()
        self.assertIsNotNone(matched)
        self.assertEqual(matched.stable_family, cache / "xy-workflow/xy-workflow")
        self.assertTrue(matched.allows(matched.stable_family / "3.1.4"))
        self.assertTrue(matched.allows(matched.stable_family / "3.1.5"))
        self.assertFalse(matched.allows(matched.stable_family / "3.1.3"))

        descriptor = registered / "sources.json"
        original = descriptor.read_bytes()
        descriptor.write_bytes(original + b"\n")
        # 仍是有效的双摘要源，但发行描述字节已经变化。
        self.assertIsNotNone(preparation.capture(registered))
        self.assertIsNone(observe())
        descriptor.unlink()
        self.assertIsNone(observe())
        descriptor.write_bytes(b"{")
        self.assertIsNone(observe())
        descriptor.write_bytes(original)
        self.assertIsNotNone(observe())
        template = registered / f"native-agent-templates/codex/{name}.toml"
        template.write_bytes(template.read_bytes() + b"\n")
        self.assertIsNone(observe(), "仍与缓存同摘要的发行描述不能掩盖实际模板被替换")

    def test_rebind_released_stable_roles_to_registered_local_candidate(self):
        cache = self.home / ".codex/plugins/cache"
        old = make_source(cache / "xy-workflow/xy-workflow/3.1.4", version="3.1.4", role_body="旧版规范正文")
        next_source = make_source(cache / "xy-workflow-local/xy-workflow/3.1.6", version="3.1.6")
        historical = {name: hashlib.sha256((old / f"native-agent-templates/codex/{name}.toml").read_bytes()).hexdigest()
                      for name in TEST_NAMES}
        ModelService(self.root / "data", home=self.home, preparation_source=old).prepare_missing_builtins()
        shutil.rmtree(old)
        _, registered_manifest = self.register_codex_local_candidate(next_source)

        agents = self.home / ".codex/agents"
        own = agents / "xy-backend.toml"
        extras = b'model = "personal" # preserve\nmodel_reasoning_effort = "high"\n[extras]\nnotes = "keep"\n'
        own.write_bytes(own.read_bytes() + extras)
        custom = agents / "xy-qa.toml"
        custom.write_bytes(custom.read_bytes().replace("旧版规范正文".encode(), "私人正文".encode()))
        protected = agents / "xy-android.toml"
        protected.chmod(0o400)
        project_agent = self.project / ".codex/agents/xy-web.toml"
        project_agent.parent.mkdir(parents=True)
        project_agent.write_bytes((agents / project_agent.name).read_bytes())
        unrelated = agents / "custom.toml"
        unrelated.write_text('name="custom"\ndescription="project custom role"\ndeveloper_instructions="keep"\n')
        before = {path: path.read_bytes() for path in (*agents.glob("*.toml"), project_agent)}
        service = ModelService(self.root / "data", home=self.home, preparation_source=next_source)

        with mock.patch.dict(preparation._RELEASE_TEMPLATES, {"3.1.5": historical}):
            preview = service.rebind_builtins(self.project)
            selected = set(TEST_NAMES) - {"xy-android", "xy-qa"}
            self.assertEqual(set(preview["roles"]), selected)
            facts = {row["role"]: row for row in preview["inspection"]["definitions"]}
            self.assertEqual(facts["xy-backend"], {"role": "xy-backend", "reason": "rebind_available",
                                               "previous_source": "missing", "previous_version": "3.1.4"})
            self.assertEqual(facts["xy-qa"]["reason"], "unknown_managed_template")
            self.assertEqual(facts["xy-android"]["reason"], "read_only_definition")
            self.assertEqual(facts["xy-web"]["reason"], "rebind_available")
            self.assertEqual(facts["xy-web"]["project_definitions"], [str(project_agent)])
            self.assertEqual(before, {path: path.read_bytes() for path in before})
            registered_manifest.write_bytes(registered_manifest.read_bytes() + b"\n")
            with self.assertRaises(ConflictError):
                service.rebind_builtins(self.project, confirm=preview["revision"])
            self.assertEqual(before, {path: path.read_bytes() for path in before})
            registered_manifest.write_bytes((next_source / ".codex-plugin/plugin.json").read_bytes())
            fresh = service.rebind_builtins(self.project)
            self.assertEqual(service.rebind_builtins(self.project, confirm=fresh["revision"])["status"], "applied")
            self.assertEqual(service.rebind_builtins(self.project)["roles"], [])

        self.assertTrue(own.read_bytes().endswith(extras))
        for name in selected:
            body = tomllib.loads((agents / f"{name}.toml").read_text())
            self.assertEqual(body["developer_instructions"], f"资源绝对根是：{next_source}\n角色正文")
        for path in (custom, protected, unrelated, project_agent):
            self.assertEqual(path.read_bytes(), before[path])
        self.assertFalse(old.exists())

    def test_same_physical_version_requires_authentication_of_old_role_bytes(self):
        name = "xy-backend"
        cache = self.home / ".codex/plugins/cache"
        old = make_source(cache / "xy-workflow-local/xy-workflow/3.1.6", (name,), version="3.1.6", role_body="Legacy")
        historical_sha = hashlib.sha256((old / f"native-agent-templates/codex/{name}.toml").read_bytes()).hexdigest()
        ModelService(self.root / "data", home=self.home, preparation_source=old).prepare_missing_builtins()
        path = self.home / ".codex/agents" / f"{name}.toml"
        before = path.read_bytes()
        shutil.rmtree(old)
        make_source(old, (name,), version="3.1.6", role_body="Replacement")
        service = ModelService(self.root / "data", home=self.home, preparation_source=old)
        observation = service.rebind_builtins()
        self.assertEqual(observation["roles"], [])
        self.assertEqual(observation["inspection"]["definitions"], [
            {"role": name, "reason": "unknown_managed_template", "previous_source": "same_path",
             "previous_version": "3.1.6"}])
        self.assertEqual(path.read_bytes(), before)
        with mock.patch.dict(preparation._LOCAL_316_TEMPLATES, {name: (historical_sha,)}):
            stable = make_source(cache / "xy-workflow/xy-workflow/3.1.6", (name,), version="3.1.6",
                                 role_body="Replacement")
            stable_ref = before.replace(str(old).encode(), str(stable).encode())
            path.write_bytes(stable_ref)
            stable_service = ModelService(self.root / "data", home=self.home, preparation_source=stable)
            self.assertEqual(stable_service.rebind_builtins()["roles"], [])
            self.assertEqual(stable_ref, path.read_bytes())
            path.write_bytes(before)
            preview = service.rebind_builtins()
            self.assertEqual(preview["roles"], [name])
            self.assertEqual(service.rebind_builtins(confirm=preview["revision"])["status"], "applied")
        self.assertIn("Replacement", path.read_text())

    def test_registered_local_rebind_rechecks_provenance_through_publication_guard(self):
        name = "xy-backend"
        cache = self.home / ".codex/plugins/cache"
        old = make_source(cache / "xy-workflow/xy-workflow/3.1.5", (name,), version="3.1.5")
        candidate = make_source(cache / "xy-workflow-local/xy-workflow/3.1.6", (name,), version="3.1.6")
        template_path = f"native-agent-templates/codex/{name}.toml"
        historical = hashlib.sha256((old / template_path).read_bytes()).hexdigest()
        ModelService(self.root / "data", home=self.home, preparation_source=old).prepare_missing_builtins()
        shutil.rmtree(old)
        role = self.home / ".codex/agents" / f"{name}.toml"
        before = storage.read(role)
        _, manifest = self.register_codex_local_candidate(candidate)
        registered = manifest.parent.parent
        service = ModelService(self.root / "data", home=self.home, preparation_source=candidate)

        with mock.patch.dict(preparation._RELEASE_TEMPLATES, {"3.1.5": {name: historical}}):
            preview = service.rebind_builtins()
            self.assertEqual(preview["roles"], [name])
            descriptor = registered / "sources.json"
            replacement = registered / "sources.replacement.json"
            shutil.copyfile(descriptor, replacement)
            replacement.replace(descriptor)
            with self.assertRaises(ConflictError):
                service.rebind_builtins(confirm=preview["revision"])
            self.assertEqual(storage.read(role), before)
            fresh = service.rebind_builtins()
            self.assertEqual(fresh["roles"], [name])

            template = registered / template_path
            changed = template.read_bytes() + b"\n"
            fsync = os.fsync

            def change_registration_after_staging(descriptor):
                fsync(descriptor)
                template.write_bytes(changed)

            # 实际事务的首次 fsync 发生在写入候选暂存文件时，此时首次 guard
            # 已成功。最终发布前的 guard 必须拦住市场候选的实际正文变化。
            with mock.patch.object(storage.os, "fsync", side_effect=change_registration_after_staging):
                with self.assertRaises(ConflictError):
                    service.rebind_builtins(confirm=fresh["revision"])
            self.assertEqual(template.read_bytes(), changed)
            self.assertEqual(storage.read(role), before)

    def test_cross_market_rebind_rejects_unregistered_source_and_unrecognized_old_binding(self):
        name = "xy-backend"
        cache = self.home / ".codex/plugins/cache"
        old = make_source(cache / "xy-workflow/xy-workflow/3.1.5", (name,), version="3.1.5")
        candidate = make_source(cache / "xy-workflow-local/xy-workflow/3.1.6", (name,), version="3.1.6")
        unknown = make_source(cache / "unknown/xy-workflow/3.1.6", (name,), version="3.1.6")
        ModelService(self.root / "data", home=self.home, preparation_source=old).prepare_missing_builtins()
        role = self.home / ".codex/agents" / f"{name}.toml"
        before = role.read_bytes()
        historical = hashlib.sha256((old / f"native-agent-templates/codex/{name}.toml").read_bytes()).hexdigest()
        shutil.rmtree(old)
        service = ModelService(self.root / "data", home=self.home, preparation_source=candidate)

        with mock.patch.dict(preparation._RELEASE_TEMPLATES, {"3.1.5": {name: historical}}):
            self.assertEqual(service.rebind_builtins()["roles"], [])
            config, _ = self.register_codex_local_candidate(candidate)
            enabled = config.read_bytes()
            config.write_bytes(enabled.replace(b"enabled = true", b"enabled = false"))
            self.assertEqual(service.rebind_builtins()["roles"], [])
            config.write_bytes(enabled)
            self.assertEqual(ModelService(self.root / "data", home=self.home, preparation_source=unknown)
                             .rebind_builtins()["roles"], [])
            unknown_old = before.replace(str(old).encode(), str(cache / "unknown/xy-workflow/3.1.5").encode())
            role.write_bytes(unknown_old)
            self.assertEqual(service.rebind_builtins()["roles"], [])
            self.assertEqual(role.read_bytes(), unknown_old)

        role.write_bytes(before)
        # 两代投影相同也不能代替官方旧模板的独立发行摘要。
        self.assertEqual(service.rebind_builtins()["roles"], [])
        self.assertEqual(role.read_bytes(), before)

    def test_invalid_inventory_symlink_and_incomplete_source_fail_without_creation(self):
        parent = self.home / ".codex/agents"
        parent.mkdir(parents=True)
        unknown = parent / "unknown.toml"
        unknown.write_text("not valid TOML")
        with self.assertRaises(ConfigError):
            self.service.prepare_missing_builtins()
        unknown.unlink()
        (parent / "xy-web.toml").symlink_to(self.root / "outside")
        with self.assertRaises(ConfigError):
            self.service.prepare_missing_builtins()
        (self.source / "roles/xy-web.md").unlink()
        with self.assertRaises(ConfigError):
            self.service.prepare_missing_builtins()
        self.assertTrue(any(row["code"] == "native_preparation_source_unavailable" for row in self.context()["diagnostics"]))
        self.assertEqual(len(list(parent.glob("*.toml"))), 1)

    def test_real_unwritable_directory_refuses_creation(self):
        if os.geteuid() == 0:
            self.skipTest("root 可绕过目录写权限；真实权限负控须以普通用户执行")
        parent = self.home / ".codex/agents"
        parent.mkdir(parents=True)
        parent.chmod(0o500)
        try:
            with self.assertRaises(PermissionError):
                self.service.prepare_missing_builtins()
            self.assertEqual(list(parent.glob("*.toml")), [])
        finally:
            parent.chmod(0o700)

    def test_real_competing_directory_lock_refuses_without_retry(self):
        # 真实持有最近既有祖先目录锁；不模拟storage或guard，验证并发失败关闭。
        with storage.directory(self.root) as handle:
            fcntl.flock(handle.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(ConflictError):
                self.service.prepare_missing_builtins()
        self.assertFalse(self.home.exists())

    def test_public_manual_api_removed_and_context_is_read_only(self):
        before = list(self.root.rglob("*"))
        for host in ("codex", "claude", "antigravity"):
            with mock.patch.object(storage, "write_batch", side_effect=AssertionError("读取清单发生写入")):
                self.assertNotIn("native_preparation", self.service.context(host))
        self.assertEqual(before, list(self.root.rglob("*")))
        with self.assertRaises(ConfigError):
            self.service.preview({"host": "codex", "revision": self.context()["revision"], "native_preparation": {}})
        self.assertFalse(self.home.exists())

    def test_source_and_target_cas_refuse_stale_internal_plan(self):
        plan = self.plan()
        (self.source / "roles/xy-web.md").write_bytes(b"changed")
        with self.assertRaises(ConflictError):
            self.service._apply_plan(plan)
        self.assertFalse(self.home.exists())
        (self.source / "roles/xy-web.md").write_bytes(b"canonical role\n")
        plan = self.plan()
        parent = self.home / ".codex/agents"
        parent.mkdir(parents=True)
        (parent / "xy-web.toml").write_bytes(b"external")
        with self.assertRaises(ConflictError):
            self.service._apply_plan(plan)
        self.assertEqual((parent / "xy-web.toml").read_bytes(), b"external")

    def test_concurrent_file_after_own_directory_creation_is_rejected(self):
        original = storage._rename_directory_exclusive

        def race(parent, source, destination):
            original(parent, source, destination)
            if destination == "agents":
                path = self.home / ".codex/agents/concurrent.toml"
                path.write_text('name="external"\ndescription="external"\ndeveloper_instructions="keep"\n')

        with mock.patch.object(storage, "_rename_directory_exclusive", side_effect=race):
            with self.assertRaises(ConflictError):
                self.service.prepare_missing_builtins()
        self.assertFalse((self.home / ".codex/agents/xy-web.toml").exists())
        self.assertTrue((self.home / ".codex/agents/concurrent.toml").is_file())

    def test_authoritative_context_source_is_checked_before_any_write(self):
        for source_state in ("unavailable", "changed"):
            with self.subTest(source_state=source_state):
                home = self.root / ("authority-" + source_state)
                service = ModelService(self.root / ("state-" + source_state), home=home,
                                       preparation_source=self.source)
                plan = self.plan(service)
                original_capture = service._capture

                def invalidate_context(*args, **kwargs):
                    current = original_capture(*args, **kwargs)
                    prepared = (None if source_state == "unavailable" else
                                replace(current.preparation, revision="0" * 64))
                    return replace(current, preparation=prepared)

                with mock.patch.object(service, "_capture", side_effect=invalidate_context):
                    with self.assertRaises(ConflictError):
                        service._apply_plan(plan)
                self.assertFalse(home.exists(), "初始来源 guard 必须在创建目标目录前拒绝")

    def test_source_identity_and_unsupported_standalone(self):
        standalone = ModelService(self.root / "data", home=self.home)
        self.assertNotEqual(configuration_identity(standalone), configuration_identity(self.service))
        with self.assertRaises(ConfigError):
            standalone.prepare_missing_builtins()
        metadata = self.source / "sources.json"
        record = json.loads(metadata.read_bytes())
        record["host"] = "claude"
        metadata.write_text(json.dumps(record))
        self.assertTrue(any(row["code"] == "native_preparation_source_host_unsupported" for row in self.context()["diagnostics"]))
        self.assertFalse(self.home.exists())

    def test_managed_role_projection_requires_exact_bootstrap_not_just_header_or_digests(self):
        name = "xy-backend"
        source = make_source(self.root / "pathless", (name,), version="3.1.6", managed=True)
        path = source / "native-agent-templates/codex" / f"{name}.toml"
        loaded = preparation.load(source)
        role = tomllib.loads(loaded.candidates[0].body.decode())
        self.assertNotIn(str(source), role["developer_instructions"])
        self.assertEqual(f"Codex managed role bootstrap v1: {name}\n角色正文", role["developer_instructions"])
        # 情形：所有模板/索引自报摘要与修改后的字节一致，但正文不再是已冻结的规范投影。
        document = tomllib.loads(path.read_text())
        document["developer_instructions"] += "\n不是冻结的引导正文"
        path.write_bytes(preparation._template_bytes(document))
        relative = path.relative_to(source).as_posix()
        index_file = source / preparation.INDEX
        index = json.loads(index_file.read_bytes())
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        index["templates"][0]["sha256"] = digest
        index_file.write_text(json.dumps(index))
        metadata_file = source / "sources.json"
        metadata = json.loads(metadata_file.read_bytes())
        metadata["payload_sha256"][relative] = digest
        metadata["projections"][relative]["projection_sha256"] = digest
        metadata["payload_sha256"][preparation.INDEX] = hashlib.sha256(index_file.read_bytes()).hexdigest()
        metadata["projections"][preparation.INDEX]["projection_sha256"] = metadata["payload_sha256"][preparation.INDEX]
        metadata["projections"][preparation.INDEX]["dependencies"][relative] = digest
        metadata_file.write_text(json.dumps(metadata))
        with self.assertRaisesRegex(ConfigError, "引导身份无效"):
            preparation.load(source)
        self.assertFalse(self.home.exists())

    def test_static_manifest_path_escape_and_template_model_are_rejected(self):
        metadata_path = self.source / "sources.json"
        original = metadata_path.read_bytes()
        metadata = json.loads(original)
        metadata["payload_sha256"]["../escape"] = "0" * 64
        metadata_path.write_text(json.dumps(metadata))
        with self.assertRaises(ConfigError):
            preparation.load(self.source)
        metadata_path.write_bytes(original)
        template = self.source / "native-agent-templates/codex/xy-web.toml"
        template.write_bytes(template.read_bytes() + b'model = "forbidden"\n')
        self.assertIsNone(preparation.capture(self.source))
        # 即使攻击者同步重签索引/发行摘要，准备 schema 仍禁止模型或权限字段。
        relative = template.relative_to(self.source).as_posix()
        index_path = self.source / preparation.INDEX
        index = json.loads(index_path.read_bytes())
        new_hash = hashlib.sha256(template.read_bytes()).hexdigest()
        next(entry for entry in index["templates"] if entry["path"] == relative)["sha256"] = new_hash
        index_path.write_text(json.dumps(index))
        metadata = json.loads(original)
        metadata["payload_sha256"][relative] = new_hash
        metadata["payload_sha256"][preparation.INDEX] = hashlib.sha256(index_path.read_bytes()).hexdigest()
        metadata["projections"][relative]["projection_sha256"] = new_hash
        metadata["projections"][preparation.INDEX]["projection_sha256"] = metadata["payload_sha256"][preparation.INDEX]
        metadata["projections"][preparation.INDEX]["dependencies"][relative] = new_hash
        metadata_path.write_text(json.dumps(metadata))
        with self.assertRaisesRegex(ConfigError, "不允许模型"):
            preparation.load(self.source)


if __name__ == "__main__":
    unittest.main()
