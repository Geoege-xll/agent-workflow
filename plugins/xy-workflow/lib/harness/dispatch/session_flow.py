"""One private PM plan. No project queue, cross-session ownership or worker polling."""
from contextlib import contextmanager
from copy import deepcopy
import errno
import json
import os
from pathlib import Path
import re
import secrets
import time

from lib.harness.dispatch import (
    admission, document_projection, private_storage, native_evidence,
    session_feedback, session_inception, session_protected, session_integration, session_native, session_roles, session_skills, write_guard,
)
from lib.harness.dispatch.session_native import require
from lib.harness.task_graph import records
from lib.harness.task_graph.fields import string_list
from lib.harness.task_graph.model import TaskGraphError
from lib.runtime.platform_fs import directory_lock, user_storage_root


ACTIONS = frozenset("propose authorize visual consult integrate start bind deliver review documents close pause cancel resume stop retry abandon".split())
FIELDS = frozenset("""additional_business_confirmation reverify request_id review_base_revisions standards_contract controlled_document_access standards_exceptions
solution_consultation task_type workflow_level surface_kind id revision goal role paths solution acceptance commands inputs adapter document_paths drafts
controlled_document_projection dependencies locks append ui prototype design_mode output_contracts solution_decisions
required_skills supplemental_skills skill_sources skill_triggers skill_commands audit_surfaces
qa_required_skills qa_supplemental_skills qa_skill_triggers qa_skill_commands""".split())
ACTIVE = {"consulting", "starting", "writing", "reviewing", "stopping"}
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")


def location(root, pm):
    name = records.digest(private_storage.json_body([str(root), pm]))
    return user_storage_root() / "workflows" / name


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
    try:
        plan["optional_feedback_directory"] = str(session_feedback.destination(
            root, pm.partition(":")[0], "xy-qa").parent)
    except (ValueError, OSError, RuntimeError, ImportError):
        plan["optional_feedback_directory"] = None
    if not prepare:
        return plan
    try:
        with _plan(root, pm, write=True):
            pass
        write_guard.prepare_directory()
    except OSError as exc:
        if exc.errno not in (errno.EROFS, errno.EPERM, errno.EACCES):
            raise
        raise TaskGraphError(json.dumps(dict(reason="session_permission_denied", errno=exc.errno,
            permission_plan=plan, next_action="Use read permissions before retrying. Grant only writable_roots."))) from exc
    return permissions(root, pm)


@contextmanager
def _plan(root, pm, *, write):
    folder = location(root, pm)
    identity = [str(root), private_storage.node_identity(root), pm]
    empty = dict(identity=identity, tasks={}, proposals={}, anchors={}, consumed=[], history=[], agents=[])
    require(not folder.is_relative_to(root) and not root.is_relative_to(folder.parent),
            "session state must be outside project")
    if not write and not os.path.lexists(folder):
        yield empty, None
        return
    for path in (folder.parent.parent, folder.parent, folder):
        if write:
            path.mkdir(mode=0o700, exist_ok=True)
        require(path.resolve(strict=True) == path and path.is_dir() and path.stat().st_uid == os.getuid()
                and not path.stat().st_mode & (0o022 if path == folder.parent.parent else 0o077),
                "unsafe session directory")
    with directory_lock(folder, shared=not write, deadline=time.monotonic()+5):
        file = folder / "plan.json"
        raw = private_storage.read_private_bytes(file)
        state = records.decode(raw) if raw is not None else empty
        require(state["identity"] == identity, "workspace or session changed")
        yield state, lambda: private_storage.save_json(file, state)


def _consume(state, event):
    require(event not in state["consumed"], "user instruction already applied")
    state["consumed"].append(event)


def _skill_scope(spec):
    session_skills.validate(spec)
    surfaces = string_list(spec.get("audit_surfaces", []), "audit_surfaces")
    require(len(surfaces) <= 64 and len(surfaces) == len(set(surfaces))
            and all(name.strip() == name and 0 < len(name) <= 128 and name.isprintable()
                    for name in surfaces), "invalid audit surfaces")
    scope = list(dict.fromkeys(("standards-conformance", *surfaces)))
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


def _audit_skills(profile, runtime):
    report = runtime.get("skill_evidence")
    keys = {"skills_used", "unavailable_required_skills", "covered_audit_surfaces", "uncovered_audit_surfaces"}
    require(isinstance(report, dict) and set(report) == keys, "missing Reviewer Skill evidence")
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


