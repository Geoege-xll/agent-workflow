"""在会话立项和复核时按项目规范验证受保护上游，例外授权由用户事件单独确认。"""

from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path
from urllib.parse import unquote

from lib.documents.standard_paths import (
    BUILTIN_STANDARD_SOURCES, builtin_source_path, canonical_standard_path, standard_domain,
)
from lib.documents.markdown_headings import visible_markdown_lines
from lib.documents.markdown_links import document_links
from lib.documents.validate_project_docs import STANDARD_RULE_RE, builtin_standard_rule_catalog, validate_rule_definitions
from lib.harness.task_graph import records, standards
from lib.harness.task_graph.fields import _scope_path, is_within, paths_overlap, safe_relative_path
from lib.harness.task_graph.model import TaskGraphError
from lib.project.validate_project_config import validate_docs
from lib.runtime.safe_text import read_file


def _surface_domains(task: dict) -> tuple[str, ...]:
    if task.get("role") == "xy-uiux":
        return ("design",)
    if task.get("ui", "none") != "none":
        return ("engineering", "design")
    return ("engineering",)


def _project_standard_leaf(root: Path, rel_path: str, directory: str, expected_domain: str) -> dict | None:
    if not canonical_standard_path(rel_path, directory) or standard_domain(rel_path, directory) != expected_domain:
        return None
    body = read_file(root / rel_path)
    if not body or not body.strip():
        return None
    text = body.decode("utf-8")
    errors: list[str] = []
    validate_rule_definitions(text, rel_path, errors)
    if errors:
        raise TaskGraphError("; ".join(errors))
    rules = STANDARD_RULE_RE.findall(text)
    if not rules:
        return None
    if re.findall(r"(?im)^- Domain: (engineering|design)\s*$", text) != [expected_domain]:
        raise TaskGraphError(f"invalid project standards domain: {rel_path}")
    return {
        "path": rel_path,
        "domain": expected_domain,
        "content_fingerprint": records.digest(body),
        "rule_ids": [rule_id for rule_id, _ in rules],
    }


def derive_standards(root: Path, task: dict) -> tuple[dict, dict] | None:
    """Auto-derive and freeze standards_contract and controlled_document_access from project.yaml.

    Only runs at session-propose intake when both fields and standards_exceptions are omitted.
    Explicit caller contracts, protected_paths, and snapshot() strict verification remain unchanged.
    """
    if (not task.get("paths") or task.get("reverify") or task.get("solution_consultation")
            or "standards_contract" in task or "controlled_document_access" in task
            or task.get("standards_exceptions")):
        return None
    adapter = task.get("adapter", "project.yaml")
    if adapter not in ("project.yaml", ".awf/project.yaml"):
        return None
    if not (root / adapter).exists() and not (root / adapter).is_symlink():
        return None
    docs, _ = adapter_docs(root, adapter)
    index, directory = docs["standards"], docs["standards_root"].rstrip("/")
    data = read_file(root / index)
    if data is None:
        return None

    required_domains = _surface_domains(task)
    index_text = data.decode("utf-8")
    linked_by_domain: dict[str, list[str]] = {domain: [] for domain in required_domains}
    seen_linked: set[str] = set()
    for _, link in document_links(visible_markdown_lines(index_text)):
        raw = unquote(link.raw.split("#", 1)[0].split("?", 1)[0])
        if not raw or raw.startswith("/") or "://" in raw:
            continue
        target = os.path.normpath(Path(index).parent / raw)
        domain = standard_domain(target, directory)
        if domain in linked_by_domain and target not in seen_linked:
            seen_linked.add(target)
            linked_by_domain[domain].append(target)

    tree = root / directory
    if tree.exists() and (tree.is_symlink() or any(p.is_symlink() for p in tree.parents)):
        raise TaskGraphError("unsafe standards directory")

    project_leaves: list[dict] = []
    seen_leaf_paths: set[str] = set()
    for domain in required_domains:
        candidates = list(linked_by_domain[domain])
        if not candidates and tree.is_dir():
            candidates = sorted(
                path.relative_to(root).as_posix()
                for path in tree.iterdir()
                if path.is_file() and standard_domain(path.relative_to(root).as_posix(), directory) == domain
            )
        for rel_path in candidates:
            if rel_path in seen_leaf_paths:
                continue
            leaf = _project_standard_leaf(root, rel_path, directory, domain)
            if leaf is not None:
                seen_leaf_paths.add(rel_path)
                project_leaves.append(leaf)

    builtin_catalog = builtin_standard_rule_catalog(Path(__file__).resolve().parents[3])
    builtin_leaves: list[dict] = []
    for builtin_path, domain in BUILTIN_STANDARD_SOURCES.items():
        if domain not in required_domains:
            continue
        current = builtin_catalog[builtin_path]
        builtin_leaves.append({
            "path": builtin_path,
            "domain": domain,
            "content_fingerprint": current["content_fingerprint"],
            "rule_ids": list(current["rules"]),
        })

    leaves = [*builtin_leaves, *project_leaves]
    required_eng = list(dict.fromkeys(
        rule_id for leaf in leaves if leaf["domain"] == "engineering" for rule_id in leaf["rule_ids"]
    )) if "engineering" in required_domains else []
    required_design = list(dict.fromkeys(
        rule_id for leaf in leaves if leaf["domain"] == "design" for rule_id in leaf["rule_ids"]
    )) if "design" in required_domains else []

    index_fp = records.digest(data)
    contract = {
        "index_path": index,
        "root": directory,
        "index_fingerprint": index_fp,
        "required_engineering_rule_ids": required_eng,
        "required_design_rule_ids": required_design,
        "leaves": leaves,
        "protected_paths": [],
    }
    applies_to = list(dict.fromkeys(task["paths"]))
    documents = [
        {
            "path": index,
            "mode": "full",
            "reason": "Auto-derived project standards index",
            "sections_or_queries": [],
            "content_fingerprint": index_fp,
            "applies_to": applies_to,
            "rule_ids": [],
        },
        *[
            {
                "path": leaf["path"],
                "mode": "full",
                "reason": f"Auto-derived applicable {leaf['domain']} standards",
                "sections_or_queries": [],
                "content_fingerprint": leaf["content_fingerprint"],
                "applies_to": applies_to,
                "rule_ids": list(leaf["rule_ids"]),
            }
            for leaf in leaves
        ],
    ]
    access = {"adapter": adapter, "documents": documents}
    return contract, access


