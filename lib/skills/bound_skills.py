"""Bounded Skill selection from packaged resources or individually approved physical files."""
from hashlib import sha256
from pathlib import Path
import re

from lib.runtime.contracts import TaskGraphError, require
from lib.hosts.factory import packaged_payload
from lib.runtime.safe_text import read_material as read_file
from lib.skills.role_skills import CORE_SKILLS, SELECTED_SKILLS, ROLE_SKILLS, IMPLEMENTER_ROLES
from lib.runtime.scope_fields import string_list

PM_ONLY = {"xy-task-assessment", "xy-workflow", "xy-plan", "xy-project-memory"}
BUILTINS = (CORE_SKILLS | SELECTED_SKILLS) - PM_ONLY
TRIGGERS = dict(swiftui="xy-apple-guidance", web="xy-web-guidance", mobile_ui="xy-mobile-ui",
                prototype="xy-prototype-verify", browser="xy-playwright", design="xy-impeccable")
GROUPS = ("default", "required", "conditional", "supplemental")


class MissingSkill(TaskGraphError):
    """An explicitly required Skill cannot be loaded from its approved source."""

    def __init__(self, name):
        self.skill_name = name
        super().__init__(f"unavailable or changed Skill: {name}")


def _name(value):
    return isinstance(value, str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", value) and value not in PM_ONLY


def groups(task, role, kind):
    prefix = "qa_" if kind == "reviewer" else ""
    triggers = task.get(prefix + "skill_triggers", [])
    if not isinstance(triggers, list) or len(triggers) > 32 or not all(
            isinstance(key, str) and key in TRIGGERS for key in triggers):
        raise TaskGraphError("invalid Skill triggers")
    if kind == "writer" and task.get("ui") in ("prototype_only", "prototype_first"):
        triggers = [*triggers, "prototype"]
    selected = dict(default=list(ROLE_SKILLS[role]), required=task.get(prefix + "required_skills", []),
                    conditional=[TRIGGERS[key] for key in triggers],
                    supplemental=task.get(prefix + "supplemental_skills", []))
    seen = set()
    for key, names in selected.items():
        if not isinstance(names, list) or len(names) > 32 or not all(map(_name, names)):
            raise TaskGraphError("invalid Skill names")
        if kind == "writer" and key == "conditional" and task.get("ui") in ("direct", "accepted_prototype"):
            names = ["xy-ui-design", *names]
        if kind == "reviewer" and key == "required":
            surfaces = task.get("audit_surfaces", [])
            if not isinstance(surfaces, list) or not all(isinstance(item, str) for item in surfaces):
                raise TaskGraphError("invalid audit surfaces")
            if {"code", "engineering-conformance"}.intersection(surfaces):
                names = [*names, "xy-code-standards"]
            if {"ui", "accessibility", "design-standards"}.intersection(surfaces):
                names = [*names, "xy-ui-design"]
        selected[key] = [name for name in dict.fromkeys(names) if name not in seen]
        seen.update(names)
    commands = task.get(prefix + "skill_commands", {})
    if len(seen) > 32 or not isinstance(commands, dict) or not commands.keys() <= seen or not all(
            isinstance(command, str) and command.strip() for command in commands.values()):
        raise TaskGraphError("invalid Skill selection or command")
    return selected


def validate(task):
    sources = task.get("skill_sources", {})
    if not isinstance(sources, dict) or len(sources) > 32:
        raise TaskGraphError("invalid Skill sources")
    paths = set()
    for name, spec in sources.items():
        if not _name(name) or name in BUILTINS or not isinstance(spec, dict) or set(spec) != {"path", "sha256"}:
            raise TaskGraphError("invalid external Skill")
        raw, digest = spec["path"], spec["sha256"]
        if not isinstance(raw, str) or not raw.isprintable() or not isinstance(digest, str) or not re.fullmatch(
                r"[0-9a-f]{64}", digest):
            raise TaskGraphError("invalid Skill path or digest")
        path = Path(raw)
        leaf = path.parent.name
        alias = "external-" + leaf if leaf in BUILTINS else leaf
        if (not path.is_absolute() or raw.startswith("//") or str(path) != raw or ".." in path.parts
                or path.name != "SKILL.md" or name != alias or raw in paths):
            raise TaskGraphError("invalid physical Skill source")
        paths.add(raw)
    if not isinstance(task.get("role"), str) or task["role"] not in ROLE_SKILLS:
        raise TaskGraphError("invalid Skill role")
    groups(task, task["role"], "writer")
    groups(task, "xy-qa", "reviewer")


def builtin_path(name, packaged):
    base = "skills" if packaged else ("plugins/selected-skills" if name in SELECTED_SKILLS else "platforms/shared/skills")
    return f"{base}/{name}/SKILL.md"


def policy(packaged):
    return str(Path(builtin_path("xy-workflow", packaged)).parent / "references/skill-selection.md")


def material(package, payload, external, name):
    """Read only a single named resource. Never discover or follow neighbouring files."""
    if name in BUILTINS:
        path = builtin_path(name, payload is not None)
        body = read_file(package / path)
        if body and (payload is None or sha256(body).hexdigest() == payload.get(path)):
            return path, body
    elif name in external:
        path = external[name]["path"]
        body = read_file(Path(path))
        if body and sha256(body).hexdigest() == external[name]["sha256"]:
            lines = body.decode().splitlines()
            if lines and lines[0] == "---" and "---" in lines[1:] and any(
                    line.strip() for line in lines[lines.index("---", 1) + 1:]):
                names = [line[5:].strip() for line in lines[1:lines.index("---", 1)] if line.startswith("name:")]
                leaf = Path(path).parent.name
                if len(names) == 1 and names[0] in (leaf, f'"{leaf}"', f"'{leaf}'"):
                    return path, body
    raise MissingSkill(name)


def select(package, packaged, host, task, role, kind):
    validate(dict(task, role=task.get("role", role)))
    selected = groups(task, role, kind)
    external = {name: dict(entry) for name, entry in task.get("skill_sources", {}).items()}
    for entry in external.values():
        path = Path(entry["path"])
        if path == package / builtin_path(path.parent.name, packaged):
            raise TaskGraphError("a bundled Skill cannot also be an external Skill")
    commands = task.get(("qa_" if kind == "reviewer" else "") + "skill_commands", {})
    sources, resources, unavailable = {}, {}, []
    payload = packaged_payload(package, host) if packaged else None
    prototype = kind == "writer" and task.get("ui") in ("prototype_only", "prototype_first")
    for key, names in selected.items():
        available = []
        for name in names:
            try:
                path, body = material(package, payload, external, name)
            except (ValueError, OSError) as exc:
                if (key in ("default", "required") or name in commands or (prototype and name == "xy-prototype-verify")
                        or kind == "writer" and task.get("ui") in ("direct", "accepted_prototype") and name == "xy-ui-design"):
                    raise MissingSkill(name) from exc
                unavailable.append(name)
                continue
            resources[path] = sha256(body).hexdigest()
            sources[name] = "builtin" if name in BUILTINS else "external"
            available.append(name)
        selected[key] = available
    return dict(skills=list(sources), skill_groups=selected, skill_sources=sources, external_skills=external,
                skill_commands=dict(commands), resources=resources, optional_unavailable=unavailable)


class SkillReads:
    """Read progress for one bound generation, never reused across agents or retries."""

    def __init__(self, host, profile, files, observed):
        self.host = host
        self.observed = observed
        self.paths = {path: (skill, body) for (path, body), skill in zip(files, profile["skills"], strict=True)}
        self.missing = dict.fromkeys(profile["skills"])
        require(len(self.paths) == len(self.missing) == len(files), "ambiguous bound Skill sources")
        self.pending = {}
        self.next_line = {}

    @property
    def ready(self):
        return not self.missing

    def request(self, call_id, call_type, material, first, limit, projected):
        self.pending[call_id] = (*material, first, limit, call_type, projected)

    def receive(self, call_id, item):
        from lib.hosts.native_tools import _read_status
        from lib.hosts.native_processes import codex_dispatch_aborted, codex_shell_output
        skill, expected, source, first, limit, call_type, projected = self.pending.pop(call_id)
        if self.host == "codex":
            require(item["type"] == call_type + "_output", "mismatched Skill result type")
            if codex_dispatch_aborted(item):
                require(not any(other[0] == skill for other in self.pending.values()), "ambiguous cancelled Skill read")
                self.next_line.pop(skill, None)
                return
        if projected:
            require(codex_shell_output(item) == expected and skill not in self.next_line,
                    "incomplete or mismatched projected Skill read")
        else:
            lines = expected.replace("\r\n", "\n").splitlines(keepends=True)
            part = lines[first-1:first-1+limit] if limit else lines[first-1:]
            status = (_read_status(self.host, item, "".join(part), first)
                      if first == self.next_line.get(skill, 1) and part else "invalid")
            if status != "verified":
                if source is not None:
                    return
                require(status == "failed" and skill in self.missing
                        and not any(other[0] == skill for other in self.pending.values()),
                        "native Skill read failed")
                self.next_line.pop(skill, None)
                failures = self.observed.setdefault("skill_read_failures", {})
                failures[skill] = failures.get(skill, 0) + 1
                return
            self.next_line[skill] = first + len(part)
            if self.next_line[skill] <= len(lines):
                return
        if source is None:
            require(skill in self.missing, "duplicate pending Skill read")
            del self.missing[skill]
            self.observed["skills_read"].append(skill)
        elif skill not in self.observed["supplemental_sources"]:
            require(len(self.observed["supplemental_read"]) < 32, "too many supplemental Skills")
            self.observed["supplemental_read"].append(skill)
            self.observed["supplemental_sources"][skill] = source

    def verify(self):
        require(not self.missing.keys() & self.observed.get("skill_read_failures", {}).keys(),
                "native Skill read failed, restart the file with a fresh call")
        require(self.ready and not any(entry[2] is None for entry in self.pending.values()),
                "unverified Skill reads")


def review_scope(spec, *, engineering_review=False):
    """依据已提报角色和审查领域冻结需用的 Skill 与审查面。"""
    validate(spec)
    surfaces = string_list(spec.get("audit_surfaces", []), "audit_surfaces")
    require(len(surfaces) <= 64 and len(surfaces) == len(set(surfaces))
            and all(name.strip() == name and 0 < len(name) <= 128 and name.isprintable()
                    for name in surfaces), "invalid audit surfaces")
    scope = list(dict.fromkeys(("standards-conformance", *surfaces)))
    if spec.get("role") in IMPLEMENTER_ROLES or (
            spec.get("reverify") and engineering_review):
        required = list(dict.fromkeys([*spec.get("qa_required_skills", []), "xy-code-standards"]))
        spec = dict(spec, qa_required_skills=required)
    if spec.get("design_mode") == "standards_only":
        if "design-standards" not in scope:
            scope.append("design-standards")
    elif spec.get("ui", "none") != "none":
        scope.extend(name for name in ("ui", "accessibility") if name not in scope)
    for key in ("skill_commands", "qa_skill_commands"):
        commands = spec.get(key, {})
        require(isinstance(commands, dict) and all(isinstance(skill, str) and skill.strip()
                and isinstance(cmd, str) and cmd.strip() and cmd in spec["commands"]
                for skill, cmd in commands.items()), "Skill commands must be approved verification commands")
    return dict(spec, audit_surfaces=scope)


def verify_review_coverage(profile, runtime, report):
    """核实已选 Skill 与独立 Reviewer 的结构化覆盖记录。"""
    keys = {"skills_used", "unavailable_required_skills", "covered_audit_surfaces", "uncovered_audit_surfaces"}
    require(isinstance(report, dict), "missing Reviewer Skill evidence")
    if set(report) != keys:
        raise TaskGraphError("invalid Reviewer Skill evidence fields after acceptance_results validation. "
                             f"Missing {sorted(keys - report.keys())!r}, unexpected {sorted(report.keys() - keys)!r}. "
                             "Correct the report with the bound Reviewer and rerun all checks in the final turn")
    for key in keys:
        rows = string_list(report[key], key)
        require(len(rows) == len(set(rows)), "duplicate Reviewer evidence")
    require(not report["unavailable_required_skills"] and not report["uncovered_audit_surfaces"]
            and set(report["covered_audit_surfaces"]) == set(profile["audit_surfaces"]),
            "incomplete audit coverage")
    used = set(report["skills_used"])
    read = set(runtime["skills_read"]).union(runtime.get("supplemental_read", []))
    groups = profile["skill_groups"]
    mandatory = set(groups["default"] + groups["required"]) | set(profile.get("skill_commands", {}))
    require(mandatory <= used <= read, "missing required or unobserved Reviewer Skill")
