#!/usr/bin/env python3
"""PM 的 worktree 创建、实际 Git 范围核验与本地快进交付工具。

本工具不启动 Agent、不提交代码、不解决冲突、不推送、不清理目录。中间检查点及
集成由 PM 按授权范围组织；本工具把最终主分支变更限制为已完成请求、精确 QA
范围和有效授权上的 fast-forward。JSON 是内部证据，不是用户输出。
"""

from __future__ import annotations

# 直接脚本只信任自身物理位置确定的核心根，避免异 cwd 或 PYTHONPATH 中的
# 同名模块劫持内部依赖；正常包导入沿用调用方已选择的固定核心。
if not __package__:
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[2]))

import argparse
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
from time import monotonic
from typing import Any

sys.dont_write_bytecode = True

from lib.delivery.qa_handoff_cli import QAHandoffError, validate_qa_handoff
from lib.harness.task_graph.model import TaskGraphError, request_closure, delivery_complete
from lib.harness.task_graph.cli import _execute
from lib.harness.task_graph.snapshot import decode_tasks
from lib.harness.task_graph.records import read_record, decode, document_digest, file_digest
from lib.runtime.task_sources import PLUGIN_ENV, TaskSourceError, validate_task_source
from lib.documents.standard_paths import builtin_source_path
from lib.project.validate_project_config import validate_docs
from lib.documents.validate_project_docs import validate as validate_documents
from lib.delivery.worktree_policy import WorktreePolicyError, revision, settings


class DeliveryError(ValueError):
    """停止交付并保留工作；不能通过强制 Git 操作绕过。"""


_LOCAL_OBJECTS_ONLY = ContextVar("worktree_git_local_objects_only", default=False)


@contextmanager
def local_objects_only():
    """把只读诊断的 Git 子调用限制在本地对象库；退出时恢复调用前的上下文。"""
    token = _LOCAL_OBJECTS_ONLY.set(True)
    try:
        yield
    finally:
        _LOCAL_OBJECTS_ONLY.reset(token)


def git(repo: Path, *arguments: str, allowed: tuple[int, ...] = (0,), stdin: bytes | None = None,
        deadline: float | None = None) -> bytes:
    """始终使用参数数组与明确 cwd；拒绝环境变量把操作重定向到其他 Git 仓库。

保留用户 Git 配置和 hooks，不借工作流取消安全检查。读取 diff 禁止外部 diff 和
textconv，避免审计指纹依赖可执行转换器或用户显示偏好。
"""
    environment = dict(os.environ)
    for key in tuple(environment):
        if key.startswith("GIT_") and key not in {"GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"}:
            environment.pop(key)
    environment["GIT_OPTIONAL_LOCKS"] = "0"
    if _LOCAL_OBJECTS_ONLY.get():
        # 在清理外部 GIT_* 之后设置，使嵌套的修订解析、diff 和 status 同样受约束。
        # 旧版 Git 即便不认识 NO_LAZY_FETCH，也不能通过本地文件或网络传输补对象。
        environment.update(GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="")
    timeout: float = 45
    if deadline is not None:
        # 多步核对共用同一个绝对截止，每次启动时重新扣除已经消耗的时间。
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise DeliveryError(f"Git deadline expired before git {arguments[0]}")
        timeout = min(timeout, remaining)
    result = subprocess.run(["git", "--literal-pathspecs", "-C", str(repo), *arguments],
                            env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            input=stdin, check=False, timeout=timeout)
    if result.returncode not in allowed:
        raise DeliveryError(result.stderr.decode("utf-8", errors="replace").strip()
                            or f"git {arguments[0]} failed ({result.returncode})")
    return result.stdout


def repository(path: Path, *, deadline: float | None = None) -> Path:
    """调用者必须给仓库根，而不是让相对路径或子目录偷偷扩大文件作用域。"""
    root = path.resolve(strict=True)
    actual = Path(git(root, "rev-parse", "--show-toplevel", deadline=deadline).decode().strip()).resolve(strict=True)
    # WindowsPath相等会隐含折叠大小写，不能用它证明真实卷上的根目录身份。
    if not root.samefile(actual):
        raise DeliveryError("--repo must identify the exact repository/worktree root")
    return root


