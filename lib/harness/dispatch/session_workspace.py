"""Scoped snapshots for shared roots and private copies.

Landing runs after verified stop, while the PM still holds the destination guard.
The sibling intent is private to the PM and pins the batch across interruptions.
"""
from contextlib import contextmanager
from functools import wraps
import hashlib
import json
import os
from pathlib import Path
import secrets
import stat
import tempfile
import unicodedata

from lib.harness.dispatch import private_storage, session_protected
from lib.harness.qa.session_delivery import _bases
from lib.harness.qa.session_repositories import is_metadata
from lib.harness.task_graph.fields import _scope_path, is_within, paths_overlap, safe_relative_path
from lib.harness.task_graph.model import TaskGraphError


def _require(condition, message):
    if not condition:
        raise TaskGraphError(message)


def _checked(function):
    @wraps(function)
    def call(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except (OSError, KeyError, TypeError, ValueError) as exc:
            if isinstance(exc, TaskGraphError):
                raise
            raise TaskGraphError(f"workspace unavailable: {exc}") from exc
    return call


def _id(path):
    _require(path.resolve(strict=True) == path and path.is_dir(), "unsafe workspace location")
    return [str(path), *private_storage.node_identity(path)]


def _scope(root, task):
    paths = task["paths"]
    inputs = [*task.get("inputs", []), *session_protected.inputs(task), task.get("adapter", "project.yaml"),
              *task.get("document_paths", []), *task.get("document_baseline", {})]
    if decision := task.get("controlled_document_projection"):
        from lib.documents.document_projection import paths as projection_paths
        inputs.extend(projection_paths(root, task.get("adapter", "project.yaml"), decision))
    catalog = session_protected.review_catalog(root, task) if task.get("reverify") else {}
    if task.get("reverify") and "absent_catalog" in task.get("binding", {}):
        _require(catalog == task["binding"]["absent_catalog"], "workspace baseline changed: project standards changed during reverification")
    sources = dict(catalog.get("sources", {}))
    for member in task.get("members", [{"scope": task}]):
        spec = member["scope"]
        if page := spec.get("prototype"):
            from lib.documents.validate_prototype_workspace import capture_selected_pages
            from lib.runtime.safe_text import read_file
            adapter = spec.get("adapter", "project.yaml")
            base = Path(page).parent
            files = (capture_selected_pages(root, str(base), pages=[Path(page).name], adapter=adapter)["files"]
                     if (root / adapter).exists() else {page: read_file(root / page)})
            for name, body in files.items():
                if name == page or (name.endswith(".css") and Path(name).is_relative_to(base)):
                    _require(not any(paths_overlap(_key(name), _key(p)) for p in paths),
                             "production work must preserve approved design inputs")
                    sources[name] = hashlib.sha256(body).hexdigest()
    inputs.extend(sources)
    scope = {key: sorted({safe_relative_path(p, key) for p in entries})
             for key, entries in (("paths", paths), ("inputs", inputs))}
    if sources:
        scope["review_standards"] = sources
    return scope


def _content(path, name):
    info = path.lstat()
    if stat.S_ISDIR(info.st_mode):
        return ["dir"], [info.st_dev, info.st_ino], None
    _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not info.st_mode & 0o7000,
             f"unsafe workspace entry: {name}")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as src:
        _require(os.path.samestat(info, os.fstat(src.fileno())), "workspace file replaced")
        data = src.read()
        _require(os.fstat(src.fileno()).st_ctime_ns == info.st_ctime_ns, "workspace changed during read")
    return (["file", stat.S_IMODE(info.st_mode), hashlib.sha256(data).hexdigest()],
            [info.st_dev, info.st_ino, info.st_ctime_ns], data)


def _key(name):
    return unicodedata.normalize("NFD", name).casefold()


