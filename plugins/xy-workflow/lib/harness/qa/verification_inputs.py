"""任务包内的验证命令、显式文件输入和 Writer 交付范围。"""

from pathlib import Path, PurePosixPath
import re
import shlex
import stat

from lib.harness.task_graph.fields import is_within, safe_relative_path
from lib.harness.task_graph.model import TaskGraphError
from lib.runtime.safe_text import open_file


def _scope_path(root, name):
    # 列举目录前先逐段拒绝链接，不能等到对叶文件取摘要时才发现越界。
    path = root
    for part in Path(safe_relative_path(name, "verification scope")).parts:
        if part.casefold() == ".git":
            raise TaskGraphError("verification scope must not include Git metadata")
        path /= part
        if path.is_symlink():
            raise TaskGraphError("verification scope must not use symlinks")
    return path


class VerificationCheckError(TaskGraphError):
    """在复核失败的检查点保留固定原因，CLI 不展开底层异常或用户输入。"""

    def __init__(self, reason):
        self.reason = reason
        super().__init__("verification evidence could not be rechecked")


# shlex 去引号后无法区分参数 ";" 与分号，连续标点也可能把重定向和下一条
# 命令连在一起。先保留带引号或转义的完整参数，只识别常用重定向与分隔符。
_ARGUMENT = r"""(?:'[^']*'|"(?:\\.|[^"\\])*"|\\.|[^\s'"\\;&|()<>])+"""
_CHECK_PART = re.compile(
    rf"(?P<redirect>(?:[0-9]*(?:[<>]&|>>|<>|>\||[<>])|&>>?)[ \t]*{_ARGUMENT})"
    rf"|(?P<separator>&&|\|\||\|&|[;&|()\n])|(?P<comment>#[^\n]*)|(?P<word>{_ARGUMENT})"
    r"|(?P<unknown>\S)", re.DOTALL)


def _check_commands(command):
    words = []
    for part in _CHECK_PART.finditer(command):
        if part.lastgroup == "unknown":
            raise ValueError("unsupported shell syntax")
        if part.lastgroup == "word":
            words.append(part.group())
        elif part.lastgroup == "separator" and words:
            yield shlex.split(" ".join(words))
            words = []
        # 重定向仅改变输入输出。无论位于命令前后，描述符和目标都不能算新命令。
    if words:
        yield shlex.split(" ".join(words))


def _structural_only(command, *, include_trivial=False):
    """仅识别明确的 Git 结构性检查。其它命令的工程覆盖仍由原始日志和独立审查判定。"""
    try:
        commands = list(_check_commands(command))
    except ValueError:
        # shlex 不是 Bash 解释器。无法静态识别的项目脚本交由实际回执和 QA 审查。
        return False
    found = False
    for argv in commands:
        # 只拆常用的环境前缀、Git 全局参数和连续检查，不解释变量、脚本或执行命令。
        while argv and (Path(argv[0]).name in {"env", "command"} or re.match(r"^\w+=", argv[0])):
            argv = argv[1:]
            while argv and argv[0] == "-u":
                argv = argv[2:]
        if not argv or argv[0] in {"cd", "set", "true", ":", "echo", "printf", "tee"}:
            continue
        if Path(argv[0]).name != "git":
            return False
        argv = argv[1:]
        while argv and argv[0].startswith("-"):
            argv = argv[2:] if argv[0] in {"-C", "-c"} else argv[1:]
        if not argv or argv[0] not in {"diff", "apply"}:
            return False
        found = True
    # 非文件结果不能把只有 true、echo 或 printf 的自述当成实际验证或操作回读。
    return found or include_trivial


def requires_writer_handoff(task):
    """有补丁或仅结构检查的任务须经受管交付核对实际文件，不能由普通状态更新代签。"""
    return any(_patch_name(name) for name in task["owned_paths"]) or all(
        _structural_only(item["run"] if isinstance(item, dict) else item) for item in task["verification_commands"])


