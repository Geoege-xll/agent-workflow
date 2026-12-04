"""Gate Antigravity's managed startup, plan handoff and native close."""

from collections.abc import Iterator
from pathlib import Path
import re
import shlex
import stat
import subprocess
from time import monotonic

from lib.harness.dispatch import task_pool
from lib.harness.dispatch.admission_cli import _project_directory, authoritative_tasks, validate_registered_history
from lib.harness.dispatch.continuation import active
from lib.harness.dispatch.pool_index import inventories
from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError
from lib.hosts import antigravity_dispatch as native, antigravity_progress as progress
from lib.hosts.antigravity_dispatch import _brain_roots, _FULL_LOG, _LOG, _role_text
from lib.hosts.antigravity_handoff import ANTIGRAVITY_HANDOFF
from lib.hosts.antigravity_pool import handoff
from lib.hosts.dispatch_contract import (
    AGY_CONVERSATION_UUID, AGY_NATIVE_HANDOFF_PROMPT, AGY_TASK_PACK_REFERENCE, agy_handoff_placeholder,
)


_WAIT_FOR_BINDING = "This managed Antigravity child must wait for its own durable task binding before using tools."
_INACTIVE_CHILD = "This managed Antigravity child's original task is no longer active."
_SETTLE_FIRST = "Durably settle the current managed result before closing this native child."
_ROUTE_PLAN = "This native Proceed must go through the project's xy-workflow original, claim, creation and binding."
_STARTUP_GIT_SECONDS = 2.0
_PM_TOOLS = {
    "read_file", "list_dir", "search_files", "grep_search", "find_by_name", "view_file",
    "update_steps", "update_focus", "send_message", "manage_subagents", "ask_question",
}
_PM_HELPERS = {
    "plugins/project_context.py", "lib/task_graph_cli.py", "lib/task_pool_cli.py", "lib/agent_continuation_cli.py",
    "lib/documents/context_read.py", "lib/delivery/qa_handoff_cli.py", "lib/project/project_profile_cli.py",
}


def _native_directory(event: dict) -> Path | None:
    conversation = event.get("conversationId")
    if not isinstance(conversation, str) or not AGY_CONVERSATION_UUID.fullmatch(conversation):
        return None
    return next((brain / conversation for brain in _brain_roots()
                 if event.get("transcriptPath") in (str(brain / conversation / _LOG),
                                                    str(brain / conversation / _FULL_LOG))), None)


def _session(event: dict) -> tuple[Path, str, list[str]]:
    if _native_directory(event) is None:
        raise TaskGraphError("Native dispatch requires the current Antigravity parent transcript.")
    pm = "antigravity:" + event["conversationId"]
    # The executable's cwd is the plugin root. Only the native event supplies the project identity.
    root = _project_directory(event.get("cwd"))
    workspaces = event.get("workspacePaths")
    if not isinstance(workspaces, list) or str(root) not in workspaces:
        raise TaskGraphError("Native dispatch requires its registered project in the current Antigravity workspace.")
    return root, pm, workspaces


def _authorized_prompt(event: dict, plan: progress.NativePlan | None) -> str:
    args = event["toolCall"]["args"]
    if args.get("Prompt") != AGY_NATIVE_HANDOFF_PROMPT or "Subagents" in args:
        raise TaskGraphError("Native workflow dispatch requires one invoke_subagent call with a top-level Prompt.")
    root, pm, workspaces = _session(event)
    eligible = []
    # 旧登记继续占用容量。投影只给出按当前规范严格校验过的任务，回执和 handoff 仍逐件查验。
    for row in task_pool.registered_tasks(root, pm, historical_observation=True):
        task = row.task
        claim = task.get("antigravity_claim")
        if (task["state"] in {"RUNNING", "QA"} and not task.get("withdrawal") and "agent_ref" not in task
                and not task.get("agent_retired") and claim and "antigravity:" + claim["parent"] == pm
                and claim.get("prompt_format") == AGY_TASK_PACK_REFERENCE):
            eligible.append(row)
    if len(eligible) != 1:
        raise TaskGraphError("Native dispatch needs exactly one current unbound task-pack claim in this PM's pool.")
    row, = eligible
    task = row.task
    if plan is not None and task["task_type"] == "writer" and plan.input_contract not in task["input_contracts"]:
        raise TaskGraphError("Native dispatch requires a Writer original referencing the current Proceed artifact and SHA.")
    selector = args.get("TypeName")
    if selector != task["role"] and selector != "research":
        raise TaskGraphError("Native dispatch TypeName differs from the registered task role.")
    workspace = args.get("Workspace")
    execution_root = row.execution_root
    if workspace is None:
        if str(execution_root) not in workspaces:
            raise TaskGraphError("Native dispatch needs the registered execution worktree in the tool's workspace.")
    elif workspace not in (str(execution_root), execution_root.as_uri()):
        raise TaskGraphError("Native dispatch Workspace differs from the registered execution worktree.")

    target = {"record": row.record, "request_id": task["request_id"], "task_id": task["id"]}
    receipt = task_pool.claim_receipt(root, pm, target)
    prompt = handoff(root, pm, receipt)["prompt"]
    if selector == "research":
        role, role_body = _role_text(task["role"])
        if not role_body:
            raise TaskGraphError("Native research dispatch requires the current package's complete role.")
        prompt += "\n\n" + role
    return prompt


