"""从 AGY 主会话的本机原生记录核对本次领取对应的创建回执。"""

from contextlib import ExitStack, contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import secrets

from lib import plugin_resources
from lib.hosts.dispatch_contract import (
    AGY_CONVERSATION_UUID, AGY_PARENT_ERROR, AGY_RELEASE_ERROR, AGY_TASK_PACK_PROMPT, DispatchPolicy,
    reject_unexpected_marker,
    validate_child_id,
)
from lib.safe_text import open_file, read_file
from lib.task_graph import TaskGraphError


# AGY 回执没有可跨并行工具定位的 call ID。CLI 核对单一调用；App 也接受已核实的界面状态更新与创建顺序。
# Created/Completed 是宿主附加的时间行；命令输出和聊天的相同文字不能作为回执。
_MARKER = "XY-WORKFLOW-CLAIM "
_PACK_MARKER = "XY-WORKFLOW-TASK-PACK-V1"
_PACK_INSTRUCTION = "Use this complete current Task Pack as your assignment. Limit writes to its owned_paths."
_RECEIPT_HEADER = re.compile(r"(?:(?:Created|Completed) At: [0-9T:+.Z-]+\n)*Created the following subagent:\n")
_UPDATE_ACK = re.compile(r"(?:Created At: [0-9T:+.Z-]+\nCompleted At: [0-9T:+.Z-]+\n){2}OK")
_RECEIPT_FOOTER = ("\nThe subagent will send you a message when it has completed its task or requires guidance. "
                   "There is no need to poll for its response.")
_LOG = Path(".system_generated/logs/transcript.jsonl")
_FULL_LOG = _LOG.with_name("transcript_full.jsonl")


def parent_id(pm_id: str) -> str:
    host, _, parent = pm_id.partition(":")
    if host != "antigravity" or not AGY_CONVERSATION_UUID.fullmatch(parent):
        raise TaskGraphError(AGY_PARENT_ERROR)
    return parent


def new_claim(pm_id: str) -> dict:
    # 即使同一份输入被恢复，同一任务在确认未创建后重新领取也必须获得新的派发标记。
    return {"parent": parent_id(pm_id), "nonce": secrets.token_hex(32), "prompt_format": AGY_TASK_PACK_PROMPT}


