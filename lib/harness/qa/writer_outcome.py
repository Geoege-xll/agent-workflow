"""受管 Writer 的文件变化和非文件结果。签发、实测和独立审查共用原领取及原验证回执。"""

from pathlib import Path
import stat
import subprocess

from lib.harness.dispatch.pool_storage import node_identity
from lib.harness.task_graph import records
from lib.harness.task_graph.fields import is_within, nonempty_string, safe_relative_path
from lib.harness.task_graph.model import TaskGraphError


def repository_root(workspace: Path, directory: Path) -> Path | None:
    """从授权目录向上找最近的真实 Git 根，最多到工作区，不跟随链接或无效标记。"""
    from lib.delivery.worktree_cli import local_objects_only, repository

    if (not directory.is_relative_to(workspace) or ".." in directory.parts
            or directory.resolve() != directory or workspace.resolve(strict=True) != workspace):
        raise TaskGraphError("repository lookup requires a physical directory inside the workspace")
    for parent in (directory, *directory.parents):
        if not parent.is_relative_to(workspace):
            break
        try:
            mode = (parent / ".git").lstat().st_mode
        except FileNotFoundError:
            continue
        if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
            raise TaskGraphError("repository marker must be a physical directory or worktree file")
        with local_objects_only():
            return repository(parent)
    return None


def _baseline(workspace, task, *, checking, before=None):
    """签发和复核都取实际工作区字节与执行位。Git 只提供路径、树和索引的元数据。"""
    from lib.delivery.worktree_cli import git, local_objects_only
    from lib.harness.qa import foundation, verification_evidence

    content = {"node": node_identity(workspace), "files": {}, "directories": {}, "repositories": {}}
    groups = {}
    roots = {}
    ignored = []
    for raw in task["owned_paths"]:
        name = safe_relative_path(raw, "Writer baseline")
        selected = workspace / name
        # _scoped_content 同时拒绝符号链接及越过物理根的父路径。
        value = foundation._scoped_content(workspace, name)
        directory = selected.is_dir()
        start = selected if directory else selected.parent
        if start not in roots:
            roots[start] = repository_root(workspace, start)
        parent = roots[start]
        if directory:
            content["directories"][name] = str(parent) if parent is not None else None
        else:
            content["files"][name] = value
        if parent is not None:
            files, folders = groups.setdefault(parent, ([], []))
            (folders if directory else files).append(selected.relative_to(parent).as_posix())
    # 即便 Git 报告干净，工作区也可能有 CRLF、编码转换或不同执行位。
    # 复用验证器的授权路径枚举和物理文件读取，不用 Git status 或 clean/smudge 过滤器。
    if content["directories"]:
        for path in verification_evidence._owned_scope(workspace, content["directories"]):
            if path not in content["files"]:
                content["files"][path] = foundation._scoped_content(workspace, path)
    with local_objects_only():
        for base, (files, folders) in groups.items():
            tree = git(base, "rev-parse", "--verify", "--quiet", "HEAD", allowed=(0, 1))
            entries = git(base, "ls-tree", "-z", tree.decode().strip(), "--", *files, *folders) if tree else b""
            staged = git(base, "ls-files", "--stage", "-z", "--", *files, *folders)
            content["repositories"][str(base)] = [records.digest(entries), records.digest(staged)]
            if not folders:
                continue
            # 签发时忽略的目录没有逐文件前像。以后即使解除忽略也不能冒充新增。
            excluded = git(base, "ls-files", "-z", "--others", "--ignored", "--exclude-standard",
                           "--directory", "--", *folders)
            for entry in excluded.split(b"\0"):
                if not entry:
                    continue
                relative = safe_relative_path(entry.decode(), "Writer directory baseline")
                if not any(is_within(relative, folder) for folder in folders):
                    raise TaskGraphError("Git listing exceeds the authorized Writer directory")
                ignored.append((base / relative).relative_to(workspace).as_posix())
    if before is not None and not checking:
        before.update(node=content["node"], files=content["files"], directories=content["directories"], ignored=ignored)
    if ignored or None in content["directories"].values():
        return None
    return foundation._json_digest(content)


def _continues_unsubmitted_work(task, facts, previous):
    """追加合同不会重置同一 Writer 已经完成的改动。返工仍需独立的正式交付封存。"""
    from lib.harness.settlement.result import _evidence

    if not previous or not previous["accepted"] or task["workflow_level"] != "Full":
        return False
    old = previous["facts"]
    before = old.get("writer_files")
    current = facts["writer_files"]
    if (not before or old["identity"] != facts["identity"] or old["thread"] != facts["thread"]
            or (old["revision"][0] or 0) + 1 != task.get("task_revision")
            or before["node"] != current["node"] or before["directories"] != current["directories"]
            or _delivery(task)):
        return False
    # 原包与签收事实的摘要绑定。只比较写权限和执行根，不要求新版业务目标与原合同相同。
    prior = records.decode(_evidence(old["complete"], records.read_record, "accepted Writer task"))["task"]
    return (not _delivery(prior) and all(prior.get(key) == task.get(key) for key in
            ("request_id", "id", "agent_ref", "owned_paths", "execution_workspace")))


