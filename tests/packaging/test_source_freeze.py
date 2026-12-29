"""Source contracts and offline import checks against freshly built, temporary host ZIPs."""
from __future__ import annotations

import ast
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

from lib.harness.dispatch import harness_cli, native_evidence, session_flow
from tests.packaging.test_plugin_delivery import PACK as ROOT, builder, probe_package


# Independent of the builder. These are allowed members, never inputs to the import graph.
PYTHON_COMPONENTS = {
    "lib": "__init__ validate_project_docs",
    "lib/delivery": "__init__ archive_equivalence codex_rollout native_usage worktree_cli worktree_policy",
    "lib/documents": """
        __init__ closeout_projection context_read document_links document_projection knowledge markdown_headings
        markdown_links plan_documents plan_projection project_reading prototype_file_entry prototype_handoff
        prototype_live prototype_navigation prototype_publication prototype_review prototype_server prototype_service
        prototype_targets prototype_templates query_relations safe_documents standard_paths validate_project_docs
        validate_prototype_workspace""",
    "lib/harness": "__init__",
    "lib/harness/dispatch": """
        __init__ admission document_projection harness_cli host_events native_evidence native_tools plan_objects
        private_storage session_authorization session_auto_evidence session_confirmation session_feedback session_flow
        session_inception session_integration session_native session_pm session_protected session_roles session_skills
        session_stop session_storage session_workspace shared_workspace task_admission user_decisions write_guard""",
    "lib/harness/qa": "__init__ acceptance_retention projection session_acceptance session_delivery session_repositories",
    "lib/harness/task_graph": "__init__ fields model records standards",
    "lib/hosts": """
        __init__ capabilities dispatch_contract document_receipts factory handoff host_events native_generation
        native_processes native_questions native_tools pm_inputs role_definitions""",
    "lib/maintenance": "__init__ authorization filesystem project_cleanup workflow",
    "lib/project": "__init__ ensure_project_id profile_context project_discovery project_profile_cli validate_project_config",
    "lib/prototype": "__init__ delivery_contract feedback feedback_cli review_assembly",
    "lib/runtime": "__init__ contracts platform_fs plugin_resources private_files record_io safe_text scope_fields task_sources",
    "lib/skills": """
        __init__ apple_guidance bound_skills business_confirmation_policy confirmation_questions exceptional_confirmation
        modern_web_runtime playwright_runtime qa_review_policy reference_selection role_selection role_skills
        selected_skills shared_skill_references skill_contracts ui_ux_pro_max""",
    "plugins": "__init__ dispatch_preferences project_context runtime_store source_pack task_view",
    "plugins/maintenance": "__init__ component_store launcher workflow_maintenance",
    "product": "__init__ command_identity release_channels",
    "third_party/selected-skills/ui-ux-pro-max/src/ui-ux-pro-max/scripts": "core",
}


