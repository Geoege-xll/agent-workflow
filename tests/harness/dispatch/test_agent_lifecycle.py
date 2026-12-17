"""双宿主包的统一准入、原生证明和签收恢复。日志是隔离夹具，不启动真实会话。"""

from copy import deepcopy
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from tests.harness.dispatch import test_plugin_task_pool as pool
from tests.harness.dispatch.test_host_events import codex_startup_fixture
from tests.harness.qa.test_foundation_qa import graph as foundation_graph


class AgentLifecycleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = tempfile.TemporaryDirectory()
        cls.addClassCleanup(work.cleanup)
        cls.root = Path(work.name).resolve()
        cls.plugins = {}
        for host in ("codex", "claude"):
            archive = pool.builder.build(pool.PACK, cls.root / "archives", host)
            package = cls.root / host
            package.mkdir()
            pool.builder.unpack_archive(archive, package)
            cls.plugins[host] = package

    def setUp(self):
        self.enterContext(patch.dict(os.environ))
        os.environ.pop("AGENT_WORKFLOW_PLUGIN_ROOT", None)
        self.f = pool.PackagedTaskPoolTest()
        self.f.root, self.f.plugins = self.root, self.plugins
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()

    def prepare(self, host, kind, *, builtin=False, design=False):
        f = self.f
        if design:
            from tests.harness.integration.test_plugin_workflow_contract import visual_request
            record = f.project / "prototype.json"
            graph, _ = visual_request("UI-Page")
            task = graph["tasks"][0]
            task.update(state="DECLARED", goal="设计设置页", input_contracts=["已确认需求"],
                        output_contracts=["可审阅的 HTML 原型"], verification_commands=["检查原型页面"],
                        acceptance_evidence=["原型审阅记录"])
        elif kind == "qa":
            record = f.project / "review.json"
            graph = foundation_graph(f.project)
            task = graph["tasks"][-1]
        else:
            record = f.register(host, kind, kind, pending_registration=True)
            graph = json.loads(record.read_bytes())
            task = graph["tasks"][0]
            if kind != "writer":
                if kind != "writer":
                    task.pop("controlled_document_projection", None)
                task.update(task_type=kind, verification_commands=[])
                if builtin:
                    task["role"] = "default"
        record.write_text(json.dumps(graph))
        role = task["role"]
        selector = role if host == "codex" else "xy-workflow:" + role
        self.scope = ["--root", f.project, "--pm-id", f.pm_ids[host], "--record", record,
                      "--request-id", task["request_id"], "--task-id", task["id"]]
        flags = [*self.scope, "--expect-sha256", pool.digest(record), "--role", role, "--selector", selector,
                 "--sources-sha256", pool.digest(self.plugins[host] / "sources.json"), "--native-access", "available"]
        if host == "codex" and not builtin:
            flags.extend(["--role-definition", f.codex_roles / (role + ".toml")])
        if kind == "writer":
            blocked = f.invoke(host, pool.POOL, "prepare-agent", *flags, "--register",
                               "--host-available-subagents", "0", code=2)
            self.assertEqual(("blocked", "claim"), (blocked["status"], blocked["phase"]))
            self.assertEqual(graph, json.loads(record.read_bytes()))
            no_host = f.pool(host, "view", "--configured-subagents", "1", code=2)
            self.assertIn("--host-available-subagents", no_host["error"])
        flags += ["--host-available-subagents", "1"]
        result = f.invoke(host, pool.POOL, "prepare-agent", *flags, "--register")
        self.assertEqual(("prepared", "invoke_native_once"), (result["status"], result["next_action"]))
        # 每个角色的未绑定副本都有排他发布的定位，签收与正式证据仍独立保存。
        pack = Path(result["task_pack"]["path"])
        pin, = f.state.rglob(pack.name)
        owned = json.loads(pin.read_bytes())
        self.assertEqual((str(pack), pool.digest(pack)), (owned["path"], owned["sha256"]))
        if kind == "qa":
            again = f.invoke(host, pool.POOL, "prepare-agent", *flags, "--recover")
            self.assertEqual({**result, "next_action": "verify_original_native_call"}, again)
        self.assertEqual(result["record_sha256"], pool.digest(record))
        return role, result

    def bind(self, host, role, prepared, *, negative=False):
        f, owner = self.f, self.f.pm_ids[host].partition(":")[2]
        home = f.workspace / "native-store"
        log, rows = f.creation_log(host, home, owner, prepared["dispatch_marker"], role, False,
                                   prepared["native_arguments"])
        log.parent.mkdir(parents=True, exist_ok=True)
        flags = ["host-event", "creation", *self.scope, "--claim-sha256", prepared["claim_sha256"]]

        def publish(lines):
            log.write_text("".join(json.dumps(row) + "\n" for row in lines))

        if host == "codex":
            agent = "/root/" + prepared["native_arguments"]["task_name"]
            _, activity = codex_startup_fixture(log.parent, owner=owner, workspace=f.project, agent=agent,
                role=role, acknowledgment=prepared["startup_acknowledgment"])
            rows.insert(2, activity)
            flags.extend(["--agent-id", agent])
            if negative:
                impostor = deepcopy(activity)
                impostor["payload"]["item"]["id"] = "call_other"
                fake = deepcopy(activity)
                fake["payload"]["thread_id"] = str(uuid4())
                for invalid in ([*rows, impostor], [*rows[:2], fake, rows[-1]], [*rows, rows[-1]]):
                    publish(invalid)
                    refused = f.pool_fixture(host, *flags, native_root=home, code=2)
                    self.assertEqual("blocked", refused["status"])
                    self.assertEqual(prepared["record_sha256"], pool.digest(Path(prepared["target"]["record"])))
        else:
            flags.extend(["--agent-id", "agent-" + prepared["dispatch_marker"]])
            if role == "xy-qa":
                other = deepcopy(rows)
                other[0]["message"]["content"][0]["id"] = "call_other"
                altered = deepcopy(rows)
                altered[0]["message"]["content"][0]["input"]["prompt"] = "different startup"
                for invalid in ([*rows, *other], altered):
                    publish(invalid)
                    self.assertEqual("blocked", f.pool_fixture(host, *flags, native_root=home, code=2)["status"])
                # 同一角色并行时依原领取标志与真实结果区分，不按先后顺序挑选。
                other[0]["message"]["content"][0]["input"]["description"] = "xyh_" + "a" * 32
                other[1]["message"]["content"][0]["tool_use_id"] = "call_other"
                other[1]["toolUseResult"].update(description="xyh_" + "a" * 32, agentId="agent-other")
                rows = [*other, *rows]
        publish(rows)
        duplicate = (log.parent / ("rollout-2026-12-05T14-00-00-" + owner + ".jsonl") if host == "codex"
                     else home / "other-project" / log.name)
        duplicate.parent.mkdir(parents=True, exist_ok=True)
        duplicate.write_bytes(log.read_bytes())
        denied = f.pool_fixture(host, *flags, native_root=home, code=2)
        self.assertIn("ambiguous PM logs", denied["reason"])
        duplicate.unlink()
        self.assertEqual(prepared["record_sha256"], pool.digest(Path(prepared["target"]["record"])))
        result = f.pool_fixture(host, *flags, native_root=home)
        self.assertEqual("bound", result["status"])
        self.assertEqual("call_fixture", result["native_creation_evidence"]["call_id"])
        return result

    def exercise(self, host, kind, **options):
        role, prepared = self.prepare(host, kind, **options)
        bound = self.bind(host, role, prepared, negative=kind == "writer")
        f = self.f
        credential = bound.get("delivery_credential")
        accepted = f.writer_call(bound, credential, "task-read")
        task = accepted["task_pack"]["task"]
        self.assertEqual(("verified", role, kind, bound["agent_ref"]),
                         (accepted["status"], accepted["role"], task["task_type"], task["agent_ref"]))
        grant, = f.state.rglob("task-delivery-*.json")
        state = grant.read_bytes(), grant.stat().st_ino, grant.stat().st_mtime_ns
        if host == "codex":
            recovered = f.writer_call(bound, None, "task-refresh", "--recover-read")
            self.assertEqual("read", recovered["delivery_status"])
            command = recovered["delivery_command"]
            self.assertNotEqual(bound["delivery_command"], command)
            if kind == "writer":
                wrong = subprocess.run(shlex.split(command), cwd=f.workspace, text=True, capture_output=True,
                    env={**f.env, "CODEX_THREAD_ID": str(uuid4())}, timeout=45)
                self.assertEqual((2, "", "instance_unverified"),
                                 (wrong.returncode, wrong.stdout, json.loads(wrong.stderr)["reason"]))
            restored = f.writer_call(bound, command, "task-read")
        else:
            restored = f.writer_call(bound, credential, "task-read", "--recover-read")
            if kind == "evidence":
                denied = f.invoke(host, pool.POOL, "task-read", "--recover-read", *self.scope[:4],
                                  *self.scope[6:], "--agent-id", bound["agent_ref"]["agent_id"],
                                  credential="x" * 43, code=2)
                self.assertEqual("credential_unverified", denied["reason"])
        self.assertEqual({**accepted, "recovered": True}, restored)
        self.assertEqual(state, (grant.read_bytes(), grant.stat().st_ino, grant.stat().st_mtime_ns))

    def test_writer_observed_capacity_and_unique_codex_start(self):
        self.exercise("codex", "writer")

    def test_codex_design_before_production_approval(self):
        self.exercise("codex", "writer", design=True)

    def test_builtin_codex_read_only(self):
        self.exercise("codex", "read_only", builtin=True)

    def test_claude_named_evidence(self):
        self.exercise("claude", "evidence")

    def test_codex_reviewer(self):
        self.exercise("codex", "qa")

    def test_claude_reviewer(self):
        self.exercise("claude", "qa")