def adapter_docs(root: Path, relative: str) -> tuple[dict[str, str], str]:
    """Reuse project adapter docs parsing and path validation."""
    expected = records.file_digest(root, relative)
    body = records.read_record(root / relative)
    if records.digest(body) != expected:
        raise TaskGraphError("adapter changed while reading init decisions")
    lines = body.decode("utf-8").splitlines()
    sections = [line for line in lines if re.match(r"^docs\s*:", line)]
    if len(sections) != 1 or not re.fullmatch(r"docs:\s*(?:#.*)?", sections[0]):
        raise TaskGraphError("init adapter requires exactly one block docs section")
    errors: list[str] = []
    docs = validate_docs(lines, root, errors)
    if errors:
        raise TaskGraphError("invalid init adapter docs: " + "; ".join(errors))
    return docs, expected


def _key(path):
    return unicodedata.normalize("NFD", path.casefold())


def _overlap(path, other):
    return paths_overlap(_key(path), _key(other))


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


def review_domains(task):
    surfaces = set(task.get("audit_surfaces", []))
    domains = set()
    if task.get("role") == "xy-uiux" or task.get("ui", "none") != "none" or surfaces & {
            "ui", "design-standards", "accessibility"}:
        domains.add("design")
    if not domains or surfaces & {"code", "engineering-conformance"} or task.get("ui", "none") == "direct":
        domains.add("engineering")
    return domains


