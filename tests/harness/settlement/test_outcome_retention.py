"""清理预览须保留 Writer 原始结果、验证日志和签发证明。"""
import json
from pathlib import Path
import shlex
import unittest

from lib.harness.dispatch.task_pool import BUILD_VERIFICATION_PREFIX
from lib.harness.settlement.closeout import keep_scratch
from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError
from tests.harness.dispatch import test_writer_outcomes as fixtures


class OutcomeRetentionTest(unittest.TestCase):
    def setUp(self):
        self.writer = fixtures.WriterOutcomeTest()
        self.addCleanup(self.writer.doCleanups)
        self.writer.setUp()
        self.f = self.writer.f

    def deliver(self, command, kind, *options):
        f = self.f
        f.start(light=True, assessment="not_required", checks=[command])
        token, _ = f.read_delivery(f.target, f.agent)
        if kind == "code":
            (f.root / "src/one").write_text("changed fixture\n")
        run = f.delivery_cli("api", token, "run-verification", "--check-command", command,
                             "--outcome", kind, *options)
        verified = run["writer_verification"]
        result = self.writer.submit("api", verified)
        self.assertEqual("BUILD_VERIFIED", result["writer"]["state"], result)
        entry = f.writer()["acceptance_evidence"][-1]
        self.assertTrue(entry.startswith(BUILD_VERIFICATION_PREFIX))
        build = records.decode(entry.removeprefix(BUILD_VERIFICATION_PREFIX))
        check, = verified["checks"]
        expected = (build["verification"], check["output"], check["run_evidence"])
        self.assertEqual({Path(ref["path"]).name for ref in expected}, set(self.kept()))
        return build

    def kept(self, replacement=None):
        source = self.f.load()
        if replacement is not None:
            body = json.dumps(replacement, ensure_ascii=False, sort_keys=True)
            source["task"]["acceptance_evidence"][-1] = BUILD_VERIFICATION_PREFIX + body
        return keep_scratch(self.f.scratch, [(records.record_path(self.f.original), source)], ())

    def test_no_change_requires_the_exact_sealed_conclusion(self):
        build = self.deliver("grep 'delivered fixture' src/one", "no_change", "--reason", "already present")
        original = self.kept()
        (self.f.root / "src/one").write_text("later revision\n")
        self.assertEqual(original, self.kept())
        missing = dict(build)
        outcome = missing.pop("outcome")
        for label, altered in (("missing", missing), ("null", {**build, "outcome": None}),
                               ("changed", {**build, "outcome": {**outcome, "reason": "different"}})):
            with self.subTest(label=label), self.assertRaisesRegex(TaskGraphError, "registered delivery"):
                self.kept(altered)

    def test_operation_retains_the_actual_state_check_and_rejects_changed_output(self):
        setting = self.f.root.parent / "setting"
        setting.write_text("off")
        target = shlex.quote(str(setting))
        command = (f'before=$(cat {target}) && printf on > {target} && after=$(cat {target}) && '
                   """printf '{"before":"%s","after":"%s","result":"applied"}' "$before" "$after" """)
        build = self.deliver(command, "operation")
        self.assertEqual("on", setting.read_text())
        self.assertEqual("operation", build["outcome"]["kind"])
        output = records.record_path(Path(build["checks"][0]["output"]["path"]))
        output.write_bytes(b"changed result")
        with self.assertRaisesRegex(TaskGraphError, "fingerprint changed"):
            self.kept()

    def test_code_and_supplemental_receipts_cannot_acquire_an_outcome(self):
        build = self.deliver("cat src/one", "code", "--changed-path", "src/one")
        self.assertNotIn("outcome", build)
        forged = {"kind": "no_change", "reason": "unchanged", "reviewed_paths": ["src/one"]}
        with self.assertRaisesRegex(TaskGraphError, "registered delivery"):
            self.kept({**build, "outcome": forged})
        output = build["checks"][0]["output"]
        supplemental = self.f.write("supplement.json", {"checks": [{"output": output}], "outcome": forged})
        with self.assertRaisesRegex(TaskGraphError, "supplemental Writer outcome"):
            self.kept(supplemental)