def _scan(root, scope=None, copy=None):
    if copy is not None:
        _require(not copy.resolve().is_relative_to(root.resolve()) and
                 not root.resolve().is_relative_to(copy.resolve()), "unsafe workspace copy")
    files, nodes, aliases = {}, {}, {}
    expanded = set()

    def visit(name, recursive):
        _require(aliases.setdefault(_key(name), name) == name, "ambiguous workspace path")
        # A declared input can be inside another selected tree. Deduplicate only
        # within this snapshot, never across host calls or landing boundaries.
        if name in expanded or not recursive and name in files:
            return
        if recursive:
            expanded.add(name)
        path = _scope_path(root, name)
        if not path.exists():
            return
        item, node, body = _content(path, name)
        if name not in files and copy is not None:
            target = copy / name
            if body is None:
                target.mkdir(mode=0o700)
            else:
                with target.open("xb") as out:
                    out.write(body)
                target.chmod(item[1])
        files[name], nodes[name] = item, node
        if recursive and body is None:
            for child in path.iterdir():
                if scope is not None and is_metadata(child):
                    continue
                visit(child.relative_to(root).as_posix(), True)

    if scope is None:
        for path in root.iterdir():
            visit(path.name, True)
    else:
        for name in scope["paths"] + scope["inputs"]:
            for p in reversed(Path(name).parents):
                if p.parts:
                    visit(str(p), False)
            visit(name, True)
    return files, nodes


@_checked
def shared(root, task):
    """Pin only approved files and inputs. Never walk or copy the entire project."""
    scope = _scope(root, task)
    git = _bases(root, task)
    files, nodes = _scan(root, scope)
    identity = _id(root)
    snapshot = dict(shared=True, root=identity, workspace=identity, git=git, scope=scope,
                    files=files, nodes=nodes, task=task["id"])
    unchanged(root, task, snapshot, workspace=root)
    return snapshot


@_checked
def writer_snapshot(root, task, baseline):
    """Freeze direct native edits within the approved scope, preserving input identity."""
    current = shared(root, task)
    _require(all(current[key] == baseline[key] for key in
                 ("root", "workspace", "shared", "git", "scope", "task")), "shared workspace changed")
    for name in baseline["nodes"].keys() | current["nodes"].keys():
        if not _may_change(current["scope"], name, mkdir=name not in baseline["nodes"]
                           and current["files"].get(name) == ["dir"]):
            _require(all(current[key].get(name) == baseline[key].get(name) for key in ("files", "nodes")),
                     f"shared input changed: {name}")
    return current


def _separate(root, workspace, baseline):
    _require(not baseline.get("shared") and not workspace.resolve().is_relative_to(root)
             and not root.is_relative_to(workspace.resolve()), "private workspace required")


@_checked
def create(root, workspace, task):
    identity = _id(root)
    _id(workspace.parent)
    _require(not workspace.is_relative_to(root), "isolation must be outside project")
    workspace.mkdir(mode=0o700)
    scope = _scope(root, task)
    git = _bases(root, task)
    files, nodes = _scan(root, scope, workspace)
    actual, copies = _scan(workspace)
    _require(actual == files and _scan(root, scope) == (files, nodes) and _bases(root, task) == git,
             "unstable copy baseline")
    return dict(root=identity, git=git, workspace=_id(workspace), scope=scope, files=files, nodes=nodes,
                copies=copies, task=task.get("id"), batch=secrets.token_hex(16))


def allocate(root, private, marker):
    """Put only the task copy outside the host's protected configuration tree."""
    parent = Path(tempfile.gettempdir()).resolve(strict=True)
    _require(not any(parent.is_relative_to(p) for p in (root, private)),
             "temporary workspace must be outside project and plugin storage")
    container = Path(tempfile.mkdtemp(prefix="xy-workflow-", dir=parent))
    folder = container / "workflows"
    folder.mkdir(mode=0o700)
    return folder / marker


@_checked
def check_stop_copy(workspace, baseline):
    """Stop may follow unfinished edits, but never resume inside a replacement directory."""
    _require(_id(workspace) == baseline["workspace"], "stop workspace identity changed")


def external_copy(path):
    return path.parent.name == "workflows" and path.parent.parent.name.startswith("xy-workflow-")


def inside_external_copy(path):
    return any(external_copy(p) for p in (path, *path.parents))


def _journal(workspace, baseline):
    return workspace.with_name(f".{workspace.name}.{baseline['batch']}.landing.json")


def writable_target(workspace, baseline, file_path):
    """Check a host file edit against the same private copy and frozen scope as landing."""
    try:
        return _writable_target(workspace, baseline, file_path)
    except (OSError, ValueError, RuntimeError, TypeError, KeyError):
        return False


def _writable_target(workspace, baseline, file_path):
    if baseline.get("shared") or not isinstance(file_path, str) or not file_path or _id(workspace) != baseline["workspace"]:
        return False
    target = workspace / file_path
    if target == workspace or not target.is_relative_to(workspace):
        return False
    name = target.relative_to(workspace).as_posix()
    if _scope_path(workspace, name) != target or target.resolve() != target:
        return False
    if target.exists():
        info = target.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return False
    return _may_change(baseline["scope"], name)


