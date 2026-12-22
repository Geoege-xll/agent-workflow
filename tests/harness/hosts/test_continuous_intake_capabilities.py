"""诊断证据分层回归：文档、版本、实际工具和会话验收不得互相替代。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from lib.hosts.capabilities import diagnose
from tests.harness.dispatch.package_fixtures import plugin_fixture, plugin_helper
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
