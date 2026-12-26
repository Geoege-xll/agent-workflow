"""PM document projection helpers for C+ post-QA synchronization."""
from __future__ import annotations

from pathlib import Path, PurePosixPath
import re

from lib.documents.markdown_headings import atx_section_bounds, iter_visible_lines
from lib.documents.plan_documents import SECTIONS, parse_plan
from lib.harness.task_graph.model import TaskGraphError
from lib.harness.task_graph.records import file_digest


def _scoped_content(root: Path, relative: str) -> list | None:
    """Read an explicit file digest and executable bit without following symlinks."""
    target = root / relative
    if root.is_symlink() or any(parent.is_symlink() for parent in target.parents if parent.is_relative_to(root)):
        raise TaskGraphError("request QA content root and parents must be physical directories")
    if target.is_symlink():
        raise TaskGraphError("request QA content must not use symlinks")
    if target.is_dir() or not target.exists():
        return None
    return [file_digest(root, relative), target.lstat().st_mode & 0o111]


def projection_kind(path: str, docs: dict) -> str | None:
    """Architecture uses the fixed sibling of PROJECT; plans require normalized Markdown paths."""
    relative = PurePosixPath(path)
    if (relative.as_posix() != path or relative.is_absolute() or ".." in relative.parts
            or "\\" in path or relative.suffix != ".md"):
        return None
    project = PurePosixPath(docs["project"])
    if relative == project or relative == project.with_name("ARCHITECTURE.md"):
        return "index"
    return "plan" if relative.is_relative_to(docs["plans"]) else None


def capture_documents(root: Path, docs: dict, paths: list[str]) -> dict:
    """Capture SHA-256 baselines for an explicit list of configured PM document paths."""
    if (not isinstance(paths, list) or not paths or any(not isinstance(path, str) for path in paths)
            or len(set(paths)) != len(paths)):
        raise TaskGraphError("projection_paths requires unique exact PM document paths")
    for path in paths:
        if not projection_kind(path, docs):
            raise TaskGraphError("PM projection baseline is outside configured document paths")
    baselines = {}
    for path in paths:
        content = _scoped_content(root, path)
        if not content or content[1]:
            raise TaskGraphError("PM projection baseline requires an existing non-executable document")
        baselines[path] = content[0]
    return baselines


def _plan_evidence(body: str, path: str, *, new_evidence: bool = False, new_delivery: bool = False) -> tuple:
    """Strip only the explicitly projected plan fields so historical prose stays verbatim."""
    document = parse_plan(body, path, selected=True)
    changes = []
    if SECTIONS[3] in document.sections:
        start, end = atx_section_bounds(body, SECTIONS[3])
        start = body.index("\n", start, end) + 1
        first = re.match(r"(?:[ \t]*\r?\n)*[^\r\n]+", body[start:end])
        if first:
            changes.append((start, start + first.end()))
    delivered = ""
    if SECTIONS[4] in document.sections:
        start, end = atx_section_bounds(body, SECTIONS[4])
        content_start = body.index("\n", start, end) + 1
        delivered = body[content_start:end].strip()
        changes.append((start if new_delivery else content_start, end))
    evidence = ""
    evidence_line = None
    if SECTIONS[5] in document.sections:
        start, end = atx_section_bounds(body, SECTIONS[5])
        section = body[start:end]
        visible = "".join(iter_visible_lines(section.splitlines(keepends=True), hide_comments=True, list_fences=True))
        match = re.search(r"(?m)^- 验收证据[:：][ \t]*(.+)$", visible)
        if not match:
            raise TaskGraphError("PM projection requires one acceptance evidence line")
        evidence = match[1]
        evidence_line = len(body[:start + match.start()].splitlines()) + 1
        if new_evidence:
            if not re.fullmatch(r"## 批准依据与必要证据\s*\n- 批准依据[:：][^\n]+\n- 验收证据[:：][^\n]+\s*", section):
                raise TaskGraphError("first acceptance section requires only approval and evidence references")
            changes.append((start, end))
        else:
            changes.append((start + match.start(1), start + match.end(1)))
    header = body.split("\n## ", 1)[0]
    for name in ("已验收版本", "阶段"):
        match = re.search(r"(?m)^- " + name + r"[:：][ \t]*(.+)$", header)
        if not match:
            raise TaskGraphError("PM projection requires reviewed plan metadata")
        changes.append(match.span(1))
    stable = body
    for start, end in sorted(changes, reverse=True):
        stable = stable[:start] + stable[end:]
    return stable.rstrip("\r\n"), delivered, evidence, evidence_line, document