def _intake(root, pm, state, action, data, save):
    tasks = state["tasks"]
    if action == "propose":
        spec = data["task"]
        require(isinstance(spec, dict) and not set(spec) - FIELDS and ID.fullmatch(spec["id"]),
                "invalid session task")
        name = spec["id"]
        old = tasks.get(name)
        require(not old or old["status"] in {"closed", "consulted", "reverified", "cancelled", "paused", "failed"},
                "stop previous revision before replacement")
        require(spec["revision"] == (old["revision"] + 1 if old else 1), "stale task revision")
        require(all(t["id"] == name or t["goal"] != spec["goal"] or t["status"] == "cancelled"
                    for t in tasks.values()), "ambiguous duplicate goal")
        deps = string_list(spec.get("dependencies", []), "dependencies")
        string_list(spec.get("locks", []), "locks")
        require(isinstance(spec.get("request_id", name), str) and ID.fullmatch(spec.get("request_id", name)),
                "invalid request_id")
        if "reverify" in spec:
            require(spec["reverify"] is True and set(spec) <= set("""id revision role goal solution acceptance
                    reverify paths inputs commands adapter audit_surfaces qa_required_skills qa_supplemental_skills
                    qa_skill_triggers qa_skill_commands""".split()) and spec.get("paths") == []
                    and spec.get("role", "xy-qa") == "xy-qa"
                    and spec.get("adapter", "project.yaml") in ("project.yaml", ".awf/project.yaml")
                    and string_list(spec.get("inputs"), "inputs") and string_list(spec.get("commands"), "commands"),
                    "reverification requires read-only inputs and fresh checks")
            from lib.harness.qa.verification_inputs import _scope_path
            require(all(_scope_path(root, path).exists() for path in spec["inputs"]), "missing review input")
            spec = dict(spec, role="xy-qa")
        elif spec.get("solution_consultation") is True:
            require(set(spec) <= set("""id revision role goal solution acceptance paths commands inputs adapter append
                    solution_consultation task_type workflow_level surface_kind ui required_skills supplemental_skills
                    skill_sources skill_triggers dependencies""".split()), "consultation may not authorize work")
            spec = {"task_type": "read_only", "workflow_level": "Full", "commands": [], **spec}
        else:
            require(not {"task_type", "workflow_level", "surface_kind", "solution_consultation"} & spec.keys()
                    and spec.get("paths") and string_list(spec.get("commands"), "commands"),
                    "writer paths and checks required")
            document_projection.validate(spec["controlled_document_projection"])
            from lib.harness.qa import session_delivery
            session_delivery.prototype_scope(root, spec)
        session_protected.check_history(spec, [*tasks.values(), *state["history"]])
        pending = list(deps)
        seen = set()
        while pending:
            dep = pending.pop()
            require(dep != name and dep in tasks and not tasks[dep].get("solution_consultation")
                    and not tasks[dep].get("reverify"), "unknown or circular dependency")
            if dep not in seen:
                seen.add(dep)
                pending.extend(tasks[dep].get("dependencies", []))
        if not spec.get("reverify"):
            spec = dict(spec, role=session_roles.writer_role(root, spec))
        if spec.get("solution_consultation"):
            session_skills.validate(spec)
        else:
            spec = _skill_scope(spec)
        session_integration.validate_membership(root, tasks, spec)
        proposal = session_inception.propose(root, pm, spec, tasks)
        anchor = proposal["anchor"]
        if state["anchors"].setdefault(anchor, proposal["digest"]) != proposal["digest"]:
            state["anchors"][anchor] = None
            save()
            raise TaskGraphError("ambiguous proposal for this user turn")
        state["proposals"][name] = proposal
        return proposal
    name = data["id"]
    proposal = state["proposals"].pop(name)
    require(state["anchors"][proposal["anchor"]] == proposal["digest"], "ambiguous user proposal")
    spec = proposal["scope"]
    session_protected.check_history(spec, [*tasks.values(), *state["history"]])
    session_integration.validate_membership(root, tasks, spec)
    session_integration.mutable(tasks, spec)
    approval = session_inception.authorize(root, pm, spec, proposal, tasks)
    _consume(state, approval["key"])
    if name in tasks:
        old = tasks[name]
        session_integration.mutable(tasks, old)
        require(old["status"] in {"closed", "consulted", "reverified", "cancelled", "paused", "failed"} and not old.get("guard"),
                "previous execution has not stopped")
        state["history"].append(old)
    session_protected.remember(root, spec)
    tasks[name] = dict(spec, status="queued", approval=approval, generation=0)
    return dict(id=name, status="queued")


def _reverification(task, runs):
    from lib.harness.dispatch.task_admission import _digest
    evidence = dict(approval=task["approval"]["digest"], reviewer=task["reviewer"],
                    snapshot=_digest(task["isolation"]), runtime=task["reviewer_runtime"], runs=runs)
    return dict(evidence, sha256=_digest(evidence))


def _valid(root, pm, tasks, task):
    from lib.harness.qa import session_delivery
    try:
        _verify(root, pm, task)
        session_protected.check_history(task, tasks.values())
        if task.get("reverify"):
            from lib.harness.dispatch import session_workspace
            if task["status"] != "reverified":
                return False
            session_workspace.unchanged(root, task, task["isolation"])
            session_delivery.validate_runs(root, task, task["review"], "reviewer")
            return task["review"] == _reverification(task, task["review"]["runs"])
        if task["status"] == "consulted":
            from lib.harness.dispatch import session_workspace
            session_workspace.unchanged(root, task, task["isolation"])
            return bool(task["consultant_runtime"]["consultation"]) and _dependencies(root, pm, tasks, task)
        return (task["status"] in {"accepted", "documenting", "closed"}
                and (session_delivery.reviewed(root, task) if task["status"] == "documenting"
                     else session_delivery.current(root, task))
                and _dependencies(root, pm, tasks, task))
    except (TaskGraphError, OSError, KeyError):
        return False


