from __future__ import annotations

from hashlib import sha256
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from lib.documents.markdown_headings import heading_ranges, markdown_anchors, visible_markdown_lines
from lib.documents.markdown_links import document_links, prose_lines
from lib.harness.task_graph.model import TaskGraphError
from lib.skills.business_confirmation_policy import (
    HOST_INTEGRATIONS, validate_business_confirmation_pack, validate_business_confirmation_texts,
)
from lib.skills.qa_review_policy import validate_pack_qa_review_policy
from tests.harness.dispatch import test_shared_workspace as shared
from tests.harness.dispatch.fixtures import ADAPTER, BUILTIN_ENGINEERING
from tests.skill_contract_helpers import read_contract


PACK = Path(__file__).resolve().parents[3]
SKILLS = PACK / "platforms/shared/skills"
CLOSEOUT = SKILLS / "xy-workflow/references/closeout.md"


def _section_text(body: str, *headings: str) -> str:
    ranges = heading_ranges(body, headings, outline=False, subtree=True)
    return "".join(body[start:end] for start, end in ranges)


def _check_link(case, source, target, anchor="", *, section=()):
    """Resolve the actual route, ignoring examples, comments and link wording."""
    body = source.read_text(encoding="utf-8")
    if section:
        body = _section_text(body, *section)
    links = document_links(prose_lines(visible_markdown_lines(body)))
    destinations = set()
    for _, link in links:
        path, _, fragment = link.raw.partition("#")
        if path and "://" not in path:
            destinations.add(((source.parent / path).resolve(), fragment))
    case.assertIn((target, anchor), destinations, str(source))
    if anchor:
        case.assertIn(anchor, markdown_anchors(target.read_text(encoding="utf-8")))


def _review_project(case):
    flow = shared.SharedWorkspaceTest()
    case.addCleanup(flow.doCleanups)
    flow.setUp()
    return flow


RETIRED_LANGUAGE_ROLE_IDS = frozenset({"xy-python", "xy-rust", "xy-java"})


TASK5_CANONICAL_ROLE_IDS = (
    "xy-web",
    "xy-desktop",
    "xy-backend",
    "xy-apple",
    "xy-android",
    "xy-uiux",
    "xy-qa",
)


TASK5_ROLE_H2S = (
    "## 1. Identity and Professional Character",
    "## 2. Core Mission",
    "## 3. Repository-Driven Expertise",
    "## 4. Critical Operating Rules",
    "## 5. Task Intake Contract",
    "## 6. Execution Workflow",
    "## 7. Technical Deliverables",
    "## 8. Verification and Evidence",
    "## 9. Communication Style",
    "## 10. Memory Contract",
    "## 11. Success Criteria",
    "## 12. Routing",
)


ACTIVE_ROLE_AUTHORITY_ROOTS = (
    "product",
    "roles",
    "platforms",
    "lib",
    "scripts",
    "templates",
)


ACTIVE_ROLE_AUTHORITY_SUFFIXES = frozenset(
    {".md", ".yaml", ".yml", ".tpl", ".py", ".sh", ".toml"}
)


LIGHTWEIGHT_SKILL_POLICY_SOURCES = (
    "product/WORKFLOW.md",
    "product/AGENT_SCHEMA.md",
    "platforms/shared/skills/xy-workflow/SKILL.md",
    "platforms/shared/skills/xy-qa-review/SKILL.md",
)


LIGHTWEIGHT_SKILL_POLICY_ANCHORS = (
    "external_workflow_policy:",
    "requirements_provider: xy-task-assessment",
    "planning_provider: xy-plan",
    "planning_methodology: superpowers-writing-plans-adapted",
    "superpowers_default: disabled",
    "parallel_scheduler: deterministic-pm-ready-dag",
    "parallel_provider: host-native-agents",
)


QA_REVIEW_METHOD_POLICY_ANCHORS = (
    "qa_review_policy:",
    "owner: xy-qa",
    "max_active_reviewers: 1",
    "method_selection_order:",
    "host-native-review",
    "installed-code-review-skill",
    "internal-xy-qa-procedure",
    "external_skill_selection: installed-and-capable-only",
    "requesting-code-review/code-reviewer.md",
    "fallback_on_technical_unavailability_only: true",
    "findings_or_fail_do_not_trigger_fallback: true",
)


QA_REVIEW_METHODS = (
    "host-native-review",
    "installed-code-review-skill",
    "internal-xy-qa-procedure",
)


QA_REVIEW_POLICY_BLOCK = """qa_review_policy:
  owner: xy-qa
  max_active_reviewers: 1
  method_selection_order:
    - host-native-review
    - installed-code-review-skill
    - internal-xy-qa-procedure
  external_skill_selection: installed-and-capable-only
  superpowers_prompt: requesting-code-review/code-reviewer.md
  fallback_on_technical_unavailability_only: true
  findings_or_fail_do_not_trigger_fallback: true"""


QA_REVIEW_METHOD_CLAUSE = (
    "`host-native-review`, then one `installed-code-review-skill` proven installed and capable, "
    "then `internal-xy-qa-procedure`, moving forward only on technical unavailability."
)


QA_REVIEW_POLICY_DUPLICATE_SUFFIXES = {
    "double-quoted-key": '\n"qa_review_policy": {}\n',
    "single-quoted-key": "\n'qa_review_policy': {}\n",
    "spaced-key": "\nqa_review_policy : {}\n",
    "inline-map-key": "\nmetadata: {qa_review_policy: {owner: xy-qa}}\n",
    "inline-comment-key": "\nqa_review_policy: {} # duplicate\n",
    "quoted-flow-map-key": '\nmetadata: {"qa_review_policy" : {owner: xy-qa}}\n',
    "commented-key": "\n# qa_review_policy: disabled\n",
}


RETIRED_QA_POLICY_TERMS = (
    "xy-qa-" + "direct-review",
    "superpowers-" + "requesting-code-review",
    "review_" + "provider",
    "max_active_" + "providers",
    "fallback_on_" + "provider_failure_only",
)


NATIVE_BUG_FIX_ANCHORS = (
    "native_bug_fix:",
    "reproduce_exact_symptom",
    "minimize_reproduction",
    "identify_root_cause",
    "add_regression_evidence",
    "implement_minimal_fix",
    "run_selected_repository_verification",
    "request_unified_qa",
)


