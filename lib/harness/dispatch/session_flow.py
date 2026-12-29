"""One private PM plan. No project queue, cross-session ownership or worker polling."""
from contextlib import contextmanager
from copy import deepcopy
import errno
import json
import os
from pathlib import Path
import re
import secrets
import shlex

from lib.harness.dispatch import (
    admission, private_storage,
    session_feedback, session_inception, session_protected, session_integration, session_native, session_roles, session_storage, write_guard, user_decisions,
)
from lib.documents import document_projection
from lib.skills import bound_skills as session_skills
from lib.skills.role_selection import writer_role
from lib.harness.qa import session_acceptance
from lib.hosts import dispatch_contract as host_dispatch, host_events
from lib.harness.task_graph import records
from lib.harness.task_graph.fields import is_within, string_list
from lib.harness.task_graph.model import TaskGraphError, require, exclusive_locks
from lib.runtime.platform_fs import user_storage_root
from lib.runtime.safe_text import material_read_scope
from lib.runtime.contracts import Fault, fault_details


ACTIONS = frozenset("propose authorize visual consult integrate start bind deliver review documents close pause cancel resume stop retry abandon recover".split())
FIELDS = frozenset("""additional_business_confirmation reverify request_id review_base_revisions standards_contract controlled_document_access standards_exceptions
solution_consultation task_type workflow_level surface_kind id revision goal role paths solution acceptance acceptance_items commands inputs adapter document_paths drafts
controlled_document_projection dependencies qa_dependencies locks append ui prototype design_mode output_contracts acceptance_paths solution_decisions
required_skills supplemental_skills skill_sources skill_triggers skill_commands audit_surfaces
qa_required_skills qa_supplemental_skills qa_skill_triggers qa_skill_commands""".split())
RECOVERABLE = {"consulting", "writing", "reviewing", "stopping"}
ACTIVE = RECOVERABLE | {"starting"}
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")


def location(root, pm):
    return session_storage.locate(user_storage_root(), root, pm)


def _permission_scope(task, kind):
    """Frozen host requirements, never permission grants or a shell allowlist."""
    return dict(id=task["id"], kind=kind, commands=task.get("commands", []),
                inputs=task.get("inputs", []), paths=task.get("paths", []),
                read_only=kind != "writer")


def permissions(root, pm, *, prepare=False):
    folder, shared = location(root, pm), write_guard.storage_root()
    for path in (folder, shared):
        require(path.resolve() == path and not path.is_relative_to(root)
                and not root.is_relative_to(path), "unsafe storage location")
        if path.exists():
            require(path.is_dir() and path.stat().st_uid == os.getuid()
                    and not path.stat().st_mode & 0o077, "unsafe storage permissions")
    roots = [str(folder), str(shared)]
    plan = dict(project=str(root), session=roots[0], shared_guard=roots[1], writable_roots=roots,
                ready=folder.is_dir() and shared.is_dir())
    if pm.startswith("claude:"):
        try:
            plan["claude_prototype_prefix"] = host_dispatch.claude_prototype_prefix(root)
        except (OSError, ValueError, RuntimeError):
            plan["claude_prototype_prefix"] = None
    try:
        plan["optional_feedback_directory"] = str(session_feedback.destination(
            root, pm.partition(":")[0], "xy-qa").parent)
    except (ValueError, OSError, RuntimeError, ImportError):
        plan["optional_feedback_directory"] = None
    if not prepare:
        with _plan(root, pm, write=False) as (state, _):
            plan["dispatch"] = [
                _permission_scope(job, _launch_kind(job))
                for job in session_integration.jobs(state["tasks"])
                if job["status"] in {"queued", "awaiting_qa"}]
        plan["host_access"] = "unverified"
        plan["required_context"] = host_dispatch.native_permission_context(pm.partition(":")[0])
        return plan
    try:
        with _plan(root, pm, write=True):
            pass
        write_guard.prepare_directory()
    except OSError as exc:
        if exc.errno not in (errno.EROFS, errno.EPERM, errno.EACCES):
            raise
        raise TaskGraphError(json.dumps(dict(reason="session_permission_denied", errno=exc.errno,
            permission_plan=plan, next_action="Use read permissions before retrying. Grant only writable_roots.")),
            code=Fault.PERMISSION) from exc
    return permissions(root, pm)


@contextmanager
def _plan(root, pm, *, write, require_existing=False):
    empty = dict(tasks={}, proposals={}, anchors={}, consumed=[], history=[], agents=[],
                 runtime_origins={}, runtime_origins_complete=True)
    data = user_storage_root()
    with session_storage.transaction(data, root, pm, write=write) as folder, \
            private_storage.locked_plan(root, pm, folder, empty,
                                        write=write, require_existing=(require_existing or (
                                            session_storage.namespace(data, pm.partition(":")[0]) is not None
                                            and folder.parent.parent.name != session_storage.STABLE)),
                                        package=session_roles.PACKAGE, execution_base=data) as (state, save):
        # File-only generations in older plans confer no resource ownership.
        for job in session_integration.jobs(state["tasks"]):
            if "guard" in job and not exclusive_locks(_locks(job)):
                prior = job.pop("guard")
                if job["status"] == "documenting":
                    job.setdefault("document_generation", prior["token"])
        yield state, save


def _skill_scope(spec):
    spec = session_acceptance.admit(spec)
    engineering = spec.get("reverify") and "engineering" in session_protected.review_domains(spec)
    return session_skills.review_scope(spec, engineering_review=engineering)


def _review_verdict(data):
    verdict = data.get("verdict")
    require(verdict in ("PASS", "FAIL"),
            "Supply verdict PASS or FAIL from the independent review. "
            "auto_evidence captures command receipts only")
    return verdict


def _audit_review(task, runtime, runs):
    # An explicit gap cannot be filed as an independent PASS, even with successful commands.
    report = runtime.get("report", runtime.get("skill_evidence"))
    require(not isinstance(report, dict) or not report.get("uncovered_audit_surfaces"),
            "independent review reports uncovered audit surfaces")
    session_acceptance.verify(task, report, runs)


def _writer_defaults(root, pm, spec, old):
    """Reuse verified facts only for the same task, request, route and targets."""
    from lib.harness.qa import session_delivery
    if old and old["status"] in {"closed", "failed", "paused"}:
        approval = old["approval"]
        prior = approval["scope"]
        if (all(prior.get(k) == spec.get(k) for k in ("goal", "paths", "ui", "request_id", "design_mode",
                                                      "solution", "solution_decisions", "inputs", "acceptance", "acceptance_paths",
                                                      "standards_exceptions", "document_paths", "drafts"))
                and prior.get("adapter", "project.yaml") == spec.get("adapter", "project.yaml")
                and prior.get("role") == writer_role(root, spec)):
            missing = {"standards_contract", "controlled_document_access"}.isdisjoint(spec)
            if "controlled_document_projection" not in spec or missing and "standards_contract" in prior:
                session_inception.verify(root, pm, prior, approval)
                if "controlled_document_projection" in prior:
                    spec.setdefault("controlled_document_projection", deepcopy(prior["controlled_document_projection"]))
                if missing and "standards_contract" in prior:
                    for key in ("standards_contract", "controlled_document_access"):
                        spec[key] = deepcopy(prior[key])
            for key in ("commands", "acceptance_items"):
                if key in prior:
                    spec.setdefault(key, deepcopy(prior[key]))
    require(string_list(spec.get("paths"), "paths"), "writer paths and checks required: list concrete outputs in task.paths")
    locked = [p for p in string_list(spec.get("paths", []), "paths")
              if any(is_within(p.casefold(), inp.casefold())
                     for inp in string_list(spec.get("inputs", []), "inputs"))]
    require(not locked,
            "writable task.paths cannot be listed in read-only task.inputs (omit writable targets from inputs): "
            + ", ".join(locked))
    if session_delivery.prototype_scope(root, spec) and spec.get("commands", []) == []:
        spec["commands"] = [session_delivery.prototype_command(root, spec, pm.partition(":")[0], shared=True)]
    errors = []
    if not string_list(spec.get("commands", []), "commands"):
        errors.append("writer paths and checks required: supply task.commands with actual foreground checks for Writer and QA")
    try:
        document_projection.validate(spec.get("controlled_document_projection"))
    except TaskGraphError as exc:
        errors.append(str(exc))
    if errors:
        raise TaskGraphError(". ".join(errors))


def _intake(root, pm, state, action, data):
    tasks = state["tasks"]

    def validate_spec(spec):
        require(isinstance(spec, dict) and isinstance(spec.get("id"), str) and ID.fullmatch(spec["id"]),
                "session-propose requires task.id (ASCII letters, numbers, dots, underscores or hyphens)")
        unknown = spec.keys() - FIELDS
        if unknown:
            hints = []
            if "protected_paths" in unknown:
                hints.append("Put protected_paths inside standards_contract.")
            if unknown & {"description", "title"}:
                hints.append("Use task.goal and task.solution instead of description/title.")
            suffix = (" " + " ".join(hints)) if hints else ""
            raise TaskGraphError("unknown task fields: " + ", ".join(sorted(unknown)) + suffix)
        spec = dict(spec)
        if "adapter" not in spec and os.path.lexists(root / ".awf/project.yaml"):
            require(not os.path.lexists(root / "project.yaml"), "select task.adapter: project.yaml or .awf/project.yaml")
            spec["adapter"] = ".awf/project.yaml"
        old = tasks.get(spec["id"])
        spec.setdefault("revision", old["revision"] + 1 if old else 1)
        from lib.harness.task_graph.fields import _scope_path
        from lib.harness.qa.acceptance_retention import validate_contract
        validate_contract(spec)
        for field in ("paths", "inputs", "document_paths", "acceptance_paths"):
            for path in string_list(spec.get(field, []), field):
                _scope_path(root, path)
        if ("acceptance" not in spec and not (spec.get("solution_consultation") or spec.get("reverify"))
                and isinstance(spec.get("acceptance_items"), list) and spec["acceptance_items"]
                and all(isinstance(item, str) and item.strip() for item in spec["acceptance_items"])):
            spec["acceptance"] = "\n".join(spec["acceptance_items"])
        missing = ["task." + key for key in ("goal", "solution", "acceptance", "paths") if key not in spec]
        if missing and not (spec.get("solution_consultation") or spec.get("reverify")):
            if not spec.get("commands") and spec.get("ui") not in ("prototype_only", "prototype_first"):
                missing.append("task.commands")
            if "controlled_document_projection" not in spec:
                missing.append("task.controlled_document_projection")
        require(not missing, "session-propose requires " + ", ".join(missing))
        name = spec["id"]
        require(not old or old["status"] in {"closed", "consulted", "reverified", "cancelled", "paused", "failed"},
                "stop previous revision before replacement")
        require(spec["revision"] == (old["revision"] + 1 if old else 1), "stale task revision")
        deps = string_list(spec.get("dependencies", []), "dependencies")
        later = string_list(spec.get("qa_dependencies", []), "qa_dependencies")
        require(not set(deps).intersection(later) and not (later and spec.get("ui") in ("prototype_only", "prototype_first")),
                "QA dependencies must be separate production prerequisites")
        string_list(spec.get("locks", []), "locks")
        require(isinstance(spec.get("request_id", name), str) and ID.fullmatch(spec.get("request_id", name)),
                "invalid request_id")
        if "reverify" in spec:
            forbidden = set(spec) - set("""id revision role goal solution acceptance
                    reverify paths inputs commands locks adapter audit_surfaces qa_required_skills qa_supplemental_skills
                    qa_skill_triggers qa_skill_commands""".split())
            require(not forbidden, "omit non-read-only reverification fields: " + ", ".join(sorted(forbidden)))
            require(spec["reverify"] is True and spec.get("paths") == []
                    and spec.get("role", "xy-qa") == "xy-qa"
                    and spec.get("adapter", "project.yaml") in ("project.yaml", ".awf/project.yaml")
                    and string_list(spec.get("inputs"), "inputs") and string_list(spec.get("commands"), "commands"),
                    "reverification requires read-only inputs and fresh checks")
            require(all(_scope_path(root, path).exists() for path in spec["inputs"]), "missing review input")
            spec = dict(spec, role="xy-qa")
        elif spec.get("solution_consultation") is True:
            require(set(spec) <= set("""id revision role goal solution acceptance paths commands inputs locks adapter append
                    solution_consultation task_type workflow_level surface_kind ui required_skills supplemental_skills
                    skill_sources skill_triggers dependencies""".split()), "consultation may not authorize work")
            spec = {"task_type": "read_only", "workflow_level": "Full", "commands": [], **spec}
        else:
            forbidden = {"task_type", "workflow_level", "surface_kind", "solution_consultation"} & spec.keys()
            require(not forbidden, "omit non-Writer fields: " + ", ".join(sorted(forbidden)))
            _writer_defaults(root, pm, spec, old)
        pending = [*deps, *later]
        seen = set()
        while pending:
            dep = pending.pop()
            require(dep != name and dep in tasks and not tasks[dep].get("solution_consultation")
                    and not tasks[dep].get("reverify"), "unknown or circular dependency")
            if dep not in seen:
                seen.add(dep)
                pending.extend(tasks[dep].get("dependencies", []))
                pending.extend(tasks[dep].get("qa_dependencies", []))
        if not spec.get("reverify"):
            spec = dict(spec, role=writer_role(root, spec))
        if not spec.get("reverify") and not spec.get("solution_consultation"):
            derived = session_protected.derive_standards(root, spec)
            if derived is not None:
                spec["standards_contract"], spec["controlled_document_access"] = derived
        if spec.get("solution_consultation"):
            session_skills.validate(spec)
        else:
            spec = _skill_scope(spec)
        session_integration.validate_membership(root, tasks, spec)
        return spec

    from lib.harness.dispatch import session_authorization
    return session_authorization.intake(root, pm, state, action, data, validate_spec)


