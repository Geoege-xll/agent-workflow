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

    def test_verified_turn_returns_resources_without_revoking_task(self):
        self.case.read()
        self.fixture.finish_together([self.case])
        result = self.command()
        self.assertTrue(result["automatic"], result)
        self.assertEqual("terminal", result["records"][0]["tasks"][0]["reason"])
        self.assertEqual("released", resource_ledger.inspect(self.f.root)["executions"][0]["slot"])
        self.assertFalse(resource_ledger.inspect(self.f.root)["leases"])
        with patch.dict(os.environ, CODEX_THREAD_ID=self.owner):
            view = self.case.invoke(["inspect-recovery", "--root", str(self.f.root), "--pm-id", self.pm, "--discover"])
        writer = next(t for t in view["records"][0]["tasks"] if t["task_id"] == "api")
        self.assertFalse(writer["file_protection"] or writer["management_revoked"])
        self.message(result["user_message"])
        self.case.followup()
        self.command("--confirm-sha256", result["confirm_sha256"], error=True)
        self.assertEqual("RUNNING", self.f.writer()["state"])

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

    def test_discovery_checks_each_segment_identity_without_requiring_a_user_event(self):
        args = ["inspect-recovery", "--root", str(self.f.root), "--pm-id", self.pm, "--discover"]
        meta = dict(id=self.owner, cwd=str(self.f.root))
        self.path.write_text(json.dumps(dict(type="session_meta", payload=meta)) + "\n")
        resumed = self.path.with_name(self.path.stem + f"_{uuid4()}.jsonl")
        before = resource_ledger.inspect(self.f.root)
        with patch.dict(os.environ, CODEX_THREAD_ID=self.owner):
            for change in (dict(id=str(uuid4())), dict(cwd=str(self.f.root.parent)), dict(source={"subagent": {}})):
                resumed.write_text(json.dumps(dict(type="session_meta", payload=meta | change)) + "\n")
                self.case.invoke(args, error=True)
                self.command(error=True)
            resumed.write_bytes(self.path.read_bytes())
            self.assertEqual("observed", self.case.invoke(args)["status"])
            self.assertIn("native user confirmation", self.command(error=True)["error"])
        self.assertEqual(before, resource_ledger.inspect(self.f.root))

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

    def siblings(self, *, discussion=False):
        from lib.harness.task_graph import records
        f = self.f
        source, _ = slots.test_writer_qa_handoff.writer_graph(f.root, second=True)
        source["tasks"] = [t for t in source["tasks"] if t["id"] != "foreign"]
        for task in source["tasks"]:
            task["request_id"] = "siblings"
        source["request_id"] = "siblings"
        if discussion:
            source["request_scope"] = {"adjacent": "discussion_only"}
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
        return scope

    def test_same_graph_active_sibling_keeps_its_lease_and_old_read(self):
        from lib.harness.dispatch import host_events
        f = self.f
        scope = self.siblings()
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

    def original_resume(self, request, *, interrupt=False):
        def message(text):
            with self.case.parent.open("a") as out:
                out.write(json.dumps(dict(type="event_msg", payload=dict(type="user_message", message=text))) + "\n")
        message("按任务续办")
        args = ["project-recovery", *self.fixture.pool, "--mode", "release-continue",
                "--request-id", request, "--task-id", "api"]
        if interrupt:
            with patch.object(resource_ledger, "readmit", side_effect=OSError("fixture readmit interruption")):
                self.assertIn("fixture readmit interruption", self.case.invoke(args, error=True)["error"])
        preview = self.case.invoke(args)
        self.assertEqual("confirm_task_readmission", preview["records"][0]["next_action"])
        self.case.invoke([*args, "--apply"], error=True)
        message(preview["user_message"])
        result = self.case.invoke([*args, "--apply"])
        self.assertEqual("continued", result["status"], result)

    def assert_blocked_lease(self, row, before, reason):
        lease, = [r for r in before["leases"] if r["task"] == "api"]
        self.assertEqual(["api"], row["protected"])
        task, = row["tasks"]
        self.assertEqual(("api", True, reason, len(lease["paths"]), len(lease["locks"])),
                         (task["task_id"], task["file_protection"], task["reason"], task["paths"], task["locks"]))

    def test_busy_release_reports_only_selected_lease(self):
        from lib.harness.dispatch import pool_index

        scope = self.siblings()
        for name in ("api", "second"):
            self.fixture.prepare(scope(name), slots.capacity())
        before = resource_ledger.inspect(self.f.root, "siblings")
        self.assertEqual(2, len(before["leases"]))
        flags = ("--mode", "release", "--request-id", "siblings", "--task-id", "api")
        with patch.object(pool_index, "_locked_slot", side_effect=pool_index.PMIndexBusy):
            preview = self.command(*flags)
            self.message(preview["user_message"])
            result = self.command(*flags, "--apply")
        self.assertEqual("blocked", result["status"])
        for row in (preview["records"][0], result["retained"][0]):
            self.assert_blocked_lease(row, before, "pm_busy")
        self.assertEqual(before, resource_ledger.inspect(self.f.root, "siblings"))

    def test_task_scope_excludes_declared_siblings_and_readmits_beside_new_writer(self):
        scope = self.siblings()
        self.fixture.prepare(scope("api"), slots.capacity())
        target = ("--request-id", "siblings", "--task-id", "api")
        before = resource_ledger.inspect(self.f.root, "siblings")
        preview = self.command("--mode", "release-continue", *target)
        self.assertEqual("authorize_request_release_continue", preview["records"][0]["next_action"])
        self.message(preview["user_message"])
        result = self.command("--mode", "release-continue", *target, "--apply")
        self.assertEqual("blocked", result["status"], result)
        for row in (preview["records"][0], result["retained"][0]):
            self.assert_blocked_lease(row, before, "request_transfer_requires_full_scope")
        self.assertEqual(before, resource_ledger.inspect(self.f.root, "siblings"))
        self.message("只释放 api")
        self.message(self.command("--mode", "release", *target)["user_message"])
        self.assertEqual("released", self.command("--mode", "release", *target, "--apply")["status"])
        self.fixture.prepare(scope("second"), slots.capacity())
        sibling = resource_ledger.inspect(self.f.root, "siblings")
        self.assertEqual(["second"], [r["task"] for r in sibling["leases"]])
        self.case.invoke(["claim", *scope("api"), *slots.capacity()], error=True)
        self.original_resume("siblings")
        self.assertEqual(sibling["leases"], resource_ledger.inspect(self.f.root, "siblings")["leases"])
        self.fixture.prepare(scope("api"), slots.capacity())

    def test_task_readmission_survives_interruption_after_publication(self):
        self.case.read()
        self.fixture.finish_together([self.case])
        self.original_resume(self.f.request, interrupt=True)
        self.fixture.prepare(self.case.scope, slots.capacity())
        with self.assertRaises(task_delivery.DeliveryError):
            self.case.read()

    def test_task_stop_recheck_does_not_park_declared_sibling(self):
        self.case.read()
        target = ("--owner-sha256", slots.records.digest(self.f.pm.encode()),
                  "--request-id", self.f.request, "--task-id", "api")
        self.message(self.command("--mode", "release", *target)["user_message"])
        self.assertEqual("partial", self.command("--mode", "release", *target, "--apply")["status"])
        self.fixture.finish_together([self.case])
        result = self.command("--mode", "recheck", *target)
        self.assertFalse(result["automatic"][0]["parked"])
        self.original_resume(self.f.request)
        self.fixture.prepare(self.case.scope, slots.capacity())

    def test_project_scope_coalesces_discussion_only_neighbor(self):
        scope = self.siblings(discussion=True)
        self.fixture.prepare(scope("api"), slots.capacity())
        for name in ("adjacent", "siblings"):
            flags = ("--mode", "release", "--request-id", name)
            self.message("单请求检查")
            self.message(self.command(*flags)["user_message"])
            result = self.command(*flags, "--apply")
            self.assertEqual("shared_record", result["retained"][0]["reason"])
            self.assertTrue(resource_ledger.inspect(self.f.root, "siblings")["leases"])
        flags = ("--mode", "release-continue", "--all-project")
        self.message("全部重新纳管")
        preview = self.command(*flags)
        shared, = [r for r in preview["records"] if r["request_id"] == "siblings"]
        self.assertEqual(["adjacent", "siblings"], shared["request_ids"])
        self.message(preview["user_message"])
        result = self.command(*flags, "--apply")
        self.assertCountEqual([self.f.request, "siblings"], [r["request_id"] for r in result["continued"]])
        self.assertFalse(resource_ledger.inspect(self.f.root)["leases"])
        self.assertEqual({"adjacent": "discussion_only"},
                         json.loads((self.f.root / "siblings.json").read_text())["request_scope"])

    def test_same_sha_preparation_after_directive_or_during_transfer(self):
        from datetime import datetime, timezone
        import time
        from lib.harness.dispatch import project_recovery

        first, second, third = [self.fixture.pending(name) for name in ("early", "late", "later")]
        time.sleep(1.01)
        with self.path.open("a") as out:
            out.write(json.dumps(dict(type="event_msg", timestamp=datetime.now(timezone.utc).isoformat(),
                                     payload=dict(type="user_message", message="全部释放"))) + "\n")
        def prepare(scope):
            return self.case.invoke(["claim", *scope, *slots.capacity(), "--prepare-only"])["preparation_id"]
        intent = prepare(first)
        self.command("--mode", "release", "--all-project", "--apply", error=True)
        self.assertEqual(intent, prepare(first))
        flags = ("--mode", "release", "--request-id", "later")
        self.message("重新核对")
        self.message(self.command(*flags)["user_message"])
        intent = prepare(third)
        self.command(*flags, "--apply", error=True)
        self.assertEqual(intent, prepare(third))
        flags = ("--mode", "release-continue", "--request-id", "late")
        self.message("继续")
        self.message(self.command(*flags)["user_message"])
        transfer = project_recovery._continue
        ids = []
        def race(*args, **kwargs):
            ids.append(prepare(second))
            return transfer(*args, **kwargs)
        with patch.object(project_recovery, "_continue", side_effect=race):
            error = self.command(*flags, "--apply", error=True)
            self.assertIn("preparation changed", error["error"])
        self.assertEqual([prepare(second)], ids)

    def test_interrupted_transfer_rechecks_parking_before_new_approval(self):
        from lib.harness.dispatch import project_recovery

        scope = self.fixture.pending("transfer")
        flags = ("--mode", "release-continue", "--request-id", "transfer")
        self.message(self.command(*flags)["user_message"])
        store = project_recovery._store
        def crash(index, *args):
            result = store(index, *args)
            if index.parent.name == slots.records.digest(self.pm.encode()):
                raise OSError("fixture after destination store")
            return result
        with patch.object(project_recovery, "_store", side_effect=crash):
            error = self.command(*flags, "--apply", error=True)
            self.assertIn("after destination store", error["error"])
        self.command(*flags, "--apply", error=True)
        with task_pool._index(self.f.root, self.pm, create=False) as (_, data):
            self.assertNotIn(scope[5], data["records"])
        self.message("核对停放记录")
        preview = self.command(*flags)
        self.assertEqual("parked", preview["records"][0]["action"])
        self.message(preview["user_message"])
        self.assertEqual("continued", self.command(*flags, "--apply")["status"])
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
            self.assertEqual("RUNNING", self.f.writer()["state"])
            self.assertEqual("released", resource_ledger.inspect(self.f.root)["executions"][0]["slot"])
        result = self.command(*args)
        self.assertEqual("terminal", result["records"][0]["tasks"][0]["reason"])
        self.assertFalse(resource_ledger.inspect(self.f.root)["leases"])
        self.assertFalse(resource_ledger.inspect(self.f.root)["executions"])
        self.assertTrue(self.case.grant.exists())
        self.command(*args, error=True)

    def batch(self, targets, mode="release-continue"):
        file = self.f.root / "release-targets.json"
        file.write_text(json.dumps(targets))
        return ("--mode", mode, "--targets", str(file))

    def test_release_batch_exact_scope_unrelated_pending_and_replay(self):
        for name in ("second", "third", "other"):
            self.fixture.prepare(self.fixture.pending(name), slots.capacity())
        targets = [dict(request_id=r) for r in (self.f.request, "second", "third")]
        flags = self.batch(targets)
        preview = self.command(*flags)
        self.assertEqual("preview", preview["status"])
        self.assertCountEqual([t["request_id"] for t in targets], [r["request_id"] for r in preview["records"]])
        self.message(preview["user_message"])
        self.command(*self.batch(targets + [dict(request_id="other")]), "--apply", error=True)
        self.command(*self.batch(targets[:2]), "--apply", error=True)
        self.command("--mode", "release-continue", "--all-project", "--apply", error=True)
        with resource_ledger.connect(self.f.root, write=True) as conn:
            conn.execute("INSERT INTO pending VALUES(?,?,?)", (str(self.f.root / "other.json"), None,
                resource_ledger.encode(dict(requests=["other"], leases=[], sha="0" * 64))))
        result = self.command(*self.batch(targets[::-1]), "--apply")
        self.assertEqual("continued", result["status"], result)
        self.assertCountEqual([t["request_id"] for t in targets], [r["request_id"] for r in result["continued"]])
        self.assertEqual([], result["retry_targets"])
        self.assertFalse(result["qa_accepted"])
        after = resource_ledger.inspect(self.f.root)
        self.assertEqual(1, len(after["pending"]))
        self.assertEqual(["other"], [e["request"] for e in after["executions"]])
        self.command(*flags, "--apply", error=True)
        self.assertEqual(after, resource_ledger.inspect(self.f.root))

    def test_release_batch_reject_invalid_and_overlapping_targets(self):
        target = dict(request_id=self.f.request)
        before = resource_ledger.inspect(self.f.root)
        for entries in ([], target, [None], [{}], [target, target], [dict(target, extra=True)],
                        [target, dict(target, task_id="api")], [dict(target, task_id=None)],
                        [dict(target, owner_sha256=None)], [dict(target, owner_sha256="0" * 64)],
                        [dict(target, task_id="missing")], [dict(request_id="")]):
            with self.subTest(entries=entries):
                self.command(*self.batch(entries), error=True)
        for extra in (("--all-project",), ("--request-id", self.f.request), ("--task-id", "api")):
            self.command(*self.batch([target]), *extra, error=True)
        self.assertEqual(before, resource_ledger.inspect(self.f.root))

    def test_release_batch_partial_rechecks_only_failed_request(self):
        from lib.harness.dispatch import project_recovery
        self.fixture.prepare(self.fixture.pending("other"), slots.capacity())
        targets = [dict(request_id=self.f.request), dict(request_id="other")]
        flags = self.batch(targets)
        self.message(self.command(*flags)["user_message"])
        publish = project_recovery._publish

        def interrupt(root, host, actor, item, *args):
            if item["request_id"] == self.f.request:
                raise OSError("fixture interruption")
            return publish(root, host, actor, item, *args)

        with patch.object(project_recovery, "_publish", side_effect=interrupt):
            result = self.command(*flags, "--apply")
        self.assertEqual("partial", result["status"], result)
        self.assertEqual(["other"], [r["request_id"] for r in result["continued"]])
        self.assertEqual(targets[:1], result["retry_targets"])
        self.assertTrue(resource_ledger.inspect(self.f.root, self.f.request)["leases"])
        self.command(*flags, "--apply", error=True)
        self.message("复核未完成项")
        retry = self.batch(result["retry_targets"])
        self.message(self.command(*retry)["user_message"])
        result = self.command(*retry, "--apply")
        self.assertEqual([self.f.request], [r["request_id"] for r in result["continued"]])
        self.assertFalse(resource_ledger.inspect(self.f.root)["leases"])

    def test_release_batch_retry_after_parking_keeps_verified_owner(self):
        from lib.harness.dispatch import project_recovery

        self.fixture.prepare(self.fixture.pending("other"), slots.capacity())
        owner = self.fixture.index.parent.name
        flags = self.batch([dict(request_id=r, owner_sha256=owner) for r in (self.f.request, "other")])
        self.message(self.command(*flags)["user_message"])
        transfer = project_recovery._continue

        def interrupt(root, host, actor, request, **kwargs):
            if request == self.f.request and actor == slots.records.digest(self.pm.encode()):
                raise OSError("fixture after parking")
            return transfer(root, host, actor, request, **kwargs)

        with patch.object(project_recovery, "_continue", side_effect=interrupt):
            result = self.command(*flags, "--apply")
        self.assertEqual("partial", result["status"], result)
        self.assertEqual(["other"], [r["request_id"] for r in result["continued"]])
        parked = project_recovery._parking(self.f.root, "codex", self.f.request)
        self.assertEqual([dict(request_id=self.f.request, owner_sha256=parked)], result["retry_targets"])
        retry = self.batch(result["retry_targets"])
        self.command(*retry, "--apply", error=True)
        self.message("重新核对停放项")
        preview = self.command(*retry)
        self.assertEqual(["parked"], [r["action"] for r in preview["records"]])
        self.message(preview["user_message"])
        result = self.command(*retry, "--apply")
        self.assertEqual([self.f.request], [r["request_id"] for r in result["continued"]])
        self.assertFalse(result["records"])

    def test_batch_uncertain_transfer_requires_discovery(self):
        from lib.harness.dispatch import project_recovery

        flags = self.batch([dict(request_id=self.f.request, owner_sha256=self.fixture.index.parent.name)])
        self.message(self.command(*flags)["user_message"])
        transfer = project_recovery._continue

        def lost_reply(*args, **kwargs):
            transfer(*args, **kwargs)
            raise OSError("fixture lost continuation reply")

        with patch.object(project_recovery, "_continue", side_effect=lost_reply):
            result = self.command(*flags, "--apply")
        self.assertEqual([], result["retry_targets"])
        self.assertEqual("discover", result["retained"][0]["next_action"])
        self.assertEqual(slots.records.digest(self.pm.encode()),
                         project_recovery._rows(self.f.root, None, self.f.request)[0]["owner"])

    def test_release_batch_shared_record_and_unknown_stop(self):
        self.case.read()
        scope = self.siblings()
        for name in ("api", "second"):
            self.fixture.prepare(scope(name), slots.capacity())
        targets = [dict(request_id="siblings", task_id=t, owner_sha256=self.fixture.index.parent.name)
                   for t in ("api", "second")]
        flags = self.batch([dict(request_id=self.f.request), *targets], "release")
        preview = self.command(*flags)
        self.assertEqual(2, len(preview["records"]))
        self.message(preview["user_message"])
        result = self.command(*flags, "--apply")
        self.assertEqual("partial", result["status"], result)
        self.assertEqual([dict(request_id=self.f.request)], result["retry_targets"])
        self.assertFalse(resource_ledger.inspect(self.f.root, "siblings")["leases"])
        self.assertTrue(resource_ledger.inspect(self.f.root, self.f.request)["leases"])

    def test_release_scope_and_replay(self):
        self.fixture.prepare(self.fixture.pending("second"), slots.capacity())
        flags = ("--mode", "release", "--all-project")
        preview = self.command(*flags)
        self.assertEqual("preview", preview["status"])
        self.assertEqual(2, len(preview["records"]))
        self.message(preview["user_message"])
        self.command("--mode", "release", "--request-id", "second", "--apply", error=True)
        result = self.command(*flags, "--apply")
        self.assertEqual("released", result["status"])
        self.assertEqual([], result["continued"])
        self.assertFalse(resource_ledger.inspect(self.f.root)["leases"])
        self.command(*flags, "--apply", error=True)
        with self.assertRaises(task_delivery.DeliveryError):
            self.case.read()
        resume = ("--mode", "release-continue", "--all-project")
        self.message("重新纳管")
        self.message(self.command(*resume)["user_message"])
        result = self.command(*resume, "--apply")
        self.assertCountEqual([self.f.request, "second"], [r["request_id"] for r in result["continued"]])

    def test_release_current_pm_terminal_reassignment(self):
        self.case.read()
        self.fixture.finish_together([self.case])
        self.case.write(self.case.parent, [*self.case.parents, dict(type="event_msg",
            payload=dict(type="user_message", message="改派"))])
        result = self.case.invoke(["project-recovery", *self.fixture.pool, "--mode", "release-continue",
            "--request-id", self.f.request, "--task-id", "api"])
        self.assertEqual("continued", result["status"], result)
        self.assertFalse(self.f.writer().get("agent_ref"))
        self.assertFalse(resource_ledger.inspect(self.f.root)["leases"])
        with self.assertRaises(task_delivery.DeliveryError):
            self.case.read()
        prepared = self.fixture.prepare(self.case.scope, slots.capacity())
        self.assertNotEqual(self.case.claim["previous_sha256"], prepared["claim_sha256"])

    def test_release_new_registration_or_read_after_preview_rejected(self):
        flags = ("--mode", "release", "--all-project")
        self.message(self.command(*flags)["user_message"])
        self.fixture.pending("later")
        self.command(*flags, "--apply", error=True)
        self.message("检查")
        self.message(self.command(*flags)["user_message"])
        self.case.read()
        self.command(*flags, "--apply", error=True)
        self.assertEqual(self.case.initial, self.f.sha)

    def test_release_damaged_record_retains_writer_and_revokes_old_access(self):
        self.case.read()
        self.f.original.write_text("{}")
        self.case.parent.unlink()
        flags = ("--mode", "release", "--all-project")
        self.message(self.command(*flags)["user_message"])
        result = self.command(*flags, "--apply")
        self.assertEqual("partial", result["status"])
        self.assertTrue(result["retained"][0]["file_protection"])
        self.assertFalse(result["qa_accepted"])
        inventory = resource_ledger.inspect(self.f.root)
        self.assertTrue(inventory["leases"])
        self.assertFalse(inventory["executions"])
        with self.assertRaises(task_delivery.DeliveryError):
            self.case.read()
        self.assertEqual("{}", self.f.original.read_text())

    def test_release_confirmed_project_directive_is_once_only(self):
        from datetime import datetime, timezone
        import time

        self.message("全部释放")
        flags = ("--mode", "release", "--all-project", "--apply")
        self.command(*flags, error=True)
        time.sleep(1.01)
        with self.path.open("a") as out:
            out.write(json.dumps(dict(type="event_msg", timestamp=datetime.now(timezone.utc).isoformat(),
                                     payload=dict(type="user_message", message="全部释放"))) + "\n")
        self.assertEqual("released", self.command(*flags)["status"])
        self.command(*flags, error=True)

    def test_release_damaged_record_recheck_terminal_and_reject_old_publication(self):
        from lib.harness.dispatch import state_contract
        from lib.harness.task_graph import records

        self.case.read()
        before = self.f.original.read_bytes()
        self.f.original.write_text("{}")
        flags = ("--mode", "release", "--request-id", self.f.request)
        self.message(self.command(*flags)["user_message"])
        self.command(*flags, "--apply")
        self.assertTrue(resource_ledger.inspect(self.f.root, self.f.request)["leases"][0]["management_revoked"])
        with state_contract.upgrade_guard(lambda *args: None):
            pass
        self.f.original.write_bytes(before)
        with self.assertRaisesRegex(ValueError, "retired"):
            records.publish(self.f.original, before + b"\n", self.case.initial, root=self.f.root, task_update={})
        self.fixture.finish_together([self.case])
        self.message("复查")
        self.message(self.command(*flags)["user_message"])
        applied = self.command(*flags, "--apply")
        self.assertEqual("released", applied["status"], applied)
        self.assertFalse(resource_ledger.inspect(self.f.root)["leases"])
        with self.assertRaises(task_delivery.DeliveryError):
            self.case.read()

    def test_release_mixed_own_and_peer_then_resume_only_with_confirmation(self):
        scope = self.fixture.pending("sibling")
        from pathlib import Path
        path = Path(scope[5])
        with patch.dict(os.environ, CODEX_THREAD_ID=self.owner):
            # 当前 PM 单独登记一个待派发的请求，绝不沿用另一请求的身份。
            source = json.loads(path.read_text())
            source["request_id"] = "own"
            for task in source["tasks"]:
                task["request_id"] = "own"
            own = self.f.root / "own.json"
            own.write_text(json.dumps(source))
            self.case.invoke(["register", "--root", str(self.f.root), "--pm-id", self.pm, "--record", str(own)])
        flags = ("--mode", "release-continue", "--all-project")
        preview = self.command(*flags)
        self.assertEqual(3, len(preview["records"]))
        self.message("确认释放")
        self.command(*flags, "--apply", error=True)
        self.message("重新预览")
        self.message(self.command(*flags)["user_message"])
        result = self.command(*flags, "--apply")
        self.assertEqual(3, len(result["continued"]), result)
        with task_pool._index(self.f.root, self.pm, create=False) as (_, data):
            self.assertEqual(3, len(data["records"]))

    def test_release_unknown_turn_keeps_protection_until_rechecked(self):
        self.case.read()
        flags = ("--mode", "release", "--request-id", self.f.request)
        self.message(self.command(*flags)["user_message"])
        result = self.command(*flags, "--apply")
        self.assertEqual("partial", result["status"])
        self.assertFalse(resource_ledger.inspect(self.f.root)["executions"])
        self.assertTrue(resource_ledger.inspect(self.f.root)["leases"])
        with self.assertRaises(task_delivery.DeliveryError):
            self.case.read()
        self.fixture.finish_together([self.case])
        self.message("重新检查")
        self.message(self.command(*flags)["user_message"])
        result = self.command(*flags, "--apply")
        self.assertEqual("released", result["status"], result)
        self.assertFalse(resource_ledger.inspect(self.f.root)["leases"])

    def mixed_writers(self, *, failed=True):
        # 用真实签发、签收和失败结算建立历史，再按同一请求追加两项；仅原生日志是夹具。
        _, run = self.fixture.verified_turn()
        with (patch.object(task_delivery, "packaged_host", return_value=None),
              patch.object(slots.pool_cli, "packaged_host", return_value=None)):
            if failed:
                self.assertEqual("FAILED", self.fixture.failed_review(run)["state"])
            from tests.harness.dispatch.test_batch_review import BatchReviewTest

            f = self.f
            BatchReviewTest.append(self, "two")
            self.base, self.runs = slots.head(f.root), {}
            f.standards = None
            scratch = slots.project_scratch_name(f.root)
            with (slots.chdir(f.root), patch("lib.hosts.factory.packaged_host", return_value=None),
                  patch("lib.hosts.handoff.project_scratch_name", return_value=scratch),
                  patch("lib.harness.dispatch.pool_records.project_scratch_name", return_value=scratch)):
                result = BatchReviewTest.second_writer(self, defer_scope=True)
            self.assertEqual("BUILD_VERIFIED", result["writer"]["state"], result)
        writers = []
        for name, size in (("piece", 13), ("payroll", 6)):
            task = slots.test_writer_qa_handoff.writer_graph(f.root)[0]["tasks"][0]
            task.update(id=name, agent_alias="root-backend-" + name, semantic_locks=[],
                        owned_paths=[f"src/{name}-{n}" for n in range(size)])
            for doc in task["controlled_document_access"]["documents"]:
                doc["applies_to"] = task["owned_paths"]
            writers.append(task)
        f.update({"replan": {"request_id": f.request, "source": "approved addition", "add_writers": writers}})
        task_pool.register(f.root, f.pm, str(f.original), f.sha, None)
        cases = []
        self.fixture.launch["native_arguments"]["model"] = "independent"
        for task in writers:
            name = task["id"]
            target = [*self.fixture.pool, "--record", str(f.original), "--expect-sha256", f.sha,
                      "--request-id", f.request, "--task-id", name]
            with patch.object(self.fixture, "pending", return_value=target):
                case = self.fixture.bind_sibling(f.request)
            with patch.dict(os.environ, CODEX_THREAD_ID=case.startup["thread_id"]):
                result = task_delivery.read_task(f.root, f.pm, case.agent, f.request, name, None,
                                                 installed="codex", role="xy-backend", delivery_sha256=case.delivery)
                self.assertEqual("verified", result["status"])
            cases.append(case)
        return cases

    def test_mixed_history_recheck_by_lease_and_new_generation(self):
        from lib.harness.task_graph import records

        piece, payroll = self.mixed_writers()
        f = self.f
        before = f.original.read_bytes()
        flags = ("--mode", "release-continue", "--request-id", f.request)
        self.message(self.command(*flags)["user_message"])
        result = self.command(*flags, "--apply")
        self.assertEqual("partial", result["status"], result)
        self.assertEqual(["payroll", "piece"], result["retained"][0]["protected"])
        self.assertCountEqual(["BUILD_VERIFIED", "BUILD_VERIFIED", "FAILED"],
                              [t["state"] for t in result["retained"][0]["history"]])
        self.assertFalse(resource_ledger.inspect(f.root)["executions"])
        self.fixture.finish_together([payroll])
        self.case.parent.unlink()
        scope = ["--request-id", f.request, "--owner-sha256", records.digest(f.pm.encode()), "--task-id"]
        with patch.dict(os.environ, CODEX_THREAD_ID=self.owner):
            view = ["inspect-recovery", "--root", str(f.root), "--pm-id", self.pm, *scope]
            eligible = self.case.invoke([*view, "payroll"])
            blocked = self.case.invoke([*view, "piece"])
        self.assertEqual("eligible", eligible["status"], eligible)
        self.assertEqual(6, eligible["records"][0]["tasks"][0]["paths"])
        self.assertEqual(13, blocked["retained"][0]["paths"])
        self.assertIn("detail", blocked["retained"][0])
        self.assertNotIn(str(f.root), json.dumps(blocked))
        self.assertEqual(2, len(resource_ledger.inspect(f.root)["leases"]))
        terminal = payroll.child.read_bytes()
        payroll.child.unlink()
        check = ["--mode", "recheck", *scope]
        self.assertEqual("child_rollout_missing", self.command(*check, "payroll")["retained"][0]["detail"])
        payroll.child.write_bytes(terminal)
        self.assertEqual("cleaned", self.command(*check, "payroll")["status"])
        self.assertEqual("blocked", self.command(*check, "payroll")["status"])
        self.assertEqual(["piece"], [r["task"] for r in resource_ledger.inspect(f.root)["leases"]])
        self.fixture.finish_together([piece])
        self.case.parent.unlink()
        self.assertEqual("cleaned", self.command(*check, "piece")["status"])
        self.assertFalse(resource_ledger.inspect(f.root)["leases"])
        self.assertEqual(before, f.original.read_bytes())
        source = slots.test_writer_qa_handoff.writer_graph(f.root)[0]
        original = f.root / "next.json"
        original.write_text(json.dumps(source))
        with patch.dict(os.environ, CODEX_THREAD_ID=self.owner):
            self.case.invoke(["register", "--root", str(f.root), "--pm-id", self.pm, "--record", str(original)])
        self.assertEqual(before, f.original.read_bytes())

    def test_mixed_history_initial_release_keeps_only_unknown_writer(self):
        piece, payroll = self.mixed_writers(failed=False)
        self.fixture.finish_together([payroll])
        before = self.f.original.read_bytes()
        flags = ("--mode", "release", "--request-id", self.f.request)
        preview = self.command(*flags)
        self.assertEqual(["piece"], preview["records"][0]["protected"], preview)
        self.assertIn(dict(task_id="qa", state="DECLARED"), preview["records"][0]["history"])
        self.message(preview["user_message"])
        result = self.command(*flags, "--apply")
        self.assertFalse(result["qa_accepted"])
        self.assertEqual(["piece"], [r["task"] for r in resource_ledger.inspect(self.f.root)["leases"]])
        self.assertEqual(before, self.f.original.read_bytes())
        start = len(piece.parents)
        piece.followup()
        for row in piece.parents[start:]:
            if item := row["payload"].get("item"):
                item.update(agent_path=piece.agent, agent_thread_id=piece.startup["thread_id"])
        piece.write(piece.parent, piece.parents)
        self.message("复查")
        preview = self.command(*flags)
        task, = preview["records"][0]["tasks"]
        self.assertEqual(("piece", 13, "terminal"), (task["task_id"], task["paths"], task["reason"]))
        self.message(preview["user_message"])
        piece.child.unlink()
        self.command(*flags, "--apply", error=True)
        self.assertTrue(resource_ledger.inspect(self.f.root)["leases"])

    def test_release_failed_qa_is_history_not_current_acceptance(self):
        _, run = self.fixture.verified_turn()
        with (patch.object(task_delivery, "packaged_host", return_value=None),
              patch.object(slots.pool_cli, "packaged_host", return_value=None)):
            failed = self.fixture.failed_review(run)
        self.assertEqual("FAILED", failed["state"])
        before = self.f.original.read_bytes()
        flags = ("--mode", "release-continue", "--request-id", self.f.request)
        self.message(self.command(*flags)["user_message"])
        result = self.command(*flags, "--apply")
        self.assertFalse(result["qa_accepted"])
        self.assertEqual([], result["continued"])
        self.assertEqual("review_original_then_register_new_record", result["records"][0]["next_action"])
        with patch.dict(os.environ, CODEX_THREAD_ID=self.owner):
            view = self.case.invoke(["inspect-recovery", "--root", str(self.f.root), "--pm-id", self.pm, "--discover"])
        history, = view["released"]
        self.assertEqual("RELEASED", history["state"])
        self.assertIn(dict(task_id="qa", state="FAILED"), history["history"])
        self.assertEqual(before, self.f.original.read_bytes())
        self.assertFalse(self.case.invoke(["resume-view", *self.fixture.pool])["qa_checkpoints"])

    def test_release_bad_index_does_not_authorize_or_forget_leases(self):
        from lib.harness.dispatch import project_recovery
        from lib.harness.task_graph import records

        self.case.read()
        self.fixture.index.write_bytes(b"{}")
        flags = ("--mode", "release", "--all-project")
        with patch.object(project_recovery, "_boot_identity", return_value="a"*64):
            self.message(self.command(*flags)["user_message"])
            self.assertEqual("partial", self.command(*flags, "--apply")["status"])
            with task_pool._index(self.f.root, self.f.pm, create=False) as (_, data):
                self.assertFalse(data["records"])
            original = self.fixture.index.with_name("recovery-index-" + records.digest(b"{}") + ".json")
            self.assertEqual(b"{}", original.read_bytes())
            self.assertTrue(resource_ledger.inspect(self.f.root)["leases"])
            self.message("复核")
            self.message(self.command(*flags)["user_message"])
            self.assertEqual("blocked", self.command(*flags, "--apply")["status"])
        with patch.object(project_recovery, "_boot_identity", return_value="b"*64):
            self.message("复核")
            self.message(self.command(*flags)["user_message"])
            self.assertEqual("released", self.command(*flags, "--apply")["status"])
            self.assertFalse(resource_ledger.inspect(self.f.root)["leases"])

    def test_release_current_pm_prepared_task_no_implicit_restart(self):
        scope = self.fixture.pending("stage")
        self.case.invoke(["claim", *scope, *slots.capacity(), "--prepare-only"])
        flags = ("--mode", "release", "--request-id", "stage", "--task-id", "api")
        preview = self.command(*flags)
        self.assertEqual(["api"], preview["records"][0]["preparations"])
        self.message(preview["user_message"])
        self.assertEqual("released", self.command(*flags, "--apply")["status"])
        with task_pool._index(self.f.root, self.f.pm, create=False) as (_, data):
            self.assertFalse(data["records"][scope[5]].get("preparations"))
        self.assertEqual("verified", self.case.read()["status"])

    def test_release_interruption_reconciles_only_the_published_record(self):
        self.fixture.prepare(self.fixture.pending("second"), slots.capacity())
        flags = ("--mode", "release-continue", "--all-project")
        self.message(self.command(*flags)["user_message"])
        original = resource_ledger.finish
        def crash(conn, path, current, **kwargs):
            if path == str(self.f.original) and current != self.case.initial:
                raise OSError("fixture interrupted after replacement")
            return original(conn, path, current, **kwargs)
        with patch.object(resource_ledger, "finish", side_effect=crash):
            self.command(*flags, "--apply", error=True)
        self.assertTrue(resource_ledger.inspect(self.f.root)["pending"])
        self.command(*flags, "--apply", error=True)
        self.message("核对后继续")
        self.message(self.command(*flags)["user_message"])
        result = self.command(*flags, "--apply")
        self.assertEqual({self.f.request, "second"}, {r["request_id"] for r in result["continued"]})
        self.assertFalse(resource_ledger.inspect(self.f.root)["pending"])

    def test_release_active_qa_retains_original_writer_evidence(self):
        self.fixture.verified_turn()
        target = {**self.f.target, "task_id": "qa"}
        task_pool.operate(self.f.root, self.f.pm, "claim", slots.test_writer_qa_handoff.CAPACITY,
                          target=target, expected=self.f.sha)
        original = self.f.original.read_bytes()
        flags = ("--mode", "release", "--request-id", self.f.request)
        self.message(self.command(*flags)["user_message"])
        result = self.command(*flags, "--apply")
        self.assertIn("qa", [t["kind"] for t in result["records"][0]["tasks"]])
        self.assertFalse(result["qa_accepted"])
        self.assertFalse(resource_ledger.inspect(self.f.root)["executions"])
        self.assertEqual(original, self.f.original.read_bytes())
        self.assertEqual("BUILD_VERIFIED", self.f.writer()["state"])
        self.assertFalse(self.case.invoke(["resume-view", *self.fixture.pool])["qa_checkpoints"])

    def test_release_multiple_originals_in_request_share_handoff(self):
        for name in ("audit-one", "audit-two"):
            source, _ = slots.test_writer_qa_handoff.writer_graph(self.f.root, light=True)
            writer = source["task"]
            writer.update(id=name, request_id="pair", agent_alias="root-backend-" + name, owned_paths=["src/" + name])
            for doc in writer["controlled_document_access"]["documents"]:
                doc["applies_to"] = writer["owned_paths"]
            original = self.f.root / (name + ".json")
            original.write_text(json.dumps(source))
            self.case.invoke(["register", *self.fixture.pool, "--record", str(original)])
        flags = ("--mode", "release-continue", "--request-id", "pair")
        self.message(self.command(*flags)["user_message"])
        result = self.command(*flags, "--apply")
        self.assertEqual(2, len(result["continued"]), result)
        self.assertEqual("verified", self.case.read()["status"])
