"""Exercise the bound Reviewer entry point against actual Writer subprocess captures."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from lib.delivery import qa_handoff_cli
from lib.delivery.worktree_cli import git, head, scope
from lib.harness.dispatch import task_pool
from lib.harness.qa import verification_evidence
from tests.harness.dispatch import test_writer_qa_handoff as fixtures
from tests.harness.qa.acceptance_fixtures import self_check


class BoundReviewerTest(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.WriterQAHandoffTest()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)

    def inspect_runs(self, *flags, expected=0):
        f = self.f
        args = ["qa-handoff", "check-verification", "--pm-id", f.pm, "--agent-id", f.agent,
                "--request-id", f.request, "--task-id", self.task, "--writer-evidence", *flags]
        out, err = StringIO(), StringIO()
        with (patch.object(sys, "argv", args), patch.object(sys, "stdin", StringIO(self.token + "\n")),
              redirect_stdout(out), redirect_stderr(err)):
            code = qa_handoff_cli.main()
        response = out.getvalue() or err.getvalue()
        self.assertNotIn(self.token, response)
        self.assertEqual(expected, code, response)
        return json.loads(response), len(response.encode())

    def handoff(self, plans, **options):
        f = self.f
        f.start(checks=plans, **options)
        self.task = "api"
        self.token, writer = f.read_delivery(f.target, f.agent)
        self.assertNotIn("qa_guidance", writer)
        blocked, _ = self.inspect_runs(expected=2)
        self.assertEqual("verification_authority_unavailable", blocked["reason"])
        base = head(f.root)
        (f.root / "src/one").write_text("current version")
        git(f.root, "commit", "-m", "isolated fixture", "--", "src/one")
        f.scope = f.write("scope.json", {"repositories": [scope(f.root, base, head(f.root))]})
        verification = f.run_delivery(plans[0]["run"], "src/one", delivery=(self.token, writer))
        for plan in plans[1:]:
            result = f.delivery_cli("api", self.token, "run-verification", "--check-command", plan["run"],
                                    "--changed-path", "src/one")
            verification["checks"].extend(result["writer_verification"]["checks"])
        verification["self_review"] = self_check(writer["task_pack"], verification)
        f.verification = f.write("combined.json", verification)
        ready = f.advance(codex_rollout=f.rollout(), standards=None, capacity=fixtures.CAPACITY)
        self.assertEqual("ready", ready.get("qa", {}).get("status"), ready)
        target = ready["qa"]["target"]
        claim = task_pool.operate(f.root, f.pm, "claim", fixtures.CAPACITY, target=target,
                                  expected=ready["qa"]["record_sha256"])
        self.task, f.agent = target["task_id"], "/root/reviewer"
        task_pool.bind(f.root, f.pm, claim, {"host": f.host, "agent_id": f.agent})
        self.token, self.review = f.read_delivery(target, f.agent)
        return verification["checks"]


class EvidenceReuseTest(BoundReviewerTest):
    def test_only_changed_or_missing_checks_need_attention(self):
        f = self.f
        dep = f.root / "dependency"
        dep.write_text("expected")
        commands = [{"run": "printf a >> calls && test -s src/one", "expected": "exit 0", "inputs": ["src/one"]},
                    {"run": "printf b >> calls && cat dependency", "expected": "expected", "inputs": ["dependency"]}]
        checks = self.handoff(commands)
        before = f.sha
        complete, size = self.inspect_runs()
        (f.root / "unrelated").write_text("unrelated change")
        short, compact = self.inspect_runs("--summary")
        self.assertEqual((short, compact), self.inspect_runs("--summary"))
        self.assertLess(compact, size)
        print(f"Writer evidence UTF-8 bytes per read: full={size}, summary={compact}, saved={size - compact}")
        self.assertEqual("matched", short["status"])
        self.assertEqual(self.review["pack_sha256"], short["task_pack_sha256"])
        self.assertEqual(f.verification, short["writers"][0]["verification"])
        for i, row in enumerate(short["writers"][0]["checks"]):
            full = complete["writers"][0]["checks"][i]
            self.assertEqual(row, {key: full[key] for key in row})
            self.assertEqual((i + 1, "matched", checks[i]["run_evidence"]),
                             (row["position"], row["reuse"], row["evidence"]))
            self.assertEqual(checks[i]["output"], full["output"])
            self.assertNotIn("command", row)
        # 已交给 QA 的原运行引用在验收时仍须核实 diff 以外的声明输入。
        ref = short["writers"][0]["checks"][1]["evidence"]
        log_ref = f"verification-run:{ref['path']}@{ref['sha256']}"
        validation = (log_ref, checks[1], self.review["task_pack"],
                      {"task_pack_sha256": self.review["pack_sha256"]}, {"audit_result": "PASS"})
        self.assertEqual(ref["sha256"], verification_evidence.validate_log_reference(*validation)[0])
        for value in ("changed", None):
            with self.subTest(dependency=value):
                if value is None:
                    dep.unlink()
                else:
                    dep.write_text(value)
                result, _ = self.inspect_runs("--summary", expected=1)
                first, second = result["writers"][0]["checks"]
                self.assertEqual(("matched", "recheck_required", "verification_scope_changed"),
                                 (first["reuse"], second["reuse"], second["reason"]))
                if value is not None:
                    with self.assertRaisesRegex(ValueError, "inputs changed"):
                        verification_evidence.validate_log_reference(*validation)
        dep.write_text("expected")
        with patch.dict(os.environ, {"AWF_CHANGED_TOOLCHAIN": "yes"}):
            result, _ = self.inspect_runs(expected=1)
            self.assertEqual(["verification_environment_changed"] * 2,
                             [row["reason"] for row in result["writers"][0]["checks"]])
        Path(checks[0]["output"]["path"]).write_bytes(b"replacement")
        result, _ = self.inspect_runs(expected=1)
        first, second = result["writers"][0]["checks"]
        self.assertEqual(("verification_log_invalid", "matched"), (first["reason"], second["reuse"]))
        self.assertEqual("ab", (f.root / "calls").read_text())
        self.assertEqual(before, f.sha)

    def test_light_without_input_declaration_still_requires_review(self):
        checks = self.handoff([{"run": "test -s src/one", "expected": "exit 0"}],
                              light=True, assessment="required")
        result, _ = self.inspect_runs("--summary")
        row = result["writers"][0]["checks"][0]
        self.assertEqual(("review_required", "verification_inputs_undeclared", checks[0]["run_evidence"]),
                         (row["reuse"], row["reason"], row["evidence"]))
        self.assertEqual("BUILD_VERIFIED", self.f.writer()["state"])