def _reverification(root, task, runs):
    from lib.harness.dispatch.task_admission import _digest
    evidence = dict(approval=task["approval"]["digest"], reviewer=task["reviewer"],
                    snapshot=_digest(task["isolation"]), runtime=task["reviewer_runtime"], runs=runs)
    catalog = task.get("binding", {}).get("absent_catalog")
    if catalog is not None:
        # unchanged() has compared this catalog while resolving the same scope.
        evidence["absent_catalog"] = catalog
    return dict(evidence, sha256=_digest(evidence))


def _valid(root, pm, tasks, task, checked=None):
    # Local to a single immutable read. Never reuse across locks or transitions.
    if checked is None:
        checked = {}
    key = task["id"], task.get("generation")
    if key not in checked:
        checked[key] = False  # cycles cannot establish current acceptance
        checked[key] = _current(root, pm, tasks, task, checked)
    return checked[key]


def _current(root, pm, tasks, task, checked):
    from lib.harness.qa import session_delivery
    try:
        _verify(root, pm, task)
        if task.get("reverify"):
            from lib.harness.dispatch import session_workspace
            if task["status"] != "reverified":
                return False
            session_workspace.unchanged(root, task, task["isolation"])
            session_delivery.validate_runs(root, task, task["review"], "reviewer")
            return task["review"] == _reverification(root, task, task["review"]["runs"])
        if task["status"] == "consulted":
            from lib.harness.dispatch import session_workspace
            session_workspace.unchanged(root, task, task["isolation"])
            return bool(task["consultant_runtime"]["consultation"]) and _dependencies(root, pm, tasks, task, checked)
        return (task["status"] in {"accepted", "documenting", "closed"}
                and (session_delivery.reviewed(root, task) if task["status"] == "documenting"
                     else session_delivery.current(root, task))
                and _dependencies(root, pm, tasks, task, checked))
    except (TaskGraphError, OSError, KeyError):
        return False


def _dependencies(root, pm, tasks, task, checked=None):
    if checked is None:
        checked = {}
    required = list(task.get("dependencies", []))
    if (task.get("status") in {"awaiting_qa", "reviewing", "accepted", "documenting", "closed"}
            or task.get("binding", {}).get("kind") == "reviewer" and task.get("status") in {"starting", "failed"}):
        required.extend(task.get("qa_dependencies", []))
    return all(name in tasks and not tasks[name].get("solution_consultation") and not tasks[name].get("reverify")
               and _valid(root, pm, tasks, tasks[name], checked)
               and task.get("depends_on_versions", {}).get(name, _version(tasks[name])) == _version(tasks[name])
               for name in required)


def _version(task):
    return [task["revision"], task["generation"]]


def _verify(root, pm, task):
    scope = {k: task[k] for k in FIELDS | {"acceptance_version"} if k in task}
    session_inception.verify(root, pm, scope, task["approval"])




def _locks(task):
    # A consultant only reads a snapshot. Preserve older active reservations.
    if task.get("solution_consultation") and "guard" not in task:
        return []
    # Joint review already freezes every member scope in its approval digest.
    # Derive their union without rewriting any historical approval.
    if task.get("members"):
        return sorted({lock for member in task["members"] for lock in member["scope"].get("locks", [])})
    return task.get("locks", [])


def _check_resources(root, task):
    locks = exclusive_locks(_locks(task))
    if locks:
        require(task.get("guard"), "missing resource guard generation")
        write_guard.held(root, **task["guard"], locks=locks)


def _start(root, pm, state, task, data, save):
    from lib.harness.dispatch import shared_workspace
    # Do not publish a starting job until every preflight and guard check succeeds.
    staged = deepcopy(task)
    launch = _prepare_start(root, pm, state, staged, data)
    if launch.get("shared_workspace"):
        if launch["kind"] == "writer":
            overlap = _active_writers(task, state["tasks"])
            require(not overlap, "overlapping active Writer: " + ", ".join(overlap), code=Fault.BUSY)
        if staged.get("members"):
            # Include member documents in the review snapshot. The joint
            # receipt must remain valid when PM later projects the approved docs.
            staged["document_paths"] = sorted({path for member in staged["members"]
                for path in state["tasks"][member["scope"]["id"]]["document_baseline"]})
        shared_workspace.reserve(root, staged, task.get("idle_writer") if launch["reuse"] else None)
    new_file = task["approval"].get("event", {}).get("new_file")
    if new_file and launch["kind"] == "writer" and not any(
            t.get("writer") and t["approval"] == task["approval"] for t in state["history"]):
        baseline = staged["isolation"]
        require(new_file not in baseline["files"] and not os.path.lexists(root / new_file),
                "new file already exists, preserve user changes")
        shared_workspace._new_file(root, new_file, baseline)
    if launch.get("shared_workspace"):
        if launch["kind"] != "consultant":
            _hold(root, pm, state, staged, save)
        launch["required_context"] = dict(cwd=str(root))
    launch["permission_scope"] = _permission_scope(staged, launch["kind"])
    task.clear()
    task.update(staged)
    return launch


def _prepare_start(root, pm, state, task, data):
    events = data.get("native_events", False)
    require(events is False or (events is True and pm.startswith("codex:") and
            (data.get("codex_resume") is True or ("isolated_workspace" not in data and
             "task_name" in data.get("native_fields", [])))),
            "native completion events require a resident Codex app-server")
    status = task["status"]
    require(status in {"queued", "awaiting_qa"}, "not ready for a new native launch")
    kind = _launch_kind(task)
    writer = kind == "writer"
    active = [t for t in session_integration.jobs(state["tasks"]) if t["status"] in ACTIVE]
    admission.require_slot(data.get("capacity"), active, writer=writer)
    if status == "awaiting_qa" and task.get("qa_dependencies"):
        task["depends_on_versions"].update({name: _version(state["tasks"][name])
                                           for name in task["qa_dependencies"]})
    shared = not any(k in data for k in ("isolated_workspace", "codex_resume"))
    if status == "queued":
        if writer:
            from lib.harness.qa import session_delivery
            if task.get("ui") in ("prototype_first", "prototype_only"):
                task["prototype_templates"] = session_delivery.prototype_templates(root, task)
            # Shared acquisition checks exactly these resources under the guard lock.
            if not shared:
                require(not _blockers(root, task), "write guard conflict")
        task["generation"] += 1
        task["depends_on_versions"] = {name: _version(state["tasks"][name])
                                       for name in task.get("dependencies", [])}
    from lib.harness.dispatch import session_workspace
    host = pm.partition(":")[0]
    fields = frozenset(string_list(data.get("native_fields", []), "native_fields"))
    mode = data.get("mode", "auto")
    require(type(data.get("strict_preferences", False)) is bool, "expected boolean strict_preferences")
    auto_role = mode == "auto"
    automatic = auto_role and not data.get("strict_preferences", False)
    if auto_role:
        mode = "injected" if host == "codex" and "agent_type" not in fields else "named"
    require("shared_workspace" not in data, "workspace mode is derived from native dispatch options")
    if writer and task.get("ui") in ("prototype_first", "prototype_only"):
        session_delivery.require_prototype_command(root, task, host, shared=shared)
    try:
        profile = session_roles.resolve(root, pm, task, kind, mode, automatic=automatic, allow_unregistered=auto_role)
        if automatic:
            session_roles.adapt_preferences(profile, fields, data)
    except session_skills.MissingSkill as exc:
        session_feedback.report_missing(root, pm, task, kind, mode, missing=exc.skill_name)
        raise
    try:
        session_roles.check_options(profile, fields, dict(data, shared_workspace=shared))
    except TaskGraphError:
        session_feedback.report(root, profile, "capability")
        raise
    marker = "xy-" + secrets.token_hex(16)
    binding = dict(marker=marker, kind=kind, task_id=task["id"], profile=profile, reuse=False, host_permissions=True)
    browser_scratch = data.get("browser_scratch", False)
    require(browser_scratch is False or browser_scratch is True and host == "codex"
            and kind == "reviewer" and data.get("codex_resume") is True,
            "browser scratch requires an isolated native Codex Reviewer")
    if shared:
        binding["shared_workspace"] = True
    previous = task.pop("idle_writer", None) if kind == "writer" else None
    if "reuse_agent" in data:
        require(previous and previous["agent"] == data["reuse_agent"]
                and previous["profile"] == profile
                and previous["approval"] == task["approval"]["digest"]
                and previous["dependencies"] == task["depends_on_versions"],
                "no compatible idle writer")
        require(bool(previous.get("shared_workspace")) == shared
                and bool(previous.get("codex_resume")) == bool(data.get("codex_resume")),
                "retain the original workspace mode when reusing a writer")
        workspace = Path(previous["workspace"])
        binding.update(reuse=True, agent=previous["agent"], thread=previous["thread"],
                       task_id=previous.get("task_id", task["id"]),
                       initial_marker=previous.get("initial_marker", previous["marker"]),
                       previous_marker=previous["marker"])
        if previous.get("launch_contract") == "codex-task-v1" and "task_id" not in previous:
            # Reusing an old child must preserve its initial launch commitment.
            binding.pop("task_id")
        if not shared:
            task["isolation"] = session_workspace.rebase(root, workspace, task, previous["baseline"],
                                                         preparation=previous.get("preparation"))
    elif shared:
        workspace = root
    else:
        workspace = location(root, pm) / marker
        if data.get("codex_resume"):
            workspace = session_workspace.allocate(root, location(root, pm).parent.parent, marker)
        require(not workspace.is_relative_to(root), "native workspace must be outside the project")
        task["isolation"] = session_workspace.create(root, workspace, task)
    binding.update(workspace=str(workspace))
    if browser_scratch:
        scratch = workspace.with_name(marker + ".browser")
        scratch.mkdir(mode=0o700)
        binding.update(native_settlement=True, browser_scratch=str(scratch))
    if data.get("codex_resume"):
        binding["codex_resume"] = True
    if host == "codex":
        if binding["reuse"] and previous.get("launch_contract"):
            binding["launch_contract"] = previous["launch_contract"]
        elif not binding["reuse"] and "task_name" in fields:
            binding["launch_contract"] = "codex-task-v1"
    task.update(status="starting", binding=binding)
    launch = dict(id=task["id"], **binding, prompt=session_native.prompt(marker, kind))
    if binding.get("launch_contract") and not binding["reuse"]:
        launch["task_name"] = session_native.codex_task_name(binding)
    if "cwd" in fields and not binding["reuse"]:
        launch["workspace_arguments"] = {"cwd": str(workspace)}
    elif data.get("codex_resume"):
        launch["cli_arguments"] = ["--cd", str(workspace), "resume", pm.partition(":")[2]]
        if not binding["reuse"]:
            args = dict(profile["native_arguments"], task_name=launch["task_name"], message=launch["prompt"])
            launch["app_server_turn"] = host_dispatch.codex_spawn_turn(pm, workspace, args, events=events)
            if browser_scratch:
                launch["app_server_turn"]["runtimeWorkspaceRoots"] = [str(workspace)]
                launch.pop("cli_arguments", None)
    if host == "codex" and binding["reuse"] and binding.get("codex_resume"):
        text = host_dispatch.codex_reuse_prompt(binding["agent"], launch["prompt"], events)
        launch["app_server_turn"] = host_dispatch.codex_turn(pm, workspace, text)
    if shared and binding.get("launch_contract"):
        launch.update(host_dispatch.shared_turn(pm, binding, launch["prompt"],
                                                task_name=launch.get("task_name"), events=events))
    return launch