def _dependencies(root, pm, tasks, task):
    return all(not tasks[name].get("solution_consultation") and not tasks[name].get("reverify")
               and _valid(root, pm, tasks, tasks[name])
               and task.get("depends_on_versions", {}).get(name, _version(tasks[name])) == _version(tasks[name])
               for name in task.get("dependencies", []))


def _version(task):
    return [task["revision"], task["generation"]]


def _verify(root, pm, task):
    scope = {k: task[k] for k in FIELDS if k in task}
    session_inception.verify(root, pm, scope, task["approval"])


# The adapter still waits for each child event and the normal Harness receipt.
# Only the redundant model-side wait is omitted on explicitly capable connections.
_EVENT_RETURN = ("Do not wait or poll. The client tracks completions and verifies receipts. "
                 "After all sends reply SENT only. Report any send error instead. ")


def _start(root, pm, state, task, data):
    events = data.get("native_events", False)
    require(events is False or (events is True and pm.startswith("codex:") and data.get("codex_resume") is True),
            "native completion events require a resident Codex app-server")
    status = task["status"]
    require(status in {"queued", "awaiting_qa"}, "not ready for a new native launch")
    writer = status == "queued" and not (task.get("solution_consultation") or task.get("reverify"))
    kind = "consultant" if task.get("solution_consultation") else "writer" if writer else "reviewer"
    active = [t for t in session_integration.jobs(state["tasks"]) if t["status"] in ACTIVE]
    admission.require_slot(data.get("capacity"), active, writer=writer)
    if status == "queued":
        if writer:
            from lib.harness.qa import session_delivery
            session_delivery.prototype_scope(root, task)
            require(not write_guard.conflicts(root, task["paths"], task.get("locks", [])), "write guard conflict")
            session_protected.remember(root, task)
        task["generation"] += 1
        task["depends_on_versions"] = {name: _version(state["tasks"][name])
                                       for name in task.get("dependencies", [])}
    from lib.harness.dispatch import session_workspace
    host = pm.partition(":")[0]
    fields = frozenset(string_list(data.get("native_fields", []), "native_fields"))
    mode = data.get("mode", "auto")
    if mode == "auto":
        mode = "injected" if host == "codex" and "agent_type" not in fields else "named"
    try:
        profile = session_roles.resolve(root, pm, task, kind, mode)
    except session_skills.MissingSkill as exc:
        session_feedback.report_missing(root, pm, task, kind, mode, missing=exc.skill_name)
        raise
    try:
        session_roles.check_options(profile, fields, data)
    except TaskGraphError:
        session_feedback.report(root, profile, "capability")
        raise
    marker = "xy-" + secrets.token_hex(16)
    binding = dict(marker=marker, kind=kind, profile=profile, reuse=False)
    previous = task.pop("idle_writer", None) if kind == "writer" else None
    if "reuse_agent" in data:
        require(previous and previous["agent"] == data["reuse_agent"]
                and previous["profile"] == profile
                and previous["approval"] == task["approval"]["digest"]
                and previous["dependencies"] == task["depends_on_versions"],
                "no compatible idle writer")
        require(bool(previous.get("codex_resume")) == bool(data.get("codex_resume"))
                and bool(previous.get("managed_worktree")) == bool(data.get("managed_worktree")),
                "retain the original workspace mode when reusing a writer")
        if previous.get("managed_worktree"):
            binding.update(managed_worktree=True, worktree_agent=previous["worktree_agent"],
                           worktree_call=previous["worktree_call"])
        workspace = Path(previous["workspace"])
        binding.update(reuse=True, agent=previous["agent"], thread=previous["thread"],
                       initial_marker=previous.get("initial_marker", previous["marker"]),
                       previous_marker=previous["marker"])
        task["isolation"] = session_workspace.rebase(root, workspace, task, previous["baseline"])
    else:
        workspace = location(root, pm) / marker
        if data.get("managed_worktree") or data.get("codex_resume"):
            workspace = session_workspace.allocate(root, user_storage_root(), marker)
        require(not workspace.is_relative_to(root), "native workspace must be outside the project")
        task["isolation"] = session_workspace.create(root, workspace, task)
    binding.update(workspace=str(workspace))
    if data.get("codex_resume"):
        binding["codex_resume"] = True
    if host == "codex":
        if binding["reuse"] and previous.get("launch_contract"):
            binding["launch_contract"] = previous["launch_contract"]
        elif not binding["reuse"] and "task_name" in fields:
            binding["launch_contract"] = "codex-task-v1"
    elif host == "claude" and not binding["reuse"] and data.get("managed_worktree"):
        binding["managed_worktree"] = True
    task.update(status="starting", binding=binding)
    launch = dict(id=task["id"], **binding, prompt=session_native.prompt(marker, kind))
    if binding.get("launch_contract") and not binding["reuse"]:
        launch["task_name"] = session_native.codex_task_name(binding)
    if "cwd" in fields and not binding["reuse"]:
        launch["workspace_arguments"] = {"cwd": str(workspace)}
    elif binding.get("managed_worktree"):
        if not binding["reuse"]:
            launch["workspace_arguments"] = {"isolation": "worktree"}
        launch["cli_arguments"] = ["--add-dir", str(workspace)]
    elif data.get("codex_resume"):
        launch["cli_arguments"] = ["--sandbox", "workspace-write" if kind == "writer" else "read-only",
                                   "-c", "sandbox_workspace_write.exclude_tmpdir_env_var=true",
                                   "-c", "sandbox_workspace_write.exclude_slash_tmp=true",
                                   "--cd", str(workspace), "resume", pm.partition(":")[2]]
        if not binding["reuse"]:
            args = dict(profile["native_arguments"], task_name=launch["task_name"], message=launch["prompt"])
            text = ("Use collaboration.spawn_agent once with exactly these fields. "
                    "No other actions. "
                    + (_EVENT_RETURN if events else "Wait for READY. Use the native completion if already received. ")
                    + json.dumps(args, ensure_ascii=False, separators=(",", ":")))
            launch["app_server_turn"] = session_native.codex_turn(pm, workspace, text, writable=kind == "writer")
    if host == "codex" and binding["reuse"] and binding.get("codex_resume"):
        text = ("Use collaboration.followup_task once with exactly these fields. No other actions. "
                + (_EVENT_RETURN if events else "Wait for READY only if the matching completion is missing. ")
                + json.dumps(dict(target=binding["agent"], message=launch["prompt"]),
                             ensure_ascii=False, separators=(",", ":")))
        launch["app_server_turn"] = session_native.codex_turn(pm, workspace, text, writable=True)
    return launch


