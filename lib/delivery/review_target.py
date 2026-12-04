"""比对已冻结的 QA 范围与一个真实 Git 目标；仅输出本机取证结果。"""
from __future__ import annotations

import mmap
from pathlib import Path, PurePosixPath
import re
from subprocess import TimeoutExpired

from lib.delivery.worktree_cli import diff_bytes, git, head, local_objects_only, private_dir, repository, scope
from lib.harness.task_graph.records import digest
from lib.delivery.worktree_policy import REVISION


def _uses_split_index(repo: Path) -> bool:
    """直接辨认 index 的 link 扩展，避免向 Git 查询共享索引时就刷新其 mtime。"""
    directory = private_dir(repo)
    shared_ids = {path.name.removeprefix("sharedindex.") for path in directory.glob("sharedindex.*")}
    index = directory / "index"
    if not shared_ids or not index.exists():
        return False
    if index.is_symlink() or not index.is_file():
        raise ValueError("Cannot verify the physical Git index read-only.")
    # 关闭 split index 后旧共享文件仍会滞留。只对当前索引中 link + 4 字节长度
    # 后的完整 SHA-1/SHA-256 与在场的共享索引对应时保留缺口，普通索引继续比对。
    with index.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
        for match in re.finditer(b"link", data):
            start = match.end() + 4
            if any(data[start:start + size].hex() in shared_ids for size in (20, 32)):
                return True
    return False


def _worktree_snapshot(repo: Path) -> tuple[dict, str]:
    """按未提交目标的语义枚举索引、工作区和未跟踪项；不能从普通 diff 推断后两者为空。"""
    current = head(repo)
    observed = {"base_revision": current, "head_revision": current}
    if _uses_split_index(repo):
        return observed, (
            "The worktree uses a split index. Reading its status would refresh the shared index timestamp. "
            "Obtain independent read-only evidence.")
    # 状态查询可能启动用户的过滤器或文件监控。这里只在可直接读取时取证，不通过改
    # 仓库配置取得不同的补丁；Git 子模块另有独立工作区，根仓状态不足以审查其中内容。
    monitor = git(repo, "config", "--type=bool", "--get", "core.fsmonitor", allowed=(0, 1)).strip()
    if monitor == b"true":
        return observed, (
            "The worktree has a file monitor configured. Use a method that can be independently verified as "
            "read-only.")
    index = git(repo, "ls-files", "-v", "--stage", "-z").split(b"\0")
    if any(item and (item[:1] != b"H" or item[2:].startswith(b"160000 ")) for item in index):
        return observed, (
            "The index contains hidden, conflicting or submodule entries. This method cannot verify all "
            "changes.")
    settings = git(repo, "config", "-z", "--get-regexp", r"^filter\..*\.(clean|process)$", allowed=(0, 1))
    # 同名配置后者覆盖前者，空命令可关闭原驱动。保留子段中的驱动名及其大小写，
    # 防止全局 LFS 使只标记了另一个未启用过滤器的文件也失去比对机会。
    effective = {}
    for item in settings.split(b"\0"):
        key, _, command = item.partition(b"\n")
        if key:
            effective[key] = command
    drivers = {key[len(b"filter."):].rsplit(b".", 1)[0] for key, command in effective.items() if command.strip()}
    if drivers:
        # 安装了 LFS 等驱动不代表本仓有文件使用它。NUL 输入保留特殊文件名；工作区
        # 与索引可有不同的 attributes，两者都取证后才决定是否需要独立的只读途径。
        names = b"".join(item.split(b"\t", 1)[1] + b"\0" for item in index if item)
        for options in ((), ("--cached",)):
            attributes = git(repo, "check-attr", *options, "-z", "--stdin", "filter", stdin=names)
            if drivers.intersection(attributes.split(b"\0")[2::3]):
                return observed, (
                    "A repository path uses a configured content filter. Verify its behavior and side effects when "
                    "reading.")
    rows = git(repo, "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all",
               "--ignore-submodules=none").split(b"\0")
    entries = [(row[:2], row[3:].decode("utf-8")) for row in rows if row]
    observed["changed_paths"] = sorted(path for _, path in entries)
    if any(state == b"??" for state, _ in entries):
        return observed, "The target includes untracked entries. An ordinary Git patch does not bind their contents."
    if any(state[:1] != b" " and state[1:] != b" " for state, _ in entries):
        return observed, (
            "The same path has both staged and unstaged changes. A single patch against HEAD can hide the "
            "intermediate staged contents.")
    observed["diff_fingerprint"] = digest(diff_bytes(repo, current))
    return observed, ""


