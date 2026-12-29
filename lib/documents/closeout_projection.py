"""独立验收前后的计划、导航及已授权文档正文保护。"""
from collections import Counter
import os
from pathlib import Path
import re

from lib.runtime.safe_text import read_file
from lib.runtime import record_io as records
from lib.runtime.record_io import json_digest as _digest
from lib.runtime.scope_fields import paths_overlap, string_list
from lib.runtime.contracts import require as _require
from lib.documents import document_projection as documents
from lib.documents.document_links import validate_document_links
from lib.documents.knowledge import execution_lines
from lib.documents.markdown_headings import ATX_HEADING, iter_visible_lines
from lib.documents.markdown_links import line_links
from lib.documents.plan_documents import SECTIONS, _validate_project_links, validate_selected_plans
from lib.documents.plan_projection import _plan_evidence, projection_kind
from lib.documents.validate_project_docs import project_docs_layout


def _docs(root, task):
    return {path: (None if before is None and read_file(root / path) is None
                   else records.file_digest(root, path))
            for path, before in task["document_baseline"].items()}


def _unsafe_lines(text):
    # Historical Markdown may contain examples. Never permit a *new* example,
    # comment or reference definition to change how a previous paragraph renders.
    return Counter(records.digest(line.encode()) for line in text.splitlines()
                   if re.search(r"<!--|</?[A-Za-z]|\x60{3}|~{3}|^[ \t]*(?:>|\[[^]]+\]:)|^ {4}|^\t", line))


def _architecture_target(task, *, proposed=False):
    """只从草稿正文产生目标；路径本身仅授予导航范围。"""
    drafts = task.get("drafts", {})
    for name, text in drafts.items():
        if Path(name).name != "ARCHITECTURE.md":
            continue
        _require(not task.get("solution_consultation") and not task.get("reverify")
                 and task.get("ui") not in ("prototype_only", "prototype_first")
                 and isinstance(text, str) and any(line.strip() and not line.lstrip().startswith("#")
                        for line in iter_visible_lines(text.splitlines(), hide_comments=True)),
                 "architecture text needs substantive approved text and independent production review")
        if not proposed:
            approval = task["approval"]
            _require(approval["scope"].get("drafts") == drafts
                     and approval["scope"].get(documents.FIELD) == task[documents.FIELD],
                     "architecture text differs from frozen approval scope")
        return dict(path=name, sha256=records.digest(text.encode()))
    return None


