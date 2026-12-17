"""通过真实独立 CLI 进程验证 PM 私有登记、原件恢复、容量和有界归档。"""

import concurrent.futures
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from threading import Event
from types import SimpleNamespace
from time import monotonic
import unittest
from unittest import mock
from uuid import uuid4

from lib.harness.dispatch import pool_index, pool_records, pool_storage, task_delivery, task_pool
from lib.harness.task_graph import records as task_graph_records
from lib.hosts import antigravity_dispatch
from lib.harness.settlement.closeout import claude_hook_projection
from lib.harness.task_graph.cli import export_task_pack
from lib.harness.task_graph.records import digest
from tests.harness.task_graph.test_task_graph_records import graph
from tests.harness.task_graph.test_task_graph_init import BUILTIN_ENGINEERING


PACK = Path(__file__).resolve().parents[3]
HISTORICAL_ENGINEERING_SHA = "c1f00aa29c8395a376463e7c1ca940b70b7d511b663103d05201557404909e25"
DEEPLY_NESTED_JSON = b"[" * 1100 + b"0" + b"]" * 1100


def freeze_engineering_source(payload, fingerprint):
    for leaf in payload["standards_contract"]["leaves"]:
        if leaf["path"] == BUILTIN_ENGINEERING:
            leaf["content_fingerprint"] = fingerprint
    for task in ([payload["task"]] if "task" in payload else payload["tasks"]):
        for document in task.get("controlled_document_access", {}).get("documents", []):
            if document["path"] == BUILTIN_ENGINEERING:
                document["content_fingerprint"] = fingerprint


class TaskPoolTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory(dir=os.environ.get("AWF_TEST_SCRATCH")))
        self.work = Path(directory).resolve()
        self.root = self.work / "project"
        self.root.mkdir()
        (self.root / "src").mkdir()
        (self.root / "src/known").touch()
        self.pm = "codex:conversation-A"
        self.capacity = ["--configured-subagents", "2", "--configured-writers", "1",
                         "--host-available-subagents", "2"]
        # 子进程各自启动、退出，只共享当前测试所属的系统 scratch，绝不碰宿主 PM 的索引。
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("AGENT_WORKFLOW_")}
        self.state = self.work / "state"
        self.state.mkdir(mode=0o700)
        self.env.update(TMPDIR=str(self.work), PYTHONDONTWRITEBYTECODE="1",
                        AWF_TASK_POOL_STATE_HOME=str(self.state))
        # 源码夹具的进程内调用与子进程一样，不能继承验证 runner 的实装包根。
        isolated = {k: v for k, v in os.environ.items() if not k.startswith("AGENT_WORKFLOW_")}
        isolated["AWF_TASK_POOL_STATE_HOME"] = str(self.state)
        self.enterContext(mock.patch.dict(os.environ, isolated, clear=True))

    def call(self, args, *, expect=0, pm=None, project=None):
        raw = subprocess.run([sys.executable, "-B", str(PACK / "lib/task_pool_cli.py"), *args,
                              "--root", str(project or self.root), "--pm-id", pm or self.pm],
                             cwd=self.root, env=self.env, capture_output=True, check=False, text=True)
        if expect is None:
            return raw
        self.assertEqual(expect, raw.returncode, raw.stderr)
        return json.loads(raw.stdout if expect == 0 else raw.stderr)

    def record(self, name, *, request=None, state="READY", level="Light", path="src/one"):
        source = graph()
        source.update(request_id=request or name, active_paths=[], active_semantic_locks=[])
        task = source["tasks"][0]
        task.update(id=name, request_id=request or name, state=state, owned_paths=[path], semantic_locks=[])
        for doc in task["controlled_document_access"]["documents"]:
            doc["applies_to"] = [path]
        if level == "Light":
            source = export_task_pack(source, name)
            source["task"]["workflow_level"] = "Light"
            source["task"].pop("controlled_document_projection", None)
            source.pop("qa_checkpoint", None)
            source.pop("qa_checkpoint_fingerprint", None)
        dest = self.root / (name + ".json")
        self.write(dest, source)
        return dest

    def child(self, task):
        # Full 图要求无依赖 Writer 具有独立写入面；子节点及其规范覆盖一起绑定。
        child = copy.deepcopy(task)
        child.update(id="part", owned_paths=["src/part"])
        for doc in child["controlled_document_access"]["documents"]:
            doc["applies_to"] = ["src/part"]
        return child

    def write(self, dest, value):
        dest.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")

    def sha(self, path):
        return digest(task_graph_records.read_record(path))

    def reg(self, path, *extra, expect=0):
        return self.call(["register", "--record", str(path), "--expect-sha256", self.sha(path), *extra], expect=expect)

    def claim(self, path, *, request=None, task_id=None, sha=None, expect=0):
        return self.call(["claim", "--record", str(path), "--request-id", request or path.stem,
                          "--task-id", task_id or path.stem, "--expect-sha256", sha or self.sha(path), *self.capacity],
                         expect=expect)

    def bind_source_writer(self, claim, agent_id):
        # 仅为源码模式的状态机测试绑定原领取，不签发原生交付凭据。
        # 与 CLI 子进程使用同一临时根，保证已清理的逻辑原件仍由登记池解析。
        with mock.patch.object(tempfile, "tempdir", str(self.work)):
            return task_pool.bind(self.root, self.pm, claim, {"host": "codex", "agent_id": agent_id})

    def graph_call(self, *args, code=0, patch=None):
        result = subprocess.run(
            [sys.executable, "-B", str(PACK / "lib/task_graph_cli.py"), *args, "--root", str(self.root)],
            cwd=self.root, env=self.env, capture_output=True, text=True, check=False,
            input=json.dumps(patch) if patch is not None else None,
        )
        self.assertEqual(code, result.returncode, result.stderr or result.stdout)
        return json.loads(result.stdout if code == 0 else result.stderr)

    def test_native_message_disposition_is_recoverable_without_replaying_work(self):
        original = self.record("intake")
        target = ["--record", str(original), "--request-id", original.stem, "--task-id", original.stem]

        def intake(message, decision, sha=None, expect=0):
            return self.call(["record-intake", *target, "--expect-sha256", sha or self.sha(original),
                              "--message", message, "--disposition", decision], expect=expect)

        first_sha = self.sha(original)
        register = ["register", *target, "--expect-sha256", first_sha, "--message", "native:message-1"]
        first = self.call(register)
        self.assertEqual(("registered", "register"), (first["status"], first["disposition"]["disposition"]))
        self.assertEqual("replayed", self.call(register)["status"])
        self.assertEqual("replayed", intake("native:message-1", "register")["status"])
        duplicate = self.record("duplicate", path="src/duplicate")
        rejected = self.call(["register", "--record", str(duplicate), "--request-id", duplicate.stem,
                              "--task-id", duplicate.stem, "--expect-sha256", self.sha(duplicate),
                              "--message", "native:message-1"], pm="codex:new-pm", expect=2)
        self.assertIn("different recorded disposition", rejected["error"])
        claim = self.claim(original)
        receipt = self.work / "intake-claim.json"
        self.write(receipt, claim)
        self.call(["bind", "--receipt", str(receipt), "--host", "codex", "--agent-id", "native-intake-child"])
        self.assertEqual("replayed", intake("native:message-1", "register", first_sha)["status"])
        self.assertEqual("replayed", self.call(register)["status"])

        def revise(message, goal):
            return self.graph_call("update", "--input", str(original), "--expect-sha256", self.sha(original),
                                   "--patch", "-", patch={"tasks": {original.stem: {"revise": {
                                       "source": message, "message": message, "set": {"goal": goal}}}}})

        amend = revise("native:message-2", "扩围既有实现")
        self.assertEqual("recorded", intake("native:message-2", "revise", amend["sha256"])["status"])
        child = {"host": "codex", "agent_id": "native-intake-child"}
        acknowledgment = {"revision": 1, "agent_ref": child, "delivery_source": "native:delivery",
                          "ack_source": "native:ack"}
        self.graph_call("update", "--input", str(original), "--expect-sha256", self.sha(original), "--patch", "-",
                        patch={"tasks": {original.stem: {"ack_revision": acknowledgment}}})
        next_revision = revise("native:message-3", "进一步明确实现")
        before = original.read_bytes()
        self.assertFalse(revise("native:message-2", "扩围既有实现")["updated"])
        self.assertEqual(before, original.read_bytes())
        self.assertEqual(2, intake("native:message-3", "revise", next_revision["sha256"])["disposition"]["revision"])
        self.assertEqual("recorded", intake("native:message-4", "status")["status"])
        self.assertEqual("replayed", intake("native:message-4", "status")["status"])
        self.assertIn("different recorded disposition", intake("native:message-4", "register", expect=2)["error"])
        task = json.loads(original.read_bytes())["task"]
        self.assertEqual((2, child), (task["task_revision"], task["agent_ref"]))
        self.assertEqual(acknowledgment, task["revision_history"][0]["ack"])
        rejected = self.graph_call("update", "--input", str(original), "--expect-sha256", self.sha(original),
                                   "--patch", "-", code=2, patch={"tasks": {original.stem: {
                                       "set": {"state": "BUILD_VERIFIED"},
                                       "revision_result": {"revision": 1, "agent_ref": child, "source": "native:old"}}}})
        self.assertIn("acknowledgment", rejected["error"])
        diagnostic = self.call(["recovery-diagnostics"])
        self.assertEqual(4, len(diagnostic["intake"]))
        self.assertEqual(1, len(diagnostic["records"]))
        self.assertEqual(before, original.read_bytes())

    def test_recovery_diagnostics_retains_bounded_unknown_and_settled_history(self):
        settled = self.record("settled")
        self.reg(settled)
        self.graph_call("update", "--input", str(settled), "--expect-sha256", self.sha(settled), "--patch", "-",
                        patch={"tasks": {settled.stem: {"withdraw": {"reason": "explicitly withdrawn"}}}})
        old = self.record("unknown", path="src/occupied")
        self.reg(old)
        self.assertEqual("claimed", self.claim(old)["status"])
        conflict = self.record("conflict", path="src/occupied/child")
        independent = self.record("independent", path="src/independent")
        for path in (conflict, independent):
            self.reg(path)
        self.assertEqual("recovered", self.call(["recover"])["status"])
        settled.unlink()
        with mock.patch.object(tempfile, "tempdir", str(self.work)):
            observed = task_pool.registered_tasks(self.root, self.pm, historical_observation=True)
            self.assertEqual({str(path) for path in (old, conflict, independent)}, {item.record for item in observed})
        old.unlink()
        with mock.patch.object(tempfile, "tempdir", str(self.work)):
            with self.assertRaisesRegex(ValueError, str(old)):
                task_pool.registered_tasks(self.root, self.pm, historical_observation=True)
        index = next(self.state.glob("projects/*/*/index.json"))
        retained = index.read_bytes()
        diagnostics = self.call(["recovery-diagnostics", "--all-pms"])
        self.assertEqual([(str(settled), "settled_unreadable")],
                         [(row["record"], row["reason"]) for row in diagnostics["historical_errors"]])
        self.assertEqual([(str(old), "bounded")],
                         [(row["record"], row["occupancy_scope"]) for row in diagnostics["blockers"]])
        self.assertEqual(retained, index.read_bytes())
        self.capacity = ["--configured-subagents", "3", "--configured-writers", "2",
                         "--host-available-subagents", "3"]
        view = self.call(["view", *self.capacity])
        self.assertEqual([str(independent)], [row["record"] for row in view["admission"]["candidates"]])
        self.assertEqual("claimed", self.claim(independent)["status"])
        self.assertIn("verified independent scope", self.claim(conflict, expect=2)["error"])
        damaged = json.loads(index.read_bytes())
        del damaged["records"][str(old)]["footprint"]  # Model a v1 pre-envelope registration.
        self.write(index, damaged)
        self.assertEqual("unreadable_pool_index", self.call(["recovery-diagnostics"])["blockers"][0]["reason"])
        self.assertIn("footprint", self.call(["view", *self.capacity], expect=2)["error"])

    def test_cross_pm_claim_register_rejects_conflict_before_original_preservation(self):
        old = self.record("old", request="owned-request", path="src/old")
        self.reg(old)
        index = next(self.state.glob("projects/*/*/index.json"))
        saved_index, saved_old = index.read_bytes(), old.read_bytes()
        fresh = self.record("new", request="owned-request", path="src/new")
        slot = Path(self.graph_call("scratch", "--request-id", "owned-request")["scratch_dir"])
        dest = slot / fresh.name
        fresh.rename(dest)
        initial = dest.read_bytes()
        denied = self.call(["claim", "--register", "--record", str(dest), "--request-id", "owned-request",
                            "--task-id", "new", "--expect-sha256", self.sha(dest), *self.capacity],
                           pm="codex:other", expect=2)
        self.assertIn("request ownership overlaps another PM pool", denied["error"])
        self.assertEqual(initial, dest.read_bytes())
        self.assertEqual(saved_index, index.read_bytes())
        self.assertEqual(saved_old, old.read_bytes())
        self.assertEqual([index], list(self.state.glob("projects/*/*/index.json")))

    def test_first_intake_recovers_after_atomic_registration_publication_interruption(self):
        original = self.record("interrupted-intake")
        slot = Path(self.graph_call("scratch", "--request-id", original.stem)["scratch_dir"])
        dest = slot / original.name
        original.rename(dest)
        body = dest.read_bytes()
        sha = self.sha(dest)
        target = {"record": str(dest), "request_id": dest.stem, "task_id": dest.stem}
        with mock.patch.object(tempfile, "tempdir", str(self.work)):
            with mock.patch.object(task_pool, "_save", side_effect=OSError("interrupted index publication")):
                with self.assertRaisesRegex(OSError, "interrupted index publication"):
                    task_pool.register(self.root, self.pm, str(dest), sha, None,
                                       message="native:first-intake", intake_target=target)
        missing = self.call(["recovery-diagnostics"])
        self.assertEqual(([], []), (missing["records"], missing["intake"]))
        command = ["register", "--record", str(dest), "--request-id", dest.stem,
                   "--task-id", dest.stem, "--expect-sha256", sha, "--message", "native:first-intake"]
        published = self.call(command)
        self.assertEqual("registered", published["status"])
        self.assertEqual(body, Path(published["storage_path"]).read_bytes())
        self.assertEqual("replayed", self.call(command)["status"])
        recovered = self.call(["recovery-diagnostics"])
        self.assertEqual((1, 1), (len(recovered["records"]), len(recovered["intake"])))

    def _force_decoder_depth_error(self):
        decode = task_graph_records.decode

        def read(body):
            if body == DEEPLY_NESTED_JSON:
                raise RecursionError("JSON nesting exceeds the decoder limit")
            return decode(body)

        return mock.patch.object(task_graph_records, "decode", side_effect=read)

    def test_resume_view_scopes_current_and_historical_originals_and_preserves_claims(self):
        request = "resume-owner"
        current = self.record("in-flight", request=request, path="src/current")
        self.reg(current)
        claim_path = self.work / "resume-claim.json"
        self.write(claim_path, self.claim(current, request=request))
        legacy = self.record("legacy", level="Full", state="RUNNING", path="src/retained")
        legacy_terminal = self.record("legacy-terminal", level="Full", state="FAILED", path="src/terminal")
        broken = self.record("broken", level="Full", path="src/broken")
        unrelated = self.record("unrelated", path="src/unrelated")
        originals = (current, legacy, legacy_terminal, broken, unrelated)
        for path in (legacy, legacy_terminal, broken, unrelated):
            self.reg(path)
        clean = {path: path.read_bytes() for path in (legacy, legacy_terminal, broken)}
        for path, fingerprint in ((legacy, HISTORICAL_ENGINEERING_SHA),
                                  (legacy_terminal, HISTORICAL_ENGINEERING_SHA), (broken, "a" * 64)):
            payload = json.loads(path.read_bytes())
            freeze_engineering_source(payload, fingerprint)
            self.write(path, payload)
        self.assertIn("builtin standards fingerprint is stale", self.claim(unrelated, expect=2)["error"])

        command = ["resume-view"]
        scoped = [*command, "--request-id", request]
        before = {p: p.read_bytes() for p in (*originals, *self.state.rglob("*.json"))}
        observed = self.call(command)
        rows = {row["task_id"]: row for row in observed["in_flight"]}
        self.assertEqual(("RUNNING", "read_claim_receipt"), (rows[current.stem]["state"], rows[current.stem]["next_action"]))
        self.assertEqual(("issued", ["native_creation_evidence"]),
                         (rows[current.stem]["phase"], rows[current.stem]["missing"]))
        self.assertEqual({current.stem, unrelated.stem}, set(rows))
        self.assertEqual("READY", rows[unrelated.stem]["state"])
        self.assertEqual({str(path) for path in clean}, {row["record"] for row in observed["blockers"]})
        for denied in observed["blockers"]:
            self.assertEqual("unreadable_original", denied["reason"])
            self.assertIn("builtin standards fingerprint is stale", denied["diagnostic"])
        initial = self.call(scoped)
        self.assertEqual([rows[current.stem]], initial["in_flight"])
        self.assertEqual([], initial["blockers"])
        known = [*scoped, "--known-fingerprint", initial["observation_sha256"]]
        self.assertEqual({"schema_version": 1, "status": "unchanged", "request_id": request,
                          "observation_sha256": initial["observation_sha256"]}, self.call(known))
        self.assertEqual("observed", self.call([*command, *known[len(scoped):]])["status"])
        other_pm = "codex:other-owner"
        missing = self.call(known, pm=other_pm)
        self.assertEqual("request_not_registered", missing["blockers"][0]["reason"])
        self.assertEqual([], missing["in_flight"])
        self.assertFalse((self.state / "projects" / digest(str(self.root).encode()) /
                          digest(other_pm.encode())).exists())
        other_project = self.work / "other-project"
        other_project.mkdir()
        self.assertEqual("observed", self.call(known, project=other_project)["status"])
        self.assertIn("SHA", self.call([*scoped, "--known-fingerprint", "invalid"], expect=2)["error"])
        self.assertEqual(before, {p: p.read_bytes() for p in before})
        self.assertEqual({p for p in before if p.is_relative_to(self.state)}, set(self.state.rglob("*.json")))

        for path, body in clean.items():
            path.write_bytes(body)
        bound = self.call(["bind", "--receipt", str(claim_path), "--host", "codex", "--agent-id", "original-child"])
        changed = self.call(known)
        child, = changed["in_flight"]
        self.assertEqual(("observed", "read_bound_task", "original-child"),
                         (changed["status"], child["next_action"], child["agent_ref"]["agent_id"]))
        self.assertEqual(("bound", "issued", ["task_read"]),
                         (child["phase"], child["delivery_status"], child["missing"]))
        self.assertNotIn(bound["delivery_credential"], json.dumps(changed))
        outside = json.loads(unrelated.read_bytes())
        outside["task"]["goal"] = "Unrelated current goal"
        self.write(unrelated, outside)
        self.assertEqual("unchanged", self.call([*scoped, "--known-fingerprint",
                                                 changed["observation_sha256"]])["status"])
        task_delivery.read_task(self.root, self.pm, "original-child", request, current.stem,
                                bound["delivery_credential"], installed=None)
        after = self.call([*scoped, "--known-fingerprint", changed["observation_sha256"]])
        child, = after["in_flight"]
        self.assertEqual(("working", "read", "inspect_bound_agent", ["writer_verification"]),
                         (child["phase"], child["delivery_status"], child["next_action"], child["missing"]))
        self.assertNotIn(bound["delivery_credential"], json.dumps(after))

    def test_resume_view_localizes_deep_original_and_refuses_an_unreadable_index(self):
        live = self.record("healthy-original", path="src/healthy")
        broken = self.record("deep-original", path="src/broken")
        for path in (live, broken):
            self.reg(path)
        broken.write_bytes(DEEPLY_NESTED_JSON)
        files = {path: path.read_bytes() for path in (live, broken, *self.state.rglob("*.json"))}

        actual = self.call(["resume-view"])
        with self._force_decoder_depth_error():
            depth_error = task_pool.resume_view(self.root, self.pm)
        for observed in (actual, depth_error):
            healthy, = observed["in_flight"]
            blocker, = observed["blockers"]
            self.assertEqual((str(live), self.sha(live)), (healthy["record"], healthy["sha256"]))
            self.assertEqual((str(broken), "unreadable_original"), (blocker["record"], blocker["reason"]))
            self.assertEqual([], observed["pending_reporting"])
        self.assertEqual(files, {path: path.read_bytes() for path in files})

        index, = self.state.rglob("index.json")
        index.write_bytes(DEEPLY_NESTED_JSON)
        actual = self.call(["resume-view"])
        with self._force_decoder_depth_error():
            depth_error = task_pool.resume_view(self.root, self.pm, request_id=live.stem)
        for observed in (actual, depth_error):
            blocker, = observed["blockers"]
            self.assertEqual("unreadable_pool_index", blocker["reason"])
            self.assertTrue(all(observed[key] == [] for key in
                                ("in_flight", "accepted", "pending_reporting", "confirmed_reports")))
        self.assertEqual(DEEPLY_NESTED_JSON, index.read_bytes())

    def test_stale_builtin_standards_block_unknown_occupancy_without_rewriting_originals(self):
        old = self.record("old", state="RUNNING", level="Full", path="src/occupied")
        current = self.record("next", path="src/next")
        self.reg(old)
        self.reg(current)
        original = json.loads(old.read_bytes())
        current_body = current.read_bytes()
        # 旧版白名单摘要和任意未知摘要都必须拒绝，不能让旧规则恢复准入或原生工具权限。
        for sha in (HISTORICAL_ENGINEERING_SHA, "a" * 64):
            with self.subTest(sha=sha):
                freeze_engineering_source(original, sha)
                self.write(old, original)
                frozen = old.read_bytes()
                view = self.call(["view", *self.capacity])
                self.assertIsNone(view["admission"])
                self.assertEqual([str(current)], [row["record"] for row in view["tasks"]])
                error, = view["errors"]
                self.assertEqual(str(old), error["record"])
                self.assertIn("builtin standards fingerprint is stale", error["error"])
                self.assertEqual("blocked", self.call(["recover"])["status"])
                self.assertIn(str(old), self.claim(current, expect=2)["error"])
                self.assertIn("builtin standards fingerprint is stale", self.reg(old, expect=2)["error"])
                with self.assertRaisesRegex(ValueError, "builtin standards fingerprint is stale"):
                    task_pool.registered_tasks(self.root, self.pm, historical_observation=True)
                self.assertEqual(frozen, old.read_bytes())
                self.assertEqual(current_body, current.read_bytes())

    def test_new_external_temp_original_requires_current_managed_scratch(self):
        request = "external-temp"
        original = self.record(request)
        body = original.read_bytes()
        scratch = self.graph_call("scratch", "--request-id", request)
        base = Path(scratch["project_scratch_root"])
        slot = Path(scratch["scratch_dir"])
        shared_temp = Path(self.enterContext(tempfile.TemporaryDirectory(dir="/tmp"))).resolve()
        impostor = shared_temp / base.parent.name / base.name / slot.name
        impostor.mkdir(parents=True)
        for external in (self.work / original.name, shared_temp / original.name, impostor / original.name):
            with self.subTest(external=external):
                external.write_bytes(body)
                failure = self.reg(external, expect=2)
                self.assertIn("outside managed scratch", failure["error"])
                self.assertIn(str(base), failure["error"])
                claim = self.call(["claim", "--register", "--record", str(external), "--request-id", request,
                                   "--task-id", request, "--expect-sha256", self.sha(external), *self.capacity],
                                  expect=2)
                self.assertEqual(failure, claim)
                self.assertEqual(body, external.read_bytes())
                self.assertEqual(0, self.call(["view"])["registered_records"])
        self.assertNotIn("storage_path", self.reg(original))

    @unittest.skipUnless(sys.platform == "darwin", "requires a macOS account temporary directory")
    def test_darwin_account_temp_stays_temporary_when_process_temp_changes(self):
        native = subprocess.run(["/usr/bin/getconf", "DARWIN_USER_TEMP_DIR"],
                                capture_output=True, text=True, check=False, timeout=5)
        account_temp = Path(native.stdout.strip()).resolve()
        if native.returncode or not account_temp.is_relative_to("/private/var/folders") or account_temp.name != "T":
            self.skipTest("native account temporary directory is unavailable")
        external_dir = Path(self.enterContext(tempfile.TemporaryDirectory(dir=account_temp)))
        process_dir = Path(self.enterContext(tempfile.TemporaryDirectory(dir="/tmp"))).resolve()
        self.env["TMPDIR"] = str(process_dir)

        request = "darwin-account-temp"
        source = self.record(request)
        body = source.read_bytes()
        external = external_dir / source.name
        external.write_bytes(body)
        failure = self.reg(external, expect=2)
        self.assertIn("outside managed scratch", failure["error"])

        scratch = Path(self.graph_call("scratch", "--request-id", request)["scratch_dir"])
        self.assertTrue(scratch.is_relative_to(process_dir))
        managed = source.rename(scratch / source.name)
        registered = self.reg(managed)
        storage = Path(registered["storage_path"])
        self.assertTrue(storage.is_relative_to(self.state / "originals"))
        shutil.rmtree(scratch)
        self.assertEqual(body, storage.read_bytes())
        row, = self.call(["view"])["tasks"]
        self.assertEqual((str(managed), registered["sha256"]), (row["record"], row["sha256"]))

    def test_process_temp_fallback_and_other_configured_temp_allow_external_durable_sibling(self):
        system_bases = ("/tmp", "/var/tmp", "/usr/tmp", "/private/var/folders")
        if any(PACK.is_relative_to(Path(base).resolve()) for base in system_bases):
            self.skipTest("configured and durable fixture directories need a non-system-temporary checkout")
        fixture = Path(self.enterContext(tempfile.TemporaryDirectory(prefix=".awf-task-pool-test-", dir=PACK)))
        active_temp = fixture / "active-temp"
        secondary_temp = fixture / "secondary-temp"
        durable = fixture / "secondary-temp-records"
        for directory in (active_temp, secondary_temp, durable):
            directory.mkdir()
        self.env.update(TMPDIR=str(fixture / "missing"), TEMP=str(active_temp), TMP=str(secondary_temp))
        scratch = self.graph_call("scratch", "--request-id", "external-durable")
        self.assertTrue(Path(scratch["scratch_dir"]).is_relative_to(active_temp))

        source = self.record("external-durable")
        for directory in (active_temp, secondary_temp):
            with self.subTest(directory=directory.name):
                external = directory / source.name
                external.write_bytes(source.read_bytes())
                self.assertIn("outside managed scratch", self.reg(external, expect=2)["error"])
        external = source.rename(durable / source.name)
        self.assertNotIn("storage_path", self.reg(external))
        row, = self.call(["view"])["tasks"]
        self.assertEqual(str(external), row["record"])

    def test_legacy_external_temp_registration_cannot_recover_or_grant_work(self):
        original = self.record("legacy-external", level="Full")
        external = self.work / original.name
        original.rename(external)
        original_body = external.read_bytes()
        with mock.patch.object(tempfile, "tempdir", str(self.work)):
            snap = task_pool._snapshot(self.root, str(external))
            with task_pool._index(self.root, self.pm, create=True) as (file, data):
                data["records"][str(external)] = {**snap.binding, "title": None}
                task_pool._save(file, data)
        before = file.read_bytes()
        for args in (["recover"], ["view"], ["register", "--record", str(external),
                                            "--expect-sha256", self.sha(external)]):
            self.assertIn("footprint", self.call(args, expect=2)["error"])
        self.assertEqual(before, file.read_bytes())
        self.assertEqual(original_body, external.read_bytes())

        # 即便索引已带完整占用字段，外部临时文件也不能恢复为可执行的原件。
        with task_pool._index(self.root, "codex:another", create=True) as (other, data):
            data["records"][str(external)] = {**snap.binding, "title": None,
                                              "footprint": task_pool.occupancy_footprint(snap)}
            task_pool._save(other, data)
        before = other.read_bytes()
        observed = self.call(["view"], pm="codex:another")
        self.assertEqual([], observed["tasks"])
        self.assertIn("outside managed scratch", observed["errors"][0]["error"])
        self.assertEqual(before, other.read_bytes())
        self.assertEqual(original_body, external.read_bytes())

    def test_legacy_cleanup_blocks_registered_request_even_with_original_outside_scratch(self):
        request = "protected"
        self.reg(self.record("registered", request=request))
        folder = Path(self.graph_call("scratch", "--request-id", request)["scratch_dir"])
        evidence = folder / "only-deliverable.log"
        evidence.write_text("in-use evidence")
        for select in (("--request-id", request), ("--all",)):
            with self.subTest(select=select):
                error = self.graph_call("cleanup-scratch", *select, "--dry-run", code=2)
                self.assertIn("registered", error["error"])
                self.assertTrue(evidence.is_file())
        ordinary = Path(self.graph_call("scratch", "--request-id", "ordinary")["scratch_dir"])
        (ordinary / "disposable.txt").write_text("unreferenced file")
        scan = self.graph_call("cleanup-scratch", "--request-id", "ordinary", "--dry-run")
        self.graph_call("cleanup-scratch", "--request-id", "ordinary", "--expect-sha256", scan["snapshot_sha256"])
        self.assertFalse(ordinary.exists())
        self.assertTrue(evidence.is_file())

    def test_cleanup_barrier_excludes_cross_pm_registration_and_original_update(self):
        from lib.hosts.handoff import SYSTEM_HANDOFF

        request = "closing"
        selected = self.record("done", request=request, state="BUILD_VERIFIED")
        # 核对项目根中的原件可复用登记屏障，无需再次取得同一 inode 锁。
        in_root = self.root / selected.name
        selected.rename(in_root)
        self.reg(in_root)
        peer_dir = self.root / "peer"
        peer_dir.mkdir()
        peer_record = self.record("peer")
        peer = peer_dir / peer_record.name
        peer_record.rename(peer)
        self.call(["register", "--record", str(peer), "--expect-sha256", self.sha(peer)], pm="codex:other")
        untouched = peer.read_bytes()
        newcomer_dir = self.root / "newcomer"
        newcomer_dir.mkdir()
        new_record = self.record("new", request=request)
        newcomer = newcomer_dir / new_record.name
        new_record.rename(newcomer)
        folder = Path(self.graph_call("scratch", "--request-id", request)["scratch_dir"])
        artifact = folder / "temporary.log"
        artifact.write_text("temporary")
        cleanup = ("cleanup-scratch", "--pm-id", self.pm, "--request-id", request)
        preview = self.graph_call(*cleanup, "--dry-run")
        original_cleanup = task_graph_records.cleanup_scratch
        competing_registration = ["register", "--record", str(newcomer), "--expect-sha256", self.sha(newcomer)]

        def race(*args, **kwargs):
            # 真实独立进程在引用核对之后、第一次删除之前，分别尝试加入新请求原件和改旧原件。
            denied = self.call(competing_registration, pm="codex:newcomer", expect=2)
            self.assertIn("Resource temporarily unavailable", denied["error"])
            denied = self.graph_call("update", "--input", str(peer), "--expect-sha256", self.sha(peer), "--patch", "-",
                                     patch={"tasks": {"peer": {"append": {"acceptance_evidence": [str(artifact)]}}}},
                                     code=2)
            self.assertIn("record directory is busy", denied["error"])
            return original_cleanup(*args, **kwargs)

        with mock.patch.object(tempfile, "tempdir", str(self.work)):
            with mock.patch.object(task_graph_records, "cleanup_scratch", side_effect=race):
                outcome = task_pool.cleanup_request(self.root, self.pm, request, dry_run=False, keep=(),
                                                   expected=preview["snapshot_sha256"], handoff=SYSTEM_HANDOFF)
        self.assertEqual("applied", outcome["status"])
        self.assertEqual(untouched, peer.read_bytes())
        self.assertFalse(artifact.exists())
        # 清理暂存不转移请求归属。先归档当前 PM 的终态原件，再允许另一 PM 同名登记。
        self.assertIn("ownership overlaps", self.call(competing_registration, pm="codex:newcomer", expect=2)["error"])
        self.call(["archive", "--record", str(in_root), "--expect-sha256", self.sha(in_root)])
        self.assertEqual("registered", self.call(competing_registration, pm="codex:newcomer")["status"])

    def test_cleanup_recognizes_embedded_reference_only_in_its_physical_slot(self):
        folder = Path(self.graph_call("scratch", "--request-id", "referenced")["scratch_dir"])
        other = folder.with_name(folder.name.upper())
        same_slot = other.exists() and other.samefile(folder)
        if not same_slot:
            other.mkdir()
        evidence = other / "Evidence.log"
        evidence.write_bytes(b"recorded bytes")
        sibling = folder / "disposable.tmp"
        sibling.write_bytes(b"unused")
        record = self.record("elsewhere")
        source = json.loads(record.read_bytes())
        source["task"]["acceptance_evidence"] = [f"verification output `{evidence}`"]
        self.write(record, source)
        self.reg(record)
        command = ("cleanup-scratch", "--request-id", "referenced")
        if same_slot:
            self.assertIn("referenced", self.graph_call(*command, "--dry-run", code=2)["error"])
            self.assertTrue(sibling.exists())
        else:
            preview = self.graph_call(*command, "--dry-run")
            self.graph_call(*command, "--expect-sha256", preview["snapshot_sha256"])
            self.assertFalse(sibling.exists())
        self.assertEqual(b"recorded bytes", evidence.read_bytes())

    def test_cleanup_preserves_multiple_references_through_short_temp_paths(self):
        from lib.harness.settlement.closeout import keep_scratch, relative_under, verify_evidence

        # macOS 对两种系统临时根均有真实的不同深度别名。其他环境用临时目录的
        # 父链接验证文本引用；结构化原件、回执的无链接读取合同保持不变。
        bases = (self.work, Path("/private/tmp")) if sys.platform == "darwin" else (self.work,)
        for number, base in enumerate(bases):
            with self.subTest(base=base), tempfile.TemporaryDirectory(dir=base) as directory:
                self.env["TMPDIR"] = directory
                request = f"short-path-{number}"
                folder = Path(self.graph_call("scratch", "--request-id", request)["scratch_dir"])
                if sys.platform == "darwin" and folder.is_relative_to("/private"):
                    alias = Path("/") / folder.relative_to("/private")
                else:
                    parent = self.work / "aliases" / f"root-{number}"
                    parent.parent.mkdir(exist_ok=True)
                    parent.symlink_to(directory, target_is_directory=True)
                    alias = parent / folder.relative_to(directory)
                self.assertTrue(alias.samefile(folder))
                if alias.with_name(alias.name.upper()).is_dir():
                    alias = alias.with_name(alias.name.upper())
                prefix = f"{alias.parent}/./{alias.name}/"
                files = {"First proof.log": b"first", "second.log": b"second", "third.log": b"third"}
                for name, body in files.items():
                    (folder / name).write_bytes(body)
                discard = folder / "discard.tmp"
                discard.write_bytes(b"unreferenced fixture")
                external = Path(directory) / "external" / folder.name
                external.mkdir(parents=True)
                outside = external / "unrelated.log"
                outside.write_bytes(b"separate slot")
                owner = self.record(f"source-{number}", state="BUILD_VERIFIED")
                source = json.loads(owner.read_bytes())
                source["task"]["acceptance_evidence"] = [
                    f"`{prefix}./First proof.log` and `{outside}`; logs {prefix}second.log {prefix}third.log"
                ]
                self.write(owner, source)
                self.reg(owner)
                command = ("cleanup-scratch", "--request-id", request)
                self.assertIn("referenced", self.graph_call(*command, "--dry-run", code=2)["error"])
                self.reg(self.record(request, state="BUILD_VERIFIED"))
                self.assertEqual(Path("second.log"), relative_under(alias / "second.log", folder))
                with self.assertRaisesRegex(ValueError, "registered task original"):
                    task_pool.require_registered_scratch_keeps(folder, (), (alias / "second.log",))
                with self.assertRaisesRegex(ValueError, "cannot prove"):
                    keep_scratch(folder, [(owner, {"text": f"`{prefix}second.log missing`"})], ())
                with self.assertRaisesRegex(ValueError, "symlink"):
                    verify_evidence({"path": str(alias / "second.log"), "sha256": self.sha(folder / "second.log")})
                preview = self.graph_call(*command, "--pm-id", self.pm, "--dry-run")
                self.assertEqual(sorted(files), preview["kept_files"])
                self.assertEqual(["discard.tmp"], preview["candidate_sample"])
                self.graph_call(*command, "--pm-id", self.pm, "--expect-sha256", preview["snapshot_sha256"])
                self.assertFalse(discard.exists())
                self.assertEqual(files, {path.name: path.read_bytes() for path in folder.iterdir()})
                self.assertEqual(b"separate slot", outside.read_bytes())

    def test_full_qa_receipt_is_published_and_reloaded_after_scratch_has_been_cleared(self):
        from lib.harness.qa.foundation import current_request_receipt
        from tests.harness.qa.test_foundation_qa import FoundationQATest

        fixture = FoundationQATest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.root = fixture.root
        source = fixture.start(fixture.freeze(fixture.ordinary_source()))
        request = source["request_id"]
        scratch = Path(self.graph_call("scratch", "--request-id", request)["scratch_dir"])
        original = scratch / "graph.json"
        self.write(original, source)
        registered = self.reg(original)
        shutil.rmtree(scratch)

        self.enterContext(mock.patch.object(tempfile, "tempdir", str(self.work)))
        _, _, references = fixture.evidence(source, "recover-qa")
        receipt_slot = Path(self.graph_call("scratch", "--request-id", "recover-qa")["scratch_dir"])
        # 父项目登记的 QA 证据可以有同形的 AGY 子目录。清除父请求后，
        # 子目录 inode 已消失，仍须按原定位验证父项目真正保全的字节。
        nested = receipt_slot / "nested/.awf/agy-requests" / ("request-" + digest(b"inner"))
        nested.mkdir(parents=True)
        for ref in references.values():
            prior = Path(ref["path"])
            ref["path"] = str(prior.rename(nested / prior.name))
        accepted = self.graph_call("update", "--input", str(original), "--expect-sha256", registered["sha256"],
                                   "--patch", "-", patch={"tasks": {"qa": {"accept_request": references}}})
        shutil.rmtree(receipt_slot)
        self.assertFalse(original.exists())
        self.assertTrue(all(not Path(ref["path"]).exists() for ref in references.values()))
        row = next(item for item in self.call(["view"])["tasks"] if item["task_id"] == "qa")
        self.assertEqual(("QA_PASSED", accepted["sha256"], False), (row["state"], row["sha256"], row["active"]))
        persisted = task_graph_records.decode(task_graph_records.read_record(original))
        qa = next(item for item in persisted["tasks"] if item["id"] == "qa")
        self.assertTrue(current_request_receipt(persisted, qa, root=self.root))

    def test_final_full_closeout_automatically_preserves_current_qa_contract(self):
        from lib.harness.qa.foundation import current_request_receipt
        from lib.harness.task_graph.solution_confirmation import bind_decisions, decision_gates
        from tests.harness.qa.test_foundation_qa import FoundationQATest

        fixture = FoundationQATest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.root = fixture.root
        source = fixture.ordinary_source()
        writer = source["tasks"][0]
        writer["agent_ref"] = {"host": "codex", "agent_id": "writer-foundation"}
        writer["solution_decisions"] = [{"id": "route", "content": "使用现有分页入口"}]
        bind_decisions(writer)
        gate = decision_gates(writer)["route"]
        source["approved_gates"].append(gate)
        source["solution_approval_sources"] = {gate: "user:fixture-current-decision"}
        source = fixture.start(fixture.freeze(source))
        self.enterContext(mock.patch.object(tempfile, "tempdir", str(self.work)))
        _, _, refs = fixture.evidence(source, "before-closeout")
        source = fixture.update(source, "qa", {"accept_request": refs})
        self.assertTrue(current_request_receipt(source, source["tasks"][2], root=self.root))
        request = source["tasks"][2]["request_id"]
        folder = Path(self.graph_call("scratch", "--request-id", request)["scratch_dir"])
        saved = folder / "Evidence"
        saved.mkdir()
        other = folder.with_name(folder.name.upper()) / "eVIDENCE"
        folded = other.is_dir() and other.samefile(saved)

        def reference(path):
            return other / path.name.swapcase() if folded else path

        original, delivered, manifest, explicit = (saved / name for name in (
            "Graph.json", "Result.log", "Proof.json", "Kept.bin"))
        native = {task["id"]: saved / f"{task['id']}-Native.json" for task in (writer, source["tasks"][2])}
        unused, terminal = folder / "regenerable.txt", folder / "terminal.json"
        self.write(original, source)
        delivered.write_bytes(b"verified result")
        explicit.write_bytes(b"manually retained")
        unused.write_text("regenerable artifact")
        self.write(manifest, [{"path": str(reference(path)), "sha256": self.sha(path)}
                              for path in (delivered, explicit)])
        self.reg(reference(original))
        if not folded:
            # 在敏感卷上，这两个仅拼写不同的普通文件必须保持独立。
            (saved / delivered.name.swapcase()).write_bytes(b"disposable case twin")
        for task_id in (source["tasks"][0]["id"], "qa"):
            plan = self.call(["closeout", "--request-id", request, "--preservation", str(reference(manifest))])
            self.assertEqual("ready", plan["status"], plan.get("reason"))
            selected = next(target for target in plan["targets"] if target["task_id"] == task_id)
            observed = native[task_id]
            self.write(observed, {"method": "thread/closed", "params": {"threadId": selected["agent_ref"]["agent_id"]}})
            self.write(terminal, {"schema_version": 1, "agent_ref": selected["agent_ref"], "outcome": "closed",
                                  "native_evidence": {"path": str(reference(observed)), "sha256": self.sha(observed)},
                                  "preservation": plan["preservation"]})
            finish = ["finish-closeout", "--request-id", request, "--task-id", task_id,
                      "--record", str(reference(original)), "--expect-sha256", selected["sha256"],
                      "--evidence", str(terminal)]
            result = self.call(finish)
            self.assertEqual("closed", result["status"])
            if task_id == "qa":
                self.assertEqual("skipped", result["cleanup"]["status"])
                self.assertTrue(unused.is_file())
                self.assertTrue(original.is_file() and terminal.is_file())
            else:
                self.assertEqual({"status": "deferred", "reason": "native_terminal_unconfirmed"},
                                 result["cleanup"])
                self.assertTrue(unused.is_file())
            reached = json.loads(task_graph_records.read_record(reference(original)))
            self.assertEqual({gate: "user:fixture-current-decision"}, reached["solution_approval_sources"])
            self.assertEqual(refs["handoff"], reached["tasks"][2]["request_receipt"]["handoff"])
            self.assertTrue(current_request_receipt(reached, reached["tasks"][2], root=self.root))
            self.assertEqual([task.get("acceptance_evidence") for task in source["tasks"]],
                             [task.get("acceptance_evidence") for task in reached["tasks"]])
        # 重放最后一次已登记观察，不改变已验收原件，不再删除任何文件。
        replay = self.call(finish)
        self.assertEqual((False, result["sha256"], "skipped", 0),
                         (replay["updated"], replay["sha256"], replay["cleanup"]["status"],
                          replay["cleanup"]["removed_files"]))
        retained = {original.name, manifest.name, delivered.name, explicit.name, *(path.name for path in native.values())}
        if not folded:
            retained.add(delivered.name.swapcase())
        self.assertEqual(retained, {file.name for file in saved.iterdir()})
        self.assertEqual(b"verified result", delivered.read_bytes())
        self.assertEqual(b"manually retained", explicit.read_bytes())
        after_cleanup = json.loads(task_graph_records.read_record(reference(original)))
        self.assertTrue(current_request_receipt(after_cleanup, after_cleanup["tasks"][2], root=self.root))
        self.assertEqual("ready", self.call(["closeout", "--request-id", request])["status"])
        revised = fixture.update(reached, source["tasks"][0]["id"],
                                 {"append": {"acceptance_evidence": ["changed business evidence"]}})
        self.assertFalse(current_request_receipt(revised, revised["tasks"][2], root=self.root))

    def test_registered_plan_preserves_history_and_checks_current_evidence_before_archive(self):
        from tests.harness.qa.test_foundation_qa import FoundationQATest

        fixture = FoundationQATest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.root = fixture.root
        (self.root / "project.yaml").write_bytes((PACK / "project.yaml").read_bytes())
        name = "docs/plans/payout.md"
        plan = self.root / name
        plan.parent.mkdir()
        # 计划可以链接项目中的迁移脚本，但脚本本身不能作为执行产物写入文档目录。
        sql = self.root / "migrations/payout.sql"
        sql.parent.mkdir()
        sql.write_bytes(b"first release")
        old_sha = self.sha(sql)
        proof = self.root / "docs/proof.md"
        proof_link = "[SQL](../migrations/payout.sql)\n"
        proof.write_text(proof_link)
        navigation = "[SQL](../../migrations/payout.sql)"
        links = f"[清单][ledger] {navigation} SHA256="
        old_line = "- 验收证据: " + links + old_sha
        original = ((PACK / "templates/docs/PLAN.md").read_text().replace("已验收版本: `none`", "已验收版本: `v1`")
                    + f"\n其它导航也会引用[清单][ledger]和{navigation}。\n"
                    + "\n## 批准依据与必要证据\n\n- 批准依据: 上轮批准\n" + old_line + "\n\n[ledger]: ../proof.md\n")
        plan.write_text(original)
        saved = self.work / "reviewed.md"
        saved.write_bytes(plan.read_bytes())
        (self.root / "docs/PROJECT.md").write_text("# Project")
        source = fixture.ordinary_source()
        source["tasks"][0]["controlled_document_projection"] = {
            "project_docs_update": "required", "affected_features": [name],
            "change_type": "updated", "project_index_update": "not_required", "reason": "改变付款行为"}
        graph = fixture.freeze(source)
        self.assertEqual({name: self.sha(saved)}, graph["tasks"][2]["qa_projection_baselines"])
        with self.assertRaisesRegex(ValueError, "must include every required document"):
            fixture.update(graph, "qa", {"freeze_qa_scope": {
                "scope_ref": graph["tasks"][2]["qa_scope_ref"], "projection_paths": ["docs/PROJECT.md"]}})
        active = fixture.start(graph)
        self.enterContext(mock.patch.object(tempfile, "tempdir", str(self.work)))
        _, _, refs = fixture.evidence(active, "current")
        accepted = fixture.update(active, "qa", {"accept_request": refs})
        record = self.root / "registered.json"
        self.write(record, accepted)
        self.reg(record)

        def archive(code=0):
            return self.call(["archive", "--record", str(record), "--expect-sha256", self.sha(record)], expect=code)

        original_sha = self.sha(record)
        self.assertEqual("required_plan_projection_pending", archive(2)["error"])
        self.assertEqual(1, self.call(["view"])["registered_records"])
        sql.write_bytes(b"second release")
        receipt = refs["handoff"]["sha256"]
        def project(evidence, *, history=False, code=0):
            after = original.replace("已验收版本: `v1`", "已验收版本: `v2`").replace(old_line, "- 验收证据: " + evidence)
            if history:
                after = after.replace("\n## 需求与验收", "\n" + old_line + "\n\n## 需求与验收")
            plan.write_text(after)
            entry = {"path": name, "reviewed": {"path": str(saved), "sha256": self.sha(saved)},
                     "projected_sha256": self.sha(plan)}
            return self.graph_call("update", "--input", str(record), "--expect-sha256", original_sha, "--patch", "-",
                                   patch={"tasks": {"qa": {"record_qa_projection": {
                                       "adapter": "project.yaml", "documents": [entry]}}}}, code=code)

        self.assertIn("SHA256 与链接文件的实际字节不符", project(links + old_sha + " " + receipt, code=2)["error"])
        self.assertIn("旧验收证据链接", project(old_sha + " " + receipt, code=2)["error"])
        proof.write_text("[SQL](missing.sql)\n")
        current = links + self.sha(sql) + " " + receipt
        self.assertIn("proof.md:1", project(current, history=True, code=2)["error"])
        self.assertEqual(original_sha, self.sha(record))
        proof.write_text(proof_link)
        misplaced = self.root / "docs/payout.sql"
        misplaced.write_bytes(sql.read_bytes())
        self.assertIn("execution artifacts belong in Harness, not project documents: docs/payout.sql",
                      project(current, history=True, code=2)["error"])
        self.assertEqual(original_sha, self.sha(record))
        misplaced.unlink()
        project(current, history=True)
        self.assertEqual(original, saved.read_text())
        self.assertIn(old_line, plan.read_text())
        sql.write_bytes(b"changed after projection")
        self.assertEqual("current_request_qa_receipt_required", archive(2)["error"])
        sql.write_bytes(b"second release")
        self.assertEqual("archived", archive()["status"])
        self.assertEqual(0, self.call(["view"])["registered_records"])

    def test_full_closeout_requires_the_current_unique_qa(self):
        completed = self.record("full", level="Full", state="BUILD_VERIFIED")
        self.reg(completed)
        result = self.call(["closeout", "--request-id", "full"])
        self.assertEqual(("blocked", "unique_request_qa_required", []),
                         (result["status"], result["reason"], result["targets"]))
        report = self.call(["batch-reports", "--request-id", "full"])
        self.assertEqual([], report["candidates"])

    def test_registered_qa_ready_follows_writer_verification_and_rework(self):
        from tests.harness.task_graph.test_scheduler_boundaries import v2_task

        request = "registered-qa"
        slot = Path(self.graph_call("scratch", "--request-id", request)["scratch_dir"])
        original = slot / "graph.json"
        graph_path = self.record(request, level="Full")
        source = json.loads(graph_path.read_bytes())
        source["tasks"].append(v2_task({"id": "qa", "request_id": request, "task_type": "qa",
                                        "state": "DECLARED", "depends_on": [], "blocks": [], "gates": [],
                                        "owned_paths": [], "semantic_locks": [], "audit_surfaces": []}))
        self.write(original, source)
        registered = self.reg(original)
        durable = Path(registered["storage_path"])
        self.assertNotEqual(original, durable)

        def qa_ready(*args, snapshot=None):
            command = [sys.executable, "-B", str(PACK / "lib/task_graph_cli.py"), "qa-ready", *args]
            result = subprocess.run(command, input=snapshot, cwd=self.root, env=self.env, capture_output=True)
            self.assertEqual(0, result.returncode, result.stderr)
            value = json.loads(result.stdout)
            self.assertEqual(request, value["request_id"])
            return value["qa_ready"]

        def observe():
            pool = self.call(["status", *self.capacity])
            self.assertEqual([], pool["errors"])
            return (qa_ready("--input", original), qa_ready("--input", durable),
                    any(row["task_id"] == "qa" for row in pool["admission"]["candidates"]))

        initial = original.read_bytes()
        before = observe()
        update = ("update", "--input", str(original), "--patch", "-", "--expect-sha256")
        verified = self.graph_call(*update, registered["sha256"],
                                   patch={"tasks": {request: {"set": {"state": "BUILD_VERIFIED"}}}})
        after = observe()
        verified_snapshot = durable.read_bytes()
        self.graph_call(*update, verified["sha256"], patch={"tasks": {request: {
            "set": {"state": "DECLARED"}, "append": {"verification_commands": ["check-rework"]}}}})
        reopened = observe()
        self.assertEqual(((False,) * 3, (True,) * 3, (False,) * 3), (before, after, reopened))
        self.assertFalse(qa_ready(snapshot=initial))
        self.assertTrue(qa_ready(snapshot=verified_snapshot))

    def test_binding_and_release_require_the_original_persisted_claim(self):
        path = self.record("original-claim")
        self.reg(path)
        claimed = self.claim(path)
        receipt = self.work / "binding-claim.json"
        bind = ["bind", "--receipt", str(receipt), "--host"]
        release = ["release", "--receipt", str(receipt), *self.capacity, "--outcome", "definitely_not_created"]
        before = path.read_bytes()
        self.write(receipt, {**claimed, "claimed_sha256": "f" * 64})
        self.assertIn("original claim", self.call([*bind, "codex", "--agent-id", "original-child"], expect=2)["error"])
        self.assertIn("original claim", self.call(release, expect=2)["error"])
        self.assertEqual(before, path.read_bytes())
        self.assertEqual(1, self.call(["view", *self.capacity])["admission"]["unbound_claims"])

        self.write(receipt, claimed)
        for host, child in (("claude", "foreign-child"), ("codex", "conversation-A")):
            with self.subTest(host=host, child=child):
                failure = self.call([*bind, host, "--agent-id", child], expect=2)
                self.assertIn("distinct native child", failure["error"])
                self.assertEqual(before, path.read_bytes())
        command = [*bind, "codex", "--agent-id", "original-child"]
        bound = self.call(command)
        self.assertEqual("bound", bound["status"])
        # 原绑定可按同一领取重读，首次交付凭据及其领取指令不可随回执重放。
        self.assertTrue(bound.pop("delivery_credential"))
        self.assertEqual("read_bound_task", bound.pop("next_action"))
        replay = self.call(command)
        self.assertNotIn("delivery_credential", replay)
        self.assertEqual(bound, replay)
        self.assertIn("cannot be replaced",
                      self.call([*bind, "codex", "--agent-id", "different-child"], expect=2)["error"])

    def test_unreadable_settled_full_graph_retains_taskless_request_authority(self):
        peer = self.record("peer", level="Full", path="src/peer")
        graph = json.loads(peer.read_bytes())
        graph["request_scope"] = {"selected": "discussion_only"}
        self.write(peer, graph)
        self.reg(peer)
        self.graph_call("update", "--input", str(peer), "--expect-sha256", self.sha(peer), "--patch", "-",
                        patch={"tasks": {"peer": {"withdraw": {"reason": "explicitly withdrawn"}}}})
        self.call(["recover"])
        peer.unlink()
        selected = self.record("selected")
        self.reg(selected)
        before = selected.read_bytes()
        self.assertIn("verified independent scope", self.claim(selected, expect=2)["error"])
        self.pm = "codex:another-pm"
        self.assertIn("request ownership overlaps", self.reg(selected, expect=2)["error"])
        other = self.record("different-original", request="selected")
        self.assertIn("request ownership overlaps", self.reg(other, expect=2)["error"])
        self.assertEqual(before, selected.read_bytes())

    def test_claim_register_checks_all_full_graph_requests(self):
        owner = self.record("owned")
        self.reg(owner)
        other = self.record("different", level="Full", path="src/other")
        graph = json.loads(other.read_bytes())
        graph["request_scope"] = {"owned": "discussion_only"}
        self.write(other, graph)
        before = other.read_bytes()
        result = self.call(["claim", "--register", "--record", str(other), "--request-id", "different",
                            "--task-id", "different", "--expect-sha256", self.sha(other), *self.capacity],
                           pm="codex:another", expect=2)
        self.assertIn("request ownership overlaps", result["error"])
        direct = self.call(["register", "--record", str(other), "--expect-sha256", self.sha(other)],
                           pm="codex:another", expect=2)
        self.assertIn("request ownership overlaps", direct["error"])
        self.assertEqual(before, other.read_bytes())
        self.assertEqual("claimed", self.claim(owner)["status"])

    def test_graph_extension_cannot_claim_foreign_request(self):
        owner = self.record("owned")
        self.reg(owner)
        graph = self.record("other", level="Full", path="src/other")
        command = ["register", "--record", str(graph), "--expect-sha256"]
        self.call([*command, self.sha(graph)], pm="codex:another")
        payload = json.loads(graph.read_bytes())
        extra = self.child(payload["tasks"][0])
        extra["request_id"] = owner.stem
        payload["tasks"].append(extra)
        self.write(graph, payload)
        rejected = self.call([*command, self.sha(graph)], pm="codex:another", expect=2)
        self.assertIn("ownership overlaps", rejected["error"])

    def test_closeout_checks_new_members_of_other_registered_full_graphs(self):
        selected = self.record("selected")
        self.reg(selected)
        peer = self.record("peer", level="Full", path="src/peer")
        self.reg(peer)
        graph = json.loads(peer.read_bytes())
        added = self.child(graph["tasks"][0])
        added["request_id"] = "selected"
        graph["tasks"].append(added)
        self.write(peer, graph)
        response = self.call(["closeout", "--request-id", "selected"], expect=2)
        self.assertIn(str(peer), response["error"])

    def test_release_checks_taskless_discussion_scope_in_another_graph(self):
        selected = self.record("selected")
        self.reg(selected)
        receipt = self.work / "claim.json"
        self.write(receipt, self.claim(selected))
        peer = self.record("peer", level="Full", path="src/peer")
        payload = json.loads(peer.read_bytes())
        payload["request_scope"] = {"selected": "discussion_only"}
        self.write(peer, payload)
        self.reg(peer)
        held = self.sha(selected)
        for filters in (["--request-id", "selected"], []):
            resumed = self.call(["resume-view", *filters])
            self.assertTrue(any("conflicting request_scope" in row.get("diagnostic", "") and row["request_id"] == "selected"
                                for row in resumed["blockers"]))
        response = self.call(["release", "--receipt", str(receipt), "--outcome", "definitely_not_created",
                              *self.capacity], expect=2)
        self.assertIn("conflicting request_scope", response["error"])
        self.assertIn("conflicting request_scope", self.call(["closeout", "--request-id", selected.stem], expect=2)["error"])
        report = self.call(["batch-reports", "--request-id", selected.stem])
        self.assertFalse(report["candidates"])
        self.assertTrue(any("conflicting request_scope" in err["error"] for err in report["errors"]))
        self.assertEqual(held, self.sha(selected))

    def test_release_checks_request_peers_and_isolates_unrelated_unreadable_records(self):
        path = self.record("release")
        self.reg(path)
        receipt = self.work / "release-claim.json"
        self.write(receipt, self.claim(path))
        peer = self.record("peer", request=path.stem, path="src/peer")
        other = self.record("other", path="src/other")
        self.reg(peer)
        self.reg(other)
        held, peer_body = path.read_bytes(), peer.read_bytes()
        other.write_bytes(b"unreadable history")
        peer.unlink()
        release = ["release", "--receipt", str(receipt), *self.capacity, "--outcome", "definitely_not_created"]
        self.assertIn(str(peer), self.call(release, expect=2)["error"])
        self.assertEqual(held, path.read_bytes())
        self.assertIn(str(peer), self.call(["closeout", "--request-id", path.stem], expect=2)["error"])
        peer.write_bytes(peer_body)
        self.assertEqual("released", self.call(release)["status"])
        self.assertEqual("READY", json.loads(path.read_bytes())["task"]["state"])
        self.assertEqual(peer_body, peer.read_bytes())
        self.assertEqual(b"unreadable history", other.read_bytes())

    def test_batch_report_recovers_after_scratch_cleanup_and_archive(self):
        from lib.harness.settlement.batch_reporting import VerifiedDelivery, VerifiedNotSent

        request = "report-round"
        scratch = self.graph_call("scratch", "--request-id", request)
        complete = Path(scratch["scratch_dir"]) / "finished.json"
        self.record("finished", request=request).rename(complete)
        waiting = self.record("withdrawn", request=request, path="src/other")
        self.reg(complete)
        self.reg(waiting)
        bound = self.bind_source_writer(self.claim(complete, request=request), "completed-writer")
        update = ("update", "--input", str(complete), "--patch", "-", "--expect-sha256")
        done = self.graph_call(*update, bound["sha256"], patch={"tasks": {"finished": {
            "set": {"state": "BUILD_VERIFIED"}, "append": {"acceptance_evidence": ["Build and smoke passed"]}}}})
        self.withdraw(waiting, waiting.stem)
        query = ["batch-reports", "--request-id", request]
        resume_view = ["resume-view", "--request-id", request]
        view = self.call(query)
        self.assertEqual([], view["reports"])
        self.assertEqual({"finished": "accepted", "withdrawn": "withdrawn"},
                         {row["task_id"]: row["kind"] for row in view["candidates"]})
        unfrozen = self.call(resume_view)
        self.assertEqual({"finished": "accepted", "withdrawn": "withdrawn"},
                         {row["task_id"]: row["kind"] for row in unfrozen["pending_reporting"]
                          if row["state"] == "unfrozen"})
        self.assertEqual("finished", unfrozen["accepted"][0]["task_id"])
        members = [{key: row[key] for key in ("record", "task_id", "sha256")} for row in view["candidates"]]
        members_file = Path(scratch["scratch_dir"]) / "report-members.json"
        prepare = ["prepare-batch-report", "--request-id", request, "--members", str(members_file)]
        advance = ["batch-report", "--request-id", request]
        choice = self.call(advance)
        self.assertEqual(("selection_required", "select_batch", []),
                         (choice["status"], choice["next_action"], choice["reports"]))
        self.assertEqual(view["candidates"], choice["candidates"])
        self.assertEqual([], self.call(query)["reports"])
        self.write(members_file, [{**members[0], "sha256": "b" * 64}, members[1]])
        self.assertIn("current registered outcome", self.call(prepare, expect=2)["error"])
        stale = self.call([*advance, "--members", str(members_file)])
        self.assertEqual("members_changed", stale["reason"])
        self.assertEqual([{"record": members[0]["record"], "task_id": members[0]["task_id"],
                           "expected_sha256": "b" * 64, "current_sha256": members[0]["sha256"]}], stale["members"])
        self.write(members_file, members)
        fresh = self.call([*advance, "--members", str(members_file)])
        self.assertEqual(("ready", "compose_user_report", "current"),
                         (fresh["status"], fresh["next_action"], fresh["report"]["currentness"]))
        self.assertEqual({"finished": "accepted", "withdrawn": "withdrawn"},
                         {row["task_id"]: row["kind"] for row in fresh["members"]})
        prepared = self.call(prepare)
        report_id = prepared["report"]["report_id"]
        self.assertEqual(report_id, fresh["report"]["report_id"])
        self.assertEqual("pending", prepared["report"]["state"])
        self.assertEqual(prepared, self.call(prepare))
        self.assertEqual([], self.call(query, pm="codex:another-parent")["reports"])
        resume = [*advance, "--report-id", report_id]
        replay = self.call(resume)
        self.assertEqual(("awaiting_delivery", "verify_native_delivery", "native_visible_delivery_verifier_unavailable"),
                         (replay["status"], replay["next_action"], replay["reason"]))
        self.assertEqual(replay, self.call(advance))
        self.assertEqual(replay, self.call([*advance, "--select", "all-current"]))
        self.assertEqual("unknown_report", self.call(resume, pm="codex:another-parent")["reason"])
        self.assertEqual("unknown_report", self.call([*advance, "--report-id", "1" * 64])["reason"])
        sidecar, = self.state.rglob("batch-reports-*.json")
        prior_stat = sidecar.stat()
        stable = {path: path.read_bytes() for path in self.state.rglob("*.json")}
        opened = self.call(resume_view)
        pending, = opened["pending_reporting"]
        self.assertEqual((report_id, "pending", "current", "verify_native_delivery"),
                         (pending["report_id"], pending["state"], pending["currentness"], pending["next_action"]))
        self.assertEqual("unchanged", self.call([*resume_view, "--known-fingerprint",
                                                opened["observation_sha256"]])["status"])
        self.assertEqual(stable, {path: path.read_bytes() for path in self.state.rglob("*.json")})
        narrow = self.call([*resume, "--known-fingerprint", replay["observation_sha256"]])
        self.assertTrue(narrow["unchanged"])
        self.assertNotIn("members", narrow)
        self.assertEqual(prior_stat.st_mtime_ns, sidecar.stat().st_mtime_ns)
        forged = self.call([*resume, "--evidence", str(members_file)], expect=None)
        self.assertEqual(2, forged.returncode)
        self.assertIn("unrecognized arguments", forged.stderr)

        def not_sent(report, _):
            return VerifiedNotSent(report.scope, report.batch_id, report.report_id)

        verified = task_pool.advance_batch_report(self.root, self.pm, request, report_id=report_id, verify=not_sent)
        self.assertEqual(("ready", report_id), (verified["status"], verified["report"]["report_id"]))
        self.assertEqual(prior_stat.st_mtime_ns, sidecar.stat().st_mtime_ns)

        attempt = ["record-batch-attempt", "--request-id", request, "--report-id", report_id]
        def attempt_during_observation(report, evidence):
            observed = not_sent(report, evidence)
            self.call(attempt)
            return observed

        interrupted = task_pool.advance_batch_report(self.root, self.pm, request, report_id=report_id,
                                                     verify=attempt_during_observation)
        self.assertEqual(("awaiting_delivery", "report_changed_during_native_observation"),
                         (interrupted["status"], interrupted["reason"]))
        attempted = self.call(attempt)
        self.assertEqual("attempted", attempted["report"]["state"])
        first_attempt = self.call(resume_view)
        self.assertEqual((report_id, "attempted"), (first_attempt["pending_reporting"][0]["report_id"],
                                                first_attempt["pending_reporting"][0]["state"]))
        # 已尝试的同版报告公开状态和原存档字节都不变。后一次尝试仍须作废早先的未发观察。
        old_report_bytes = sidecar.read_bytes()
        repeated = task_pool.advance_batch_report(self.root, self.pm, request, report_id=report_id,
                                                  verify=attempt_during_observation)
        self.assertEqual(("awaiting_delivery", "report_changed_during_native_observation", "attempted", report_id),
                         (repeated["status"], repeated["reason"], repeated["report"]["state"],
                          repeated["report"]["report_id"]))
        self.assertEqual(old_report_bytes, sidecar.read_bytes())
        repeated_attempt = self.call([*resume_view, "--known-fingerprint", first_attempt["observation_sha256"]])
        self.assertEqual("observed", repeated_attempt["status"])
        self.assertEqual(report_id, repeated_attempt["pending_reporting"][0]["report_id"])
        current = task_pool.advance_batch_report(self.root, self.pm, request, report_id=report_id, verify=not_sent)
        self.assertEqual(("ready", "compose_user_report", report_id),
                         (current["status"], current["next_action"], current["report"]["report_id"]))
        self.assertEqual(attempted, self.call(prepare))
        self.assertEqual(attempted, self.call(attempt))
        self.assertIn("unknown report", self.call(attempt, pm="codex:another-parent", expect=2)["error"])
        unknown = task_pool.reconcile_batch_delivery(self.root, self.pm, request, report_id,
                                                      object(), verify=lambda *_: None)
        self.assertEqual(attempted, unknown)
        next_request = self.record("next-reportable-work", path="src/one")
        self.reg(next_request)

        # 同一报告包含两个结果。一个结果更新后保留原报告和未变成员的版本，只提示新版本。
        storage = task_pool.batch_report_storage

        def change_before_report_read(root, pm_id, request_id):
            nonlocal done
            if request_id == request:
                done = self.graph_call(*update, done["sha256"], patch={"tasks": {"finished": {
                    "append": {"acceptance_evidence": ["Revised verification"]}}}})
            return storage(root, pm_id, request_id)

        with mock.patch.object(task_pool, "batch_report_storage", side_effect=change_before_report_read):
            raced = task_pool.resume_view(self.root, self.pm)
        self.assertEqual([], raced["accepted"])
        self.assertEqual([], raced["pending_reporting"])
        self.assertEqual(next_request.stem, raced["in_flight"][0]["task_id"])
        raced_blocker, = raced["blockers"]
        self.assertEqual((str(complete), "originals_changed", done["sha256"]),
                         (raced_blocker["record"], raced_blocker["reason"], raced_blocker["current_sha256"]))

        changed = self.call(resume_view)
        prior, revised = changed["pending_reporting"]
        self.assertEqual((report_id, "superseded"), (prior["report_id"], prior["currentness"]))
        self.assertEqual(("unfrozen", "finished", done["sha256"]),
                         (revised["state"], revised["task_id"], revised["sha256"]))
        self.assertEqual("claimed", self.claim(next_request)["status"])

        for path, sha in ((complete, done["sha256"]), (waiting, self.sha(waiting))):
            self.assertEqual("archived", self.call(["archive", "--record", str(path), "--expect-sha256", sha])["status"])
        shutil.rmtree(scratch["project_scratch_root"])
        recovered = self.call(query)
        self.assertEqual([attempted], recovered["reports"])
        self.assertEqual([], recovered["candidates"])
        historical = self.call(resume)
        self.assertEqual(("historical", "report_historical", report_id),
                         (historical["report"]["currentness"], historical["reason"], historical["report"]["report_id"]))
        # 最后一个任务归档后，旧报告只在定向查询时恢复，损坏的历史也不能影响当前请求。
        whole_pool = self.call(["resume-view"])
        self.assertEqual([], whole_pool["pending_reporting"])
        ongoing = ["resume-view", "--request-id", next_request.stem]
        live = self.call(ongoing)
        active, = live["in_flight"]
        self.assertEqual((next_request.stem, True), (active["request_id"], active["execution_active"]))
        self.assertEqual([active], whole_pool["in_flight"])
        self.assertFalse(live["pending_reporting"] or live["confirmed_reports"] or live["blockers"])
        archived = self.call(resume_view)
        self.assertFalse(archived["in_flight"] or archived["blockers"])
        orphan, = archived["pending_reporting"]
        self.assertEqual((request, report_id, "attempted", "historical", "verify_native_delivery"),
                         tuple(orphan[key] for key in ("request_id", "report_id", "state", "currentness", "next_action")))
        other_pm = self.call(["resume-view"], pm="codex:other-parent")
        self.assertEqual([], other_pm["pending_reporting"])
        self.assertEqual([], other_pm["blockers"])
        self.assertEqual("unchanged", self.call(["resume-view", "--known-fingerprint",
                                                whole_pool["observation_sha256"]])["status"])
        corrupted = b"{ invalid orphan report sidecar"
        same_bytes = sidecar.read_bytes()
        sidecar.write_bytes(corrupted)
        self.assertEqual(whole_pool, self.call(["resume-view"]))
        orphan_error, = self.call(resume_view)["blockers"]
        self.assertEqual((request, "unreadable_batch_report"), (orphan_error["request_id"], orphan_error["reason"]))
        self.assertEqual(corrupted, sidecar.read_bytes())
        sidecar.write_bytes(DEEPLY_NESTED_JSON)
        self.assertEqual(whole_pool, self.call(["resume-view"]))
        actual = self.call(resume_view)
        with self._force_decoder_depth_error():
            depth_error = task_pool.resume_view(self.root, self.pm, request_id=request)
        for observed in (actual, depth_error):
            blocker, = observed["blockers"]
            self.assertEqual((request, "unreadable_batch_report"), (blocker["request_id"], blocker["reason"]))
            self.assertEqual([], observed["in_flight"])
            self.assertEqual([], observed["pending_reporting"])
        self.assertEqual(DEEPLY_NESTED_JSON, sidecar.read_bytes())
        # 文件名摘要只是候选入口，槽、请求和报告版本仍须由正式读回验证。
        foreign = json.loads(same_bytes)
        foreign[report_id]["report"]["scope"]["pm_sha256"] = "a" * 64
        self.write(sidecar, foreign)
        foreign_view = self.call(resume_view)
        self.assertEqual([], foreign_view["pending_reporting"])
        self.assertEqual((request, "unreadable_batch_report"),
                         tuple(foreign_view["blockers"][0][key] for key in ("request_id", "reason")))
        sidecar.write_bytes(same_bytes)
        unsent_history = task_pool.advance_batch_report(self.root, self.pm, request, report_id=report_id, verify=not_sent)
        self.assertEqual(historical, unsent_history)

        def visible(report, raw):
            observation = VerifiedDelivery(report.scope, report.batch_id, report.report_id, raw)
            self.assertEqual(attempted, self.call(attempt))
            return observation

        confirmed = task_pool.reconcile_batch_delivery(self.root, self.pm, request, report_id,
                                                        "verified-native-message", verify=visible)
        self.assertEqual("confirmed", confirmed["report"]["state"])
        self.assertEqual(confirmed, self.call(attempt))
        self.assertEqual([confirmed], self.call(query)["reports"])
        historical_confirmed = self.call(resume)
        self.assertEqual(("confirmed", "historical", confirmed["report"]["delivery_sha256"]),
                         (historical_confirmed["status"], historical_confirmed["report"]["currentness"],
                          historical_confirmed["report"]["delivery_sha256"]))
        seen = self.call(resume_view)
        self.assertEqual([], seen["pending_reporting"])
        self.assertEqual((report_id, "confirmed", "historical"),
                         tuple(seen["confirmed_reports"][0][key] for key in ("report_id", "state", "currentness")))
        self.assertEqual(whole_pool, self.call(["resume-view"]))
        self.assertEqual(live, self.call(ongoing))

    def test_resume_view_keeps_bound_and_accepted_tasks_when_their_report_sidecar_is_unreadable(self):
        request = "resume-corrupt-report"
        writer = self.record("accepted-writer", request=request, path="src/complete")
        running = self.record("running-writer", request=request, path="src/running")
        self.reg(writer)
        self.bind_source_writer(self.claim(writer, request=request), writer.stem)
        self.update_light_reviewer(writer, {"set": {"state": "BUILD_VERIFIED"}})
        self.reg(running)
        receipt = self.work / "claim.json"
        self.write(receipt, self.claim(running, request=request))
        bound = self.call(["bind", "--receipt", str(receipt), "--host", "codex", "--agent-id", running.stem])
        # 另一个 Writer 由 CLI 签发了凭据，即使尚未取包，直接更新也不能将它列为已验收。
        denied = self.update_light_reviewer(running, {"set": {"state": "BUILD_VERIFIED"}}, code=2)
        self.assertIn("writer-to-qa", denied["error"])
        self.assertEqual(bound["sha256"], self.sha(running))
        batch = self.call(["batch-report", "--request-id", request, "--select", "all-current"])
        self.assertEqual("ready", batch["status"])
        sidecar, = self.state.rglob("batch-reports-*.json")
        before = self.call(["resume-view", "--request-id", request])
        sidecar.write_bytes(b"{ invalid report sidecar")
        originals = {path: path.read_bytes() for path in (writer, running, *self.state.rglob("*.json"))}
        for flags in ([], ["--request-id", request, "--known-fingerprint", before["observation_sha256"]]):
            with self.subTest(flags=flags):
                observed = self.call(["resume-view", *flags])
                self.assertEqual("observed", observed["status"])
                self.assertEqual(before["in_flight"], observed["in_flight"])
                self.assertEqual(before["accepted"], observed["accepted"])
                self.assertEqual([], observed["pending_reporting"])
                blocker, = observed["blockers"]
                self.assertEqual((request, "unreadable_batch_report"),
                                 (blocker["request_id"], blocker["reason"]))
        self.assertEqual(originals, {path: path.read_bytes() for path in originals})
        sidecar.write_bytes(DEEPLY_NESTED_JSON)
        actual = self.call(["resume-view", "--request-id", request])
        with self._force_decoder_depth_error():
            depth_error = task_pool.resume_view(self.root, self.pm, request_id=request)
        for observed in (actual, depth_error):
            self.assertEqual(before["in_flight"], observed["in_flight"])
            self.assertEqual(before["accepted"], observed["accepted"])
            self.assertEqual([], observed["pending_reporting"])
            blocker, = observed["blockers"]
            self.assertEqual((request, "unreadable_batch_report"), (blocker["request_id"], blocker["reason"]))
        self.assertEqual(DEEPLY_NESTED_JSON, sidecar.read_bytes())

    def test_batch_report_rechecks_originals_on_freeze_and_replay(self):
        request = "concurrent-report"
        completed = self.record("reportable", request=request, state="BLOCKED")
        extra = self.record("other-task", request=request, path="src/two")
        self.reg(completed)
        self.reg(extra)
        self.assertEqual("no_candidates", self.call(["batch-report", "--request-id", "unknown"])["status"])
        advance = ["batch-report", "--request-id", request]
        prepare = [*advance, "--select", "all-current"]

        # 第一份报告尚在真实池锁内写入时，另一进程只能安全冲突。重试应找回同一版。
        saving, release = Event(), Event()
        save = task_pool._save

        def pause_first_write(path, value):
            saving.set()
            if not release.wait(10):
                raise TimeoutError("test did not release the first batch preparation")
            save(path, value)

        with mock.patch.object(task_pool, "_save", side_effect=pause_first_write):
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                first = executor.submit(task_pool.advance_batch_report, self.root, self.pm, request,
                                        selection="all-current")
                try:
                    self.assertTrue(saving.wait(10))
                    competing = self.call(prepare)
                    self.assertEqual(("blocked", "batch_scope_busy", "retry_batch_observation"),
                                     (competing["status"], competing["reason"], competing["next_action"]))
                finally:
                    release.set()
                frozen = first.result(timeout=10)

        self.assertEqual("ready", frozen["status"])
        old = frozen["report"]
        self.assertEqual(old, self.call(prepare)["report"])
        self.assertEqual(1, len(self.call(["batch-reports", "--request-id", request])["reports"]))

        # 在候选读回后但原件加锁前改写同一记录；即使命中已存 ID，也不能跳过 CAS。
        collect = task_pool._batch_candidates

        def changed_original(*args):
            result = collect(*args)
            current = json.loads(completed.read_bytes())
            current["task"]["acceptance_evidence"].append("A revised blocking result")
            self.write(completed, current)
            return result

        with mock.patch.object(task_pool, "_batch_candidates", side_effect=changed_original):
            changed = task_pool.advance_batch_report(self.root, self.pm, request, selection="all-current")
        self.assertEqual("originals_changed", changed["reason"])
        self.assertEqual(str(completed), changed["originals"][0]["record"])
        old_result = self.call([*advance, "--report-id", old["report_id"]])
        self.assertEqual("superseded", old_result["report"]["currentness"])
        replacement = self.call(prepare)
        self.assertEqual(old["batch_id"], replacement["report"]["batch_id"])
        self.assertNotEqual(old["report_id"], replacement["report"]["report_id"])
        other = json.loads(extra.read_bytes())
        other["task"]["goal"] += " unrelated note"
        self.write(extra, other)
        self.assertEqual(replacement["report"], self.call(prepare)["report"])
        ambiguous = self.call(advance)
        self.assertEqual("selection_required", ambiguous["status"])
        self.assertEqual({"superseded", "current"}, {item["currentness"] for item in ambiguous["reports"]})

    @unittest.skipUnless(sys.platform == "darwin", "Darwin volume identity")
    def test_durable_claim_survives_device_renumbering_but_not_volume_or_directory_replacement(self):
        request = "remount"
        scratch = self.graph_call("scratch", "--request-id", request)
        original = Path(scratch["scratch_dir"]) / (request + ".json")
        self.record(request).rename(original)
        durable = Path(self.reg(original)["storage_path"])
        claim = self.claim(original)
        shutil.rmtree(scratch["project_scratch_root"])
        index, = self.state.rglob("index.json")
        before = index.read_bytes(), durable.read_bytes()
        volume, inode = pool_storage.node_identity(self.root)
        self.assertGreaterEqual(volume, 1 << 128)
        # 仅改描述符报告的设备号，UUID 仍由真正的 fgetattrlist 读取。
        observed = SimpleNamespace(**vars(os))

        def remounted(fd):
            info = os.fstat(fd)
            return SimpleNamespace(st_dev=info.st_dev + 2, st_ino=info.st_ino,
                                   st_uid=info.st_uid, st_mode=info.st_mode)

        observed.fstat = remounted
        with mock.patch.object(pool_storage, "os", observed), mock.patch.object(tempfile, "tempdir", str(self.work)):
            with pool_index.locked_index(self.root, self.pm, create=False, shared=True) as (_, data):
                self.assertEqual(data["project_node"], [volume, inode])
                self.assertEqual(data["records"][str(original)]["claims"][request], claim)
                self.assertEqual(pool_records.record_storage(original, root=self.root), durable)
                self.assertEqual(pool_records.snapshot(self.root, str(original)).descriptor["sha256"], claim["claimed_sha256"])
        with mock.patch.object(pool_storage, "_volume_uuid", return_value=volume ^ 1):
            with self.assertRaisesRegex(ValueError, "project identity"), pool_index.locked_index(
                    self.root, self.pm, create=False):
                self.fail("different volume")
        with mock.patch.object(pool_storage, "_volume_uuid", side_effect=ValueError("UUID unavailable")):
            with self.assertRaisesRegex(ValueError, "UUID unavailable"):
                pool_storage.node_identity(self.root)
        scope = pool_index.index_scope(self.root, json.loads(before[0])["pm"])
        old = {**json.loads(before[0]), "project_node": [self.root.stat().st_dev, inode]}
        with self.assertRaisesRegex(ValueError, "no verified volume UUID"):
            pool_index._decode_index(json.dumps(old).encode(), scope)
        self.root.rename(self.work / "previous")
        self.root.mkdir()
        with self.assertRaisesRegex(ValueError, "project identity"), pool_index.locked_index(
                self.root, self.pm, create=False):
            self.fail("different directory")
        self.assertEqual(before, (index.read_bytes(), durable.read_bytes()))

    def test_cleared_scratch_restores_pending_receipt_binding_current_cas_and_capacity(self):
        request = "durable-running"
        scratch = self.graph_call("scratch", "--request-id", request)
        original = Path(scratch["scratch_dir"]) / (request + ".json")
        self.record(request).rename(original)
        frozen_source = original.read_bytes()
        registered = self.reg(original)
        durable = Path(registered["storage_path"])
        self.assertTrue(durable.is_relative_to(self.state))
        next_record = self.record("next-eligible", path="src/two")
        self.reg(next_record)
        claim = self.claim(original)
        self.assertEqual(frozen_source, original.read_bytes())
        self.assertEqual(claim["claimed_sha256"], self.sha(durable))

        cleared = subprocess.run([sys.executable, "-B", "-c",
                                  "import shutil, sys; shutil.rmtree(sys.argv[1])",
                                  scratch["project_scratch_root"]], env=self.env, capture_output=True)
        self.assertEqual(0, cleared.returncode, cleared.stderr)
        self.assertFalse(original.exists())
        view = self.call(["status", *self.capacity])
        self.assertEqual(([], 1, 1), (view["errors"], view["admission"]["active_writers"],
                                      view["admission"]["unbound_claims"]))
        self.assertFalse(Path(scratch["project_scratch_root"]).exists())

        replay = ["claim-receipt", "--record", str(original), "--request-id", request, "--task-id", request]
        self.assertEqual(claim, self.call(replay))
        receipt = self.work / "recovered-claim.json"
        self.write(receipt, self.call(replay))
        release = ["release", "--receipt", str(receipt), *self.capacity, "--outcome"]
        self.assertEqual("retained", self.call([*release, "unknown"])["status"])
        self.assertEqual("released", self.call([*release, "definitely_not_created"])["status"])
        self.call(replay, expect=2)
        latest = self.claim(original)
        recovered = self.call(replay)
        self.assertEqual(latest, recovered)
        bound = self.bind_source_writer(recovered, "native-fixture")
        update = ("update", "--input", str(original), "--patch", "-", "--expect-sha256")
        patch = {"tasks": {request: {"set": {"state": "BUILD_VERIFIED"}}}}
        self.assertIn("fingerprint", self.graph_call(*update, latest["claimed_sha256"], code=2, patch=patch)["error"])
        complete = self.graph_call(*update, bound["sha256"], patch=patch)
        self.assertEqual(complete["sha256"], self.sha(durable))
        self.assertFalse(original.exists())
        self.assertEqual("claimed", self.claim(next_record)["status"])

    def test_cached_temporary_root_disappears_but_same_pm_keeps_durable_occupancy(self):
        session_temp = self.work / "session-temp"
        session_temp.mkdir()
        self.env["TMPDIR"] = str(session_temp)
        request = "resumed-original"
        scratch = Path(self.graph_call("scratch", "--request-id", request)["scratch_dir"])
        original = self.record(request, path="src/held").rename(scratch / (request + ".json"))
        registered = self.reg(original)
        claim = self.claim(original)
        shutil.rmtree(session_temp)

        occupied = self.record("occupied", path="src/held/child")
        independent = self.record("independent", path="src/independent")
        other_pm = "codex:conversation-B"
        capacity = {"configured_subagents": 2, "configured_writers": 1, "host_available_subagents": 2}
        with mock.patch.object(tempfile, "tempdir", str(session_temp)):
            visible = task_pool.view(self.root, self.pm, path=None, query=None, capacity=capacity)
            self.assertEqual([], visible["errors"])
            self.assertEqual(1, visible["admission"]["active_writers"])
            self.assertEqual(claim, task_pool.claim_receipt(self.root, self.pm, claim["target"]))
            for candidate in (occupied, independent):
                task_pool.register(self.root, other_pm, str(candidate), self.sha(candidate), None)
            with self.assertRaisesRegex(ValueError, "cross-PM task occupancy conflict"):
                task_pool.operate(
                    self.root, other_pm, "claim", capacity, expected=self.sha(occupied),
                    target={"record": str(occupied), "request_id": occupied.stem, "task_id": occupied.stem},
                )
            admitted = task_pool.operate(
                self.root, other_pm, "claim", capacity, expected=self.sha(independent),
                target={"record": str(independent), "request_id": independent.stem, "task_id": independent.stem},
            )
            self.assertEqual("claimed", admitted["status"])
        self.assertEqual(claim["claimed_sha256"], self.sha(Path(registered["storage_path"])))
        self.assertFalse(session_temp.exists())

    def test_registration_rechecks_record_at_new_durable_publication_location(self):
        request = "registration-race"
        scratch = Path(self.graph_call("scratch", "--request-id", request)["scratch_dir"])
        original = self.record(request).rename(scratch / (request + ".json"))
        expected = self.sha(original)
        preserve = task_pool.preserve_original

        def preserve_and_publish(root, path, fingerprint):
            preserve(root, path, fingerprint)
            self.graph_call(
                "update", "--input", str(path), "--patch", "-", "--expect-sha256", fingerprint,
                patch={"tasks": {request: {"append": {"acceptance_evidence": ["Concurrent saved revision"]}}}},
            )

        with mock.patch.object(tempfile, "tempdir", str(self.work)):
            with mock.patch.object(task_pool, "preserve_original", side_effect=preserve_and_publish):
                with self.assertRaisesRegex(ValueError, "record fingerprint changed during registration"):
                    task_pool.register(self.root, self.pm, str(original), expected, None)
            visible = task_pool.view(self.root, self.pm, path=None, query=None, capacity=None)
            self.assertEqual(0, visible["registered_records"])
            revised = task_graph_records.digest(task_graph_records.read_record(original))
            self.assertNotEqual(expected, revised)
            task_pool.register(self.root, self.pm, str(original), revised, None)
            with pool_index.locked_index(self.root, self.pm, create=False) as (_, index):
                footprint = index["records"][str(original)]["footprint"]
                self.assertEqual(revised, footprint["sha256"])
                self.assertEqual(["src/one"], footprint["members"][request]["paths"])

    def test_fresh_pool_ignores_old_inventories_and_resumes_after_scratch_disappears(self):
        request = "fresh-pool"
        scratch = self.graph_call("scratch", "--request-id", request)
        legacy = Path(scratch["project_scratch_root"]) / "task-pools"
        key = digest(self.pm.encode())
        legacy_slot = legacy / key
        legacy_slot.mkdir(parents=True, mode=0o700)
        old_index = legacy_slot / "index.json"
        old_task = self.record("old-active", state="RUNNING")
        old_body = old_task.read_bytes()
        entry = {**task_pool._snapshot(self.root, str(old_task)).binding, "title": None}
        task_pool._save(old_index, {**task_pool._index_scope(self.root, key), "records": {str(old_task): entry}})
        old_index_body = old_index.read_bytes()
        (legacy / digest(b"codex:broken-old-index")).mkdir(mode=0o700)
        self.assertEqual(0, self.call(["view"])["registered_records"])
        self.assertEqual("absent", self.call(["recover"])["status"])
        self.assertEqual([], self.call(["recovery-diagnostics", "--all-pms"])["records"])
        self.assertEqual([], list(self.state.glob("projects/*/*/index.json")))

        current = Path(scratch["scratch_dir"]) / "original.json"
        self.record(request).rename(current)
        registered = self.reg(current)
        claim = self.claim(current, request=request, task_id=request)
        self.assertEqual("claimed", claim["status"])
        self.assertEqual(old_index_body, old_index.read_bytes())
        self.assertEqual(old_body, old_task.read_bytes())
        self.assertEqual(str(current), self.call(["view"])["tasks"][0]["record"])
        durable_index, = self.state.glob("projects/*/*/index.json")
        durable = json.loads(durable_index.read_bytes())
        task_pool._save(durable_index, {**durable, "legacy_sha256": "a" * 64})
        before = durable_index.read_bytes()
        for args in (["view"], ["recover"]):
            self.assertIn("task pool index requires exactly", self.call(args, expect=2)["error"])
        self.assertEqual(before, durable_index.read_bytes())
        task_pool._save(durable_index, durable)

        shutil.rmtree(scratch["project_scratch_root"])
        self.assertFalse(current.exists())
        result = self.call(["resume-view", "--request-id", request])
        running, = result["in_flight"]
        self.assertEqual((request, "RUNNING"), (running["task_id"], running["state"]))
        self.assertEqual(claim["claimed_sha256"], self.sha(Path(registered["storage_path"])))
        conflict = self.record("current-conflict")
        self.call(["register", "--record", str(conflict), "--expect-sha256", self.sha(conflict)],
                  pm="codex:another")
        outcome = self.call(["claim", "--record", str(conflict), "--request-id", conflict.stem,
                             "--task-id", conflict.stem, "--expect-sha256", self.sha(conflict), *self.capacity],
                            pm="codex:another", expect=2)
        self.assertIn("cross-PM task occupancy conflict", outcome["error"])

    def test_readonly_worker_resolves_existing_scratch_locator_without_writable_temp(self):
        from lib.hosts.handoff import SCRATCH_ROOT_NAME, project_scratch_base, project_scratch_name

        primary, alternate = self.work / "primary-temp", self.work / "alternate-temp"
        name = project_scratch_name(self.root)
        base = primary / SCRATCH_ROOT_NAME / name
        base.mkdir(parents=True)
        with (mock.patch.object(tempfile, "gettempdir", side_effect=FileNotFoundError("no writable temp")),
              mock.patch.dict(os.environ, {"TMPDIR": str(alternate), "TEMP": str(primary), "TMP": str(primary)})):
            self.assertEqual(base, project_scratch_base(self.root, allow_missing_temp=True))
            self.assertFalse(alternate.exists())
            with self.assertRaises(FileNotFoundError):
                project_scratch_base(self.root)
            (alternate / SCRATCH_ROOT_NAME / name).mkdir(parents=True)
            with self.assertRaisesRegex(ValueError, "ambiguous existing"):
                project_scratch_base(self.root, allow_missing_temp=True)


    def test_durable_authority_uses_verified_case_aliases_and_keeps_distinct_files(self):
        request = "case-proof"
        folder = Path(self.graph_call("scratch", "--request-id", request)["scratch_dir"])
        original = folder / "Task.json"
        self.record(request).rename(original)
        leaf_alias = original.with_name("task.json")
        folded = leaf_alias.exists()
        print(f"\ncase-authority probe: case_alias={folded}", flush=True)
        if not folded:
            self.record("separate-task", path="src/two").rename(leaf_alias)
            first = self.reg(original)
            second = self.reg(leaf_alias)
            self.assertNotEqual(first["storage_path"], second["storage_path"])
            self.assertEqual({str(original), str(leaf_alias)}, {row["record"] for row in self.call(["view"])["tasks"]})
            return
        self.assertTrue(original.samefile(leaf_alias))
        alias = folder.with_name(folder.name.upper()) / leaf_alias.name
        self.assertTrue(alias.samefile(original))
        frozen = original.read_bytes()
        first = self.reg(original)
        second = self.reg(alias)
        self.assertEqual(first, second)
        query = ["view", "--record", str(alias), *self.capacity]
        selected = self.call(query)
        self.assertEqual((1, str(original)), (selected["registered_records"], selected["tasks"][0]["record"]))
        claim = self.claim(alias, request=request, task_id=request)
        self.assertEqual(str(original), claim["target"]["record"])
        self.assertEqual("RUNNING", self.call(query)["tasks"][0]["state"])
        bound = self.bind_source_writer(claim, "case-fixture")
        update = ("update", "--input", str(alias), "--patch", "-", "--expect-sha256")
        patch = {"tasks": {request: {"set": {"state": "BUILD_VERIFIED"}}}}
        completed = self.graph_call(*update, bound["sha256"], patch=patch)
        self.assertEqual(frozen, original.read_bytes())
        self.assertEqual(completed["sha256"], self.sha(original))
        durable = Path(first["storage_path"])
        state_alias = self.state.with_name(self.state.name.upper())
        aliased_storage = state_alias / durable.relative_to(self.state)
        self.assertTrue(aliased_storage.samefile(durable))
        denied = self.graph_call("update", "--input", str(aliased_storage), "--patch", "-",
                                 "--expect-sha256", completed["sha256"], patch=patch, code=2)
        self.assertIn("logical record locator", denied["error"])
        self.assertIn("use the original registered record locator", self.call(
            ["view", "--record", str(aliased_storage)], expect=2)["error"])
        sibling = folder / "other-task.json"
        self.record("case-sibling", path="src/two").rename(sibling)
        self.assertFalse(sibling.samefile(original))
        self.assertNotEqual(first["storage_path"], self.reg(sibling)["storage_path"])
        self.assertEqual(2, self.call(["view"])["registered_records"])
        shutil.rmtree(folder)
        row, = self.call(["view", "--record", str(original)])["tasks"]
        self.assertEqual(("BUILD_VERIFIED", completed["sha256"]), (row["state"], row["sha256"]))
        self.assertIn("missing original alias", self.call(query, expect=2)["error"])
        self.assertIn("missing original alias", self.graph_call(*update, completed["sha256"], patch=patch, code=2)["error"])

    def test_nested_clones_reject_old_bucket_and_never_open_the_other_projects_original(self):
        outer = Path(self.graph_call("scratch", "--request-id", "outer")["scratch_dir"])
        request = "same-request"
        request_slot = "request-" + digest(request.encode())

        def clone(name):
            project = outer / name
            shutil.copytree(self.root, project)
            slot = project / ".awf/agy-requests" / request_slot
            slot.mkdir(mode=0o700, parents=True)
            original = slot / "Task.json"
            self.record(request).replace(original)
            return project, original

        first, original = clone("first-clone")
        second, counterpart = clone("second-clone")
        self.root = first
        old_sha = self.sha(original)
        slot = Path(self.reg(original)["storage_path"]).parent
        # 还原旧版本的真实布局。整个目录移动，binding.json 登记的 inode 保持有效。
        legacy_bucket = self.state / "originals" / outer.parent.name[-12:] / outer.name
        legacy_bucket.mkdir(parents=True, mode=0o700, exist_ok=True)
        legacy_bucket.parent.chmod(0o700)
        historical = legacy_bucket / slot.name
        slot.rename(historical)
        before = (historical / "record").read_bytes()
        with self.assertRaisesRegex(ValueError, "durable original source or slot identity changed"):
            self.sha(original)
        self.assertEqual(before, (historical / "record").read_bytes())
        historical.rename(slot)
        self.assertEqual(str(slot / "record"), self.reg(original)["storage_path"])
        alias = original.with_name("task.json")
        if alias.exists() and alias.samefile(original):
            self.assertEqual(str(slot / "record"), self.reg(alias)["storage_path"])

        self.root = second
        mode = first.stat().st_mode & 0o777
        first.chmod(0)
        try:
            registered = self.reg(counterpart)
            stored = Path(registered["storage_path"])
            volume, inode = task_pool._node(second)
            self.assertEqual(self.state / "originals/antigravity" / f"{volume:x}-{inode:x}" / request_slot,
                             stored.parent.parent)
            self.assertEqual([], self.call(["view"])["errors"])
        finally:
            first.chmod(mode)

        self.root = first
        original.unlink()
        claim = self.claim(original, request=request, task_id=request, sha=old_sha)
        self.assertEqual(claim["claimed_sha256"], digest((slot / "record").read_bytes()))
        self.assertNotEqual(old_sha, claim["claimed_sha256"])
        self.assertIn("fingerprint changed",
                      self.claim(original, request=request, task_id=request, sha=old_sha, expect=2)["error"])
        self.assertEqual(registered["sha256"], self.sha(counterpart))

        # 同一原件在两处都有自洽登记时不能猜哪次发布生效。
        shutil.copytree(slot, historical)
        duplicate = historical / "binding.json"
        metadata = json.loads(duplicate.read_bytes())
        metadata["slot_node"] = task_pool._node(historical)
        self.write(duplicate, metadata)
        with self.assertRaisesRegex(ValueError, "multiple durable authorities"):
            self.sha(original)

    def test_closeout_retains_independent_binary_evidence_after_scratch_is_cleared(self):
        request = "native-terminal"
        folder = Path(self.graph_call("scratch", "--request-id", request)["scratch_dir"])
        original = folder / "record.json"
        self.record(request).rename(original)
        self.reg(original)
        bound = self.bind_source_writer(self.claim(original, request=request, task_id=request), "retire-fixture")
        self.graph_call("update", "--input", str(original), "--expect-sha256", bound["sha256"], "--patch", "-",
                        patch={"tasks": {request: {"set": {"state": "BUILD_VERIFIED"}}}})
        delivered = self.work / "delivered.log"
        delivered.write_bytes(b"durable closeout deliverable")
        proof = folder / "proof.json"
        self.write(proof, [{"path": str(delivered), "sha256": self.sha(delivered)}])
        unrelated = self.record("other-request", path="src/unrelated")
        self.reg(unrelated)
        unrelated_body = unrelated.read_bytes()
        unrelated.unlink()
        plan = self.call(["closeout", "--request-id", request, "--preservation", str(proof)])
        target, = plan["targets"]
        native = folder / "native.bin"
        native_body = b"\xff\x00" * (3 * 1024 * 1024)
        native.write_bytes(native_body)
        observation = folder / "observation.json"
        self.write(observation, {"schema_version": 1, "agent_ref": target["agent_ref"], "outcome": "retired",
                                 "native_evidence": {"path": str(native), "sha256": digest(native_body)},
                                 "preservation": plan["preservation"]})
        result = self.call(["finish-closeout", "--request-id", request, "--task-id", request,
                            "--record", str(original), "--expect-sha256", target["sha256"],
                            "--evidence", str(observation)])
        self.assertEqual("retired", result["status"])
        self.assertEqual({"status": "deferred", "reason": "native_terminal_unconfirmed"}, result["cleanup"])
        self.assertTrue(native.is_file() and observation.is_file() and proof.is_file())
        # 批量删除还需要核实原件中引用的任意文件；恢复无关原件后才预览删除。
        unrelated.write_bytes(unrelated_body)
        preview = self.graph_call("cleanup-scratch", "--pm-id", self.pm, "--request-id", request, "--dry-run")
        self.assertEqual("preview", preview["status"])

        # 同一原任务稍后能凭更强原生证据补登记，旧退役观察及其原始证据继续可核对。
        prior = json.loads(task_graph_records.read_record(original))["native_closeout"][request]
        updated_plan = self.call(["closeout", "--request-id", request, "--preservation", str(proof)])
        confirmed_target, = updated_plan["targets"]
        self.assertEqual(("retired", target["agent_ref"]),
                         (confirmed_target["recorded_outcome"], confirmed_target["agent_ref"]))
        actual, confirmation, transient = (folder / name for name in ("stopped.log", "confirmed.json", "temp.txt"))
        self.write(actual, {"method": "turn/completed", "params": {"threadId": target["agent_ref"]["agent_id"],
                                                                  "turn": {"id": "verified-turn", "status": "interrupted"}}})
        transient.write_text("only needed while active")
        stronger = {**prior, "outcome": "stopped", "native_evidence": {"path": str(actual), "sha256": self.sha(actual)}}
        self.write(confirmation, stronger)
        args = ["finish-closeout", "--request-id", request, "--task-id", request, "--record", str(original),
                "--evidence", str(confirmation), "--expect-sha256"]
        stale = self.call([*args, target["sha256"]], expect=2)
        self.assertIn("no longer eligible", stale["error"])
        confirmed = self.call([*args, confirmed_target["sha256"]])
        self.assertEqual(("stopped", "skipped"), (confirmed["status"], confirmed["cleanup"]["status"]))
        self.assertTrue(transient.is_file())
        source = json.loads(task_graph_records.read_record(original))
        self.assertEqual({**prior, "confirmation": stronger}, source["native_closeout"][request])
        self.assertTrue(actual.is_file() and native.is_file() and confirmation.is_file())
        # 即使槽被宿主从外部回收，权威中的原件和独立二进制证据仍可核对。
        shutil.rmtree(folder)
        status = self.call(["closeout", "--request-id", request])
        self.assertEqual(("ready", []), (status["status"], status["targets"]))
        durable = task_graph_records.record_path(native)
        self.assertNotEqual(native, durable)
        self.assertEqual(digest(native_body), task_graph_records.file_digest(durable.parent, durable.name))

    def test_initialized_reading_guidance_reaches_the_agy_prompt(self):
        from tests.harness.task_graph.test_task_graph_init import MINI, TaskGraphInitTest, decisions

        fixture = TaskGraphInitTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        source = decisions()
        source["approved_gates"] = ["requirements_approved"]
        supplied_reason = "项目要求核对完整的小程序规范。"
        source["tasks"][0]["selected_standards"][1] = {"path": MINI, "mode": "full", "reason": supplied_reason}
        initialized = fixture.init(source)
        self.assertEqual(0, initialized.returncode, initialized.stderr)
        target = {"record": str(fixture.target), "request_id": source["request_id"], "task_id": "api"}
        pack = antigravity_dispatch._task_pack(fixture.root, target, json.loads(fixture.target.read_bytes()))
        index, builtin, project = pack["task"]["controlled_document_access"]["documents"]
        self.assertIn("scope and exceptions", index["reason"])
        self.assertIn("rule IDs", builtin["reason"])
        for entry in (index, builtin):
            self.assertNotRegex(entry["reason"], r"[\u3400-\u9fff]")
        self.assertEqual(supplied_reason, project["reason"])
        self.assertEqual(source["tasks"][0]["goal"], pack["task"]["goal"])

    def light_writer(self, request):
        writer = self.record(request + "-writer", request=request, path="src/known")
        source = json.loads(writer.read_bytes())
        source["task"]["handoff_assessment"] = {"independent_qa": "required", "documentation": "not_required",
                                                  "reason": "verify independent review"}
        self.write(writer, source)
        self.reg(writer)
        self.bind_source_writer(self.claim(writer, request=request), "completed-" + writer.stem)
        self.update_light_reviewer(writer, {"set": {"state": "BUILD_VERIFIED"}})
        return writer

    def light_reviewer(self, request):
        self.enterContext(mock.patch.object(tempfile, "tempdir", str(self.work)))
        record = self.record(request, path="src/known")
        source = json.loads(record.read_bytes())
        task = source["task"]
        task.update(task_type="qa", role="xy-qa", owned_paths=[], verification_commands=["test -s src/known"])
        contract = source["standards_contract"]
        leaf = next(item for item in contract["leaves"] if item["path"] == BUILTIN_ENGINEERING)
        task["controlled_document_access"]["documents"] = [item for item in
            task["controlled_document_access"]["documents"] if item["path"] == BUILTIN_ENGINEERING]
        contract.update(leaves=[leaf], index_fingerprint=None, required_engineering_rule_ids=list(leaf["rule_ids"]))
        self.write(record, source)
        self.reg(record)
        claim = self.work / f"{request}-claim.json"
        self.write(claim, self.claim(record))
        self.call(["bind", "--receipt", str(claim), "--host", "codex", "--agent-id", f"reviewer-{request}"])
        scratch = self.graph_call("scratch", "--request-id", request)
        path = "src/known"
        content = self.root / path
        content.write_text("reviewed change\n", encoding="utf-8")
        scope = {"repositories": [{"path": ".", "base_revision": "base", "head_revision": "head",
                  "diff_fingerprint": self.sha(content), "changed_paths": [path]}]}
        self.update_light_reviewer(record, {"freeze_qa_scope": scope})
        return record, Path(scratch["scratch_dir"]), scope

    def light_evidence(self, record, scratch, scope, label, *, omit=None):
        from tests.harness.qa.test_foundation_qa import handoff

        pack_path, report = (scratch / f"{label}-{name}.json" for name in ("pack", "handoff"))
        self.graph_call("task", "--input", str(record), "--output", str(pack_path), "--expect-sha256", "missing")
        body = pack_path.read_bytes()
        result = handoff(json.loads(body), body, scope_ref=scope)
        if omit:
            coverage = result["standards_policy_coverage"]
            self.assertNotIn(omit, coverage["task_pack_rule_ids"])
            path_check = coverage["path_checks"][0]
            path_check["applicable_rule_ids"] = [*path_check["applicable_rule_ids"], omit]
            coverage["rule_checks"].append({**coverage["rule_checks"][0], "rule_id": omit,
                                           "source_anchor": omit, "severity": "hard"})
            result.update(audit_result="FAIL", review_details={"findings": [{"severity": "P1", "blocking": True,
                "owner_role": "pm", "detail": "原单包漏派适用工程条款", "evidence_refs": ["diff:current"],
                "next_step": "补录同一 Reviewer 的原审查条款"}], "verification": []})
        else:
            from lib.harness.qa import verification_evidence
            from tests.harness.qa.acceptance_fixtures import rows
            task = json.loads(body)["task"]
            run = verification_evidence.run(self.root, self.pm, record, task["agent_ref"]["agent_id"],
                {"path": str(pack_path), "sha256": digest(body)}, "test -s src/known", 30)
            self.assertEqual("passed", run["status"], run)
            ref = run["evidence"]
            target = json.loads(Path(ref["path"]).read_bytes())["snapshot"]["light_target"]
            result["review_details"] = {"findings": [], "acceptance": rows(target, ref), "verification": [
                {"command": run["command"], "exit_code": run["exit_code"],
                 "log_ref": "verification-run:" + ref["path"] + "@" + ref["sha256"]}]}
        self.write(report, result)
        return {key: {"path": str(path), "sha256": self.sha(path)}
                for key, path in (("task_pack", pack_path), ("handoff", report))}

    def update_light_reviewer(self, record, operation, *, code=0, expected=None):
        return self.graph_call("update", "--input", str(record), "--patch", "-", "--expect-sha256",
                               expected or self.sha(record), patch={"tasks": {record.stem: operation}}, code=code)

    def test_first_light_qa_fail_and_pass_reject_scope_changes_before_publication(self):
        for verdict, operation, terminal in (("fail", "record_qa_fail", "FAILED"),
                                              ("pass", "accept_request", "QA_PASSED")):
            with self.subTest(verdict=verdict):
                request = f"light-first-{verdict}"
                if verdict == "pass":
                    self.light_writer(request)
                record, scratch, scope = self.light_reviewer(request)
                omitted = "eng-common-009" if verdict == "fail" else None
                old = self.light_evidence(record, scratch, scope, "first", omit=omitted)
                before = record.read_bytes()
                content = self.root / "src/known"
                content.write_text("changed after Reviewer delivered its result\n", encoding="utf-8")
                self.assertIn("scope is stale", self.update_light_reviewer(record, {operation: old}, code=2)["error"])
                self.assertIn("scope is stale", self.graph_call("task", "--input", str(record), code=2)["error"])
                self.assertEqual(before, record.read_bytes())

                scope["repositories"][0]["diff_fingerprint"] = self.sha(content)
                self.update_light_reviewer(record, {"freeze_qa_scope": scope})
                # PASS 在进入合同复核前先校验原运行日志所属的 Reviewer 版本。
                rejection = "original registered Light Reviewer" if verdict == "pass" else "current Reviewer contract"
                self.assertIn(rejection, self.update_light_reviewer(record, {operation: old}, code=2)["error"])
                fresh = self.light_evidence(record, scratch, scope, "fresh", omit=omitted)
                self.update_light_reviewer(record, {operation: fresh})
                current = json.loads(record.read_bytes())["task"]
                self.assertEqual((terminal, 1), (current["state"], current["qa_review_revision"]))
                if verdict == "pass":
                    self.assertEqual("preservation_required", self.call(["closeout", "--request-id", request])["reason"])

    def test_light_qa_original_fail_allows_only_same_pm_scope_and_current_reviewer_pass(self):
        request = "light-review"
        writer = self.light_writer(request)
        record, scratch, scope = self.light_reviewer(request)
        rule = "eng-common-009"
        stale = self.light_evidence(record, scratch, scope, "stale", omit=rule)
        self.update_light_reviewer(record, {"set": {"state": "FAILED"}})
        self.update_light_reviewer(record, {"set": {"state": "RUNNING"}})
        self.assertIn("current Reviewer contract", self.update_light_reviewer(
            record, {"record_qa_fail": stale}, code=2)["error"])
        fail = self.light_evidence(record, scratch, scope, "original", omit=rule)
        bad_source = scratch / "unknown-source.json"
        unsupported = json.loads(Path(fail["handoff"]["path"]).read_bytes())
        unsupported["standards_policy_coverage"]["rule_checks"][-1]["source_fingerprint"] = "f" * 64
        self.write(bad_source, unsupported)
        self.assertIn("fingerprint is stale", self.update_light_reviewer(record, {"record_qa_fail": {**fail,
            "handoff": {"path": str(bad_source), "sha256": self.sha(bad_source)}}}, code=2)["error"])
        old_pass = self.light_evidence(record, scratch, scope, "old-pass")
        self.update_light_reviewer(record, {"record_qa_fail": fail})
        failed_bytes = record.read_bytes()
        failed = json.loads(failed_bytes)["task"]
        self.assertEqual(("FAILED", fail, fail["task_pack"]["sha256"]),
                         (failed["state"], failed["qa_failure_receipt"], failed["qa_failed_pack_fingerprint"]))

        proof = self.work / "supplement.json"
        self.write(proof, fail)
        supplement = ["supplement-qa-standards", "--record", str(record), "--request-id", request,
                      "--task-id", request, "--evidence", str(proof), "--expect-sha256"]
        current = self.sha(record)
        public = self.graph_call("update", "--input", str(record), "--patch", "-", "--expect-sha256", current,
                                 patch={"supplement_qa_standards": {**fail, "reviewer_id": request}}, code=2)
        self.assertIn("registered task pool", public["error"])
        self.assertIn("registered", self.call([*supplement, current], pm="codex:other-pm", expect=2)["error"])
        denied = self.call(["register", "--record", str(record), "--expect-sha256", current],
                           pm="codex:other-pm", expect=2)
        self.assertIn("request ownership overlaps", denied["error"])
        competing = self.call([*supplement, current], pm="codex:other-pm", expect=2)
        self.assertIn("registered", competing["error"])
        self.assertIn("fingerprint", self.call([*supplement, "0" * 64], expect=2)["error"])
        mutated = scratch / "equivalent-fail.json"
        self.write(mutated, json.loads(Path(fail["handoff"]["path"]).read_bytes()))
        self.write(proof, {**fail, "handoff": {"path": str(mutated), "sha256": self.sha(mutated)}})
        self.assertIn("exact latest", self.call([*supplement, current], expect=2)["error"])
        self.write(proof, fail)
        content = self.root / "src/known"
        original_content = content.read_bytes()
        content.write_bytes(b"an intervening change\n")
        self.assertIn("scope", self.call([*supplement, current], expect=2)["error"])
        content.write_bytes(original_content)
        self.assertEqual(failed_bytes, record.read_bytes())

        for reference in fail.values():
            Path(reference["path"]).unlink()
        self.assertTrue(self.call([*supplement, current])["updated"])
        self.assertEqual(fail, json.loads(record.read_bytes())["task"]["qa_failure_receipt"])
        self.call([*supplement, self.sha(record)], expect=2)
        self.update_light_reviewer(record, {"set": {"state": "RUNNING"}})
        self.assertIn("original registered Light Reviewer", self.update_light_reviewer(
            record, {"accept_request": old_pass}, code=2)["error"])
        other_scope = copy.deepcopy(scope)
        other_scope["repositories"][0]["diff_fingerprint"] = "b" * 64
        wrong_scope = self.light_evidence(record, scratch, other_scope, "wrong-scope")
        self.assertIn("scope", self.update_light_reviewer(record, {"accept_request": wrong_scope}, code=2)["error"])
        passed = self.light_evidence(record, scratch, scope, "recovered")
        current_pack = json.loads(Path(passed["task_pack"]["path"]).read_bytes())
        self.assertIn(rule, current_pack["standards_contract"]["required_engineering_rule_ids"])
        self.assertEqual((2, failed["agent_ref"]),
                         (current_pack["task"]["qa_review_revision"], current_pack["task"]["agent_ref"]))
        other = self.work / "wrong-reviewer.json"
        rejected = json.loads(Path(passed["handoff"]["path"]).read_bytes())
        rejected["handoff_ref"]["agent_ref"]["agent_id"] = "another-reviewer"
        self.write(other, rejected)
        self.assertIn("identity", self.update_light_reviewer(record, {"accept_request": {
            **passed, "handoff": {"path": str(other), "sha256": self.sha(other)}}}, code=2)["error"])
        self.update_light_reviewer(record, {"accept_request": passed})
        accepted_bytes = record.read_bytes()
        qa = json.loads(accepted_bytes)["task"]
        self.assertEqual(("QA_PASSED", failed["qa_result_scope"]),
                         (qa["state"], qa["request_receipt"]["scope_fingerprint"]))
        self.update_light_reviewer(record, {"accept_request": passed}, code=2)
        self.assertEqual(accepted_bytes, record.read_bytes())
        for reference in passed.values():
            Path(reference["path"]).unlink()
        report = self.call(["batch-reports", "--request-id", request])
        self.assertCountEqual([(writer.stem, "accepted"), (request, "accepted")],
                              [(item["task_id"], item["kind"]) for item in report["candidates"]])
        members = self.work / "light-batch-members.json"
        self.write(members, [{key: row[key] for key in ("record", "task_id", "sha256")} for row in report["candidates"]])
        prepared = self.call(["prepare-batch-report", "--request-id", request, "--members", str(members)])
        self.assertEqual("pending", prepared["report"]["state"])
        self.assertEqual("preservation_required", self.call(["closeout", "--request-id", request])["reason"])

    def test_light_qa_state_only_cannot_report_or_closeout_but_current_pass_can(self):
        from lib.harness.settlement.batch_reporting import VerifiedDelivery

        request = "light-no-supplement"
        writer = self.light_writer(request)
        record, scratch, scope = self.light_reviewer(request)
        before = record.read_bytes()
        self.assertIn("accept_request", self.update_light_reviewer(
            record, {"set": {"state": "QA_PASSED"}}, code=2)["error"])
        self.assertEqual(before, record.read_bytes())
        historical = json.loads(before)
        historical["task"]["state"] = "QA_PASSED"
        self.write(record, historical)
        historical_bytes = record.read_bytes()
        self.assertEqual([], self.call(["batch-reports", "--request-id", request])["candidates"])
        resume = ["resume-view", "--request-id", request]
        label_only = self.call(resume)
        self.assertEqual([], label_only["accepted"])
        self.assertEqual([], label_only["pending_reporting"])
        blocker, = label_only["blockers"]
        self.assertEqual(("QA_PASSED", "settlement_evidence_required"), (blocker["state"], blocker["reason"]))
        self.assertEqual("current_request_qa_receipt_required", self.call(["closeout", "--request-id", request])["reason"])
        self.assertEqual(historical_bytes, record.read_bytes())
        record.write_bytes(before)
        passed = self.light_evidence(record, scratch, scope, "initial")
        settled = self.update_light_reviewer(record, {"accept_request": passed})
        targets = self.call(["batch-reports", "--request-id", request])["candidates"]
        self.assertEqual({request: (settled["sha256"], "accepted"), writer.stem: (self.sha(writer), "accepted")},
                         {item["task_id"]: (item["sha256"], item["kind"]) for item in targets})
        current = self.call([*resume, "--known-fingerprint", label_only["observation_sha256"]])
        self.assertEqual("observed", current["status"])
        self.assertEqual({request, writer.stem}, {row["task_id"] for row in current["accepted"]})
        self.assertEqual(passed["handoff"], next(row["evidence"] for row in current["accepted"]
                                                if row["task_id"] == request))
        settlement = self.work / "settlement-response.json"
        settled_view = {"target": {"record": str(record), "request_id": request, "task_id": request},
                        "status": "replayed", "stage": "request", "verdict": "PASS",
                        "record_sha256": settled["sha256"], "batch_candidates": targets, "batch_errors": []}
        self.write(settlement, settled_view)
        prepare = ["batch-report", "--request-id", request, "--select", "settled", "--settlement", str(settlement)]
        result = self.call(prepare)
        self.assertEqual(("ready", "compose_user_report"), (result["status"], result["next_action"]))
        self.assertEqual({request, writer.stem}, {member["task_id"] for member in result["members"]})
        qa_member = next(member for member in result["members"] if member["task_id"] == request)
        self.assertEqual(passed["handoff"], qa_member["handoff"])
        self.assertEqual(result["report"], self.call(prepare)["report"])
        identifier = result["report"]["report_id"]
        confirmed = task_pool.reconcile_batch_delivery(
            self.root, self.pm, request, identifier, "native-delivery-test",
            verify=lambda report, value: VerifiedDelivery(report.scope, report.batch_id, report.report_id, value))
        readback = self.call(resume)
        self.assertEqual([], readback["pending_reporting"])
        self.assertEqual({request, writer.stem}, {row["task_id"] for row in readback["accepted"]})
        delivered, = readback["confirmed_reports"]
        self.assertEqual((identifier, "current", confirmed["report"]["delivery_sha256"]),
                         (delivered["report_id"], delivered["currentness"], delivered["delivery_sha256"]))
        self.write(settlement, {**settled_view, "stage": "foundation"})
        self.assertIn("request settlement", self.call(prepare, expect=2)["error"])
        preserved = self.work / "closeout-preserve.json"
        self.write(preserved, list(passed.values()))
        closeout = self.call(["closeout", "--request-id", request, "--preservation", str(preserved)])
        self.assertEqual("ready", closeout["status"])
        self.assertEqual({request, writer.stem}, {item["task_id"] for item in closeout["targets"]})

    def test_supplement_qa_standards_only_adds_rules_from_the_original_fail(self):
        from lib.harness.qa.foundation import _json_digest
        from lib.harness.task_graph.cli import task_pack_with_review_scope, export_task_pack
        from tests.harness.qa.test_foundation_qa import FoundationQATest, handoff

        fixture = FoundationQATest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.root = fixture.root
        frozen = fixture.freeze(fixture.ordinary_source())
        failure_update = {"set": {"state": "FAILED"}}
        legacy = fixture.update(fixture.start(frozen), "qa", failure_update)
        self.assertNotIn("qa_failed_pack_fingerprint", legacy["tasks"][2])

        record = fixture.root / "authority.json"
        request = frozen["request_id"]
        self.write(record, frozen)
        self.reg(record)
        claimed = self.claim(record, request=request, task_id="qa")
        unbound = json.loads(task_graph_records.read_record(record))
        with self.assertRaisesRegex(task_graph_records.TaskGraphError, "unbound claimed task"):
            fixture.update(unbound, "qa", failure_update)
        claim_receipt = self.work / "reviewer-claim.json"
        self.write(claim_receipt, claimed)
        self.call(["bind", "--receipt", str(claim_receipt), "--host", "codex", "--agent-id", "original-reviewer"])
        source = json.loads(task_graph_records.read_record(record))
        self.assertFalse(any(task.get("revision_result") for task in source["tasks"]))
        pack, scope = task_pack_with_review_scope(source, "qa", root=fixture.root, require_current_qa=True)
        body = json.dumps(pack, ensure_ascii=False).encode()
        failure = handoff(pack, body)
        failure["audit_result"] = "FAIL"
        failure["review_details"] = {"findings": [
            {"severity": "P1", "blocking": True, "owner_role": "pm", "detail": "漏派已适用工程条款",
             "evidence_refs": ["diff:current"], "next_step": "由原 Reviewer 按补录条款复查"}], "verification": []}
        coverage = failure["standards_policy_coverage"]
        leaf = next(row for row in pack["standards_contract"]["leaves"] if row["domain"] == "engineering")
        rule = "eng-common-009"
        self.assertNotIn(rule, coverage["task_pack_rule_ids"])
        changed_path = coverage["path_checks"][0]
        changed_path["applicable_rule_ids"] = [*changed_path["applicable_rule_ids"], rule]
        coverage["rule_checks"].append({"rule_id": rule, "source_path": leaf["path"], "source_anchor": rule,
                                        "source_fingerprint": leaf["content_fingerprint"], "severity": "hard",
                                        "domain": "engineering", "disposition": "pass",
                                        "affected_paths": [changed_path["path"]], "evidence_refs": ["diff:current"],
                                        "not_applicable_reason": "", "exception_ref": ""})
        changed = fixture.root / "src/feature.py"
        initial = changed.read_bytes()
        changed.write_bytes(b"later version")
        try:
            with self.assertRaisesRegex(task_graph_records.TaskGraphError, "current|changed|scope"):
                fixture.update(source, "qa", failure_update)
        finally:
            changed.write_bytes(initial)
        self.graph_call("update", "--input", str(record), "--patch", "-", "--expect-sha256", self.sha(record),
                        patch={"tasks": {"qa": failure_update}})
        before = json.loads(task_graph_records.read_record(record))
        reviewer = before["tasks"][2]
        self.assertEqual((_json_digest(pack), scope),
                         (reviewer["qa_failed_pack_fingerprint"], reviewer["qa_result_scope"]))
        raw_pack, raw_fail, refs = (self.work / name for name in ("failed-pack.json", "failed-handoff.json", "refs.json"))
        raw_pack.write_bytes(body)
        self.write(raw_fail, failure)
        references = {key: {"path": str(path), "sha256": self.sha(path)}
                      for key, path in (("task_pack", raw_pack), ("handoff", raw_fail))}
        self.write(refs, references)
        command = ["supplement-qa-standards", "--request-id", reviewer["request_id"], "--task-id", reviewer["id"],
                   "--record", str(record), "--evidence", str(refs), "--expect-sha256"]
        incorrect = copy.deepcopy(failure)
        incorrect["handoff_ref"]["agent_ref"] = {"host": "codex", "agent_id": "another-reviewer"}
        self.write(raw_fail, incorrect)
        self.write(refs, {**references, "handoff": {"path": str(raw_fail), "sha256": self.sha(raw_fail)}})
        wrong_reviewer = self.call([*command, self.sha(record)], expect=2)
        self.assertIn("current QA task pack identity", wrong_reviewer["error"])
        changed_pack = copy.deepcopy(pack)
        changed_pack["qa_checkpoint_fingerprint"] = "f" * 64
        self.write(raw_pack, changed_pack)
        self.write(refs, {**references, "task_pack": {"path": str(raw_pack), "sha256": self.sha(raw_pack)},
                         "handoff": {"path": str(raw_fail), "sha256": self.sha(raw_fail)}})
        wrong_pack = self.call([*command, self.sha(record)], expect=2)
        self.assertIn("exact latest failed QA pack", wrong_pack["error"])
        wrong_graph_command = command.copy()
        wrong_graph_command[2] = "another-request"
        wrong_graph = self.call([*wrong_graph_command, self.sha(record)], expect=2)
        self.assertIn("exact registered Reviewer", wrong_graph["error"])
        raw_pack.write_bytes(body)
        self.write(raw_fail, failure)
        self.write(refs, references)
        writer_rework = {"reviewer_id": reviewer["id"], "affected_path": changed_path["path"],
                         "finding_index": 0, **references}
        with self.assertRaisesRegex(task_graph_records.TaskGraphError, "original non-retired verified Full Writer"):
            fixture.update(before, "foundation", {"rework_from_qa": writer_rework})
        unowned = self.call([*command, self.sha(record)], project=fixture.root, pm="codex:other-pm", expect=2)
        self.assertIn("registered", unowned["error"])
        added = self.call([*command, self.sha(record)], project=fixture.root)
        self.assertTrue(added["updated"])
        updated = json.loads(task_graph_records.read_record(record))
        now = next(task for task in updated["tasks"] if task["id"] == "qa")
        for key in ("state", "agent_ref", "qa_failed_pack_fingerprint", "qa_result_scope", "owned_paths", "semantic_locks"):
            self.assertEqual(reviewer[key], now[key])
        self.assertEqual(before["approved_gates"], updated["approved_gates"])
        self.assertEqual(before["tasks"][:-1], updated["tasks"][:-1])
        after = export_task_pack(updated, reviewer["id"], root=fixture.root)
        seen = {rule_id for item in after["standards_contract"]["leaves"] for rule_id in item["rule_ids"]}
        self.assertEqual(set(coverage["task_pack_rule_ids"]) | {rule}, seen)
        reading = next(doc for doc in after["task"]["controlled_document_access"]["documents"]
                       if rule in doc["rule_ids"])
        self.assertIn("independent review", reading["reason"])
        self.assertNotRegex(reading["reason"], r"[\u3400-\u9fff]")
        self.assertIn(references["handoff"]["sha256"], now["acceptance_evidence"][-1])
        replay = self.call([*command, self.sha(record)], project=fixture.root, expect=2)
        self.assertIn("remaining omitted", replay["error"])

    def test_claude_manual_evidence_does_not_replace_the_native_observation_batch(self):
        self.pm = "claude:current-session"
        for source_kind in ("foreground", "background", "task-panel"):
            with self.subTest(source_kind=source_kind):
                self.check_claude_completion(source_kind)

    def check_claude_completion(self, source_kind):
        background = source_kind == "background"
        interactive = source_kind == "task-panel"
        request = "claude-" + source_kind
        session = self.pm.partition(":")[2]
        agent = f"{request}-agent"
        reference = {"host": "claude", "agent_id": agent}
        folder = Path(self.graph_call("scratch", "--request-id", request)["scratch_dir"])
        original = self.record(request, state="BUILD_VERIFIED")
        source = json.loads(original.read_bytes())
        source["task"]["agent_ref"] = reference
        self.write(original, source)
        self.reg(original)

        def evidence(name, document):
            path = folder / name
            if isinstance(document, str):
                path.write_text(document, encoding="utf-8")
            else:
                self.write(path, document)
            return {"path": str(path), "sha256": self.sha(path)}

        transient = folder / "temporary.txt"
        transient.write_text("rebuildable output")
        delivered = evidence("result.json", {"verified": True})
        proof = folder / "proof.json"
        self.write(proof, [delivered])
        observation = folder / "observation.json"
        plan_args = ["closeout", "--request-id", request, "--preservation", str(proof)]
        plan = self.call(plan_args)
        target, = plan["targets"]
        args = ["finish-closeout", "--request-id", request, "--task-id", request, "--record", str(original),
                "--evidence", str(observation), "--expect-sha256"]
        base = {"schema_version": 1, "agent_ref": reference, "preservation": plan["preservation"]}

        if background:
            retired_native = evidence("retired.json", {"manual_retirement": agent})
            retired = {**base, "outcome": "retired", "native_evidence": retired_native}
            self.write(observation, retired)
            outcome = self.call([*args, target["sha256"]])
            self.assertEqual("native_terminal_unconfirmed", outcome["cleanup"]["reason"])
            target, = self.call(plan_args)["targets"]
            self.assertEqual("retired", target["recorded_outcome"])

        active = {"session_id": session, "hook_event_name": "Stop", "background_tasks": [], "session_crons": []}
        agent_event = {"session_id": session, "hook_event_name": "PostToolUse", "tool_name": "Agent",
                       "tool_use_id": "call-id", "tool_response": {"status": "completed", "agentId": agent}}
        details = {"pm_id": self.pm, "completion_observed_ns": 100, "inventory_observed_ns": 200,
                   "inventory_evidence": evidence("inventory.json", active)}
        finished = agent_event
        if interactive:
            finished = f"Agent {agent} completed"
            details["inventory_evidence"] = evidence("task-panel.txt", "Current tasks\nNo background work")
            details["task_panel"] = {"complete": True, "background_tasks": [],
                                     "cron_evidence": evidence("cron-list.json", {"jobs": []})}
        if background:
            launch = {**agent_event, "tool_response": {"status": "async_launched", "agentId": agent}}
            details["launch_evidence"] = evidence("launch.json", launch)
            finished = {"type": "system", "subtype": "task_notification", "task_id": "background-tool-task",
                        "status": "completed", "session_id": session, "tool_use_id": "call-id"}

        native = evidence("completion.json", finished)
        receipt = {**base, "outcome": "completed", "native_evidence": native, "claude_completion": details}
        if background:
            wrong_notice = evidence("unrelated-notice.json", {**finished, "tool_use_id": "different-call"})
            self.write(observation, {**receipt, "native_evidence": wrong_notice})
            error = self.call([*args, target["sha256"]], expect=2)
            self.assertIn("linked completion notification", error["error"])
        elif interactive:
            for wrong_text in (f"Agent {agent} running\nAgent another-id completed",
                               f"Agent {agent} running, Agent another-id completed",
                               f"Agent {agent} not completed"):
                wrong_result = evidence("unrelated-result.txt", wrong_text)
                self.write(observation, {**receipt, "native_evidence": wrong_result})
                error = self.call([*args, target["sha256"]], expect=2)
                self.assertIn("exact native Agent result", error["error"])
            panel = details["task_panel"]
            scheduled = evidence("scheduled.json", {"jobs": [{"id": "active-schedule"}]})
            for blocked_panel in ({**panel, "complete": False}, {**panel, "cron_evidence": scheduled}):
                self.write(observation, {**receipt, "claude_completion": {**details, "task_panel": blocked_panel}})
                result = self.call([*args, target["sha256"]])
                self.assertEqual({"status": "deferred", "reason": "claude_native_observation_unavailable"},
                                 result["cleanup"])
                self.assertFalse(result["updated"])
                self.assertTrue(transient.is_file())
        else:
            for invalid in ({**active, "hook_event_name": "SubagentStop", "agent_id": agent},
                            {**agent_event, "tool_response": {"status": "completed", "agentId": "foreign-agent"}}):
                wrong_result = evidence("unrelated-result.json", invalid)
                self.write(observation, {**receipt, "native_evidence": wrong_result})
                error = self.call([*args, target["sha256"]], expect=2)
                self.assertIn("exact native Agent result", error["error"])
            for inventory in ({"session_id": session, "hook_event_name": "Stop", "background_tasks": []},
                              {**active, "background_tasks": [{"id": "shell", "type": "shell", "status": "running"}]},
                              {**active, "background_tasks": [{"id": "mcp", "type": "MCP task", "status": "running"}]},
                              {**active, "session_crons": [{"id": "schedule"}]}):
                with self.subTest(inventory=inventory):
                    blocked = {**details, "inventory_evidence": evidence("blocked.json", inventory)}
                    self.write(observation, {**receipt, "claude_completion": blocked})
                    result = self.call([*args, target["sha256"]])
                    self.assertEqual({"status": "deferred", "reason": "claude_native_observation_unavailable"},
                                     result["cleanup"])
                    self.assertFalse(result["updated"])
                    self.assertTrue(transient.is_file())

        self.write(observation, receipt)
        result = self.call([*args, target["sha256"]])
        self.assertEqual({"status": "deferred", "reason": "claude_native_observation_unavailable"},
                         result["cleanup"])
        self.assertFalse(result["updated"])
        self.assertTrue(transient.is_file())

    def test_claude_automatic_closeout_uses_exact_one_shot_native_batch(self):
        self.pm = "claude:current-session"
        request = "claude-hook-batch"
        agent = "claude-worker-id"
        reference = {"host": "claude", "agent_id": agent}
        original = self.record(request, state="BUILD_VERIFIED")
        source = json.loads(original.read_bytes())
        source["task"]["agent_ref"] = reference
        self.write(original, source)
        self.reg(original)
        folder = Path(self.graph_call("scratch", "--request-id", request)["scratch_dir"])
        transient = folder / "temporary.txt"
        transient.write_text("rebuildable")
        delivered = self.work / "accepted.txt"
        delivered.write_text("preserve delivery")
        proof = folder / "proof.json"
        self.write(proof, [{"path": str(delivered), "sha256": self.sha(delivered)}])
        target = {"record": str(original), "request_id": request, "task_id": request}
        base_event = {"cwd": str(self.root), "session_id": "current-session"}
        completed = {**base_event, "hook_event_name": "PostToolUse", "tool_name": "Agent",
                     "tool_use_id": "actual-call", "tool_input": {"prompt": "private body"},
                     "tool_response": {"status": "completed", "agentId": agent, "content": ["private body"]}}
        stop = {**base_event, "hook_event_name": "Stop", "last_assistant_message": "private body",
                "background_tasks": [], "session_crons": []}
        observation = folder / "terminal.json"
        with mock.patch.object(tempfile, "tempdir", str(self.work)):
            arm = task_pool.arm_claude_observation(self.root, self.pm, target, self.sha(original))
            initial_files = set(folder.iterdir())
            other_project = self.work / "unregistered-project"
            other_project.mkdir()
            task_pool.observe_claude({**completed, "session_id": "not-registered"})
            task_pool.observe_claude({**stop, "cwd": str(other_project)}, project_dir=str(self.root))
            task_pool.observe_claude(stop)
            self.assertEqual(initial_files, set(folder.iterdir()))
            self.assertEqual([], list(other_project.iterdir()))
            self.assertEqual("deferred", task_pool.claude_observation(self.root, self.pm, target)["status"])
            task_pool.observe_claude({**completed, "cwd": str(self.root / "src")}, project_dir=str(self.root))
            incomplete_stop = {key: val for key, val in stop.items() if key != "session_crons"}
            task_pool.observe_claude({**incomplete_stop, "cwd": str(self.root / "src")}, project_dir=str(self.root))
            incomplete = task_pool.claude_observation(self.root, self.pm, target)
            self.assertEqual("observed", incomplete["status"])
            self.assertEqual(arm["batch_id"], incomplete["claude_completion"]["batch_id"])
            plan = task_pool.closeout(self.root, self.pm, request, proof)
            base = {"schema_version": 1, "agent_ref": reference, "outcome": "completed",
                    "preservation": plan["preservation"]}

            def finish(evidence, *, expected=None):
                receipt = {**base, **{key: evidence[key] for key in ("native_evidence", "claude_completion")}}
                self.write(observation, receipt)
                return task_pool.finish_closeout(self.root, self.pm, target, expected or self.sha(original),
                                                 observation, installed="claude")

            inactive = finish(incomplete)
            self.assertEqual("claude_background_not_clear", inactive["cleanup"]["reason"])
            task_pool.observe_claude({**stop, "background_tasks": [{"id": "shell", "command": "private body"}]})
            occupied = task_pool.claude_observation(self.root, self.pm, target)
            self.assertEqual("claude_native_observation_unavailable", finish(incomplete)["cleanup"]["reason"])
            self.assertEqual("claude_background_not_clear", finish(occupied)["cleanup"]["reason"])
            self.assertTrue(transient.is_file())

            task_pool.observe_claude(stop)
            fresh = task_pool.claude_observation(self.root, self.pm, target)
            raw_evidence = [fresh["native_evidence"], fresh["claude_completion"]["inventory_evidence"]]
            for item in raw_evidence:
                self.assertNotIn(b"private body", Path(item["path"]).read_bytes())
            self.assertEqual(str(self.root / "src"), json.loads(Path(raw_evidence[0]["path"]).read_bytes())["cwd"])
            expected = self.sha(original)
            applied = finish(fresh, expected=expected)
            self.assertEqual(("completed", "applied"), (applied["status"], applied["cleanup"]["status"]))
            self.assertEqual(1, applied["cleanup"]["removed_observation_batches"])
            self.assertTrue(transient.is_file())
            with task_pool._index(self.root, self.pm, create=False) as (index, _):
                self.assertFalse(index.with_name(task_pool.CLAUDE_OBSERVER_FILE).exists())
            transient.write_text("new work after proof was consumed")
            retried = finish(fresh, expected=expected)
            self.assertEqual("no_owned_temporary_state", retried["cleanup"]["reason"])
            self.assertTrue(transient.is_file())
            self.assertTrue(all(Path(item["path"]).is_file() for item in raw_evidence))

    def test_claude_observation_ignores_foreign_legacy_inventory(self):
        from lib.hosts.handoff import project_scratch_base

        self.pm = "claude:observing"
        original = self.record("claude-done", state="BUILD_VERIFIED")
        value = json.loads(original.read_bytes())
        value["task"]["agent_ref"] = {"host": "claude", "agent_id": "done-agent"}
        self.write(original, value)
        self.reg(original)
        self.graph_call("scratch", "--request-id", original.stem)
        target = {"record": str(original), "request_id": original.stem, "task_id": original.stem}
        self.pm = "codex:foreign-split"
        self.reg(self.record("durable", path="src/other"))
        old = self.record("legacy", path="src/old")
        with mock.patch.object(tempfile, "tempdir", str(self.work)):
            base = project_scratch_base(self.root) / "task-pools"
            key = digest(self.pm.encode())
            slot = base / key
            slot.mkdir(parents=True, mode=0o700)
            base.chmod(0o700)
            index = slot / "index.json"
            entry = {**task_pool._snapshot(self.root, str(old)).binding, "title": None}
            task_pool._save(index, {**task_pool._index_scope(self.root, key), "records": {str(old): entry}})
            original_index = index.read_bytes()
            self.pm = "claude:observing"
            task_pool.arm_claude_observation(self.root, self.pm, target, self.sha(original))
            event = {"cwd": str(self.root), "session_id": "observing"}
            task_pool.observe_claude({**event, "hook_event_name": "PostToolUse", "tool_name": "Agent",
                "tool_use_id": "fixture-call", "tool_input": {"prompt": "review"},
                "tool_response": {"status": "completed", "agentId": "done-agent", "content": ["fixture"]}})
            task_pool.observe_claude({**event, "hook_event_name": "Stop", "background_tasks": [], "session_crons": []})
            result = task_pool.claude_observation(self.root, self.pm, target)
            self.assertEqual("observed", result["status"], result)
            self.assertTrue(Path(result["native_evidence"]["path"]).is_file())
            self.assertEqual(original_index, index.read_bytes())

    def test_claude_observation_accepts_only_the_registered_external_worktree(self):
        self.pm = "claude:worktree-parent"
        request = "claude-worktree-observation"
        reference = {"host": "claude", "agent_id": "worktree-writer"}

        def git(*args):
            return subprocess.check_output(["git", "-C", str(self.root), *args], text=True).strip()

        git("init", "-q")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "--allow-empty", "-qm", "fixture")
        head = git("rev-parse", "HEAD")
        worker, integration, unregistered = (self.work / name for name in ("worker", "integration", "unregistered"))
        for directory in (worker, integration, unregistered):
            git("worktree", "add", "--detach", "-q", str(directory), head)
        child_dir = worker / "sub"
        child_dir.mkdir()
        original = self.record(request, level="Full", state="BUILD_VERIFIED")
        source = json.loads(original.read_bytes())
        source["tasks"][0].update(agent_ref=reference, execution_workspace={
            "root": str(worker), "base_revision": head, "head_revision": head})
        source["worktree_integrations"] = {request: {
            "root": str(integration), "target_branch": "main", "target_base": head,
            "head_revision": None, "verification": [],
        }}
        self.write(original, source)
        self.reg(original)
        self.graph_call("scratch", "--request-id", request)
        target = {"record": str(original), "request_id": request, "task_id": request}
        complete = {"cwd": str(unregistered), "session_id": "worktree-parent", "hook_event_name": "PostToolUse",
                    "tool_name": "Agent", "tool_use_id": "native-call",
                    "tool_response": {"status": "completed", "agentId": reference["agent_id"]}}
        stop = {"cwd": str(self.root / "src"), "session_id": "worktree-parent", "hook_event_name": "Stop",
                "background_tasks": [], "session_crons": []}
        with mock.patch.object(tempfile, "tempdir", str(self.work)):
            task_pool.arm_claude_observation(self.root, self.pm, target, self.sha(original))
            task_pool.observe_claude(complete, project_dir=str(self.root))
            task_pool.observe_claude(stop, project_dir=str(self.root))
            self.assertEqual("deferred", task_pool.claude_observation(self.root, self.pm, target)["status"])
            task_pool.observe_claude({**complete, "cwd": str(child_dir)}, project_dir=str(self.root))
            task_pool.observe_claude(stop, project_dir=str(self.root))
            result = task_pool.claude_observation(self.root, self.pm, target)
        self.assertEqual("observed", result["status"])
        actual = json.loads(Path(result["native_evidence"]["path"]).read_bytes())
        self.assertEqual(str(child_dir), actual["cwd"])
        self.assertEqual(str(self.root), actual["scope"]["project"])

    def test_claude_background_closeout_binds_raw_notification_and_later_empty_inventory(self):
        self.pm = "claude:current-session"
        request = "claude-background-sdk"
        agent = "native-child-agent"
        reference = {"host": "claude", "agent_id": agent}
        original = self.record(request, state="BUILD_VERIFIED")
        source = json.loads(original.read_bytes())
        source["task"]["agent_ref"] = reference
        self.write(original, source)
        self.reg(original)
        folder = Path(self.graph_call("scratch", "--request-id", request)["scratch_dir"])
        target = {"record": str(original), "request_id": request, "task_id": request}
        base = {"cwd": str(self.root), "session_id": "current-session"}
        launch = {**base, "hook_event_name": "PostToolUse", "tool_name": "Agent", "tool_use_id": "tool-launch",
                  "tool_response": {"status": "async_launched", "agentId": agent}}
        stop = {**base, "hook_event_name": "Stop", "background_tasks": [], "session_crons": []}
        receipt = {"type": "system", "subtype": "task_notification", "session_id": "current-session",
                   "uuid": "11044a16-fddc-4697-a25d-28f8d01cb949", "task_id": "distinct-backend-task",
                   "tool_use_id": "tool-launch", "status": "completed", "summary": "raw native result"}
        native, proof, terminal, transient = (folder / name for name in ("notice.json", "proof.json", "terminal.json", "temp.txt"))
        transient.write_text("remove only with current native evidence")
        delivered = self.work / "background-result.txt"
        delivered.write_text("preserved result")
        self.write(proof, [{"path": str(delivered), "sha256": self.sha(delivered)}])

        def notify(event):
            self.write(native, event)
            ref = {"path": str(native), "sha256": self.sha(native)}
            return ref, task_pool.record_claude_notification(self.root, self.pm, target, ref)

        with mock.patch.object(tempfile, "tempdir", str(self.work)):
            arm = task_pool.arm_claude_observation(self.root, self.pm, target, self.sha(original))
            task_pool.observe_claude(launch)
            task_pool.observe_claude(stop)
            for inconsistent in ({"session_id": "different-parent"}, {"tool_use_id": "different-tool"}):
                _, result = notify({**receipt, **inconsistent})
                self.assertEqual("deferred", result["status"])
            plan = task_pool.closeout(self.root, self.pm, request, proof)
            prior = folder / "logical-retirement.json"
            self.write(prior, {"agent_id": agent, "status": "retired"})
            self.write(terminal, {"schema_version": 1, "agent_ref": reference, "outcome": "retired",
                                  "preservation": plan["preservation"],
                                  "native_evidence": {"path": str(prior), "sha256": self.sha(prior)}})
            retired = task_pool.finish_closeout(self.root, self.pm, target, self.sha(original), terminal,
                                                installed="claude")
            self.assertEqual("retired", retired["status"])
            task_pool.observe_claude({**base, "hook_event_name": "SubagentStop", "agent_id": agent,
                                      "transcript_path": str(self.work / "current-session.jsonl"),
                                      "agent_transcript_path": str(self.work /
                                                                   f"current-session/subagents/agent-{agent}.jsonl")})
            task_pool.observe_claude(stop)
            fallback = task_pool.claude_observation(self.root, self.pm, target)
            self.assertEqual("observed", fallback["status"])
            drain = task_pool._drain_claude_inbox

            def stop_before_notification(root, pm_id, index, data):
                drain(root, pm_id, index, data)
                self.assertTrue(task_pool._queue_claude_hook(root, pm_id, claude_hook_projection(stop), monotonic() + 2))

            with mock.patch.object(task_pool, "_drain_claude_inbox", side_effect=stop_before_notification):
                raw, registered = notify(receipt)
            self.assertEqual(("recorded", arm["batch_id"]), (registered["status"], registered["batch_id"]))
            self.assertEqual("deferred", task_pool.claude_observation(self.root, self.pm, target)["status"])
            task_pool.observe_claude({**stop, "session_crons": [{"id": "still-running"}]})
            occupied = task_pool.claude_observation(self.root, self.pm, target)
            self.assertEqual(raw, occupied["native_evidence"])

            def finish(evidence):
                self.write(terminal, {"schema_version": 1, "agent_ref": reference, "outcome": "completed",
                                      "preservation": plan["preservation"], "native_evidence": evidence["native_evidence"],
                                      "claude_completion": evidence["claude_completion"]})
                return task_pool.finish_closeout(self.root, self.pm, target, self.sha(original), terminal, installed="claude")

            self.assertEqual("claude_background_not_clear", finish(occupied)["cleanup"]["reason"])
            self.assertTrue(transient.is_file())
            task_pool.observe_claude(stop)
            clear = task_pool.claude_observation(self.root, self.pm, target)
            self.assertEqual(clear["claude_completion"]["batch_id"], registered["batch_id"])
            for key in ("launch_evidence", "inventory_evidence"):
                self.assertNotIn(b"raw native result", Path(clear["claude_completion"][key]["path"]).read_bytes())
            original_bytes = native.read_bytes()
            native.write_bytes(original_bytes + b"\n")
            with self.assertRaisesRegex(ValueError, "fingerprint"):
                finish(clear)
            self.assertTrue(transient.is_file())
            native.write_bytes(original_bytes)
            applied = finish(clear)
            self.assertEqual(("completed", "applied"), (applied["status"], applied["cleanup"]["status"]))
            self.assertEqual(1, applied["cleanup"]["removed_observation_batches"])
            self.assertTrue(transient.is_file())
            self.assertEqual(original_bytes, native.read_bytes())
            history = json.loads(original.read_bytes())["native_closeout"][request]
            self.assertEqual("retired", history["outcome"])
            self.assertEqual("completed", history["confirmation"]["outcome"])
            _, replayed = notify(receipt)
            self.assertEqual("deferred", replayed["status"])

    def test_claude_cli_subagent_stop_requires_bound_launch_and_later_clear_parent_stop(self):
        self.pm = "claude:current-session"
        request = "claude-cli-stop"
        agent = "native-child-agent"
        reference = {"host": "claude", "agent_id": agent}
        original = self.record(request, state="RUNNING")
        source = json.loads(original.read_bytes())
        source["task"].update(claim_basis_sha256="a" * 64, claim_prior_state="READY")
        self.write(original, source)
        self.reg(original)
        folder = Path(self.graph_call("scratch", "--request-id", request)["scratch_dir"])
        base = {"cwd": str(self.root), "session_id": "current-session"}
        target = {"record": str(original), "request_id": request, "task_id": request}
        launch = {**base, "hook_event_name": "PostToolUse", "tool_name": "Agent", "tool_use_id": "tool-launch",
                  "tool_response": {"status": "async_launched", "agentId": agent}}
        child_stop = {**base, "hook_event_name": "SubagentStop", "agent_id": agent,
                      "transcript_path": str(self.work / "current-session.jsonl"),
                      "agent_transcript_path": str(self.work / f"current-session/subagents/agent-{agent}.jsonl"),
                      "last_assistant_message": "private child result",
                      "background_tasks": [], "session_crons": []}
        parent_stop = {**base, "hook_event_name": "Stop", "background_tasks": [], "session_crons": []}
        proof, terminal, result = (folder / name for name in ("proof.json", "terminal.json", "result.txt"))
        result.write_bytes(b"preserved result")
        self.write(proof, [{"path": str(result), "sha256": self.sha(result)}])

        def observe():
            return task_pool.claude_observation(self.root, self.pm, target)

        def finish(evidence):
            self.write(terminal, {"schema_version": 1, "agent_ref": reference, "outcome": "completed",
                                  "preservation": preservation, "native_evidence": evidence["native_evidence"],
                                  "claude_completion": evidence["claude_completion"]})
            return task_pool.finish_closeout(self.root, self.pm, target, self.sha(original), terminal,
                                             installed="claude")

        with mock.patch.object(tempfile, "tempdir", str(self.work)):
            task_pool.arm_claude_observation(self.root, self.pm, target, self.sha(original))
            task_pool.observe_claude(child_stop)
            task_pool.observe_claude(parent_stop)
            self.assertEqual("deferred", observe()["status"])
            task_pool.observe_claude(launch)
            for other in ({**child_stop, "agent_transcript_path": str(self.work / "wrong.jsonl")},
                          {**child_stop, "agent_id": "other", "agent_transcript_path": str(
                              self.work / "current-session/subagents/agent-other.jsonl")},
                          {**child_stop, "session_id": "other-parent"}):
                task_pool.observe_claude(other)
                task_pool.observe_claude(parent_stop)
                self.assertEqual("deferred", observe()["status"])
            saved = task_pool._save

            def fail_prune(path, value):
                if path.name == task_pool.CLAUDE_INBOX and not value["events"]:
                    raise OSError("fixture interruption after observer publication")
                saved(path, value)

            with mock.patch.object(task_pool, "_save", side_effect=fail_prune):
                with self.assertRaisesRegex(OSError, "after observer publication"):
                    task_pool.observe_claude(child_stop)
            observer, = self.state.rglob(task_pool.CLAUDE_OBSERVER_FILE)
            inbox = observer.with_name(task_pool.CLAUDE_INBOX)
            self.assertTrue(json.loads(inbox.read_bytes())["events"])
            recorded = observer.read_bytes()
            self.assertEqual("deferred", observe()["status"])
            self.assertEqual(recorded, observer.read_bytes())
            self.assertFalse(json.loads(inbox.read_bytes())["events"])
            task_pool.observe_claude(parent_stop)
            self.assertEqual("deferred", observe()["status"])
            source["task"].update(agent_ref=reference, agent_retired=True, state="BUILD_VERIFIED")
            # 模拟已签发的构建终态时，经生产发布事务同步活动账本。
            from lib.harness.dispatch import resource_ledger
            body = json.dumps(source, ensure_ascii=False).encode()
            with resource_ledger.publication(self.root, original, original, original.read_bytes(), body):
                original.write_bytes(body)
            self.assertEqual("observed", observe()["status"])
            preservation = task_pool.closeout(self.root, self.pm, request, proof)["preservation"]
            prior = folder / "retired.json"
            self.write(prior, {"agent_id": agent, "status": "retired"})
            self.write(terminal, {"schema_version": 1, "agent_ref": reference, "outcome": "retired",
                                  "preservation": preservation,
                                  "native_evidence": {"path": str(prior), "sha256": self.sha(prior)}})
            retired = task_pool.finish_closeout(self.root, self.pm, target, self.sha(original), terminal,
                                                installed="claude")
            self.assertEqual("retired", retired["status"])
            task_pool.observe_claude(child_stop)
            self.assertEqual("deferred", observe()["status"])
            task_pool.observe_claude({**parent_stop, "session_crons": [{"id": "scheduled"}]})
            self.assertEqual("claude_background_not_clear", finish(observe())["cleanup"]["reason"])
            task_pool.observe_claude(parent_stop)
            stale = observe()
            drain = task_pool._drain_claude_inbox

            def completion_after_drain(root, pm_id, index, data):
                drain(root, pm_id, index, data)
                self.assertTrue(task_pool._queue_claude_hook(root, pm_id, claude_hook_projection(child_stop), monotonic() + 2))

            old_sha = self.sha(original)
            with mock.patch.object(task_pool, "_drain_claude_inbox", side_effect=completion_after_drain):
                self.assertEqual("claude_native_observation_unavailable", finish(stale)["cleanup"]["reason"])
            self.assertEqual(old_sha, self.sha(original))
            self.assertEqual("deferred", observe()["status"])
            task_pool.observe_claude(parent_stop)
            fresh = observe()
            child = Path(fresh["native_evidence"]["path"]).read_bytes()
            self.assertEqual("SubagentStop", json.loads(child)["hook_event_name"])
            self.assertNotIn(b"private child result", child)
            self.assertNotIn(b"agent_transcript_path", child)
            applied = finish(fresh)
            self.assertEqual(("completed", "applied", 1), (applied["status"], applied["cleanup"]["status"],
                                                            applied["cleanup"]["removed_observation_batches"]))
            self.assertEqual(b"preserved result", result.read_bytes())
            history = json.loads(original.read_bytes())["native_closeout"][request]
            self.assertEqual("retired", history["outcome"])
            self.assertEqual("completed", history["confirmation"]["outcome"])
            task_pool.observe_claude(child_stop)
            task_pool.observe_claude(parent_stop)
            self.assertEqual("deferred", observe()["status"])

    def test_claude_last_instance_consumes_prior_completed_batch_after_closed_confirmation(self):
        self.pm = "claude:current-session"
        request = "claude-request-closeout"
        event = {"cwd": str(self.root), "session_id": "current-session"}

        def register(name, request_id):
            original = self.record(name, request=request_id, state="BUILD_VERIFIED", path=f"src/{name}")
            reference = {"host": "claude", "agent_id": name}
            source = json.loads(original.read_bytes())
            source["task"]["agent_ref"] = reference
            self.write(original, source)
            self.reg(original)
            return original, reference, {"record": str(original), "request_id": request_id, "task_id": name}

        with mock.patch.object(tempfile, "tempdir", str(self.work)):
            folder = Path(self.graph_call("scratch", "--request-id", request)["scratch_dir"])
            self.graph_call("scratch", "--request-id", "another-request")
            first, second = [register(name, request) for name in ("first", "second")]
            other = register("other", "another-request")
            for original, _, target in (first, second, other):
                task_pool.arm_claude_observation(self.root, self.pm, target, self.sha(original))
            task_pool.observe_claude({**event, "hook_event_name": "PostToolUse", "tool_name": "Agent",
                                      "tool_use_id": "call-first", "tool_response": {
                                          "status": "completed", "agentId": "first"}})
            task_pool.observe_claude({**event, "hook_event_name": "Stop", "background_tasks": [], "session_crons": []})
            observed = task_pool.claude_observation(self.root, self.pm, first[2])
            proof, artifact, unknown = (folder / name for name in ("proof.json", "evidence.txt", "unknown.txt"))
            artifact.write_bytes(b"acceptance evidence")
            unknown.write_bytes(b"keep other request files")
            self.write(proof, [{"path": str(artifact), "sha256": self.sha(artifact)}])
            preservation = task_pool.closeout(self.root, self.pm, request, proof)["preservation"]

            def finish(selected, outcome, evidence):
                original, reference, target = selected
                terminal = folder / f"{target['task_id']}-{outcome}.json"
                payload = {"schema_version": 1, "agent_ref": reference, "outcome": outcome,
                           "preservation": preservation, **evidence}
                if not terminal.exists():
                    self.write(terminal, payload)
                return task_pool.finish_closeout(self.root, self.pm, target, self.sha(original),
                                                 terminal, installed="claude")

            def batches():
                with task_pool._index(self.root, self.pm, create=False) as (index, _):
                    return task_pool._claude_observation_batches(index)

            completed = {key: observed[key] for key in ("native_evidence", "claude_completion")}
            self.assertEqual("native_terminal_unconfirmed", finish(first, "completed", completed)["cleanup"]["reason"])
            for selected in (first, second):
                evidence = folder / (selected[2]["task_id"] + "-host.json")
                self.write(evidence, {"agent_id": selected[1]["agent_id"], "status": "closed"})
            first_close = {"native_evidence": {"path": str(folder / "first-host.json"),
                                              "sha256": self.sha(folder / "first-host.json")}}
            self.assertEqual("native_terminal_unconfirmed", finish(first, "closed", first_close)["cleanup"]["reason"])
            # 后续 Stop 可刷新私有库存。已写入原件的完成证据仍以其原始字节为准。
            task_pool.observe_claude({**event, "hook_event_name": "Stop", "background_tasks": [], "session_crons": []})
            before = batches()
            preserved = {path: path.read_bytes() for path in folder.iterdir() if path.is_file()}
            second_close = {"native_evidence": {"path": str(folder / "second-host.json"),
                                               "sha256": self.sha(folder / "second-host.json")}}
            result = finish(second, "closed", second_close)
            self.assertEqual({"status": "applied", "removed_observation_batches": 1, "removed_files": 0}, result["cleanup"])
            del before[task_pool._claude_batch_key(first[2])]
            self.assertEqual(before, batches())
            final_originals = {item[0]: item[0].read_bytes() for item in (first, second, other)}
            for selected, outcome, evidence in ((first, "completed", completed), (second, "closed", second_close)):
                retried = finish(selected, outcome, evidence)
                self.assertFalse(retried["updated"])
                self.assertEqual(("skipped", 0), (retried["cleanup"]["status"], retried["cleanup"]["removed_files"]))
            self.assertEqual(before, batches())
            for path, body in {**preserved, **final_originals}.items():
                self.assertEqual(body, path.read_bytes())

    def test_claude_independent_batches_for_two_children_and_ambiguous_unbound_claims(self):
        self.pm = "claude:current-session"
        request = "two-claude-children"
        base = {"cwd": str(self.root), "session_id": "current-session"}
        stop = {**base, "hook_event_name": "Stop", "background_tasks": [], "session_crons": []}

        def completion(agent):
            return {**base, "hook_event_name": "PostToolUse", "tool_name": "Agent", "tool_use_id": "call-" + agent,
                    "tool_response": {"status": "completed", "agentId": agent}}

        def target(name, *, bound):
            original = self.record(name, request=request, state="BUILD_VERIFIED" if bound else "RUNNING",
                                   path=f"src/{name}")
            source = json.loads(original.read_bytes())
            if bound:
                source["task"]["agent_ref"] = {"host": "claude", "agent_id": name}
            else:
                source["task"].update(claim_basis_sha256="a" * 64, claim_prior_state="READY")
            self.write(original, source)
            self.reg(original)
            return {"record": str(original), "request_id": request, "task_id": name}

        folder = Path(self.graph_call("scratch", "--request-id", request)["scratch_dir"])
        with mock.patch.object(tempfile, "tempdir", str(self.work)):
            first = target("first", bound=True)
            second = target("second", bound=True)
            armed = [task_pool.arm_claude_observation(self.root, self.pm, selected, self.sha(Path(selected["record"])))
                     for selected in (first, second)]
            self.assertNotEqual(armed[0]["batch_id"], armed[1]["batch_id"])
            task_pool.observe_claude(completion("first"))
            task_pool.observe_claude(stop)
            before = task_pool.claude_observation(self.root, self.pm, first)
            task_pool.observe_claude(completion("first"))
            self.assertEqual(before, task_pool.claude_observation(self.root, self.pm, first))
            self.assertEqual("deferred", task_pool.claude_observation(self.root, self.pm, second)["status"])
            task_pool.observe_claude(completion("second"))
            task_pool.observe_claude(stop)
            self.assertEqual([item["batch_id"] for item in armed], [
                task_pool.claude_observation(self.root, self.pm, selected)["claude_completion"]["batch_id"]
                for selected in (first, second)])
            unresolved = [target(name, bound=False) for name in ("unbound-one", "unbound-two")]
            for selected in unresolved:
                task_pool.arm_claude_observation(self.root, self.pm, selected, self.sha(Path(selected["record"])))
            files = set(folder.iterdir())
            other_project = self.work / "unregistered-project"
            other_project.mkdir()
            task_pool.observe_claude({**completion("foreign"), "cwd": str(other_project)})
            task_pool.observe_claude(completion("ambiguous"))
            task_pool.observe_claude(stop)
            self.assertEqual(files, set(folder.iterdir()))
            self.assertEqual([], list(other_project.iterdir()))
            for selected in unresolved:
                self.assertEqual("deferred", task_pool.claude_observation(self.root, self.pm, selected)["status"])

    def test_named_codex_child_needs_the_original_parent_and_thread_binding(self):
        from lib.harness.settlement.closeout import codex_terminal_observed

        root_agent = {"host": "codex", "agent_id": "/root/worker"}
        event, identity = (self.work / name for name in ("codex-close.json", "codex-child-meta.json"))
        self.write(event, {"method": "thread/closed", "params": {"threadId": "native-child-thread"}})
        terminal = {"outcome": "closed", "native_evidence": {"path": str(event), "sha256": self.sha(event)}}
        self.assertFalse(codex_terminal_observed(terminal, root_agent, pm_id=self.pm))
        spawn = {"parent_thread_id": "conversation-A", "depth": 1, "agent_path": "/root/worker"}
        self.write(identity, {"type": "session_meta", "payload": {"id": "native-child-thread", "agent_path": "/root/worker",
                    "source": {"subagent": {"thread_spawn": spawn}}}})
        terminal["codex_agent_evidence"] = {"path": str(identity), "sha256": self.sha(identity)}
        self.assertTrue(codex_terminal_observed(terminal, root_agent, pm_id=self.pm))
        self.assertFalse(codex_terminal_observed(terminal, root_agent, pm_id="codex:another-parent"))
        identity.write_text("changed evidence")
        self.assertFalse(codex_terminal_observed(terminal, root_agent, pm_id=self.pm))

    def test_retired_cleanup_needs_latest_exact_accepted_child_event(self):
        from lib.delivery import writer_native_receipts as native

        original = self.record("retiring")
        self.reg(original)
        claim = self.claim(original)
        thread = str(uuid4())
        self.bind_source_writer(claim, thread)
        snap = task_pool._snapshot(self.root, str(original))
        task, = snap.tasks
        task["agent_retired"] = True
        owner = self.pm.partition(":")[2]
        path = self.work / "2026/12/15" / f"rollout-2026-12-15-{thread}.jsonl"
        path.parent.mkdir(parents=True)
        events = [
            {"type": "session_meta", "payload": {"cwd": str(self.root), "id": thread,
             "source": {"subagent": {"thread_spawn": {"depth": 1, "parent_thread_id": owner}}}}},
            {"type": "event_msg", "payload": {"type": "task_started", "turn_id": "finished"}},
            {"type": "event_msg", "payload": {"type": "item_completed", "thread_id": thread, "turn_id": "finished",
             "item": {"type": "AgentMessage", "id": "answer", "content": [{"type": "Text", "text": "completed"}]}}},
            {"type": "response_item", "payload": {"type": "message", "role": "assistant", "id": "answer",
             "status": "completed", "internal_chat_message_metadata_passthrough": {"turn_id": "finished"},
             "content": [{"type": "output_text", "text": "completed"}]}},
            {"type": "event_msg", "payload": {"type": "task_complete", "turn_id": "finished",
                                              "last_agent_message": "completed"}},
        ]
        lines = [(json.dumps(row) + "\n").encode() for row in events]
        path.write_bytes(b"".join(lines))
        with (task_pool._index(self.root, self.pm, create=False) as (index, data),
              mock.patch.object(native, "_codex_sessions", return_value=self.work)):
            grant = {"authorization": True, "accepted": True, "facts": {
                "thread": thread, "revision": [None, None], "identity": {
                    **task_pool._index_scope(self.root, data["pm"]), "claim": claim, "target": claim["target"]}}}

            def observed(line):
                receipt = {"native_evidence": {"sha256": digest(line)}}
                return task_pool._completed_child(index, data, owner, snap, task, receipt, {})

            self.assertFalse(observed(lines[-1]))
            # 签收校验由独立交付测试覆盖；这里实际读取隔离的宿主日志，验证末轮、摘要与追加。
            with mock.patch.object(task_delivery, "_read", return_value=grant):
                self.assertFalse(observed(lines[-1].rstrip()))
                self.assertTrue(observed(lines[-1]))
                with path.open("ab") as stream:
                    stream.write(lines[1])
                with self.assertRaises(native.NativeResultPending):
                    observed(lines[-1])

    def test_closeout_retries_only_pinned_prebind_and_unshared_parent_cursor(self):
        from lib.harness.dispatch import host_events, native_evidence

        self.enterContext(mock.patch.object(tempfile, "tempdir", str(self.work)))
        request = "reclaim"
        original = self.record(request)
        self.reg(original)
        claim = self.claim(original)
        snap = task_pool._snapshot(self.root, str(original))
        task, = snap.tasks
        marker = host_events._dispatch_marker(self.root, self.pm, claim, task)
        pack = Path(host_events._pack(self.root, self.pm, claim, snap, task, marker, "codex")["path"])
        folder = pack.parent
        unknown = folder / ("xyh_" + "f" * 32 + "-pre-bind.json")
        unknown.write_bytes(pack.read_bytes())
        # 领取标识仍相同但投影字节不同，不得用新摘要抢占丢失文件的位置。
        pack.unlink()
        with self.assertRaisesRegex(task_pool.TaskGraphError, "projection differs"):
            task_pool.write_observation_receipt(self.root, self.pm, request, str(pack), unknown.read_bytes() + b" ",
                                                handoff=task_pool.SYSTEM_HANDOFF)
        self.assertFalse(pack.exists())
        host_events._pack(self.root, self.pm, claim, snap, task, marker, "codex")
        self.assertEqual(unknown.read_bytes(), pack.read_bytes())
        owner = self.pm.split(":")[1]
        parent = self.work / "parent.jsonl"
        parent.write_text(json.dumps({"type": "session_meta", "payload": {"id": owner, "cwd": str(self.root)}}) + "\n")
        with task_pool._index(self.root, self.pm, create=False) as (index, _):
            result = native_evidence.ParentRollouts(self.root, owner, parent, [parent], index=index, marker=marker)
            result.binding({"example": True}, publish=True)
            cache = index.parent / "codex-parent"
            anchor = native_evidence._binding_anchor(index, marker)
            cursor, = cache.glob("cursor-*.json")
        bound = self.bind_source_writer(claim, "reclaim-child")
        self.graph_call("update", "--input", str(original), "--expect-sha256", bound["sha256"], "--patch", "-",
                        patch={"tasks": {request: {"set": {"state": "BUILD_VERIFIED"}}}})
        other = self.record("other", path="src/other")
        self.reg(other)
        native, proof, observation = (folder / name for name in ("native.json", "proof.json", "observation.json"))
        self.write(native, {"method": "thread/closed", "params": {"threadId": "reclaim-child"}})
        self.write(proof, [{"path": str(unknown), "sha256": self.sha(unknown)}])
        planned = self.call(["closeout", "--request-id", request, "--preservation", str(proof)])
        target, = planned["targets"]
        self.write(observation, {"schema_version": 1, "agent_ref": target["agent_ref"], "outcome": "closed",
                                 "native_evidence": {"path": str(native), "sha256": self.sha(native)},
                                 "preservation": planned["preservation"]})

        def finish():
            return task_pool.finish_closeout(self.root, self.pm, claim["target"], target["sha256"], observation)

        unlink = os.unlink

        def busy(name, **kwargs):
            if name == pack.name:
                raise PermissionError("busy")
            return unlink(name, **kwargs)

        with mock.patch.object(os, "unlink", side_effect=busy):
            failed = finish()
        self.assertTrue(failed["updated"])
        self.assertEqual("deferred", failed["cleanup"]["status"])
        self.assertTrue(pack.exists() and cursor.exists())
        original_bytes = original.read_bytes()
        # 跨 PM 共享期间，即使已知本方有临时包，也不能消费定位或文件。
        overlap = self.record("overlap", request=request, state="BUILD_VERIFIED", path="src/overlap")
        peer = "codex:other-pm"
        options = ["--record", str(overlap), "--expect-sha256", self.sha(overlap)]
        self.call(["register", *options], pm=peer)
        self.assertEqual({"status": "skipped", "reason": "shared_request_scratch", "removed_files": 0},
                         finish()["cleanup"])
        self.assertTrue(pack.exists() and cursor.exists())
        self.call(["archive", *options], pm=peer)
        # 另一请求的文字引用也需保护。清空引用后仍须防止同名替换。
        source = json.loads(other.read_bytes())
        source["task"]["acceptance_evidence"] = [f"review {pack}"]
        self.write(other, source)
        self.assertEqual("temporary_state_referenced", finish()["cleanup"]["reason"])
        self.record("other", path="src/other")
        self.assertTrue(pack.exists())
        result = finish()
        self.assertFalse(result["updated"])
        self.assertEqual(2, result["cleanup"]["removed_files"], result)
        self.assertFalse(pack.exists())
        self.assertTrue(cursor.exists())
        self.assertEqual("skipped", finish()["cleanup"]["status"])
        self.assertTrue(all(path.exists() for path in (anchor, native, unknown, proof, observation)))
        self.assertEqual(original_bytes, original.read_bytes())

        # 另一个请求以 retired 结算，索引仍保守计数。必须重验最新回合，不能依赖 settled 位。
        self.record("other", state="BUILD_VERIFIED", path="src/other")
        source = json.loads(other.read_bytes())
        ref = {"host": "codex", "agent_id": "other-child"}
        source["task"]["agent_ref"] = ref
        self.write(other, source)
        self.reg(other)
        other_plan = self.call(["closeout", "--request-id", "other", "--preservation", str(proof)])
        other_observation = folder / "other-retired.json"
        self.write(other_observation, {"schema_version": 1, "agent_ref": ref, "outcome": "retired",
                                       "native_evidence": {"path": str(native), "sha256": self.sha(native)},
                                       "preservation": other_plan["preservation"]})
        self.call(["finish-closeout", "--request-id", "other", "--task-id", "other",
                   "--record", str(other), "--expect-sha256", self.sha(other), "--evidence", str(other_observation)])
        self.assertEqual("skipped", finish()["cleanup"]["status"])
        self.assertTrue(cursor.exists())
        saved = cursor.with_suffix(".saved")
        cursor.rename(saved)
        cursor.symlink_to(unknown)
        # 签收和 task_complete 的正反例见独立回合测试。此处只隔离另一实例的最新观察。
        with mock.patch.object(task_pool, "_completed_child", return_value=True):
            self.assertEqual("deferred", finish()["cleanup"]["status"])
            self.assertTrue(cursor.is_symlink() and unknown.exists())
            cursor.unlink()
            saved.rename(cursor)
            self.assertEqual(1, finish()["cleanup"]["removed_files"])
        self.assertFalse(cursor.exists())
        self.assertTrue(anchor.exists() and parent.exists())
        self.assertEqual("skipped", finish()["cleanup"]["status"])

    def test_closeout_skips_unknown_and_open_files_and_replay_does_not_claim_manual_cleanup(self):
        request = "closeout-retry"
        folder = Path(self.graph_call("scratch", "--request-id", request)["scratch_dir"])
        original = self.record(request, state="BUILD_VERIFIED")
        source = json.loads(original.read_text())
        source["task"]["agent_ref"] = {"host": "codex", "agent_id": "already-finished"}
        self.write(original, source)
        self.reg(original)
        artifact, delivered, native, proof, observation = (folder / name for name in
            ("transient.log", "verified.log", "native.log", "proof.json", "observation.json"))
        artifact.write_text("initial transient")
        delivered.write_text("verified original bytes")
        self.write(native, {"method": "turn/completed", "params": {"threadId": "already-finished",
                                                                  "turn": {"id": "verified-turn", "status": "interrupted"}}})
        self.write(proof, [{"path": str(delivered), "sha256": self.sha(delivered)}])
        planned = self.call(["closeout", "--request-id", request, "--preservation", str(proof)])
        target, = planned["targets"]
        self.write(observation, {"schema_version": 1, "agent_ref": target["agent_ref"], "outcome": "stopped",
                                 "native_evidence": {"path": str(native), "sha256": self.sha(native)},
                                 "preservation": planned["preservation"]})
        args = ["finish-closeout", "--request-id", request, "--task-id", request, "--record", str(original),
                "--expect-sha256", target["sha256"], "--evidence", str(observation)]
        with artifact.open("rb") as active:
            result = self.call(args)
            self.assertEqual(("stopped", True), (result["status"], result["updated"]))
            self.assertEqual({"status": "skipped", "reason": "no_owned_temporary_state", "removed_files": 0},
                             result["cleanup"])
            self.assertEqual(b"initial transient", active.read())
            self.assertTrue(artifact.is_file())
        artifact.unlink()  # 用户自行清理的文件绝不能计入随后自动重放的删除数。
        retried = self.call(args)
        self.assertFalse(retried["updated"])
        self.assertEqual(result["cleanup"], retried["cleanup"])
        self.assertTrue(delivered.is_file() and native.is_file() and proof.is_file() and observation.is_file())

    def test_authority_refuses_legacy_conflict_and_missing_durable_bytes(self):
        request = "old-locator"
        folder = Path(self.graph_call("scratch", "--request-id", request)["scratch_dir"])
        source = folder / (request + ".json")
        self.record(request).rename(source)
        original = source.read_bytes()
        durable = Path(self.reg(source)["storage_path"])
        source.write_bytes(b"{}")
        error = self.call(["view", *self.capacity])
        self.assertIn("conflicts", error["errors"][0]["error"])
        self.assertIsNone(error["admission"])
        source.write_bytes(original)
        durable.unlink()
        error = self.call(["view", *self.capacity])
        self.assertIn("missing durable registered original", error["errors"][0]["error"])
        self.assertIsNone(error["admission"])

    def test_recovery_query_isolation_and_wholly_terminal_archive(self):
        a = self.record("shipping", request="order", level="Full")
        b = self.record("returns", request="order", state="FAILED")
        self.assertEqual([], self.call(["view"])["tasks"])
        self.assertFalse((self.work / "agent-workflow-request-scratch").exists())
        self.reg(a, "--title", "订单 发货")
        self.reg(b, "--title", "售后退货")
        rows = self.call(["status", "--query", "order"])["tasks"]
        self.assertEqual({"shipping", "returns"}, {row["task_id"] for row in rows})
        self.assertEqual([str(a)], [row["record"] for row in self.call(["view", "--query", "订单 ShIP"])["tasks"]])
        self.assertEqual([], self.call(["view"], pm="codex:conversation-B")["tasks"])
        alias = self.root.with_name(self.root.name.upper())
        if sys.platform == "darwin" and alias.exists() and alias.samefile(self.root):
            self.assertEqual(2, self.call(["view"], project=alias)["registered_records"])
        other = self.work / "other"
        other.mkdir()
        self.assertEqual([], self.call(["view"], project=other)["tasks"])
        pool_file, = self.state.glob("projects/*/*/index.json")
        index = json.loads(pool_file.read_bytes())
        self.assertEqual(0, pool_file.stat().st_mode & 0o077)
        self.assertNotIn("state", str(index))
        self.assertNotIn("input_contracts", str(index))
        self.assertNotIn(self.pm, str(index))
        self.assertIn("terminal", self.call(["archive", "--record", str(a), "--expect-sha256", self.sha(a)], expect=2)["error"])
        before = b.read_bytes()
        self.assertEqual("archived", self.call(["archive", "--record", str(b), "--expect-sha256", self.sha(b)])["status"])
        self.assertEqual(before, b.read_bytes())
        self.assertEqual([str(a)], [row["record"] for row in self.call(["view"])["tasks"]])

    def test_invalidated_full_reviewer_keeps_result_scope_without_blocking_other_work(self):
        from tests.harness.qa.test_foundation_qa import FoundationQATest
        fixture = FoundationQATest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.root = fixture.root
        source = fixture.freeze(fixture.ordinary_source())
        qa = source["tasks"][2]
        # 模拟已通过一轮修订、随后 Writer 改动使该轮失效的持久态。原 Reviewer
        # 保有原身份和回报；预测其它任务时不应将其重新列为待新建的 Agent。
        agent = {"host": "codex", "agent_id": "original-reviewer"}
        receipt = {"revision": 1, "agent_ref": agent}
        qa.update(agent_ref=agent, task_revision=1, revision_source="user:review",
                  revision_ack={**receipt, "delivery_source": "native:send", "ack_source": "native:ack"},
                  revision_result={**receipt, "source": "native:finished"}, qa_result_scope=qa["qa_scope_fingerprint"])
        reviewed = self.root / "review.json"
        self.write(reviewed, source)
        original = reviewed.read_bytes()
        independent = self.record("independent")
        self.reg(reviewed)
        self.reg(independent)
        status = self.call(["status", *self.capacity])
        self.assertEqual([], status["errors"])
        self.assertEqual(["independent"], [row["task_id"] for row in status["admission"]["candidates"]])
        waiting = next(row for row in status["admission"]["waiting"] if row["task_id"] == "qa")
        self.assertIn("already_bound", waiting["reasons"])
        self.assertEqual("claimed", self.claim(independent)["status"])
        self.assertEqual(original, reviewed.read_bytes())

    def test_corrupt_missing_or_replaced_records_disable_claim_until_original_restored(self):
        good, bad = self.record("good"), self.record("bad", path="src/two")
        self.reg(good)
        self.reg(bad)
        previous = bad.read_bytes()
        for replacement, message in ((None, "No such file"), (b"broken", "Expecting value"),
                                     (previous.replace(b'"request_id": "bad"', b'"request_id": "other"'), "identity")):
            with self.subTest(message=message):
                if replacement is None:
                    bad.unlink()
                else:
                    bad.write_bytes(replacement)
                status = self.call(["view", *self.capacity])
                self.assertEqual(str(bad), status["errors"][0]["record"])
                self.assertIn(message, status["errors"][0]["error"])
                self.assertIsNone(status["admission"])
                self.assertEqual([str(good)], [row["record"] for row in status["tasks"]])
                self.assertIn("every registered", self.claim(good, expect=2)["error"])
                if message == "identity":
                    self.assertIn("identity", self.reg(bad, expect=2)["error"])
                bad.write_bytes(previous)
        self.assertEqual([], self.call(["view"])["errors"])

    def test_read_only_registered_tasks_distinguish_empty_pool_missing_index_and_invalid_original(self):
        # CLI 与进程内查询使用同一临时根。读取前后检查原件字节及记录范围，
        # 防止 Hook 查询创建新池、返回部分有效原件或修改任务的持久状态。
        with mock.patch.object(tempfile, "tempdir", str(self.work)):
            self.assertEqual((), task_pool.registered_tasks(self.root, self.pm))
            self.assertFalse((self.work / "agent-workflow-request-scratch").exists())
            record = self.record("writer")
            original = record.read_bytes()
            self.reg(record)
            snapshot, = task_pool.registered_tasks(self.root, self.pm)
            self.assertEqual((str(record), self.root, "writer"),
                             (snapshot.record, snapshot.execution_root, snapshot.task["id"]))
            snapshot.task["state"] = "CANCELLED"
            self.assertEqual(original, record.read_bytes())
            self.assertEqual("READY", task_pool.registered_tasks(self.root, self.pm)[0].task["state"])

            record.write_bytes(b"broken")
            with self.assertRaisesRegex(ValueError, "已登记任务原件需要核对"):
                task_pool.registered_tasks(self.root, self.pm)
            record.write_bytes(original)
            index, = self.state.glob("projects/*/*/index.json")
            index.unlink()
            with self.assertRaisesRegex(ValueError, "missing task pool index"):
                task_pool.registered_tasks(self.root, self.pm)

    def test_new_pm_index_is_visible_only_after_initial_publication(self):
        with mock.patch.object(tempfile, "tempdir", str(self.work)):
            existing = self.record("existing")
            pending = self.record("pending")
            self.reg(existing)
            other_pm = "antigravity:another-conversation"

            def fail_during_initial_save(file, data):
                self.assertEqual(frozenset({existing}), task_pool.registered_record_paths(self.root))
                raise OSError("interrupted initial save")

            with mock.patch.object(pool_index, "save_json", side_effect=fail_during_initial_save):
                with self.assertRaisesRegex(OSError, "interrupted initial save"):
                    task_pool.register(self.root, other_pm, str(pending), self.sha(pending), None)

            self.assertEqual(frozenset({existing}), task_pool.registered_record_paths(self.root))
            task_pool.register(self.root, other_pm, str(pending), self.sha(pending), None)
            self.assertEqual(frozenset({existing, pending}), task_pool.registered_record_paths(self.root))

    def test_child_expansion_requires_its_reviewed_version_and_preserves_previous_identity(self):
        path = self.record("parent", level="Full")
        self.reg(path)
        old = self.sha(path)
        value = json.loads(path.read_bytes())
        value["tasks"].append(self.child(value["tasks"][0]))
        self.write(path, value)
        self.assertIn("explicit register", self.call(["view"])["errors"][0]["error"])
        self.assertIn("fingerprint changed", self.call(["register", "--record", str(path), "--expect-sha256", old], expect=2)["error"])
        self.assertEqual(2, self.reg(path)["task_count"])
        self.assertEqual({"parent", "part"}, {row["task_id"] for row in self.call(["status", "--query", "parent"])["tasks"]})
        value["tasks"].pop(0)
        self.write(path, value)
        self.assertIn("identity", self.reg(path, expect=2)["error"])

    def test_preparation_cancel_and_replay_check_original_pm_token_and_version(self):
        original = self.record("prepared")
        target = ["--record", str(original), "--request-id", original.stem, "--task-id", original.stem]
        sha = self.sha(original)
        claim = ["claim", *target, "--expect-sha256", sha, *self.capacity]
        prepare = [*claim, "--prepare-only"]
        pending = self.call([*prepare, "--register"])
        self.assertEqual(("prepared", False, sha), (pending["status"], pending["active"], self.sha(original)))
        self.assertEqual(pending, self.call(prepare))
        self.assertFalse({"dispatch_marker", "native_arguments", "startup_acknowledgment"} & pending.keys())
        self.call(["claim-receipt", *target], expect=2)
        creation = self.call(["host-event", "creation", *target, "--claim-sha256", sha])
        self.assertEqual("blocked", creation["status"])
        self.assertNotIn("dispatch_marker", creation)
        self.assertIn("preparation", self.call(claim, expect=2)["error"])
        self.assertEqual(0, self.call(["view", *self.capacity])["admission"]["unbound_claims"])
        token = ["--preparation-id", pending["preparation_id"]]
        resume = self.call(["resume-view"])
        row, = resume["in_flight"]
        self.assertEqual(("prepared", False, token[1], "issue_or_cancel_preparation"),
                         (row["phase"], row["active"], row["preparation_id"], row["next_action"]))
        cancel = ["cancel-preparation", *target, "--expect-sha256", sha, *token]
        self.call(cancel, pm="codex:other-parent", expect=2)
        self.call([*cancel[:-1], "a" * 64], expect=2)
        self.assertEqual("cancelled", self.call(cancel)["status"])
        self.assertEqual(sha, self.sha(original))
        self.assertEqual("admission", self.call(["resume-view", "--known-fingerprint",
                                                resume["observation_sha256"]])["in_flight"][0]["phase"])
        self.call([*claim, *token], expect=2)
        replacement = self.call(prepare)["preparation_id"]
        self.assertNotEqual(token[1], replacement)
        self.call(cancel, expect=2)
        self.call([*claim, *token], expect=2)

        changed = json.loads(original.read_bytes())
        changed["task"]["goal"] = "Updated task"
        self.write(original, changed)
        self.assertEqual("preparation_stale", self.call(["resume-view"])["in_flight"][0]["phase"])
        self.call([*cancel[:-1], replacement], expect=2)
        self.call([*claim, "--preparation-id", replacement], expect=2)
        claim[claim.index(sha)] = self.sha(original)
        self.call([*claim, "--preparation-id", replacement], expect=2)
        renewed = self.call([*claim, "--prepare-only"])
        self.assertNotEqual(replacement, renewed["preparation_id"])
        issue = [*claim, "--preparation-id", renewed["preparation_id"]]
        unavailable = list(issue)
        unavailable[unavailable.index("--host-available-subagents") + 1] = "0"
        self.assertIn("not an admitted", self.call(unavailable, expect=2)["error"])
        self.assertEqual(renewed["sha256"], self.sha(original))
        issued = self.call(issue)
        self.call(issue, expect=2)
        self.assertEqual(issued, self.call(["claim-receipt", *target]))
        receipt = self.work / "issued.json"
        self.write(receipt, issued)
        result = self.call(["release", "--receipt", str(receipt), "--outcome", "unknown", *self.capacity])
        self.assertEqual("retained", result["status"])
        self.call(["cancel-preparation", *target, "--expect-sha256", self.sha(original),
                   "--preparation-id", renewed["preparation_id"]], expect=2)
        self.assertEqual(issued, self.call(["claim-receipt", *target]))
        self.assertEqual(1, self.call(["view", *self.capacity])["admission"]["unbound_claims"])

    def test_preparation_cancel_and_issue_exclude_each_other_across_processes(self):
        original = self.record("concurrent")
        target = ["--record", str(original), "--request-id", original.stem, "--task-id", original.stem]
        sha = self.sha(original)
        version = [*target, "--expect-sha256", sha]
        pending = self.call(["claim", "--register", "--prepare-only", *version, *self.capacity])
        prepared = [*version, "--preparation-id", pending["preparation_id"]]
        actions = [["claim", *prepared, *self.capacity], ["cancel-preparation", *prepared]]
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as exe:
            replies = list(exe.map(lambda args: self.call(args, expect=None), actions))
        self.assertEqual([0, 2], sorted(reply.returncode for reply in replies), [reply.stderr for reply in replies])
        claimed = not replies[0].returncode
        self.assertEqual(claimed, self.sha(original) != sha)
        self.assertEqual(int(claimed), self.call(["view", *self.capacity])["admission"]["unbound_claims"])
        for action in actions:
            self.call(action, expect=2)
        if claimed:
            self.assertEqual(json.loads(replies[0].stdout), self.call(["claim-receipt", *target]))
        else:
            self.call(["claim-receipt", *target], expect=2)

    def test_concurrent_claim_original_sha_and_receipt_replay(self):
        first, second = self.record("a"), self.record("b", path="src/two")
        self.reg(first)
        self.reg(second)
        previous = self.sha(first)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as exe:
            replies = list(exe.map(lambda _: self.claim(first, sha=previous, expect=None), range(2)))
        self.assertEqual([0, 2], sorted(reply.returncode for reply in replies), [reply.stderr for reply in replies])
        receipt = json.loads(next(reply.stdout for reply in replies if not reply.returncode))
        result = self.call(["view", *self.capacity])["admission"]
        self.assertEqual((1, 1), (result["active_writers"], result["unbound_claims"]))
        self.assertEqual([], result["candidates"])
        self.assertIn("writer_capacity", next(row["reasons"] for row in result["waiting"] if row["record"] == str(second)))
        self.assertIn("not an admitted", self.claim(second, expect=2)["error"])
        self.assertIn("fingerprint changed", self.claim(first, sha=previous, expect=2)["error"])
        file = self.work / "receipt.json"
        self.write(file, receipt)
        cmd = ["release", "--receipt", str(file), *self.capacity, "--outcome"]
        self.assertEqual("retained", self.call([*cmd, "unknown"])["status"])
        self.assertEqual("released", self.call([*cmd, "definitely_not_created"])["status"])
        current = self.claim(first)
        self.assertNotEqual(receipt["previous_sha256"], current["previous_sha256"])
        self.assertIn("release requires", self.call([*cmd, "definitely_not_created"], expect=2)["error"])

    def withdraw(self, path, ident):
        patch = json.dumps({"tasks": {ident: {"withdraw": {"reason": "用户撤回该项"}}}})
        result = subprocess.run([sys.executable, "-B", str(PACK / "lib/task_graph_cli.py"), "update",
                                 "--input", str(path), "--root", str(self.root), "--patch", "-",
                                 "--expect-sha256", self.sha(path)], input=patch, capture_output=True,
                                cwd=self.root, env=self.env, text=True, check=False)
        self.assertEqual(0, result.returncode, result.stderr)

    def rejected_update(self, path, operation):
        # 特意直接走公开 CLI，以当前真实摘要提交完整补丁，排除参数错误或过期 CAS 造成的假阴性。
        before = path.read_bytes()
        result = subprocess.run([sys.executable, "-B", str(PACK / "lib/task_graph_cli.py"), "update",
                                 "--input", str(path), "--root", str(self.root), "--patch", "-",
                                 "--expect-sha256", self.sha(path)], cwd=self.root, env=self.env,
                                input=json.dumps({"tasks": {path.stem: operation}}), capture_output=True, text=True)
        self.assertEqual(2, result.returncode, result.stdout + result.stderr)
        self.assertEqual(before, path.read_bytes())
        return json.loads(result.stderr)["error"]

    def test_shared_solution_retains_required_member_until_its_peer_finishes(self):
        from lib.harness.task_graph.solution_confirmation import bind_decisions, decision_gates
        first = self.record("a", request="orders")
        second = self.record("b", request="orders", path="src/two")
        for path in (first, second):
            value = json.loads(path.read_bytes())
            task = value["task"]
            task["solution_decisions"] = [{"id": "route", "content": "按原渠道退回"}]
            bind_decisions(task)
            value["approved_gates"].extend(decision_gates(task).values())
            self.write(path, value)
            self.reg(path)
        receipt = self.work / "claim-receipt.json"
        release = ["release", "--receipt", str(receipt), *self.capacity, "--outcome", "definitely_not_created"]
        for path in (first, second):
            self.write(receipt, self.claim(path, request="orders"))
            self.withdraw(path, path.stem)
            self.assertEqual("WITHDRAWN", self.call(release)["state"])
            if path == first:
                self.assertIn("shared solution", self.call(["archive", "--record", str(first),
                                                           "--expect-sha256", self.sha(first)], expect=2)["error"])
        for path in (first, second):
            self.assertEqual("archived", self.call(["archive", "--record", str(path),
                                                    "--expect-sha256", self.sha(path)])["status"])

    def test_unbound_withdraw_uses_original_claim_even_after_sibling_progress(self):
        item = self.record("job", level="Full")
        value = json.loads(item.read_bytes())
        value["tasks"].append(self.child(value["tasks"][0]))
        self.write(item, value)
        self.reg(item)
        receipt = self.claim(item)
        # 兄弟任务先撤回，原图整体 SHA 已变；目标原领取的回执仍要归属到具体任务。
        for ident in ("part", "job"):
            self.withdraw(item, ident)
        rows = {row["task_id"]: row for row in self.call(["status", "--query", "job"])["tasks"]}
        self.assertEqual(("STOP_REQUESTED", True), (rows["job"]["state"], rows["job"]["active"]))
        self.assertEqual("WITHDRAWN", rows["part"]["state"])
        file = self.work / "receipt.json"
        self.write(file, receipt)
        cmd = ["release", "--receipt", str(file), *self.capacity, "--outcome"]
        self.assertEqual("retained", self.call([*cmd, "unknown"])["status"])
        self.assertEqual("WITHDRAWN", self.call([*cmd, "definitely_not_created"])["state"])
        self.assertEqual("archived", self.call(["archive", "--record", str(item), "--expect-sha256", self.sha(item)])["status"])

    def test_antigravity_binds_only_its_current_native_creation(self):
        parent, child, other = (str(uuid4()) for _ in range(3))
        self.pm = "antigravity:" + parent
        path = self.record("review")
        qa = json.loads(path.read_bytes())
        qa["task"].update(task_type="qa", role="xy-qa")
        self.write(path, qa)
        self.reg(path)
        old = self.claim(path)
        receipt_path = self.work / "claim.json"
        self.write(receipt_path, old)
        self.call(["release", "--receipt", str(receipt_path), "--outcome", "definitely_not_created", *self.capacity])
        current = self.claim(path)
        marker = current["dispatch_marker"]
        self.assertNotEqual(old["dispatch_marker"], marker)
        self.assertRegex(marker, r"^XY-WORKFLOW-CLAIM [0-9a-f]{64}$")
        claimed = path.read_bytes()
        exported = self.work / "review-handoff.json"
        def export(source, expected):
            return subprocess.run([sys.executable, "-B", str(PACK / "lib/task_graph_cli.py"), "task",
                                   "--root", str(self.root), "--input", str(source), "--output", str(exported),
                                   "--expect-sha256", expected], capture_output=True, text=True, env=self.env)
        result = export(path, "missing")
        self.assertEqual(0, result.returncode, result.stderr)
        # 发布旧格式的交接副本不能帮助人工绑定。之后真正的绑定却仍可刷新这一
        # 输出文件；原生 ID 是领取后才出现，不应破坏原先交接包的 CAS 覆盖约定。
        unproven = self.work / "historical.json"
        historical = json.loads(exported.read_bytes())
        historical["task"]["agent_ref"] = {"host": "antigravity", "agent_id": "xy-qa"}
        self.write(unproven, historical)
        unbound_sha = self.sha(exported)
        denied = export(unproven, unbound_sha)
        self.assertEqual(2, denied.returncode, denied.stdout)
        self.assertIn("AGY first binding", denied.stderr)
        self.assertEqual(unbound_sha, self.sha(exported))
        # 只在本测试进程替换系统日志定位。生产 CLI 无可指定日志路径或验证结果的选项；
        # 登记、两次领取、释放、原件发布和 CAS 都经过与正常入口相同的实际逻辑。
        brain = self.work / "cli-brain"
        relative = Path(".system_generated/logs/transcript.jsonl")
        log = brain / parent / relative
        log.parent.mkdir(parents=True)
        self.enterContext(mock.patch.object(antigravity_dispatch, "_brain_roots", return_value=(self.work / "app-brain", brain)))
        self.enterContext(mock.patch.object(tempfile, "tempdir", str(self.work)))

        def bind(ident=child, receipt=current):
            from lib.hosts.factory import dispatch_policy
            return task_pool.bind(self.root, self.pm, receipt, {"host": "antigravity", "agent_id": ident},
                                  policy=dispatch_policy(self.pm, reference_host="antigravity"))

        def invocation(text, name="invoke_subagent", selector="xy-qa"):
            return {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
                    "tool_calls": [{"name": name, "args": {"Prompt": json.dumps(text), "TypeName": json.dumps(selector),
                                                           "Role": json.dumps("xy-qa")}}]}

        native = {"conversationId": child, "logAbsoluteUri": (brain / child / relative).as_uri(),
                  "workspaceUris": [self.root.as_uri()]}
        def response(payload=native):
            return {"step_index": 2, "source": "MODEL", "type": "GENERIC", "status": "DONE",
                    "content": ("Created At: 2026-11-20T17:22:32+08:00\nCompleted At: 2026-11-20T17:22:32+08:00\n"
                                "Created the following subagent:\n" + json.dumps(payload, indent=2)
                                + "\nThe subagent will send you a message when it has completed its task or requires "
                                "guidance. There is no need to poll for its response.")}

        def transcript(events, target=log):
            target.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")

        from lib.hosts.antigravity_pool import handoff

        handoff_result = handoff(self.root, self.pm, current)
        canonical = handoff_result["prompt"]
        location = Path(canonical.splitlines()[2].removeprefix("Path: "))
        pack_body = location.read_bytes()
        self.assertEqual("SHA-256: " + digest(pack_body), canonical.splitlines()[3])
        self.assertEqual("xy-qa", json.loads(pack_body)["task"]["role"])
        self.assertEqual(handoff_result, handoff(self.root, self.pm, current))
        creation = invocation(canonical)
        valid = [creation, response()]
        role_source = (PACK / "roles/xy-qa.md").read_text(encoding="utf-8")
        role_prompt = canonical + "\n\n" + role_source.strip("\n")
        # 真 UUID、同父其它领取或其它父会话中的真事件均不够。聊天、命令输出、
        # 已失败或不相邻的调用也不能借相同字符串生成一条成功绑定。
        other_log = brain / other / relative
        other_log.parent.mkdir(parents=True)
        transcript(valid, other_log)
        for label, events in {
                "other parent": [],
                "previous claim": [invocation(old["dispatch_marker"]), response()],
                "two markers": [invocation(old["dispatch_marker"] + "\n" + marker), response()],
                "different pack path": [invocation(canonical.replace(str(location), str(location) + ".other")), response()],
                "different pack digest": [invocation(canonical.replace(digest(pack_body), "0" * 64)), response()],
                "unexpected instructions": [invocation(canonical + "\nImplement another task."), response()],
                "quoted marker": [invocation("引用 " + marker), response()],
                "user message": [{**creation, "source": "USER_EXPLICIT"}, response()],
                "response in chat": [creation, {**response(), "type": "PLANNER_RESPONSE"}],
                "command output": [invocation(marker, "run_command"), response()],
                "wrong named role": [invocation(role_prompt, selector="xy-backend"), response()],
                "only role label": [invocation(marker, selector="research"), response()],
                "incomplete role": [invocation(role_prompt[:-160], selector="research"), response()],
                "unknown generic alias": [invocation(role_prompt, selector="reviewer"), response()],
                "interrupted": [creation, {**response(), "step_index": 3}],
                "parallel calls": [{**creation, "tool_calls": creation["tool_calls"] * 2}, response()],
                "failed creation": [creation, {**response(), "status": "ERROR"}],
                "wrong workspace": [creation, response({**native, "workspaceUris": [self.work.as_uri()]})],
                "wrong transcript URI": [creation, response({**native, "logAbsoluteUri": other_log.as_uri()})],
        }.items():
            with self.subTest(case=label):
                transcript(events)
                with self.assertRaisesRegex(ValueError, "no matching native"):
                    bind()
                self.assertEqual(claimed, path.read_bytes())
                if label == "wrong named role":
                    self.assertIn("native-bound Reviewer", self.rejected_update(path, {"set": {"state": "QA_PASSED"}}))
        # 通用入口必须在同一创建调用实际交付属于当前版本的完整角色，且保留相同领取与工作区。
        transcript([invocation(role_prompt, selector="research"), response()])
        antigravity_dispatch.verify_creation(parent, child, self.root, marker, "xy-qa",
                                                 expected_prompt=lambda: canonical)
        transcript(valid)
        # 复现 1.5.13 的真实双日志形状。长 Prompt 会被短日志裁切；完整日志携带
        # 原始字符串，子 URI 仍指短日志。命名角色和完整正文交接都必须能首绑。
        full_log = log.with_name("transcript_full.jsonl")
        for selector, prompt in (("xy-qa", canonical), ("research", role_prompt)):
            short_call = {**invocation(prompt[:64]), "truncated_fields": ["tool_calls"]}
            transcript([short_call, response()])
            full_call = {**creation, "tool_calls": [
                {"name": "invoke_subagent", "args": {"Prompt": prompt, "TypeName": selector}},
            ]}
            transcript([full_call, response()], full_log)
            antigravity_dispatch.verify_creation(parent, child, self.root, marker, "xy-qa",
                                                 expected_prompt=lambda: canonical)
        # 完整日志存在而格式不对或证据不符时，不允许改用恰好匹配的短日志。
        transcript(valid)
        for full_events in ([], valid, [full_call, response({**native, "workspaceUris": []})],
                            [{**full_call, "truncated_fields": ["tool_calls"]}, response()]):
            transcript(full_events, full_log)
            with self.assertRaisesRegex(ValueError, "no matching native"):
                bind()
        # 结果中的可见回执仍可解析，但不能把自报截断、路径分段截断或畸形标记
        # 当作完整证据。短日志完全匹配也不能替代已存在的完整日志。
        for fields in (["content"], ["content.payload"], "content", None, [False], [" content"]):
            with self.subTest(receipt_truncated_fields=fields):
                transcript([full_call, {**response(), "truncated_fields": fields}], full_log)
                with self.assertRaisesRegex(ValueError, "no matching native"):
                    bind()
                self.assertEqual(claimed, path.read_bytes())
        full_log.unlink()
        full_log.symlink_to(log)
        with self.assertRaisesRegex(ValueError, "cannot verify"):
            bind()
        full_log.unlink()
        transcript([{**creation, "truncated_fields": ["tool_calls"]}, response()])
        with self.assertRaisesRegex(ValueError, "no matching native"):
            bind()
        transcript([creation, {**response(), "truncated_fields": ["content"]}])
        with self.assertRaisesRegex(ValueError, "no matching native"):
            bind()
        transcript(valid)
        for ident in ("xy-qa", parent, other):
            with self.subTest(agent=ident), self.assertRaises(ValueError):
                bind(ident)
        with self.assertRaisesRegex(ValueError, "original claim"):
            bind(receipt=old)
        with self.assertRaisesRegex(ValueError, "dispatch marker"):
            bind(receipt={**current, "dispatch_marker": old["dispatch_marker"]})
        # 已生成提示的引用移位或被换掉时不能绑定。已明确未派发时可重走 handoff
        # 恢复缺失文件的相同内容，既有冲突、硬链接和符号链接不能被覆盖。
        moved = location.with_suffix(".moved.json")
        location.rename(moved)
        with self.assertRaisesRegex(ValueError, "referenced task pack is missing"):
            bind()
        self.assertEqual(handoff_result, handoff(self.root, self.pm, current))
        self.assertEqual(pack_body, location.read_bytes())
        location.write_bytes(pack_body + b"\n")
        with self.assertRaisesRegex(ValueError, "SHA-256 differs"):
            handoff(self.root, self.pm, current)
        with self.assertRaisesRegex(ValueError, "SHA-256 differs"):
            bind()
        self.assertEqual(pack_body + b"\n", location.read_bytes())
        location.unlink()
        location.symlink_to(moved)
        with self.assertRaisesRegex(ValueError, "cannot safely read"):
            bind()
        location.unlink()
        os.link(moved, location)
        with self.assertRaisesRegex(ValueError, "cannot safely read"):
            bind()
        location.unlink()
        self.assertEqual(handoff_result, handoff(self.root, self.pm, current))
        self.assertEqual(claimed, path.read_bytes())
        result = bind()
        self.assertEqual({"host": "antigravity", "agent_id": child}, result["agent_ref"])
        self.assertEqual(result["agent_ref"], json.loads(path.read_bytes())["task"]["agent_ref"])
        refreshed = export(path, unbound_sha)
        self.assertEqual(0, refreshed.returncode, refreshed.stderr)
        self.assertEqual(result["agent_ref"], json.loads(exported.read_bytes())["task"]["agent_ref"])
        log.unlink()
        location.unlink()
        self.assertEqual(result, bind())

        # 原件里缺失引用或含旧内联格式，不能以原生日志或同名子会话补回领取依据。
        legacy = json.loads(claimed)
        claim = legacy["task"]["antigravity_claim"]
        fields = {key: claim[key] for key in ("parent", "nonce")}
        for retired in (fields, {**fields, "prompt_format": "task-pack-v1"}):
            legacy["task"]["antigravity_claim"] = retired
            self.write(path, legacy)
            before = path.read_bytes()
            view = self.call(["view"])
            self.assertIn("unsupported AGY claim prompt format", view["errors"][0]["error"])
            with self.assertRaises(ValueError):
                bind()
            self.assertEqual(before, path.read_bytes())

    def test_antigravity_app_display_update_acks_must_precede_the_creation_receipt(self):
        parent, child = (str(uuid4()) for _ in range(2))
        app, cli = self.work / "app-brain", self.work / "cli-brain"
        self.enterContext(mock.patch.object(antigravity_dispatch, "_brain_roots", return_value=(app, cli)))
        relative = Path(".system_generated/logs/transcript.jsonl")
        log = app / parent / relative
        full = log.with_name("transcript_full.jsonl")
        marker = "XY-WORKFLOW-CLAIM " + "1" * 64
        steps = {"name": "update_steps", "args": {"steps": [{"status": "in_progress", "title": "派发原型设计师"}]}}
        focus = {"name": "update_focus", "args": {"focus": "派发原型设计师"}}
        prompt = antigravity_dispatch._reference_prompt(marker, self.root / "pack.json", "a" * 64, project=Path("."))
        create = {"name": "invoke_subagent", "args": {"Prompt": prompt, "TypeName": "xy-uiux"}}
        native = {"source": "MODEL", "status": "DONE"}
        request = {**native, "step_index": 84, "type": "PLANNER_RESPONSE", "tool_calls": [steps, create]}
        timestamps = "Created At: 2026-11-23T10:57:46+08:00\nCompleted At: 2026-11-23T10:57:48+08:00\n" * 2
        ack = {**native, "step_index": 85, "type": "GENERIC", "content": timestamps + "OK"}
        payload = {"conversationId": child, "logAbsoluteUri": (app / child / relative).as_uri(),
                   "workspaceUris": [self.root.as_uri()]}
        receipt = {**ack, "step_index": 86, "content": timestamps + "Created the following subagent:\n" + json.dumps(payload)
                   + "\nThe subagent will send you a message when it has completed its task or requires guidance. "
                     "There is no need to poll for its response."}
        batch = {**request, "tool_calls": [steps, focus, create]}
        focus_first = {**request, "tool_calls": [focus, steps, create]}
        focus_ack = {**ack, "step_index": 86}
        batch_receipt = {**receipt, "step_index": 87}

        def write(target, *events):
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")

        def verify():
            antigravity_dispatch.verify_creation(parent, child, self.root, marker, "xy-uiux", expected_prompt=lambda: prompt)

        def short_request(event):
            return {**event, "tool_calls": [
                {**call, "args": {key: json.dumps(value) for key, value in call["args"].items()}}
                for call in event["tool_calls"]
            ]}

        short = short_request(request)
        write(log, short, ack, receipt)
        verify()
        write(log, short_request(batch), ack, focus_ack, batch_receipt)
        verify()
        write(log, short_request(focus_first), ack, focus_ack, batch_receipt)
        verify()
        write(full, request, ack, receipt)
        verify()
        # 实际 App 原型派发批次有两次界面更新，各自确认后才消费子会话回执。
        write(full, batch, ack, focus_ack, batch_receipt)
        verify()
        write(full, focus_first, ack, focus_ack, batch_receipt)
        verify()
        for label, calls in {
                "marker only": [steps, {**create, "args": {**create["args"], "Prompt": marker}}],
                "different sibling tool": [{**steps, "name": "update_focus"}, create],
                "creation first": [create, steps],
                "multiple creations": [steps, create, create],
                "missing step field": [{**steps, "args": {"steps": [{"status": "done"}]}}, create],
                "wrong full encoding": short["tool_calls"],
        }.items():
            with self.subTest(case=label):
                write(full, {**request, "tool_calls": calls}, ack, receipt)
                with self.assertRaisesRegex(ValueError, "no matching native"):
                    verify()
        for label, calls in {
                "different focus tool": [steps, {**focus, "name": "run_command"}, create],
                "focus has extra args": [steps, {**focus, "args": {**focus["args"], "path": "src/one"}}, create],
                "repeated focus": [focus, focus, create],
                "repeated steps": [steps, steps, create],
                "focus batch has multiple creations": [steps, focus, create, create],
                "wrong encoding for batch": short_request(batch)["tool_calls"],
        }.items():
            with self.subTest(case=label):
                write(full, {**batch, "tool_calls": calls}, ack, focus_ack, batch_receipt)
                with self.assertRaisesRegex(ValueError, "no matching native"):
                    verify()
        for invalid_focus in (None, 1, " ", "有效\n非法", "x" * 513):
            with self.subTest(invalid_focus=invalid_focus):
                bad_focus = {**focus, "args": {"focus": invalid_focus}}
                write(full, {**batch, "tool_calls": [steps, bad_focus, create]}, ack, focus_ack, batch_receipt)
                with self.assertRaisesRegex(ValueError, "no matching native"):
                    verify()
        # App 2.36 的单焦点更新也可派发，必须有唯一相邻的成功确认。
        focus_only = {**request, "tool_calls": [focus, create]}
        write(full, focus_only, ack, receipt)
        verify()
        write(full, focus_only, {**ack, "status": "ERROR"}, receipt)
        with self.assertRaisesRegex(ValueError, "no matching native"):
            verify()
        for label, events in {
                "omitted focus acknowledgement": [batch, ack, receipt],
                "failed focus acknowledgement": [batch, ack, {**focus_ack, "status": "ERROR"}, batch_receipt],
                "foreign focus acknowledgement": [batch, ack, {**focus_ack, "source": "SYSTEM"}, batch_receipt],
                "truncated focus acknowledgement": [batch, ack, {**focus_ack, "truncated_fields": ["content"]}, batch_receipt],
                "unexpected call before second acknowledgement": [batch, ack, {**batch, "step_index": 86,
                                                               "tool_calls": [{"name": "run_command", "args": {}}]},
                                                               {**focus_ack, "step_index": 87},
                                                               {**batch_receipt, "step_index": 88}],
        }.items():
            with self.subTest(case=label):
                write(full, *events)
                with self.assertRaisesRegex(ValueError, "no matching native"):
                    verify()
        for label, events in {
                "truncated request": [{**request, "truncated_fields": ["tool_calls.0.args.steps"]}, ack, receipt],
                "omitted acknowledgement": [request, {**receipt, "step_index": 85}],
                "reversed results": [request, {**receipt, "step_index": 85}, {**ack, "step_index": 86}],
                "unwrapped acknowledgement": [request, {**ack, "content": "OK"}, receipt],
                "failed acknowledgement": [request, {**ack, "status": "ERROR"}, receipt],
                "chat acknowledgement": [request, {**ack, "type": "PLANNER_RESPONSE"}, receipt],
                "foreign acknowledgement": [request, {**ack, "source": "USER_EXPLICIT"}, receipt],
                "truncated acknowledgement": [request, {**ack, "truncated_fields": ["content"]}, receipt],
                "interleaved action": [request, ack, {**ack, "step_index": 86}, {**receipt, "step_index": 87}],
                "receipt index gap": [request, ack, {**receipt, "step_index": 87}],
        }.items():
            with self.subTest(case=label):
                write(full, *events)
                with self.assertRaisesRegex(ValueError, "no matching native"):
                    verify()
        full.unlink()
        write(log, request, ack, receipt)
        with self.assertRaisesRegex(ValueError, "no matching native"):
            verify()
        log.unlink()
        cli_batch_receipt = {**batch_receipt, "content": batch_receipt["content"].replace(str(app), str(cli))}
        write(cli / parent / full.relative_to(app / parent), batch, ack, focus_ack, cli_batch_receipt)
        with self.assertRaisesRegex(ValueError, "no matching native"):
            verify()
        cli_receipt = {**receipt, "content": receipt["content"].replace(str(app), str(cli))}
        write(cli / parent / full.relative_to(app / parent), request, ack, cli_receipt)
        with self.assertRaisesRegex(ValueError, "no matching native"):
            verify()

    def test_antigravity_only_pool_can_release_or_confirm_uncreated(self):
        self.pm = "antigravity:" + str(uuid4())
        path = self.record("waiting")
        self.reg(path)
        receipt_path = self.work / "receipt.json"
        for stopping in (False, True):
            with self.subTest(stopping=stopping):
                receipt = self.claim(path)
                self.write(receipt_path, receipt)
                operation = {"previous_sha256": receipt["previous_sha256"], "outcome": "definitely_not_created"}
                if stopping:
                    self.withdraw(path, path.stem)
                    direct = {"confirm_uncreated": operation}
                else:
                    direct = {"release_claim": {**operation, "prior_state": receipt["prior_state"]}}
                self.assertIn("current PM task pool", self.rejected_update(path, direct))
                cmd = ["release", "--receipt", str(receipt_path), *self.capacity, "--outcome"]
                self.assertEqual("retained", self.call([*cmd, "unknown"])["status"])
                self.assertEqual("WITHDRAWN" if stopping else receipt["prior_state"],
                                 self.call([*cmd, "definitely_not_created"])["state"])

    @unittest.skipUnless(getattr(os, "O_NOFOLLOW_ANY", 0), "系统未提供全路径禁链打开")
    def test_sandbox_scratch_needs_only_target_read_permission_and_rejects_symlink_ancestor(self):
        base = self.work / "native-temp/inner/pool/project"
        base.parent.parent.mkdir(parents=True)
        original_open = os.open
        def sandbox_open(path, flags, *, dir_fd=None):
            # 模拟宿主只允许读取当前临时根：上级可以穿越，但不能单独将其打开为可读目录。
            if dir_fd is None and Path(path) in base.parent.parent.parents:
                raise PermissionError(path)
            return original_open(path, flags, dir_fd=dir_fd)
        with mock.patch.object(os, "open", side_effect=sandbox_open):
            with task_graph_records._scratch_base_directory(base, create=True) as descriptor:
                self.assertEqual(base.stat().st_ino, os.fstat(descriptor).st_ino)
        alias = self.work / "borrowed-temp"
        alias.symlink_to(self.work / "native-temp", target_is_directory=True)
        with self.assertRaises(OSError), task_graph_records._scratch_base_directory(alias / "inner/pool/project"):
            self.fail("系统临时根的祖先软链必须在取得目录描述符之前被拒绝")
