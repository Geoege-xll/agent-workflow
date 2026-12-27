"""按实际角色和被选 Skill 生成原件参考导航，不授予读取权限。"""
from pathlib import Path
import re

from lib.runtime.safe_text import read_material as read_file
from lib.skills import bound_skills as session_skills


def _selection_rules(policy, role):
    """Keep common rules verbatim. Only defer known, separately addressable guidance."""
    deferred = {
        "Recommended Web, Apple and mobile UI candidates",
        "Design method selection for xy-uiux",
        "Impeccable design guidance",
        "Design topic query",
        "Desktop verification",
    }
    sections = re.split(r"(?m)(?=^## )", policy)
    headings = [section.split("\n", 1)[0][3:] for section in sections[1:]]
    if any(headings.count(name) != 1 for name in deferred):
        return policy
    if role == "xy-uiux":
        deferred.remove("Design method selection for xy-uiux")
    if role == "xy-desktop":
        deferred.remove("Desktop verification")
    selected = [sections[0]]
    for title, section in zip(headings, sections[1:], strict=True):
        if title not in deferred:
            selected.append(section)
    selected.append("Before any applicable selection or use, including cross-stack review, read the relevant "
                    "sections below from the verified policy above, including dependencies and exceptions. "
                    "If uncertain, read the full policy.\n")
    selected.extend("- " + title + "\n" for title in headings if title in deferred)
    return "".join(selected)


def _ordinary_references(host, packaged, reviewer):
    """Package-relative paths and navigation hints, never a grant of read authority."""
    refs = [
        ("xy-code-standards", "rules.md", ("Verification policy",
                                         "Responsibilities, file structure and design patterns",
                                         "Data semantics and precision")),
        ("xy-build-verify", "verification-scope.md",
         ("Determine minimum sufficient verification first", "Verification by change type",
          "Independent QA review and PM delivery" if reviewer else "Handoff and valid evidence")),
    ]
    if reviewer:
        refs.extend([
            (None, "pm-integration.md", ("Native review method",)),
            ("xy-qa-review", "inputs.md", ("Inputs", "Current review scope", "Bound Reviewer decisions",
                                           "Fixed receipt construction")),
            ("xy-qa-review", "implementation-acceptance.md",
             ("Scope, source and verification", "Independent standards coverage")),
            ("xy-workflow", "closeout.md", ("Session closeout",)),
        ])
    for skill, name, titles in refs:
        base = Path(session_skills.builtin_path(skill, packaged)).parent if skill else Path("platforms") / host
        yield base / "references" / name, titles


def _reference_sections(body, name, titles, reviewer):
    from lib.documents.markdown_headings import ATX_HEADING, atx_section_bounds, heading_ranges
    from lib.documents.validate_project_docs import STANDARD_RULE_RE

    if not reviewer or name == "pm-integration.md":
        return [(*atx_section_bounds(body, title), title) for title in titles]

    # Shared reviewers cannot shell out to search for missing headings or rule IDs.
    # Index the original guides once, including introductions and conditional branches.
    sections = []
    seen = set()
    for start, end in heading_ranges(body, (), outline=False, subtree=True):
        if not seen and start:
            sections.append((0, start, "Preamble"))
        heading = ATX_HEADING.fullmatch(body[start:end].partition("\n")[0].rstrip("\r"))
        if not heading or not heading[2] or heading[2] in seen:
            raise ValueError("ambiguous reference heading")
        title = heading[2]
        seen.add(title)
        if name == "rules.md":
            ids = [rule for rule, _ in STANDARD_RULE_RE.findall(body[start:end])]
            if ids:
                title += " " + ",".join(ids)
        sections.append((start, end, title))
    if not seen.issuperset(titles):
        raise ValueError("missing reference heading")
    return sections


def _reference_ranges(host, packaged, reviewer, *, package, include_method=False):
    """Navigation only. Use the same bound package for coordinates and reads."""

    rows = []
    for relative, titles in _ordinary_references(host, packaged, reviewer):
        name = relative.name
        path = package / relative
        raw = read_file(path)
        ranges = []
        try:
            if not raw or b"\r" in raw.replace(b"\r\n", b""):
                raise ValueError("missing or ambiguous reference lines")
            body = raw.decode("utf-8")
            for start, end, title in _reference_sections(body, name, titles, reviewer):
                first = body.count("\n", 0, start) + 1
                last = body.count("\n", 0, end) + int(body[end - 1] != "\n")
                location = f"{first}+{last - first + 1}" if host == "claude" else f"{first}-{last}"
                ranges.append(f"{location} {title}")
        except ValueError:
            # Never publish a partial map. Keep the bound Claude Read path for fallback.
            if host == "claude":
                rows.append(str(path))
        else:
            row = (str(path) if host == "claude" else name) + " " + " | ".join(ranges)
            if include_method and name == "pm-integration.md":
                # The one unconditional host section, from the same bound bytes as its coordinates.
                row += "\n" + body[start:end]
            rows.append(row)
    return "\n".join(rows)
