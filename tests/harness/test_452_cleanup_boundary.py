"""Acceptance-currentness and project cleanup; historical real replay is opt-in."""
from contextlib import nullcontext, redirect_stdout
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import shutil
import stat
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import unicodedata
from uuid import uuid4
import zipfile

from lib.delivery.archive_equivalence import archive_evidence
from lib.harness.dispatch import harness_cli, native_evidence, private_storage, session_flow, session_inception, session_pm, write_guard
from lib.harness.qa import acceptance_retention, session_delivery
from lib.maintenance import project_cleanup
from lib.runtime import record_io
from lib.runtime.contracts import Fault, TaskGraphError
from plugins import runtime_store


NO_DOCS = dict(change_type="none", project_docs_update="not_required", project_index_update="not_required",
               affected_features=[], reason="No controlled documents changed")


def archive(root, *, name="candidate/archive", target="candidate/expanded", files=None):
    files = files or {"nested/one": (b"original\n", 0o755), "two": (b"data\n", 0o644)}
    with zipfile.ZipFile(root / name, "w") as package:
        for filename, (body, mode) in files.items():
            entry = zipfile.ZipInfo(filename)
            entry.create_system = 3
            entry.external_attr = (stat.S_IFREG | mode) << 16
            package.writestr(entry, body)
            path = root / target / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)
            path.chmod(mode)
    return target, name


def receipt(root, command, actor):
    native = [dict(type="function_call", name="exec_command", call_id=actor,
                   arguments=json.dumps(dict(cmd=command, workdir=str(root)))),
              dict(type="function_call_output", call_id=actor, output=json.dumps(dict(exit_code=0, output="verified")))]
    body = "\n".join(json.dumps(dict(type="response_item", payload=item)) for item in native).encode()
    path = actor + ".jsonl"
    (root / path).write_bytes(body)
    return dict(runs=[dict(command=command, exit_code=0, agent_id=actor, path=path, sha256=record_io.digest(body))])


