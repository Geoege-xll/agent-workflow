"""诊断证据分层回归：文档、版本、实际工具和会话验收不得互相替代。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from lib.harness.task_graph.records import digest
from lib.hosts.capabilities import diagnose
from tests.harness.dispatch.test_dispatch_admission import plugin_fixture, plugin_helper
from tests.harness.dispatch.test_host_events import codex_startup_fixture
from tests.harness.dispatch.test_task_pool import HISTORICAL_ENGINEERING_SHA, freeze_engineering_source
from tests.harness.task_graph.test_task_graph_records import graph
from tests.packaging.test_plugin_delivery import isolated_environment


PACK = Path(__file__).resolve().parents[3]


class ContinuousIntakeCapabilitiesTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="intake-diagnostics-", dir=os.environ.get("AWF_TEST_SCRATCH"))
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name).resolve()

    def test_documented_client_controls_never_grant_actual_messaging_or_runtime_proof(self):
        for host in ("codex", "claude", "antigravity"):
            with self.subTest(host=host), patch("lib.hosts.capabilities.subprocess.run", side_effect=AssertionError("不启动宿主")):
                result = diagnose(host, environment={})
            # 未探测的结果只含插件自有说明。这里没有用户文件名、模型输出或宿主错误需要保留原文。
            self.assertNotRegex(json.dumps(result, ensure_ascii=False), r"[\u3400-\u9fff]")
            intake = result["continuous_intake"]
            self.assertEqual("not_inspected", intake["current_tool_surface"])
            self.assertEqual({"non_interrupting_message": None, "idle_followup": None}, intake["observed_capabilities"])
            self.assertEqual({"message_delivery", "wait_wakeup", "original_task_continuity", "same_agent_followup", "parent_final_lifecycle"},
                             {row["name"] for row in intake["runtime_checks"]})
            for check in intake["runtime_checks"]:
                self.assertEqual("runtime_unverified", check["status"])
                self.assertFalse(check["runtime_verified"])
                self.assertIsNone(check["evidence_ref"])
            features = {row["name"]: row for row in result["documented_capabilities"]}
            if host == "codex":
                self.assertEqual("Enter / Tab", features["cli_mid_turn_input"]["interface"])
                self.assertIn("chatgpt.followUpQueueMode", features["app_followup_behavior"]["boundary"])
                self.assertIn("expectedTurnId", features["app_server_steer"]["boundary"])
            elif host == "antigravity":
                self.assertIn("interrupt", features["running_parent_message"]["boundary"])
                self.assertNotIn("customization_sources", result)
                grill = features["native_grill_me"]
                self.assertEqual(("/grill-me", "native_interview"), (grill["interface"], grill["kind"]))
            self.assertTrue(all(not row["runtime_verified"] for row in features.values()))
        self.assertEqual([], list(self.home.iterdir()))

    def test_observed_version_and_missing_path_keep_all_runtime_cases_unverified(self):
        version = subprocess.CompletedProcess(["codex", "--version"], 0, "codex-cli 0.167.0\n", "")
        with patch("lib.hosts.capabilities.shutil.which", return_value="/fixture/codex"), \
                patch("lib.hosts.capabilities.subprocess.run", return_value=version):
            observed = diagnose("codex", environment={}, probe=True)
        self.assertEqual("source_observed", observed["client"]["evidence_level"])
        self.assertTrue(all(row["status"] == "runtime_unverified" for row in observed["continuous_intake"]["runtime_checks"]))
        with patch("lib.hosts.capabilities.shutil.which", return_value=None):
            missing = diagnose("antigravity", environment={}, probe=True)
        self.assertEqual("not_found", missing["client"]["status"])
        self.assertIn("PATH", missing["continuous_intake"]["client_not_found_scope"])
        self.assertFalse(missing["runtime_verified"])

    def test_actual_doctor_cli_emits_new_diagnostics_without_changing_isolated_home(self):
        """实际管理入口加载新字段；版本探测留给获授权的目标客户端，不代替五项验收。"""
        env = {**isolated_environment(self.home), "USERPROFILE": str(self.home), "CODEX_HOME": str(self.home / ".codex"),
               "CLAUDE_CONFIG_DIR": str(self.home / ".claude"), "GEMINI_CLI_HOME": str(self.home / ".gemini"),
               "AGENT_WORKFLOW_STATE_DIR": str(self.home / "state")}
        with tempfile.TemporaryDirectory() as raw:
            installed = plugin_fixture(Path(raw))
            command = plugin_helper(installed, self.home, "lib/hosts/capabilities.py")
            completed = subprocess.run([*command, "--platform", "codex"], cwd=PACK, env=env,
                                       text=True, capture_output=True, check=False, timeout=20)
        self.assertEqual(0, completed.returncode, completed.stdout + completed.stderr)
        selected = json.loads(completed.stdout)
        self.assertEqual("not_probed", selected["client"]["status"])
        self.assertEqual(5, len(selected["continuous_intake"]["runtime_checks"]))
        self.assertEqual([], list(self.home.iterdir()))

    def test_codex_hook_reconciles_current_bound_results_and_rejects_stale_standards(self):
        """从打包后的官方 Hook 命令验证回收入口。事件和子线程编号均为明确的夹具。"""
        installed = plugin_fixture(self.home)
        project = self.home / "current project"
        (project / "src").mkdir(parents=True)
        state = self.home / "state"
        state.mkdir(mode=0o700)
        # 隔离本端插件数据目录，保留旧覆盖值作为不得回退的对照。
        env = isolated_environment(self.home)
        env.update(PLUGIN_ROOT=str(installed), TMPDIR=str(self.home), AWF_TASK_POOL_STATE_HOME=str(state))
        hooks = json.loads((installed / "hooks/hooks.json").read_bytes())["hooks"]
        session = "01a22506-2713-7550-bc68-97093b6550ed"
        pm_id = f"codex:{session}"
        capacity = ["--configured-subagents", "2", "--configured-writers", "1", "--host-available-subagents", "2"]
        tool = plugin_helper(installed, project, "lib/task_pool_cli.py", native_home=self.home)

        # 绑定和稍后执行的 Hook 提示必须来自同一夹具父会话，不能继承运行测试的宿主身份。
        # 仅给隔离项目和私有测试池的子进程传入夹具环境。
        parent_env = {**env, "CODEX_THREAD_ID": session}

        def run(command, payload=None, *, environment=env, cwd=project, rejected=None):
            result = subprocess.run(command, cwd=cwd, env=environment, text=True, capture_output=True, timeout=30,
                                    input=json.dumps(payload) if payload is not None else None)
            if rejected is not None:
                self.assertEqual((2, ""), (result.returncode, result.stdout), result.stderr)
                self.assertIn(rejected, result.stderr)
                return
            self.assertEqual(0, result.returncode, result.stderr)
            return json.loads(result.stdout)

        def pool(command, *args):
            return run([*tool, command, "--root", str(project), "--pm-id", pm_id, *args])

        def claim(request_id, owned_path):
            payload = graph()
            payload.update(request_id=request_id, active_paths=[], active_semantic_locks=[])
            task = payload["tasks"][0]
            task.pop("controlled_document_projection", None)
            task.update(request_id=request_id, task_type="evidence", owned_paths=[owned_path], semantic_locks=[])
            for document in task["controlled_document_access"]["documents"]:
                document["applies_to"] = [owned_path]
            path = project / f"{request_id}.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            record = ["--record", str(path), "--expect-sha256", digest(path.read_bytes())]
            self.assertEqual("registered", pool("register", *record)["status"])
            receipt = pool("claim", *record, "--request-id", request_id, "--task-id", task["id"], *capacity)
            self.assertEqual("claimed", receipt["status"])
            return path, receipt

        def bind(receipt):
            # 同一 PM 的两个领取使用不同的原生名、调用和子启动回执，保留当前包的身份核验。
            target = receipt["target"]
            creation = [*tool, "host-event", "creation", "--root", str(project), "--pm-id", pm_id,
                        "--record", target["record"], "--request-id", target["request_id"],
                        "--task-id", target["task_id"], "--claim-sha256", receipt["previous_sha256"]]
            waiting = run(creation)
            self.assertEqual("waiting", waiting["status"], waiting)
            args = {**waiting["native_arguments"], "task_name": waiting["fallback_task_name"]}
            child = "/root/" + args["task_name"]
            call_id = "call_" + waiting["dispatch_marker"]
            folder = self.home / ".codex/sessions/2026/12/05"
            parent = folder / f"rollout-2026-12-05T13-00-00-{session}.jsonl"
            _, activity = codex_startup_fixture(folder, owner=session, workspace=project, agent=child,
                acknowledgment=waiting["startup_acknowledgment"], role=args["agent_type"], call_id=call_id)
            rows = [{"type": "response_item", "payload": {"type": "function_call", "namespace": "collaboration",
                     "name": "spawn_agent", "call_id": call_id, "arguments": json.dumps(args)}}, activity,
                    {"type": "response_item", "payload": {"type": "function_call_output", "call_id": call_id,
                     "output": json.dumps({"task_name": child})}}]
            if not parent.exists():
                rows.insert(0, {"type": "session_meta", "payload": {"id": session, "cwd": str(project)}})
            with parent.open("a", encoding="utf-8") as stream:
                stream.writelines(json.dumps(row) + "\n" for row in rows)
            binding = run([*creation, "--native-parent-log", str(parent), "--native-call-id", call_id],
                          environment=parent_env)
            self.assertEqual(("bound", "issued"), (binding["status"], binding["delivery_status"]))
            self.assertEqual(target, binding["target"])
            self.assertEqual({"host": "codex", "agent_id": child}, binding["agent_ref"])
            self.assertEqual(call_id, binding["native_creation_evidence"]["call_id"])
            self.assertEqual(digest(Path(target["record"]).read_bytes()), binding["sha256"])

        def hook(name, **fields):
            event = {"hook_event_name": name, "session_id": session, "cwd": str(project), **fields}
            command = hooks[name][0]["hooks"][0]["command"]
            # 旧父进程指向的资源根不能影响这个物理安装包的规范观察。
            return run(["bash", "-c", command], event,
                       environment={**env, "AGENT_WORKFLOW_PLUGIN_ROOT": str(self.home / "other plugin")})

        hook("SessionStart", source="startup")
        current, current_receipt = claim("current-result", "src/current")
        stop = {"turn_id": "fixture-turn", "stop_hook_active": False,
                "last_assistant_message": "Implement the plan. Work and report are complete."}
        self.assertEqual({}, hook("Stop", **stop))  # 当前未绑定领取不触发结算提醒。
        admission = pool("view", *capacity)["admission"]
        self.assertEqual(1, admission["active_subagents"])
        self.assertEqual(1, admission["unbound_claims"])
        self.assertEqual({"record": str(current), "request_id": "current-result", "task_id": "api"},
                         current_receipt["target"])
        bind(current_receipt)
        bound_bytes = current.read_bytes()
        reminder = hook("Stop", **stop)
        self.assertEqual("block", reminder["decision"])
        self.assertNotIn(stop["last_assistant_message"], reminder["reason"])
        batch_command, = (shlex.split(part) for part in reminder["reason"].split("`")[1::2] if "batch-reports" in part)
        self.assertEqual(["--request-id", "current-result"], batch_command[-2:])

        def snapshot():
            # 空池同样可能返回空报告。检查原件、私有池及目录时间，捕获误写、替换和临时建删。
            return {path: (path.stat().st_mtime_ns, digest(path.read_bytes()) if path.is_file() else None)
                    for root in (state, project, Path(env["PLUGIN_DATA"])) for path in (root, *root.rglob("*"))}

        before = snapshot()
        self.assertEqual({"request_id": "current-result", "reports": [], "errors": [], "candidates": []},
                         run(batch_command, environment=parent_env))
        self.assertEqual(before, snapshot())
        run(batch_command, environment={**env, "CODEX_THREAD_ID": "01a22506-2713-7550-bc68-97093b6550ee"},
            rejected="PM identity differs")
        run(batch_command, environment=parent_env, cwd=project / "src", rejected="project mismatch")
        self.assertEqual(before, snapshot())
        start = hook("SessionStart", source="compact")["hookSpecificOutput"]["additionalContext"]
        self.assertIn(f"Current Codex PM task-pool identity: {pm_id}", start)
        self.assertIn("batch-reports", start)

        old, old_receipt = claim("historical-result", "src/historical")
        bind(old_receipt)
        historical = json.loads(old.read_bytes())
        freeze_engineering_source(historical, HISTORICAL_ENGINEERING_SHA)
        old.write_text(json.dumps(historical), encoding="utf-8")
        unknown_bytes = old.read_bytes()
        self.assertEqual({"systemMessage"}, set(hook("Stop", **stop)))
        rejected = pool("view", *capacity)
        self.assertNotIn(str(old), {row["record"] for row in rejected["tasks"]})
        error, = rejected["errors"]
        self.assertEqual(str(old), error["record"])
        self.assertIn("builtin standards fingerprint is stale", error["error"])
        self.assertEqual(unknown_bytes, old.read_bytes())
        self.assertEqual(bound_bytes, current.read_bytes())


if __name__ == "__main__":
    unittest.main()
