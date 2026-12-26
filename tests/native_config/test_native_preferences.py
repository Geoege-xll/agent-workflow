"""独立调用偏好：真实隔离文件、纯 reader、继承与安全事务。"""
from __future__ import annotations
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from native_config import ModelService, storage
from native_config.activation import IDENTITY

from native_config import preference_contract as contract
from native_config.contracts import ConflictError
from native_config.server import ConsoleServer
from tests.native_config.test_native_inventory import claude_plugin, write_agent


BUILTINS = sorted(IDENTITY["managed_roles"])


class NativePreferencesTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="native-preferences-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.project = self.root / "project"
        self.project.mkdir()
        self.service = ModelService(self.root / "service-state", self.home)

    def save(self, edits=None, *, host="codex", project=False, reset=False, service=None):
        service = service or self.service
        context = service.context(host, "project" if project else "global", self.project if project else None)
        preview = service.preview({"host": host, "scope": context["scope"], "project": context["project"],
                                   "revision": context["revision"], "dispatch_preferences": {"edits": edits or {}, "reset": reset}})
        return service.apply(preview["preview_id"])

    def test_saved_roles_map_to_native_launch_without_claiming_adoption(self):
        from lib.harness.dispatch import session_roles

        for host, variable, option in (("codex", "CODEX_HOME", "reasoning_effort"),
                                       ("claude", "CLAUDE_CONFIG_DIR", "effort")):
            prefix = "xy-workflow:" if host == "claude" else ""
            model = "opus" if host == "claude" else "vendor/custom+v2@stable[1]"
            names = [prefix + role for role in BUILTINS]
            user = {name: {"model": model, "effort": "medium"} for name in names}
            self.save({"*": {"effort": "low"}, **user}, host=host)
            saved = self.save({"*": {"effort": "high"}, names[0]: {"model": "inherit"}},
                              host=host, project=True)
            self.assertFalse(saved["effect"]["runtime_verified"])
            rows = {row["target"]: row for row in saved["context"]["dispatch_preferences"]["targets"]}
            with patch.dict(os.environ, {variable: str(contract.host_root(host, self.home))}):
                for role, name in zip(BUILTINS, names, strict=True):
                    task = dict(role=role)
                    if role == "xy-uiux":
                        task["ui"] = "prototype_only"
                    kind = "reviewer" if role == "xy-qa" else "writer"
                    profile = session_roles.resolve(self.project, host + ":pm", task, kind)
                    self.assertEqual(name, profile["selector"])
                    self.assertEqual(rows[name]["sources"], profile["sources"])
                    self.assertEqual("high", profile["native_arguments"][option])
                    self.assertEqual(None if name == names[0] else model,
                                     profile["native_arguments"].get("model"))
                    self.assertFalse(rows[name]["runtime_verified"])

    def test_builtin_project_feedback_is_observational_and_isolated(self):
        self.save({"xy-apple": {"model": "gpt-6", "effort": "high"}}, project=True)
        def view():
            ctx = self.service.context("codex", "project", self.project)
            return ctx["revision"], {r["target"]: r for r in ctx["dispatch_preferences"]["targets"]}
        revision, rows = view()
        self.assertFalse(rows["xy-apple"]["invoke_name_verified"])
        self.assertIn("暂无", rows["xy-apple"]["feedback"]["summary"])
        path = contract.feedback_path("codex", "xy-apple", self.project, self.home)
        path.parent.mkdir(mode=0o700)
        record = dict(mode="injected", role_verified=True, model="gpt-6", effort="high",
                      requested_model="gpt-6", requested_effort="high", skills=["xy-build-verify"],
                      skills_read=["xy-build-verify"], status="verified", reason="verified", timestamp=1760000000)
        path.write_text(json.dumps(record, sort_keys=True))
        current, rows = view()
        self.assertEqual(revision, current)
        self.assertTrue(rows["xy-apple"]["feedback"]["verified"])
        path.write_text(json.dumps(dict(record, effort="low"), sort_keys=True))
        self.assertEqual("运行反馈无法核验", view()[1]["xy-apple"]["feedback"]["summary"])
        path.write_text(json.dumps(record, sort_keys=True))
        self.assertFalse(rows["xy-apple"]["runtime_verified"])
        self.assertFalse(rows["xy-apple"]["dispatch_ready"])
        self.assertIn("暂无", rows["xy-qa"]["feedback"]["summary"])
        self.assertIn("切换", self.service.context("codex")["dispatch_preferences"]["targets"][1]["feedback"]["summary"])
        self.save({"xy-apple": {"effort": "medium"}}, project=True)
        self.assertEqual(["effort"], view()[1]["xy-apple"]["feedback"]["changed"])
        record.update(status="blocked", reason="evidence", model="gpt-5", skills_read=[])
        path.write_text(json.dumps(record, sort_keys=True))
        feedback = view()[1]["xy-apple"]["feedback"]
        self.assertFalse(feedback["verified"])
        self.assertEqual(feedback["unread"], ["xy-build-verify"])
        self.assertEqual(feedback["mismatch"], ["model"])
        path.write_text("broken")
        self.assertEqual("运行反馈无法核验", view()[1]["xy-apple"]["feedback"]["summary"])

    def test_skill_feedback_round_trip_groups_dynamic_sources_commands_and_privacy(self):
        from lib.harness.dispatch import session_feedback
        target = "xy-apple"
        groups = dict(default=["xy-code-standards"], required=["xy-build-verify"],
                      conditional=["xy-apple-guidance"], supplemental=["local-review"])
        skills = [name for group in groups.values() for name in group]
        sources = {name: "builtin" if name.startswith("xy-") else "external" for name in skills}
        profile = dict(host="codex", selector=target, mode="injected", skills=skills,
                       skill_sources=sources, skill_groups=groups,
                       skill_commands={"xy-build-verify": "private-command"},
                       workspace=str(self.project), instance_id="private-identity")
        observed = dict(role_verified=True, model="gpt-6", effort="high", skills_read=skills,
                        supplemental_read=["dynamic-review"], supplemental_sources={"dynamic-review": "external"},
                        skill_commands_verified=["xy-build-verify"], skill_evidence={"notes": "private-evidence"})
        path = contract.feedback_path("codex", target, self.project, self.home)
        path.parent.parent.mkdir(exist_ok=True)

        def publish(reason, observation):
            with patch.dict(os.environ, CODEX_HOME=str(path.parent.parent)):
                return session_feedback.report(self.project, profile, reason, observation)

        def feedback():
            ctx = self.service.context("codex", "project", self.project)
            return next(r["feedback"] for r in ctx["dispatch_preferences"]["targets"] if r["target"] == target)

        self.assertEqual(publish("verified", observed), "verified")
        saved = path.read_text()
        self.assertNotIn(str(self.project), saved)
        self.assertNotIn("private-", saved)
        result = feedback()
        self.assertTrue(result["verified"])
        lines = "\n".join(result["lines"])
        for phrase in ("角色默认", "任务必需", "条件触发", "补充预选", "xy-build-verify · 内置 · 已读取",
                       "dynamic-review · 外部 · 动态追加已读取", "命令回执已核验 · xy-build-verify", "不能证明"):
            self.assertIn(phrase, lines)
        partial = dict(observed, skills_read=skills[:1], skill_commands_verified=[])
        self.assertEqual(publish("evidence", partial), "blocked")
        blocked = feedback()
        self.assertIn("已阻断", blocked["summary"])
        self.assertEqual(set(blocked["unread"]), set(skills[1:]))
        self.assertIn("命令回执未核验 · xy-build-verify", blocked["lines"])
        prior = path.read_bytes()
        for invalid in (dict(supplemental_sources={"dynamic-review": str(self.project)}),
                        dict(supplemental_read=["../secret"], supplemental_sources={"../secret": "external"}),
                        dict(supplemental_read=[skills[0]], supplemental_sources={skills[0]: "external"}),
                        dict(skill_commands_verified=["local-review"]), dict(skill_commands_verified=[])):
            self.assertEqual(publish("verified", dict(observed, **invalid)), "unavailable")
            self.assertEqual(path.read_bytes(), prior)
        for invalid in (dict(skill_groups=dict(groups, required=groups["default"])),
                        dict(skill_groups={}), dict(skill_sources={}), dict(extra_text="private"),
                        dict(optional_unavailable=["../secret"]), dict(optional_unavailable=skills),
                        dict(missing_skill=skills[0])):
            with self.assertRaises(contract.PreferenceError):
                contract.validate_feedback(dict(json.loads(saved), **invalid))
        profile["optional_unavailable"] = ["optional-guide"]
        self.assertEqual(publish("verified", observed), "verified")
        self.assertIn("预选时不可用的可选 Skill · optional-guide", feedback()["lines"])

    def test_prototype_validator_feedback_is_scoped_to_design_role_and_observation(self):
        from lib.harness.dispatch import session_feedback
        name = "xy-prototype-verify"
        profile = dict(role="xy-uiux", skills=[name], skill_sources={name: "builtin"},
                       skill_groups=dict(default=[], required=[name], conditional=[], supplemental=[]))
        observation = dict(skill_commands_verified=[name])
        self.assertEqual(session_feedback._skill_summary(profile, observation)["skill_commands"], [name])
        self.assertEqual(session_feedback._skill_summary(profile, {})["skill_commands"], [])
        self.assertEqual(session_feedback._skill_summary(dict(profile, role="xy-qa"), observation)["skill_commands"], [])

    def test_missing_skill_feedback_is_preflight_only(self):
        from lib.harness.dispatch import session_feedback, session_roles, session_skills
        target = "xy-apple"
        self.save({target: {"model": "gpt-6"}}, project=True)
        task = dict(role=target, required_skills=["unavailable-guide"])
        args = (self.project, "codex:private-session", task, "writer", "injected")
        with patch.dict(os.environ, CODEX_HOME=str(self.home / ".codex")):
            with self.assertRaises(session_skills.MissingSkill) as failure:
                session_roles.resolve(*args)
            self.assertEqual(session_feedback.report_missing(*args, missing=failure.exception.skill_name), "blocked")
            with patch.object(session_feedback, "_replace", side_effect=OSError("write unavailable")):
                self.assertEqual(session_feedback.report_missing(*args), "unavailable")
        ctx = self.service.context("codex", "project", self.project)
        row = next(r["feedback"] for r in ctx["dispatch_preferences"]["targets"] if r["target"] == target)
        self.assertEqual(row["reason"], "skill_missing")
        self.assertIn("unavailable-guide", row["unread"])
        self.assertIn("必需 Skill 缺失或无法核验 · unavailable-guide", row["lines"])
        self.assertIn("尚未请求模型与推理档位。", row["lines"])
        self.assertNotIn("private-session", json.dumps(row))
        self.assertFalse(row["verified"])
        self.assertFalse(row["changed"])

    def test_claude_feedback_matches_only_versioned_alias_for_same_family(self):
        target = "xy-workflow:xy-qa"
        self.save({target: {"model": "sonnet", "effort": "high"}}, project=True, host="claude")
        path = contract.feedback_path("claude", target, self.project, self.home)
        path.parent.mkdir(mode=0o700)
        record = dict(mode="named", role_verified=True, model="claude-sonnet-4-6", effort="high",
                      requested_model="sonnet", requested_effort="high", skills=["xy-qa-review"],
                      skills_read=["xy-qa-review"], status="verified", reason="verified", timestamp=1760000000)

        def feedback(**changes):
            path.write_text(json.dumps(dict(record, **changes), sort_keys=True))
            ctx = self.service.context("claude", "project", self.project)
            return next(r["feedback"] for r in ctx["dispatch_preferences"]["targets"] if r["target"] == target)

        observed = feedback()
        self.assertTrue(observed["verified"])
        self.assertEqual(observed["mismatch"], [])
        self.assertEqual(observed["changed"], [])
        self.assertIn("模型 · 请求 sonnet · 实测 claude-sonnet-4-6", observed["lines"])
        self.assertNotIn("不符", observed["summary"])
        blocked = dict(status="blocked", reason="evidence")
        self.assertEqual(feedback(**blocked, effort="low")["mismatch"], ["effort"])
        for wrong in ("claude-opus-4-6", "claude-sonnet-latest", "claude-sonnet-4-6-other"):
            self.assertEqual(feedback(**blocked, model=wrong)["mismatch"], ["model"])

    def test_claude_form_displays_unverified_feedback_for_qualified_role(self):
        from native_config import claude_forms
        target = "xy-workflow:xy-qa"
        self.save({"*": {"effort": "medium"}}, host="claude")
        path = contract.feedback_path("claude", target, self.project, self.home)
        path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        record = dict(mode="named", role_verified=True, model="opus", effort=None,
                      requested_model="opus", requested_effort="high", skills=["xy-qa-review"],
                      skills_read=[], status="unverified", reason="awaiting_result", timestamp=1760000000)
        path.write_text(json.dumps(record, sort_keys=True))
        ctx = self.service.context("claude", "project", self.project)
        row = next(r for r in ctx["dispatch_preferences"]["targets"] if r["target"] == target)
        def ask(message, properties, required):
            self.assertIn("预计调用值：medium，来源：user_default", properties["effort"]["description"])
            yield message
        prompt = next(claude_forms._model_edits(ask, ctx, True, row, []))
        self.assertIn("原生命名 · 未验证", prompt)
        self.assertIn("实测 未观察到", prompt)
        self.assertIn("未核实读取 · xy-qa-review", prompt)
        self.assertIn("旧记录未区分", prompt)
        self.assertIn("不能证明", prompt)

    def test_no_definition_default_first_save_fixed_root_and_reader_cli(self):
        context = self.service.context("codex")
        self.assertEqual(context["roles"], [])
        self.assertEqual([row["target"] for row in context["dispatch_preferences"]["targets"]], ["*", *BUILTINS])
        self.assertFalse((self.home / ".codex").exists())
        saved = self.save({"*": {"model": "gpt-6", "effort": "ultra"}})
        self.assertTrue(saved["saved"])
        self.assertEqual(saved["effect"]["kind"], "dispatch_preferences")
        self.assertTrue(saved["effect"]["next_dispatch"])
        self.assertFalse(saved["effect"]["pending_reload"])
        self.assertFalse(saved["effect"]["runtime_verified"])
        path = contract.preference_path("codex", self.home)
        self.assertTrue(path.is_file())
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertFalse(self.service.data_dir.exists())
        other = ModelService(self.root / "another-service", self.home)
        self.assertEqual(other.context("codex")["dispatch_preferences"]["targets"][0]["overrides"], {"model": "gpt-6", "effort": "ultra"})
        reader = Path(contract.__file__)
        result = subprocess.run([sys.executable, "-I", "-B", str(reader), "--host", "codex", "--agent", "default",
                                 "--home", str(self.home)], capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        resolved = json.loads(result.stdout)
        self.assertEqual(set(resolved), {"schema_version", "host", "agent", "status", "configured", "preferences", "sources", "runtime_verified"})
        self.assertEqual(resolved["preferences"], {"model": "gpt-6", "effort": "ultra"})
        self.assertEqual(contract.resolve_preferences("codex", "*", home=self.home)["preferences"], resolved["preferences"])
        self.assertEqual(list(self.project.iterdir()), [])

    def claude_project_preview(self, values):
        context = self.service.context("claude", "project", self.project)
        return self.service.preview({"host": "claude", "scope": "project", "project": context["project"],
                                     "revision": context["revision"], "dispatch_preferences": {"edits": {"*": values}}})

    def test_claude_project_first_save_creates_missing_host_root(self):
        host_root = self.home / ".claude"
        path = host_root / "native-agent-config" / "dispatch-preferences.json"
        values = {"model": "sonnet", "effort": "high"}
        preview = self.claude_project_preview(values)
        self.assertFalse(host_root.exists())

        saved = self.service.apply(preview["preview_id"])

        self.assertTrue(saved["saved"], saved)
        self.assertEqual(json.loads(path.read_bytes()), {
            "schema_version": 1, "host": "claude", "defaults": {}, "agents": {},
            "projects": {str(self.project): {"defaults": values, "agents": {}}},
        })
        readback = saved["context"]
        self.assertEqual((readback["scope"], readback["project"]), ("project", str(self.project)))
        self.assertEqual(readback["dispatch_preferences"]["targets"][0]["overrides"], values)
        self.assertEqual(contract.resolve_preferences("claude", "*", self.project, self.home)["preferences"], values)
        self.assertEqual(list(self.project.iterdir()), [])

    def test_claude_project_first_save_rejects_externally_created_host_root(self):
        host_root = self.home / ".claude"
        preview = self.claude_project_preview({"model": "sonnet"})
        host_root.mkdir(mode=0o700)
        original = host_root.stat()

        with self.assertRaises(ConflictError):
            self.service.apply(preview["preview_id"])

        current = host_root.stat()
        self.assertEqual((current.st_dev, current.st_ino), (original.st_dev, original.st_ino))
        self.assertEqual(list(host_root.iterdir()), [])

    def test_claude_project_first_save_rejects_inventory_added_after_own_mkdir(self):
        host_root = self.home / ".claude"
        preview = self.claude_project_preview({"model": "sonnet"})
        real_rename = storage._rename_directory_exclusive

        def add_agent_after_host_root_creation(parent, source, destination):
            real_rename(parent, source, destination)
            if destination == host_root.name:
                write_agent(host_root / "agents", "claude", "external")

        with patch.object(storage, "_rename_directory_exclusive", side_effect=add_agent_after_host_root_creation):
            saved = self.service.apply(preview["preview_id"])

        self.assertFalse(saved["saved"], saved)
        self.assertFalse(saved["published"])
        self.assertFalse(contract.preference_path("claude", self.home).exists())
        self.assertEqual([row["invoke_name"] for row in saved["context"]["roles"]], ["external"])

    def test_inheritance_plugin_identity_project_clear_and_history(self):
        _, plugin_path = claude_plugin(self.home)
        plugin_before = plugin_path.read_bytes()
        context = self.service.context("claude")
        role = context["roles"][0]
        name = role["invoke_name"]
        self.assertIn(":", name)
        self.assertFalse(role["writable"])
        self.save({"*": {"model": "sonnet", "effort": "low"}, name: {"model": "opus"}}, host="claude")
        self.save({"*": {"effort": "high"}, name: {"model": "haiku"}}, host="claude", project=True)
        result = contract.resolve_preferences("claude", name, self.project, self.home)
        self.assertEqual(result["preferences"], {"model": "haiku", "effort": "high"})
        self.assertEqual(result["sources"], {"model": "project_agent", "effort": "project_default"})
        saved = self.save({name: {"model": None}}, host="claude", project=True)
        self.assertTrue(saved["saved"])
        result = contract.resolve_preferences("claude", name, self.project, self.home)
        self.assertEqual(result["preferences"]["model"], "opus")
        self.assertEqual(result["sources"]["model"], "user_agent")
        self.save(host="claude", project=True, reset=True)
        self.assertEqual(contract.resolve_preferences("claude", name, self.project, self.home)["sources"]["effort"], "user_default")
        self.assertEqual(plugin_path.read_bytes(), plugin_before)
        # 历史身份仍展示和可清除，但移除真实定义后不能被当作已验证原生派发。
        plugin_path.unlink()
        row = next(row for row in self.service.context("claude")["dispatch_preferences"]["targets"] if row["target"] == name)
        self.assertEqual(row["origin"], "configured")
        self.assertFalse(row["dispatch_ready"])
        self.assertFalse(row["invoke_name_verified"])
        self.save({name: {"model": None}}, host="claude")

    @unittest.skipUnless(sys.platform == "darwin" and getattr(os, "O_NOFOLLOW_ANY", 0), "需要 macOS 全路径禁链打开")
    def test_antigravity_sandbox_preference_lookup_requires_only_permitted_target(self):
        import fcntl
        host = "antigravity"
        path = contract.preference_path(host, self.home)
        permitted = (path.parent, self.project)
        ancestors = {parent for target in permitted for parent in target.parents}
        original_open = os.open
        deny_file = False
        def sandbox_open(name, flags, *args, **kwargs):
            # 允许穿越上级定位项目及配置，模拟沙箱只拒绝将祖先作为可读目录打开；
            # 真正需要读取的配置文件若被宿主拒绝，不能让同一修复把拒绝报告成未配置。
            target = Path(name)
            if kwargs.get("dir_fd") is not None:
                parent = fcntl.fcntl(kwargs["dir_fd"], fcntl.F_GETPATH, bytes(1024)).split(b"\0", 1)[0]
                target = Path(os.fsdecode(parent)) / target
            # 直接核对 Darwin 内核要求的 O_EXEC 位，避免测试依赖解释器是否导出 O_SEARCH。
            search_only = bool(flags & 0x40000000)
            if (target in ancestors and not search_only) or (deny_file and target == path):
                raise PermissionError("测试沙箱拒绝读取此节点")
            return original_open(name, flags, *args, **kwargs)
        def lookup():
            with patch("sys.stdout", new_callable=io.StringIO) as output:
                code = contract.main(["--host", host, "--agent", "xy-qa", "--project", str(self.project),
                                      "--home", str(self.home)])
            return code, json.loads(output.getvalue())
        # GitHub macOS 的 Python 3.11 未导出 O_SEARCH。本机解释器即使提供它，
        # 也让同一测试实际执行兼容分支，并保持所有 open 都由当前 macOS 内核执行。
        with (patch.object(os, "O_SEARCH", None, create=True),
              patch.object(os, "open", side_effect=sandbox_open)):
            code, result = lookup()
            self.assertEqual((0, "unconfigured"), (code, result.get("status")), result)
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({**contract.empty_document(host), "defaults": {"model": "flash"}}))
            code, result = lookup()
            self.assertEqual((0, {"model": "flash"}), (code, result.get("preferences")), result)
            self.assertEqual("user_default", result["sources"]["model"])
            deny_file = True
            code, result = lookup()
            self.assertEqual((1, "invalid_preferences"), (code, result.get("error", {}).get("code")), result)

    def test_claude_role_preferences_do_not_inherit_from_previous_identity(self):
        from native_config.activation import IDENTITY

        for role in IDENTITY["managed_roles"]:
            old, new = "agent-workflow:" + role, "xy-workflow:" + role
            document = {**contract.empty_document("claude"), "defaults": {"model": "sonnet", "effort": "low"},
                "agents": {old: {"model": "opus", "effort": "medium"}, new: {"effort": "high"}},
                "projects": {str(self.project): {"defaults": {"model": "haiku"},
                    "agents": {old: {"effort": "max"}, new: {"model": "fable"}}}}}
            path = contract.preference_path("claude", self.home)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(document))
            before = path.read_bytes()
            user = contract.resolve_preferences("claude", new, home=self.home)
            self.assertEqual(user["preferences"], {"model": "sonnet", "effort": "high"})
            result = contract.resolve_preferences("claude", new, self.project, self.home)
            self.assertEqual(result["preferences"], {"model": "fable", "effort": "high"})
            self.assertEqual(result["sources"], {"model": "project_agent", "effort": "user_agent"})
            self.assertEqual(path.read_bytes(), before)
            # 未知角色、其他插件及 opaque inventory ID 没有别名回退。
            for unknown in ("xy-workflow:unknown", "other:" + role, "agent_opaque_123"):
                self.assertEqual(contract.project_preferences(document, unknown)["preferences"], document["defaults"])
            # Codex 身份不使用 Claude 命名空间回退。
            document["host"] = "codex"
            self.assertEqual(contract.project_preferences(document, new)["preferences"], {"model": "sonnet", "effort": "high"})
        self.assertFalse(self.service.data_dir.exists())

    def test_exclusive_preview_no_writes_cancel_revision_once_and_null(self):
        context = self.service.context("codex")
        payload = {"host": "codex", "revision": context["revision"], "dispatch_preferences": {"edits": {"*": {"effort": "high"}}}}
        for extra in ({"edits": {}}, {"reset": False}, {"workflow_activation": {"state": "disabled"}}):
            with self.assertRaises(ValueError):
                self.service.preview({**payload, **extra})
        first, second = self.service.preview(payload), self.service.preview(payload)
        self.assertFalse((self.home / ".codex").exists())
        self.assertTrue(self.service.apply(first["preview_id"])["saved"])
        with self.assertRaises(ConflictError):
            self.service.apply(first["preview_id"])
        with self.assertRaises(ConflictError):
            self.service.apply(second["preview_id"])
        self.save({"*": {"effort": None}})
        self.assertFalse(contract.resolve_preferences("codex", "default", home=self.home)["configured"])

    def test_malformed_version_duplicate_null_unsafe_paths_fail_closed(self):
        path = contract.preference_path("codex", self.home)
        path.parent.mkdir(parents=True)
        for body in (b"{broken", b'{"schema_version":99}', b'{"schema_version":1,"schema_version":1}',
                     json.dumps({**contract.empty_document("codex"), "defaults": {"effort": None}}).encode()):
            path.write_bytes(body)
            context = self.service.context("codex")
            self.assertNotIn("dispatch_preferences", context)
            self.assertTrue(any(row["code"] == "dispatch_preferences_invalid" and row["source"] == str(path)
                                for row in context["diagnostics"]))
            with self.assertRaises(ValueError):
                self.service.preview({"host": "codex", "revision": context["revision"],
                                      "dispatch_preferences": {"edits": {"*": {"effort": "high"}}}})
            result = subprocess.run([sys.executable, "-B", str(Path(contract.__file__)), "--host", "codex", "--agent", "default", "--home", str(self.home)], capture_output=True, timeout=5)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(json.loads(result.stdout)["error"]["code"], "invalid_preferences")
            self.assertNotIn(body, result.stdout)
        path.unlink()
        outside = self.root / "outside"
        outside.write_bytes(json.dumps(contract.empty_document("codex")).encode())
        path.symlink_to(outside)
        for read in (lambda: self.service.context("codex"), lambda: contract.resolve_preferences("codex", "default", home=self.home)):
            with self.assertRaises(ValueError):
                read()
        path.unlink()
        os.link(outside, path)
        with self.assertRaises(ValueError):
            contract.resolve_preferences("codex", "default", home=self.home)
        path.unlink()
        path.parent.rmdir()
        path.parent.symlink_to(self.root)
        with self.assertRaises(ValueError):
            self.service.context("codex")

    def test_source_change_after_preview_and_restore_real_preimage(self):
        self.save({"*": {"model": "original"}})
        path = contract.preference_path("codex", self.home)
        before = path.read_bytes()
        context = self.service.context("codex")
        request = {"host": "codex", "revision": context["revision"], "dispatch_preferences": {"edits": {"*": {"model": "new"}}}}
        plan = self.service.preview(request)
        path.write_bytes(json.dumps({**contract.empty_document("codex"), "defaults": {"model": "external"}}).encode())
        with self.assertRaises(ConflictError):
            self.service.apply(plan["preview_id"])
        self.assertEqual(contract.resolve_preferences("codex", "default", home=self.home)["preferences"]["model"], "external")
        path.write_bytes(before)
        context = self.service.context("codex")
        plan = self.service.preview({**request, "revision": context["revision"]})
        real_link = storage.os.link
        def fail_candidate(source, *args, **kwargs):
            if source == "candidate.new":
                raise OSError("fixture failure after real inode isolation")
            return real_link(source, *args, **kwargs)
        with patch.object(storage.os, "link", side_effect=fail_candidate):
            result = self.service.apply(plan["preview_id"])
        self.assertFalse(result["saved"])
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(result["results"][0]["status"], "rolled_back")
        backup = next(item for item in result["recovery"] if item["kind"] == "preview_preimage")
        self.assertEqual(Path(backup["backup"]).read_bytes(), before)
        self.assertEqual(backup["sha256"], hashlib.sha256(before).hexdigest())

    def test_parent_replacement_before_first_save_is_not_followed(self):
        (self.home / ".codex").mkdir()
        context = self.service.context("codex")
        preview = self.service.preview({"host": "codex", "revision": context["revision"], "dispatch_preferences": {"edits": {"*": {"effort": "high"}}}})
        moved = self.home / "moved"
        (self.home / ".codex").rename(moved)
        outside = self.root / "outside-root"
        outside.mkdir()
        (self.home / ".codex").symlink_to(outside)
        with self.assertRaises(ValueError):
            self.service.apply(preview["preview_id"])
        self.assertEqual(list(outside.iterdir()), [])

    def test_host_root_same_source_and_capability_negative_controls(self):
        env = {"CODEX_HOME": str(self.root / "real-codex"), "CLAUDE_CONFIG_DIR": str(self.root / "real-claude")}
        self.assertEqual(contract.preference_path("codex", environment=env), self.root / "real-codex/native-agent-config/dispatch-preferences.json")
        self.assertEqual(contract.preference_path("codex", self.home, env), self.home / ".codex/native-agent-config/dispatch-preferences.json")
        for host, edits in (("claude", {"model": "claude-full-id"}), ("antigravity", {"model": "gemini-4-argon-medium"}), ("antigravity", {"effort": "high"})):
            with self.assertRaises(ValueError):
                self.save({"*": edits}, host=host)
        self.assertTrue(self.save({"*": {"model": "flash"}}, host="antigravity")["saved"])
        row = self.service.context("antigravity")["dispatch_preferences"]["targets"][0]
        self.assertFalse(row["dispatch_ready"])
        self.assertEqual(row["effective"], {"model": "flash"})

    def final_selection_fixture(self, document):
        """真实配置文件仅提供本用例的已观察能力，不调用外部模型。"""
        directory = self.home / ".codex"
        directory.mkdir(exist_ok=True)
        (directory / "config.toml").write_text('model_catalog_json="models.json"\n')
        (directory / "models.json").write_text(json.dumps({"models": [
            {"id": "model-a", "supported_reasoning_levels": ["low", "high"]},
            {"id": "model-b", "supported_reasoning_levels": ["low"]}]}))
        write_agent(directory / "agents", "codex", "worker")
        path = contract.preference_path("codex", self.home)
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(document))
        self.assertEqual(self.service.catalog("codex")["status"], "ready")
        return path

    def final_preview(self, edits, *, project=False):
        context = self.service.context("codex", "project" if project else "global", self.project if project else None)
        return self.service.preview({"host": "codex", "scope": context["scope"], "project": context["project"],
                                     "revision": context["revision"], "dispatch_preferences": {"edits": edits}})

    def test_final_transaction_invalid_combination_rejected_in_both_edit_orders(self):
        document = {**contract.empty_document("codex"), "defaults": {"model": "model-a"},
                    "agents": {"worker": {"effort": "low"}}}
        path = self.final_selection_fixture(document)
        original = path.read_bytes()
        pairs = [("worker", {"effort": "high"}), ("*", {"model": "model-b"})]
        for ordered in (pairs, list(reversed(pairs))):
            with self.subTest(order=[key for key, _ in ordered]), self.assertRaisesRegex(ValueError, "不支持所选推理档位"):
                self.final_preview(dict(ordered))
            self.assertEqual(path.read_bytes(), original)

    def test_default_only_change_checks_discovered_and_configured_inheriting_targets(self):
        document = {**contract.empty_document("codex"), "defaults": {"model": "model-a"}}
        path = self.final_selection_fixture(document)
        for target in ("worker", "offline-configured"):
            document["agents"] = {target: {"effort": "high"}}
            path.write_text(json.dumps(document))
            original = path.read_bytes()
            with self.subTest(target=target), self.assertRaisesRegex(ValueError, "不支持所选推理档位"):
                self.final_preview({"*": {"model": "model-b"}})
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(contract.resolve_preferences("codex", target, home=self.home)["preferences"], {"model": "model-a", "effort": "high"})

    def test_default_model_preview_lists_only_effective_changes_in_selected_scope(self):
        other_project = self.root / "other-project"
        other_project.mkdir()
        document = {**contract.empty_document("codex"), "defaults": {"model": "model-a"},
                    "agents": {"historical": {"effort": "low"}, "pinned": {"model": "model-a"}},
                    "projects": {
                        str(self.project): {"defaults": {"model": "model-a"},
                                            "agents": {"project-only": {"effort": "low"}, "pinned": {"model": "model-a"}}},
                        str(other_project): {"defaults": {}, "agents": {"other-only": {"effort": "low"}}}}}
        path = self.final_selection_fixture(document)
        original = path.read_bytes()
        edits = {"*": {"model": "model-b"}}
        same_model = self.final_preview({"*": {"model": None}}, project=True)
        self.assertEqual([(row["target"], row["before"], row["after"], row["effective_after"]) for row in same_model["changes"]],
                         [("*", "model-a", None, "model-a")])
        for project, targets in ((False, ["*", "historical", "worker"]),
                                 (True, ["*", "historical", "project-only", "worker"])):
            with self.subTest(project=project):
                path.write_bytes(original)
                preview = self.final_preview(edits, project=project)
                source = "project_default" if project else "user_default"
                self.assertEqual(
                    [(row["target"], row["field"], row["before"], row["after"], row["effective_before"],
                      row["effective_after"], row["source_before"], row["source_after"]) for row in preview["changes"]],
                    [(target, "model", "model-a", "model-b", "model-a", "model-b", source, source) for target in [*targets, *BUILTINS]],
                )
                self.assertEqual(path.read_bytes(), original)
                saved = self.service.apply(preview["preview_id"])
                self.assertTrue(saved["saved"])
                self.assertEqual(saved["results"], [{"role": "dispatch_preferences", "status": "saved"}])
                expected = json.loads(original)
                layer = expected["projects"][str(self.project)] if project else expected
                layer["defaults"]["model"] = "model-b"
                self.assertEqual(json.loads(path.read_bytes()), expected)
                no_op = self.final_preview(edits, project=project)
                self.assertEqual(no_op["changes"], [])
                self.assertEqual(self.service.apply(no_op["preview_id"])["results"], [])

    def test_final_transaction_explicit_clear_or_reselect_saves_in_both_orders(self):
        document = {**contract.empty_document("codex"), "defaults": {"model": "model-a"},
                    "agents": {"worker": {"effort": "high"}}}
        path = self.final_selection_fixture(document)
        for effort in (None, "low"):
            path.write_text(json.dumps(document))
            pairs = [("worker", {"effort": effort}), ("*", {"model": "model-b"})]
            first = self.final_preview(dict(pairs))
            second = self.final_preview(dict(reversed(pairs)))
            self.assertEqual(first["changes"], second["changes"])
            self.assertEqual(first["warnings"], second["warnings"])
            self.assertEqual([(row["target"], row["field"], row["before"], row["after"]) for row in first["changes"]],
                             [("*", "model", "model-a", "model-b"), ("worker", "effort", "high", effort),
                              ("worker", "model", "model-a", "model-b"),
                              *((role, "model", "model-a", "model-b") for role in BUILTINS)])
            # 两个顺序都分别实际保存同一最终文档，复用同一隔离home而不复制源树。
            one = self.service.apply(first["preview_id"])
            self.assertTrue(one["saved"])
            expected = path.read_bytes()
            path.write_text(json.dumps(document))
            two = self.service.apply(self.final_preview(dict(reversed(pairs)))["preview_id"])
            self.assertTrue(two["saved"])
            self.assertEqual(path.read_bytes(), expected)
            resolved = contract.resolve_preferences("codex", "worker", home=self.home)["preferences"]
            self.assertEqual(resolved, {"model": "model-b", **({"effort": effort} if effort else {})})

    def test_final_validation_skips_unchanged_old_errors_other_projects_and_unknown_capability(self):
        document = {**contract.empty_document("codex"), "defaults": {"model": "model-a"},
                    "agents": {"legacy-invalid": {"model": "model-b", "effort": "high"},
                               "unknown": {"model": "unobserved-model", "effort": "high"},
                               "worker": {"model": "model-a", "effort": "low"}},
                    "projects": {str(self.project): {"defaults": {"model": "model-b"}, "agents": {"offline": {"effort": "high"}}}}}
        path = self.final_selection_fixture(document)
        preview = self.final_preview({"*": {"model": "model-b"}, "unknown": {"effort": "low"}})
        self.assertTrue(any("unverified" in warning for warning in preview["warnings"]))
        saved = self.service.apply(preview["preview_id"])
        self.assertTrue(saved["saved"])
        after = json.loads(path.read_text())
        self.assertEqual(after["agents"]["legacy-invalid"], document["agents"]["legacy-invalid"])
        self.assertEqual(after["projects"], document["projects"])
        self.assertFalse(saved["effect"]["runtime_verified"])

    def test_final_validation_never_borrows_another_context_catalog(self):
        self.final_selection_fixture(contract.empty_document("codex"))
        # 已观察的是通用上下文目录；尚未获取项目目录时不能用它拒绝项目值。
        preview = self.final_preview({"*": {"model": "model-b", "effort": "high"}}, project=True)
        self.assertTrue(any("unverified" in warning for warning in preview["warnings"]))
        saved = self.service.apply(preview["preview_id"])
        self.assertTrue(saved["saved"])
        self.assertEqual(contract.resolve_preferences("codex", "worker", self.project, self.home)["preferences"],
                         {"model": "model-b", "effort": "high"})
        self.assertFalse(saved["effect"]["runtime_verified"])

    def test_readonly_preference_file_cannot_be_overwritten(self):
        self.save({"*": {"effort": "high"}})
        path = contract.preference_path("codex", self.home)
        path.chmod(0o400)
        original = path.read_bytes()
        self.assertFalse(self.service.context("codex")["dispatch_preferences"]["targets"][0]["writable"])
        with self.assertRaises(ValueError):
            self.save({"*": {"effort": "low"}})
        self.assertEqual(path.read_bytes(), original)

    def test_actual_loopback_context_preview_apply_and_reader_agree(self):
        directory = self.home / ".codex/agents"
        write_agent(directory, "codex", "worker")
        write_agent(directory, "codex", "pinned")
        self.assertTrue(self.save({"*": {"model": "gpt-5"}, "pinned": {"model": "gpt-5"}})["saved"])
        server = ConsoleServer(self.service)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 3)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        def request(method, path, payload=None):
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            try:
                connection.request(method, path, body=json.dumps(payload) if payload is not None else None,
                                   headers={"Authorization": "Bearer " + server.token, "Origin": server.origin, "Content-Type": "application/json"})
                response = connection.getresponse()
                body = json.loads(response.read())
                self.assertEqual(response.status, 200, body)
                return body
            finally:
                connection.close()
        context = request("GET", "/api/context?host=codex")
        self.assertRegex(context["catalog_source_stamp"], r"^[0-9a-f]{64}$")
        preview = request("POST", "/api/preview", {"host": "codex", "revision": context["revision"], "dispatch_preferences": {"edits": {"*": {"model": "gpt-6"}}}})
        self.assertEqual([(row["target"], row["before"], row["after"]) for row in preview["changes"]],
                         [("*", "gpt-5", "gpt-6"), ("worker", "gpt-5", "gpt-6"),
                          *((role, "gpt-5", "gpt-6") for role in BUILTINS)])
        result = request("POST", "/api/apply", {"preview_id": preview["preview_id"]})
        self.assertTrue(result["saved"])
        self.assertEqual(result["results"], [{"role": "dispatch_preferences", "status": "saved"}])
        self.assertEqual(contract.resolve_preferences("codex", "default", home=self.home)["preferences"], result["context"]["dispatch_preferences"]["targets"][0]["effective"])
        self.assertEqual(contract.resolve_preferences("codex", "pinned", home=self.home)["preferences"], {"model": "gpt-5"})