def _owner(pm, task):
    return f"{pm}/{task['id']}/{task['revision']}/{task.get('generation', 'joint')}"


def _hold(root, pm, state, task, save):
    locks = exclusive_locks(_locks(task))
    if not locks:
        return
    owner = _owner(pm, task)
    guard = dict(owner=owner, token=secrets.token_hex(32))
    state["recover_guard"] = guard
    save()
    write_guard.acquire(root, owner, locks, token=guard["token"])
    task["guard"] = state.pop("recover_guard")


def _release_record(task, data):
    """The PM may report observed host release. Never infer release from silence."""
    decision = data.get("release")
    require(isinstance(decision, dict) and decision.get("marker") == task["binding"]["marker"]
            and isinstance(decision.get("evidence"), str) and decision["evidence"].strip(),
            "identify the current handoff and supply observed host release evidence", code=Fault.PENDING)
    task.setdefault("releases", []).append(dict(marker=decision["marker"], evidence=decision["evidence"],
                                               source="pm", generation=task.get("generation")))


def _finish_stop(root, pm, state, task, save, data=None):
    if data is not None and "release" in data:
        _check_guard_owner(root, pm, task)
        _release_record(task, data)
    else:
        stamp = _verify_stop(root, pm, task)
        if guard := task.get("guard"):
            guard["stop"] = dict(stamp=stamp, status=task["status"], marker=task["binding"]["marker"], result="STOPPED")
        else:
            require(stamp == session_native.stop_stamp(pm, task["binding"]), "stop evidence changed")
    task["status"] = task.pop("after_stop", "failed")
    task.pop("resource_pending", None)
    if task["binding"]["kind"] == "reviewer":
        runtime = task.get("reviewer_runtime", {})
        runtime.pop("native_stop_pending", None)
        if task["status"] == "failed" and "finding" not in runtime:
            task["review_stopped"] = True
    _release(state, task)


def _abandon_reservation(root, pm, state, task, data):
    """普通 abandon 与自动恢复共用状态转移和同一代停写保护事务。"""
    release = data.get("release")
    marker = data.get("marker", release.get("marker") if isinstance(release, dict) else None)
    require(task["status"] == "starting" and marker == task["binding"]["marker"],
            "only this unbound reservation can be abandoned")
    if task["binding"].get("shared_workspace") or task.get("guard"):
        _check_resources(root, task)
        _release_record(task, data)
    _release(state, task)
    if task.get("members"):
        task["status"] = "abandoned"
    else:
        prior = task.pop("binding")
        task["status"] = "queued" if prior["kind"] != "reviewer" or task.get("reverify") else "awaiting_qa"
        if task["status"] == "queued":
            task.pop("depends_on_versions", None)


def _release(state, task):
    if "guard" in task:
        state["recover_guard"] = task.pop("guard")


def _observe_result(root, pm, task, verdict, data):
    """Check release claims before importing receipts, landing files or publishing prototypes."""
    if "release" in data:
        _check_guard_owner(root, pm, task)
        _release_record(task, data)
    return session_native.observe(root, pm, task["binding"], verdict, data,
        resource_protection=bool(task.get("guard")), approved_commands=task["commands"])


def _release_result(root, pm, state, task, runtime, *, status, data):
    guard = task.get("guard")
    if guard:
        _check_resources(root, task)
        require(guard["owner"] == _owner(pm, task), "wrong resource owner")
    if "release" not in data and (guard or runtime.get("write_pending")):
        stamp = runtime.get("protection_stamp")
        if runtime.get("write_pending") or not stamp or stamp != session_native.stop_stamp(pm, task["binding"]):
            task.update(resource_pending=True, after_stop=task["status"], status="stopping")
            return
        guard["stop"] = dict(stamp=stamp, status=status, marker=task["binding"]["marker"],
                             result=runtime.get("protection_result"))
    _release(state, task)


def _record_rejection(root, pm, state, task, runtime, data):
    task["reviewer_runtime"] = runtime
    task["status"] = "failed"
    if issue := session_acceptance.rejection(task, runtime):
        task["review_issue"] = issue
    _release_result(root, pm, state, task, runtime, status="reviewing", data=data)


def _recover(root, state, save, *, reconcile=False):
    # Published before acquire or after a terminal event. Recheck stop evidence even after a crash.
    if "recover_guard" in state:
        pending = state["recover_guard"]
        require(isinstance(pending, dict) and {"owner", "token"} <= pending.keys()
                and pending.keys() <= {"owner", "token", "stop"}
                and isinstance(pending["owner"], str) and pending["owner"].startswith(state["identity"][2] + "/")
                and isinstance(pending["token"], str) and re.fullmatch(r"[0-9a-f]{64}", pending["token"]),
                "invalid recovery guard reference", code=Fault.CORRUPT)
        guard = dict(pending)
        stop = guard.pop("stop", None)
        # 仅结算已记录的原代；若它已经释放，即使同 owner 的新代持有资源，
        # 本任务仍可完成事务回读。原代存在性与释放在同一保护锁内核对。
        if "stop" not in pending:
            write_guard.release(root, **guard, stopped=True, settled_ok=True)
        else:
            pm = state["identity"][2]
            jobs = [t for t in session_integration.jobs(state["tasks"]) if _owner(pm, t) == guard["owner"]]
            require(len(jobs) == 1 and isinstance(stop, dict) and "stamp" in stop and "status" in stop,
                    "invalid recovery stop reference", code=Fault.CORRUPT)
            job, = jobs
            failed_stop = False

            def recheck(row):
                nonlocal failed_stop
                try:
                    if "reservation" in stop:
                        proof, binding = stop["reservation"], stop["binding"]
                        probe = dict(binding, **{k: proof[k] for k in ("agent", "thread") if k in proof})
                        session_native.verify_protection(root, pm, probe, result="STOPPED")
                    else:
                        probe = job["binding"]
                        require(stop.get("marker", probe["marker"]) == probe["marker"], "stale resource protection generation")
                        require(stop["stamp"] == session_native.stop_stamp(pm, probe),
                                "native stop evidence changed during recovery")
                        session_native.verify_protection(root, pm, probe, result=stop.get("result"))
                    require(stop["stamp"] == session_native.stop_stamp(pm, probe),
                            "native stop evidence changed during recovery")
                except TaskGraphError:
                    failed_stop = True
                    raise

            try:
                write_guard.release(root, **guard, stopped=True, locks=_locks(job), recheck=recheck,
                                    settled_ok=True)
            except TaskGraphError:
                # 损坏的保护库存或代次归属不能当作停止证据变化结算。
                if not failed_stop:
                    raise
                if "reservation" in stop:
                    job.update(guard=guard, binding=stop["binding"], status=stop["status"])
                    if stop["dependencies"] is not None:
                        job["depends_on_versions"] = stop["dependencies"]
                else:
                    job.update(guard=guard, after_stop=job["status"], status="stopping", resource_pending=True)
                del state["recover_guard"]
                save()
                if reconcile:
                    # The caller immediately checks each restored owner against the new evidence.
                    return
                raise
        del state["recover_guard"]
        save()


def _review_packet(root, task, binding):
    """One delivery only. An index for QA, never an authorization or a receipt."""
    path = session_native.activation_path(binding).with_suffix(".review.json")
    delivery = task["delivery"]
    packet = dict(marker=binding["marker"], reviewer=binding["agent"], thread=binding["thread"],
                  workspace=binding["workspace"], approval=task["approval"],
                  source_baseline=task["source_baseline"], git_bases=task["git_bases"],
                  writer=task["writer"], writer_workspace=task["writer_workspace"],
                  delivery=delivery, native_transcript_paths=[str(root / r["path"]) for r in delivery["runs"]])
    return path, packet


def _isolated_review_sections(root, task, packet):
    # 保留历史交接的完整字段；大包还需独立核对文档、适配器与历史意见。
    return dict(packet, review_context=_shared_review_context(root, {task["id"]: task}, task))


def _packet_originals(packet):
    return _review_original_files([dict(path=path, sha256=run["sha256"])
                                  for path, run in zip(packet["native_transcript_paths"],
                                                       packet["delivery"]["runs"], strict=True)])


def _isolated_review_handoff(root, pm, task, binding):
    path, packet = _review_packet(root, task, binding)
    sections = _isolated_review_sections(root, task, packet) if binding.get("browser_scratch") else None
    size = len(private_storage.plan_objects.body(sections or packet))
    if size > 30_000:
        # 页与激活文件使用同一隔离目录的同级原件，沿用宿主只读权限。
        reference = private_storage.store_review_handoff(path.parent, binding["marker"],
            sections or _isolated_review_sections(root, task, packet), plan_folder=location(root, pm), indexed=True)
        binding["review_handoff"] = reference
        binding["review_handoff_packet"] = True
        binding["shared_review_files"] = _packet_originals(packet)
        binding["review_originals_contract"] = "indexed-packet"
        return reference, None
    # 保留原件引用和完整性校验，compact 仅影响 PM 输出。
    body = private_storage.json_body(packet)
    private_storage.store_handoff(path, body, plan_folder=location(root, pm), native_limit=True)
    binding["review_packet_sha256"] = records.digest(body)
    binding["shared_review_files"] = _packet_originals(packet)
    binding["review_originals_contract"] = "packet-originals"
    return None, str(path)


