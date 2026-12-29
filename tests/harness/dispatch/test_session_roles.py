"""Source-only named and injected launch contracts using isolated preference roots."""
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from lib.harness.dispatch import session_roles as roles, session_skills
from lib.harness.task_graph.model import TaskGraphError
from lib.skills import reference_selection
from lib.skills.role_skills import IMPLEMENTER_ROLES, ROLE_SKILLS
from native_config.preference_contract import empty_document, preference_path


class SessionRolesTest(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = home / "project"
        self.root.mkdir()
        self.enterContext(patch.dict(os.environ, CODEX_HOME=str(home / ".codex"),
                                     CLAUDE_CONFIG_DIR=str(home / ".claude")))

    def preferences(self, host, **options):
        path = preference_path(host)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(dict(empty_document(host), **options)))
        return path

    def test_review_surfaces_select_independent_skills_on_both_hosts(self):
        task = dict(role="xy-web", audit_surfaces=["code", "ui", "accessibility"],
                    qa_supplemental_skills=["xy-ui-design"], qa_skill_triggers=["web"])
        for host in ("codex", "claude"):
            review = roles.resolve(self.root, host + ":pm", task, "reviewer")
            self.assertEqual(dict(default=["xy-qa-review"], required=["xy-code-standards", "xy-ui-design"],
                                  conditional=["xy-web-guidance"], supplemental=[]), review["skill_groups"])
            design = roles.resolve(self.root, host + ":pm", dict(task, audit_surfaces=["design-standards"]),
                                   "reviewer")
            self.assertEqual(["xy-ui-design"], design["skill_groups"]["required"])
        self.assertNotIn("qa_required_skills", task)

    def test_seven_roles_use_exact_skill_sets_and_complete_instructions(self):
        for host in ("codex", "claude"):
            for role in ROLE_SKILLS:
                task = dict(role=role, paths=["app.html"])
                if role == "xy-uiux":
                    task["ui"] = "prototype_first"
                kind = "reviewer" if role == "xy-qa" else "writer"
                profile = roles.resolve(self.root, host + ":pm", task, kind)
                self.assertEqual(role, profile["role"])
                self.assertEqual(role if host == "codex" else "xy-workflow:" + role, profile["selector"])
                expected = list(ROLE_SKILLS[role])
                if role == "xy-uiux":
                    expected.append("xy-prototype-verify")
                self.assertEqual(expected, profile["skills"])
                self.assertIsNone(profile["model"])
                self.assertIsNone(profile["effort"])
                text = roles.instructions(profile)
                self.assertEqual((roles.PACKAGE / "roles" / (role + ".md")).read_text(), text["role_text"])
                self.assertEqual(profile["skills"], [Path(path).parent.name for path in text["skill_files"]])
                profile["skills"].clear()
                with self.assertRaises(TaskGraphError):
                    roles.instructions(profile)
        self.assertEqual(5, len(IMPLEMENTER_ROLES))

    def test_codex_navigation_uses_current_source_and_keeps_original_path(self):
        from lib.runtime.safe_text import read_file
        normal = reference_selection._reference_ranges("codex", None, True, package=roles.PACKAGE)
        for name in ("rules.md", "verification-scope.md", "pm-integration.md", "inputs.md",
                     "implementation-acceptance.md", "closeout.md"):
            self.assertIn(name + " ", normal)
        self.assertNotIn("inputs.md", reference_selection._reference_ranges("codex", None, False, package=roles.PACKAGE))
        path = roles.PACKAGE / "platforms/codex/references/pm-integration.md"
        method = next(row for row in normal.splitlines() if row.startswith(str(path) + " "))
        first, last = map(int, method.removeprefix(str(path) + " ").split()[0].split("-"))
        section = "\n".join(path.read_text().splitlines()[first - 1:last])
        self.assertEqual("Native review method", section.splitlines()[0].lstrip("# "))
        fixture = (b"```\n## Native review method\n```\n## Native review method\n"
                   b"body\n### child\ndetails\n## next\nother")
        for body, expected in ((fixture, "4-7"), (b"\n" + fixture, "5-8"),
                               (fixture + b"\n## Native review method\n", None), (None, None)):
            with patch.object(reference_selection, "read_file", side_effect=lambda p: body if p == path else read_file(p)):
                rows = reference_selection._reference_ranges("codex", None, True, package=roles.PACKAGE).splitlines()
            self.assertEqual([r for r in rows if r.startswith(str(path))],
                             [f"{path} {expected} Native review method"] if expected else [str(path)])

    def test_review_reference_coordinates_cover_current_originals_on_both_hosts(self):
        from lib.documents.validate_project_docs import STANDARD_RULE_RE

        for host in ("codex", "claude"):
            rows = reference_selection._reference_ranges(host, None, True, package=roles.PACKAGE).splitlines()
            for (relative, _), row in zip(reference_selection._ordinary_references(host, None, True), rows, strict=True):
                with self.subTest(host=host, reference=relative.name):
                    path = roles.PACKAGE / relative
                    prefix = str(path) + " "
                    self.assertTrue(row.startswith(prefix))
                    lines = path.read_text().splitlines()
                    covered = []
                    for section in row.removeprefix(prefix).split(" | "):
                        position, title = section.split(" ", 1)
                        first, last = map(int, position.split("+" if host == "claude" else "-"))
                        if host == "claude":
                            last += first - 1
                        original = lines[first - 1:last]
                        self.assertEqual(last - first + 1, len(original))
                        self.assertTrue(title.startswith(original[0].lstrip("# ")), section)
                        for rule, _ in STANDARD_RULE_RE.findall("\n".join(original)):
                            if relative.name == "rules.md":
                                self.assertIn(rule, title)
                        covered.extend(original)
                    if relative.name == "pm-integration.md":
                        self.assertEqual(covered[0].lstrip("# "), "Native review method")
                        self.assertNotIn("### Verify the installed executable source", covered)
                    else:
                        self.assertEqual(covered, lines)

    def test_claude_reference_coordinates_follow_bound_package_or_keep_only_read_path(self):
        package = self.root / "retained package"
        path = package / "platforms/claude/references/pm-integration.md"
        path.parent.mkdir(parents=True)
        fixture = "### Native review method\r\nbody\r\n#### nested\r\ndetails"
        for body, expected in ((fixture, " 1+4 Native review method"),
                               ("other\n" + fixture, " 2+4 Native review method"),
                               (fixture + "\n" + fixture, ""), (fixture.replace("\r\n", "\r"), ""), ("", "")):
            path.write_bytes(body.encode())
            rows = reference_selection._reference_ranges("claude", None, True, package=package).splitlines()
            self.assertIn(str(path) + expected, rows)
            self.assertTrue(all(row.startswith(str(package)) for row in rows))

    def test_qa_navigation_ignores_example_headings_and_drops_ambiguous_maps(self):
        package = self.root / "bound"
        path = package / "platforms/shared/skills/xy-workflow/references/closeout.md"
        path.parent.mkdir(parents=True)
        body = "Context\n## Session closeout\n- Example\n\n  ```md\n  ## Hidden\n  ```\n## More\nBody"
        for host, label, coordinates in (("codex", str(path), "1-1 Preamble | 2-7 Session closeout | 8-9 More"),
                                          ("claude", str(path), "1+1 Preamble | 2+6 Session closeout | 8+2 More")):
            with self.subTest(host=host):
                path.write_text(body)
                rows = reference_selection._reference_ranges(host, None, True, package=package).splitlines()
                self.assertIn(label + " " + coordinates, rows)
                path.write_text(body + "\n## More")
                rows = reference_selection._reference_ranges(host, None, True, package=package).splitlines()
                self.assertEqual([row for row in rows if row.startswith(label)],
                                 [label])

    def test_handoff_keeps_actual_role_and_selected_sources_without_a_reply_protocol(self):
        for host in ("codex", "claude"):
            for mode in ("named", "injected"):
                for role in ROLE_SKILLS:
                    with self.subTest(host=host, mode=mode, role=role):
                        kind = "reviewer" if role == "xy-qa" else "writer"
                        task = {"role": role}
                        if role == "xy-uiux":
                            task["ui"] = "prototype_first"
                        profile = roles.resolve(self.root, host + ":pm", task, kind, mode)
                        message, (role_text, files) = roles.activation_bundle(profile, "current")
                        self.assertEqual((roles.PACKAGE / f"roles/{role}.md").read_text(), role_text)
                        self.assertIn(role_text, message)
                        self.assertIn("isolated workspace", message)
                        self.assertIn(str(roles.PACKAGE / session_skills.policy(False)), message)
                        self.assertIn(str(roles.PACKAGE / session_skills.builtin_path("{name}", False)), message)
                        self.assertIn(str(roles.PACKAGE / "plugins/selected-skills/{name}/SKILL.md"), message)
                        for path, text in files:
                            self.assertEqual(Path(path).read_text(), text)
                            self.assertNotIn(text, message)
                            self.assertIn(path, message)
                        for protocol in ("SKILL_EVIDENCE", "DELIVERED current", "PASS current", "functions.exec",
                                         "Read(file_path=", "each successful read", "in its own tool call"):
                            self.assertNotIn(protocol, message)

    def test_codex_launch_accepts_only_an_isolated_fork_field_and_preserves_preferences(self):
        self.preferences("codex", defaults=dict(model="local", effort="high"))
        for mode in ("named", "injected"):
            task = dict(role="xy-backend")
            profile = roles.resolve(self.root, "codex:pm", task, "writer", mode)
            binding = dict(profile=profile, kind="writer")
            args = profile["native_arguments"]
            roles.check_options(profile, set(args) | {"fork_context"}, dict(isolated_workspace=True))
            self.assertEqual("none", args["fork_turns"])
            self.assertNotIn("fork_context", args)
            fields = (set(args) - {"fork_turns"}) | {"fork_context"}
            roles.check_options(profile, fields, dict(isolated_workspace=True))
            roles.verify_profile(self.root, "codex:pm", task, binding)
            self.assertIs(args["fork_context"], False)
            self.assertNotIn("fork_turns", args)
            for change in (dict(fork_context=True), dict(fork_context=0), dict(fork_context=None),
                           dict(fork_turns="none"), dict(model="other"), dict(reasoning_effort="low")):
                with self.subTest(mode=mode, change=change), patch.dict(args, change), self.assertRaises(TaskGraphError):
                    roles.verify_profile(self.root, "codex:pm", task, binding)
            del args["fork_context"]
            with self.assertRaises(TaskGraphError):
                roles.verify_profile(self.root, "codex:pm", task, binding)

    def test_all_professional_preferences_require_native_effort_support(self):
        for host in ("codex", "claude"):
            selectors = {role: role if host == "codex" else "xy-workflow:" + role for role in ROLE_SKILLS}
            self.preferences(host, agents={name: dict(model="sonnet", effort="high")
                                           for name in selectors.values()})
            key = "reasoning_effort" if host == "codex" else "effort"
            for role in ROLE_SKILLS:
                kind = "reviewer" if role == "xy-qa" else "writer"
                for mode in ("named", "injected"):
                    task = dict(role=role, paths=["app.html"])
                    if role == "xy-uiux":
                        task["ui"] = "prototype_first"
                    profile = roles.resolve(self.root, host + ":pm", task, kind, mode)
                    args = profile["native_arguments"]
                    self.assertEqual(("sonnet", "high"), (args["model"], args[key]))
                    options = dict(isolated_workspace=True, claude_version="2.1.332")
                    roles.check_options(profile, set(args), options)
                    with self.assertRaises(TaskGraphError):
                        roles.check_options(profile, set(args) - {key}, options)

    def test_injected_uses_role_preferences_and_content_without_native_role_selection(self):
        for host in ("codex", "claude"):
            selector = "xy-apple" if host == "codex" else "xy-workflow:xy-apple"
            self.preferences(host, agents={selector: dict(model="sonnet", effort="high")})
            for mode in ("named", "injected"):
                profile = roles.resolve(self.root, host + ":pm", {"role": "xy-apple"}, "writer", mode)
                self.assertEqual(mode, profile["mode"])
                self.assertEqual(selector, profile["selector"])
                expected = dict(model="sonnet")
                if host == "codex":
                    expected.update(reasoning_effort="high", fork_turns="none")
                    if mode == "named":
                        expected["agent_type"] = selector
                else:
                    expected.update(effort="high", subagent_type=selector if mode == "named" else "general-purpose")
                self.assertEqual(expected, profile["native_arguments"])
                activation = roles.activation(profile, "xy-round-1")
                self.assertIn(mode, activation)
                self.assertIn("xy-round-1", activation)
                self.assertEqual(activation, roles.activation(profile, "xy-round-1"))
                self.assertNotEqual(activation, roles.activation(profile, "xy-round-2"))
                self.assertIn((roles.PACKAGE / "roles/xy-apple.md").read_text(), activation)
                for path in roles.instructions(profile)["skill_files"]:
                    self.assertNotIn(Path(path).read_text(), activation)
                    self.assertEqual(1, activation.count(path))

    def test_injected_qa_uses_active_originals_and_rejects_invalid_options(self):
        with self.assertRaises(TaskGraphError):
            roles.resolve(self.root, "codex:pm", {}, "reviewer", "silent")
        profile = roles.resolve(self.root, "claude:pm", {}, "reviewer", "injected")
        self.assertIn("Read-only review", roles.activation(profile, "xy-ready"))
        with self.assertRaises(TaskGraphError):
            roles.activation(profile, "bad\nmarker")
        profile["resources"] = {"roles/xy-qa.md": "a" * 64}
        profile["definition_sha256"] = "b" * 64
        roles.verify_profile(self.root, "claude:pm", {}, dict(profile=profile, kind="reviewer"))
        self.assertIn((roles.PACKAGE / "roles/xy-qa.md").read_text(), roles.activation(profile, "current"))
        profile["native_arguments"]["fork_context"] = False
        with self.assertRaises(TaskGraphError):
            roles.verify_profile(self.root, "claude:pm", {}, dict(profile=profile, kind="reviewer"))

    def test_discovery_and_explicit_constraints(self):
        task = {"paths": ["src/orders.py"]}
        with self.assertRaises(TaskGraphError):
            roles.resolve(self.root, "codex:pm", task, "writer")
        (self.root / "pyproject.toml").write_text('[project]\nname = "orders"\nversion = "1.0"\n')
        self.assertEqual("xy-backend", roles.resolve(self.root, "codex:pm", task, "writer")["role"])
        for role in ("xy-qa", "default", "guest", "xy-uiux"):
            with self.assertRaises(TaskGraphError):
                roles.resolve(self.root, "codex:pm", dict(task, role=role), "writer")
        with self.assertRaises(TaskGraphError):
            roles.resolve(self.root, "codex:pm", dict(task, role="xy-web", ui="prototype_only"), "writer")
        self.assertEqual("xy-qa", roles.resolve(self.root, "codex:pm", dict(task, role="xy-web"), "reviewer")["role"])

    def test_configured_options_cannot_be_dropped(self):
        path = self.preferences("codex", defaults=dict(model="first", effort="medium"),
                                projects={str(self.root): dict(defaults={}, agents={"xy-web": dict(model="second")})})
        profile = roles.resolve(self.root, "codex:pm", {"role": "xy-web"}, "writer")
        self.assertEqual(dict(agent_type="xy-web", fork_turns="none", model="second",
                              reasoning_effort="medium"), profile["native_arguments"])
        with self.assertRaises(TaskGraphError):
            roles.check_options(profile, {"model"}, dict(isolated_workspace=True))
        roles.check_options(profile, {"agent_type", "fork_turns", "model", "reasoning_effort"},
                            dict(isolated_workspace=True))
        path.write_text("broken")
        with self.assertRaises(TaskGraphError):
            roles.resolve(self.root, "codex:pm", {"role": "xy-web"}, "writer")

    def test_production_ui_requires_design_without_changing_non_ui_defaults(self):
        for host in ("codex", "claude"):
            for role in IMPLEMENTER_ROLES:
                for ui in ("direct", "accepted_prototype", "none"):
                    profile = roles.resolve(self.root, host + ":pm", dict(role=role, ui=ui), "writer")
                    self.assertEqual(list(ROLE_SKILLS[role]), profile["skill_groups"]["default"])
                    self.assertEqual(ui != "none", "xy-ui-design" in profile["skill_groups"]["conditional"])

    def test_named_model_and_effort_overrides_cannot_replace_explicit_choices(self):
        definition = dict(model="custom", model_reasoning_effort="high")
        for args in ({}, dict(model="custom"), dict(reasoning_effort="high")):
            roles._check_overrides(definition, args)
        for args in (dict(model="other"), dict(reasoning_effort="low")):
            with self.assertRaisesRegex(TaskGraphError, "role conflicts"):
                roles._check_overrides(definition, args)

    def test_missing_definition_is_optional_but_ambiguous_roles_are_not(self):
        directory = Path(os.environ["CODEX_HOME"])
        args = (self.root, "xy-web", directory, "unused")
        self.assertIsNone(roles._codex_definition(*args, package=roles.PACKAGE, optional=True))
        with self.assertRaisesRegex(TaskGraphError, "missing named"):
            roles._codex_definition(*args, package=roles.PACKAGE)
        directory.mkdir()
        (directory / "config.toml").write_text("[agents.xy-web]")
        with self.assertRaisesRegex(TaskGraphError, "conflicting"):
            roles._codex_definition(*args, package=roles.PACKAGE, optional=True)

    def test_invalid_optional_preferences_do_not_replace_role_or_rewrite_settings(self):
        for host in ("codex", "claude"):
            path = self.preferences(host)
            path.write_text("broken")
            profile = roles.resolve(self.root, host + ":pm", {}, "reviewer", automatic=True)
            self.assertEqual("xy-qa", profile["role"])
            self.assertEqual(["effort", "model"], profile["host_defaults"])
            roles.verify_profile(self.root, host + ":pm", {}, dict(profile=profile, kind="reviewer"))
            self.assertEqual("broken", path.read_text())
            with self.assertRaises(TaskGraphError):
                roles.resolve(self.root, host + ":pm", {}, "reviewer")

    def test_oversized_json_integer_keeps_optional_host_defaults_and_strict_failure(self):
        for host in ("codex", "claude"):
            path = self.preferences(host)
            original = '{"schema_version":' + '1' * 5000 + '}'
            path.write_text(original)
            args = (self.root, host + ":pm", {}, "reviewer")
            profile = roles.resolve(*args, automatic=True)
            self.assertEqual(["effort", "model"], profile["host_defaults"])
            with self.assertRaises(TaskGraphError):
                roles.resolve(*args)
            self.assertEqual(original, path.read_text())

    def test_claude_qualified_preference_and_client_capability(self):
        self.preferences("claude", agents={"xy-workflow:xy-qa": dict(model="sonnet", effort="high")})
        profile = roles.resolve(self.root, "claude:pm", {}, "reviewer")
        self.assertEqual(dict(subagent_type="xy-workflow:xy-qa", model="sonnet", effort="high"),
                         profile["native_arguments"])
        fields = {"subagent_type", "model", "effort"}
        with self.assertRaises(TaskGraphError):
            roles.check_options(profile, fields, dict(isolated_workspace=True, claude_version="2.1.291"))
        roles.check_options(profile, fields, dict(isolated_workspace=True, claude_version="2.1.292"))
        roles.adapt_preferences(profile, fields, dict(claude_version="2.1.291"))
        self.assertEqual(dict(subagent_type="xy-workflow:xy-qa", model="sonnet"), profile["native_arguments"])
        roles.verify_profile(self.root, "claude:pm", {}, dict(profile=profile, kind="reviewer"))

    def test_injection_preserves_host_specific_creation_requirements(self):
        for host, required in (("codex", "fork_turns"), ("claude", "subagent_type")):
            with self.subTest(host=host):
                profile = roles.resolve(self.root, host + ":pm", {}, "reviewer", "injected")
                options = dict(isolated_workspace=True)
                roles.check_options(profile, {required}, options)
                with self.assertRaises(TaskGraphError):
                    roles.check_options(profile, {"cwd"}, options)
                with self.assertRaises(TaskGraphError):
                    roles.check_options(profile, {required}, {})

    def test_selection_uses_explicit_risks_and_separate_review_scope(self):
        task = dict(role="xy-apple", required_skills=["xy-code-standards", "xy-mobile-ui"],
                    skill_triggers=["swiftui", "mobile_ui", "browser"], supplemental_skills=["absent", "xy-mobile-ui"],
                    qa_skill_triggers=["web"], qa_required_skills=["xy-code-standards"], audit_surfaces=["accessibility"])
        writer = roles.resolve(self.root, "codex:pm", task, "writer", "injected")
        self.assertEqual(dict(default=["xy-code-standards", "xy-build-verify"], required=["xy-mobile-ui"],
                              conditional=["xy-apple-guidance", "xy-playwright"], supplemental=[]),
                         writer["skill_groups"])
        self.assertEqual(["absent"], writer["optional_unavailable"])
        policy = (roles.PACKAGE / session_skills.policy(False)).read_text()
        self.assertNotIn(policy, roles.activation(writer, "first"))
        self.assertIn(session_skills.policy(False), roles.activation(writer, "first"))
        self.assertNotIn("SKILL_EVIDENCE", roles.activation(writer, "first"))
        reviewer = roles.resolve(self.root, "claude:pm", task, "reviewer")
        self.assertEqual(["xy-qa-review", "xy-code-standards", "xy-ui-design", "xy-web-guidance"], reviewer["skills"])
        activation = roles.activation(reviewer, "second")
        self.assertNotIn("SKILL_EVIDENCE", activation)
        self.assertIn("accessibility", activation)
        for invalid in (dict(required_skills=["absent"]), dict(skill_commands={"absent": "check"})):
            with self.assertRaises(session_skills.MissingSkill) as error:
                roles.resolve(self.root, "codex:pm", dict(task, **invalid), "writer")
            self.assertEqual("absent", error.exception.skill_name)

    def test_single_and_joint_v2_reviewers_receive_results_contract(self):
        plain = dict(id="A", role="xy-backend", audit_surfaces=["standards-conformance"],
                     acceptance="检查结果", paths=["board"], commands=["cat board"])
        single = dict(plain, id="B", acceptance_version=2, acceptance_items=["检查结果"])
        joint = dict(plain, members=[dict(scope=plain), dict(scope=single)])
        for pm in ("claude:pm", "codex:pm"):
            def activation(task, role="reviewer"):
                return roles.activation(roles.resolve(self.root, pm, task, role), "second")

            self.assertNotIn("acceptance_results", activation(plain))
            self.assertNotIn("acceptance_results", activation(single, "writer"))
            for task in (single, joint, dict(single, audit_surfaces=[]), dict(plain, acceptance_items=["检查结果"])):
                prompt = activation(task)
                for text in ("acceptance_results", "task_id", "item (verbatim)", "verdict", "finding",
                             "run_index", "uncovered_reason", "UNCOVERED", "your own", "structured report"):
                    self.assertIn(text, prompt)
                self.assertNotIn("SKILL_EVIDENCE", prompt)
                self.assertNotIn("PASS second", prompt)

    def test_claude_shared_single_and_joint_qa_resolve_references_without_shell(self):
        def scope(name):
            return dict(id=name, role="xy-backend", paths=[name], commands=["/bin/cat -- " + name],
                        audit_surfaces=["standards-conformance"], acceptance_version=2,
                        acceptance_items=["verify " + name])

        single = scope("W")
        joint = dict(single, members=[dict(scope=single), dict(scope=scope("S"))],
                     commands=single["commands"] + scope("S")["commands"])
        paths = ["platforms/claude/references/pm-integration.md"]
        for skill, name in (("xy-code-standards", "rules"), ("xy-build-verify", "verification-scope"),
                            ("xy-qa-review", "inputs"), ("xy-qa-review", "implementation-acceptance"),
                            ("xy-workflow", "closeout")):
            paths.append(f"platforms/shared/skills/{skill}/references/{name}.md")
        packaged = {path.removeprefix("platforms/shared/") for path in paths}
        self.assertEqual(packaged, {str(path) for path, _ in reference_selection._ordinary_references("claude", "claude", True)})

        pm = "claude:pm"
        for task in (single, joint):
            with self.subTest(commands=task["commands"]):
                profile = roles.resolve(self.root, pm, task, "reviewer")
                prompt, _ = roles.activation_bundle(profile, "qa", shared_nonce="bound", host_permissions=True)
                self.assertIn("offset+limit", prompt)
                self.assertIn("Read-only review", prompt)
                self.assertIn("acceptance_results", prompt)
                for path in paths:
                    reference = str(roles.PACKAGE / path)
                    self.assertIn(reference, prompt)

    def test_shared_workspace_handoff_separates_edits_advice_and_review(self):
        for host in ("codex", "claude"):
            binding = dict(marker="task", workspace=str(self.root), shared_workspace=True)
            task = dict(role="xy-backend")
            profile = roles.resolve(self.root, host + ":pm", task, "writer")
            proposed, _ = roles.bound_activation_bundle(dict(binding, profile=profile))
            self.assertIn("Never write directly", proposed)
            binding["host_permissions"] = True
            editable, _ = roles.bound_activation_bundle(dict(binding, profile=profile))
            self.assertIn("Edit only approved task paths", editable)
            consultation = dict(task, solution_consultation=True, inputs=["src"], paths=[])
            for kind, spec in (("consultant", consultation), ("reviewer", task)):
                profile = roles.resolve(self.root, host + ":pm", spec, kind)
                message, _ = roles.bound_activation_bundle(dict(binding, profile=profile))
                self.assertIn(str(self.root), message)
                self.assertIn("Read-only", message)
                self.assertIn("Never delegate", message)
                self.assertNotIn("Edit only approved task paths", message)

    def test_reviewer_can_locate_inline_receipts_and_paged_originals(self):
        from lib.harness.dispatch import private_storage

        folder = self.root / "review"
        folder.mkdir(mode=0o700)
        receipt = folder / "writer.log"
        receipt.write_text("test result")
        originals = {str(receipt): sha256(receipt.read_bytes()).hexdigest()}
        standard = self.root / "rules.md"
        standard.write_text("Preserve existing work.")
        marker = "xy-" + "a" * 32
        scope = dict(role="xy-backend", audit_surfaces=["code"], acceptance_items=["检查结果"])
        changes = [{"task_id": "A", "files": {"board": None}}]
        sections = dict(scope=scope, review_changes=changes, review_runs=[dict(path=str(receipt))],
                        review_context=["原始记录" * 4000])
        reference = private_storage.store_review_handoff(folder, marker, sections, plan_folder=folder, indexed=True)
        for host in ("codex", "claude"):
            profile = roles.resolve(self.root, host + ":pm", scope, "reviewer")
            binding = dict(marker=marker, profile=profile, shared_workspace=True, review_adapter="project.yaml",
                           review_standards={str(standard): sha256(standard.read_bytes()).hexdigest()},
                           shared_review_files=originals)
            inline, _ = roles.bound_activation_bundle(dict(binding, review_changes=changes))
            for value in (str(receipt), str(standard), "project.yaml", "board", "acceptance_results"):
                self.assertIn(value, inline)
            paged, _ = roles.bound_activation_bundle(dict(binding, review_handoff=reference))
            for value in (reference["index_path"], reference["path"], "on-demand", "acceptance_results"):
                self.assertIn(value, paged)
            self.assertNotIn("原始记录", paged)
            manifest = json.loads(Path(reference["path"]).read_text())
            section = next(row for row in manifest["sections"] if row["field"] == "review_context")
            self.assertGreater(len(section["pages"]), 1)
            complete = "".join(Path(page["path"]).read_text().replace("\n", "") for page in section["pages"])
            self.assertEqual(sections["review_context"], json.loads(complete))

    def test_external_source_requires_exact_file_and_name(self):
        path = self.root / "skill root" / "xy-mobile-ui" / "SKILL.md"
        path.parent.mkdir(parents=True)
        body = "---\nname: xy-mobile-ui\n---\nLocal UI guidance.\n"
        path.write_text(body)
        name = "external-xy-mobile-ui"
        spec = dict(path=str(path), sha256=sha256(path.read_bytes()).hexdigest())
        task = dict(role="xy-web", skill_sources={name: spec}, required_skills=["xy-mobile-ui"])
        writer = roles.resolve(self.root, "codex:pm", task, "writer")
        activation = roles.activation(writer, "unselected")
        self.assertIn(str(path), activation)
        self.assertIn(name, activation)
        self.assertNotIn(body, activation)
        task["supplemental_skills"] = [name]
        profile = roles.resolve(self.root, "codex:pm", task, "writer")
        self.assertEqual("builtin", profile["skill_sources"]["xy-mobile-ui"])
        self.assertEqual("external", profile["skill_sources"][name])
        self.assertNotIn(body, roles.activation(profile, "ok"))
        path.write_text(body + "drift")
        with self.assertRaises(TaskGraphError):
            roles.activation(profile, "changed")
        self.assertEqual([name], roles.resolve(self.root, "codex:pm", task, "writer")["optional_unavailable"])
        task["required_skills"] = [name]
        target = self.root / "target"
        target.write_text(body)
        path.unlink()
        path.symlink_to(target)
        with self.assertRaises(session_skills.MissingSkill):
            roles.resolve(self.root, "codex:pm", task, "writer")
        path.unlink()
        for invalid in ("not a Skill", "---\nname: mismatch\n---\nbody", "---\nname: xy-mobile-ui\n---\n"):
            path.write_text(invalid)
            spec["sha256"] = sha256(path.read_bytes()).hexdigest()
            with self.assertRaises(session_skills.MissingSkill):
                roles.resolve(self.root, "codex:pm", task, "writer")

    def test_visual_assessment_binds_design_on_both_hosts(self):
        task = dict(goal="现在的客户端的 UI风格和设计还是不够细腻, 尤其是细节, 需要进一步优化, 需要你评估提出优化方案",
                    solution_consultation=True, surface_kind="design_ui", inputs=["src"], paths=[],
                    skill_triggers=["design"])
        self.assertEqual("xy-uiux", roles.writer_role(self.root, task))
        for host, selector in (("claude", "subagent_type"), ("codex", "agent_type")):
            with self.subTest(host=host):
                profile = roles.resolve(self.root, host + ":pm", task, "consultant")
                self.assertEqual("xy-uiux" if host == "codex" else "xy-workflow:xy-uiux",
                                 profile["native_arguments"][selector])
                self.assertEqual(["xy-ui-design", "xy-impeccable"], profile["skills"])
                self.assertIn("observed rendering", roles.activation(profile, "assessment"))

    def test_read_only_consultation_is_not_a_writer_or_reviewer(self):
        base = dict(solution_consultation=True, paths=[], inputs=["src"], commands=[])
        for role in IMPLEMENTER_ROLES | {"xy-uiux"}:
            task = dict(base, role=role)
            self.assertEqual(role, roles.writer_role(self.root, task))
            for host, mode in (("claude", "named"), ("codex", "injected")):
                profile = roles.resolve(self.root, host + ":pm", task, "consultant", mode)
                text = roles.activation(profile, "consult")
                self.assertIn("Read-only solution consultation", text)
                self.assertNotIn("CONSULTED", text)
                self.assertIn("facts, options, tradeoffs", text)
                self.assertIn('["src"]', text)
                self.assertNotIn("xy-prototype-verify", profile["skills"])
            for kind in ("writer", "reviewer"):
                with self.assertRaises(TaskGraphError):
                    roles.resolve(self.root, "codex:pm", task, kind)
        for change in (dict(role="xy-qa"), dict(paths=["src"]), dict(inputs=["."]), dict(inputs=[]),
                       dict(ui="direct"), dict(workflow_level="Light"), dict(skill_triggers=["prototype"]),
                       dict(commands=["check"]), dict(task_type="writer"), dict(standards_exceptions=[]),
                       dict(solution_decisions=[]), dict(surface_kind="production_ui")):
            task = dict(dict(base, role="xy-backend"), **change)
            with self.assertRaises(TaskGraphError):
                roles.resolve(self.root, "codex:pm", task, "consultant")

    def test_skill_boundaries(self):
        for fields in (dict(required_skills=["../outside"]), dict(qa_skill_triggers=["unsupported"]),
                       dict(skill_commands={"not-selected": "check"}), dict(required_skills="single"),
                       dict(skill_sources={"xy-mobile-ui": dict(path="/xy-mobile-ui/SKILL.md", sha256="a"*64)}),
                       dict(skill_sources={"custom": dict(path="/../custom/SKILL.md", sha256="a"*64)}),
                       *(dict(required_skills=[name]) for name in session_skills.PM_ONLY)):
            with self.subTest(fields=fields), self.assertRaises(TaskGraphError):
                session_skills.validate(dict(role="xy-web", **fields))