def _starts_managed(prompt: str) -> bool:
    return prompt.startswith(native._MARKER) and "\n" + native._REFERENCE_MARKER + "\n" in prompt


def _check_worker(event: dict, directory: Path, parent: str, prompt: str) -> None:
    marker, _, pack, digest, _ = prompt.split("\n", 4)
    path = pack.removeprefix("Path: ")
    sha = digest.removeprefix("SHA-256: ")
    if (not re.fullmatch(rf"{native._MARKER}[a-f0-9]{{64}}", marker) or not pack.startswith("Path: ")
            or not digest.startswith("SHA-256: ") or not re.fullmatch("[a-f0-9]{64}", sha)):
        raise TaskGraphError(_WAIT_FOR_BINDING)
    workspace = _project_directory(event.get("cwd"))
    workspaces = event.get("workspacePaths")
    if not isinstance(workspaces, list) or str(workspace) not in workspaces:
        raise TaskGraphError(_WAIT_FOR_BINDING)
    # Historic references had no separate project locator and used the shared checkout.
    indicated = native.bound_start_project(prompt)
    project = _project_directory(indicated) if indicated not in (None, ".") else workspace
    native.validate_child_id(parent, directory.name)
    reference = {"host": "antigravity", "agent_id": directory.name}
    for row in task_pool.registered_tasks(project, "antigravity:" + parent, historical_observation=True):
        task = row.task
        claim = task.get("antigravity_claim", {})
        if (task.get("agent_ref") != reference or claim.get("parent") != parent
                or claim.get("prompt_format") != AGY_TASK_PACK_REFERENCE or claim.get("pack_sha256") != sha
                or row.execution_root != workspace):
            continue
        target = {"record": row.record, "request_id": task["request_id"], "task_id": task["id"]}
        if (marker != native.dispatch_marker(project, target, task["claim_basis_sha256"], claim)
                or path != str(native._reference_path(workspace, target, claim))
                or native._read_reference(Path(path), target, task) is None):
            break
        if task.get("withdrawal") or task.get("agent_retired") or not active(task) or task["state"] == "STOP_REQUESTED":
            raise TaskGraphError(_INACTIVE_CHILD)
        return
    raise TaskGraphError(_WAIT_FOR_BINDING)


def _startup_projects(workspace: Path) -> Iterator[Path]:
    yield workspace
    # 独立执行 checkout 的回调可能只列出子 worktree。只补查 Git 验证过的主 checkout，
    # 在 20 秒 Hook 内为 Git 的多步只读核对保留有限预算。无法发现主 checkout 时，不用猜测
    # 补足缺失证据。已识别的受管启动始终走前面的独立持久绑定检查。
    git_link = workspace / ".git"
    if git_link.is_file() and not git_link.is_symlink():
        from lib.delivery.worktree_cli import primary_worktree

        try:
            primary = primary_worktree(workspace, deadline=monotonic() + _STARTUP_GIT_SECONDS)
            project = _project_directory(str(primary))
        except (OSError, ValueError, subprocess.SubprocessError):
            return
        if project != workspace:
            yield project


def _possible_start_parents(project: Path, workspace: Path) -> set[str]:
    # PM 槽只保存身份摘要。候选父 ID 必须先和原件所在的登记槽摘要相符，才去读该父的
    # 原生日志。之后再从真实 PM 槽核对当前任务，原件中的候选 ID 不能证明创建事实。
    parents = set()
    for index in inventories(project):
        for locator in index["records"]:
            try:
                payload = records.decode(records.read_record(Path(locator), root=project))
                tasks = authoritative_tasks(payload)
            except (OSError, ValueError, RecursionError):
                continue
            if not isinstance(tasks, list):
                continue
            for task in tasks:
                claim = task.get("antigravity_claim") if isinstance(task, dict) else None
                if (isinstance(claim, dict) and claim.get("prompt_format") == AGY_TASK_PACK_REFERENCE
                        and claim.get("pack_workspace") == str(workspace) and isinstance(claim.get("parent"), str)
                        and AGY_CONVERSATION_UUID.fullmatch(claim["parent"])):
                    parent = claim["parent"]
                    if records.digest(("antigravity:" + parent).encode()) == index["pm"]:
                        parents.add(parent)
    return parents