def capture_closeout(root, task, *, proposed=False):
    """核对计划草稿和原件，立项时没有授权，绑定时重核冻结决定和实际原件。"""
    adapter = task.get("adapter", "project.yaml")
    _require(adapter in ("project.yaml", ".awf/project.yaml"), "invalid adapter")
    names = documents.paths(root, adapter, task[documents.FIELD])
    drafts = task.get("drafts", {})
    _require(isinstance(drafts, dict) and all(isinstance(p, str) and isinstance(body, str) for p, body in drafts.items())
             and (not drafts or (drafts.keys() <= names and
                                (proposed or drafts == task["approval"]["scope"].get("drafts")))),
        "new topics require approved added drafts")
    names.update(string_list(task.get("document_paths", []), "document_paths"))
    if names or (root / adapter).exists():
        _, docs = project_docs_layout(root, Path(adapter))
        _require(all(projection_kind(name, docs) for name in names), "invalid PM documents")
        reserved = [docs["plans"], docs["project"], str(Path(docs["project"]).with_name("ARCHITECTURE.md"))]
        _require(not any(paths_overlap(a.casefold(), b.casefold()) for a in task["paths"] for b in reserved),
                 "PM owns controlled documents")
    baseline = {}
    plans = {}
    navigation = {}
    selected_topics = {}
    architecture = _architecture_target(task, proposed=proposed)
    for name in sorted(names):
        body = read_file(root / name)
        kind = projection_kind(name, docs)
        if architecture and name == architecture["path"]:
            _require(name == str(Path(docs["project"]).with_name("ARCHITECTURE.md"))
                     and (body is not None or (task[documents.FIELD]["change_type"] == "added"
                                              and docs["project"] in names))
                     and not (execution_lines(drafts[name]) - execution_lines((body or b"").decode())),
                     "new architecture requires a projected index and substantive approved text")
            baseline[name] = records.digest(body) if body is not None else None
            continue
        if name in drafts:
            _require(task[documents.FIELD]["change_type"] == "added" and body is None and kind == "plan"
                     and docs["project"] in names, "drafts require absent topics and the projected project index")
            baseline[name] = None
            body = drafts[name].encode()
        else:
            _require(body is not None, "missing controlled document")
            baseline[name] = records.digest(body)
        text = body.decode()
        if kind == "plan":
            stable, delivered, evidence, line, plan = _plan_evidence(text, name)
            if name in task[documents.FIELD]["affected_features"] and name not in drafts:
                selected_topics[root / name] = plan, text
            if name in drafts:
                _require(plan.accepted_version == "none" and SECTIONS[5] not in plan.sections,
                         "new topic draft cannot claim prior acceptance")
            plans[name] = dict(stable=_digest(stable), delivered=delivered, evidence=evidence,
                               evidence_line=text.splitlines()[line-1] if line else None, stage=plan.stage,
                               version=plan.accepted_version, unsafe=_unsafe_lines(text), logs=execution_lines(text),
                               first=SECTIONS[5] not in plan.sections, new_delivery=SECTIONS[4] not in plan.sections)
        else:
            navigation[name] = sorted({link.raw for row in text.splitlines() for link in line_links(row)})
    if selected_topics and task[documents.FIELD]["project_index_update"] == "not_required":
        project = root / docs["project"]
        _require((body := read_file(project)) is not None, "missing project topic index")
        _validate_project_links(root, root / docs["plans"], project, body.decode(), selected_topics, selected_only=True)
    return dict(reviewed_plans=plans, reviewed_navigation=navigation, document_baseline=baseline)


def _verify_topic(root, name, task):
    before = task["reviewed_plans"][name]
    text = read_file(root / name).decode()
    stable, delivered, evidence, _, plan = _plan_evidence(
        text, name, new_evidence=before["first"], new_delivery=before["new_delivery"])
    old = before["delivered"]
    if before["first"]:
        approval = task["approval"]["digest"]
        _require(re.fullmatch(r"[a-f0-9]{64}", approval)
                 and plan.approval_basis in (approval, "requirements_approved@" + approval),
                 "first topic acceptance must cite the approved session proposal")
    # Older in-flight sessions still carry the complete delivery and evidence
    # values. They do not have the newer optional stage or Markdown counters.
    stage = before.get("stage", plan.stage)
    _require(stage == plan.stage or (stage in {"draft", "active"} and plan.stage in {"active", "completed"}),
             "invalid change to the reviewed topic stage")
    placeholder = (before.get("version", "none") == "none" and "\n" not in old
                   and old.startswith(("当前尚无已验收基线", "当前没有已验收基线", "暂无基线。")))
    _require(not old or placeholder or delivered == old or delivered.startswith(old + "\n")
             or delivered.endswith("\n" + old), "preserve the complete historical delivery block")
    prior = before["evidence"].rstrip("\r")
    if prior:
        archived = before.get("evidence_line") in delivered.splitlines()
        _require(archived or evidence.rstrip("\r") == prior
                 or re.fullmatch(re.escape(prior) + r"[ \t]+" + task["review"]["sha256"], evidence.rstrip("\r")),
                 "preserve the historical acceptance line and its context")
    _require(not (_unsafe_lines(text) - Counter(before.get("unsafe", _unsafe_lines(old))))
             and not (execution_lines(text) - Counter(before.get("logs", execution_lines(old)))),
             "PM projection only permits plain closeout text and verified links")
    _require(_digest(stable) == before["stable"] and plan.accepted_version != "none" and delivered
             and not delivered.startswith(("当前尚无已验收基线", "当前没有已验收基线"))
             and task["review"]["sha256"] in re.findall(r"(?<![a-f0-9])[a-f0-9]{64}(?![a-f0-9])", evidence)
             and all(digest in evidence or digest in delivered
                     for digest in re.findall(r"[0-9a-f]{64}", before["evidence"])),
             "preserve reviewed requirements and previous results, cite the current PASS")


