"""Resolve a professional role independently of the host's native invocation mode."""
from hashlib import sha256
from pathlib import Path
import json
import re
import shlex
import tomllib

from lib.harness.dispatch import session_skills
from lib.harness.task_graph.fields import is_within, safe_relative_path, string_list
from lib.harness.task_graph.model import TaskGraphError
from lib.hosts.factory import packaged_host
from lib.project.project_discovery import discover_project
from lib.project.validate_project_config import validate_workspace
from lib.runtime.safe_text import read_file
from lib.skills.role_skills import IMPLEMENTER_ROLES, ROLE_SKILLS


PACKAGE = Path(__file__).resolve().parents[3]


def _require(condition, message):
    if not condition:
        raise TaskGraphError(message)


def _engineering(root, task):
    adapter = task.get("adapter", "project.yaml")
    _require(adapter in ("project.yaml", ".awf/project.yaml"), "invalid project adapter")
    body = read_file(root / adapter)
    overrides = None
    if body:
        errors = []
        overrides = validate_workspace(body.decode().splitlines(), errors)
        _require(not errors, ", ".join(errors))
    modules = discover_project(root, overrides).modules
    roles = set()
    for path in string_list(task["paths"], "paths"):
        path = safe_relative_path(path, "paths")
        matches = [m for m in modules if is_within(path, m.root)]
        if matches:
            roles.add(max(matches, key=lambda m: len(Path(m.root).parts)).primary_role)
        roles.update(m.primary_role for m in modules if is_within(m.root, path))
    _require(len(roles) == 1, "ambiguous or unknown implementation stack, split work or specify task.role")
    return roles.pop()


def writer_role(root, task):
    """Freeze a single named writer in the proposal before authorization."""
    try:
        return _role(root, task, "consultant" if task.get("solution_consultation") is True else "writer")
    except (OSError, TypeError, ValueError) as exc:
        raise TaskGraphError(f"cannot resolve writer role: {exc}") from exc


def _role(root, task, kind):
    if kind == "consultant":
        role = task.get("role")
        _require(task.get("solution_consultation") is True and isinstance(role, str)
                 and role in IMPLEMENTER_ROLES | {"xy-uiux"}
                 and task.get("paths") == [] and task.get("commands", []) == []
                 and task.get("workflow_level", "Full") == "Full" and task.get("task_type", "read_only") == "read_only"
                 and task.get("ui", "none") == "none" and not task.get("skill_commands")
                 and not {"design_mode", "prototype", "ui_change", "standards_exceptions", "solution_decisions"} & task.keys(),
                 "consultation requires a read-only Full engineering or design role")
        surface = "design_ui" if role == "xy-uiux" else "non_ui"
        _require(task.get("surface_kind", surface) == surface, "wrong consultation surface")
        inputs = string_list(task.get("inputs"), "inputs")
        _require(inputs and all(safe_relative_path(path, "inputs") != "." for path in inputs),
                 "scoped consultation inputs required")
        return role
    _require(kind in ("writer", "reviewer") and "solution_consultation" not in task, "invalid native role kind")
    if kind == "reviewer":
        return "xy-qa"
    design = task.get("design_mode")
    if design == "standards_only":
        from lib.documents.standard_paths import standard_domain
        from lib.documents.validate_project_docs import project_docs_layout
        adapter = task.get("adapter", "project.yaml")
        _require(adapter in ("project.yaml", ".awf/project.yaml")
                 and task.get("role", "xy-uiux") == "xy-uiux" and task.get("ui", "none") == "none"
                 and not task.get("prototype"), "design standards cannot authorize a prototype")
        _, layout = project_docs_layout(root, Path(adapter))
        paths = string_list(task.get("paths"), "paths")
        _require(paths and all(standard_domain(safe_relative_path(path, "paths"), layout["standards_root"])
                               == "design" and not (root / path).is_dir() for path in paths),
                 "only exact design-standard Markdown files are allowed")
        _require("prototype" not in task.get("skill_triggers", [])
                 and all("xy-prototype-verify" not in task.get(key, [])
                         for key in ("required_skills", "supplemental_skills")),
                 "standards-only tasks must not verify prototypes")
        return "xy-uiux"
    _require(design is None or (design == "prototype" and task.get("ui") in ("prototype_only", "prototype_first")),
             "inconsistent design mode")
    if task.get("ui") in ("prototype_only", "prototype_first"):
        _require(task.get("role", "xy-uiux") == "xy-uiux", "prototype writer must be xy-uiux")
        return "xy-uiux"
    selected = task["role"] if "role" in task else _engineering(root, task)
    _require(selected in IMPLEMENTER_ROLES, "named engineering writer required")
    return selected