def claude_worktree(root, pm, event):
    """Join a scoped Agent PreToolUse to WorktreeCreate without trusting a caller path."""
    from lib.harness.dispatch import session_workspace
    prompt_id = event.get("prompt_id")
    require(pm == "claude:" + event["session_id"] and not event.get("agent_id")
            and isinstance(prompt_id, str) and 0 < len(prompt_id) <= 128
            and event["cwd"] == str(root), "invalid Claude worktree owner")
    prepare = event["hook_event_name"] == "PreToolUse"
    require(prepare or event["hook_event_name"] == "WorktreeCreate", "unexpected worktree event")
    require(location(root, pm).is_dir(), "no managed session for this worktree")
    with _plan(root, pm, write=True) as (state, save):
        launches = [t for t in session_integration.jobs(state["tasks"])
                    if t["status"] == "starting" and not t["binding"]["reuse"]
                    and t["binding"].get("managed_worktree")]
        pending = [t for t in launches if t["binding"].get("worktree_prompt") == prompt_id]
        if prepare:
            args = dict(event["tool_input"])
            # Claude may explicitly serialize the default foreground option.
            if args.get("run_in_background") is False:
                del args["run_in_background"]
            require(event.get("tool_name") == "Agent" and not pending and event.get("tool_use_id"),
                    "expected one native worktree creation at a time")
            matches = [t for t in launches if t["binding"]["marker"] == args.get("description")]
        else:
            matches = pending
        require(len(matches) == 1, "missing or ambiguous workspace reservation")
        task = matches[0]
        binding = task["binding"]
        workspace = Path(binding["workspace"])
        require(workspace.name == binding["marker"] and not binding.get("worktree_agent")
                and (workspace.parent == location(root, pm) or session_workspace.external_copy(workspace)),
                "invalid or already assigned workspace")
        _verify(root, pm, task)
        session_workspace.unchanged(root, task, task["isolation"], workspace=workspace)
        if prepare:
            expected = dict(binding["profile"]["native_arguments"], isolation="worktree",
                            description=binding["marker"],
                            prompt=session_native.prompt(binding["marker"], binding["kind"]))
            require(args == expected and not binding.get("worktree_prompt"), "Claude worktree launch changed")
            binding.update(worktree_prompt=prompt_id, worktree_call=event["tool_use_id"])
        else:
            name = event["name"]
            require(re.fullmatch(r"agent-[a-zA-Z0-9_-]{1,128}", name)
                    and name[6:] not in state["agents"], "invalid worktree agent")
            binding["worktree_agent"] = name[6:]
            del binding["worktree_prompt"]
        save()
        return None if prepare else str(workspace)


def _hold(root, pm, state, task, save, paths, locks=()):
    owner = f"{pm}/{task['id']}/{task['revision']}/{task['generation']}"
    guard = dict(owner=owner, token=secrets.token_hex(32))
    state["recover_guard"] = guard
    save()
    write_guard.acquire(root, owner, paths, locks, token=guard["token"])
    task["guard"] = state.pop("recover_guard")
    write_guard.check(root, **guard)


def _release(state, task):
    if "guard" in task:
        state["recover_guard"] = task.pop("guard")


def _recover(root, state, save):
    # Published before acquire or after a verified terminal event. No running child owns these.
    if guard := state.get("recover_guard"):
        if any(row["owner"] == guard["owner"] for row in write_guard.view(root)):
            write_guard.release(root, **guard, stopped=True)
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
    return path, private_storage.json_body(packet)


