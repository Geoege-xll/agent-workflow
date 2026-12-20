"""受管交付使用真实命令、项目临时目录、登记池和原件；原生宿主终态沿用隔离夹具。"""

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import shlex
import unittest
from unittest.mock import patch
from uuid import uuid4

from lib.delivery import qa_handoff_cli
from lib.delivery.worktree_cli import git, head, scope
from lib.harness.dispatch import pool_cli, task_delivery, task_pool
from lib.harness.qa import foundation
from lib.harness.qa.verification_inputs import VerificationCheckError
from lib.harness.task_graph import records
from tests.harness.dispatch import test_writer_qa_handoff as fixtures
from tests.harness.task_graph.test_task_graph_records import graph


class WriterOutcomeTest(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.WriterQAHandoffTest()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()

    def bind(self, name):
        f = self.f
        target = {**f.target, "task_id": name}
        claim = task_pool.operate(f.root, f.pm, "claim", fixtures.CAPACITY, target=target, expected=f.sha)
        f.agent, f.child = "/root/" + name, str(uuid4())
        task_pool.bind(f.root, f.pm, claim, {"host": f.host, "agent_id": f.agent})
        return f.read_delivery(target, f.agent)

    def submit(self, name, receipt, *, diff=None, host_event=False, history=None):
        f = self.f
        from tests.harness.qa.acceptance_fixtures import self_check
        if receipt.get("checks") and "run_evidence" in receipt["checks"][0]:
            receipt["self_review"] = self_check(records.decode(records.read_record(Path(receipt["task_pack"]["path"]))), receipt)
        proof = f.write(f"{name}-outcome-{receipt.get('task_revision') or 0}.json", receipt)
        entry = ["host-event", "writer"] if host_event else ["writer-to-qa"]
        if history:
            entry.append(history)
        args = [*entry, "--root", str(f.root), "--pm-id", f.pm, "--record", str(f.original),
                "--request-id", f.request, "--task-id", name, "--expect-sha256", f.sha,
                "--codex-rollout", str(f.rollout(verification=proof))]
        for field, ref in (("verification", proof), ("standards", f.standards), ("scope", diff)):
            if ref:
                args.extend(["--" + field, ref["path"], "--" + field + "-sha256", ref["sha256"]])
        output, error = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(error):
            code = pool_cli.main(args)
        self.assertEqual(code, 0, error.getvalue())
        return json.loads(output.getvalue())

    def independent_review(self, paths, runs, *, finding=None):
        f = self.f
        if hasattr(self, "reviewer"):
            f.agent, f.child, previous = self.reviewer
            f.update({"tasks": {"qa": {"set": {"state": "RUNNING"}}}})
            args = f.root, f.pm, f.agent, f.request, "qa"
            token = task_delivery.refresh(*args, previous, installed=None)["delivery_credential"]
            accepted = task_delivery.read_task(*args, token, installed=None)
        else:
            token, accepted = self.bind("qa")
        self.reviewer = f.agent, f.child, token
        pack = accepted["task_pack"]
        verdict = "FAIL" if finding else "PASS"
        if "writer_outcomes" in pack["task"]["qa_scope_ref"]:
            schema = qa_handoff_cli.qa_handoff_schema(writer_outcomes=True)
            self.assertIn("writer_outcomes", schema["properties"]["review_method"]["properties"]["scope_ref"]["required"])
        rules = [rule for leaf in pack["standards_contract"]["leaves"] for rule in leaf["rule_ids"]]
        from tests.harness.qa.acceptance_fixtures import project_check, run_rows
        decisions = f.write("review-decisions.json", {
            "audit_result": verdict, "verification_runs": runs,
            "review_method": {"selected": "host-native-review", "capability_evidence": ["fixture:review"]},
            "skill_evidence": {"skills_used": ["xy-qa-review"], "unavailable_required_skills": [],
                               "uncovered_audit_surfaces": []},
            "review_details": {**project_check(pack, f.root), "findings": [finding] if finding else [], "verification": [], "acceptance": run_rows(runs)},
            "path_groups": [{"paths": paths, "rule_ids": rules, "reason": "reviewed inputs and changes"}] if paths else [],
            "rule_groups": [{"rule_ids": rules, "severity": "hard", "disposition": "pass",
                             "evidence_refs": [item["path"] for item in runs]}]})
        formal = f.delivery_cli("qa", token, "compose", "--input", decisions["path"])
        self.assertEqual(accepted["settlement_pack_sha256"], formal["handoff_ref"]["task_pack_sha256"])
        proof = f.write(f"review-{f.sha}.json", formal)
        path = f.rollout(verification=proof)
        path.write_text(path.read_text().replace("## Build-verify\\nWriter verification SHA-256: ",
                                                 f"[Audit result] {verdict}\\nQA handoff SHA-256: "))
        original = f.root / "light-reviewer.json" if "task" in f.load() else f.original
        args = ["settle-qa-result", "--root", str(f.root), "--pm-id", f.pm, "--record", str(original),
                "--request-id", f.request, "--task-id", "qa", "--expect-sha256", records.digest(original.read_bytes()),
                "--handoff", proof["path"], "--handoff-sha256", proof["sha256"], "--codex-rollout", str(path)]
        output, error = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(error):
            code = pool_cli.main(args)
        self.assertEqual(code, 0, error.getvalue())
        response = json.loads(output.getvalue())
        if finding:
            self.assertEqual("FAILED", response["state"], response)
            return response
        self.assertEqual("QA_PASSED", response["state"], response)
        return pack["task"]["qa_scope_ref"]

    def test_no_change_keeps_real_inputs_and_independent_full_settlement(self):
        f = self.f
        command = "grep 'delivered fixture' src/one"
        f.start(checks=[command])
        token, _ = f.read_delivery(f.target, f.agent)
        run = f.delivery_cli("api", token, "run-verification", "--check-command", command,
                             "--outcome", "no_change", "--reason", "The existing content meets the requirement")
        delivery = run["writer_verification"]
        self.assertEqual({}, delivery["files"])
        result = self.submit("api", delivery)
        self.assertEqual("ready", result["qa"]["status"], result)
        self.assertEqual("no_change", result["writer"]["outcome"])
        self.assertEqual("DECLARED", f.load()["tasks"][-1]["state"])
        self.assertEqual("ready", f.advance(scope=None, verification=None)["qa"]["status"])
        fake = task_pool.BUILD_VERIFICATION_PREFIX + json.dumps({"files": {"src/one": None}})
        with self.assertRaisesRegex(ValueError, "sealed Writer outcomes"):
            f.update({"tasks": {"api": {"append": {"acceptance_evidence": [fake]}}}})
        reviewed = self.independent_review(["src/one"], [run["evidence"]])
        self.assertEqual([], reviewed["repositories"])
        self.assertEqual(delivery["outcome"], reviewed["writer_outcomes"][0]["outcome"])
        graph = f.load()
        self.assertTrue(foundation.current_request_receipt(graph, graph["tasks"][-1], root=f.root, record_path=f.original))
        (f.root / "src/one").write_text("new unreviewed content")
        self.assertFalse(foundation.current_request_receipt(graph, graph["tasks"][-1], root=f.root, record_path=f.original))

    def test_real_operation_and_code_share_one_reviewer_with_separate_evidence(self):
        f = self.f
        command = "grep 'updated target' src/one"
        f.start(second=True, checks=[command])
        # 独立临时配置模拟项目外服务，命令必须实际回读前后状态，不把配置值写入任务图。
        setting = f.root.parent / "setting"
        setting.write_text("disabled")
        config = shlex.quote(str(setting))
        operation = (f'before=$(cat {config}) && printf enabled > {config} && after=$(cat {config}) && '
                     """test "$after" = enabled && printf '{"before":"%s","after":"%s","result":"applied"}' "$before" "$after" """)
        f.update({"tasks": {"second": {"set": {"verification_commands": [operation]}}}})
        token, _ = f.read_delivery(f.target, f.agent)
        base = head(f.root)
        (f.root / "src/one").write_text("updated target\n")
        git(f.root, "add", "--", "src/one")
        git(f.root, "commit", "-m", "change in fixture")
        diff = f.write("actual-scope.json", {"repositories": [scope(f.root, base, head(f.root))]})
        code = f.delivery_cli("api", token, "run-verification", "--check-command", command,
                              "--outcome", "code", "--changed-path", "src/one")
        first = self.submit("api", code["writer_verification"])
        self.assertEqual("writer_or_integration_barrier", first["qa"]["reason"], first)
        (f.root / "src/two").write_text("existing local work\n")
        token, _ = self.bind("second")
        executed = f.delivery_cli("second", token, "run-verification", "--check-command", operation,
                                  "--outcome", "operation")
        self.assertEqual("enabled", setting.read_text())
        result = self.submit("second", executed["writer_verification"], diff=diff)
        self.assertEqual("ready", result["qa"]["status"], result)
        self.assertEqual(["api", "second"], result["qa"]["checkpoint"]["writer_ids"])
        reviewed = self.independent_review(["src/one", "src/two"], [code["evidence"], executed["evidence"]])
        self.assertEqual(["src/one"], reviewed["repositories"][0]["changed_paths"])
        self.assertEqual("operation", reviewed["writer_outcomes"][0]["outcome"]["kind"])
        self.assertEqual("existing local work\n", (f.root / "src/two").read_text())

    def test_light_operation_with_no_project_paths_requires_real_distinct_states(self):
        f = self.f
        state = f.root.parent / "external-state.json"
        command = "cat " + shlex.quote(str(state))
        f.start(light=True, assessment="not_required", checks=[command], owned=[])
        token, _ = f.read_delivery(f.target, f.agent)
        state.write_text(json.dumps({"before": "off", "after": "off", "result": "unchanged"}))
        invalid = f.delivery_cli("api", token, "run-verification", "--check-command", command, "--outcome", "operation")
        before = f.sha
        self.assertIn("distinct", self.submit("api", invalid["writer_verification"])["writer"]["reason"])
        self.assertEqual(before, f.sha)
        state.write_text(json.dumps({"before": "off", "after": "on", "result": "applied"}))
        checked = f.delivery_cli("api", token, "run-verification", "--check-command", command, "--outcome", "operation")
        accepted = self.submit("api", checked["writer_verification"])
        self.assertEqual("BUILD_VERIFIED", accepted["writer"]["state"], accepted)
        self.assertEqual("not_required", accepted["qa"]["status"])

    def test_pathless_operation_fail_returns_only_the_original_writer_without_repeating_the_operation(self):
        for mixed in (False, True):
            with self.subTest(mixed=mixed):
                case = WriterOutcomeTest()
                self.addCleanup(case.doCleanups)
                case.setUp()
                f = case.f
                counter = f.root.parent / "counter"
                counter.write_text("0")
                name = shlex.quote(str(counter))
                operation = (f'before=$(cat {name}) && echo "$((before + 1))" > {name} && after=$(cat {name}) && '
                             """printf '{"before":"%s","after":"%s","result":"incremented"}' "$before" "$after" """)
                f.start(owned=[], checks=[operation], second=mixed)
                if mixed:
                    f.update({"tasks": {"second": {"set": {"verification_commands": ["cat src/two"]}}}})
                token, _ = f.read_delivery(f.target, f.agent)
                executed = f.delivery_cli("api", token, "run-verification", "--check-command", operation,
                                          "--outcome", "operation")
                original = f.writer()["agent_ref"]
                delivered = case.submit("api", executed["writer_verification"])
                paths, runs = [], [executed["evidence"]]
                if mixed:
                    token, _ = case.bind("second")
                    base = head(f.root)
                    (f.root / "src/two").write_text("other writer\n")
                    git(f.root, "add", "--", "src/two")
                    git(f.root, "commit", "-m", "second writer")
                    code = f.delivery_cli("second", token, "run-verification", "--check-command", "cat src/two",
                                          "--changed-path", "src/two")
                    diff = f.write("scope-now.json", {"repositories": [scope(f.root, base, head(f.root))]})
                    delivered = case.submit("second", code["writer_verification"], diff=diff)
                    paths.append("src/two")
                    runs.append(code["evidence"])
                self.assertEqual("ready", delivered["qa"]["status"], delivered)
                finding = {"blocking": True, "severity": "P2", "owner_role": "xy-backend",
                           "evidence_refs": [f"verification-run:{runs[0]['path']}@{runs[0]['sha256']}"],
                           "detail": "unexpected external state", "next_step": "review the original operation"}
                failed = case.independent_review(paths, runs, finding=finding)
                self.assertEqual("review_writer_rework", failed["next_action"], failed)
                action, = failed["rework"]
                self.assertEqual("api", action["task_id"])
                proof = action["rework_from_qa"]
                self.assertNotIn("affected_path", proof)
                before = f.sha
                stale = deepcopy(proof)
                stale["affected_outcome"]["verification"]["sha256"] = "a" * 64
                fake_path = {**proof, "affected_path": "src/two"}
                fake_path.pop("affected_outcome")
                wrong = "second" if mixed else "api"
                for target, invalid in (("api", stale), (wrong, fake_path), (wrong, {**proof, "finding_index": 7})):
                    with self.assertRaises(ValueError):
                        f.update({"tasks": {target: {"rework_from_qa": invalid}}})
                    self.assertEqual(before, f.sha)
                if mixed:
                    with self.assertRaises(ValueError):
                        f.update({"tasks": {"second": {"rework_from_qa": proof}}})
                f.update({"tasks": {"api": {"rework_from_qa": proof}}})
                writer = f.writer()
                self.assertEqual(("DECLARED", 1, original),
                                 (writer["state"], writer["task_revision"], writer["agent_ref"]))
                if mixed:
                    self.assertEqual("BUILD_VERIFIED", f.load()["tasks"][1]["state"])
                self.assertEqual("1", counter.read_text().strip())

    def test_worktree_no_change_uses_writer_baseline_and_waits_for_integrated_head(self):
        f = self.f
        command = "grep 'Fixture standards' docs/STANDARDS.md"
        f.start(isolated=True, checks=[command], owned=["docs/STANDARDS.md"])
        token, _ = f.read_delivery(f.target, f.agent)
        run = f.delivery_cli("api", token, "run-verification", "--check-command", command,
                             "--outcome", "no_change", "--reason", "standards already present")
        pending = self.submit("api", run["writer_verification"])
        self.assertEqual("writer_or_integration_barrier", pending["qa"]["reason"], pending)
        integration = Path(f.load()["worktree_integrations"][f.request]["root"])
        revision = head(integration)
        log = f.write("candidate.log", git(integration, "show", "HEAD:docs/STANDARDS.md"))
        f.update({"integrations": {f.request: {"head_revision": revision,
            "verification": [{"command": "git show HEAD:docs/STANDARDS.md", "exit_code": 0,
                              "log_ref": log["path"], "head_revision": revision}]}}})
        ready = f.advance(scope=None, verification=None)
        self.assertEqual("ready", ready["qa"]["status"], ready)
        pack = records.decode(Path(ready["qa"]["pack"]["path"]).read_bytes())
        reviewed = pack["task"]["qa_scope_ref"]
        self.assertEqual([], reviewed["repositories"][0]["changed_paths"])
        self.assertEqual(["docs/STANDARDS.md"], reviewed["writer_outcomes"][0]["outcome"]["reviewed_paths"])

    def test_reject_empty_code_forged_outcome_partial_scope_and_missing_run(self):
        f = self.f
        command = "cat src/one"
        f.start(checks=[command])
        token, _ = f.read_delivery(f.target, f.agent)
        delivery = f.delivery_cli("api", token, "run-verification", "--check-command", command,
                                  "--outcome", "no_change", "--reason", "already applied")["writer_verification"]
        before = f.sha
        for change, error in (
                (lambda d: d.pop("outcome"), "actual delivered files"),
                (lambda d: d["outcome"].update(kind="code"), "no_change or operation"),
                (lambda d: d["outcome"].update(reason=" "), "reason"),
                (lambda d: d["outcome"].update(reviewed_paths=[]), "complete original"),
                (lambda d: d["checks"][0].pop("run_evidence"), "run-verification"),
                (lambda d: d.update(task_revision=2), "revision"),
                (lambda d: d.update(outcome={"kind": "operation", "reviewed_paths": ["src/one"]}), "before")):
            with self.subTest(error=error):
                invalid = deepcopy(delivery)
                change(invalid)
                result = self.submit("api", invalid)
                self.assertIn(error, result["writer"]["reason"])
                self.assertEqual(("RUNNING", before), (f.writer()["state"], f.sha))

    def test_non_file_outcome_cannot_hide_staged_or_committed_changes(self):
        f = self.f
        command = "cat src/one"
        f.start(checks=[command])
        token, _ = f.read_delivery(f.target, f.agent)
        before = f.sha
        source = f.root / "src/one"
        original = source.read_bytes()
        source.write_text("real change\n")
        git(f.root, "add", "--", "src/one")
        source.write_bytes(original)
        for stage in ("index", "commit"):
            if stage == "commit":
                git(f.root, "commit", "-m", "staged fixture change")
                source.write_text("real change\n")
            with self.subTest(stage=stage):
                run = f.delivery_cli("api", token, "run-verification", "--check-command", command,
                                     "--outcome", "no_change", "--reason", "unchanged")
                result = self.submit("api", run["writer_verification"])
                self.assertIn("baseline changed", result["writer"]["reason"])
                self.assertEqual(("RUNNING", before), (f.writer()["state"], f.sha))

    def test_directory_baseline_cannot_lose_preexisting_changes(self):
        command = "cat src/one"
        for state in ("clean", "edited", "staged", "untracked"):
            with self.subTest(state=state):
                case = WriterOutcomeTest()
                self.addCleanup(case.doCleanups)
                case.setUp()
                f = case.f
                f.start(light=True, assessment="not_required", checks=[command], owned=["src"])
                path = f.root / ("src/extra" if state == "untracked" else "src/one")
                if state != "clean":
                    path.write_text("preexisting\n")
                if state == "staged":
                    git(f.root, "add", "--", "src/one")
                token, _ = f.read_delivery(f.target, f.agent)
                before = f.sha
                if state == "untracked":
                    path.unlink()
                elif state != "clean":
                    path.write_text("delivered fixture\n")
                    git(f.root, "add", "--", "src/one")
                run = f.delivery_cli("api", token, "run-verification", "--check-command", command,
                                     "--outcome", "no_change", "--reason", "appears unchanged")
                result = case.submit("api", run["writer_verification"])
                if state == "clean":
                    self.assertEqual("BUILD_VERIFIED", result["writer"]["state"], result)
                else:
                    self.assertIn("baseline", result["writer"]["reason"])
                    self.assertEqual(("RUNNING", before), (f.writer()["state"], f.sha))

    def test_directory_uses_raw_crlf_before_and_after_signature(self):
        f = self.f
        command = "grep 'delivered fixture' src/one"
        f.start(light=True, assessment="not_required", checks=[command], owned=["src"])
        source = f.root / "src/one"
        original = b"delivered fixture\r\n"
        (f.root / ".gitattributes").write_text("src/one text eol=crlf\n")
        source.write_bytes(original)
        git(f.root, "add", "--", ".gitattributes", "src/one")
        git(f.root, "commit", "-m", "normalize fixture to LF")
        self.assertEqual(b"delivered fixture\n", git(f.root, "show", "HEAD:src/one"))
        self.assertEqual(b"", git(f.root, "status", "--porcelain", "--", "src"))
        token, _ = f.read_delivery(f.target, f.agent)
        before = f.sha
        args = ("api", token, "run-verification", "--check-command", command)
        unchanged = f.delivery_cli(*args, "--changed-path", "src/one")
        self.assertEqual((0, original), (unchanged["exit_code"], source.read_bytes()))
        denied = self.submit("api", unchanged["writer_verification"])
        self.assertIn("actual changed files", denied["writer"]["reason"])
        self.assertEqual(("RUNNING", before), (f.writer()["state"], f.sha))
        # Git 仍显示干净时，真实换行变化也不能以无改动交付。
        source.write_bytes(b"delivered fixture\n")
        git(f.root, "add", "--", "src/one")
        self.assertEqual(b"delivered fixture\n", source.read_bytes())
        self.assertEqual(b"", git(f.root, "status", "--porcelain", "--", "src"))
        hidden = f.delivery_cli(*args, "--outcome", "no_change", "--reason", "Git reports clean")
        self.assertIn("baseline changed", self.submit("api", hidden["writer_verification"])["writer"]["reason"])
        self.assertEqual(before, f.sha)
        source.write_bytes(b"delivered fixture revised\r\n")
        git(f.root, "add", "--", "src/one")
        git(f.root, "commit", "-m", "actual change after signature")
        changed = f.delivery_cli(*args, "--changed-path", "src/one")
        accepted = self.submit("api", changed["writer_verification"])
        self.assertEqual("BUILD_VERIFIED", accepted["writer"]["state"], accepted)

    def test_directory_verifies_real_execute_bits_without_invoking_external_filters(self):
        f = self.f
        command = "cat src/one"
        f.start(light=True, assessment="not_required", checks=[command], owned=["src"])
        source = f.root / "src/one"
        marker = f.root.parent / "filter-called"
        git(f.root, "config", "core.filemode", "false")
        git(f.root, "config", "filter.probe.clean", f"echo invoked >> {shlex.quote(str(marker))} && cat")
        (f.root / ".gitattributes").write_text("src/one filter=probe\n")
        source.chmod(0o755)
        self.assertTrue(git(f.root, "ls-tree", "HEAD", "--", "src/one").startswith(b"100644 "))
        token, _ = f.read_delivery(f.target, f.agent)
        args = ("api", token, "run-verification", "--check-command", command, "--changed-path", "src/one")
        before = f.sha
        unchanged = f.delivery_cli(*args)
        denied = self.submit("api", unchanged["writer_verification"])
        self.assertIn("actual changed files", denied["writer"]["reason"])
        self.assertEqual(("RUNNING", before), (f.writer()["state"], f.sha))
        source.chmod(0o644)
        changed = f.delivery_cli(*args)
        accepted = self.submit("api", changed["writer_verification"])
        self.assertEqual("BUILD_VERIFIED", accepted["writer"]["state"], accepted)
        self.assertFalse(marker.exists())

    def test_code_requires_each_actual_delta_in_light_and_full(self):
        for light, owned in ((True, ["src/one", "src/never.py"]), (False, ["src"])):
            with self.subTest(light=light):
                case = WriterOutcomeTest()
                self.addCleanup(case.doCleanups)
                case.setUp()
                f = case.f
                command = "cat src/one"
                f.start(light=light, assessment="not_required" if light else None, checks=[command], owned=owned)
                token, _ = f.read_delivery(f.target, f.agent)
                before = f.sha
                for path in owned if light else ["src/one"]:
                    run = f.delivery_cli("api", token, "run-verification", "--check-command", command,
                                         "--changed-path", path)
                    result = case.submit("api", run["writer_verification"])
                    self.assertIn("actual changed files", result["writer"]["reason"])
                    self.assertEqual(("RUNNING", before), (f.writer()["state"], f.sha))
                base = head(f.root)
                (f.root / "src/one").write_text("real delivery\n")
                git(f.root, "add", "--", "src/one")
                git(f.root, "commit", "-m", "actual change after signature")
                run = f.delivery_cli("api", token, "run-verification", "--check-command", command,
                                     "--changed-path", "src/one")
                if light:
                    invalid = deepcopy(run["writer_verification"])
                    invalid["files"]["src/never.py"] = None
                    self.assertIn("actual changed files", case.submit("api", invalid)["writer"]["reason"])
                    self.assertEqual(before, f.sha)
                diff = None if light else f.write("current.json", {"repositories": [scope(f.root, base, head(f.root))]})
                result = case.submit("api", run["writer_verification"], diff=diff)
                self.assertEqual("BUILD_VERIFIED", result["writer"]["state"], result)
                self.assertEqual("not_required" if light else "ready", result["qa"]["status"], result)

    def test_revision_before_first_registration(self):
        for host_event in (False, True):
            with self.subTest(host_event=host_event):
                case = WriterOutcomeTest()
                self.addCleanup(case.doCleanups)
                case.setUp()
                case.verify_new_directory_revision(host_event)

    def verify_new_directory_revision(self, host_event):
        f = self.f
        name = "src/new/generated"
        command = "cat " + name
        f.start(checks=[command], owned=["src/one", "src/new"])
        token, _ = f.read_delivery(f.target, f.agent)
        base = head(f.root)
        (f.root / "src/new").mkdir()
        (f.root / name).write_text("created before first registration\n")
        git(f.root, "add", "--", name)
        git(f.root, "commit", "-m", "generated file")
        diff = f.write("delta.json", {"repositories": [scope(f.root, base, head(f.root))]})
        options = ["run-verification", "--check-command", command, "--changed-path", name]
        old = f.delivery_cli("api", token, *options)["writer_verification"]
        fields = {"controlled_document_projection": fixtures.no_document_change(), "goal": "Recheck generated file"}
        f.update({"tasks": {"api": {"revise": {"set": fields, "source": "user:append"}}}})
        args = f.root, f.pm, f.agent, f.request, "api"
        renewed = task_delivery.refresh(*args, token, installed=None)["delivery_credential"]
        task_delivery.read_task(*args, renewed, installed=None)
        before = f.sha
        unacknowledged = self.submit("api", dict(old, task_revision=1), host_event=host_event)
        self.assertIn("acknowledgment", unacknowledged["writer"]["reason"])
        self.assertEqual(before, f.sha)
        task_delivery.acknowledge(*args, renewed, 1, "fixture:revision", installed=None)
        current = f.delivery_cli("api", renewed, *options)["writer_verification"]
        before = f.sha
        for invalid in (old, dict(current, agent_ref={"host": "codex", "agent_id": "/root/other"}),
                        dict(current, checks=old["checks"]), dict(current, files={**current["files"], "outside": None})):
            rejected = self.submit("api", invalid, host_event=host_event)
            self.assertEqual(("RUNNING", before), (rejected["writer"]["state"], f.sha))
        if host_event:
            # 换发后在原缺失路径下出现独立仓库，即使文件字节和执行位相同也不能登记。
            git(f.root / "src/new", "init", "-b", "main")
            rejected = self.submit("api", current, host_event=True)
            self.assertEqual(("RUNNING", before), (rejected["writer"]["state"], f.sha))
            (f.root / "src/new/.git").rename(f.root.parent / "nested-git")
        verified = self.submit("api", current, diff=diff, host_event=host_event)
        self.assertEqual("BUILD_VERIFIED", verified["writer"]["state"], verified)
        self.assertEqual(1, f.writer()["revision_result"]["revision"])
        self.assertEqual("ready", verified["qa"]["status"], verified)

    def test_revision_can_reverify_only_a_previous_sealed_delivery(self):
        for host_event in (False, True):
            with self.subTest(host_event=host_event):
                case = WriterOutcomeTest()
                self.addCleanup(case.doCleanups)
                case.setUp()
                case.verify_sealed_revision(host_event)

    def verify_sealed_revision(self, host_event):
        f = self.f
        command = "cat src/one"
        f.start(checks=[command], owned=["src/one", "src/never.py"])
        token, _ = f.read_delivery(f.target, f.agent)
        base = head(f.root)
        (f.root / "src/one").write_text("recheck this actual change\n")
        git(f.root, "add", "--", "src/one")
        git(f.root, "commit", "-m", "signed change")
        diff = f.write("original-delta.json", {"repositories": [scope(f.root, base, head(f.root))]})
        options = ["run-verification", "--check-command", command, "--changed-path", "src/one"]
        first = f.delivery_cli("api", token, *options)
        self.assertEqual("ready", self.submit("api", first["writer_verification"], diff=diff)["qa"]["status"])
        agent, child = f.agent, f.child
        finding = {"blocking": True, "severity": "P1", "owner_role": "xy-backend",
                   "detail": "review the original delivery", "next_step": "recheck before acceptance",
                   "evidence_refs": ["src/one:1"]}
        failed = self.independent_review(["src/one"], [first["evidence"]], finding=finding)
        action, = failed["rework"]
        f.update({"tasks": {"api": {"rework_from_qa": action["rework_from_qa"]}}})
        f.update({"tasks": {"api": {"set": {"state": "RUNNING"}}}})
        f.agent, f.child = agent, child
        args = f.root, f.pm, f.agent, f.request, "api"
        renewed = task_delivery.refresh(*args, token, installed=None)["delivery_credential"]
        task_delivery.read_task(*args, renewed, installed=None)
        task_delivery.acknowledge(*args, renewed, 1, "fixture:revision", installed=None)
        current = f.delivery_cli("api", renewed, *options)
        proof = current["writer_verification"]
        forged = deepcopy(proof)
        forged["files"]["src/never.py"] = None
        self.assertEqual("RUNNING", self.submit("api", forged, host_event=host_event)["writer"]["state"])
        self.assertEqual("RUNNING", self.submit("api", first["writer_verification"], host_event=host_event)["writer"]["state"])
        verified = self.submit("api", proof, diff=diff, host_event=host_event)
        self.assertEqual("BUILD_VERIFIED", verified["writer"]["state"], verified)

    def test_check_verification_redacts_failures_and_preserves_the_original_execution(self):
        f = self.f
        counter = f.root.parent / "counter"
        command = "echo once >> " + shlex.quote(str(counter)) + "; cat src/one; exit 7"
        f.start(checks=[command])
        token, _ = f.read_delivery(f.target, f.agent)
        failed = f.delivery_cli("api", token, "run-verification", "--check-command", command)
        options = ["check-verification", "--input", failed["evidence"]["path"],
                   "--evidence-sha256", failed["evidence"]["sha256"]]
        checked = f.delivery_cli("api", token, *options)
        for field in ("exit_code", "status", "reason", "stage", "retained_state", "next_action", "recovery",
                      "output", "evidence"):
            self.assertEqual(failed[field], checked[field])
        self.assertEqual(("failed", 7), (checked["status"], checked["exit_code"]))
        before = f.sha
        argv = ["qa_handoff_cli.py", *options, "--pm-id", f.pm, "--agent-id", f.agent,
                "--request-id", f.request, "--task-id", "api"]

        def rejected():
            error = StringIO()
            with (patch("sys.argv", argv), patch("sys.stdin", StringIO(token + "\n")), redirect_stderr(error)):
                self.assertEqual(2, qa_handoff_cli.main())
            self.assertNotIn(token, error.getvalue())
            self.assertNotIn(str(f.root.parent), error.getvalue())
            item = json.loads(error.getvalue())
            self.assertEqual(("blocked", "unchanged"), (item["status"], item["retained_state"]))
            self.assertTrue(all(item[key] for key in ("reason", "stage", "next_action", "recovery")))
            self.assertEqual(before, f.sha)
            return item

        for reason in ("verification_log_invalid", "verification_scope_changed", "verification_environment_changed"):
            with patch("lib.harness.qa.verification_evidence.check", side_effect=VerificationCheckError(reason)):
                self.assertEqual(reason, rejected()["reason"])
        with patch("lib.harness.qa.verification_evidence.check", side_effect=OSError(token)):
            self.assertEqual("verification_review_unavailable", rejected()["reason"])
        original = f.root / "src/one"
        body = original.read_bytes()
        original.write_bytes(b"changed")
        rejected()
        original.write_bytes(body)
        records.record_path(Path(failed["output"]["path"])).write_text("tampered")
        rejected()
        self.assertEqual(["once"], counter.read_text().splitlines())

    def test_cli_checks_bound_identity_and_role_before_command_selection(self):
        f = self.f
        source = graph()
        source["tasks"][0].pop("controlled_document_projection", None)
        source["tasks"][0]["task_type"] = "evidence"
        f.original.write_text(json.dumps(source))
        task_pool.register(f.root, f.pm, f.target["record"], f.sha, None)
        token, _ = self.bind("api")
        before = f.sha
        argv = ["qa_handoff_cli.py", "run-verification", "--pm-id", f.pm, "--agent-id", f.agent]

        def rejected(*args):
            error = StringIO()
            with (patch("sys.argv", argv + list(args)), patch("sys.stdin", StringIO(token + "\n")),
                  redirect_stderr(error)):
                self.assertEqual(2, qa_handoff_cli.main())
            self.assertNotIn(token, error.getvalue())
            self.assertEqual(before, f.sha)
            return json.loads(error.getvalue())

        with patch("lib.hosts.factory.packaged_host", return_value="codex"):
            manual = rejected("--task-pack", str(f.original))
            self.assertIn("--task-id", manual["error"])
            self.assertEqual(("identity", "verification_identity_required"), (manual["stage"], manual["reason"]))
        bound = rejected("--request-id", f.request, "--task-id", "api")
        self.assertIn("Writer or independent Reviewer", bound["error"])
        self.assertEqual(("role", "verification_role_invalid"), (bound["stage"], bound["reason"]))

    def test_cli_rejects_invalid_selection_without_running_and_keeps_failure_evidence(self):
        f = self.f
        command = "printf 'failure log'; exit 2"
        f.start(checks=[command])
        token, _ = f.read_delivery(f.target, f.agent)
        argv = ["qa_handoff_cli.py", "run-verification", "--pm-id", f.pm, "--agent-id", f.agent,
                "--request-id", f.request, "--task-id", "api", "--check-command"]
        before = f.sha
        for args, reason in ((["touch unexpected"], "verification_command_unavailable"),
                             ([command, "--outcome", "no_change"], "verification_input_invalid"),
                             ([command, "--outcome", "operation", "--changed-path", "src/one"], "verification_input_invalid")):
            err = StringIO()
            with patch("sys.argv", argv + args), patch("sys.stdin", StringIO(token + "\n")), redirect_stderr(err):
                self.assertEqual(2, qa_handoff_cli.main())
            self.assertNotIn(token, err.getvalue())
            self.assertEqual(reason, json.loads(err.getvalue())["reason"])
        err = StringIO()
        with (patch("sys.argv", argv + [command]), patch("sys.stdin", StringIO(token + "\n")), redirect_stderr(err),
              patch("lib.harness.qa.verification_evidence.run",
                    side_effect=OSError("selected verification command must occur once " + token))):
            self.assertEqual(2, qa_handoff_cli.main())
        self.assertNotIn(token, err.getvalue())
        self.assertEqual("verification_scope_unavailable", json.loads(err.getvalue())["reason"])
        self.assertFalse((f.root / "unexpected").exists())
        failed = f.delivery_cli("api", token, "run-verification", "--check-command", command,
                                "--outcome", "no_change", "--reason", "unchanged")
        self.assertEqual(("failed", 2, "verification_failed"), (failed["status"], failed["exit_code"], failed["reason"]))
        self.assertEqual("failure log", Path(failed["output"]["path"]).read_text())
        self.assertIn("exit outcome", self.submit("api", failed["writer_verification"])["writer"]["reason"])
        self.assertEqual(before, f.sha)
