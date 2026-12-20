"""新 PM 实际通过池 CLI 维护隔离登记；原生会话日志由测试夹具合成。"""

import json
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.harness.dispatch import resource_ledger, task_delivery, task_pool
from tests.harness.dispatch import test_execution_slots as slots


class ProjectRecoveryTest(unittest.TestCase):
    def setUp(self):
        fixture = self.fixture = slots.ExecutionSlotsTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.f = fixture.f
        self.case = fixture.case
        self.owner = str(uuid4())
        self.pm = "codex:" + self.owner
        self.path = self.f.native / f"rollout-2026-12-05T13-00-00-{self.owner}.jsonl"
        self.path.write_text(json.dumps(dict(type="session_meta", payload=dict(
            id=self.owner, cwd=str(self.f.root)))) + "\n")
        self.message("清理旧领取")

    def message(self, text):
        with self.path.open("a") as out:
            out.write(json.dumps(dict(type="event_msg", payload=dict(type="user_message", message=text))) + "\n")

    def command(self, *args, error=False):
        with patch.dict(os.environ, CODEX_THREAD_ID=self.owner):
            return self.case.invoke(["project-recovery", "--root", str(self.f.root), "--pm-id", self.pm,
                                     *args], error=error)

    def test_discover_then_continue_idle_registration_without_original_session(self):
        self.fixture.pending("ready")
        self.case.parent.unlink()
        before = resource_ledger.inspect(self.f.root)
        self.path.write_text(self.path.read_text().splitlines()[0] + "\n")
        with patch.dict(os.environ, CODEX_THREAD_ID=self.owner):
            args = ["inspect-recovery", "--root", str(self.f.root), "--pm-id", self.pm, "--discover"]
            view = self.case.invoke(args)
            with self.assertRaises(SystemExit):
                self.case.invoke([*args, "--apply"], error=True)
        self.assertEqual(before, resource_ledger.inspect(self.f.root))
        self.assertNotIn(str(self.f.root), json.dumps(view))
        self.assertEqual({self.f.request: "inspect", "ready": "continue"},
                         {row["request_id"]: row["next_action"] for row in view["records"]})
        self.message("继续")
        self.assertEqual("continued", self.command("--mode", "continue", "--request-id", "ready")["status"])
        self.assertEqual("verified", self.case.read()["status"])

    def test_continue_requires_current_terminal_then_new_admission(self):
        self.case.read()
        scope = ["--mode", "continue", "--request-id", self.f.request]
        self.assertEqual("blocked", self.command(*scope)["status"])
        self.fixture.finish_together([self.case])
        result = self.command(*scope)
        self.assertEqual("continued", result["status"])
        self.assertFalse(result["qa_accepted"])
        self.assertFalse(resource_ledger.inspect(self.f.root)["leases"])
        with self.assertRaises(task_delivery.DeliveryError):
            self.case.read()

    def test_continue_keeps_all_claims_when_verified_sibling_still_needs_qa(self):
        from lib.harness.dispatch import host_events
        from tests.harness.dispatch.test_batch_review import BatchReviewTest

        self.fixture.verified_turn(release_first=False)
        BatchReviewTest.append(self, "extra")
        self.fixture.launch["native_arguments"]["model"] = "independent"
        scope = [*self.case.scope[:-1], "extra", "--expect-sha256", self.f.sha]
        with patch.object(host_events, "_pack", side_effect=OSError("unissued")):
            failure = self.case.invoke(["prepare-writer", *scope, *slots.capacity(), "--role", "xy-backend",
                "--selector", "xy-backend", "--sources-sha256", self.fixture.launch["sources_sha256"],
                "--native-access", "available"], error=True)
        self.assertEqual("task_pack", failure["phase"])
        self.assertEqual("BUILD_VERIFIED", self.f.writer()["state"])
        before = self.f.original.read_bytes(), self.case.grant.read_bytes(), resource_ledger.inspect(self.f.root)
        result = self.command("--mode", "continue", "--request-id", self.f.request)
        self.assertEqual("blocked", result["status"])
        self.assertEqual("unresolved_original_binding", result["retained"][0]["reason"])
        self.assertEqual(before, (self.f.original.read_bytes(), self.case.grant.read_bytes(),
                                  resource_ledger.inspect(self.f.root)))

    def test_three_claims(self):
        for name in ("store-transfer-receipt-read-scope", "voucher-intent-api"):
            self.fixture.prepare(self.fixture.pending(name), slots.capacity())
        before = self.f.original.read_bytes()
        preview = self.command()
        self.assertCountEqual(["unread", "unbound", "unbound"],
                              [t["reason"] for r in preview["records"] for t in r["tasks"]], preview)
        confirm = ["--confirm-sha256", preview["confirm_sha256"]]
        self.command(*confirm, error=True)
        self.message(preview["user_message"])
        self.command("--request-id", self.f.request, *confirm, error=True)
        self.assertEqual(before, self.f.original.read_bytes())
        result = self.command(*confirm)
        self.assertEqual("cleaned", result["status"])
        self.assertTrue(all(r["parked"] for r in result["records"]))
        self.assertFalse(resource_ledger.inspect(self.f.root)["leases"])
        self.assertFalse(resource_ledger.inspect(self.f.root)["executions"])
        self.assertEqual(before, self.fixture.index.with_name("recovery-" + self.case.initial + ".json").read_bytes())
        with self.assertRaises(task_delivery.DeliveryError):
            self.case.read()
        self.case.invoke(self.case.creation, error=True)
        again = self.command()
        self.assertFalse(again["records"])
        self.assertIn(self.f.request, [item["request_id"] for item in again["released"]])
        self.case.write(self.case.parent, [*self.case.parents, dict(type="event_msg",
            payload=dict(type="user_message", message="续办"))])
        self.case.invoke(["project-recovery", *self.fixture.pool, "--mode", "continue",
                          "--request-id", self.f.request], error=True)
        result = self.command("--mode", "continue", "--request-id", self.f.request)
        self.assertEqual("continued", result["status"])
        self.assertFalse(result["qa_accepted"])
        with task_pool._index(self.f.root, self.pm, create=False) as (_, data):
            self.assertNotIn("claims", data["records"][str(self.f.original)])
        with patch.dict(os.environ, CODEX_THREAD_ID=self.owner):
            prepared = self.fixture.prepare(["--root", str(self.f.root), "--pm-id", self.pm,
                "--record", str(self.f.original), "--request-id", self.f.request, "--task-id", "api",
                "--expect-sha256", result["records"][0]["sha256"]], slots.capacity())
        self.assertNotEqual(self.case.claim["previous_sha256"], prepared["claim_sha256"])
        with self.assertRaises(task_delivery.DeliveryError):
            self.case.read()

    def test_read_after_preview_and_newer_user_message_block(self):
        preview = self.command()
        confirm = ["--confirm-sha256", preview["confirm_sha256"]]
        self.message(preview["user_message"])
        self.message("取消")
        self.command(*confirm, error=True)
        self.message(preview["user_message"])
        self.case.read()
        self.command(*confirm, error=True)
        result = self.command()
        self.assertFalse(result["records"])
        self.assertTrue(result["retained"])
        self.assertTrue(resource_ledger.inspect(self.f.root)["leases"])
        self.assertEqual(self.case.initial, self.f.sha)

    def test_verified_turn_only_automatically_releases_execution(self):
        self.case.read()
        self.fixture.finish_together([self.case])
        result = self.command()
        self.assertTrue(result["automatic"], result)
        self.assertEqual("terminal", result["records"][0]["tasks"][0]["reason"])
        self.assertEqual("released", resource_ledger.inspect(self.f.root)["executions"][0]["slot"])
        self.assertTrue(resource_ledger.inspect(self.f.root)["leases"])
        self.message(result["user_message"])
        self.case.followup()
        self.command("--confirm-sha256", result["confirm_sha256"], error=True)
        self.assertTrue(resource_ledger.inspect(self.f.root)["leases"])

    def test_claude_old_session_locator_cannot_authorize_recovery(self):
        from lib.harness.dispatch import host_events, pool_cli, project_recovery

        root = self.f.root
        prior = self.f.owner
        pm = "claude:" + prior
        folder = self.f.native / "claude"
        folder.mkdir()
        message = "确认已停写"
        (folder / (prior + ".jsonl")).write_text(json.dumps(dict(
            type="user", sessionId=prior, cwd=str(root), isSidechain=False, uuid=str(uuid4()),
            message=dict(role="user", content=message))) + "\n")
        original = self.f.original.read_bytes()
        occupancy = resource_ledger.inspect(root)
        self.assertTrue(occupancy["leases"])
        with (patch.dict(os.environ), patch("lib.hosts.factory.packaged_host", return_value="claude"),
              patch.object(pool_cli, "packaged_host", return_value="claude"),
              patch.object(host_events, "_claude_projects", return_value=folder.parent),
              patch("plugins.source_pack.session_data", return_value=folder / "session.json")):
            os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
            # 旧入口仍能定位本项目普通只读视图，但不授予清理、确认或续办权限。
            self.assertTrue(task_pool.current_native_pm(root, pm, "claude"))
            for native in (None, self.owner):
                if native:
                    os.environ["CLAUDE_CODE_SESSION_ID"] = native
                for flags in ([], ["--confirm-sha256", "f" * 64],
                              ["--mode", "continue", "--request-id", self.f.request]):
                    denied = self.case.invoke(["project-recovery", "--root", str(root),
                                               "--pm-id", pm, *flags], error=True)
                    self.assertIn("native", denied["error"])
                self.assertEqual(original, self.f.original.read_bytes())
                self.assertEqual(occupancy, resource_ledger.inspect(root))
            os.environ["CLAUDE_CODE_SESSION_ID"] = prior
            self.assertTrue(project_recovery._actor(root, pm, "claude", message))

    def test_reject_wrong_actor_and_project(self):
        with patch.dict(os.environ, CODEX_THREAD_ID=self.f.owner):
            self.case.invoke(["project-recovery", "--root", str(self.f.root), "--pm-id", self.pm], error=True)
        self.path.write_text(self.path.read_text().replace(str(self.f.root), str(self.f.root.parent)))
        self.command(error=True)
        self.assertEqual(self.case.initial, self.f.sha)

    def test_unissued_interruption_and_automatic_release(self):
        from lib.harness.dispatch import host_events
        scope = self.fixture.pending("unissued")
        with patch.object(host_events, "_pack", side_effect=OSError("interruption before launch")):
            result = self.case.invoke(["prepare-writer", *scope, *slots.capacity(), "--role", "xy-backend",
                "--selector", "xy-backend", "--sources-sha256", self.fixture.launch["sources_sha256"],
                "--native-access", "available"], error=True)
        self.assertEqual("task_pack", result["phase"])
        result = self.command()
        self.assertEqual("unissued", result["automatic"][0]["tasks"][0]["reason"])
        self.assertFalse(resource_ledger.inspect(self.f.root, "unissued")["leases"])
        self.assertTrue(resource_ledger.inspect(self.f.root, self.f.request)["leases"])
        self.assertFalse(self.command()["automatic"])

    def test_user_item_and_interrupted_replace(self):
        preview = self.command("--mode", "continue", "--request-id", self.f.request)
        turn = str(uuid4())
        rows = [dict(type="task_started", turn_id=turn), dict(type="item_completed", turn_id=turn,
            thread_id=self.owner, item=dict(id=str(uuid4()), type="UserMessage", content=[
                dict(type="text", text=preview["user_message"] + "\n", text_elements=[])]))]
        with self.path.open("a") as out:
            for row in rows:
                out.write(json.dumps(dict(type="event_msg", payload=row)) + "\n")
        original = resource_ledger.finish
        def crash(conn, path, current, **kwargs):
            if current != self.case.initial and path == str(self.f.original):
                raise OSError("interrupted after replacement")
            return original(conn, path, current, **kwargs)
        with patch.object(resource_ledger, "finish", side_effect=crash):
            error = self.command("--mode", "continue", "--request-id", self.f.request,
                                  "--confirm-sha256", preview["confirm_sha256"], error=True)
            self.assertIn("interrupted after replacement", error["error"])
        self.assertTrue(resource_ledger.inspect(self.f.root)["pending"])
        self.assertTrue(resource_ledger.inspect(self.f.root)["leases"])
        self.assertEqual("continued", self.command("--mode", "continue", "--request-id", self.f.request)["status"])
        self.assertFalse(resource_ledger.inspect(self.f.root)["pending"])
        self.assertFalse(resource_ledger.inspect(self.f.root)["leases"])

    def test_same_graph_active_sibling_keeps_its_lease_and_old_read(self):
        from lib.harness.dispatch import host_events
        from lib.harness.task_graph import records
        # 在同一图上给第二位 Writer 留一个真实未消费的启动许可。
        f = self.f
        source, _ = slots.test_writer_qa_handoff.writer_graph(f.root, second=True)
        source["tasks"] = [t for t in source["tasks"] if t["id"] != "foreign"]
        for task in source["tasks"]:
            task["request_id"] = "siblings"
        source["request_id"] = "siblings"
        path = f.root / "siblings.json"
        for name, target in (("api", "src/new"), ("second", "src/two")):
            writer = next(t for t in source["tasks"] if t["id"] == name)
            writer.update(owned_paths=[target], semantic_locks=["siblings-" + name], agent_alias=name + "-siblings")
            for doc in writer["controlled_document_access"]["documents"]:
                doc["applies_to"] = [target]
        path.write_text(json.dumps(source))
        def scope(name):
            return [*self.fixture.pool, "--record", str(path), "--expect-sha256", records.digest(path.read_bytes()),
                    "--request-id", "siblings", "--task-id", name]
        self.case.invoke(["register", *scope("api")[:8]])
        self.fixture.prepare(scope("api"), slots.capacity())
        with patch.object(host_events, "_pack", side_effect=OSError("unissued")):
            self.case.invoke(["prepare-writer", *scope("second"), *slots.capacity(), "--role", "xy-backend",
                "--selector", "xy-backend", "--sources-sha256", self.fixture.launch["sources_sha256"],
                "--native-access", "available"], error=True)
        result = self.command("--request-id", "siblings")
        self.assertFalse(result["automatic"][0]["parked"])
        self.assertEqual(["api"], [r["task"] for r in resource_ledger.inspect(f.root, "siblings")["leases"]])
        error = self.case.invoke(["prepare-writer", *scope("second"), *slots.capacity(), "--role", "xy-backend",
            "--selector", "xy-backend", "--sources-sha256", self.fixture.launch["sources_sha256"],
            "--native-access", "available"], error=True)
        self.assertIn("recovered task", error["reason"])
        self.message(result["user_message"])
        result = self.command("--request-id", "siblings", "--confirm-sha256", result["confirm_sha256"])
        self.assertTrue(result["records"][0]["parked"])
        result = self.command("--mode", "continue", "--request-id", "siblings")
        self.assertEqual("continued", result["status"])
        self.assertFalse(resource_ledger.inspect(f.root, "siblings")["leases"])
        self.assertEqual("verified", self.case.read()["status"])

    def test_terminal_cleanup_and_occupied_slot(self):
        self.case.read()
        self.fixture.finish_together([self.case])
        preview = self.command()
        self.message(preview["user_message"])
        args = ["--confirm-sha256", preview["confirm_sha256"]]
        # 与旧实例签收/重取同一把锁。抢锁失败不能把未知状态解释为已停止。
        with task_pool._index(self.f.root, self.f.pm, create=False, shared=True):
            self.command(*args, error=True)
            self.assertTrue(resource_ledger.inspect(self.f.root)["leases"])
        result = self.command(*args)
        self.assertEqual("terminal", result["records"][0]["tasks"][0]["reason"])
        self.assertFalse(resource_ledger.inspect(self.f.root)["leases"])
        self.assertFalse(resource_ledger.inspect(self.f.root)["executions"])
        self.assertTrue(self.case.grant.exists())
        self.command(*args, error=True)
