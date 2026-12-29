"""Reproducible source acceptance, NOT a managed-host or independent-QA PASS.

Both projects and native-shaped transcripts below are synthetic fixtures. No
business sample or real host credential is copied into this repository. Git
mutation is deliberately unnecessary: these are independent source roots.

Select the complete five-condition suite with
bash lib/python_runtime.sh -B -m unittest tests.harness.qa.test_native_two_repo_acceptance.five_release_conditions
"""
from collections import Counter
from contextlib import redirect_stdout
from copy import deepcopy
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
import subprocess
import sys
from unittest.mock import patch

from lib.harness.dispatch import harness_cli, session_flow, write_guard
from lib.harness.qa import session_delivery as delivery
from lib.harness.qa import session_acceptance as acceptance
from lib.harness.task_graph.model import TaskGraphError
from tests.harness.qa import test_session_delivery as fixtures


_NATIVE = __name__ + ".NativeTwoRepoAcceptanceTest."
_DOCS = fixtures.SessionDocumentTest.__module__ + ".SessionDocumentTest."
RELEASE_CONDITIONS = {
    "item-evidence": (_NATIVE + "test_joint_item_api_requires_each_members_own_command",),
    "complete-history": (_DOCS + "test_history_requires_intact_delivery_and_acceptance_even_when_hash_survives",),
    "exact-navigation": (_DOCS + "test_navigation_uses_actual_adapter_and_only_adds_the_verified_topic_once",),
    "topics-architecture": (
        _DOCS + "test_added_topic_requires_exact_draft_approval_and_current_review",
        _DOCS + "test_approved_architecture_body_is_reviewed_against_its_exact_target",
        _DOCS + "test_first_architecture_must_link_from_project_intro_only",
        _DOCS + "test_unchanged_decision_requires_no_projection_and_keeps_review",
    ),
    "review-documents-closure": (
        _DOCS + "test_missing_or_changed_draft_and_early_write",
        _NATIVE + "test_joint_request_rejects_missing_stale_and_noncompliant_then_closes",
        _NATIVE + "test_source_session_joint_lifecycle_with_synthetic_host_identity",
    ),
}

REQUIRED_CASES = tuple(name for group in RELEASE_CONDITIONS.values() for name in group)


def summarize_release_conditions(case_ids, result, *, started_at=0):
    """Require one complete unittest run. A collected ID alone cannot establish success."""
    counts = Counter(case_ids)
    skipped = {getattr(case, "test_case", case).id() for case, _ in (*result.skipped, *result.expectedFailures)}
    gates = {}
    for gate, required in RELEASE_CONDITIONS.items():
        for name in required:
            if counts[name] != 1 or name in skipped:
                raise ValueError(f"{gate} requires exactly one successful run of {name}")
        gates[gate] = [name.rsplit(".", 1)[1] for name in required]
    if result.testsRun - started_at != counts.total() or not result.wasSuccessful():
        raise ValueError("incomplete or failed release run")
    return gates


def _write_gate_evidence(gates, output):
    evidence = Path(output)
    actual_digest = roots = None
    if os.environ.get("AWF_TWO_REPO_ROOT") or os.environ.get("AWF_TWO_REPO_REAL_ACCEPTANCE") == "1":
        cached = NativeTwoRepoAcceptanceTest._module_evidence
        if not cached or cached[0] != (os.environ.get("AWF_TWO_REPO_ROOT"), output) or evidence.is_symlink():
            raise ValueError("missing current module evidence")
        body = evidence.read_bytes()
        if body != cached[2]:
            raise ValueError("module evidence changed before summary")
        actual_digest = hashlib.sha256(body).hexdigest()
        roots = json.loads(body)["independent_roots"]
    with evidence.with_name("five-gates.json").open("x") as stream:
        json.dump(dict(gates=gates, actual_evidence_sha256=actual_digest, module_roots=roots,
                       boundary="Source fixture checks. Only the linked module evidence covers copied inputs."),
                  stream, indent=2)


class _ReleaseSuite(unittest.TestSuite):
    """Standalone selection. The normal discovery path keeps each case in its own module."""
    def run(self, result, debug=False):
        selected = [case.id() for case in self]
        started_at = result.testsRun
        super().run(result, debug)
        if debug or not result.wasSuccessful():
            return result
        try:
            gates = summarize_release_conditions(selected, result, started_at=started_at)
            if output := os.environ.get("AWF_TWO_REPO_RESULTS"):
                _write_gate_evidence(gates, output)
        except (ValueError, KeyError, OSError):
            result.addError(unittest.FunctionTestCase(summarize_release_conditions), sys.exc_info())
        return result