def common_dir(repo: Path, *, deadline: float | None = None) -> Path:
    return (repo / git(repo, "rev-parse", "--git-common-dir", deadline=deadline).decode().strip()).resolve(strict=True)


def private_dir(repo: Path, *, deadline: float | None = None) -> Path:
    """Git原生返回每个checkout的私有目录；共用对象库不能代替独立HEAD/index。"""
    return Path(git(repo, "rev-parse", "--absolute-git-dir", deadline=deadline).decode().strip()).resolve(strict=True)


def object_id(repo: Path, value: str) -> str:
    revision(value, "revision")
    actual = git(repo, "rev-parse", "--verify", f"{value}^{{commit}}").decode().strip()
    if actual != value:
        raise DeliveryError("revision must be the exact commit ID, not an alias")
    return actual


def head(repo: Path) -> str:
    return git(repo, "rev-parse", "HEAD").decode().strip()


def ancestor(repo: Path, base: str, tip: str) -> None:
    git(repo, "merge-base", "--is-ancestor", base, tip)


def clean(repo: Path) -> None:
    """不自动 stash/reset：任何暂存、未暂存、未跟踪或冲突状态都保留给用户。"""
    if git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignore-submodules=none"):
        raise DeliveryError(f"worktree is not clean; preserve existing work: {repo}")
    for marker in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "sequencer"):
        location = git(repo, "rev-parse", "--git-path", marker).decode().strip()
        if (repo / location).exists():
            raise DeliveryError(f"unfinished Git operation in {repo}: {marker}")


def primary_worktree(repo: Path, *, deadline: float | None = None) -> Path:
    """返回 Git 登记且已核对目录身份的主 checkout。

    deadline 为可选的 monotonic 绝对截止，覆盖全部 Git 调用。无剩余预算时抛出
    DeliveryError，正在执行的 Git 超时则传播 subprocess.TimeoutExpired。
    """
    listing = git(repo, "worktree", "list", "--porcelain", "-z", deadline=deadline)
    # porcelain 首条工作树记录属于主树。裸仓库没有可核对项目适配器的主 checkout；
    # 列表或目录身份缺失时，不使用当前 cwd 的适配器替代另一棵树的授权。
    fields = listing.split(b"\0\0", 1)[0].split(b"\0")
    if not fields[0].startswith(b"worktree ") or b"bare" in fields:
        raise DeliveryError("a registered non-bare primary worktree is required")
    path = Path(os.fsdecode(fields[0][len(b"worktree "):]))
    if not path.is_absolute():
        raise DeliveryError("primary worktree must be an absolute registered root")
    primary = repository(path, deadline=deadline)
    if not private_dir(primary, deadline=deadline).samefile(common_dir(repo, deadline=deadline)):
        raise DeliveryError("primary worktree does not own the repository common directory")
    # 子进程结束后的目录身份核对也可能跨过截止，不能把迟到结果交给调用方。
    if deadline is not None and monotonic() >= deadline:
        raise DeliveryError("Git deadline expired before primary worktree verification completed")
    return primary


