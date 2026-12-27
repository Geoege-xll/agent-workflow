"""Session-scoped review snapshots. No PM pool, command execution or document writes."""
from copy import deepcopy
from functools import wraps
from pathlib import Path

from lib.runtime.safe_text import read_file
from lib.prototype import delivery_contract as prototype
from lib.harness.dispatch import session_auto_evidence
from lib.hosts.native_tools import select_receipts, validate_transcript
from lib.documents.closeout_projection import _architecture_target, _docs, capture_closeout, verify_closeout
from lib.runtime.record_io import _scoped_content
from lib.harness.qa import session_repositories as repositories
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


def _transcript_bytes(root, run):
    if Path(run["path"]).is_absolute():
        body = session_auto_evidence.read(root, run["path"])
        _require(isinstance(body, bytes), "missing automatic evidence")
    else:
        body = read_file(_scope_path(root, run["path"]))
    _require(records.digest(body) == run["sha256"], "native transcript digest changed")
    return body


def _transcript(root, run, cwd=None):
    chain = [records.decode(line) for line in _transcript_bytes(root, run).splitlines()]
    return validate_transcript(run, chain, cwd or str(root))


@_validated
def verify_origin(root, data, events, *, cwd=None, terminal=None, approved_commands=None):
    """手动回执与自动捕获使用同一份已核验的原生最终组，不重复解释其进程链。"""
    runs = data["runs"]
    _require(isinstance(runs, list) and runs, "missing native executions")
    commands = [run["command"] for run in runs]
    _require(approved_commands is None or commands == approved_commands,
             "all approved commands must be verified in order")
    selected = select_receipts(events, commands, cwd=cwd or str(root), terminal=terminal)
    for run, receipt in zip(runs, selected, strict=True):
        chain = [records.decode(line) for line in _transcript_bytes(root, run).splitlines()]
        _require(records.json_digest(chain) == records.json_digest(receipt.events),
                 "incomplete or changed native command receipt")
    return frozenset(receipt.call_id for receipt in selected)


def _runs(root, task, data, role):
    runs = data["runs"]
    _require(isinstance(runs, list) and runs and [item["command"] for item in runs] == task["commands"],
             "all approved commands must be verified in order")
    for run in runs:
        _require(type(run["exit_code"]) is int and run["exit_code"] == 0 and task[role]
                 and run["agent_id"] == task[role], "incorrect verification actor or exit code")
        _transcript(root, run, task.get(role + "_workspace"))
    return deepcopy(runs)


@_validated
def validate_runs(root, task, data, role):
    _runs(root, task, data, role)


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
    # 保存组件返回的历史原件摘要，任务与验收状态仍由核心维护。
    task.update(capture_closeout(root, task), source_baseline=_snapshot(root, task),
                git_bases=_bases(root, task))
    for key in ("delivery", "review", "projection"):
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
    task["delivery"] = dict(snapshot=snapshot, changed=changed, runs=_runs(root, task, data, "writer"),
                            repositories=repositories.closure(task["git_bases"], before["files"], snapshot["files"]))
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
    _require(delivery.get("prototype_evidence") == prototype_evidence(root, task), "stale prototype evidence")
    _require(delivery.get("runtime") == (task.get("writer_runtime") or None), "changed Writer Skill evidence")
    current = _snapshot(root, task)
    # The selected requirement is also a Writer input. Once PM projection is guarded,
    # its content is checked by _verify_topic and _docs, not frozen a second time.
    plan = task.get("prototype_stage", {}).get("plan")
    if (plan and plan in task.get("reviewed_plans", {}) and task.get("status") in ("documenting", "closed")
            and plan in task.get("pending_projection", {}).get("affected_features", [])):
        frozen = delivery["snapshot"]["inputs"][plan]
        _require(current["inputs"].get(plan) and current["inputs"][plan][1] == frozen[1],
                 "missing or changed requirement mode")
        current["inputs"][plan] = frozen
    _require(delivery["snapshot"] == current, "reviewed source changed")
    before, after = task["source_baseline"]["files"], delivery["snapshot"]["files"]
    _require(delivery["changed"] == sorted(name for name in before.keys() | after.keys()
                                           if before.get(name) != after.get(name))
             and delivery.get("repositories") == repositories.closure(task["git_bases"], before, after),
             "reviewed repository scope changed")
    _runs(root, task, delivery, "writer")


@_validated
def review(root, task, data):
    _intact(root, task)
    _require(task["writer"] != task["reviewer"] and data["verdict"] == "PASS", "independent PASS required")
    _require(_docs(root, task) == task["document_baseline"], "PM documents changed before PASS")
    runs = _runs(root, task, data, "reviewer")
    _require(not {run["sha256"] for run in runs}.intersection(
        run["sha256"] for run in task["delivery"]["runs"]), "Reviewer must execute independently")
    receipt = dict(reviewer=task["reviewer"], runs=runs, delivery_sha256=_digest(task["delivery"]),
                   documents=deepcopy(task["document_baseline"]), bases=task["git_bases"])
    if architecture := _architecture_target(task):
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
    _require(receipt.get("runtime") == (task.get("reviewer_runtime") or None), "changed Reviewer Skill evidence")
    _require(receipt.get("architecture") == _architecture_target(task)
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
