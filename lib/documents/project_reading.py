"""Project standards from the bound pack. No shared read status and no generated project files."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
from urllib.parse import unquote

from lib.documents.markdown_headings import ATX_HEADING, visible_markdown_lines
from lib.documents.standard_paths import builtin_source_path, canonical_standard_path
from lib.documents.validate_project_docs import MARKDOWN_LINK_RE, STANDARD_RULE_RE, validate_rule_definitions
from lib.harness.task_graph.fields import safe_relative_path
from lib.harness.task_graph.model import TaskGraphError
from lib.runtime.safe_text import read_file


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _load(root, path, expected):
    relative = safe_relative_path(path, "standards path")
    data = read_file(root / relative)
    if data is None or _digest(data) != expected:
        raise TaskGraphError(f"missing or stale project standards: {path}")
    return data.decode("utf-8")


def review_hints(tasks, contract):
    """Preserve full reads and extra selectors when projecting Writers into the QA pack."""
    hints = {}
    paths = {leaf["path"] for leaf in contract["leaves"] if not builtin_source_path(leaf["path"])}
    for task in tasks:
        for doc in task.get("controlled_document_access", {}).get("documents", []):
            path = doc["path"]
            if path not in paths or doc["mode"] == "skip":
                continue
            extra = set(doc["sections_or_queries"]) - set(doc["rule_ids"])
            if doc["mode"] == "full":
                hints[path] = None
            elif extra and hints.get(path, []) is not None:
                hints[path] = sorted(extra.union(hints.get(path, [])))
    return dict(sorted(hints.items()))


def _plan(pack):
    contract, task = pack["standards_contract"], pack["task"]
    hints = review_hints([task], contract)
    for path, extra in pack.get("project_reading", {}).items():
        if extra is None or hints.get(path, []) is None:
            hints[path] = None
        else:
            hints[path] = sorted(set(extra).union(hints.get(path, [])))
    docs = {d["path"]: d for d in task.get("controlled_document_access", {}).get("documents", [])}
    plan = {}
    for leaf in contract["leaves"]:
        path = leaf["path"]
        if builtin_source_path(path):
            continue
        if not canonical_standard_path(path, contract["root"]) or path in plan:
            raise TaskGraphError(f"invalid project standards path: {path}")
        doc = docs.get(path)
        rules = set(leaf["rule_ids"])
        if task["task_type"] == "writer" and doc:
            if doc["mode"] == "skip":
                continue
            rules = set(doc["rule_ids"])
        if not rules or rules - set(leaf["rule_ids"]):
            raise TaskGraphError(f"missing project rule selection: {path}")
        plan[path] = (leaf["content_fingerprint"], sorted(rules), hints.get(path, []))
    if set(hints) - set(plan):
        raise TaskGraphError("reading hints outside selected project standards")
    return plan


def _markers(text, path):
    errors = []
    validate_rule_definitions(text, path, errors)
    if errors:
        raise TaskGraphError("; ".join(errors))
    lines = text.splitlines(keepends=True)
    visible = list(visible_markdown_lines(text))
    rules = {}
    for index, line in enumerate(visible):
        for match in STANDARD_RULE_RE.finditer(line):
            key = match[1]
            if key in rules:
                raise TaskGraphError(f"ambiguous project rule {key}: {path}")
            rules[key] = index
    headings = {i: (len(match[1]), match[2] or "") for i, line in enumerate(visible)
                if (match := ATX_HEADING.fullmatch(line))}
    return lines, rules, headings, visible


def outline(text, path):
    """Short discovery index, without copying rule bodies to the PM."""
    lines, rules, headings, _ = _markers(text, path)
    at = {}
    for key, i in rules.items():
        at.setdefault(i, []).append(key)
    return "\n".join(f"{i+1} {line.strip() if i not in at else ' '.join(at[i])}"
                     for i, line in enumerate(lines) if i in at or i in headings)


def _extract(text, path, rules, extra):
    lines, locations, headings, visible = _markers(text, path)
    missing = set(rules) - locations.keys()
    if missing:
        raise TaskGraphError(f"missing project rules in {path}: {sorted(missing)}")
    if extra is None:
        return text
    # Select complete clauses, continuation lines and enclosing section intros.
    # Include subordinate headings until a sibling rule or enclosing heading ends the clause.
    boundaries = sorted({0, *headings, *locations.values(), len(lines)})
    ends = dict(zip(boundaries, boundaries[1:]))
    parents, stack = {}, []
    for i in boundaries[:-1]:
        if i in headings:
            while stack and headings[stack[-1]][0] >= headings[i][0]:
                stack.pop()
        parents[i] = stack[-1] if stack else None
        if i in headings:
            stack.append(i)
    rule_lines = set(locations.values())
    pending = {locations[rule] for rule in rules}
    for query in extra:
        if query in locations:
            pending.add(locations[query])
            continue
        titles = [i for i, (_, title) in headings.items() if title == query]
        if len(titles) > 1:
            raise TaskGraphError(f"ambiguous project heading: {query}")
        if titles:
            start = titles[0]
            end = next((i for i in headings if i > start and headings[i][0] <= headings[start][0]), len(lines))
            pending.update(i for i in boundaries if start <= i < end)
        else:
            hits = [i for i, end in ends.items() if query in "\n".join(visible[i:end])]
            if not hits:
                raise TaskGraphError(f"unresolved project query in {path}: {query}")
            pending.update(hits)
    if 0 not in rule_lines:
        pending.add(0)
    selected = set()
    while pending:
        i = pending.pop()
        if i in selected:
            continue
        selected.add(i)
        # Nested notes/examples following a rule may refine its scope. Do not
        # include an adjacent, unrelated heading when it starts its own rules.
        if i in rule_lines:
            following = ends[i]
            while following in headings and parents[i] is not None and headings[following][0] > headings[parents[i]][0]:
                if ends[following] in rule_lines and not "".join(lines[following+1:ends[following]]).strip():
                    break
                pending.add(following)
                following = ends[following]
        if parents[i] is not None:
            pending.add(parents[i])
        for ref in re.findall(r"\[([a-z0-9][a-z0-9._-]*)\]", "\n".join(visible[i:ends[i]])):
            if ref in locations:
                pending.add(locations[ref])
    result, last = [], -1
    for start in sorted(selected):
        if start != last:
            result.append(f"\nL{start+1}\n")
        last = ends[start]
        result.extend(lines[start:last])
    return "".join(result)


def _linked(index, contract):
    # Only inventory links; a link never authorizes opening another file.
    base = Path(contract["index_path"]).parent
    paths = set()
    for raw in MARKDOWN_LINK_RE.findall("\n".join(visible_markdown_lines(index))):
        path = (base / unquote(raw.split("#", 1)[0])).as_posix()
        if canonical_standard_path(path, contract["root"]):
            paths.add(path)
    return paths


def material(root, pack, *, checks=None, offset=0, limit=0):
    """Hash all selected bytes while retaining only this page, without a total bundle size limit."""
    task, contract = pack["task"], pack["standards_contract"]
    index_path = contract["index_path"]
    index = _load(root, index_path, contract["index_fingerprint"])
    plan = _plan(pack)
    pieces = []
    size = 0
    content = hashlib.sha256()

    def emit(text):
        nonlocal size
        content.update(text.encode())
        if limit and size < offset + limit and size + len(text) > offset:
            pieces.append(text[max(0, offset - size):offset + limit - size])
        size += len(text)

    emit(index_path + "\n" + index)
    for path, (sha, rules, extra) in sorted(plan.items()):
        source = _load(root, path, sha)
        if checks is not None:
            severity = dict(STANDARD_RULE_RE.findall(source))
            missing = sorted(rule for rule in rules if rule not in checks or checks[rule] != severity.get(rule))
            if missing:
                raise TaskGraphError(f"missing or incorrect QA project rule coverage in {path}: {missing}")
        excerpt = _extract(source, path, rules, extra)
        emit(f"\n{path}\n{excerpt}")
    remaining = sorted(_linked(index, contract) - plan.keys())
    binding = [str(root), task["request_id"], task["id"], task["task_type"], task["agent_ref"],
               task.get("claim_basis_sha256"), task.get("task_revision"), task.get("qa_review_revision"),
               task.get("owned_paths"), task.get("qa_scope_fingerprint"),
               pack.get("qa_checkpoint_fingerprint"), contract["index_fingerprint"], plan, content.hexdigest()]
    sha = _digest(json.dumps(binding, sort_keys=True, separators=(",", ":")).encode())
    return "".join(pieces), size, sha, remaining


def page(root, pack, path, *, offset, limit, expected, known):
    if not pack["task"].get("agent_ref") or str(path) != pack["standards_contract"]["index_path"]:
        raise TaskGraphError("project standards require the bound instance and its configured index")
    if offset < 0 or not 1 <= limit <= 24000 or (offset and not expected) or (known and (offset or expected)):
        raise TaskGraphError("invalid standards page range or continuation")
    text, size, digest, remaining = material(root, pack, offset=offset, limit=limit)

    def cursor(position):
        return _digest(f"{digest}:{position}".encode())

    if offset >= size or (expected and expected != cursor(offset)):
        raise TaskGraphError("invalid standards offset or changed reading scope")
    if known == digest:
        return {"status": "unchanged", "sha256": digest}
    stop = offset + len(text)
    result = {"text": text, "next_offset": stop if stop < size else None}
    if stop < size:
        result["version"] = cursor(stop)
    else:
        result.update(sha256=digest, unselected=remaining)
    return result


def verify(root, pack, details, *, coverage=None):
    """Check actual source bytes on fresh delivery only, never reopen historical standards."""
    if pack["standards_contract"]["index_fingerprint"] is None:
        if details.get("project_read") is not None:
            raise TaskGraphError("unexpected project_read without project standards")
        return
    receipt = details.get("project_read")
    if not isinstance(receipt, dict) or set(receipt) != {"sha256", "excluded"} or not isinstance(receipt["excluded"], list):
        raise TaskGraphError("project_read requires the bound standards SHA and exclusion decisions")
    try:
        checks = None if coverage is None else {row["rule_id"]: row["severity"] for row in coverage["rule_checks"]}
        _, _, digest, remaining = material(root, pack, checks=checks)
    except (ValueError, OSError) as exc:
        raise TaskGraphError(str(exc)) from exc
    if receipt["sha256"] != digest:
        raise TaskGraphError("project_read differs from current sources, task or instance")
    paths = []
    for group in receipt["excluded"]:
        if (not isinstance(group, dict) or set(group) != {"paths", "reason"}
                or not isinstance(group["reason"], str) or not group["reason"].strip()
                or not isinstance(group["paths"], list) or not group["paths"]
                or not all(isinstance(path, str) for path in group["paths"])):
            raise TaskGraphError("each project_read exclusion needs paths and a reason")
        paths.extend(group["paths"])
    if sorted(paths) != remaining:
        raise TaskGraphError(f"account for each unselected project standard exactly once: {remaining}")
