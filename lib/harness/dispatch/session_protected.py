"""在会话立项和复核时按项目规范验证受保护上游，例外授权由用户事件单独确认。"""

from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path

from lib.harness.dispatch import private_storage, write_guard
from lib.documents.standard_paths import builtin_source_path, standard_domain
from lib.documents.validate_project_docs import STANDARD_RULE_RE, validate_rule_definitions
from lib.harness.qa.verification_inputs import _scope_path
from lib.harness.task_graph import records, standards
from lib.harness.task_graph.fields import is_within, paths_overlap, safe_relative_path, string_list
from lib.harness.task_graph.initialize import adapter_docs
from lib.harness.task_graph.model import TaskGraphError
from lib.runtime.safe_text import read_file


def _key(path):
    return unicodedata.normalize("NFD", path.casefold())


def _overlap(path, other):
    return paths_overlap(_key(path), _key(other))


def check_history(task, previous):
    """同一项目已确认边界不能通过换任务名、省略规则或扩宽扩展区撤销。"""
    _check(task, (old for row in previous
                  for old in row.get("approval", {}).get("scope", {}).get(
                      "standards_contract", {}).get("protected_paths", [])))


def _check(task, policies):
    paths = [safe_relative_path(p, "paths") for p in string_list(task.get("paths", []), "paths")]
    if not paths:
        return
    contract = standards.resolve_standards_contract(task)
    current = {(p["path"], p["rule_id"]): p for p in (contract or {}).get("protected_paths", [])}
    for old in policies:
        if not any(_overlap(path, old["path"]) for path in paths):
            continue
        policy = current.get((old["path"].rstrip("/"), old["rule_id"].strip()))
        if policy is None or any(not any(is_within(new, prior) for prior in old["allowed_paths"])
                                 for new in policy["allowed_paths"]):
            raise TaskGraphError(f"cannot weaken approved protected path: {old['path']}")


def _read_boundaries(root):
    """Only call with the shared guard directory locked. Never copy exceptions or PM data."""
    node = private_storage.node_identity(root)
    key = records.digest(private_storage.json_body(node))
    file = write_guard.storage_root() / ("upstream-" + key + ".json")
    raw = private_storage.read_private_bytes(file)
    if raw is None:
        if file.with_suffix(".initialized").exists():
            raise TaskGraphError("missing inherited upstream rules")
        return file, node, []
    data = records.decode(raw)
    if (not isinstance(data, dict) or data.get("node") != node or not isinstance(data.get("policies"), list)
            or data.get("checksum") != records.digest(private_storage.json_body(data["policies"]))):
        raise TaskGraphError("damaged inherited upstream rules")
    return file, node, data["policies"]


def inherited(root):
    """The physical project's minimum protection, shared across hosts and PM sessions."""
    with write_guard._transaction(root, read=True) as (project, _):
        return _read_boundaries(project)[2]


def _check_children(project, names):
    """Only probe physical project keys along or inside a declared write target."""
    seen = set()
    for name in names:
        target = _scope_path(project, name)
        # For a precise file, only its containing directories could own a rule.
        for owner in target.parents:
            if owner == project:
                break
            if not owner.is_dir():
                continue
            path = target.relative_to(owner).as_posix()
            for policy in _read_boundaries(owner)[2]:
                if not _overlap(path, policy["path"]):
                    continue
                intersection = policy["path"] if is_within(policy["path"], path) else path
                if not any(is_within(intersection, allowed) for allowed in policy["allowed_paths"]):
                    raise TaskGraphError("nested protected path requires child project review")
        # A directory grant includes every nested project, even if the protected
        # leaf is not created yet. Do not enumerate siblings or follow links.
        stack = [target] if target.is_dir() else []
        while stack:
            owner = stack.pop()
            if owner in seen:
                continue
            seen.add(owner)
            if any(p["path"] not in p["allowed_paths"] for p in _read_boundaries(owner)[2]):
                raise TaskGraphError("directory grant includes a protected child project")
            with os.scandir(owner) as entries:
                stack.extend(owner / entry.name for entry in entries
                             if entry.name.casefold() != ".git" and entry.is_dir(follow_symlinks=False))