def _check_shadow(directory, role, expected=None):
    config = read_file(directory / "config.toml")
    settings = tomllib.loads(config.decode()).get("agents", {}) if config else {}
    _require(isinstance(settings, dict) and role not in settings, "conflicting Codex agent settings")
    paths = [directory / entry["config_file"] for entry in settings.values()
             if isinstance(entry, dict) and entry.get("config_file")]
    agents = directory / "agents"
    _require(not directory.is_symlink() and not agents.is_symlink(), "unsafe native role path")
    if agents.exists():
        paths.extend(p for p in agents.iterdir() if p.suffix == ".toml" and p != expected)
    for path in paths:
        body = read_file(path)
        if body:
            _require(tomllib.loads(body.decode()).get("name") != role, "conflicting Codex role definition")


def _codex_definition(root, role, directory, template):
    for scope in (root, *root.parents):
        _check_shadow(scope / ".codex", role)
        if (scope / ".git").exists() or not any((p / ".git").exists() for p in scope.parents):
            break
    path = directory / "agents" / (role + ".toml")
    _check_shadow(directory, role, path)
    body = read_file(path)
    _require(body, "missing named Codex role definition")
    actual, expected = (tomllib.loads(text.decode()) for text in (body, read_file(PACKAGE / template)))
    _require(expected.get("name") == role and all(expected.get(k) and actual.get(k) == expected[k]
             for k in ("name", "description", "developer_instructions")), "Codex role definition mismatch")
    return sha256(body).hexdigest()


def resolve(root, pm, task, kind, mode="named"):
    """No model is forced when the preference contract delegates to the host."""
    host, sep, owner = pm.partition(":")
    _require(host in ("codex", "claude") and sep and owner, "native PM required")
    _require(mode in ("named", "injected"), "unknown native dispatch mode")
    try:
        role = _role(root, task, kind)
        packaged = packaged_host(PACKAGE)
        selection = session_skills.select(PACKAGE, packaged, host, task, role, kind)
        policy = session_skills.policy(packaged)
        source = f"roles/{role}.md"
        definition = None
        if packaged is None:
            from native_config.preference_contract import resolve_preferences
        else:
            from lib.harness.task_graph.records import decode
            native = (f"native-agent-templates/codex/{role}.toml" if host == "codex"
                      else f"agents/{role}.md")
            meta = decode(read_file(PACKAGE / "sources.json"))
            packaged_host(PACKAGE, expected=host, provenance=meta,
                          resources=(source, native, "plugins/dispatch_preferences.py",
                                     policy))
            _require(meta["plugin_name"] == "xy-workflow" and meta["projections"][native]["source"] == source,
                     "native role has no matching source")
            from plugins.dispatch_preferences import resolve_preferences, host_root
            if host == "codex" and mode == "named":
                definition = _codex_definition(root, role, host_root(host), native)
        for path in (source, policy):
            selection["resources"][path] = sha256(read_file(PACKAGE / path)).hexdigest()
        if kind == "consultant":
            _require("xy-prototype-verify" not in selection["skills"], "no prototype verification in consultation")
            selection["consultation_inputs"] = [safe_relative_path(path, "inputs") for path in task["inputs"]]
        if kind == "reviewer":
            selection["audit_surfaces"] = task.get("audit_surfaces", [])
        selector = role if host == "codex" else "xy-workflow:" + role
        resolved = resolve_preferences(host, selector, root)
        choices = resolved["preferences"]
        model, effort = choices.get("model"), choices.get("effort")
        # Per-role preferences follow the professional identity even on a generic child.
        if host == "codex":
            arguments = dict(fork_turns="none")
            if mode == "named":
                arguments["agent_type"] = selector
        else:
            arguments = dict(subagent_type=selector if mode == "named" else "general-purpose")
        if model and model != "inherit":
            arguments["model"] = model
        if effort:
            arguments["reasoning_effort" if host == "codex" else "effort"] = effort
        return dict(host=host, mode=mode, role=role, selector=selector, model=arguments.get("model"),
                    effort=effort, native_arguments=arguments, sources=resolved["sources"],
                    definition_sha256=definition, **selection)
    except session_skills.MissingSkill:
        raise
    except (OSError, ValueError, KeyError, TypeError, ImportError) as exc:
        raise TaskGraphError(f"cannot resolve professional role: {exc}") from exc


