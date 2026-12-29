"""Currentness of explicitly retained acceptance facts and historical copies."""
from contextlib import contextmanager
from contextvars import ContextVar
import os

from lib.runtime.scope_fields import (
    _scope_path, conservative_path_key, conservative_paths_overlap, is_within, safe_relative_path, string_list,
)
from lib.runtime.contracts import require


_proofs = ContextVar("historical_archive_evidence", default=())
_observations = ContextVar("historical_archive_observations", default=None)
_task_reference = ContextVar("historical_archive_task", default=None)


@contextmanager
def historical_evidence(proofs, *, task_reference=None):
    """Read-time evidence only. No authority, state change or replacement receipt."""
    proofs = tuple(proofs)
    require(not any(conservative_paths_overlap(left.target, right.target)
                    for i, left in enumerate(proofs) for right in proofs[i+1:]),
            "overlapping historical archive mappings")
    token = _proofs.set(proofs)
    selected_task = _task_reference.set(task_reference)
    observations = {}
    result = _observations.set(observations)
    try:
        yield observations
    finally:
        _observations.reset(result)
        _task_reference.reset(selected_task)
        _proofs.reset(token)


def historical_locator(root, pm, task, revision, mappings):
    """Only repeatable location parameters. Nothing here is a proof or approval."""
    require(type(revision) is int and revision > 0 and isinstance(task, str) and task,
            "invalid historical archive task reference")
    require(isinstance(mappings, list) and mappings, "missing historical archive mappings")
    normalized = []
    for pair in mappings:
        require(isinstance(pair, list) and len(pair) == 2, "invalid historical archive mapping")
        target, archive = pair
        require(safe_relative_path(target, "expanded tree") == target
                and safe_relative_path(archive, "authoritative archive") == archive,
                "historical archive mappings require exact project-relative paths")
        normalized.append([target, archive])
    require(not any(conservative_paths_overlap(a[0], b[0])
                    for index, a in enumerate(normalized) for b in normalized[index+1:])
            and not any(conservative_paths_overlap(a[0], b[1]) for a in normalized for b in normalized),
            "overlapping historical archive mappings")
    return dict(host=pm.partition(":")[0], project=str(root), pm=pm,
                task=task, revision=revision, mappings=normalized)


def observed_historical_copy(task):
    return task in (_observations.get() or {})


def locator_from_receipt(root, pm, task, receipt):
    """Reuse an explicitly selected original preview or previous equivalent read.

    The input JSON is untrusted. Only the exact paths and task revision are
    returned; the live plan, frozen evidence and archive bytes must be rechecked.
    """
    host = pm.partition(":")[0]
    if "candidates" in receipt:
        require(receipt.get("status") == "checked" and receipt.get("host") == host
                and receipt.get("project") == str(root) and receipt.get("native_history_checked") is True
                and receipt.get("deletion_authorized") is False and isinstance(receipt["candidates"], list),
                "invalid or different historical archive preview scope")
        mappings, revisions = [], set()
        for row in receipt["candidates"]:
            require(isinstance(row, dict) and isinstance(row.get("findings"), list),
                    "invalid historical archive preview candidate")
            if row.get("classification") != "proven_regenerable":
                continue
            findings = [item for item in row["findings"] if isinstance(item, dict)
                        and item.get("pm") == pm and item.get("task") == task
                        and item.get("classification") == "proven_regenerable"]
            if not findings:
                continue
            require(len(findings) == 1 and type(findings[0].get("revision")) is int
                    and isinstance(row.get("archive_equivalence"), list),
                    "ambiguous historical archive preview task")
            revisions.add(findings[0]["revision"])
            for pair in row["archive_equivalence"]:
                require(isinstance(pair, dict) and isinstance(pair.get("path"), str)
                        and isinstance(row.get("path"), str) and is_within(pair["path"], row["path"]),
                        "invalid historical archive preview mapping")
                mappings.append([pair["path"], pair.get("archive")])
        require(len(revisions) == 1, "missing or ambiguous historical archive preview revision")
        return historical_locator(root, pm, task, revisions.pop(), mappings)
    rows = receipt.get("tasks", [receipt])
    require(isinstance(rows, list), "invalid historical archive report")
    matches = [row["historical_archive_locator"] for row in rows if isinstance(row, dict)
               and row.get("id") == task and "historical_archive_locator" in row]
    require(len(matches) == 1 and isinstance(matches[0], dict), "missing or ambiguous historical archive locator")
    locator, = matches
    require(locator.get("host") == host and locator.get("project") == str(root)
            and locator.get("pm") == pm and locator.get("task") == task,
            "historical archive locator scope differs from native task")
    return historical_locator(root, pm, task, locator.get("revision"), locator.get("mappings"))


def validate_contract(task):
    if "acceptance_paths" not in task:
        return
    paths = string_list(task["acceptance_paths"], "acceptance_paths")
    boundaries = string_list(task.get("paths"), "paths")
    require(paths and len(set(paths)) == len(paths)
            and not task.get("reverify") and not task.get("solution_consultation")
            and task.get("ui", "none") in {"none", "direct"},
            "acceptance_paths requires a nonempty production delivery scope")
    for path in paths:
        require(safe_relative_path(path, "acceptance_paths") == path
                and any(is_within(path, boundary) for boundary in boundaries),
                "acceptance_paths must be inside task.paths")