class CanonicalRoleConvergenceContractTest(unittest.TestCase):
    """Task 5: seven lean, repository-driven canonical role sources."""

    @staticmethod
    def _role_text(role: str) -> str:
        return (PACK / "roles" / f"{role}.md").read_text(encoding="utf-8")

    @staticmethod
    def _section(text: str, heading: str) -> str:
        start = text.index(heading) + len(heading)
        match = re.search(r"(?m)^## ", text[start:])
        return text[start:] if match is None else text[start : start + match.start()]

    def test_role_bodies_have_exactly_the_canonical_ordered_sections(self) -> None:
        for role in TASK5_CANONICAL_ROLE_IDS:
            with self.subTest(role=role):
                text = self._role_text(role)
                headings = tuple(re.findall(r"(?m)^## .+$", text))
                self.assertEqual(TASK5_ROLE_H2S, headings)
                self.assertIn(f"name: {role}\n", text)
                self.assertIn("workspace: inherit\n", text)

    def test_role_sources_do_not_embed_generated_or_global_context(self) -> None:
        # 角色源保持职责化和按需读取，不使用任意字数/字节阈值阻断必要规则。
        for role in TASK5_CANONICAL_ROLE_IDS:
            with self.subTest(role=role):
                body = self._role_text(role)
                self.assertNotIn("# Global Mandatory Constraints", body)
                self.assertNotIn("## Discovered project modules", body)
                self.assertNotIn("Repository-native verification commands:", body)

    def test_all_roles_enforce_common_task_authority_evidence_and_pm_boundaries(self) -> None:
        required = (
            "controlled_document_access",
            "owned_paths",
            "exact commands",
            "exit codes",
            "complete-log",
            "Communicate only with the PM",
            "no nested Agent delegation",
            "Only the PM performs project memory closeout",
            "current",
            "repository",
        )
        forbidden = (
            "Contact the user directly for decisions.",
            "Report completion directly to the user.",
            "Delegate implementation to another Agent.",
            "Save memory even when project isolation is unavailable.",
        )
        for role in TASK5_CANONICAL_ROLE_IDS:
            with self.subTest(role=role):
                text = self._role_text(role)
                folded = " ".join(text.split()).casefold()
                for phrase in required:
                    self.assertIn(phrase.casefold(), folded)
                for phrase in forbidden:
                    self.assertNotIn(phrase.casefold(), folded)
                success = self._section(text, "## 11. Success Criteria")
                self.assertIn("approved", success.casefold())
                self.assertIn("repository", success.casefold())

    def test_implementation_roles_are_repository_driven_direct_implementers(self) -> None:
        role_specific = {
            "xy-web": (
                "actual repository stack",
                "production implementation",
                "desktop renderer",
                "prototype-only mock",
            ),
            "xy-backend": (
                "regardless of their programming language",
                "server applications",
                "systems implementation diff",
                "no preferred language",
            ),
            "xy-desktop": (
                "Electron",
                "Tauri",
                "renderer",
                "main process",
                "preload",
                "IPC",
                "capabilities",
                "sidecar",
                "OS integration",
                "signing",
                "notarization",
                "updates",
                "per-platform",
            ),
            "xy-apple": (
                "repository-derived",
                "Xcode",
                "minimum OS",
                "Apple-platform source changes",
            ),
            "xy-android": (
                "repository-derived",
                "Gradle",
                "Android source changes",
                "minimum SDK",
            ),
        }
        forbidden_defaults = (
            "Use microservices by default",
            "Cloud deployment is required",
            "SLO: 99.9%",
            "Use the universal version lock",
        )
        for role, phrases in role_specific.items():
            with self.subTest(role=role):
                text = self._role_text(role)
                folded = text.casefold()
                for phrase in phrases:
                    self.assertIn(phrase.casefold(), folded)
                for forbidden in forbidden_defaults:
                    self.assertNotIn(forbidden.casefold(), folded)

    def test_desktop_role_enforces_security_release_and_no_migration_claims(self) -> None:
        text = self._role_text("xy-desktop")
        for phrase in (
            "least privilege",
            "renderer",
            "main process",
            "preload",
            "native command",
            "sidecar",
            "package",
            "signing",
            "notarization",
            "updater",
            "honest per-platform evidence",
            "must not migrate Electron to Tauri",
            "must not migrate Tauri to Electron",
            "must not generate screenshots",
        ):
            self.assertIn(phrase.casefold(), text.casefold())

    def test_desktop_renderer_consumes_the_approved_page_contract_and_fingerprint(self) -> None:
        text = self._role_text("xy-desktop")
        intake = self._section(text, "## 5. Task Intake Contract").casefold()
        workflow = self._section(text, "## 6. Execution Workflow").casefold()
        rules = self._section(text, "## 4. Critical Operating Rules").casefold()
        verification = self._section(text, "## 8. Verification and Evidence").casefold()
        success = self._section(text, "## 11. Success Criteria").casefold()

        missing: list[str] = []
        for phrase in ("approved concrete html page path", "dependency fingerprint"):
            if phrase not in intake:
                missing.append(f"intake:{phrase}")
        for phrase in (
            "developer notes",
            "linked original requirements",
            "recompute",
            "before implementation",
        ):
            if phrase not in workflow:
                missing.append(f"workflow:{phrase}")
        for phrase in (
            "prototype-only mock data",
            "fake apis",
            "demo timers",
            "prototype routing",
            "debug or state controls",
            "data-prototype-*",
            "in-page design-contract markup",
        ):
            if phrase not in rules:
                missing.append(f"rules:{phrase}")
        for section_name, section in (("verification", verification), ("success", success)):
            for phrase in ("recompute", "dependency fingerprint", "match the approved value"):
                if phrase not in section:
                    missing.append(f"{section_name}:{phrase}")
        self.assertEqual([], missing)

    def test_desktop_remote_content_and_renderer_never_receive_generic_local_privileges(self) -> None:
        rules = self._section(
            self._role_text("xy-desktop"), "## 4. Critical Operating Rules"
        ).casefold()
        required = (
            "remote content never inherits local privileges",
            "renderer code never receives generic filesystem, shell, node, or equivalent unrestricted local capabilities",
        )
        self.assertEqual([], [phrase for phrase in required if phrase not in rules])

    def test_uiux_metadata_has_no_wait_decision_deliverable(self) -> None:
        catalog = (PACK / "product/ROLES.yaml").read_text(encoding="utf-8")
        match = re.search(
            r"(?ms)^  xy-uiux:\s*$(?P<body>.*?)(?=^  xy-[a-z0-9-]+:\s*$|\Z)",
            catalog,
        )
        self.assertIsNotNone(match)
        assert match is not None
        self.assertNotIn("wait-decision", match.group("body"))

    def test_backend_routes_every_desktop_surface_to_xy_desktop(self) -> None:
        routing = self._section(
            self._role_text("xy-backend"), "## 12. Routing"
        ).casefold()
        required = (
            "electron",
            "tauri",
            "renderer",
            "main process",
            "preload",
            "rust core",
            "native commands",
            "sidecars",
            "packaging",
            "release",
            "xy-desktop",
        )
        self.assertEqual([], [phrase for phrase in required if phrase not in routing])

    def test_uiux_and_qa_preserve_visual_and_read_only_contracts(self) -> None:
        uiux = self._role_text("xy-uiux")
        for phrase in (
            "build-free",
            "开发说明",
            "remains unclear after interacting with the prototype",
            "leave notes empty",
            "original requirements section",
            "direct link to each concrete changed page",
            "MUST NOT generate, persist, attach, or present screenshots",
            "must not create a Manifest",
            "must not create companion",
        ):
            self.assertIn(phrase.casefold(), uiux.casefold())

        qa = self._role_text("xy-qa")
        for phrase in (
            "read-only",
            "PASS | FAIL",
            "desktop renderer",
            "IPC",
            "signing",
            "notarization",
            "updater",
            "ephemerally in memory",
            "must not persist, save, write, attach, or present",
        ):
            self.assertIn(phrase.casefold(), qa.casefold())

    def test_standalone_findings_and_read_only_checks_do_not_accept_implementation(self) -> None:
        communication = self._section(self._role_text("xy-qa"), "## 9. Communication Style")
        self.assertRegex(" ".join(communication.split()), r"standalone audit [^.]*findings")
        flow = _review_project(self)
        flow.start_reverification(contract=True)
        self.assertEqual([], flow.bound["scope"]["paths"])
        report = dict(agent=flow.agent, verdict="PASS", finding="仅核对看板原件，内容为 board")
        flow.turn(json.dumps(report), calls=flow.command("cat board", flow.board.read_text()))
        result = flow.cli("review", verdict="PASS", auto_evidence=True)
        self.assertEqual(report, result["runtime"]["report"])
        self.assertEqual("reverified", result["status"])
        before = flow.cli("view")
        self.assertEqual([], before["ready"])
        self.assertNotIn("delivery", before["tasks"][0])
        for action in ("documents", "close"):
            with self.subTest(action=action), self.assertRaises(TaskGraphError):
                flow.cli(action, controlled_document_projection=flow.fixture.spec["controlled_document_projection"])
        self.assertEqual(before, flow.cli("view"))

    def test_implementation_verdict_must_match_the_independent_original_and_runs(self) -> None:
        flow = _review_project(self)
        flow.writer()
        writer = flow.agent
        flow.start_patch_review()
        row = dict(task_id="A", item="检查结果", verdict="PASS", finding="读取到 board",
                   run_index=0, uncovered_reason="")
        report = dict(agent=flow.agent, verdict="PASS", acceptance_results=[row],
                      covered_audit_surfaces=["standards-conformance"], uncovered_audit_surfaces=[])
        flow.turn(json.dumps(report), calls=flow.command("cat board", flow.board.read_text()))
        for mismatch in (dict(verdict="FAIL"), dict(verdict="PASS", report=dict(report, agent=writer)),
                         dict(verdict="PASS", report=dict(report, acceptance_results=[]))):
            with self.subTest(mismatch=mismatch), self.assertRaises(TaskGraphError):
                flow.cli("review", auto_evidence=True, **mismatch)
        self.assertEqual("reviewing", flow.cli("view")["tasks"][0]["status"])
        result = flow.cli("review", verdict="PASS", auto_evidence=True)
        self.assertEqual("accepted", result["status"])
        self.assertEqual(report, result["runtime"]["report"])
        self.assertNotEqual(writer, result["runtime"]["agent"])

    def test_evidence_gap_cannot_pass_and_is_preserved_in_the_review(self) -> None:
        flow = _review_project(self)
        flow.writer()
        flow.start_patch_review()
        row = dict(task_id="A", item="检查结果", verdict="UNCOVERED", finding="",
                   run_index=None, uncovered_reason="输出只有标题，未见明细")
        report = dict(agent=flow.agent, acceptance_results=[row])
        flow.turn(json.dumps(report), calls=flow.command("cat board", flow.board.read_text()))
        with self.assertRaises(TaskGraphError):
            flow.cli("review", verdict="PASS", auto_evidence=True)
        result = flow.cli("review", verdict="FAIL", auto_evidence=True)
        self.assertEqual(("failed", "evidence_gap"), (result["status"], result["review_issue"]))
        self.assertEqual("failed", flow.cli("view")["tasks"][0]["status"])

    def test_historical_qa_lines_import_only_for_the_matching_result_and_handoff(self) -> None:
        flow = _review_project(self)
        flow.writer()
        old_marker = flow.marker
        flow.start_patch_review()
        row = dict(task_id="A", item="检查结果", verdict="PASS", run_index=0,
                   finding="看板内容为 board", uncovered_reason="")
        report = dict(skills_used=["xy-qa-review", "xy-code-standards"],
                      covered_audit_surfaces=["standards-conformance"], acceptance_results=[row])
        historical = "SKILL_EVIDENCE " + json.dumps(report) + "\nPASS "
        flow.turn(historical + old_marker, calls=flow.command("cat board", flow.board.read_text()))
        with self.assertRaises(TaskGraphError):
            flow.cli("review", verdict="PASS", auto_evidence=True)
        flow.turn(historical + flow.marker, calls=flow.command("cat board", flow.board.read_text()))
        with self.assertRaises(TaskGraphError):
            flow.cli("review", verdict="FAIL", auto_evidence=True)
        result = flow.cli("review", verdict="PASS", auto_evidence=True)
        self.assertEqual("accepted", result["status"])
        self.assertEqual(report, result["runtime"]["report"])

    def test_catalog_and_schema_name_the_exact_roster_with_pm_separate(self) -> None:
        catalog = (PACK / "product/ROLES.yaml").read_text(encoding="utf-8")
        actual = PortableRoleDiscoveryContractTest._catalog_worker_role_ids_from_text(
            catalog
        )
        self.assertEqual(set(TASK5_CANONICAL_ROLE_IDS), actual)
        self.assertRegex(catalog, r"(?m)^pm:\s*$")
        self.assertNotRegex(catalog, r"(?m)^  pm:\s*$")

        schema = (PACK / "product/AGENT_SCHEMA.md").read_text(encoding="utf-8")
        for role in TASK5_CANONICAL_ROLE_IDS:
            self.assertIn(f"| {role} |", schema)
        self.assertIn("PM metadata is outside the ordinary role schema", schema)
        self.assertIn("automatically discovered", schema)
        for retired in RETIRED_LANGUAGE_ROLE_IDS:
            self.assertNotIn(f"| {retired} |", schema)

    def test_named_roster_lines_do_not_change_workflow_business_invariants(self) -> None:
        workflow = (PACK / "product/WORKFLOW.md").read_text(encoding="utf-8")
        constraints = (PACK / "product/GLOBAL_CONSTRAINTS.md").read_text(
            encoding="utf-8"
        )
        for role in TASK5_CANONICAL_ROLE_IDS:
            self.assertIn(role, workflow)
        for phrase in (
            "requirements_approved",
            "solution_approved",
            "visual_approved",
            "dependency closure",
            "PASS",
            "agentmemory",
            "Page design and interaction contract",
        ):
            self.assertIn(phrase, workflow)
        self.assertIn("requirements_approved", constraints)
        self.assertIn("solution_approved", constraints)
        self.assertIn("visual_approved", constraints)
        self.assertIn("PM", constraints)