def _review_sources(tasks, task):
    members = task.get("members")
    return [tasks[row["scope"]["id"]] for row in members] if members else [task]


def _review_changes(tasks, task):
    """Project each verified delivery, never the joint job's already-delivered baseline."""
    result = []
    for source in _review_sources(tasks, task):
        delivery = source["delivery"]
        before = source["source_baseline"]["files"]
        after = delivery["snapshot"]["files"]
        files = {path: dict(before=before.get(path), after=after.get(path)) for path in delivery["changed"]}
        result.append(dict(task_id=source["id"], approval=source["approval"]["digest"],
                           files=files, repositories=delivery["repositories"]))
    return result


def _shared_review_context(root, tasks, task):
    """Describe the verified pre-projection state without granting any new read paths."""
    result = []
    for source in _review_sources(tasks, task):
        adapter = source["source_baseline"]["adapter"]
        row = dict(task_id=source["id"], approval=source["approval"]["digest"],
                   adapter=source.get("adapter", "project.yaml"), adapter_sha256=adapter[0] if adapter else None,
                   standards=session_protected.review_catalog(root, source),
                   document_baseline=source["document_baseline"],
                   approved_draft_sha256={k: records.digest(v.encode()) for k, v in source.get("drafts", {}).items()},
                   writer_skills=source.get("writer_runtime", {}).get("skills_read", []))
        if source.get("prior_review_finding"):
            row["previous_finding_untrusted"] = source["prior_review_finding"]
        result.append(row)
    return result


def _claude_review_scope(tasks, task, binding, context):
    """Only approved review fields and already bound paths. Do not copy the plan or patch text."""
    fields = ("revision", "goal", "solution", "acceptance", "acceptance_items", "paths", "inputs", "acceptance_paths", "output_contracts",
              "commands", "audit_surfaces", "prototype", "document_paths", "controlled_document_projection")
    result = []
    for source, row in zip(_review_sources(tasks, task), context, strict=True):
        scope = source["approval"]["scope"]
        readable = row["adapter_sha256"] is not None and row["adapter"] in binding["shared_inputs"]
        result.append(dict(row, scope={key: scope[key] for key in fields if key in scope},
                           adapter_readable=readable))
    return result


def _shared_review_runs(root, pm, tasks, task):
    """Index every verified original of this PM's current delivery or joint members."""
    from lib.harness.qa import session_delivery
    if task.get("reverify"):
        return []
    joint = task.get("members")
    kinds = [("delivery", "writer"), ("review", "reviewer")] if joint else [("delivery", "writer")]
    result = []
    for source in _review_sources(tasks, task):
        for key, kind in kinds:
            session_delivery.validate_runs(root, source, source[key], kind, pm=pm)
            for run in source[key]["runs"]:
                # 保留历史回执原字段，仅将 QA 可读索引统一为原项目的绝对路径。
                path = session_delivery.transcript_path(root, run, pm=pm)
                result.append(dict(task_id=source["id"], kind=kind, command=run["command"],
                                   agent_id=run["agent_id"], path=str(path), sha256=run["sha256"],
                                   exit_code=run["exit_code"]))
    return result


def _review_original_files(originals):
    files = {row["path"]: row["sha256"] for row in originals}
    require(len(files) == len(originals), "duplicate review original receipts")
    return files


def _review_inventory(binding):
    """One content identity for the evidence index, independent of how the role read it."""
    fields = ("review_handoff", "review_handoff_packet", "review_packet_sha256",
              "shared_review_files", "review_originals_contract")
    return records.json_digest({key: binding[key] for key in fields if key in binding})


def verify_review_originals(root, pm, tasks, task):
    """Check actual originals and the inventory sent to QA, without replaying reads."""
    binding = task["binding"]
    reference = binding.get("review_handoff")
    paged_packet = binding.get("review_handoff_packet", False)
    small_packet = "review_packet_sha256" in binding
    indexed = "shared_review_files" in binding
    contract = binding.get("review_originals_contract")
    require(("review_handoff" not in binding or isinstance(reference, dict) and bool(reference))
            and type(paged_packet) is bool and (not paged_packet or bool(reference))
            and (not small_packet or not reference), "invalid frozen review handoff form")
    if "review_inventory" in task:
        require(_review_inventory(binding) == task["review_inventory"],
                "bound review original receipts differ; review handoff differs from frozen delivery")
    elif contract:
        # In-flight plans predate the inventory. Keep their declared receipt guarantees.
        require(indexed == (contract != "packet") and
                (not contract.startswith("indexed-") or reference and "index_path" in reference),
                "bound review original receipts differ from the original inventory")
    if small_packet or paged_packet:
        require(binding.get("codex_resume") and not binding.get("shared_workspace")
                and binding["kind"] == "reviewer" and not task.get("members") and not task.get("reverify"),
                "invalid isolated review handoff binding")
        packet, value = _review_packet(root, task, binding)
        if small_packet:
            body = private_storage.json_body(value)
            require(records.digest(body) == binding["review_packet_sha256"]
                    and private_storage.read_private_bytes(packet) == body, "review packet changed")
            if indexed:
                require(binding["shared_review_files"] == _packet_originals(value), "review packet original receipts changed")
        else:
            require(binding.get("shared_review_files") == _packet_originals(value), "review packet original receipts changed")
            private_storage.review_handoff_files(packet.parent, binding["marker"], reference,
                required_fields=private_storage.REVIEW_PACKET_FIELDS,
                expected_sections=_isolated_review_sections(root, task, value))
        # 即使旧单包没有原件索引，仍核对原始 Writer 回执而非以单包代替。
        _shared_review_runs(root, pm, tasks, task)
        return
    if task.get("reverify") or not task.get("delivery"):
        require(not reference and not indexed and contract is None, "unexpected review original receipts")
        return
    originals = _shared_review_runs(root, pm, tasks, task)
    complete = _review_original_files(originals)
    actual = binding.get("shared_review_files")
    if contract or reference:
        require(indexed and actual == complete, "bound review original receipts differ from current delivery")
    elif not indexed or actual != complete:
        # 历史共享内联由旧生成器只下发自动绝对路径；隔离内联原本没有此索引。
        # 仅兼容历史索引结构；实际回执始终从每份交付重新核对。
        shared_inline = binding.get("shared_workspace") and (pm.startswith("claude:") or
                        pm.startswith("codex:") and binding.get("launch_contract") == "codex-task-v1")
        from lib.harness.dispatch import session_auto_evidence
        auto_base = session_auto_evidence._base(root, pm)
        legacy = ({path: sha for path, sha in complete.items() if Path(path).parent.parent == auto_base}
                  if shared_inline else {})
        require(actual == (legacy or None) and indexed == bool(legacy),
                "bound review original receipts differ from historical delivery")
    if reference:
        folder = (location(root, pm) if binding.get("shared_workspace")
                  else session_native.activation_path(binding).parent)
        # The manifest covers every page, including the exact sections supplied at
        # dispatch. Compare the current originals directly, without rendering prompts.
        private_storage.review_handoff_files(folder, binding["marker"], reference,
            expected_sections={"review_runs": originals}, exact_sections=False)


def _compact_review_sections(task, binding, context, originals):
    """Produce the exact frozen shared/isolated joint evidence sections."""
    scope = task["approval"]["scope"]
    repositories = task.get("delivery", {}).get("repositories", [])
    fields = ("review_changes", "joint_baseline", "review_scope", "review_command_status")
    sections = {key: binding[key] for key in fields if key in binding}
    sections.update(scope=scope, review_context=context, review_runs=originals)
    # 仓库和成员改动已出现于冻结审查数据，仅在实际不同的情况下保留单独一份。
    if "joint_baseline" in sections:
        joint = dict(sections["joint_baseline"])
        if joint.get("member_changes") == sections.get("review_changes"):
            joint.pop("member_changes")
            joint["member_changes_section"] = "review_changes"
        sections["joint_baseline"] = joint
        same_repositories = joint.get("repositories") == repositories
    else:
        changes = sections.get("review_changes", [])
        same_repositories = len(changes) == 1 and changes[0].get("repositories") == repositories
    if not same_repositories:
        sections["repositories"] = repositories
    if "review_scope" in sections:
        # 原上下文按 task_id 和成员范围对应；成员投影仅重复身份，并保留适配器可读性与确切范围。
        by_id = {row["task_id"]: row for row in context}
        if all(item["task_id"] in by_id and all(item.get(key) == value for key, value in by_id[item["task_id"]].items())
               for item in sections["review_scope"]):
            sections["review_scope"] = [{key: item[key] for key in ("task_id", "scope", "adapter_readable")}
                                        for item in sections["review_scope"]]
    if sections.get("review_command_status") == [
            {key: row[key] for key in ("task_id", "kind", "command", "sha256", "exit_code")} for row in originals]:
        sections.pop("review_command_status", None)
    if scope.get("members") and sections.get("review_changes"):
        by_id = {member["scope"]["id"]: member["repositories"] for member in scope["members"]}
        projected = []
        for row in sections["review_changes"]:
            row = dict(row)
            if row.get("repositories") == by_id.get(row["task_id"]):
                row.pop("repositories")
                row["repositories_scope_member"] = row["task_id"]
            projected.append(row)
        sections["review_changes"] = projected
    return sections


def _compact_review_handoff(root, pm, task, binding, context, originals):
    """Externalize large QA data, keeping business originals mandatory."""
    sections = _compact_review_sections(task, binding, context, originals)
    # 小交接继续兼容原内联格式；阈值为角色、策略正文和原生 JSON 转义预留容量。
    if sum(len(private_storage.plan_objects.body(value)) for value in sections.values()) <= 30_000:
        return None
    plan_folder = location(root, pm)
    folder = (session_native.activation_path(binding).parent if binding.get("codex_resume")
              and not binding.get("shared_workspace") else plan_folder)
    reference = private_storage.store_review_handoff(folder, binding["marker"], sections, plan_folder=plan_folder, indexed=True)
    for key in ("review_changes", "joint_baseline", "review_scope", "review_command_status"):
        binding.pop(key, None)
    binding["review_handoff"] = reference
    binding["review_originals_contract"] = "indexed-pages" if "index_path" in reference else "pages"
    return reference


def _shared_codex_message(binding, instructions, scope, repositories, activation=None):
    info = {k: v for k, v in instructions.items() if k != "role_text"}
    message = ("Read the supplied handoff and applicable Skills. Keep private data local. "
               "Report actual checks, evidence, failures and gaps. ")
    if not info.get("activation_file"):
        message += activation + "\n"
    if binding["kind"] == "reviewer":
        message += ("Review originals, standards and changes independently without editing deliverables. "
                    "Report the verdict and findings for each acceptance item. ")
    payload = dict(scope=scope, instructions=info)
    if repositories is not None:
        payload["repositories"] = repositories
    message += json.dumps(payload, ensure_ascii=False)
    return message


