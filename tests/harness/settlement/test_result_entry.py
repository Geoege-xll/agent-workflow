"""Exercise the result PM entry on isolated registered originals. Native observations are fixtures."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import tempfile
from threading import Barrier
import unittest
from unittest.mock import patch

from lib.harness.dispatch import pool_cli, task_delivery, task_pool
from lib.harness.task_graph import cli, records
from tests.harness.task_graph.test_task_graph_records import graph


class ResultEntryTest(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory(dir=os.environ.get("AWF_TEST_SCRATCH")))).resolve()
        self.root = self.work / "project"
        self.root.mkdir()
        (self.root / "src").mkdir()
        state = self.work / "pool"
        state.mkdir(mode=0o700)
        env = {key: value for key, value in os.environ.items() if not key.startswith("AGENT_WORKFLOW_")}
        env[task_pool.STATE_HOME_ENV] = str(state)
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.original = self.root / "original.json"
        self.pack = self.work / "accepted pack.json"
        self.export = self.work / "export receipt.json"
        self.event = self.work / "native event.log"
        self.result = self.work / "audit ($).log"
        self.log = self.work / "check.log"
        self.event.write_bytes(b"fixture terminal event")
        self.result.write_bytes(b"fixture result with findings")
        self.log.write_bytes(b"fixture check output")
        self.evidence = ["--completion", str(self.event), "--result", str(self.result)]

    def invoke(self, args, *, code=0):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = pool_cli.main(args)
        self.assertEqual(code, status, out.getvalue() + err.getvalue())
        return json.loads(err.getvalue() if code else out.getvalue())

    def export_pack(self):
        args = ["task", "--root", str(self.root), "--input", str(self.original),
                "--output", str(self.pack), "--expect-sha256", "missing"]
        if not self.light:
            args.extend(["--task-id", "api"])
        receipt = cli._record_command(cli._parser().parse_args(args))
        self.export.write_text(json.dumps(receipt))
        return receipt

    def start(self, *, light=False, kind="read_only", commands=(), bind=True):
        self.light = light
        host = "claude" if light else "codex"
        self.pm = host + ":fixture-pm"
        self.agent = {"host": host, "agent_id": "fixture-child"}
        source = graph()
        task = source["tasks"][0]
        if kind != "writer":
            task.pop("controlled_document_projection", None)
        task.update(task_type=kind, verification_commands=list(commands))
        if light:
            source = cli.export_task_pack(source, task["id"])
            source["task"]["workflow_level"] = "Light"
        self.original.write_text(json.dumps(source))
        target = {"record": str(self.original), "request_id": task["request_id"], "task_id": task["id"]}
        self.base = ["settle-result", "--root", str(self.root), "--pm-id", self.pm,
                     "--request-id", target["request_id"], "--task-id", target["task_id"]]
        capacity = {"configured_subagents": 2, "configured_writers": 1, "host_available_subagents": 2}
        sha = records.digest(self.original.read_bytes())
        task_pool.register(self.root, self.pm, str(self.original), sha, None)
        claim = task_pool.operate(self.root, self.pm, "claim", capacity, target=target, expected=sha)
        self.claim = claim
        if light:
            self.export_pack()
        if bind:
            self.bound = task_pool.bind(self.root, self.pm, claim, self.agent)
        if not light:
            self.export_pack()
        self.preview = [*self.base, "--export-receipt", str(self.export), *self.evidence]

    def update(self, operation):
        body = self.original.read_bytes()
        cli.publish_task_update(self.original, self.root, records.decode(body), body, records.digest(body),
                                {"tasks": {"api": operation}})

    def blocked(self, args):
        before = self.original.read_bytes()
        result = self.invoke(args, code=2)
        self.assertEqual(before, self.original.read_bytes())
        self.assertEqual("blocked", result["status"])
        self.assertTrue(result["next_action"] and result["reason"])
        return result

    def issue(self):
        claim = self.work / "claim.json"
        claim.write_text(json.dumps(self.claim))
        self.ids = [*self.base[1:], "--agent-id", self.agent["agent_id"]]
        bind = ["bind", *self.base[1:5], "--host", self.agent["host"], "--agent-id", self.agent["agent_id"],
                "--receipt", str(claim)]
        receipt = self.invoke(bind)
        self.assertIn("delivery_credential", receipt)
        self.assertNotIn("delivery_credential", self.invoke(bind))
        return receipt["delivery_credential"]

    def with_input(self, argv, value, *, code=0):
        with patch("sys.stdin", StringIO(value + "\n")):
            return self.invoke(argv, code=code)

    def test_concurrent_creation_replay_preserves_first_unread_credential(self):
        self.start()
        observation = {**self.bound, "native_creation_evidence": {"call_id": "fixture"}}
        ready = Barrier(2, timeout=5)

        def observe():
            ready.wait()
            return task_delivery.issue_bound(self.root, self.pm, observation, installed=None)

        with ThreadPoolExecutor(max_workers=2) as workers:
            futures = [workers.submit(observe) for _ in range(2)]
            results = [future.result() for future in futures]
        credentials = [r["delivery_credential"] for r in results if "delivery_credential" in r]
        self.assertEqual(1, len(credentials))
        # 未抢到池锁的并发调用可能被拒绝。锁释放后再次观察必须只返回原绑定。
        replay = task_delivery.issue_bound(self.root, self.pm, observation, installed=None)
        self.assertNotIn("delivery_credential", replay.keys())
        self.assertEqual(observation, replay)
        ids = [*self.base[1:], "--agent-id", self.agent["agent_id"]]
        self.with_input(["task-refresh", *ids], "x" * 43, code=2)
        self.assertEqual("verified", self.with_input(["task-read", *ids], credentials[0])["status"])

    def test_lost_delivery_proof_cannot_reissue_after_revision(self):
        self.start(bind=False)
        credential = self.issue()
        self.update({"revise": {"set": {"goal": "updated after delivery"}, "source": "user:change"}})
        with task_pool._index(self.root, self.pm, create=False) as (index, _):
            locator = task_delivery._file(index, self.agent)
            locator.unlink()
        observation = {"status": "bound", "agent_ref": self.agent, "target": self.claim["target"],
                       "native_creation_evidence": {"call_id": "fixture"}}
        replay = task_delivery.issue_bound(self.root, self.pm, observation, installed=None)
        self.assertNotIn("delivery_credential", replay.keys())
        self.assertEqual("blocked", replay["delivery_status"])
        self.with_input(["task-refresh", *self.ids], credential, code=2)
        self.assertFalse(locator.exists())

    def test_interrupted_first_delivery_retries_only_before_receipt_commit(self):
        self.start()
        observation = {**self.bound, "native_creation_evidence": {"call_id": "fixture"}}

        def observe():
            return task_delivery.issue_bound(self.root, self.pm, observation, installed=None)

        with patch.object(task_pool, "_save", side_effect=OSError("before receipt commit")):
            self.assertEqual("blocked", observe()["delivery_status"])
        # 首次提交之前的中断可重试。若已提交但响应丢失，不得猜测原凭据未送达。
        with task_pool._index(self.root, self.pm, create=False) as (index, _):
            locator = task_delivery._file(index, self.agent)
        self.assertFalse(locator.exists())
        save = task_pool._save

        def interrupt_after_commit(destination, data):
            save(destination, data)
            raise OSError("after receipt commit")

        with patch.object(task_pool, "_save", side_effect=interrupt_after_commit):
            interrupted = observe()
        self.assertEqual("blocked", interrupted["delivery_status"])
        self.assertNotIn("delivery_credential", interrupted.keys())
        original = locator.read_bytes()
        replay = observe()
        self.assertNotIn("delivery_credential", replay.keys())
        self.assertEqual(observation, replay)
        self.assertEqual(original, locator.read_bytes())

    def test_bound_delivery_after_scratch_loss_and_registered_result_replay(self):
        self.enterContext(patch.object(tempfile, "tempdir", str(self.work)))
        scratch = Path(records.scratch_workspace(self.root, "request-1")["scratch_dir"])
        self.original = scratch / "record.json"
        self.start(light=True, kind="evidence", bind=False)
        credential = self.issue()
        self.pack.unlink()
        self.export.unlink()
        shutil.rmtree(scratch)
        self.assertNotIn(credential, json.dumps(self.invoke(["resume-view", *self.base[1:7]])))
        delivered = self.with_input(["task-read", *self.ids], credential)
        self.assertEqual(self.agent, delivered["task_pack"]["task"]["agent_ref"])
        self.assertNotIn(str(scratch), json.dumps(delivered))
        self.assertNotIn(credential, json.dumps(delivered))
        self.with_input(["task-read", *self.ids], credential, code=2)
        preview = self.invoke([*self.base, *self.evidence])
        self.assertEqual("preview", preview["status"], preview)
        self.assertNotIn("--task-pack", preview["submit_args"])
        self.assertEqual(delivered["pack_sha256"], preview["task_pack"]["sha256"])
        accept = [*self.base, "--accept-preview"]
        self.with_input(accept, json.dumps({**preview, "result_sha256": []}), code=2)
        raw = self.result.read_bytes()
        self.result.write_text("changed after preview")
        self.with_input(accept, json.dumps(preview), code=2)
        self.result.write_bytes(raw)
        self.assertEqual("settled", self.with_input(accept, json.dumps(preview))["status"])
        self.assertEqual("replayed", self.invoke(self.base)["status"])
        self.with_input(["task-refresh", *self.ids], credential, code=2)

    def test_delivery_denies_unbound_wrong_identity_ambiguous_and_mutated_bytes(self):
        self.start(bind=False)
        probe = ["task-read", *self.base[1:], "--agent-id", self.agent["agent_id"]]
        unavailable = self.with_input(probe, "bad", code=2)
        credential = self.issue()
        for key, value in (("--pm-id", "codex:other"), ("--agent-id", "other"), ("--request-id", "other"),
                           ("--task-id", "other"), ("--root", str(self.work))):
            changed = probe.copy()
            changed[changed.index(key) + 1] = value
            self.assertEqual(unavailable, self.with_input(changed, credential, code=2))
        self.assertEqual(unavailable, self.with_input(probe, "x" * 43, code=2))
        with task_pool._index(self.root, self.pm, create=False) as (index, data):
            locator = task_delivery._file(index, self.agent)
            original = locator.read_bytes()
            grant = records.decode(original)
            auth = Path(grant["facts"]["complete"]["path"])
        for fake in (True, grant["commitment"], "0" * 64):
            locator.write_text(json.dumps({**grant, "accepted": fake}))
            self.blocked([*self.base, *self.evidence])
        locator.write_bytes(original)
        durable = records.record_path(auth, root=self.root)
        raw = durable.read_bytes()
        durable.write_bytes(raw + b" ")
        self.assertEqual(unavailable, self.with_input(probe, credential, code=2))
        durable.write_bytes(raw)
        other = self.root / "another.json"
        # 相同请求和任务 ID，但不重复占用外部文件与语义锁，单独验证交付歧义。
        duplicate = graph()
        duplicate.update(active_paths=[], active_semantic_locks=[])
        other.write_text(json.dumps(duplicate))
        task_pool.register(self.root, self.pm, str(other), records.digest(other.read_bytes()), None)
        self.assertEqual(unavailable, self.with_input(probe, credential, code=2))

    def test_delivery_is_revision_scoped_and_acknowledgment_pins_current_original(self):
        self.start(bind=False)
        credential = self.issue()
        self.update({"revise": {"set": {"goal": "review the corrected target"}, "source": "user:change"}})
        self.with_input(["task-read", *self.ids], credential, code=2)
        current = self.with_input(["task-refresh", *self.ids], credential)["delivery_credential"]
        self.with_input(["task-read", *self.ids], credential, code=2)
        implicit = ["task-read", *self.ids[:4], *self.ids[-2:]]
        delivered = self.with_input(implicit, current)
        self.assertEqual("review the corrected target", delivered["task_pack"]["task"]["goal"])
        self.blocked([*self.base, *self.evidence])
        ack = ["task-ack", *self.ids, "--ack-source", "native:worker-ack", "--revision"]
        self.with_input([*ack, "2"], current, code=2)
        self.assertEqual("acknowledged", self.with_input([*ack, "1"], current)["status"])
        preview = self.invoke([*self.base, *self.evidence])
        self.assertEqual("settled", self.invoke(preview["submit_args"])["status"])

    def test_read_only_preview_no_writes_and_recovery_of_published_evidence(self):
        self.start(light=True)
        self.assertNotIn("agent_ref", records.decode(self.pack.read_bytes())["task"])

        def inventory():
            return {path: (path.stat().st_mtime_ns, None if path.is_dir() else path.read_bytes())
                    for path in self.work.rglob("*")}

        before = inventory()
        resumed = self.invoke(["resume-view", "--root", str(self.root), "--pm-id", self.pm,
                               "--request-id", "request-1"])["in_flight"]
        self.assertEqual([("api", "inspect_bound_agent", "settle-result")],
                         [(row["task_id"], row["next_action"], row.get("result_entry")) for row in resumed])
        waiting = self.invoke(self.base)
        self.assertEqual(("waiting", True), (waiting["status"], waiting["active"]))
        self.assertIn("--completion EVENT", waiting["missing"])
        preview = self.invoke(self.preview)
        self.assertEqual(("preview", True), (preview["status"], preview["active"]))
        self.assertEqual(before, inventory())
        self.assertNotIn("fixture result with findings", json.dumps(preview))
        submit = preview["submit_args"]
        result = self.invoke(submit)
        self.assertEqual(("settled", False, "RESULT_VERIFIED"), (result["status"], result["active"], result["state"]))
        self.assertEqual(result["record_sha256"], records.digest(self.original.read_bytes()))
        saved = inventory()
        self.blocked(submit)
        self.assertEqual("replayed", self.invoke(self.base)["status"])
        self.assertEqual(saved, inventory())
        self.result.write_bytes(b"tampered")
        self.blocked(self.base)

    def test_prepared_operation_binds_identity_claim_version_and_all_input_bytes(self):
        self.start(kind="evidence", commands=["check", {"run": "reject", "expected": "exit 3"}])
        missing = self.invoke(self.preview)
        self.assertEqual("check", missing["remaining_commands"][0])
        self.blocked([*self.preview, "--check", "1", str(self.log), "--check", "3", str(self.log)])
        checks = ["--check", "0", str(self.log), "--check", "3", str(self.log)]
        preview = self.invoke([*self.preview, *checks])
        submit = preview["submit_args"]
        for field, wrong in (("--agent-id", "other"), ("--pm-id", "codex:another"),
                             ("--task-id", "other"), ("--request-id", "other"), ("--task-pack-sha256", "a" * 64),
                             ("--confirm-sha256", "a" * 64), ("--expect-sha256", "a" * 64), ("--check", "7")):
            with self.subTest(field=field):
                forged = submit.copy()
                forged[forged.index(field) + 1] = wrong
                self.blocked(forged)
        self.blocked([*submit, "--retire"])
        for path in (self.pack, self.event, self.result, self.log):
            with self.subTest(artifact=path.name):
                content = path.read_bytes()
                path.write_bytes(content + b" ")
                self.blocked(submit)
                path.write_bytes(content)
        self.event.unlink()
        self.blocked(submit)
        self.event.write_bytes(b"fixture terminal event")
        self.blocked([*self.preview, *checks, "--result", str(self.original)])
        self.blocked([*self.preview, *checks, "--check", "0", str(self.log)])
        self.assertEqual("settled", self.invoke(submit)["status"])
        task = records.decode(self.original.read_bytes())["tasks"][0]
        saved = json.loads(task["acceptance_evidence"][-1].split(" settlement: ", 1)[1])
        self.assertEqual([("check", 0), ("reject", 3)], [(v["command"], v["exit_code"]) for v in saved["verification"]])
        self.assertEqual(self.agent, saved["completion"]["agent_ref"])

    def test_scratch_locator_keeps_preclaim_bytes_while_preview_and_recovery_follow_pool(self):
        # 复现压缩恢复时看到的两个不同摘要。原领取前的 scratch 文件仍可读，
        # 实际受管绑定和结算使用池解析的原件，不允许用旧文件摘要覆盖当前 CAS。
        self.enterContext(patch.object(tempfile, "tempdir", str(self.work)))
        scratch = Path(records.scratch_workspace(self.root, "request-1")["scratch_dir"])
        self.original = scratch / "record.json"
        self.start(light=True)
        stale = records.digest(self.original.read_bytes())
        self.assertNotEqual(stale, self.bound["sha256"])
        preview = self.invoke(self.preview)
        self.assertEqual(str(self.original), preview["target"]["record"])
        self.assertEqual(self.bound["sha256"], preview["record_sha256"])
        self.assertIn("locator only", preview["record_guidance"])
        self.assertIn("submit_args unchanged", preview["submission"])
        self.assertNotIn(str(self.work / "pool"), json.dumps(preview))
        submit = preview["submit_args"]
        index = submit.index("--expect-sha256") + 1
        self.assertEqual(self.bound["sha256"], submit[index])
        refused = self.blocked([*submit[:index], stale, *submit[index + 1:]])
        self.assertEqual((True, self.bound["sha256"]), (refused["active"], refused["record_sha256"]))
        self.assertEqual(preview["record_guidance"], refused["record_guidance"])
        self.assertEqual(preview, self.invoke(self.preview))
        settled = self.invoke(submit)
        self.assertEqual(("settled", False), (settled["status"], settled["active"]))
        recovered = self.invoke(self.base)
        self.assertEqual(("replayed", False, settled["record_sha256"]),
                         (recovered["status"], recovered["active"], recovered["record_sha256"]))
        self.assertEqual(stale, records.digest(self.original.read_bytes()))

    def test_revision_needs_ack_and_current_export_even_for_same_child(self):
        self.start()
        stale = self.invoke(self.preview)["submit_args"]
        self.update({"revise": {"set": {"goal": "Review the additional controlled input"}, "source": "user:change"}})
        self.blocked(stale)
        self.blocked(self.preview)
        self.pack = self.work / "revised.json"
        self.export = self.work / "revision-receipt.json"
        current = self.export_pack()
        self.update({"ack_revision": {"agent_ref": self.agent, "revision": 1, "delivery_source": str(self.pack),
                                      "ack_source": "native:fixture-ack"}})
        self.blocked(self.preview)
        preview = self.invoke([*self.base, "--task-pack-sha256", current["sha256"], *self.evidence])
        self.assertEqual("settled", self.invoke(preview["submit_args"])["status"])
        revised = records.decode(self.original.read_bytes())["tasks"][0]
        self.assertEqual({"revision": 1, "agent_ref": self.agent, "source": str(self.result)}, revised["revision_result"])

    def test_rejects_unbound_task(self):
        self.start(bind=False)
        self.assertTrue(self.blocked(self.preview)["active"])

    def test_unknown_or_altered_pack_never_approved_by_preview(self):
        self.start()
        pack = records.decode(self.pack.read_bytes())
        for changes in ({"id": "other"}, {"goal": "other"}, {"agent_ref": {**self.agent, "agent_id": "other"}}):
            with self.subTest(changes=changes):
                modified = {**pack, "task": {**pack["task"], **changes}}
                self.pack.write_text(json.dumps(modified))
                self.blocked([*self.base, "--task-pack", str(self.pack), "--task-pack-sha256",
                              records.digest(self.pack.read_bytes()), *self.evidence])
        self.update({"withdraw": {"reason": "user:cancel"}})
        self.assertTrue(self.blocked(self.base)["active"])

    def test_writer_must_use_implementation_handoff(self):
        self.start(kind="writer", commands=["build"])
        self.assertIn("writer-to-qa", self.blocked(self.base)["reason"])