def dispatch_marker(root: Path, target: dict, basis: str, claim: dict) -> str:
    # 原件路径独立参与指纹，防止复制已领取的图后用另一路径借用同一个创建事件。
    body = json.dumps([str(root), target, basis, claim], ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")
    return _MARKER + hashlib.sha256(body).hexdigest()


def initial_prompt(root: Path, target: dict, marker: str) -> str:
    from lib.task_graph_cli import export_current_task_pack
    from lib.task_graph_records import decode, read_record
    from lib.shared_solution_records import filter_ready

    original = Path(target["record"])
    payload = decode(read_record(original))
    rows = [payload["task"]] if "task" in payload else payload["tasks"]
    task = next((row for row in rows if row["id"] == target["task_id"]
                 and row["request_id"] == target["request_id"]), None)
    if task is None:
        raise TaskGraphError("AGY prompt must identify the current task in the original")
    pack = export_current_task_pack(payload, task["id"], root=root, record_path=original)
    if task.get("solution_decisions") and not filter_ready(original, [task], [task["id"]]):
        raise TaskGraphError("AGY prompt requires current shared solution approvals")
    return (f"{marker}\n{_PACK_MARKER}\n{_PACK_INSTRUCTION}\n"
            + json.dumps(pack, ensure_ascii=False, separators=(",", ":"), sort_keys=True))


def _brain_roots() -> tuple[Path, Path]:
    # shell 可以重设 HOME；用户可写项目及调用者提供的 HOME 不能取得宿主日志权威。
    # POSIX 下只认系统账户中的 App 和 CLI 原生日志目录。
    if os.name != "posix":
        raise TaskGraphError("AGY native transcript location is unverified on this platform")
    import pwd
    gemini = Path(pwd.getpwuid(os.getuid()).pw_dir) / ".gemini"
    return gemini / "antigravity/brain", gemini / "antigravity-cli/brain"


def session_origin(event):
    """身份只读宿主指定会话的首条原生事件，首条工具输出或普通聊天均不能充当派发。"""
    current = event["conversationId"]
    parent_id("antigravity:" + current)
    path = Path(event["transcriptPath"])
    for brain in _brain_roots():
        if path in (brain / current / _FULL_LOG, brain / current / _LOG):
            break
    else:
        raise ValueError("缺少当前 AGY 会话来源")
    with open_file(path) as stream:
        if stream is None:
            raise ValueError("宿主尚未写入会话来源")
        first = json.loads(stream.readline(8 * 1024 * 1024))
    if first.get("step_index") != 0 or first.get("status") != "DONE":
        raise ValueError("缺少原生首条消息")
    if (first.get("type"), first.get("source")) == ("USER_INPUT", "USER_EXPLICIT"):
        return current, None, None, brain
    if (first.get("type"), first.get("source")) != ("SYSTEM_MESSAGE", "SYSTEM"):
        raise ValueError("无法识别原生派发身份")
    header = re.search(r"\n<SYSTEM_MESSAGE>\n\[Message\] timestamp=\S+ sender=(\S+) priority=\S+ content=", first["content"])
    if not header:
        raise ValueError("缺少原生派发来源")
    parent = parent_id("antigravity:" + header[1])
    validate_child_id(parent, current)
    lines = first["content"][header.end():].splitlines()
    markers = [line for line in lines if line.startswith(_MARKER)]
    return current, parent, markers[0] if len(markers) == 1 else None, brain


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
        if selector == role:
            return prompt == expected
        text, body = _role_text(role)
        return bool(body) and prompt.removesuffix("\n") in {expected + "\n\n" + text, expected + "\n\n" + body}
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
    from lib.task_graph_cli import pack_snapshot
    from lib.task_graph_records import decode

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


def _dispatch_step(event: dict, marker: str, role: str, *, full: bool, app: bool,
                   expected_prompt, expected_task: dict | None) -> tuple[int, int] | None:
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
    if focus_only:
        header = f"{marker}\n{_PACK_MARKER}\n{_PACK_INSTRUCTION}\n"
        if not prompt.startswith(header):
            return None
        if expected_prompt is None:
            # 已绑定或撤回后原包可能已修订。只使用原生提示中的规范化任务包及原领取的
            # 稳定身份核对旧回执，不以当前任务目标或范围倒推历史派发内容。
            original = _historical_focus_prompt(prompt, header, role, expected_task)
            if original is None:
                return None
            expected_prompt = lambda: original
    if not _matches_prompt(selector, role, prompt, marker, expected_prompt):
        return None
    return event["step_index"] + 1, updates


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


def verify_creation(parent: str, agent_id: str, workspace: Path, marker: str, role: str, *,
                    brain: Path | None = None, expected_prompt=None, expected_task: dict | None = None) -> None:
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
            # 读取打开瞬间的有界尾部快照，避开持续追加和巨大历史。截断处不是完整事件；
            # 只在相邻的已完成、同源事件上配对，解析异常或未知格式绝不能沿用前一步。
            size = os.fstat(stream.fileno()).st_size
            start = max(0, size - 32 * 1024 * 1024)
            stream.seek(start)
            if start:
                stream.readline(size - start)
            pending = None
            while stream.tell() < size:
                line = stream.readline(size - stream.tell())
                if not line:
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
                    next_step, remaining_updates = pending
                    if remaining_updates and _UPDATE_ACK.fullmatch(event["content"]):
                        pending = next_step + 1, remaining_updates - 1
                        continue
                    if not remaining_updates and _matches_receipt(event["content"], agent_id, child_log, workspace):
                        return
                pending = _dispatch_step(event, marker, role, full=full, app=root == app_root,
                                         expected_prompt=expected_prompt, expected_task=expected_task)
    except TaskGraphError:
        raise
    except (OSError, ValueError) as exc:
        raise TaskGraphError("cannot verify the current AGY parent transcript; retain the claim") from exc
    raise TaskGraphError("no matching native invoke_subagent receipt for this AGY parent, task, role and workspace; retain the claim")


def delivery_input(project: Path, config: Path, path: Path, pm_id: str, expected: str):
    """Hook 和实际合并入口消费相同字节；执行阶段重新核对原件，再把真实业务判定交给交付 helper。"""
    from lib.hosts.antigravity_handoff import ANTIGRAVITY_HANDOFF
    from lib.hosts.handoff import validated_scratch_slot
    from lib.task_graph_records import decode, digest, read_record
    from lib.task_pool import registered_delivery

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
        from lib.foundation_qa import is_ordinary_reviewer
        from lib.task_graph_cli import export_task_pack

        # 普通 Full 必须先冻结实际 Writer 差异。分阶段和隔离任务仍由原检查点及
        # 集成合同决定，不让 AGY 把接纳时才发现的问题留到子会话运行后。
        if is_ordinary_reviewer(task) and task["request_id"] not in payload.get("worktree_integrations", {}):
            export_task_pack(payload, task["id"], root=root, require_current_qa=True, record_path=record_path)

    def claim_fields(self, root: Path, target: dict, basis: str) -> tuple[dict, dict]:
        self.check_pool_claim()
        claim = new_claim(self.pm_id)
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
            # A withdrawal may follow an unbound revision. Bind the proven original
            # child so the PM can stop it, without reauthorizing implementation.
            modern_claim = claim.get("prompt_format") == AGY_TASK_PACK_PROMPT
            if task["state"] != "STOP_REQUESTED" and modern_claim:
                expected_prompt = lambda: initial_prompt(root, target, marker)
            verify_creation(parent, reference["agent_id"], execution_root(), marker, task["role"],
                            expected_prompt=expected_prompt, expected_task=target if modern_claim else None)