class CleanupBoundary(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = self.temp / "project"
        (self.root / "candidate").mkdir(parents=True)
        (self.root / "input").write_text("frozen input")
        (self.root / "candidate/result").write_text("accepted result")
        self.mapping = archive(self.root)
        self.data = self.temp / "data"
        self.data.mkdir(mode=0o700)
        self.enterContext(patch.object(session_flow, "user_storage_root", return_value=self.data))
        self.enterContext(patch.object(write_guard, "storage_root", return_value=self.temp / "guards"))
        self.pm = "codex:" + str(uuid4())
        self.spec = dict(id="A", goal="deliver result", solution="build", acceptance="verify result",
                         revision=1, paths=["candidate"], inputs=["input"], ui="none",
                         commands=["check"], role="xy-backend", controlled_document_projection=NO_DOCS)

    def accepted(self, *, legacy=False, retained=None, host="codex", pm=None):
        self.pm = pm or host + ":" + str(uuid4())
        spec = deepcopy(self.spec)
        if retained is not None:
            spec["acceptance_paths"] = retained
        approval = session_inception._snapshot(self.root, self.pm, spec)
        approval.update(event={"current": "test"}, key="test")
        task = dict(spec, approval=approval, writer="writer", reviewer="reviewer", generation=1,
                    status="writing")
        session_delivery.prepare(self.root, task)
        session_delivery.deliver(self.root, task, receipt(self.root, "check", "writer"))
        if legacy:
            del task["delivery"]["acceptance_paths"]
        task["status"] = "reviewing"
        session_delivery.review(self.root, task, dict(receipt(self.root, "check", "reviewer"), verdict="PASS"))
        task["status"] = "documenting"
        session_delivery.close(self.root, task, {"controlled_document_projection": NO_DOCS})
        task["status"] = "closed"
        self.assertTrue(session_delivery.current(self.root, task))
        return task

    def save(self, task, **extra):
        folder = session_flow.location(self.root, self.pm)
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        (folder.parent).chmod(0o700)
        state = dict(identity=[str(self.root), private_storage.node_identity(self.root), self.pm],
                     tasks={task["id"]: task}, proposals={}, history=[], runtime_origins_complete=True,
                     runtime_origins={}, **extra)
        private_storage.save_plan(folder / "plan.json", state)
        return state

    def cli(self, *args, host="codex", receipt=None, mode="read"):
        # 原生身份门在独立的两宿主回归中覆盖。这里使用真实 CLI 分派、计划锁和交付/报告核验。
        env = {"CODEX_THREAD_ID" if host == "codex" else "CLAUDE_CODE_SESSION_ID": self.pm.split(":")[1]}
        output = io.StringIO()
        stdin = io.TextIOWrapper(io.BytesIO(json.dumps(receipt).encode() if receipt is not None else b""))
        with stdin, patch("sys.stdin", stdin), patch.dict(os.environ, env), \
                patch.object(native_evidence, "_check_actor"), redirect_stdout(output):
            result = harness_cli.main(self.root, {"host": host}, mode, list(args))
        self.assertEqual(result, 0)
        return json.loads(output.getvalue())

    def assert_missing_copy_requires_recheck(self, host):
        with self.assertRaises(TaskGraphError) as failure:
            self.cli("session-pm-check", "recheck", "A", host=host)
        message = str(failure.exception)
        self.assertIn("A revision 1", message)
        self.assertIn("final evidence", message)
        self.assertIn("session-pm-check recheck A", message)
        self.assertNotIn("session-view", message)
        self.assertNotIn(str(self.temp), message)

    def test_legacy_exact_copy_and_default_strict_for_both_hosts(self):
        for host in ("codex", "claude"):
            with self.subTest(host=host):
                task = self.accepted(legacy=True, host=host)
                self.save(task)
                proof = archive_evidence(self.root, *self.mapping)
                snapshot = record_io.json_digest(task)
                mapping_args = ["--archive-equivalence", *self.mapping]
                preflight = self.cli(*mapping_args, "session-pm-check", "report", "A", host=host)
                self.assertNotIn("historical_archive_equivalence", preflight)
                self.assertEqual(preflight, self.cli("session-pm-check", "recheck", "A", host=host))
                shutil.rmtree(self.root / self.mapping[0])
                self.assertEqual(self.cli("session-view", host=host)["tasks"][0]["status"], "closed")
                self.assertEqual(preflight, self.cli("session-pm-check", "report", "A", host=host))
                self.assertEqual(session_flow.view(self.root, self.pm, recheck=True)["tasks"][0]["status"], "recheck_required")
                self.assert_missing_copy_requires_recheck(host)
                report = self.cli(*mapping_args, "session-pm-check", "report", "A", host=host)
                self.assertEqual(report["status"], "closed")
                self.assertEqual(report["historical_archive_equivalence"][0]["files"], 2)
                row = self.cli(*mapping_args, "session-view", host=host)["tasks"][0]
                self.assertEqual(row["status"], "closed")
                self.assertEqual(row["review"], task["review"]["sha256"])
                self.assertEqual(snapshot, record_io.json_digest(task))
                self.assertEqual(snapshot, record_io.json_digest(private_storage.read_plan(session_flow.location(self.root, self.pm) / "plan.json")["tasks"]["A"]))
                archive(self.root)
                self.assertEqual(preflight, self.cli("session-pm-check", "recheck", "A", host=host))
                self.assertTrue(session_delivery.current(self.root, task))
                self.assertTrue(proof.files)

    def test_three_copy_receipt_reuse_is_scoped_and_every_read_reproves(self):
        mappings = [(f"candidate/trees/{name}", f"candidate/{name}.zip") for name in ("one", "two", "three")]
        explicit = [arg for mapping in mappings for arg in ("--archive-equivalence", *mapping)]
        action = ["session-pm-check", "report", "A"]
        compact = ["--archive-equivalence-from-receipt", "A", "-"]
        for host in ("codex", "claude"):
            with self.subTest(host=host), patch.object(session_flow, "user_storage_root", return_value=self.data / host):
                (self.data / host).mkdir(mode=0o700)
                for target, filename in mappings:
                    archive(self.root, name=filename, target=target)
                task = self.accepted(legacy=True, host=host)
                state = self.save(task)
                path = session_flow.location(self.root, self.pm) / "plan.json"
                old = path.read_bytes()
                preview = project_cleanup.preview(self.data / host, host, self.root, ["candidate/trees"], mappings)
                preview_path = self.temp / (host + "-preview.json")
                preview_path.write_text(json.dumps(preview))
                from_file = ["--archive-equivalence-from-receipt", "A", str(preview_path)]
                self.assertEqual("proven_regenerable", preview["candidates"][0]["classification"])
                # 完整目录仍正常验收，定位数据不被当作新的业务批准或 QA。
                self.assertNotIn("historical_archive_equivalence", self.cli(*compact, *action, host=host, receipt=preview))
                shutil.rmtree(self.root / "candidate/trees")
                self.assertEqual(self.cli(*action, host=host)["status"], "closed")
                self.assert_missing_copy_requires_recheck(host)
                ordinary = self.cli(*explicit, *action, host=host)
                with patch("lib.delivery.archive_equivalence.archive_evidence", wraps=archive_evidence) as verify:
                    short = self.cli(*from_file, *action, host=host)
                    self.assertEqual([mapping for mapping in mappings], [call.args[1:] for call in verify.call_args_list])
                self.assertEqual(short, ordinary)
                self.assertEqual(short, self.cli(*compact, *action, host=host, receipt=short))
                self.assertEqual(task["review"]["sha256"], short["review"])
                self.assertEqual(6, sum(row["files"] for row in short["historical_archive_equivalence"]))
                self.assert_missing_copy_requires_recheck(host)
                self.assertEqual(old, path.read_bytes())
                self.assertEqual(task, private_storage.read_plan(path)["tasks"]["A"])
                alias = preview_path.with_suffix(".alias")
                alias.symlink_to(preview_path)
                with self.assertRaises(ValueError):
                    self.cli("--archive-equivalence-from-receipt", "A", str(alias), *action, host=host)
                self.assertEqual(preview, json.loads(preview_path.read_text()))

                for corrupt in (dict(preview, host="claude" if host == "codex" else "codex"),
                                dict(preview, project=str(self.temp)),
                                dict(short, historical_archive_locator=dict(short["historical_archive_locator"], revision=2)),
                                dict(short, historical_archive_locator=dict(short["historical_archive_locator"], pm=host + ":foreign")),
                                dict(short, historical_archive_locator=dict(short["historical_archive_locator"],
                                    mappings=[list(mappings[0]), list(mappings[0])])),
                                dict(short, historical_archive_locator=dict(short["historical_archive_locator"],
                                    mappings=[list(mapping) for mapping in mappings[:2]]))):
                    with self.assertRaises(TaskGraphError):
                        self.cli(*compact, *action, host=host, receipt=corrupt)
                with self.assertRaises(ValueError):
                    self.cli(*compact, *explicit, *action, host=host, receipt=preview)
                with self.assertRaises(ValueError):
                    self.cli(*compact, "session-retry", host=host, receipt=preview, mode="write")

                corrupt = self.root / mappings[0][1]
                original = corrupt.read_bytes()
                corrupt.write_bytes(original + b"drift")
                with self.assertRaises(TaskGraphError):
                    self.cli(*compact, *action, host=host, receipt=short)
                corrupt.write_bytes(original)
                (self.root / mappings[0][0]).mkdir(parents=True)
                with self.assertRaises(TaskGraphError):
                    self.cli(*compact, *action, host=host, receipt=short)
                for target, filename in mappings:
                    archive(self.root, name=filename, target=target)
                # 同一计划另一个闭合任务的冻结事实不能被本次定位改变。
                self.spec["id"] = "B"
                second = self.accepted(legacy=True, host=host, pm=self.pm)
                self.spec["id"] = "A"
                state["tasks"]["B"] = second
                private_storage.save_plan(path, state)
                shutil.rmtree(self.root / "candidate/trees")
                observed = self.cli(*compact, "session-view", host=host, receipt=short)
                self.assertEqual({"A": "closed", "B": "recheck_required"},
                                 {row["id"]: row["status"] for row in observed["tasks"]})
                self.assertEqual(short, self.cli(*compact, *action, host=host, receipt=observed))
                for target, filename in mappings:
                    archive(self.root, name=filename, target=target)

    def test_missing_or_tampered_archives_partial_copies_and_other_drift(self):
        task = self.accepted(legacy=True)
        proof = archive_evidence(self.root, *self.mapping)
        expanded = self.root / self.mapping[0]
        with acceptance_retention.historical_evidence([proof]):
            (expanded / "nested/one").chmod(0o644)
            self.assertFalse(session_delivery.current(self.root, task))
            (expanded / "nested/one").chmod(0o755)
            (expanded / "two").unlink()
            self.assertFalse(session_delivery.current(self.root, task))
            (expanded / "two").write_text("wrong")
            self.assertFalse(session_delivery.current(self.root, task))
            shutil.rmtree(expanded)
            self.assertTrue(session_delivery.current(self.root, task))
            for phase in ("writing", "awaiting_qa", "reviewing", "accepted", "documenting"):
                self.assertFalse(session_delivery.current(self.root, dict(task, status=phase)))
            (self.root / "input").write_text("wrong")
            self.assertFalse(session_delivery.current(self.root, task))
            (self.root / "input").write_text("frozen input")
            (self.root / "candidate/result").write_text("wrong")
            self.assertFalse(session_delivery.current(self.root, task))
            (self.root / "candidate/result").write_text("accepted result")
            (self.root / "writer.jsonl").write_text("changed")
            self.assertFalse(session_delivery.current(self.root, task))
            receipt(self.root, "check", "writer")
            (self.root / self.mapping[1]).write_bytes(b"changed archive")
            self.assertFalse(session_delivery.current(self.root, task))

    def test_new_contract_is_strict_and_narrowing_requires_approval(self):
        task = self.accepted()
        proof = archive_evidence(self.root, *self.mapping)
        shutil.rmtree(self.root / self.mapping[0])
        with acceptance_retention.historical_evidence([proof]):
            self.assertFalse(session_delivery.current(self.root, task))
        archive(self.root)
        task = self.accepted(retained=["candidate/result", "candidate/archive"])
        self.save(task)
        preflight = project_cleanup.preview(self.data, "codex", self.root, [self.mapping[0]], [])
        self.assertEqual(preflight["candidates"][0]["classification"], "outside_acceptance")
        self.assertFalse(preflight["deletion_authorized"])
        frozen = record_io.json_digest(task)
        shutil.rmtree(self.root / self.mapping[0])
        self.assertFalse(session_delivery.current(self.root, dict(task, status="documenting")))
        self.assertEqual(self.cli("session-pm-check", "report", "A")["status"], "closed")
        self.assertEqual(record_io.json_digest(task), frozen)
        self.assertFalse(session_flow._valid(self.root, self.pm, {"A": task}, dict(task, acceptance_paths=["candidate/result"])))
        (self.root / "candidate/archive").unlink()
        self.assertFalse(session_delivery.current(self.root, task))
        with self.assertRaises(TaskGraphError):
            acceptance_retention.freeze_contract(self.root, dict(self.spec, acceptance_paths=["candidate/RESULT"]),
                                                 {"candidate/result": ["a" * 64, 0]})
        for paths in ([], ["outside"], ["candidate/../outside"], ["candidate/result", "candidate/result"]):
            with self.assertRaises(TaskGraphError):
                acceptance_retention.validate_contract(dict(self.spec, acceptance_paths=paths))

    def test_cleanup_protects_same_inode_path_aliases_on_both_hosts(self):
        folder = self.root / "candidate/caf\N{LATIN SMALL LETTER E WITH ACUTE}"
        folder.mkdir()
        (folder / "deliverable").write_text("frozen directory member")
        # 以文件系统列出的真实拼写冻结目录，兼容保留 NFC 或 NFD 的卷。
        name = next(path.name for path in folder.parent.iterdir() if path.samefile(folder))
        retained = ["candidate/result", f"candidate/{name}"]
        alternate = unicodedata.normalize("NFD" if name == unicodedata.normalize("NFC", name) else "NFC", name)
        (self.root / "candidate/result-cache").write_text("disposable")
        targets = [
            ("candidate/result", "candidate/RESULT"),
            (f"candidate/{name}", f"candidate/{alternate}"),
            (f"candidate/{name}/deliverable", f"candidate/{alternate}/DELIVERABLE"),
            ("candidate", "CANDIDATE"),
        ]
        for host in ("codex", "claude"):
            # 原生计划目录按宿主分离，测试也保持每一端自己的库存与身份核验。
            data = self.temp / (host + "-data")
            data.mkdir(mode=0o700)
            with patch.object(session_flow, "user_storage_root", return_value=data):
                task = self.accepted(retained=retained, host=host)
                self.save(task)
                for original, alias in targets:
                    with self.subTest(host=host, target=alias):
                        # 大小写敏感卷也应识别潜在交叠；本机实际同 inode 时再走完整预览。
                        self.assertEqual(acceptance_retention.cleanup_classification(
                            self.root, task, alias, [], current_valid=True), "frozen_original")
                        if (self.root / alias).exists():
                            self.assertTrue((self.root / original).samefile(self.root / alias))
                            row = project_cleanup.preview(data, host, self.root, [alias], [])["candidates"][0]
                            self.assertEqual(row["classification"], "retain")
                            self.assertIn("frozen_original", {finding["classification"] for finding in row["findings"]})
                preview = project_cleanup.preview(data, host, self.root, ["candidate/result-cache"], [])
                self.assertEqual(preview["candidates"][0]["classification"], "outside_acceptance")
                self.assertFalse(preview["deletion_authorized"])

    def test_cleanup_aliases_of_inputs_runtime_and_inflight_are_protected(self):
        task = self.accepted(retained=["candidate/result"])
        state = self.save(task)
        plan = dict(project=self.root, pm=self.pm, state=state)
        target = "candidate/EXPANDED"
        self.assertNotEqual(target, self.mapping[0])
        # 保留任何输入子路径、运行时祖先及未完成任务范围，即使目标采用不同拼写。
        for key, change, expected in (
            ("inputs", ["candidate/expanded/nested/one"], "frozen_original"),
            ("status", "awaiting_qa", "protected_inflight"),
        ):
            with self.subTest(key=key):
                changed = deepcopy(state)
                changed["tasks"]["A"][key] = change
                row = project_cleanup.classify(self.root, target, [dict(plan, state=changed)], [])
                self.assertEqual(row["classification"], "retain")
                self.assertIn(expected, {finding["classification"] for finding in row["findings"]})
        changed = dict(state, runtime_origins={str(self.root / "candidate/expanded/nested"): "a" * 64})
        row = project_cleanup.classify(self.root, target, [dict(plan, state=changed)], [])
        self.assertEqual(row["classification"], "retain")
        self.assertIn("protected_runtime", {finding["classification"] for finding in row["findings"]})
        # 同一归档或清理目标的Unicode/大小写别名不能作为第二份独立清理材料提交。
        with self.assertRaisesRegex(TaskGraphError, "separate physical project paths"):
            project_cleanup.preview(self.data, "codex", self.root, [self.mapping[0], target], [])
        with self.assertRaisesRegex(TaskGraphError, "cleanup includes authoritative archive"):
            project_cleanup.preview(self.data, "codex", self.root, ["candidate"], [self.mapping])
        proof = archive_evidence(self.root, *self.mapping)
        if (self.root / target).exists():
            alternate = archive_evidence(self.root, target, self.mapping[1])
            with self.assertRaisesRegex(TaskGraphError, "overlapping historical archive mappings"):
                with acceptance_retention.historical_evidence([proof, alternate]):
                    self.fail("alias mappings must be rejected")

    def test_cleanup_does_not_infer_disposable_ancestors_or_scope_aliases(self):
        target = "candidate/expanded/nested"
        self.spec["paths"] = [target, "candidate/result"]
        task = self.accepted(retained=["candidate/result"])
        self.save(task)
        for candidate in ("candidate/expanded", "CANDIDATE/EXPANDED/NESTED"):
            with self.subTest(candidate=candidate):
                self.assertEqual(acceptance_retention.cleanup_classification(
                    self.root, task, candidate, [], current_valid=True), "protected_unknown")
        archive(self.root, name="candidate/archive", target=target, files={"one": (b"original\n", 0o755)})
        self.spec["paths"] = [target, "candidate/archive"]
        task = self.accepted(legacy=True)
        self.save(task)
        mapping = (target, "candidate/archive")
        for candidate, expected in ((target, "proven_regenerable"), ("candidate/expanded", "retain")):
            with self.subTest(candidate=candidate):
                row = project_cleanup.preview(self.data, "codex", self.root, [candidate], [mapping])["candidates"][0]
                self.assertEqual(row["classification"], expected)
        self.assertTrue((self.root / "candidate/expanded/two").exists())

    def test_preflight_identifies_reproduction_frozen_and_inflight_or_unknown(self):
        task = self.accepted(legacy=True)
        self.save(task)
        target, original = self.mapping
        # Sources cannot be deleted in the same operation as their expanded copies.
        with self.assertRaises(TaskGraphError):
            project_cleanup.preview(self.data, "codex", self.root, [target, original], [self.mapping])

    def test_preflight_separate_copies_revisions_and_references(self):
        task = self.accepted(legacy=True)
        state = self.save(task)
        target, original = self.mapping
        proof = archive_evidence(self.root, *self.mapping)
        preview = project_cleanup.preview(self.data, "codex", self.root, [target], [self.mapping])
        self.assertEqual(preview["candidates"][0]["classification"], "proven_regenerable")
        self.assertEqual(preview["candidates"][0]["files"], 2)
        self.assertEqual(preview["candidates"][0]["logical_bytes"], len(b"original\ndata\n"))
        self.assertEqual(preview["candidates"][0]["archive_equivalence"][0]["archive"], original)
        self.assertEqual(project_cleanup.preview(self.data, "codex", self.root, [target], [self.mapping], expected=preview["revision"]), preview)
        self.assertEqual(project_cleanup.preview(self.data, "codex", self.root, [original], [])["candidates"][0]["classification"], "retain")
        plan = dict(project=self.root, pm=self.pm, state=state)
        for field, value, classification in (("status", "awaiting_qa", "protected_inflight"),
                ("inputs", [target], "frozen_original")):
            changed = deepcopy(state)
            changed["tasks"]["A"][field] = value
            row = project_cleanup.classify(self.root, target, [dict(plan, state=changed)], [proof])
            self.assertEqual(row["classification"], "retain")
            self.assertIn(classification, {r["classification"] for r in row["findings"]})
        changed = dict(state, runtime_origins={str(self.root / target): "a" * 64})
        self.assertEqual(project_cleanup.classify(self.root, target, [dict(plan, state=changed)], [proof])["classification"], "retain")
        changed = dict(state, runtime_origins_complete=False)
        self.assertEqual(project_cleanup.classify(self.root, target, [dict(plan, state=changed)], [proof])["classification"], "retain")
        (self.root / target / "two").touch()
        with self.assertRaises(TaskGraphError):
            project_cleanup.preview(self.data, "codex", self.root, [target], [self.mapping], expected=preview["revision"])

    def test_preflight_shares_runtime_index_validation_and_account_completeness(self):
        target = self.mapping[0]
        foreign = self.temp / "foreign-project"
        foreign.mkdir()
        for host in ("codex", "claude"):
            data = self.temp / (host + "-origins")
            data.mkdir(mode=0o700)
            with patch.object(session_flow, "user_storage_root", return_value=data):
                task = self.accepted(retained=["candidate/result"], host=host)
                state = self.save(task)
                local_path = session_flow.location(self.root, self.pm) / "plan.json"
                other_pm = host + ":" + str(uuid4())
                folder = session_flow.location(foreign, other_pm)
                folder.mkdir(mode=0o700)
                other_path = folder / "plan.json"
                other_task = dict(id="other", status="closed", paths=["output"], revision=1)
                other = dict(identity=[str(foreign), private_storage.node_identity(foreign), other_pm],
                             tasks={"other": other_task}, proposals={}, history=[],
                             runtime_origins_complete=True, runtime_origins={})
                private_storage.save_plan(other_path, other)

                def preview():
                    return project_cleanup.preview(data, host, self.root, [target], [])["candidates"][0]

                # 本项目和其他项目的来源索引都须先满足完整的旧运行时合同。
                for path, saved in ((local_path, state), (other_path, other)):
                    for origins in ({target: "a" * 64}, {str(foreign): "bad"}, [str(foreign)]):
                        with self.subTest(host=host, project=saved["identity"][0], origins=origins):
                            private_storage.save_plan(path, dict(saved, runtime_origins=origins))
                            with self.assertRaisesRegex(runtime_store.RuntimeFault, "会话运行时来源索引无效"):
                                runtime_store._check_workflows(data, host=host)
                            with self.assertRaisesRegex(TaskGraphError, "会话运行时来源索引无效") as failure:
                                preview()
                            self.assertEqual(failure.exception.code, Fault.CORRUPT)
                    private_storage.save_plan(path, saved)

                for path, saved in ((local_path, state), (other_path, other)):
                    for origin, expected in ((self.root / target, "retain"),
                                             (self.root / target / "nested", "retain"),
                                             (self.root / "candidate", "retain"),
                                             (foreign / "unrelated", "outside_acceptance")):
                        with self.subTest(host=host, project=saved["identity"][0], origin=origin):
                            private_storage.save_plan(path, dict(saved, runtime_origins={str(origin): "a" * 64}))
                            references, incomplete = runtime_store._check_workflows(data, host=host)
                            self.assertEqual(references, {(str(origin), "a" * 64)})
                            self.assertFalse(incomplete)
                            row = preview()
                            self.assertEqual(row["classification"], expected)
                            if expected == "retain":
                                self.assertIn("protected_runtime", {finding["classification"] for finding in row["findings"]})
                    private_storage.save_plan(path, saved)

                # 无任务也无历史的空旧外部计划不构成旧来源引用。
                empty = dict(other, tasks={})
                del empty["runtime_origins_complete"]
                private_storage.save_plan(other_path, empty)
                self.assertEqual(runtime_store._check_workflows(data, host=host), (set(), False))
                self.assertEqual(preview()["classification"], "outside_acceptance")

                # 旧计划只有历史、缺失或非 True 的完整性声明时，同账户的来源仍然未知。
                for saved in (other, dict(other, tasks={}, history=[other_task])):
                    for flag in (False, None, 1):
                        with self.subTest(host=host, history=bool(saved["history"]), flag=flag):
                            changed = dict(saved, runtime_origins_complete=flag)
                            if flag is None:
                                del changed["runtime_origins_complete"]
                            private_storage.save_plan(other_path, changed)
                            self.assertEqual(runtime_store._check_workflows(data, host=host), (set(), True))
                            row = preview()
                            self.assertEqual(row["classification"], "retain")
                            self.assertIn(dict(classification="protected_unknown", pm=other_pm), row["findings"])

    def test_preflight_retains_nonphysical_origin_and_rechecks_resolution(self):
        target = self.mapping[0]
        for host in ("codex", "claude"):
            data = self.temp / (host + "-physical-origin")
            data.mkdir(mode=0o700)
            with patch.object(session_flow, "user_storage_root", return_value=data):
                state = self.save(self.accepted(retained=["candidate/result"], host=host))
                plan_path = session_flow.location(self.root, self.pm) / "plan.json"
                alias = self.temp / (host + "-origin-alias")
                changed = dict(state, runtime_origins={str(alias): "a" * 64})
                private_storage.save_plan(plan_path, changed)
                before = project_cleanup.preview(data, host, self.root, [target], [])
                self.assertEqual(before["candidates"][0]["classification"], "outside_acceptance")
                classify = project_cleanup.classify

                def change_origin(*args, **kwargs):
                    row = classify(*args, **kwargs)
                    alias.symlink_to(self.root / target, target_is_directory=True)
                    return row

                with patch.object(project_cleanup, "classify", side_effect=change_origin):
                    with self.assertRaisesRegex(TaskGraphError, "cleanup observations changed") as failure:
                        project_cleanup.preview(data, host, self.root, [target], [], expected=before["revision"])
                self.assertEqual(failure.exception.code, Fault.CHANGED)
                row = project_cleanup.preview(data, host, self.root, [target], [])["candidates"][0]
                self.assertEqual(row["classification"], "retain")
                self.assertTrue({"protected_runtime", "protected_unknown"} <=
                                {finding["classification"] for finding in row["findings"]})
                alias.unlink()
                # 循环链接无法解析物理原件，不能因非严格解析返回原名字而放行。
                alias.symlink_to(alias)
                row = project_cleanup.preview(data, host, self.root, [target], [])["candidates"][0]
                self.assertEqual(row["classification"], "retain")
                self.assertIn("protected_unknown", {finding["classification"] for finding in row["findings"]})
                alias.unlink()
                self.assertEqual(project_cleanup.preview(data, host, self.root, [target], [],
                                                         expected=before["revision"]), before)

    def test_preflight_detects_concurrent_tree_change_and_cross_host_guard(self):
        task = self.accepted(legacy=True)
        self.save(task)
        target, original = self.mapping
        current = project_cleanup.classify

        def changed_after_classification(*args, **kwargs):
            result = current(*args, **kwargs)
            (self.root / target / "two").write_bytes(b"modified while observing")
            return result

        with patch.object(project_cleanup, "classify", side_effect=changed_after_classification):
            with self.assertRaisesRegex(TaskGraphError, "observations changed"):
                project_cleanup.preview(self.data, "codex", self.root, [target], [self.mapping])
        (self.root / target / "two").write_bytes(b"data\n")
        token = write_guard.acquire(self.root, "claude:other/resource", ["ddl:model:table"])
        try:
            report = project_cleanup.preview(self.data, "codex", self.root, [target], [self.mapping])
            self.assertEqual(report["candidates"][0]["classification"], "retain")
            self.assertTrue(report["candidates"][0]["shared_guard"])
        finally:
            write_guard.release(self.root, "claude:other/resource", token, stopped=True)

    def test_preflight_rechecks_acceptance_evidence_during_expected_revision(self):
        target = self.mapping[0]
        other = self.root / "candidate/other-cache"
        other.write_bytes(b"unrelated cache")
        classify = project_cleanup.classify
        for host in ("codex", "claude"):
            data = self.temp / (host + "-currentness")
            data.mkdir(mode=0o700)
            with patch.object(session_flow, "user_storage_root", return_value=data):
                task = self.accepted(retained=["candidate/result"], host=host)
                self.save(task)
                preview = project_cleanup.preview(data, host, self.root, [target], [])
                self.assertEqual(preview["candidates"][0]["classification"], "outside_acceptance")
                # 与本次目标及验收原件无关的缓存可以变化，不会扩大关闭后的持续验收范围。
                other.write_bytes(b"new unrelated cache")
                self.assertEqual(project_cleanup.preview(data, host, self.root, [target], [],
                                                         expected=preview["revision"]), preview)
                for name in ("candidate/result", "input", "writer.jsonl", "reviewer.jsonl"):
                    with self.subTest(host=host, evidence=name):
                        evidence = self.root / name
                        original = evidence.read_bytes()

                        def drift(*args, **kwargs):
                            row = classify(*args, **kwargs)
                            self.assertEqual(row["classification"], "outside_acceptance")
                            evidence.write_bytes(b"changed after classification")
                            return row

                        try:
                            with patch.object(project_cleanup, "classify", side_effect=drift):
                                with self.assertRaisesRegex(TaskGraphError, "acceptance observations changed") as failure:
                                    project_cleanup.preview(data, host, self.root, [target], [], expected=preview["revision"])
                                self.assertEqual(failure.exception.code, Fault.CHANGED)
                            self.assertFalse(session_delivery.current(self.root, task))
                            retained = project_cleanup.preview(data, host, self.root, [target], [])
                            self.assertEqual(retained["candidates"][0]["classification"], "retain")
                            self.assertNotEqual(retained["revision"], preview["revision"])
                        finally:
                            evidence.write_bytes(original)
                        self.assertEqual(project_cleanup.preview(data, host, self.root, [target], [],
                                                                 expected=preview["revision"]), preview)

    def test_preflight_rechecks_transitive_acceptance_and_plan_during_expected_revision(self):
        (self.root / "dependency").write_bytes(b"dependency result")
        spec = self.spec
        self.spec = dict(spec, id="B", paths=["dependency"])
        dependency = self.accepted()
        self.spec = dict(spec, dependencies=["B"])
        task = self.accepted(retained=["candidate/result"], pm=self.pm)
        state = self.save(task)
        state["tasks"]["B"] = dependency
        path = session_flow.location(self.root, self.pm) / "plan.json"
        private_storage.save_plan(path, state)
        target = self.mapping[0]
        preview = project_cleanup.preview(self.data, "codex", self.root, [target], [])
        self.assertEqual(preview["candidates"][0]["classification"], "outside_acceptance")
        classify = project_cleanup.classify

        def drift_dependency(*args, **kwargs):
            row = classify(*args, **kwargs)
            (self.root / "dependency").write_bytes(b"changed after classification")
            return row

        with patch.object(project_cleanup, "classify", side_effect=drift_dependency):
            with self.assertRaisesRegex(TaskGraphError, "acceptance observations changed"):
                project_cleanup.preview(self.data, "codex", self.root, [target], [], expected=preview["revision"])
        self.assertTrue(session_delivery.current(self.root, task))
        self.assertFalse(session_flow._valid(self.root, self.pm, state["tasks"], task))
        self.assertEqual(project_cleanup.preview(self.data, "codex", self.root, [target], [])["candidates"][0]["classification"], "retain")
        (self.root / "dependency").write_bytes(b"dependency result")
        self.assertEqual(project_cleanup.preview(self.data, "codex", self.root, [target], [], expected=preview["revision"]), preview)

        def drift_plan(*args, **kwargs):
            row = classify(*args, **kwargs)
            # 模拟未遵守协作锁的外部进程改写真实计划原件，复用原存储接口。
            private_storage.save_plan(path, dict(state, runtime_origins_complete=False))
            return row

        with patch.object(project_cleanup, "classify", side_effect=drift_plan):
            with self.assertRaisesRegex(TaskGraphError, "cleanup observations changed"):
                project_cleanup.preview(self.data, "codex", self.root, [target], [], expected=preview["revision"])
        self.assertEqual(project_cleanup.preview(self.data, "codex", self.root, [target], [])["candidates"][0]["classification"], "retain")

    def test_preflight_rechecks_archive_during_expected_revision(self):
        task = self.accepted(legacy=True)
        self.save(task)
        target, original = self.mapping
        preview = project_cleanup.preview(self.data, "codex", self.root, [target], [self.mapping])
        self.assertEqual(preview["candidates"][0]["classification"], "proven_regenerable")
        classify = project_cleanup.classify

        def drift_archive(*args, **kwargs):
            row = classify(*args, **kwargs)
            with zipfile.ZipFile(self.root / original, "a") as package:
                package.comment = b"changed after classification"
            return row

        with patch.object(project_cleanup, "classify", side_effect=drift_archive):
            with self.assertRaisesRegex(TaskGraphError, "cleanup observations changed"):
                project_cleanup.preview(self.data, "codex", self.root, [target], [self.mapping], expected=preview["revision"])
        self.assertFalse(session_delivery.current(self.root, task))
        self.assertEqual(project_cleanup.preview(self.data, "codex", self.root, [target], [self.mapping])["candidates"][0]["classification"], "retain")

    def test_links_and_unfrozen_archive_not_equivalent(self):
        task = self.accepted(legacy=True)
        target, original = self.mapping
        shutil.rmtree(self.root / target)
        (self.root / target).symlink_to(self.root / "candidate", target_is_directory=True)
        with self.assertRaises(TaskGraphError):
            archive_evidence(self.root, *self.mapping)
        (self.root / target).unlink()
        os.link(self.root / original, self.root / "linked")
        with self.assertRaises(TaskGraphError):
            archive_evidence(self.root, target, original)
        (self.root / "linked").unlink()
        shutil.copyfile(self.root / original, self.root / "unfrozen")
        proof = archive_evidence(self.root, target, "unfrozen")
        with acceptance_retention.historical_evidence([proof]):
            self.assertFalse(session_delivery.current(self.root, task))
        (self.root / original).unlink()
        (self.root / original).symlink_to(self.root / "unfrozen")
        with self.assertRaises(TaskGraphError):
            archive_evidence(self.root, *self.mapping)


@unittest.skipUnless(os.environ.get("XY452_REPLAY_PLAN"), "provide XY452_REPLAY_PLAN for authorized original replay")
class HistoricalReplay(unittest.TestCase):
    def test_real_original_material_replay(self):
        # No implicit discovery of local marketplace data. Only the caller's exact plan is read.
        original = Path(__file__).resolve().parents[2]
        plan_path = Path(os.environ["XY452_REPLAY_PLAN"])
        self.assertTrue(plan_path.is_absolute())
        self.assertEqual(plan_path.resolve(strict=True), plan_path)
        self.assertEqual(plan_path.name, "plan.json")
        self.assertEqual(plan_path.parents[1].name, "workflows")
        data = plan_path.parents[2]
        plan = private_storage.read_plan(plan_path)
        name = "local-452-fix-ops"
        task = plan["tasks"][name]
        pm = plan["identity"][2]
        frozen = task["delivery"]["snapshot"]
        self.assertEqual(task["status"], "closed")
        self.assertEqual(session_delivery._snapshot(original, task), frozen)
        self.assertEqual(session_delivery._bases(original, task), task["git_bases"])
        session_flow._verify(original, pm, task)
        with patch.object(session_flow, "user_storage_root", return_value=data), \
                patch("lib.hosts.factory.packaged_host", return_value="codex"):
            session_delivery._verify_review(original, task)
        original_review = task["review"]["sha256"]
        original_digest = record_io.json_digest(task)
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            for relative, value in {**frozen["files"], **frozen["inputs"], "project.yaml": frozen["adapter"]}.items():
                if value is None:
                    continue
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(original / relative, path)
            transcripts = {}
            for receipt in (task["delivery"], task["review"]):
                for run in receipt["runs"]:
                    body = Path(run["path"]).read_bytes()
                    self.assertEqual(record_io.digest(body), run["sha256"])
                    path = root / (run["sha256"] + ".jsonl")
                    path.write_bytes(body)
                    transcripts[run["path"]] = path
            target = "dist/xy-workflow-0.4.52-fix/workflow/local"
            mappings = [(target + "/" + host, str(Path(target).parent / f"xy-workflow-{host}-0.4.52-local-source.zip"))
                        for host in ("codex", "claude", "antigravity")]
            proofs = [archive_evidence(root, *mapping) for mapping in mappings]
            self.assertEqual(sum(len(proof.files) for proof in proofs), 2634)
            self.assertEqual(frozen, session_delivery._snapshot(root, task))
            self.assertEqual(sum((root / name).stat().st_size for proof in proofs for name in proof.files), 154342622)
            # A relocated copy cannot claim the original volume/checkout identity or native locator.
            # Those gates were independently checked on the live originals above. The replay uses
            # the original approval and receipts, with only their physical location substituted.
            def transcript_bytes(replay_root, run, **kwargs):
                body = transcripts[run["path"]].read_bytes()
                self.assertEqual(record_io.digest(body), run["sha256"])
                return body
            with patch.object(session_delivery, "_bases", return_value=task["git_bases"]), \
                    patch.object(session_delivery, "_transcript_bytes", side_effect=transcript_bytes), \
                    patch.object(session_flow, "_verify", side_effect=lambda _, pm, task: session_inception.verify(original, pm, task["approval"]["scope"], task["approval"])), \
                    patch.object(session_flow, "_plan", side_effect=lambda *a, **k: nullcontext((plan, None))), \
                    patch.object(write_guard, "view", return_value=[]):
                def report():
                    return session_pm.check(root, pm, ["report", name], recheck=True)["status"]
                self.assertEqual(report(), "closed")
                plan_row = dict(pm=pm, state=plan, project=root)
                self.assertEqual(project_cleanup.classify(root, target, [plan_row], proofs)["classification"], "proven_regenerable")
                shutil.rmtree(root / target)
                self.assertEqual(session_flow.view(root, pm, recheck=True)["tasks"][0]["status"], "recheck_required")
                with self.assertRaises(TaskGraphError):
                    report()
                def cli(arguments, receipt=None):
                    output = io.StringIO()
                    stdin = io.TextIOWrapper(io.BytesIO(json.dumps(receipt).encode() if receipt is not None else b""))
                    with stdin, patch("sys.stdin", stdin), redirect_stdout(output), \
                            patch.dict(os.environ, CODEX_THREAD_ID=pm.partition(":")[2]), \
                            patch.object(native_evidence, "_check_actor"):
                        self.assertEqual(0, harness_cli.main(root, {"host": "codex"}, "read", arguments))
                    return json.loads(output.getvalue())

                explicit = [arg for mapping in mappings for arg in ("--archive-equivalence", *mapping)]
                previous_receipt = root / "native-view-receipt.json"
                compact = ["--archive-equivalence-from-receipt", name, str(previous_receipt)]
                action = ["session-pm-check", "report", name]
                with patch("lib.delivery.archive_equivalence.archive_evidence", wraps=archive_evidence) as verify:
                    original_view = cli([*explicit, "session-view"])
                    explicit_report = cli([*explicit, *action])
                    before_count = verify.call_count
                    verify.reset_mock()
                    previous_receipt.write_text(json.dumps(original_view))
                    compact_report = cli([*compact, *action])
                    after_count = verify.call_count
                    self.assertEqual(before_count, 6)
                    self.assertEqual(after_count, 3)
                self.assertEqual(explicit_report, compact_report)
                self.assertEqual("closed", compact_report["status"])
                self.assertEqual(original_review, compact_report["review"])
                self.assertEqual(2634, sum(row["files"] for row in compact_report["historical_archive_equivalence"]))
                print("REAL_REPLAY_LOCATOR " + json.dumps(dict(
                    explicit_args=[[ *explicit, "session-view"], [*explicit, *action]], reused_args=[*compact, *action],
                    explicit_mapping_args=2 * len(explicit), reused_mapping_args=len(compact),
                    explicit_mapping_chars=2 * len(" ".join(explicit)), reused_mapping_chars=len(" ".join(compact)),
                    proof_calls=[before_count, after_count], result=compact_report["status"],
                    review=original_review), ensure_ascii=False))
                with acceptance_retention.historical_evidence(proofs) as observations:
                    self.assertEqual(report(), "closed")
                    self.assertEqual(sum(row["files"] for row in observations[name]), 2634)
                    self.assertEqual(session_flow.view(root, pm)["tasks"][0]["review"], original_review)
                    corrupt = root / mappings[0][1]
                    original_bytes = corrupt.read_bytes()
                    corrupt.write_bytes(original_bytes + b"modified")
                    with self.assertRaises(TaskGraphError):
                        report()
                    corrupt.write_bytes(original_bytes)
                    self.assertEqual(report(), "closed")
                for directory, archive_path in mappings:
                    with zipfile.ZipFile(root / archive_path) as package:
                        for member in package.infolist():
                            path = root / directory / member.filename
                            if member.is_dir():
                                path.mkdir(parents=True, exist_ok=True)
                            else:
                                path.parent.mkdir(parents=True, exist_ok=True)
                                path.write_bytes(package.read(member))
                                path.chmod(stat.S_IMODE(member.external_attr >> 16))
                self.assertEqual(session_delivery._snapshot(root, task), frozen)
                self.assertEqual(report(), "closed")
                first = root / next(iter(proofs[0].files))
                first.write_bytes(first.read_bytes() + b"modified")
                with acceptance_retention.historical_evidence(proofs), self.assertRaises(TaskGraphError):
                    report()
            self.assertEqual(record_io.json_digest(task), original_digest)
        self.assertEqual(record_io.json_digest(private_storage.read_plan(plan_path)["tasks"][name]), original_digest)
        print(f"REAL_REPLAY frozen={len(frozen['files'])} inputs={len(frozen['inputs'])} files=2634 bytes=154342622 review={original_review} before/after/restore/tamper verified")
