"""真实登记与事务下的只读切换门禁。"""

import json
import unittest

from lib.harness.dispatch import pool_storage, resource_ledger as ledger, state_contract
from tests.harness.dispatch import test_task_pool as pool


class ExecutionContractTest(unittest.TestCase):
    def test_released_and_resumed_require_original_receipt_and_generation(self):
        from lib.harness.dispatch import execution_slots
        from tests.harness.dispatch.test_execution_slots import ExecutionSlotsTest, capacity

        fixture = ExecutionSlotsTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        case = fixture.case
        path = execution_slots._receipt_path(fixture.index, fixture.f.target)

        def check(occupied=1):
            # 复用执行槽的受管签发夹具，只有实体包的校验在真实双端打包用例中独立覆盖。
            with state_contract.upgrade_guard(lambda *args: None) as result:
                self.assertEqual(result["registrations"], 1)
                # 本夹具使用 v2 完成回执，执行位和写租约同时归还，续办时同时重新取得。
                self.assertEqual((occupied, occupied, 0), (result["occupied_executions"], result["leases"],
                                                   result["missing_acceptance_slots"]))

        marker = case.grant.with_suffix(".issued")
        saved = marker.read_bytes()
        case.grant.rename(hidden := case.grant.with_suffix(".hidden"))
        marker.rename(pending := marker.with_suffix(".pending"))
        check()  # 绑定已经完成，但首签还没有开始。
        pending.rename(marker)
        pool_storage.save_json(marker, {**json.loads(saved), "preparing": True})
        with self.assertRaisesRegex(RuntimeError, "incomplete delivery"):
            check()
        hidden.rename(case.grant)
        with self.assertRaises(RuntimeError):
            check()
        marker.write_bytes(saved)
        check()
        case.read()
        case.followup(message=True)
        receipt = fixture.release(case)
        for state in ("released", "resumed"):
            if state == "resumed":
                fixture.resume(case, receipt, *capacity())
            check(0 if state == "released" else 1)
            path.rename(hidden := path.with_suffix(".missing"))
            with self.assertRaisesRegex(RuntimeError, "generation and receipt"):
                check()
            hidden.rename(path)
            with ledger.connect(fixture.f.root, write=True) as conn:
                conn.execute("UPDATE executions SET slot='bound'")
            with self.assertRaisesRegex(RuntimeError, "generation and receipt"):
                check()
            with ledger.connect(fixture.f.root, write=True) as conn:
                conn.execute("UPDATE executions SET slot=?", (state,))
        with ledger.connect(fixture.f.root, write=True) as conn:
            conn.execute("DELETE FROM operations WHERE digest LIKE 'execution:%'")
        with self.assertRaisesRegex(RuntimeError, "generation and receipt"):
            check()


