"""按项目和当前 PM 查询、登记、领取或归档原任务记录。"""

from __future__ import annotations

import argparse
from contextlib import ExitStack
import errno
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

from lib.harness.dispatch import delivery_recovery, execution_slots, pool_control, pool_storage, task_delivery, task_pool
from lib.harness.task_graph import records
from lib.harness.dispatch.continuation import HOSTS, validate_reference
from lib.harness.dispatch.admission import AdmissionDenied
from lib.harness.dispatch.admission_cli import _project_directory
from lib.hosts.factory import dispatch_policy, handoff_policy, packaged_host
from lib.runtime.safe_text import read_file
from lib.harness.task_graph.model import TaskGraphError
from lib.skills.role_skills import ROLE_SKILLS


def _capacity(args) -> dict | None:
    names = ("configured_subagents", "configured_writers", "host_available_subagents")
    result = {name: getattr(args, name) for name in names if getattr(args, name, None) is not None}
    if not result:
        return None
    if "host_available_subagents" not in result:
        raise TaskGraphError("capacity requires --host-available-subagents from the fresh host observation")
    return result


def _target_args(parser):
    for field in ("record", "request-id", "task-id"):
        parser.add_argument("--" + field, required=True)


def _target(args):
    return {"record": args.record, "request_id": args.request_id, "task_id": args.task_id}


def _result_args(parser, fields, *, capacity=False):
    _target_args(parser)
    parser.add_argument("--expect-sha256", required=True)
    for field in fields:
        parser.add_argument("--" + field, type=Path)
        parser.add_argument("--" + field + "-sha256")
    parser.add_argument("--codex-rollout", type=Path, help="original bound Codex child rollout")
    parser.add_argument("--agy-inbox", help="current native-inbox:<bound-child>/<step>")
    if capacity:
        _capacity_args(parser)


def _settlement_args(parser):
    parser.add_argument("--request-id", required=True)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--record", help="registered locator only, for ambiguous tasks. Never hash this file")
    parser.add_argument("--agent-id", help="original bound native child ID")
    parser.add_argument("--expect-sha256", help="pool-resolved current record_sha256 already included in submit_args")
    parser.add_argument("--export-receipt", help="saved task --output receipt for the accepted delivery")
    parser.add_argument("--task-pack", help="absolute path of the actually delivered original pack")
    parser.add_argument("--task-pack-sha256", help="accepted byte SHA from that delivery")
    parser.add_argument("--completion", help="absolute native terminal event or result file")
    parser.add_argument("--result", action="append", default=[], help="absolute current result file, repeatable")
    parser.add_argument("--check", nargs=2, action="append", default=[], metavar=("EXIT", "LOG"),
                        help="actual exit and absolute log, once per declared command in order")
    parser.add_argument("--retire", action="store_true", help="also mark logical non-reuse")
    parser.add_argument("--confirm-sha256", help="original PM accepts this exact preview after native and result review")
    parser.add_argument("--accept-preview", action="store_true",
                        help="accept the complete reviewed preview on stdin, rechecking every original and CAS")


def _capacity_args(parser, *, required=False):
    parser.add_argument("--configured-subagents", type=int, help="另行配置的项目 Agent 上限")
    parser.add_argument("--configured-writers", type=int, help="另行配置的项目 Writer 上限")
    parser.add_argument("--host-available-subagents", type=int, required=required, help="宿主本次实际可用的名额")


def _result_evidence(args, fields):
    evidence = {}
    for field in fields:
        path, sha = getattr(args, field), getattr(args, field + "_sha256")
        if (path is None) != (sha is None):
            flag = field.replace("_", "-")
            raise TaskGraphError(f"--{flag} and --{flag}-sha256 must be supplied together")
        evidence[field] = {"path": str(path), "sha256": sha} if path is not None else None
    return {**evidence, "codex_rollout": args.codex_rollout, "agy_inbox": args.agy_inbox}


WRITER_EVIDENCE = ("verification", "scope", "standards")
QA_EVIDENCE = ("task_pack", "handoff")


_OBSERVED_TASK_FIELDS = (
    "record", "request_id", "task_id", "agent_alias", "sha256", "state", "active",
    "execution_active", "execution_pending", "execution_sha256", "execution_turn_id", "resume_entry",
    "agent_ref", "agent_retired", "task_revision", "revision_acknowledged", "revision_result_recorded",
)
_ADMISSION_SLOT_FIELDS = (
    "active_subagents", "active_writers", "unbound_claims", "pending_resumes",
    "remaining_subagent_slots", "remaining_writer_slots",
)