def _known_managed_start(event: dict, directory: Path) -> bool:
    workspaces = event.get("workspacePaths")
    cwd = event.get("cwd")
    if not isinstance(cwd, str) or not isinstance(workspaces, list) or cwd not in workspaces:
        return False
    try:
        workspace = _project_directory(cwd)
    except (OSError, ValueError):
        return False
    reference = {"host": "antigravity", "agent_id": directory.name}
    for project in _startup_projects(workspace):
        try:
            parents = _possible_start_parents(project, workspace)
        except (OSError, ValueError):
            continue
        for parent in sorted(parents - {directory.name}):
            try:
                selectors = native.overwritten_creation_selectors(directory.parent / parent, directory.name, workspace)
            except (OSError, ValueError):
                continue
            if not selectors:
                continue
            # 精确的父创建回执先定位子 ID。未能读取其登记原件时同样不得放行这个已识别的启动。
            for row in task_pool.registered_tasks(project, "antigravity:" + parent, historical_observation=True):
                task = row.task
                claim = task.get("antigravity_claim", {})
                ref = task.get("agent_ref")
                if (row.execution_root == workspace and claim.get("parent") == parent
                        and claim.get("prompt_format") == AGY_TASK_PACK_REFERENCE
                        and (ref == reference or ref is None and active(task))):
                    if selectors - {task["role"], "research"}:
                        raise TaskGraphError("Native creation receipt conflicts with the registered Antigravity claim role.")
            return True
    return False


def _historical_unbound_close_claims(root: Path, pm: str, observed: list[dict],
                                     current_records: set[str]) -> Iterator[tuple[dict, dict, Path]]:
    """Read exact older claims for the targeted-close guard, including explicit stops."""
    parent = native.parent_id(pm)
    checked = set(current_records)

    def validate_snapshot(payload: dict, path: Path) -> None:
        if not validate_registered_history(payload, root, path):
            raise TaskGraphError("Native close requires the verified historical original for this occupied claim.")

    for row in observed:
        if row["record"] in checked or "agent_ref" in row or not row["active"]:
            continue
        target = {key: row[key] for key in ("record", "request_id", "task_id")}
        with task_pool.registered_task_reader(root, pm, target, validate_snapshot=validate_snapshot) as read:
            snapshot, _ = read(row["sha256"])
        checked.add(row["record"])
        # 只采纳原领取所固定的原生父和已核验工作区。旧任务的读取结果不进入派发或子工具授权。
        for task in snapshot.tasks:
            claim = task.get("antigravity_claim", {})
            if (claim.get("parent") != parent or claim.get("prompt_format") != AGY_TASK_PACK_REFERENCE
                    or task.get("agent_ref") or not active(task)):
                continue
            workspace = snapshot.descriptor["execution_roots"][task["id"]]
            if claim.get("pack_workspace") == workspace:
                yield {"record": row["record"], "request_id": task["request_id"], "task_id": task["id"]}, task, Path(workspace)


def _clear_historical_stopped_startup(root: Path, directory: Path, startups: dict[str, tuple[str, str]],
                                      target: dict, task: dict, workspace: Path) -> None:
    claim = task["antigravity_claim"]
    if claim.get("prompt_format") != AGY_TASK_PACK_REFERENCE or claim.get("pack_workspace") != str(workspace):
        return
    marker = native.dispatch_marker(root, target, task["claim_basis_sha256"], claim)
    path = native._reference_path(workspace, target, claim)
    sha = claim["pack_sha256"]
    project = Path(".") if workspace == root else root

    def expected_prompt() -> tuple[str, str]:
        # 停止只核对已派发的原引用，不重导已经撤回的任务包。
        return (native._reference_prompt(marker, path, sha, project=project), native._reference_prompt(marker, path, sha))

    role = task["role"]
    for child, (sender, prompt) in tuple(startups.items()):
        if sender != directory.name or prompt.partition("\n")[0] != marker:
            continue
        if not any(native._matches_prompt(selector, role, prompt, marker, expected_prompt) for selector in (role, "research")):
            continue
        try:
            # 正式停止只移除这一个原生 ID 的保护，同时核对启动消息及可信的父创建回执。
            native.verify_creation(directory.name, child, workspace, marker, role, brain=directory.parent,
                                   expected_prompt=expected_prompt, verify_overwrite=True)
        except TaskGraphError:
            continue
        del startups[child]