class PortableRoleDiscoveryContractTest(unittest.TestCase):
    maxDiff = None

    @staticmethod
    def _catalog_worker_role_ids_from_text(text: str) -> set[str]:
        lines = text.splitlines()
        supported_section = re.compile(r"^roles:\s*(?:#.*)?$")
        roles_like_section = re.compile(
            r'''^(?:roles|["']roles["'])\s*:''', re.IGNORECASE
        )
        section_starts: list[int] = []
        for line_number, line in enumerate(lines, start=1):
            if line[:1].isspace() or not roles_like_section.match(line):
                continue
            if supported_section.fullmatch(line) is None:
                raise AssertionError(
                    "unsupported top-level roles syntax at "
                    f"line {line_number}: {line.strip()}"
                )
            section_starts.append(line_number)
        if len(section_starts) != 1:
            raise AssertionError(
                "product/ROLES.yaml must contain exactly one top-level roles section; "
                f"found {len(section_starts)} at lines {section_starts}"
            )
        section_start = section_starts[0]
        section_lines: list[str] = []
        for line in lines[section_start:]:
            if line and not line[0].isspace() and not line.lstrip().startswith("#"):
                break
            section_lines.append(line)
        direct_worker_key = re.compile(
            r"^  (?P<role>[a-z][a-z0-9]*(?:[-_][a-z0-9]+)*):"
            r"(?:\s+.*)?$"
        )
        worker_roles: set[str] = set()
        for line_number, line in enumerate(
            section_lines, start=section_start + 1
        ):
            if not line.startswith("  ") or line.startswith("   "):
                continue
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            match = direct_worker_key.fullmatch(line)
            if match is None:
                raise AssertionError(
                    "unsupported direct worker role key at "
                    f"line {line_number}: {line.strip()}"
                )
            role = match.group("role")
            if role in worker_roles:
                raise AssertionError(
                    "duplicate direct worker role key at "
                    f"line {line_number}: {role}"
                )
            worker_roles.add(role)
        return worker_roles

    @staticmethod
    def _active_role_authority_files() -> list[Path]:
        files: set[Path] = set(

            path
            for path in (PACK / "project.yaml", PACK / "templates/project.yaml.example")
            if path.is_file()
        )
        for relative_root in ACTIVE_ROLE_AUTHORITY_ROOTS:
            root = PACK / relative_root
            files.update(
                path
                for path in root.rglob("*")
                if path.is_file()
                and path.suffix in ACTIVE_ROLE_AUTHORITY_SUFFIXES
                and path.name not in {f"{role}.md" for role in RETIRED_LANGUAGE_ROLE_IDS}
            )
        return sorted(files)

    @staticmethod
    def _yaml_key_entries(text: str, indent: int) -> list[tuple[int, str, str]]:
        prefix = " " * indent
        pattern = re.compile(
            rf"^{re.escape(prefix)}(?P<key>[a-z][a-z0-9_]*)\s*:"
            rf"(?P<value>.*)$"
        )
        entries: list[tuple[int, str, str]] = []
        for line_number, line in enumerate(text.splitlines(), start=1):
            match = pattern.match(line)
            if match is None:
                continue
            value = match.group("value").split("#", 1)[0].strip()
            entries.append((line_number, match.group("key"), value))
        return entries

    @classmethod
    def _portable_workspace_structure_violations(cls, text: str) -> list[str]:
        lines = text.splitlines()
        top_level = cls._yaml_key_entries(text, indent=0)
        violations: list[str] = []
        for line_number, line in enumerate(lines, start=1):
            quoted = re.match(
                r'''^(?P<quote>["'])(?P<key>[a-z][a-z0-9_]*)'''
                r'''(?P=quote)\s*:''',
                line,
            )
            if quoted is not None:
                violations.append(
                    f"quoted top-level key is unsupported at line {line_number}: "
                    f"{quoted.group('key')}"
                )
        counts: dict[str, int] = {}
        for _, key, _ in top_level:
            counts[key] = counts.get(key, 0) + 1
        for key, count in sorted(counts.items()):
            if count > 1:
                violations.append(f"duplicate top-level key: {key} ({count})")

        workspace_entries = [entry for entry in top_level if entry[1] == "workspace"]
        if len(workspace_entries) != 1:
            violations.append(
                f"workspace must appear exactly once as a top-level mapping; "
                f"found {len(workspace_entries)}"
            )
        else:
            workspace_line, _, workspace_value = workspace_entries[0]
            if workspace_value:
                violations.append("workspace must be a block mapping")
            else:
                end_line = len(lines) + 1
                for line_number, _, _ in top_level:
                    if line_number > workspace_line:
                        end_line = line_number
                        break
                workspace_body = "\n".join(lines[workspace_line:end_line - 1])
                discovery_entries = [
                    entry
                    for entry in cls._yaml_key_entries(workspace_body, indent=2)
                    if entry[1] == "discovery"
                ]
                if len(discovery_entries) != 1:
                    violations.append(
                        "workspace.discovery must appear exactly once; "
                        f"found {len(discovery_entries)}"
                    )
                elif discovery_entries[0][2] != "auto":
                    violations.append("workspace.discovery must equal auto")

        override_entries = [
            entry for entry in top_level if entry[1] == "workspace_overrides"
        ]
        if len(override_entries) != 1:
            violations.append(
                "workspace_overrides must appear exactly once as a top-level mapping; "
                f"found {len(override_entries)}"
            )
        else:
            override_line, _, override_value = override_entries[0]
            if override_value:
                if override_value != "{}":
                    violations.append(
                        "inline workspace_overrides must be the supported empty mapping {}"
                    )
            else:
                end_line = len(lines) + 1
                for line_number, _, _ in top_level:
                    if line_number > override_line:
                        end_line = line_number
                        break
                override_body = "\n".join(lines[override_line:end_line - 1])
                if not cls._yaml_key_entries(override_body, indent=2):
                    violations.append(
                        "empty workspace_overrides must use an explicit mapping such as {}"
                    )
        return violations

    @staticmethod
    def _is_pure_negative_retired_reference(path: Path, line: str) -> bool:
        stripped = line.strip()
        # Remove only presentation wrappers, never an inline code/config prefix.
        sentence = re.sub(r"^(?:#|//|/\*|\*|<!--|>)+\s*", "", stripped)
        sentence = re.sub(r"(?:\*/|-->)\s*$", "", sentence).strip()
        sentence = sentence.replace("`", "")
        sentence = re.sub(r"\s+", " ", sentence).casefold()

        role_union = "|".join(
            re.escape(role) for role in sorted(RETIRED_LANGUAGE_ROLE_IDS)
        )
        finite_negative_sentences = (
            rf"^(?:the )?(?:retired|removed) (?:role )?(?:{role_union})"
            rf"(?: role)?(?: must not be (?:used|routed|called|referenced)|"
            rf" must be absent)?[.!]?$",
            rf"^(?:the )?(?:{role_union})(?: role)? "
            rf"(?:must not be (?:used|routed|called|referenced)|must be absent|"
            rf"is (?:retired|removed)|was removed|has been (?:retired|removed))"
            rf"[.!]?$",
        )
        return any(re.fullmatch(pattern, sentence) for pattern in finite_negative_sentences)

    @classmethod
    def _retired_positive_reference_findings(
        cls, paths: list[Path]
    ) -> list[str]:
        findings: list[str] = []
        for path in paths:
            try:
                relative = path.relative_to(PACK)
            except ValueError:
                relative = Path(path.name)
            for line_number, line in enumerate(
                path.read_text(encoding="utf-8").splitlines(), start=1
            ):
                folded = line.casefold()
                referenced = sorted(
                    role
                    for role in RETIRED_LANGUAGE_ROLE_IDS
                    if re.search(
                        rf"(?<![a-z0-9-]){re.escape(role)}(?![a-z0-9-])",
                        folded,
                    )
                )
                if not referenced or cls._is_pure_negative_retired_reference(path, line):
                    continue
                findings.append(
                    f"{relative}:{line_number}: active reference to "
                    f"{', '.join(referenced)}: {line.strip()}"
                )
        return findings

    def test_canonical_role_source_files_are_exactly_the_seven_workers(self) -> None:
        for retired_role in sorted(RETIRED_LANGUAGE_ROLE_IDS):
            with self.subTest(retired_source=retired_role):
                self.assertFalse(
                    (PACK / "roles" / f"{retired_role}.md").exists(),
                    f"retired role source still exists: roles/{retired_role}.md",
                )
        actual = {path.stem for path in (PACK / "roles").glob("xy-*.md")}
        self.assertEqual(set(TASK5_CANONICAL_ROLE_IDS), actual)

    def test_role_catalog_parser_exposes_noncanonical_direct_worker_keys(self) -> None:
        mutated = (
            "pm:\n"
            "  name: PM\n"
            "roles:\n"
            "  xy-web:\n"
            "    description: Web\n"
            "  custom_worker:\n"
            "    description: Must not be hidden by an xy-only parser\n"
            "  rogue-role: {description: Rogue}\n"
        )
        self.assertEqual(
            {"xy-web", "custom_worker", "rogue-role"},
            self._catalog_worker_role_ids_from_text(mutated),
        )
        self.assertEqual(
            {"xy-web"},
            self._catalog_worker_role_ids_from_text(
                "roles: # workers\n  xy-web: {description: Web}\n"
            ),
        )

        unsupported_direct_keys = {
            "quoted": "  'rogue-role': {description: Rogue}\n",
            "uppercase": "  RogueRole: {description: Rogue}\n",
            "duplicate": "  xy-web: {description: Duplicate}\n",
        }
        for label, extra_role in unsupported_direct_keys.items():
            with self.subTest(unsupported_direct_key=label):
                with self.assertRaisesRegex(
                    AssertionError,
                    "(?:unsupported|duplicate) direct worker role key",
                ):
                    self._catalog_worker_role_ids_from_text(
                        "roles:\n  xy-web: {description: Web}\n" + extra_role
                    )

        unsupported_sections = {
            "quoted": (
                '"roles":\n  rogue-role: {description: Rogue}\n',
                "unsupported top-level roles syntax",
            ),
            "duplicate-with-comment": (
                "roles:\n  xy-web: {description: Web}\n"
                "roles: # duplicate\n  rogue-role: {description: Rogue}\n",
                "exactly one top-level roles section",
            ),
        }
        for label, (source, error_pattern) in unsupported_sections.items():
            with self.subTest(unsupported_roles_section=label):
                with self.assertRaisesRegex(AssertionError, error_pattern):
                    self._catalog_worker_role_ids_from_text(source)

    def test_retired_language_roles_have_no_active_positive_reference(self) -> None:
        self.assertEqual(
            [],
            self._retired_positive_reference_findings(
                self._active_role_authority_files()
            ),
        )

    def test_retired_reference_filter_only_exempts_pure_negative_text(self) -> None:
        with tempfile.TemporaryDirectory(prefix="retired-role-reference-") as temporary:
            code = Path(temporary) / "routing.py"
            code.write_text(
                "# retired xy-java must not be routed\n"
                'ROUTES = {"xy-java": "xy-backend"}  # retired compatibility\n'
                'ALIASES = ["xy-rust"]  # retired compatibility\n',
                encoding="utf-8",
            )
            documentation = Path(temporary) / "contract.md"
            documentation.write_text(
                "The retired `xy-python` role must not be used.\n",
                encoding="utf-8",
            )
            ambiguous = Path(temporary) / "ambiguous.md"
            ambiguous.write_text(
                "Use xy-java for compatibility; compatibility is not forbidden.\n"
                "PM routes xy-rust to xy-backend; prohibited only in new projects.\n",
                encoding="utf-8",
            )

            findings = self._retired_positive_reference_findings(
                [code, documentation, ambiguous]
            )

        self.assertEqual(4, len(findings))
        combined = "\n".join(findings)
        self.assertIn("ROUTES", combined)
        self.assertIn("ALIASES", combined)
        self.assertIn("Use xy-java", combined)
        self.assertIn("PM routes xy-rust", combined)
        self.assertNotIn("xy-python", "\n".join(findings))

    def test_portable_project_template_uses_auto_workspace_discovery(self) -> None:
        template = (PACK / "templates/project.yaml.example").read_text(
            encoding="utf-8"
        )
        top_level_keys = {key for _, key, _ in self._yaml_key_entries(template, 0)}

        for forbidden in ("sandboxes", "enabled_roles", "commands"):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, top_level_keys)
        self.assertEqual([], self._portable_workspace_structure_violations(template))

    def test_workspace_structure_parser_rejects_false_green_mutations(self) -> None:
        valid = "workspace:\n  discovery: auto\nworkspace_overrides: {}\n"
        self.assertEqual([], self._portable_workspace_structure_violations(valid))

        mutations = {
            "discovery-in-wrong-section": (
                "settings:\n  discovery: auto\nworkspace: {}\n"
                "workspace_overrides: {}\n"
            ),
            "workspace-is-not-a-mapping": (
                "workspace: auto\nworkspace_overrides: {}\n"
            ),
            "duplicate-workspace-discovery": (
                "workspace:\n  discovery: auto\n  discovery: auto\n"
                "workspace_overrides: {}\n"
            ),
            "workspace-overrides-is-not-a-mapping": (
                "workspace:\n  discovery: auto\nworkspace_overrides: []\n"
            ),
            "duplicate-top-level-key": (
                "workspace:\n  discovery: auto\nworkspace_overrides: {}\n"
                "workspace_overrides: {}\n"
            ),
            "quoted-forbidden-top-level-key": (
                '"sandboxes": {}\nworkspace:\n  discovery: auto\n'
                "workspace_overrides: {}\n"
            ),
        }
        for label, mutation in mutations.items():
            with self.subTest(label=label):
                self.assertTrue(
                    self._portable_workspace_structure_violations(mutation),
                    f"mutation unexpectedly satisfied workspace structure: {label}",
                )


