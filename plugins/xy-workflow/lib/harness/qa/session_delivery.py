"""Session-scoped review snapshots. No PM pool, command execution or document writes."""
from copy import deepcopy
from functools import wraps
import json
from pathlib import Path
import re

from lib.runtime.safe_text import read_file
from lib.documents.document_links import validate_document_links
from lib.documents.plan_documents import SECTIONS, validate_selected_plans
from lib.documents.validate_project_docs import project_docs_layout
from lib.harness.dispatch import document_projection as documents
from lib.harness.dispatch.session_native import codex_shell_arguments, codex_success_text
from lib.harness.qa.foundation import _scoped_content
from lib.harness.qa.projection import _plan_evidence, projection_kind
from lib.harness.qa.verification_inputs import _scope_path
from lib.harness.qa import session_repositories as repositories
from lib.harness.task_graph import records
from lib.harness.task_graph.fields import paths_overlap, string_list
from lib.harness.task_graph.model import TaskGraphError


def _require(condition, message):
    if not condition:
        raise TaskGraphError(message)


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


def _digest(value):
    return records.digest(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode())


def runs_digest(data):
    return _digest(data["runs"])


def _transcript(root, run, cwd=None):
    cwd = cwd or str(root)
    path = _scope_path(root, run["path"])
    body = read_file(path)
    _require(records.digest(body) == run["sha256"], "native transcript digest changed")
    call, result = [records.decode(line) for line in body.splitlines()]
    if call["type"] == "response_item":
        invocation, response = call["payload"], result["payload"]
        args = codex_shell_arguments(invocation)
        _require(args is not None
                 and args["cmd"] == run["command"] and args.get("workdir", cwd) == cwd
                 and result["type"] == "response_item" and response["type"] == ("custom_tool_call_output" if invocation["type"] == "custom_tool_call" else "function_call_output")
                 and invocation["call_id"] and invocation["call_id"] == response["call_id"],
                 "mismatched native command")
        _require(codex_success_text(response) is not None, "native execution failed")
    else:
        invocation, = call["message"]["content"]
        response, = result["message"]["content"]
        _require(call["type"] == "assistant" and result["type"] == "user"
                 and invocation["type"] == "tool_use" and invocation["name"] == "Bash"
                 and invocation["input"]["command"] == run["command"]
                 and invocation["id"] and invocation["id"] == response["tool_use_id"]
                 and response["type"] == "tool_result" and response.get("is_error") is False
                 and not invocation["input"].get("run_in_background") and "content" in response
                 and call["cwd"] == result["cwd"] == cwd, "mismatched native Bash result")
    return invocation["call_id" if call["type"] == "response_item" else "id"], call, result


def _tool_ids(event):
    if event.get("type") == "response_item":
        yield event["payload"].get("call_id")
    elif event.get("type") in {"assistant", "user"}:
        blocks = event["message"]["content"]
        if isinstance(blocks, list):
            for block in blocks:
                if block.get("type") == "tool_use":
                    yield block.get("id")
                elif block.get("type") == "tool_result":
                    yield block.get("tool_use_id")


@_validated
def verify_origin(root, data, events, *, cwd=None):
    """Return only the IDs of verified commands from this bound instance's final turn."""
    _require(data["runs"], "missing native executions")
    # Match the complete ordered projection, including conflicting results after
    # the last submitted success. Ignore unrelated calls, never a duplicate ID.
    expected = []
    ids = set()
    for run in data["runs"]:
        cid, call, result = _transcript(root, run, cwd)
        _require(isinstance(cid, str) and cid not in ids, "duplicate or invalid native command ID")
        ids.add(cid)
        expected.extend((_digest(call), _digest(result)))
    sequence = iter(expected)
    for event in events:
        if any(cid in ids for cid in _tool_ids(event)):
            _require(next(sequence, None) == _digest(event), "ambiguous or out-of-order native command")
    _require(next(sequence, None) is None, "native command or result missing from current turn")
    return frozenset(ids)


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
def prototype_scope(root, task):
    """Resolve the selected directory before a Writer can reserve an unusable page."""
    if task.get("ui") not in ("prototype_first", "prototype_only"):
        return None
    adapter = task.get("adapter", "project.yaml")
    _, layout = project_docs_layout(root, Path(adapter))
    base = Path(layout["standards_root"]) / "prototype"
    paths = [Path(name) for name in task["paths"]]
    _require(all(path.parent == base for path in paths), "prototype outside the selected standards root")
    return adapter, base, paths


@_validated
def prototype_evidence(root, task):
    """只在具体原型交付时校验页面和依赖。设计规范维护不触发。"""
    scope = prototype_scope(root, task)
    if scope is None:
        return None
    from lib.documents.validate_prototype_workspace import validate_workspace
    adapter, base, paths = scope
    result = validate_workspace(root, base.as_posix(), pages=[p.name for p in paths],
                                adapter=adapter, standalone=True)
    return {page["path"]: page["dependency_fingerprint"] for page in result["pages"]}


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


def _docs(root, task):
    return {path: (None if before is None and read_file(root / path) is None
                   else records.file_digest(root, path))
            for path, before in task["document_baseline"].items()}