def _pool_view(root: Path, args) -> dict:
    capacity = _capacity(args)
    if args.display == "full":
        if args.request_id is not None or args.receipt is not None or args.known_fingerprint is not None:
            raise TaskGraphError("request-id, receipt and known-fingerprint require --display concise")
        return task_pool.view(root, args.pm_id, path=args.record, query=args.query, capacity=capacity)
    if args.request_id is None or args.receipt is None:
        raise TaskGraphError("--display concise requires --request-id and a new --receipt in that request scratch")
    if args.known_fingerprint is not None and not re.fullmatch(r"[a-f0-9]{64}", args.known_fingerprint):
        raise TaskGraphError("known-fingerprint must be a lowercase SHA-256")

    plugin_root = Path(__file__).resolve().parents[3]
    source_body = read_file(plugin_root / "sources.json")
    if source_body is None:
        raise TaskGraphError("--display concise requires the packaged workflow helper; use full view in a source checkout")
    source = json.loads(source_body)
    if not isinstance(source, dict):
        raise TaskGraphError("invalid packaged workflow source manifest")
    host = packaged_host(plugin_root, provenance=source)
    pm_host, _, native_pm = args.pm_id.partition(":")
    if pm_host != host:
        raise TaskGraphError("observation receipt requires the PM identity of the packaged host")
    validate_reference({"host": pm_host, "agent_id": native_pm}, "observation PM identity")
    result = task_pool.view(root, args.pm_id, path=args.record, query=args.query, capacity=capacity)
    body = (json.dumps(result, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    raw_digest = records.digest(body)
    scope = {"host": host, "project": str(root), "pm_id": args.pm_id, "request_id": args.request_id,
             "record": args.record, "query": args.query, "capacity": capacity}
    fingerprint = records.digest(json.dumps(
        {"schema_version": 1, "scope": scope, "receipt_sha256": raw_digest,
         "project_node": task_pool._node(root),
         "plugin_root": str(plugin_root),
         "plugin_version": source["plugin_version"], "sources_sha256": records.digest(source_body)},
        ensure_ascii=False, sort_keys=True,
    ).encode("utf-8"))
    task_pool.write_observation_receipt(root, args.pm_id, args.request_id, args.receipt, body,
                                        handoff=handoff_policy(host))
    metadata = {"fingerprint": fingerprint, "receipt": {"path": args.receipt, "sha256": raw_digest, "exit_code": 0}}

    if result["errors"]:
        return {**result, **metadata, "status": "diagnostics", "scope": scope}
    if args.known_fingerprint == fingerprint:
        return {"schema_version": 1, "status": "unchanged", **metadata}
    observed_scope = {"host": host}
    if capacity is not None:
        observed_scope["host_available_subagents"] = capacity["host_available_subagents"]
    concise = {"schema_version": 1, "status": "observed", **metadata,
               "scope": observed_scope,
               "registered_records": result["registered_records"],
               "tasks": [{key: row[key] for key in _OBSERVED_TASK_FIELDS if row.get(key) is not None}
                         for row in result["tasks"]]}
    if "admission" in result:
        admission = result["admission"]
        concise["admission"] = {**{key: admission[key] for key in _ADMISSION_SLOT_FIELDS},
                                "candidate_count": len(admission["candidates"]),
                                "waiting_count": len(admission["waiting"])}
    return concise


def _emit_claude_stop(context, pending):
    if pending:
        # 保留现有后台结果及尾部 JSON，收尾提示只补充在前面，不触发下一轮 Stop。
        context = (context + "\n" if context else "") + (
            "Quiet PM follow-up for the current Claude session. Verify and record the results for these exact "
            "registered background runs using the current native result, original task pack, scope and revision. "
            "Read claude-observation once for each listed run and retain its narrow evidence references. "
            "For read_only/evidence use pool settle-result --request-id REQUEST --task-id TASK. "
            "Review the actual completion and result before submitting. Keep Writer/QA handoff checks separate. "
            "If actual result evidence is unavailable, leave the task pending and continue normally. "
            "Keep this internal; include routine results in your regular final summary and contact the user "
            "during work only for a real blocker or a finding that needs immediate intervention. "
            "Current run identities: " + json.dumps(pending, ensure_ascii=True, sort_keys=True)
        )
    if context:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "Stop", "additionalContext": context}}), flush=True)


def _observe_claude_hook(*, entry: Path | None = None) -> int:
    # 不回显 Hook 输入、结果正文或异常。只有已关联的父 Stop 可提供一次内部核验提示。
    plugin = Path(__file__).resolve().parents[3]
    try:
        if packaged_host(plugin, expected="claude",
                         resources=("hooks/hooks.json", "lib/task_pool_cli.py", "lib/harness/dispatch/pool_cli.py",
                                    "lib/harness/dispatch/task_pool.py", "lib/harness/dispatch/qa_checkpoint.py",
                                    "lib/harness/dispatch/harness_cli.py",
                                    "lib/harness/settlement/closeout.py")) != "claude":
            return 0
        limit = 4 * 1024 * 1024
        raw = sys.stdin.buffer.read(limit + 1)
        if len(raw) <= limit:
            event = records.decode(raw)
            project_dir = os.environ.get("CLAUDE_PROJECT_DIR")
            if (isinstance(event, dict) and event.get("hook_event_name") == "Stop"
                    and os.environ.get("CLAUDE_CODE_SESSION_ID", event.get("session_id")) != event.get("session_id")):
                return 0
            # 与正式 helper 一样使用当前 Hook 已核验的实体根，不能采纳事件或上轮进程中的旧路径。
            os.environ["AGENT_WORKFLOW_PLUGIN_ROOT"] = str(plugin)
            pending = task_pool.observe_claude(event, project_dir=project_dir)
            try:
                with ExitStack() as delivery:
                    # 运行时切换后，Hook 的安装入口与活动代码目录可能不同。仅直接
                    # 运行当前包 CLI 时以已验证的自身根为入口，不采纳事件里的路径。
                    context = task_pool.claude_qa_reminder(event, project_dir=project_dir,
                                                           entry=plugin if entry is None else entry, output=delivery)
                    _emit_claude_stop(context, pending)
            except (OSError, ValueError, KeyError, TypeError):
                # 后台结果有独立去重依据。QA 构造失败时退出上下文，不提交 QA 提示状态。
                if not pending:
                    raise
                _emit_claude_stop("QA status unavailable. Preserve occupancy. Do not infer acceptance.", pending)
    except BlockingIOError:
        # Claude 的非阻断错误保留现场诊断；没有观察凭据时继续延期。
        print("xy-workflow: Claude closeout observation deferred because an observation lock stayed busy", file=sys.stderr)
        return 1
    except OSError:
        print("xy-workflow: Claude closeout observation state is unavailable", file=sys.stderr)
        return 1
    except (ValueError, KeyError, TypeError):
        pass
    return 0