def _bind(root, pm, state, task, data, save):
    from lib.harness.qa import session_delivery
    require(task["status"] == "starting", "no prepared launch")
    binding = dict(task["binding"])
    agent = data["agent"]
    require("mode" in binding["profile"], "abandon outdated reservation before dispatch")
    require(binding["profile"] == session_roles.resolve(root, pm, task, binding["kind"], binding["profile"]["mode"]),
            "native role configuration changed")
    activation, (role_text, skills) = session_roles.activation_bundle(binding["profile"], binding["marker"])
    instructions = dict(role_text=role_text, skill_files=[path for path, _ in skills])
    if binding["reuse"]:
        require(agent == binding["agent"] and data.get("thread") == binding["thread"],
                "reused instance changed")
    else:
        require(isinstance(agent, str) and agent and agent not in state["agents"], "fresh native instance required")
    binding.update(agent=agent, thread=data.get("thread"))
    observed = session_native.observe(root, pm, binding)
    from lib.harness.dispatch import session_workspace
    session_workspace.unchanged(root, task, task["isolation"], workspace=Path(binding["workspace"]))
    if (pm.startswith("claude:") and binding.get("managed_worktree")
            and data.get("_compact_claude_bind") is True):
        binding["claude_activation_file"] = True
    if binding.get("codex_resume") or binding.get("claude_activation_file"):
        # A sibling is outside the child's writable root, and never lands in the project.
        path = session_native.activation_path(binding)
        private_storage.store_bytes(path, activation.encode("utf-8"))
        instructions["activation_file"] = str(path)
        if binding.get("claude_activation_file"):
            instructions["first_read"] = {"file_path": str(path)}
        if (pm.startswith("codex:") and data.get("_compact_codex_bind") is True
                and binding["kind"] == "reviewer" and not task.get("reverify")
                and not task.get("members") and task.get("delivery")):
            packet, body = _review_packet(root, task, binding)
            private_storage.store_bytes(packet, body)
            binding["review_packet_sha256"] = records.digest(body)
            instructions["review_packet"] = str(packet)
    if binding["kind"] == "writer":
        _hold(root, pm, state, task, save, task["paths"], task.get("locks", []))
    if not binding["reuse"]:
        state["agents"].append(agent)
    task["binding"] = binding
    task[binding["kind"]] = agent
    task[binding["kind"] + "_workspace"] = binding["workspace"]
    if binding["kind"] == "writer":
        session_protected.check_inherited(root, task)
        session_delivery.prepare(root, task)
        write_guard.check(root, **task["guard"])
        task["status"] = "writing"
    elif binding["kind"] == "consultant":
        task["status"] = "consulting"
    else:
        task["status"] = "reviewing"
    return dict(status=task["status"], activation=activation, runtime=observed, instructions=instructions, marker=binding["marker"], scope=task["approval"]["scope"],
                repositories=task.get("delivery", {}).get("repositories", []),
                approval=task["approval"]["digest"])