def capture_baseline(root, task, facts, previous):
    """签发方只为实现 Writer 增补私有承诺，同一版本重取时不得以当前内容覆盖前像。"""
    if task["task_type"] != "writer" or task.get("surface_kind") == "design_ui":
        return
    if previous and previous["facts"]["revision"] == facts["revision"]:
        for key in ("writer_baseline", "writer_files"):
            if key in previous["facts"]:
                facts[key] = previous["facts"][key]
        return
    workspace = Path(task.get("execution_workspace", {}).get("root", root))
    try:
        before = {}
        facts["writer_baseline"] = _baseline(workspace, task, checking=False, before=before)
        facts["writer_files"] = before
        if _continues_unsubmitted_work(task, facts, previous):
            # 非文件结论也必须与同一前像比较，防止追加时漏报已做的变更。
            facts["writer_files"] = previous["facts"]["writer_files"]
            facts["writer_baseline"] = previous["facts"]["writer_baseline"]
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        # 签收仍可完成，缺少可信前像不能据此声明未改或虚构一次删除。
        facts["writer_baseline"] = None


def _accepted_facts(index, task, pack_ref):
    from lib.harness.dispatch import task_delivery

    grant = task_delivery._read(index, task["agent_ref"], historical_claim=task.get("claim_basis_sha256"))
    if not grant and not task.get("native_creation_host"):
        # 源码直绑和 AGY 沿用自己的原生交付协议。
        return None
    facts = grant["facts"] if grant and grant["accepted"] else {}
    if (facts.get("complete") != pack_ref
            or facts["revision"][0] != task.get("task_revision")
            or facts["identity"]["claim"]["previous_sha256"] != task["claim_basis_sha256"]):
        raise TaskGraphError("Writer verification requires the exact task-read delivery")
    return facts


def check_baseline(index, root, task, pack_ref):
    """只消费签发时承诺的本版前像，缺失或改变时保留原任务，绝不事后补采。"""
    facts = _accepted_facts(index, task, pack_ref)
    if not facts or not facts.get("writer_baseline"):
        raise TaskGraphError("non-file outcome requires the accepted Writer baseline; verify the original delivery "
                             "or revise with exact owned paths before work")
    # 审查根可指向集成候选，签发时前像永远属于原 Writer 的物理执行根。
    workspace = Path(task.get("execution_workspace", {}).get("root", root))
    try:
        current = _baseline(workspace, task, checking=True)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise TaskGraphError("Writer baseline unavailable; check physical owned files and Git status") from exc
    if facts["writer_baseline"] != current:
        raise TaskGraphError("Writer baseline changed; deliver actual changes with --changed-path")


def _changed(before, name, current):
    """在已签收的工作区内，区分真实新增、删除、字节或执行位变化。"""
    if name in before["files"]:
        return before["files"][name] != current
    if any(is_within(name, ignored) for ignored in before["ignored"]):
        raise TaskGraphError("previously ignored files require exact owned paths before delivery")
    # 未存在的授权路径下新增文件，或已完整记录目录中原本没有的路径。
    return current is not None


def verify_changes(index, workspace, task, identity, data):
    """受管代码须逐项证明实际变化。只允许同一作者按上一轮私有交付证据重验旧文件。"""
    from lib.harness.dispatch import writer_to_qa
    from lib.harness.settlement.result import _evidence

    facts = _accepted_facts(index, task, data["task_pack"])
    if facts is None:
        return
    before = facts.get("writer_files")
    if not before or "directories" not in before or before["node"] != node_identity(workspace):
        raise TaskGraphError("Writer file baseline unavailable; verify the execution workspace and exact owned paths")
    for folder, repository in before["directories"].items():
        if repository is not None and repository_root(workspace, workspace / folder) != Path(repository):
            raise TaskGraphError("Writer repository differs from the accepted baseline")
    unchanged = {name for name, current in data["files"].items() if not _changed(before, name, current)}
    if not unchanged:
        return
    revision = task.get("task_revision")
    if revision:
        previous = {**identity, "task_revision": revision - 1 or None}
        seal = writer_to_qa._read_seal(index, previous)
        if seal["entry"] in task["acceptance_evidence"]:
            verified = records.decode(_evidence(seal["verification"], records.read_record, "previous Writer delivery"))
            if (all(verified.get(key) == value for key, value in previous.items())
                    and all(name in verified["files"] and verified["files"][name] == data["files"][name]
                            for name in unchanged)):
                return
    raise TaskGraphError("Writer requires actual changed files since the accepted baseline or a verified prior delivery; "
                         "use --outcome no_change for unchanged scope")


