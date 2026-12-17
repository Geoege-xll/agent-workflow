"""Run the shared Writer handoff through real originals and isolated native-shape fixtures."""

from contextlib import redirect_stdout, redirect_stderr
from copy import deepcopy
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from tests.harness.task_graph.test_scheduler_boundaries import no_document_change
from lib.delivery import qa_handoff_cli, writer_native_receipts
from lib.delivery.worktree_cli import diff_bytes, git, head, scope
from lib.harness.dispatch import pool_cli, qa_settlement, task_delivery, task_pool, writer_to_qa
from lib.harness.qa.foundation import _scoped_content
from lib.harness.task_graph import cli, records
from lib.harness.task_graph.model import TaskGraphError
from tests.harness.qa.acceptance_fixtures import rows, self_check
from tests.harness.qa.test_foundation_qa import graph as foundation_graph, working_root
from tests.harness.task_graph.test_scheduler_boundaries import v2_task
from tests.harness.task_graph.test_task_graph_records import graph


CAPACITY = {"configured_subagents": 4, "configured_writers": 2, "host_available_subagents": 2}

BUILD = {"run": "test -s src/one && python3 -c 'print(123);print(456);print(789)'", "expected": "exit 0"}
CHECKS = [BUILD, {"run": "fixture-negative", "expected": "exit 3", "inputs": ["src/one"]}]


def writer_graph(root, *, second=False, light=False, web=False):
    source = graph()
    source.update(active_paths=[], active_semantic_locks=[])
    authority = {"docs/STANDARDS.md": b"# Fixture standards\n\n- [General](standards/GENERAL.md)\n",
                 "docs/standards/GENERAL.md": b"# General\n\n- [eng-common-001] [hard] Verify fixture.\n"}
    if web:
        web_leaf = "docs/standards/WEB.md"
        authority[web_leaf] = b"# Web fixture\n\n- [eng-web-001] [hard] Check current browser behavior.\n"
        authority["docs/STANDARDS.md"] += b"- [Web](standards/WEB.md)\n"
        source["standards_contract"]["leaves"].append({"path": web_leaf, "domain": "engineering",
                                                      "content_fingerprint": records.digest(authority[web_leaf]),
                                                      "rule_ids": ["eng-web-001"]})
    for name, body in authority.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    source["standards_contract"]["index_fingerprint"] = records.digest(authority["docs/STANDARDS.md"])
    for leaf in source["standards_contract"]["leaves"]:
        if leaf["path"] in authority:
            leaf["content_fingerprint"] = records.digest(authority[leaf["path"]])
    writer = source["tasks"][0]
    for document in writer["controlled_document_access"]["documents"]:
        if document["path"] in authority:
            document["content_fingerprint"] = records.digest(authority[document["path"]])
    writer["verification_commands"] = deepcopy(CHECKS)
    qa = v2_task({"id": "qa", "request_id": writer["request_id"], "task_type": "qa", "state": "DECLARED",
                  "depends_on": [], "blocks": [], "gates": [], "owned_paths": [], "semantic_locks": [],
                  "audit_surfaces": ["standards-conformance"]})
    if second:
        neighbor = deepcopy(writer)
        neighbor.update(id="second", agent_alias="second-backend", owned_paths=["src/two"], semantic_locks=[])
        for document in neighbor["controlled_document_access"]["documents"]:
            document["applies_to"] = neighbor["owned_paths"]
        source["tasks"].append(neighbor)
        observer = v2_task({"id": "foreign", "request_id": "another-request", "task_type": "read_only",
                            "state": "DECLARED", "owned_paths": [], "gates": [], "depends_on": [], "blocks": [],
                            "semantic_locks": []})
        source["tasks"].append(observer)
    if not light:
        source["tasks"].append(qa)
        return source, None
    standalone = []
    for task in (writer, qa):
        task["workflow_level"] = "Light"
        task.pop("controlled_document_projection", None)
        standalone.append({"schema_version": 2, "task": task, "standards_contract": source["standards_contract"],
                           "approved_gates": source["approved_gates"] if task == writer else []})
    return standalone