@material_read_scope()
def _bind(root, pm, state, task, data, save):
    from lib.harness.qa import session_delivery
    require(task["status"] == "starting", "no prepared launch")
    binding = dict(task["binding"])
    agent = data.get("agent", binding.get("agent"))
    if "agent" not in data and not agent and binding.get("launch_contract") == "codex-task-v1":
        agent = "/root/" + session_native.codex_task_name(binding)
    require(isinstance(agent, str) and agent and "agent_id" not in data, "session-bind requires native instance id in field agent, not agent_id")
    require("mode" in binding["profile"], "abandon outdated reservation before dispatch")
    session_roles.verify_profile(root, pm, task, binding)
    if binding.get("shared_workspace"):
        from lib.harness.dispatch import shared_workspace
        _check_resources(root, task)
        shared_workspace.bind(root, task, binding)
        if binding["kind"] == "reviewer" and not task.get("reverify"):
            binding["review_changes"] = _review_changes(state["tasks"], task)
    if binding["reuse"]:
        require(agent == binding["agent"] and data.get("thread", binding["thread"]) == binding["thread"],
                "reused instance changed")
    else:
        require(isinstance(agent, str) and agent and agent not in state["agents"], "fresh native instance required")
    binding.update(agent=agent, thread=data.get("thread", binding.get("thread")))
    require(agent not in {pm, pm.partition(":")[2], "/root"}, "PM cannot act as the assigned worker")
    if binding["kind"] == "reviewer":
        require(agent != task.get("writer") and not any(
            agent == state["tasks"][member["scope"]["id"]].get("writer") for member in task.get("members", [])),
            "QA must be independent of implementation")
    if binding.get("thread"):
        require(isinstance(binding["thread"], str) and binding["thread"] != pm.partition(":")[2],
                "expected a child thread")
        if not binding["reuse"]:
            require(binding["thread"] not in state.get("threads", []), "independent child thread required")
            state.setdefault("threads", []).append(binding["thread"])
    observed = session_native.observe(root, pm, binding)
    if binding["kind"] == "reviewer" and task.get("members"):
        # 联合验收基线是全部成员交付后的合成快照，各成员原始改动仍来自各自回执。
        delivery = task["delivery"]
        binding["joint_baseline"] = dict(approval=task["approval"]["digest"],
                                         snapshot=delivery["snapshot"],
                                         repositories=delivery["repositories"],
                                         member_changes=_review_changes(state["tasks"], task),
                                         members=[dict(id=m["scope"]["id"], generation=m["generation"],
                                                       approval=m["approval"], review=m["review"])
                                                  for m in task["members"]])
    from lib.harness.dispatch import session_workspace
    session_workspace.unchanged(root, task, task["isolation"], workspace=Path(binding["workspace"]))
    shared_claude = pm.startswith("claude:") and binding.get("shared_workspace")
    shared_codex = pm.startswith("codex:") and binding.get("shared_workspace")
    originals, context = [], []
    sources = task["isolation"]["scope"].get("review_standards", {})
    if sources:
        binding["review_standards"] = {str(Path(binding["workspace"]) / path): digest
                                       for path, digest in sources.items()}
    if binding["kind"] == "writer" and task.get("ui") in {"prototype_only", "prototype_first"} and not sources:
        catalog = session_protected.review_catalog(root, task)
        if catalog.get("index_present") is False:
            from lib.documents.validate_project_docs import project_docs_layout
            _, layout = project_docs_layout(root, Path(task.get("adapter", "project.yaml")))
            required = set(task.get("inputs", ())) | set(task.get("paths", ()))
            if catalog["index_path"] not in required:
                binding["absent_catalog"] = catalog
                project_index = layout["project"]
                if project_index not in required and not os.path.lexists(root / project_index):
                    binding["absent_catalog"] = dict(catalog, absent_project_index=project_index)
    if (shared_claude or shared_codex) and binding["kind"] == "reviewer":
        if task.get("reverify"):
            adapter = task.get("adapter", "project.yaml")
            if adapter in binding["shared_inputs"]:
                snapshot = task["isolation"]["files"].get(adapter, [])
                binding["review_adapter"] = adapter if snapshot[:1] == ["file"] else ""
            if not sources:
                binding["absent_catalog"] = session_protected.review_catalog(root, task)
        else:
            context = _shared_review_context(root, state["tasks"], task)
            if shared_claude:
                binding["review_scope"] = _claude_review_scope(state["tasks"], task, binding, context)
        originals = _shared_review_runs(root, pm, state["tasks"], task)
        if not task.get("reverify"):
            binding["shared_review_files"] = _review_original_files(originals)
            binding["review_originals_contract"] = "inline"
        if shared_claude and originals:
            binding["review_command_status"] = [
                {key: row[key] for key in ("task_id", "kind", "command", "sha256", "exit_code")}
                for row in originals]
    compact_review = None
    review_packet = None
    if (shared_claude or shared_codex) and binding["kind"] == "reviewer" and not task.get("reverify"):
        compact_review = _compact_review_handoff(root, pm, task, binding, context, originals)
        if compact_review:
            context, originals = [], []
    if (binding.get("codex_resume") and pm.startswith("codex:") and binding["kind"] == "reviewer"
            and not task.get("reverify") and task.get("delivery")):
        if task.get("members"):
            binding["review_changes"] = binding["joint_baseline"]["member_changes"]
            joint_context = _shared_review_context(root, state["tasks"], task)
            joint_runs = _shared_review_runs(root, pm, state["tasks"], task)
            compact_review = _compact_review_handoff(root, pm, task, binding, joint_context, joint_runs)
            # 小交接保留内联 joint_baseline；新绑定同样完整核对所有成员原件。
            binding.pop("review_changes", None)
            binding["shared_review_files"] = _review_original_files(joint_runs)
            if not compact_review:
                binding["review_originals_contract"] = "inline"
                originals, context = joint_runs, joint_context
        else:
            compact_review, review_packet = _isolated_review_handoff(root, pm, task, binding)
    activation, (role_text, skills) = session_roles.bound_activation_bundle(binding)
    # 只记录已绑定实际包，不从交接文本或 PM 参数取得来源。原历史计划没有完整来源索引时
    # 保持其缺失状态，维护入口会保守保留已知旧版本而非推断已经空闲可清理。
    if session_roles.packaged_host(session_roles.PACKAGE) is not None:
        source = session_roles.read_file(session_roles.PACKAGE / "sources.json")
        require(source, "missing native binding runtime source")
        origin = str(session_roles.PACKAGE)
        digest = records.digest(source)
        state.setdefault("runtime_origins", {})[origin] = digest
    instructions = dict(role_text=role_text, skill_files=[path for path, _ in skills],
                        recipient=host_dispatch.recipient(pm, binding))
    if "joint_baseline" in binding:
        instructions["joint_baseline"] = binding["joint_baseline"]
    if compact_review:
        instructions["review_handoff"] = compact_review
    if review_packet:
        instructions["review_packet"] = review_packet
    if shared_codex or (shared_claude and (data.get("_compact_claude_bind") is True or compact_review)):
        path = location(root, pm) / (binding["marker"] + ".activation.txt")
        if shared_claude:
            binding["claude_shared_activation"] = str(path)
            binding["claude_activation_sha256"] = records.digest(activation.encode("utf-8"))
            instructions["first_read"] = {"file_path": str(path)}
        else:
            binding["shared_activation_file"] = str(path)
        private_storage.store_handoff(path, activation.encode("utf-8"), plan_folder=location(root, pm),
                                      native_limit=pm.startswith("codex:"))
        instructions["activation_file"] = str(path)
    if context:
        instructions["review_context"] = context
    if originals:
        instructions["review_runs"] = originals
    if binding.get("codex_resume"):
        # A sibling is outside the child's writable root, and never lands in the project.
        path = session_native.activation_path(binding)
        private_storage.store_handoff(path, activation.encode("utf-8"), plan_folder=location(root, pm), native_limit=True)
        instructions["activation_file"] = str(path)
    if binding["kind"] == "writer":
        if task.get("ui") in ("prototype_first", "prototype_only"):
            instructions["design_resource_env"] = session_native.design_resource_env(pm.partition(":")[0])
        if task.get("prototype_templates"):
            instructions["prototype_templates"] = session_delivery.bound_templates(task["prototype_templates"])
            if binding.get("shared_workspace"):
                binding["bound_template_digests"] = {
                    item["path"]: item["sha256"] for item in instructions["prototype_templates"]["assets"].values()}
        if task.get("rectifications"):
            prior = next((t for t in reversed(state["history"]) if t["id"] == task["id"]
                          and t["approval"]["digest"] == task["approval"]["digest"]
                          and t.get("delivery", {}).get("prototype_review") == task["rectifications"]["review"]["review_id"]), None)
            require(prior and session_delivery.delivery_current(root, prior), "stale prototype rectifications")
            instructions["rectifications"] = task["rectifications"]
        if not binding.get("shared_workspace"):
            _hold(root, pm, state, task, save)
    if not binding["reuse"]:
        state["agents"].append(agent)
    task["binding"] = binding
    if binding["kind"] == "reviewer":
        task["review_inventory"] = _review_inventory(binding)
    task[binding["kind"]] = agent
    task[binding["kind"] + "_workspace"] = binding["workspace"]
    if binding["kind"] == "writer":
        session_delivery.prepare(root, task)
        _check_resources(root, task)
        task["status"] = "writing"
    elif binding["kind"] == "consultant":
        task["status"] = "consulting"
    else:
        task["status"] = "reviewing"
    reply = dict(status=task["status"], activation=activation, runtime=observed, instructions=instructions, marker=binding["marker"], scope=task["approval"]["scope"],
                repositories=task.get("delivery", {}).get("repositories", []),
                approval=task["approval"]["digest"])
    if compact_review:
        # PM 回执和原生续发同用不可变清单；完整原批准仍在计划内。
        reply.pop("repositories")
        if len(private_storage.plan_objects.body(reply["scope"])) > 8_000:
            reply["scope"] = {"id": task["id"], "revision": task["revision"], "review_handoff": compact_review}
    if binding.get("shared_workspace") and pm.startswith("codex:"):
        if binding.get("launch_contract"):
            message = _shared_codex_message(binding, instructions, reply["scope"], reply.get("repositories"), activation)
            reply.update(host_dispatch.shared_turn(pm, binding, message))
    elif binding.get("browser_scratch"):
        instructions["browser_scratch"] = binding["browser_scratch"]
        if not compact_review:
            instructions["review_context"] = _shared_review_context(root, state["tasks"], task)
        message = (_shared_codex_message(binding, instructions, reply["scope"], reply.get("repositories"))
                   + "\nPerform the independent real browser check on the isolated original bytes. "
                   "Confirm the input file digest before and after, use TMPDIR in browser_scratch, "
                   "and close the browser. Leave all copied project inputs unchanged. "
                   "Read all bound review data and original receipts before the final checks. "
                   "Report findings and the actual verdict for each criterion.")
        args = dict(target=binding["agent"], message=message)
        text = ("Use collaboration.followup_task once with the exact fields below. "
                "Wait for the same Reviewer to finish; no other actions. "
                + json.dumps(args, ensure_ascii=False, separators=(",", ":")))
        reply["app_server_turn"] = dict(host_dispatch.codex_turn(pm, binding["workspace"], text),
                                        runtimeWorkspaceRoots=[binding["workspace"]])
    elif binding.get("codex_resume") and binding["kind"] in {"reviewer", "consultant"}:
        message = _shared_codex_message(binding, instructions, reply["scope"], reply.get("repositories"), activation)
        reply.update(host_dispatch.shared_turn(pm, binding, message))
    return reply