def validate(outcome):
    """只允许显式非文件结论，缺字段时绝不根据空文件表猜测交付类型。"""
    if not isinstance(outcome, dict) or outcome.get("kind") not in ("no_change", "operation"):
        raise TaskGraphError("Writer outcome must explicitly identify no_change or operation")
    fields = {"kind", "reviewed_paths"}
    if outcome["kind"] == "no_change":
        fields.add("reason")
        nonempty_string(outcome.get("reason"), "no_change reason")
    paths = outcome.get("reviewed_paths")
    if (set(outcome) != fields or not isinstance(paths, list)
            or any(safe_relative_path(path, "reviewed path") != path for path in paths)
            or sorted(set(paths)) != paths):
        raise TaskGraphError("Writer outcome requires its exact verified review paths")


def _operation_result(output):
    from lib.delivery.native_handoff import decode_handoff_json
    from lib.harness.settlement.result import _evidence

    # 原命令自行读取并脱敏实际状态。只验原日志，不复制潜在敏感配置值到图或错误消息。
    body = _evidence(output, records.read_record, "operation result")
    try:
        row = decode_handoff_json(body)
    except ValueError:
        raise TaskGraphError("operation requires JSON output with before, after and result") from None
    if (not isinstance(row, dict) or any(not isinstance(row.get(key), str) or not row[key].strip()
                                         for key in ("before", "after", "result"))
            or row["before"].strip() == row["after"].strip()):
        raise TaskGraphError("operation requires distinct non-empty before and after states and the actual result")


def verify_delivery(root, index, workspace, task, data):
    """在原命令、身份和版本校验之后核实结果，原生交付提交和重放走同一条路径。"""
    from lib.harness.qa import verification_evidence, verification_inputs

    outcome, checks = data["outcome"], data["checks"]
    validate(outcome)
    if data["files"] or any("run_evidence" not in check for check in checks):
        raise TaskGraphError("non-file delivery requires no changed paths and original run-verification evidence")
    substantive = [check for check in checks if check["exit_code"] == 0
                   and not verification_inputs._structural_only(check["command"], include_trivial=True)]
    if not substantive:
        raise TaskGraphError("non-file delivery requires a successful substantive verification command")
    run = verification_evidence._read_run(root, data["pm_id"], task["request_id"], checks[-1]["run_evidence"])
    if outcome["reviewed_paths"] != sorted(run["snapshot"]["scope"]["files"]):
        raise TaskGraphError("non-file delivery requires the complete original verification scope")
    if outcome["kind"] == "operation":
        if checks[-1] not in substantive:
            raise TaskGraphError("operation requires a successful state check as its final command")
        _operation_result(checks[-1]["output"])
    check_baseline(index, workspace, task, data["task_pack"])


def _delivery(writer):
    from lib.harness.dispatch.pool_records import BUILD_VERIFICATION_PREFIX

    marker = next((text for text in reversed(writer.get("acceptance_evidence", []))
                   if isinstance(text, str) and text.startswith(BUILD_VERIFICATION_PREFIX)), None)
    if not marker:
        return {}
    entry = records.decode(marker[len(BUILD_VERIFICATION_PREFIX):])
    if not isinstance(entry, dict):
        raise TaskGraphError("invalid Writer verification receipt")
    return entry


def review_rows(writers):
    """由本轮 Writer 的最后一次正式交付投影审查范围，不接受调用者缩减证据或冒充文件差异。"""
    rows = []
    for writer in sorted(writers, key=lambda item: item["id"]):
        entry = _delivery(writer)
        if "outcome" not in entry:
            continue
        outcome = entry["outcome"]
        validate(outcome)
        if (writer["state"] != "BUILD_VERIFIED" or entry.get("files") != {} or not entry.get("checks")
                or not isinstance(entry["checks"], list) or not all(isinstance(c, dict) for c in entry["checks"])
                or any(not any(is_within(path, area) for area in writer["owned_paths"])
                       for path in outcome["reviewed_paths"])):
            raise TaskGraphError("non-file outcome requires the original verified Writer and its owned scope")
        rows.append({"task_id": writer["id"], "outcome": outcome, "verification": entry.get("verification"),
                     "runs": [item.get("run_evidence") for item in entry["checks"]]})
    return rows


