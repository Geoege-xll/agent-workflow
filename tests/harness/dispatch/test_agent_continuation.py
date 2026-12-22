"""覆盖动作意图/实际能力边界及真实源码、固定中央薄桥消费者；不冒充宿主运行。"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from lib.harness.dispatch.continuation import HOSTS, continuation
from lib.harness.task_graph.model import TaskGraphError
from tests.harness.task_graph.test_task_graph_records import graph
from tests.harness.qa.test_qa_handoff import qa_task_pack


PACK = Path(__file__).resolve().parents[3]
# 本包仅迁移已有非 Windows 成果；真实 CLI 沿用唯一 Python wrapper，不新增平台引导。
PYTHON = ["bash", str(PACK / "lib/python_runtime.sh"), "-B", "-X", "utf8"]


def running_record(host="codex"):
    """复用原有合法图合同，原生ID仅为算法输入，绝不称为真实已派发身份。"""
    record = graph()
    record["tasks"][0].update(state="RUNNING", agent_ref={"host": host, "agent_id": "test-native-id"})
    return record


class ContinuationDecisionTest(unittest.TestCase):
    def test_intent_and_capability_decisions_across_hosts_keep_original_identity(self):
        for host in HOSTS:
            task = running_record(host)["tasks"][0]
            before = copy.deepcopy(task)
            for intent, state, capabilities, action in (
                ("observe", "running", (), "wait"),
                ("observe", "running", ("non_interrupting_message",), "wait"),
                ("progress", "running", (), "wait"),
                ("append", "running", ("idle_followup",), "wait"),
                ("progress", "running", ("non_interrupting_message",), "message"),
                ("append", "running", ("non_interrupting_message",), "message"),
                ("append", "idle", (), "blocked"),
                ("append", "idle", ("idle_followup",), "followup"),
                ("independent", "running", ("non_interrupting_message",), "new_task"),
            ):
                with self.subTest(host=host, intent=intent, state=state, capabilities=capabilities):
                    result = continuation(task, host, state, intent=intent, capabilities=capabilities)
                    self.assertEqual(action, result["action"])
                    self.assertNotRegex(result["advice"] + result["limitations"], r"[\u3400-\u9fff]")
                    self.assertEqual(task["agent_ref"], result["agent_ref"])
                    self.assertEqual(intent == "append", result["acceptance_requires_ack"])
                    self.assertFalse(result["runtime_verified"])
                    if intent == "independent":
                        self.assertFalse(result["reuse_allowed"])
            self.assertEqual(before, task)

    def test_invalid_lifecycle_blocks_even_with_capabilities_or_independent_intent(self):
        for state in ("cancelled", "missing", "unknown", "context_exhausted"):
            for intent in ("progress", "append", "independent"):
                result = continuation(running_record()["tasks"][0], "codex", state, intent=intent,
                                      capabilities=("non_interrupting_message", "idle_followup"))
                self.assertEqual("blocked", result["action"])
        for patch, host in (({"agent_retired": True}, "codex"), ({}, "claude"),
                            ({"state": "BUILD_VERIFIED"}, "codex"), ({"agent_ref": None}, "codex")):
            task = running_record()["tasks"][0]
            task.update(patch)
            result = continuation(task, host, "running", intent="append", capabilities=("non_interrupting_message",))
            self.assertEqual("blocked", result["action"])

    def test_old_api_and_explicit_input_validation(self):
        task = running_record()["tasks"][0]
        for state, action in (("running", "wait"), ("idle", "followup")):
            result = continuation(task, "codex", state)
            self.assertEqual(action, result["action"])
            self.assertNotIn("intent", result)
        for options in ({"intent": "stop"}, {"intent": "append", "capabilities": ("unknown",)},
                        {"intent": "append", "capabilities": ("idle_followup", "idle_followup")},
                        {"capabilities": ("idle_followup",)}, {"intent": "append", "capabilities": "idle_followup"}):
            with self.subTest(options=options), self.assertRaises(TaskGraphError):
                continuation(task, "codex", "running", **options)