def linked(repo: Path, raw: str) -> Path:
    """只有同一个仓库登记的真实根目录才是 worktree，普通 branch 名称不构成隔离。"""
    path = Path(raw)
    if not path.is_absolute():
        raise DeliveryError("worktree requires a canonical absolute root")
    actual = repository(path)
    if (str(actual) != raw or actual.samefile(repo)
            or not common_dir(actual).samefile(common_dir(repo))
            or private_dir(actual).samefile(private_dir(repo))):
        raise DeliveryError("worktree must be a distinct canonical root in the same repository")
    entries = git(repo, "worktree", "list", "--porcelain", "-z").split(b"\0")
    matched = False
    for item in entries:
        if not item.startswith(b"worktree "):
            continue
        # porcelain -z保证属性/NUL结构，不保证与Python原生路径逐字同形。
        # 只转换Git返回值的表示，调用方raw仍严格规范；逐条比较物理身份，
        # 不用slash替换、casefold或WindowsPath集合合并真实不同的登记根。
        registered = Path(os.fsdecode(item[len(b"worktree "):]))
        if not registered.is_absolute():
            raise DeliveryError("Git registered a non-absolute worktree root")
        try:
            registered = registered.resolve(strict=True)
        except FileNotFoundError:
            # Git可以列出stale/prunable旧登记；缺失项不构成当前目标的登记证明。
            continue
        if not registered.is_dir():
            raise DeliveryError("Git registered worktree root is not a directory")
        matched |= registered.samefile(actual)
    if not matched:
        raise DeliveryError("worktree root is not registered by Git")
    return actual


