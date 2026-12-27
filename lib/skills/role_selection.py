"""根据 PM 提案和实际项目配置选择专业角色。"""
from pathlib import Path
from lib.runtime.scope_fields import is_within, safe_relative_path, string_list
from lib.runtime.contracts import TaskGraphError, require as _require
from lib.project.project_discovery import discover_project
from lib.project.validate_project_config import validate_workspace
from lib.runtime.safe_text import read_file
from lib.skills.role_skills import IMPLEMENTER_ROLES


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
    paths = string_list(task["paths"], "paths")
    for path in paths:
        path = safe_relative_path(path, "paths")
        matches = [m for m in modules if is_within(path, m.root)]
        if matches:
            roles.add(max(matches, key=lambda m: len(Path(m.root).parts)).primary_role)
        roles.update(m.primary_role for m in modules if is_within(m.root, path))
    if not roles and paths and all("/" not in path and Path(path).suffix.lower() in
                                   {".html", ".htm", ".css", ".svg"} for path in paths):
        return "xy-web"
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
        if "role" not in task and task.get("surface_kind") == "design_ui":
            role = "xy-uiux"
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
