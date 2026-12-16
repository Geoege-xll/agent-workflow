"""Cross-platform obligations, original verification and independent handoff checks."""

from copy import deepcopy
from pathlib import Path
import shlex
import sys
import tempfile
import unittest
from uuid import uuid4

from lib.delivery import qa_handoff_cli
from lib.harness.dispatch import task_pool, qa_settlement
from lib.harness.qa import acceptance, verification_evidence
from lib.harness.qa.verification_inputs import validate_command
from lib.harness.task_graph import cli, records
from tests.harness.dispatch import test_writer_qa_handoff as fixtures
from tests.harness.qa import test_foundation_qa as graph_fixture
from tests.harness.qa.acceptance_fixtures import rows


PROBE = {"platform": "web", "tool": "playwright", "interaction": "INTERACTION PASS save completed",
         "visual": "VISUAL PASS centered 160x48 navy", "accessibility": "ACCESSIBILITY PASS focus and button name"}


class AcceptanceTest(unittest.TestCase):
    def test_only_unique_routing_is_completed_and_raw_receipts_stay_strict(self):
        item = {"writer_id": "w", "platforms": ["web"], "requirements": ["save", "edit"], "ui": False,
                "agent_ref": "w1"}
        evidence = {"sha": {"snapshot": {"identity": {"task_id": "w", "agent_ref": "w1"}, "command_plan": "test"}}}
        row = {"state": "edited", "observed": "saved"}
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            acceptance.complete_rows([row], [item], evidence)
        observations = [dict(row, requirement=req) for req in item["requirements"]]
        pack = {"task": {"id": "qa", "agent_ref": "q1"}, "acceptance_targets": [item],
                "standards_contract": {"leaves": []}}
        details = {"acceptance": observations}
        with self.assertRaises(ValueError):
            acceptance.independent_review(pack, details, evidence)
        acceptance.independent_review(pack, details, evidence, compose=True)
        self.assertNotIn("writer_id", observations[0])
        self.assertEqual("sha", details["acceptance"][0]["run_sha256"])
        self.assertNotIn("run_sha256", acceptance.complete_rows(observations, [item], ["a", "b"])[0])
        details["acceptance"][0]["run_sha256"] = "foreign"
        with self.assertRaisesRegex(ValueError, "verified"):
            acceptance.independent_review(pack, details, evidence, compose=True)

    def test_light_conformance_requires_original_smoke_and_resolved_baseline(self):
        from tests.harness.contracts.test_light_ui_copy import light_copy_pack
        task = light_copy_pack()["task"]
        task["agent_ref"] = "w1"
        item = acceptance.target(task)
        self.assertTrue(item.get("light_copy"))
        acceptance.check_plan(task)
        snapshot = {"identity": {"task_id": task["id"], "agent_ref": "w1"}, "light_target": item,
                    "command_plan": "node check-resource.js"}
        runs = {"sha": {"snapshot": snapshot}}
        pack = {"task": {"id": "qa", "agent_ref": "q1", "workflow_level": "Light", "qa_scope_ref": {}},
                "standards_contract": {"leaves": []}}
        row = {"state": "dialog", "observed": "corrected button text loaded", "baseline": "current-theme"}
        details = {"acceptance": [row]}
        acceptance.independent_review(pack, details, runs, compose=True)
        for error, change in [("approved design authority", {"baseline": "unknown"}), ("requires state", {"observed": None})]:
            bad = {k: v for k, v in {**row, **change}.items() if v is not None}
            with self.assertRaisesRegex(ValueError, error):
                acceptance.independent_review(pack, {"acceptance": [bad]}, runs, compose=True)
        snapshot["command_plan"] = "git diff --check"
        with self.assertRaisesRegex(ValueError, "real resource"):
            acceptance.independent_review(pack, details, runs)
        for stricter in [dict(task, workflow_level="Full"), dict(task, owned_paths=["a.wxml", "b.vue"], role="xy-web"),
                         dict(task, ui_change=dict(task["ui_change"], design_authority_refs=[])),
                         dict(task, ui_change=dict(task["ui_change"], design_delta="layout"))]:
            with self.assertRaisesRegex(ValueError, "missing verification probe"):
                acceptance.check_plan(stricter)

    def test_platforms_and_fallback_policy(self):
        for role, platform, tool in [("web", "web", "playwright"), ("web", "wechat", "wechat-devtools"),
                                     ("apple", "apple", "xcuitest"), ("android", "android", "espresso"),
                                     ("desktop", "desktop", "electron"), ("uiux", "design", "prototype-review")]:
            probe = dict(PROBE, platform=platform, tool=tool)
            plan = {"run": "project-e2e", "expected": "exit 0", "probe": probe}
            validate_command(plan, "check")
            writer = {"id": role, "role": "xy-" + role, "owned_paths": ["src"],
                      "surface_kind": "design_ui" if role == "uiux" else "production_ui",
                      "verification_commands": [plan], "output_contracts": ["Save"]}
            item = acceptance.target(writer)
            self.assertEqual([platform], item["platforms"])
            if platform != "web":
                with self.assertRaisesRegex(ValueError, "platform"):
                    acceptance.validate_probe(dict(probe, tool="playwright"), "check")
        fallback = dict(PROBE, tool="browser-fallback")
        with self.assertRaisesRegex(ValueError, "fallback_reason"):
            acceptance.validate_probe(fallback, "check")
        acceptance.validate_probe(dict(fallback, fallback_reason="approved browser unavailable",
                                       alternative="project WebDriver"), "check")
        acceptance.validate_probe(dict(PROBE, tool="project-e2e"), "check")
        with self.assertRaisesRegex(ValueError, "distinct"):
            acceptance.validate_probe(dict(PROBE, visual=PROBE["interaction"]), "check")

    def test_multi_target_missing_or_wrong_runtime(self):
        writer = {"id": "front", "role": "xy-web", "owned_paths": ["view.wxml", "view.tsx"],
                  "surface_kind": "production_ui", "output_contracts": ["Save", "Retry"]}
        item = acceptance.target(writer)
        self.assertEqual(["web", "wechat"], item["platforms"])
        with self.assertRaises(ValueError) as error:
            acceptance._check_rows([], [item], {}, [])
        for token in ("web", "wechat", "Save", "Retry"):
            self.assertIn(token, str(error.exception))
        run = {"snapshot": {"command_plan": {"probe": PROBE},
                            "identity": {"task_id": "front", "agent_ref": None}}, "result": {"probe_matched": True}}
        with self.assertRaisesRegex(ValueError, "wechat"):
            acceptance._check_rows(rows(item, {"sha256": "run"}), [item], {"run": run}, ["des-baseline-001"])

    def test_split_runs_require_distinct_assertions_and_current_independent_owner(self):
        writer = {"id": "web", "role": "xy-web", "surface_kind": "production_ui", "owned_paths": ["cart.tsx"],
                  "agent_ref": {"host": "codex", "agent_id": "writer"}, "output_contracts": ["Save"],
                  "verification_commands": []}
        qa = {"id": "qa", "agent_ref": {"host": "codex", "agent_id": "reviewer"}}
        with self.assertRaisesRegex(ValueError, "accessibility.*interaction.*visual"):
            acceptance.check_plan(writer)
        runs = {}
        for dimension in acceptance.DIMENSIONS:
            probe = {key: PROBE[key] for key in ("platform", "tool", dimension)}
            plan = {"run": "node " + dimension + ".js", "expected": "exit 0", "probe": probe}
            validate_command(plan, dimension)
            writer["verification_commands"].append(plan)
            owner = writer if dimension == "interaction" else qa
            runs[dimension] = {"snapshot": {"command_plan": plan, "identity": {
                "task_id": owner["id"], "agent_ref": owner["agent_ref"]}}, "result": {"probe_matched": True}}
        acceptance.check_plan(writer)
        item = acceptance.target(writer)
        row, = rows(item, {"sha256": "interaction"})
        with self.assertRaisesRegex(ValueError, "visual.*accessibility"):
            acceptance._check_rows([row], [item], runs, [row["baseline"]], reviewer=qa)
        row.update(visual_run_sha256="visual", accessibility_run_sha256="accessibility")
        acceptance._check_rows([row], [item], runs, [row["baseline"]], reviewer=qa)
        with self.assertRaisesRegex(ValueError, "independent Reviewer"):
            acceptance._check_rows([row], [item], runs, [row["baseline"]], reviewer=dict(qa, agent_ref=writer["agent_ref"]))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            acceptance._check_rows([row, row], [item], runs, [row["baseline"]], reviewer=qa)

    def test_self_review_cannot_move_a_rule_to_an_unrelated_file(self):
        pack = {"standards_contract": {"required_engineering_rule_ids": ["one", "two"],
                "required_design_rule_ids": [], "leaves": [{"rule_ids": ["one", "two"]}],
                "protected_paths": [{"path": "api", "rule_id": "one"}]}, "task": {}}
        groups = [{"paths": ["api/file"], "rule_ids": ["two"], "observation": "checked source"},
                  {"paths": ["other"], "rule_ids": ["one"], "observation": "checked source"}]
        with self.assertRaisesRegex(ValueError, "one.*api/file"):
            acceptance._rules(pack, groups, {"api/file", "other"})

    def test_log_is_not_an_exit_code_or_dom_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "capture.log"
            plan = {"run": "node test.cjs", "probe": PROBE}
            lines = [PROBE[k] for k in acceptance.DIMENSIONS]
            for omitted in lines:
                log.write_text("\n".join(x for x in lines if x != omitted) + "\nDOM ready\nFAIL " + omitted)
                self.assertFalse(acceptance.matched(plan, log, records.digest(log.read_bytes())))
            log.write_text("\n".join(lines))
            self.assertFalse(acceptance.matched(dict(plan, run="printf ok"), log, records.digest(log.read_bytes())))
            with self.assertRaisesRegex(ValueError, "changed"):
                acceptance.matched(plan, log, "0" * 64)

    def test_real_verification_and_settlement(self):
        # A deterministic test reporter. The same flow can also run a real local browser command.
        script = "from pathlib import Path; assert Path('src/one').read_text().strip(); " + "; ".join(
            f"print({PROBE[k]!r})" for k in acceptance.DIMENSIONS)
        self.exercise(shlex.join([sys.executable, "-B", "-c", script]))

    def exercise(self, command):
        f = fixtures.WriterQAHandoffTest()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.start(foundation=True, checks=[{"run": command, "expected": "exit 0", "probe": PROBE}])
        pack_ref = f.write("capture.json", cli.export_current_task_pack(f.load(), "api", root=f.root))
        run = verification_evidence.run(f.root, f.pm, f.original, f.agent, pack_ref, command, 45)
        self.assertEqual("passed", run["status"], records.read_record(Path(run["output"]["path"]))[-500:])
        self.assertTrue(run["probe_matched"])
        receipt = f.make_verification(task_pack=pack_ref, checks=[{**run["check"], "run_evidence": run["evidence"]}])
        original = records.decode(records.read_record(Path(receipt["path"])))
        for missing in ("self_review", "rule_checks", "acceptance"):
            altered = deepcopy(original)
            (altered if missing == "self_review" else altered["self_review"]).pop(missing)
            bad = f.write("missing-self-check.json", altered)
            result = f.advance(verification=bad, codex_rollout=f.rollout(verification=bad), scope=None)
            self.assertEqual("RUNNING", result["writer"]["state"])
            self.assertIn("self_review", result["writer"]["reason"])
        result = f.advance(verification=receipt, codex_rollout=f.rollout(verification=receipt), scope=None)
        self.assertEqual("ready", result["qa"]["status"], result)
        target = {**f.target, "task_id": "qa"}
        claim = task_pool.operate(f.root, f.pm, "claim", fixtures.CAPACITY, target=target, expected=f.sha)
        f.agent, f.child = "/root/qa", str(uuid4())
        task_pool.bind(f.root, f.pm, claim, {"host": "codex", "agent_id": f.agent})
        pack = cli.export_current_task_pack(f.load(), "qa", root=f.root, record_path=f.original)
        proof = f.write("review-pack.json", pack)
        body = records.read_record(Path(proof["path"]))
        payload = graph_fixture.handoff(pack, body, include_runs=False)
        validate = qa_handoff_cli.validate_qa_handoff
        with self.assertRaisesRegex(ValueError, "missing acceptance"):
            validate(payload, body)
        payload["verification_runs"] = [run["evidence"]]
        payload["review_details"] = {"findings": [], "verification": [],
                                     "acceptance": rows(pack["acceptance_targets"][0], run["evidence"])}
        payload = verification_evidence.compose(f.root, f.pm, f.original, f.agent, proof, payload)
        for key, value in (("baseline", "unapproved"), ("visual", ""), ("run_sha256", "0" * 64),
                           ("accessibility", ""), ("platform", "android")):
            invalid = deepcopy(payload)
            invalid["review_details"]["acceptance"][0][key] = value
            with self.assertRaises(ValueError):
                validate(invalid, body)
        validate(payload, body)
        reviewed = f.write("review.json", payload)
        rollout = f.rollout(verification=reviewed)
        rollout.write_text(rollout.read_text().replace("## Build-verify\\nWriter verification SHA-256: ",
                                                       "[Audit result] PASS\\nQA handoff SHA-256: "))
        result = qa_settlement.settle(f.root, f.pm, target, f.sha, task_pack=proof,
                                      handoff=reviewed, codex_rollout=rollout)
        self.assertEqual("settled", result["status"], result)
        return {"stage": result["stage"], "run": run["evidence"]["sha256"], "review": reviewed["sha256"]}
