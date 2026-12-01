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
from time import monotonic
import unittest
from unittest import mock
from uuid import uuid4

from lib import task_graph_records, task_pool
from lib.hosts import antigravity_dispatch
from lib.task_closeout import claude_hook_projection
from lib.task_graph_cli import export_task_pack
from lib.task_graph_records import digest
from tests.workflow.task_graph.test_task_graph_records import graph


PACK = Path(__file__).resolve().parents[3]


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
        self.enterContext(mock.patch.dict(os.environ, {"AWF_TASK_POOL_STATE_HOME": str(self.state)}))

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
            source.pop("qa_checkpoint", None)
            source.pop("qa_checkpoint_fingerprint", None)
        dest = self.work / (name + ".json")  # 原记录可在项目之外的明确位置。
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

    def graph_call(self, *args, code=0, patch=None):
        result = subprocess.run(
            [sys.executable, "-B", str(PACK / "lib/task_graph_cli.py"), *args, "--root", str(self.root)],
            cwd=self.root, env=self.env, capture_output=True, text=True, check=False,
            input=json.dumps(patch) if patch is not None else None,
        )
        self.assertEqual(code, result.returncode, result.stderr or result.stdout)
        return json.loads(result.stdout if code == 0 else result.stderr)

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
        peer_dir = self.work / "peer"
        peer_dir.mkdir()
        peer_record = self.record("peer")
        peer = peer_dir / peer_record.name
        peer_record.rename(peer)
        self.call(["register", "--record", str(peer), "--expect-sha256", self.sha(peer)], pm="codex:other")
        untouched = peer.read_bytes()
        newcomer_dir = self.work / "newcomer"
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
        from lib.task_closeout import keep_scratch, relative_under, verify_evidence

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
        from lib.foundation_qa import current_request_receipt
        from tests.workflow.qa.test_foundation_qa import FoundationQATest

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

        _, _, references = fixture.evidence(source, "recover-qa")
        receipt_slot = Path(self.graph_call("scratch", "--request-id", "recover-qa")["scratch_dir"])
        for ref in references.values():
            prior = Path(ref["path"])
            ref["path"] = str(prior.rename(receipt_slot / prior.name))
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
        from lib.foundation_qa import current_request_receipt
        from lib.solution_confirmation import bind_decisions, decision_gates
        from tests.workflow.qa.test_foundation_qa import FoundationQATest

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
        from tests.workflow.qa.test_foundation_qa import FoundationQATest

        fixture = FoundationQATest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.root = fixture.root
        (self.root / "project.yaml").write_bytes((PACK / "project.yaml").read_bytes())
        name = "docs/plans/payout.md"
        plan = self.root / name
        plan.parent.mkdir()
        sql = self.root / "docs/payout.sql"
        sql.write_bytes(b"first release")
        old_sha = self.sha(sql)
        proof = self.root / "docs/proof.md"
        proof.write_text("[SQL](payout.sql)\n")
        links = "[清单][ledger] [SQL](../payout.sql) SHA256="
        old_line = "- 验收证据: " + links + old_sha
        original = ((PACK / "templates/docs/PLAN.md").read_text().replace("已验收版本: `none`", "已验收版本: `v1`")
                    + "\n其它导航也会引用[清单][ledger]和[SQL](../payout.sql)。\n"
                    + "\n## 批准依据与必要证据\n\n- 批准依据: 上轮批准\n" + old_line + "\n\n[ledger]: ../proof.md\n")
        plan.write_text(original)
        saved = self.work / "reviewed.md"
        saved.write_bytes(plan.read_bytes())
        graph = fixture.freeze(fixture.ordinary_source())
        active = fixture.start(fixture.update(graph, "qa", {"freeze_qa_scope": {
            "scope_ref": graph["tasks"][2]["qa_scope_ref"], "projection_paths": [name]}}))
        _, _, refs = fixture.evidence(active, "current")
        accepted = fixture.update(active, "qa", {"accept_request": refs})
        record = self.work / "registered.json"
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
        proof.write_text("[SQL](payout.sql)\n")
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
        self.write(receipt, self.call(replay))
        self.assertEqual(latest, self.call(replay))
        bound = self.call(["bind", "--receipt", str(receipt), "--host", "codex", "--agent-id", "native-fixture"])
        update = ("update", "--input", str(original), "--patch", "-", "--expect-sha256")
        patch = {"tasks": {request: {"set": {"state": "BUILD_VERIFIED"}}}}
        self.assertIn("fingerprint", self.graph_call(*update, latest["claimed_sha256"], code=2, patch=patch)["error"])
        complete = self.graph_call(*update, bound["sha256"], patch=patch)
        self.assertEqual(complete["sha256"], self.sha(durable))
        self.assertFalse(original.exists())
        self.assertEqual("claimed", self.claim(next_record)["status"])

    def legacy_empty_slot(self, pm="codex:previous", *, old=True):
        scratch = self.graph_call("scratch", "--request-id", "legacy-operations")
        slot = Path(scratch["project_scratch_root"]) / "task-pools" / digest(pm.encode())
        slot.parent.mkdir(mode=0o700, exist_ok=True)
        slot.mkdir(mode=0o700)
        if old:
            os.utime(slot, (1, 1))
        return slot

    def test_legacy_empty_slot_can_be_isolated_and_restored_without_changing_registered_records(self):
        registered = self.record("durable")
        self.reg(registered)
        slot = self.legacy_empty_slot()
        node = slot.stat().st_ino
        recover = ["recover", "--legacy-empty-slot", slot.name]
        preview = [*recover, "--legacy-empty-preview"]
        with mock.patch.object(tempfile, "tempdir", str(self.work)):
            with self.assertRaisesRegex(task_pool.MissingPoolIndex, "--legacy-empty-preview"):
                task_pool.registered_record_paths(self.root)
            observation = self.call(preview)
            self.assertEqual("preview", observation["status"])
            quarantine = Path(observation["target"])
            self.assertTrue(slot.is_dir())
            self.assertFalse(quarantine.parent.exists())
            confirm = [*recover, "--legacy-empty-confirm", observation["preview_sha256"]]
            denied = self.call(confirm, pm="codex:other-observer", expect=2)
            self.assertIn("preview changed", denied["error"])
            self.assertEqual("isolated", self.call(confirm)["status"])
            self.assertFalse(slot.exists())
            self.assertEqual(node, quarantine.stat().st_ino)
            self.assertEqual([], list(quarantine.iterdir()))
            self.assertEqual(frozenset({registered}), task_pool.registered_record_paths(self.root))
            self.assertTrue(registered.is_file())
            reverse = self.call([*preview, "--restore"])
            self.assertEqual("restored", self.call(
                [*recover, "--legacy-empty-confirm", reverse["preview_sha256"], "--restore"])["status"])
            self.assertFalse(quarantine.exists())
            self.assertEqual(node, slot.stat().st_ino)
            with self.assertRaises(task_pool.MissingPoolIndex):
                task_pool.registered_record_paths(self.root)

    def test_legacy_empty_slot_preview_rejects_uncertain_slots(self):
        from lib.platform_fs import directory_lock

        durable = self.record("current")
        self.reg(durable)
        occupied = self.legacy_empty_slot()
        evidence = occupied / "audit.log"
        evidence.write_text("retained evidence")
        recent = self.legacy_empty_slot("codex:recent", old=False)
        duplicate = self.legacy_empty_slot(self.pm)
        locked = self.legacy_empty_slot("codex:busy")
        linked = occupied.parent / digest(b"codex:linked")
        linked.symlink_to(locked, target_is_directory=True)
        invalid = occupied.parent / digest(b"codex:incorrect").upper()
        absent = occupied.parent / digest(b"codex:missing")
        with directory_lock(locked, "pm-task-pool"):
            for slot, message in ((occupied, "contains an index or other evidence"), (recent, "last five minutes"),
                                  (duplicate, "durable task pool slot already exists"), (locked, "unavailable"),
                                  (linked, None), (invalid, "one lowercase SHA-256"),
                                  (absent, "does not exist at its exact locator")):
                with self.subTest(slot=slot.name):
                    error = self.call(["recover", "--legacy-empty-slot", slot.name, "--legacy-empty-preview"],
                                      expect=2)["error"]
                    if message is not None:
                        self.assertIn(message, error)
        self.assertEqual("retained evidence", evidence.read_text())
        self.assertTrue(linked.is_symlink())
        self.assertTrue(recent.is_dir())
        self.assertTrue(duplicate.is_dir())
        self.assertTrue(locked.is_dir())

    def test_legacy_empty_slot_confirmation_rechecks_inode_contents_and_project_lock(self):
        from lib.platform_fs import directory_lock

        slot = self.legacy_empty_slot()
        recover = ["recover", "--legacy-empty-slot", slot.name]
        preview = [*recover, "--legacy-empty-preview"]
        observation = self.call(preview)
        confirm = [*recover, "--legacy-empty-confirm", observation["preview_sha256"]]
        with directory_lock(self.root, "project-task-pool-inventory"):
            self.assertIn("unavailable", self.call(confirm, expect=2)["error"])
        (slot / "index.json").write_text("{}")
        self.assertIn("contains an index or other evidence", self.call(confirm, expect=2)["error"])
        self.assertEqual("{}", (slot / "index.json").read_text())
        (slot / "index.json").unlink()
        slot.rename(self.work / "retained-slot")
        slot.mkdir(mode=0o700)
        os.utime(slot, (1, 1))
        self.assertIn("preview changed", self.call(confirm, expect=2)["error"])
        self.assertTrue(slot.is_dir())
        self.assertFalse(Path(observation["target"]).parent.exists())

    def test_legacy_partial_recovery_keeps_unknown_occupancy_and_is_repeatable(self):
        from lib.hosts.handoff import project_scratch_base

        request = "old-running"
        scratch = self.graph_call("scratch", "--request-id", request)
        original = Path(scratch["scratch_dir"]) / (request + ".json")
        self.record(request, state="RUNNING").rename(original)
        peer = Path(scratch["scratch_dir"]) / "peer.json"
        self.record("peer", path="src/two").rename(peer)
        source, peer_body = original.read_bytes(), peer.read_bytes()
        with mock.patch.object(tempfile, "tempdir", str(self.work)):
            legacy = project_scratch_base(self.root) / "task-pools"
            key = digest(self.pm.encode())
            index = legacy / key / "index.json"
            legacy.mkdir(mode=0o700)
            index.parent.mkdir(mode=0o700)
            entries = {str(path): {**task_pool._snapshot(self.root, str(path)).binding, "title": None}
                       for path in (original, peer)}
            task_pool._save(index, {**task_pool._index_scope(self.root, key), "records": entries})
        index_body = index.read_bytes()
        peer.unlink()
        interrupted = self.call(["recover"])
        self.assertEqual(("blocked", 2), (interrupted["status"], interrupted["registered_records"]))
        self.assertEqual([str(peer)], [row["record"] for row in interrupted["errors"]])
        self.assertIsNone(self.call(["view", *self.capacity])["admission"])
        self.assertEqual(index_body, index.read_bytes())
        self.assertEqual(source, original.read_bytes())
        peer.write_bytes(peer_body)
        first = self.call(["recover"])
        self.assertEqual("recovered", first["status"])
        self.assertEqual(first, self.call(["recover"]))
        self.assertEqual(peer_body, peer.read_bytes())
        self.assertEqual(index_body, index.read_bytes())
        for path in (original, peer):
            path.unlink()
        index.unlink()
        view = self.call(["view", *self.capacity])
        self.assertEqual(([], 2, 1), (view["errors"], view["registered_records"], view["admission"]["active_writers"]))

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
        receipt = self.work / "case-claim.json"
        self.write(receipt, claim)
        bound = self.call(["bind", "--receipt", str(receipt), "--host", "codex", "--agent-id", "case-fixture"])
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

    def test_late_legacy_overlap_preserves_both_inventories_and_blocks_admission(self):
        from lib.hosts.handoff import project_scratch_base

        current = self.record("durable")
        self.reg(current)
        other = self.record("legacy-active", state="RUNNING", path="src/two")
        self.graph_call("scratch", "--request-id", "legacy-overlap")
        with mock.patch.object(tempfile, "tempdir", str(self.work)):
            legacy = project_scratch_base(self.root) / "task-pools"
            key = digest(self.pm.encode())
            index = legacy / key / "index.json"
            index.parent.mkdir(mode=0o700, parents=True)
            entry = {**task_pool._snapshot(self.root, str(other)).binding, "title": None}
            task_pool._save(index, {**task_pool._index_scope(self.root, key), "records": {str(other): entry}})
        original_index = index.read_bytes()
        for command in (["view", *self.capacity], ["recover"]):
            result = self.call(command, expect=2)
            self.assertIn("unexpected legacy pool overlap", result["error"])
        result = self.claim(current, expect=2)
        self.assertIn("unexpected legacy pool overlap", result["error"])
        result = self.graph_call("cleanup-scratch", "--all", "--dry-run", code=2)
        self.assertIn("unexpected legacy pool overlap", result["error"])
        self.assertEqual(original_index, index.read_bytes())
        self.assertEqual("READY", json.loads(current.read_bytes())["task"]["state"])
        self.assertEqual("RUNNING", json.loads(other.read_bytes())["task"]["state"])

    def test_closeout_retains_independent_binary_evidence_after_scratch_is_cleared(self):
        request = "native-terminal"
        folder = Path(self.graph_call("scratch", "--request-id", request)["scratch_dir"])
        original = folder / "record.json"
        self.record(request).rename(original)
        self.reg(original)
        receipt = self.work / "native-claim.json"
        self.write(receipt, self.claim(original, request=request, task_id=request))
        bound = self.call(["bind", "--receipt", str(receipt), "--host", "codex", "--agent-id", "retire-fixture"])
        self.graph_call("update", "--input", str(original), "--expect-sha256", bound["sha256"], "--patch", "-",
                        patch={"tasks": {request: {"set": {"state": "BUILD_VERIFIED"}}}})
        delivered = self.work / "delivered.log"
        delivered.write_bytes(b"durable closeout deliverable")
        proof = folder / "proof.json"
        self.write(proof, [{"path": str(delivered), "sha256": self.sha(delivered)}])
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

    def test_supplement_qa_standards_only_adds_rules_from_the_original_fail(self):
        from lib.foundation_qa import _json_digest
        from lib.task_graph_cli import task_pack_with_review_scope, export_task_pack
        from tests.workflow.qa.test_foundation_qa import FoundationQATest, handoff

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
        with self.assertRaisesRegex(task_graph_records.TaskGraphError, "original non-retired revised Full Writer"):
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
            task_pool.observe_claude({**stop, "cwd": str(other_project)})
            task_pool.observe_claude(stop)
            self.assertEqual(initial_files, set(folder.iterdir()))
            self.assertEqual([], list(other_project.iterdir()))
            self.assertEqual("deferred", task_pool.claude_observation(self.root, self.pm, target)["status"])
            task_pool.observe_claude(completed)
            task_pool.observe_claude({key: val for key, val in stop.items() if key != "session_crons"})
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
            self.write(original, source)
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
        from lib.task_closeout import codex_terminal_observed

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
        from tests.workflow.qa.test_foundation_qa import FoundationQATest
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
        reviewed = self.work / "review.json"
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

            with mock.patch.object(task_pool, "_save", side_effect=fail_during_initial_save):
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
        from lib.solution_confirmation import bind_decisions, decision_gates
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

        canonical = antigravity_dispatch.initial_prompt(self.root, current["target"], marker)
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
        self.assertEqual(claimed, path.read_bytes())
        result = bind()
        self.assertEqual({"host": "antigravity", "agent_id": child}, result["agent_ref"])
        self.assertEqual(result["agent_ref"], json.loads(path.read_bytes())["task"]["agent_ref"])
        refreshed = export(path, unbound_sha)
        self.assertEqual(0, refreshed.returncode, refreshed.stderr)
        self.assertEqual(result["agent_ref"], json.loads(exported.read_bytes())["task"]["agent_ref"])
        log.unlink()
        self.assertEqual(result, bind())

        # Reproduce the authoritative old claim shape. Its original receipt retains
        # marker-only binding and the already-bound ID still resumes without logs.
        legacy = json.loads(claimed)
        legacy_claim = legacy["task"]["antigravity_claim"]
        legacy_claim.pop("prompt_format")
        self.write(path, legacy)
        marker = antigravity_dispatch.dispatch_marker(self.root, current["target"],
                                                      current["previous_sha256"], legacy_claim)
        legacy_receipt = {**current, "dispatch_marker": marker, "claimed_sha256": self.sha(path)}
        transcript([invocation(marker + "\n旧格式任务说明"), response()])
        legacy_bound = bind(receipt=legacy_receipt)
        log.unlink()
        self.assertEqual(reference := {"host": "antigravity", "agent_id": child}, legacy_bound["agent_ref"])
        self.assertEqual(legacy_bound, bind(receipt=legacy_receipt))
        self.assertEqual(reference, json.loads(path.read_bytes())["task"]["agent_ref"])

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
        create = {"name": "invoke_subagent", "args": {"Prompt": marker, "TypeName": "xy-uiux"}}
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
            antigravity_dispatch.verify_creation(parent, child, self.root, marker, "xy-uiux")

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
        write(full, {**request, "tool_calls": [focus, create]}, ack, receipt)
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