def _check_close(event: dict, directory: Path, args: dict) -> None:
    action = args.get("Action")
    if action not in ("kill", "kill_all"):
        return
    workspaces = event.get("workspacePaths")
    if not event.get("cwd") or not isinstance(workspaces, list) or event["cwd"] not in workspaces:
        return
    root, pm, _ = _session(event)
    if action == "kill_all":
        # 全量关闭仍要求严格整槽校验，当前投影不足以确认其余实例可以关闭。
        for row in task_pool.registered_tasks(root, pm):
            task = row.task
            if (task.get("antigravity_claim", {}).get("parent") == directory.name
                    and active(task) and task["state"] != "STOP_REQUESTED"):
                raise TaskGraphError(_SETTLE_FIRST)
        return

    targets = args.get("ConversationIds", [])
    if not isinstance(targets, list) or not all(isinstance(item, str) for item in targets):
        raise TaskGraphError("Native close requires exact conversation IDs.")
    targets = set(targets)
    occupancy = task_pool.view(root, pm, path=None, query=None, capacity=None)
    if occupancy["errors"]:
        raise TaskGraphError(f"已登记任务原件需要核对: {occupancy['errors']}")
    bound = set()
    # 可信旧原件只用于核对关闭目标的精确占用。已绑定 ID 先按其自身状态判定，避免将历史
    # 创建回执再归入无关的未绑定领取。派发和子工具仍分别核对其严格校验的当前原件。
    for row in occupancy["tasks"]:
        ref = row.get("agent_ref", {})
        if ref.get("host") == "antigravity" and ref["agent_id"] in targets:
            if row["active"] and row["state"] != "STOP_REQUESTED":
                raise TaskGraphError(_SETTLE_FIRST)
            bound.add(ref["agent_id"])

    startups = {}
    foreign_markers = set()
    pending = []
    for target in targets - bound:
        if not AGY_CONVERSATION_UUID.fullmatch(target):
            continue
        child = native.first_native_message(directory.parent / target)
        if child and _starts_managed(child[1]):
            if child[0] == directory.name:
                startups[target] = child
            else:
                # 其他父的正文形状不是本父的受管证据。只保留用于比对本父原领取的精确标记。
                foreign_markers.add(child[1].partition("\n")[0])
        elif child is None:
            pending.append(target)
    if not startups and not pending and not foreign_markers:
        return

    current = task_pool.registered_tasks(root, pm, historical_observation=True)
    for row in current:
        task = row.task
        claim = task.get("antigravity_claim", {})
        if claim.get("parent") != directory.name or not active(task):
            continue
        ref = task.get("agent_ref")
        if ref:
            # 读取池占用后，迟到的启动证据可能刚好补齐并完成绑定。仍保护这个同 ID 的活跃实例。
            if ref["agent_id"] in targets and task["state"] != "STOP_REQUESTED":
                raise TaskGraphError(_SETTLE_FIRST)
            continue
        stopped = task["state"] == "STOP_REQUESTED"
        if foreign_markers or (stopped and startups):
            target = {"record": row.record, "request_id": task["request_id"], "task_id": task["id"]}
            marker = native.dispatch_marker(root, target, task["claim_basis_sha256"], claim)
            if marker in foreign_markers:
                raise TaskGraphError(_SETTLE_FIRST)
            if stopped:
                # 当前已核验原件沿用同父启动 marker 的正式停止授权，父轨迹可能暂不完整。
                startups = {child: (sender, prompt) for child, (sender, prompt) in startups.items()
                            if sender != directory.name or prompt.partition("\n")[0] != marker}
        if stopped:
            continue
        if claim.get("prompt_format") == AGY_TASK_PACK_REFERENCE:
            for child in pending:
                if native.overwritten_creation_selectors(directory, child, row.execution_root):
                    raise TaskGraphError(_SETTLE_FIRST)
    if not startups and not pending and not foreign_markers:
        return
    scopes: dict[Path, set[str]] = {}
    for target, task, workspace in _historical_unbound_close_claims(
            root, pm, occupancy["tasks"], {row.record for row in current}):
        if foreign_markers and native.dispatch_marker(
                root, target, task["claim_basis_sha256"], task["antigravity_claim"]) in foreign_markers:
            raise TaskGraphError(_SETTLE_FIRST)
        if task["state"] == "STOP_REQUESTED":
            if startups:
                _clear_historical_stopped_startup(root, directory, startups, target, task, workspace)
        elif pending:
            # 子日志缺失时，只从同父的精确创建回执识别仍占用且未正式停止的旧任务。
            scopes.setdefault(workspace, {"research"}).add(task["role"])
    if startups or any(native.overwritten_creation_selectors(directory, child, workspace) & selectors
                       for workspace, selectors in scopes.items() for child in pending):
        raise TaskGraphError(_SETTLE_FIRST)


