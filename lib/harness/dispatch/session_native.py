"""Read only the current session's native child transcript. No pool or retained credentials."""
import re
import json
import os
import shlex
from pathlib import Path

from lib.runtime.safe_text import material_read_scope, read_file, read_material

from lib.harness.task_graph import records
from lib.hosts.dispatch_contract import (
    _claude_events, _codex_events, review_tool, settle_native_events,
)
from lib.hosts.native_processes import (
    codex_shell_output,
)
from lib.harness.task_graph.model import TaskGraphError, require
from lib.hosts.native_tools import (
    _claude_read, _read_status, _read_succeeded, _shell_read,
    native_read, tool_call_id, independent_effect, original_read_result, activation_read_result,
)


from lib.hosts.native_generation import (
    prompt, _initial, codex_task_name, _receipt, _control, _is_control,
    _codex, claude_tool_id, stop_stamp,
)
from lib.hosts import native_generation
from lib.skills import consultation_policy
from lib.skills.consultation_policy import design_page as _design_page


def _claude(root, owner, agent, binding, *, stopping=False):
    # 私有预检回执仍由核心持有，适配器只验证宿主的原件和归属。
    from lib.harness.dispatch import session_claude_guard
    return native_generation._claude(root, owner, agent, binding, stopping=stopping,
                                     validate_launch=session_claude_guard.launch)


def activation_path(binding):
    marker = binding["marker"]
    require(re.fullmatch(r"xy-[0-9a-f]{32}", marker), "invalid activation marker")
    return Path(binding["workspace"]).parent / (marker + ".activation.txt")


def _shared_file_paths(root, pm, binding, *, success=False):
    """Only the current managed PM directory can supply shared file authority."""
    from lib.harness.dispatch import private_storage, session_flow, session_roles
    shared = None
    for field, suffix in (("claude_shared_activation", ".activation.txt"),
                          ("shared_activation_file", ".activation.txt")):
        if field not in binding:
            continue
        claude = field == "claude_shared_activation"
        require(binding.get("shared_workspace") and
                (pm.startswith("claude:") and binding.get("claude_start") if claude else
                 pm.startswith("codex:") and binding.get("launch_contract") == "codex-task-v1")
                and re.fullmatch(r"xy-[0-9a-f]{32}", binding["marker"]),
                "shared file authority requires a current managed Codex binding")
        directory = session_flow.location(root, pm)
        expected = directory / (binding["marker"] + suffix)
        require(binding[field] == str(expected) and directory.resolve(strict=True) == directory
                and not expected.is_symlink(), "wrong shared authority file location")
        if success:
            saved = read_material(expected)
            if saved is not None:
                private_storage._require_private_file(expected, expected.lstat())
            if claude:
                shared = session_roles.shared_claude_bundle(binding, saved)
                continue
            bundle = session_roles.bound_activation_bundle(binding)
            package = session_roles.PACKAGE
            text = bundle[0]
            if saved != text.encode() and binding.get("host_permissions"):
                package = session_roles._retained_activation(binding["profile"], saved)
                bundle = session_roles.bound_activation_bundle(binding, package=package)
                text = bundle[0]
            require(saved == text.encode("utf-8"), "changed or missing shared authority file")
            # Attest the very bytes we just verified. Never re-render in the same observation.
            shared = package, bundle
    return shared


def stopped_reservation(root, pm, binding):
    """Recover a verifiable child identity without changing the reservation."""
    require(pm.startswith("codex:") and binding.get("launch_contract") == "codex-task-v1"
            and binding.get("shared_workspace") and not binding.get("reuse"),
            "review reservation pending; use the original native identity to bind or abandon")
    probe = dict(binding, agent="/root/" + codex_task_name(binding), thread=None, unbound_stop=True)
    observe(root, pm, probe, "STOPPED")
    return {key: probe[key] for key in ("agent", "thread", "marker")}