class StateContractTest(unittest.TestCase):
    def setUp(self):
        self.pool = pool.TaskPoolTest()
        self.addCleanup(self.pool.doCleanups)
        self.pool.setUp()
        self.path = self.pool.record("ongoing", level="Full")
        self.pool.reg(self.path)

    def check(self):
        with state_contract.upgrade_guard(self.fail) as result:
            return result["registrations"]

    def tree(self):
        return {p: p.read_bytes() for p in self.pool.state.rglob("*") if p.is_file()}

    def test_unregistered_declaration_is_not_a_new_binding_or_permission(self):
        payload = json.loads(self.path.read_bytes())
        added = self.pool.child(payload["tasks"][0])
        payload["tasks"].append(added)

        def publish():
            body = json.dumps(payload).encode()
            with ledger.publication(self.pool.root, self.path, self.path, self.path.read_bytes(), body):
                self.path.write_bytes(body)

        publish()
        before = self.tree()
        with state_contract.upgrade_guard(self.fail) as result:
            self.assertEqual((1, 0, 0), (result["unregistered_members"], result["occupied_executions"], result["leases"]))
        self.assertEqual(before, self.tree())
        self.assertIn("explicit register", self.pool.call(["view"])["errors"][0]["error"])
        for change in ({"state": "RUNNING"}, {"claim_basis_sha256": "a" * 64, "claim_prior_state": "READY"},
                       {"request_id": "other"}, {"agent_ref": {"host": "codex", "agent_id": "child"}}):
            with self.subTest(change=change):
                payload["tasks"][-1] = {**added, **change}
                publish()
                with self.assertRaises(RuntimeError):
                    self.check()
        payload["tasks"][-1] = added
        payload["tasks"][0]["agent_alias"] = "other-backend"
        publish()
        with self.assertRaisesRegex(RuntimeError, "registered task identity"):
            self.check()

    def test_only_current_registration_and_private_evidence_are_required(self):
        past = self.pool.record("past", path="src/past")
        self.pool.reg(past)
        ledger.settle(self.pool.root, str(past), self.pool.sha(past))
        past.unlink()
        baseline, = (file for file in self.pool.state.rglob("document-baseline-*.json")
                     if json.loads(file.read_bytes())["baseline"]["identity"]["request"] == "ongoing")
        before = self.tree()
        self.assertEqual(1, self.check())
        self.assertEqual(before, self.tree())
        baseline.write_bytes(before[baseline] + b" ")
        with self.assertRaisesRegex(RuntimeError, "ongoing.*document baseline"):
            self.check()
        baseline.write_bytes(before[baseline])
        with ledger.connect(self.pool.root, write=True) as conn:
            conn.execute("DROP TABLE registration_baselines")
        changed = self.tree()
        with self.assertRaisesRegex(RuntimeError, "ongoing.*baseline registration"):
            self.check()
        self.assertEqual(changed, self.tree())

    def test_pending_and_unknown_ledger_are_never_recovered_or_migrated(self):
        with ledger.connect(self.pool.root, write=True) as conn:
            conn.execute("INSERT INTO pending VALUES(?,?,?)", (str(self.path), "absent", "{}"))
        before = self.tree()
        with self.assertRaisesRegex(RuntimeError, "pending publication.*ongoing"):
            self.check()
        self.assertEqual(before, self.tree())
        with ledger.connect(self.pool.root, write=True) as conn:
            conn.execute("DELETE FROM pending")
            conn.execute("PRAGMA user_version=77")
        with self.assertRaisesRegex(RuntimeError, "unsupported resource ledger version 77"):
            self.check()

    def test_busy_slot_and_inconsistent_active_projection_fail_closed(self):
        slot = next(self.pool.state.rglob("index.json")).parent
        with pool_storage.pm_pool_lock(slot), self.assertRaises(RuntimeError):
            self.check()
        self.pool.claim(self.path)
        with state_contract.upgrade_guard(self.fail):
            with self.assertRaises(BlockingIOError):
                with pool_storage.pm_pool_lock(slot):
                    self.fail("PM slot must remain protected until pointer publication")
        with ledger.connect(self.pool.root, write=True) as conn:
            conn.execute("DELETE FROM leases WHERE path=?", (str(self.path),))
        with self.assertRaisesRegex(RuntimeError, "leases"):
            self.check()

    def test_only_an_empty_git_coordination_lock_can_lack_a_ledger(self):
        common = self.pool.root / ".git"
        common.mkdir()
        with pool_storage.admission_lock(common):
            self.assertEqual(1, self.check())
        project = pool_storage.project_pool(common)
        slot = project / ("1" * 64)
        slot.mkdir(mode=0o700)
        pool_storage.save_json(slot / "index.json", {"records": {}})
        with self.assertRaisesRegex(RuntimeError, "active.sqlite3"):
            self.check()

    def test_missing_registration_and_unsupported_index_cannot_be_ignored(self):
        file, = self.pool.state.rglob("index.json")
        saved = file.read_bytes()
        pool_storage.save_json(file, {**json.loads(saved), "schema_version": True})
        with self.assertRaisesRegex(RuntimeError, "index format"):
            self.check()
        file.write_bytes(saved)
        with ledger.connect(self.pool.root, write=True) as conn:
            conn.execute("DELETE FROM registrations")
        with self.assertRaisesRegex(RuntimeError, "missing original registration"):
            self.check()