@local_objects_only()
def compare_target(task: dict, reference: dict, target: dict, project: Path) -> dict:
    """在包内已绑定的项目相对仓库中检查一个目标，保留原范围及真实摘要供调用前后比对。"""
    frozen = task.get("qa_scope_ref")
    report = {"handoff_ref": reference, "candidate": target, "frozen_scope": frozen,
              "qa_scope_fingerprint": task.get("qa_scope_fingerprint")}

    def result(status: str, reason: str) -> dict:
        return {**report, "status": status, "reason": reason}

    if not frozen or not report["qa_scope_fingerprint"]:
        return result(
            "needs-evidence",
            "The current pack lacks the PM's frozen scope or its input fingerprint. Obtain evidence "
            "attributable to this request.",
        )
    kind = target.get("kind")
    fields = {"kind", "repository"}
    if kind == "commit-range":
        fields.update(("base_revision", "head_revision"))
    elif kind != "uncommitted":
        return result(
            "needs-evidence",
            "Select a host-supported target covering a fixed commit range or only uncommitted changes.",
        )
    if fields != target.keys() or not isinstance(target["repository"], str):
        return result(
            "needs-evidence",
            "The candidate repository or revision arguments are incomplete, or the target includes "
            "unrecognized arguments.",
        )
    repositories = frozen["repositories"]
    if len(repositories) != 1 or target["repository"] != repositories[0]["path"]:
        return result(
            "not-representable",
            "This single-repository target cannot cover the full frozen set of repositories.",
        )
    expected = repositories[0]
    name = expected["path"]
    try:
        # 拒绝把嵌套路径重定向到其他目录或由 Git 向上发现外层仓库。特殊 gitfile
        # 可能指向项目外的管理目录；由调用方另取已登记身份的证据，不跟随它猜测。
        project = project.resolve(strict=True)
        relative = Path(name)
        location = project / relative
        if (location.resolve(strict=True) != location or not location.is_relative_to(project)
                or ".git" in (part.lower() for part in relative.parts)
                or (location / ".git").is_symlink()
                or (name != "." and not (location / ".git").is_dir())):
            return result(
                "needs-evidence",
                "Obtain independent evidence of the identity of the nested repository's physical root or Git "
                "administrative directory.",
            )
        repo = repository(location)
        report["repository_root"] = str(repo)
        # 部分克隆也可能已经拥有这段变更所需的全部对象。整次调用已禁用隐式抓取
        # 和传输，因此直接读实际对象；缺少对象时由下方统一返回证据缺口。
        if kind == "commit-range":
            base, tip = target["base_revision"], target["head_revision"]
            if any(not isinstance(oid, str) or not REVISION.fullmatch(oid) for oid in (base, tip)):
                return result("needs-evidence", "A commit range requires two full immutable Git commit IDs.")
            # gitlink 只钉住内层提交。即使根树的表面路径和摘要相等，也不能把它
            # 冒充已展开审查的子仓内容。原始记录的路径用 NUL 隔开，不能按空格拆文件名。
            raw = git(repo, "diff", "--raw", "-z", "--no-renames", "--no-ext-diff",
                      "--ignore-submodules=none", base, tip, "--").split(b"\0")
            if any(b"160000" in row.removeprefix(b":").split(b" ", 2)[:2] for row in raw[::2]):
                return result(
                    "needs-evidence",
                    "The commit range includes a changed submodule pointer. Verify the scope in the submodule "
                    "repository.",
                )
            observed = scope(repo, base, tip)
            # Git 允许非 UTF-8 文件名，原 scope 的本机路径解码会保留这些字节。
            # schema 2 只能绑定合法 Unicode；不能在诊断 JSON 写出损坏的候选清单。
            for path in observed["changed_paths"]:
                path.encode("utf-8", errors="strict")
            extra = ""
        else:
            # 可变的工作区需要重新采样；同一路径清单下仍可能在两次采样间换掉某个 hunk。
            observed, extra = _worktree_snapshot(repo)
            if (observed, extra) != _worktree_snapshot(repo):
                return result(
                    "needs-evidence",
                    "The worktree or index changed during evidence collection. Repeat the comparison with a stable "
                    "candidate.",
                )
    except (OSError, ValueError, RuntimeError, TimeoutExpired) as exc:
        return result("needs-evidence", f"Could not verify the complete candidate in the specified repository: {exc}")
    observed["path"] = name
    if "changed_paths" in observed:
        observed["changed_paths"] = [(PurePosixPath(name) / path).as_posix() for path in observed["changed_paths"]]
    report["observed"] = observed
    if any(not REVISION.fullmatch(expected[key]) for key in ("base_revision", "head_revision")):
        return result(
            "needs-evidence",
            "The frozen revisions use different snapshot identifiers. Use the original evidence method to "
            "establish how they relate to the Git target.",
        )
    if any(observed[key] != expected[key] for key in ("base_revision", "head_revision")):
        return result("not-representable", "The candidate base or head differs from the frozen commit.")
    if "changed_paths" in observed and sorted(expected["changed_paths"]) != observed["changed_paths"]:
        return result(
            "not-representable",
            "The candidate's changed paths differ from the frozen scope. The target cannot cover exactly "
            "the requested changes.",
        )
    if extra:
        return result("needs-evidence", extra)
    if not observed["changed_paths"] or observed["diff_fingerprint"] == digest(b""):
        return result("not-representable", "The candidate contains no changes to review.")
    if observed["diff_fingerprint"] != expected["diff_fingerprint"]:
        # 普通 Full 允许 PM 冻结实际补丁原字节，未约定唯一编码。摘要不同既可能
        # 是同文件混入旧 hunks，也可能源于不同补丁编码，不能单凭路径判定归属。
        return result(
            "needs-evidence",
            "The patch byte digests differ. Check the frozen patch's encoding and the pre-change baseline "
            "to establish which hunks belong to the request.",
        )
    return result(
        "match",
        "The single-repository Git target matches the revisions, paths and patch byte digest frozen by "
        "the PM. Use independent evidence from the time of the freeze to establish request ownership.",
    )
