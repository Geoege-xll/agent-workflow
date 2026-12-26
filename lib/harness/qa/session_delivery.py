"""Session-scoped review snapshots. No PM pool, command execution or document writes."""
from collections import Counter
from copy import deepcopy
from functools import wraps
import os
from pathlib import Path
import re
import shlex

from lib.runtime.safe_text import read_file
from lib.documents.document_links import validate_document_links
from lib.documents.knowledge import execution_lines
from lib.documents.markdown_headings import ATX_HEADING, iter_visible_lines
from lib.documents.markdown_links import line_links
from lib.documents.plan_documents import SECTIONS, validate_selected_plans
from lib.documents.validate_project_docs import project_docs_layout
from lib.harness.dispatch import document_projection as documents
from lib.harness.dispatch import session_auto_evidence
from lib.harness.dispatch.native_tools import match_transcripts, validate_transcript_pair
from lib.harness.qa.projection import _plan_evidence, _scoped_content, projection_kind
from lib.harness.qa import session_repositories as repositories
from lib.harness.task_graph import records
from lib.harness.task_graph.records import json_digest as _digest
from lib.harness.task_graph.fields import _scope_path, paths_overlap, string_list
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


def _transcript(root, run, cwd=None):
    cwd = cwd or str(root)
    if Path(run["path"]).is_absolute():
        body = session_auto_evidence.read(root, run["path"])
        _require(isinstance(body, bytes), "missing automatic evidence")
    else:
        body = read_file(_scope_path(root, run["path"]))
    _require(records.digest(body) == run["sha256"], "native transcript digest changed")
    call, result = [records.decode(line) for line in body.splitlines()]
    return validate_transcript_pair(run, call, result, cwd)


@_validated
def verify_origin(root, data, events, *, cwd=None):
    """Return only the IDs of verified commands from this bound instance's final turn."""
    return match_transcripts(events, (_transcript(root, run, cwd) for run in data["runs"]))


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
def prototype_scope(root, task, *, managed=True):
    """Resolve the selected directory before a Writer can reserve an unusable page."""
    if task.get("ui") not in ("prototype_first", "prototype_only"):
        return None
    adapter = task.get("adapter", "project.yaml")
    _, layout = project_docs_layout(root, Path(adapter))
    base = Path(layout["standards_root"]) / "prototype"
    paths = [Path(name) for name in task["paths"]]
    _require(all(path.parent == base for path in paths), "prototype outside the selected standards root")
    if not managed:
        return adapter, base, paths
    from lib.documents.prototype_targets import MAX_PAGES
    pages = [path for path in paths if path.name != "prototype.css"]
    _require(1 <= len(pages) <= MAX_PAGES and len(set(paths)) == len(paths)
             and all(path.name != "index.html" and re.fullmatch(r"[a-z0-9][a-z0-9-]*\.html", path.name)
                     for path in pages), "expected 1–16 distinct concrete HTML pages")
    return adapter, base, pages


@_validated
def prototype_command(root, task, host, *, shared, legacy=False, explicit_selection=True):
    """One scope for Writer dispatch, Claude permission checks and native receipts."""
    scope = prototype_scope(root, task)
    if not scope:
        return None
    adapter, base, pages = scope
    if shared and host == "claude":
        from lib.harness.dispatch.session_claude_guard import prototype_prefix
        words = prototype_prefix(root)
    else:
        from lib.hosts import factory
        words = ["bash", str(factory.ROOT / "lib/python_runtime.sh"), "-I", "-B", "-X", "utf8",
                 str(factory.ROOT / "lib/documents/validate_prototype_workspace.py"), "."]
    words.extend([base.as_posix(), "--adapter", adapter, "--standalone", "--json"])
    if not shared:
        words.append("--writer-copy")
    for page in pages:
        words.extend(["--page", page.name])
    if shared and not legacy:
        # Pin the client-selected review store because native children may
        # not inherit the plugin environment.
        from lib.documents.prototype_review import require_external_data_dir
        selected = os.environ.get("XY_WORKFLOW_PROTOTYPE_DATA_DIR") if explicit_selection else None
        if selected:
            require_external_data_dir(root, selected)
            words.extend(["--data-dir", selected])
        elif host == "codex" and os.environ.get("PLUGIN_DATA"):
            from plugins.runtime_store import plugin_data_root
            words[:0] = ["/usr/bin/env", "PLUGIN_DATA=" + str(plugin_data_root(host))]
    command = shlex.join(words)
    _require(command.isprintable(), "non-printable prototype command")
    return command