def _control(root, pm, state, task, action):
    status = task["status"]
    require(status not in {"closed", "consulted", "reverified", "cancelled", "documenting", "stopping"}, "cannot control this phase")
    if action == "resume":
        require(status == "paused", "not paused")
        _verify(root, pm, task)
    verb = {"pause": "暂停", "cancel": "取消", "resume": "继续"}[action]
    event = native_evidence._actor(root, pm, pm.partition(":")[0],
                                    tuple(verb + name for name in (task["id"], task["goal"])))
    _consume(state, event["current"])
    target = {"pause": "paused", "cancel": "cancelled", "resume": "queued"}[action]
    if action == "pause":
        if status == "awaiting_visual":
            task.pop("visual_preview", None)
        if status in {"accepted", "awaiting_qa", "awaiting_visual", "failed"}:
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
    from lib.harness.qa import session_delivery
    if action in {"propose", "authorize"}:
        return _intake(root, pm, state, action, data, save)
    tasks = state["tasks"]
    task = tasks[data["id"]]
    status = task["status"]
    if action == "integrate":
        return session_integration.transition(root, pm, state, task, data, save)
    if action not in {"stop", "abandon"}:
        session_integration.mutable(tasks, task)
        if action not in {"cancel", "pause"}:
            session_protected.check_history(task, [*tasks.values(), *state["history"]])
    if action == "abandon":
        # An unbound, isolated READY reservation never acquired destination write authority.
        require(status == "starting" and data.get("marker") == task["binding"]["marker"],
                "only this unbound reservation can be abandoned")
        prior = task.pop("binding")
        task["status"] = "queued" if prior["kind"] != "reviewer" or task.get("reverify") else "awaiting_qa"
        if task["status"] == "queued":
            task.pop("depends_on_versions", None)
    elif action in {"pause", "cancel", "resume"}:
        _control(root, pm, state, task, action)
    elif action == "stop":
        require(status in {"consulting", "writing", "reviewing", "stopping"}, "no active execution")
        session_native.observe(root, pm, task["binding"], "STOPPED")
        task.update(status=task.pop("after_stop", "failed"))
        _release(state, task)
    elif action == "retry":
        require(status == "failed" or status in {"awaiting_qa", "awaiting_visual"} and (
                    not session_delivery.delivery_current(root, task) or not _dependencies(root, pm, tasks, task))
                or status in {"closed", "accepted", "documenting", "consulted", "reverified"}
                and (not _valid(root, pm, tasks, task) or session_integration.failed(tasks, task)), "current result cannot be retried")
        _verify(root, pm, task)
        _release(state, task)
        state["history"].append(deepcopy(task))
        if (status in {"accepted", "closed"} and not session_integration.failed(tasks, task)
                and _dependencies(root, pm, tasks, task) and session_delivery.delivery_current(root, task)):
            task.pop("review", None)
            task.pop("binding", None)
            task.pop("reviewer_runtime", None)
            task.pop("visual_preview", None)
            task["generation"] += 1
            task["status"] = "awaiting_visual" if task.get("prototype_evidence") else "awaiting_qa"
            return dict(id=task["id"], status=task["status"])
        tasks[task["id"]] = task = dict(task["approval"]["scope"], approval=task["approval"],
                                        generation=task["generation"], status="queued",
                                        idle_writer=task.get("idle_writer"))
    else:
        _verify(root, pm, task)
        require(_dependencies(root, pm, tasks, task), "dependency awaiting acceptance or changed")
        if action == "visual":
            from lib.harness.dispatch import session_confirmation
            return session_confirmation.visual(root, pm, state, task, data)
        if not task.get("reverify") and action in {"start", "bind"} and (status == "awaiting_qa" or
                status == "starting" and task["binding"]["kind"] == "reviewer"):
            require(session_delivery.delivery_current(root, task), "delivery changed before QA")
        if action == "consult":
            from lib.harness.dispatch import session_workspace
            require(status == "consulting", "no consultation in progress")
            runtime = session_native.observe(root, pm, task["binding"], "CONSULTED")
            session_workspace.unchanged(root, task, task["isolation"], workspace=Path(task["binding"]["workspace"]))
            task.update(status="consulted", consultant_runtime=runtime)
            return dict(id=task["id"], status="consulted", runtime=runtime)
        if action == "start":
            return _start(root, pm, state, task, data)
        if action == "bind":
            return _bind(root, pm, state, task, data, save)
        if action in {"deliver", "review"}:
            writer = action == "deliver"
            require(status == ("writing" if writer else "reviewing"), "late or misrouted result")
            verdict = "DELIVERED" if writer else data["verdict"]
            require(verdict in {"DELIVERED" if writer else "PASS", "FAIL"}, "invalid verdict")
            binding = task["binding"]
            if verdict != "FAIL":
                require("mode" in binding["profile"], "old binding requires fresh execution")
                if "review_packet_sha256" in binding:
                    packet, body = _review_packet(root, task, binding)
                    require(records.digest(body) == binding["review_packet_sha256"]
                            and private_storage.read_private_bytes(packet) == body, "review packet changed")
            runtime = session_native.observe(root, pm, binding, verdict, data if verdict != "FAIL" else None)
            if verdict != "FAIL":
                if not writer and task.get("audit_surfaces"):
                    require(binding["profile"].get("audit_surfaces") == task["audit_surfaces"],
                            "Reviewer scope changed")
                    _audit_skills(binding["profile"], runtime)
                task[binding["kind"] + "_runtime"] = runtime
            from lib.harness.dispatch import session_workspace
            workspace = Path(task["binding"]["workspace"])
            if writer:
                write_guard.held(root, **task["guard"])
                session_delivery.validate_runs(root, task, data, "writer")
                if task.get("ui") in ("prototype_first", "prototype_only"):
                    task["prototype_evidence"] = session_delivery.prototype_evidence(workspace, task)
                    verified = runtime.setdefault("skill_commands_verified", [])
                    if "xy-prototype-verify" not in verified:
                        verified.append("xy-prototype-verify")
                session_workspace.land(root, workspace, task, task["isolation"])
                session_delivery.deliver(root, task, data)
                task["idle_writer"] = dict(task["binding"], baseline=task["isolation"],
                                           approval=task["approval"]["digest"],
                                           dependencies=task["depends_on_versions"])
                _release(state, task)
                if task.get("ui") in ("prototype_first", "prototype_only"):
                    task["status"] = "awaiting_visual"
                    return dict(id=task["id"], status="awaiting_visual", runtime=runtime,
                                prototype_evidence=task["prototype_evidence"])
                task["status"] = "awaiting_qa"
                return dict(id=task["id"], status="awaiting_qa", runtime=runtime)
            elif verdict == "FAIL":
                task["status"] = "failed"
            else:
                session_workspace.unchanged(root, task, task["isolation"], workspace=workspace)
                if task.get("reverify"):
                    session_delivery.validate_runs(root, task, data, "reviewer")
                    task.update(status="reverified", review=_reverification(task, data["runs"]))
                    return dict(id=task["id"], status="reverified", review=task["review"]["sha256"], runtime=runtime)
                session_delivery.review(root, task, data)
                task["status"] = "accepted"
                return dict(id=task["id"], status="accepted", review=task["review"]["sha256"], runtime=runtime)
        elif action in {"documents", "close"}:
            require(status in {"accepted", "documenting"} and _valid(root, pm, tasks, task),
                    "independent acceptance required for this snapshot")
            session_integration.require_current(root, pm, tasks, task)
            paths = document_projection.paths(root, task.get("adapter", "project.yaml"),
                                              data["controlled_document_projection"])
            if action == "documents":
                planned = task["controlled_document_projection"]
                require(planned["change_type"] == "none" or planned == data["controlled_document_projection"],
                        "document decision changed")
                require(status == "accepted" and paths and paths <= task["document_baseline"].keys(),
                        "documents outside the pre-reviewed scope")
                _hold(root, pm, state, task, save, sorted(paths))
                task.update(status="documenting", pending_projection=data["controlled_document_projection"])
            else:
                if paths or status == "documenting":
                    require(task.get("pending_projection") == data["controlled_document_projection"],
                            "acquire the reviewed document scope first")
                    write_guard.held(root, **task["guard"])
                session_delivery.close(root, task, data)
                _release(state, task)
                task["status"] = "closed"
        else:
            raise TaskGraphError("unknown session operation")
    return dict(id=task["id"], status=task["status"])