def check_inherited(root, task):
    if not task.get("paths"):
        return
    with write_guard._transaction(root, read=True) as (project, _):
        _check(task, _read_boundaries(project)[2])
        _check_children(project, task["paths"])
        # A nested checkout cannot import its parent's exceptional approval. Use the
        # owning project's adapter for patches outside its approved extension points.
        for parent in project.parents:
            prefix = project.relative_to(parent)
            for policy in _read_boundaries(parent)[2]:
                for name in task["paths"]:
                    path = (prefix / name).as_posix()
                    if _overlap(path, policy["path"]) and not any(
                            is_within(path, allowed) for allowed in policy["allowed_paths"]):
                        raise TaskGraphError("nested protected path requires parent project review")


def remember(root, task):
    """After a verified approval, retain verified restrictions, never the approval itself."""
    if not task.get("paths"):
        return
    contract = standards.resolve_standards_contract(task)
    if not contract or not contract["protected_paths"]:
        check_inherited(root, task)
        return
    # Re-read current authority before merging, including when resuming a prior revision.
    snapshot(root, task)
    hard = _hard_rules(root, contract, task)
    with write_guard._transaction(root) as (project, rows):
        file, node, policies = _read_boundaries(project)
        _check(task, policies)
        merged = {p["path"]: p for p in policies}
        changed = []
        for policy in contract["protected_paths"]:
            path, rule = policy["path"], policy["rule_id"]
            if rule not in hard:
                continue
            entry = dict(policy, allowed_paths=sorted(policy["allowed_paths"]))
            if merged.get(path) == entry:
                continue
            # An unrelated declaration must not replace an earlier protected rule.
            if path in merged:
                _check(dict(task, paths=[path]), [merged[path]])
            changed.append(path)
            merged[path] = entry
        if not changed:
            return
        if write_guard._conflicts(project, rows, changed, ()):
            raise TaskGraphError("changing upstream rules requires the affected writers to stop")
        updated = [merged[path] for path in sorted(merged)]
        private_storage.save_json(file, dict(node=node, policies=updated,
                                  checksum=records.digest(private_storage.json_body(updated))))
        marker = file.with_suffix(".initialized")
        if not marker.exists():
            marker.touch(mode=0o600, exist_ok=False)
            private_storage.sync_directory(file.parent)


def inputs(task) -> list[str]:
    """只复制项目侧选读输入，内置规范由插件提供，写目标交给工作区基线处理。"""
    access = task.get("controlled_document_access", {})
    if not isinstance(access, dict) or not isinstance(access.get("documents", []), list):
        raise TaskGraphError("invalid controlled_document_access")
    selected = []
    for document in access.get("documents", []):
        if not isinstance(document, dict):
            raise TaskGraphError("invalid controlled document")
        path = safe_relative_path(document.get("path"), "controlled document")
        if (document.get("mode") != "skip" and not builtin_source_path(path)
                and not any(_overlap(path, target) for target in task["paths"])):
            selected.append(path)
    return selected


def _catalog(root, task, contract):
    adapter = task.get("adapter", "project.yaml")
    if adapter not in ("project.yaml", ".awf/project.yaml"):
        raise TaskGraphError("invalid standards adapter")
    if not (root / adapter).exists() and not (root / adapter).is_symlink():
        other = ".awf/project.yaml" if adapter == "project.yaml" else "project.yaml"
        if contract or (root / other).exists() or (root / other).is_symlink():
            raise TaskGraphError("select the existing project standards adapter")
        index, directory, digest = "docs/STANDARDS.md", "docs/standards", None
    else:
        docs, digest = adapter_docs(root, adapter)
        index, directory = docs["standards"], docs["standards_root"].rstrip("/")
    data = read_file(root / index)
    if data is None:
        tree = root / directory
        if tree.is_symlink() or any(p.is_symlink() for p in tree.parents):
            raise TaskGraphError("unsafe standards directory")
        if tree.exists() and any(standard_domain(str(p), str(tree)) == "engineering" for p in tree.iterdir()):
            raise TaskGraphError("project engineering standards require a standards index")
    if not contract:
        if data is not None:
            raise TaskGraphError("project standards require standards_contract")
        return None
    if (task["controlled_document_access"]["adapter"] != adapter or contract["root"] != directory
            or contract["index_path"] != index
            or contract["index_fingerprint"] != (records.digest(data) if data is not None else None)):
        raise TaskGraphError("standards index or adapter differs from project authority")
    return digest


