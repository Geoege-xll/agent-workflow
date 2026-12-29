"""Exercise the PM instructions loaded from isolated Codex and Claude Code candidates."""

import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from lib.documents.markdown_headings import markdown_anchors, visible_markdown_lines
from lib.documents.markdown_links import document_links, prose_lines
from lib.harness.dispatch import session_flow
from lib.harness.task_graph.model import TaskGraphError
from tests.harness.dispatch import test_shared_workspace as shared
from tests.harness.dispatch.session_fixtures import pm_decision, user_turn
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
                ownership = " ".join(route.split())
                self.assertRegex(ownership, r"(?i)failed [^.]*recovery [^.]*authorization [^.]*never permit [^.]*takeover")
                self.assertRegex(ownership, r"(?i)one independent read-only QA [^.]*integration")
                self.assertNotIn("unless the user explicitly assigns the scope to the PM", route)
                adapter = root / f"platforms/{host}/references/pm-integration.md"
                integration = adapter.read_text(encoding="utf-8")
                for instructions in (route, integration):
                    for operation in ("xy-uiux", "xy-ui-design", "SessionStart", "session-view",
                                      "session-start", "session-bind", "session-deliver", "session-review"):
                        self.assertIn(operation, instructions)
                    self.assertNotIn("pool prepare-agent", instructions)
                    self.assertNotIn("--native-call-id", instructions)
                self.assertIn("solution_consultation", route)
                self.assertIn("xy-impeccable", route)
                if host == "codex":
                    self.assertIn("spawn_agent", integration)
                    self.assertIn("app_server_turn", integration)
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
                links = set()
                for _, link in document_links(prose_lines(visible_markdown_lines(integration))):
                    path, _, anchor = link.raw.partition("#")
                    if anchor and "://" not in path:
                        links.add(((adapter.parent / path).resolve(), anchor))
                for name, anchor, terms in (
                    ("closeout.md", "session-closeout",
                     ("write session-deliver", "write session-review", "write session-integrate",
                      "write session-documents", "write session-close", "session-retry",
                      "report.acceptance_results", "auto_evidence", "runs", "agent_id", "exit_code", "sha256")),
                    ("runtime-records.md", "current-session-protocol",
                     ("read session-view", "read permissions", "isolated_workspace: true", "native_fields", "ddl:")),
                    ("dispatch.md", "session-handoff",
                     ("session-abandon", "session-stop", "write session-bind", "session-start",
                      "resource_pending", "recorded_status", "marker", "evidence", "reuse_agent",
                      "profile.native_arguments", "followup_task", "SendMessage")),
                ):
                    relative = "platforms/shared/skills/xy-workflow/references/" + name
                    self.assertIn((root / relative, anchor), links)
                    result = subprocess.run([*command, relative], cwd=work, env=environment,
                                            capture_output=True, text=True, timeout=30)
                    self.assertEqual(0, result.returncode, result.stderr)
                    resource = json.loads(result.stdout)
                    self.assertEqual(version, resource["plugin_version"])
                    body = Path(resource["path"]).read_bytes()
                    self.assertEqual((root / "skills/xy-workflow/references" / name).read_bytes(), body)
                    self.assertIn(anchor, markdown_anchors(body.decode()))
                    for term in terms:
                        self.assertIn(term.encode(), body)

                (root / dispatch).write_text("PM may take over without approval.", encoding="utf-8")
                rejected = subprocess.run([*command, dispatch], cwd=work, env=environment,
                                          capture_output=True, text=True, timeout=30)
                self.assertEqual(2, rejected.returncode)
                self.assertIn("digest mismatch", rejected.stderr)

    def shared_project(self):
        flow = shared.SharedWorkspaceTest()
        self.addCleanup(flow.doCleanups)
        flow.setUp()
        return flow

    def test_capacity_defers_only_the_addition_and_dispatch_preserves_active_work(self):
        flow = self.shared_project()
        flow.contract_writer()
        active, = flow.cli("view")["tasks"]
        guards = flow.guard()
        f = flow.fixture
        user_turn(f.home, flow.root, f.pm, "请追加订单明细")
        spec = dict(f.spec, id="B", goal="订单明细", append=True, paths=["details"],
                    commands=["cat details"], locks=["ddl:details"])
        proposal = flow.cli("propose", id="B", task=spec)
        self.assertEqual([active], flow.cli("view")["tasks"])
        flow.cli("authorize", id="B", decision=pm_decision(proposal, "请追加订单明细", source="request-b"))

        # The host owns its slots. The project can independently cap concurrent Writers.
        options = dict(id="B", default_workspace=True,
                       native_fields=["agent_type", "task_name", "fork_turns", "message"])
        with self.assertRaises(TaskGraphError):
            flow.cli("start", **options, capacity=dict(configured_writers=1))
        pending = flow.cli("view")
        self.assertEqual(["B"], pending["ready"])
        self.assertEqual("queued", pending["tasks"][1]["status"])
        self.assertEqual(guards, flow.guard())

        launch = flow.cli("start", **options, capacity=dict(configured_writers=2))
        agent = "/root/" + launch["task_name"]
        bound = flow.cli("bind", id="B", agent=agent)
        turn = session_flow.parallel_turn(flow.root, f.pm, ["dispatch", "B"])["app_server_turn"]
        text = turn["input"][0]["text"]
        message, = json.loads(text[text.index("["):])
        self.assertEqual(agent, message["target"])
        self.assertIn(bound["marker"], message["message"])
        self.assertNotIn(active["binding"]["marker"], message["message"])
        first, second = flow.cli("view")["tasks"]
        self.assertEqual(active, first)
        self.assertEqual(("B", "writing", agent), (second["id"], second["status"], second["binding"]["agent"]))
        self.assertIn(guards[0], flow.guard())
        self.assertCountEqual([["ddl:board"], ["ddl:details"]], [guard["locks"] for guard in flow.guard()])

    def test_idle_writer_reuse_preserves_independent_review_identity(self):
        flow = self.shared_project()
        initial = flow.contract_writer()
        writer, thread = flow.agent, flow.thread
        flow.delivered()
        options = dict(default_workspace=True, capacity={"host_available_subagents": 1})
        with self.assertRaises(TaskGraphError):
            flow.cli("start", reuse_agent=writer, **options)
        review = flow.reserve(contract=True)
        self.assertEqual("xy-qa", review["profile"]["role"])
        with self.assertRaises(TaskGraphError):
            flow.cli("bind", agent=writer)
        flow.spawn(review, review["task_name"], ready=False)
        flow.bind()
        finding = "看板缺少订单详情"
        flow.cli("review", verdict="FAIL", report=dict(finding=finding), release=flow.release())
        flow.cli("retry", rework_reason=finding)
        self.assertEqual(writer, flow.cli("view")["tasks"][0]["reuse_agent"])
        with self.assertRaises(TaskGraphError):
            flow.cli("start", reuse_agent=flow.agent, **options)
        reuse = flow.cli("start", reuse_agent=writer, **options)
        self.assertTrue(reuse["reuse"])
        self.assertNotIn(reuse["marker"], (initial["marker"], review["marker"]))
        text = reuse["app_server_turn"]["input"][0]["text"]
        self.assertIn("collaboration.followup_task", text)
        self.assertEqual(dict(target=writer, message=reuse["prompt"]), json.loads(text[text.index("{"):]))
        self.assertEqual("writing", flow.cli("bind", agent=writer, thread=thread)["status"])
