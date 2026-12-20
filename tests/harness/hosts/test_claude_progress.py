"""Verify quiet result recovery through the packaged Claude Code Hook entry."""

import json
from pathlib import Path
import re
import shlex
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.harness.task_graph.records import digest
from tests.harness.dispatch.test_dispatch_admission import plugin_helper
from tests.harness.dispatch.test_task_pool import HISTORICAL_ENGINEERING_SHA, freeze_engineering_source
from tests.harness.task_graph.test_task_graph_init import ADAPTER, BUILTIN_ENGINEERING, decisions
from tests.harness.task_graph.test_task_graph_records import graph
from tests.packaging.test_plugin_delivery import PACK, builder, isolated_environment


SESSION = "57dd272b-12a8-441e-b88c-aa0092695217"
POOL = "lib/task_pool_cli.py"
GRAPH = "lib/task_graph_cli.py"


class ClaudeHookFixture(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.project = self.work / "project"
        self.project.mkdir()
        (self.project / "project.yaml").write_text(ADAPTER, encoding="utf-8")
        (self.project / "src").mkdir()
        self.plugin = self.work / "plugin"
        self.plugin.mkdir()
        builder.unpack_archive(builder.build(PACK, self.work / "archives", "claude"), self.plugin)
        state = self.work / "pool-state"
        state.mkdir(mode=0o700)
        self.env = isolated_environment(self.work)
        self.env.pop("CLAUDE_CODE_SESSION_ID", None)
        self.env.update(TMPDIR=str(self.work), AWF_TASK_POOL_STATE_HOME=str(state),
                        CLAUDE_PLUGIN_ROOT=str(self.plugin), CLAUDE_PROJECT_DIR=str(self.project))

    def helper(self, entry, *args):
        result = subprocess.run([*plugin_helper(self.plugin, self.project, entry, native_home=self.work), *map(str, args)],
                                cwd=self.project, env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(0, result.returncode, result.stderr or result.stdout)
        return json.loads(result.stdout)

    def pool(self, action, *args):
        return self.helper(POOL, action, "--root", self.project, "--pm-id", "claude:" + SESSION, *args)

    def native_hook(self, event, *, project_dir=None, unavailable=False):
        hooks = json.loads((self.plugin / "hooks/hooks.json").read_bytes())["hooks"]
        spec = hooks.get(event["hook_event_name"], [])
        selector = event.get("tool_name", event.get("source", ""))
        commands = [item["command"] for route in spec
                    if re.search(route.get("matcher", ".*"), selector)
                    for item in route["hooks"]]
        if not commands:
            return ""
        self.assertEqual(1, len(commands))
        payload = {"cwd": str(self.project), "session_id": SESSION, **event}
        env = {**self.env, "CLAUDE_PROJECT_DIR": str(project_dir or self.project)}
        hook = subprocess.run(["bash", "-c", commands[0]], cwd=payload["cwd"], env=env, input=json.dumps(payload),
                              capture_output=True, text=True, timeout=30)
        if unavailable:
            self.assertEqual(1, hook.returncode)
            self.assertIn("observation state is unavailable", hook.stderr)
            self.assertEqual("", hook.stdout)
        else:
            self.assertEqual((0, ""), (hook.returncode, hook.stderr))
        return hook.stdout

    def register_worker(self, request, *, folder=None, level="Light"):
        original = (folder or self.project) / f"{request}-task.json"
        source = graph()
        source.update(request_id=request, active_paths=[], active_semantic_locks=[])
        task = source["tasks"][0]
        path = "src/" + request + ".txt"
        task.update(request_id=request, owned_paths=[path], semantic_locks=[request])
        for document in task["controlled_document_access"]["documents"]:
            document["applies_to"] = [path]
        original.write_text(json.dumps(source), encoding="utf-8")
        if level == "Light":
            pack = self.helper(GRAPH, "task", "--input", original, "--task-id", task["id"])
            pack["task"]["workflow_level"] = level
            original.write_text(json.dumps(pack), encoding="utf-8")
        self.pool("register", "--record", original, "--expect-sha256", digest(original.read_bytes()))
        return original, task["id"]

    def claim_and_arm(self, request, *, folder=None, level="Light"):
        original, task_id = self.register_worker(request, folder=folder, level=level)
        scope = ("--record", original, "--request-id", request, "--task-id", task_id)
        receipt = self.pool("claim", *scope, "--expect-sha256", digest(original.read_bytes()),
                            "--configured-subagents", 2, "--configured-writers", 2, "--host-available-subagents", 2)
        self.helper(GRAPH, "scratch", "--root", self.project, "--request-id", request)
        self.pool("arm-claude-observation", *scope, "--expect-sha256", receipt["claimed_sha256"])
        return original, task_id, (*scope, "--claim-sha256", receipt["previous_sha256"]), scope

    def bind_worker(self, creation, agent, status="async_launched"):
        # 从隔离账户的父会话读取配对的 Agent 调用和结果，保留打包入口的现行领取校验。
        waiting = self.helper(POOL, "host-event", "creation", "--root", self.project,
                              "--pm-id", "claude:" + SESSION, *creation)
        self.assertEqual("waiting", waiting["status"], waiting)
        marker = waiting["dispatch_marker"]
        call_id, assistant = "call_" + agent, str(uuid4())
        transcript = self.work / ".claude/projects/fixture-project" / f"{SESSION}.jsonl"
        transcript.parent.mkdir(parents=True, exist_ok=True)
        common = {"sessionId": SESSION, "cwd": str(self.project), "isSidechain": False}
        tool = {"type": "tool_use", "name": "Agent", "id": call_id,
                "input": {"description": marker, "subagent_type": "xy-workflow:xy-backend"}}
        rows = [{**common, "type": "assistant", "uuid": assistant, "message": {"content": [tool]}},
                {**common, "type": "user", "parentUuid": assistant, "sourceToolAssistantUUID": assistant,
                 "message": {"content": [{"type": "tool_result", "tool_use_id": call_id, "is_error": False}]},
                 "toolUseResult": {"agentId": agent, "status": status, "description": marker}}]
        if status == "completed":
            rows[-1]["toolUseResult"].update(totalToolUseCount=0, content=[{"type": "text", "text": "READY"}])
        with transcript.open("a", encoding="utf-8") as stream:
            stream.writelines(json.dumps(row) + "\n" for row in rows)
        bound = self.helper(POOL, "host-event", "creation", "--root", self.project,
                            "--pm-id", "claude:" + SESSION, *creation,
                            "--native-parent-log", transcript, "--native-call-id", call_id)
        self.assertEqual(("bound", {"host": "claude", "agent_id": agent}),
                         (bound["status"], bound.get("agent_ref")), bound)


class ClaudeProgressTest(ClaudeHookFixture):
    def test_codex_resume_instruction_observes_the_same_empty_pool_boundary(self):
        # 两端必须各自通过本包的 SessionStart 命令进入只读视图。复用隔离项目，
        # 不让 Codex 从 Claude 的环境或未核验的工作目录推断原 PM。
        plugin = self.work / "Codex's plugin"
        plugin.mkdir()
        builder.unpack_archive(builder.build(PACK, self.work / "archives", "codex"), plugin)
        route, = json.loads((plugin / "hooks/hooks.json").read_bytes())["hooks"]["SessionStart"]
        handler, = route["hooks"]
        env = {**self.env, "PLUGIN_ROOT": str(plugin)}
        event = {"hook_event_name": "SessionStart", "source": "compact", "session_id": SESSION,
                 "cwd": str(self.project)}
        start = subprocess.run(["bash", "-c", handler["command"]], cwd=self.project, env=env,
                               input=json.dumps(event), capture_output=True, text=True, timeout=30)
        self.assertEqual(0, start.returncode, start.stderr)
        context = json.loads(start.stdout)["hookSpecificOutput"]["additionalContext"]
        pm = "codex:" + SESSION
        self.assertIn(pm, context)
        self.assertNotIn("delivery_credential", context)
        self.assertLessEqual(len(context.encode("utf-8")), handler["additionalContextLimit"] * 4)
        command, = (line for line in context.splitlines() if line.startswith("/bin/bash -p "))
        record, = (Path(env["PLUGIN_DATA"]) / "sessions").glob("*.json")
        self.assertEqual(["/bin/bash", "-p", str(plugin / "plugins/xy-harness"),
                          "read", "--session-data", str(record), "resume-view", "--display", "concise"],
                         shlex.split(command))
        # 隔离进程没有原生线程，不能拿事件文本或 Claude 的会话冒充 Codex PM。
        denied = subprocess.run(["bash", "-c", command], cwd=self.project, capture_output=True, text=True,
                                env={**env, "CLAUDE_CODE_SESSION_ID": SESSION}, timeout=30)
        self.assertEqual(2, denied.returncode, denied.stderr)
        self.assertIn("native PM", denied.stderr)
        # 用既有包内入口对照原项目空池，确认拦截来自身份校验而非项目或任务池损坏。
        preview = subprocess.run([*plugin_helper(plugin, self.project, POOL), "resume-view", "--root", self.project,
                                  "--pm-id", pm], cwd=self.project, env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(0, preview.returncode, preview.stderr)
        empty = json.loads(preview.stdout)
        self.assertEqual(("observed", [], []), (empty["status"], empty["in_flight"], empty["blockers"]))

    def test_current_package_routes_only_its_native_pm_and_exact_approved_revision(self):
        # Run the actual packaged hook command. Paths in the payload are references, not Hook input files.
        start = {"hook_event_name": "SessionStart", "source": "startup", "agent_type": "xy-workflow:pm",
                 "transcript_path": str(self.work / "unused transcript.jsonl")}
        native = json.loads(self.native_hook(start))["hookSpecificOutput"]
        self.assertEqual("SessionStart", native["hookEventName"])
        values, route = native["additionalContext"].split(": ", 1)[1].split(". For an explicit", 1)
        actual = json.loads(values)
        self.assertEqual("claude:" + SESSION, actual["pm_id"])
        self.assertEqual(str(self.project), actual["project_root"])
        self.assertEqual(str(self.plugin), actual["plugin_root"])
        manifest = json.loads((self.plugin / ".claude-plugin/plugin.json").read_bytes())
        self.assertEqual((manifest["name"], manifest["version"]), (actual["plugin_name"], actual["plugin_version"]))
        self.assertIn("Skill xy-workflow:xy-workflow first", route)
        launcher = ["/bin/bash", "-p", str(self.plugin / "plugins/xy-harness")]
        sessions = Path(self.env["CLAUDE_PLUGIN_DATA"]) / "sessions"
        record, = sessions.glob("*.json")
        read = [*launcher, "read", "--session-data", str(record), "--pm-id", "claude:" + SESSION]
        inspect, = (line for line in route.splitlines() if line.startswith("/bin/bash -p "))
        self.assertEqual([*read, "permissions"], shlex.split(inspect))
        plan = subprocess.run(["bash", "-c", inspect], cwd=self.project, env=self.env,
                              text=True, capture_output=True, timeout=30)
        self.assertEqual(0, plan.returncode, plan.stderr)
        self.assertEqual(str(self.project), json.loads(plan.stdout)["project"])
        self.assertEqual([], list(Path(self.env["AWF_TASK_POOL_STATE_HOME"]).iterdir()))
        for rejected in ({"agent_type": "other:pm"}, {"agent_type": "pm"}, {"agent_id": "child-id"},
                         {"agent_type": "xy-workflow:xy-backend"}, {"session_id": "other-session"}):
            with self.subTest(rejected=rejected):
                self.assertEqual("", self.native_hook({**start, **rejected}))

        new_id = "f3e0672f-49cd-4dd0-9371-9acc74369a17"
        cleared = self.native_hook({**start, "source": "clear", "session_id": new_id})
        self.assertIn("claude:" + new_id, cleared)
        self.assertNotIn(SESSION, cleared)
        self.assertNotIn("settle-result", cleared)
        self.assertNotIn("settle-result", route)
        # 使用带引号和空格的真实项目目录验证恢复入口。无登记时只能得到空视图，
        # 不能猜任务、发放凭据或创建结算产物。
        project = self.work / "PM's project"
        project.mkdir()
        (project / "project.yaml").write_text(ADAPTER, encoding="utf-8")
        state = Path(self.env["CLAUDE_PLUGIN_DATA"]) / "task-pools"
        before = set(state.rglob("*"))
        earlier = set(sessions.iterdir())
        for source in ("resume", "compact"):
            recovered = self.native_hook({**start, "source": source, "cwd": str(project)}, project_dir=project)
            context = json.loads(recovered)["hookSpecificOutput"]["additionalContext"]
            self.assertNotIn("delivery_credential", context)
            self.assertNotIn("settle-result", context)
            command, = (line for line in context.splitlines() if line.startswith("/bin/bash -p "))
            resumed, = set(sessions.iterdir()) - earlier
            read[5] = str(resumed)
            self.assertEqual([*read, "resume-view", "--display", "concise"], shlex.split(command))
        preview = subprocess.run(["bash", "-c", command], env={**self.env, "CLAUDE_PROJECT_DIR": str(project)},
                                 cwd=project, capture_output=True, text=True, timeout=30)
        self.assertEqual(0, preview.returncode, preview.stderr or preview.stdout)
        empty = json.loads(preview.stdout)
        self.assertEqual("observed", empty["status"])
        self.assertEqual("concise", empty["display"])
        for field in ("in_flight", "blockers", "accepted", "pending_reporting"):
            self.assertEqual([], empty[field])
        self.assertEqual(before, set(state.rglob("*")))
        self.assertNotIn("resume-view", cleared)
        self.assertNotIn("resume-view", route)

        draft = "# Draft revision\nUser changed the scope.\n"
        approved = "# 已批准修订\nOnly the confirmed scope.\n"
        plan_path = self.work / "unread native plan.md"
        approval = {"hook_event_name": "PostToolUse", "agent_type": start["agent_type"],
                    "tool_name": "ExitPlanMode", "tool_use_id": "call_current_exact_approval",
                    "tool_input": {"plan": draft}, "permission_mode": "plan",
                    "tool_response": {"plan": approved, "filePath": str(plan_path), "isAgent": False}}
        continued = json.loads(self.native_hook(approval))["hookSpecificOutput"]
        self.assertEqual("PostToolUse", continued["hookEventName"])
        context = continued["additionalContext"]
        values = context.split("Approval facts: ", 1)[1].split(". Continue", 1)[0]
        self.assertEqual({"pm_id": "claude:" + SESSION, "project_root": str(self.project),
                          "tool_use_id": approval["tool_use_id"], "native_plan_path": str(plan_path),
                          "approved_plan_sha256": digest(approved.encode("utf-8"))}, json.loads(values))
        self.assertNotIn(draft, context)
        self.assertNotIn(approved, context)
        self.assertFalse(plan_path.exists())
        supported_without_path = self.native_hook({**approval, "tool_response": {"plan": approved, "isAgent": False}})
        self.assertIn(digest(approved.encode("utf-8")), supported_without_path)
        self.assertNotIn("native_plan_path", supported_without_path)
        for rejected in ({"hook_event_name": "PostToolUseFailure"}, {"is_error": True}, {"agent_id": "child"},
                         {"tool_response": "User rejected the plan"}, {"tool_use_id": ""},
                         *({"tool_response": {**approval["tool_response"], **invalid}} for invalid in (
                             {"plan": None}, {"filePath": "relative-plan.md"}, {"isAgent": True},
                             {"awaitingLeaderApproval": True}))):
            with self.subTest(rejected=rejected):
                self.assertEqual("", self.native_hook({**approval, **rejected}))
        self.assertEqual(0, self.pool("view")["registered_records"])

        # 原生 Hook 只提供当前同会话回执定位。旧版本以及其它 PM 的结果不会写入待派原件。
        stale = {**approval, "tool_use_id": "call_earlier_revision",
                 "tool_response": {**approval["tool_response"], "plan": draft}}
        old_context = self.native_hook(stale)
        self.assertIn(digest(draft.encode("utf-8")), old_context)
        self.assertNotIn(digest(approved.encode("utf-8")), old_context)
        other_pm_context = self.native_hook({**approval, "session_id": new_id})
        self.assertIn("claude:" + new_id, other_pm_context)
        self.assertNotIn(SESSION, other_pm_context)
        self.assertEqual("", self.native_hook({**approval, "cwd": str(self.work)}))

        # 模拟 PM 已核对当前用户决定后走打包的正常接单入口，测试不把 Hook 提示当批准。
        chosen = decisions()
        chosen.update(request_id="native-approved", requirements_fingerprint=digest(approved.encode("utf-8")))
        chosen["standards"]["required_engineering_rule_ids"] = ["eng-common-005"]
        chosen["standards"]["leaves"] = chosen["standards"]["leaves"][:1]
        current_task = chosen["tasks"][0]
        current_task.update(selected_standards=[BUILTIN_ENGINEERING], owned_paths=["src/approved.py"])
        for request, gates in (("unrelated-pending", []), (chosen["request_id"], ["requirements_approved"])):
            selected = {**chosen, "request_id": request, "approved_gates": gates}
            if not gates:
                selected["tasks"] = [{**current_task, "owned_paths": ["src/other.py"]}]
            decision_path = self.project / f"{request}-decisions.json"
            decision_path.write_text(json.dumps(selected), encoding="utf-8")
            original = self.project / f"{request}.json"
            initialized = self.helper(GRAPH, "init", "--root", self.project, "--input", decision_path,
                                      "--output", original)
            self.pool("register", "--record", original, "--expect-sha256", initialized["sha256"])
        pending = self.project / "unrelated-pending.json"
        current = self.project / "native-approved.json"
        pending_body = pending.read_bytes()
        current_body = current.read_bytes()
        self.native_hook(stale)
        self.native_hook({**approval, "session_id": new_id})
        self.native_hook(approval)
        self.assertEqual((pending_body, current_body), (pending.read_bytes(), current.read_bytes()))
        self.assertEqual([], self.helper(GRAPH, "ready", "--input", pending)["ready"])
        self.assertEqual(["api"], self.helper(GRAPH, "ready", "--input", current)["ready"])
        claim = self.pool("claim", "--record", current, "--request-id", chosen["request_id"],
                          "--task-id", "api", "--expect-sha256", digest(current_body),
                          "--configured-subagents", 1, "--configured-writers", 1, "--host-available-subagents", 1)
        self.assertEqual(chosen["request_id"], claim["target"]["request_id"])

        (self.plugin / "agents/pm.md").write_text("different source", encoding="utf-8")
        self.assertEqual("", self.native_hook(start))
        self.assertEqual("", self.native_hook(approval))

    def test_a_managed_worker_can_use_tools_only_after_its_own_original_is_bound(self):
        agent = "a4d2c8f1e0b3a297"
        current, _, claim, _ = self.claim_and_arm("bound-native-worker")
        legacy, _, _, _ = self.claim_and_arm("legacy-occupied-worker")
        worker = {"hook_event_name": "PreToolUse", "tool_name": "Read", "agent_id": agent,
                  "agent_type": "xy-workflow:xy-backend", "tool_input": {"file_path": "src/one"}}

        def assert_deferred(event, **kwargs):
            specific = json.loads(self.native_hook(event, **kwargs))["hookSpecificOutput"]
            self.assertEqual("deny", specific["permissionDecision"])
            return specific["permissionDecisionReason"]

        past = json.loads(legacy.read_bytes())
        frozen = legacy.read_bytes()

        self.assertIn("[no_match]", assert_deferred(worker))
        self.bind_worker(claim, agent)
        current_body = current.read_bytes()
        view = self.pool("view", "--configured-subagents", 2, "--configured-writers", 2,
                         "--host-available-subagents", 2)
        self.assertEqual([], view["errors"])
        self.assertEqual(2, view["admission"]["active_writers"])
        self.assertEqual(1, view["admission"]["unbound_claims"])
        self.assertEqual(frozen, legacy.read_bytes())
        self.assertEqual("", self.native_hook(worker))
        for different in ({"agent_id": "other-agent"}, {"agent_type": "xy-workflow:xy-qa"},
                          {"session_id": "a4d2c8f1-e0b3-4a29-9a4d-2c8f1e0b3a29"}):
            with self.subTest(different=different):
                self.assertIn("[no_match]", assert_deferred({**worker, **different}))
        neighboring = self.work / "another project"
        neighboring.mkdir()
        assert_deferred({**worker, "cwd": str(neighboring)})
        assert_deferred({**worker, "cwd": str(neighboring)}, project_dir=neighboring)
        for unrelated in ("Explore", "another-plugin:xy-backend", "xy-workflow:pm"):
            with self.subTest(unrelated=unrelated):
                self.assertEqual("", self.native_hook({**worker, "agent_type": unrelated}))

        # 未结算且占用中的原件仍须核对。Hook 只返回失败类别，私有诊断保留在池读回。
        tampered = json.loads(frozen)
        tampered["task"]["agent_alias"] = "root-backend-replaced"
        unknown_sha = HISTORICAL_ENGINEERING_SHA
        freeze_engineering_source(past, unknown_sha)
        for record, error_text in (
            (past, "builtin standards fingerprint is stale"),
            (tampered, "registered task identity or execution root changed"),
        ):
            with self.subTest(reason=error_text):
                legacy.write_text(json.dumps(record), encoding="utf-8")
                attempted = legacy.read_bytes()
                error, = self.pool("view")["errors"]
                self.assertEqual(str(legacy), error["record"])
                self.assertIn(error_text, error["error"])
                reason = assert_deferred(worker)
                self.assertIn("[invalid_record]", reason)
                self.assertNotIn(str(legacy), reason)
                self.assertNotIn(unknown_sha, reason)
                self.assertEqual(attempted, legacy.read_bytes())
                self.assertEqual(current_body, current.read_bytes())

    def test_full_writer_stop_waits_for_original_binding_and_keeps_the_claim(self):
        stop = {"hook_event_name": "Stop", "stop_hook_active": False, "background_tasks": [], "session_crons": []}
        self.native_hook({"hook_event_name": "SessionStart", "source": "startup", "agent_type": "xy-workflow:pm"})
        original, _, creation, _ = self.claim_and_arm("launch", level="Full")
        before = original.read_bytes()
        checkpoint, = self.pool("resume-view")["qa_checkpoints"]
        self.assertEqual("reviewer_required", checkpoint["phase"])
        self.assertEqual("binding_pending", checkpoint["writers"][0]["phase"])
        self.assertEqual("", self.native_hook(stop))
        self.assertEqual(before, original.read_bytes())
        self.bind_worker(creation, "abc12345678901234")
        context = json.loads(self.native_hook(stop))["hookSpecificOutput"]["additionalContext"]
        self.assertIn("--request-id launch", context)
        self.assertIn("Do not delegate", context)
        self.assertIn("report the blocker directly", context)

    def test_foundation_stop_waits_for_qa_binding_after_verified_writer(self):
        from tests.harness.qa.test_foundation_qa import graph as foundation_graph

        self.native_hook({"hook_event_name": "SessionStart", "source": "startup", "agent_type": "xy-workflow:pm"})
        source = foundation_graph(self.project)
        original = self.project / "foundation.json"
        original.write_text(json.dumps(source))
        self.pool("register", "--record", original, "--expect-sha256", digest(original.read_bytes()))
        scope = ("--record", original, "--request-id", source["request_id"], "--task-id", "qa")
        self.pool("claim", *scope, "--expect-sha256", digest(original.read_bytes()),
                  "--configured-subagents", 2, "--configured-writers", 2, "--host-available-subagents", 2)
        checkpoint, = self.pool("resume-view")["qa_checkpoints"]
        self.assertEqual("binding_pending", checkpoint["phase"])
        self.assertEqual(["build_verified"], [row["phase"] for row in checkpoint["writers"]])
        before = original.read_bytes()
        stop = {"hook_event_name": "Stop", "stop_hook_active": False, "background_tasks": [], "session_crons": []}
        self.assertEqual("", self.native_hook(stop))
        self.assertEqual(before, original.read_bytes())
        self.assertEqual([checkpoint], self.pool("resume-view")["qa_checkpoints"])

    def test_quiet_stop_points_only_the_original_pm_to_pending_full_qa(self):
        from tests.harness.dispatch.test_writer_qa_handoff import writer_graph

        stop = {"hook_event_name": "Stop", "stop_hook_active": False, "background_tasks": [], "session_crons": []}
        self.native_hook({"hook_event_name": "SessionStart", "source": "startup", "agent_type": "xy-workflow:pm"})
        record, = (Path(self.env["CLAUDE_PLUGIN_DATA"]) / "sessions").glob("*.json")
        self.assertEqual("", self.native_hook(stop))
        original = self.project / "full.json"
        source, _ = writer_graph(self.project)
        source["tasks"][0].update(state="BUILD_VERIFIED", agent_ref={"host": "claude", "agent_id": "writer"})
        original.write_text(json.dumps(source))
        before = original.read_bytes()
        launcher = ["/bin/bash", "-p", str(self.plugin / "plugins/xy-harness")]
        identity = ["--session-data", str(record), "--pm-id", "claude:" + SESSION]
        register = [*identity, "register", "--record", original, "--expect-sha256", digest(before)]
        # 同一登记参数在只读模式必须被拒绝，显式写入后才应观察到原请求。
        denied = subprocess.run([*launcher, "read", *register], cwd=self.project, env=self.env,
                                text=True, capture_output=True, timeout=30)
        self.assertEqual(2, denied.returncode, denied.stderr)
        self.assertIn("register", denied.stderr)
        self.assertEqual("", self.native_hook(stop))
        registered = subprocess.run([*launcher, "write", *register], cwd=self.project, env=self.env,
                                    text=True, capture_output=True, timeout=30)
        self.assertEqual(0, registered.returncode, registered.stderr)
        self.assertEqual("registered", json.loads(registered.stdout)["status"])
        for invalid in ({"session_id": "someone-else"}, {"agent_id": "writer"}, {"stop_hook_active": True},
                        {"stop_hook_active": "false"}, {"session_crons": None}, {"background_tasks": ["active"]},
                        {"cwd": str(self.work)}):
            with self.subTest(invalid=invalid):
                self.assertEqual("", self.native_hook({**stop, **invalid}))
        with patch.dict(self.env, CLAUDE_CODE_SESSION_ID=str(uuid4())):
            self.assertEqual("", self.native_hook(stop))
        notice = json.loads(self.native_hook({**stop, "cwd": str(self.project / "src"),
                                              "last_assistant_message": "private PASS"}))
        self.assertEqual({"hookSpecificOutput"}, set(notice))
        context = notice["hookSpecificOutput"]["additionalContext"]
        self.assertNotIn("private PASS", context)
        self.assertEqual("", self.native_hook(stop))
        self.assertNotIn("claude-observation", context)
        command = shlex.split(context.split("`")[1])
        self.assertEqual([*launcher, "read", *identity, "--project", str(self.project), "resume-view",
                          "--request-id", source["request_id"]], command)
        # 在子目录消费 Stop 提示仍须命中原项目，不能将相邻项目或其他 PM 的空池误判为无待办。
        folder = self.project / "src"
        for override, reason in (({"CLAUDE_PROJECT_DIR": str(folder)}, "project mismatch"),
                                 ({"CLAUDE_CODE_SESSION_ID": str(uuid4())}, "PM identity")):
            denied = subprocess.run(command, cwd=folder, env={**self.env, **override},
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(2, denied.returncode, denied.stderr)
            self.assertIn(reason, denied.stderr)
        result = subprocess.run(command, cwd=folder, env=self.env, capture_output=True, check=True, timeout=30)
        view = json.loads(result.stdout)
        self.assertEqual("qa_scope_required", view["qa_checkpoints"][0]["phase"])
        self.assertEqual([], view["accepted"])
        self.assertEqual(before, original.read_bytes())
        source["tasks"][-1]["state"] = "BLOCKED"
        original.write_text(json.dumps(source))
        self.assertEqual("", self.native_hook(stop))
        original.write_bytes(before)
        cache, = Path(self.env["CLAUDE_PLUGIN_DATA"]).rglob("qa-stop.json")
        saved = cache.read_bytes()
        for bad in (b"{", b'{"bad":1}'):
            cache.write_bytes(bad)
            for _ in range(2):
                self.native_hook(stop, unavailable=True)
            self.assertEqual(bad, cache.read_bytes())
            self.assertFalse(self.pool("resume-view")["accepted"])
        cache.write_bytes(saved)
        self.assertIn("resume-view", self.native_hook(stop))
        self.assertEqual("", self.native_hook(stop))

    def test_quiet_stop_recovers_only_the_current_bound_background_result(self):
        request, agent = "quiet-background", "background-agent"
        # Claude 的 cwd 可随 cd 改变。父子事件仍需在启动时的项目池恢复。
        cwd = str(self.project / "src")
        stop = {"hook_event_name": "Stop", "cwd": cwd, "stop_hook_active": False,
                "background_tasks": [], "session_crons": []}

        def agent_return(identity, status):
            return {"hook_event_name": "PostToolUse", "cwd": cwd, "tool_name": "Agent",
                    "tool_use_id": "call_" + identity,
                    "tool_response": {"agentId": identity, "status": status}}

        def child_stop(identity):
            return {"hook_event_name": "SubagentStop", "cwd": cwd, "agent_id": identity,
                    "transcript_path": str(self.work / f"{SESSION}.jsonl"),
                    "agent_transcript_path": str(self.work / SESSION / "subagents" / f"agent-{identity}.jsonl"),
                    "last_assistant_message": "private child result body"}

        other, _, other_claim, _ = self.claim_and_arm("quiet-foreground")
        self.bind_worker(other_claim, "foreground-agent", "completed")
        self.assertEqual("", self.native_hook(agent_return("foreground-agent", "completed")))
        self.assertEqual("", self.native_hook(stop))
        other_body = other.read_bytes()

        original, task_id, claim, scope = self.claim_and_arm(request)
        self.assertEqual("", self.native_hook(agent_return(agent, "async_launched")))
        self.assertEqual("", self.native_hook(child_stop("different-agent")))
        self.assertEqual("", self.native_hook(stop))
        self.assertEqual("", self.native_hook(child_stop(agent)))
        self.assertEqual("", self.native_hook(stop))  # The original claim still awaits its native binding.
        self.bind_worker(claim, agent)
        original_body = original.read_bytes()

        for event in ({**stop, "session_id": "other-session"}, {**stop, "stop_hook_active": True},
                      {**stop, "cwd": str(self.work)},
                      {**stop, "background_tasks": [{"type": "subagent", "id": agent}]},
                      {**stop, "session_crons": [{"id": "other-timer"}]},
                      {**stop, "session_crons": None}):
            with self.subTest(event=event):
                self.assertEqual("", self.native_hook(event))

        output = json.loads(self.native_hook({**stop, "last_assistant_message": "private parent message"}))
        self.assertEqual({"hookSpecificOutput"}, set(output))
        payload = output["hookSpecificOutput"]
        self.assertEqual({"hookEventName", "additionalContext"}, set(payload))
        self.assertEqual("Stop", payload["hookEventName"])
        context = payload["additionalContext"]
        self.assertNotIn("private child result body", context)
        self.assertNotIn("private parent message", context)
        self.assertEqual([{"agent_id": agent, "record": str(original), "request_id": request, "task_id": task_id}],
                         json.loads(context.split("Current run identities: ", 1)[1]))
        self.assertEqual("", self.native_hook({**stop, "stop_hook_active": True}))
        self.assertEqual("", self.native_hook(stop))  # The same armed run receives one reminder.
        self.assertEqual((original_body, other_body), (original.read_bytes(), other.read_bytes()))
        observed = self.pool("claude-observation", *scope)
        self.assertEqual("observed", observed["status"])
        self.assertEqual("claude:" + SESSION, observed["claude_completion"]["pm_id"])
        self.assertEqual("", self.native_hook({**stop, "cwd": str(self.work)}))
        self.assertEqual(observed, self.pool("claude-observation", *scope))

        # 观察到子运行终态之后，任务占用仍由结算处理，宿主当下可用名额仍由实际准入输入决定。
        capacity = ("--configured-subagents", 3, "--configured-writers", 3, "--host-available-subagents")
        for native_slots in (0, 1):
            admission = self.pool("view", *capacity, native_slots)["admission"]
            self.assertEqual(2, admission["active_writers"])
            self.assertEqual(native_slots, admission["remaining_subagent_slots"])