def parallel_turn(root, pm, arguments, *, native_events=False):
    """Recheck a named set of live reservations without issuing new authority."""
    from lib.harness.dispatch import session_workspace
    if pm.startswith("codex:") and len(arguments) == 2 and arguments[0] == "stop":
        require(not native_events, "stop requires explicit acknowledgment")
        with _plan(root, pm, write=False) as (state, _):
            require(not state.get("recover_guard"), "pending guard recovery")
            task = state["tasks"].get(arguments[1])
            require(task and task["status"] in {"writing", "reviewing", "consulting", "stopping"},
                    "expected an active bound instance")
            binding = task["binding"]
            require(binding.get("codex_resume") and binding.get("agent") and binding.get("thread"),
                    "expected a bound Codex instance")
            # Read native history before constructing any follow-up; historical cwd drift is fatal.
            session_workspace.check_stop_copy(Path(binding["workspace"]), task["isolation"])
            turns, _, _ = session_native._codex(root, pm.partition(":")[2], binding["agent"],
                                                  binding["thread"], binding, stopping=True)
            require("STOPPED " + binding["marker"] not in turns, "verify the existing stop receipt")
            message = "Stop all activity. Use no tools. Reply exactly STOPPED " + binding["marker"]
            text = ("First call collaboration.followup_task exactly once with the following fields. "
                    "Never wait before sending. Then await only that child's new STOPPED response. "
                    "Return its exact acknowledgment. No other actions. "
                    + json.dumps(dict(target=binding["agent"], message=message),
                                 ensure_ascii=False, separators=(",", ":")))
            return session_native.codex_turn(pm, binding["workspace"], text,
                                             writable=binding["kind"] == "writer")
    require(pm.startswith("codex:") and len(arguments) >= 2 and arguments[0] in {"probe", "dispatch"},
            "expected Codex probe or dispatch and one or more Writer IDs")
    phase, *ids = arguments
    require(len(set(ids)) == len(ids), "duplicate Writer ID")
    messages = []
    with _plan(root, pm, write=False) as (state, _):
        require(not state.get("recover_guard"), "pending guard recovery")
        tasks = state["tasks"]
        for name in ids:
            task = tasks.get(name)
            require(task and task["status"] == "writing" and _dependencies(root, pm, tasks, task),
                    "expected a current writing task")
            _verify(root, pm, task)
            session_protected.check_history(task, [*tasks.values(), *state["history"]])
            session_protected.check_inherited(root, task)
            binding = task["binding"]
            profile = binding["profile"]
            require(profile == session_roles.resolve(root, pm, task, "writer", profile["mode"]),
                    "native role configuration changed")
            write_guard.check(root, **task["guard"])
            workspace = Path(binding["workspace"])
            session_workspace.unchanged(root, task, task["isolation"], workspace=workspace)
            messages.append(session_native.parallel_message(root, pm, task, phase))
        for key in ("workspace", "agent", "thread"):
            require(len({tasks[name]["binding"][key] for name in ids}) == len(ids),
                    "parallel Writers must have distinct identities and copies")
    # With a single new Writer, keep the parent available for further intake.
    finish = ("Return immediately after sending. Do not wait for the child. "
              if phase == "dispatch" and len(ids) == 1 else "Wait for all responses. Count each matching native completion once. "
              "Only wait again for outstanding targets. ")
    prompt = ("Use collaboration.followup_task once per existing target. Send all messages literally "
              "in this turn. Never spawn, edit or execute commands yourself. "
              + (_EVENT_RETURN if native_events else finish) + json.dumps(messages, ensure_ascii=False, separators=(",", ":")))
    return session_native.codex_turn(pm, root, prompt)


def view(root, pm):
    from lib.harness.qa import session_delivery
    with _plan(root, pm, write=False) as (state, _):
        tasks = state["tasks"]
        summaries = {}
        result = []
        guards = write_guard.view(root)
        ready = []
        for task in tasks.values():
            status = task["status"]
            if status in {"accepted", "closed", "documenting", "consulted", "reverified"} and not _valid(root, pm, tasks, task):
                status = "recheck_required"
            row = dict(id=task["id"], goal=task["goal"], revision=task["revision"], status=status,
                       dependencies=task.get("dependencies", []))
            if task.get("reverify"):
                row["reverify"] = True
            if status == "awaiting_visual":
                row["prototype_evidence"] = task["prototype_evidence"]
                if not session_delivery.delivery_current(root, task):
                    row["status"] = "recheck_required"
            if status == "consulted":
                row["consultation"] = task["consultant_runtime"]["consultation"]
            session_integration.describe(root, pm, tasks, task, row, summaries)
            if status in {"queued", "awaiting_qa"}:
                conflicts = (write_guard.conflicts(root, task["paths"], task.get("locks", []))
                             if status == "queued" and not task.get("solution_consultation") and not task.get("reverify") else [])
                if status == "awaiting_qa" and not session_delivery.delivery_current(root, task):
                    row["waiting_on"] = "delivery_changed"
                    row["status"] = "recheck_required"
                elif conflicts:
                    row["waiting_on"] = conflicts
                elif not _dependencies(root, pm, tasks, task):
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
                    inherited_protected_paths=session_protected.inherited(root), interrupted=bool(state.get("recover_guard")))