def _hard_rules(root, contract, task):
    hard = {}
    for document in task["controlled_document_access"]["documents"]:
        path = document["path"]
        if document["mode"] == "skip" or builtin_source_path(path) or path == contract["index_path"]:
            continue
        data = read_file(root / path)
        if data is None or records.digest(data) != document["content_fingerprint"]:
            raise TaskGraphError(f"project standards changed: {path}")
        leaf = contract["leaves"].get(path)
        if leaf is None:  # 原型证据与其他受控文档只核对指纹，不提供规则权威。
            continue
        body, errors = data.decode("utf-8"), []
        validate_rule_definitions(body, path, errors)
        rules = dict(STANDARD_RULE_RE.findall(body))
        if (errors or set(leaf["rule_ids"]) - rules.keys()
                or re.findall(r"(?im)^- Domain: (engineering|design)\s*$", body) != [leaf["domain"]]):
            raise TaskGraphError(f"invalid project standards rules: {path}")
        if leaf["domain"] == "engineering":
            for rule in document["rule_ids"]:
                if rules[rule] == "hard":
                    hard[rule] = document["applies_to"]
    return hard


def check_patch_files(workspace: Path, task: dict, directories=None) -> None:
    """允许新增和删除具体文件，拒绝将空缺的补丁目标在隔离区扩成目录。"""
    if directories is None:
        directories = task.get("approval", {}).get("exception_directories", [])
    for exception in task.get("standards_exceptions", []):
        for path in exception["patch_surface"]:
            target = _scope_path(workspace, path)
            if path in directories:
                if not target.is_dir():
                    raise TaskGraphError("approved upstream directory changed type or disappeared")
                continue
            if target.exists() and (not target.is_file() or target.stat().st_nlink != 1):
                raise TaskGraphError("patch_surface requires individual regular files")


def snapshot(root: Path, task: dict) -> dict:
    """复用冻结规范合同的读权限、领域覆盖与例外校验，仅返回需追加绑定的证据。"""
    check_inherited(root, task)
    exceptions = task.get("standards_exceptions", [])
    if not isinstance(exceptions, list) or not all(isinstance(e, dict) for e in exceptions):
        raise TaskGraphError("standards_exceptions must be an array of objects")
    contract = standards.resolve_standards_contract(task)
    if contract is None:
        if exceptions or "controlled_document_access" in task or "standards_contract" in task:
            raise TaskGraphError("standards_contract required")
        if task.get("paths"):
            _catalog(root, task, None)
        return {}
    gates = [e.get("gate") for e in exceptions]
    surface = ("design_ui" if task.get("role") == "xy-uiux" else
               "production_ui" if task.get("ui", "none") != "none" else "non_ui")
    writer = dict(task, task_type="writer", gates=gates, surface_kind=surface, owned_paths=task["paths"],
                  audit_surfaces=task.get("audit_surfaces", ["standards-conformance"]))
    standards.validate_standards_access(writer, 0, contract)
    if len(set(gates)) != len(gates) or any(g != g.strip() for g in gates):
        raise TaskGraphError("exception gates must be distinct canonical IDs")
    digest = _catalog(root, task, contract)
    hard = _hard_rules(root, contract, task)
    touched = {}
    for policy in contract["protected_paths"]:
        rule, boundary = policy["rule_id"], policy["path"]
        for path in task["paths"]:
            if not _overlap(path, boundary):
                continue
            if not paths_overlap(path, boundary):
                raise TaskGraphError("ambiguous protected path alias")
            # 父目录所有权只要求批准与保护区相交的部分，不能用更小的文件替代。
            if is_within(boundary, path):
                path = boundary
            if not any(is_within(path, scope) for scope in hard.get(rule, [])):
                raise TaskGraphError("protected path requires an applicable project engineering hard rule")
            if not any(is_within(path, allowed) for allowed in policy["allowed_paths"]):
                touched.setdefault(rule, set()).add(path)
    for exception in exceptions:
        patch = set(exception["patch_surface"])
        if patch != touched.get(exception["rule_id"]):
            raise TaskGraphError("patch_surface must list exactly the protected intersections")
        if not set(exception["verification_commands"]).issubset(task["commands"]):
            raise TaskGraphError("exception checks must be approved verification commands")
    directories = sorted({p for e in exceptions for p in e["patch_surface"] if _scope_path(root, p).is_dir()})
    check_patch_files(root, task, directories)
    result = {"exception_gates": sorted(gates), "standards_adapter_sha256": digest}
    if directories:
        result["exception_directories"] = directories
    return result