def verify_review(root, qa, writers):
    """复审与结算必须包含同一组结果。回读签名、原始日志及范围，不能仅凭图中的描述通过。"""
    from lib.harness.dispatch import task_pool, writer_to_qa
    from lib.harness.qa import verification_evidence
    from lib.harness.settlement.result import _evidence

    scope = qa.get("qa_scope_ref", {})
    rows = scope.get("writer_outcomes", [])
    if writers and review_rows(writers) != rows:
        raise TaskGraphError("QA scope differs from current verified Writer outcomes")
    if not rows:
        return
    if qa["workflow_level"] == "Light" and (len(rows) != 1 or scope["repositories"]):
        raise TaskGraphError("Light QA requires one Writer outcome or a changed-file review")
    changed = {path for repo in scope["repositories"] for path in repo["changed_paths"]}
    by_id = {writer["id"]: writer for writer in writers}
    for writer in writers:
        # 混合请求不能利用另一位 Writer 的非文件结果来省掉代码实审。
        entry = _delivery(writer)
        affected = {name for name in changed if any(is_within(name, owner) for owner in writer["owned_paths"])}
        if (not isinstance(entry.get("files"), dict) or affected != set(entry["files"])
                or not affected and "outcome" not in entry):
            raise TaskGraphError("mixed QA requires each Writer's verified changed paths or sealed outcome")
    for row in rows:
        data = records.decode(_evidence(row["verification"], records.read_record, "Writer outcome verification"))
        if (not isinstance(data, dict) or data.get("project") != str(root)
                or not isinstance(data.get("pm_id"), str) or data.get("request_id") != qa["request_id"]
                or data.get("task_id") != row["task_id"] or data.get("outcome") != row["outcome"]
                or not isinstance(data.get("record"), str) or data.get("agent_ref") == qa.get("agent_ref")):
            raise TaskGraphError("Writer outcome differs from its original request or verification")
        index = task_pool._project_pool(root) / records.digest(data["pm_id"].encode()) / "index.json"
        # Light 的 QA 和 Writer 各有独立原件。先核验原生私有封存，再读取其指明的 Writer。
        identity = writer_to_qa.verification_identity(data)
        seal = writer_to_qa._read_seal(index, identity)
        if seal["verification"] != row["verification"]:
            raise TaskGraphError("Writer outcome differs from its registered delivery")
        writer = by_id.get(row["task_id"])
        if not writers and qa["workflow_level"] == "Light":
            writer = records.decode(records.read_record(Path(data["record"]), root=root)).get("task")
        if (not writer or not writer.get("agent_ref") or writer.get("workflow_level") != qa["workflow_level"]
                or writer.get("request_id") != data["request_id"]
                or writer.get("task_revision") != data.get("task_revision")
                or writer.get("claim_basis_sha256") != data.get("claim_basis_sha256")
                or writer["agent_ref"] != data.get("agent_ref") or seal["entry"] not in writer["acceptance_evidence"]
                or review_rows([writer]) != [row]):
            raise TaskGraphError("QA requires the original bound Writer's verified outcome")
        if row["runs"] != [item["run_evidence"] for item in data["checks"]]:
            raise TaskGraphError("Writer outcome requires its original checks")
        for ref in row["runs"]:
            verification_evidence._read_run(root, data["pm_id"], data["request_id"], ref)
        check_baseline(index, root, writer, data["task_pack"])


def review_paths(rows):
    """实际审查路径和变更路径分别标记，沿用同一套规则覆盖和内容指纹校验。"""
    from lib.harness.qa.foundation import _reference

    if not isinstance(rows, list) or not rows:
        raise TaskGraphError("writer_outcomes must identify the verified Writers")
    paths, ids = [], set()
    for row in rows:
        if (not isinstance(row, dict) or set(row) != {"task_id", "outcome", "verification", "runs"}
                or not isinstance(row["runs"], list) or not row["runs"]
                or nonempty_string(row["task_id"], "outcome task ID") in ids):
            raise TaskGraphError("invalid or duplicate Writer outcome")
        ids.add(row["task_id"])
        validate(row["outcome"])
        _reference(row["verification"])
        for run in row["runs"]:
            _reference(run)
        paths.extend(row["outcome"]["reviewed_paths"])
    return paths


def covers_empty_scope(pack, writer, data):
    """完全无文件的操作仍须属于本次 Reviewer 的冻结范围及原生 Writer 的实测日志。"""
    if data["snapshot"]["scope"]["files"]:
        return False
    for row in pack["task"].get("qa_scope_ref", {}).get("writer_outcomes", []):
        if row["task_id"] == writer["id"] and row in review_rows([writer]):
            return not row["outcome"]["reviewed_paths"]
    return False