def missing_imports(files):
    """Include function-local imports and resolve package children from ZIP members only."""
    modules = {path[:-3].replace("/", ".").removesuffix(".__init__") for path in files}
    packages = {path.rsplit("/", 1)[0].replace("/", ".") for path in files if path.endswith("/__init__.py")}
    # Only the source-tree preference reader has an out-of-package fallback.
    preference_readers = {"lib/hosts/role_definitions.py", "lib/harness/dispatch/session_feedback.py",
                          "lib/harness/dispatch/session_roles.py"}
    scripts = {
        ("plugins/maintenance/launcher.py", "component_store"),
        ("lib/skills/selected_skills.py", "role_skills"),
        ("lib/skills/selected_skills.py", "playwright_runtime"),
    }
    missing = []
    for path, body in files.items():
        parent = path.rpartition("/")[0].replace("/", ".")
        for node in ast.walk(ast.parse(body, filename=path)):
            if isinstance(node, ast.Import):
                names = [item.name for item in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = importlib.util.resolve_name("." * node.level + (node.module or ""), parent)
                # Package initializers expose submodules. Leaf modules expose symbols.
                names = ([base + "." + item.name for item in node.names]
                         if base in packages or base == "native_config" else [base])
            else:
                continue
            for name in names:
                if (path, name) in scripts:
                    name = parent + "." + name
                if name == "native_config.preference_contract" and path in preference_readers:
                    continue
                if name.partition(".")[0] not in sys.stdlib_module_names and name not in modules:
                    missing.append((path, node.lineno, name))
    return missing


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
        self.assertEqual(invoke("session-close", {"status": "closed"}), {"status": "closed"})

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

    def _archive_python(self, path, host):
        checksum = hashlib.sha256(path.read_bytes()).hexdigest()
        self.assertEqual([checksum, path.name], path.with_suffix(".zip.sha256").read_text().split())
        hooks = {"hooks/session_start.py"}
        if host == "codex":
            hooks.add("hooks/result_closeout.py")
        approved = {f"{folder}/{name}.py" for folder, names in PYTHON_COMPONENTS.items() for name in names.split()}
        projected = {name: f"platforms/{host}/{name}" for name in hooks}
        projected["plugins/dispatch_preferences.py"] = "native_config/preference_contract.py"
        executables = {"lib/python_runtime.sh", "plugins/source_pack.py", "plugins/xy-harness",
                       "plugins/maintenance/launcher.sh"}
        lock = "third_party/selected-skills.lock.json"
        locked = {f"third_party/selected-skills/{dependency}/{name}": row
                  for dependency, item in json.loads((ROOT / lock).read_bytes())["dependencies"].items()
                  for name, row in item["files"].items()}
        files = {}
        with zipfile.ZipFile(path) as archive:
            metadata = json.loads(archive.read("sources.json"))
            originals = json.loads(archive.read("workflow-sources.json"))["files"]
            self.assertEqual(host, metadata["host"])
            names = archive.namelist()
            self.assertNotIn("sources.json", metadata["payload_sha256"])
            self.assertCountEqual(names, [*metadata["payload_sha256"], "sources.json"])
            self.assertEqual(approved | hooks, {name for name in names if name.endswith(".py")})
            self.assertEqual(set(locked) | {lock}, {name for name in names if name.startswith("third_party/")})
            self.assertEqual(set(), executables.difference(names))
            for info in archive.infolist():
                name = info.filename
                self.assertNotIn(name.partition("/")[0], {"native_config", "tests", "packaging"}, name)
                self.assertFalse(name.endswith((".pyc", ".pyo", ".so", ".pth", ".zip", ".whl")), name)
                mode = locked.get(name, {}).get("mode", 0o755 if name in executables else 0o644)
                self.assertEqual(stat.S_IFREG | mode, info.external_attr >> 16, name)
                if name == "sources.json":
                    continue
                body = archive.read(info)
                digest = hashlib.sha256(body).hexdigest()
                self.assertEqual(digest, metadata["payload_sha256"][name], name)
                if name in locked:
                    self.assertEqual(locked[name]["sha256"], digest, name)
                if name.endswith(".py"):
                    files[name] = body
                if name.endswith(".py") or name in executables or name == lock:
                    source = projected.get(name, name)
                    if name in projected:
                        projection = metadata["projections"][name]
                        self.assertEqual((source, "identity"), (projection["source"], projection["transform"]))
                    else:
                        self.assertNotIn(name, metadata["projections"])
                        self.assertEqual(digest, originals[name], name)
                    self.assertEqual(digest, metadata["source_files"][source], source)
                    self.assertEqual((ROOT / source).read_bytes(), body, name)
        return files

    def test_dual_host_python_import_closure(self):
        probe = """
from importlib import import_module
from unittest import TestCase

case = TestCase()
for path in sys.argv[3:]:
    name = path[:-3].replace("/", ".").removesuffix(".__init__")
    module = import_module(name)
    # Some compatibility modules intentionally forward to another packaged module.
    case.assertTrue(Path(module.__file__).resolve().is_relative_to(root), (name, module.__file__))
from lib.harness.dispatch import session_feedback
from plugins import dispatch_preferences
case.assertIs(session_feedback.contract(), dispatch_preferences)
case.assertTrue({"native_config", "tests", "packaging"}.isdisjoint(sys.modules))
case.assertFalse(any(name.startswith("lib.hosts.antigravity_") for name in sys.modules))
"""
        for host in ("codex", "claude"):
            with self.subTest(host=host), tempfile.TemporaryDirectory() as directory:
                base = Path(directory).resolve()
                path = builder.build(ROOT, base, host)
                files = self._archive_python(path, host)
                self.assertEqual([], missing_imports(files), host)
                root = base / host
                builder.unpack_archive(path, root)
                probe_package(root, host, probe, *sorted(files))

                # Remove a real dependency and add forbidden lazy imports to the in-memory graph.
                component = "plugins/maintenance/component_store.py"
                workflow = "lib/maintenance/workflow.py"
                del files[component]
                files["lib/hosts/factory.py"] += b"""
def deferred():
    from native_config import server
    from lib.hosts.antigravity_dispatch import first_native_message
"""
                missing = {(source, name) for source, _, name in missing_imports(files)}
                self.assertIn((workflow, "plugins.maintenance.component_store"), missing)
                self.assertIn(("lib/hosts/factory.py", "native_config.server"), missing)
                self.assertIn(("lib/hosts/factory.py", "lib.hosts.antigravity_dispatch"), missing)

                # A fresh interpreter must not find a checkout or global copy of the removed module.
                (root / component).unlink()
                probe_package(root, host, """
from unittest import TestCase
with TestCase().assertRaisesRegex(ImportError, "component_store"):
    from lib.maintenance import workflow
""")

    def test_fixed_launcher_and_hook_route(self):
        launcher = (ROOT / "plugins/xy-harness").read_text()
        self.assertIn('"$root/plugins/source_pack.py" harness "$@"', launcher)
        self.assertIn('exec /bin/bash -p "$root/lib/python_runtime.sh" -ISB', launcher)
        for host in ("codex", "claude"):
            profile, _ = builder.load_host_profile(ROOT, host)
            files = {item["target"]: item["source"] for item in profile["resources"]}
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