def _patch_name(name):
    return Path(name).suffix.lower() in {".patch", ".diff"}


def patch_paths(location, body):
    """Git 的 numstat 只列出重命名的一端。反向再取一次，保留原始制表符、换行和空格。"""
    from lib.delivery.worktree_cli import git

    paths = set()
    for flags in ((), ("--reverse",)):
        rows = git(location, "apply", *flags, "--numstat", "-z", "-", stdin=body)
        for row in rows.split(b"\0"):
            if not row:
                continue
            name = row.split(b"\t", 2)[2].decode("utf-8")
            if (safe_relative_path(name, "Git patch path") != name
                    or any(part.casefold() == ".git" for part in PurePosixPath(name).parts)):
                raise TaskGraphError("unsafe Git patch path")
            paths.add(name)
    if not paths:
        raise TaskGraphError("Git patch must identify its affected paths")
    return paths


def _patch_body(workspace, name, expected):
    from lib.harness.task_graph.records import digest

    # 无扩展名的标准 Git diff 同样是补丁。其它交付物只读开头，不把大型产物载入内存。
    with open_file(workspace / name) as stream:
        if stream is None:
            raise TaskGraphError("Writer delivery disappeared during scope verification")
        prefix = stream.read(256)
        if not _patch_name(name) and not prefix.startswith((b"diff --git ", b"--- a/", b"--- /dev/null\n+++ b/")):
            return None
        limit = 4 * 1024 * 1024
        body = prefix + stream.read(limit + 1 - len(prefix))
    if len(body) > limit or digest(body) != expected[0]:
        raise TaskGraphError("Writer patch exceeds verification limit or changed during verification")
    return body


def _applied_paths(workspace, body):
    from lib.delivery.worktree_cli import DeliveryError, git, local_objects_only, repository

    with local_objects_only():
        repository(workspace)
        paths = patch_paths(workspace, body)
        # 在让 Git 检查工作树前拒绝链接、特殊节点和跨库路径。补丁只经 stdin 送给
        # --numstat 和 --check，既不写工作树或索引，也不将文件名拼成 shell 命令。
        for name in paths:
            target = workspace
            for part in PurePosixPath(name).parts:
                target /= part
                try:
                    info = target.lstat()
                except FileNotFoundError:
                    break
                if stat.S_ISDIR(info.st_mode) and not (target / ".git").exists():
                    continue
                if target != workspace / name or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise TaskGraphError("Git patch requires physical project files")
        try:
            git(workspace, "apply", "--reverse", "--check", "-", stdin=body)
        except DeliveryError:
            # 独立材料只允许可正向检查且目标未变的补丁。先查后像，防止已提交的
            # 源码因工作树干净而被降格为材料。检查只针对补丁路径，不归并其它人的改动。
            git(workspace, "apply", "--check", "-", stdin=body)
            if git(workspace, "status", "--porcelain=v1", "-z", "--ignored", "--untracked-files=all",
                   "--no-renames", "--", *sorted(paths)):
                raise TaskGraphError("Writer patch does not match the changed worktree after-image")
            return set()
        return paths


def verify_writer_scope(workspace, task, files, checks):
    """复核已对过指纹的实际交付物。归属、文件覆盖和检查类型缺一不可。"""
    if not files:
        raise TaskGraphError("Writer verification requires actual delivered files")
    source = False
    applied = False
    for name, expected in files.items():
        body = _patch_body(workspace, name, expected) if expected is not None else None
        if body is None:
            source |= not _patch_name(name) and Path(name).suffix.lower() not in {".md", ".rst", ".adoc", ".txt"}
            continue
        targets = _applied_paths(workspace, body)
        for target in sorted(targets):
            if not any(is_within(target, owner) for owner in task["owned_paths"]):
                raise TaskGraphError(f"Writer patch target is outside its ownership: {target!r}")
            if target == name or target not in files:
                raise TaskGraphError(f"Writer patch requires the actual delivered path: {target!r}")
        applied |= bool(targets)
    if source:
        substantive = [check for check in checks if not _structural_only(check["command"], include_trivial=True)]
        if not substantive:
            raise TaskGraphError("Git diff/apply or printed claims alone cannot verify an implementation; provide build/run evidence")
        if ((applied or task.get("native_creation_host") in {"codex", "claude"})
                and not any("run_evidence" in check for check in substantive)):
            raise TaskGraphError("source delivery requires original run-verification evidence")