def _pool_permission_error(root: Path | None, exc: Exception) -> dict:
    """只补充可确认的持久池权限故障。业务文件、凭据和锁争用沿用原诊断。"""
    if root is None:
        return {}
    try:
        if isinstance(exc, OSError) and exc.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
            home = pool_storage.state_home()
            if not exc.filename or not (Path(exc.filename).is_relative_to(home)
                                        or Path(exc.filename) == home.parent):
                return {}
        elif not (isinstance(exc.__cause__, sqlite3.Error)
                  and str(exc).startswith("project resource ledger unavailable:")
                  and getattr(exc.__cause__, "sqlite_errorcode", 0) & 255 in (sqlite3.SQLITE_READONLY, sqlite3.SQLITE_PERM)):
            return {}
        plan = pool_storage.permission_plan(root)
    except (ValueError, OSError, subprocess.SubprocessError):
        # 目录安全或项目身份检查失败时，不根据未经核实的路径建议授权。
        return {}
    return {"reason": "task_pool_permission_denied", "permission_plan": plan,
            "next_action": "请在宿主中核对目录准备和本项目 writable_roots 的写权限，核实原登记状态后再继续。"}


def main(argv: list[str] | None = None, *, entry: Path | None = None) -> int:
    if (sys.argv[1:] if argv is None else argv) == ["observe-claude"]:
        return _observe_claude_hook(entry=entry)
    parser = argparse.ArgumentParser(description=__doc__)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--root", required=True, help="当前项目的绝对物理根")
    common.add_argument("--pm-id", required=True, help="当前宿主和 PM 的稳定标识，不传私人信息或密钥")
    sub = parser.add_subparsers(dest="command", required=True)
    pool_control.arguments(sub, common)
    project = sub.add_parser("project-recovery", parents=[common], allow_abbrev=False, help="同端当前项目安全清理，或按请求续办")
    project.add_argument("--mode", choices=("cleanup", "continue", "inspect", "detach", "recheck",
                                            "release", "release-continue"), default="cleanup")
    project.add_argument("--all-project", action="store_true", help="释放本端当前项目全部 PM（含本人）的未结登记")
    project.add_argument("--request-id")
    project.add_argument("--owner-sha256", help="与 request-id 和 task-id 同时指定，限定一项原领取")
    project.add_argument("--task-id")
    project.add_argument("--targets", help="绝对 JSON 数组文件，每项含 request_id；release/release-continue 可省略 task_id 和 owner_sha256，cleanup/detach 须提供三项")
    approval = project.add_mutually_exclusive_group()
    approval.add_argument("--apply", action="store_true", help="按当前 PM 最新预览核验原生用户明确授权")
    approval.add_argument("--confirm-sha256", help=argparse.SUPPRESS)
    # 只读入口独立解析，防止下游 --mode 重复参数或缩写将检查改成写操作。
    audit = sub.add_parser("inspect-recovery", parents=[common], allow_abbrev=False,
                           help="只读核验指定旧领取，不自动释放")
    audit.set_defaults(mode="inspect", confirm_sha256=None)
    audit.add_argument("--discover", action="store_true", help="只读列出同宿主本项目待办及原登记定位")
    for field in ("owner-sha256", "request-id", "task-id"):
        audit.add_argument("--" + field)
    recovery = sub.add_parser("settle-undelivered", parents=[common],
                              help="原 PM 复核首次交付未签收的 Codex 终态实例，预览并确认核销")
    delivery_recovery.add_arguments(recovery)
    finished = sub.add_parser("release-execution", parents=[common],
                              help="原 PM 在 list_agents 核实已签收 Writer 的最新终态后，仅归还执行名额")
    finished.add_argument("--expect-turn-id", help="仅归还 resume-view 核实的原回合；续派后须重读视图")
    restart = sub.add_parser("resume-execution", parents=[common],
                             help="原实例续派前按当前容量重新准入，成功后方可 followup_task")
    for action in (finished, restart):
        _target_args(action)
        action.add_argument("--expect-sha256", required=True, help="原池当前记录 SHA-256")
    restart.add_argument("--execution-sha256", required=True, help="归还回执或 resume-view 的 execution_sha256")
    _capacity_args(restart, required=True)
    for action, description in (("task-ack", "原 PM 依据实际原生观察，确认本次修订包已被原实例接受"),
                                ("task-read", "非 Codex 宿主通过私有输入读取本次任务包"),
                                ("task-refresh", "原 PM 重新交付同一绑定，Codex 返回该实例的完整命令")):
        delivery = sub.add_parser(action, parents=[common], help=description)
        delivery.add_argument("--agent-id", required=True)
        delivery.add_argument("--request-id", required=action != "task-read")
        delivery.add_argument("--task-id", required=action != "task-read")
        if action == "task-ack":
            delivery.add_argument("--revision", required=True, type=int)
            delivery.add_argument("--ack-source", required=True)
        else:
            delivery.add_argument("--recover-read", action="store_true",
                                  help="仅重取同一实例已签收的当前原包，Codex 用 task-refresh，Claude 用 task-read")
    codex = sub.add_parser("codex-role-preflight", parents=[common], help="领取前比对已观察到的 Codex 角色定义")
    codex.add_argument("--role", choices=sorted(ROLE_SKILLS), required=True)
    codex.add_argument("--definition", type=Path, required=True)
    sub.add_parser("recover", parents=[common], help="核对当前池登记，原 Codex PM 自动归还已签收且终态确证的执行名额")
    replay = sub.add_parser("claim-receipt", parents=[common], help="取回尚未绑定的原领取回执")
    _target_args(replay)
    reg = sub.add_parser("register", parents=[common], help="登记一份原图或 Light 单包；可用最新 SHA 显式扩员")
    reg.add_argument("--title", help="可选短标题，最多 120 字")
    reg.add_argument("--message", help="同时登记 PM 已明确处置的原生消息引用")
    reg.add_argument("--request-id", help="同一消息对应原件的具体请求")
    reg.add_argument("--task-id", help="同一消息对应原件的具体任务")
    mount = reg.add_mutually_exclusive_group()
    mount.add_argument("--preview-mount", action="store_true", help="原 PM 预览旧链接的当前目标保护，不授予设计权限")
    mount.add_argument("--confirm-mount", metavar="SHA256", help="按预览摘要和当前原生用户授权确认保护")
    archive = sub.add_parser("archive", parents=[common], help="解除已全部终结的原记录登记，保留原件")
    claim = sub.add_parser("claim", parents=[common], help="按查看到的具体任务与 SHA 领取")
    for cmd in (reg, archive, claim):
        cmd.add_argument("--record", required=True, help="权威原记录绝对路径")
        cmd.add_argument("--expect-sha256", required=cmd is archive, help="原件摘要，首次登记或领取可由池解析")
    claim.add_argument("--request-id", required=True)
    claim.add_argument("--task-id", required=True)
    claim.add_argument("--register", action="store_true", help="首次派发时先登记该权威原件，再按完整池领取")
    claim.add_argument("--title", help="首次登记或显式扩员时的可读标题，须与 --register 同用")
    preparation = claim.add_mutually_exclusive_group()
    preparation.add_argument("--prepare-only", action="store_true", help="仅准备本次领取，尚不发放原生创建参数")
    preparation.add_argument("--preparation-id", help="按原版本发放指定准备")
    cancel = sub.add_parser("cancel-preparation", parents=[common], help="取消尚未发放的指定准备")
    _target_args(cancel)
    cancel.add_argument("--expect-sha256", required=True)
    cancel.add_argument("--preparation-id", required=True)
    prepare = sub.add_parser("prepare-agent", aliases=["prepare-writer"], parents=[common],
                             help="按任务原件和完整准入准备 Codex 或 Claude Agent 首次原生派发")
    _target_args(prepare)
    prepare.add_argument("--expect-sha256", help="首次领取可由池解析；恢复时必须用原领取的 previous_sha256")
    prepare.add_argument("--register", action="store_true")
    prepare.add_argument("--title")
    retry = prepare.add_mutually_exclusive_group()
    retry.add_argument("--resume-unissued", action="store_true", help="仅凭原领取未发证明首次发出启动许可")
    retry.add_argument("--recover", action="store_true", help="恢复原领取，先查原生调用，禁止重复创建")
    prepare.add_argument("--role", required=True, choices=sorted({*ROLE_SKILLS, "default"}))
    prepare.add_argument("--selector", required=True, help="已核对的宿主调用身份")
    prepare.add_argument("--role-definition", type=Path, help="Codex 已观察到的具名角色定义的物理绝对路径")
    prepare.add_argument("--sources-sha256", required=True, help="当前实际加载插件的 sources.json SHA-256")
    prepare.add_argument("--native-access", required=True, choices=("available", "denied", "unavailable"))
    prepare.add_argument("--native-field", action="append", default=[], choices=("model", "reasoning_effort", "effort"))
    prepare.add_argument("--claude-version", help="已观察的 Claude Code 版本，用于映射配置的 effort")
    _capacity_args(prepare, required=True)
    view = sub.add_parser("view", aliases=["status"], parents=[common], help="读取当前原件，查看记录与任务")
    view.add_argument("--query", help="标题、目标、请求、任务 ID 或别名关键字")
    view.add_argument("--record", help="只显示所选记录中的任务")
    view.add_argument("--display", choices=("full", "concise"), default="full",
                      help="concise 返回模型观察并保存原格式回执")
    view.add_argument("--request-id", help="concise 所用回执目录对应的当前 PM 已登记请求")
    view.add_argument("--receipt", help="在现有请求临时目录保存原格式回执的绝对新文件路径")
    view.add_argument("--known-fingerprint", help="当前实例仍完整掌握的同范围上次观察 SHA-256")
    resume = sub.add_parser(
        "resume-view", parents=[common], help="只读恢复当前 PM 的任务与批次汇报状态",
        description="默认只读当前 PM 已登记的请求。用 --request-id 定向查询已退出请求的历史报告。"
                    "短视图 --display concise 可按同原件的 task_id 从 in_flight 补齐重复字段。",
        epilog="action_args 仅对应本次观察。逐项执行并按 recheck_args 重读后再选下一项，"
               "不可批量重放旧参数。提交须通过原件 SHA 的 CAS 复核并重新核实终态；"
               "核销还需补充影响审查、核对预览并明确确认。")
    resume.add_argument("--request-id", help="按确切 ID 查询，含退出登记后的历史报告；默认只查现行请求")
    resume.add_argument("--display", choices=("full", "concise"), default="full",
                        help="concise 省略同原件 QA Writer 与 in_flight 同任务完全相同的字段")
    resume.add_argument("--known-fingerprint", help="同范围上次完整恢复视图的 SHA-256")
    evidence = sub.add_parser("evidence-view", parents=[common],
                              help="只读核对请求的历次验证。指定运行摘要可定位持久日志和产物，不代表验收")
    evidence.add_argument("--request-id", required=True)
    evidence.add_argument("--task-id", help="只显示该任务的尝试")
    evidence.add_argument("--evidence-sha256", help="run-verification 返回的 evidence.sha256")
    diagnostics = sub.add_parser("recovery-diagnostics", parents=[common], help="只读诊断各 PM 已登记原件及占用边界")
    diagnostics.add_argument("--all-pms", action="store_true", help="同时读取项目其它 PM 的持久登记")
    intake = sub.add_parser("record-intake", parents=[common], help="登记 PM 已明确处置的原生消息引用")
    _target_args(intake)
    intake.add_argument("--expect-sha256", required=True)
    intake.add_argument("--message", required=True, help="PM 核对的原生消息引用，不以消息正文推断授权")
    intake.add_argument("--disposition", required=True, choices=("register", "revise", "status"))
    release = sub.add_parser("release", parents=[common], help="保留创建结果未知的占用，或按 AGY 原回执核销未创建的领取。Codex 和 Claude 的未创建核销须走 host-event creation")
    release.add_argument("--receipt", type=Path, required=True)
    release.add_argument("--outcome", choices=["definitely_not_created", "unknown"], required=True)
    bind = sub.add_parser("bind", parents=[common], help="读回已绑定身份，或按 AGY 原回执和创建证据绑定")
    bind.add_argument("--receipt", type=Path, required=True)
    bind.add_argument("--host", choices=HOSTS, required=True)
    bind.add_argument("--agent-id", required=True)
    handoff = sub.add_parser("handoff", parents=[common], help="从当前 AGY 原件生成初次派发 Prompt")
    handoff.add_argument("--receipt", type=Path, required=True)
    native = sub.add_parser("agy-dispatch", parents=[common], help="绑定上一项真实 AGY 回执或领取下一项并返回完整 Prompt")
    native.add_argument("--record", required=True, help="同一权威原件的登记路径")
    native.add_argument("--request-id", required=True)
    native.add_argument("--bind-task-id", help="已获原生创建回执的上一项")
    native.add_argument("--agent-id", help="该回执返回的子会话 UUID")
    native.add_argument("--task-id", help="这次需要领取的具体任务")
    native.add_argument("--expect-sha256", help="本次领取所依据的原件 SHA，包括本次绑定前的版本")
    native.add_argument("--register", action="store_true", help="首次领取前登记指定原件")
    native.add_argument("--title", help="首次登记的可读标题")
    finish = sub.add_parser("complete-writer", parents=[common], help="登记 PM 已核定的 AGY Writer 验证结果")
    for field in ("record", "expect-sha256", "request-id", "task-id", "agent-id", "source", "evidence"):
        finish.add_argument("--" + field, required=True)
    finish.add_argument("--revision", type=int)
    finish.add_argument("--verification-exit-code", required=True, type=int)
    writer_qa = sub.add_parser("writer-to-qa", parents=[common], help="核对原生 Writer 交付并推进当前 QA 就绪")
    _result_args(writer_qa, WRITER_EVIDENCE, capacity=True)
    history = writer_qa.add_mutually_exclusive_group()
    history.add_argument("--preview-history", action="store_true", help="预览本次完整历史差异，每次只预览一位 Writer")
    history.add_argument("--apply-history", action="store_true", help="原生用户确认后复核原预览，仍需独立 QA")
    settle_qa = sub.add_parser("settle-qa-result", parents=[common], help="Publish the current native Review result")
    _result_args(settle_qa, ("task-pack", "handoff"))
    _settlement_args(sub.add_parser(
        "settle-result", parents=[common], help="Preview or confirm one registered read_only/evidence result",
        description="Start with the request and task IDs. Read-only until the original PM verifies actual native "
                    "completion, current accepted pack and result, then passes the preview's submit_args unchanged. "
                    "Use writer-to-qa or settle-qa-result for implementation and independent QA."))
    event = sub.add_parser("host-event", help="Observe or recover one current native creation, Writer or QA result")
    event_common = argparse.ArgumentParser(add_help=False, parents=[common])
    event_common.add_argument("--known-fingerprint", help="last complete observation of this exact decision")
    event_sub = event.add_subparsers(dest="event", required=True)
    creation = event_sub.add_parser("creation", parents=[event_common], description=(
        "Codex/Claude binding with the original native log and call ID (Codex can infer it from --agent-id): "
        "exit 0 only for the current child's "
        "first Codex delivery command or Claude grant on stdout. On stderr, exit 3 to recheck the same call or 2 to stop and "
        "inspect next_action. Preparation, read-only status, release and terminal review remain separate."))
    _target_args(creation)
    creation.add_argument("--claim-sha256", required=True, help="original claim previous_sha256")
    creation.add_argument("--native-parent-log", type=Path, help="original parent log; optional for prepared --agent-id with a unique PM log")
    creation.add_argument("--native-call-id", help="actual call ID; optional with prepared child --agent-id and automatic PM log lookup or Codex --agent-id")
    creation_outcome = creation.add_mutually_exclusive_group()
    creation_outcome.add_argument("--agent-id", help="also check the actual returned child ID against this value")
    creation_outcome.add_argument("--definitely-not-created", action="store_true",
                                  help="the original native call definitively created no child")
    creation_outcome.add_argument("--recover-invalid-startup", action="store_true",
                                  help="recover an unbound Codex startup with verified terminal evidence and the original claim")
    creation_outcome.add_argument("--settle-terminal-startup", type=Path, metavar="IMPACT_REVIEW",
                                  help="preview a manual terminal withdrawal after reviewing the exact child log")
    creation.add_argument("--impact-sha256", help="SHA256 of the original PM's impact review")
    creation.add_argument("--confirm-terminal-sha256", help="exact digest returned by the manual settlement preview")
    creation.add_argument("--expect-sha256", help="exact current original CAS for invalid startup disposition")
    _capacity_args(creation)
    _result_args(event_sub.add_parser("writer", parents=[event_common]), WRITER_EVIDENCE, capacity=True)
    _result_args(event_sub.add_parser("qa", parents=[event_common]), ("task-pack", "handoff"))
    closeout = sub.add_parser("closeout", parents=[common], help="只读核对本请求的验收、保全及精确可回收实例")
    closeout.add_argument("--request-id", required=True)
    closeout.add_argument("--preservation", type=Path)
    finish_closeout = sub.add_parser("finish-closeout", parents=[common], help="按原件 SHA 登记终态观察并尝试回收已收口请求的临时文件")
    for field in ("request-id", "task-id", "record", "expect-sha256", "evidence"):
        finish_closeout.add_argument("--" + field, required=True)
    report_view = sub.add_parser("batch-reports", parents=[common], help="恢复本请求的已存批次和可汇报结果")
    prepare_report = sub.add_parser("prepare-batch-report", parents=[common], help="按当前任务原件冻结一批待汇报结果")
    attempt_report = sub.add_parser("record-batch-attempt", parents=[common], help="记录已尝试汇报且送达仍未核定")
    advance_report = sub.add_parser("batch-report", parents=[common], help="按明确范围一次准备批次，或只读恢复既有版本")
    for cmd in (report_view, prepare_report, attempt_report, advance_report):
        cmd.add_argument("--request-id", required=True)
    prepare_report.add_argument("--members", required=True, type=Path,
                                help="已核对的任务数组，每项包含 record、task_id、sha256")
    attempt_report.add_argument("--report-id", required=True)
    report_selection = advance_report.add_mutually_exclusive_group()
    report_selection.add_argument("--report-id", help="只读恢复此已存批次版本")
    report_selection.add_argument("--members", type=Path, help="显式成员 JSON 数组，含 record、task_id、sha256")
    report_selection.add_argument("--select", choices=("all-current", "settled"), help="明确授权采用的成员选择规则")
    advance_report.add_argument("--settlement", type=Path, help="--select settled 所用的 settle-qa-result 回执")
    advance_report.add_argument("--known-fingerprint", help="本实例掌握的同范围观察 SHA-256")
    supplement = sub.add_parser("supplement-qa-standards", parents=[common], help="按同一独立 FAIL 补录原 Reviewer 的漏派条款")
    for field in ("request-id", "task-id", "record", "expect-sha256", "evidence"):
        supplement.add_argument("--" + field, required=True)
    projection = sub.add_parser("preflight-qa-projection", parents=[common],
                                help="只读核对 Full 单树已冻结主题的拟写后像，返回原登记参数")
    for field in ("request-id", "task-id", "record", "expect-sha256"):
        projection.add_argument("--" + field, required=True)
    projection.add_argument("--document", required=True, help="已冻结主题的项目相对路径")
    projection.add_argument("--reviewed", required=True, help="留存受审原文的绝对路径")
    projection.add_argument("--expect-document-sha256", required=True, help="当前文档与受审原文的字节 SHA256")
    projection.add_argument("--after-image", required=True, help="拟写入完整 Markdown 后像的绝对路径")
    projection.add_argument("--after-image-sha256", required=True, help="确认采用的后像字节 SHA256")
    arm = sub.add_parser("arm-claude-observation", parents=[common], help="绑定本请求的一次窄原生观察")
    observed = sub.add_parser("claude-observation", parents=[common], help="发布当前同一批次的最小原生证据")
    notice = sub.add_parser("record-claude-notification", parents=[common], help="登记实际 SDK 后台完成通知")
    notice.add_argument("--evidence", required=True)
    notice.add_argument("--evidence-sha256", required=True)
    for cmd in (arm, observed, notice):
        for field in ("request-id", "task-id", "record"):
            cmd.add_argument("--" + field, required=True)
    arm.add_argument("--expect-sha256", required=True)
    for cmd in (view, claim, release, native):
        _capacity_args(cmd, required=cmd in (claim, release))
    args = parser.parse_args(argv)
    root = None
    try:
        root = _project_directory(args.root)
        if args.command in {"register", "claim", "prepare-agent", "prepare-writer"} and args.expect_sha256 is None:
            if any(getattr(args, key, None) is not None and getattr(args, key) is not False
                   for key in ("recover", "resume_unissued", "preparation_id")):
                raise TaskGraphError("recovery or prepared claim requires the original --expect-sha256")
            args.expect_sha256 = task_pool.current_sha(root, args.pm_id, args.record, args.request_id, args.task_id)
        if args.command in {"inspect", "takeover", "abandon"}:
            result = pool_control.maintain(root, args, installed=packaged_host())
        elif args.command in {"project-recovery", "inspect-recovery"}:
            if args.mode in ("release", "release-continue"):
                from lib.harness.dispatch import project_release
                result = project_release.run(root, args, packaged_host())
            else:
                if getattr(args, "all_project", False):
                    raise TaskGraphError("--all-project requires release or release-continue")
                from lib.harness.dispatch import project_recovery
                result = project_recovery.run(root, args, packaged_host())
        elif args.command == "settle-undelivered":
            installed = packaged_host()
            result = delivery_recovery.settle(root, args, installed=installed)
        elif args.command in {"release-execution", "resume-execution"}:
            result = execution_slots.change(root, args.pm_id, _target(args), args.expect_sha256,
                                            installed=packaged_host(), capacity=_capacity(args),
                                            expected_turn=getattr(args, "expect_turn_id", None),
                                            execution_sha=getattr(args, "execution_sha256", None))
        elif args.command in {"task-read", "task-refresh"}:
            installed = packaged_host()
            deliver = task_delivery.read_task if args.command == "task-read" else task_delivery.refresh
            result = deliver(root, args.pm_id, args.agent_id, args.request_id, args.task_id,
                             None if installed == "codex" else sys.stdin.readline(128).strip(), installed=installed,
                             recover_read=args.recover_read)
        elif args.command == "task-ack":
            installed = packaged_host()
            result = task_delivery.acknowledge(root, args.pm_id, args.agent_id, args.request_id, args.task_id,
                                              None if installed == "codex" else sys.stdin.readline(128).strip(),
                                              args.revision, args.ack_source, installed=installed)
        elif args.command == "codex-role-preflight":
            from lib.harness.dispatch.host_events import codex_role_preflight

            result = codex_role_preflight(root, args.pm_id, args.role, args.definition)
            if result["status"] == "blocked":
                print(json.dumps(result, ensure_ascii=False, sort_keys=True), file=sys.stderr)
                return 2
        elif args.command in {"prepare-agent", "prepare-writer"}:
            from lib.harness.dispatch.host_events import prepare_agent

            result = prepare_agent(root, args.pm_id, _target(args), args.expect_sha256, _capacity(args),
                             role=args.role, selector=args.selector, definition=args.role_definition,
                             source_sha=args.sources_sha256, access=args.native_access, native_fields=args.native_field,
                             claude_version=args.claude_version, register=args.register, title=args.title,
                             recover=args.recover, resume_unissued=args.resume_unissued)
            if result["status"] == "blocked":
                print(json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":")), file=sys.stderr)
                return 2
        elif args.command in ("view", "status"):
            result = _pool_view(root, args)
        elif args.command == "resume-view":
            result = task_pool.resume_view(root, args.pm_id, request_id=args.request_id,
                                           known_fingerprint=args.known_fingerprint, installed=packaged_host(),
                                           concise=args.display == "concise")
        elif args.command == "evidence-view":
            from lib.harness.qa import evidence_store

            result = evidence_store.view(root, args.pm_id, args.request_id, task_id=args.task_id,
                                         sha=args.evidence_sha256, installed=packaged_host())
        elif args.command == "recovery-diagnostics":
            result = task_pool.recovery_diagnostics(root, None if args.all_pms else args.pm_id)
        elif args.command == "record-intake":
            result = task_pool.record_intake(root, args.pm_id, _target(args), args.expect_sha256,
                                             message=args.message, disposition=args.disposition)
        elif args.command == "recover":
            result = task_pool.recover(root, args.pm_id, installed=packaged_host())
        elif args.command == "claim-receipt":
            result = task_pool.claim_receipt(root, args.pm_id, _target(args))
        elif args.command == "register":
            intake = (args.message, args.request_id, args.task_id)
            if any(value is not None for value in intake) and not all(value is not None for value in intake):
                raise TaskGraphError("register message requires --message, --request-id and --task-id together")
            result = task_pool.register(root, args.pm_id, args.record, args.expect_sha256, args.title,
                                        preview_mount=args.preview_mount, confirm_mount=args.confirm_mount,
                                        message=args.message, intake_target=_target(args) if args.message is not None else None)
        elif args.command == "archive":
            result = task_pool.archive(root, args.pm_id, args.record, args.expect_sha256)
        elif args.command == "cancel-preparation":
            result = task_pool.cancel_preparation(root, args.pm_id, _target(args), args.expect_sha256, args.preparation_id)
        elif args.command == "claim":
            policy = dispatch_policy(args.pm_id)
            target = {"record": args.record, "request_id": args.request_id, "task_id": args.task_id}
            if args.title is not None and not args.register:
                raise TaskGraphError("--title on claim requires --register")
            if args.register:
                # 先以同一 SHA 验证登记对象。两步之间若原件、门禁或全池占用变化，
                # operate 会重读全部登记项并拒绝过期领取；已登记的委托仍能恢复。
                task_pool.register(root, args.pm_id, args.record, args.expect_sha256, args.title,
                                   dispatch_target=target, policy=policy)
            result = task_pool.operate(root, args.pm_id, "claim", _capacity(args), target=target,
                                       expected=args.expect_sha256, policy=policy, prepare_only=args.prepare_only,
                                       preparation_id=args.preparation_id)
        elif args.command == "writer-to-qa":
            from lib.harness.dispatch.writer_to_qa import advance

            result = advance(root, args.pm_id, _target(args), args.expect_sha256,
                             **_result_evidence(args, WRITER_EVIDENCE), capacity=_capacity(args),
                             preview_history=args.preview_history, apply_history=args.apply_history,
                             installed=packaged_host())
        elif args.command == "settle-result":
            from lib.harness.settlement.result_entry import settle, reviewed_arguments

            if args.accept_preview:
                if (any(value is not None for value in (args.expect_sha256, args.confirm_sha256, args.export_receipt,
                        args.record, args.agent_id, args.task_pack, args.task_pack_sha256, args.completion))
                        or args.result or args.check or args.retire):
                    raise TaskGraphError("--accept-preview takes only project, PM, request and task IDs")
                reviewed_arguments(args, sys.stdin.read(4 * 1024 * 1024 + 1))
            result = settle(root, args.pm_id, args.request_id, args.task_id, record=args.record,
                            agent_id=args.agent_id, expected=args.expect_sha256, receipt=args.export_receipt,
                            task_pack=args.task_pack, pack_sha=args.task_pack_sha256, completion=args.completion,
                            results=args.result, checks=args.check, retire=args.retire,
                            confirm=args.confirm_sha256, installed=packaged_host(), reviewed=getattr(args, "reviewed", None))
            if result["status"] == "blocked":
                print(json.dumps(result, ensure_ascii=False, separators=(",", ":")), file=sys.stderr)
                return 2
        elif args.command == "settle-qa-result":
            from lib.harness.dispatch.qa_settlement import settle

            result = settle(root, args.pm_id, _target(args), args.expect_sha256,
                            **_result_evidence(args, QA_EVIDENCE), installed=packaged_host())
        elif args.command == "host-event":
            from lib.harness.dispatch.host_events import binding_attempt, observe

            if args.event == "creation":
                options = dict(claim_sha256=args.claim_sha256, agent_id=args.agent_id,
                               definitely_not_created=args.definitely_not_created, capacity=_capacity(args),
                               policy=dispatch_policy(args.pm_id), native_parent_log=args.native_parent_log,
                               native_call_id=args.native_call_id)
                if args.recover_invalid_startup or args.expect_sha256 is not None:
                    options.update(recover_invalid_startup=args.recover_invalid_startup, expected=args.expect_sha256)
                if args.settle_terminal_startup is not None or args.impact_sha256 is not None or args.confirm_terminal_sha256 is not None:
                    options.update(impact=args.settle_terminal_startup, impact_sha=args.impact_sha256,
                                   confirm=args.confirm_terminal_sha256)
            else:
                fields = WRITER_EVIDENCE if args.event == "writer" else QA_EVIDENCE
                options = {"expected": args.expect_sha256, **_result_evidence(args, fields)}
                if args.event == "writer":
                    options["capacity"] = _capacity(args)
            installed = packaged_host()
            result = observe(root, args.pm_id, _target(args), args.event, **options,
                             known_fingerprint=args.known_fingerprint, installed=installed)
            if binding_attempt(args.pm_id, args.event, options):
                result = task_delivery.issue_bound(root, args.pm_id, result, installed=installed)
                # bound 只说明持久绑定存在。首签已发、签发失败或仍待原生证据时，均不能让
                # shell 成功链继续。已证明未创建需走显式释放，不能作为原调用等待来重试。
                grant = "delivery_command" if installed == "codex" else "delivery_credential"
                if result["status"] != "bound" or not result.get(grant):
                    retryable = result["next_action"] in {"verify_original_native_call", "retry_host_event"}
                    print(json.dumps({**result, "retryable": retryable}, ensure_ascii=False,
                                     sort_keys=True, separators=(",", ":")), file=sys.stderr)
                    return 3 if retryable else 2
        elif args.command in {"handoff", "complete-writer", "agy-dispatch"}:
            if packaged_host() != "antigravity":
                raise TaskGraphError("this operation requires the Antigravity plugin package")
            from lib.hosts import antigravity_pool

            if args.command == "agy-dispatch":
                result = antigravity_pool.advance(
                    root, args.pm_id, args.record, args.request_id, bind_task_id=args.bind_task_id,
                    agent_id=args.agent_id, task_id=args.task_id, expected=args.expect_sha256,
                    capacity=_capacity(args), register=args.register, title=args.title,
                )
                if "error" in result:
                    print(json.dumps(result, ensure_ascii=False, sort_keys=True), file=sys.stderr)
                    return 2
            elif args.command == "handoff":
                receipt = records.decode(records.read_record(args.receipt))
                result = antigravity_pool.handoff(root, args.pm_id, receipt)
            else:
                target = {"record": args.record, "request_id": args.request_id, "task_id": args.task_id}
                result = antigravity_pool.complete_writer(
                    root, args.pm_id, target, args.expect_sha256, args.agent_id, revision=args.revision,
                    verification_exit_code=args.verification_exit_code, source=args.source, evidence=args.evidence,
                )
        elif args.command in {"closeout", "finish-closeout"}:
            host = packaged_host()
            if args.command == "closeout":
                result = task_pool.closeout(root, args.pm_id, args.request_id, args.preservation, installed=host)
            else:
                target = {"record": args.record, "request_id": args.request_id, "task_id": args.task_id}
                result = task_pool.finish_closeout(root, args.pm_id, target, args.expect_sha256,
                                                   Path(args.evidence), installed=host, handoff=handoff_policy(host))
        elif args.command in {"batch-report", "batch-reports", "prepare-batch-report", "record-batch-attempt"}:
            host = packaged_host()
            if args.command == "batch-report":
                if (args.settlement is not None) != (args.select == "settled"):
                    raise TaskGraphError("--settlement and --select settled must be supplied together")
                targets = records.decode(records.read_record(args.members)) if args.members else None
                settlement = records.decode(records.read_record(args.settlement)) if args.settlement else None
                if (args.members is not None and targets is None
                        or args.settlement is not None and settlement is None):
                    raise TaskGraphError("batch selection input must contain its member list or settlement")
                try:
                    result = task_pool.advance_batch_report(
                        root, args.pm_id, args.request_id, report_id=args.report_id, targets=targets,
                        selection=args.select, settlement=settlement, known_fingerprint=args.known_fingerprint,
                        installed=host)
                except BlockingIOError:
                    result = {"request_id": args.request_id, "status": "blocked", "reason": "batch_scope_busy",
                              "next_action": "retry_batch_observation"}
            elif args.command == "batch-reports":
                result = task_pool.batch_reports(root, args.pm_id, args.request_id, installed=host)
            elif args.command == "prepare-batch-report":
                targets = records.decode(records.read_record(args.members))
                result = task_pool.prepare_batch_report(root, args.pm_id, args.request_id, targets, installed=host)
            else:
                result = task_pool.record_batch_attempt(root, args.pm_id, args.request_id, args.report_id, installed=host)
        elif args.command in {"arm-claude-observation", "claude-observation", "record-claude-notification"}:
            if packaged_host() != "claude":
                raise TaskGraphError("Claude observations require the current native Claude plugin")
            target = {"record": args.record, "request_id": args.request_id, "task_id": args.task_id}
            if args.command == "arm-claude-observation":
                result = task_pool.arm_claude_observation(root, args.pm_id, target, args.expect_sha256)
            elif args.command == "record-claude-notification":
                reference = {"path": args.evidence, "sha256": args.evidence_sha256}
                result = task_pool.record_claude_notification(root, args.pm_id, target, reference)
            else:
                result = task_pool.claude_observation(root, args.pm_id, target)
        elif args.command == "supplement-qa-standards":
            target = {"record": args.record, "request_id": args.request_id, "task_id": args.task_id}
            result = task_pool.supplement_qa_standards(root, args.pm_id, target, args.expect_sha256,
                                                     Path(args.evidence), installed=packaged_host())
        elif args.command == "preflight-qa-projection":
            target = {"record": args.record, "request_id": args.request_id, "task_id": args.task_id}
            reviewed = {"path": args.reviewed, "sha256": args.expect_document_sha256}
            after_image = {"path": args.after_image, "sha256": args.after_image_sha256}
            result = task_pool.preflight_qa_projection(root, args.pm_id, target, args.expect_sha256,
                                                       args.document, reviewed, after_image,
                                                       installed=packaged_host())
        elif args.command == "bind":
            receipt = records.decode(records.read_record(args.receipt))
            result = task_pool.bind(root, args.pm_id, receipt, {"host": args.host, "agent_id": args.agent_id},
                                    policy=dispatch_policy(args.pm_id, reference_host=args.host))
            result = task_delivery.issue_bound(root, args.pm_id, result, installed=packaged_host())
        else:
            receipt = records.decode(records.read_record(args.receipt))
            result = task_pool.operate(root, args.pm_id, "release", _capacity(args), receipt=receipt,
                                       outcome=args.outcome, policy=dispatch_policy(args.pm_id))
    except AdmissionDenied as exc:
        print(json.dumps({"error": str(exc), **exc.details}, ensure_ascii=False), file=sys.stderr)
        return 2
    except task_delivery.DeliveryError as exc:
        print(json.dumps(exc.diagnostic(), ensure_ascii=False), file=sys.stderr)
        return 2
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(json.dumps({"error": str(exc), **_pool_permission_error(root, exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    compact_success = (args.command in ("resume-view", "evidence-view", "host-event", "prepare-agent", "prepare-writer", "settle-result",
                                        "task-read", "task-refresh") or
                       (args.command in ("view", "status") and args.display == "concise"
                        and result["status"] in ("observed", "unchanged")))
    separators = (",", ":") if compact_success else None
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, separators=separators))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