def check_options(profile, fields, data):
    """Use the same capabilities for mode selection, preflight and launch."""
    _require(data.get("isolated_workspace") is True, "host-enforced isolated workspace required before launch")
    if data.get("managed_worktree"):
        _require(data["managed_worktree"] is True and profile["host"] == "claude"
                 and "isolation" in fields and "cwd" not in fields,
                 "managed worktree requires Claude isolation without a separate cwd")
    if data.get("codex_resume"):
        _require(data["codex_resume"] is True and profile["host"] == "codex"
                 and "task_name" in fields and "cwd" not in fields,
                 "Codex CLI resume requires a native task name and inherited cwd")
    # Claude's generic child still needs subagent_type. Codex injection
    # omits agent_type but always requires fork_turns.
    options = profile["native_arguments"]
    _require(options.keys() <= fields, "native creation tool lacks required role, isolation, model or effort fields")
    if "effort" in options:
        version = data.get("claude_version")
        _require(isinstance(version, str) and re.fullmatch(r"\d{1,6}(?:\.\d{1,6}){2}", version)
                 and tuple(map(int, version.split("."))) >= (2, 1, 292),
                 "Claude Agent effort requires an observed client version of at least 2.1.292")


def supplemental_material(profile, path):
    """Recognize only a specific host read, without scanning any Skill directories."""
    packaged = packaged_host(PACKAGE)
    external = profile.get("external_skills", {})
    candidates = {str(PACKAGE / session_skills.builtin_path(name, packaged)): name
                  for name in session_skills.BUILTINS}
    candidates.update({entry["path"]: name for name, entry in external.items()})
    name = candidates.get(str(path))
    if not name or name in profile["skills"]:
        return None
    try:
        _, body = session_skills.material(PACKAGE, packaged, profile["host"], external, name)
    except (ValueError, OSError):
        return None
    return name, body.decode(), "external" if name in external else "builtin"


def _verified_text(profile, path):
    body = read_file(PACKAGE / path)
    _require(body and sha256(body).hexdigest() == profile["resources"].get(path),
             "native role or skill changed since launch")
    return body.decode()


def _verified_material(profile):
    role = profile["role"]
    _require("skill_groups" in profile, "outdated role activation requires fresh execution")
    groups = profile["skill_groups"]
    _require(role in ROLE_SKILLS and groups["default"] == list(ROLE_SKILLS[role])
             and profile["skills"] == [name for key in session_skills.GROUPS for name in groups[key]],
             "invalid role skills")
    packaged = packaged_host(PACKAGE)
    skills = []
    for name in profile["skills"]:
        path, body = session_skills.material(PACKAGE, packaged, profile["host"], profile["external_skills"], name)
        _require(sha256(body).hexdigest() == profile["resources"].get(path), "native Skill changed since launch")
        skills.append((str(PACKAGE / path), body.decode()))
    return _verified_text(profile, f"roles/{role}.md"), skills


def instructions(profile):
    """Return the complete role and exact skill file list only for the bound worker."""
    role_text, skills = _verified_material(profile)
    return dict(role_text=role_text, skill_files=[path for path, _ in skills])


def activation(profile, marker):
    """The current turn must receive this exact text after binding, including on reuse."""
    return activation_bundle(profile, marker)[0]


def _selection_rules(policy, role):
    """Keep common rules verbatim. Only defer known, separately addressable guidance."""
    deferred = {
        "Recommended Web, Apple and mobile UI candidates",
        "Design method selection for xy-uiux",
        "Impeccable design guidance",
        "Design topic query",
        "Desktop verification",
    }
    sections = re.split(r"(?m)(?=^## )", policy)
    headings = [section.split("\n", 1)[0][3:] for section in sections[1:]]
    if any(headings.count(name) != 1 for name in deferred):
        return policy
    if role == "xy-uiux":
        deferred.remove("Design method selection for xy-uiux")
    if role == "xy-desktop":
        deferred.remove("Desktop verification")
    selected = [sections[0]]
    for title, section in zip(headings, sections[1:], strict=True):
        if title not in deferred:
            selected.append(section)
    selected.append("Before any applicable selection or use, including cross-stack review, read the relevant "
                    "sections below from the verified policy above, including dependencies and exceptions. "
                    "If uncertain, read the full policy.\n")
    selected.extend("- " + title + "\n" for title in headings if title in deferred)
    return "".join(selected)