@_validated
def require_prototype_command(root, task, host, *, shared):
    expected = prototype_command(root, task, host, shared=shared)
    _require(expected and task["role"] == "xy-uiux" and task["commands"].count(expected) == 1
             and task.get("skill_commands", {}).get("xy-prototype-verify", expected) == expected
             and (host != "claude" or not shared or task["commands"] == [expected]),
             f"expected approved xy-prototype-verify command: {expected}")
    return expected


@_validated
def prototype_evidence(root, task, *, managed=False):
    """只在具体原型交付时校验页面和依赖。设计规范维护不触发。"""
    scope = prototype_scope(root, task, managed=managed or bool(task.get("prototype_stage")))
    if scope is None:
        return None
    from lib.documents.validate_prototype_workspace import validate_workspace
    adapter, base, paths = scope
    result = validate_workspace(root, base.as_posix(), pages=[p.name for p in paths],
                                adapter=adapter, standalone=True)
    return {page["path"]: page["dependency_fingerprint"] for page in result["pages"]}


@_validated
def prototype_templates(root, task):
    """Only new pages require the pinned pair. Existing stable originals stay editable."""
    scope = prototype_scope(root, task)
    if scope is None:
        return None
    from lib.documents.prototype_targets import _identifier
    _identifier(task.get("request_id", task["id"]), "请求 ID")
    _, base, pages = scope
    style = str(base / "prototype.css")
    prior = task.get("prototype_templates") or {}
    if style in task["paths"] and (root / style).exists():
        _require(prior.get("css") and _scoped_content(root, style) == [prior["css"], 0],
                 "preserve existing prototype.css as an input")
    new = [str(path) for path in pages if not (root / path).exists() or str(path) in prior.get("new", [])]
    if not new and style not in task["paths"]:
        return None
    pair = _located_templates()
    return dict(new=new, version=pair["plugin_version"], sha256=pair["pair_sha256"],
                css=pair["assets"]["prototype.css"]["sha256"])


def _located_templates():
    from lib.documents.prototype_templates import resolve_resources
    from lib.hosts import factory
    from product.release_channels import VERSION_SOURCE, version_from_bytes

    names = ("templates/prototype/page.html", "templates/prototype/prototype.css")
    host = factory.packaged_host(resources=(*names, VERSION_SOURCE))
    version = version_from_bytes(read_file(factory.ROOT / VERSION_SOURCE))
    assets = {Path(name).name: read_file(factory.ROOT / name) for name in names}
    pair = resolve_resources("templates", "prototype", version, assets, provision=False)
    _require(pair["status"] == "ready", "run prototype-templates provision before dispatch")
    return dict(plugin_root=str(factory.ROOT), host=host, pair_sha256=pair.pop("sha256"), **pair)


@_validated
def bound_templates(pin):
    """Recheck the pair in the PM context. A child never needs the PM session locator."""
    pair = _located_templates()
    _require(pair["pair_sha256"] == pin["sha256"] and pair["plugin_version"] == pin["version"]
             and pair["assets"]["prototype.css"]["sha256"] == pin["css"],
             "prototype templates changed before binding")
    return pair