def _review_sources(index, data, directory, root, task):
    """Follow only project rule leaves and their explicit local dependencies."""
    domains = review_domains(task)
    sources = {}
    indexed = set()
    owners = None
    pending = [index]
    while pending:
        path = pending.pop()
        if path in sources:
            continue
        body = data if path == index else read_file(root / path)
        if not body or not body.strip():
            raise TaskGraphError(f"missing or empty review standards source: {path}")
        text = body.decode()
        errors = []
        validate_rule_definitions(text, path, errors)
        if errors:
            raise TaskGraphError("; ".join(errors))
        rules = STANDARD_RULE_RE.findall(text)
        if path == index and rules:
            raise TaskGraphError("standards index must not define leaf rules")
        if rules and re.findall(r"(?im)^- Domain: (engineering|design)\s*$", text) != [standard_domain(path, directory)]:
            raise TaskGraphError(f"invalid project standards domain: {path}")
        if rules:
            if path not in indexed:
                raise TaskGraphError(f"standards leaf is not linked from {index}: {path}")
            if owners is None:
                catalog = builtin_standard_rule_catalog(Path(__file__).resolve().parents[3])
                owners = {key for row in catalog.values() for key in row["rules"]}
            for key, _ in rules:
                if key in owners:
                    raise TaskGraphError(f"duplicate standards rule ID {key}: {path}")
                owners.add(key)
        sources[path] = records.digest(body)
        for _, link in document_links(visible_markdown_lines(text)):
            raw = unquote(link.raw.split("#", 1)[0].split("?", 1)[0])
            if not raw or raw.startswith("/") or "://" in raw:
                continue
            target = os.path.normpath(Path(path).parent / raw)
            domain = standard_domain(target, directory)
            if not domain:
                continue
            if path == index:
                indexed.add(target)
                if domain not in domains:
                    continue
            if not canonical_standard_path(target, directory):
                raise TaskGraphError(f"invalid standards reference: {target}")
            pending.append(target)
    return sources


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
    sources = None
    if data is not None and task.get("reverify") and not contract:
        sources = _review_sources(index, data, directory, root, task)
    if data is None or sources:
        tree = root / directory
        if tree.is_symlink() or any(p.is_symlink() for p in tree.parents):
            raise TaskGraphError("unsafe standards directory")
        # Like validate_project_docs, distinguish retained notes from rule sources.
        # An unrelated design leaf cannot prevent a backend-only change.
        domains = review_domains(task)
        if not task.get("reverify"):
            domains.add("engineering")
        for path in tree.iterdir() if tree.exists() else ():
            domain = standard_domain(str(path), str(tree))
            if domain not in domains or (sources and path.relative_to(root).as_posix() in sources):
                continue
            body = read_file(path)
            errors = []
            if body is None:
                raise TaskGraphError(f"standards source disappeared: {path}")
            text = body.decode("utf-8")
            validate_rule_definitions(text, str(path), errors)
            if errors or STANDARD_RULE_RE.search(text):
                if sources:
                    raise TaskGraphError(f"standards leaf is not linked from {index}: {path}")
                raise TaskGraphError(f"project {domain} standards require a standards index: {path}")
    if not contract:
        if sources:
            return dict(index_path=index, index_present=True, sources=sources)
        if data is not None:
            raise TaskGraphError(f"project standards require standards_contract and controlled_document_access: read {index} and applicable leaves under {directory} using {adapter}")
        if "engineering" not in domains:
            return dict(index_path=index, index_present=False, checked_domains=sorted(domains))
        return dict(index_path=index, index_present=False, engineering_leaves_present=False)
    if (task["controlled_document_access"]["adapter"] != adapter or contract["root"] != directory
            or contract["index_path"] != index):
        raise TaskGraphError(f"standards index location differs from project adapter {adapter}: {index}")
    if contract["index_fingerprint"] != (records.digest(data) if data is not None else None):
        cause = "missing" if data is None else "fingerprint changed"
        raise TaskGraphError(f"standards index {cause}: {index}")
    return digest


def review_catalog(root, task):
    """Distinguish a checked absent catalog from an omitted standards contract."""
    contract = standards.resolve_standards_contract(task)
    if contract is None:
        return _catalog(root, task, None)
    _catalog(root, task, contract)
    return dict(index_path=contract["index_path"], contract_in_scope=True)


def _hard_rules(root, contract, task):
    hard = {}
    for document in task["controlled_document_access"]["documents"]:
        path = document["path"]
        if document["mode"] == "skip" or builtin_source_path(path) or path == contract["index_path"]:
            continue
        data = read_file(root / path)
        leaf = contract["leaves"].get(path)
        if data is None or records.digest(data) != document["content_fingerprint"]:
            source = "project standards leaf" if leaf is not None else "controlled document"
            cause = "missing" if data is None else "fingerprint changed"
            raise TaskGraphError(f"{source} {cause}: {path}")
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
