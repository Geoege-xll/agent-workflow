"""Shared project root reservations and baseline binding for C+ sessions."""
import os
import secrets
import stat

from lib.harness.dispatch import session_workspace as ws
from lib.harness.task_graph.model import require
from lib.harness.task_graph import records


@ws._checked
def _prepared_baseline(root, task, previous):
    """Admit only the exact entry inserted by verified PM preparation between turns."""
    from lib.documents.prototype_file_entry import prepared_page, strip_entry
    old = previous["baseline"]
    preparation = previous.get("preparation")
    if not preparation or not task.get("rectifications"):
        return old
    pages = {name for name in task["paths"] if name.endswith(".html")}
    require(task.get("ui") in ("prototype_first", "prototype_only") and pages
            and pages == set(preparation.get("before", {})) == set(preparation.get("after", {})),
            "incomplete prototype preparation; require a fresh Writer")
    files, nodes = dict(old["files"]), dict(old["nodes"])
    for name in pages:
        item, node, body = ws._content(ws._scope_path(root, name), name)
        require(nodes.get(name) == preparation["before"][name] and node == preparation["after"][name]
                and body is not None and ws._may_change(old["scope"], name), "prepared prototype changed")
        if node == nodes[name]:
            continue
        before = strip_entry(body)
        legacy = prepared_page(body, legacy=True)
        require(before != body and body in (prepared_page(before), prepared_page(before, legacy=True))
                and any(files[name] == ["file", item[1], records.digest(candidate)]
                        for candidate in (before, legacy)),
                "unexpected prototype change; require a fresh Writer")
        files[name], nodes[name] = item, node
    return dict(old, files=files, nodes=nodes)


def reserve(root, task, previous):
    if previous:
        ws.unchanged(root, task, _prepared_baseline(root, task, previous), workspace=root)
    task["isolation"] = ws.shared(root, task)


def bind(root, task, binding):
    require(binding["workspace"] == str(root) and task["isolation"].get("shared"),
            "invalid shared project binding")
    scope = task["isolation"]["scope"]
    binding.update(shared_nonce=secrets.token_hex(16), shared_inputs=scope["paths"] + scope["inputs"])


@ws._checked
def _new_file(root, name, snapshot):
    """Absence on disk alone never distinguishes a new file from a user deletion."""
    from lib.delivery.worktree_cli import git, local_objects_only, repository
    path = root / name
    bases = snapshot["git"]
    repositories = {root / p for p in bases if path.is_relative_to(root / p)}
    for parent in path.parents:
        if os.path.lexists(parent / ".git"):
            require(parent in repositories, "missing Git evidence for new file path")
        if parent == root and repositories:
            break
    with local_objects_only():
        for repo in repositories:
            base = bases[str(repo.relative_to(root))]
            require(repository(repo) == repo and base["index"]
                    and git(repo, "rev-parse", "--verify", "--quiet", "HEAD^{commit}",
                            allowed=(0, 1)).decode().strip() == (base["head"] or ""),
                    "unverified Git HEAD or index for new file path")
            head = base["head"]
            if not head:
                ref = git(repo, "symbolic-ref", "HEAD").decode().strip()
                require(ref == base["ref"] and ref.startswith("refs/heads/")
                        and not os.path.lexists(repo / git(repo, "rev-parse", "--git-path", ref).decode().strip()),
                        "unverified unborn Git HEAD")
                git(repo, "show-ref", "--verify", "--quiet", ref, allowed=(1,))
            index = repo / git(repo, "rev-parse", "--git-path", "index").decode().strip()
            if head or os.path.lexists(index):
                require(stat.S_ISREG(index.lstat().st_mode), "missing Git index for new file path")
            relative = ws._key(path.relative_to(repo).as_posix())
            for listing in (git(repo, "ls-files", "--stage", "-z"),
                            git(repo, "ls-tree", "-r", "-z", head) if head else b""):
                require(not listing or listing.endswith(b"\0"), "incomplete Git path evidence")
                for row in listing.split(b"\0")[:-1]:
                    metadata, raw = row.split(b"\t", 1)
                    entry = ws._key(os.fsdecode(raw))
                    if metadata.startswith(b"160000 ") and repo / os.fsdecode(raw) in repositories:
                        continue
                    require(entry != relative and not entry.startswith(relative + "/")
                            and not relative.startswith(entry + "/"),
                            "new file path would restore a Git deletion or replace a tracked path")