class ControlledDocumentAccessContractTest(unittest.TestCase):
    """Controlled documents are selected per task instead of preloaded per role."""

    def test_project_adapter_has_no_static_role_read_list(self) -> None:
        for path in (PACK / "project.yaml", PACK / "templates/project.yaml.example"):
            with self.subTest(path=path):
                self.assertNotRegex(
                    path.read_text(encoding="utf-8"), r"(?m)^role_reads\s*:"
                )
        self.assertFalse((PACK / "lib/inject_role_reads.py").exists())
    def test_task_pack_declares_on_demand_progressive_document_access(self) -> None:
        authorities = (
            PACK / "product/WORKFLOW.md",
            PACK / "product/AGENT_SCHEMA.md",
            PACK / "platforms/shared/skills/xy-workflow/SKILL.md",
        )
        for path in authorities:
            body = read_contract(path)
            normalized = " ".join(body.split())
            with self.subTest(path=path):
                self.assertIn("controlled_document_access:", body)
                self.assertIn("adapter: project.yaml", body)
                self.assertIn("mode: targeted | full | skip", body)
                self.assertIn("sections_or_queries: []", body)
                self.assertIn("content_fingerprint", body)
                self.assertIn("applies_to", body)
                self.assertIn("rule_ids", body)
                # 固定读取只保留工作流适配器；三层文档正文必须由任务相关性触发。
                self.assertIn("fixed workflow-adapter read", normalized)
                self.assertIn("not a static", normalized)
                self.assertIn("docs.project", normalized)

    def test_standards_are_selected_by_writer_surface(self) -> None:
        workflow = read_contract(PACK / "platforms/shared/skills/xy-workflow/SKILL.md")
        normalized = " ".join(workflow.split())
        for anchor in (
            "`docs.project` (`PROJECT.md`) is needed",
            "Read design standards only for UI work",
            "shared architecture details or plans only for a relevant missing fact",
            "Each production-code Writer's baseline is built-in xy-code-standards/references/rules.md",
            "xy-uiux + design_ui selects only applicable design sources",
            "Bind the real SHA when the project index exists",
            "With no project leaves and a missing index, create no empty index",
            "standards-conformance",
            "`skip` means do not open the body",
        ):
            self.assertIn(anchor, normalized)

    def test_qa_requires_fixed_scope_and_rule_level_standards_coverage(self) -> None:
        qa = SKILLS / "xy-qa-review/SKILL.md"
        inputs = qa.parent / "references/inputs.md"
        rules = qa.parent / "references/implementation-acceptance.md"
        role = PACK / "roles/xy-qa.md"
        workflow = PACK / "product/WORKFLOW.md"
        _check_link(self, qa, inputs, "native-structured-handoff", section=("xy-qa-review", "Return to PM"))
        _check_link(self, qa, rules, section=("xy-qa-review", "Implementation acceptance",
                                              "Gather evidence by acceptance criterion"))
        _check_link(self, inputs, CLOSEOUT, "session-closeout", section=("Fixed receipt construction",))
        _check_link(self, workflow, CLOSEOUT, "session-closeout")
        for source in (role, qa, inputs):
            _check_link(self, source, CLOSEOUT, "individual-acceptance-items")
        handoff = _section_text(inputs.read_text(), "Native structured handoff")
        for command in ("write session-review", "write session-integrate"):
            self.assertIn(command, handoff)
            self.assertIn(command, CLOSEOUT.read_text())
        for field in ("verdict", "report", "acceptance_results", "auto_evidence", "runs"):
            self.assertIn(field, handoff)

        scope = _section_text(rules.read_text(), "Implementation acceptance checks", "Scope, source and verification")
        for field in ("base/head", "changed paths", "SHA-256"):
            self.assertIn(field, scope)
        coverage = _section_text(rules.read_text(), "Implementation acceptance checks", "Independent standards coverage")
        for body in (coverage, role.read_text(), workflow.read_text()):
            self.assertIn("standards_policy_coverage", body)
            self.assertRegex(" ".join(body.split()), r"(?i)hard.rule[^.]*block\w* PASS")
        for field in ("fingerprint", "severity", "affected paths", "evidence", "not_applicable"):
            self.assertIn(field, coverage)
        self.assertRegex(coverage, r"(?i)omitted [^.]*FAIL")

    def test_review_preserves_approved_rules_and_rejects_omissions_even_with_a_successful_run(self) -> None:
        flow = _review_project(self)
        (flow.root / "project.yaml").write_text(ADAPTER)
        rule = flow.root / "docs/standards/BOARD.md"
        rule.parent.mkdir(parents=True)
        rule.write_text("- Domain: engineering\n[eng-board-001] [hard] 看板不得显示其他用户数据\n")
        (flow.root / "docs/STANDARDS.md").write_text("[Board](standards/BOARD.md)\n")
        items = ["返回看板", "不含其他用户数据"]
        flow.writer(acceptance_items=items)
        writer = flow.bound
        flow.start_patch_review()
        review = flow.bound
        self.assertEqual(writer["approval"], review["approval"])
        self.assertEqual(writer["scope"], review["scope"])
        self.assertEqual(items, review["scope"]["acceptance_items"])
        self.assertIn("standards-conformance", review["scope"]["audit_surfaces"])
        standards = review["scope"]["standards_contract"]
        self.assertIn("eng-board-001", standards["required_engineering_rule_ids"])
        leaves = {entry["path"]: entry for entry in standards["leaves"]}
        self.assertIn(BUILTIN_ENGINEERING, leaves)
        leaf = leaves["docs/standards/BOARD.md"]
        self.assertEqual(["eng-board-001"], leaf["rule_ids"])
        self.assertEqual(sha256(rule.read_bytes()).hexdigest(), leaf["content_fingerprint"])
        change, = flow.cli("view")["tasks"][0]["binding"]["review_changes"]
        self.assertEqual(review["approval"], change["approval"])
        self.assertEqual(sha256(flow.board.read_bytes()).hexdigest(), change["files"]["board"]["after"][0])

        rows = [dict(task_id="A", item=item, verdict="PASS", run_index=0, finding=finding, uncovered_reason="")
                for item, finding in zip(items, ("读取到 board", "输出只含 board，没有其他用户数据"))]
        report = dict(agent=flow.agent, verdict="PASS", acceptance_results=rows,
                      covered_audit_surfaces=["standards-conformance"], uncovered_audit_surfaces=[])
        evidence = dict(verdict="PASS", runs=flow.runs(reviewer=True, report=report), release=flow.release())
        for invalid in (dict(report, acceptance_results=rows[:1]),
                        dict(report, acceptance_results=rows[::-1]),
                        dict(report, acceptance_results=[rows[0], dict(rows[1], run_index=1)]),
                        dict(report, covered_audit_surfaces=[], uncovered_audit_surfaces=["standards-conformance"])):
            with self.subTest(report=invalid):
                with self.assertRaises(TaskGraphError):
                    flow.cli("review", report=invalid, **evidence)
                self.assertEqual("reviewing", flow.cli("view")["tasks"][0]["status"])
                self.assertTrue(flow.guard())
        self.assertEqual("accepted", flow.cli("review", report=report, **evidence)["status"])
        rule.write_text(rule.read_text() + "[eng-board-002] [hard] 隐去内部编号\n")
        with self.assertRaises(TaskGraphError):
            flow.cli("close", controlled_document_projection=review["scope"]["controlled_document_projection"])

    def test_implementation_roles_reject_missing_standards_authority(self) -> None:
        for role in ("xy-web", "xy-desktop", "xy-backend", "xy-apple", "xy-android"):
            body = (PACK / "roles" / f"{role}.md").read_text(encoding="utf-8")
            normalized = " ".join(body.split())
            with self.subTest(role=role):
                self.assertIn("standards-conformance", body)
                self.assertIn("currently applicable built-in sources", normalized)
                self.assertIn("applicable rule IDs, and applies_to", normalized)
                self.assertIn("return missing, skip, stale, or insufficient coverage to the PM", normalized)

    def test_roles_consume_only_the_pm_access_plan(self) -> None:
        for path in sorted((PACK / "roles").glob("xy-*.md")):
            body = path.read_text(encoding="utf-8")
            with self.subTest(role=path.stem):
                self.assertIn("controlled_document_access", body)
                self.assertIn("non-skip", body)
        active = "\n".join(
            path.read_text(encoding="utf-8")
            for path in (
                PACK / "product/WORKFLOW.md",
                PACK / "product/AGENT_SCHEMA.md",
                PACK / "platforms/shared/skills/xy-workflow/SKILL.md",
                PACK / "platforms/shared/skills/xy-project-memory/SKILL.md",
                PACK / "platforms/shared/skills/xy-qa-review/SKILL.md",
            )
        )
        self.assertNotIn("role_reads", active)