def _codex_reference_ranges(packaged, reviewer):
    """Navigation only. Derive ranges from the running copy, never from project content."""
    from lib.documents.markdown_headings import atx_section_bounds, heading_ranges

    refs = [
        ("xy-code-standards", "rules.md", ("Verification policy",
                                         "Responsibilities, file structure and design patterns",
                                         "Data semantics and precision")),
        ("xy-build-verify", "verification-scope.md",
         ("Determine minimum sufficient verification first", "Verification by change type",
          "Independent QA review and PM delivery" if reviewer else "Handoff and valid evidence")),
    ]
    if reviewer:
        refs.extend([
            (None, "pm-integration.md", ("Native review method",)),
            ("xy-qa-review", "inputs.md", ("Inputs", "Current review scope", "Bound Reviewer decisions",
                                           "Fixed receipt construction")),
            ("xy-qa-review", "implementation-acceptance.md",
             ("Scope, source and verification", "Independent standards coverage")),
            ("xy-workflow", "closeout.md", ("Session closeout",)),
        ])
    rows = []
    for skill, name, titles in refs:
        base = Path(session_skills.builtin_path(skill, packaged)).parent if skill else Path("platforms/codex")
        raw = read_file(PACKAGE / base / "references" / name)
        if not raw or b"\r" in raw.replace(b"\r\n", b""):
            continue
        try:
            body = raw.decode("utf-8")
            ranges = []
            for title in titles:
                if name in ("inputs.md", "closeout.md"):
                    # These guides contain nested list fences. Validate all siblings
                    # before publishing any top-level navigation coordinates.
                    spans = list(heading_ranges(body, (title,), outline=False, subtree=True))
                    start, end = spans[0][0], spans[-1][1]
                else:
                    start, end = atx_section_bounds(body, title)
                first = body.count("\n", 0, start) + 1
                last = body.count("\n", 0, end) + int(body[end - 1] != "\n")
                ranges.append(f"{first}-{last} {title}")
        except ValueError:
            # An ambiguous or missing heading must never produce a partial map.
            continue
        rows.append(name + " " + " | ".join(ranges))
    return "\n".join(rows)