def validate_command(command, label):
    """原字符串及 run/expected 二字段对象保持兼容。inputs 只接受逐一核实的项目文件；
    没有可界定的依赖集合时，保留旧表达，由实现者和 QA 核实证据适用性。
    """
    if isinstance(command, str) and command.strip():
        return
    if (not isinstance(command, dict) or not {"run", "expected"} <= command.keys() <= {"run", "expected", "inputs", "probe"}
            or not all(isinstance(command[key], str) and command[key].strip() for key in ("run", "expected"))):
        raise TaskGraphError(f"{label} requires a command string or run and expected")
    if "probe" in command:
        from lib.harness.qa.acceptance import validate_probe
        validate_probe(command["probe"], label)
    if "inputs" in command:
        inputs = command["inputs"]
        if not isinstance(inputs, list) or not inputs:
            raise TaskGraphError(f"{label}.inputs must contain explicit project files")
        for name in inputs:
            if (not isinstance(name, str) or not name.strip() or "\\" in name
                    or not PurePosixPath(name).parts or PurePosixPath(name).is_absolute()
                    or PurePosixPath(name).as_posix() != name or ".." in PurePosixPath(name).parts):
                raise TaskGraphError(f"{label}.inputs requires normalized project-relative files")
        if len(set(inputs)) != len(inputs):
            raise TaskGraphError(f"{label}.inputs must not contain duplicate paths")


def command_fingerprints(root: Path, pack, run, previous):
    """以已校验的单包定位一个命令，使用现有文件读取器生成或复核对应的输入指纹。

    任务、命令、预期或文件集合变更时不能复用旧比对。其它命令、任务包序列化及
    无关文件不参与当前命令指纹；匹配仅表示列出的文件一致，仍需检查实际运行证据。
    """
    from lib.harness.task_graph.records import fingerprints
    task = pack["task"]
    commands = [item for item in task.get("verification_commands", [])
                if (item.get("run") if isinstance(item, dict) else item) == run]
    if len(commands) != 1 or not isinstance(commands[0], dict) or not commands[0].get("inputs"):
        raise TaskGraphError("the selected command must occur once and declare explicit file inputs")
    command = commands[0]
    validate_command(command, "verification command")
    if "execution_workspace" in task:
        workspace = task["execution_workspace"]
        if (not isinstance(workspace, dict) or not isinstance(workspace.get("root"), str)
                or not Path(workspace["root"]).is_absolute()
                or Path(workspace["root"]).resolve(strict=True) != root.resolve(strict=True)):
            raise TaskGraphError("verification input root differs from the task's execution workspace")
    scope = {"root": str(root.resolve(strict=True)), "request_id": task["request_id"], "task_id": task["id"],
             "module": task["module"], "run": run, "expected": command["expected"]}
    if previous is None:
        return {"scope": scope, **fingerprints(root, command["inputs"], [])}
    # 只接受同一命令首次取证时的原映射。去掉失效文件、改命令或替换工作树都会
    # 使旧证据失去适用依据，不能把一次部分比对包装成整条命令仍然有效。
    if (not isinstance(previous, dict) or previous.get("scope") != scope
            or not isinstance(previous.get("fingerprints"), dict)
            or set(previous["fingerprints"]) != set(command["inputs"])):
        raise TaskGraphError("previous fingerprints differ in command, task, execution root or declared inputs")
    return {"scope": scope, **fingerprints(root, previous["fingerprints"], [])}