def _may_change(scope, name, *, mkdir=False):
    """Share the host edit boundary with landing, including writes via shell tools."""
    if not any(is_within(name, p) or (mkdir and is_within(p, name)) for p in scope["paths"]):
        return False
    # Creating a shared parent doesn't replace a protected input. Removing it or
    # creating a file there would hide the input and is never an authorized edit.
    conflict = is_within if mkdir else paths_overlap
    return not any(conflict(_key(name), _key(p)) for p in scope["inputs"])


def _fingerprint(*items):
    return hashlib.sha256(json.dumps(items, sort_keys=True).encode()).hexdigest()


@_checked
def page_nodes(root, pages):
    return {name: _content(_scope_path(root, name), name)[1] for name in pages}


@_checked
def rebase(root, workspace, task, previous_baseline, *, preparation=None):
    """Reuse only the exact physical copy of this Writer's last completed batch."""
    old = previous_baseline
    _separate(root, workspace, old)
    _require(_id(root) == old["root"] and _id(workspace) == old["workspace"]
             and task.get("id") == old["task"] and _scope(root, task) == old["scope"]
             and _bases(root, task) == old["git"], "workspace identity, task or scope changed")
    raw = private_storage.read_private_bytes(_journal(workspace, old))
    _require(raw, "reuse requires a completed landing")
    files, nodes = _scan(root, old["scope"])
    actual, copies = _scan(workspace)
    original = nodes.copy()
    refresh = []
    if preparation and task.get("rectifications"):
        from lib.documents.prototype_file_entry import prepared_page
        for name, before in preparation["before"].items():
            _require(name.endswith(".html") and name in task["paths"] and _may_change(old["scope"], name)
                     and nodes[name] == preparation["after"][name], "prepared prototype changed")
            original[name] = before
            if before != nodes[name]:
                body = _content(_scope_path(workspace, name), name)[2]
                candidates = (prepared_page(body), prepared_page(body, legacy=True))
                _require(any(body != candidate and files[name] == [
                    "file", actual[name][1], hashlib.sha256(candidate).hexdigest()] for candidate in candidates),
                    "unexpected change during prototype preparation")
                refresh.append(name)
    _require(files == {**actual, **{name: files[name] for name in refresh}}
             and json.loads(raw) == {"batch": _fingerprint(old, actual),
             "completed": _fingerprint(original, copies)}, "workspace drift since delivery")
    # Mirror only the PM's verified tag into the idle copy. Never copy a tool mount.
    for name in refresh:
        _install(workspace, root, name, actual[name], files[name], copies[name])
        copies[name] = _content(workspace / name, name)[1]
    updated = dict(old, files=files, nodes=nodes, copies=copies, batch=secrets.token_hex(16))
    unchanged(root, task, updated, workspace=workspace)
    return updated


def _changes(workspace, task, baseline, readonly=False):
    _separate(Path(baseline["root"][0]), workspace, baseline)
    scope = _scope(Path(baseline["root"][0]), task)
    _require(_id(workspace) == baseline["workspace"] and scope == baseline["scope"],
             "workspace identity or scope changed")
    before = baseline["files"]
    after, nodes = _scan(workspace)
    changed = []
    for name in sorted(set(before) | set(after)):
        old, new = before.get(name), after.get(name)
        if old and new:
            _require(old[0] == new[0], "file/directory substitution")
        if old == new and nodes[name] == baseline["copies"][name]:
            continue
        _require(not readonly and _may_change(scope, name, mkdir=not old and new == ["dir"]),
                 f"unauthorized isolated change: {name}")
        if old != new:
            changed.append(name)
    return after, nodes, changed


@_checked
def verification_fingerprint(root, task, workspace, *, writer):
    """Freeze the version observed when native receipts are first saved."""
    baseline = task["isolation"]
    if baseline.get("shared"):
        if writer:
            current = writer_snapshot(root, task, baseline)
        else:
            unchanged(root, task, baseline, workspace=workspace)
            current = baseline
        return _fingerprint(current["files"], current["nodes"], current["git"])
    after, nodes, _ = _changes(workspace, task, baseline, readonly=not writer)
    return _fingerprint(after, nodes, baseline["git"])