def selected(files, paths):
    return {name: value for name, value in files.items() if any(is_within(name, path) for path in paths)}


def freeze_contract(root, task, files):
    """Bind precise selectors to their actual frozen names, not filesystem aliases."""
    paths = task.get("acceptance_paths", task["paths"])
    if "acceptance_paths" in task:
        _validate_names(files, paths)
        for name in paths:
            path = _scope_path(root, name)
            require(not path.is_dir() or selected(files, [name]),
                    "persistent acceptance directory contains no frozen files")
    return list(paths)


def _validate_names(files, paths):
    for name in files:
        require(any(is_within(name, path) for path in paths) ==
                any(is_within(conservative_path_key(name), conservative_path_key(path)) for path in paths),
                "ambiguous persistent acceptance path alias")


def _within_scope(task, target):
    return any(is_within(target, boundary) for boundary in task["paths"])


def legacy_copy(root, task, proof, current):
    """A whole tree exactly represented by the surviving, independently frozen original."""
    delivery = task["delivery"]
    frozen = delivery["snapshot"]["files"]
    target, archive = proof.target, proof.archive
    if (task.get("status") != "closed" or "acceptance_paths" in delivery or "acceptance_paths" in task
            or task.get("ui", "none") not in {"none", "direct"} or task.get("integration")
            or task.get("members") or task.get("guard") or not task.get("review")
            or not _within_scope(task, target) or conservative_paths_overlap(target, archive)
            or any(conservative_paths_overlap(target, name) for name in task.get("inputs", []))):
        return False
    # 指向冻结原件的归档必须仍在，且整棵树的成员、内容和执行位全部吻合。
    # 有实体时不得覆盖现有漂移；缺失时不得填补局部缺件或意外新增文件。
    expected = selected(frozen, [target])
    if not expected or expected != proof.files or frozen.get(archive) != proof.fingerprint or current.get(archive) != proof.fingerprint:
        return False
    path = _scope_path(root, target)
    actual = selected(current, [target])
    return actual == expected if os.path.lexists(path) else actual in ({}, {target: None})


def project_closed_files(root, task, current):
    """Keep the exact original receipt; project the current facts for comparison only."""
    if task.get("status") != "closed":
        return current
    delivery = task["delivery"]
    frozen = delivery["snapshot"]["files"]
    if "acceptance_paths" in delivery:
        retain = delivery["acceptance_paths"]
        require(retain == task.get("acceptance_paths", task["paths"]), "acceptance path contract changed")
        # 活动交付、审核和收口仍冻结完整写范围。仅关闭后已批准的精确验收事实需要持续存在。
        if "acceptance_paths" in task:
            _validate_names(current, retain)
        current_retained = selected(current, retain)
        if selected(frozen, retain).keys() != current_retained.keys():
            return current
        return {**frozen, **current_retained}
    reference = _task_reference.get()
    if not _proofs.get() or reference is not None and reference != (task["id"], task["revision"]):
        return current
    result = dict(current)
    used = []
    for proof in _proofs.get():
        if not os.path.lexists(_scope_path(root, proof.target)) and legacy_copy(root, task, proof, current):
            if result.get(proof.target) is None:
                result.pop(proof.target, None)
            result.update(proof.files)
            used.append(dict(path=proof.target, archive=proof.archive, files=len(proof.files),
                             physical_path="absent", business_retention="caller_must_confirm"))
    if used and result == frozen:
        from lib.runtime.record_io import _scoped_content
        require(all(not os.path.lexists(_scope_path(root, proof.target))
                    and _scoped_content(root, proof.archive) == proof.fingerprint
                    for proof in _proofs.get() if any(row["path"] == proof.target for row in used)),
                "historical evidence changed during verification")
        if _observations.get() is not None:
            _observations.get()[task["id"]] = used
    return result


def cleanup_classification(root, task, target, proofs, *, current_valid):
    """Classify only known task facts. An unclassified target is never disposable."""
    paths = task.get("paths", [])
    if not any(conservative_paths_overlap(target, path) for path in paths):
        return None
    if task.get("status") != "closed" or task.get("guard") or task.get("integration") or task.get("members"):
        return "protected_inflight"
    if not current_valid or not task.get("delivery"):
        return "protected_unverified"
    delivery = task["delivery"]
    if "acceptance_paths" in delivery:
        # 清理目标可能是冻结目录或文件在当前文件系统的另一种拼写。
        # 保护按潜在物理交叠判断，实际归档等价仍要求精确的冻结名称与指纹。
        if any(conservative_paths_overlap(target, path) for path in delivery["acceptance_paths"]):
            return "frozen_original"
        return "outside_acceptance" if _within_scope(task, target) else "protected_unknown"
    # 外层祖先或别名与任务有交叠只足以触发保护，不能证明其余内容属于可清理范围。
    if not _within_scope(task, target):
        return "frozen_original"
    from lib.harness.qa.session_repositories import files
    actual = files(root, task["paths"])
    expected = selected(delivery["snapshot"]["files"], [target])
    represented = {}
    for proof in proofs:
        if is_within(proof.target, target) and legacy_copy(root, task, proof, actual):
            represented.update(proof.files)
    if expected and expected == represented == selected(actual, [target]):
        return "proven_regenerable"
    return "frozen_original"