def five_release_conditions():
    """Load the ten source cases once, grouping fixtures by class for shared evidence."""
    loader = unittest.TestLoader()
    names = sorted(REQUIRED_CASES)
    if os.environ.get("AWF_TWO_REPO_ROOT") or os.environ.get("AWF_TWO_REPO_REAL_ACCEPTANCE") == "1":
        names.insert(0, _NATIVE + "test_actual_module_commands_and_cross_language_contract")
    return _ReleaseSuite(case for name in names for case in loader.loadTestsFromName(name))


REQUIRED_INPUTS = {
    "wiki": ("path-boundary.test.mjs", "business-integration.test.mjs",
                "src/lib/path-utils.ts", "src/lib/raw-source-resolver.ts",
                "docs/history.md", "docs/index.md", "docs/teaching-source-navigation.md",
                "docs/snapshots/baseline.md", "docs/snapshots/increment.md", "docs/snapshots/corrected.md"),
    "services": ("creation-service/src/creation_service/services/export_rules.py",
                 "tests/test_export_source_paths.py", "docs/teaching-source-export.md"),
}


def declared_bytes(folder, manifest):
    """Validate every declaration, including overlapping declarations independently."""
    declarations = list(manifest.get("artifacts", {}).items())
    for collection in ("files", "copied"):
        for row in manifest.get(collection, []):
            declarations.append((row.get("file", row.get("path")),
                                 row.get("current_copy", row.get("sha256_after_copy", row.get("sha256_after_run")))))
    result = {}
    for relative, expected in declarations:
        if (not isinstance(relative, str) or not relative or "\\" in relative
                or Path(relative).is_absolute() or any(p in ("", ".", "..") for p in relative.split("/"))):
            raise ValueError("unsafe manifest path")
        path = folder / relative
        if not path.is_file() or path.resolve(strict=True) != folder.resolve(strict=True) / relative:
            raise ValueError("manifest path escapes physical root")
        if (not isinstance(expected, str) or len(expected) != 64
                or any(c not in "0123456789abcdef" for c in expected)):
            raise ValueError("manifest requires a SHA256 for every declaration")
        observed = hashlib.sha256(path.read_bytes()).hexdigest()
        if observed != expected:
            raise ValueError("manifest bytes changed: " + relative)
        result[str(path)] = observed
    return result


def module_roots(root):
    """Select one physical web fixture by its test entry, independent of checkout name."""
    web = [p for p in root.iterdir() if not p.is_symlink() and p.is_dir()
           and (p / "path-boundary.test.mjs").is_file()]
    if len(web) != 1:
        raise ValueError("expected exactly one web test root")
    return web[0], root / "services"


def module_snapshot(root):
    """Re-enumerate test drivers, including on cache hits and between commands."""
    wiki, services = module_roots(root)
    if (not all(p.is_dir() and not p.is_symlink() for p in (wiki, services))
            or wiki.samefile(services)):
        raise ValueError("both independent physical module roots are required")
    inputs, manifests = {}, {}
    for name, folder in (("wiki", wiki), ("services", services)):
        path = folder / "manifest.json"
        if not path.is_file() or path.is_symlink():
            raise ValueError(f"missing or linked manifest: {path}")
        body = path.read_bytes()
        manifest = json.loads(body)
        if not manifest.get("files", manifest.get("copied")):
            raise ValueError(f"missing source declarations: {path}")
        declared = declared_bytes(folder, manifest)
        required = {str(folder / relative) for relative in REQUIRED_INPUTS[name]}
        if folder == services:
            required.update(str(p) for p in (folder / "tests").rglob("*.py"))
        else:
            required.update(str(p) for p in folder.rglob("*.test.*") if p.is_file())
        missing = required.difference(declared)
        if missing:
            raise ValueError(f"undeclared module inputs: {sorted(missing)}")
        inputs.update(declared)
        manifests[name] = hashlib.sha256(body).hexdigest()
    return inputs, manifests


