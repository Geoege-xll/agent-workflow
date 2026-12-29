"""Session-scoped review snapshots. No PM pool, command execution or document writes."""
from copy import deepcopy
from functools import wraps
from pathlib import Path

from lib.runtime.safe_text import read_file
from lib.prototype import delivery_contract as prototype
from lib.harness.dispatch import session_auto_evidence, user_decisions
from lib.hosts.native_tools import compare_receipt_events, select_receipts, tool_ids, validate_transcript
from lib.documents.closeout_projection import _architecture_target, _docs, capture_closeout, verify_closeout
from lib.runtime.record_io import _scoped_content
from lib.harness.qa import acceptance_retention, session_repositories as repositories
from lib.harness.task_graph import records
from lib.harness.task_graph.records import json_digest as _digest
from lib.harness.task_graph.fields import _scope_path, string_list
from lib.harness.task_graph.model import TaskGraphError, require as _require


def _validated(function):
    @wraps(function)
    def invoke(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except TaskGraphError:
            raise
        except (KeyError, IndexError, TypeError, ValueError, OSError, AttributeError) as exc:
            raise TaskGraphError(f"invalid session evidence: {exc}") from exc
    return invoke


prototype_scope = _validated(prototype.prototype_scope)
prototype_command = _validated(prototype.prototype_command)
refresh_prototype_check = _validated(prototype.refresh_prototype_check)
prototype_evidence = _validated(prototype.prototype_evidence)
prototype_templates = _validated(prototype.prototype_templates)
bound_templates = _validated(prototype.bound_templates)


@_validated
def staged_prototype(root, task, *, legacy=False):
    return prototype.staged_prototype(root, task, _snapshot(root, task), legacy=legacy)


def transcript_path(root, run, *, pm=None):
    """Resolve a persisted receipt without changing its original path contract."""
    path = Path(run["path"])
    if path.is_absolute():
        _require(pm is None or path.parent.parent == session_auto_evidence._base(root, pm),
                 "automatic evidence belongs to another PM")
        return path
    return _scope_path(root, run["path"])


def _transcript_bytes(root, run, *, pm=None):
    path = transcript_path(root, run, pm=pm)
    body = (session_auto_evidence.read(root, path) if Path(run["path"]).is_absolute()
            else read_file(path))
    _require(isinstance(body, bytes), "missing native transcript")
    _require(records.digest(body) == run["sha256"], "native transcript digest changed")
    return body


def review_original_bytes(root, path, sha256, *, pm=None):
    """Read a bound absolute review reference through its original receipt boundary."""
    target = Path(path)
    _require(target.is_absolute(), "review original requires an absolute path")
    # 手动回执保存在原项目，隔离工作区的同名文件不是原件；自动回执仍限定原 PM。
    source = str(target.relative_to(root)) if target.is_relative_to(root) else str(target)
    return _transcript_bytes(root, {"path": source, "sha256": sha256}, pm=pm)


def _architecture_receipt(task):
    target = _architecture_target(task)
    if target:
        user_decisions.verify_document_decision(task["approval"])
    return target


@_validated
def ordered_runs(commands, runs):
    """Index by the approved command, irrespective of capture and execution order."""
    _require(isinstance(runs, list) and runs, "missing native executions")
    index = {run["command"]: run for run in runs}
    _require(len(index) == len(runs) == len(commands) and set(index) == set(commands),
             "all approved commands require distinct receipts")
    return [index[command] for command in commands]


def _transcript(root, run, cwd=None, *, pm=None):
    chain = [records.decode(line) for line in _transcript_bytes(root, run, pm=pm).splitlines()]
    return validate_transcript(run, chain, cwd or str(root))


@_validated
def verify_origin(root, data, events, *, cwd=None, terminal=None, approved_commands=None, settlement=None):
    """手动回执与自动捕获使用同一份已核验的原生最终组，不重复解释其进程链。"""
    runs = data["runs"]
    _require(isinstance(runs, list) and runs, "missing native executions")
    commands = [run["command"] for run in runs]
    runs = ordered_runs(approved_commands if approved_commands is not None else commands, runs)
    commands = [run["command"] for run in runs]
    selected = select_receipts(events, commands, cwd=cwd or str(root), terminal=terminal, settlement=settlement)
    for run, receipt in zip(runs, selected, strict=True):
        chain = [records.decode(line) for line in _transcript_bytes(root, run).splitlines()]
        compare_receipt_events(chain, receipt.events)
    return frozenset(receipt.call_id for receipt in selected)


def _runs(root, task, data, role, *, pm=None):
    runs = deepcopy(ordered_runs(task["commands"], data["runs"]))
    seen = set()
    for run in runs:
        _require(type(run["exit_code"]) is int and run["exit_code"] == 0 and task[role]
                 and run["agent_id"] == task[role], "incorrect verification actor or exit code")
        cid, *_ = _transcript(root, run, task.get(role + "_workspace"), pm=pm)
        _require(cid not in seen, "duplicate command receipt")
        _require(run.get("call_id", cid) == cid, "changed native invocation identity")
        run["call_id"] = cid
        seen.add(cid)
    return runs


@_validated
def validate_runs(root, task, data, role, *, pm=None):
    return _runs(root, task, data, role, pm=pm)


@_validated
def require_prototype_command(root, task, host, *, shared):
    expected = prototype_command(root, task, host, shared=shared)
    _require(expected and task["role"] == "xy-uiux" and task["commands"].count(expected) == 1
             and task.get("skill_commands", {}).get("xy-prototype-verify", expected) == expected
             and (host != "claude" or not shared or task["commands"] == [expected]),
             f"expected approved xy-prototype-verify command: {expected}")
    return expected


@_validated
def stage_prototype(workspace, task):
    """Validate shared originals in place. Only isolated copies lack the PM's mount."""
    import tempfile
    from lib.documents.prototype_file_entry import entry_present, strip_entry
    from lib.harness.dispatch import session_workspace

    staged = staged_prototype(workspace, task)
    adapter, base, pages = prototype_scope(workspace, task)
    if task.get("isolation", {}).get("shared"):
        from lib.documents.validate_prototype_workspace import capture_selected_pages
        capture_selected_pages(workspace, base.as_posix(), pages=[p.name for p in pages],
                               adapter=adapter, shared_writer=True)
    elif any(entry_present(read_file(workspace / page)) for page in pages):
        with tempfile.TemporaryDirectory(dir=workspace.parent) as folder:
            copy = Path(folder)
            session_workspace._scan(workspace, copy=copy)
            for page in pages:
                (copy / page).write_bytes(strip_entry(read_file(copy / page)))
            prototype_evidence(copy, task, managed=True)
    else:
        prototype_evidence(workspace, task, managed=True)
    return staged


@_validated
def check_stage(root, task):
    legacy = "entry_version" not in task["prototype_stage"]
    _require(staged_prototype(root, task, legacy=legacy) == task["prototype_stage"]
             and task["git_bases"] == _bases(root, task)
             and _docs(root, task) == task["document_baseline"], "prototype changed since Writer delivery")
    snapshot = _snapshot(root, task)
    _require(all(snapshot[key] == task["source_baseline"][key] for key in ("adapter", "inputs")),
             "prototype inputs changed")
    _runs(root, task, task["prototype_runs"], "writer")


def _files(root, names):
    return repositories.files(root, names)


def _snapshot(root, task):
    inputs = list(task.get("inputs", []))
    if task.get("prototype"):
        inputs.append(task["prototype"])
    adapter = task.get("adapter", "project.yaml")
    return dict(files=_files(root, task["paths"]), inputs=_files(root, inputs),
                adapter=_scoped_content(root, adapter), revision=task["revision"],
                goal=task["goal"], id=task["id"], writer=task.get("writer"))


@_validated
def _bases(root, task):
    return repositories.bases(root, task)


@_validated
def freeze(root, task):
    """只冻结联合审查所需源码与输入；各成员的原始差异由各自回执保留。"""
    task = {"id": "integration", "goal": "integration", "revision": 1, **task}
    bases = _bases(root, task)
    snapshot = _snapshot(root, task)
    _require(bases == _bases(root, task), "repository changed during freeze")
    return dict(snapshot=snapshot, bases=bases, repositories=repositories.closure(
        bases, snapshot["files"], snapshot["files"]))


@_validated
def prepare(root, task):
    """Called before the writer can edit. The session persists this preimage privately."""
    _require(string_list(task["commands"], "commands") and string_list(task["paths"], "paths"),
             "scope and verification commands required")
    string_list(task.get("inputs", []), "inputs")
    acceptance_retention.validate_contract(task)
    _architecture_receipt(task)
    task.update(capture_closeout(root, task), source_baseline=_snapshot(root, task),
                git_bases=_bases(root, task))
    for key in ("delivery", "review", "projection", "pending_verification"):
        task.pop(key, None)


@_validated
def deliver(root, task, data):
    _require(task["git_bases"] == _bases(root, task), "Git baseline changed before delivery")
    snapshot = _snapshot(root, task)
    before = task["source_baseline"]
    _require(snapshot["inputs"] == before["inputs"] and snapshot["adapter"] == before["adapter"]
             and _docs(root, task) == task["document_baseline"], "review inputs changed before delivery")
    changed = sorted(name for name in set(before["files"]) | set(snapshot["files"])
                     if before["files"].get(name) != snapshot["files"].get(name))
    delivery = dict(snapshot=snapshot, changed=changed, runs=_runs(root, task, data, "writer"),
                    repositories=repositories.closure(task["git_bases"], before["files"], snapshot["files"]))
    if task.get("ui", "none") in {"none", "direct"}:
        delivery["acceptance_paths"] = acceptance_retention.freeze_contract(root, task, snapshot["files"])
    task["delivery"] = delivery
    if task.get("prototype_evidence") is not None:
        _require(task["prototype_evidence"] == prototype_evidence(root, task), "prototype dependencies changed")
        task["delivery"]["prototype_evidence"] = task["prototype_evidence"]
    if task.get("writer_runtime"):
        task["delivery"]["runtime"] = deepcopy(task["writer_runtime"])
    task.pop("review", None)
    task.pop("projection", None)


def _intact(root, task):
    _require(task["git_bases"] == _bases(root, task), "reviewed Git baseline changed")
    delivery = task["delivery"]
    frozen_evidence = delivery.get("prototype_evidence")
    current_evidence = prototype_evidence(root, task)
    historical = None
    if frozen_evidence != current_evidence and frozen_evidence is not None:
        historical = prototype.historical_prototype(root, task, frozen_evidence)
        current_evidence = {page["path"]: page["dependency_fingerprint"] for page in historical["pages"]}
    _require(frozen_evidence == current_evidence, "stale prototype evidence")
    _require(delivery.get("runtime") == (task.get("writer_runtime") or None), "changed Writer evidence")
    current = _snapshot(root, task)
    if historical is not None:
        # 确认回执仍绑定旧原始快照，只对记录过的受管标签转换进行旧字节投影。
        # 业务正文、依赖、文件模式、输入和原回执本身仍需全部精确相等。
        for page in historical["pages"]:
            name = page["path"]
            frozen = delivery["snapshot"]["files"].get(name)
            if frozen and current["files"].get(name) and records.digest(historical["files"][name]) == frozen[0]:
                current["files"][name][0] = frozen[0]
    # The selected requirement is also a Writer input. Once PM projection is guarded,
    # its content is checked by _verify_topic and _docs, not frozen a second time.
    plan = task.get("prototype_stage", {}).get("plan")
    if (plan and plan in task.get("reviewed_plans", {}) and task.get("status") in ("documenting", "closed")
            and plan in task.get("pending_projection", {}).get("affected_features", [])):
        frozen = delivery["snapshot"]["inputs"][plan]
        _require(current["inputs"].get(plan) and current["inputs"][plan][1] == frozen[1],
                 "missing or changed requirement mode")
        current["inputs"][plan] = frozen
    current["files"] = acceptance_retention.project_closed_files(root, task, current["files"])
    _require(delivery["snapshot"] == current, "reviewed source changed")
    before, after = task["source_baseline"]["files"], delivery["snapshot"]["files"]
    _require(delivery["changed"] == sorted(name for name in before.keys() | after.keys()
                                           if before.get(name) != after.get(name))
             and delivery.get("repositories") == repositories.closure(task["git_bases"], before, after),
             "reviewed repository scope changed")
    _runs(root, task, delivery, "writer")


@_validated
def independent_runs(root, runs, previous):
    """The same original cannot become independent evidence by reformatting JSON."""
    def identity(run):
        # Current receipts carry the validated ID. Historical chains may start
        # with a turn boundary, so locate the first actual invocation.
        if "call_id" in run:
            return run["call_id"]
        for line in _transcript_bytes(root, run).splitlines():
            for cid in tool_ids(records.decode(line)):
                if cid:
                    return cid
        raise TaskGraphError("missing original native invocation")
    originals = {identity(run) for run in previous}
    _require(not any(identity(run) in originals for run in runs), "Reviewer must execute independently")


def check_review_history(task, history):
    """Do not relabel a prior review as a fresh review, even if its files have moved."""
    current = task.get("receipt") or task.get("review") or {}
    calls = {r["call_id"] for r in current.get("runs", []) if "call_id" in r}
    digests = {r["sha256"] for r in current.get("runs", [])}
    for previous in history:
        for job in (previous, previous.get("integration", {})):
            if job.get("id") != task["id"]:
                continue
            for key in ("delivery", "review", "receipt"):
                for run in job.get(key, {}).get("runs", []):
                    _require(run.get("call_id") not in calls and run["sha256"] not in digests,
                             "a fresh reviewer cannot reuse a previous execution")


@_validated
def review(root, task, data):
    _intact(root, task)
    _require(task["writer"] != task["reviewer"] and data["verdict"] == "PASS", "independent PASS required")
    _require(_docs(root, task) == task["document_baseline"], "PM documents changed before PASS")
    runs = _runs(root, task, data, "reviewer")
    independent_runs(root, runs, task["delivery"]["runs"])
    receipt = dict(reviewer=task["reviewer"], runs=runs, delivery_sha256=_digest(task["delivery"]),
                   documents=deepcopy(task["document_baseline"]), bases=task["git_bases"])
    if architecture := _architecture_receipt(task):
        receipt["architecture"] = architecture
    if task.get("reviewer_runtime"):
        receipt["runtime"] = deepcopy(task["reviewer_runtime"])
    task["review"] = dict(receipt, sha256=_digest(receipt))


@_validated
def _verify_review(root, task):
    _intact(root, task)
    if task.get("ui") in ("prototype_first", "prototype_only"):
        from lib.harness.dispatch.session_confirmation import verify_visual
        verify_visual(task)
        return
    receipt = task["review"]
    _require(receipt.get("runtime") == (task.get("reviewer_runtime") or None), "changed Reviewer evidence")
    _require(receipt.get("architecture") == _architecture_receipt(task)
             and receipt["documents"] == task["document_baseline"]
             and receipt["bases"] == task["git_bases"] and receipt["reviewer"] == task["reviewer"] != task["writer"]
             and receipt["delivery_sha256"] == _digest(task["delivery"])
             and receipt["sha256"] == _digest({k: v for k, v in receipt.items() if k != "sha256"}),
             "stale review receipt")
    _runs(root, task, receipt, "reviewer")


def reviewed(root, task):
    """Document edits are checked separately during PM projection."""
    try:
        _verify_review(root, task)
        return True
    except (TaskGraphError, OSError):
        return False


def preserved_visual_pages(root, task):
    """Report still-current pages from the original visual receipt without granting a new approval."""
    if task.get("review", {}).get("kind") != "visual" or task.get("ui") not in ("prototype_first", "prototype_only"):
        return {}
    try:
        from lib.harness.dispatch.session_confirmation import verify_visual
        from lib.documents.validate_prototype_workspace import capture_selected_pages
        frozen = task["delivery"]
        verify_visual(task)
        adapter, base, paths = prototype_scope(root, task)
        current = _snapshot(root, task)
        _require(task["git_bases"] == _bases(root, task) and _docs(root, task) == task["document_baseline"]
                 and current["adapter"] == frozen["snapshot"]["adapter"]
                 and current["inputs"] == frozen["snapshot"]["inputs"], "visual receipt inputs changed")
        _runs(root, task, frozen, "writer")
        _require(frozen["prototype_evidence"] == task["prototype_evidence"], "visual evidence changed")
    except (ValueError, OSError, KeyError, TypeError):
        return {}
    result = {}
    for path in paths:
        name = str(path)
        try:
            expected = task["prototype_evidence"][name]
            captured = capture_selected_pages(root, base.as_posix(), pages=[path.name], adapter=adapter,
                                              historical_pages={name: expected})
            before = frozen["snapshot"]["files"][name]
            if (captured["pages"][0]["dependency_fingerprint"] == expected
                    and records.digest(captured["files"][name]) == before[0]
                    and current["files"][name][1] == before[1]):
                result[name] = dict(review_id=frozen["prototype_review"], approval_sha256=task["review"]["sha256"],
                                    dependency_fingerprint=expected)
        except (ValueError, OSError, KeyError, TypeError):
            continue
    return result


def delivery_current(root, task):
    try:
        _intact(root, task)
        return _docs(root, task) == task["document_baseline"]
    except (ValueError, OSError, KeyError, TypeError):
        return False


def current(root, task):
    try:
        _verify_review(root, task)
        return _docs(root, task) == task.get("projection", {}).get("after", task["document_baseline"])
    except (TaskGraphError, OSError):
        return False


@_validated
def close(root, task, data):
    """A pending or incomplete projection does not destroy the independent review."""
    _verify_review(root, task)
    task["projection"] = verify_closeout(root, task, data)
