"""Claude delegates tool permissions to the host. Exercise business and resource boundaries."""
from contextlib import redirect_stdout
import errno
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.harness.dispatch import harness_cli, private_storage, session_flow as flow, write_guard
from lib.runtime.contracts import Fault, TaskGraphError, fault_details
from lib.runtime.platform_fs import DirectoryLockBusy
from lib.runtime.record_io import digest
from native_config import preference_contract as preferences
from platforms.claude.hooks import session_start as hook
from tests.harness.dispatch.session_fixtures import pm_decision
from tests.harness.dispatch.test_session_flow import NO_DOCS


class ClaudeAuthorizationTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = self.home / "project"
        self.root.mkdir()
        (self.root / "input").write_text("protected")
        self.owner = str(uuid4())
        self.pm = "claude:" + self.owner
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), CLAUDE_PROJECT_DIR=str(self.root),
                                     CLAUDE_CONFIG_DIR=str(self.home / ".claude"), CLAUDE_CODE_SESSION_ID=self.owner,
                                     PLUGIN_DATA="", CLAUDE_PLUGIN_DATA=""))
        self.enterContext(patch("lib.hosts.factory.packaged_host", return_value="claude"))
        self.enterContext(patch.object(flow, "user_storage_root", return_value=self.home / "private"))
        self.enterContext(patch.object(write_guard, "storage_root", return_value=self.home / "guards"))
        self.plan = flow.location(self.root, self.pm) / "plan.json"

    def cli(self, action, *, project=None, compact=False, **data):
        read = action == "view"
        args = ["--compact"] if compact else []
        args.append("session-" + action)
        if not read:
            args.append(json.dumps(data if action == "recover" else {"id": "A", **data}))
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(0, harness_cli.main(project or self.root, {"host": "claude"},
                                                 "read" if read else "write", args))
        return json.loads(out.getvalue())

    def authorize(self, name="A", *, locks=()):
        task = dict(id=name, role="xy-backend", revision=1, goal="实现模块" + name, solution="生成结果",
                    acceptance="检查结果", commands=["cat " + name], paths=[name], inputs=["input"],
                    locks=list(locks), controlled_document_projection=NO_DOCS)
        proposal = self.cli("propose", id=name, task=task)
        self.cli("authorize", id=name, decision=pm_decision(proposal, "同意实现模块" + name))

    def start(self, name="A", *, isolated=False, mode="named", **options):
        if isolated:
            options["isolated_workspace"] = True
        return self.cli("start", id=name, mode=mode, native_fields=["subagent_type", "model", "effort"],
                        claude_version="2.1.332", **options)

    def runs(self, agent, workspace, *, original_agent=None):
        """An individual Claude Bash call and its result, independent of the PM transcript."""
        cid = "toolu_" + uuid4().hex
        identity = dict(sessionId=self.owner, agentId=original_agent or agent, isSidechain=True, cwd=str(workspace))
        call = dict(identity, type="assistant", message=dict(content=[
            dict(type="tool_use", id=cid, name="Bash", input=dict(command="cat A"))]))
        result = dict(identity, type="user", message=dict(content=[
            dict(type="tool_result", tool_use_id=cid, is_error=False, content="ok")]))
        body = (json.dumps(call) + "\n" + json.dumps(result) + "\n").encode()
        path = self.root / (cid + ".jsonl")
        path.write_bytes(body)
        return [dict(agent_id=agent, command="cat A", path=path.name, exit_code=0, sha256=digest(body))]

    def test_host_handles_tools_and_only_pm_receives_approval_context(self):
        hooks = json.loads((Path(hook.__file__).parents[1] / "hooks.json").read_text())["hooks"]
        self.assertNotIn("PreToolUse", hooks)
        self.assertEqual(["^ExitPlanMode$"], [row["matcher"] for row in hooks["PostToolUse"]])
        event = dict(session_id=self.owner, cwd=str(self.root), hook_event_name="PostToolUse",
                     tool_name="ExitPlanMode", tool_use_id="toolu_plan", tool_response=dict(isAgent=False, plan="plan"))
        with patch.object(hook, "package_identity", return_value=("xy-workflow", "source")):
            reply = hook.hook_output(event)
            self.assertEqual({"hookEventName", "additionalContext"}, reply.keys())
            self.assertIn(self.pm, reply["additionalContext"])
            self.assertIn(digest(b"plan"), reply["additionalContext"])
            for changes in (dict(agent_id="qa"), dict(cwd=str(self.home)), dict(is_error=True),
                            dict(tool_name="Write"), dict(hook_event_name="Stop"),
                            dict(hook_event_name="PreToolUse", tool_name="Bash")):
                with self.subTest(changes=changes):
                    self.assertIsNone(hook.hook_output(dict(event, **changes)))
        self.assertFalse(self.plan.exists())

    def test_named_handoff_belongs_to_current_host_project_session_and_task(self):
        self.authorize()
        start = self.start()
        self.assertEqual("xy-workflow:xy-backend", start["profile"]["native_arguments"]["subagent_type"])
        other = self.home / "other"
        other.mkdir()
        with patch("lib.hosts.factory.packaged_host", return_value="codex"), self.assertRaises(TaskGraphError):
            self.cli("bind", agent="writer")
        with patch.dict(os.environ, CLAUDE_CODE_SESSION_ID=str(uuid4())), self.assertRaises(TaskGraphError):
            self.cli("bind", agent="writer")
        for changes in (dict(project=other), dict(id="B"), dict(agent=self.owner)):
            with self.subTest(changes=changes), self.assertRaises(TaskGraphError):
                self.cli("bind", **{"agent": "writer", **changes})
        self.assertEqual("starting", self.cli("view")["tasks"][0]["status"])
        handoff = self.cli("bind", agent="writer")
        self.assertEqual(dict(host="claude", agent="writer", thread=None, marker=start["marker"]),
                         handoff["instructions"]["recipient"])
        self.assertEqual(("A", "xy-backend", ["A"]), tuple(handoff["scope"][k] for k in ("id", "role", "paths")))

    def test_injected_qa_requires_independent_actor_and_original_workspace_and_scope(self):
        self.authorize()
        writer = Path(self.start(isolated=True)["workspace"])
        self.cli("bind", agent="writer")
        (writer / "A").write_text("ok")
        self.assertEqual("awaiting_qa", self.cli("deliver", runs=self.runs("writer", writer))["status"])
        start = self.start(isolated=True, mode="injected")
        profile = start["profile"]
        self.assertEqual(("xy-qa", "general-purpose"), (profile["role"], profile["native_arguments"]["subagent_type"]))
        with self.assertRaises(TaskGraphError):
            self.cli("bind", agent="writer")
        # A generic native selector still carries the approved professional role.
        with flow._plan(self.root, self.pm, write=True) as (state, save):
            state["tasks"]["A"]["binding"]["profile"]["role"] = "xy-backend"
            save()
        with self.assertRaisesRegex(TaskGraphError, "role configuration changed"):
            self.cli("bind", agent="qa")
        with flow._plan(self.root, self.pm, write=True) as (state, save):
            state["tasks"]["A"]["binding"]["profile"] = profile
            save()
        handoff = self.cli("bind", agent="qa")
        self.assertEqual("qa", handoff["instructions"]["recipient"]["agent"])
        workspace = Path(start["workspace"])
        item = dict(task_id="A", item="检查结果", verdict="PASS", finding="结果正确", run_index=0, uncovered_reason="")
        report = dict(agent="qa", acceptance_results=[item])
        valid = self.runs("qa", workspace)
        other = self.home / "other"
        other.mkdir()
        with self.assertRaises(TaskGraphError):
            self.cli("review", project=other, verdict="PASS", report=report, runs=valid)
        for bad_report, runs in ((dict(report, agent="writer"), valid),
                                 (dict(report, acceptance_results=[dict(item, task_id="B")]), valid),
                                 (report, self.runs("qa", writer)),
                                 (report, self.runs("qa", workspace, original_agent="writer"))):
            with self.subTest(report=bad_report, path=runs[0]["path"]), self.assertRaises(TaskGraphError):
                self.cli("review", verdict="PASS", report=bad_report, runs=runs)
        task = private_storage.read_plan(self.plan)["tasks"]["A"]
        self.assertEqual("reviewing", task["status"])
        self.assertNotIn("review", task)
        self.assertEqual("accepted", self.cli("review", verdict="PASS", report=report, runs=valid)["status"])

    def test_preference_sources_and_tool_events_do_not_certify_runtime(self):
        self.authorize()
        selector = "xy-workflow:xy-backend"
        path = preferences.preference_path("claude")
        path.parent.mkdir(parents=True, exist_ok=True)
        project = dict(defaults={}, agents={selector: dict(model="sonnet")})
        path.write_text(json.dumps(dict(preferences.empty_document("claude"), defaults=dict(effort="high"),
                                        projects={str(self.root): project})))
        profile = self.start()["profile"]
        self.assertEqual(("project_agent", "user_default"), (profile["sources"]["model"], profile["sources"]["effort"]))
        self.assertEqual(dict(subagent_type=selector, model="sonnet", effort="high"), profile["native_arguments"])
        self.assertEqual("unverified", self.cli("bind", agent="writer")["feedback"])
        event = dict(session_id=self.owner, cwd=str(self.root), hook_event_name="PreToolUse", tool_name="Write",
                     agent_id="writer", agent_type=selector, model="claude-sonnet-4-6", effort=dict(level="high"))
        self.assertIsNone(hook.hook_output(event))
        (self.root / "A").write_text("ok")
        result = self.cli("deliver", runs=self.runs("writer", self.root))
        self.assertEqual("awaiting_qa", result["status"])
        feedback = json.loads(preferences.feedback_path("claude", selector, self.root).read_text())
        self.assertEqual(("sonnet", "high"), (feedback["requested_model"], feedback["requested_effort"]))
        self.assertEqual(("unverified", None, None, False),
                         tuple(feedback[k] for k in ("status", "model", "effort", "role_verified")))

    def reserve(self):
        self.authorize(locks=["ddl:orders"])
        start = self.start()
        guard, = write_guard.view(self.root)
        self.assertEqual(["ddl:orders"], guard["locks"])
        return start, guard

    def test_contended_directory_preserves_reservation_and_other_pm_can_proceed(self):
        start, guard = self.reserve()
        original = self.plan.read_bytes()
        lock = private_storage.directory_lock

        def immediate(path, **options):
            return lock(path, **dict(options, deadline=0))

        with lock(self.plan.parent), patch.object(private_storage, "directory_lock", immediate):
            with self.assertRaises(DirectoryLockBusy) as busy:
                self.cli("bind", agent="writer")
            self.assertEqual(Fault.BUSY, fault_details(busy.exception)["code"])
            self.assertEqual(original, self.plan.read_bytes())
            with patch.dict(os.environ, CLAUDE_CODE_SESSION_ID=str(uuid4())):
                self.authorize("B")
                self.start("B")
                self.assertEqual("writing", self.cli("bind", id="B", agent="other")["status"])
        self.assertEqual([guard], write_guard.view(self.root))
        self.assertEqual(start["marker"], self.cli("bind", agent="writer")["marker"])

    def test_missing_or_wrong_role_cannot_claim_reserved_work(self):
        _, guard = self.reserve()
        for role in (None, "xy-qa"):
            with flow._plan(self.root, self.pm, write=True) as (state, save):
                profile = state["tasks"]["A"]["binding"]["profile"]
                if role is None:
                    del profile["role"]
                else:
                    profile["role"] = role
                save()
            with self.subTest(role=role), self.assertRaisesRegex(TaskGraphError, "role configuration changed"):
                self.cli("bind", agent="writer")
            state = private_storage.read_plan(self.plan)
            self.assertNotIn("writer", state["agents"])
            self.assertEqual("starting", state["tasks"]["A"]["status"])
            self.assertEqual([guard], write_guard.view(self.root))
        self.assertEqual("inspect_reservation", self.cli("recover")["retained"][0]["next_action"])
        self.assertEqual([guard], write_guard.view(self.root))

    def test_recovery_and_compact_diagnostics_keep_private_locations_and_tokens_local(self):
        _, guard = self.reserve()
        self.cli("bind", agent="writer")
        task = private_storage.read_plan(self.plan)["tasks"]["A"]
        private = str(self.plan.parent / "private-original")
        with patch.object(flow.session_native, "stop_stamp", side_effect=PermissionError(errno.EACCES, "denied", private)):
            result = self.cli("recover")
        self.assertEqual([], result["recovered"])
        retained, = result["retained"]
        self.assertEqual((guard["owner"], Fault.PERMISSION, "doctor_permissions"),
                         (retained["owner"], retained["code"], retained["next_action"]))
        view = self.cli("view", compact=True)
        self.assertTrue(view["compact"])
        binding = view["tasks"][0]["binding"]
        self.assertEqual(("writer", "xy-backend"), (binding["agent"], binding["role"]))
        self.assertNotIn("profile", binding)
        for output in (result, view):
            self.assertNotIn(str(self.home / "private"), json.dumps(output))
            self.assertNotIn(task["guard"]["token"], json.dumps(output))
        self.assertEqual([guard], write_guard.view(self.root))

    def test_corrupt_plan_and_inconsistent_binding_cannot_release_current_guard(self):
        start, guard = self.reserve()
        original = self.plan.read_bytes()
        self.plan.write_bytes(b"{")
        for action in ("bind", "recover"):
            with self.subTest(action=action), self.assertRaises(ValueError):
                self.cli(action, agent="writer")
            self.assertEqual(b"{", self.plan.read_bytes())
            self.assertEqual([guard], write_guard.view(self.root))
        self.plan.write_bytes(original)
        self.cli("bind", agent="writer")
        with flow._plan(self.root, self.pm, write=True) as (state, save):
            state["tasks"]["A"]["binding"]["agent"] = "other"
            save()
        result = self.cli("recover")
        self.assertEqual([], result["recovered"])
        self.assertIn("original Writer identity", result["retained"][0]["reason"])
        with self.assertRaisesRegex(TaskGraphError, "original Writer identity"):
            self.cli("stop", release=dict(marker=start["marker"], evidence="writer stopped"))
        self.assertEqual([guard], write_guard.view(self.root))
        self.assertEqual("writing", self.cli("view")["tasks"][0]["status"])

    def test_isolated_delivery_checks_directory_scope_baseline_and_guard_generation(self):
        self.authorize(locks=["ddl:orders"])
        start = self.start(isolated=True)
        workspace = Path(start["workspace"])
        self.cli("bind", agent="writer")
        (workspace / "A").write_text("ok")
        runs = self.runs("writer", workspace)
        release = dict(marker=start["marker"], evidence="writer stopped")
        guard = private_storage.read_plan(self.plan)["tasks"]["A"]["guard"]
        with self.assertRaisesRegex(TaskGraphError, "workspace"):
            self.cli("deliver", runs=self.runs("writer", self.root), release=release)
        moved = self.home / "original"
        workspace.rename(moved)
        workspace.mkdir()
        with self.assertRaisesRegex(TaskGraphError, "workspace identity"):
            self.cli("deliver", runs=runs, release=release)
        workspace.rmdir()
        moved.rename(workspace)
        extra = workspace / "outside"
        extra.write_text("unapproved")
        with self.assertRaisesRegex(TaskGraphError, "unauthorized isolated change"):
            self.cli("deliver", runs=runs, release=release)
        self.assertFalse((self.root / "outside").exists())
        extra.unlink()
        target = self.root / "A"
        self.assertFalse(target.exists())
        target.write_text("user change")
        with self.assertRaisesRegex(TaskGraphError, "external change before landing"):
            self.cli("deliver", runs=runs, release=release)
        self.assertEqual("user change", target.read_text())
        write_guard.held(self.root, **guard, locks=["ddl:orders"])
        write_guard.release(self.root, **guard, stopped=True)
        replacement = write_guard.acquire(self.root, guard["owner"], ["ddl:orders"])
        for action, data in (("deliver", dict(runs=runs)), ("stop", {})):
            with self.subTest(action=action), self.assertRaisesRegex(TaskGraphError, "stale write guard generation"):
                self.cli(action, release=release, **data)
            write_guard.held(self.root, guard["owner"], replacement, locks=["ddl:orders"])
        self.assertEqual("user change", target.read_text())
        self.assertEqual("protected", (self.root / "input").read_text())
        self.assertEqual("writing", self.cli("view")["tasks"][0]["status"])
