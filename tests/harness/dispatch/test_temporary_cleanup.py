"""跨请求清理只使用测试池、测试原件及独立的原生记录夹具。"""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from lib.harness.dispatch import host_events, native_evidence, task_pool
from tests.harness.dispatch import test_acceptance_snapshot, test_task_pool


class TemporaryCleanupTest(unittest.TestCase):
    def setUp(self):
        app = self.app = test_task_pool.TaskPoolTest()
        self.addCleanup(app.doCleanups)
        app.setUp()
        self.enterContext(patch.object(tempfile, "tempdir", str(app.work)))
        self.doc = app.root / "docs/development.md"
        self.doc.parent.mkdir()
        self.doc.write_text("# Original guide\n")

    def observation(self, original):
        app = self.app
        request = original.stem
        proof = app.work / f"{request}-proof.json"
        native = app.work / f"{request}-native.json"
        observed = app.work / f"{request}-observation.json"
        log = app.work / f"{request}-log"
        log.write_text("preserved")
        app.write(proof, [{"path": str(log), "sha256": app.sha(log)}])
        planned = task_pool.closeout(app.root, app.pm, request, proof)
        target, = planned["targets"]
        agent = target["agent_ref"]
        app.write(native, {"method": "thread/closed", "params": {"threadId": agent["agent_id"]}})
        app.write(observed, {"schema_version": 1, "agent_ref": agent, "outcome": "closed",
                             "native_evidence": {"path": str(native), "sha256": app.sha(native)},
                             "preservation": planned["preservation"]})
        locator = {"record": str(original), "request_id": request, "task_id": target["task_id"]}
        return locator, target["sha256"], observed

    def prepare(self):
        app = self.app
        current = app.record("current")
        app.reg(current)
        claim = app.claim(current)
        snap = task_pool._snapshot(app.root, str(current))
        task, = snap.tasks
        marker = host_events._dispatch_marker(app.root, app.pm, claim, task)
        self.pack = Path(host_events._pack(app.root, app.pm, claim, snap, task, marker, "codex")["path"])
        owner = app.pm.partition(":")[2]
        self.parent = app.work / "parent.jsonl"
        self.parent.write_text(json.dumps({"type": "session_meta", "payload": {"id": owner, "cwd": str(app.root)}}) + "\n")
        with task_pool._index(app.root, app.pm, create=False) as (index, _):
            scan = native_evidence.ParentRollouts(app.root, owner, self.parent, [self.parent], index=index, marker=marker)
            scan.binding({"example": True}, publish=True)
            self.anchor = native_evidence._binding_anchor(index, marker)
            self.cursor, = self.anchor.parent.glob("cursor-*.json")
            self.pin = index.with_name(self.pack.name)
        bound = app.bind_source_writer(claim, "current-agent")
        app.graph_call("update", "--input", str(current), "--expect-sha256", bound["sha256"], "--patch", "-",
                       patch={"tasks": {"current": {"set": {"state": "BUILD_VERIFIED"}}}})
        self.args = self.observation(current)

    def finish(self):
        return task_pool.finish_closeout(self.app.root, self.app.pm, *self.args)["cleanup"]

    def previous(self):
        app = self.app
        old = app.record("previous", state="BUILD_VERIFIED", path="src/previous")
        source = json.loads(old.read_bytes())
        source["task"]["agent_ref"] = {"host": "codex", "agent_id": "previous-agent"}
        app.write(old, source)
        app.reg(old)
        task_pool.finish_closeout(app.root, app.pm, *self.observation(old))
        self.doc.write_text("# Updated guide\n")
        return old

    def test_previous_document_revision_does_not_block_current_cleanup(self):
        old = self.previous()
        prior = old.read_bytes()
        self.prepare()
        result = self.finish()
        self.assertFalse(self.pack.exists(), result)
        self.assertFalse(self.pin.exists() or self.cursor.exists())
        self.assertEqual(3, result["removed_files"])
        self.assertEqual(prior, old.read_bytes())
        self.assertTrue(self.anchor.exists() and self.parent.exists())
        self.assertEqual("skipped", self.finish()["status"])

    def test_proof_loss_and_active_sibling_during_removal(self):
        app = self.app
        self.previous()
        self.prepare()
        active = app.record("active", path="src/active")
        app.reg(active)
        # 当前登记仍须按今天的文档校验。历史保全清单损坏时不能确定引用，也不得删除。
        self.doc.write_text("# Unexpected change\n")
        with self.assertRaisesRegex(task_pool.TaskGraphError, "development.md"):
            self.finish()
        self.doc.write_text("# Updated guide\n")
        proof = app.work / "previous-log"
        proof.write_text("changed")
        self.assertEqual("deferred", self.finish()["status"])
        self.assertTrue(self.pack.exists() and self.pin.exists() and self.cursor.exists())
        proof.write_text("preserved")

        unlink = os.unlink
        conflicts = []

        def race(name, **kwargs):
            if name == self.pack.name and not conflicts:
                # 独立进程尝试在删除前追加引用，不能穿过原件发布锁。
                denied = app.graph_call("update", "--input", str(active), "--expect-sha256", app.sha(active),
                                        "--patch", "-", code=2, patch={"tasks": {"active": {
                                            "append": {"acceptance_evidence": [str(self.pack)]}}}})
                conflicts.append(denied["error"])
            return unlink(name, **kwargs)

        with patch.object(os, "unlink", side_effect=race):
            result = self.finish()
        self.assertEqual(2, result["removed_files"], result)
        self.assertIn("record directory is busy", conflicts[0])
        self.assertTrue(self.cursor.exists() and self.anchor.exists())
        self.assertFalse(self.pack.exists() or self.pin.exists())

    def test_interrupted_after_copy_removal_retries_only_remaining_owned_files(self):
        self.prepare()
        unlink = os.unlink

        def interrupted(name, **kwargs):
            if name == self.pin.name and not self.pack.exists():
                raise InterruptedError("interrupted before removing ownership pin")
            return unlink(name, **kwargs)

        with patch.object(os, "unlink", side_effect=interrupted):
            result = self.finish()
        self.assertEqual(("deferred", 1), (result["status"], result["removed_files"]))
        self.assertTrue(self.pin.exists() and self.cursor.exists())
        self.assertFalse(self.pack.exists())
        original = Path(self.args[0]["record"])
        retired = original.read_bytes()
        self.assertEqual(2, self.finish()["removed_files"])
        self.assertFalse(self.pin.exists() or self.cursor.exists())
        self.assertEqual(0, self.finish()["removed_files"])
        self.assertEqual(retired, original.read_bytes())

    def test_last_request_reclaims_verified_peer_cursor_without_its_own_anchor(self):
        app = self.app
        self.prepare()
        other = app.record("last", path="src/last")
        app.reg(other)
        self.assertEqual(2, self.finish()["removed_files"])
        self.assertTrue(self.cursor.exists())
        untouched = self.cursor.with_name("cursor-" + "0" * 64 + ".json")
        untouched.write_bytes(self.cursor.read_bytes())
        app.record("last", state="BUILD_VERIFIED", path="src/last")
        source = json.loads(other.read_bytes())
        source["task"]["agent_ref"] = {"host": "codex", "agent_id": "last-agent"}
        app.write(other, source)
        app.reg(other)
        args = self.observation(other)
        result = task_pool.finish_closeout(app.root, app.pm, *args)
        self.assertEqual(1, result["cleanup"]["removed_files"], result)
        self.assertFalse(self.cursor.exists())
        self.assertTrue(untouched.exists() and self.anchor.exists())
        replay = task_pool.finish_closeout(app.root, app.pm, *args)
        self.assertFalse(replay["updated"])
        self.assertEqual(0, replay["cleanup"]["removed_files"])

    def test_cursor_reference_and_corruption_only_hold_the_shared_file(self):
        app = self.app
        old = self.previous()
        prior = old.read_bytes()
        self.prepare()
        source = json.loads(prior)
        source["task"]["acceptance_evidence"].append(f"preserve {self.cursor}")
        app.write(old, source)
        result = self.finish()
        self.assertEqual("temporary_state_referenced", result["reason"], result)
        self.assertEqual(2, result["removed_files"])
        self.assertFalse(self.pack.exists() or self.pin.exists())
        old.write_bytes(prior)
        original = self.cursor.read_bytes()
        self.cursor.write_bytes(b"{}")
        self.assertEqual("deferred", self.finish()["status"])
        self.assertEqual(b"{}", self.cursor.read_bytes())
        self.cursor.write_bytes(original)
        self.assertEqual(1, self.finish()["removed_files"])
        self.assertFalse(self.cursor.exists())


class HistoricalCursorTest(unittest.TestCase):
    def test_retired_full_requires_its_sealed_snapshot_and_latest_native_turn(self):
        history = test_acceptance_snapshot.AcceptanceSnapshotTest()
        self.addCleanup(history.doCleanups)
        history.start()
        app = history.fixture
        history.retire(app.target)
        history.retire(history.qa)
        (app.root / "src/one").write_text("later version")
        (app.root / "docs/development.md").write_text("# Later guide\n")

        # 以已有夹具生成真实 Full 交付、验收和退役原件。仅隔离最后回合的宿主查询。
        def shared(completed):
            with task_pool._index(app.root, app.pm, create=False) as (index, data):
                snapshots = task_pool._closeout_snapshots(app.root, data, "next")
                return task_pool._verified_cursor_peers(app.root, app.pm, index, data, "next", snapshots,
                                                       lambda *_: completed) is None

        self.assertTrue(shared(False))
        self.assertFalse(shared(True))
        seal = json.loads(history.seal.read_bytes())
        seal["accepted_files"]["src/one"][1] = 0o111
        task_pool._save(history.seal, seal)
        self.assertTrue(shared(True))