class LightweightSkillAndReviewPolicyContractTest(unittest.TestCase):
    """The main session owns assessment, planning and dispatch with one independent reviewer per QA task."""

    def test_v2_execution_contract_rejects_retired_grade_and_missing_identity_policy(self) -> None:
        """入口检查必须拒绝旧执行格式，不能靠保留旧文案让schema 2检查继续通过。"""
        from lib.skills.business_confirmation_policy import validate_execution_texts

        path = PACK / "product/WORKFLOW.md"
        current = path.read_text(encoding="utf-8")
        self.assertEqual([], validate_execution_texts(((path, current),)))
        for old, new in (("Light | Full", "Trivial | Light | Full"),
                         ("instance_policy: fresh", "instance_policy: reuse"),
                         ("context_policy: handoff_only", "context_policy: inherit_parent")):
            with self.subTest(field=old):
                self.assertIn(old, current)
                invalid = current.replace(old, new)
                self.assertTrue(validate_execution_texts(((path, invalid),)))

    @staticmethod
    def _text(relative: str) -> str:
        return read_contract(PACK / relative)

    @staticmethod
    def _machine_policy_violations(text: str) -> list[str]:
        if len(
            re.findall(
                r"(?<![A-Za-z0-9_])qa_review_policy(?![A-Za-z0-9_])",
                text,
            )
        ) != 1:
            return ["expected exactly one qa_review_policy token"]
        if len(re.findall(r"(?m)^[ \t]*qa_review_policy:[ \t]*$", text)) != 1:
            return ["expected exactly one qa_review_policy header"]
        blocks = [
            match.group(0).rstrip()
            for match in re.finditer(r"(?m)^qa_review_policy:\n(?:(?:  .*)\n?)+", text)
        ]
        if blocks != [QA_REVIEW_POLICY_BLOCK]:
            return ["expected exactly one canonical qa_review_policy block"]
        return []

    @staticmethod
    def _host_policy_violations(text: str) -> list[str]:
        normalized = re.sub(r"\s+", " ", text)
        violations: list[str] = []
        if normalized.count(QA_REVIEW_METHOD_CLAUSE) != 1:
            violations.append("expected exactly one canonical review-method clause")
        for method in QA_REVIEW_METHODS:
            if normalized.count(method) != 1:
                violations.append(f"expected exactly one host method token: {method}")
        return violations

    @staticmethod
    def _active_policy_files() -> tuple[Path, ...]:
        roots = tuple(
            path
            for root in ("lib", "platforms", "product", "roles", "scripts", "templates")
            for path in (PACK / root).rglob("*")
            if path.is_file()
            and "__pycache__" not in path.parts
            and path.suffix not in {".pyc", ".pyo"}
        )
        root_files = tuple(
            path
            for path in (
                PACK / "README.md",
                PACK / "docs/usage.md",
                PACK / "docs/development.md",

                PACK / "project.yaml",


            )
            if path.is_file()
        )
        return tuple(sorted(set(roots + root_files)))

    def test_canonical_sources_define_the_lightweight_external_skill_policy(self) -> None:
        workflow = self._text("product/WORKFLOW.md")
        for anchor in LIGHTWEIGHT_SKILL_POLICY_ANCHORS:
            with self.subTest(anchor=anchor):
                self.assertIn(anchor, workflow)
        entry = self._text("platforms/shared/skills/xy-workflow/SKILL.md")
        self.assertIn("../xy-task-assessment/SKILL.md", entry)

        schema = self._text("product/AGENT_SCHEMA.md")
        self.assertIn("review_method:", schema)
        self.assertIn("selected:", schema)
        self.assertIn("capability_evidence:", schema)

    def test_full_work_uses_established_facts_and_draft_planning_before_approval(self) -> None:
        """Full 前置链必须跨事实源一致，且 QA 前不得污染正式项目真相。"""

        sources = (
            "product/WORKFLOW.md",
            "platforms/shared/skills/xy-workflow/SKILL.md",
            "platforms/claude/references/pm-integration.md",
            "platforms/antigravity/references/pm-integration.md",
        )
        anchors = (
            "Full",
            "planning coverage",
            "xy-plan",
            "plan_state: draft",
            "requirements_approved",
            "post-QA controlled-document projection",
            "QA PASS",
        )
        for relative in sources:
            body = re.sub(r"\s+", " ", self._text(relative))
            for anchor in anchors:
                with self.subTest(source=relative, anchor=anchor):
                    self.assertIn(anchor, body)

        for relative in (
            "product/WORKFLOW.md", "product/GLOBAL_CONSTRAINTS.md",
            "platforms/shared/skills/xy-workflow/SKILL.md",
        ):
            with self.subTest(source=relative):
                self.assertIn("xy-task-assessment", self._text(relative))

    def test_assessment_and_planning_are_core_skills(self) -> None:
        from lib.skills.role_skills import CORE_SKILLS, SELECTED_SKILLS
        self.assertTrue({"xy-plan", "xy-task-assessment"} <= CORE_SKILLS)
        self.assertEqual({"xy-impeccable", "xy-playwright"}, set(SELECTED_SKILLS))
        plan = self._text("platforms/shared/skills/xy-plan/SKILL.md")
        self.assertNotIn("subagent-driven-development", plan)
        self.assertNotIn("executing-plans", plan)
        self.assertIn("methodology_reference: superpowers-writing-plans", plan)
        self.assertIn("task_graph", plan)

    def test_internal_machine_records_are_not_user_facing_output(self) -> None:
        """内部结构继续驱动 PM，但不得把原始 YAML、JSON 或门禁令牌交给用户审阅。"""

        # 四个共享 Skill 分别产生需求覆盖、记忆、计划和运行时编排数据。这里锁定的只是
        # 展示边界：结构本身仍然存在，PM 对用户只投影自然语言结论，避免误删调度能力。
        skill_expectations = {
            "platforms/shared/skills/xy-project-memory/SKILL.md": (
                "internal PM and task-handoff record",
                "must not emit raw `memory_context` YAML",
                "must not emit raw `memory_projection` YAML",
            ),
            "platforms/shared/skills/xy-plan/SKILL.md": (
                "Internal planning record",
                "Never present the raw `task_graph` JSON",
                "Concise user approval brief",
            ),
            "platforms/shared/skills/xy-workflow/SKILL.md": (
                "Internal orchestration records are not user-facing output.",
                "Never paste raw workflow YAML or DAG JSON into user messages.",
                "`commit_decision`",
                "without requiring an internal token",
            ),
        }
        for relative, anchors in skill_expectations.items():
            body = self._text(relative)
            for anchor in anchors:
                with self.subTest(source=relative, anchor=anchor):
                    self.assertIn(anchor, body)

        # 输出优化不能删除内部真值；这些字段和 CLI 仍然必须存在并保持可调度。
        self.assertIn(
            "memory_context:",
            self._text("platforms/shared/skills/xy-project-memory/SKILL.md"),
        )
        plan = self._text("platforms/shared/skills/xy-plan/SKILL.md")
        self.assertIn('"task_graph"', plan)
        workflow = self._text("platforms/shared/skills/xy-workflow/SKILL.md")
        for command in (
            "session-propose",
            "session-view",
            "session-start",
            "session-review",
        ):
            self.assertIn(command, workflow)

    def test_product_and_host_bootstraps_define_concise_natural_language_feedback(self) -> None:
        """三宿主入口和产品真值必须共享同一条自然语言反馈原则。"""

        sources = (
            "product/WORKFLOW.md",
            "product/GLOBAL_CONSTRAINTS.md",
            "platforms/shared/skills/xy-workflow/SKILL.md",
            "platforms/claude/references/pm-integration.md",
        )
        for relative in sources:
            body = self._text(relative)
            for anchor in (
                "Internal orchestration records are not user-facing output.",
                "Never paste raw workflow YAML or DAG JSON into user messages.",
            ):
                with self.subTest(source=relative, anchor=anchor):
                    self.assertIn(anchor, body)

        # 宿主先展示完整信息，再把回答映射到明确事项。两份权威均需同时
        # 保留自然语言同意和免输内部令牌的边界，使用各自实际对读者的措辞。
        for relative, affirmative, internal in (
            ("product/WORKFLOW.md", "Accept any explicit affirmative reply in natural language",
             "Do not require the user to type `requirements_approved`"),
            ("platforms/shared/skills/xy-workflow/SKILL.md", "Accept an affirmative reply that clearly answers the question",
             "without requiring an internal token"),
        ):
            with self.subTest(source=relative):
                body = self._text(relative)
                self.assertIn(affirmative, body)
                self.assertIn(internal, body)

    def test_pm_dispatch_contract_invokes_the_deterministic_session_harness(self) -> None:
        """派发与 QA 前都要有确定性 C+ Harness 会话入口。"""

        for relative in (
            "product/WORKFLOW.md",
            "platforms/shared/skills/xy-workflow/SKILL.md",
        ):
            body = self._text(relative)
            for command in (
                "session-propose",
                "session-view",
                "session-start",
                "session-review",
            ):
                with self.subTest(source=relative, command=command):
                    self.assertIn(command, body)

    def test_superpowers_does_not_reenter_as_a_default_workflow(self) -> None:
        forbidden = (
            "superpowers:brainstorming",
            "superpowers:writing-plans",
            "superpowers:executing-plans",
            "superpowers:subagent-driven-development",
            "superpowers:test-driven-development",
            "superpowers:receiving-code-review",
            "superpowers:verification-before-completion",
            "superpowers:finishing-a-development-branch",
            "superpowers:code-reviewer",
        )
        # 现用规则以工作流、角色和宿主模板为准；历史执行计划只记录实施过程。
        # 已完成计划由 Git 历史保留，清理旧计划不应影响现用规则的禁用短语检查。
        active_sources = LIGHTWEIGHT_SKILL_POLICY_SOURCES + (
            "roles/xy-qa.md",
            "platforms/shared/skills/xy-workflow/SKILL.md",
            "platforms/claude/references/pm-integration.md",
            "platforms/codex/references/pm-integration.md",
            "platforms/antigravity/references/pm-integration.md",
        )
        for relative in active_sources:
            text = self._text(relative)
            for phrase in forbidden:
                with self.subTest(source=relative, phrase=phrase):
                    self.assertNotIn(phrase, text)

    def test_full_bugs_use_coverage_and_light_bugs_keep_the_native_path(self) -> None:
        """清楚的两档缺陷都可直接判级，Full 仍须规划。"""

        for relative in (
            "product/WORKFLOW.md",
            "platforms/shared/skills/xy-workflow/SKILL.md",
        ):
            text = self._text(relative)
            normalized = re.sub(r"\s+", " ", text)
            for anchor in NATIVE_BUG_FIX_ANCHORS:
                with self.subTest(source=relative, anchor=anchor):
                    self.assertIn(anchor, text)
            self.assertIn(
                "Clear, reproducible Light bugs use `native_bug_fix` directly.",
                normalized,
            )
            self.assertIn(
                "A clear Full bug proceeds to `xy-plan` using the known symptom",
                normalized,
            )

    def test_project_projection_records_only_qa_verified_current_truth(self) -> None:
        sources = (
            "product/WORKFLOW.md",
            "product/AGENT_SCHEMA.md",
            "platforms/shared/skills/xy-workflow/SKILL.md",
        )
        required_anchors = (
            "controlled_document_projection:",
            "project_docs_update: required | not_required",
            "affected_features: []",
            "project_index_update: required | not_required",
            "reimplemented",
            "routine refactors",
            "pure visual styling",
            "PROJECT.md",
            "QA PASS",
            "removed",
            "Git",
        )
        for relative in sources:
            text = self._text(relative)
            normalized = re.sub(r"\s+", " ", text).casefold()
            for anchor in required_anchors:
                with self.subTest(source=relative, anchor=anchor):
                    self.assertIn(anchor.casefold(), normalized)
            self.assertNotIn("spec_update", normalized)
            self.assertNotIn("spec.md", normalized)
            self.assertNotIn("status.md", normalized)

        workflow = re.sub(r"\s+", " ", self._text("product/WORKFLOW.md"))
        self.assertIn(
            "For `change_type: removed`, mark the same source `removed`",
            workflow,
        )
        self.assertIn(
            "QA failure preserves original accepted facts.",
            workflow,
        )

    def test_pm_assesses_a_scoped_commit_after_qa_without_an_extra_business_gate(self) -> None:
        """三端的 Full 收口由 PM 验收，提交评估不授予 Git 权限。"""
        usage = self._text("docs/usage.md")
        self.assertRegex(usage, r"独立 QA 通过后[^。]*验收")
        self.assertRegex(usage, r"PM[^。]*session-documents[^。]*session-close")
        self.assertIn("docs/development.md", self._text("README.md"))

        self.assertEqual({"codex", "claude", "antigravity"}, set(HOST_INTEGRATIONS))
        for host, relative in HOST_INTEGRATIONS.items():
            with self.subTest(host=host):
                self.assertEqual([], validate_business_confirmation_pack(PACK, host))
                page = PACK / relative
                text = page.read_text()
                section = (text.splitlines()[0].lstrip("# "), "Scope and closeout")
                _check_link(self, page, CLOSEOUT, "session-closeout", section=section)
                contract = " ".join(_section_text(text, *section).split())
                self.assertRegex(contract, r"independent read-only [`]*xy-qa")
                self.assertRegex(contract, r"QA PASS.*[Aa]fter acceptance [^.]*PM [^.]*topic[^.]*index")
                self.assertRegex(contract, r"PM commit assessment [^.]*Git authorization")
                self.assertRegex(contract, r"(?i)untouched [^.]*authorization [^.]*absent")
                self.assertRegex(contract, r"(?i)push and release [^.]*separate")

        _check_link(self, SKILLS / "xy-workflow/SKILL.md", CLOSEOUT)
        workflow = self._text("product/WORKFLOW.md")
        decisions = _section_text(CLOSEOUT.read_text(), "Scoped closeout decisions")
        schema = self._text("product/AGENT_SCHEMA.md")
        memory = self._text("platforms/shared/skills/xy-project-memory/SKILL.md")
        milestones = ("QA PASS", "PM acceptance", "controlled-document projection",
                      "PM commit assessment", "memory closeout", "final report")
        for source, body in (("workflow", workflow), ("closeout", decisions), ("schema", schema), ("memory", memory)):
            with self.subTest(source=source):
                normalized = " ".join(body.split())
                sequences = re.findall(r"QA PASS\s*(?:->|→)[^.]*?final report", normalized)
                self.assertTrue(sequences)
                for sequence in sequences:
                    stages = re.split(r"\s*(?:->|→)\s*", sequence)
                    # 产品与三端共用的收口入口必须明确 PM 验收。字段及记忆摘要仅描述所消费的阶段。
                    required = [stage for stage in milestones if stage != "PM acceptance"
                                or source in {"workflow", "closeout"} or stage in stages]
                    self.assertEqual(required, stages)
                if source == "memory":
                    self.assertRegex(normalized, r"(?i)do not stage, commit, push")
                    continue
                for field in ("commit_decision:", "scoped_paths:", "staged_diff_fingerprint:", "commit_revision:"):
                    self.assertIn(field, body)
                self.assertRegex(normalized, r"must not stage [^.]*unrelated or unverified")
                self.assertRegex(normalized, r"must not use [^.]*git add -A[^.]*git add \.")
                self.assertIn("Git authorization", body)
                if source == "workflow":
                    self.assertIn("additional_gates: exceptional", body)
                    self.assertRegex(normalized, r"Routine [^.]*closeout [^.]*do not justify")
                    self.assertRegex(normalized, r"(?i)commit only within explicit Git authorization")
                else:
                    self.assertRegex(normalized, r"not create [^.]*business-confirmation stage")

    def test_pm_document_decision_uses_the_accepted_delivery_without_a_second_approval(self) -> None:
        for required in (False, True):
            with self.subTest(required=required):
                flow = _review_project(self)
                spec = {}
                if required:
                    topic, _, draft, projection = flow.fixture.prepare_topic()
                    spec = dict(drafts={topic.relative_to(flow.root).as_posix(): draft},
                                controlled_document_projection=projection)
                flow.writer(**spec)
                projection = flow.bound["scope"]["controlled_document_projection"]
                flow.start_patch_review()
                for action in ("documents", "close"):
                    with self.assertRaises(TaskGraphError):
                        flow.cli(action, controlled_document_projection=projection)
                result = flow.cli("review", verdict="PASS", runs=flow.runs(reviewer=True), release=flow.release())
                self.assertEqual("accepted", result["status"])
                if required:
                    with self.assertRaises(TaskGraphError):
                        flow.cli("close", controlled_document_projection=projection)
                    self.assertFalse(topic.exists())
                    flow.cli("documents", controlled_document_projection=projection)
                    self.assertEqual("documenting", flow.cli("view")["tasks"][0]["status"])
                else:
                    flow.cli("close", controlled_document_projection=projection)
                    self.assertEqual("closed", flow.cli("view")["tasks"][0]["status"])

    def test_qa_uses_one_reviewer_and_falls_back_only_on_technical_unavailability(self) -> None:
        for relative in (
            "product/WORKFLOW.md",
            "product/AGENT_SCHEMA.md",
            "platforms/shared/skills/xy-qa-review/SKILL.md",
        ):
            text = self._text(relative)
            for anchor in QA_REVIEW_METHOD_POLICY_ANCHORS:
                with self.subTest(source=relative, anchor=anchor):
                    self.assertIn(anchor, text)

        role = self._text("roles/xy-qa.md")
        self.assertIn("exactly one reviewer per QA task", role)
        self.assertIn("exactly one independent integration QA", role)
        self.assertIn("review method findings are advisory evidence", role)
        self.assertIn("must not dispatch a nested reviewer", role)

    def test_retired_review_provider_machine_terms_have_no_active_references(self) -> None:
        offenders: list[str] = []
        for path in self._active_policy_files():
            body = path.read_text(encoding="utf-8", errors="ignore")
            for retired in RETIRED_QA_POLICY_TERMS:
                if retired in body:
                    offenders.append(f"{path.relative_to(PACK)}:{retired}")
        self.assertEqual([], offenders)

    def test_review_policy_helpers_reject_duplicate_or_reordered_policy(self) -> None:
        self.assertEqual([], self._machine_policy_violations(QA_REVIEW_POLICY_BLOCK + "\n"))
        self.assertTrue(
            self._machine_policy_violations(
                QA_REVIEW_POLICY_BLOCK + "\n\n" + QA_REVIEW_POLICY_BLOCK + "\n"
            )
        )
        self.assertTrue(
            self._machine_policy_violations(QA_REVIEW_POLICY_BLOCK + "\n\nqa_review_policy:\n")
        )
        self.assertTrue(
            self._machine_policy_violations(
                QA_REVIEW_POLICY_BLOCK + "\n\n\tqa_review_policy:\n\towner: xy-qa\n"
            )
        )
        for label, suffix in QA_REVIEW_POLICY_DUPLICATE_SUFFIXES.items():
            with self.subTest(duplicate_token=label):
                self.assertTrue(
                    self._machine_policy_violations(QA_REVIEW_POLICY_BLOCK + suffix)
                )
        reordered = QA_REVIEW_POLICY_BLOCK.replace(
            "    - host-native-review\n    - installed-code-review-skill\n    - internal-xy-qa-procedure",
            "    - internal-xy-qa-procedure\n    - installed-code-review-skill\n    - host-native-review",
        )
        self.assertTrue(self._machine_policy_violations(reordered + "\n"))

        host = QA_REVIEW_METHOD_CLAUSE
        self.assertEqual([], self._host_policy_violations(host))
        glossary = " -> ".join(QA_REVIEW_METHODS)
        reordered_host = (
            "`internal-xy-qa-procedure`, then one `installed-code-review-skill` proven installed "
            "and capable, then `host-native-review`, moving forward only on technical unavailability."
        )
        self.assertTrue(self._host_policy_violations(glossary + "\n" + reordered_host))

    def test_review_escalations_are_explicit_and_not_ordinary_fallbacks(self) -> None:
        for relative in (
            "product/WORKFLOW.md",
            "platforms/shared/skills/xy-qa-review/SKILL.md",
        ):
            text = self._text(relative)
            self.assertIn("review-swarm", text)
            self.assertIn("explicit high-risk escalation", text)
            self.assertIn("review-and-simplify-changes", text)
            self.assertIn("review-only", text)
            self.assertIn("must not enter the ordinary fallback chain", text)

    def test_host_bootstraps_use_the_same_ordered_review_methods(self) -> None:
        matrix = {
            "platforms/claude/references/pm-integration.md": (
                "host-native-review",
                "installed-code-review-skill",
                "internal-xy-qa-procedure",
            ),
            "platforms/codex/references/pm-integration.md": (
                "Codex native review",
                "installed-code-review-skill",
                "internal-xy-qa-procedure",
            ),
            "platforms/antigravity/references/pm-integration.md": (
                "host-native-review",
                "installed-code-review-skill",
                "internal-xy-qa-procedure",
            ),
        }
        for relative, anchors in matrix.items():
            text = self._text(relative)
            for anchor in anchors:
                with self.subTest(source=relative, anchor=anchor):
                    self.assertIn(anchor, text)

        for relative in matrix:
            text = self._text(relative)
            with self.subTest(source=relative, property="unique-method-policy"):
                self.assertEqual([], self._host_policy_violations(text))
            normalized = re.sub(r"\s+", " ", text)
            with self.subTest(source=relative, property="no-reviewer-shopping"):
                self.assertIn("Findings or `FAIL` never switch review method or reviewer", normalized)

    def test_machine_authorities_have_one_exact_review_policy_block(self) -> None:
        for relative in (
            "product/WORKFLOW.md",
            "product/AGENT_SCHEMA.md",
            "platforms/shared/skills/xy-qa-review/SKILL.md",
        ):
            with self.subTest(source=relative):
                self.assertEqual([], self._machine_policy_violations(self._text(relative)))

    def test_runtime_policy_validator_rejects_reordering_and_every_retired_term(self) -> None:
        with tempfile.TemporaryDirectory(prefix="qa-review-policy-") as temporary:
            fixture = Path(temporary) / "pack"
            authorities = (
                "product/WORKFLOW.md",
                "product/AGENT_SCHEMA.md",
                "platforms/shared/skills/xy-qa-review/SKILL.md",
                "platforms/shared/skills/xy-workflow/SKILL.md",
                "platforms/shared/skills/xy-workflow/SKILL.md",
                "platforms/claude/references/pm-integration.md",
                "platforms/codex/references/pm-integration.md",
                "platforms/antigravity/references/pm-integration.md",
            )
            for relative in authorities:
                target = fixture / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes((PACK / relative).read_bytes())
                if target.name == "SKILL.md":
                    # 契约夹具必须携带入口指向的分支；只复制入口会人为制造缺失规则。
                    shutil.copytree((PACK / relative).parent / "references",
                                    target.parent / "references", dirs_exist_ok=True)
            # 打包检查使用实际宿主入口；只复制审查器会读取的文本和固定参考文件。
            for relative in ("plugins/main-session-context.md", "plugins/plugin-context.md",
                             "platforms/antigravity/plugin-context.md"):
                target = fixture / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes((PACK / relative).read_bytes())
            self.assertEqual((), validate_pack_qa_review_policy(fixture))

            # 验收正文搬入按需引用后，入口存在不能掩盖规则丢失；真实源校验必须拒绝
            # 缺失分支，而不是只验证仍留在 SKILL.md 的方法顺序。内存保留原字节供同一
            # 夹具恢复，不创建源码备份树，后续负向场景继续复用这一个夹具。
            acceptance = fixture / "platforms/shared/skills/xy-qa-review/references/implementation-acceptance.md"
            acceptance_bytes = acceptance.read_bytes()
            acceptance.unlink()
            try:
                errors = validate_pack_qa_review_policy(fixture)
                self.assertTrue(errors)
                self.assertTrue(any("implementation-acceptance.md" in error for error in errors), errors)
            finally:
                acceptance.write_bytes(acceptance_bytes)

            host = fixture / "platforms/codex/references/pm-integration.md"
            original = host.read_text(encoding="utf-8")
            glossary = " -> ".join(QA_REVIEW_METHODS)
            clause_pattern = re.compile(
                r"\s+".join(re.escape(part) for part in QA_REVIEW_METHOD_CLAUSE.split())
            )
            reordered, replacements = clause_pattern.subn(
                "`internal-xy-qa-procedure`, then one `installed-code-review-skill` proven installed "
                "and capable, then `host-native-review`, moving forward only on technical unavailability.",
                original,
                count=1,
            )
            self.assertEqual(1, replacements)
            host.write_text(glossary + "\n" + reordered, encoding="utf-8")
            self.assertTrue(validate_pack_qa_review_policy(fixture))
            host.write_text(original, encoding="utf-8")

            duplicate_suffixes = {
                "bare-key": "\nqa_review_policy:\n",
                "tab-indented-key": "\n\tqa_review_policy:\n\towner: xy-qa\n",
                **QA_REVIEW_POLICY_DUPLICATE_SUFFIXES,
            }
            for machine_relative in (
                "product/WORKFLOW.md",
                "product/AGENT_SCHEMA.md",
                "platforms/shared/skills/xy-qa-review/SKILL.md",
            ):
                machine = fixture / machine_relative
                machine_original = machine.read_text(encoding="utf-8")
                for label, appended in duplicate_suffixes.items():
                    with self.subTest(
                        runtime_authority=machine_relative,
                        runtime_duplicate_token=label,
                    ):
                        machine.write_text(
                            machine_original + appended,
                            encoding="utf-8",
                        )
                        errors = validate_pack_qa_review_policy(fixture)
                        self.assertTrue(errors)
                        self.assertTrue(
                            any(
                                machine_relative in error
                                and "qa_review_policy" in error
                                for error in errors
                            ),
                            errors,
                        )
                machine.write_text(machine_original, encoding="utf-8")

            setup = fixture / "lib/fixture.py"
            setup.parent.mkdir(exist_ok=True)
            for retired in RETIRED_QA_POLICY_TERMS:
                setup.write_text(f"# {retired}\n", encoding="utf-8")
                errors = validate_pack_qa_review_policy(fixture)
                self.assertTrue(
                    any(retired in error for error in errors),
                    f"runtime policy validator accepted retired term: {retired}",
                )