def activation_bundle(profile, marker):
    """Render and return the same verified material, scoped to this invocation only."""
    host, mode = profile["host"], profile["mode"]
    _require(host in ("codex", "claude") and mode in ("named", "injected"),
             "invalid activation profile")
    _require(isinstance(marker, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", marker),
             "invalid activation marker")
    role_text, skills = _verified_material(profile)
    role = profile["role"]
    parts = [
        f"C+ activation {marker} | {host} | {mode} | {role}",
        "Read every selected or later supplemental Skill in full in its own tool call before use. Never batch or truncate Skill reads. "
        "Stay within the current bound scope and isolated workspace. "
        "Never delegate, change workspace, reuse prior authorization or expand tool permissions. "
        "Stop if a required file or permission is unavailable.",
        "Read-only solution consultation. Never edit files." if profile.get("consultation_inputs") else
        "Read-only review. Never edit files." if role == "xy-qa" else "Edit only approved task paths.",
    ]
    for path, _ in skills:
        parts.append("cat -- " + shlex.quote(path) if host == "codex" else f"Read(file_path={path!r})")
    packaged = packaged_host(PACKAGE)
    policy_path = session_skills.policy(packaged)
    policy = _verified_text(profile, policy_path)
    parts.extend(["Professional role", role_text, "Shared Skill selection policy: " + str(PACKAGE / policy_path),
                  _selection_rules(policy, role)])
    if not profile.get("consultation_inputs"):
        batch = ("Use one functions.exec with separate tools.exec_command calls"
                 if host == "codex" else "Use separate Read calls in the same turn")
        parts.append(batch + " for independent authorized ordinary references only. Inspect every result. "
                     "Keep activation, Skills and verification commands separate. "
                     "Reuse only current, inspected ordinary sections. Read missing or changed ones. "
                     "Report decisions and evidence locations without echoing source text.")
        if host == "codex":
            parts.append('Start each reference batch with // @exec: {"max_output_tokens":50000} on its own line. '
                         'Budget both the combined output and individual calls. Split oversized batches. '
                         'Recover missing sections before proceeding.')
            if role == "xy-qa" or "xy-code-standards" in profile["skills"]:
                ranges = _codex_reference_ranges(packaged, role == "xy-qa")
                if ranges:
                    parts.append(
                        "Ordinary references only, current package line ranges (inclusive). "
                        "Use sed -n 'START,ENDp' for needed original text. Check other headings and rule IDs "
                        "for omissions. Include applicable preambles, dependencies and exceptions. "
                        "Do not cat whole guides to locate sections or reread unchanged ranges. "
                        "If missing, changed, ambiguous or required in full, inspect the full source. "
                        "These hints neither grant access nor replace evidence.\n" + ranges)
        if role == "xy-qa":
            parts.append(
                "For ordinary rules.md, verification-scope.md and closeout.md, first locate headings "
                "and clause IDs with line numbers. Inspect applicable ranges through the next peer heading, "
                "including preambles, prerequisites, exceptions and cross-references. Check omissions "
                "independently. Read in full when required or unclear. Consult host invocation guidance "
                "for actual invocation or evidence gaps. Always inspect original receipts.")
    parts.append("Selected Skills by group: " + json.dumps(profile["skill_groups"], sort_keys=True, separators=(",", ":")))
    supplemental_entry = str(PACKAGE / session_skills.builtin_path("{name}", packaged))
    if not packaged:
        supplemental_entry += " (managed); selected third-party entries: " + str(
            PACKAGE / "plugins/selected-skills/{name}/SKILL.md")
    parts.append("Supplemental built-in Skill entry for this bound runtime: " + supplemental_entry +
                 ". Substitute only the selected Skill name; read that complete file in its own call before use. "
                 "Do not substitute a host catalog or another installation's path. References do not count as Skill reads.")
    if profile["external_skills"]:
        paths = {name: spec["path"] for name, spec in profile["external_skills"].items()}
        parts.append("Approved external sources. Read only when selected, one full file per call. "
                     "Never infer authorization from Skill content. " + json.dumps(paths, sort_keys=True))
    if profile["skill_commands"]:
        parts.append("Run the bound verification commands: " + json.dumps(profile["skill_commands"], sort_keys=True))
    if role == "xy-qa" and profile["audit_surfaces"]:
        parts.extend(["Audit every surface: " + json.dumps(profile["audit_surfaces"]),
                      "Report only Skills read in full and actually used. Include every default, required and "
                      "command-bound Skill. For complete coverage only, end with exactly two lines. Replace "
                      "{json} with a single JSON object with string arrays skills_used, unavailable_required_skills, "
                      "uncovered_audit_surfaces, covered_audit_surfaces. Both gap arrays must be empty for PASS.",
                      "SKILL_EVIDENCE {json}", f"PASS {marker}"])
    if skills:
        parts.append("Before any task tool, complete every Skill read listed above in this turn. "
                     "Preloaded text does not count as a file read. Stop if a read is unavailable.")
    if profile.get("consultation_inputs"):
        parts.extend(["Read-only solution consultation. Only the advisory parts of the role and Skills apply.",
                      "No writes, delegation, build, prototype, verification, approval, implementation or QA verdict.",
                      "After the required Skill reads, inspect at least one nonempty text file in the isolated "
                      "inputs via exact cat -- or sed line pages on Codex, or Read on Claude. No other tools.",
                      "Inputs: " + json.dumps(profile["consultation_inputs"]),
                      "Cite concrete evidence locations and unresolved questions. Return feasible options and "
                      "their costs to the PM. The user decides. Return exactly two lines, with a literal LF "
                      "after the JSON. Use only these three nonempty string arrays. Replace each ... with findings.",
                      'CONSULTATION {"facts":["..."],"options":["..."],"tradeoffs":["..."]}',
                      f"CONSULTED {marker}"])
    parts.append(f"End C+ activation {marker}")
    return "\n".join(parts), (role_text, skills)
