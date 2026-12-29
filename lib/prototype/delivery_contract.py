"""原型页范围、模板、依赖和交付转换的验证合同。"""
import os
from pathlib import Path
import re
import shlex

from lib.runtime.contracts import require as _require
from lib.runtime import record_io as records
from lib.runtime.record_io import _scoped_content, json_digest as _digest
from lib.runtime.safe_text import read_file
from lib.documents.validate_project_docs import project_docs_layout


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


def prototype_command(root, task, host, *, shared, legacy=False, explicit_selection=True):
    """One scope for Writer dispatch, Claude permission checks and native receipts."""
    scope = prototype_scope(root, task)
    if not scope:
        return None
    adapter, base, pages = scope
    if shared and host == "claude":
        from lib.hosts.dispatch_contract import claude_prototype_prefix
        words = claude_prototype_prefix(root)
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


def refresh_prototype_check(root, pm, spec):
    """Relocate the exact built-in validator on an authorized technical retry."""
    from lib.hosts import factory
    from plugins import runtime_store

    host = pm.partition(":")[0]
    if (host not in {"codex", "claude"} or spec.get("ui") not in {"prototype_only", "prototype_first"}
            or not spec.get("commands") or "validate_prototype_workspace.py" not in spec["commands"][0]):
        return False
    shared = "--writer-copy" not in shlex.split(spec["commands"][0])
    expected = prototype_command(root, spec, host, shared=shared)
    if spec["commands"] == [expected]:
        return False
    old = prototype_command(root, spec, host, shared=shared, legacy=True)
    candidates = {old, prototype_command(root, spec, host, shared=shared,
                                                          explicit_selection=False)}
    words = shlex.split(old)
    if words[:1] == ["/usr/bin/env"]:
        candidates.add(shlex.join(words[2:]))
    if (len(spec["commands"]) == 1 and spec["commands"][0] not in candidates
            and factory.packaged_host() == host):
        store = runtime_store._store(host)
        state = runtime_store._state(store, host)
        _require(factory.ROOT == store / state["active"] / host, "inactive prototype reader")
        for pin in state["retained"]:
            previous = str(store / pin / host)
            relocated = [command.replace(str(factory.ROOT), previous) for command in (*candidates, expected)]
            if spec["commands"][0] in relocated:
                runtime_store._installed(store, pin, host)
                candidates.add(spec["commands"][0])
    _require(len(spec["commands"]) == 1 and spec["commands"][0] in candidates,
            "unverified historical validator")
    for field in ("skill_commands", "qa_skill_commands"):
        for skill, command in spec.get(field, {}).items():
            _require(command == spec["commands"][0], "custom check cannot be relocated")
            spec[field][skill] = expected
    spec["commands"] = [expected]
    return True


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


def historical_prototype(root, task, expected):
    """Recheck exact former dependencies using only recorded managed-entry migrations."""
    adapter, base, paths = prototype_scope(root, task)
    from lib.documents.validate_prototype_workspace import capture_selected_pages
    return capture_selected_pages(root, base.as_posix(), pages=[p.name for p in paths],
                                  adapter=adapter, historical_pages=expected)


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


def bound_templates(pin):
    """Recheck the pair in the PM context. A child never needs the PM session locator."""
    pair = _located_templates()
    _require(pair["pair_sha256"] == pin["sha256"] and pair["plugin_version"] == pin["version"]
             and pair["assets"]["prototype.css"]["sha256"] == pin["css"],
             "prototype templates changed before binding")
    return pair


def staged_prototype(root, task, snapshot, *, legacy=False):
    """Bind only the verified Writer bytes and their exact idempotent entry transformation."""
    from lib.documents.prototype_file_entry import prepared_page, presentation
    from lib.documents.prototype_templates import check_page_shell
    _, base, pages = prototype_scope(root, task)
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