def _control(root, pm, state, task, action):
    status = task["status"]
    require(status not in {"closed", "consulted", "reverified", "cancelled", "documenting", "stopping"}, "cannot control this phase")
    require(status != "starting" or not task.get("guard"), "abandon shared reservation with native stop evidence first")
    if action == "resume":
        require(status == "paused", "not paused")
        _verify(root, pm, task)
        session_inception.verify_current_decision(root, pm, task, state["tasks"], controls=state.get("decision_controls"))
    state.setdefault("decision_controls", {})[secrets.token_hex(16)] = dict(
        task=task["id"], action=action, actor=pm, approval=task["approval"]["key"])
    target = {"pause": "paused", "cancel": "cancelled", "resume": "queued"}[action]
    if action == "pause":
        if status == "awaiting_visual":
            task.pop("visual_preview", None)
        if status in {"accepted", "awaiting_qa", "awaiting_preparation", "awaiting_visual", "failed"}:
            task["resume_status"] = status
        elif not task.get("reverify") and task.get("binding", {}).get("kind") == "reviewer":
            task["resume_status"] = "awaiting_qa"
    if action == "resume":
        target = task.pop("resume_status", target)
    if status in {"consulting", "writing", "reviewing"}:
        task.update(status="stopping", after_stop=target)
    else:
        task.pop("binding", None)
        if target == "queued":
            task.pop("depends_on_versions", None)
        task.update(status=target)



def _transition(root, pm, state, action, data, save):
    # Native automatic evidence fills only this operation's private payload.
    data = deepcopy(data)
    from lib.harness.dispatch import session_confirmation
    from lib.harness.qa import session_delivery
    if action in {"propose", "authorize"}:
        return _intake(root, pm, state, action, data)
    tasks = state["tasks"]
    require(isinstance(data.get("id"), str) and data["id"] in tasks,
            "session-" + action + " requires an existing task id in field 'id' from session-view"
            + ("; include native_fields (e.g. ['subagent_type'] on Claude or ['fork_turns','task_name'] on Codex), not task_id or role"
               if action == "start" else ""))
    task = tasks[data["id"]]
    status = task["status"]
    if action == "close" and status == "closed":
        require(task["projection"]["decision"] == data.get("controlled_document_projection"),
                "closed document decision differs")
        return dict(id=task["id"], status=status)
    if action == "integrate":
        return session_integration.transition(root, pm, state, task, data, save)
    if action not in {"stop", "abandon"}:
        session_integration.mutable(tasks, task)
    if action == "abandon":
        _abandon_reservation(root, pm, state, task, data)
    elif action in {"pause", "cancel", "resume"}:
        _control(root, pm, state, task, action)
    elif action == "stop":
        require(status in RECOVERABLE, "no active execution")
        _finish_stop(root, pm, state, task, save, data)
    elif action == "retry":
        session_inception.verify_current_decision(root, pm, task, tasks, controls=state.get("decision_controls"))
        if "review_only" in data:
            binding = task.get("binding", {})
            require(set(data) == {"id", "review_only"} and data["review_only"] is True
                    and session_integration.can_retry_review(tasks, task),
                    "review_only requires a failed independent review before joint review or document projection")
            _verify(root, pm, task)
            require(_dependencies(root, pm, tasks, task) and session_delivery.delivery_current(root, task),
                    "review_only requires current delivery, originals, dependencies and document baseline")
            from lib.harness.dispatch import session_workspace
            session_workspace.unchanged(root, task, task["isolation"], workspace=Path(binding["workspace"]))
            finding = task.get("reviewer_runtime", {}).get("finding") or task.get("prior_review_finding", "")
            # All gates precede mutation: rejection is archived, never rewritten as PASS.
            state["history"].append(deepcopy(task))
            task["prior_review_finding"] = finding
            task.pop("review_issue", None)
            for key in ("review", "binding", "reviewer", "reviewer_workspace", "reviewer_runtime", "review_stopped"):
                task.pop(key, None)
            task["generation"] += 1
            task["status"] = "awaiting_qa"
            return dict(id=task["id"], status=task["status"])
        if (status == "failed" and task.get("review_issue") in {"evidence_gap", "review_rejected"}
                and session_integration.can_retry_review(tasks, task)
                and session_delivery.delivery_current(root, task) and _dependencies(root, pm, tasks, task)):
            reason = data.get("rework_reason")
            require(isinstance(reason, str) and 0 < len(reason.strip()) <= 1024,
                    "Uncovered evidence or unclassified rejection with current delivery. Resolve the objection before review_only. "
                    "Revise approval for different commands. For an implementation defect supply rework_reason.")
        feedback = None
        if "feedback" in data:
            require(set(data) == {"id", "feedback"} and status == "awaiting_visual" and task.get("prototype_stage")
                    and session_delivery.delivery_current(root, task) and _dependencies(root, pm, tasks, task),
                    "current prototype delivery required for rectification")
            feedback = session_confirmation.rectifications(root, task, data["feedback"])
        require(feedback or status in {"failed", "awaiting_preparation"} or status in {"awaiting_qa", "awaiting_visual"} and (
                    not session_delivery.delivery_current(root, task) or not _dependencies(root, pm, tasks, task)
                    or status == "awaiting_visual" and not task.get("prototype_stage"))
                or status in {"closed", "accepted", "documenting", "consulted", "reverified"}
                and (not _valid(root, pm, tasks, task) or session_integration.failed(tasks, task)), "current result cannot be retried")
        _verify(root, pm, task)
        _release(state, task)
        state["history"].append(deepcopy(task))
        if (status in {"accepted", "closed"} and not session_integration.failed(tasks, task)
                and (not task.get("prototype_evidence") or task.get("prototype_stage"))
                and _dependencies(root, pm, tasks, task) and session_delivery.delivery_current(root, task)):
            task.pop("review", None)
            task.pop("acceptance_record", None)
            task.pop("binding", None)
            task.pop("reviewer_runtime", None)
            task.pop("visual_preview", None)
            task["generation"] += 1
            task["status"] = "awaiting_visual" if task.get("prototype_evidence") else "awaiting_qa"
            return dict(id=task["id"], status=task["status"])
        prior_templates = task.get("prototype_templates")
        if status == "failed":
            feedback = task.get("rectifications")
        approval = task["approval"]
        spec = deepcopy(approval["scope"])
        if session_delivery.refresh_prototype_check(root, pm, spec):
            original = session_inception._snapshot(root, pm, approval["scope"])
            decision = approval.get("decision") or user_decisions.seal(
                original, approval["event"], batch=approval.get("batch"))
            approval = dict(approval, **session_inception._snapshot(root, pm, spec), decision=decision,
                            inherited_from=approval.get("inherited_from", approval["digest"]))
        tasks[task["id"]] = task = dict(spec, approval=approval,
                                        generation=task["generation"], status="queued",
                                        idle_writer=task.get("idle_writer"))
        if prior_templates:
            task["prototype_templates"] = prior_templates
        if feedback:
            task["rectifications"] = feedback
            return dict(id=task["id"], status=task["status"], rectifications=feedback)
    else:
        _verify(root, pm, task)
        if action == "start":
            session_inception.verify_current_decision(root, pm, task, tasks, controls=state.get("decision_controls"))
        rejecting = action == "review" and data.get("verdict") == "FAIL"
        require(rejecting or _dependencies(root, pm, tasks, task), "dependency awaiting acceptance or changed")
        if action == "visual":
            if data.get("phase") == "prepare":
                require(status in {"awaiting_preparation", "awaiting_visual"} and task.get("prototype_stage")
                        and data.get("plan") == task["prototype_stage"]["plan"], "expected current staged plan")
                # Only the PM may prepare the managed link.
                _hold(root, pm, state, task, save)
                staged = deepcopy(task)
                try:
                    result = session_confirmation.prepare(root, staged, data["plan"])
                    _check_resources(root, task)
                except Exception:
                    _release(state, task)
                    _recover(root, state, save)
                    raise
                task.update(staged)
                task.pop("visual_preview", None)
                _release(state, task)
                # 旧确认仍属于其原审批和真实回执。只描述当前仍匹配的历史页面，
                # 本轮 visual_preview / confirm 仍按完整现行交付重新建立。
                for prior in reversed(state["history"]):
                    if (prior.get("id") == task["id"] and prior.get("approval", {}).get("digest") == task["approval"]["digest"]
                            and prior.get("review", {}).get("kind") == "visual"):
                        preserved = session_delivery.preserved_visual_pages(root, prior)
                        if preserved:
                            result["preserved_visual_pages"] = {name: proof for name, proof in preserved.items()
                                                                if name in task["prototype_evidence"]}
                        break
                return result
            return session_confirmation.visual(root, pm, state, task, data)
        if not task.get("reverify") and action in {"start", "bind"} and (status == "awaiting_qa" or
                status == "starting" and task["binding"]["kind"] == "reviewer"):
            require(session_delivery.delivery_current(root, task), "delivery changed before QA")
        if action == "consult":
            from lib.harness.dispatch import session_workspace
            require(status == "consulting", "no consultation in progress")
            if task["binding"].get("shared_workspace"):
                _check_resources(root, task)
            runtime = session_native.observe(root, pm, task["binding"], "CONSULTED", data)
            session_workspace.unchanged(root, task, task["isolation"], workspace=Path(task["binding"]["workspace"]))
            task.update(status="consulted", consultant_runtime=runtime)
            _release(state, task)
            return dict(id=task["id"], status="consulted", runtime=runtime)
        if action == "start":
            return _start(root, pm, state, task, data, save)
        if action == "bind":
            return _bind(root, pm, state, task, data, save)
        if action in {"deliver", "review"}:
            writer = action == "deliver"
            require(status == ("writing" if writer else "reviewing"), "late or misrouted result")
            verdict = "DELIVERED" if writer else _review_verdict(data)
            binding = task["binding"]
            shared = binding.get("shared_workspace")
            if shared:
                _check_resources(root, task)
                require("phase" not in data, "direct delivery requires native verification, not a patch phase")
            if verdict != "FAIL":
                require("mode" in binding["profile"], "old binding requires fresh execution")
                absent_project = binding.get("absent_catalog", {}).get("absent_project_index")
                if absent_project:
                    require(not os.path.lexists(root / absent_project),
                            "project index appeared during execution; recheck current project inputs")
                if not writer:
                    verify_review_originals(root, pm, tasks, task)
            prototype = writer and task.get("ui") in ("prototype_first", "prototype_only")
            if prototype:
                session_delivery.require_prototype_command(root, task, pm.partition(":")[0], shared=shared)
            runtime = _observe_result(root, pm, task, verdict, data)
            if verdict != "FAIL":
                if not writer:
                    _audit_review(task, runtime, session_delivery.ordered_runs(task["commands"], data.get("runs")))
                task[binding["kind"] + "_runtime"] = runtime
            from lib.harness.dispatch import session_workspace
            workspace = Path(task["binding"]["workspace"])
            if writer:
                _check_resources(root, task)
                # Direct shared delivery validates these runs in deliver(). Check
                # earlier only when staging a prototype or landing an isolated copy.
                if runtime.get("write_pending") and (prototype or not shared):
                    require("release" in data, "confirm writes ended before landing or publishing", code=Fault.PENDING)
                if prototype or not shared:
                    session_delivery.validate_runs(root, task, data, "writer")
                if shared and binding.get("host_permissions"):
                    task["isolation"] = session_workspace.writer_snapshot(root, task, task["isolation"])
                if prototype:
                    session_workspace.verify(workspace, task, task["isolation"], readonly=bool(shared))
                    task["prototype_stage"] = session_delivery.stage_prototype(workspace, task)
                    task["prototype_runs"] = dict(runs=deepcopy(data["runs"]))
                if shared:
                    session_workspace.unchanged(root, task, task["isolation"], workspace=workspace)
                    session_protected.check_patch_files(root, task)
                else:
                    session_workspace.land(root, workspace, task, task["isolation"])
                task["idle_writer"] = dict(task["binding"], baseline=task["isolation"],
                                           approval=task["approval"]["digest"],
                                           dependencies=task["depends_on_versions"])
                if task.get("prototype_stage"):
                    session_delivery.check_stage(root, task)
                    _, _, pages = session_delivery.prototype_scope(root, task)
                    task["idle_writer"]["preparation"] = dict(before=session_workspace.page_nodes(root, map(str, pages)))
                    task["status"] = "awaiting_preparation"
                    # Keep the landed writer receipt retriable even if publication fails.
                    result = dict(id=task["id"], status=task["status"], runtime=runtime,
                                  plan=task["prototype_stage"]["plan"])
                    try:
                        session_confirmation.sync_canvas(root, task)
                        result["canvas"] = "prepared"
                    except TaskGraphError as exc:
                        result.update(canvas="preparation_required", preparation_error=str(exc))
                    _release_result(root, pm, state, task, runtime, status=status, data=data)
                    return result
                session_delivery.deliver(root, task, data)
                task["status"] = "awaiting_qa"
                _release_result(root, pm, state, task, runtime, status=status, data=data)
                return dict(id=task["id"], status="awaiting_qa", runtime=runtime)
            elif verdict == "FAIL":
                _record_rejection(root, pm, state, task, runtime, data)
                result = dict(id=task["id"], status=task["status"], verdict="FAIL")
                if issue := task.get("review_issue"):
                    result["review_issue"] = issue
                return result
            else:
                session_workspace.unchanged(root, task, task["isolation"], workspace=workspace)
                if task.get("reverify"):
                    runs = session_delivery.validate_runs(root, task, data, "reviewer")
                    task.update(status="reverified", review=_reverification(root, task, runs))
                    _release_result(root, pm, state, task, runtime, status=status, data=data)
                    return dict(id=task["id"], status="reverified", review=task["review"]["sha256"], runtime=runtime)
                session_delivery.review(root, task, data)
                task["status"] = "accepted"
                _release_result(root, pm, state, task, runtime, status=status, data=data)
                return dict(id=task["id"], status="accepted", review=task["review"]["sha256"], runtime=runtime)
        elif action in {"documents", "close"}:
            checked = {}
            require(status in {"accepted", "documenting", "closed"} and _valid(root, pm, tasks, task, checked),
                    "independent acceptance required for this snapshot")
            session_integration.require_current(root, pm, tasks, task, checked)
            session_inception.verify_closeout_decision(root, pm, task, state.get("decision_controls"))
            paths = document_projection.paths(root, task.get("adapter", "project.yaml"),
                                              data["controlled_document_projection"])
            if action == "documents":
                planned = task["controlled_document_projection"]
                require(planned["change_type"] == "none" or planned == data["controlled_document_projection"],
                        "document decision changed")
                if status == "documenting":
                    require(task.get("pending_projection") == data["controlled_document_projection"],
                            "document decision changed")
                    return dict(id=task["id"], status=status)
                require(status == "accepted" and paths and paths <= task["document_baseline"].keys(),
                        "documents outside the pre-reviewed scope")
                task["document_generation"] = secrets.token_hex(32)
                task.update(status="documenting", pending_projection=data["controlled_document_projection"])
            else:
                if paths or status == "documenting":
                    require(task.get("pending_projection") == data["controlled_document_projection"],
                            "acquire the reviewed document scope first")
                session_delivery.close(root, task, data)
                _release(state, task)
                task.update(status="closed", acceptance_record=dict(
                    pm=pm, revision=task["revision"], generation=task["generation"],
                    approval=task["approval"]["digest"], review=task["review"]["sha256"],
                    documents=records.json_digest(data["controlled_document_projection"])))
        else:
            raise TaskGraphError("unknown session operation")
    return dict(id=task["id"], status=task["status"])


