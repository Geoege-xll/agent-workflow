"""Source-only named and injected launch contracts using isolated preference roots."""
from hashlib import sha256
import json
import os
import shlex
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from lib.harness.dispatch import session_roles as roles, session_skills
from lib.harness.task_graph.model import TaskGraphError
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

    def test_codex_ordinary_navigation_uses_current_source_and_fails_closed(self):
        from lib.runtime.safe_text import read_file
        normal = roles._codex_reference_ranges(None, True)
        for name in ("rules.md", "verification-scope.md", "pm-integration.md", "inputs.md",
                     "implementation-acceptance.md", "closeout.md"):
            self.assertIn(name + " ", normal)
        self.assertNotIn("inputs.md", roles._codex_reference_ranges(None, False))
        path = roles.PACKAGE / "platforms/codex/references/pm-integration.md"
        method = next(row for row in normal.splitlines() if row.startswith("pm-integration.md "))
        first, last = map(int, method.split()[1].split("-"))
        section = "\n".join(path.read_text().splitlines()[first - 1:last])
        for item in ("requesting-code-review/code-reviewer.md", "review_method", "skills_used",
                     "approved external paths", "stay pending"):
            self.assertIn(item, section)
        fixture = (b"```\n## Native review method\n```\n## Native review method\n"
                   b"body\n### child\ndetails\n## next\nother")
        for body, expected in ((fixture, "4-7"), (b"\n" + fixture, "5-8"),
                               (fixture + b"\n## Native review method\n", None), (None, None)):
            with patch.object(roles, "read_file", side_effect=lambda p: body if p == path else read_file(p)):
                rows = roles._codex_reference_ranges(None, True).splitlines()
            self.assertEqual([r for r in rows if r.startswith("pm-integration.md ")],
                             [f"pm-integration.md {expected} Native review method"] if expected else [])

    def test_activation_projection_keeps_common_policy_and_verified_material(self):
        policy_path = session_skills.policy(False)
        policy = (roles.PACKAGE / policy_path).read_text()
        common = policy.split("## Recommended Web", 1)[0]
        authority = policy.split("## Authority and evidence", 1)[1]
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
                        self.assertEqual(host == "codex", "Budget both the combined output" in message)
                        self.assertEqual(host == "codex" and (role == "xy-qa" or "xy-code-standards" in profile["skills"]),
                                         "current package line ranges" in message)
                        self.assertIn("every selected or later supplemental Skill in full in its own tool call", message)
                        self.assertIn("Never batch or truncate Skill reads", message)
                        self.assertIn("complete every Skill read listed above in this turn", message)
                        self.assertIn("Reuse only current, inspected ordinary sections", message)
                        self.assertEqual(role == "xy-qa", "first locate headings" in message)
                        if role == "xy-qa":
                            self.assertIn("Read in full when required or unclear", message)
                            self.assertIn("Always inspect original receipts", message)
                        template = str(roles.PACKAGE / session_skills.builtin_path("{name}", False))
                        self.assertIn(template, message)
                        self.assertIn(str(roles.PACKAGE / "plugins/selected-skills/{name}/SKILL.md"), message)
                        self.assertIn("References do not count as Skill reads", message)
                        self.assertIn(common, message)
                        self.assertIn(authority, message)
                        self.assertIn(role_text, message)
                        self.assertIn("## Desktop verification" if role == "xy-desktop"
                                      else "- Desktop verification", message)
                        self.assertIn("## Design method selection" if role == "xy-uiux"
                                      else "- Design method selection", message)
                        self.assertNotIn(policy, message)
                        for path, text in files:
                            self.assertEqual(Path(path).read_text(), text)
                            self.assertNotIn(text, message)
                            self.assertIn(path, message)
                        profile["resources"][policy_path] = "0" * 64
                        with self.assertRaises(TaskGraphError):
                            roles.activation(profile, "current")

    def test_new_policy_content_is_not_silently_dropped(self):
        policy = (roles.PACKAGE / session_skills.policy(False)).read_text()
        extended = policy + "\n## Additional constraint\nAlways verify its dependencies."
        self.assertIn("Always verify its dependencies.", roles._selection_rules(extended, "xy-qa"))
        for changed in (policy.replace("## Design topic query", "## Renamed"), policy + policy):
            self.assertEqual(changed, roles._selection_rules(changed, "xy-apple"))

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
                    read = "cat -- " + shlex.quote(path) if host == "codex" else f"Read(file_path={path!r})"
                    self.assertIn(read, activation.splitlines())
                    self.assertNotIn(Path(path).read_text(), activation)
                    self.assertEqual(1, activation.count(path))

    def test_injected_qa_rejects_drift_and_unknown_mode(self):
        with self.assertRaises(TaskGraphError):
            roles.resolve(self.root, "codex:pm", {}, "reviewer", "silent")
        profile = roles.resolve(self.root, "claude:pm", {}, "reviewer", "injected")
        self.assertIn("Read-only review", roles.activation(profile, "xy-ready"))
        with self.assertRaises(TaskGraphError):
            roles.activation(profile, "bad\nmarker")
        for path in profile["resources"]:
            with patch.dict(profile["resources"], {path: "a" * 64}), self.assertRaises(TaskGraphError):
                roles.activation(profile, "xy-ready")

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

    def test_claude_qualified_preference_and_client_capability(self):
        self.preferences("claude", agents={"xy-workflow:xy-qa": dict(model="sonnet", effort="high")})
        profile = roles.resolve(self.root, "claude:pm", {}, "reviewer")
        self.assertEqual(dict(subagent_type="xy-workflow:xy-qa", model="sonnet", effort="high"),
                         profile["native_arguments"])
        fields = {"subagent_type", "model", "effort"}
        with self.assertRaises(TaskGraphError):
            roles.check_options(profile, fields, dict(isolated_workspace=True, claude_version="2.1.291"))
        roles.check_options(profile, fields, dict(isolated_workspace=True, claude_version="2.1.292"))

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
        self.assertEqual(["xy-qa-review", "xy-code-standards", "xy-web-guidance"], reviewer["skills"])
        activation = roles.activation(reviewer, "second")
        self.assertIn("SKILL_EVIDENCE {json}\nPASS second", activation)
        self.assertIn("accessibility", activation)
        for invalid in (dict(required_skills=["absent"]), dict(skill_commands={"absent": "check"})):
            with self.assertRaises(session_skills.MissingSkill) as error:
                roles.resolve(self.root, "codex:pm", dict(task, **invalid), "writer")
            self.assertEqual("absent", error.exception.skill_name)

    def test_external_source_requires_exact_file_and_name(self):
        path = self.root / "skill root" / "xy-mobile-ui" / "SKILL.md"
        path.parent.mkdir(parents=True)
        body = "---\nname: xy-mobile-ui\n---\nLocal UI guidance.\n"
        path.write_text(body)
        name = "external-xy-mobile-ui"
        spec = dict(path=str(path), sha256=sha256(path.read_bytes()).hexdigest())
        task = dict(role="xy-web", skill_sources={name: spec}, required_skills=["xy-mobile-ui"])
        writer = roles.resolve(self.root, "codex:pm", task, "writer")
        self.assertEqual((name, body, "external"), roles.supplemental_material(writer, path))
        activation = roles.activation(writer, "unselected")
        self.assertIn(str(path), activation)
        self.assertIn(name, activation)
        self.assertNotIn(body, activation)
        self.assertIsNone(roles.supplemental_material(writer, str(path.parent / ".." / path.parent.name / path.name)))
        task["supplemental_skills"] = [name]
        profile = roles.resolve(self.root, "codex:pm", task, "writer")
        self.assertEqual("builtin", profile["skill_sources"]["xy-mobile-ui"])
        self.assertEqual("external", profile["skill_sources"][name])
        self.assertNotIn(body, roles.activation(profile, "ok"))
        path.write_text(body + "drift")
        self.assertIsNone(roles.supplemental_material(writer, path))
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

    def test_read_only_consultation_is_not_a_writer_or_reviewer(self):
        base = dict(solution_consultation=True, paths=[], inputs=["src"], commands=[])
        for role in IMPLEMENTER_ROLES | {"xy-uiux"}:
            task = dict(base, role=role)
            self.assertEqual(role, roles.writer_role(self.root, task))
            for host, mode in (("claude", "named"), ("codex", "injected")):
                profile = roles.resolve(self.root, host + ":pm", task, "consultant", mode)
                text = roles.activation(profile, "consult")
                self.assertIn("Read-only solution consultation", text)
                self.assertIn("CONSULTED consult", text)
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
