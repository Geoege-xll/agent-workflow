"""Source-only freeze checks: no archives, candidate execution or installation."""
from __future__ import annotations

import ast
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest import mock

from lib.harness.dispatch import harness_cli, native_evidence, session_flow

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("source_freeze_builder", ROOT / "packaging/build_plugin.py")
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)


def inventory(host):
    """Read the explicit source lists and identity projections without assembling a payload."""
    files = {"lib/" + name: "lib/" + name for name in builder.LIB_FILES}
    files.update({"lib/hosts/" + name: "lib/hosts/" + name for name in builder.HOST_LIB_FILES})
    files.update({"product/" + name: "product/" + name for name in builder.PRODUCT_FILES})
    for folder in ("lib/documents", "lib/delivery", "lib/project", "lib/skills"):
        files.update({name: name for name in builder.tree_files(ROOT, folder)})
    for name in ("plugins/__init__.py", "plugins/source_pack.py", "plugins/project_context.py",
                 "plugins/runtime_store.py", "plugins/task_view.py", "plugins/xy-harness",
                 "lib/harness/dispatch/harness_cli.py"):
        files[name] = name
    if host == "codex":
        files["plugins/codex_worker.py"] = "plugins/codex_worker.py"
    files[builder.PREFERENCE_PROJECTION] = builder.PREFERENCE_SOURCE
    profile, _ = builder.load_host_profile(ROOT, host)
    for item in profile["resources"]:
        files[item["target"]] = item["source"]
    return files