class BusinessConfirmationPolicyTest(unittest.TestCase):
    def make_fixture(self):
        """仅复制策略测试实际读取的源码；不依赖宿主安装、不遍历业务工作区。"""
        temporary = self.enterContext(tempfile.TemporaryDirectory(prefix="confirmation-policy-"))
        root = Path(temporary).resolve()
        pack = root / "package"
        for directory in ("lib", "platforms", "product", "roles"):
            shutil.copytree(PACK / directory, pack / directory, ignore=shutil.ignore_patterns("__pycache__"))
        for relative in ("plugins/main-session-context.md", "plugins/plugin-context.md"):
            target = pack / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((PACK / relative).read_bytes())
        return pack

    def validate_policy(self, addition: str, relative: str = "product/WORKFLOW.md") -> subprocess.CompletedProcess[str]:
        # Reuse the private source copy only within a test. Each mutation
        # starts from identical bytes and runs the actual CLI in a fresh process.
        if not hasattr(self, "_policy_pack"):
            self._policy_pack = self.make_fixture()
        pack = self._policy_pack
        target = pack / relative
        original = target.read_bytes()
        try:
            target.write_text(original.decode("utf-8") + addition, encoding="utf-8")
            return subprocess.run(
                [sys.executable, str(pack / "lib/skills/business_confirmation_policy.py"), str(pack), "all"],
                cwd=pack.parent, text=True, capture_output=True, check=False, timeout=30,
            )
        finally:
            target.write_bytes(original)

    def test_business_confirmation_validator_rejects_routine_extra_default_stages(self) -> None:
        mutations = (
            "The PM must obtain Baseline Proceed from the user.",
            "The PM must obtain IA Proceed from the user.",
            "The PM must obtain Plan Proceed from the user.",
            "The PM must obtain document approval from the user.",
            "The PM must obtain contract approval from the user.",
            "The PM must obtain plan approval from the user.",
            "The PM must obtain HTML preview approval from the user.",
            "The PM must obtain build approval from the user.",
            "The PM must obtain QA approval from the user.",
            "The PM must obtain rework approval from the user.",
            "The PM must obtain closeout approval from the user.",
            "The PM must obtain release approval before development.",
            "All Full requests must obtain solution approval.",
            "UI-Conformance tasks have no business confirmation after `requirements_approved`.",
        )
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                result = self.validate_policy("\n" + mutation + "\n")
                self.assertEqual(
                    1,
                    result.returncode,
                    f"mutation accepted: {mutation}\n{result.stdout}{result.stderr}",
                )
                self.assertIn("[ERROR]", result.stderr)

    def test_policy_declares_one_owner_and_preserves_each_condition(self) -> None:
        # 直接修改实际随包文档的候选文本，区分丢失条件、重复政策和断开的来源引用。
        owner = Path("product/WORKFLOW.md")
        body = (PACK / owner).read_text(encoding="utf-8")
        for current, invalid in (
            ("current_goal_and_scope", "every_request_requires_another_answer"),
            ("material_solution_decision", "all_full_requests"),
            ("selected_required_prototype", "every_ui_task"),
            ("additional_gates: exceptional", "additional_gates: exceptional\n  release_approved: always"),
            ("### Business confirmation policy", "### Other decisions"),
        ):
            with self.subTest(current=current):
                self.assertIn(current, body)
                errors = validate_business_confirmation_texts([(owner, body.replace(current, invalid, 1))])
                self.assertTrue(any("invalid canonical" in error for error in errors), errors)
        for name in ("AGENT_SCHEMA.md", "GLOBAL_CONSTRAINTS.md"):
            consumer = Path("product") / name
            original = (PACK / consumer).read_text(encoding="utf-8")
            linked = [(owner, body), (consumer, original)]
            with self.subTest(consumer=name):
                self.assertEqual([], validate_business_confirmation_texts(linked))
                duplicate = original + "\n```yaml\nbusiness_confirmation_policy:\n  default_gates: []\n```"
                errors = validate_business_confirmation_texts([(owner, body), (consumer, duplicate)])
                self.assertTrue(any("duplicate business confirmation" in error for error in errors), errors)
                broken = original.replace("(WORKFLOW.md#business-confirmation-policy)", "(WORKFLOW.md#retired)")
                errors = validate_business_confirmation_texts([(owner, body), (consumer, broken)])
                self.assertTrue(any("missing canonical" in error for error in errors), errors)

    def test_solution_prose_distinguishes_material_decisions_from_routine_approval(self) -> None:
        # 同一句的实质方案属于常规适用门；只有统一签字却没有适用条件时仍应失败。
        owner = Path("product/WORKFLOW.md")
        workflow = (PACK / owner).read_text(encoding="utf-8")
        bounded = "The PM must obtain solution approval for a material unresolved decision."
        for addition, accepted in (
            (bounded, True),
            ("The PM must obtain solution approval before every task.", False),
            (bounded + " The PM must obtain solution approval before every task.", False),
        ):
            with self.subTest(addition=addition):
                errors = validate_business_confirmation_texts([(owner, workflow + "\n" + addition)])
                self.assertEqual(accepted, not errors, errors)

    def test_business_confirmation_policy_rejects_invalid_gate_scope(self) -> None:
        invalid_gate_blocks = (
            'gates: [""]',
            "gates: [42]",
            "gates:\n  - visual_approved:\n      page: checkout",
            'gates: ["platform_security_prompt:anything"]',
            'gates: ["architecture-decision:scope"]',
            'gates: ["solution_approved"]',
            'gates: ["solution_approved:retry-policy@deadbeef"]',
        )
        for gate_block in invalid_gate_blocks:
            with self.subTest(gate_block=gate_block):
                result = self.validate_policy(f"\n\n```yaml\n{gate_block}\n```\n")
                self.assertEqual(
                    1,
                    result.returncode,
                    f"invalid gate accepted: {gate_block}\n{result.stdout}{result.stderr}",
                )
                self.assertIn("[ERROR]", result.stderr)

    def test_business_confirmation_policy_accepts_supported_gates_and_block_lists(self) -> None:
        result = self.validate_policy(
            """

```yaml
gates:
  - platform_security_prompt
  - "visual_approved:checkout@sha256-deadbeef"
  - "solution_approved:retry-policy@c79b0544fe2e5695baa7af57ebb741c50c4b1d283e3bd0cdab41b686af923591"
  - external-review
additional_business_confirmation:
  name: external-review
  reason: Explicit user request for a separate external review.
  decision_scope: Choose the external review window.
  options:
    - morning
    - afternoon
  evidence:
    - docs/plans/review-windows.md
  resume_condition: The user selects one named option.
```
"""
        )
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_business_confirmation_policy_ignores_negated_confirmation_prose(self) -> None:
        def validate(sentence: str) -> subprocess.CompletedProcess[str]:
            return self.validate_policy(f"\n{sentence}\n")

        for sentence in (
            "QA approval is not required; QA is an automatic evidence state.",
            "The PM must not request QA approval.",
        ):
            with self.subTest(sentence=sentence):
                result = validate(sentence)
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)

        positive = validate("The PM must request QA approval.")
        self.assertEqual(1, positive.returncode, positive.stdout + positive.stderr)
        self.assertIn("[ERROR]", positive.stderr)

    def test_business_confirmation_policy_allows_a_reasoned_task_scoped_exception(self) -> None:
        result = self.validate_policy(
            """

The PM must obtain external review approval for the user-requested handoff.

```yaml
gates: [external-review]
additional_business_confirmation:
  name: external-review
  reason: Explicit user request for a separate external review.
  decision_scope: Select the external review window.
  options: [morning, afternoon]
  evidence: [docs/plans/review-windows.md]
  resume_condition: The user selects one named option.
```
"""
        )
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

        policy_sources = "\n".join(
            read_contract(PACK / relative)
            for relative in ("product/WORKFLOW.md", "product/AGENT_SCHEMA.md")
        )
        for field in (
            "additional_business_confirmation:",
            "name:",
            "reason:",
            "decision_scope:",
            "options:",
            "evidence:",
            "resume_condition:",
        ):
            self.assertIn(field, policy_sources)

    def test_business_confirmation_policy_rejects_an_unstructured_extra_gate(self) -> None:
        result = self.validate_policy("\nThe PM must obtain architecture approval before implementation.\n")

        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertIn("unstructured additional business confirmation", result.stderr)

    def test_business_confirmation_policy_rejects_common_unstructured_gate_phrasings(self) -> None:
        mutations = (
            "Architecture approval is required before implementation.",
            "The user must approve the architecture before implementation.",
            "Do not proceed until the user approves the architecture.",
            "Architecture approval must be obtained before implementation.",
            "Proceed only after the user approves the architecture.",
            "Implementation is blocked pending architecture approval.",
            "The PM cannot continue without architecture approval.",
        )
        for relative in ("product/WORKFLOW.md", "product/GLOBAL_CONSTRAINTS.md"):
            for mutation in mutations:
                with self.subTest(relative=relative, mutation=mutation):
                    result = self.validate_policy("\n" + mutation + "\n", relative)
                    self.assertEqual(1, result.returncode, result.stdout + result.stderr)
                    self.assertIn(
                        "unstructured additional business confirmation",
                        result.stderr,
                    )

    def test_business_confirmation_policy_rejects_nonconcrete_or_unqualified_exception(self) -> None:
        records = (
            """additional_business_confirmation:
  name: architecture-decision
  reason: []
  decision_scope: []
  options: []
  evidence: []
  resume_condition: []""",
            """additional_business_confirmation:
  name: architecture-decision
  reason: The PM wants another checkpoint.
  decision_scope: Select the architecture.
  options: [in-place, side-by-side]
  evidence: [docs/plans/options.md]
  resume_condition: The user selects one named option.""",
        )
        for record in records:
            with self.subTest(record=record):
                result = self.validate_policy(
                    "\nArchitecture approval is required before implementation.\n\n"
                    + "```yaml\n"
                    + record
                    + "\n```\n"
                )
                self.assertEqual(1, result.returncode, result.stdout + result.stderr)
                self.assertIn("additional_business_confirmation", result.stderr)

    def test_business_confirmation_policy_validates_machine_gate_records_without_prose(self) -> None:
        result = self.validate_policy(
            """

```yaml
gates: [architecture-decision]
additional_business_confirmation:
  name: architecture-decision
  reason: Missing the remaining fields.
```
"""
        )
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertIn("incomplete additional_business_confirmation", result.stderr)

    def test_business_confirmation_policy_rejects_structural_gate_bypasses(self) -> None:
        mutations = (
            'gates: ["architecture-decision"]',
            'gates:\n  - "architecture-decision"',
            """additional_business_confirmation:
  name:
  reason:
  decision_scope:
  options:
  evidence:
  resume_condition:""",
            "gates: [external_architecture_approval]",
            """gates: [architecture-decision]
additional_business_confirmation:
  name: architecture-decision
  reason: This decision cannot safely be folded into an existing confirmation.
  decision_scope: Select architecture A.
  options: [a, b]
  evidence: [a.md]
  resume_condition: User selects one.
additional_business_confirmation:
  name: architecture-decision
  reason: This decision cannot safely be folded into an existing confirmation.
  decision_scope: Select architecture B.
  options: [c, d]
  evidence: [b.md]
  resume_condition: User selects one.""",
        )
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                result = self.validate_policy(
                    "\n```yaml\n"
                    + mutation
                    + "\n```\n"
                )
                self.assertEqual(1, result.returncode, result.stdout + result.stderr)
                self.assertIn("[ERROR]", result.stderr)

    def test_business_confirmation_policy_allows_architecture_clarification_without_a_gate(self) -> None:
        result = self.validate_policy("\nThe PM may ask an architecture question and present options as clarification.\n")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_business_confirmation_policy_rejects_an_incomplete_exception_record(self) -> None:
        result = self.validate_policy(
            """

The PM must obtain architecture approval before implementation.

```yaml
additional_business_confirmation:
  name: architecture-decision
  reason: Migration boundary is unresolved.
```
"""
        )

        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertIn("incomplete additional_business_confirmation", result.stderr)
