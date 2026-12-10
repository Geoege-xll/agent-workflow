"""从 AGY 主会话的本机原生记录核对本次领取对应的创建回执。"""

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import secrets

from lib.runtime import plugin_resources
from lib.hosts.dispatch_contract import (
    AGY_CONVERSATION_UUID, AGY_NATIVE_HANDOFF_PROMPT, AGY_PARENT_ERROR, AGY_RELEASE_ERROR, AGY_TASK_PACK_PROMPT,
    AGY_TASK_PACK_REFERENCE, DispatchPolicy, validate_claim,
    reject_unexpected_marker,
    validate_child_id,
)
from lib.runtime.safe_text import open_file, read_file
from lib.harness.task_graph.model import TaskGraphError


# AGY 回执没有可跨并行工具定位的 call ID。CLI 核对单一调用；App 也接受已核实的界面状态更新与创建顺序。
# Created/Completed 是宿主附加的时间行；命令输出和聊天的相同文字不能作为回执。
_MARKER = "XY-WORKFLOW-CLAIM "
_PACK_MARKER = "XY-WORKFLOW-TASK-PACK-V1"
_PACK_INSTRUCTION = "Use this complete current Task Pack as your assignment. Limit writes to its owned_paths."
_REFERENCE_MARKER = "XY-WORKFLOW-TASK-PACK-REF-V2"
_REFERENCE_INSTRUCTION = ("Verify the file's SHA-256, then read the entire Task Pack as your assignment. "
                          "Limit writes to its owned_paths. If verification fails, report it before starting.")
_BOUND_START = "XY-WORKFLOW-BOUND-START"
_BOUND_INSTRUCTION = "Wait for binding. Then verify the SHA-256, read the full pack and follow owned_paths."
_RECEIPT_HEADER = re.compile(r"(?:(?:Created|Completed) At: [0-9T:+.Z-]+\n)*Created the following subagent:\n")
_TIMESTAMPS = r"Created At: [0-9T:+.Z-]+\nCompleted At: [0-9T:+.Z-]+\n"
_UPDATE_ACK = re.compile(r"(?:" + _TIMESTAMPS + r"){2}OK")
_OVERWRITE_NOTICE = re.compile(_TIMESTAMPS +
                               r"A pre-tool hook changed the arguments of this tool call before it ran\. Changed: Prompt\.\n\n")
_RECEIPT_FOOTER = ("\nThe subagent will send you a message when it has completed its task or requires guidance. "
                   "There is no need to poll for its response.")
_NATIVE_MESSAGE_HEADER = ("The following is a <SYSTEM_MESSAGE> not actually sent by the user. "
                          "It is provided by the system as important information to pay attention to.\n\n"
                          "<SYSTEM_MESSAGE>\n[Message] timestamp=")
_FIRST_MESSAGE = re.compile(re.escape(_NATIVE_MESSAGE_HEADER) + r"[0-9T:+.Z-]+ sender=")
_LOG = Path(".system_generated/logs/transcript.jsonl")
_FULL_LOG = _LOG.with_name("transcript_full.jsonl")


def parent_id(pm_id: str) -> str:
    host, _, parent = pm_id.partition(":")
    if host != "antigravity" or not AGY_CONVERSATION_UUID.fullmatch(parent):
        raise TaskGraphError(AGY_PARENT_ERROR)
    return parent