def target_branch(repo: Path, selected: str) -> str:
    """主分支由明确配置或仓库事实决定；main/master 同时存在且无默认信息时不猜。"""
    if selected == "auto":
        remote = git(repo, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD", allowed=(0, 1)).decode().strip()
        if remote.startswith("refs/remotes/origin/"):
            selected = remote.removeprefix("refs/remotes/origin/")
        else:
            refs = set(git(repo, "for-each-ref", "--format=%(refname)", "refs/heads/").decode().splitlines())
            candidates = [name for name in ("main", "master") if f"refs/heads/{name}" in refs]
            if len(candidates) != 1:
                raise DeliveryError("cannot resolve one main branch; configure target_branch explicitly")
            selected = candidates[0]
    if not isinstance(selected, str) or selected.startswith("-") or selected.startswith("refs/"):
        raise DeliveryError("target_branch must be an exact local branch name")
    git(repo, "check-ref-format", f"refs/heads/{selected}")
    git(repo, "rev-parse", "--verify", f"refs/heads/{selected}^{{commit}}")
    return selected


def diff_bytes(repo: Path, *revisions: str) -> bytes:
    """统一冻结时的二进制补丁编码；一个修订读工作区，两个修订仅读提交。"""
    return git(repo, "diff", "--binary", "--full-index", "--no-renames", "--no-ext-diff",
               "--no-textconv", *revisions, "--")


def scope(repo: Path, base: str, tip: str) -> dict[str, Any]:
    """导出 QA 与最终交付共用的确定性范围；重命名使用删除/新增两端防止漏审。"""
    object_id(repo, base)
    object_id(repo, tip)
    ancestor(repo, base, tip)
    patch = diff_bytes(repo, base, tip)
    paths = git(repo, "diff", "--name-only", "--no-renames", "-z", base, tip, "--").split(b"\0")
    return {"path": ".", "base_revision": base, "head_revision": tip,
            "diff_fingerprint": hashlib.sha256(patch).hexdigest(),
            "changed_paths": sorted(os.fsdecode(path) for path in paths if path)}


def create(repo: Path, path: Path, base: str) -> dict[str, str]:
    """只创建全新 detached worktree，不提交主目录、不复制未跟踪配置、不覆盖已有目录。"""
    object_id(repo, base)
    absolute = path.absolute()
    if absolute != absolute.resolve() or absolute.exists() or absolute.is_symlink():
        raise DeliveryError("new worktree path must be canonical, absent, and not a symlink")
    if absolute == repo or absolute.is_relative_to(repo) or repo.is_relative_to(absolute):
        raise DeliveryError("portable worktrees must be outside the original checkout")
    if not absolute.parent.is_dir():
        raise DeliveryError("worktree parent must already exist")
    git(repo, "worktree", "add", "--detach", str(absolute), base)
    actual = linked(repo, str(absolute))
    if head(actual) != base:
        raise DeliveryError("created worktree has unexpected HEAD; preserve it for inspection")
    return {"root": str(actual), "base_revision": base, "head_revision": base}


def within(path: str, owned: str) -> bool:
    return path == owned.rstrip("/") or path.startswith(owned.rstrip("/") + "/")


def adapter_bytes(root: Path, relative: str) -> bytes:
    """绑定真实适配器字节；复用指纹读取器拒绝危险祖先、链接和读取中变化。

    前后安全指纹与实际正文必须一致，不能拿虚拟正文补足缺失文件，也不能在读取
    配置和解释授权之间悄悄切换配置版本。普通文件路径仍严格局限在对应 checkout。
    """
    try:
        fingerprint = file_digest(root, relative)
        body = (root / relative).read_bytes()
        if (hashlib.sha256(body).hexdigest() != fingerprint
                or file_digest(root, relative) != fingerprint):
            raise DeliveryError("selected project adapter changed while reading")
        return body
    except (OSError, TaskGraphError) as exc:
        raise DeliveryError(f"cannot safely read selected project adapter {relative}: {exc}") from exc


def merge_check(repo: Path, config: Path, payload: dict[str, Any]) -> dict[str, Any]:
    """最终核验真实仓库状态，不把 JSON 中的 PASS、路径数组或旧任务状态当成事实。"""
    config = config.absolute()
    if config != config.resolve() or not config.is_relative_to(repo) or config.name != "project.yaml":
        raise DeliveryError("merge --config must be the canonical project.yaml inside the target checkout")
    selected_relative = config.relative_to(repo).as_posix()
    main_bytes = adapter_bytes(repo, selected_relative)
    lines = main_bytes.decode("utf-8").splitlines()
    policy = settings(lines)
    if policy["mode"] == "off":
        raise DeliveryError("parallel_worktrees.mode is off")
    graph = payload.get("task_graph")
    if not isinstance(graph, dict):
        raise DeliveryError("delivery requires the current task_graph")
    validate_task_source(graph, root=repo)
    _execute("validate", graph, root=repo)
    if not _execute("qa-ready", graph, root=repo)["qa_ready"]:
        raise DeliveryError("writers or integration verification are incomplete")
    request_id = graph["request_id"]
    record = graph.get("worktree_integrations", {}).get(request_id)
    if record is None:
        raise DeliveryError("delivery requires this request's worktree integration")
    tasks = decode_tasks(graph)
    closure = request_closure(tasks, request_id)
    selected = [task for task in graph["tasks"] if task["id"] in closure]
    indexed = {task["id"]: task for task in selected}
    for task in selected:
        # qa-ready 只表示可以开始审查；显式 QA 节点必须实际完成，旧 PASS 不能覆盖复审中或失败态。
        if not delivery_complete(task["task_type"], task["state"]):
            raise DeliveryError(f"request task is not complete: {task['id']}")
        if task["task_type"] == "writer" and not set(task["gates"]) <= set(graph.get("approved_gates", [])):
            raise DeliveryError(f"request writer has an unapproved gate: {task['id']}")
    branch = target_branch(repo, policy["target_branch"])
    if record["target_branch"] != branch:
        raise DeliveryError("integration target does not match the configured main branch")
    if git(repo, "symbolic-ref", "--quiet", "HEAD").decode().strip() != f"refs/heads/{branch}":
        raise DeliveryError("target checkout must already be on the resolved main branch; no automatic switch")
    reviewed_tip = record["head_revision"]
    # 原集成记录与 QA 回执保留被审提交。只有经图 CAS 单独登记的窄文档投影
    # 才可跟随其后，合并授权仍须绑定最终提交、完整 diff 与当前目标主分支。
    reviewer = next((task for task in selected if task["task_type"] == "qa" and task["request_id"] == request_id), {})
    projection_receipt = reviewer.get("qa_projection", {})
    base, tip = record["target_base"], projection_receipt.get("head_revision", reviewed_tip)
    if projection_receipt and projection_receipt["adapter"] != selected_relative:
        raise DeliveryError("PM projection must use the selected delivery adapter")
    if head(repo) != base:
        raise DeliveryError("target branch moved; preserve work and refresh integration, QA and consent")
    clean(repo)
    integration = linked(repo, record["root"])
    clean(integration)
    if head(integration) != tip:
        raise DeliveryError("integration HEAD changed after verification")
    # 选定路径贯穿两个 checkout；候选不能以另一个适配器或主目录正文冒充存在。
    # 主配置控制本次交付策略，候选配置只解释即将交付的文档布局。允许 Writer 在
    # 自己的范围内修改适配器，但这些字节仍须进入完整 diff、QA 和当次交付授权。
    candidate_config = integration / selected_relative
    candidate_bytes = adapter_bytes(integration, selected_relative)
    docs_views: list[dict[str, str]] = []
    for body, root in ((main_bytes, repo), (candidate_bytes, integration)):
        errors: list[str] = []
        docs = validate_docs(body.decode("utf-8").splitlines(), root, errors)
        contract = graph["standards_contract"]
        if (errors or root == integration and (
                docs.get("standards") != contract["index_path"]
                or docs.get("standards_root", "").rstrip("/") != contract["root"].rstrip("/"))):
            raise DeliveryError("selected project adapter standards paths do not match the current task contract")
        docs_views.append(docs)
    current_scope = scope(repo, base, tip)
    if not current_scope["changed_paths"]:
        raise DeliveryError("no changed files to deliver; report a no-op instead of manufacturing a merge")
    # 自动交付第一版只操作一个仓库。嵌套仓库和 submodule 必须逐仓库另行集成，
    # 不能仅更新父仓库指针就声称子仓库的主分支已经交付。
    if any(line.startswith(b"160000 ") for line in git(repo, "ls-tree", "-r", tip).splitlines()):
        raise DeliveryError("submodule delivery requires a separate per-repository integration")
    owned: list[str] = []
    for task in selected:
        if task["task_type"] != "writer":
            continue
        workspace = task.get("execution_workspace")
        if task["request_id"] != request_id:
            # A 已交付后 B 可以依赖 A 的提交，不要求 A 的旧 worktree 仍存在。
            # 历史路径不进入本次写权限；仅核实可证明的检查点已包含于当前共同基线。
            if workspace is not None:
                object_id(repo, workspace["head_revision"])
                ancestor(repo, workspace["head_revision"], base)
            continue
        owned.extend(task["owned_paths"])
        if workspace is None:
            # 跨请求已验证依赖可以来自共同基线；本请求所有 Writer 已由图校验强制隔离。
            continue
        worker = linked(repo, workspace["root"])
        clean(worker)
        if head(worker) != workspace["head_revision"]:
            raise DeliveryError(f"writer HEAD changed after handoff: {task['id']}")
        worker_scope = scope(repo, workspace["base_revision"], workspace["head_revision"])
        # 主分支在开发期间前进后，允许保留已完成工作单元的原基线和检查点。
        # 旧 target_base 仍在上方被拒绝；只有重新集成主线、刷新完整 QA/授权才可交付。
        # scope 已证明 worker base→checkpoint，后面再证明 checkpoint→当前集成结果。
        # B 的基线必须包含所有传递前置 A；中间的只读/证据节点不能截断代码依赖。
        pending = list(task["depends_on"])
        checked: set[str] = set()
        while pending:
            dependency_id = pending.pop()
            if dependency_id in checked:
                continue
            checked.add(dependency_id)
            dependency = indexed[dependency_id]
            pending.extend(dependency["depends_on"])
            predecessor = dependency.get("execution_workspace")
            if predecessor is not None:
                ancestor(repo, predecessor["head_revision"], workspace["base_revision"])
        ancestor(repo, workspace["head_revision"], tip)
        if any(not any(within(path, boundary) for boundary in task["owned_paths"])
               for path in worker_scope["changed_paths"]):
            raise DeliveryError(f"writer checkpoint exceeds owned_paths: {task['id']}")
    projection = payload.get("projection_paths", [])
    if not isinstance(projection, list) or not all(isinstance(path, str) for path in projection):
        raise DeliveryError("projection_paths must be exact PM-owned document paths")
    # 投影是逐文件授权，不接受目录前缀。删除文件也在实际 diff 中，不强制文件当前存在。
    if len(projection) != len(set(projection)) or any(
        path not in current_scope["changed_paths"] or PurePosixPath(path).is_absolute()
        or str(PurePosixPath(path)) != path or ".." in PurePosixPath(path).parts
        or "\\" in path or not path.endswith(".md") or (integration / path).is_dir()
        for path in projection
    ):
        raise DeliveryError("projection_paths requires unique normalized exact changed Markdown files")
    if projection_receipt and not {entry["path"] for entry in projection_receipt["documents"]} <= set(projection):
        raise DeliveryError("delivery must include all post-QA projected paths")
    if projection:
        from lib.harness.qa.projection import projection_kind
        # PM 投影须同时处于主配置与候选配置允许的文档边界；修改适配器不能借此
        # 扩张 PM 的写权限。真正文档校验绑定候选文件和候选字节，保留 validator
        # 对配置根目录的安全检查，不把主目录文件伪装成集成目录中的文件。
        for docs in docs_views:
            if any(not projection_kind(path, docs) for path in projection):
                raise DeliveryError("PM projection must stay within configured PROJECT/plans or the adjacent ARCHITECTURE.md in both checkouts")
        errors = validate_documents(candidate_config, integration, body=candidate_bytes)
        if errors:
            raise DeliveryError("controlled-document projection is invalid: " + "; ".join(errors))
    if any(path not in projection and not any(within(path, boundary) for boundary in owned)
           for path in current_scope["changed_paths"]):
        raise DeliveryError("integration contains changes outside the request and validated PM projection")
    qa = payload.get("qa_handoff")
    if not isinstance(qa, dict):
        raise DeliveryError("delivery requires the independent QA handoff")
    pack_path = payload.get("qa_task_pack")
    if not isinstance(pack_path, str) or not Path(pack_path).is_absolute():
        raise DeliveryError("delivery requires the absolute current qa_task_pack file")
    pack_body = read_record(Path(pack_path))
    try:
        validate_qa_handoff(qa, pack_body)
    except QAHandoffError as exc:
        # 对外维持交付边界的失败类型，同时保留原始QA诊断链，不把拒绝当作无结果。
        raise DeliveryError(str(exc)) from exc
    handed_pack = decode(pack_body)
    # Foundation PASS 只解除后续功能 Writer 的前置条件，不能冒充整个请求的最终
    # 验收；即使有人复用阶段 PASS 填入完整 diff，仍须回到原 Reviewer 的请求检查点。
    if handed_pack.get("qa_checkpoint", {}).get("kind") == "foundation":
        raise DeliveryError("Foundation QA checkpoint cannot authorize final request delivery")
    current_qa = [task for task in graph["tasks"]
                  if task["request_id"] == request_id and task["task_type"] == "qa"]
    handed_qa = handed_pack["task"]
    # 固定diff和PASS尚不足以证明当前请求的同一Reviewer已审查；对照权威图身份。
    if (len(current_qa) != 1 or any(current_qa[0].get(field) != handed_qa.get(field)
                                   for field in ("id", "request_id", "agent_alias", "module", "role", "agent_ref"))):
        raise DeliveryError("QA task pack does not match the current request's unique Reviewer")
    if qa["audit_result"] != "PASS":
        raise DeliveryError("QA FAIL blocks delivery")
    reviewed_scope = scope(repo, base, reviewed_tip) if projection_receipt else current_scope
    if qa["review_method"]["scope_ref"]["repositories"] != [reviewed_scope]:
        raise DeliveryError("QA scope does not match the actual complete integration diff")
    coverage = qa["standards_policy_coverage"]
    contract = graph["standards_contract"]
    if any(coverage[key] != contract[key] for key in ("index_path", "root", "index_fingerprint")):
        raise DeliveryError("QA standards index does not match the current task contract")
    writers = [task for task in selected if task["task_type"] == "writer" and task["request_id"] == request_id]
    expected_rules = {rule for task in writers for document in task["controlled_document_access"]["documents"]
                      if document["mode"] != "skip" for rule in document["rule_ids"]}
    if set(coverage["task_pack_rule_ids"]) != expected_rules:
        raise DeliveryError("QA Task Pack rules do not match the current request writers")
    domains = set()
    for task in writers:
        domains.update(("design",) if task["surface_kind"] == "design_ui" else
                       ("engineering", "design") if task["surface_kind"] == "production_ui" else ("engineering",))
    # QA 可以独立发现更多适用规则；但不能通过重填报告删掉当前任务必须覆盖的规范。
    for domain in domains:
        key = f"required_{domain}_rule_ids"
        if not set(contract[key]) <= set(coverage[key]):
            raise DeliveryError(f"QA omits mandatory {domain} rules from the current task contract")
    rule_sources = {rule: leaf for leaf in contract["leaves"] for rule in leaf["rule_ids"]}
    for check in coverage["rule_checks"]:
        leaf = rule_sources.get(check["rule_id"])
        if leaf is None or (check["source_path"], check["source_fingerprint"], check["domain"]) != (
            leaf["path"], leaf["content_fingerprint"], leaf["domain"]
        ):
            raise DeliveryError("QA rule source does not match the current standards contract")
    frozen_sources = [(coverage["index_path"], coverage["index_fingerprint"])] + [
        (check["source_path"], check["source_fingerprint"]) for check in coverage["rule_checks"]
    ]
    for relative, fingerprint in frozen_sources:
        builtin = builtin_source_path(relative)
        try:
            if builtin is not None:
                # 内置规则属于实际执行的插件／固定核心；纯源包也只能读取此模块
                # 物理来源中的三份固定规则，项目中的同名文件不能替换内置权威。
                actual = (document_digest(repo, relative)
                          if PLUGIN_ENV in os.environ
                          else document_digest(Path(__file__).resolve().parents[2], builtin))
            else:
                # 项目索引、专项叶必须取集成候选；file_digest 保留祖先符号链接、
                # 单链接普通文件以及读取中变化的拒绝，不让可选索引弱化安全边界。
                actual = file_digest(integration, relative)
        except FileNotFoundError:
            if relative == contract["index_path"] and fingerprint is None:
                continue
            raise DeliveryError(f"QA standards authority is missing: {relative}") from None
        except (OSError, TaskGraphError) as exc:
            raise DeliveryError(f"cannot safely read QA standards authority {relative}: {exc}") from exc
        if actual != fingerprint:
            raise DeliveryError(f"QA standards authority changed; refresh standards contract and QA: {relative}")
    # 两份适配器无需同字节；只要求本次已核验的各自正文在决策期间保持不变。
    for root, body in ((repo, main_bytes), (integration, candidate_bytes)):
        if file_digest(root, selected_relative) != hashlib.sha256(body).hexdigest():
            raise DeliveryError("selected project adapter changed during delivery checks")
    # 授权绑定整个候选版本。项目 auto 是显式配置；confirm 则必须记录用户自然语言答复。
    authorization = payload.get("authorization")
    binding = {"request_id": request_id, "target_branch": branch, "target_base": base,
               "head_revision": tip, "diff_fingerprint": current_scope["diff_fingerprint"]}
    if not isinstance(authorization, dict) or any(authorization.get(key) != value for key, value in binding.items()):
        raise DeliveryError("merge authorization is missing or stale for this candidate")
    mode = authorization.get("mode")
    source = authorization.get("source")
    if mode == "auto":
        if policy["merge"] != "auto" or source != "project:parallel_worktrees.merge":
            raise DeliveryError("automatic merge requires explicit project configuration")
    elif mode == "confirm":
        if not isinstance(source, str) or not source.startswith("user:") or not source[5:].strip():
            raise DeliveryError("confirm mode requires an explicit user reply reference")
    else:
        raise DeliveryError("merge authorization.mode must be confirm or auto")
    from lib.delivery.native_handoff import decode_handoff_json
    from lib.harness.qa.foundation import current_request_receipt
    reviewer = current_qa[0]
    # 原有实际 Git 范围、写入归属和用户授权核对继续各自生效；最终使用的
    # 包和结论还必须是同一 Reviewer 已通过 accept_request 写入图的证据。
    if not current_request_receipt(graph, reviewer, root=repo):
        raise DeliveryError("request QA requires current accept_request evidence")
    receipt = reviewer["request_receipt"]
    if (hashlib.sha256(pack_body).hexdigest() != receipt["task_pack"]["sha256"]
            or qa != decode_handoff_json(read_record(Path(receipt["handoff"]["path"])))):
        raise DeliveryError("delivery QA evidence differs from the accepted request receipt")
    return {**binding, "status": "merge_ready", "mode": mode}


def merge(repo: Path, config: Path, payload: dict[str, Any], *, publication=nullcontext) -> dict[str, Any]:
    """先完整核验再快进，不解决冲突；Git 仍保留自身的锁、hooks 和脏目录检查。"""
    result = merge_check(repo, config, payload)
    # 不覆盖被忽略的本地文件；不通过 reset/update-ref 绕过 Git 的工作目录保护。
    # 宿主可在最终快进前重新固定已校验的原件。漫长的差异和 QA 核对不占用原件发布锁。
    with publication():
        git(repo, "merge", "--ff-only", "--no-edit", "--no-overwrite-ignore", result["head_revision"])
    if head(repo) != result["head_revision"]:
        raise DeliveryError("merge may have completed but HEAD changed; inspect before retrying, do not reset")
    clean(repo)
    return {**result, "status": "merged", "pushed": False}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("target", "create", "inspect", "merge-ready", "merge"))
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--input", type=Path)
    parser.add_argument("--pm-id")
    parser.add_argument("--expect-sha256")
    parser.add_argument("--path", type=Path)
    parser.add_argument("--base")
    parser.add_argument("--head")
    args = parser.parse_args()
    # 只读命令从仓库根校验开始限制对象读取，避免部分克隆在解析引用或生成差异时补取对象。
    object_access = local_objects_only() if args.command in ("target", "inspect") else nullcontext()
    try:
        with object_access:
            repo = repository(args.repo)
            if args.command == "create":
                if args.path is None or args.base is None:
                    raise DeliveryError("create requires --path and an exact --base")
                result = create(repo, args.path, args.base)
            elif args.command == "inspect":
                if args.base is None or args.head is None:
                    raise DeliveryError("inspect requires exact --base and --head")
                result = scope(repo, args.base, args.head)
            elif args.command == "target":
                config = settings(args.config.read_text().splitlines()) if args.config else settings([])
                branch = target_branch(repo, config["target_branch"])
                base = git(repo, "rev-parse", f"refs/heads/{branch}").decode().strip()
                result = {"target_branch": branch, "target_base": base}
            else:
                if args.config is None:
                    raise DeliveryError("merge commands require the project adapter --config")
                from lib.hosts.factory import dispatch_policy
                policy = dispatch_policy(args.pm_id)
                payload, publication = policy.delivery_input(repo, args.config, args.input, args.expect_sha256)
                if not isinstance(payload, dict):
                    raise DeliveryError("delivery input must be an object")
                if args.command == "merge":
                    result = merge(repo, args.config, payload, publication=publication)
                else:
                    result = merge_check(repo, args.config, payload)
    except (DeliveryError, WorktreePolicyError, TaskGraphError, QAHandoffError, TaskSourceError,
            OSError, UnicodeError, json.JSONDecodeError, subprocess.TimeoutExpired) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
