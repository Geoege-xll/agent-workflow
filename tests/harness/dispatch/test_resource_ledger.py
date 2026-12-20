"""中央资源占用的黑盒回归。只使用隔离任务池和合成的任务记录。"""

import json
import subprocess
import tempfile
import unittest
from unittest import mock

from lib.harness.dispatch import pool_index, pool_storage, resource_ledger as ledger, task_pool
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

    def test_round_trip_keeps_each_original_baseline_and_rejects_stale_confirmation(self):
        f = self.fixture
        first = f.record("first", request="pair")
        second = f.record("second", request="pair", path="src/two")
        f.reg(first)
        f.reg(second)
        saved = {file: file.read_bytes() for file in f.state.rglob("document-baseline-*.json")}
        self.assertEqual(2, len(saved))
        preview = self.maintenance("takeover", "pair")
        token = preview["confirm_sha256"]
        self.assertEqual({str(path): f.sha(path) for path in (first, second)},
                         {item["record"]: item["document_binding"]["original_sha256"] for item in preview["records"]})
        (f.root / "docs").mkdir()
        bad = f.root / "docs/extra.log"
        bad.write_text("unauthorized")
        self.assertIn("extra.log", self.maintenance("takeover", "pair", token, code=2)["error"])
        bad.unlink()
        self.maintenance("takeover", "pair", token)
        self.assertEqual(0, f.call(["view"])["registered_records"])
        f.pm = self.actor
        bad.write_text("unreviewed")
        for problem in (f.reg(first, expect=2), f.claim(second, request="pair", expect=2)):
            self.assertIn("extra.log", problem["error"])
        bad.unlink()
        f.reg(first, "--title", "reviewed by second")
        back = ["takeover", "--from-pm-id", self.actor, "--request-id", "pair", "--reason", "return"]
        f.env["CODEX_THREAD_ID"] = "conversation-A"
        f.pm = "codex:conversation-A"
        returning = f.call(back)
        f.call([*back, "--confirm-sha256", returning["confirm_sha256"]])
        f.env["CODEX_THREAD_ID"] = "second"
        self.assertIn("stale", self.maintenance("takeover", "pair", token, code=2)["error"])
        self.assertEqual(0, f.call(["view"], pm=self.actor)["registered_records"])
        with pool_index.locked_index(f.root, f.pm, create=False) as (_, data):
            self.assertEqual("reviewed by second", data["records"][str(first)]["title"])
        self.assertEqual(saved, {file: file.read_bytes() for file in f.state.rglob("document-baseline-*.json")})
        self.assertEqual("claimed", f.claim(second, request="pair")["status"])

    def test_transfer_rejects_changed_original_and_missing_or_resigned_baseline(self):
        f = self.fixture
        path = f.record("move")
        f.reg(path)
        baseline, = f.state.rglob("document-baseline-*.json")
        original, saved = path.read_bytes(), baseline.read_bytes()
        token = self.maintenance("takeover", "move")["confirm_sha256"]
        path.write_bytes(original + b"\n")
        self.assertIn("fingerprint", self.maintenance("takeover", "move", token, code=2)["error"])
        path.write_bytes(original)
        baseline.rename(hidden := baseline.with_suffix(".hidden"))
        self.assertIn("document baseline", self.maintenance("takeover", "move", code=2)["error"])
        hidden.rename(baseline)
        changed = json.loads(saved)["baseline"]
        changed["original_sha256"] = "0" * 64
        pool_storage.save_json(baseline, {"baseline": changed, "sha256": records.digest(pool_storage.json_body(changed))})
        self.assertIn("document baseline", self.maintenance("takeover", "move", token, code=2)["error"])
        baseline.write_bytes(saved)
        self.maintenance("takeover", "move", token)
        f.pm = self.actor
        with ledger.connect(f.root, write=True) as conn:
            # 模拟此前只保留占用、尚未记录独立登记凭证的项目。
            conn.execute("DROP TABLE registration_baselines")
        self.assertIn("baseline registration", f.reg(path, expect=2)["error"])
        self.assertIn("baseline registration", f.claim(path, expect=2)["error"])
        self.assertEqual(saved, baseline.read_bytes())
        independent = f.record("fresh", path="src/fresh")
        f.reg(independent)
        f.claim(independent)
        self.assertIn("baseline registration", f.reg(path, expect=2)["error"])

    def test_transfer_rechecks_external_workspace_and_rejects_shared_record(self):
        f = self.fixture
        shared = f.record("shared", level="Full")
        body = json.loads(shared.read_bytes())
        body["request_scope"] = {"neighbor": "discussion_only"}
        f.write(shared, body)
        f.reg(shared)
        self.assertIn("shared request", self.maintenance("takeover", "shared", code=2)["error"])

        def git(*args):
            return subprocess.check_output(["git", "-C", str(f.root), *args], text=True).strip()

        git("init", "-q")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "--allow-empty", "-qm", "base")
        head = git("rev-parse", "HEAD")
        worker, integration = f.work / "worker", f.work / "integration"
        for directory in (worker, integration):
            git("worktree", "add", "--detach", "-q", str(directory), head)
        path = f.record("workspace", level="Full", path="src/worker")
        body = json.loads(path.read_bytes())
        body["tasks"][0]["execution_workspace"] = {"root": str(worker), "base_revision": head, "head_revision": head}
        body["worktree_integrations"] = {"workspace": {
            "root": str(integration), "target_branch": "main", "target_base": head,
            "head_revision": None, "verification": []}}
        f.write(path, body)
        f.reg(path)
        token = self.maintenance("takeover", "workspace")["confirm_sha256"]
        (worker / "docs").mkdir()
        (worker / "docs/trace.log").write_text("unreviewed")
        self.assertIn("trace.log", self.maintenance("takeover", "workspace", token, code=2)["error"])

    def test_failed_index_publication_and_interrupted_transfer_preserve_authority(self):
        from lib.harness.dispatch import pool_control
        from types import SimpleNamespace

        f = self.fixture
        self.enterContext(mock.patch.object(tempfile, "tempdir", str(f.work)))
        path = f.record("interrupt")
        with (mock.patch.object(task_pool, "_save", side_effect=OSError("disk full")),
              self.assertRaisesRegex(OSError, "disk full")):
            task_pool.register(f.root, f.pm, str(path), f.sha(path), None)
        self.assertFalse(list(f.state.rglob("document-baseline-*.json")))
        self.assertFalse(self.inspect()["pending"])
        f.reg(path)
        token = self.maintenance("takeover", "interrupt")["confirm_sha256"]
        args = SimpleNamespace(command="takeover", from_pm_id=f.pm, pm_id=self.actor, request_id="interrupt",
                               reason="approved review", confirm_sha256=token)
        with (mock.patch.object(pool_control, "os", SimpleNamespace(environ=f.env)),
              mock.patch.object(ledger, "_event", side_effect=OSError("interrupted")),
              self.assertRaisesRegex(OSError, "interrupted")):
            pool_control.maintain(f.root, args, None)
        self.assertEqual(1, f.call(["view"])["registered_records"])
        self.assertEqual(0, f.call(["view"], pm=self.actor)["registered_records"])
        self.maintenance("takeover", "interrupt", token)
        self.assertEqual(1, f.call(["view"], pm=self.actor)["registered_records"])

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

    def test_abandon_preview_expires_across_identical_reregistration(self):
        f = self.fixture
        path = f.record("again")
        original = path.read_bytes()
        f.reg(path, "--title", "same")
        old = self.maintenance("abandon", "again")
        f.withdraw(path, "again")
        f.call(["archive", "--record", str(path), "--expect-sha256", f.sha(path)])
        path.write_bytes(original)
        f.reg(path, "--title", "same")
        current = self.maintenance("abandon", "again")
        for key in ("record", "generation", "sha256", "entry_sha256"):
            self.assertEqual(old["records"][0][key], current["records"][0][key])
        self.assertIn("stale", self.maintenance("abandon", "again", old["confirm_sha256"], code=2)["error"])
        self.assertEqual(current, self.maintenance("abandon", "again"))
        self.assertNotEqual(old["confirm_sha256"], current["confirm_sha256"])
        self.assertEqual(1, f.call(["view"])["registered_records"])

        # 合规退役只需账本中的登记身份，不依赖仍可读的文档文件，也不补采它。
        with ledger.connect(self.root) as conn:
            digest, = conn.execute("SELECT sha256 FROM registration_baselines WHERE path=?", (str(path),)).fetchone()
        document = pool_storage.document_path(self.root, digest)
        document.rename(document.with_suffix(".unavailable"))
        self.assertEqual(current, self.maintenance("abandon", "again"))
        token = current["confirm_sha256"]
        applied = self.maintenance("abandon", "again", token)
        self.assertEqual("abandoned", applied["status"])
        self.assertEqual(applied, self.maintenance("abandon", "again", token))
        self.assertEqual(0, f.call(["view"])["registered_records"])
        self.assertFalse(document.exists())
        self.assertEqual(original, path.read_bytes())
        with ledger.connect(self.root, write=True) as conn:
            conn.execute("UPDATE registration_baselines SET sha256=? WHERE path=?", ("f" * 64, str(path)))
        self.assertIn("stale", self.maintenance("abandon", "again", token, code=2)["error"])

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
        self.assertIn("stale", self.maintenance("takeover", "move", token, code=2)["error"])
        for pm in [f.pm, self.actor]:
            self.assertEqual(0, f.call(["view"], pm=pm)["registered_records"])
        f.claim(path, expect=2)
        # 原件同名同内容重登时，旧确认不能复用，封存文件仍可由归档事件定位。
        f.reg(f.record("move"))
        fresh = self.maintenance("takeover", "move")
        self.assertNotEqual(token, fresh["confirm_sha256"])
        self.maintenance("takeover", "move", token, code=2)
        with ledger.connect(f.root) as conn:
            detail, = conn.execute("SELECT detail FROM events WHERE action='archive'").fetchone()
            archived, = json.loads(detail)["document_baselines"]
            self.assertNotEqual(archived["sha256"], fresh["records"][0]["document_binding"]["sha256"])
            self.assertTrue(pool_storage.document_path(f.root, archived["sha256"]).is_file())
            self.assertEqual(1, conn.execute("SELECT COUNT(*) FROM registration_baselines").fetchone()[0])

    def test_crash_after_index_replace_recovers_once(self):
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
        body["task"].pop("controlled_document_projection", None)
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

    def test_view_preserves_known_tasks_and_diagnoses_each_unregistered_entry_without_admission(self):
        f = self.fixture
        known = f.record("known")
        f.reg(known)
        unknown = f.record("unknown", path="src/two")
        external = f.record("temporary", path="src/three").rename(f.work / "temporary.json")
        with mock.patch.object(tempfile, "tempdir", str(f.work)), pool_index.locked_index(
                f.root, f.pm, create=False) as (file, data):
            for path in (unknown, external):
                snap = task_pool._snapshot(f.root, str(path))
                data["records"][str(path)] = {**snap.binding, "title": path.stem,
                                              "footprint": task_pool.occupancy_footprint(snap)}
            pool_storage.save_json(file, data)
        before = file.read_bytes()
        view = f.call(["view", *f.capacity])
        self.assertEqual([str(known)], [item["record"] for item in view["tasks"]])
        self.assertEqual(1, view["registered_records"])
        errors = {item["record"]: item["error"] for item in view["errors"]}
        self.assertIn("missing project registration", errors[str(unknown)])
        self.assertIn("outside managed scratch", errors[str(external)])
        self.assertIsNone(view["admission"])
        f.claim(known, expect=2)
        f.claim(unknown, expect=2)
        self.assertEqual(before, file.read_bytes())

    def test_second_light_registration_cannot_freeze_first_pm(self):
        f = self.fixture
        path = f.record("owner")
        f.reg(path)
        f.claim(path)
        other = f.record("peer", request="owner", path="src/peer")
        f.pm = self.actor
        self.assertIn("ownership overlaps", f.reg(other, expect=2)["error"])
        f.withdraw(path, "owner")

    def test_read_scope_shares_writer_path_keeps_explicit_locks_and_legacy_reservation(self):
        f = self.fixture
        original = f.record("writing", path="src/api")
        f.reg(original)
        f.claim(original)
        f.pm = self.actor
        audit = f.record("audit", path="src/api")
        source = json.loads(audit.read_bytes())
        task = source["task"]
        task.update(task_type="read_only", role="xy-qa", verification_commands=[],
                    audit_surfaces=["standards-conformance"], semantic_locks=["review"])
        f.write(audit, source)
        f.reg(audit)
        self.assertEqual("claimed", f.claim(audit)["status"])
        lease, = self.inspect("audit")["leases"]
        self.assertEqual(([], ["review"]), (lease["paths"], lease["locks"]))
        from lib.harness.dispatch import pool_records
        snap = pool_records.snapshot(self.root, str(audit))
        with ledger.connect(self.root, write=True) as conn:
            conn.execute("UPDATE leases SET paths=? WHERE task='audit'", (ledger.encode(["src/api"]),))
            ledger.check_projection(conn, self.root, snap)
            self.assertEqual(["src/api"], ledger.leased_paths(conn, audit, snap.tasks[0]))
