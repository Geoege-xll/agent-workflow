"""Exercise the native QA settlement entry on real registered originals and isolated host events."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.delivery import writer_native_receipts
from lib.delivery.worktree_cli import create, git, head, scope
from lib.harness.dispatch import pool_cli, qa_settlement, task_delivery, task_pool
from lib.harness.qa import foundation
from lib.harness.task_graph import cli, records
from tests.harness.qa import test_foundation_qa as fixtures
from tests.harness.task_graph.test_task_graph import _builtin_standards_payload


CAPACITY = {"configured_subagents": 4, "configured_writers": 2, "host_available_subagents": 2}


class QASettlementTest(unittest.TestCase):
    def setUp(self):
        work = Path(self.enterContext(tempfile.TemporaryDirectory(dir=os.environ.get("AWF_TEST_SCRATCH")))).resolve()
        state = work / "state"
        state.mkdir(mode=0o700)
        self.enterContext(patch.dict(os.environ, {task_pool.STATE_HOME_ENV: str(state)}))
        # 夹具导入本仓源码，外层验证器的实体插件根不属于夹具。退出后由 patch.dict 恢复。
        os.environ.pop("AGENT_WORKFLOW_PLUGIN_ROOT", None)
        self.fixture = fixtures.FoundationQATest()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.root = self.fixture.root
        self.work = work
        self.execution = self.root
        self.original = self.root / "record.json"
        store = work / "native-sessions"
        self.enterContext(patch.object(writer_native_receipts, "_codex_sessions", return_value=store))
        self.native = store / "2026/12/05"
        self.native.mkdir(parents=True)
        self.owner, self.thread = str(uuid4()), str(uuid4())
        self.host, self.agent = "codex", "/root/reviewer"

    @property
    def pm(self):
        return f"{self.host}:{self.owner}"

    @property
    def sha(self):
        return records.digest(records.read_record(self.original))

    def load(self):
        return records.decode(records.read_record(self.original))

    def reviewer(self):
        content = self.load()
        return content["task"] if "task" in content else content["tasks"][-1]

    def write(self, path, value):
        if not isinstance(value, bytes):
            value = json.dumps(value, ensure_ascii=False).encode()
        path.write_bytes(value)
        return {"path": str(path), "sha256": records.digest(value)}

    def update(self, patch):
        body = records.read_record(self.original)
        return cli.publish_task_update(self.original, self.root, records.decode(body), body, records.digest(body), patch)

    def start(self, *, light=False, stage=False, claude=False, isolated=False):
        if claude:
            self.host, self.agent = "claude", "fixture-reviewer"
        source = self.fixture.source if stage else self.fixture.ordinary_source()
        if light:
            authority = _builtin_standards_payload()["standards_contract"]
            source = {"schema_version": 2, "task": source["tasks"][-1], "standards_contract": authority,
                      "approved_gates": []}
            task = source["task"]
            task["verification_commands"] = ["cat src/foundation.py"]
            task.update(workflow_level="Light", audit_surfaces=["standards-conformance"],
                        controlled_document_access=_builtin_standards_payload()["tasks"][0]["controlled_document_access"])
            document = task["controlled_document_access"]["documents"][0]
            document["applies_to"] = ["src/foundation.py"]
            self.scope = {"repositories": [{"path": ".", "base_revision": "base", "head_revision": "head",
                          "diff_fingerprint": records.file_digest(self.root, "src/foundation.py"),
                          "changed_paths": ["src/foundation.py"]}]}
        elif isolated:
            source = self.isolated_candidate(source)
        elif not stage:
            source["tasks"][0]["agent_ref"] = {"host": self.host, "agent_id": "fixture-writer"}
            source = self.fixture.freeze(source)
        request = (source["task"] if light else source["tasks"][-1])["request_id"]
        self.target = {"record": str(self.original), "request_id": request, "task_id": "qa"}
        self.scratch = Path(records.scratch_workspace(self.root, request)["scratch_dir"])
        self.write(self.original, source)
        task_pool.register(self.root, self.pm, str(self.original), self.sha, None)
        claim = task_pool.operate(self.root, self.pm, "claim", CAPACITY, target=self.target, expected=self.sha)
        if claude:
            task_pool.arm_claude_observation(self.root, self.pm, self.target, self.sha)
        task_pool.bind(self.root, self.pm, claim, {"host": self.host, "agent_id": self.agent})
        if light:
            self.update({"tasks": {"qa": {"freeze_qa_scope": self.scope}}})
            writer = _builtin_standards_payload()["tasks"][0]
            writer.update(id="light-writer", workflow_level="Light", state="BUILD_VERIFIED", request_id=request,
                          agent_ref={"host": "codex", "agent_id": "fixture-writer"}, owned_paths=["src/foundation.py"],
                          goal="check module", input_contracts=["input"], output_contracts=["checked module"],
                          acceptance_evidence=["checked"], verification_commands=["cat src/foundation.py"],
                          handoff_assessment={"independent_qa": "required", "documentation": "not_required",
                                              "reason": "fixture review"})
            for document in writer["controlled_document_access"]["documents"]:
                document["applies_to"] = writer["owned_paths"]
            ref = self.write(self.root / "light-writer.json", {"schema_version": 2, "task": writer,
                             "standards_contract": authority, "approved_gates": writer["gates"]})
            task_pool.register(self.root, self.pm, ref["path"], ref["sha256"], None)

    def isolated_candidate(self, source):
        git(self.root, "init", "-b", "main")
        git(self.root, "config", "user.name", "QA settlement fixture")
        git(self.root, "config", "user.email", "workflow-fixture@example.invalid")
        git(self.root, "add", "src", "docs", "platforms")
        git(self.root, "commit", "-m", "fixture baseline")
        base = head(self.root)
        self.execution = self.work / "integration"
        create(self.root, self.execution, base)
        for writer in source["tasks"][:2]:
            checkout = self.work / writer["id"]
            create(self.root, checkout, base)
            relative = writer["owned_paths"][0]
            (checkout / relative).write_text("verified " + writer["id"])
            git(checkout, "add", relative)
            git(checkout, "commit", "-m", writer["id"])
            writer["execution_workspace"] = {"root": str(checkout), "base_revision": base, "head_revision": head(checkout)}
            git(self.execution, "merge", "--no-edit", head(checkout))
        tip = head(self.execution)
        source["worktree_integrations"] = {source["request_id"]: {"root": str(self.execution), "target_base": base,
            "target_branch": "main", "head_revision": tip, "verification": [{"head_revision": tip,
            "command": "fixture-smoke", "log_ref": "fixture:probe", "exit_code": 0}]}}
        self.scope = {"repositories": [scope(self.root, base, tip)]}
        return source

    def proof(self, name, *, fail=False, omitted=None, change=None):
        graph = self.load()
        pack = cli.export_current_task_pack(graph, "qa", root=self.root, record_path=self.original)
        packed = self.write(self.scratch / f"{name}-pack.json", pack)
        receipt = fixtures.handoff(pack, Path(packed["path"]).read_bytes(), scope_ref=getattr(self, "scope", None))
        if "task" in graph and not fail:
            from lib.harness.qa import verification_evidence
            from tests.harness.qa.acceptance_fixtures import rows
            command = pack["task"]["verification_commands"][0]
            run = verification_evidence.run(self.root, self.pm, self.original, self.agent, packed, command, 10)
            ref = run["evidence"]
            target = records.decode(records.read_record(Path(ref["path"])))["snapshot"]["light_target"]
            receipt["review_details"] = {"findings": [], "acceptance": rows(target, ref),
                "verification": [{"command": command, "exit_code": 0,
                                  "log_ref": "verification-run:" + ref["path"] + "@" + ref["sha256"]}]}
        if fail:
            paths = [row["path"] for row in receipt["standards_policy_coverage"]["path_checks"]]
            path = next((name for name in paths if name == "src/foundation.py"), paths[0])
            receipt.update(audit_result="FAIL", review_details={"findings": [{"severity": "P1", "blocking": True,
                "owner_role": "pm" if omitted else "xy-web", "detail": "Fixture blocks acceptance",
                "evidence_refs": [f"file:{path}:1"], "next_step": "Review the current failure"}], "verification": []})
            if omitted:
                coverage = receipt["standards_policy_coverage"]
                coverage["path_checks"][0]["applicable_rule_ids"].append(omitted)
                coverage["rule_checks"].append({**coverage["rule_checks"][0], "rule_id": omitted, "source_anchor": omitted})
        if change:
            change(receipt)
        ref = self.write(self.scratch / f"{name}-result.json", receipt)
        return {"task_pack": packed, "handoff": ref}

    def text(self, proof, *, verdict="PASS"):
        return f"[Audit result] {verdict}\nQA handoff SHA-256: {proof['handoff']['sha256']}"

    def rollout(self, text, *, terminal=True, owner=None, agent=None, new_turn=False):
        agent = agent or self.agent
        file = self.native / f"rollout-2026-12-05T13-00-00-{self.thread}.jsonl"
        turn = str(uuid4())
        events = [{"type": "session_meta", "payload": {"id": self.thread, "cwd": str(self.execution), "agent_path": agent,
                   "source": {"subagent": {"thread_spawn": {"parent_thread_id": owner or self.owner,
                                                               "depth": 1, "agent_path": agent}}}}},
                  {"type": "event_msg", "payload": {"type": "task_started", "turn_id": turn}},
                  {"type": "response_item", "payload": {"type": "message", "role": "assistant", "phase": "final_answer",
                   "content": [{"type": "output_text", "text": text}]}}]
        if terminal:
            events.append({"type": "event_msg", "payload": {"type": "task_complete", "turn_id": turn, "last_agent_message": text}})
        if new_turn:
            events.append({"type": "event_msg", "payload": {"type": "task_started", "turn_id": str(uuid4())}})
        file.write_text("".join(json.dumps(row) + "\n" for row in events))
        return file

    def settle(self, proof=None, **extra):
        expected = extra.pop("expected", self.sha)
        return qa_settlement.settle(self.root, self.pm, self.target, expected, **(proof or {}), **extra)

    def test_full_ui_delivery_survives_new_process_and_exact_settlement(self):
        # 两个生产界面 Writer 共用真实冻结范围。源码演练通过私有 stdin 签收，
        # 分别以不同哈希种子启动新进程，覆盖首次重投影和已读后的独立复核。
        self.start()
        ref = self.reviewer()["agent_ref"]
        issued = task_delivery.issue_bound(self.root, self.pm, {
            "status": "bound", "target": self.target, "agent_ref": ref}, installed=None)
        credential = issued["delivery_credential"]
        command = [sys.executable, "-B", str(fixtures.REPO / "lib/task_pool_cli.py"), "task-read",
                   "--root", str(self.root), "--pm-id", self.pm, "--agent-id", self.agent,
                   "--request-id", self.target["request_id"], "--task-id", "qa"]

        def read(seed):
            return subprocess.run(command, input=credential + "\n", text=True, capture_output=True,
                                  env={**os.environ, "PYTHONHASHSEED": seed}, timeout=30)

        first = read("1")
        self.assertEqual(0, first.returncode, first.stderr)
        result = json.loads(first.stdout)
        self.assertEqual("verified", result["status"])
        self.assertEqual(["feature", "foundation"], [row["id"] for row in result["task_pack"]["reviewed_ui_changes"]])
        duplicate = read("2")
        self.assertEqual((2, ""), (duplicate.returncode, duplicate.stdout))
        self.assertEqual("already_read", json.loads(duplicate.stderr)["reason"])
        _, reference = task_delivery.read_task(self.root, self.pm, self.agent, self.target["request_id"], "qa",
                                                credential, installed=None, verification="compose")
        original = records.read_record(Path(reference["path"]), root=self.root)
        self.assertEqual(reference["sha256"], records.digest(original))
        self.assertEqual(reference["sha256"], result["pack_sha256"])
        self.assertEqual(records.decode(original), result["task_pack"])
        handoff = fixtures.handoff(result["task_pack"], original)
        proof = {"task_pack": reference, "handoff": self.write(self.scratch / "review.json", handoff)}
        settled = self.settle(proof, codex_rollout=self.rollout(self.text(proof)))
        self.assertEqual(("settled", "QA_PASSED"), (settled["status"], settled["state"]), settled)
        self.assertEqual(reference, settled["evidence"]["task_pack"])

    def test_qa_inputs_still_gate_authenticated_read_and_settlement(self):
        self.start(claude=True)
        # 只隔离宿主包来源，原领取、私有凭据、审查范围、验证和正式留存包均走实际入口。
        source = {"source_root": str(self.work), "source_sha256": "a" * 64, "plugin_version": "fixture"}
        self.enterContext(patch.object(task_delivery, "claim_source", autospec=True, return_value=source))
        ref = self.reviewer()["agent_ref"]
        issued = task_delivery.issue_bound(self.root, self.pm, {
            "status": "bound", "target": self.target, "agent_ref": ref,
            "native_creation_evidence": {"host": self.host}}, installed=self.host)
        credential = issued["delivery_credential"]
        with task_pool._index(self.root, self.pm, create=False) as (index, _):
            grant = task_delivery._file(index, ref)
        unread = grant.read_bytes()

        def read(token=credential):
            return task_delivery.read_task(self.root, self.pm, self.agent, self.target["request_id"], "qa",
                                           token, installed=self.host)

        def denied(reason, token=credential):
            with self.assertRaises(task_delivery.DeliveryError) as failure:
                read(token)
            detail = failure.exception.diagnostic()
            self.assertEqual((reason, "unchanged"), (detail["reason"], detail["retained_state"]))
            self.assertTrue(unread == grant.read_bytes())
            for private in (credential, str(self.root), str(self.work), self.agent, self.pm):
                self.assertNotIn(private, json.dumps(detail))
            return detail

        graph = self.original.read_bytes()
        self.write(self.original, {**self.load(), "approved_gates": []})
        denied("credential_unverified", "x" * 43)
        denied("qa_checkpoint_unavailable")
        self.original.write_bytes(graph)
        reviewed = self.root / "src/feature.py"
        content = reviewed.read_bytes()
        reviewed.write_bytes(content + b"changed")
        detail = denied("qa_checkpoint_unavailable")
        reviewed.write_bytes(content)
        self.assertEqual("verified", read()["status"])
        accepted = grant.read_bytes()
        reviewed.write_bytes(content + b"changed")
        blocked = self.settle(installed=self.host)
        self.assertEqual(detail, {key: blocked[key] for key in detail})
        self.assertEqual(graph, self.original.read_bytes())
        self.assertTrue(accepted == grant.read_bytes())

    def test_codex_wait_recovers_once_via_cli_and_the_existing_batch_candidate(self):
        self.start()
        before = self.sha
        proof = self.proof("pass")
        path = self.rollout(self.text(proof), terminal=False)
        pending = self.settle(proof, codex_rollout=path)
        self.assertEqual(pending, self.settle(proof, codex_rollout=path))
        self.assertEqual(("waiting", "RUNNING", True, before),
                         (pending["status"], pending["state"], pending["active"], self.sha))
        self.rollout(self.text(proof))
        metadata, events = path.read_bytes().split(b"\n", 1)
        large = b'{"type":"event_msg","payload":{"text":"' + b"a" * (4 * 1024 * 1024) + b'"}}\n'
        path.write_bytes(metadata + b"\n" + large + events)
        args = ["settle-qa-result", "--root", str(self.root), "--pm-id", self.pm, "--record", str(self.original),
                "--request-id", self.target["request_id"], "--task-id", "qa", "--expect-sha256", before,
                "--codex-rollout", str(path)]
        for key, ref in proof.items():
            flag = key.replace("_", "-")
            args.extend(["--" + flag, ref["path"], "--" + flag + "-sha256", ref["sha256"]])
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(0, pool_cli.main(args), err.getvalue())
        settled = json.loads(out.getvalue())
        self.assertEqual(("settled", "QA_PASSED", self.sha), (settled["status"], settled["state"], settled["record_sha256"]), settled)
        self.assertEqual("prepare_batch_report", settled["next_action"])
        self.assertEqual(task_pool.batch_reports(self.root, self.pm, self.target["request_id"])["candidates"],
                         settled["batch_candidates"])
        for reference in proof.values():
            Path(reference["path"]).unlink()
        replay = self.settle(expected=before)
        self.assertEqual({**settled, "status": "replayed"}, replay)
        selected = [{key: row[key] for key in ("record", "task_id", "sha256")} for row in settled["batch_candidates"]]
        saved = task_pool.prepare_batch_report(self.root, self.pm, self.target["request_id"], selected)["report"]
        replay = self.settle(expected=before)
        self.assertEqual("recover_batch_report", replay["next_action"])
        self.assertEqual([saved["report_id"]], [row["report_id"] for row in replay["batch_reports"]])

    def test_two_same_sha_attempts_publish_one_result(self):
        self.start()
        before = self.sha
        proof = self.proof("concurrent")
        path = self.rollout(self.text(proof))
        entered, release = Event(), Event()
        publish = records.publish
        count = []

        def hold_publication(*args, **kwargs):
            entered.set()
            if not release.wait(10):
                raise AssertionError("fixture never released the original publication")
            count.append(1)
            return publish(*args, **kwargs)

        with patch.object(records, "publish", side_effect=hold_publication), ThreadPoolExecutor() as executor:
            first = executor.submit(self.settle, proof, expected=before, codex_rollout=path)
            try:
                self.assertTrue(entered.wait(10))
                with self.assertRaises(BlockingIOError):
                    self.settle(proof, expected=before, codex_rollout=path)
                self.assertEqual(before, self.sha)
            finally:
                release.set()
            self.assertEqual("settled", first.result(timeout=10)["status"])
        self.assertEqual([1], count)
        self.assertEqual("replayed", self.settle(expected=before)["status"])

    def test_stale_pack_native_identity_approval_scope_and_cas_preserve_the_original(self):
        self.start()
        proof = self.proof("first")
        text = self.text(proof)
        before = self.sha
        for args, reason in (({"owner": str(uuid4())}, "parent"), ({"agent": "/root/other"}, "child"),
                             ({"new_turn": True}, "latest completed")):
            result = self.settle(proof, codex_rollout=self.rollout(text, **args))
            self.assertIn(reason, result["reason"])
            self.assertEqual(before, self.sha)
        path = self.rollout(self.text(proof, verdict="FAIL"))
        self.assertIn("different QA verdict", self.settle(proof, codex_rollout=path)["reason"])
        path = self.rollout(text)
        self.assertIn("record fingerprint", self.settle(proof, expected="a" * 64, codex_rollout=path)["reason"])
        bad = {**proof, "handoff": {**proof["handoff"], "sha256": "a" * 64}}
        self.assertIn("fingerprint changed", self.settle(bad, codex_rollout=path)["reason"])
        with self.assertRaisesRegex(ValueError, "registered"):
            qa_settlement.settle(self.root, "codex:other", self.target, before, **proof, codex_rollout=path)
        changed = self.root / "src/foundation.py"
        original = changed.read_bytes()
        changed.write_text("different reviewed content")
        self.assertIn("scope", self.settle(proof, codex_rollout=path)["reason"])
        self.assertEqual(before, self.sha)
        changed.write_bytes(original)
        authority = self.load()
        authority["approved_gates"] = []
        self.write(self.original, authority)
        revoked = self.sha
        self.assertIn("approvals", self.settle(proof, codex_rollout=path)["reason"])
        self.assertEqual(revoked, self.sha)

    def test_blocking_finding_precedes_shared_hard_rule_for_same_role_writers(self):
        self.fixture.source["tasks"][1]["agent_ref"] = {"host": self.host, "agent_id": "fixture-feature"}
        self.start()

        def target_feature(receipt):
            receipt["review_details"]["findings"][0]["evidence_refs"] = ["file:src/feature.py:1"]
            checks = receipt["standards_policy_coverage"]["rule_checks"]
            shared = next(check for check in checks if check["severity"] == "hard")
            self.assertCountEqual(["src/foundation.py", "src/feature.py"], shared["affected_paths"])
            shared["disposition"] = "fail"

        proof = self.proof("shared-rule", fail=True, change=target_feature)
        result = self.settle(proof, codex_rollout=self.rollout(self.text(proof, verdict="FAIL")))
        self.assertEqual("review_writer_rework", result["next_action"], result)
        action, = result["rework"]
        self.assertEqual("feature", action["task_id"])
        self.assertEqual({**proof, "reviewer_id": "qa", "affected_path": "src/feature.py", "finding_index": 0},
                         action["rework_from_qa"])

    def test_full_fail_has_atomic_authority_and_can_return_the_exact_writer_for_rework(self):
        self.start()
        proof = self.proof("fail", fail=True)
        path = self.rollout(self.text(proof, verdict="FAIL"))
        before = self.sha
        publish = records.publish

        def lose_after_prepare(*args, **kwargs):
            raise OSError("fixture interrupted before atomic replacement")

        with patch.object(records, "publish", side_effect=lose_after_prepare):
            blocked = self.settle(proof, codex_rollout=path)
        self.assertIn("interrupted", blocked["reason"])
        self.assertEqual(before, self.sha)
        # A legacy state-only failure cannot adopt an uncommitted prepared native receipt.
        self.update({"tasks": {"qa": {"set": {"state": "FAILED"}}}})
        bare = self.settle(expected=before)
        self.assertEqual("blocked", bare["status"], bare)
        self.assertNotIn(qa_settlement.FULL_FAIL_FIELD, self.load())
        self.update({"tasks": {"qa": {"set": {"state": "RUNNING"}}}})
        proof = self.proof("fail-current", fail=True)
        path = self.rollout(self.text(proof, verdict="FAIL"))
        before = self.sha

        def lose_after_commit(*args, **kwargs):
            publish(*args, **kwargs)
            raise OSError("fixture lost successful response")

        with patch.object(records, "publish", side_effect=lose_after_commit):
            blocked = self.settle(proof, codex_rollout=path)
        self.assertIn("lost", blocked["reason"])
        replay = self.settle(expected=before)
        self.assertEqual(("replayed", "FAILED", "review_writer_rework"),
                         (replay["status"], replay["state"], replay.get("next_action")), replay)
        self.assertEqual(1, len(self.load()[qa_settlement.FULL_FAIL_FIELD]))
        action, = replay["rework"]
        self.update({"tasks": {action["task_id"]: {"rework_from_qa": action["rework_from_qa"]}}})
        self.assertEqual(("DECLARED", 1), (self.load()["tasks"][0]["state"], self.load()["tasks"][0]["task_revision"]))
        self.assertEqual(1, len(self.load()[qa_settlement.FULL_FAIL_FIELD]))

    def test_light_same_reviewer_uses_current_pass_after_formal_standards_supplement(self):
        self.start(light=True)
        old_pass = self.proof("old-pass")
        failure = self.proof("omitted", fail=True, omitted="eng-common-009")
        fail = self.settle(failure, codex_rollout=self.rollout(self.text(failure, verdict="FAIL")))
        self.assertEqual(("settled", "FAILED"), (fail["status"], fail["state"]), fail)
        self.assertEqual("review_qa_standards_supplement", fail["next_action"])
        self.assertEqual(failure, self.reviewer()["qa_failure_receipt"])
        supplement = self.write(self.scratch / "supplement.json", failure)
        task_pool.supplement_qa_standards(self.root, self.pm, self.target, self.sha, Path(supplement["path"]))
        self.update({"tasks": {"qa": {"set": {"state": "RUNNING"}}}})
        stale = self.settle(old_pass, codex_rollout=self.rollout(self.text(old_pass)))
        self.assertIn("original registered Light Reviewer", stale["reason"])
        latest = self.proof("new-pass")
        result = self.settle(latest, codex_rollout=self.rollout(self.text(latest)))
        self.assertEqual(("settled", "QA_PASSED"), (result["status"], result["state"]), result)
        self.assertEqual(fail["scope_fingerprint"], self.reviewer()["request_receipt"]["scope_fingerprint"])
        self.assertEqual(failure, self.reviewer()["qa_failure_receipt"])

    def test_foundation_receipt_is_intermediate_and_replayable(self):
        self.start(stage=True)
        before = self.sha
        proof = self.proof("foundation")
        result = self.settle(proof, codex_rollout=self.rollout(self.text(proof)))
        self.assertEqual(("settled", "foundation", "DECLARED", "continue_foundation"),
                         (result["status"], result.get("stage"), result["state"], result.get("next_action")), result)
        self.assertTrue(foundation.valid_receipt(self.load(), self.reviewer(), root=self.root))
        self.assertEqual([], task_pool.batch_reports(self.root, self.pm, self.target["request_id"])["candidates"])
        self.assertEqual("replayed", self.settle(expected=before)["status"])

    def test_foundation_second_fail_preserves_first_receipt_across_rework_and_cas_failure(self):
        writer_ref = {"host": "codex", "agent_id": "fixture-original-writer"}
        self.fixture.source["tasks"][0]["agent_ref"] = writer_ref
        self.start(stage=True)
        first_proof = self.proof("foundation-first", fail=True)
        first_expected = self.sha
        first = self.settle(first_proof, codex_rollout=self.rollout(self.text(first_proof, verdict="FAIL")))
        self.assertEqual(("settled", "review_writer_rework"), (first["status"], first["next_action"]), first)
        first_sha = self.sha
        first_entry, = self.load()[qa_settlement.FULL_FAIL_FIELD].items()
        first_key, first_receipt = first_entry
        first_seal, = (self.work / "state").glob(f"projects/*/*/qa-result-{first_key}.json")
        first_seal_bytes = first_seal.read_bytes()
        first_evidence_bytes = {key: records.read_record(Path(ref["path"])) for key, ref in first_proof.items()}
        self.assertEqual("replayed", self.settle(expected=first_expected)["status"])

        action, = first["rework"]
        writer = action["task_id"]
        self.update({"tasks": {writer: {"rework_from_qa": action["rework_from_qa"]}}})
        self.update({"tasks": {writer: {"set": {"state": "RUNNING"}}}})
        revised_writer = {"revision": 1, "agent_ref": writer_ref}
        self.update({"tasks": {writer: {"ack_revision": {**revised_writer,
                     "delivery_source": "native:fixture-delivery", "ack_source": "native:fixture-ack"}}}})
        (self.root / "src/foundation.py").write_text("foundation-current-rework", encoding="utf-8")
        self.update({"tasks": {writer: {"set": {"state": "BUILD_VERIFIED"}, "revision_result": {
                     **revised_writer, "source": "native:fixture-build-result"}}}})
        self.update({"tasks": {"qa": {"set": {"state": "RUNNING"}}}})
        self.assertIsNone(self.reviewer().get("qa_review_revision"))
        current_sha = self.sha
        stale = self.settle(first_proof, codex_rollout=self.rollout(self.text(first_proof, verdict="FAIL")))
        self.assertEqual("blocked", stale["status"], stale)
        self.assertEqual(current_sha, self.sha)

        second_proof = self.proof("foundation-second", fail=True)
        second_rollout = self.rollout(self.text(second_proof, verdict="FAIL"))
        with patch.object(records, "publish", side_effect=OSError("fixture interrupted before original CAS")):
            blocked = self.settle(second_proof, codex_rollout=second_rollout)
        self.assertIn("fixture interrupted", blocked["reason"])
        self.assertEqual((current_sha, {first_key: first_receipt}, first_seal_bytes),
                         (self.sha, self.load()[qa_settlement.FULL_FAIL_FIELD], first_seal.read_bytes()))

        second = self.settle(second_proof, codex_rollout=second_rollout)
        self.assertEqual(("settled", "FAILED", "review_writer_rework"),
                         (second["status"], second["state"], second["next_action"]), second)
        self.assertNotEqual(first["scope_fingerprint"], second["scope_fingerprint"])
        receipts = self.load()[qa_settlement.FULL_FAIL_FIELD]
        self.assertEqual((2, first_receipt, first_seal_bytes), (len(receipts), receipts[first_key], first_seal.read_bytes()))
        self.assertEqual(first_evidence_bytes, {key: records.read_record(Path(ref["path"]))
                                                for key, ref in first_proof.items()})
        final_sha = self.sha
        for expected in (current_sha, final_sha):
            self.assertEqual({**second, "status": "replayed"}, self.settle(expected=expected))
        for expected in (first_expected, first_sha):
            self.assertEqual("blocked", self.settle(expected=expected)["status"])
        self.assertEqual("blocked", self.settle(first_proof, expected=final_sha)["status"])
        self.assertEqual(final_sha, self.sha)

    def test_rejects_full_failure_without_its_original_pack_fingerprint(self):
        self.fixture.source["tasks"][0]["agent_ref"] = {"host": "codex", "agent_id": "fixture-original-writer"}
        self.start(stage=True)
        expected = self.sha
        proof = self.proof("previous-format", fail=True)
        result = self.settle(proof, codex_rollout=self.rollout(self.text(proof, verdict="FAIL")))
        self.assertEqual("settled", result["status"], result)

        graph = self.load()
        (key, previous), = graph[qa_settlement.FULL_FAIL_FIELD].items()
        seal_path, = (self.work / "state").glob(f"projects/*/*/qa-result-{key}.json")
        seal = records.decode(seal_path.read_bytes())
        # 将临时夹具还原为上一候选写出的原图和封存格式，两份记录仍指向同一证据。
        previous["identity"].pop(qa_settlement.FAIL_PACK_FINGERPRINT)
        old_key = qa_settlement._key(previous["identity"])
        graph[qa_settlement.FULL_FAIL_FIELD] = {old_key: previous}
        published = self.write(self.original, qa_settlement._graph_bytes(graph))
        seal.update(identity=previous["identity"], full_fail_receipt=previous, published_sha256=published["sha256"])
        old_seal_path = seal_path.with_name(f"qa-result-{old_key}.json")
        task_pool._save(old_seal_path, seal)
        old_seal = old_seal_path.read_bytes()
        replay = self.settle(expected=expected)
        self.assertEqual("blocked", replay["status"], replay)
        self.assertIn("requires its original pack fingerprint", replay["reason"])
        self.assertEqual((published["sha256"], {old_key: previous}, old_seal),
                         (self.sha, self.load()[qa_settlement.FULL_FAIL_FIELD], old_seal_path.read_bytes()))

    def test_isolated_request_receipt_requires_the_actual_current_integration_diff(self):
        self.start(isolated=True)
        before = self.sha
        wrong = self.proof("isolated-wrong", change=lambda receipt: receipt["review_method"]["scope_ref"]
                           ["repositories"][0].update(diff_fingerprint="a" * 64))
        rejected = self.settle(wrong, codex_rollout=self.rollout(self.text(wrong)))
        self.assertIn("actual complete integration diff", rejected["reason"])
        self.assertEqual(before, self.sha)
        proof = self.proof("isolated")
        settled = self.settle(proof, codex_rollout=self.rollout(self.text(proof)))
        self.assertEqual(("settled", "QA_PASSED"), (settled["status"], settled["state"]), settled)
        self.assertIn("writer_contract_fingerprint", self.reviewer()["request_receipt"])

    def _claude_foreground_review(self):
        self.start(claude=True)
        proof = self.proof("continued")
        event = {"cwd": str(self.root), "session_id": self.owner}
        task_pool.observe_claude({**event, "hook_event_name": "PostToolUse", "tool_name": "Agent",
                                  "tool_use_id": "startup", "tool_response": {"agentId": self.agent,
                                  "status": "completed", "content": "READY"}}, project_dir=str(self.root))
        self.assertEqual("waiting", self.settle(proof)["status"])
        parent = self.root / (self.owner + ".jsonl")
        child = parent.parent / self.owner / "subagents" / f"agent-{self.agent}.jsonl"
        stop = {**event, "hook_event_name": "SubagentStop", "agent_id": self.agent,
                "transcript_path": str(parent), "agent_transcript_path": str(child),
                "last_assistant_message": self.text(proof)}
        task_pool.observe_claude(stop, project_dir=str(self.root))
        return proof, stop

    def test_claude_foreground_ready_then_same_reviewer_handoff(self):
        proof, stop = self._claude_foreground_review()
        task_pool.observe_claude(stop, project_dir=str(self.root))
        self.assertEqual("QA_PASSED", self.settle(proof)["state"])

    def test_claude_foreground_ready_then_conflicting_reviewer_handoff(self):
        proof, stop = self._claude_foreground_review()
        before = self.sha
        failed = self.proof("contradiction", fail=True)
        task_pool.observe_claude({**stop, "last_assistant_message": self.text(failed, verdict="FAIL")},
                                 project_dir=str(self.root))
        result = self.settle(proof)
        self.assertIn("conflicting native completion", result["reason"])
        self.assertEqual(("RUNNING", before), (result["state"], self.sha))

    def test_claude_current_foreground_batch_settles_without_native_closeout(self):
        self.start(claude=True)
        proof = self.proof("claude")
        event = {"cwd": str(self.root), "session_id": self.owner, "hook_event_name": "PostToolUse",
                 "tool_name": "Agent", "tool_use_id": "current", "tool_response": {"agentId": self.agent,
                   "status": "completed", "content": [{"type": "text", "text": self.text(proof)}]}}
        self.assertEqual("waiting", self.settle(proof)["status"])
        task_pool.observe_claude(event, project_dir=str(self.root))
        result = self.settle(proof)
        self.assertEqual(("settled", "QA_PASSED"), (result["status"], result["state"]), result)
        self.assertIn("completion", result["evidence"]["native"])
        self.assertEqual("deferred", task_pool.claude_observation(self.root, self.pm, self.target)["status"])