def change(root, pm, action, data):
    require(action in ACTIONS and isinstance(data, dict), "invalid session action or payload")
    with _plan(root, pm, write=True) as (state, save):
        _recover(root, state, save)
        task = state["tasks"].get(data.get("id")) if isinstance(data.get("id"), str) else None
        event = data.get("phase") if action == "integrate" else action
        if action == "integrate" and task:
            task = task.get("integration")
        binding = (task or {}).get("binding", {})
        profile = binding.get("profile")
        try:
            result = _transition(root, pm, state, action, data, save)
        except TaskGraphError as exc:
            if profile and event in ("bind", "deliver", "review", "consult"):
                session_feedback.report(root, profile, "binding" if event == "bind" else "evidence",
                                        getattr(exc, "feedback", None))
            raise
        save()
        _recover(root, state, save)
        reason = {"start": "requested", "bind": "awaiting_result", "deliver": "verified", "consult": "verified",
                  "review": "review_failed" if result.get("status") == "failed" else "verified",
                  "abandon": "abandoned", "stop": "stopped"}.get(event)
        if reason:
            profile = result.get("profile", profile)
            result["feedback"] = session_feedback.report(root, profile, reason, result.get("runtime"))
        return result



def stop_diagnostics(root, pm):
    """Bounded to this session. No QA replay, writes or lease recovery from Stop."""
    with _plan(root, pm, write=False) as (state, _):
        return frozenset(t["id"] for t in state["tasks"].values()
                         if t["status"] not in {"closed", "cancelled", "consulted", "reverified"})


def tool_status(root, pm, agent, cwd, event):
    """Claude managed workers never inherit a prior worker's permissions."""
    from lib.harness.dispatch import session_workspace
    with _plan(root, pm, write=False) as (state, _):
        if agent not in state["agents"]:
            if cwd.is_relative_to(location(root, pm).parent) or session_workspace.inside_external_copy(cwd):
                return "inactive"
            return None
        task = next((t for t in session_integration.jobs(state["tasks"])
                     if t.get("binding", {}).get("agent") == agent), None)
        if not task or str(cwd) != task["binding"]["workspace"] or task["status"] not in {"consulting", "writing", "reviewing"}:
            return "inactive"
        profile = task["binding"]["profile"]
        allowed = (("general-purpose",) if profile.get("mode") == "injected"
                   else (profile["selector"], profile["role"]))
        if event.get("agent_type") not in allowed:
            return "inactive"
        if not session_native.claude_tool_preferences(profile, event):
            return "preference_mismatch"
        if task.get("members"):
            session_integration.verify(root, pm, state["tasks"], task)
        else:
            session_protected.check_history(task, [*state["tasks"].values(), *state["history"]])
            _verify(root, pm, task)
        if not _dependencies(root, pm, state["tasks"], task):
            return "inactive"
        if task["status"] == "writing":
            write_guard.held(root, **task["guard"])
        tool = event.get("tool_name")
        args = event.get("tool_input", {})
        binding = task["binding"]
        if binding.get("claude_activation_file") and tool == "Read" and isinstance(args, dict):
            path = session_native.activation_path(binding)
            if args.get("file_path") == str(path):
                if set(args) != {"file_path"}:
                    return "no_match"
                expected = session_roles.activation(profile, binding["marker"])
                return "active" if private_storage.read_private_bytes(path) == expected.encode("utf-8") else "no_match"
        if task["status"] == "consulting":
            return "active" if session_native.consultation_read(profile, cwd, tool, args) else "no_match"
        if tool == "Skill":
            # 仅允许绑定实例调用已核实来源的同包技能，后续工具仍逐次独立授权。
            if not isinstance(args, dict) or set(args) != {"skill"} or not isinstance(args["skill"], str):
                return "no_match"
            name = args["skill"].removeprefix("xy-workflow:")
            if (args["skill"] != "xy-workflow:" + name or name not in session_skills.BUILTINS
                    or name not in profile.get("skills", [])):
                return "no_match"
            session_roles.instructions(profile)
            return "active"
        if tool in {"Read", "Glob", "Grep"}:
            return "active"
        if tool == "Bash" and args.get("command") in task["commands"] and not args.get("run_in_background"):
            return "active"
        if tool in {"Write", "Edit", "MultiEdit"} and task["status"] == "writing":
            if session_workspace.writable_target(cwd, task["isolation"], args.get("file_path")):
                return "active"
        return "no_match"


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