def _verify_navigation(root, name, task, layout, topics, architecture):
    """Removing only the approved new links must recover the exact original bytes."""
    project = name == layout["project"]
    candidates = set(topics)
    for path, before in task["reviewed_plans"].items():
        if before.get("version", "none") != "none" and before.get("stage") != "removed":
            candidates.add(path)
    if project and architecture:
        candidates.add(architecture["path"])
    expected = {os.path.relpath(path, Path(name).parent): path for path in candidates}
    previous = set(task.get("reviewed_navigation", {}).get(name, []))
    remaining, added = [], set()
    section = ""
    lines = read_file(root / name).decode().splitlines(keepends=True)
    for raw, visible in zip(lines, iter_visible_lines(lines, hide_comments=True, list_fences=True), strict=True):
        line = visible.rstrip("\r\n")
        heading = ATX_HEADING.fullmatch(line)
        if heading and len(heading[1]) == 2:
            section = heading[2]
        link = re.fullmatch(r"(- )?\[([\w .-]+)\]\(([^()]+)\)", line)
        if not link or link[3] in previous or link[3] not in expected:
            remaining.append(raw)
            continue
        target = expected[link[3]]
        is_arch = architecture and target == architecture["path"]
        title = read_file(root / target).decode().splitlines()[0].removeprefix("# ")
        label = link[2]
        _require(target not in added and label == label.strip() and label
                 and (label in title or label == Path(target).stem or is_arch and label in ("项目架构", "代码架构", "架构说明"))
                 and (is_arch and not section or not is_arch and link[1] and (not project or section == "主题目录")),
                 "expected a single navigation link to a verified topic or architecture introduction")
        added.add(target)
    _require(added and records.digest("".join(remaining).encode()) == task["document_baseline"][name],
             "navigation may add only exact links to verified topics")
    if project:
        _require(all(path in added for path in candidates if task["document_baseline"][path] is None),
                 "new topic or architecture requires one index link")


def verify_closeout(root, task, data):
    """校验文件内容保护、导航与本次验收指纹，返回原件摘要。"""
    adapter = task.get("adapter", "project.yaml")
    decision = documents.validate(data[documents.FIELD])
    planned = task[documents.FIELD]
    _require(planned["change_type"] == "none" or planned == decision, "cannot drop approved projection")
    paths = documents.paths(root, adapter, decision)
    before, after = task["document_baseline"], _docs(root, task)
    _require(paths == {name for name in before if before[name] != after[name]},
             "PM document changes must match the decision")
    if paths:
        architecture = _architecture_target(task)
        # A new topic was absent at dispatch. Compare its final bytes to the authorized draft.
        documents.verify(root, adapter, decision, {
            name: before[name] or records.digest(b"" if architecture and name == architecture["path"]
                                                else task["drafts"][name].encode()) for name in paths})
        _, layout = project_docs_layout(root, Path(adapter))
        topics = []
        indexes = []
        for name in sorted(paths):
            if projection_kind(name, layout) == "plan":
                _verify_topic(root, name, task)
                topics.append(Path(name))
            elif architecture and name == architecture["path"]:
                _require(after[name] == architecture["sha256"], "architecture differs from approved reviewed text")
            else:
                indexes.append(name)
        for name in indexes:
            _verify_navigation(root, name, task, layout, [str(p) for p in topics], architecture)
        errors = validate_document_links(root, [Path(name) for name in sorted(paths)])
        if topics:
            errors.extend(validate_selected_plans(root, topics, docs=layout))
        _require(not errors, "; ".join(errors))
        _require(after == _docs(root, task), "PM documents changed during validation")
    return dict(decision=decision, after=after)