@_validated
def prepare(root, task):
    """Called before the writer can edit. The session persists this preimage privately."""
    _require(string_list(task["commands"], "commands") and string_list(task["paths"], "paths"),
             "scope and verification commands required")
    string_list(task.get("inputs", []), "inputs")
    adapter = task.get("adapter", "project.yaml")
    _require(adapter in ("project.yaml", ".awf/project.yaml"), "invalid adapter")
    names = documents.paths(root, adapter, task[documents.FIELD])
    drafts = task.get("drafts", {})
    _require(isinstance(drafts, dict) and (not drafts or (
        task[documents.FIELD]["change_type"] == "added" and drafts.keys() <= names
        and drafts == task["approval"]["scope"]["drafts"])), "new topics require approved added drafts")
    names.update(string_list(task.get("document_paths", []), "document_paths"))
    if names or (root / adapter).exists():
        _, docs = project_docs_layout(root, Path(adapter))
        _require(all(projection_kind(name, docs) for name in names), "invalid PM documents")
        reserved = [docs["plans"], docs["project"], str(Path(docs["project"]).with_name("ARCHITECTURE.md"))]
        _require(not any(paths_overlap(a.casefold(), b.casefold()) for a in task["paths"] for b in reserved),
                 "PM owns controlled documents")
    baseline = {}
    plans = {}
    for name in sorted(names):
        body = read_file(root / name)
        if name in drafts:
            _require(body is None and projection_kind(name, docs) == "plan"
                     and isinstance(drafts[name], str), "drafts require absent topics")
            baseline[name] = None
            body = drafts[name].encode()
        else:
            _require(body is not None, "missing controlled document")
            baseline[name] = records.digest(body)
        if projection_kind(name, docs) == "plan":
            stable, delivered, evidence, _, plan = _plan_evidence(body.decode(), name)
            if name in drafts:
                _require(plan.accepted_version == "none" and SECTIONS[5] not in plan.sections,
                         "new topic draft cannot claim prior acceptance")
            plans[name] = dict(stable=_digest(stable), delivered=delivered, evidence=evidence,
                               first=SECTIONS[5] not in plan.sections, new_delivery=SECTIONS[4] not in plan.sections)
    task.update(reviewed_plans=plans, document_baseline=baseline, source_baseline=_snapshot(root, task), git_bases=_bases(root, task))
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
    _require(delivery["snapshot"] == _snapshot(root, task), "reviewed source changed")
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
                   documents=task["document_baseline"], bases=task["git_bases"])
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
    _require(receipt["bases"] == task["git_bases"] and receipt["reviewer"] == task["reviewer"] != task["writer"]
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


def _verify_topic(root, name, task):
    before = task["reviewed_plans"][name]
    stable, delivered, evidence, _, plan = _plan_evidence(
        read_file(root / name).decode(), name, new_evidence=before["first"], new_delivery=before["new_delivery"])
    old = before["delivered"]
    if before["first"]:
        approval = task["approval"]["digest"]
        _require(re.fullmatch(r"[a-f0-9]{64}", approval)
                 and plan.approval_basis in (approval, "requirements_approved@" + approval),
                 "first topic acceptance must cite the approved session proposal")
    _require(_digest(stable) == before["stable"] and plan.accepted_version != "none" and delivered
             and not delivered.startswith(("当前尚无已验收基线", "当前没有已验收基线"))
             and task["review"]["sha256"] in re.findall(r"(?<![a-f0-9])[a-f0-9]{64}(?![a-f0-9])", evidence)
             and (not old or old.startswith(("当前尚无已验收基线", "当前没有已验收基线")) or old in delivered)
             and all(digest in evidence or digest in delivered
                     for digest in re.findall(r"[0-9a-f]{64}", before["evidence"])),
             "preserve reviewed requirements and previous results, cite the current PASS")


@_validated
def close(root, task, data):
    """A pending or incomplete projection does not destroy the independent review."""
    _verify_review(root, task)
    adapter = task.get("adapter", "project.yaml")
    decision = documents.validate(data[documents.FIELD])
    planned = task[documents.FIELD]
    _require(planned["change_type"] == "none" or planned == decision, "cannot drop approved projection")
    paths = documents.paths(root, adapter, decision)
    before, after = task["document_baseline"], _docs(root, task)
    _require(paths == {name for name in before if before[name] != after[name]},
             "PM document changes must match the decision")
    if paths:
        # A new topic was absent at dispatch. Compare its final bytes to the authorized draft.
        documents.verify(root, adapter, decision, {
            name: before[name] or records.digest(task["drafts"][name].encode()) for name in paths})
        _, layout = project_docs_layout(root, Path(adapter))
        topics = []
        for name in sorted(paths):
            if projection_kind(name, layout) == "plan":
                _verify_topic(root, name, task)
                topics.append(Path(name))
        errors = validate_document_links(root, [Path(name) for name in sorted(paths)])
        if topics:
            errors.extend(validate_selected_plans(root, topics, docs=layout))
        _require(not errors, "; ".join(errors))
        _require(after == _docs(root, task), "PM documents changed during validation")
    task["projection"] = dict(decision=decision, after=after)
