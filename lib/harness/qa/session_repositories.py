"""按已授权路径冻结每个检出的 Git 仓库，保留会话写入前已有的未提交内容。"""
import json
from pathlib import Path
import re
import stat

from lib.delivery.worktree_cli import git, local_objects_only, private_dir, repository, scope
from lib.harness.dispatch.private_storage import node_identity
from lib.harness.qa.foundation import _scoped_content
from lib.harness.qa.verification_inputs import _scope_path
from lib.harness.task_graph import records
from lib.harness.task_graph.fields import safe_relative_path
from lib.harness.task_graph.model import TaskGraphError


def _digest(value):
    return records.digest(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())


def is_metadata(path):
    """仅在原目录枚举时使用；隔离副本不允许携带或创建元数据。"""
    if path.name.casefold() != ".git":
        return False
    info = path.lstat()
    if path.name != ".git" or not (stat.S_ISDIR(info.st_mode) or
                                   stat.S_ISREG(info.st_mode) and info.st_nlink == 1):
        raise TaskGraphError("invalid repository metadata")
    with local_objects_only():
        repository(path.parent)
    return True


def _walk(root, names, repos=None):
    # 与隔离复制一致，包括忽略项、未跟踪文件，避免父仓的 ignore 规则隐藏子仓。
    seen = set()

    def visit(path):
        if path in seen:
            return
        seen.add(path)
        if not path.is_dir():
            yield path.relative_to(root).as_posix()
            return
        for child in path.iterdir():
            if is_metadata(child):
                if repos is not None:
                    repos.add(path)
                continue
            yield from visit(_scope_path(path, child.name))

    for name in names:
        target = _scope_path(root, name)
        if repos is not None:
            parent = target if target.is_dir() else target.parent
            while parent.is_relative_to(root):
                marker = parent / ".git"
                if parent not in repos and (marker.is_symlink() or marker.exists()) and is_metadata(marker):
                    repos.add(parent)
                if parent == root:
                    break
                parent = parent.parent
        yield from visit(target)


def files(root, names):
    return {name: _scoped_content(root, name) for name in _walk(root, names)}


def _selected(repo, paths, repos):
    selected = set()
    for path in paths:
        if repo.is_relative_to(path):
            return ["."]
        if path.is_relative_to(repo):
            # 从父仓登记嵌套 gitlink 本身；子仓内容由子仓登记。
            for parent in reversed((path, *path.parents)):
                if parent != repo and parent in repos and parent.is_relative_to(repo):
                    path = parent
                    break
            selected.add(path.relative_to(repo).as_posix())
    return sorted(selected)


def _range(repo, selected, start, head):
    if not head or not isinstance(start, str) or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", start):
        raise TaskGraphError("review requires a complete Git base and HEAD")
    result = scope(repo, start, head)
    for path in result["changed_paths"]:
        if not any(Path(safe_relative_path(path, "committed change")).is_relative_to(base)
                   for base in selected):
            raise TaskGraphError("committed review range exceeds approved scope")
    return result


def _index(repo, selected, repos):
    # Git 对 module/file 的精确查询不会返回未初始化的 module gitlink。
    # 在祖先中排查它，但不让同目录其他任务的暂存内容影响当前指纹。
    parents = {str(p).encode() for name in selected for p in Path(name).parents if p.parts}
    tops = sorted({name.split("/")[0] for name in selected})
    entries = git(repo, "--literal-pathspecs", "ls-files", "--stage", "-z", "--", *tops)
    exact = {name.encode() for name in selected}
    prefixes = tuple(name + b"/" for name in exact)
    included = []
    for row in entries.split(b"\0"):
        if not row:
            continue
        metadata, path = row.split(b"\t", 1)
        if b"." not in exact and path not in parents and path not in exact and not path.startswith(prefixes):
            continue
        if not metadata.endswith(b" 0"):
            raise TaskGraphError("unmerged repository index")
        if metadata.startswith(b"160000 ") and repo / path.decode() not in repos:
            raise TaskGraphError("required submodule has no verified checkout")
        included.append(row)
    return records.digest(b"\0".join(included))


def bases(root, task):
    names = [*task["paths"], *task.get("inputs", [])]
    if task.get("prototype"):
        names.append(task["prototype"])
    ranges = task.get("review_base_revisions", {})
    if not isinstance(ranges, dict):
        raise TaskGraphError("review_base_revisions must be a repository map")
    repos = set()
    result = {}
    for _ in _walk(root, names, repos):
        pass
    with local_objects_only():
        for repo in sorted(repos):
            name = repo.relative_to(root).as_posix()
            selected = _selected(repo, [root / p for p in names], repos)
            head = git(repo, "rev-parse", "--verify", "--quiet", "HEAD^{commit}",
                       allowed=(0, 1)).decode().strip()
            ref = git(repo, "symbolic-ref", "-q", "HEAD", allowed=(0, 1)).decode().strip()
            if not head and not ref:
                raise TaskGraphError("unresolved detached HEAD")
            marker = repo / ".git"
            identity = node_identity(marker) if marker.is_dir() else [
                marker.lstat().st_dev, marker.lstat().st_ino, _scoped_content(repo, ".git")]
            result[name] = dict(root=node_identity(repo), checkout=node_identity(private_dir(repo)),
                                marker=identity, ref=ref or None,
                                head=head or None, index=_index(repo, selected, repos), selected=selected)
            if name in ranges:
                owned = _selected(repo, [root / p for p in task["paths"]], repos)
                result[name]["committed"] = _range(repo, owned, ranges[name], head)
    if set(ranges) - result.keys():
        raise TaskGraphError("review base outside approved repositories")
    return result


def closure(bases, before, after):
    """实际写入差异与已有提交差异分开记录，不把用户原有工作区改动算作 Writer 成果。"""
    changes = {}
    for path in sorted(before.keys() | after.keys()):
        if before.get(path) == after.get(path):
            continue
        repo = max((name for name in bases if Path(path).is_relative_to(name)),
                   key=lambda name: len(Path(name).parts), default=None)
        if repo is not None:
            changes.setdefault(repo, {})[Path(path).relative_to(repo).as_posix()] = [before.get(path), after.get(path)]
    result = []
    for name, base in sorted(bases.items()):
        delta = changes.get(name, {})
        revision = base.get("committed", {})
        paths = sorted(delta.keys() | set(revision.get("changed_paths", [])))
        result.append(dict(path=name, base_revision=revision.get("base_revision", base["head"]),
                           head_revision=base["head"], changed_paths=paths,
                           committed_diff_fingerprint=revision.get("diff_fingerprint"),
                           diff_fingerprint=_digest([base, delta])))
    return result
