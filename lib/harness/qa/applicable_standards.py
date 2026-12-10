"""Project verifiable standards candidates from a frozen review target."""

from lib.documents.standard_paths import builtin_source_path, source_domain
from lib.documents.validate_project_docs import parse_docs
from lib.harness.qa.foundation import _frozen_scope_paths
from lib.harness.task_graph.fields import is_within
from lib.harness.task_graph.model import TaskGraphError
from lib.harness.task_graph.standards import verify_known_qa_standards
from lib.runtime.safe_text import read_file


def prepare(root, pack, *, writers=(), changed_paths=None, explicit=None):
    """Report known applicability and open questions before dispatch.

    A mapped document is a source of candidates only when its exact paths are
    in this review. A frozen required rule is evidence of a request-wide gate.
    Neither observation supplies the independent Reviewer's disposition.
    """
    task, contract = pack["task"], pack["standards_contract"]
    if changed_paths is None:
        changed_paths = _frozen_scope_paths(task["qa_scope_ref"]) if task.get("qa_scope_ref") else ()
    paths = sorted(set(changed_paths))
    writers = tuple(writers)
    sources = {builtin_source_path(leaf["path"]) or leaf["path"]: leaf for leaf in contract["leaves"]}
    required = {rule for key in ("required_engineering_rule_ids", "required_design_rule_ids")
                for rule in contract[key]}
    selected = {}
    issues = []
    gates = set().union(*(set(item["gates"]) for item in (*writers, task)))
    missing_gates = sorted(gates - set(pack["approved_gates"]))
    if missing_gates:
        issues.append({"kind": "approvals_unavailable", "gates": missing_gates})

    def add(path, sha, rule, affected, basis):
        identity = builtin_source_path(path) or path
        owner = sources.get(identity)
        key = (identity, sha, rule)
        row = selected.setdefault(key, {"path": owner["path"] if owner else path,
                                       "content_fingerprint": sha, "rule_id": rule, "source_anchor": rule,
                                       "domain": source_domain(path, contract["root"]),
                                       "affected_paths": set(), "match_basis": set()})
        row["affected_paths"].update(affected)
        row["match_basis"].add(basis)

    for leaf in sources.values():
        for rule in required.intersection(leaf["rule_ids"]):
            add(leaf["path"], leaf["content_fingerprint"], rule, (), "frozen_required_rule")
        for policy in contract["protected_paths"]:
            matches = [path for path in paths if is_within(path, policy["path"])]
            if matches and policy["rule_id"] in leaf["rule_ids"]:
                add(leaf["path"], leaf["content_fingerprint"], policy["rule_id"], matches, "protected_path")

    adapters = set()
    mapped = {path: set() for path in paths}
    domains = {path: set() for path in paths}
    for participant in (*writers, task):
        owners = participant.get("owned_paths", []) if participant is not task else paths
        affected = {path for path in paths if any(is_within(path, owner) for owner in owners)}
        if not affected:
            continue
        if participant is not task:
            for path in affected:
                domains[path].add("engineering")
                if participant.get("surface_kind") == "production_ui":
                    domains[path].add("design")
        access = participant.get("controlled_document_access") or {}
        if access.get("adapter"):
            adapters.add(access["adapter"])
        for document in access.get("documents", []):
            domain = source_domain(document["path"], contract["root"])
            if domain is None or document["mode"] == "skip" or not document["rule_ids"]:
                continue
            matches = {path for path in affected if any(is_within(path, area) for area in document["applies_to"])}
            if matches:
                for path in matches:
                    mapped[path].add(domain)
                for rule in document["rule_ids"]:
                    add(document["path"], document["content_fingerprint"], rule, matches,
                        "controlled_document_access:" + participant["id"])

    available = [(name, body) for name in ("project.yaml", ".awf/project.yaml")
                 if (body := read_file(root / name)) is not None]
    if len(available) > 1 or (available and adapters and adapters != {available[0][0]}):
        issues.append({"kind": "ambiguous_adapter", "paths": sorted(adapters | {name for name, _ in available})})
    elif available:
        name, body = available[0]
        docs = parse_docs(root / name, body=body)
        if (docs.get("standards", "docs/STANDARDS.md") != contract["index_path"]
                or docs.get("standards_root", "docs/standards").rstrip("/") != contract["root"]):
            issues.append({"kind": "changed_adapter", "path": name})

    if explicit is not None:
        verify_known_qa_standards(pack, explicit, root)
        for leaf in explicit:
            for rule in leaf["rule_ids"]:
                add(leaf["path"], leaf["content_fingerprint"], rule, (), "explicit_applicability")
    elif not paths:
        issues.append({"kind": "review_scope_unavailable"})
    else:
        for path in paths:
            missing = (domains[path] or {"engineering"}) - mapped[path]
            if missing:
                issues.append({"kind": "unmapped_path", "path": path, "domains": sorted(missing)})

    leaves = {}
    for (_, sha, rule), row in sorted(selected.items()):
        row["affected_paths"] = sorted(row["affected_paths"])
        row["match_basis"] = sorted(row["match_basis"])
        leaf = leaves.setdefault((row["path"], sha), {"path": row["path"], "content_fingerprint": sha, "rule_ids": []})
        leaf["rule_ids"].append(rule)
    for leaf in leaves.values():
        frozen = sources.get(builtin_source_path(leaf["path"]) or leaf["path"])
        try:
            verify_known_qa_standards(pack, [leaf], root)
        except TaskGraphError as exc:
            if frozen is None:
                kind = "omitted_source"
            elif set(leaf["rule_ids"]) - set(frozen["rule_ids"]):
                kind = "omitted_rule"
            else:
                kind = "source_unavailable"
            issues.append({"kind": kind, "path": leaf["path"], "detail": str(exc)})
    if not leaves:
        issues.append({"kind": "no_identified_rules"})
    return {"status": "needs_review" if issues else "matched", "changed_paths": paths,
            "candidates": [selected[key] for key in sorted(selected)], "issues": issues,
            "next_action": "resolve_current_standards_evidence" if issues else "continue_existing_handoff"}