def _shared_parallel_message(root, pm, task, phase):
    """Reuse the bound shared authority without issuing another reservation."""
    binding = task["binding"]
    require(phase == "dispatch", "shared Writers dispatch directly after binding; no probe required")
    require(binding.get("launch_contract") == "codex-task-v1"
            and binding.get("shared_activation_file") and binding["kind"] == "writer"
            and binding["workspace"] == str(root) and task["isolation"].get("shared"),
            "expected a current managed shared Codex Writer")
    from lib.runtime.safe_text import read_material
    activation, (_, skills) = session_roles.bound_activation_bundle(binding)
    path = location(root, pm) / (binding["marker"] + ".activation.txt")
    require(str(path) == binding["shared_activation_file"] and read_material(path) == activation.encode(),
            "shared handoff changed")
    instructions = dict(recipient=host_dispatch.recipient(pm, binding),
                        activation_file=binding["shared_activation_file"])
    if task.get("prototype_templates"):
        from lib.harness.qa.session_delivery import bound_templates
        instructions["prototype_templates"] = bound_templates(task["prototype_templates"])
    if task.get("rectifications"):
        instructions["rectifications"] = task["rectifications"]
    if task.get("ui") in ("prototype_first", "prototype_only"):
        instructions["design_resource_env"] = session_native.design_resource_env("codex")
    instructions["skill_files"] = [path for path, _ in skills]
    message = _shared_codex_message(binding, instructions, task["approval"]["scope"],
                                    task.get("delivery", {}).get("repositories", []))
    return dict(target=binding["agent"], message=message)


def parallel_turn(root, pm, arguments, *, native_events=False):
    """Recheck a named set of live reservations without issuing new authority."""
    from lib.harness.dispatch import session_workspace
    if pm.startswith("codex:") and len(arguments) == 2 and arguments[0] == "stop":
        require(not native_events, "stop requires explicit acknowledgment")
        with _plan(root, pm, write=False) as (state, _):
            require(not state.get("recover_guard"), "pending guard recovery")
            task = state["tasks"].get(arguments[1])
            require(task and task["status"] in RECOVERABLE,
                    "expected an active bound instance")
            binding = task["binding"]
            require(binding.get("codex_resume") and binding.get("agent") and binding.get("thread"),
                    "expected a bound Codex instance")
            session_workspace.check_stop_copy(Path(binding["workspace"]), task["isolation"])
            return host_dispatch.codex_stop_turn(pm, binding)
    require(pm.startswith("codex:") and len(arguments) >= 2 and arguments[0] in {"probe", "dispatch"},
            "expected Codex probe or dispatch and one or more Writer IDs")
    phase, *ids = arguments
    require(len(set(ids)) == len(ids), "duplicate Writer ID")
    messages = []
    with _plan(root, pm, write=False) as (state, _):
        require(not state.get("recover_guard"), "pending guard recovery")
        tasks = state["tasks"]
        for name in ids:
            with material_read_scope():
                task = tasks.get(name)
                require(task and task["status"] == "writing" and _dependencies(root, pm, tasks, task),
                        "expected a current writing task")
                _verify(root, pm, task)
                binding = task["binding"]
                session_roles.verify_profile(root, pm, task, binding)
                _check_resources(root, task)
                workspace = Path(binding["workspace"])
                session_workspace.unchanged(root, task, task["isolation"], workspace=workspace)
                if binding.get("shared_workspace"):
                    messages.append(_shared_parallel_message(root, pm, task, phase))
                else:
                    messages.append(session_native.parallel_message(root, pm, task, phase))
        shared = all(tasks[name]["binding"].get("shared_workspace") for name in ids)
        require(shared or not any(tasks[name]["binding"].get("shared_workspace") for name in ids),
                "parallel Writers must use one workspace mode")
        for key in (("agent", "thread") if shared else ("workspace", "agent", "thread")):
            require(len({tasks[name]["binding"][key] for name in ids}) == len(ids),
                    "parallel Writers must have distinct identities and copies")
    return host_dispatch.codex_parallel_turn(pm, root, binding, messages, phase, shared=shared, events=native_events)


def _launch_kind(task):
    if task.get("solution_consultation"):
        return "consultant"
    return "writer" if _pending_writer(task) else "reviewer"


def _pending_writer(task):
    return task["status"] == "queued" and not task.get("solution_consultation") and not task.get("reverify")


def _active_writers(task, tasks):
    from lib.harness.task_graph.fields import paths_overlap
    return [other["id"] for other in tasks.values() if other["status"] in ACTIVE
            and other.get("binding", {}).get("kind") == "writer" and other["binding"].get("shared_workspace")
            and any(paths_overlap(a.casefold(), b.casefold()) for a in task["paths"] for b in other["paths"])]


def _blockers(root, task):
    return write_guard.conflicts(root, _locks(task))


def view(root, pm, *, recheck=False):
    from lib.harness.qa import session_delivery
    with _plan(root, pm, write=False) as (state, _):
        tasks = state["tasks"]
        summaries, checked = {}, {}
        result = []
        guards = write_guard.view(root)
        ready = []
        for task in tasks.values():
            status = task["status"]
            if (status in {"accepted", "documenting"} or recheck and status == "closed") and not _valid(root, pm, tasks, task, checked):
                status = "recheck_required"
            row = dict(id=task["id"], goal=task["goal"], revision=task["revision"], status=status,
                       dependencies=task.get("dependencies", []))
            if task.get("qa_dependencies"):
                row["qa_dependencies"] = task["qa_dependencies"]
            if task.get("reverify"):
                row["reverify"] = True
            if task.get("resource_pending"):
                row.update(resource_pending=True, recorded_status=task["after_stop"],
                           marker=task["binding"]["marker"], next_action=dict(action="stop", data=dict(id=task["id"])))
            if status == "stopping" and task.get("reviewer_runtime", {}).get("native_stop_pending"):
                row["verdict"] = "FAIL"
                row["next_action"] = dict(action="stop", data=dict(id=task["id"]))
                if task.get("review_issue"):
                    row["review_issue"] = task["review_issue"]
            if status == "failed":
                retry = dict(id=task["id"])
                # An interrupted reviewer has no verdict. A real rejection
                # still needs triage before selecting a review-only retry.
                if (task.get("review_stopped") and session_integration.can_retry_review(tasks, task)
                        and session_delivery.delivery_current(root, task)
                        and _dependencies(root, pm, tasks, task, checked)):
                    retry["review_only"] = True
                if task.get("review_issue"):
                    row["review_issue"] = task["review_issue"]
                    row["commands"] = task["commands"]
                # 只读复验没有 Writer 可返工；保持拒绝分类，同时可重新派发独立复验。
                if not task.get("review_issue") or task.get("reverify"):
                    row["next_action"] = dict(action="retry", data=retry)
            if status in {"awaiting_preparation", "awaiting_visual"} and task.get("prototype_stage"):
                row["plan"] = task["prototype_stage"]["plan"]
            if status == "awaiting_visual":
                row["prototype_evidence"] = task["prototype_evidence"]
                if not session_delivery.delivery_current(root, task):
                    row["status"] = "recheck_required"
            if status == "recheck_required" and task.get("review", {}).get("kind") == "visual":
                preserved = session_delivery.preserved_visual_pages(root, task)
                if preserved:
                    row["preserved_visual_pages"] = preserved
            if status == "consulted":
                row["consultation"] = task["consultant_runtime"]["consultation"]
            session_integration.describe(root, pm, tasks, task, row, summaries, checked, recheck=recheck)
            if status in {"queued", "awaiting_qa"}:
                conflicts = _blockers(root, task)
                if status == "awaiting_qa" and not session_delivery.delivery_current(root, task):
                    row["waiting_on"] = "delivery_changed"
                    row["status"] = "recheck_required"
                elif _pending_writer(task) and (overlap := _active_writers(task, tasks)):
                    row["waiting_on"] = overlap
                elif conflicts:
                    row["waiting_on"] = conflicts
                    if any(owner.startswith(pm + "/") or _pending_writer(task) and _historical_pm(pm, owner)
                           for owner in conflicts):
                        row["next_action"] = dict(action="recover", data={})
                elif not _dependencies(root, pm, tasks, task, checked):
                    row["waiting_on"] = "dependencies"
                else:
                    ready.append(task["id"])
            if status == "queued" and task.get("idle_writer"):
                row["reuse_agent"] = task["idle_writer"]["agent"]
            if status in ACTIVE:
                row["binding"] = task["binding"]
            if status in {"consulting", "writing", "reviewing", "accepted", "documenting"}:
                row["scope"] = task["approval"]["scope"]
                row["approval"] = task["approval"]["digest"]
            if "review" in task:
                row["review"] = task["review"]["sha256"]
            if status == "documenting":
                row["projection"] = task["pending_projection"]
            result.append(row)
        ready.sort(key=lambda name: tasks[name]["status"] != "awaiting_qa")
        return dict(tasks=result, ready=ready, proposals=list(state["proposals"]), guards=guards,
                    interrupted=bool(state.get("recover_guard")))