class SourceFreezeTest(unittest.TestCase):
    def test_handoff_output_is_optional_and_preserves_verified_scope(self):
        owner = "00000000-0000-4000-8000-000000000001"
        launch = dict(profile=dict(resources={"roles/xy-web.md": "sha"}, native_arguments={"fork_turns": "none"}))
        bound = dict(activation="role and policy", instructions=dict(role_text="role", skill_files=["skill"]),
                     approval="digest", scope={"paths": ["app.html"]}, marker="marker")

        def invoke(action, result, compact=True):
            with mock.patch.dict(os.environ, CODEX_THREAD_ID=owner), \
                 mock.patch.object(native_evidence, "_check_actor"), \
                 mock.patch.object(session_flow, "change", return_value=result), \
                 mock.patch("sys.stdin", io.TextIOWrapper(io.BytesIO(b'{"id":"A"}'))), \
                 contextlib.redirect_stdout(io.StringIO()) as output:
                args = ["--compact", action] if compact else [action]
                harness_cli.main(ROOT, {"host": "codex"}, "write", args)
            return json.loads(output.getvalue())

        self.assertEqual(invoke("session-start", launch)["profile"], {"native_arguments": {"fork_turns": "none"}})
        self.assertIn("resources", launch["profile"])
        inline = invoke("session-bind", bound)
        self.assertEqual(inline, dict(bound, instructions={"skill_files": ["skill"]}))
        bound["instructions"]["activation_file"] = "/bound/activation"
        file_mode = invoke("session-bind", bound)
        self.assertNotIn("activation", file_mode)
        self.assertEqual(file_mode["instructions"]["activation_file"], "/bound/activation")
        self.assertEqual(invoke("session-bind", bound, compact=False), bound)
        launch.update(prompt="READY", cli_arguments=["resume"], app_server_turn={"input": ["READY"]})
        resident = harness_cli._compact_handoff("session-start", launch, native_events=True)
        self.assertNotIn("cli_arguments", resident)
        self.assertNotIn("prompt", resident)
        self.assertEqual(resident["app_server_turn"], launch["app_server_turn"])
        self.assertNotIn("native_arguments", resident["profile"])
        self.assertIn("native_arguments", launch["profile"])
        launch["profile"].update(external_skills={}, skill_commands={"build": ["make"]},
                                 optional_unavailable=["extra"], model="test", effort="low")
        projected = harness_cli._compact_handoff("session-start", launch, native_events=True)
        self.assertNotIn("external_skills", projected["profile"])
        for key in ("skill_commands", "optional_unavailable", "model", "effort"):
            self.assertEqual(projected["profile"][key], launch["profile"][key])
        self.assertIn("native_arguments", invoke("session-start", launch)["profile"])
        self.assertEqual(invoke("session-start", launch)["cli_arguments"], ["resume"])
        with self.assertRaises(ValueError):
            invoke("session-close", {})

    def test_compact_view_is_a_read_only_scheduling_snapshot(self):
        owner = "00000000-0000-4000-8000-000000000001"
        binding = dict(kind="writer", marker="current", agent="worker", thread="child", workspace="/copy",
                       profile=dict(role="xy-web", resources={"entry": "sha"}))
        state = dict(tasks=[dict(id="A", status="writing", binding=binding, scope={"paths": ["board"]}),
                            dict(id="B", status="queued", waiting_on=["board"])],
                     guards=["board"], ready=[], proposals=["C"], interrupted=True,
                     inherited_protected_paths=["upstream"])
        before = json.dumps(state)
        for compact in (True, False):
            with mock.patch.dict(os.environ, CODEX_THREAD_ID=owner), \
                 mock.patch.object(native_evidence, "_check_actor") as check, \
                 mock.patch.object(session_flow, "view", return_value=state), \
                 contextlib.redirect_stdout(io.StringIO()) as out:
                args = ["--compact", "session-view"] if compact else ["session-view"]
                harness_cli.main(ROOT, {"host": "codex"}, "read", args)
                check.assert_called_once_with(ROOT, "codex:" + owner, "codex")
            view = json.loads(out.getvalue())
            if compact:
                self.assertTrue(view.pop("compact"))
                summary = view["tasks"][0].pop("binding")
                self.assertEqual(summary, dict(kind="writer", role="xy-web", marker="current",
                                               agent="worker", thread="child", workspace="/copy"))
                view["tasks"][0]["binding"] = binding
            self.assertEqual(state, view)
            self.assertEqual(before, json.dumps(state))

    def test_upgrade_uses_one_original_generation_for_grant_and_execution(self):
        from lib.harness.dispatch import execution_slots, legacy_index, private_storage, state_contract, task_delivery
        from lib.harness.task_graph.model import TaskGraphError

        index = ROOT / "pm" / "index.json"
        ref = dict(host="codex", agent_id="writer")
        claim = dict(previous_sha256="a" * 64)
        target = dict(task_id="A", request_id="A", record="original")
        identity = dict(legacy_index.index_scope(ROOT, "pm"), target=target, agent_ref=ref, claim=claim,
                        role="xy-web", source={})
        grant = dict(facts=dict(identity=identity, thread="id", revision=[1, None]),
                     authorization="signed", accepted="ok")
        original = index.with_name("original.json")
        with mock.patch.object(task_delivery, "_file", return_value=original) as locate, \
             mock.patch.object(private_storage, "read_private_bytes", return_value=b'{"schema_version":2}'), \
             mock.patch.object(task_delivery, "_read_original", return_value=grant) as load, \
             mock.patch.object(state_contract, "_check_packs"), \
             mock.patch.object(execution_slots, "verify", return_value=None) as verify:
            for detached in (None, (object(), 1)):
                locate.reset_mock()
                load.reset_mock()
                verify.reset_mock()
                state_contract._delivery(ROOT, index, target, ref, claim, "xy-web", {}, "bound", {}, detached=detached)
                locate.assert_called_once_with(index, ref, historical_claim=claim["previous_sha256"])
                load.assert_called_once_with(original, ref)
                self.assertEqual(verify.call_args.args[-1], original.with_suffix(".issued"))
                self.assertIs(verify.call_args.kwargs.get("detached"), detached and detached[0])
            load.return_value = None
            with self.assertRaisesRegex(TaskGraphError, "incomplete delivery"):
                state_contract._delivery(ROOT, index, target, ref, claim, "xy-web", {}, "bound", {})

    def test_session_entry_does_not_load_historical_claims(self):
        # A fresh interpreter avoids imports performed by other test modules.
        source = """
import sys
sys.path.insert(0, sys.argv[1])
from lib.harness.dispatch import harness_cli, session_flow, native_evidence
from lib.harness.qa import session_delivery
from tests.harness.dispatch.test_session_inception import SessionInceptionTest
case = SessionInceptionTest('test_natural_direct_and_addition')
case.debug()
retired = {'legacy_index', 'legacy_ledger', 'legacy_records', 'historical_evidence',
           'project_recovery', 'execution_slots', 'writer_to_qa', 'qa_settlement'}
loaded = {name.rsplit('.', 1)[-1] for name in sys.modules if name.startswith('lib.harness.')}
if loaded & retired:
    raise AssertionError(sorted(loaded & retired))
"""
        subprocess.run([sys.executable, "-I", "-B", "-c", source, str(ROOT)], check=True)

    def test_dual_host_python_import_closure(self):
        # These factory branches are for the other host and cannot execute for a
        # verified Codex/Claude package. Source-only native_config fallbacks are
        # likewise intentionally outside the plugin product boundary.
        host_branches = {"lib.hosts.antigravity_dispatch", "lib.hosts.antigravity_handoff"}
        for host in ("codex", "claude"):
            files = inventory(host)
            modules = {name[:-3].replace("/", ".") for name in files if name.endswith(".py")}
            modules.update({name.removesuffix(".__init__") for name in tuple(modules)
                            if name.endswith(".__init__")})
            missing = []
            for target, source in files.items():
                self.assertTrue((ROOT / source).is_file(), source)
                if not target.endswith(".py"):
                    continue
                tree = ast.parse((ROOT / source).read_bytes(), filename=source)
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        imports = [item.name for item in node.names]
                    elif isinstance(node, ast.ImportFrom):
                        parent = target[:-3].replace("/", ".").split(".")[:-1]
                        if target.endswith("/__init__.py"):
                            parent = target[:-12].replace("/", ".").split(".")
                        base = ".".join(parent[:len(parent) - node.level + 1]) if node.level else ""
                        name = ".".join(filter(None, (base, node.module)))
                        imports = [name]
                        # `from package import module` must also close, while
                        # constants/functions do not introduce module files.
                        for item in node.names:
                            child = name + "." + item.name
                            path = ROOT / child.replace(".", "/")
                            if path.with_suffix(".py").is_file() or (path / "__init__.py").is_file():
                                imports.append(child)
                    else:
                        continue
                    for name in imports:
                        if name.split(".")[0] not in {"lib", "plugins", "product"}:
                            continue
                        if source == "lib/hosts/factory.py" and name in host_branches:
                            continue
                        if name not in modules:
                            missing.append(f"{source}:{node.lineno}: {name}")
            self.assertEqual([], missing, host)

    def test_fixed_launcher_and_hook_route(self):
        launcher = (ROOT / "plugins/xy-harness").read_text()
        self.assertIn('"$root/plugins/source_pack.py" harness "$@"', launcher)
        self.assertIn('exec /bin/bash -p "$root/lib/python_runtime.sh" -ISB', launcher)
        for host in ("codex", "claude"):
            files = inventory(host)
            self.assertEqual(f"platforms/{host}/hooks/session_start.py", files["hooks/session_start.py"])
            hook = ast.parse((ROOT / files["hooks/session_start.py"]).read_bytes())
            calls = [node for node in ast.walk(hook) if isinstance(node, ast.Call)
                     and isinstance(node.func, ast.Name) and node.func.id == "session_command"]
            self.assertEqual(1, len(calls))
            self.assertEqual(host, calls[0].args[1].value)
            self.assertEqual("session-view", calls[0].args[3].value)
            self.assertEqual({"session_project"}, {kw.arg for kw in calls[0].keywords})

    def test_every_session_write_reaches_the_dispatcher_for_both_hosts(self):
        pm_uuid = "00000000-0000-4000-8000-000000000001"
        for host in ("codex", "claude"):
            pm = host + ":" + pm_uuid
            environment = {"CODEX_THREAD_ID": pm_uuid, "CLAUDE_CODE_SESSION_ID": pm_uuid}
            for action in session_flow.ACTIONS:
                with self.subTest(host=host, action=action), mock.patch.dict(os.environ, environment), \
                     mock.patch.object(native_evidence, "_check_actor") as actor, \
                     mock.patch.object(session_flow, "change", return_value={"ok": True}) as change, \
                     mock.patch("sys.stdin", io.TextIOWrapper(io.BytesIO(b'{"freeze":true}'))), \
                     contextlib.redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(0, harness_cli.main(ROOT, {"host": host}, "write",
                                                       ["--pm-id", pm, "session-" + action]))
                    actor.assert_called_once_with(ROOT, pm, host)
                    change.assert_called_once_with(ROOT, pm, action, {"freeze": True})
                    self.assertEqual({"ok": True}, json.loads(output.getvalue()))

    def test_read_write_allowlists_reject_cross_mode_and_retired_operations(self):
        read_actions = harness_cli.READ | {"session-view"}
        write_actions = harness_cli.WRITE | {"session-" + action for action in session_flow.ACTIONS}
        self.assertFalse(read_actions & write_actions)
        for mode, forbidden in (("read", write_actions), ("write", read_actions)):
            for action in forbidden | {"helper", "session-pool", "session-unknown"}:
                with self.subTest(mode=mode, action=action), contextlib.redirect_stderr(io.StringIO()), \
                     self.assertRaises(SystemExit) as error:
                    harness_cli.main(ROOT, {"host": "codex"}, mode, [action])
                self.assertEqual(2, error.exception.code)

    def test_read_and_permission_preparation_keep_the_original_scope(self):
        pm_uuid = "00000000-0000-4000-8000-000000000001"
        for host in ("codex", "claude"):
            pm = host + ":" + pm_uuid
            for mode, action in (("read", "permissions"), ("write", "prepare-permissions"),
                                 ("read", "session-view")):
                with self.subTest(host=host, action=action), \
                     mock.patch.dict(os.environ, {"CODEX_THREAD_ID": pm_uuid,
                                                 "CLAUDE_CODE_SESSION_ID": pm_uuid}), \
                     mock.patch.object(native_evidence, "_check_actor"), \
                     mock.patch.object(session_flow, "view", return_value={}) as view, \
                     mock.patch.object(session_flow, "permissions", return_value={}) as permissions, \
                     contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(0, harness_cli.main(ROOT, {"host": host}, mode,
                                                       ["--project", str(ROOT), "--pm-id", pm, action]))
                    if action == "session-view":
                        view.assert_called_once_with(ROOT, pm)
                        permissions.assert_not_called()
                    else:
                        permissions.assert_called_once_with(ROOT, pm, prepare=mode == "write")
                        view.assert_not_called()

    def test_invalid_write_input_does_not_reach_the_dispatcher(self):
        pm_uuid = "00000000-0000-4000-8000-000000000001"
        cases = ((["--project", "/different-project", "session-propose"], b"{}"),
                 (["--pm-id", "codex:" + pm_uuid, "--pm-id", "codex:" + pm_uuid,
                   "session-propose"], b"{}"),
                 (["session-propose", "--root", "/different-project"], b"{}"),
                 (["session-propose"], b"{"),
                 (["session-propose"], b" " * 1048577))
        for arguments, body in cases:
            with self.subTest(arguments=arguments, size=len(body)), \
                 mock.patch.dict(os.environ, {"CODEX_THREAD_ID": pm_uuid}), \
                 mock.patch.object(native_evidence, "_check_actor"), \
                 mock.patch.object(session_flow, "change") as change, \
                 mock.patch("sys.stdin", io.TextIOWrapper(io.BytesIO(body))), \
                 self.assertRaises(ValueError):
                harness_cli.main(ROOT, {"host": "codex"}, "write", arguments)
            change.assert_not_called()

    def test_asserted_pm_cannot_replace_the_native_codex_thread(self):
        pm_uuid = "00000000-0000-4000-8000-000000000001"
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "native PM identity"):
                harness_cli._identity("codex", "codex:" + pm_uuid)
            # Claude may recover the SessionStart assertion when Bash lacks the
            # native variable; a conflicting actual native session still fails.
            self.assertEqual("claude:" + pm_uuid, harness_cli._identity("claude", "claude:" + pm_uuid))
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "00000000-0000-4000-8000-000000000002"}):
            with self.assertRaisesRegex(ValueError, "differs from the native session"):
                harness_cli._identity("claude", "claude:" + pm_uuid)


if __name__ == "__main__":
    unittest.main()
