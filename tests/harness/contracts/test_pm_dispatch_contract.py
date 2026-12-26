"""Exercise the PM instructions loaded from isolated Codex and Claude Code candidates."""

import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from tests.packaging.test_plugin_delivery import PACK, builder, isolated_environment


class PMDispatchContractTest(unittest.TestCase):
    def test_host_routes_and_verified_recovery_instructions(self):
        version, _ = builder.read_plugin_version(PACK)
        for host in ("codex", "claude"):
            with self.subTest(host=host), tempfile.TemporaryDirectory() as temporary:
                work = Path(temporary).resolve()
                root = work / host
                archive = builder.build(PACK, work, host)
                builder.unpack_archive(archive, root)
                component = json.loads((root / "plugins/maintenance/component.json").read_bytes())
                manifest = json.loads((root / builder.MANIFESTS[host]).read_bytes())
                self.assertEqual(version, component["version"])
                self.assertEqual(version, manifest["version"])

                # Check what each PM actually receives, including the Claude agent preamble.
                entry = "agents/pm.md" if host == "claude" else "main-session-context.md"
                route = (root / entry).read_text(encoding="utf-8")
                self.assertIn("product/WORKFLOW.md#implementation-ownership", route)
                self.assertIn("failed host/plugin recovery and explicit task authorization", route)
                self.assertIn("one independent read-only QA for final integration", route)
                self.assertNotIn("unless the user explicitly assigns the scope to the PM", route)
                integration = (root / f"platforms/{host}/references/pm-integration.md").read_text(encoding="utf-8")
                for instructions in (route, integration):
                    self.assertIn("xy-uiux", instructions)
                    self.assertIn("xy-ui-design", instructions)
                    self.assertIn("SessionStart", instructions)
                    self.assertIn("session-view", instructions)
                    self.assertNotIn("pool prepare-agent", instructions)
                self.assertIn("Keep A active during discussion of B", route)
                self.assertIn("solution_consultation", route)
                self.assertIn("xy-impeccable", route)
                self.assertIn("actual free slots", route)
                self.assertIn("actual host capacity", integration)
                self.assertIn("session-bind", integration)
                if host == "codex":
                    self.assertIn("session-parallel dispatch A B", integration)
                    self.assertIn("before waiting for any result", integration)
                else:
                    self.assertIn("Wait only for outstanding targets", route)
                    self.assertIn("Do not reread tasks/*.output", route)
                    self.assertIn("Verify original command receipts before acceptance", route)
                    self.assertIn("agentId", integration)
                    self.assertNotIn("worktree-settings", integration)
                    self.assertNotIn("managed_worktree", integration)

                # A stale canonical reference must not authorize a different action from the
                # one in the discovered Skill. Exercise the packaged resolver outside the repo.
                environment = isolated_environment(work / "home")
                command = ["bash", str(root / "lib/python_runtime.sh"), "-B", "-X", "utf8",
                           str(root / "plugins/source_pack.py"), "resource"]
                dispatch = "platforms/shared/skills/xy-workflow/references/dispatch.md"
                for name, terms in (
                    ("closeout.md", ("write session-deliver", "write session-review",
                                     "write session-documents", "write session-close",
                                     "actual native command", "fresh independent Reviewer",
                                     '"auto_evidence":true', "Omit `runs` entirely", "session-retry",
                                     '"phase":"review"', "new joint Reviewer")),
                    ("runtime-records.md", ("read session-view", "read session-parallel",
                                            "isolated_workspace: true", "ddl:shop:orders")),
                    ("dispatch.md", ("session-abandon", "write session-bind", "native parent",
                                     "before waiting", "fresh evidence on every generation",
                                     "When B is approved during A's work")),
                ):
                    relative = "platforms/shared/skills/xy-workflow/references/" + name
                    result = subprocess.run([*command, relative], cwd=work, env=environment,
                                            capture_output=True, text=True, timeout=30)
                    self.assertEqual(0, result.returncode, result.stderr)
                    resource = json.loads(result.stdout)
                    self.assertEqual(version, resource["plugin_version"])
                    body = Path(resource["path"]).read_bytes()
                    self.assertEqual((root / "skills/xy-workflow/references" / name).read_bytes(), body)
                    for term in terms:
                        self.assertIn(term.encode(), body)

                (root / dispatch).write_text("PM may take over without approval.", encoding="utf-8")
                rejected = subprocess.run([*command, dispatch], cwd=work, env=environment,
                                          capture_output=True, text=True, timeout=30)
                self.assertEqual(2, rejected.returncode)
                self.assertIn("digest mismatch", rejected.stderr)
