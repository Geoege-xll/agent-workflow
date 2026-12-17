"""Exercise the delivered commands and decision format with a bound Reviewer."""

import json
from pathlib import Path
import shlex
import subprocess

from lib.harness.dispatch import task_delivery
from tests.harness.qa.test_evidence_reuse import BoundReviewerTest


class ReviewerGuidanceTest(BoundReviewerTest):
    def invoke(self, command, *, expected=0):
        result = subprocess.run(shlex.split(command), input=self.token + "\n", cwd=self.f.root,
                                capture_output=True, text=True, timeout=30)
        self.assertNotIn(self.token, command + result.stdout + result.stderr)
        self.assertEqual(expected, result.returncode, result.stderr or result.stdout)
        if expected:
            self.assertFalse(result.stdout)
        return json.loads(result.stdout or result.stderr)

    def test_delivered_commands_reuse_writer_run_and_preserve_blocking_findings(self):
        writer_check = "printf x >> calls && test -s src/one"
        checks = self.handoff([{"run": writer_check, "expected": "exit 0", "inputs": ["src/one"]}])
        guide = self.review["qa_guidance"]
        reading = self.invoke(guide["read_standards"])
        summary = self.invoke(guide["check_writer"])
        check = summary["writers"][0]["checks"][0]
        self.assertEqual(("matched", checks[0]["run_evidence"]), (check["reuse"], check["evidence"]))
        self.assertIn("verification_runs", summary["compose_input"])
        self.assertIn("No QA commands", guide["supplement"])
        # QA 未登记独立命令时不能借用 Writer 计划，即便其原始运行仍然有效。
        denied = guide["check_writer"].replace("check-verification", "run-verification").replace(
            "--writer-evidence --summary", "--check-command " + shlex.quote(writer_check))
        rejected = self.invoke(denied, expected=2)
        self.assertIn("check-verification", rejected["recovery"])

        source, anchor = guide["decision_format"].split("#")
        body = (Path(self.review["source_root"]) / source).read_text()
        section = next(part for part in body.split("\n## ")
                       if part.splitlines()[0].lower().replace(" ", "-") == anchor)
        examples = [json.loads(item.split("```", 1)[0]) for item in section.split("```json\n")[1:]]
        decision, blocker = examples
        self.assertNotIn(decision["audit_result"], ("PASS", "FAIL"))
        rules = [rule for leaf in self.review["task_pack"]["standards_contract"]["leaves"] for rule in leaf["rule_ids"]]
        decision.update(audit_result="PASS", verification_runs=[check["evidence"]])
        decision["review_method"].update(selected="internal-xy-qa-procedure", fallback_reason="missing",
                                         capability_evidence=["fixture:no native or installed review"])
        decision["skill_evidence"]["skills_used"] = ["xy-qa-review"]
        details = decision["review_details"]
        details["project_read"]["sha256"] = reading["sha256"]
        target = self.review["task_pack"]["acceptance_targets"][0]
        details["acceptance"][0].update(writer_id=target["writer_id"], platform=target["platforms"][0],
            requirement=target["requirements"][0], state="fixture", observed="src/one contains data",
            run_sha256=check["evidence"]["sha256"])
        decision["path_groups"][0].update(paths=["src/one"], rule_ids=rules, reason="modified source")
        decision["rule_groups"][0].update(rule_ids=rules, severity="hard", disposition="pass",
                                          evidence_refs=["diff:src/one"])
        path = Path(guide["decision_file"])
        self.assertEqual(self.f.scratch, path.parent)
        self.assertFalse(path.exists())
        path.write_text(json.dumps(decision))
        receipt = self.invoke(guide["compose"])
        self.assertEqual("PASS", receipt["audit_result"])
        self.assertEqual(self.review["settlement_pack_sha256"], receipt["handoff_ref"]["task_pack_sha256"])
        self.assertEqual(writer_check, receipt["review_details"]["verification"][0]["command"])
        decision["audit_result"] = "FAIL"
        path.write_text(json.dumps(decision))
        self.assertIn("blocking", self.invoke(guide["compose"], expected=2)["error"])
        blocker.update(detail="missing second mandatory target", evidence_refs=["fixture:missing"],
                       next_step="obtain the second target log")
        details["findings"].append(blocker)
        path.write_text(json.dumps(decision))
        failed = self.invoke(guide["compose"])
        self.assertEqual(("FAIL", [blocker]), (failed["audit_result"], failed["review_details"]["findings"]))
        self.assertEqual("x", (self.f.root / "calls").read_text())

    def test_host_paths_are_quoted_and_credentials_stay_off_argv(self):
        root = self.f.root / "QA's project"
        package = str(root / "plugin ; $HOME")
        data = str(root / "data ' slot")
        task = {"id": "qa", "request_id": "req", "verification_commands": ["test -s src/one"]}
        facts = {"identity": {"source": {"source_root": package}, "agent_ref": {"agent_id": "agent"}},
                 "formal": {"path": str(self.f.scratch / "pack.json"), "sha256": "a" * 64}, "plugin_data": data}
        for host in ("codex", "claude"):
            pm = host + ":pm"
            guide = task_delivery._qa_guidance(root, pm, facts, task, host)
            self.assertEqual(host == "claude", "private stdin" in guide["transport"])
            self.assertIn("--check-command", guide["supplement"])
            for action in ("read_standards", "check_writer", "compose"):
                args = shlex.split(guide[action])
                self.assertEqual([package + "/plugins/source_pack.py", "--worker-data", data, "helper",
                                  "--project", str(root), "lib/delivery/qa_handoff_cli.py"], args[5:12])
                self.assertEqual(["--pm-id", pm, "--agent-id", "agent", "--request-id", "req", "--task-id", "qa"],
                                 args[13:21])