def _guard_owners(tasks):
    return {job["guard"]["owner"]: job for job in session_integration.jobs(tasks)
            if job.get("guard") and exclusive_locks(_locks(job)) and job["status"] in RECOVERABLE}


def _retained(owner, error):
    # Never include a failed tool payload, a guard token or private paths.
    reason = str(error) if isinstance(error, TaskGraphError) else (
        error.strerror if isinstance(error, OSError) and error.strerror else "malformed original binding or evidence")
    return dict(owner=owner, reason=reason, **fault_details(error))


def _check_guard_owner(root, pm, job):
    binding = job["binding"]
    if binding.get("shared_workspace") and binding["kind"] == "writer":
        isolation = job["isolation"]
        scope = isolation["scope"]
        paths = scope["paths"]
        approved = job["approval"]
        require(isolation["shared"] and isolation["root"] == [str(root), *private_storage.node_identity(root)]
                and approved["pm"] == pm and approved["project"] == [str(root), isolation["root"][1:]]
                and all(approved["scope"][key] == job[key] for key in ("id", "revision", "paths", "role"))
                and approved["scope"].get("locks", []) == _locks(job)
                and binding["workspace"] == str(root) == job["writer_workspace"]
                and job["writer"] == binding["agent"] and job["role"] == binding["profile"]["role"]
                and binding["shared_inputs"] == paths + scope["inputs"]
                and paths == sorted(job["paths"]),
                "original Writer identity, generation or scope changed")
    if (binding.get("shared_workspace") or binding["kind"] == "writer") and exclusive_locks(_locks(job)):
        guard = job.get("guard")
        require(guard and guard["owner"] == _owner(pm, job), "wrong guard owner or revision")
        write_guard.held(root, **guard, locks=_locks(job))


def _verify_stop(root, pm, job):
    _check_guard_owner(root, pm, job)
    binding = job["binding"]
    stamp = session_native.stop_stamp(pm, binding)
    session_native.observe(root, pm, binding, "STOPPED", resource_protection=bool(job.get("guard")))
    return stamp


def _recover_stopped(root, pm, state, save, *, conflicts=None):
    """Reconcile only this PM's exact, bound generations. Silence is not a stop."""
    recovered, retained = [], []
    if conflicts is None:
        # Explicit recovery concerns every bound job, even in a project
        # without exclusive resources. Never adopt an unbound launch.
        local = {_owner(pm, job): job for job in session_integration.jobs(state["tasks"])
                 if job["status"] in RECOVERABLE}
    else:
        local = _guard_owners(state["tasks"])
        blockers = write_guard.conflicts(root, conflicts) if local else ()
        local = {owner: local[owner] for owner in blockers if owner in local}
    for owner, job in local.items():
        try:
            _finish_stop(root, pm, state, job, save)
            save()
            _recover(root, state, save)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
            retained.append(_retained(owner, exc))
            if state.get("recover_guard"):
                raise
            continue
        recovered.append(owner)
    return dict(recovered=recovered, retained=retained)


def _historical_pm(pm, owner):
    other, _, name = owner.partition("/")
    if (pm.startswith("codex:") and other != pm and other.startswith("codex:")
            and host_events.SESSION_UUID.fullmatch(other[6:]) and name):
        return other


def _recover_archived(root, pm, blockers, result):
    """Read the original private binding only. Never transition another PM's plan."""
    for row in write_guard.view(root):
        owner = row["owner"]
        original = _historical_pm(pm, owner)
        if owner not in blockers or not original:
            continue
        try:
            require(not host_events._child_rollouts(original[6:]), "original PM still has a live rollout")
            with _plan(root, original, write=False, require_existing=True) as (state, _):
                job = _guard_owners(state["tasks"]).get(owner)
                require(job and _owner(original, job) == owner and job["status"] in {"writing", "stopping"},
                        "missing original bound Writer generation")
                binding = job["binding"]
                require(binding["kind"] == "writer" and binding.get("shared_workspace")
                        and binding["agent"] in state["agents"]
                        and row["generation"] == write_guard._digest(job["guard"]["token"]),
                        "original Writer identity, generation or scope changed")

                before = _verify_stop(root, original, job)

                def recheck(guard):
                    require(all(guard[k] == v for k, v in row.items() if k != "locks")
                            and before == session_native.stop_stamp(original, binding)
                            and not host_events._child_rollouts(original[6:]),
                            "guard or native stop evidence changed during recovery")
                    session_native.verify_protection(root, original, binding, result="STOPPED")
                    require(before == session_native.stop_stamp(original, binding),
                            "native stop evidence changed during recovery")

                write_guard.release(root, **job["guard"], stopped=True, locks=_locks(job), recheck=recheck)
            result["recovered"].append(owner)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
            result["retained"].append(_retained(owner, exc))


def change(root, pm, action, data, *, require_existing=False, expected_binding=None, report_feedback=True):
    require(action in ACTIONS and isinstance(data, dict), "invalid session action or payload")
    if action == "recover":
        require(not data, "recovery accepts no caller-supplied evidence")
        with _plan(root, pm, write=True, require_existing=require_existing) as (state, save):
            _recover(root, state, save, reconcile=True)
            result = _recover_stopped(root, pm, state, save)
            for job in session_integration.jobs(state["tasks"]):
                if job["status"] == "starting":
                    result["retained"].append(dict(owner=_owner(pm, job),
                        reason="check host launch before bind or abandon", next_action="inspect_reservation"))
            blockers = {owner for task in state["tasks"].values() if _pending_writer(task)
                        for owner in _blockers(root, task) if _historical_pm(pm, owner)}
        if blockers:
            _recover_archived(root, pm, blockers, result)
        # Refresh after releasing the plan lock. Start still checks actual ownership.
        status = view(root, pm)
        for row in status["tasks"]:
            step = row.get("next_action", {})
            if step.get("data", {}).get("review_only"):
                result.setdefault("next_actions", []).append(step)
            joint = row.get("integration", {})
            if joint.get("lead") == row["id"] and "next_action" in joint:
                result.setdefault("next_actions", []).append(joint["next_action"])
        return dict(result, ready=status["ready"])
    with _plan(root, pm, write=True, require_existing=require_existing) as (state, save):
        if expected_binding is None:
            _recover(root, state, save)
        task = state["tasks"].get(data.get("id")) if isinstance(data.get("id"), str) else None
        if expected_binding is not None:
            # The maintenance preview predates this write lock. A pending release
            # may belong to another task and must be left for explicit recovery.
            candidate = task.get("integration") if task and action == "integrate" else task
            require(candidate and candidate.get("binding") == expected_binding,
                    "original execution binding changed before recovery", code=Fault.CHANGED)
            require("recover_guard" not in state, "pending guard recovery changed before targeted recovery",
                    code=Fault.CHANGED)
        if action == "start" and task and task["status"] in {"queued", "awaiting_qa"}:
            _recover_stopped(root, pm, state, save, conflicts=_locks(task))
        event = data.get("phase") if action == "integrate" else action
        if action == "integrate" and task:
            task = task.get("integration")
        binding = (task or {}).get("binding", {})
        profile = binding.get("profile")
        try:
            result = _transition(root, pm, state, action, data, save)
            if event == "review" and data.get("verdict") == "PASS" and state["history"]:
                from lib.harness.qa import session_delivery
                session_delivery.check_review_history(task, state["history"])
        except TaskGraphError as exc:
            if report_feedback and profile and event in ("bind", "deliver", "review", "consult"):
                session_feedback.report(root, profile, "binding" if event == "bind" else "evidence",
                                        getattr(exc, "feedback", None))
            raise
        if task and task.get("resource_pending"):
            result.update(status="stopping", recorded_status=task["after_stop"], resource_pending=True,
                          marker=task["binding"]["marker"])
        save()
        _recover(root, state, save)
        reason = {"start": "requested", "bind": "awaiting_result", "deliver": "awaiting_result" if
                  result.get("verification_prompt") else "verified", "consult": "verified",
                  "review": "review_failed" if result.get("verdict") == "FAIL" else "verified",
                  "abandon": "abandoned", "stop": "stopped"}.get(event)
        if reason and report_feedback:
            profile = result.get("profile", profile)
            result["feedback"] = session_feedback.report(root, profile, reason, result.get("runtime"))
        return result



def stop_diagnostics(root, pm):
    """Bounded to this session. No QA replay, writes or lease recovery from Stop."""
    with _plan(root, pm, write=False) as (state, _):
        return frozenset(t["id"] for t in state["tasks"].values()
                         if t["status"] not in {"closed", "cancelled", "consulted", "reverified"})


def check_pm_stop(host):
    """A single bounded native Stop read. Never emit reminders or change session state."""
    import sys
    from uuid import UUID
    from lib.hosts.factory import packaged_host

    try:
        event = records.decode(sys.stdin.buffer.read1(65536))
        if (not isinstance(event, dict) or event.get("hook_event_name") != "Stop"
                or event.get("stop_hook_active") is not False or event.get("agent_id") is not None
                or event.get("agent_transcript_path") is not None
                or event.get("agent_type") not in ((None, "xy-workflow:pm") if host == "claude" else (None,))):
            return frozenset()
        session = event["session_id"]
        native = "CODEX_THREAD_ID" if host == "codex" else "CLAUDE_CODE_SESSION_ID"
        if (not isinstance(session, str) or str(UUID(session)) != session
                or os.environ.get(native, session) != session):
            return frozenset()
        cwd = Path.cwd()
        root = Path(os.environ.get("CLAUDE_PROJECT_DIR", str(cwd))) if host == "claude" else cwd
        if (str(cwd) != event["cwd"] or not cwd.is_relative_to(root)
                or root.resolve(strict=True) != root or packaged_host(expected=host) != host):
            return frozenset()
        return stop_diagnostics(root, host + ":" + session)
    except (ValueError, KeyError, AttributeError, TypeError, RecursionError, OSError, RuntimeError):
        return frozenset({"state_unavailable"})