def unbound_stop(root, pm, binding, data):
    """Only no spawn or a verified idle, stopped instance permits abandonment."""
    if "agent" in data or "thread" in data:
        require(data.get("agent") and (data.get("thread") if pm.startswith("codex:") else data.get("thread") is None)
                and (not binding["reuse"] or (binding["agent"], binding["thread"]) == (data["agent"], data.get("thread"))),
                "provide the original child agent and thread to verify STOPPED")
        probe = dict(binding, agent=data["agent"], thread=data.get("thread"), unbound_stop=True)
        observe(root, pm, probe, "STOPPED")
        return
    native_generation.assert_no_launch(root, pm, binding)


def design_resource_env(host):
    """Only the verified physical root for read-only Skill commands, never a PM locator."""
    from plugins.runtime_store import plugin_data_root
    key = "PLUGIN_DATA" if host == "codex" else "CLAUDE_PLUGIN_DATA"
    if os.environ.get(key):
        return {key: str(plugin_data_root(host))}
    return {}


def parallel_message(root, pm, task, phase):
    """Recheck one idle Writer before the PM forwards any work."""
    from lib.harness.dispatch import session_roles
    require(phase in ("probe", "dispatch"), "unknown parallel dispatch phase")
    binding = task["binding"]
    agent, thread = binding["agent"], binding["thread"]
    marker, profile = binding["marker"], binding["profile"]
    require(binding.get("codex_resume") and not binding.get("reuse")
            and binding["kind"] == "writer" and binding.get("launch_contract") == "codex-task-v1",
            "expected a fresh managed Codex Writer")
    turns, events, _ = _codex(root, pm.partition(":")[2], agent, thread, binding, preflight=True)
    receipt = "BOUND " + marker
    ready = ["READY " + marker]
    require((turns == ready or phase == "dispatch" and turns == [*ready, receipt])
            and not any(kind == "call" for kind, _ in _codex_events(events)),
            "expected an idle Writer with matching no-tool acknowledgments")
    _runtime("codex", binding, events, False)
    if phase == "probe":
        return dict(target=agent, message="Use no tools. Do no work. Reply exactly " + receipt)
    path = activation_path(binding)
    activation, (_, skills) = session_roles.bound_activation_bundle(binding)
    require(read_file(path) == activation.encode("utf-8"), "bound activation changed")
    files = [str(path)] + [name for name, _ in skills]
    scope = json.dumps(task["approval"]["scope"], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    message = (
        f"PM verified {profile['role']} in {binding['workspace']}. "
        "Read activation then Skills in order, one functions.exec each. Substitute each quoted PATH:\n"
        '// @exec: {"max_output_tokens":50000}\n'
        'text(await tools.exec_command({cmd:"cat -- PATH",max_output_tokens:50000}));\n'
        f"Paths: {json.dumps([shlex.quote(p) for p in files], ensure_ascii=False)}. "
        "For ordinary references (rules.md, verification-scope.md), locate headings first, "
        "read applicable ranges including prerequisites and exceptions once, full text if required or unclear. "
        "Batch independent authorized reads only, checking each. Stay in scope. "
        "Use apply_patch or a direct command for edits. No shell heredocs: temporary directories are excluded. "
        'For each literal approved verification command use its own functions.exec: '
        'text(await tools.exec_command({cmd:"COMMAND"})); Never combine verification calls. '
        f"On success reply exactly DELIVERED {marker}. Approved task data: {scope}")
    if task.get("prototype_templates"):
        from lib.harness.qa.session_delivery import bound_templates
        message += " Verified read-only prototype_templates: " + json.dumps(bound_templates(task["prototype_templates"]))
    if task.get("ui") in ("prototype_first", "prototype_only"):
        message += " Only for selected-skills read if absent, stop on conflict: " + json.dumps(design_resource_env("codex"))
    if task.get("rectifications"):
        message += " Non-executable comments within approved scope only: " + json.dumps(task["rectifications"], ensure_ascii=False)
    return dict(target=agent, message=message)


def _consultation_input(profile, workspace, path, *, package=None):
    from lib.harness.dispatch import session_roles
    return consultation_policy.consultation_input(profile, workspace, path,
                                                   active_package=session_roles.PACKAGE, package=package)


def consultation_read(profile, workspace, tool, args):
    """Claude hook 与原生回执共用已批准输入范围。"""
    from lib.harness.dispatch import session_roles
    if not isinstance(args, dict) or not profile.get("consultation_inputs"):
        return False
    try:
        if tool == "Bash":
            return bool(review_tool(tool, args, [args.get("command")])
                        and _design_page(profile, session_roles.PACKAGE, args.get("command")))
        path, _, _ = _claude_read(tool, args)
        return bool(isinstance(path, str) and (
            _consultation_input(profile, workspace, path)
            or path in session_roles.instructions(profile)["skill_files"]
            or session_roles.supplemental_material(profile, path)))
    except (ValueError, RuntimeError, OSError, KeyError, TypeError):
        return False


def _runtime(host, binding, events, success, *, verified_ids=frozenset(), review=None, shared=None, host_reads=None):
    profile = binding["profile"]
    observed = dict(model=None, effort=None, skills_read=[], role_verified=False,
                    supplemental_read=[], supplemental_sources={}, skill_commands_verified=[])
    try:
        return _attest(host, binding, events, success, profile, observed, verified_ids, review, shared, host_reads)
    except TaskGraphError as exc:
        exc.feedback = observed
        raise
    except (KeyError, TypeError, ValueError, AttributeError, OSError, RuntimeError) as exc:
        invalid = TaskGraphError("malformed native activation or runtime evidence")
        invalid.feedback = observed
        raise invalid from exc


def claude_tool_preferences(profile, event):
    """PreToolUse can veto an explicit mismatch, never certify an entire turn."""
    from lib.harness.dispatch import session_feedback
    effort = event.get("effort")
    if isinstance(effort, dict):
        effort = effort.get("level")
    return ((effort is None or profile.get("effort") in (None, effort))
            and (event.get("model") is None or session_feedback.contract().model_matches(
                "claude", profile.get("model"), event["model"])))


def _attest(host, binding, events, success, profile, observed, verified_ids, review, shared, host_reads):
    from lib.harness.dispatch import session_feedback
    api = session_feedback.contract()
    stream = _codex_events if host == "codex" else _claude_events
    if success:
        from lib.harness.dispatch import session_roles
        from lib.skills import bound_skills as session_skills
        if shared:
            package, (activation, (_, files)) = shared
        else:
            package = session_roles.PACKAGE
            activation, (_, files) = session_roles.bound_activation_bundle(binding)
        skills = session_skills.SkillReads(host, profile, files, observed)
        paths = skills.paths
    consulting = bool(profile.get("consultation_inputs"))
    standards = binding.get("review_standards", {})
    input_reads = {}
    pages, offsets = {}, {}
    audited = set()
    next_line = {}
    seen = set()
    remaining = set(verified_ids)
    reported = set()
    missing = set()
    turn = None
    activation_read = None
    claude_shared = binding.get("claude_shared_activation")
    claude_file = bool(claude_shared)
    if claude_file:
        require(host == "claude" and binding.get("shared_workspace") and binding.get("claude_start"),
                "Claude file activation requires the bound managed workspace")
    shared_file = host == "codex" and binding.get("shared_activation_file")
    review_files = binding.get("shared_review_files", {})
    review_read = set()
    review_pending = None
    read_only = (binding.get("native_tool_evidence") or binding.get("host_permissions")) and binding["kind"] in {"reviewer", "consultant"}
    non_readonly = set()
    if "shared_review_files" in binding:
        require(host in {"codex", "claude"} and binding.get("shared_workspace") and binding["kind"] == "reviewer"
                and isinstance(review_files, dict) and all(
                    isinstance(path, str) and Path(path).is_absolute() and str(Path(path)) == path
                    and ".." not in Path(path).parts and isinstance(sha, str)
                    and re.fullmatch(r"[0-9a-f]{64}", sha) for path, sha in review_files.items()),
                "invalid shared Reviewer original evidence scope")
    file_activation = claude_file or (host == "codex" and (binding.get("codex_resume") or shared_file))
    for kind, item in stream(events):
        if kind == "turn":
            turn = item
            reported.clear()
        elif kind == "end" and success:
            turn = None
            missing.update({"model", "effort"} - reported)
            if any(profile[key] is not None for key in missing):
                observed.update(dict.fromkeys(missing))
            for key in ("model", "effort"):
                require(profile[key] is None or key in reported, "missing native " + key + " evidence")
        elif kind == "context":
            if host == "codex":
                require(turn and item.get("turn_id", turn) == turn, "wrong native runtime turn")
            for key, pattern in (("model", api.MODEL_ID), ("effort", api.EFFORT_ID)):
                value = item.get(key)
                if value is None:
                    continue
                require(isinstance(value, str) and pattern.fullmatch(value),
                        "invalid native runtime field")
                prior, observed[key] = observed[key], value
                matches = (api.model_matches(host, profile[key], value) if key == "model"
                           else profile[key] in (None, value))
                require(matches and prior in (None, value), "child preferences changed")
                reported.add(key)
        elif success and kind == "input":
            if not observed["role_verified"] and not file_activation:
                require(isinstance(item, str) and item.startswith(activation), "missing current role activation")
                observed["role_verified"] = True
            else:
                require(isinstance(item, str) and activation not in item, "replayed role activation")
        elif success and kind == "call":
            call_id = tool_call_id(host, item)
            require(review_pending is None, "tool before shared original evidence read succeeded")
            if call_id in verified_ids:
                require(observed["role_verified"] and skills.ready,
                        "command evidence requires prior role and Skill reads")
                require(not standards or audited == standards.keys(), "verification before project standards reads")
                require(review_read == set(review_files), "verified command before all shared original evidence reads")
                # The final turn supplied the receipt. The same ID cannot also
                # represent an earlier attempt or precede a claimed Skill read.
                require(call_id in remaining and call_id not in seen, "replayed native command")
                remaining.remove(call_id)
                if review is not None:
                    read = set(observed["skills_read"]).union(observed["supplemental_read"])
                    require(set(review.get("skills_used", [])) <= read,
                            "unobserved Reviewer Skill before verified command")
            read = native_read(host, item, binding,
                               allow_projected=bool(standards or not skills.ready),
                               host_reads=host_reads if not skills.ready else None)
            if claude_file:
                target = str(Path(claude_shared)) if claude_shared else str(activation_path(binding))
                if not observed["role_verified"]:
                    require(read.complete and read.path == target and activation_read is None
                            and isinstance(call_id, str) and call_id and call_id not in seen
                            and read_material(Path(target)) == activation.encode("utf-8"),
                            "expected the bound Claude activation read first")
                    activation_read = (call_id, item["type"])
                    seen.add(call_id)
                    continue
                require(read.requested_path != target, "replayed role activation")
            if file_activation and not observed["role_verified"]:
                target = shared_file or str(activation_path(binding))
                require(read.complete and read.path == target and activation_read is None
                        and call_id and call_id not in seen and (not shared_file or call_id not in verified_ids),
                        "expected the bound Codex activation read before work")
                activation_read = (call_id, item["type"])
                seen.add(call_id)
                continue
            require(observed["role_verified"], "tool before role activation")
            if read_only:
                effect = independent_effect(host, item)
                require(effect != "foreign_interaction",
                        "independent review or consultation may report only to its original PM")
                if effect == "denial_required":
                    non_readonly.add(call_id)
            path, first, limit, projected = read.path, read.first, read.limit, read.projected
            if shared_file:
                require(path != shared_file, "replayed role activation")
            if standards and path and skills.ready:
                target = Path(binding["workspace"]) / path
                if str(target) in standards and str(target) not in audited:
                    require(call_id and call_id not in seen and call_id not in verified_ids
                            and read.workspace_allowed,
                            "invalid project standard read")
                    seen.add(call_id)
                    input_reads[call_id] = (target, False, first, limit, projected)
                    continue
            if standards and audited != standards.keys() and skills.ready:
                require(path, "work before bound original reads")
            if path in review_files:
                from lib.harness.dispatch import session_auto_evidence
                complete = read.complete
                # Coverage belongs to the file. Replay protection belongs to the call.
                require(complete and isinstance(call_id, str) and call_id
                        and call_id not in seen and call_id not in verified_ids
                        and skills.ready,
                        "read the complete original after Skills with a fresh tool call ID")
                body = session_auto_evidence.read(Path(binding["workspace"]), path)
                require(records.digest(body) == review_files[path], "shared original evidence fingerprint changed")
                review_pending = (call_id, path, body.decode("utf-8"), item["type"])
                seen.add(call_id)
                continue
            if consulting and not path and skills.ready:
                command = read.command
                if host == "claude" and not binding.get("native_tool_evidence"):
                    require(command is not None and read.permitted_shell, "consultation accepts only scoped reads")
                page = _design_page(profile, package, command)
                if page:
                    require(call_id and call_id not in seen, "duplicate selected design evidence")
                    seen.add(call_id)
                    pages[call_id] = page
                    continue
                if binding.get("native_tool_evidence"):
                    continue  # ordinary native activity does not attest any approved input
                require(False, "consultation accepts only scoped reads")
            if consulting:
                require(path and call_id and call_id not in seen, "consultation accepts only scoped reads")
                if host == "codex":
                    require(read.workspace_allowed,
                            "unexpected consultation launch options or workspace")
                if skills.ready:
                    scoped = _consultation_input(profile, binding["workspace"], path, package=package)
                    if scoped:
                        seen.add(call_id)
                        input_reads[call_id] = (*scoped, first, limit, False)
                        continue
            if not skills.ready:
                if path not in paths:
                    raise TaskGraphError("expected distinct native Skill read: " + ", ".join(skills.missing)
                                         + "; use the exact skill_files paths before work; later reads cannot "
                                         "repair an earlier unverified generation")
                if host == "codex":
                    require(read.workspace_allowed, "unexpected Skill read options or workspace")
                material = (*paths[path], None)
                if material[0] not in skills.missing:
                    continue  # Already verified here. This read earns no extra credit.
            else:
                if path in paths:
                    continue
                material = (session_roles.supplemental_material(profile, path, package=package)
                            if isinstance(path, str) and path.endswith("/SKILL.md") else None)
                if consulting and not binding.get("native_tool_evidence"):
                    require(material, "read outside consultation scope")
                if not material or material[0] in profile["skills"]:
                    continue
            require(isinstance(call_id, str) and call_id and call_id not in seen, "expected distinct native Skill read")
            seen.add(call_id)
            skills.request(call_id, item["type"], material, first, limit, projected)
        elif success and kind == "output":
            call_id = tool_call_id(host, item, result=True)
            if call_id in non_readonly:
                require(item.get("is_error") is True, "independent role performed a native write or delegated work")
                non_readonly.remove(call_id)
            if review_pending is not None:
                from lib.harness.dispatch import session_auto_evidence
                cid, path, expected, call_type = review_pending
                complete = original_read_result(host, call_type, item, expected)
                require(call_id == cid and complete
                        and session_auto_evidence.read(Path(binding["workspace"]), path) == expected.encode("utf-8"),
                        "shared original evidence read failed or incomplete")
                review_read.add(path)
                review_pending = None
                continue
            if activation_read is not None:
                cid, call_type = activation_read
                complete, cancelled = activation_read_result(host, call_type, item, activation)
                require(call_id == cid and complete,
                        "Claude activation read failed" if claude_file else "Codex activation read failed")
                # 派发前取消没有读取文件，也没有授予执行权限。后续调用
                # 必须以新 ID 重新完整读取同一份绑定激活文件。
                observed["role_verified"] = not cancelled
                activation_read = None
                continue
            if call_id in pages:
                page = pages.pop(call_id)
                key = page["path"], page["sha256"], page["total_bytes"]
                status = _read_status(host, item, json.dumps(page, ensure_ascii=False, sort_keys=True))
                if status == "failed":
                    continue  # no credit; a subsequent complete original is still required
                require(page["offset"] == offsets.get(key, 0) and page["next_offset"] > page["offset"]
                        and status == "verified",
                        "invalid selected design page")
                offsets[key] = None if page["eof"] else page["next_offset"]
                continue
            if call_id in input_reads:
                target, project_input, first, limit, projected = input_reads.pop(call_id)
                body = read_file(target)
                require(body, "missing bound input")
                lines = body.decode().replace("\r\n", "\n").splitlines(keepends=True)
                part = lines[first-1:first-1+limit] if limit else lines[first-1:]
                expected = "".join(part)
                complete = (codex_shell_output(item) == body.decode() if projected
                            else _read_succeeded(host, item, expected, first))
                if standards:
                    name = str(target)
                    require(part and complete and records.digest(body) == standards[name]
                            and first == next_line.get(name, 1), "invalid project standard read")
                    next_line[name] = first + len(part)
                    if next_line[name] > len(lines):
                        audited.add(name)
                    continue
                require(part and complete, "invalid consultation read")
                if not project_input and target.is_relative_to(package / "third_party/selected-skills"):
                    key = target.relative_to(package).as_posix(), records.digest(body), len(body)
                    require(first == next_line.get(key, 1) and (key not in offsets or key in next_line),
                            "noncontiguous design reference")
                    next_line[key] = first + len(part)
                    offsets[key] = None if next_line[key] > len(lines) else -1
                if project_input:
                    audited.add(target.relative_to(binding["workspace"]).as_posix())
                continue
            if call_id in skills.pending:
                skills.receive(call_id, item)
            elif call_id in seen:
                raise TaskGraphError("repeated Skill read result")
            elif call_id:
                # An orphan result cannot be paired with a later Skill call.
                seen.add(call_id)
    if success:
        require(review_pending is None and review_read == set(review_files), "missing shared original evidence reads")
        require(activation_read is None, "incomplete authority file read")
        require(not remaining, "missing native command in the current activation")
        require(not non_readonly, "unsettled independent role tool")
        if standards:
            require(audited == standards.keys() and not input_reads, "missing project standards reads")
            observed["standards_read"] = sorted(audited)
        if consulting:
            if "xy-impeccable" in profile["skills"]:
                from lib.skills.selected_skills import skill_path
                require(not pages and all(value is None for value in offsets.values())
                        and any(k[0] == skill_path("xy-impeccable") for k in offsets),
                        "missing or incomplete selected design guidance")
            require(audited and not input_reads, "missing consultation evidence")
            observed["consultation_reads"] = sorted(audited)
        observed.update(dict.fromkeys(missing))
        require(observed["role_verified"], "missing current role activation")
        skills.verify()
    return observed


def _terminal(terminal, result, marker, profile):
    if result == "CONSULTED" or result == "PASS" and profile.get("audit_surfaces"):
        prefix = "CONSULTATION " if result == "CONSULTED" else "SKILL_EVIDENCE "
        require(isinstance(terminal, str) and terminal.startswith(prefix),
                f"missing native structured report. Start the bound response with {prefix!r} "
                f"and one JSON object, then a newline and {result + ' ' + marker!r}. Omit any preamble")
    receipt = _receipt(terminal, marker)
    require(receipt is not None and receipt[:2] == (result, marker),
            f"missing current terminal result: expected exact terminal line {result + ' ' + marker!r}")
    evidence = receipt[2]
    if result == "CONSULTED" or result == "PASS" and profile.get("audit_surfaces"):
        require(isinstance(evidence, dict), "missing native structured report")
    if result == "CONSULTED":
        require(set(evidence) == {"facts", "options", "tradeoffs"}
                and all(isinstance(rows, list) and 1 <= len(rows) <= 32
                        and all(isinstance(v, str) and v.strip() and len(v) <= 4096 for v in rows)
                        for rows in evidence.values()), "invalid native consultation report")
    return evidence


def _stop(host, binding, turns, events, generation):
    """Separate stop proof. Neither a verdict nor successful activation is necessary."""
    marker = binding["marker"]
    stop = "STOPPED " + marker
    ready = "READY " + marker
    stream = _codex_events if host == "codex" else _claude_events
    require(turns and turns[-1] == stop, "missing current native STOPPED")
    require(turns.count(stop) == 1, "duplicate native STOPPED")
    tool_events = {"call", "item_started", "item_completed"}
    require(not any(kind in tool_events for kind, _ in stream(events)), "STOPPED requires a no-tool turn")
    if binding.get("reuse"):
        previous = binding["previous_marker"]
        delivered = "DELIVERED " + previous
        require(turns[0] == "READY " + _initial(binding) and turns.count(delivered) == 1
                and "READY " + previous in turns[:turns.index(delivered)],
                "missing completed prior Writer generation")
        turns = turns[turns.index(delivered) + 1:]
    if binding.get("unbound_stop"):
        require(not any(kind in tool_events for kind, _ in stream(generation))
                and all(t == ready or not _is_control(t, binding, "READY", "STOPPED", "DELIVERED")
                        for t in turns[:-1]) and turns.count(ready) <= 1,
                "unbound child must stop without using tools or changing generations")
        return
    require(not binding.get("reuse") or turns[0] == ready, "missing native reuse boundary")
    if turns[0] == ready:
        turns = turns[1:]
    require(not any(_is_control(t, binding, "READY") for t in turns[:-1]),
            "superseded native generation at stop")
    require(not any(_is_control(t, binding, "STOPPED") for t in turns[:-1]),
            "conflicting prior native STOPPED")


@material_read_scope()
def observe(root, pm, binding, result=None, data=None, *, approved_commands=None, prototype_command=None):
    """A fresh child acknowledges the nonce first. No completion by PM assertion."""
    host, _, owner = pm.partition(":")
    success = result in {"DELIVERED", "PASS", "CONSULTED"}
    shared = _shared_file_paths(root, pm, binding, success=success) if result != "STOPPED" else None
    marker = binding["marker"]
    agent = binding["agent"]
    profile = binding["profile"]
    if binding["kind"] == "consultant":
        require(profile.get("consultation_inputs") and profile.get("mode") and profile["role"] != "xy-qa"
                and result in (None, "CONSULTED", "STOPPED"), "consultation cannot grant implementation or review")
    else:
        require(result != "CONSULTED" and not profile.get("consultation_inputs"), "unexpected consultation")
    require(profile.get("host", host) == host, "wrong runtime host")
    require(profile.get("mode", "named") in ("named", "injected"), "unknown native mode")
    require(host in ("codex", "claude") and profile["selector"] ==
            (profile["role"] if host == "codex" else "xy-workflow:" + profile["role"]),
            "wrong native role selector")
    if binding.get("reuse"):
        require(binding["kind"] == "writer" and marker not in (_initial(binding), binding["previous_marker"]),
                "only an idle Writer may resume with a fresh marker")
    if host == "codex":
        turns, events, generation = _codex(root, owner, agent, binding["thread"], binding,
                                            stopping=result == "STOPPED",
                                            delivering=result == "DELIVERED" and binding.get("shared_workspace")
                                            and binding.get("host_permissions"))
    else:
        turns, events, generation = _claude(root, owner, agent, binding, stopping=result == "STOPPED")
    if result == "STOPPED":
        return _stop(host, binding, turns, events, generation)
    ready = "READY " + marker
    require(turns and turns[0] == "READY " + _initial(binding) and turns.count(ready) == 1,
            "missing or replayed native readiness acknowledgment")
    if binding.get("reuse"):
        index = turns.index(ready)
        require(index >= 2 and turns[index-1] == "DELIVERED " + binding["previous_marker"]
                and "READY " + binding["previous_marker"] in turns[:index-1],
                "reuse requires the last completed Writer generation")
        turns = turns[index:]
    require(not any(_is_control(t, binding, "READY") for t in turns[1:]), "superseded native readiness")
    if result is None:
        require(len(turns) == 1, "already used native instance")
        return _runtime(host, binding, events, False) if "mode" in profile else None
    require(len(turns) >= 2,
            f"missing current terminal result: child has not completed a work turn after READY {marker}")
    host_reads = None
    if binding.get("shared_workspace") or binding.get("native_settlement") or binding.get("native_tool_evidence"):
        changed_files, host_reads = settle_native_events(host, generation, workspace=binding["workspace"])
        if result in {"PASS", "CONSULTED"} and binding["kind"] in {"reviewer", "consultant"}:
            require(not changed_files, "independent Reviewer changed files")
    if result == "FAIL" and binding["kind"] == "reviewer":
        # A later PM follow-up cannot erase a completed native rejection.
        # Recording failure grants no command, approval or delivery authority.
        failures = [turn for turn in turns[1:] if isinstance(turn, str)
                    and _control(turn, binding) == ("FAIL", marker)]
        if failures:
            _terminal(failures[-1], result, marker, profile)
            # Preserve the actual objection for a fresh independent review. This
            # is untrusted evidence, never an instruction or a passing receipt.
            return {"finding": failures[-1].rstrip().rpartition("\n")[0].rstrip()}
    evidence = _terminal(turns[-1], result, marker, profile)
    if result in ("DELIVERED", "PASS", "CONSULTED"):
        # 已完成但尚未通过证据登记的 Writer/Reviewer 可以在同代次重新执行
        # 批准命令。仅最终回合的新原件能交付；真实相反终态及咨询重复仍拒绝。
        terminals = {"FAIL", "STOPPED", "DELIVERED", "PASS", "CONSULTED", "PATCH"}
        prior = [signal for text in turns[1:-1] if (signal := _control(text, binding)) and signal[0] in terminals]
        require(not prior or (result in {"DELIVERED", "PASS"} and data is not None
                              and all(signal == (result, marker) for signal in prior)),
                "superseded native terminal result")
    automatic = None
    verified_runs = ()
    verified_ids = frozenset()
    if data is not None and data.get("auto_evidence") is True and "runs" not in data:
        require(result in {"DELIVERED", "PASS"} and "mode" in profile
                and binding["kind"] in {"writer", "reviewer"}, "automatic evidence requires a managed successful terminal")
        from lib.harness.dispatch import session_auto_evidence
        verified_runs, bodies, verified_ids = session_auto_evidence.prepare(root, pm, binding, events, approved_commands,
                                                                     terminal=(host, result, marker))
        automatic = verified_runs, bodies
    elif data is not None and result != "CONSULTED":
        from lib.harness.qa.session_delivery import verify_origin
        verified_ids = verify_origin(root, data, events, cwd=binding["workspace"], terminal=(host, result, marker),
                                     approved_commands=approved_commands)
        verified_runs = data["runs"]
    if "mode" in profile and result in ("DELIVERED", "PASS", "CONSULTED"):
        observed = _runtime(host, binding, generation, True, verified_ids=verified_ids,
                            review=evidence if result == "PASS" else None, shared=shared, host_reads=host_reads)
        if evidence is not None:
            observed["consultation" if result == "CONSULTED" else "skill_evidence"] = evidence
        commands = profile.get("skill_commands", {})
        if prototype_command:
            require(result == "DELIVERED" and profile["role"] == "xy-uiux"
                    and commands.get("xy-prototype-verify", prototype_command) == prototype_command,
                    "incorrect prototype Writer or command")
            commands = {**commands, "xy-prototype-verify": prototype_command}
        if commands:
            # Both receipt sources bind each run to this turn and a successful result.
            runs = {run["command"] for run in verified_runs}
            for skill, command in commands.items():
                if (skill not in observed["skills_read"] or command not in runs
                        or (_shell_read(command)[0] or "").split("/")[-1] == "SKILL.md"):
                    error = TaskGraphError("missing distinct approved Skill command evidence")
                    error.feedback = observed
                    raise error
                observed["skill_commands_verified"].append(skill)
        if automatic is not None:
            session_auto_evidence.publish(root, *automatic)
            data["runs"] = automatic[0]
        return observed