def _metadata_path(value: object, root: Path, plan: progress.NativePlan, *, read: bool = False) -> bool:
    if not isinstance(value, str):
        return False
    path = Path(value)
    if (not path.is_absolute() or str(path) != value or ".." in path.parts
            or any(parent.is_symlink() for parent in path.parents)):
        return False
    try:
        info = path.lstat()
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return False
    if read and path == plan.path:
        return True
    base = ANTIGRAVITY_HANDOFF.current_base(root)
    if not path.is_relative_to(base):
        return False
    parts = path.relative_to(base).parts
    return len(parts) >= 2 and bool(re.fullmatch("request-[a-f0-9]{64}", parts[0]))


def _plan_tool(event: dict, plan: progress.NativePlan, plugin: Path, tool: dict, args: dict) -> bool:
    name = tool.get("name")
    if name in _PM_TOOLS or agy_handoff_placeholder(event):
        return True
    root, _, _ = _session(event)
    if name in ("write_file", "edit_file"):
        return _metadata_path(args.get("Path"), root, plan)
    if name != "run_command":
        return False
    command = args.get("CommandLine")
    # Shell parsing must preserve the checked argument vector. No expansion, chaining or redirection.
    if not isinstance(command, str) or re.search(r"[$`;&|<>\\\r\n]", command):
        return False
    words = shlex.split(command)
    if words[:3] in (["shasum", "-a", "256"], ["/usr/bin/shasum", "-a", "256"]):
        return len(words) > 3 and all(_metadata_path(word, root, plan, read=True)
                                      for word in words[3:])
    if len(words) < 7 or words[0] not in ("bash", "/bin/bash") or words[1:6] != [
        str(plugin / "lib/python_runtime.sh"), "-B", "-X", "utf8", str(plugin / "plugins/source_pack.py"),
    ]:
        return False
    if words[6] == "resource":
        return True
    return words[6:9] == ["helper", "--project", str(root)] and len(words) > 9 and words[9] in _PM_HELPERS


def handle(event: object, *, plugin: Path | None = None) -> dict:
    if not isinstance(event, dict) or event.get("hookEventName") != "PreToolUse":
        return {"decision": "allow"}
    tool = event.get("toolCall")
    if not isinstance(tool, dict) or not isinstance(tool.get("name"), str) or not isinstance(tool.get("args"), dict):
        return {"decision": "allow"}
    placeholder = agy_handoff_placeholder(event)
    args = tool["args"]
    last_user = event.get("lastUserInput")
    try:
        directory = _native_directory(event)
        if directory is None:
            if placeholder:
                raise TaskGraphError("Native dispatch requires the current Antigravity parent transcript.")
            if isinstance(last_user, str) and _starts_managed(last_user):
                raise TaskGraphError(_WAIT_FOR_BINDING)
            return {"decision": "allow"}
        startup = native.first_native_message(directory)
        if startup and _starts_managed(startup[1]):
            _check_worker(event, directory, *startup)
            return {"decision": "allow"}
        if isinstance(last_user, str) and _starts_managed(last_user):
            raise TaskGraphError(_WAIT_FOR_BINDING)
        steps = progress._full_trace(directory / _FULL_LOG)
        if (startup is None and not any(progress._user_input(step) for step in steps)
                and _known_managed_start(event, directory)):
            raise TaskGraphError(_WAIT_FOR_BINDING)
        plan = progress.current_native_plan(steps, directory)
        if not steps and progress._proceed_content(last_user, directory / progress._PLAN_ARTIFACT):
            raise TaskGraphError(progress._PLAN_BLOCKED)
        if plan is not None and not _plan_tool(event, plan, plugin or Path(__file__).resolve().parents[2], tool, args):
            raise TaskGraphError(_ROUTE_PLAN)
        if tool["name"] == "manage_subagents":
            _check_close(event, directory, args)
        if not placeholder:
            return {"decision": "allow"}
        prompt = _authorized_prompt(event, plan)
    except TaskGraphError as exc:
        return {"decision": "deny", "reason": str(exc)}
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
        return {"decision": "deny", "reason": "Could not verify the current native dispatch claim. Retain the claim and inspect its handoff."}
    return {"decision": "allow", "overwrite": {"Prompt": prompt}}