@_checked
def verify(workspace, task, baseline, *, readonly=False):
    if baseline.get("shared"):
        _require(readonly, "shared writes require a verified native patch")
        unchanged(workspace, task, baseline, workspace=workspace)
        return []
    after, _, changes = _changes(workspace, task, baseline, readonly)
    return [n for n in changes if (after.get(n) or baseline["files"][n])[0] == "file"]


@contextmanager
def _parent(root, name):
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    fd = os.open(root, flags)
    try:
        for part in Path(name).parts[:-1]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _install(root, workspace, name, old, new, original):
    leaf = Path(name).name
    with _parent(root, name) as fd:
        def check():
            _require(os.path.samestat(os.fstat(fd), (root / name).parent.lstat()), "destination parent changed")
            if old is not None:
                _require(_content(root / name, name)[:2] == (old, original), "destination changed")
        if new is None:
            check()
            (os.rmdir if old == ["dir"] else os.unlink)(leaf, dir_fd=fd)
        elif new == ["dir"]:
            check()
            os.mkdir(leaf, 0o700, dir_fd=fd)
        else:
            item, _, body = _content(_scope_path(workspace, name), name)
            _require(item == new, "copy changed during landing")
            temp = ".xy-stage-" + secrets.token_hex(16)
            raw = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=fd)
            try:
                with os.fdopen(raw, "wb") as stream:
                    stream.write(body)
                    stream.flush()
                    os.fchmod(stream.fileno(), new[1])
                    os.fsync(stream.fileno())
                check()
                if old is None:
                    os.link(temp, leaf, src_dir_fd=fd, dst_dir_fd=fd)
                else:
                    os.replace(temp, leaf, src_dir_fd=fd, dst_dir_fd=fd)
            finally:
                try:
                    os.unlink(temp, dir_fd=fd)
                except FileNotFoundError:
                    pass
        os.fsync(fd)


@_checked
def land(root, workspace, task, baseline):
    _separate(root, workspace, baseline)
    _require(_id(root) == baseline["root"] and _bases(root, task) == baseline["git"],
             "destination or Git baseline changed")
    before = baseline["files"]
    after, copies, changes = _changes(workspace, task, baseline)
    changed_files = [n for n in changes if (after.get(n) or before[n])[0] == "file"]
    session_protected.check_patch_files(workspace, task)
    current, nodes = _scan(root, baseline["scope"])
    journal = _journal(workspace, baseline)
    intent = {"batch": _fingerprint(baseline, after)}
    prior = private_storage.read_private_bytes(journal)
    if prior is not None:
        saved = json.loads(prior)
        if "completed" in saved:
            _require(current == after and saved == dict(intent, completed=_fingerprint(nodes, _scan(workspace)[1])),
                     "completed landing changed")
            return changed_files
        _require(saved == intent, "different interrupted landing")
    for name in set(before) | set(current):
        if prior and name in changes and current.get(name) == after.get(name):
            continue
        _require(current.get(name) == before.get(name) and nodes.get(name) == baseline["nodes"].get(name),
                 f"external change before landing: {name}")
    if prior is None:
        private_storage.save_json(journal, intent)
    for name in sorted(changes, key=lambda n: n.count("/") if n in after else -n.count("/") - 1):
        if current.get(name) != after.get(name):
            _install(root, workspace, name, before.get(name), after.get(name), nodes.get(name))
    actual, landed = _scan(root, baseline["scope"])
    copied, children, _ = _changes(workspace, task, baseline)
    _require(_id(root) == baseline["root"] and _bases(root, task) == baseline["git"]
             and actual == copied == after and copies == children, "landing verification failed")
    private_storage.save_json(journal, dict(intent, completed=_fingerprint(landed, children)))
    return changed_files


@_checked
def unchanged(root, task, baseline, *, workspace=None):
    """Check the current project and, when supplied, its untouched native workspace."""
    _require(_id(root) == baseline["root"] and _scope(root, task) == baseline["scope"]
             and _bases(root, task) == baseline["git"]
             and _scan(root, baseline["scope"]) == (baseline["files"], baseline["nodes"]),
             "workspace baseline changed")
    if workspace is not None:
        if baseline.get("shared"):
            _require(root == workspace and baseline["root"] == baseline["workspace"]
                     and task["id"] == baseline["task"], "shared workspace changed")
            return True
        _require(_id(workspace) == baseline["workspace"]
                 and _scan(workspace) == (baseline["files"], baseline["copies"]),
                 "isolated workspace changed")
    return True
