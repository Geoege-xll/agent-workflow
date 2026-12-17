"""双端分别切换真实运行时。只有原生日志使用隔离夹具，不替换领取、签收、验证或结算入口。"""

import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import unittest
from unittest.mock import patch

from lib.delivery.worktree_cli import git, head, scope
from tests.harness.dispatch import test_plugin_task_pool as pool, test_runtime_routing as routing
from tests.harness.dispatch.test_writer_qa_handoff import writer_graph


class UpgradeDeliveryTest(unittest.TestCase):
    def setUp(self):
        self.route = routing.RuntimeRoutingTest()
        self.addCleanup(self.route.doCleanups)
        self.route.setUp()
        self.host = self.route.fixture
        self.data = {host: self.host.workspace / f"{host}-data" for host in self.route.fixed}
        self.host.env.pop("AWF_TASK_POOL_STATE_HOME", None)
        self.host.env.update(PLUGIN_DATA=str(self.data["codex"]), CLAUDE_PLUGIN_DATA=str(self.data["claude"]))
        # 可选旧候选须由调用方同时指定受信摘要。缺省使用同版本不同源码摘要的两套实际构建。
        prior = os.environ.get("AWF_TEST_UPGRADE_MANIFEST")
        manifest = self.route.first
        self.upgrade = self.route.second
        if prior:
            supplied = Path(prior)
            sha = os.environ["AWF_TEST_UPGRADE_SHA256"]
            self.assertEqual(sha, routing.digest(supplied.read_bytes()))
            if json.loads(supplied.read_bytes())["versions"]["workflow"] == "0.3.29":
                # 原共享安装器只留给旧任务。新入口拒绝把它接入本端，随后仍真实切换两版隔离候选。
                for host, package in self.route.fixed.items():
                    denied = subprocess.run([sys.executable, "-IB", package / "plugins/runtime_store.py", "preflight",
                                             "--manifest", supplied, "--sha256", sha], env=self.host.env,
                                            cwd=self.host.workspace, capture_output=True, text=True, timeout=120)
                    self.assertEqual(1, denied.returncode, denied.stderr)
                    self.assertIn("任务池状态协议", denied.stderr)
                    self.assertFalse((self.data[host] / "runtime").exists())
            else:
                manifest = supplied
                self.upgrade = self.route.first
        self.old = {host: self.activate(host, manifest) for host in self.route.fixed}
        self.host.plugins.update(self.old)

    def activate(self, host, manifest):
        pin = routing.digest(manifest.read_bytes())
        result = self.route.cli(host, "runtime_store.py", "activate", "--manifest", manifest, "--sha256", pin)
        self.assertEqual(pin, result["active"])
        package = self.data[host] / "runtime" / pin / host
        self.route.resource(host, package.parent)
        return package

    def bind(self, host, record, task, role):
        request = pool.task_in(record)["request_id"]
        row = dict(record=record, request_id=request, task_id=task, sha256=pool.digest(record))
        bound = self.host.creation(host, self.host.claim(host, row), role)
        self.assertEqual("bound", bound["status"])
        self.assertEqual("read_bound_task", bound["next_action"])
        return bound

    def accept(self, bound):
        host = bound["agent_ref"]["host"]
        accepted = self.host.writer_call(bound, bound.get("delivery_credential"), "task-read")
        self.assertEqual("verified", accepted["status"])
        self.assertEqual(bound["agent_ref"], accepted["agent_ref"])
        self.assertEqual(str(self.old[host]), accepted["source_root"])
        self.assertEqual(pool.digest(self.old[host] / "sources.json"), accepted["source_sha256"])
        return accepted

    def observe(self, bound, message):
        fixture = self.host
        agent = bound["agent_ref"]["agent_id"]
        session = fixture.pm_ids["claude"].split(":")[1]
        target = bound["target"]
        fixture.pool("claude", "arm-claude-observation", "--record", target["record"],
                     "--request-id", target["request_id"], "--task-id", target["task_id"],
                     "--expect-sha256", pool.digest(Path(target["record"])))
        events = [
            {"hook_event_name": "PostToolUse", "tool_name": "Agent", "tool_use_id": agent,
             "tool_response": {"status": "async_launched", "agentId": agent}},
            {"hook_event_name": "SubagentStop", "agent_id": agent, "last_assistant_message": message,
             "transcript_path": str(fixture.workspace / f"{session}.jsonl"),
             "agent_transcript_path": str(fixture.workspace / session / "subagents" / f"agent-{agent}.jsonl")},
        ]
        package = fixture.plugins["claude"]
        for event in events:
            result = subprocess.run(["bash", package / "lib/python_runtime.sh", "-B", "-X", "utf8",
                                     package / pool.POOL, "observe-claude"],
                                    cwd=fixture.project, env=fixture.env, timeout=30, capture_output=True, text=True,
                                    input=json.dumps(dict(event, cwd=str(fixture.project), session_id=session)))
            self.assertEqual((0, "", ""), (result.returncode, result.stdout, result.stderr))

    def start_review(self, record):
        project = self.host.project
        git(project, "init", "-b", "main")
        git(project, "config", "user.name", "Upgrade fixture")
        git(project, "config", "user.email", "upgrade@example.invalid")
        git(project, "add", "src")
        git(project, "commit", "-m", "fixture base")
        base = head(project)
        graph, _ = writer_graph(self.host.project)
        graph["tasks"][0]["verification_commands"] = ["bash src/one"]
        record.write_text(json.dumps(graph), encoding="utf-8")
        self.host.pool("claude", "register", "--record", record, "--expect-sha256", pool.digest(record))
        writer = self.bind("claude", record, "api", "xy-backend")
        proof, message = self.host.verify_writer(writer, writer["delivery_credential"], self.accept(writer))
        self.observe(writer, message)
        git(project, "add", "src/one")
        git(project, "commit", "-m", "fixture writer")
        reviewed = proof.with_name("scope.json")
        reviewed.write_text(json.dumps({"repositories": [scope(project, base, head(project))]}))
        handoff = self.host.pool("claude", "writer-to-qa", "--record", record,
                                 "--request-id", graph["request_id"], "--task-id", "api",
                                 "--expect-sha256", pool.digest(record), "--verification", proof,
                                 "--verification-sha256", pool.digest(proof), "--scope", reviewed,
                                 "--scope-sha256", pool.digest(reviewed))
        self.assertEqual("ready", handoff["qa"]["status"], handoff["qa"])
        reviewer = self.bind("claude", record, "qa", "xy-qa")
        return reviewer, json.loads(proof.read_bytes())["checks"][0]["run_evidence"]

    def review(self, reviewer, run, record):
        identity = ("--pm-id", self.host.pm_ids["claude"], "--agent-id", reviewer["agent_ref"]["agent_id"],
                    "--request-id", reviewer["target"]["request_id"], "--task-id", "qa")
        credential = reviewer["delivery_credential"]
        before = pool.digest(record)
        # 同名的当前运行时不能替代损坏的旧包。失败不能消耗原签收或改动登记原件。
        role = self.old["claude"] / "roles/xy-qa.md"
        source = role.read_bytes()
        try:
            role.write_bytes(source + b"changed")
            denied = self.host.invoke("claude", pool.POOL, "task-read", "--root", self.host.project, *identity,
                                      credential=credential, code=2)
            self.assertEqual("blocked", denied["status"])
            self.assertEqual(before, pool.digest(record))
        finally:
            role.write_bytes(source)
        received = self.accept(reviewer)
        helper = "lib/delivery/qa_handoff_cli.py"
        check = ("check-verification", *identity, "--input", run["path"], "--evidence-sha256", run["sha256"])
        # 只允许由原领取证明的读包路径发生变化。业务变量变化仍会使旧证据失效。
        with patch.dict(self.host.env, AWF_FIXTURE_ENVIRONMENT_CHANGE="changed"):
            drifted = self.host.invoke("claude", helper, *check, credential=credential, code=2)
            self.assertEqual("verification_environment_changed", drifted["reason"])
        checked = self.host.invoke("claude", helper, *check, credential=credential)
        self.assertEqual(("review_required", run), (checked["reuse"], checked["evidence"]))
        reading = self.host.writer_call(reviewer, credential, "read-standards")
        rules = [rule for leaf in received["task_pack"]["standards_contract"]["leaves"] for rule in leaf["rule_ids"]]
        decisions = {
            "audit_result": "PASS", "verification_runs": [run],
            "review_method": {"selected": "host-native-review", "capability_evidence": ["fixture:review"]},
            "skill_evidence": {"skills_used": ["xy-qa-review"], "unavailable_required_skills": [],
                               "uncovered_audit_surfaces": []},
            "review_details": {"project_read": {"sha256": reading["sha256"], "excluded": []},
                               "findings": [], "verification": [],
                               "acceptance": [{"state": "after upgrade", "observed": "delivered fixture"}]},
            "path_groups": [{"paths": ["src/one"], "rule_ids": rules, "reason": "actual modified file"}],
            "rule_groups": [{"rule_ids": rules, "severity": "hard", "disposition": "pass",
                             "evidence_refs": ["diff:src/one"]}],
        }
        decision = Path(run["path"]).with_name("decisions.json")
        decision.write_text(json.dumps(decisions))
        result = self.host.invoke("claude", helper, "compose", *identity, "--input", decision, credential=credential)
        self.assertEqual(received["settlement_pack_sha256"], result["handoff_ref"]["task_pack_sha256"])
        receipt = decision.with_name("handoff.json")
        receipt.write_text(json.dumps(result))
        self.observe(reviewer, "[Audit result] PASS\nQA handoff SHA-256: " + pool.digest(receipt))
        settled = self.host.pool("claude", "settle-qa-result", "--record", record,
                                 "--request-id", reviewer["target"]["request_id"], "--task-id", "qa",
                                 "--expect-sha256", before, "--handoff", receipt, "--handoff-sha256", pool.digest(receipt))
        self.assertEqual(("settled", "QA_PASSED"), (settled["status"], settled["state"]), settled)

    def test_pending_writer_and_reviewer_keep_original_grants_after_upgrade(self):
        record = self.host.project / "review.json"
        reviewer, run = self.start_review(record)
        api = self.host.register("codex", "pending", "pending", runnable=True, pending_registration=True)
        # 验证实际子进程看到领取时的根，防止只在重算摘要时覆盖变量而仍执行新版资源。
        graph = json.loads(api.read_bytes())
        package = shlex.quote(str(self.old["codex"]))
        graph["tasks"][0]["verification_commands"] = [
            f'test "$AGENT_WORKFLOW_PLUGIN_ROOT" = {package} && bash src/pending.sh']
        api.write_text(json.dumps(graph))
        self.host.pool("codex", "register", "--record", api, "--expect-sha256", pool.digest(api))
        writer = self.bind("codex", api, "api", "xy-backend")
        before = (pool.digest(api), pool.digest(record))
        for host in ("codex", "claude"):
            current = self.activate(host, self.upgrade)
            self.assertNotEqual(pool.digest(self.old[host] / "sources.json"), pool.digest(current / "sources.json"))
            self.host.plugins[host] = current
            if host == "codex":
                self.route.resource("claude", self.old["claude"].parent)
        self.assertEqual(before, (pool.digest(api), pool.digest(record)))
        # 用旧命令签收，再由新包验证、登记。原领取、实例和已发布的原包不能由新包代发。
        proof, message = self.host.verify_writer(writer, None, self.accept(writer))
        self.host.publish_writer(writer, proof, message)
        self.review(reviewer, run, record)
        print(f"Upgrade {self.old['codex'].parent.name} -> {current.parent.name} | Codex Writer BUILD_VERIFIED | Claude QA QA_PASSED")