@_validated
def staged_prototype(root, task, *, legacy=False):
    """Bind only the verified Writer bytes and their exact idempotent entry transformation."""
    from lib.documents.prototype_file_entry import prepared_page, presentation
    from lib.documents.prototype_templates import check_page_shell
    _, base, pages = prototype_scope(root, task)
    snapshot = _snapshot(root, task)
    templates = task.get("prototype_templates")
    plans = set()
    for page in pages:
        name = str(page)
        body = read_file(root / name)
        _require(body and records.digest(body) == snapshot["files"][name][0], "missing or changing prototype")
        if task["source_baseline"]["files"].get(name) is None or name in (templates or {}).get("new", []):
            _require(templates and name in templates["new"], "missing verified prototype templates")
            check_page_shell(body)
        plans.add(presentation(body)["plan_source"])
        snapshot["files"][name][0] = records.digest(prepared_page(body, legacy=legacy))
    style = str(base / "prototype.css")
    if style in task["paths"]:
        _require(templates and snapshot["files"].get(style) == [templates["css"], 0],
                 "use the verified base stylesheet without overwriting project styles")
    _require(len(plans) == 1 and plans <= set(task.get("inputs", [])),
             "declare the single requirements Markdown in prototype inputs")
    result = dict(plan=plans.pop(), snapshot=_digest(snapshot))
    if not legacy:
        result["entry_version"] = 2
    return result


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


def _docs(root, task):
    return {path: (None if before is None and read_file(root / path) is None
                   else records.file_digest(root, path))
            for path, before in task["document_baseline"].items()}


def _unsafe_lines(text):
    # Historical Markdown may contain examples. Never permit a *new* example,
    # comment or reference definition to change how a previous paragraph renders.
    return Counter(records.digest(line.encode()) for line in text.splitlines()
                   if re.search(r"<!--|</?[A-Za-z]|\x60{3}|~{3}|^[ \t]*(?:>|\[[^]]+\]:)|^ {4}|^\t", line))


def _architecture_target(task):
    """A document path permits navigation only. Prose needs the approved final text."""
    drafts = task.get("drafts", {})
    for name, text in drafts.items():
        if Path(name).name != "ARCHITECTURE.md":
            continue
        approval = task["approval"]
        _require(approval["scope"].get("drafts") == drafts
                 and approval["scope"].get(documents.FIELD) == task[documents.FIELD]
                 and approval.get("event", {}).get("direct") is False
                 and task.get("ui") not in ("prototype_only", "prototype_first")
                 and isinstance(text, str) and any(line.strip() and not line.startswith("#")
                        for line in iter_visible_lines(text.splitlines(), hide_comments=True)),
                 "architecture text needs an explicit proposal, scope and independent review")
        return dict(path=name, sha256=records.digest(text.encode()))
    return None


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
        drafts.keys() <= names and drafts == task["approval"]["scope"]["drafts"])),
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
    architecture = _architecture_target(task)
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
                     and isinstance(drafts[name], str), "drafts require absent topics")
            baseline[name] = None
            body = drafts[name].encode()
        else:
            _require(body is not None, "missing controlled document")
            baseline[name] = records.digest(body)
        text = body.decode()
        if kind == "plan":
            stable, delivered, evidence, line, plan = _plan_evidence(text, name)
            if name in drafts:
                _require(plan.accepted_version == "none" and SECTIONS[5] not in plan.sections,
                         "new topic draft cannot claim prior acceptance")
            plans[name] = dict(stable=_digest(stable), delivered=delivered, evidence=evidence,
                               evidence_line=text.splitlines()[line-1] if line else None, stage=plan.stage,
                               version=plan.accepted_version, unsafe=_unsafe_lines(text), logs=execution_lines(text),
                               first=SECTIONS[5] not in plan.sections, new_delivery=SECTIONS[4] not in plan.sections)
        else:
            navigation[name] = sorted({link.raw for row in text.splitlines() for link in line_links(row)})
    task.update(reviewed_plans=plans, reviewed_navigation=navigation, document_baseline=baseline,
                source_baseline=_snapshot(root, task), git_bases=_bases(root, task))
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
    task["projection"] = dict(decision=decision, after=after)