def completed_tests(module, run):
    """Require the approved 7 + 4 baseline even if a runner exits successfully."""
    if module == "wiki":
        counts = re.findall(r"^(?:#|ℹ) (tests|pass|fail|cancelled|skipped|todo) (\d+)$",
                            run.stdout, re.MULTILINE)
        totals = {name: int(value) for name, value in counts}
        passed = totals.get("pass", 0)
        if (len(counts) == 6 and passed >= 7 and totals.get("tests") == passed
                and all(totals.get(k) == 0 for k in ("fail", "cancelled", "skipped", "todo"))):
            return passed
    elif module == "services":
        summary = re.search(r"^Ran (\d+) tests in [^\n]+\n\nOK\s*\Z", run.stderr, re.MULTILINE)
        if summary and int(summary[1]) >= 4:
            return int(summary[1])
    raise ValueError(f"incomplete or skipped tests for {module}")


class NativeTwoRepoAcceptanceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._module_evidence = None
        cls._module_failure = None

    def _require_module_evidence(self, *, explicit=False):
        if not explicit and os.environ.get("AWF_TWO_REPO_REAL_ACCEPTANCE") != "1":
            return
        cls = type(self)
        if cls._module_failure:
            self.skipTest(f"required module evidence unavailable in {cls._module_failure}")
        cls._module_failure = self.id()
        self._check_module_evidence()
        cls._module_failure = None

    def test_module_snapshot_requires_independent_roots_and_all_drivers(self):
        digest = hashlib.sha256(b"fixture").hexdigest()
        for name, files in REQUIRED_INPUTS.items():
            folder = self.scratch / name
            for relative in files:
                path = folder / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"fixture")
            manifest = {"files": [dict(file=f, current_copy=digest) for f in files]}
            (folder / "manifest.json").write_text(json.dumps(manifest))
        original = module_snapshot(self.scratch)
        renamed = self.scratch / "client-copy"
        (self.scratch / "wiki").rename(renamed)
        self.assertEqual(original[1], module_snapshot(self.scratch)[1])
        second = self.scratch / "another"
        second.mkdir()
        (second / "path-boundary.test.mjs").touch()
        with self.assertRaisesRegex(ValueError, "exactly one"):
            module_snapshot(self.scratch)
        (second / "path-boundary.test.mjs").unlink()
        renamed.rename(self.scratch / "wiki")
        for name, relative in (("wiki", "business-integration.test.mjs"),
                               ("wiki", "src/lib/raw-source-resolver.ts"),
                               ("services", "tests/test_export_source_paths.py")):
            path = self.scratch / name / "manifest.json"
            before = path.read_bytes()
            rows = json.loads(before)["files"]
            path.write_text(json.dumps({"files": [row for row in rows if row["file"] != relative]}))
            with self.subTest(relative=relative), self.assertRaisesRegex(ValueError, "undeclared"):
                module_snapshot(self.scratch)
            path.write_bytes(before)
        extra = self.scratch / "wiki/new.test.mjs"
        extra.touch()
        with self.assertRaisesRegex(ValueError, "undeclared"):
            module_snapshot(self.scratch)
        extra.unlink()
        services = self.scratch / "services"
        driver = services / "tests/test_export_source_paths.py"
        subprocess.run([sys.executable, "-B", "-c",
                        "from pathlib import Path; Path('tests/test_new.py').touch()"], cwd=services, check=True)
        with self.assertRaisesRegex(ValueError, "undeclared"):
            module_snapshot(self.scratch)
        (services / "tests/test_new.py").unlink()
        self.assertEqual(original, module_snapshot(self.scratch))
        driver.unlink()
        with self.assertRaises(ValueError):
            module_snapshot(self.scratch)
        services.rename(self.scratch / "old")
        services.symlink_to(self.scratch / "wiki", target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "independent"):
            module_snapshot(self.scratch)

    def test_zero_exit_code_requires_complete_non_skipped_business_tests(self):
        tap = "# tests 7\n# pass 7\n# fail 0\n# cancelled 0\n# skipped 0\n# todo 0\n"
        summary = "Ran 4 tests in 0.001s\n\nOK\n"
        run = subprocess.CompletedProcess([], 0, stdout=tap, stderr=summary)
        self.assertEqual(7, completed_tests("wiki", run))
        self.assertEqual(4, completed_tests("services", run))
        for stdout in ("", tap.replace("7", "0"), tap.replace("7", "6"),
                       tap.replace("skipped 0", "skipped 1"), tap.replace("todo 0", "todo 1")):
            with self.subTest(output=stdout), self.assertRaises(ValueError):
                completed_tests("wiki", subprocess.CompletedProcess([], 0, stdout=stdout))
        for stderr in ("", summary.replace("4", "0"), summary.replace("4", "3"),
                       summary.replace("OK", "OK (skipped=1)")):
            with self.subTest(output=stderr), self.assertRaises(ValueError):
                completed_tests("services", subprocess.CompletedProcess([], 0, stderr=stderr))

    def test_all_manifest_collections_detect_command_mutation(self):
        for collection in ("files", "copied", "artifacts"):
            with self.subTest(collection=collection):
                target = self.scratch / "declared-only.txt"
                target.write_text("before")
                digest = hashlib.sha256(target.read_bytes()).hexdigest()
                manifest = ({collection: {target.name: digest}} if collection == "artifacts" else
                            {collection: [dict(path=target.name, sha256_after_copy=digest)]})
                self.assertEqual({str(target): digest}, declared_bytes(self.scratch, manifest))
                subprocess.run([sys.executable, "-B", "-c",
                                "from pathlib import Path; import sys; Path(sys.argv[1]).write_text('after')",
                                str(target)], check=True)
                with self.assertRaisesRegex(ValueError, "bytes changed"):
                    declared_bytes(self.scratch, manifest)
        for relative in ("../outside", "/absolute", "a//b", "a/../b"):
            with self.subTest(relative=relative), self.assertRaises(ValueError):
                declared_bytes(self.scratch, {"artifacts": {relative: "0" * 64}})

    def test_release_conditions_require_every_source_case_exactly_once(self):
        # Discovery checks the contract only. The cases run at their own IDs, including on CI shards.
        names = [name for group in RELEASE_CONDITIONS.values() for name in group]
        self.assertEqual(5, len(RELEASE_CONDITIONS))
        self.assertEqual(10, len(names))
        self.assertEqual(10, len(set(names)))
        loader = unittest.TestLoader()
        discovered = {case.id() for cls in (type(self), fixtures.SessionDocumentTest)
                      for case in loader.loadTestsFromTestCase(cls)}
        self.assertFalse(set(names) - discovered)
        self.assertEqual(sorted(names), sorted(case.id() for case in five_release_conditions()
                                               if case.id() in names))
        result = unittest.TestResult()
        with self.assertRaisesRegex(ValueError, "incomplete"):
            summarize_release_conditions(names, result)
        for name in names:
            for invalid in ([other for other in names if other != name], [*names, name]):
                with self.subTest(case=name, count=len(invalid)), self.assertRaisesRegex(ValueError, "exactly one"):
                    summarize_release_conditions(invalid, result)
        case, = loader.loadTestsFromName(names[0])
        result.addSkip(case, "missing required input")
        with self.assertRaisesRegex(ValueError, "item-evidence"):
            summarize_release_conditions(names, result)

    def test_temporary_source_project_locators(self):
        self._require_module_evidence()
        from plugins import source_pack
        from lib.harness.dispatch import private_storage
        entry = self.scratch / "synthetic-entry"
        entry.mkdir()
        (entry / "sources.json").write_text('{"fixture":true}')
        data = self.scratch / "locator-data"
        data.mkdir(mode=0o700)
        targets = [p.root for p in self.projects]
        if os.environ.get("AWF_TWO_REPO_ROOT"):
            base = Path(os.environ["AWF_TWO_REPO_ROOT"]).resolve(strict=True)
            targets.extend(module_roots(base))
        records = []
        for root in targets:
            source_pack._session_directory(data, root, entry, create=True)
            locator, body = source_pack._session_binding(entry, "codex", "codex:synthetic-registration", root, data)
            private_storage.store_bytes(locator, body)
            self.assertTrue(harness_cli._registered_project(data, {root}))
            records.append(dict(project=str(root), locator=str(locator), sha256=hashlib.sha256(body).hexdigest(),
                                boundary="source locator only; synthetic entry and identity; no execution grant"))
        unrelated = self.scratch / "unregistered"
        unrelated.mkdir()
        self.assertFalse(harness_cli._registered_project(data, {unrelated}))
        # A content mismatch is rejected rather than treated as a valid registration.
        locator.write_bytes(body + b" ")
        with self.assertRaises(ValueError):
            harness_cli._registered_project(data, {targets[-1]})
        output = os.environ.get("AWF_TWO_REPO_RESULTS")
        if output:
            with Path(output).with_name("registrations.json").open("x") as stream:
                stream.write(json.dumps(records, indent=2))

    def test_source_session_joint_lifecycle_with_synthetic_host_identity(self):
        self._require_module_evidence()
        from tests.harness.dispatch.test_session_native import NativeSessionTest
        from tests.harness.dispatch.test_session_flow import NO_DOCS
        from tests.harness.dispatch.session_fixtures import pm_decision, user_turn
        fixture = NativeSessionTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        (fixture.root / "client").mkdir()
        evidence = None
        if os.environ.get("AWF_TWO_REPO_REAL_ACCEPTANCE") == "1":
            evidence_path = Path(os.environ["AWF_TWO_REPO_RESULTS"])
            evidence = json.loads(evidence_path.read_text())
            self.assertEqual(2, len(set(evidence["independent_roots"])))
        bound_snapshots = []
        for name, spec in (("A", fixture.spec), ("B", dict(fixture.spec, id="B", request_id="A",
                              goal="订单列表", paths=["client/orders"], inputs=["board"]))):
            if evidence is not None:
                index = 0 if name == "A" else 1
                member_root = evidence["independent_roots"][index]
                snapshot = dict(root=member_root, command=evidence["commands"][index],
                                results_sha256=hashlib.sha256(evidence_path.read_bytes()).hexdigest(),
                                artifacts={p: digest for p, digest in evidence["input_sha256"].items()
                                           if Path(p).is_relative_to(member_root)})
                for path, digest in snapshot["artifacts"].items():
                    self.assertEqual(digest, hashlib.sha256(Path(path).read_bytes()).hexdigest())
                snapshot_path = fixture.root / ("member-" + name + ".json")
                snapshot_path.write_text(json.dumps(snapshot, sort_keys=True))
                snapshot_path.chmod(0o400)
                bound_snapshots.append(snapshot_path)
                digest = hashlib.sha256(snapshot_path.read_bytes()).hexdigest()
                spec = dict(spec, inputs=[*spec.get("inputs", []), snapshot_path.name],
                            acceptance="核对真实成员交付摘要 " + digest)
            if name == "B":
                user_turn(fixture.home, fixture.root, fixture.pm, "请实现订单列表")
            proposal = fixture.cli("propose", task=spec)
            fixture.cli("authorize", id=name, decision=pm_decision(proposal))
            fixture.launch("writer" + name, task_id=name)
            (fixture.workspace / spec["paths"][0]).write_text(name)
            fixture.cli("deliver", id=name, runs=fixture.finish("DELIVERED"))
            fixture.launch("reviewer" + name, task_id=name)
            fixture.cli("review", id=name, verdict="PASS", runs=fixture.finish("PASS"))
        with self.assertRaises(TaskGraphError):
            fixture.cli("close", controlled_document_projection=NO_DOCS)
        fixture.launch("joint", joint=True)
        self.assertEqual(2, len(fixture.bound["scope"]["members"]))
        joint_scope = deepcopy(fixture.bound["scope"])
        runs = fixture.finish("PASS", report=dict(covered_audit_surfaces=["standards-conformance", "integration"]))
        fixture.cli("integrate", phase="review", verdict="PASS", runs=runs)
        # The actual member mapping is a frozen input of each task and the joint
        # scope; changing either delivery summary invalidates the joint receipt.
        for snapshot_path in bound_snapshots:
            original = snapshot_path.read_bytes()
            snapshot_path.chmod(0o600)
            snapshot_path.write_bytes(original + b" ")
            with self.assertRaises(TaskGraphError):
                fixture.cli("close", controlled_document_projection=NO_DOCS)
            snapshot_path.write_bytes(original)
            snapshot_path.chmod(0o400)
        transcript = fixture.root / runs[0]["path"]
        frozen = transcript.read_bytes()
        transcript.unlink()
        with self.assertRaises(TaskGraphError):
            fixture.cli("close", controlled_document_projection=NO_DOCS)
        transcript.write_bytes(frozen)
        for name in ("A", "B"):
            fixture.cli("close", id=name, controlled_document_projection=NO_DOCS)
        self.assert_joint_history(fixture, transcript, frozen)

        if evidence is not None:
            target = evidence_path.with_name("joint-binding.json")
            with target.open("x") as stream:
                json.dump(dict(boundary="Synthetic host identity with copied module evidence frozen as read-only inputs.",
                               members=[json.loads(path.read_text()) for path in bound_snapshots],
                               joint_scope=joint_scope, joint_runs=runs), stream, ensure_ascii=False, indent=2)

    def assert_joint_history(self, fixture, transcript, frozen):
        def check(action, name):
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(0, harness_cli.main(fixture.root, {"host": fixture.host}, "read",
                                                     ["session-pm-check", action, name]))
            return json.loads(out.getvalue())

        def history():
            return {name: check("report", name) for name in ("A", "B")}

        def current():
            rows = session_flow.view(fixture.root, fixture.pm, recheck=True)["tasks"]
            return {row["id"]: (row["status"], row["integration"]["status"]) for row in rows}

        original = history()
        view = fixture.cli("view")["tasks"]
        self.assertEqual({"A", "B"}, {row["id"] for row in view})
        for row in view:
            name = row["id"]
            self.assertEqual(("closed", "accepted"), (row["status"], row["integration"]["status"]))
            self.assertEqual("closed", original[name]["status"])
            self.assertEqual(row["review"], original[name]["acceptance_record"]["review"])
            self.assertEqual(original[name], check("recheck", name))

        orders = fixture.root / "client/orders"
        delivered = orders.read_bytes()
        orders.write_text("stale")
        self.assertEqual(view, fixture.cli("view")["tasks"])
        self.assertEqual(original, history())
        self.assertEqual({"A": ("closed", "recheck_required"),
                          "B": ("recheck_required", "recheck_required")}, current())
        for name in original:
            with self.subTest(member=name):
                with self.assertRaises(TaskGraphError) as failure:
                    check("recheck", name)
                message = str(failure.exception)
                self.assertIn("joint review [A, B]", message)
                self.assertEqual(name == "A", "A individual evidence is current" in message)
                self.assertIn("B revision 1 final evidence", message)
                self.assertIn(original["B"]["acceptance_record"]["review"], message)
                self.assertNotIn(original["A"]["acceptance_record"]["review"], message)
                self.assertIn("session-pm-check recheck B", message)
                self.assertNotIn("session-view", message)

        orders.write_bytes(delivered)
        transcript.unlink()
        self.assertEqual({name: ("closed", "recheck_required") for name in original}, current())
        with self.assertRaisesRegex(TaskGraphError, r"joint review \[A, B\].*session-pm-check recheck A"):
            check("recheck", "A")
        self.assertEqual(original, history())
        transcript.write_bytes(frozen)
        for name in original:
            self.assertEqual(original[name], check("recheck", name))
        self.assertEqual(view, fixture.cli("view")["tasks"])

    def setUp(self):
        self.scratch = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(write_guard, "storage_root", return_value=self.scratch / "guards"))
        self.enterContext(patch.dict(os.environ, PLUGIN_DATA="", CLAUDE_PLUGIN_DATA=""))
        self.projects = []
        for name in ("wiki", "services"):
            fixture = fixtures.SessionDocumentTest()
            fixture.setUp()
            self.addCleanup(fixture.doCleanups)
            fixture.task.update(id=name, request_id="synthetic-shared-request",
                                writer=name + "-writer", reviewer=name + "-reviewer")
            fixture.task["approval"]["scope"] = deepcopy(fixture.task)
            self.projects.append(fixture)

    def test_joint_item_api_requires_each_members_own_command(self):
        """Merged acceptance API fixture; not a registered joint host session."""
        members = []
        runs, rows = [], []
        for index, name in enumerate(("wiki", "services")):
            items = ["合法教学引用可解析", "越界教学引用被拒绝"]
            scope = acceptance.admit(dict(id=name, paths=[name], commands=["check-" + name],
                                         acceptance="\n".join(items), acceptance_items=items))
            members.append(dict(scope=scope))
            runs.append(dict(agent_id="joint-reviewer", command="check-" + name,
                             exit_code=0, sha256=str(index + 1) * 64))
            rows.extend(dict(task_id=name, item=item, verdict="PASS", finding="synthetic fixture check",
                             run_index=index, uncovered_reason="") for item in items)
        task = dict(members=members, commands=[r["command"] for r in runs], reviewer="joint-reviewer")
        report = dict(acceptance_results=rows)
        acceptance.verify(task, report, runs)
        for invalid in (rows[:-1], list(reversed(rows)), [dict(rows[0], run_index=1)] + rows[1:],
                        [dict(rows[0], verdict="UNCOVERED", run_index=None, uncovered_reason="missing")] + rows[1:]):
            with self.subTest(rows=invalid), self.assertRaises(TaskGraphError):
                acceptance.verify(task, dict(acceptance_results=invalid), runs)

    def test_joint_request_rejects_missing_stale_and_noncompliant_then_closes(self):
        tokens = []
        for fixture in self.projects:
            root, task = fixture.root, fixture.task
            delivery.prepare(root, task)
            fixture.source.write_text("teaching/reference.md")
            delivery.deliver(root, task, fixture.runs(task["writer"]))
            # A claimed PASS without the independently executed command is invalid.
            with self.assertRaises(TaskGraphError):
                delivery.review(root, task, dict(runs=[], verdict="PASS"))
            with self.assertRaises(TaskGraphError):
                delivery.close(root, task, fixture.projection)
            delivery.review(root, task, dict(fixture.runs(task["reviewer"]), verdict="PASS"))
            self.assertEqual(task["reviewer"], task["review"]["reviewer"])
            self.assertNotEqual(task["writer"], task["review"]["reviewer"])
            # Projection remains protected while documentation is incomplete.
            token = write_guard.acquire(root, "synthetic-pm", ["docs/PROJECT.md", fixtures.TOPIC])
            tokens.append(token)
            with self.assertRaises(TaskGraphError):
                delivery.close(root, task, fixture.projection)
            with self.assertRaises(TaskGraphError):
                write_guard.acquire(root, "competing-pm", ["docs/PROJECT.md"])

        self.assertEqual(1, len({p.task["request_id"] for p in self.projects}))
        self.assertEqual(2, len({p.task["id"] for p in self.projects}))
        self.assertEqual(self.projects[0].source.read_text(), self.projects[1].source.read_text())
        # One stale member invalidates joint readiness, even while the sibling is intact.
        member = self.projects[1]
        member.source.write_text("stale/reference.md")
        self.assertFalse(all(delivery.reviewed(p.root, p.task) for p in self.projects))
        with self.assertRaises(TaskGraphError):
            delivery.close(member.root, member.task, member.projection)
        member.source.write_text("teaching/reference.md")
        self.assertTrue(all(delivery.reviewed(p.root, p.task) for p in self.projects))
        # Missing transcript bytes invalidate an otherwise correctly bound receipt.
        log = member.root / (member.task["reviewer"] + ".jsonl")
        original = log.read_bytes()
        log.unlink()
        self.assertFalse(delivery.reviewed(member.root, member.task))
        log.write_bytes(original)

        for fixture, token in zip(self.projects, tokens):
            task = fixture.task
            digest = task["review"]["sha256"]
            final = (fixtures.DRAFT.replace("版本: none", "版本: v1")
                     + "\n## 验收结果与当前已交付行为\n教学引用完成联动。\n"
                     + "\n## 批准依据与必要证据\n- 批准依据: " + "1" * 64
                     + "\n- 验收证据: " + digest + "\n")
            fixture.index.write_text("# 项目\n## 主题目录\n- [导出](plans/export.md)\n")
            fixture.topic.write_text(final.replace(digest, "0" * 64))
            with self.assertRaises(TaskGraphError):
                delivery.close(fixture.root, task, fixture.projection)
            self.assertTrue(write_guard.view(fixture.root))
            fixture.topic.write_text(final)
            delivery.close(fixture.root, task, fixture.projection)
            self.assertTrue(delivery.current(fixture.root, task))
            # The coordinator's verified-stop release is explicit, not inferred from PASS.
            with self.assertRaises(TaskGraphError):
                write_guard.release(fixture.root, "synthetic-pm", token, stopped=False)
            write_guard.release(fixture.root, "synthetic-pm", token, stopped=True)
            self.assertFalse(write_guard.view(fixture.root))

    def test_actual_module_commands_and_cross_language_contract(self):
        """Actual copied product modules; no host registration or runtime PASS implied."""
        self._require_module_evidence(explicit=True)

    def _check_module_evidence(self):
        output = os.environ.get("AWF_TWO_REPO_RESULTS")
        key = (os.environ.get("AWF_TWO_REPO_ROOT"), output)
        cached = type(self)._module_evidence
        if cached is not None and cached[0] == key:
            self.assertEqual(cached[1], module_snapshot(Path(key[0]).resolve(strict=True)))
            if output:
                self.assertFalse(Path(output).is_symlink(), "current evidence must not be a symlink")
                self.assertEqual(cached[2], Path(output).read_bytes())
            return
        type(self)._module_evidence = None
        if output:
            evidence = Path(output)
            targets = [evidence, *(evidence.with_name(name) for name in
                       ("five-gates.json", "registrations.json", "joint-binding.json"))]
            self.assertEqual(4, len(set(targets)), "all four evidence outputs must have distinct names")
            for target in targets:
                self.assertFalse(target.exists() or target.is_symlink(),
                                 f"evidence output already exists: {target}; use a new run directory")
        if not os.environ.get("AWF_TWO_REPO_ROOT"):
            if os.environ.get("AWF_TWO_REPO_REAL_ACCEPTANCE") == "1":
                self.fail("real acceptance requires AWF_TWO_REPO_ROOT with both independent module copies")
            self.skipTest("optional source fixture run; real acceptance requires explicit dual inputs")
        root = Path(os.environ["AWF_TWO_REPO_ROOT"]).resolve(strict=True)
        wiki, services = module_roots(root)
        baseline = module_snapshot(root)
        byte_baseline, manifests = baseline
        results = []
        for folder, command in ((wiki, ["node", "--experimental-strip-types", "--test", "path-boundary.test.mjs", "business-integration.test.mjs"]),
                                (services, [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", "-v"])):
            run = subprocess.run(command, cwd=folder, capture_output=True, text=True, timeout=60)
            self.assertEqual(0, run.returncode, run.stderr + run.stdout)
            self.assertEqual(baseline, module_snapshot(root), "inputs changed during module command")
            results.append(dict(command=command, cwd=str(folder), exit_code=run.returncode,
                                stdout=run.stdout, stderr=run.stderr, passed=completed_tests("wiki" if folder == wiki else "services", run)))
        module_path = services / "creation-service/src/creation_service/services/export_rules.py"
        spec = importlib.util.spec_from_file_location("temporary_export_rules", module_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        vectors = [["/teaching", ref] for ref in ("课件/第一课.md", "a\\b.md", "../secret", "/secret",
                   "C:/secret", "https://example.invalid", "a//b", "./a", "a/%2e%2e/b", "a\u0000b", " a")]
        vectors.extend([["//server/share", "lesson.md"], [r"\\server\share", "lesson.md"]])
        script = ("import {resolveTeachingSourcePath as resolve} from "
                  + json.dumps((wiki / "src/lib/path-utils.ts").as_uri()) + ";"
                  + "console.log(JSON.stringify(" + json.dumps(vectors) + ".map(([b,r])=>resolve(b,r))))")
        node = subprocess.run(["node", "--experimental-strip-types", "--input-type=module", "-e", script],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(0, node.returncode, node.stderr)
        expected = ["/teaching/课件/第一课.md", "/teaching/a/b.md"] + [None] * 9
        expected.extend(["//server/share/lesson.md", "//server/share/lesson.md"])
        for base in ("//server/share", r"\\server\share"):
            entry = module.teaching_source_export_entry(base, "lesson.md", "教学来源")
            self.assertEqual("//server/share/lesson.md", entry["source_path"])
            self.assertEqual("教学来源", entry["title"])
        self.assertIsNone(module.teaching_source_export_entry("/teaching", "../escape", "教学来源"))
        self.assertEqual(expected, [module.resolve_teaching_source_path(*v) for v in vectors])
        self.assertEqual(expected, json.loads(node.stdout))
        self.assertEqual(baseline, module_snapshot(root), "inputs changed during cross-language checks")
        output = os.environ.get("AWF_TWO_REPO_RESULTS")
        if output:
            with Path(output).open("x") as stream:
                stream.write(json.dumps(dict(boundary="source modules only; no managed-host PASS",
                manifest_sha256=manifests, input_sha256=byte_baseline,
                independent_roots=[str(wiki.resolve()), str(services.resolve())],
                commands=results, joint_vectors=len(vectors)), ensure_ascii=False, indent=2))

        type(self)._module_evidence = (key, baseline, Path(output).read_bytes() if output else None)
