"""中央资源占用的黑盒回归。只使用隔离任务池和合成的任务记录。"""

import json
import tempfile
import unittest
from unittest import mock

from lib.harness.dispatch import pool_index, resource_ledger as ledger
from lib.harness.task_graph import records
from tests.harness.dispatch import test_task_pool as pool


class ResourceLedgerTest(unittest.TestCase):
    def setUp(self):
        self.fixture = pool.TaskPoolTest()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.root = self.fixture.root
        self.actor = "codex:second"
        self.fixture.env["CODEX_THREAD_ID"] = "second"

    def inspect(self, request=None):
        return self.fixture.call(["inspect", *(["--request-id", request] if request else [])])

    def maintenance(self, name, request, digest=None, *, code=0):
        cmd = [name, "--request-id", request, "--reason", "approved review",
               "--from-pm-id", "codex:conversation-A"]
        if digest:
            cmd.extend(["--confirm-sha256", digest])
        return self.fixture.call(cmd, pm=self.actor, expect=code)

    def test_transfer_fences_old_pm_preserves_original_and_replays_receipt(self):
        f = self.fixture
        path = f.record("move")
        f.reg(path)
        original = path.read_bytes()
        preview = self.maintenance("takeover", "move")
        self.assertEqual("preview", preview["status"])
        self.assertEqual(0, f.call(["view"], pm=self.actor)["registered_records"])
        token = preview["confirm_sha256"]
        applied = self.maintenance("takeover", "move", token)
        self.assertEqual(applied, self.maintenance("takeover", "move", token))
        self.assertFalse(applied["qa_accepted"])
        self.assertEqual(0, f.call(["view"])["registered_records"])
        self.assertEqual(path.read_bytes(), original)
        f.claim(path, expect=2)
        f.pm = self.actor
        self.assertEqual("claimed", f.claim(path)["status"])
        self.assertEqual(1, len(self.inspect()["executions"]))

    def test_abandon_preview_cas_ownership_and_replay(self):
        f = self.fixture
        path = f.record("drop")
        f.reg(path)
        original = path.read_bytes()
        token = self.maintenance("abandon", "drop")["confirm_sha256"]
        f.env["CODEX_THREAD_ID"] = "other"
        self.maintenance("abandon", "drop", token, code=2)
        f.env["CODEX_THREAD_ID"] = "second"
        self.maintenance("abandon", "drop", "f"*64, code=2)
        self.assertEqual(1, f.call(["view"])["registered_records"])
        outcome = self.maintenance("abandon", "drop", token)
        self.assertEqual("abandoned", outcome["status"])
        self.assertEqual(outcome, self.maintenance("abandon", "drop", token))
        self.assertEqual(0, f.call(["view"])["registered_records"])
        self.assertEqual(original, path.read_bytes())
        f.reg(path, expect=2)
        fresh = f.record("fresh")
        f.reg(fresh)
        f.claim(fresh)

    def test_transfer_then_archive_does_not_resurrect_old_owner(self):
        f = self.fixture
        path = f.record("move")
        f.reg(path)
        token = self.maintenance("takeover", "move")["confirm_sha256"]
        self.maintenance("takeover", "move", "a" * 64, code=2)
        self.assertEqual(1, len(list(f.state.rglob("index.json"))))
        self.maintenance("takeover", "move", token)
        f.withdraw(path, "move")
        f.call(["archive", "--record", str(path), "--expect-sha256", f.sha(path)], pm=self.actor)
        for pm in [f.pm, self.actor]:
            self.assertEqual(0, f.call(["view"], pm=pm)["registered_records"])
        f.claim(path, expect=2)

    def test_crash_after_index_replace_recovers_once(self):
        from lib.harness.dispatch import task_pool
        f = self.fixture
        path = f.record("pending")
        with (mock.patch.object(tempfile, "tempdir", str(f.work)),
              mock.patch.object(ledger, "finish", side_effect=OSError("power loss")),
              self.assertRaisesRegex(OSError, "power loss")):
            task_pool.register(f.root, f.pm, str(path), f.sha(path), None)
        pending = self.inspect()["pending"]
        self.assertEqual(1, len(pending))
        self.assertEqual(pending, self.inspect("pending")["pending"])
        self.assertFalse(self.inspect("other")["pending"])
        f.call(["recover"])
        f.call(["recover"])
        self.assertEqual([], self.inspect()["pending"])
        self.assertFalse(self.inspect("pending")["pending"])
        self.assertEqual("claimed", f.claim(path)["status"])

    def test_expired_or_missing_instance_does_not_release_and_new_audit_can_start(self):
        f = self.fixture
        original = f.record("held", path="src/api")
        f.reg(original)
        token = self.maintenance("abandon", "held")["confirm_sha256"]
        f.claim(original)
        with ledger.connect(self.root, write=True) as conn:
            conn.execute("UPDATE executions SET observed=1")
        self.assertTrue(self.inspect()["executions"][0]["review_due"])
        self.maintenance("takeover", "held", code=2)
        self.maintenance("abandon", "held", token, code=2)
        self.assertEqual(1, len(self.inspect()["leases"]))
        # 仅破坏另一个 PM 的历史。活动边界由派发时的事务保留。
        old_index, = f.state.rglob("index.json")
        old_index.write_text("missing")
        original.unlink()
        f.pm = "claude:independent"
        blocked = f.record("blocked", path="src/api/orders")
        f.reg(blocked)
        self.assertIn("occupancy conflict", f.claim(blocked, expect=2)["error"])
        audit = f.record("audit", path="src/report")
        body = json.loads(audit.read_bytes())
        body["task"].update(task_type="read_only", role="xy-qa", owned_paths=[], verification_commands=[],
                            audit_surfaces=["standards-conformance"])
        body["task"]["controlled_document_access"]["documents"][0]["applies_to"] = []
        f.write(audit, body)
        f.reg(audit)
        self.assertEqual("claimed", f.claim(audit)["status"])
        self.assertEqual(1, len(self.inspect()["leases"]))

    def test_interrupted_publication_requires_exact_before_or_after(self):
        f = self.fixture
        path = f.record("original")
        f.reg(path)
        before = path.read_bytes()
        after = before + b"\n"
        # 等价于 os.replace 之前和之后分别被终止，且未执行 finally。
        for step in ("before", "after"):
            plan = ledger._project(self.root, records.decode(after), records.digest(after))
            if step == "before":
                # 中断的计划拟将原请求替换为新请求。回滚前两者都应能找到待恢复的原件。
                plan["requests"] = ["proposed"]
            with ledger.connect(self.root, write=True) as conn:
                conn.execute("INSERT INTO pending VALUES(?,?,?)",
                             (str(path), records.digest(before), ledger.encode(plan)))
            path.write_bytes(b"unknown")
            ledger.reconcile(self.root)
            self.assertEqual(1, len(self.inspect()["pending"]))
            self.assertEqual(1, len(self.inspect("original")["pending"]))
            self.assertEqual(step == "before", bool(self.inspect("proposed")["pending"]))
            path.write_bytes(after if step == "after" else before)
            ledger.reconcile(self.root)
            self.assertFalse(self.inspect()["pending"])
            self.assertFalse(self.inspect("proposed")["pending"])
            with ledger.connect(self.root) as conn:
                self.assertEqual(f.sha(path), conn.execute("SELECT sha FROM registrations").fetchone()[0])

    def test_abnormal_foreign_history_not_scanned_or_used_for_authorization(self):
        f = self.fixture
        old = f.record("old", path="src/old")
        f.reg(old)
        f.claim(old)
        f.pm = self.actor
        other = f.record("other", path="src/other")
        f.reg(other)
        with ledger.connect(self.root, write=True) as conn:
            conn.executemany("INSERT INTO registrations VALUES(?,?,?,?,1,'registered',1)",
                             ((f"/historical/{i}", "foreign", "foreign", "sealed") for i in range(10000)))
        from lib.harness.dispatch import task_pool
        with (mock.patch.object(task_pool, "_inventories", side_effect=AssertionError("history scan")),
              mock.patch.object(pool_index, "inventories", side_effect=AssertionError("history scan"))):
            self.assertEqual("claimed", task_pool.operate(
                f.root, f.pm, "claim", dict(configured_subagents=2, configured_writers=1, host_available_subagents=1),
                target={"record": str(other), "request_id": "other", "task_id": "other"},
                expected=f.sha(other))["status"])

    def test_missing_database_cannot_create_empty_authority(self):
        f = self.fixture
        path = f.record("held")
        f.reg(path)
        f.claim(path)
        db, = f.state.rglob("active.sqlite3")
        db.rename(db.with_suffix(".missing"))
        f.pm = self.actor
        self.assertIn("missing project resource ledger", f.reg(f.record("second"), expect=2)["error"])
        self.assertFalse(db.exists())

    def test_second_light_registration_cannot_freeze_first_pm(self):
        f = self.fixture
        path = f.record("owner")
        f.reg(path)
        f.claim(path)
        other = f.record("peer", request="owner", path="src/peer")
        f.pm = self.actor
        self.assertIn("ownership overlaps", f.reg(other, expect=2)["error"])
        f.withdraw(path, "owner")
