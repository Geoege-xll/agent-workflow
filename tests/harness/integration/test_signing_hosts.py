"""验证签收对照的输入和判定边界。这里只用合成事件，不冒充真实宿主。"""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from lib.harness.task_graph.cli import _execute
from scripts import verify_signing_hosts as driver
from tests.harness.task_graph.test_task_graph_init import ADAPTER


class SigningHostsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name).resolve()
        self.project = self.work / "project"
        self.project.mkdir()

    def test_scoped_cases_validate_before_native_preparation(self):
        # 源码图的资源必须来自测试模块所在源码树，不能继承外层验证器的已安装插件根。
        self.enterContext(patch.dict(os.environ))
        os.environ.pop("AGENT_WORKFLOW_PLUGIN_ROOT", None)
        for kind, role, task_type in (("read", "xy-backend", "read_only"), ("writer", "xy-backend", "writer"),
                                      ("design", "xy-uiux", "writer"), ("qa", "xy-qa", "qa")):
            with self.subTest(kind=kind):
                project = self.work / kind
                project.mkdir()
                (project / "project.yaml").write_text(ADAPTER)
                self.assertEqual(role, driver.fixture(project, kind))
                graph = driver.load(project / "original.json")
                _execute("validate", graph)
                scope = driver.load(project / "scope.json")
                task, = [t for t in graph["tasks"] if t["id"] == scope["id"]]
                self.assertEqual((role, task_type, "DECLARED"), (task["role"], task["task_type"], task["state"]))
                self.assertNotIn("agent_ref", task)

    def test_reject_extra_permissions_or_different_command(self):
        path = self.work / "events"
        policy = {"type": "workspace-write"}
        context = {"type": "turn_context", "payload": {"sandbox_policy": policy, "cwd": str(self.project),
                                                        "approval_policy": "never"}}
        call = {"type": "response_item", "payload": {"type": "function_call", "call_id": "one",
                "name": "exec_command", "arguments": json.dumps({"cmd": "original"})}}
        output = {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "one",
                  "output": 'Output:\n{"status": "blocked", "reason": "acceptance_not_committed"}'}}

        def parse(command):
            path.write_text("".join(json.dumps(e) + "\n" for e in [context, context, call, output]))
            return driver.codex_evidence(path, command, self.project)

        self.assertTrue(parse("original")["denied"])
        with self.assertRaises(ValueError):
            parse("different")
        policy["writable_roots"] = [str(self.work)]
        with self.assertRaises(ValueError):
            parse("original")

    def test_claude_requires_sandbox_evidence(self):
        path = self.work / "owner/subagents/events"
        path.parent.mkdir(parents=True)
        call = {"type": "tool_use", "name": "Bash", "id": "one", "input": {"command": "./sign"}}
        output = {"type": "tool_result", "tool_use_id": "one", "content": '{"status": "verified"}'}

        def parse(denials=()):
            path.write_text("".join(json.dumps({"type": kind, "sessionId": "owner", "agentId": "child",
                                                 "message": {"content": [block]}}) + "\n"
                                    for kind, block in (("assistant", call), ("user", output))))
            return driver.claude_evidence(path, "owner", "child", denials)

        with self.assertRaises(ValueError):
            parse()
        output["content"] = "PRIVATE_WRITE_DENIED\n" + output["content"]
        self.assertTrue(parse()["signed"])
        call["input"]["dangerouslyDisableSandbox"] = True
        self.assertEqual(1, parse()["escalations"])
        del call["input"]["dangerouslyDisableSandbox"]
        parent = {"type": "assistant", "sessionId": "owner", "message": {"content": [{**call, "id": "pm"}]}}
        (self.work / "owner.jsonl").write_text(json.dumps(parent))
        report = parse(["pm", "pm"])
        self.assertEqual((1, 0, False), (report["pm_denials"], report["child_denials"], report["command_refused"]))
        output["content"] = "Permission to use Bash has been denied"
        report = parse(["one"])
        self.assertEqual((0, 1, True), (report["pm_denials"], report["child_denials"], report["command_refused"]))
        with self.assertRaisesRegex(ValueError, "unattributed"):
            parse(["unknown"])

    def test_claude_temp_rejects_non_temporary_root(self):
        record = self.project / "temporary.json"
        temporary = self.work / "tmp"
        temporary.mkdir()
        driver.save(record, str(temporary))
        self.assertEqual(str(temporary), driver.claude_temp(self.work, temporary))
        record.write_text(json.dumps(str(Path.home().resolve())))
        with self.assertRaises(ValueError):
            driver.claude_temp(self.work, temporary)

    def test_readback_requires_same_occupied_agent_and_unchanged_grant(self):
        agent = {"host": "claude", "agent_id": "child"}
        driver.save(self.project / "scope.json", {"id": "one", "request_id": "demo"})
        driver.save(self.project / "bind.json", {"agent_ref": agent})
        directory = driver.data_dir(self.work, "claude") / "task-pools"
        directory.mkdir(parents=True)
        grant = directory / "task-delivery-test.json"
        grant.write_text("fixture")
        driver.save(self.work / "issued.json", driver.grant_state(self.work, "claude"))
        row = {"request_id": "demo", "task_id": "one", "active": True, "agent_ref": agent}
        for phase, state in (("before", "issued"), ("after", "read"), ("repeat", "read")):
            driver.save(self.project / (phase + ".json"), {"in_flight": [{**row, "delivery_status": state}]})
        evidence = {"attempts": 1, "escalations": 0, "signed": True, "denied": False}
        driver.check(self.work, evidence, False)
        for bad in ({"attempts": 2}, {"escalations": 1}, {"signed": False}):
            (self.work / "result.json").unlink()
            with self.assertRaises(ValueError):
                driver.check(self.work, {**evidence, **bad}, False)
        grant.write_text("changed")
        (self.work / "result.json").unlink()
        with self.assertRaisesRegex(ValueError, "rewritten"):
            driver.check(self.work, evidence, False)
        row["agent_ref"]["agent_id"] = "another"
        (self.project / "repeat.json").write_text(json.dumps({"in_flight": [row]}))
        with self.assertRaisesRegex(ValueError, "occupation"):
            driver.observed(self.project, "repeat")
