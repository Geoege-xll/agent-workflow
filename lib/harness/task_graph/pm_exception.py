"""原 PM 的局部工作许可。只操作原任务，不签发原生绑定、开发自查或 QA 结果。"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import json
import os
from pathlib import Path
import re

from lib.delivery import writer_native_receipts as native
from lib.delivery.codex_rollout import read_record
from lib.harness.dispatch import admission_cli as dispatch, host_events, resource_ledger, task_pool
from lib.harness.dispatch.admission import select_candidates, validate_capacity
from lib.harness.dispatch.native_evidence import _stamp
from lib.harness.task_graph import records, task_intent
from lib.harness.task_graph.fields import safe_relative_path, string_list
from lib.harness.task_graph.model import TaskGraphError
from lib.hosts.factory import packaged_host
from lib.runtime.safe_text import open_file


def _paths(task, values):
    paths = string_list(values, "PM paths")
    if (not paths or len(set(paths)) != len(paths)
            or any(safe_relative_path(item, "PM path") != item or item not in task["owned_paths"]
                   for item in paths)):
        raise TaskGraphError("PM paths must name exact distinct Writer files")
    return sorted(paths)


def validate_record(task, history):
    """校验原件形状。持久记录本身不签发许可，只有 execute 的成功发布才允许接手。"""
    if task["task_type"] != "writer" or task.get("native_creation_host") != "codex":
        raise TaskGraphError("PM execution requires the original Codex Writer")
    if "pm_return_sha256" in task:
        dispatch._sha(task["pm_return_sha256"])
    if "pm_exception" not in task:
        return
    proof = dispatch._object(task["pm_exception"], {"pm_id", "request_id", "task_id", "revision",
        "paths", "released_claim_sha256", "scope_sha256", "user_event_sha256"}, "PM execution")
    dispatch._sha(proof["scope_sha256"])
    dispatch._sha(proof["user_event_sha256"])
    if (task["state"] != "RUNNING" or task.get("agent_ref") or task.get("agent_retired")
            or not isinstance(proof["pm_id"], str) or not re.fullmatch("codex:" + native.CODEX_THREAD_ID, proof["pm_id"])
            or (task["request_id"], task["id"]) != (proof["request_id"], proof["task_id"])
            or type(proof["revision"]) is not int or proof["revision"] != task.get("task_revision", 0)
            or not history or proof["released_claim_sha256"] != history[-1]["claim_sha256"]
            or proof["paths"] != _paths(task, proof["paths"])):
        raise TaskGraphError("PM execution must match the recovered Writer, revision and paths")


def _current_owner(pm_id):
    host, _, owner = pm_id.partition(":")
    if (host != "codex" or not re.fullmatch(native.CODEX_THREAD_ID, owner)
            or packaged_host() != "codex" or os.environ.get("CODEX_THREAD_ID") != owner):
        raise TaskGraphError("PM execution requires the current native Codex PM thread")
    return owner


def _segment_events(root, owner, path, expected, terminal_sha, original):
    """同一物理段内以行序核对终态及最后一条用户消息，不保留消息正文。"""
    with open_file(path) as stream:
        if stream is None:
            raise TaskGraphError("missing original PM rollout")
        start = os.fstat(stream.fileno())
        stamp = _stamp(start)
        if not 0 < start.st_size <= native.MAX_ROLLOUT:
            raise TaskGraphError("unsafe or oversized original PM rollout")
        latest, terminal = None, None
        while stream.tell() < start.st_size:
            first = stream.tell() == 0
            item = read_record(stream, start.st_size - stream.tell(), source="PM")
            if item is None:
                raise TaskGraphError("incomplete original PM rollout")
            row = item.row
            if first:
                meta = native.codex_session_metadata(row, owner, root)
                if (not meta or meta.get("session_id", owner) != owner
                        or isinstance(meta.get("source"), dict) and "subagent" in meta["source"]):
                    raise TaskGraphError("wrong PM session or project")
            elif row.get("type") == "session_meta":
                raise TaskGraphError("ambiguous original PM session")
            payload = row.get("payload")
            if item.sha256 == terminal_sha:
                if not original or terminal is not None:
                    raise TaskGraphError("ambiguous original PM recovery evidence")
                terminal = row
                latest = None
            if row.get("type") == "event_msg" and isinstance(payload, dict) and payload.get("type") == "user_message":
                latest = (row.get("timestamp"), item.sha256 if payload.get("message") == expected else None)
        if original and terminal is None:
            raise TaskGraphError("missing original PM recovery evidence")
        return stamp, latest, terminal.get("timestamp") if terminal else None


def _native_time(value):
    try:
        moment = datetime.fromisoformat(value)
        if moment.utcoffset() is None:
            raise ValueError("missing timezone")
        return moment
    except (TypeError, ValueError, OverflowError) as exc:
        raise TaskGraphError("cannot order PM messages across segments without native timestamps") from exc


def _user_event(root, owner, path, expected, recovery):
    # --source 固定原核销段。同一 PM 恢复后可能在另一个分段撤回决定，不能按
    # 文件名、UUID 或文件时间推断顺序，也不能只搜索恰好与批准文本相符的消息。
    if native.codex_rollout_thread(path) != owner or str(path) != recovery["creation"]["path"]:
        raise TaskGraphError("expected the original PM rollout")
    stamps, messages = {}, {}
    recovered_at = None
    for segment in host_events._codex_parent_rollouts(owner, path):
        stamps[segment], latest, terminal = _segment_events(
            root, owner, segment, expected, recovery["terminal"]["inventory_result_sha256"], segment == path)
        if segment == path:
            recovered_at = terminal
        if latest is not None:
            messages[segment] = latest

    # 单段继续按行序判定。跨段仅在有唯一最新消息且可证明其位于核销后时放行。
    if messages.keys() == {path}:
        approval = messages[path][1]
    elif messages:
        times = {segment: _native_time(event[0]) for segment, event in messages.items()}
        last = max(times, key=times.get)
        if (list(times.values()).count(times[last]) != 1
                or last != path and times[last] <= _native_time(recovered_at)):
            raise TaskGraphError("cannot establish the latest PM decision after recovery")
        approval = messages[last][1]
    else:
        approval = None
    if not approval:
        raise TaskGraphError("requires the current explicit user approval for this PM scope")

    def recheck():
        current = host_events._codex_parent_rollouts(owner, path)
        if current != list(stamps) or any(_stamp(segment.lstat()) != stamps[segment] for segment in current):
            raise TaskGraphError("original PM rollouts changed during admission")

    return approval, recheck


def _unavailable_role(root, pm_id, role):
    definition = host_events._codex_user_role_directory() / f"{role}.toml"
    result = host_events.codex_role_preflight(root, pm_id, role, definition)
    if result.get("status") != "blocked" or result.get("reason") != "codex_role_definition_mismatch":
        raise TaskGraphError("no confirmed dispatch failure: use regular Writer recovery")
    return result


def _scope(root, index, data, target, snap, task, paths, pm_id):
    # 只支持已由宿主核销的无交付启动异常。原件的当前 SHA 必须仍是核销产物，
    # 修订、普通重派、归还或跨请求复制都会失效。历史文本不能替代私有原证据。
    if (task["task_type"] != "writer" or task["role"] == "default" or task.get("native_creation_host") != "codex"
            or task["state"] not in task_intent.PENDING or task.get("agent_ref") or task.get("agent_retired")
            or task["id"] in data["records"][target["record"]].get("preparations", {})):
        raise TaskGraphError("only an unoccupied named Codex Writer may request PM execution")
    claim = task_pool._original_claim(data["records"], target, None, action="review PM exception")
    archived = task_pool.startup_recovery_readback(index, claim, task)
    if (not archived or claim["previous_sha256"] != task.get("claim_basis_sha256")
            or archived["release"]["sha256"] != snap.descriptor["sha256"]
            or archived["release"]["state"] != task["state"] or "impact_review" in archived["evidence"]):
        raise TaskGraphError("PM execution requires the current verified startup recovery")
    evidence = archived["evidence"]
    if (not isinstance(evidence.get("creation"), dict) or not isinstance(evidence["creation"].get("path"), str)
            or not isinstance(evidence.get("terminal"), dict) or not isinstance(evidence.get("child"), dict)):
        raise TaskGraphError("missing original startup or terminal evidence")
    dispatch._sha(evidence["terminal"].get("inventory_result_sha256"))
    execution = Path(snap.descriptor["execution_roots"][task["id"]])
    if any((execution / path).is_dir() for path in paths):
        raise TaskGraphError("PM execution requires files, not directory ownership")
    if execution != root:
        host_events.check_codex_project_role(execution, task["role"])
    preflight = _unavailable_role(root, pm_id, task["role"])
    scope = {"pm_id": pm_id, "request_id": task["request_id"], "task_id": task["id"],
             "revision": task.get("task_revision", 0), "paths": paths,
             "released_claim_sha256": claim["previous_sha256"]}
    scope["scope_sha256"] = task_pool.startup_evidence_sha([str(root), target, snap.descriptor, preflight, scope])
    message = "授权 PM 仅接手本次任务，不含验收 " + json.dumps(
        {key: scope[key] for key in ("request_id", "task_id", "revision", "paths", "scope_sha256")},
        ensure_ascii=False, separators=(",", ":"))
    return scope, message, evidence


def execute(args):
    """以已登记原件为唯一写入目标。无 source 只预览，归还后必须正常派发并独立验收。"""
    from lib.harness.task_graph.cli import _execute

    start = args.command == "pm-takeover"
    if (not all((args.root, args.input, args.pm_id, args.request_id, args.task_id, args.expect_sha256))
            or any((args.output, args.select, args.all, args.host, args.observed_state))
            or start != bool(args.patch) or not start and args.source):
        raise TaskGraphError("PM execution requires root, original, PM, request, task, SHA and only on takeover a patch")
    owner = _current_owner(args.pm_id)
    root = dispatch._project_directory(str(args.root))
    target = {"record": str(args.input), "request_id": args.request_id, "task_id": args.task_id}
    if start:
        patch = dispatch._object(records.decode(records.read_record(Path(args.patch))), {"paths", "capacity"}, "PM patch")
        validate_capacity(patch["capacity"])
    with task_pool._index(root, args.pm_id, create=False) as (index, data), dispatch._project_lock(root):
        entry = task_pool._require_entry(data["records"], target["record"])
        snap = task_pool._snapshot(root, target["record"], args.expect_sha256)
        task_pool._check_binding(entry, snap)
        resource_ledger.require_owner(root, data["pm"], snap)
        task = task_pool._selected_task(snap, target)
        updated = deepcopy(snap.source)
        changed = next(row for row in dispatch.authoritative_tasks(updated) if row["id"] == task["id"])
        if start:
            paths = _paths(task, patch["paths"])
            scope, message, recovery = _scope(root, index, data, target, snap, task, paths, args.pm_id)
            # 与普通派发共享原件清单、物理路径、语义锁、依赖和确认规则。不给 PM
            # 生成原生实例或旧领取回执，临时基线也不能拿去绑定原来失败的创建。
            entries = resource_ledger.for_admission(root, data, target)
            snapshots, errors = task_pool._read_pool(root, entries)
            if errors:
                raise TaskGraphError("cannot verify registered occupancy for PM execution")
            manifest = task_pool._manifest(root, snapshots, patch["capacity"])
            _, views, _ = dispatch._load(manifest)
            if target not in select_candidates(views, patch["capacity"])["candidates"]:
                raise TaskGraphError("PM execution blocked by admission, dependencies, approvals or occupancy")
            task_pool._foreign_conflicts(root, data["pm"], task, snap)
            task_intent.validate_writer_handoff(task)
            if args.source is None:
                dispatch._recheck(views)
                return {"status": "approval_required", "user_message": message, "authorized": False}
            scope["user_event_sha256"], recheck = _user_event(root, owner, args.source, message, recovery)
            # 在读取全部原件与用户消息后再核对一次当前宿主，已能正常重派则不能执行旧决定。
            if _scope(root, index, data, target, snap, task, paths, args.pm_id)[1] != message:
                raise TaskGraphError("PM execution scope changed during admission")
            dispatch._recheck(views)
            changed.update(state="RUNNING", pm_exception=scope, claim_basis_sha256=args.expect_sha256)
        else:
            proof = changed.pop("pm_exception", None)
            if not proof or proof["pm_id"] != args.pm_id:
                raise TaskGraphError("no active PM execution for this original owner")
            # 不恢复旧原件字节。保留本次归还摘要使旧 SHA、旧用户授权均不可重放。
            changed.update(state=task["claim_prior_state"], claim_basis_sha256=proof["released_claim_sha256"],
                           pm_return_sha256=args.expect_sha256)
        if "tasks" in updated:
            records._update_active_locks(snap.source, updated)
        _execute("validate", updated, root=root, record_path=args.input)
        body = (json.dumps(updated, ensure_ascii=False, indent=2) + "\n").encode()
        records.publish(args.input, body, args.expect_sha256, root=root, task_update={"pm_execution": args.command},
                        recheck_pm_approval=recheck if start else None)
        return {"status": "pm_active" if start else "returned", "target": target, "sha256": records.digest(body),
                "authorized": start, "paths": paths if start else [], "qa_accepted": False,
                "execution_root": snap.descriptor["execution_roots"][task["id"]]}