class WriterQAHandoffTest(unittest.TestCase):
    def setUp(self):
        work = Path(self.enterContext(tempfile.TemporaryDirectory(dir=os.environ.get("AWF_TEST_SCRATCH")))).resolve()
        (work / "state").mkdir(mode=0o700)
        self.enterContext(patch.dict(os.environ, {task_pool.STATE_HOME_ENV: str(work / "state")}))
        # 这些夹具通过源码入口交付；外层验证器的实体插件不能充当其受管来源。
        os.environ.pop("AGENT_WORKFLOW_PLUGIN_ROOT", None)
        self.root = work / "project"
        self.root.mkdir()
        self.execution = self.root
        self.enterContext(working_root(self.root))
        (self.root / "src").mkdir()
        self.enterContext(patch.object(writer_native_receipts, "_codex_sessions", return_value=work / "native-sessions"))
        self.native = work / "native-sessions" / "2026/12/05"
        self.native.mkdir(parents=True)
        self.host, self.owner, self.agent = "codex", str(uuid4()), "/root/writer"
        self.child = str(uuid4())
        self.request = "request-1"
        self.pm = self.host + ":" + self.owner
        self.original = self.root / "record.json"
        self.target = {"record": str(self.original), "request_id": self.request, "task_id": "api"}
        self.scratch = Path(records.scratch_workspace(self.root, self.request)["scratch_dir"])

    def load(self):
        return records.decode(records.read_record(self.original))

    def writer(self):
        source = self.load()
        return source["task"] if "task" in source else source["tasks"][0]

    def start(self, *, second=False, light=False, assessment=None, supplemental=False, foundation=False, isolated=False,
              web=False, checks=None, reviewer_checks=None, owned=None):
        if foundation:
            source, qa = foundation_graph(self.root), None
            self.request = source["request_id"]
            self.target["request_id"] = self.request
            self.scratch = Path(records.scratch_workspace(self.root, self.request)["scratch_dir"])
            base, feature, reviewer = source["tasks"]
            base.update(id="api", owned_paths=["src/one"], state="DECLARED", verification_commands=deepcopy(CHECKS))
            base["verification_commands"][0]["probe"] = {"platform": "web", "tool": "project-e2e",
                "interaction": "123", "visual": "456", "accessibility": "789"}
            for document in base["controlled_document_access"]["documents"]:
                document["applies_to"] = base["owned_paths"]
            feature["depends_on"] = ["api"]
            reviewer["foundation_task_id"] = "api"
        else:
            source, qa = writer_graph(self.root, second=second, light=light, web=web)
        if supplemental:
            primary = deepcopy(source)
            source["tasks"].pop()
            writer = primary["tasks"][0]
            writer.update(id="primary", agent_alias="primary-writer", owned_paths=["src/two"],
                          state="BUILD_VERIFIED", semantic_locks=[])
            for document in writer["controlled_document_access"]["documents"]:
                document["applies_to"] = writer["owned_paths"]
            self.review_original = self.root / "review.json"
            self.review_original.write_text(json.dumps(primary))
            task_pool.register(self.root, self.pm, str(self.review_original), records.digest(self.review_original.read_bytes()), None)
        if assessment:
            source["task"]["handoff_assessment"] = {"independent_qa": assessment, "documentation": "not_required",
                                                     "reason": "fixture risk assessment"}
        if checks is not None:
            (source["task"] if light else source["tasks"][0])["verification_commands"] = checks
        if owned is not None:
            writer = source["task"] if light else source["tasks"][0]
            writer["owned_paths"] = owned
            for document in writer["controlled_document_access"]["documents"]:
                document["applies_to"] = owned
        if reviewer_checks is not None:
            (qa["task"] if light else source["tasks"][-1])["verification_commands"] = reviewer_checks
        git(self.root, "init", "-b", "main")
        git(self.root, "config", "user.name", "Fixture")
        git(self.root, "config", "user.email", "fixture@example.invalid")
        if isolated:
            git(self.root, "add", "--", "docs")
        git(self.root, "commit", "--allow-empty", "-m", "baseline")
        base = head(self.root)
        if isolated:
            self.execution = self.root.parent / "writer-tree"
            integration = self.root.parent / "integration-tree"
            git(self.root, "worktree", "add", "--detach", str(self.execution), base)
            git(self.root, "worktree", "add", "--detach", str(integration), base)
            (self.execution / "src").mkdir()
        (self.execution / "src/one").write_text("delivered fixture\n")
        git(self.execution, "add", "--", "src/one")
        git(self.execution, "commit", "-m", "delivery")
        tip = head(self.execution)
        if isolated:
            source["tasks"][0]["execution_workspace"] = {"root": str(self.execution), "base_revision": base,
                                                           "head_revision": tip}
            source["worktree_integrations"] = {self.request: {"root": str(integration), "target_branch": "main",
                "target_base": base, "head_revision": None, "verification": []}}
        self.original.write_text(json.dumps(source))
        task_pool.register(self.root, self.pm, self.target["record"], self.sha, None)
        if light and assessment == "required":
            original = self.root / "light-reviewer.json"
            original.write_text(json.dumps(qa))
            task_pool.register(self.root, self.pm, str(original), records.digest(original.read_bytes()), None)
        self.scope = self.write("scope.json", {"repositories": [scope(self.root, base, tip)]})
        self.standards = self.write("standards.json", [{k: v for k, v in leaf.items() if k != "domain"}
                                    for leaf in source["standards_contract"]["leaves"]])
        self.claim = task_pool.operate(self.root, self.pm, "claim", CAPACITY, target=self.target, expected=self.sha)
        if self.host == "claude":
            self.batch = task_pool.arm_claude_observation(self.root, self.pm, self.target, self.sha)["batch_id"]
        self.identity = {"host": self.host, "agent_id": self.agent}
        task_pool.bind(self.root, self.pm, self.claim, self.identity)
        self.verification = self.make_verification()

    @property
    def sha(self):
        return records.digest(records.read_record(self.original))

    def write(self, name, value):
        path = self.scratch / name
        body = json.dumps(value).encode() if not isinstance(value, bytes) else value
        path.write_bytes(body)
        return {"path": str(path), "sha256": records.digest(body)}

    def make_verification(self, name="verification.json", **override):
        task = self.writer()
        pack = cli.export_current_task_pack(self.load(), "api", root=self.root, record_path=self.original)
        receipt = {"schema_version": 1, "project": str(self.root), "pm_id": self.pm, **self.target,
                   "agent_ref": self.identity, "claim_basis_sha256": self.claim["previous_sha256"],
                   "task_revision": task.get("task_revision"), "task_pack": self.write("writer-pack.json", pack),
                   "files": {"src/one": _scoped_content(self.execution, "src/one")}, "checks": [
                       {"command": "fixture-build", "exit_code": 0, "output": self.write("build.log", b"fixture\n" * 10000)},
                       {"command": "fixture-negative", "expected": "exit 3", "exit_code": 3,
                        "inputs": {"src/one": records.file_digest(self.execution, "src/one")},
                        "output": self.write("negative.log", b"fixture intentional exit 3\n")}]}
        receipt.update(override)
        plan = task["verification_commands"][0]
        if ("checks" not in override and (not task.get("task_revision") or task.get("revision_ack"))
                and isinstance(plan, dict)
                and plan["run"] == BUILD["run"]):
            from lib.harness.qa import verification_evidence
            run = verification_evidence.run(self.root, self.pm, self.original, self.agent, receipt["task_pack"],
                                            BUILD["run"], 10)
            receipt["checks"][0] = {**run["check"], "run_evidence": run["evidence"]}
        if receipt["checks"] and "run_evidence" in receipt["checks"][0]:
            receipt["self_review"] = self_check(pack, receipt)
        return self.write(name, receipt)

    def rollout(self, *, completed=True, final=True, child=None, owner=None, verification=None, new_turn=False,
                segment=None):
        child = child or self.child
        verification = verification or self.verification
        text = "## Build-verify\nWriter verification SHA-256: " + verification["sha256"]
        suffix = f"_{segment}" if segment else ""
        path = self.native / f"rollout-2026-12-05T13-00-00-{child}{suffix}.jsonl"
        payload = {"id": child, "cwd": str(self.execution), "agent_path": self.agent, "source": {"subagent": {
            "thread_spawn": {"parent_thread_id": owner or self.owner, "depth": 1, "agent_path": self.agent}}}}
        if segment:
            payload.update(session_id=child, history_mode="paginated",
                           history_base={"thread_id": str(uuid4()), "end_ordinal_exclusive": 42,
                                         "end_byte_offset": 4096})
        turn = str(uuid4())
        lines = [{"type": "session_meta", "payload": payload},
                 {"type": "event_msg", "payload": {"type": "task_started", "turn_id": turn}},
                 {"type": "response_item", "payload": {"type": "message", "role": "assistant",
                    "phase": "final_answer" if final else "commentary", "content": [{"type": "output_text", "text": text}]}}]
        if completed:
            lines.append({"type": "event_msg", "payload": {"type": "task_complete", "turn_id": turn, "last_agent_message": text}})
        if new_turn:
            lines.append({"type": "event_msg", "payload": {"type": "task_started", "turn_id": str(uuid4())}})
        path.write_text("".join(json.dumps(line) + "\n" for line in lines))
        return path

    def advance(self, **values):
        options = {"verification": self.verification, "scope": self.scope, "standards": self.standards,
                   "expected": self.sha, **values}
        return writer_to_qa.advance(self.root, self.pm, self.target, **options)

    def read_delivery(self, target, agent):
        binding = {"status": "bound", "target": target, "agent_ref": {"host": self.host, "agent_id": agent}}
        result = task_delivery.issue_bound(self.root, self.pm, binding, installed=None)
        self.assertIn("delivery_credential", result)
        token = result["delivery_credential"]
        return token, task_delivery.read_task(self.root, self.pm, agent, self.request, target["task_id"],
                                              token, installed=None)

    def delivery_cli(self, task_id, token, action, *options):
        # 源码入口即使使用 Codex 形状的 PM，也必须按原合同通过私有 stdin 授权。
        argv = ["qa_handoff_cli.py", action, "--pm-id", self.pm, "--agent-id", self.agent,
                "--request-id", self.request, "--task-id", task_id, *options]
        output, err = StringIO(), StringIO()
        with (patch("sys.argv", argv), patch("sys.stdin", StringIO(token + "\n")),
              redirect_stdout(output), redirect_stderr(err)):
            code = qa_handoff_cli.main()
        self.assertFalse(token in output.getvalue() + err.getvalue(), "delivery credential echoed")
        self.assertEqual(0, code, err.getvalue())
        return json.loads(output.getvalue())

    def run_delivery(self, command, *paths, delivery=None):
        if delivery is None:
            # 单文件夹具在正式签收后实际改写并提交，审查范围使用这次提交的真实差异。
            self.assertEqual(("src/one",), paths)
            delivery = self.read_delivery(self.target, self.agent)
            base = head(self.root)
            (self.root / "src/one").write_text("verified delivery\n")
            git(self.root, "add", "--", "src/one")
            git(self.root, "commit", "-m", "signed fixture delivery")
            self.scope = self.write("scope.json", {"repositories": [scope(self.root, base, head(self.root))]})
        token, writer = delivery
        reading = self.delivery_cli("api", token, "read-standards")
        repeated = self.delivery_cli("api", token, "read-standards", "--known-reading", reading["sha256"])
        self.assertEqual({"status": "unchanged", "sha256": reading["sha256"]}, repeated)
        options = ["--check-command", command]
        for name in paths:
            options.extend(("--changed-path", name))
        verification = self.delivery_cli("api", token, "run-verification", *options)["writer_verification"]
        self.assertEqual(writer["pack_sha256"], verification["task_pack"]["sha256"])
        self.assertEqual(0, verification["checks"][0]["exit_code"])
        verification["self_review"] = self_check(writer["task_pack"], verification)
        self.assertEqual(reading["sha256"], verification["self_review"]["project_read"]["sha256"])
        self.verification = self.write("result.json", verification)
        return verification

    def test_committed_patch_target_cannot_hide_behind_clean_worktree_or_material_name(self):
        command = "test -s src/one"
        self.start(owned=["report.patch"], checks=[command])
        delivery = self.read_delivery(self.target, self.agent)
        (self.root / "report.patch").write_bytes(diff_bytes(self.root, "HEAD~", "HEAD"))
        self.run_delivery(command, "report.patch", delivery=delivery)
        before = self.sha
        result = self.advance(codex_rollout=self.rollout(), scope=None)
        self.assertIn("outside its ownership", result["writer"]["reason"])
        self.assertEqual(("RUNNING", before), (self.writer()["state"], self.sha))

    def test_git_rename_and_delete_require_both_endpoints_in_original_verification(self):
        new, gone = "src/--特殊 名\t换行\n.py", "src/remove.py"
        owned = ["src/one", new, gone, "change.diff"]
        command = "python3 -c 'from pathlib import Path; assert next(Path(\"src\").glob(\"*.py\")).read_text().strip() == \"delivered fixture\"'"
        self.start(owned=owned, checks=[command])
        (self.root / gone).write_text("removed\n")
        git(self.root, "add", "--", gone)
        git(self.root, "commit", "-m", "deletion baseline")
        delivery = self.read_delivery(self.target, self.agent)
        (self.root / "src/one").rename(self.root / new)
        (self.root / gone).unlink()
        git(self.root, "add", "-A", "--", "src")
        (self.root / "change.diff").write_bytes(git(self.root, "diff", "--cached", "-M"))
        index = (self.root / ".git/index").read_bytes()
        verification = self.run_delivery(command, *owned, delivery=delivery)
        before = self.sha
        for missing in ("src/one", gone, new):
            with self.subTest(missing=missing):
                partial = deepcopy(verification)
                del partial["files"][missing]
                self.verification = self.write("partial.json", partial)
                denied = self.advance(codex_rollout=self.rollout(), scope=None)
                self.assertIn("actual delivered path", denied["writer"]["reason"])
                self.assertEqual(before, self.sha)
        self.verification = self.write("result.json", verification)
        result = self.advance(codex_rollout=self.rollout(), scope=None)
        self.assertEqual("BUILD_VERIFIED", result["writer"]["state"], result)
        self.assertEqual(index, (self.root / ".git/index").read_bytes())

    def assert_structural_check_rejected(self, command):
        self.start(owned=["src/one", "change.patch"], checks=[{"run": command, "expected": "exit 0"}])
        delivery = self.read_delivery(self.target, self.agent)
        (self.root / "src/one").write_text("updated\n")
        (self.root / "change.patch").write_bytes(diff_bytes(self.root, "HEAD"))
        self.run_delivery(command, "src/one", "change.patch", delivery=delivery)
        before = self.sha
        result = self.advance(codex_rollout=self.rollout(), scope=None)
        self.assertIn("build/run evidence", result["writer"]["reason"])
        self.assertEqual(("RUNNING", before), (self.writer()["state"], self.sha))

    def test_structural_checks_cannot_verify_applied_source_or_replace_original_run(self):
        self.assert_structural_check_rejected("git diff --check HEAD && git apply -R --check change.patch")

    def test_redirected_diff_cannot_verify_source(self):
        self.assert_structural_check_rejected("git diff --check 2>&1")

    def test_redirected_patch_check_cannot_verify_source(self):
        self.assert_structural_check_rejected("git apply -R --check change.patch 2>&1")

    def test_redirected_structural_chain_with_quoted_arguments_stays_structural(self):
        from lib.harness.qa.verification_inputs import _structural_only

        # macOS 系统 Bash 3.2 不支持 |&。单独核对这个分隔符的分类，
        # 实际受管执行使用兼容的合流管道，避免把语法失败当成门禁拒绝。
        self.assertTrue(_structural_only("git diff --check |& tee /dev/null"))
        self.assertFalse(_structural_only("git diff --check |& ./check-project"))
        self.assert_structural_check_rejected(
            "2>&1 git diff --check -- ';' 'file & name' && "
            "git apply -R --check 'change.patch' &> '/dev/null' && git diff --check 2>&1 | tee /dev/null")

    def test_project_command_after_redirected_check_still_verifies_source(self):
        command = ("git diff --check 2>&1 && "
                   "python3 -c 'assert open(\"src/one\").read().strip() == \"verified delivery\"' 2>&1")
        self.start(checks=[command])
        self.run_delivery(command, "src/one")
        result = self.advance(codex_rollout=self.rollout())
        self.assertEqual("BUILD_VERIFIED", result["writer"]["state"], result)

    def test_unapplied_material_and_document_keep_scoped_structural_checks(self):
        command = "git diff --check && git apply --check proposal.patch"
        self.start(owned=["proposal.patch", "README.md"], checks=[command])
        delivery = self.read_delivery(self.target, self.agent)
        (self.root / "README.md").write_text("Planned change\n")
        (self.root / "src/one").write_text("proposal\n")
        (self.root / "proposal.patch").write_bytes(diff_bytes(self.root, "HEAD"))
        (self.root / "src/one").write_text("delivered fixture\n")
        (self.root / "src/unrelated").write_text("another writer\n")
        self.run_delivery(command, "proposal.patch", "README.md", delivery=delivery)
        result = self.advance(codex_rollout=self.rollout(), scope=None)
        self.assertEqual("BUILD_VERIFIED", result["writer"]["state"], result)
        self.assertEqual("delivered fixture\n", (self.root / "src/one").read_text())

    def test_writer_publication_uses_only_its_registered_pm_and_private_completion(self):
        command = "test -s src/one"
        self.start(light=True, assessment="not_required", checks=[command])
        verification = self.run_delivery(command, "src/one")
        # 在签发、取包、执行之后留下一个缺索引的无关槽，不能影响原件 CAS。
        sibling = task_pool._project_pool(self.root) / ("0" * 64)
        sibling.mkdir(mode=0o700)
        before = self.sha
        state = {"set": {"state": "BUILD_VERIFIED"}}
        with self.assertRaisesRegex(TaskGraphError, "writer-to-qa"):
            self.update({"tasks": {"api": state}})
        supplemental = task_pool.BUILD_VERIFICATION_PREFIX + json.dumps(self.verification)
        with self.assertRaisesRegex(TaskGraphError, "writer-to-qa"):
            self.update({"tasks": {"api": {**state, "append": {"acceptance_evidence": [supplemental]}}}})
        # 正确的验证文件也不能代替原生核验后的私有封存。自报另一 PM 更不能
        # 利用其索引不存在来跳过检查。
        other = self.write("other-pm.json", {**verification, "pm_id": "codex:" + str(uuid4())})
        for reference, error in ((self.verification, "registered Writer completion receipt"),
                                 (other, "original PM index")):
            entry = task_pool.BUILD_VERIFICATION_PREFIX + json.dumps({"verification": reference})
            with self.subTest(error=error), self.assertRaisesRegex(TaskGraphError, error):
                self.update({"tasks": {"api": {**state, "append": {"acceptance_evidence": [entry]}}}})
            self.assertEqual(("RUNNING", before), (self.writer()["state"], self.sha))
        result = self.advance(codex_rollout=self.rollout(), scope=None)
        self.assertEqual("BUILD_VERIFIED", result["writer"]["state"], result)
        self.assertEqual([], list(sibling.iterdir()))

    def test_source_binding_without_delivery_keeps_ordinary_state_update(self):
        self.start()
        self.update({"tasks": {"api": {"set": {"state": "BUILD_VERIFIED"}}}})
        self.assertEqual("BUILD_VERIFIED", self.writer()["state"])

    def test_task_read_writer_verification_and_independent_qa_use_original_deliveries(self):
        command = "test -s src/one"
        self.start(checks=[{"run": command, "inputs": ["src/one"], "expected": "exit 0"}])
        # 仅在隔离夹具中模拟两个不同的原生子线程。签收和检查各用自己的身份，
        # Reviewer 复查同一份构建证据时不能要求它继承 Writer 的宿主线程号。
        with patch.dict(os.environ, CODEX_THREAD_ID=self.child):
            run = self.run_delivery(command, "src/one")["checks"][0]["run_evidence"]
        before = self.sha
        for state in ("BUILD_VERIFIED", "QA_SCOPE_READY", "QA"):
            with self.subTest(state=state), self.assertRaisesRegex(TaskGraphError, "writer-to-qa"):
                self.update({"tasks": {"api": {"set": {"state": state}}}})
        self.assertEqual(before, self.sha)
        with patch.object(writer_to_qa, "verify_evidence", wraps=writer_to_qa.verify_evidence) as raw_log:
            result = self.advance(codex_rollout=self.rollout())
        # The signed runner validates its own log. Do not hash it again in the raw-check path.
        raw_log.assert_not_called()
        self.assertEqual("ready", result.get("qa", {}).get("status"), result)
        qa = {**self.target, "task_id": "qa"}
        claim = task_pool.operate(self.root, self.pm, "claim", CAPACITY, target=qa, expected=self.sha)
        self.agent, self.child = "/root/qa", str(uuid4())
        task_pool.bind(self.root, self.pm, claim, {"host": self.host, "agent_id": self.agent})
        with patch.dict(os.environ, CODEX_THREAD_ID=self.child):
            token, receipt = self.read_delivery(qa, self.agent)
            reading = self.delivery_cli("qa", token, "read-standards")
            self.assertIn("Verify fixture.", reading["text"])
            self.assertEqual([], reading["unselected"])
            checked = self.delivery_cli("qa", token, "check-verification", "--input", run["path"],
                                        "--evidence-sha256", run["sha256"])
        self.assertEqual(("matched", run), (checked["reuse"], checked["evidence"]))
        # 复查只引用刚通过原生交接的运行证据；身份、原包摘要和审查范围由正式入口填充。
        leaves = receipt["task_pack"]["standards_contract"]["leaves"]
        rules = [rule for leaf in leaves for rule in leaf["rule_ids"]]
        decisions = self.write("decisions.json", {
            "audit_result": "PASS", "verification_runs": [run],
            "review_method": {"selected": "host-native-review", "capability_evidence": ["fixture:review"]},
            "skill_evidence": {"skills_used": ["xy-qa-review"], "unavailable_required_skills": [],
                               "uncovered_audit_surfaces": []},
            "review_details": {"project_read": {"sha256": reading["sha256"], "excluded": []},
                               "findings": [], "verification": [],
                               "acceptance": [{"state": "fixture scenario", "observed": "verified expected fixture result"}]},
            "path_groups": [{"paths": ["src/one"], "rule_ids": rules, "reason": "actual modified file"}],
            "rule_groups": [{"rule_ids": rules, "severity": "hard", "disposition": "pass",
                             "evidence_refs": ["diff:src/one"]}]})
        with patch.dict(os.environ, CODEX_THREAD_ID=self.child):
            formal = self.delivery_cli("qa", token, "compose", "--input", decisions["path"])
        self.assertEqual(receipt["settlement_pack_sha256"], formal["handoff_ref"]["task_pack_sha256"])
        self.assertEqual(rows(receipt["task_pack"]["acceptance_targets"][0], run),
                         formal["review_details"]["acceptance"])
        self.assertEqual(command, formal["review_details"]["verification"][0]["command"])
        review = self.write("review.json", formal)
        path = self.rollout(verification=review)
        path.write_text(path.read_text().replace("## Build-verify\\nWriter verification SHA-256: ",
                                                 "[Audit result] PASS\\nQA handoff SHA-256: "))
        settled = qa_settlement.settle(self.root, self.pm, qa, self.sha, handoff=review, codex_rollout=path)
        self.assertEqual("QA_PASSED", settled["state"], settled)
        # Full 评审可直接继承请求范围，不要求重复登记 Writer 的 goal。
        report = task_pool.advance_batch_report(self.root, self.pm, self.request, selection="settled",
                                               settlement=settled)
        self.assertEqual("ready", report["status"])
        goals = {member["task_id"]: member["goal"] for member in report["members"]}
        self.assertEqual({"api": self.writer()["goal"], "qa": ""}, goals)
        recovered = task_pool.advance_batch_report(self.root, self.pm, self.request,
                                                  report_id=report["report"]["report_id"])
        self.assertEqual(report["members"], recovered["members"])

    def test_codex_authorized_cli_replay_capacity_and_changed_scope(self):
        self.start()
        initial = self.sha
        for kwargs in ({"completed": False}, {"final": False}, {"new_turn": True}, {"owner": str(uuid4())}):
            with self.subTest(kwargs=kwargs):
                pending = self.advance(codex_rollout=self.rollout(**kwargs))
                self.assertEqual(("RUNNING", True, initial), (pending["writer"]["state"], pending["writer"]["active"], self.sha))
                self.assertNotIn("qa", pending)
        path = self.rollout()
        copy = self.scratch / path.name
        copy.write_bytes(path.read_bytes())
        self.assertIn("system account", self.advance(codex_rollout=copy)["writer"]["reason"])
        args = ["writer-to-qa", "--root", str(self.root), "--pm-id", self.pm, "--record", str(self.original),
                "--request-id", self.request, "--task-id", "api", "--expect-sha256", initial,
                "--codex-rollout", str(path)]
        for field in ("scope", "verification", "standards"):
            ref = getattr(self, field)
            args.extend(["--" + field, ref["path"], "--" + field + "-sha256", ref["sha256"]])
        output, error = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(error):
            code = pool_cli.main(args)
        self.assertEqual(code, 0, error.getvalue())
        first = json.loads(output.getvalue())
        self.assertLess(len(output.getvalue()), 2400)
        self.assertEqual("ready", first.get("qa", {}).get("status"), first)
        self.assertEqual(("BUILD_VERIFIED", "ready", ["host_capacity_unknown"]),
                         (first["writer"]["state"], first["qa"]["status"], first["qa"]["claim_blockers"]), first)
        ready = first["qa"]["pack"]
        self.assertEqual(ready["sha256"], records.digest(Path(ready["path"]).read_bytes()))
        (self.root / "src/unrelated").write_text("unrelated")
        zero = self.advance(expected=initial, verification=None, capacity={**CAPACITY, "host_available_subagents": 0})
        self.assertEqual(zero["qa"]["pack"], ready)
        self.assertIn("thread_capacity", zero["qa"]["claim_blockers"])
        self.assertEqual("claim_reviewer", self.advance(verification=None, capacity=CAPACITY)["qa"]["next_action"])
        self.assertEqual(1, sum(row.startswith(task_pool.BUILD_VERIFICATION_PREFIX) for row in self.writer()["acceptance_evidence"]))
        source = self.root / "src/one"
        source.write_text("scope changed")
        changed = self.advance(verification=None)
        self.assertTrue(changed["writer"]["registered"])
        self.assertIn("changed", changed["qa"]["reason"])
        self.assertNotIn("pack", changed["qa"])

    def test_codex_resumed_child_rollout_requires_the_original_bound_identity_and_complete_turn(self):
        self.start()
        initial = self.sha
        segment = str(uuid4())
        path = self.rollout(segment=segment)
        body = path.read_bytes()
        metadata, events = body.split(b"\n", 1)
        large = b'{"type":"event_msg","payload":{"text":"' + b"a" * (4 * 1024 * 1024) + b'"}}\n'
        body = metadata + b"\n" + large + events
        for field, value in (("id", segment), ("cwd", str(self.execution.parent)), ("agent_path", "/root/other")):
            with self.subTest(field=field):
                row = json.loads(metadata)
                row["payload"][field] = value
                path.write_bytes(json.dumps(row).encode() + b"\n" + events)
                denied = self.advance(codex_rollout=path)
                self.assertIn("bound child, parent and execution root", denied["writer"]["reason"])
                self.assertNotIn("qa", denied)
        path.write_bytes(body[:-1])
        partial = self.advance(codex_rollout=path)
        self.assertIn("still being written", partial["writer"]["reason"])
        self.assertNotIn("qa", partial)
        self.assertEqual(initial, self.sha)
        path.write_bytes(body)
        accepted = self.advance(codex_rollout=path)
        self.assertEqual("BUILD_VERIFIED", accepted["writer"]["state"])
        prefix = task_pool.BUILD_VERIFICATION_PREFIX
        evidence = next(json.loads(row.removeprefix(prefix)) for row in self.writer()["acceptance_evidence"]
                        if row.startswith(prefix))
        self.assertEqual(str(path), evidence["native_result"]["source"])
        self.assertEqual(records.digest(events.splitlines(keepends=True)[-1]), evidence["native_result"]["event_sha256"])
        self.assertEqual(body, path.read_bytes())

    def test_recover_before_and_after_writer_and_scope_commits(self):
        self.start()
        before = self.sha
        rollout = self.rollout()
        with patch.object(writer_to_qa, "_update", side_effect=OSError("before Writer CAS")):
            self.assertIn("before Writer CAS", self.advance(codex_rollout=rollout)["writer"]["reason"])
        self.assertEqual(self.sha, before)
        present = writer_to_qa._update

        def first_only(root, snap, task, operation, **kwargs):
            if "freeze_qa_scope" in operation:
                raise OSError("before scope freeze")
            return present(root, snap, task, operation, **kwargs)

        with patch.object(writer_to_qa, "_update", side_effect=first_only):
            result = self.advance(codex_rollout=rollout)
        self.assertEqual("BUILD_VERIFIED", self.writer()["state"])
        self.assertIn("before scope freeze", result["qa"]["reason"])
        recorded = self.sha
        with patch.object(records, "write_scratch_receipt", side_effect=OSError("before export")):
            failed = self.advance(expected=before, verification=None)
        self.assertIn("before export", failed["qa"]["reason"])
        self.assertNotEqual(recorded, self.sha)
        recovered = self.advance(expected=before, verification=None)
        self.assertEqual(("ready", self.sha), (recovered["qa"]["status"], recovered["record_sha256"]))

    def test_fabricated_diff_digest_cannot_freeze_a_ready_writer(self):
        self.start()
        value = records.decode(Path(self.scope["path"]).read_bytes())
        value["repositories"][0]["diff_fingerprint"] = "a" * 64
        bad = self.write("fabricated-scope.json", value)
        declined = self.advance(codex_rollout=self.rollout(), scope=bad)
        self.assertEqual("BUILD_VERIFIED", declined["writer"]["state"])
        self.assertIn("exact QA diff", declined["qa"]["reason"])
        self.assertNotIn("qa_scope_ref", self.load()["tasks"][-1])
        self.assertEqual("ready", self.advance(verification=None)["qa"]["status"])

    def test_explicit_scoped_git_diff_must_match_current_after_image(self):
        self.start()
        value = records.decode(Path(self.scope["path"]).read_bytes())
        repo = value["repositories"][0]
        actual = diff_bytes(self.root, repo["base_revision"], repo["head_revision"])
        false_patch = self.write("mismatched.diff", actual.replace(b"delivered fixture", b"never present"))
        good_patch = self.write("actual.diff", actual)
        false_scope = {"repositories": [{**repo, "diff_fingerprint": false_patch["sha256"]}]}
        forged = self.write("mismatched.json", {"scope_ref": false_scope, "diffs": {".": false_patch}})
        result = self.advance(codex_rollout=self.rollout(), scope=forged)
        self.assertIn("after-image differs", result["qa"]["reason"])
        exact = self.write("scoped.json", {"scope_ref": value, "diffs": {".": good_patch}})
        self.assertEqual("ready", self.advance(verification=None, scope=exact)["qa"]["status"])

    def test_explicit_patch_cannot_invent_its_pinned_baseline(self):
        self.start()
        scope_ref = records.decode(Path(self.scope["path"]).read_bytes())
        repo, = scope_ref["repositories"]
        self.assertEqual(b"", git(self.root, "ls-tree", "-r", repo["base_revision"], "--", "src/one"))
        invented = (b"diff --git a/src/one b/src/one\n--- a/src/one\n+++ b/src/one\n@@ -1 +1 @@\n"
                    b"-fictional before image absent from base revision\n+delivered fixture\n")
        git(self.root, "apply", "--reverse", "--check", "-", stdin=invented)
        invented_ref = self.write("invented-before.diff", invented)
        scope_ref["repositories"] = [{**repo, "diff_fingerprint": invented_ref["sha256"]}]
        invalid = self.write("invented-before.json", {"scope_ref": scope_ref, "diffs": {".": invented_ref}})
        result = self.advance(codex_rollout=self.rollout(), scope=invalid)
        self.assertEqual(("BUILD_VERIFIED", "waiting"), (result["writer"]["state"], result["qa"]["status"]))
        self.assertIn("before-image", result["qa"]["reason"])
        self.assertNotIn("qa_scope_ref", self.load()["tasks"][-1])
        original = self.sha
        actual = self.write("actual-pinned.diff", diff_bytes(self.root, repo["base_revision"], repo["head_revision"]))
        scope_ref["repositories"] = [{**repo, "base_revision": "f" * 40}]
        missing = self.write("missing-base.json", {"scope_ref": scope_ref, "diffs": {".": actual}})
        self.assertIn("pinned Git baseline", self.advance(verification=None, scope=missing)["qa"]["reason"])
        self.assertEqual(original, self.sha)
        self.assertEqual("ready", self.advance(verification=None)["qa"]["status"])

    def test_explicit_scoped_dirty_patch_preserves_unrelated_changes_and_real_index(self):
        self.start()
        base = head(self.root)
        file = self.root / "src/one"
        file.write_text("dirty Writer result\n")
        unrelated = self.root / "src/unrelated"
        unrelated.write_text("retain other work\n")
        self.verification = self.make_verification()
        body = git(self.root, "diff", "--binary", "--full-index", "--no-renames", "--no-ext-diff",
                   "--no-textconv", base, "--", "src/one")
        diff = self.write("dirty-scoped.diff", body)
        repository_scope = {"path": ".", "base_revision": base, "head_revision": base,
                            "diff_fingerprint": diff["sha256"], "changed_paths": ["src/one"]}
        request_scope = self.write("dirty-scoped.json", {"scope_ref": {"repositories": [repository_scope]}, "diffs": {".": diff}})
        index = (self.root / ".git/index").read_bytes()
        original = git(self.root, "status", "--porcelain=v1", "--", "src")
        result = self.advance(codex_rollout=self.rollout(), scope=request_scope)
        self.assertEqual("ready", result["qa"]["status"], result)
        self.assertEqual(index, (self.root / ".git/index").read_bytes())
        self.assertEqual(original, git(self.root, "status", "--porcelain=v1", "--", "src"))
        self.assertEqual("retain other work\n", unrelated.read_text())
        self.assertEqual([], list(self.scratch.glob("qa-baseline-*")))

    def test_strict_receipts_and_cas_preserve_original(self):
        self.start()
        before = self.sha
        receipt = records.decode(Path(self.verification["path"]).read_bytes())
        for field, value in (("pm_id", "codex:other"), ("project", str(self.root.parent)), ("task_id", "other"),
                             ("claim_basis_sha256", "0" * 64), ("task_revision", 4), ("checks", [])):
            with self.subTest(field=field):
                changed = self.write("bad.json", {**receipt, field: value})
                denied = self.advance(verification=changed, codex_rollout=self.rollout(verification=changed))
                self.assertEqual("RUNNING", denied["writer"]["state"])
                self.assertEqual(before, self.sha)
        wrong = deepcopy(receipt)
        wrong["checks"][1]["exit_code"] = 2
        ref = self.write("bad.json", wrong)
        self.assertIn("exit outcome", self.advance(verification=ref)["writer"]["reason"])
        Path(receipt["checks"][0]["output"]["path"]).write_text("tampered bytes")
        self.assertIn("conflicts with the durable authority", self.advance()["writer"]["reason"])
        Path(receipt["checks"][0]["output"]["path"]).unlink()
        self.verification = self.make_verification()
        self.assertIn("record fingerprint", self.advance(expected="0" * 64)["writer"]["reason"])
        source = self.load()
        source["approved_gates"] = []
        self.original.write_text(json.dumps(source))
        revoked = self.sha
        self.assertIn("approvals", self.advance(codex_rollout=self.rollout())["writer"]["reason"])
        self.assertEqual(revoked, self.sha)

    def test_structured_success_description_rejects_command_not_found_exit(self):
        plan = deepcopy(CHECKS)
        plan[1]["expected"] = "Succeeded"
        with patch(f"{__name__}.CHECKS", plan):
            self.start()
        before = self.sha
        receipt = records.decode(Path(self.verification["path"]).read_bytes())
        receipt["checks"][1].update(expected="Succeeded", exit_code=127,
                                    output=self.write("command-not-found.log", b"bash: fixture-negative: command not found\n"))
        self.verification = self.write("failed-structured.json", receipt)
        rejected = self.advance(codex_rollout=self.rollout())
        self.assertIn("exit outcome", rejected["writer"]["reason"])
        self.assertEqual(("RUNNING", True, before), (rejected["writer"]["state"], rejected["writer"]["active"], self.sha))
        self.assertNotIn("qa", rejected)
        receipt["checks"][1].update(exit_code=0, output=self.write("successful-structured.log", b"fixture succeeded\n"))
        self.verification = self.write("successful-structured.json", receipt)
        self.assertEqual("ready", self.advance(codex_rollout=self.rollout())["qa"]["status"])

    def update(self, patch_value):
        source, body = self.load(), records.read_record(self.original)
        return cli.publish_task_update(self.original, self.root, source, body, records.digest(body), patch_value)

    def test_revised_writer_requires_current_pack_ack_and_rejects_late_stop_result(self):
        self.start()
        old = self.verification
        self.update({"tasks": {"api": {"revise": {"set": {"controlled_document_projection": no_document_change(), "goal": "changed Writer target"}, "source": "user:revision"}}}})
        self.assertIn("revision", self.advance(verification=old, codex_rollout=self.rollout())["writer"]["reason"])
        self.verification = self.make_verification()
        self.assertIn("acknowledgment", self.advance(codex_rollout=self.rollout())["writer"]["reason"])
        self.update({"tasks": {"api": {"ack_revision": {"revision": 1, "agent_ref": self.identity,
            "delivery_source": str(self.scratch / "writer-pack.json"), "ack_source": "fixture:actual-delivery-ack"}}}})
        self.update({"tasks": {"api": {"withdraw": {"reason": "user:changed request"}}}})
        stopped = self.sha
        result = self.advance(codex_rollout=self.rollout())
        self.assertEqual(("STOP_REQUESTED", True, stopped), (result["writer"]["state"], result["writer"]["active"], self.sha))

    def test_parallel_retry_and_legal_update_before_cas(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event

        self.start()
        before, rollout = self.sha, self.rollout()
        real = writer_to_qa._update
        entered, resume = Event(), Event()

        def intercept(*args, **kwargs):
            entered.set()
            if not resume.wait(timeout=5):
                raise AssertionError("fixture publication timeout")
            return real(*args, **kwargs)

        with patch.object(writer_to_qa, "_update", side_effect=intercept), ThreadPoolExecutor() as pool:
            first = pool.submit(self.advance, expected=before, codex_rollout=rollout)
            self.assertTrue(entered.wait(timeout=5))
            try:
                with self.assertRaises(BlockingIOError):
                    self.advance(expected=before, codex_rollout=rollout)
                self.update({"tasks": {"api": {"revise": {"set": {"controlled_document_projection": no_document_change(), "goal": "current authorized scope"},
                                                            "source": "user:updated scope"}}}})
                latest = self.sha
            finally:
                resume.set()
            result = first.result(timeout=5)
        self.assertIn("fingerprint", result["writer"]["reason"])
        self.assertEqual((latest, latest), (result["record_sha256"], result["writer"]["sha256"]))
        self.assertEqual((latest, "RUNNING"), (self.sha, self.writer()["state"]))
        self.assertIn("revision", self.advance(codex_rollout=rollout)["writer"]["reason"])
        self.verification = self.make_verification()
        self.update({"tasks": {"api": {"ack_revision": {"revision": 1, "agent_ref": self.identity,
            "delivery_source": str(self.scratch / "writer-pack.json"), "ack_source": "fixture:current binding"}}}})
        self.verification = self.make_verification()
        self.assertEqual("ready", self.advance(codex_rollout=self.rollout())["qa"]["status"])

    def test_scoped_writer_barrier_and_standards_wait_are_recoverable(self):
        self.start(second=True, web=True)
        first = self.advance(codex_rollout=self.rollout())
        self.assertEqual("writer_or_integration_barrier", first["qa"]["reason"])
        source, body = self.load(), records.read_record(self.original)
        cli.publish_task_update(self.original, self.root, source, body, self.sha,
                                {"tasks": {"second": {"set": {"state": "BUILD_VERIFIED"}}}})
        pending = self.advance(scope=None)
        self.assertEqual("qa_scope_required", pending["qa"]["reason"])
        self.assertEqual(pending, self.advance(scope=None))
        blocked = self.advance()
        self.assertIn("omits applicable standards source: docs/standards/WEB.md", blocked["qa"]["reason"])
        self.assertEqual(blocked, self.advance())
        leaf = next(item for item in self.load()["standards_contract"]["leaves"] if item["path"].endswith("/WEB.md"))
        access = {"adapter": "project.yaml", "documents": [{**{k: v for k, v in leaf.items() if k != "domain"},
                   "mode": "targeted", "reason": "Review known Web behavior", "sections_or_queries": ["eng-web-001"],
                   "applies_to": ["src/one"]}]}
        self.update({"tasks": {"qa": {"set": {"controlled_document_access": access}}}})
        self.assertIn("QA scope is stale", self.advance(scope=None)["qa"]["reason"])
        ready = self.advance(capacity=CAPACITY)
        self.assertEqual(("ready", ["api", "second"]), (ready["qa"]["status"], ready["qa"]["checkpoint"]["writer_ids"]))
        ref = ready["qa"]["target"]
        claim = task_pool.operate(self.root, self.pm, "claim", CAPACITY, target=ref, expected=self.sha)
        task_pool.bind(self.root, self.pm, claim, {"host": "codex", "agent_id": "/root/reviewer"})
        self.assertEqual("continue_original_reviewer", self.advance(capacity=CAPACITY)["qa"]["next_action"])

    def test_light_required_uses_registered_single_pack(self):
        self.start(light=True, assessment="required")
        result = self.advance(codex_rollout=self.rollout(), capacity=CAPACITY)
        self.assertEqual("ready", result["qa"]["status"], result)
        ready = result["qa"]
        pack = records.decode(Path(ready["pack"]["path"]).read_bytes())
        self.assertEqual(("light", "Light", "qa"), (ready["checkpoint"]["kind"], pack["task"]["workflow_level"],
                                                      pack["task"]["id"]))
        self.assertNotIn("tasks", self.load())

    def test_shared_build_remains_usable_by_registered_supplemental_qa(self):
        self.start(supplemental=True)
        result = self.advance(codex_rollout=self.rollout(), scope=None)
        self.assertEqual("supplemental_writer_requires_bound_original_reviewer", result["qa"]["reason"], result)
        target = {"record": str(self.review_original), "task_id": "qa", "request_id": self.request}
        claim = task_pool.operate(self.root, self.pm, "claim", CAPACITY, target=target,
                                  expected=records.digest(self.review_original.read_bytes()))
        task_pool.bind(self.root, self.pm, claim, {"host": "codex", "agent_id": "/root/original-reviewer"})
        resumed = self.advance(verification=None)
        self.assertEqual("continue_original_reviewer", resumed["qa"].get("next_action"), resumed)
        pack = records.decode(Path(resumed["qa"]["pack"]["path"]).read_bytes())
        rows = pack["qa_supplemental_writers"]
        self.assertEqual(("api", self.verification), (rows[0]["task_id"], rows[0]["evidence"][0]))
        receipt = records.decode(Path(self.verification["path"]).read_bytes())
        output = Path(receipt["checks"][0]["output"]["path"])
        output.write_text("changed after verification")
        self.assertIn("durable authority", self.advance(verification=None)["qa"]["reason"])

    def test_foundation_checkpoint_excludes_the_dependent_feature(self):
        self.start(foundation=True)
        result = self.advance(codex_rollout=self.rollout(), scope=None)
        self.assertEqual(("ready", {"kind": "foundation", "writer_ids": ["api"]}),
                         (result["qa"]["status"], result["qa"].get("checkpoint")), result)
        self.assertEqual("DECLARED", self.load()["tasks"][1]["state"])

    def test_isolated_integration_keeps_its_current_head_and_verification_gate(self):
        self.start(isolated=True)
        result = self.advance(codex_rollout=self.rollout(), scope=None)
        self.assertEqual(("BUILD_VERIFIED", "writer_or_integration_barrier"),
                         (result["writer"]["state"], result["qa"].get("reason")), result)
        source = self.load()
        integration = Path(source["worktree_integrations"][self.request]["root"])
        tip = head(self.execution)
        git(integration, "checkout", "--detach", tip)
        log = self.write("integration.log", b"fixture integration ran\n")
        self.update({"integrations": {self.request: {"head_revision": tip,
            "verification": [{"command": "fixture-integrated-check", "exit_code": 0, "log_ref": log["path"],
                              "head_revision": tip}]}}})
        completed = self.advance(verification=None, scope=None, standards=None)
        self.assertEqual(("ready", {"kind": "request", "writer_ids": ["api"]}),
                         (completed["qa"]["status"], completed["qa"].get("checkpoint")), completed)
        self.assertEqual(["src/one"], completed["qa"]["standards"]["changed_paths"])

    def test_light_returns_explicit_no_review(self):
        self.start(light=True, assessment="not_required")
        result = self.advance(codex_rollout=self.rollout())
        self.assertEqual("not_required", result["qa"]["status"], result)

    def test_light_waits_for_assessment(self):
        self.start(light=True)
        result = self.advance(codex_rollout=self.rollout())
        self.assertEqual("light_assessment_required", result["qa"]["reason"], result)

    def start_claude(self):
        self.host, self.agent = "claude", "fixture-writer"
        self.pm = "claude:" + self.owner
        self.start()
        return {"cwd": str(self.root), "session_id": self.owner}

    def test_claude_foreground_observation_is_not_closeout(self):
        event = self.start_claude()
        text = "## Build-verify\nWriter verification SHA-256: " + self.verification["sha256"]
        task_pool.observe_claude({**event, "hook_event_name": "PostToolUse", "tool_name": "Agent", "tool_use_id": "tool1",
                                  "tool_response": {"agentId": self.agent, "status": "completed",
                                                    "content": [{"type": "text", "text": text}]}}, project_dir=str(self.root))
        result = self.advance()
        self.assertEqual(("BUILD_VERIFIED", "ready"), (result["writer"]["state"], result["qa"]["status"]), result)
        self.assertEqual("deferred", task_pool.claude_observation(self.root, self.pm, self.target)["status"])

    def test_claude_foreground_final_from_stop_requires_the_actual_agent_return(self):
        event = self.start_claude()
        parent = self.root / (self.owner + ".jsonl")
        child = parent.parent / self.owner / "subagents" / f"agent-{self.agent}.jsonl"
        text = "## Build-verify\nWriter verification SHA-256: " + self.verification["sha256"]
        task_pool.observe_claude({**event, "hook_event_name": "SubagentStop", "agent_id": self.agent,
                                  "transcript_path": str(parent), "agent_transcript_path": str(child),
                                  "last_assistant_message": text}, project_dir=str(self.root))
        self.assertEqual("RUNNING", self.advance()["writer"]["state"])
        task_pool.observe_claude({**event, "hook_event_name": "PostToolUse", "tool_name": "Agent", "tool_use_id": "tool3",
                                  "tool_response": {"agentId": self.agent, "status": "completed"}}, project_dir=str(self.root))
        self.assertEqual("ready", self.advance()["qa"]["status"])

    def test_claude_foreground_ready_then_bound_writer_invalidates_old_inventory(self):
        event = self.start_claude()

        def observe(**fields):
            task_pool.observe_claude({**event, **fields}, project_dir=str(self.root))

        observe(hook_event_name="PostToolUse", tool_name="Agent", tool_use_id="startup",
                tool_response={"agentId": self.agent, "status": "completed", "content": "READY"})
        observe(hook_event_name="Stop", background_tasks=[], session_crons=[], stop_hook_active=False)
        parent = self.root / (self.owner + ".jsonl")
        text = "## Build-verify\nWriter verification SHA-256: " + self.verification["sha256"]
        for agent in ("another-writer", self.agent):
            self.assertEqual("RUNNING", self.advance()["writer"]["state"])
            child = parent.parent / self.owner / "subagents" / f"agent-{agent}.jsonl"
            observe(hook_event_name="SubagentStop", agent_id=agent, transcript_path=str(parent),
                    agent_transcript_path=str(child), last_assistant_message=text)
        self.assertEqual("deferred", task_pool.claude_observation(self.root, self.pm, self.target)["status"])
        self.assertEqual("ready", self.advance()["qa"]["status"])

    def test_claude_background_only_current_exact_completion_settles_writer(self):
        event = self.start_claude()
        launch = {**event, "hook_event_name": "PostToolUse", "tool_name": "Agent", "tool_use_id": "tool2",
                  "tool_response": {"agentId": self.agent, "status": "async_launched"}}
        task_pool.observe_claude(launch, project_dir=str(self.root))
        self.assertEqual("RUNNING", self.advance()["writer"]["state"])
        parent = self.root / (self.owner + ".jsonl")
        child = parent.parent / self.owner / "subagents" / f"agent-{self.agent}.jsonl"
        stop = {**event, "hook_event_name": "SubagentStop", "agent_id": self.agent,
                "transcript_path": str(parent), "agent_transcript_path": str(child)}
        header = "## Build-verify\nWriter verification SHA-256: "
        task_pool.observe_claude({**stop, "last_assistant_message": "Writer verification pending."},
                                 project_dir=str(self.root))
        self.assertEqual("RUNNING", self.advance()["writer"]["state"])
        task_pool.observe_claude({**stop, "last_assistant_message": header + self.verification["sha256"]},
                                 project_dir=str(self.root))
        result = self.advance()
        self.assertEqual(("BUILD_VERIFIED", "ready"), (result["writer"]["state"], result["qa"]["status"]), result)
        self.assertEqual("deferred", task_pool.claude_observation(self.root, self.pm, self.target)["status"])


if __name__ == "__main__":
    unittest.main()