def dispatch_marker(root: Path, target: dict, basis: str, claim: dict) -> str:
    # 原件路径独立参与指纹，防止复制已领取的图后用另一路径借用同一个创建事件。
    body = json.dumps([str(root), target, basis, claim], ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")
    return _MARKER + hashlib.sha256(body).hexdigest()


def _selected_task(payload: dict, target: dict) -> dict:
    rows = [payload["task"]] if "task" in payload else payload["tasks"]
    for task in rows:
        if (task["id"], task["request_id"]) == (target["task_id"], target["request_id"]):
            return task
    raise TaskGraphError("AGY prompt must identify the current task in the original")


def _canonical_pack(pack: dict) -> bytes:
    return json.dumps(pack, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False).encode("utf-8")


def _task_pack(root: Path, target: dict, payload: dict) -> dict:
    from lib.harness.task_graph.cli import export_current_task_pack
    from lib.harness.task_graph.shared_solution_records import filter_ready

    original = Path(target["record"])
    task = _selected_task(payload, target)
    pack = export_current_task_pack(payload, task["id"], root=root, record_path=original)
    if task.get("solution_decisions") and not filter_ready(original, [task], [task["id"]]):
        raise TaskGraphError("AGY prompt requires current shared solution approvals")
    return pack


def initial_prompt(root: Path, target: dict, marker: str) -> str:
    """Reconstruct the inline prompt for existing v1 claims."""
    from lib.harness.task_graph.records import decode, read_record

    payload = decode(read_record(Path(target["record"]), root=root))
    # 保留原 V1 的序列化参数，以便核对已交付给旧宿主的精确字节。
    return (f"{marker}\n{_PACK_MARKER}\n{_PACK_INSTRUCTION}\n"
            + json.dumps(_task_pack(root, target, payload), ensure_ascii=False, separators=(",", ":"), sort_keys=True))


def _reference_path(workspace: Path, target: dict, claim: dict) -> Path:
    from lib.hosts.antigravity_handoff import ANTIGRAVITY_HANDOFF
    from lib.hosts.handoff import validated_scratch_slot

    # 不从原生日志或调用者输入取得路径。独立 worktree 使用它自己可见的 AGY 槽。
    if str(workspace) != claim["pack_workspace"]:
        raise TaskGraphError("AGY task pack workspace changed since the original claim")
    return (ANTIGRAVITY_HANDOFF.current_base(workspace) / validated_scratch_slot(target["request_id"])
            / f"agy-task-pack-{claim['nonce']}.json")


def _reference_prompt(marker: str, path: Path, sha: str, *, project: Path | None = None) -> str:
    header = f"{marker}\n{_REFERENCE_MARKER}\nPath: {path}\nSHA-256: {sha}\n"
    if project is None:
        return header + _REFERENCE_INSTRUCTION
    return header + f"{_BOUND_START} {json.dumps(str(project), ensure_ascii=False)}. {_BOUND_INSTRUCTION}"


def bound_start_project(prompt: str) -> str | None:
    line = prompt.split("\n", 5)[4:5]
    prefix = _BOUND_START + " "
    if not line or not line[0].startswith(prefix):
        return None
    project, end = json.JSONDecoder().raw_decode(line[0], len(prefix))
    if not isinstance(project, str) or line[0][end:] != ". " + _BOUND_INSTRUCTION:
        raise TaskGraphError("invalid AGY bound-start project")
    return project


def _live_pack_bytes(root: Path, target: dict, payload: dict, sha: str) -> bytes:
    body = _canonical_pack(_task_pack(root, target, payload))
    if hashlib.sha256(body).hexdigest() != sha:
        raise TaskGraphError("AGY current task pack changed since the original claim; retain the claim")
    return body


def _read_reference(path: Path, target: dict, task: dict) -> bytes | None:
    from lib.harness.task_graph.cli import pack_snapshot
    from lib.harness.task_graph.records import decode

    try:
        body = read_file(path)
        if body is None:
            return None
        if hashlib.sha256(body).hexdigest() != task["antigravity_claim"]["pack_sha256"]:
            raise TaskGraphError("AGY referenced task pack SHA-256 differs from the original claim; retain the claim")
        pack = decode(body)
        if not isinstance(pack, dict):
            raise TaskGraphError("AGY reference requires a schema 2 task pack")
        pack_snapshot(pack)
        selected = pack["task"]
        if (body != _canonical_pack(pack) or selected.get("state") not in ("RUNNING", "QA")
                or (selected.get("id"), selected.get("request_id"), selected.get("role"))
                != (target["task_id"], target["request_id"], task["role"])):
            raise TaskGraphError("AGY referenced task pack differs from the original task or role; retain the claim")
    except TaskGraphError:
        raise
    except (OSError, ValueError, RecursionError) as exc:
        raise TaskGraphError("cannot safely read the AGY referenced task pack; retain the claim") from exc
    return body


def publish_reference(root: Path, workspace: Path, target: dict, payload: dict, task: dict, marker: str) -> str:
    """Publish or reuse the exact immutable file for the registered, unbound claim."""
    from lib.harness.task_graph import records
    from lib.hosts.antigravity_handoff import ANTIGRAVITY_HANDOFF

    claim = task["antigravity_claim"]
    sha = claim["pack_sha256"]
    path = _reference_path(workspace, target, claim)
    body = _live_pack_bytes(root, target, payload, sha)
    if _read_reference(path, target, task) is None:
        records.scratch_workspace(workspace, target["request_id"], handoff=ANTIGRAVITY_HANDOFF)
        try:
            records.write_scratch_receipt(workspace, target["request_id"], str(path), body, handoff=ANTIGRAVITY_HANDOFF)
        except FileExistsError:
            pass  # 另一轮相同发布可先完成，但只能复用已经核对过的原字节。
        if _read_reference(path, target, task) is None:
            raise TaskGraphError("AGY referenced task pack was not published; retain the claim")
    return _reference_prompt(marker, path, sha, project=Path(".") if root == workspace else root)


def _expected_reference(root: Path, workspace: Path, target: dict, task: dict, marker: str) -> tuple[str, str]:
    from lib.harness.task_graph.records import decode, read_record

    claim = task["antigravity_claim"]
    path = _reference_path(workspace, target, claim)
    if _read_reference(path, target, task) is None:
        raise TaskGraphError("AGY referenced task pack is missing; retain the claim")
    if task["state"] != "STOP_REQUESTED":
        payload = decode(read_record(Path(target["record"]), root=root))
        _live_pack_bytes(root, target, payload, claim["pack_sha256"])
    sha = claim["pack_sha256"]
    project = Path(".") if root == workspace else root
    return (_reference_prompt(marker, path, sha, project=project), _reference_prompt(marker, path, sha))


def _brain_roots() -> tuple[Path, Path]:
    # shell 可以重设 HOME；用户可写项目及调用者提供的 HOME 不能取得宿主日志权威。
    # POSIX 下只认系统账户中的 App 和 CLI 原生日志目录。
    if os.name != "posix":
        raise TaskGraphError("AGY native transcript location is unverified on this platform")
    import pwd
    gemini = Path(pwd.getpwuid(os.getuid()).pw_dir) / ".gemini"
    return gemini / "antigravity/brain", gemini / "antigravity-cli/brain"


def _role_text(role: str) -> tuple[str, str]:
    relative = f"roles/{role}.md"
    if plugin_resources.plugin_root() is not None:
        source = plugin_resources.read_source(relative)
    else:
        source = read_file(Path(__file__).resolve().parents[2] / relative)
    if not source:
        return "", ""
    text = source.decode("utf-8").replace("\r\n", "\n").strip("\n")
    header, separator, body = text.partition("\n---\n")
    return (text, body.strip("\n")) if header.startswith("---\n") and separator else ("", "")


def _matches_prompt(selector: str, role: str, prompt: str, marker: str, expected_prompt) -> bool:
    if [line for line in prompt.splitlines() if line.startswith(_MARKER)] != [marker]:
        return False
    if selector not in {role, "research"}:
        return False
    if expected_prompt is not None:
        expected = expected_prompt()
        options = (expected,) if isinstance(expected, str) else expected
        if selector == role:
            return prompt in options
        text, body = _role_text(role)
        return bool(body) and any(prompt.removesuffix("\n") in {option + "\n\n" + text, option + "\n\n" + body}
                                  for option in options)
    # 历史领取只包含独立 marker。保留已发出的原生创建回执及已绑定实例的
    # 续用，通用入口依然必须携带当前包的完整角色正文。
    if selector == role:
        return True
    _, body = _role_text(role)
    return bool(body) and "\n" + body + "\n" in "\n" + prompt.replace("\r\n", "\n") + "\n"


def _field_complete(event: dict, required: str) -> bool:
    # 宿主会在短日志和完整日志中声明截断。缺省表示未声明；畸形列表或
    # 被核验字段及其子路径的截断均不能凭可见前缀补足原生证据。
    fields = event.get("truncated_fields", [])
    return isinstance(fields, list) and all(
        isinstance(field, str) and field and field.strip() == field and not field.startswith(required) for field in fields
    )


def _display_argument(call, name: str, key: str, *, full: bool):
    if not isinstance(call, dict) or call.get("name") != name:
        return None
    args = call.get("args")
    if not isinstance(args, dict) or args.keys() != {key}:
        return None
    value = args[key]
    if full:
        return value
    if not isinstance(value, str):
        return None
    try:
        return json.loads(value)
    except (ValueError, RecursionError):
        return None


def _steps_update(call, *, full: bool) -> bool:
    steps = _display_argument(call, "update_steps", "steps", full=full)
    return isinstance(steps, list) and bool(steps) and all(
        isinstance(step, dict) and step.keys() == {"status", "title"}
        and step["status"] in ("pending", "in_progress", "done")
        and isinstance(step["title"], str) and bool(step["title"].strip()) for step in steps
    )


def _focus_update(call, *, full: bool) -> bool:
    focus = _display_argument(call, "update_focus", "focus", full=full)
    return isinstance(focus, str) and 0 < len(focus) <= 512 and bool(focus.strip()) and focus.isprintable()


def _historical_focus_prompt(prompt: str, header: str, role: str, expected_task: dict | None) -> str | None:
    if expected_task is None:
        return None
    from lib.harness.task_graph.cli import pack_snapshot
    from lib.harness.task_graph.records import decode

    body = prompt[len(header):].partition("\n")[0]
    try:
        pack = decode(body)
        if not isinstance(pack, dict):
            return None
        pack_snapshot(pack)
        canonical = json.dumps(pack, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        return None
    task = pack["task"]
    if (body != canonical or task.get("state") not in ("RUNNING", "QA") or task.get("role") != role
            or task.get("id") != expected_task["task_id"] or task.get("request_id") != expected_task["request_id"]):
        return None
    return header + body


def _dispatch_step(event: dict, marker: str, role: str | None, *, full: bool, app: bool,
                   expected_prompt, expected_task: dict | None,
                   verify_overwrite: bool) -> tuple[int, int, str, bool] | None:
    calls = event.get("tool_calls")
    if (event.get("type") != "PLANNER_RESPONSE" or not isinstance(calls, list) or not 1 <= len(calls) <= 3
            or not _field_complete(event, "tool_calls")):
        return None
    updates = len(calls) - 1
    if updates and not app:
        return None
    # App 2.36 的完整日志也会在当前任务包的创建前只更新一次焦点，仍须逐条确认。
    focus_only = updates == 1 and full and _focus_update(calls[0], full=full)
    if updates and not focus_only:
        # App 可按任一顺序发出清单和焦点更新。仍只认一次清单、至多一次焦点，
        # 紧接一次创建，并逐条核对宿主确认。
        display = calls[:-1]
        if updates == 2 and _focus_update(display[0], full=full):
            display.reverse()
        if (not _steps_update(display[0], full=full)
                or (updates == 2 and not _focus_update(display[1], full=full))):
            return None
    create = calls[-1]
    if not isinstance(create, dict) or create.get("name") != "invoke_subagent":
        return None
    args = create.get("args")
    if not isinstance(args, dict) or not all(isinstance(args.get(key), str) for key in ("Prompt", "TypeName")):
        return None
    prompt, selector = args["Prompt"], args["TypeName"]
    if not full:
        # 1.5.13 短日志给参数额外加了一层 JSON 字符串编码。
        try:
            prompt, selector = json.loads(prompt), json.loads(selector)
        except (ValueError, RecursionError):
            return None
    # 完整日志的参数是直接字符串。两个来源各按自己的格式读，禁止混用或猜测解码。
    if not isinstance(prompt, str) or not isinstance(selector, str):
        return None
    if (verify_overwrite and prompt == AGY_NATIVE_HANDOFF_PROMPT
            and (role is None or selector in {role, "research"})):
        return event["step_index"] + 1, updates, selector, True
    if role is None:
        return None
    if expected_prompt is None and (focus_only or expected_task is not None):
        header = f"{marker}\n{_PACK_MARKER}\n{_PACK_INSTRUCTION}\n"
        if not prompt.startswith(header):
            return None
        # V1 撤回后原包可能已修订。用原生提示中的规范化任务包与稳定任务身份
        # 核对历史回执，不以当前任务目标或范围倒推历史派发内容。
        original = _historical_focus_prompt(prompt, header, role, expected_task)
        if original is None:
            return None
        expected_prompt = lambda: original
    if not _matches_prompt(selector, role, prompt, marker, expected_prompt):
        return None
    return event["step_index"] + 1, updates, selector, False


def _matches_receipt(content: str, agent_id: str, log: Path, workspace: Path) -> bool:
    header = _RECEIPT_HEADER.match(content)
    if not header:
        return False
    try:
        payload, end = json.JSONDecoder().raw_decode(content, header.end())
    except (ValueError, RecursionError):
        return False
    if not isinstance(payload, dict) or content[end:] != _RECEIPT_FOOTER:
        return False
    roots = payload.get("workspaceUris")
    return (payload.get("conversationId") == agent_id and payload.get("logAbsoluteUri") == log.as_uri()
            and isinstance(roots, list) and workspace.as_uri() in roots)


@contextmanager
def _parent_transcript(directory: Path):
    # 完整日志一旦存在就是本次证据的唯一来源。权限错误、坏节点、坏日志或未匹配
    # 仍应保留领取；只有安全读取器确认完整日志缺失才允许读历史短日志。
    with open_file(directory / _FULL_LOG) as stream:
        if stream is not None:
            yield stream, True
            return
    with open_file(directory / _LOG) as stream:
        yield stream, False


def first_native_message(child: Path) -> tuple[str, str] | None:
    # 宿主会在父日志保留原始工具参数；真正已送达的替换文本在子会话首条系统消息中。
    # 只读第 0 步，不能把后续 send_message、子会话回报或截断前缀当成初始化。
    with _parent_transcript(child) as (stream, _):
        if stream is None:
            return None
        limit = 4 * 1024 * 1024
        line = stream.readline(limit + 1)
        if len(line) > limit or not line.endswith(b"\n"):
            return None
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            return None
        if (not isinstance(event, dict) or type(event.get("step_index")) is not int or event["step_index"] != 0
                or event.get("type") != "SYSTEM_MESSAGE" or event.get("source") != "SYSTEM"
                or event.get("status") != "DONE" or not _field_complete(event, "content")):
            return None
        content = event.get("content")
        if not isinstance(content, str):
            return None
        header = _FIRST_MESSAGE.match(content)
        suffix = "\n</SYSTEM_MESSAGE>"
        if not header or not content.endswith(suffix):
            return None
        sender, separator, prompt = content[header.end():-len(suffix)].partition(
            " priority=MESSAGE_PRIORITY_HIGH content=")
        if not separator or not AGY_CONVERSATION_UUID.fullmatch(sender):
            return None
        return sender, prompt


def _matches_first_message(child: Path, parent: str, selector: str, role: str, marker: str, expected_prompt) -> bool:
    message = first_native_message(child)
    return bool(message and message[0] == parent and
                _matches_prompt(selector, role, message[1], marker, expected_prompt))


def _creation_receipts(stream, full: bool, app: bool, agent_id: str, child_log: Path, workspace: Path, *,
                       marker: str = "", role: str | None = None, expected_prompt=None,
                       expected_task: dict | None = None, verify_overwrite: bool = False,
                       size: int | None = None) -> Iterator[tuple[str, bool, int, int]]:
    # 在打开时固定可读尾部，拒绝无法解析的残行。调用、确认与创建结果必须是相邻的已完成原生步骤。
    if size is None:
        size = os.fstat(stream.fileno()).st_size
    start = max(0, size - 32 * 1024 * 1024)
    stream.seek(start)
    if start:
        stream.readline(size - start)
    pending = None
    while stream.tell() < size:
        line = stream.readline(size - stream.tell())
        if not line.endswith(b"\n"):
            break
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            pending = None
            continue
        if (not isinstance(event, dict) or event.get("source") != "MODEL"
                or event.get("status") != "DONE" or type(event.get("step_index")) is not int):
            pending = None
            continue
        if (pending is not None and event["step_index"] == pending[0] and event.get("type") == "GENERIC"
                and isinstance(event.get("content"), str) and _field_complete(event, "content")):
            next_step, remaining_updates, selector, overwritten = pending
            content = event["content"]
            if remaining_updates and _UPDATE_ACK.fullmatch(content):
                pending = next_step + 1, remaining_updates - 1, selector, overwritten
                continue
            if not remaining_updates:
                overwrite = _OVERWRITE_NOTICE.match(content) if overwritten else None
                if overwrite:
                    content = content[overwrite.end():]
                if (not overwritten or overwrite) and _matches_receipt(content, agent_id, child_log, workspace):
                    yield selector, overwritten, event["step_index"], stream.tell()
        pending = _dispatch_step(event, marker, role, full=full, app=app, expected_prompt=expected_prompt,
                                 expected_task=expected_task, verify_overwrite=verify_overwrite)


def overwritten_creation_selectors(directory: Path, agent_id: str, workspace: Path) -> set[str]:
    """Read a parent's matching creation receipts for the guard only, before the child's log arrives."""
    app, cli = _brain_roots()
    if directory.parent not in (app, cli):
        raise TaskGraphError("AGY transcript root is unverified; retain the claim")
    validate_child_id(directory.name, agent_id)
    child_log = directory.parent / agent_id / _LOG
    with _parent_transcript(directory) as (stream, full):
        if stream is None:
            return set()
        # 此处只取得父回执提供的阻断证据。不能用未核对子启动消息的选择器去绑定或放行。
        return {selector for selector, overwritten, _, _ in _creation_receipts(
            stream, full, directory.parent == app, agent_id, child_log, workspace, verify_overwrite=True,
        ) if overwritten}


def verify_creation(parent: str, agent_id: str, workspace: Path, marker: str, role: str, *,
                    brain: Path | None = None, expected_prompt=None, expected_task: dict | None = None,
                    verify_overwrite: bool = False) -> None:
    from lib.skills.role_skills import ROLE_SKILLS
    if role not in ROLE_SKILLS:
        raise TaskGraphError("AGY dispatch requires a role defined by the current workflow package")
    validate_child_id(parent, agent_id)
    app_root, cli_root = _brain_roots()
    roots = (app_root, cli_root)
    if brain is not None:
        if brain not in roots:
            raise TaskGraphError("AGY transcript root is unverified; retain the claim")
        roots = (brain,)
    try:
        with ExitStack() as stack:
            # Hook 只查当前子会话所在的客户端。首次绑定没有 Hook 提供的来源，
            # 需要确认父会话日志只出现于一个目录，选择后不再到另一处找回执。
            selected = None
            for root in roots:
                stream, full = stack.enter_context(_parent_transcript(root / parent))
                if stream is not None:
                    if selected is not None:
                        raise TaskGraphError("AGY parent transcript exists in both App and CLI; retain the claim")
                    selected = stream, full, root
            if selected is None:
                raise TaskGraphError("AGY parent transcript is unavailable; retain the claim")
            stream, full, root = selected
            # 即使父会话证据来自完整日志，宿主回执内的子会话 URI 仍指向短日志。
            child_log = root / agent_id / _LOG
            for selector, overwritten, _, _ in _creation_receipts(
                stream, full, root == app_root, agent_id, child_log, workspace, marker=marker, role=role,
                expected_prompt=expected_prompt, expected_task=expected_task, verify_overwrite=verify_overwrite,
            ):
                if not overwritten or (expected_prompt is not None and _matches_first_message(
                        root / agent_id, parent, selector, role, marker, expected_prompt)):
                    return
    except TaskGraphError:
        raise
    except (OSError, ValueError) as exc:
        raise TaskGraphError("cannot verify the current AGY parent transcript; retain the claim") from exc
    raise TaskGraphError("no matching native invoke_subagent receipt for this AGY parent, task, role and workspace; retain the claim")


def writer_creation_anchor(stream, size: int, root: Path, original: Path, brain: Path, parent: str,
                           task: dict, startup: str) -> tuple[int, int] | None:
    """Find the unique creation position for this child's retained, pre-bind claim pack."""
    claim = task["antigravity_claim"]
    if claim.get("prompt_format") != AGY_TASK_PACK_REFERENCE:
        return None
    agent = task["agent_ref"]["agent_id"]
    target = {"record": str(original), "request_id": task["request_id"], "task_id": task["id"]}
    marker = dispatch_marker(root, target, task["claim_basis_sha256"], claim)
    workspace = Path(claim["pack_workspace"])
    pack = _reference_path(workspace, target, claim)
    if _read_reference(pack, target, task) is None:
        return None
    # 核对原始启动包，不用返工后的任务内容倒推创建。当前 revision 另由结果和构建回执校验。
    expected = (_reference_prompt(marker, pack, claim["pack_sha256"], project=Path(".") if root == workspace else root),
                _reference_prompt(marker, pack, claim["pack_sha256"]))
    role = task["role"]
    selected = [selector for selector in (role, "research")
                if _matches_prompt(selector, role, startup, marker, lambda: expected)]
    if len(selected) != 1:
        return None
    selector = selected[0]
    positions = [(step, offset) for observed, _, step, offset in _creation_receipts(
        stream, True, brain == _brain_roots()[0], agent, brain / agent / _LOG, workspace, marker=marker,
        role=role, expected_prompt=lambda: expected, verify_overwrite=True, size=size,
    ) if observed == selector]
    return positions[0] if len(positions) == 1 else None


def delivery_input(project: Path, config: Path, path: Path, pm_id: str, expected: str):
    """Hook 和实际合并入口消费相同字节；执行阶段重新核对原件，再把真实业务判定交给交付 helper。"""
    from lib.hosts.antigravity_handoff import ANTIGRAVITY_HANDOFF
    from lib.hosts.handoff import validated_scratch_slot
    from lib.harness.task_graph.records import decode, digest, read_record
    from lib.harness.dispatch.task_pool import registered_delivery

    parent = parent_id(pm_id or "")
    if path is None or config is None or not re.fullmatch("[a-f0-9]{64}", expected or ""):
        raise TaskGraphError("AGY delivery requires an explicit input, adapter and SHA-256")
    path = project / path
    config = project / config
    bases = ANTIGRAVITY_HANDOFF.compatible_bases(project)

    def project_file(file, request=None):
        if ".." in file.parts or not file.is_absolute():
            return False
        for base in bases:
            if file.is_relative_to(base):
                return request is None or file.is_relative_to(base / validated_scratch_slot(request))
        return file.is_relative_to(project)

    if not project_file(path) or not config.is_relative_to(project):
        raise TaskGraphError("AGY delivery input must belong to the selected project")
    body = read_record(path)
    if digest(body) != expected:
        raise TaskGraphError("AGY delivery input changed; recheck the current candidate")
    payload = decode(body)
    if not isinstance(payload, dict) or not isinstance(payload.get("task_graph"), dict):
        raise TaskGraphError("delivery requires a task graph")
    graph = payload["task_graph"]
    request = graph.get("request_id")
    if not isinstance(request, str) or not project_file(path, request):
        raise TaskGraphError("AGY delivery input belongs to a different request")

    def original():
        return registered_delivery(project, pm_id, graph)

    with original() as snapshot:
        selected = [task for task in snapshot.tasks if task["request_id"] == request]
        adapters = {task["controlled_document_access"]["adapter"] for task in selected if task["task_type"] == "writer"}
        reviewers = [task for task in selected if task["task_type"] == "qa"]
        if adapters != {config.relative_to(project).as_posix()} or len(reviewers) != 1:
            raise TaskGraphError("AGY delivery requires the request's adapter and unique Reviewer")
        if any(task["antigravity_claim"]["parent"] != parent for task in selected if "antigravity_claim" in task):
            raise TaskGraphError("AGY delivery belongs to another dispatching PM")
        # 首绑已核对创建回执；验收包与原图中的 Reviewer 身份由 merge_check 再核对。
        # 已完成请求可能经历长会话或日志归档，不能要求重放旧的原生工具事件。
        receipt = reviewers[0].get("request_receipt", {})
        if (not receipt or payload.get("qa_task_pack") != receipt["task_pack"]["path"]
                or not all(project_file(Path(receipt[key]["path"]), request) for key in ("task_pack", "handoff"))):
            raise TaskGraphError("AGY delivery requires the accepted QA files for this request")
    return payload, original


class AntigravityDispatch(DispatchPolicy):
    """从当前 PM 身份和 AGY 本机日志校验派发，只向调用方返回证据或明确拒绝。"""

    native_required = True

    def __init__(self, pm_id: str | None):
        self.pm_id = pm_id

    def delivery_input(self, project, config, path, expected):
        if Path.cwd() != project:
            raise TaskGraphError("AGY delivery requires the selected project as the target checkout")
        return delivery_input(project, config, path, self.pm_id, expected)

    def check_pool_claim(self) -> None:
        if self.pm_id is None:
            raise TaskGraphError("AGY dispatch requires a claim through the current PM task pool")
        parent_id(self.pm_id)

    def check_claim_target(self, root: Path, payload: dict, task: dict, *,
                           record_path: Path | None = None) -> None:
        from lib.harness.qa.foundation import is_ordinary_reviewer
        from lib.harness.task_graph.cli import export_task_pack

        # 普通 Full 必须先冻结实际 Writer 差异。分阶段和隔离任务仍由原检查点及
        # 集成合同决定，不让 AGY 把接纳时才发现的问题留到子会话运行后。
        if is_ordinary_reviewer(task) and task["request_id"] not in payload.get("worktree_integrations", {}):
            export_task_pack(payload, task["id"], root=root, require_current_qa=True, record_path=record_path)

    def claim_fields(self, root: Path, target: dict, basis: str) -> tuple[dict, dict]:
        from lib.harness.dispatch.admission_cli import execution_root
        from lib.harness.task_graph.records import decode, digest, read_record
        from lib.harness.task_graph.task_intent import apply_control

        self.check_pool_claim()
        source = read_record(Path(target["record"]), root=root)
        if digest(source) != basis:
            raise TaskGraphError("AGY original changed before pinning the task pack")
        payload = decode(source)
        task = _selected_task(payload, target)
        workspace = execution_root(payload, task, root)
        # 复用原 claim 状态迁移生成当前导出。包导出省略领取字段，故本次摘要
        # 可在原件 CAS 之前计算并同领取提交，无需事后二次改写原件或信任 scratch 元数据。
        apply_control(task, "claim", {"previous_sha256": basis}, record_sha=basis)
        pack_sha = digest(_canonical_pack(_task_pack(root, target, payload)))
        claim = {"parent": parent_id(self.pm_id), "nonce": secrets.token_hex(32),
                 "prompt_format": AGY_TASK_PACK_REFERENCE, "pack_sha256": pack_sha, "pack_workspace": str(workspace)}
        validate_claim(claim)
        return {"antigravity_claim": claim}, {"dispatch_marker": dispatch_marker(root, target, basis, claim)}

    def check_release(self, root: Path, target: dict, task: dict, receipt: dict) -> bool:
        reject_unexpected_marker(task, receipt)
        claim = task.get("antigravity_claim")
        if claim is None:
            return False
        # 同一任务重新领取也会生成新 nonce。旧回执、其他 PM 和直接准入入口都不能释放名额。
        if (self.pm_id is None or parent_id(self.pm_id) != claim["parent"]
                or receipt.get("dispatch_marker") != dispatch_marker(root, target, task["claim_basis_sha256"], claim)):
            raise TaskGraphError(AGY_RELEASE_ERROR)
        return True

    def check_binding(self, root, target, task, receipt, reference, execution_root) -> None:
        parent = parent_id(self.pm_id or "")
        claim = task.get("antigravity_claim")
        if reference["host"] != "antigravity" or not claim or claim["parent"] != parent:
            raise TaskGraphError("AGY binding requires this parent's original AGY pool claim and host")
        marker = dispatch_marker(root, target, task["claim_basis_sha256"], claim)
        if receipt.get("dispatch_marker") != marker:
            raise TaskGraphError("AGY binding requires this task's original dispatch marker")
        if "agent_ref" not in task:
            # 首次绑定才读创建日志；同一轮已绑定 ID 的重试仍核对 PM、原件和标记，
            # 日志归档后也能幂等返回。最终原件 CAS 仍由外层任务池执行。
            expected_prompt = None
            workspace = execution_root()
            prompt_format = claim.get("prompt_format")
            if prompt_format == AGY_TASK_PACK_REFERENCE:
                expected = _expected_reference(root, workspace, target, task, marker)
                expected_prompt = lambda: expected
            elif prompt_format == AGY_TASK_PACK_PROMPT and task["state"] != "STOP_REQUESTED":
                expected_prompt = lambda: initial_prompt(root, target, marker)
            verify_creation(parent, reference["agent_id"], workspace, marker, task["role"],
                            expected_prompt=expected_prompt,
                            expected_task=target if prompt_format == AGY_TASK_PACK_PROMPT else None,
                            verify_overwrite=prompt_format == AGY_TASK_PACK_REFERENCE)
