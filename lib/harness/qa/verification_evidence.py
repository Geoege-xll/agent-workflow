"""Run one approved check and retain its original evidence in the private request store."""

from contextlib import contextmanager, nullcontext
from copy import deepcopy
from datetime import datetime, timezone
import math
import os
from pathlib import Path
import platform
import signal
import subprocess
from threading import current_thread, main_thread
import time
from uuid import uuid4

from lib.delivery.worktree_cli import git, local_objects_only
from lib.harness.dispatch import legacy_index, qa_settlement, historical_evidence, writer_to_qa
from lib.harness.dispatch.continuation import active
from lib.harness.dispatch.private_storage import node_identity
from lib.harness.qa import evidence_store, foundation
from lib.harness.qa.verification_inputs import VerificationCheckError, _scope_path, command_fingerprints
from lib.harness.settlement.closeout import closeout_host, evidence_path, relative_under
from lib.harness.settlement.result import _evidence
from lib.harness.task_graph import cli, records, task_intent
from lib.harness.task_graph import shared_solution_records as solutions
from lib.harness.task_graph.fields import is_within, safe_relative_path
from lib.harness.task_graph.model import TaskGraphError
from lib.harness.task_graph.standards import verify_known_qa_standards
from lib.hosts.factory import handoff_policy, packaged_host
from lib.hosts.handoff import validated_scratch_slot
from lib.runtime.platform_fs import DirectoryLockBusy


RUN_REFERENCE_PREFIX = "verification-run:"
LIGHT_WRITER_APPROVAL_FIELDS = {"approved_gates", "solution_approval_sources", "reviewed_solution_decisions",
                                "reviewed_business_confirmations"}
_CHECK_REASONS = {
    "evidence": "verification_evidence_unavailable",
    "log": "verification_log_invalid",
    "scope": "verification_scope_changed",
    "inputs": "verification_scope_changed",
    "environment": "verification_environment_changed",
    "standards": "verification_standards_changed",
    "identity": "verification_authority_unavailable",
    "approvals": "verification_authority_unavailable",
    "command_plan": "verification_authority_unavailable",
    "light_target": "verification_scope_changed",
}


class VerificationCaptureBusy(BlockingIOError):
    """验证已执行，但取锁超时，不能确认封存结果或自动重跑。"""


@contextmanager
def _recheck(field):
    # 仅 check-verification 按实际检查点转换异常。写入、组装与结算复用相同校验，
    # 默认保留原异常合同；复核只给 CLI 固定原因，不解析或回显路径、命令及底层错误。
    try:
        yield
    except (VerificationCheckError, legacy_index.PMIndexBusy):
        raise
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError) as exc:
        raise VerificationCheckError(_CHECK_REASONS[field]) from exc


def _command(task, selected):
    matches = [item for item in task["verification_commands"]
               if (item["run"] if isinstance(item, dict) else item) == selected]
    if len(matches) != 1:
        raise TaskGraphError("selected verification command must occur once in the current authorized task")
    return matches[0]


def _scratch(root, pm_id, request_id):
    host, _ = closeout_host(pm_id, packaged_host())
    handoff = handoff_policy(host)
    return handoff, handoff.current_base(root) / validated_scratch_slot(request_id)


def _artifact(ref, scratch, *, prefix=None):
    path = evidence_path(ref)
    relative = relative_under(path, scratch)
    if relative is None or len(relative.parts) != 1 or (prefix and not path.name.startswith(prefix)):
        raise TaskGraphError("verification evidence requires original files in the request scratch")
    return path


def _authority(root, pm_id, original, agent_id, pack_ref, *, replay_writer=False):
    """Use the actual registered record, claim, active native binding and pack projection."""
    host, _ = closeout_host(pm_id, packaged_host())
    pack = records.decode(_evidence(pack_ref, records.read_record, "verification task pack"))
    cli._execute("validate", pack, root=root)
    if not isinstance(pack.get("task"), dict):
        raise TaskGraphError("verification requires a current self-contained bound task pack")
    task = pack["task"]
    target = {"record": str(Path(original)), "request_id": task["request_id"], "task_id": task["id"]}
    _, scratch = _scratch(root, pm_id, target["request_id"])
    _artifact(pack_ref, scratch)
    with legacy_index.delivery_index(root, pm_id, shared=True) as (_, index):
        snap, current = writer_to_qa._read(root, index["records"], target)
        claim = historical_evidence._original_claim(index["records"], target, None, action="verification evidence")
        if (claim["previous_sha256"] != current.get("claim_basis_sha256")
                or claim["prior_state"] != current.get("claim_prior_state")
                or current.get("agent_ref") != {"host": host, "agent_id": agent_id}
                or current.get("withdrawal")):
            raise TaskGraphError("verification requires the original claim and current native binding")
        if (current.get("agent_retired") or not active(current)) and not (
                replay_writer and current["task_type"] == "writer" and current["state"] == "BUILD_VERIFIED"):
            raise TaskGraphError("verification requires a current active bound Writer or Reviewer")
        original = Path(snap.descriptor["path"])
        task_intent.check_delivery(qa_settlement._payload(snap.source), current)
        if (not set(current["gates"]) <= set(pack["approved_gates"])
                or current.get("solution_decisions") and not solutions.filter_ready(original, [current], [current["id"]])):
            raise TaskGraphError("verification requires current applicable approvals")
        if (current.get("task_revision") is not None
                and current.get("revision_ack", {}).get("delivery_source") != pack_ref["path"]):
            raise TaskGraphError("verification requires acknowledgment of this exact delivered pack")
        if current["task_type"] == "writer" and current["state"] in (
                {"RUNNING", "BUILD_VERIFIED"} if replay_writer else {"RUNNING"}):
            writer_to_qa._accepted_pack(root, original, snap, current, pack,
                                       replay=current["state"] == "BUILD_VERIFIED")
        elif current["task_type"] == "qa" and current["state"] in {"RUNNING", "QA"}:
            actual, _ = qa_settlement._current_pack(root, original, snap.source, current)
            if foundation.is_light_reviewer(current):
                if actual == pack:
                    _verified_light_writer(root, index["records"], current)
                else:
                    actual = _sourced_light_pack(root, index["records"], snap, current)
            if actual != pack:
                raise TaskGraphError("verification QA pack differs from the current bound review scope or approvals")
            if foundation.is_full_reviewer(current) and not cli._execute(
                    "qa-ready", {**snap.source, "request_id": current["request_id"]},
                    root=root, record_path=original, reviewer_id=current["id"])["qa_ready"]:
                raise TaskGraphError("verification QA requires the current approved Writer checkpoint")
        else:
            raise TaskGraphError("verification requires the current native Writer or independent Reviewer")
    workspace = Path(snap.descriptor["execution_roots"][current["id"]])
    return pack, writer_to_qa._delivery_identity(root, pm_id, target, current), workspace, snap, current


def _verified_light_writer(root, entries, reviewer):
    snap, writer = writer_to_qa._light_writer(root, entries, reviewer)
    if (writer["state"] != "BUILD_VERIFIED" or writer.get("withdrawal")
            or writer.get("handoff_assessment", {}).get("independent_qa") != "required"
            or not writer.get("agent_ref") or writer["agent_ref"] == reviewer["agent_ref"]
            or set(writer["gates"]) - snap.approved_gates
            or writer.get("solution_decisions") and not solutions.filter_ready(
                Path(snap.descriptor["path"]), [writer], [writer["id"]])):
        raise TaskGraphError("Light Reviewer requires the current verified independent Writer and its approvals")
    return snap, writer


def _sourced_light_pack(root, entries, snap, reviewer):
    writer_snap, _ = _verified_light_writer(root, entries, reviewer)
    return writer_to_qa._qa_pack(root, snap, reviewer, writer_snap)


def _native_writer_delivery(index, owner, writer):
    completion = writer_to_qa._read_seal(index, owner)
    if completion["entry"] not in writer["acceptance_evidence"]:
        raise TaskGraphError("verification run requires the current native Writer completion")
    delivery = records.decode(_evidence(completion["verification"], records.read_record, "Writer verification"))
    if writer_to_qa.verification_identity(delivery) != owner:
        raise TaskGraphError("verification differs from the original Writer identity or revision")
    return completion["verification"], delivery


def _native_writer_run(index, owner, writer, data):
    _, delivery = _native_writer_delivery(index, owner, writer)
    if not any("run_evidence" in check and
               {key: value for key, value in check.items() if key != "run_evidence"} == data["result"]["check"]
               for check in delivery["checks"]):
        raise TaskGraphError("verification run was not part of the native Writer's verified delivery")


def _git_entries(repository, selected):
    # 保留索引中已删除和暂存删除的文件。尚未提交的仓库无 HEAD，仍可读索引与未跟踪文件。
    with local_objects_only():
        head = git(repository, "rev-parse", "--verify", "--quiet", "HEAD", allowed=(0, 1))
        tree = ["--with-tree=" + head.decode().strip()] if head else []
        listing = git(repository, "ls-files", "-z", "--cached", "--others", "--exclude-standard",
                      *tree, "--", selected.relative_to(repository).as_posix())
    for raw in listing.split(b"\0"):
        if not raw:
            continue
        entry = _scope_path(repository, os.fsdecode(raw))
        if not entry.is_relative_to(selected):
            raise TaskGraphError("Git returned a path outside the selected verification scope")
        yield entry


def _owned_scope(workspace, owned):
    from lib.harness.qa import writer_outcome

    # 精确文件不依赖 Git。目录只从授权路径向上找仓库，所有结果统一还原为工作区相对路径。
    pending = {_scope_path(workspace, name) for name in owned}
    visited, paths = set(), set()
    while pending:
        selected = pending.pop()
        if selected in visited:
            continue
        visited.add(selected)
        directory = selected.is_dir()
        if not directory and selected.exists():
            paths.add(selected)
            continue
        repository = writer_outcome.repository_root(workspace, selected if directory else selected.parent)
        if repository is None:
            if directory:
                # 非 Git 目录内也可能有子仓库。逐层检查，绝不展开 .git 或跟随链接。
                pending.update(_scope_path(selected, child.name) for child in selected.iterdir())
            else:
                paths.add(selected)
            continue
        # 整个目录删除后仍可从所在仓库取回删除路径；明确指定的缺失文件则保留删除标识。
        entries = set(_git_entries(repository, selected))
        if not entries and not directory:
            paths.add(selected)
        for entry in entries:
            # Git 将内嵌仓库报告为一个目录或 gitlink，内容必须由该子仓自己列举。
            if entry != selected and entry.is_dir() and os.path.lexists(entry / ".git"):
                pending.add(entry)
            else:
                paths.add(entry)
    return sorted(path.relative_to(workspace).as_posix() for path in paths)


def _scope(pack, workspace, snap, task):
    if task["task_type"] == "writer":
        paths = _owned_scope(workspace, task["owned_paths"])
    elif pack["task"].get("qa_scope_ref"):
        paths = foundation._frozen_scope_paths(pack["task"]["qa_scope_ref"])
    elif pack.get("qa_checkpoint_fingerprint"):
        writers = set(pack["qa_checkpoint"]["writer_ids"])
        paths = _owned_scope(workspace, [path for row in snap.source["tasks"] if row["id"] in writers
                                        for path in row["owned_paths"]])
    else:
        raise TaskGraphError("verification requires the current exact review scope")
    return {"workspace": str(workspace), "workspace_node": node_identity(workspace),
            "checkpoint": pack.get("qa_checkpoint_fingerprint"),
            "review_scope": pack["task"].get("qa_scope_ref"),
            "files": {path: foundation._scoped_content(workspace, path) for path in paths}}


def _environment(root, authority, *, replay=None):
    values = dict(os.environ)
    _, identity, _, _, task = authority
    installed = packaged_host()
    if installed in {"codex", "claude"}:
        from lib.harness.dispatch.task_delivery import claim_source

        # 签收与验证都复核原领取。新命令始终在当前读取器环境执行，回查则只在内存中
        # 按已封存执行记录还原该变量，逐项比较其他环境，不访问或运行历史目录。
        target = {key: identity[key] for key in ("record", "request_id", "task_id")}
        with legacy_index.delivery_index(root, identity["pm_id"], shared=True) as (index, data):
            claim = historical_evidence._original_claim(data["records"], target, None, action="verification environment")
            if claim["previous_sha256"] != identity["claim_basis_sha256"]:
                raise TaskGraphError("verification environment requires the same original claim")
            source = claim_source(index, target, claim, task, installed)
        if replay is not None:
            values["AGENT_WORKFLOW_PLUGIN_ROOT"] = replay.get("reader_root", source["source_root"])
    for key in ("_", "PWD", "OLDPWD", "SHLVL", evidence_store.ARTIFACT_DIR):
        values.pop(key, None)
    # Writer 与独立 QA 的宿主线程不同，恢复时调用标识也会刷新。仅从检查子进程及其
    # 环境指纹中剔除这些交接信息，保留宿主身份校验所需的原始环境和其他项目变量。
    for key in ("CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN", "CLAUDE_PID",
                "CODEX_TOOL_CALL_ID", "CODEX_THREAD_ID"):
        values.pop(key, None)
    # Bash startup scripts must not execute before the approved command.
    values.pop("BASH_ENV", None)
    values.pop("ENV", None)
    values = {key: value for key, value in values.items() if not key.startswith("BASH_FUNC_")}
    return values


def _snapshot(root, authority, command, environment_sha256, *, checkpoint=nullcontext):
    pack, identity, workspace, snap, task = authority
    with checkpoint("command_plan"):
        plan = _command(task, command)
    with checkpoint("standards"):
        contract = pack["standards_contract"]
        leaves = [{key: leaf[key] for key in ("path", "content_fingerprint", "rule_ids")} for leaf in contract["leaves"]]
        verify_known_qa_standards(pack, leaves, root)
        standards = foundation._json_digest(contract)
    with checkpoint("environment"):
        runtime = {"os": platform.system(), "release": platform.release(), "machine": platform.machine(),
                   "shell_sha256": records.digest(Path("/bin/bash").read_bytes()),
                   "environment_sha256": environment_sha256}
    with checkpoint("scope"):
        scope = _scope(pack, workspace, snap, task)
    with checkpoint("inputs"):
        inputs = (command_fingerprints(workspace, pack, command, None)["fingerprints"]
                  if isinstance(plan, dict) and plan.get("inputs") else None)
    light = {}
    if task["workflow_level"] == "Light":
        from lib.harness.qa.acceptance import target
        if task["task_type"] == "writer":
            writer = task
        else:
            _, entries = _receipt_inventory(root, identity)
            _, writer = _verified_light_writer(root, entries, task)
        light["light_target"] = target(writer)
    return {**light, "identity": identity, "scope": scope, "environment": runtime, "standards": standards,
            "approvals": {key: value for key, value in pack.items() if key in {
                "approved_gates", "requirements_fingerprint", "solution_approval_sources", "reviewed_solution_decisions",
                "reviewed_business_confirmations", "reviewed_ui_changes", "ui_contract"}},
            "command_plan": plan, "inputs": inputs}


@contextmanager
def _log(handoff, root, request_id, name, *, artifacts):
    with (records._scratch_base_directory(handoff.current_base(root)) as parent,
          records._scratch_directory(validated_scratch_slot(request_id), parent=parent) as slot):
        info = os.fstat(slot)
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise TaskGraphError("verification log requires the current private request scratch")
        artifact_node = None
        if artifacts:
            os.mkdir(name + ".artifacts", 0o700, dir_fd=slot)
            with records._scratch_directory(name + ".artifacts", parent=slot) as folder:
                artifact_node = node_identity(folder)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        with os.fdopen(os.open(name + ".log", flags, 0o600, dir_fd=slot), "wb") as stream:
            yield stream, artifact_node
            stream.flush()
            os.fsync(stream.fileno())


def _execute(command, workspace, environment, timeout, stream):
    try:
        child = subprocess.Popen(["/bin/bash", "--noprofile", "--norc", "-o", "pipefail", "-c", command],
                                 cwd=workspace, env=environment, stdin=subprocess.DEVNULL, stdout=stream,
                                 stderr=subprocess.STDOUT, start_new_session=True)
    except OSError as exc:
        return "launch_failed", None, str(exc)
    def kill_group():
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            return False
        return True

    def interrupt(_signum, _frame):
        raise KeyboardInterrupt

    handler = signal.signal(signal.SIGTERM, interrupt) if current_thread() is main_thread() else None
    try:
        try:
            exit_code = child.wait(timeout=timeout)
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
            kill_group()
            child.wait()
            return ("timed_out" if isinstance(exc, subprocess.TimeoutExpired) else "interrupted"), None, None
    finally:
        if handler is not None:
            signal.signal(signal.SIGTERM, handler)
    if kill_group():
        return "interrupted", None, "verification left background processes running"
    if exit_code < 0:
        return "interrupted", None, f"signal {-exit_code}"
    return "completed", exit_code, None


def run(root, pm_id, original, agent_id, pack_ref, command, timeout, *, artifacts=()):
    if not math.isfinite(timeout) or not 0 < timeout <= 3600:
        raise TaskGraphError("verification timeout must be positive and at most 3600 seconds")
    authority = _authority(root, pm_id, original, agent_id, pack_ref)
    evidence_store.validate_names(artifacts)
    if not artifacts and evidence_store.ARTIFACT_DIR in command:
        raise TaskGraphError("the verification command requires explicit artifact names")
    environment = _environment(root, authority)
    environment_sha256 = foundation._json_digest(environment)
    before = _snapshot(root, authority, command, environment_sha256)
    request = before["identity"]["request_id"]
    handoff, scratch = _scratch(root, pm_id, request)
    name = "verification-run-" + uuid4().hex
    output_path = scratch / (name + ".log")
    directory = scratch / (name + ".artifacts")
    with _log(handoff, root, request, name, artifacts=artifacts) as (stream, artifact_node):
        if artifacts:
            # 每次执行独占一个空目录，仅由本次子进程使用。继承环境不能指定产物来源。
            environment[evidence_store.ARTIFACT_DIR] = str(directory)
        status, exit_code, diagnostic = _execute(command, authority[2], environment, timeout, stream)
    # 子进程可能已经产生副作用。从这里开始只允许等待取锁，绝不重放命令或写入。
    # 先保全原始输出，即使复核或落盘等不到锁，也能凭日志核查本次尝试。
    output = {"path": str(output_path), "sha256": records.file_digest(scratch, output_path.name)}
    check = {"command": command, "exit_code": exit_code, "output": output}
    plan = before["command_plan"]
    expected = writer_to_qa.EXPECTED_EXIT.fullmatch(plan["expected"].strip()) if isinstance(plan, dict) else None
    if isinstance(plan, dict):
        check["expected"] = plan["expected"]
    if before["inputs"] is not None:
        check["inputs"] = before["inputs"]
    review = None
    try:
        historical_evidence.preserve_original(root, output_path, output["sha256"],
                                    lock_deadline=time.monotonic() + legacy_index.DELIVERY_LOCK_SECONDS)
    except (legacy_index.PMIndexBusy, DirectoryLockBusy) as exc:
        raise VerificationCaptureBusy() from exc
    try:
        if _snapshot(root, _authority(root, pm_id, original, agent_id, pack_ref), command, environment_sha256) != before:
            review = "execution scope, authority or verification inputs changed during run"
    except (legacy_index.PMIndexBusy, DirectoryLockBusy) as exc:
        raise VerificationCaptureBusy() from exc
    except (OSError, ValueError) as exc:
        review = str(exc)
    if status == "completed":
        status = "passed" if exit_code == (int(expected[1]) if expected else 0) else "failed"
    result = {"status": status, **check, "check": check}
    if artifacts:
        try:
            result["artifacts"] = evidence_store.capture(
                root, directory, artifact_node, artifacts,
                lock_deadline=time.monotonic() + legacy_index.DELIVERY_LOCK_SECONDS)
        except (legacy_index.PMIndexBusy, DirectoryLockBusy) as exc:
            raise VerificationCaptureBusy() from exc
        except (OSError, ValueError):
            # 保留真实退出码与日志，但不能让产物缺失的执行进入 Writer 交付或 QA 复用。
            result["status"] = "artifact_unavailable"
            diagnostic = "verification artifacts are incomplete or unsafe"
    receipt = {"schema_version": 1, "task_pack": pack_ref, "snapshot": before, "result": result,
               "diagnostic": diagnostic, "review": review,
               "captured_at": datetime.now(timezone.utc).isoformat(timespec="microseconds")}
    if packaged_host() in {"codex", "claude"}:
        receipt["reader_root"] = environment["AGENT_WORKFLOW_PLUGIN_ROOT"]
    if isinstance(plan, dict) and "probe" in plan:
        from lib.harness.qa.acceptance import matched
        result["probe_matched"] = matched(plan, output_path, output["sha256"])
    body = writer_to_qa._encoded(receipt)
    destination = scratch / (name + ".json")
    ref = writer_to_qa._reference(destination, body)
    try:
        # 暂存回执和保全原件共用取锁期限。若只写入了暂存文件，仍须停止封存，
        # 不能让其中的子进程退出状态成为可复用的成功证明。
        deadline = time.monotonic() + legacy_index.DELIVERY_LOCK_SECONDS
        historical_evidence.write_observation_receipt(root, pm_id, request, str(destination), body, handoff=handoff,
                                           lock_deadline=deadline)
        historical_evidence.preserve_original(root, destination, ref["sha256"], lock_deadline=deadline)
        evidence_store.seal(root, pm_id, request, ref)
    except (legacy_index.PMIndexBusy, DirectoryLockBusy) as exc:
        raise VerificationCaptureBusy() from exc
    return {**result, "evidence": ref, "review": review, "diagnostic": diagnostic}


def _read_run(root, pm_id, request, ref, *, checkpoint=nullcontext):
    with checkpoint("evidence"):
        _, scratch = _scratch(root, pm_id, request)
        _artifact(ref, scratch, prefix="verification-run-")
    data = evidence_store.read_capture(root, pm_id, request, ref, checkpoint=checkpoint)
    if data["result"]["status"] == "artifact_unavailable":
        with checkpoint("log"):
            raise TaskGraphError("verification artifact unavailable")
    if data["review"] is not None:
        with checkpoint("scope"):
            raise TaskGraphError("verification run requires fresh evidence: scope or authority changed during run")
    return data


def _compare_snapshot(root, authority, data, environment_sha256, *, checkpoint=nullcontext):
    current = _snapshot(root, authority, data["result"]["command"], environment_sha256, checkpoint=checkpoint)
    changed = [key for key, value in data["snapshot"].items() if current[key] != value]
    if changed:
        with checkpoint(changed[0]):
            raise TaskGraphError(f"verification run is stale: {', '.join(changed)} changed")
    return current


def _check_writer_review_scope(pack, workspace, snap, reviewer, writer, data):
    from lib.harness.qa import writer_outcome

    reviewed = _scope(pack, workspace, snap, reviewer)
    actual = data["snapshot"]["scope"]
    owned = {path for path in reviewed["files"] if any(is_within(path, owner) for owner in writer["owned_paths"])}
    if (not owned and not writer_outcome.covers_empty_scope(pack, writer, data)) or any(
            path not in actual["files"] or reviewed["files"][path] != actual["files"][path] for path in owned):
        raise TaskGraphError("verification run Writer bytes differ from the current reviewed target")
    if reviewed["workspace"] != actual["workspace"]:
        raise TaskGraphError("verification run belongs to a different execution target")


def _in_full_checkpoint(pack, owner, reviewer_record):
    checkpoint = pack.get("qa_checkpoint")
    return bool(checkpoint and (
        owner["record"] == reviewer_record and owner["task_id"] in checkpoint["writer_ids"]
        or any(row["task_id"] == owner["task_id"] and row["record"]["path"] == owner["record"]
               for row in pack.get("qa_supplemental_writers", []))))


def _run_authority(root, pm_id, data, authority, pack_ref, *, allow_writer):
    reviewer_pack, identity, _, _, task = authority
    source = data["snapshot"]["identity"]
    original_authority = authority
    if source != identity:
        if not allow_writer or source["agent_ref"] == identity["agent_ref"]:
            raise TaskGraphError("verification run differs from the current bound native task")
        original_authority = _authority(root, pm_id, source["record"], source["agent_ref"]["agent_id"],
                                        data["task_pack"], replay_writer=True)
        _, _, _, _, writer = original_authority
        if writer["task_type"] != "writer" or writer["state"] != "BUILD_VERIFIED":
            raise TaskGraphError("Reviewer reuse requires the original Writer's verified delivery")
        if (task["workflow_level"] != writer["workflow_level"] or foundation.is_full_reviewer(task)
                and not _in_full_checkpoint(reviewer_pack, source, identity["record"])):
            raise TaskGraphError("verification run Writer is outside the current review checkpoint")
        with legacy_index.delivery_index(root, pm_id, shared=True) as (index, entries):
            if foundation.is_light_reviewer(task):
                light_snap, light_writer = _verified_light_writer(root, entries["records"], task)
                if (light_snap.descriptor["path"], light_writer["id"]) != (source["record"], source["task_id"]):
                    raise TaskGraphError("verification run Writer is outside the current Light review")
            _native_writer_run(index, source, writer, data)
    elif data["task_pack"]["sha256"] != pack_ref["sha256"]:
        if not foundation.is_light_reviewer(task):
            raise TaskGraphError("verification run differs from the current bound task pack")
        pack, _, _, snap, _ = authority
        standalone = cli.export_current_task_pack(snap.source, task["id"], root=root)
        original_authority = _authority(root, pm_id, source["record"], source["agent_ref"]["agent_id"],
                                        data["task_pack"])
        if pack != standalone or original_authority[0] == standalone:
            raise TaskGraphError("verification run requires the exact bound pack or its canonical Light receipt")
    return original_authority


def _compare(root, pm_id, ref, authority, pack_ref, *, allow_writer=False, checkpoint=nullcontext,
             recorded_writer_environment=False):
    reviewer_pack, identity, workspace, snap, task = authority
    data = _read_run(root, pm_id, identity["request_id"], ref, checkpoint=checkpoint)
    with checkpoint("identity"):
        original_authority = _run_authority(root, pm_id, data, authority, pack_ref, allow_writer=allow_writer)
    if data["snapshot"]["identity"] != identity:
        with checkpoint("scope"):
            _check_writer_review_scope(reviewer_pack, workspace, snap, task, original_authority[4], data)
    with checkpoint("environment"):
        if recorded_writer_environment:
            source = data["snapshot"]["identity"]
            frozen = reviewer_pack["task"].get("qa_scope_ref", {})
            supplemental = any(row["task_id"] == source["task_id"] and row["record"]["path"] == source["record"]
                               for row in reviewer_pack.get("qa_supplemental_writers", []))
            frozen_outcome = any(row["task_id"] == source["task_id"] and row["outcome"]["kind"] == "no_change"
                                 and ref in row["runs"] for row in frozen.get("writer_outcomes", []))
            if (source == identity or not foundation.is_ordinary_reviewer(task)
                    or not (supplemental or frozen_outcome) or data["result"].get("probe_matched") is False):
                raise TaskGraphError("recorded environment requires a verified supplemental Writer or frozen no-change run")
            # 只确认 Writer 在原环境中的已封存执行。线程、原领取、现行输入、规则、
            # 审查范围、主机与 Shell 均按相同路径复核，不能据此证明当前环境的执行。
            environment_sha256 = data["snapshot"]["environment"]["environment_sha256"]
        else:
            environment_sha256 = foundation._json_digest(_environment(root, original_authority, replay=data))
    current = _compare_snapshot(root, original_authority, data, environment_sha256, checkpoint=checkpoint)
    result = data["result"]
    return {**result, "evidence": ref, "reuse": "matched" if current["inputs"] is not None else "review_required"}


def check(root, pm_id, original, agent_id, pack_ref, ref):
    with _recheck("identity"):
        authority = _authority(root, pm_id, original, agent_id, pack_ref, replay_writer=True)
    return _compare(root, pm_id, ref, authority, pack_ref, allow_writer=authority[4]["task_type"] == "qa",
                    checkpoint=_recheck)


def _review_writers(root, entries, authority):
    pack, identity, _, snap, reviewer = authority
    if foundation.is_light_reviewer(reviewer):
        writer_snap, writer = _verified_light_writer(root, entries, reviewer)
        yield writer_snap.descriptor["path"], writer
    elif foundation.is_full_reviewer(reviewer):
        selected = set(pack["qa_checkpoint"]["writer_ids"])
        for writer in snap.source["tasks"]:
            if writer["id"] in selected:
                yield identity["record"], writer
        for item in pack.get("qa_supplemental_writers", []):
            record = item["record"]["path"]
            _, writer = writer_to_qa._read(root, entries, {"record": record, "request_id": reviewer["request_id"],
                                                          "task_id": item["task_id"]})
            yield record, writer
    else:
        raise TaskGraphError("only the current independent Reviewer can inspect Writer deliveries")


def _review_check(root, pm_id, authority, pack_ref, check):
    ref = check.get("run_evidence")
    if not ref:
        return {"reuse": "recheck_required", "reason": "verification_evidence_unavailable"}
    try:
        result = _compare(root, pm_id, ref, authority, pack_ref, allow_writer=True, checkpoint=_recheck)
    except VerificationCheckError as exc:
        return {"reuse": "recheck_required", "reason": exc.reason, "evidence": ref}
    # 单条执行结果同时带有交付用 check 和同名顶层字段。只读清单只保留一份。
    result.pop("check")
    if result["status"] != "passed" or result.get("probe_matched") is False:
        result.update(reuse="recheck_required", reason="verification_failed")
    elif result["reuse"] == "review_required":
        result["reason"] = "verification_inputs_undeclared"
    return result


def writer_evidence(root, pm_id, original, agent_id, pack_ref):
    """Recheck only runs in the current checkpoint. No execution, acceptance or state changes."""
    with _recheck("identity"):
        authority = _authority(root, pm_id, original, agent_id, pack_ref)
        reviewer = authority[4]
        index, entries = _receipt_inventory(root, authority[1])
        writers = list(_review_writers(root, entries, authority))
        if not writers or any(writer.get("agent_ref") == reviewer["agent_ref"] for _, writer in writers):
            raise TaskGraphError("Writer evidence requires independent review")
    reports = []
    for record, writer in writers:
        report = {"writer_id": writer["id"], "task_revision": writer.get("task_revision")}
        reports.append(report)
        try:
            with _recheck("identity"):
                if (not writer.get("agent_ref") or writer["state"] != "BUILD_VERIFIED"
                        or writer["task_type"] != "writer" or writer.get("withdrawal")):
                    raise TaskGraphError("current verified Writer required")
                target = {"record": record, "request_id": reviewer["request_id"], "task_id": writer["id"]}
                owner = writer_to_qa._delivery_identity(root, pm_id, target, writer)
            with _recheck("evidence"):
                report["verification"], delivery = _native_writer_delivery(index, owner, writer)
        except VerificationCheckError as exc:
            report["checks"] = [{"position": i, "reuse": "recheck_required", "reason": exc.reason}
                                for i in range(1, len(writer["verification_commands"]) + 1)]
            continue
        # 按原交付的命令顺序逐条复核。缺少一条日志或输入改变时，保留其它命令的结论。
        report["checks"] = [{"position": i, **_review_check(root, pm_id, authority, pack_ref, check)}
                            for i, check in enumerate(delivery["checks"], 1)]
    states = {row["reuse"] for report in reports for row in report["checks"]}
    status = "recheck_required" if "recheck_required" in states else (
        "matched" if states == {"matched"} else "review_required")
    return {"status": status, "task_pack_sha256": pack_ref["sha256"], "writers": reports}


def writer_check(root, ref, authority, pack_ref, check, files):
    _, identity, _, _, _ = authority
    data = _read_run(root, identity["pm_id"], identity["request_id"], ref)
    if data["snapshot"]["identity"] != identity or data["task_pack"] != pack_ref:
        raise TaskGraphError("verification run differs from this Writer task pack or binding")
    if data["result"]["check"] != {key: value for key, value in check.items() if key != "run_evidence"}:
        raise TaskGraphError("Writer check differs from the original run")
    if data["result"]["status"] != "passed":
        raise TaskGraphError("Writer check did not reach its expected exit")
    # Publication runs in the PM process. Recheck the current target and preserve
    # the sealed environment digest of the actual bound Writer process.
    current = _compare_snapshot(root, authority, data, data["snapshot"]["environment"]["environment_sha256"])
    if any(current["scope"]["files"].get(name) != content for name, content in files.items()):
        raise TaskGraphError("verification run scope does not cover the Writer's delivered bytes")
    return data


def _receipt_inventory(root, owner):
    pm_key = records.digest(owner["pm_id"].encode("utf-8"))
    # The formal validator can run with the PM index locked. Atomically read the
    # registered inventory as the existing supplemental Writer validation does.
    entries = next((data["records"] for data in historical_evidence._inventories(root) if data["pm"] == pm_key), {})
    return historical_evidence._project_pool(root) / pm_key / "index.json", entries


def _reviewer_agrees(reviewer, pack, *, historical=False):
    task = pack["task"]
    fields = ("id", "request_id", "task_type", "workflow_level", "role", "agent_alias", "agent_ref")
    if not historical:
        fields += ("qa_scope_ref", "task_revision", "qa_review_revision")
    return all(reviewer.get(key) == task.get(key) for key in fields)


def _matches_saved_qa_receipt(source, reviewer, expected, receipt):
    """Only an original, committed receipt can authorize historical lookups."""
    proofs = [reviewer[key] for key in ("request_receipt", "foundation_receipt", "qa_failure_receipt")
              if key in reviewer]
    proofs.extend(reviewer.get("qa_batch_receipts", ()))
    if receipt["audit_result"] == "FAIL" and foundation.is_full_reviewer(reviewer):
        for item in qa_settlement._failure_receipts(source).values():
            identity = item["identity"]
            if all(identity[key] == reviewer[value] for key, value in (
                    ("task_id", "id"), ("request_id", "request_id"), ("agent_ref", "agent_ref"))):
                proofs.append(item["proof"])
    for proof in proofs:
        if proof["task_pack"]["sha256"] == expected["task_pack_sha256"]:
            body = _evidence(proof["handoff"], records.read_record, "settled QA handoff")
            if records.decode(body) == receipt:
                return True
    return False


def _settled_light_original(root, original, pack, expected, receipt):
    # Archive removes registration but retains the settled original and its exact proof.
    reviewer = records.decode(records.read_record(original, root=root))["task"]
    state = "QA_PASSED" if receipt["audit_result"] == "PASS" else "FAILED"
    if (reviewer["state"] != state or not _reviewer_agrees(reviewer, pack, historical=True)
            or not _matches_saved_qa_receipt(None, reviewer, expected, receipt)):
        raise TaskGraphError("verification log requires the current registered Light Writer")


def _validate_light_receipt_pack(root, owner, captured_ref, pack, expected, receipt):
    """Keep the original Runner pack and the canonical settlement pack independently verifiable."""
    captured = records.decode(_evidence(captured_ref, records.read_record, "captured Light Reviewer task pack"))
    fields = captured.keys() | pack.keys()
    if (captured == pack or not foundation.is_light_reviewer(pack["task"])
            or any(captured.get(key) != pack.get(key) for key in fields - LIGHT_WRITER_APPROVAL_FIELDS)):
        raise TaskGraphError("verification log differs from the current bound Reviewer pack")
    _, entries = _receipt_inventory(root, owner)
    original = Path(owner["record"])
    target = {key: owner[key] for key in ("record", "request_id", "task_id")}
    if owner["record"] in entries and writer_to_qa._light_writer_targets(entries, pack["task"]):
        snap, reviewer = writer_to_qa._read(root, entries, target)
        if (_reviewer_agrees(reviewer, pack, historical=True)
                and _matches_saved_qa_receipt(snap.source, reviewer, expected, receipt)):
            return
        if (writer_to_qa._delivery_identity(root, owner["pm_id"], target, reviewer) != owner
                or not _reviewer_agrees(reviewer, pack)):
            raise TaskGraphError("verification log differs from the original registered Light Reviewer")
        current = cli.export_current_task_pack(snap.source, reviewer["id"], root=root)
        projected = _sourced_light_pack(root, entries, snap, reviewer)
        # A settled original has terminal task metadata. The two saved packs
        # already agree on the full delivered task; their approval projections
        # must still agree with each respective current authority.
        for observed, authoritative in ((pack, current), (captured, projected)):
            if any(observed.get(key) != authoritative.get(key)
                   for key in (observed.keys() | authoritative.keys()) - {"task"}):
                raise TaskGraphError("verification log Light Reviewer approvals differ from the registered Writer")
        return

    _settled_light_original(root, original, pack, expected, receipt)


def _validate_light_own_log(root, owner, pack, expected, receipt):
    _, entries = _receipt_inventory(root, owner)
    if owner["record"] not in entries or not writer_to_qa._light_writer_targets(entries, pack["task"]):
        _settled_light_original(root, Path(owner["record"]), pack, expected, receipt)
        return
    target = {key: owner[key] for key in ("record", "request_id", "task_id")}
    snap, reviewer = writer_to_qa._read(root, entries, target)
    if (_reviewer_agrees(reviewer, pack, historical=True)
            and _matches_saved_qa_receipt(snap.source, reviewer, expected, receipt)):
        return
    if (writer_to_qa._delivery_identity(root, owner["pm_id"], target, reviewer) != owner
            or not _reviewer_agrees(reviewer, pack)):
        raise TaskGraphError("verification log differs from the original registered Light Reviewer")
    _verified_light_writer(root, entries, reviewer)


def _validate_current_writer_log(root, owner, data, snap, writer, pack, reviewer_snap, reviewer):
    # 复用后到正式结算前，声明输入仍可能变更。用原执行环境检查实际工作区，排除 PM 进程变量。
    writer_pack = records.decode(_evidence(data["task_pack"], records.read_record, "captured Writer pack"))
    writer_to_qa._accepted_pack(root, Path(owner["record"]), snap, writer, writer_pack, replay=True)
    execution = Path(snap.descriptor["execution_roots"][writer["id"]])
    _compare_snapshot(root, (writer_pack, owner, execution, snap, writer), data,
                      data["snapshot"]["environment"]["environment_sha256"])
    reviewed_execution = Path(reviewer_snap.descriptor["execution_roots"][reviewer["id"]])
    _check_writer_review_scope(pack, reviewed_execution, reviewer_snap, reviewer, writer, data)


def _validate_light_writer_log(root, owner, data, pack, expected, receipt, reviewer_record):
    index, entries = _receipt_inventory(root, owner)
    task = pack["task"]
    reviewers = [name for name, entry in entries.items() if
                 (member := entry["members"].get(task["id"])) is not None
                 and (member["request"], member["type"], member["level"]) == (task["request_id"], "qa", "Light")]
    if len(reviewers) > 1 or reviewers and reviewer_record not in (None, reviewers[0]):
        raise TaskGraphError("verification log differs from the one registered Light Reviewer")
    reviewer_record = reviewers[0] if reviewers else reviewer_record
    if reviewer_record is None:
        raise TaskGraphError("verification log requires its original Light Reviewer locator")
    target = {key: owner[key] for key in ("record", "request_id", "task_id")}
    current_pair = reviewers and writer_to_qa._light_writer_targets(entries, task)
    historical = False
    if current_pair:
        reviewer_snap, reviewer = writer_to_qa._read(root, entries, {"record": reviewer_record,
                                                         "request_id": task["request_id"], "task_id": task["id"]})
        historical = (_reviewer_agrees(reviewer, pack, historical=True)
                      and _matches_saved_qa_receipt(reviewer_snap.source, reviewer, expected, receipt))
    if historical or not current_pair:
        if not historical:
            _settled_light_original(root, Path(reviewer_record), pack, expected, receipt)
            historical = True
        writer = records.decode(records.read_record(Path(owner["record"]), root=root))["task"]
    else:
        if not _reviewer_agrees(reviewer, pack):
            raise TaskGraphError("verification log differs from the original registered Light Reviewer")
        snap, writer = _verified_light_writer(root, entries, reviewer)
        if snap.descriptor["path"] != owner["record"]:
            raise TaskGraphError("verification log differs from the original registered Light Writer")
        if reviewer["state"] in {"RUNNING", "QA"}:
            _validate_current_writer_log(root, owner, data, snap, writer, pack, reviewer_snap, reviewer)
    if (writer["id"] != owner["task_id"] or writer["request_id"] != owner["request_id"] or writer["task_type"] != "writer"
            or writer["workflow_level"] != "Light" or not historical and (
                writer["state"] != "BUILD_VERIFIED"
                or writer_to_qa._delivery_identity(root, owner["pm_id"], target, writer) != owner)):
        raise TaskGraphError("verification log differs from the original completed Light Writer")
    _native_writer_run(index, owner, writer, data)


def _validate_full_writer_log(root, owner, data, pack, expected, receipt, *, settled_snapshot=None):
    index, entries = _receipt_inventory(root, owner)
    task = pack["task"]
    reviewers = [name for name, entry in entries.items()
                 if (member := entry["members"].get(task["id"])) is not None
                 and (member["request"], member["type"], member["level"]) == (task["request_id"], "qa", "Full")]
    if len(reviewers) > 1:
        raise TaskGraphError("verification log requires the one registered Full Reviewer")
    reviewer_record = reviewers[0] if reviewers else owner["record"]
    if not _in_full_checkpoint(pack, owner, reviewer_record):
        raise TaskGraphError("verification log comes from outside the current Writer checkpoint")
    if settled_snapshot is not None:
        # 已在原 PM 锁内按封存规则验证过这份图。再次走实时 _read 会误用新安装
        # 的规则；仍须核对唯一登记、持久绑定、原件字节及下方的原始回执与交付。
        snap = settled_snapshot
        if reviewers != [snap.descriptor["path"]]:
            raise TaskGraphError("verification log differs from the registered settled Reviewer")
        historical_evidence._verify_persisted_entry(root, reviewer_record, entries[reviewer_record])
        historical_evidence._check_binding(entries[reviewer_record], snap)
        if records.digest(records.read_record(Path(reviewer_record), root=root)) != snap.descriptor["sha256"]:
            raise TaskGraphError("settled Reviewer record changed during verification")
        source = snap.source
        reviewer = historical_evidence._selected_task(snap, {"request_id": task["request_id"], "task_id": task["id"]})
    elif reviewers:
        snap, reviewer = writer_to_qa._read(root, entries, {"record": reviewer_record,
                                            "request_id": task["request_id"], "task_id": task["id"]})
        source = snap.source
    else:
        source = records.decode(records.read_record(Path(reviewer_record), root=root))
        reviewer = next((item for item in source.get("tasks", []) if item["id"] == task["id"]), None)
    if reviewer is None or not _reviewer_agrees(reviewer, pack, historical=True):
        raise TaskGraphError("verification log differs from the original Full Reviewer")
    historical = _matches_saved_qa_receipt(source, reviewer, expected, receipt)
    if settled_snapshot is not None and not historical:
        raise TaskGraphError("verification log requires the original settled QA receipt")
    target = {key: owner[key] for key in ("record", "request_id", "task_id")}
    if historical:
        if owner["record"] != reviewer_record:
            source = records.decode(records.read_record(Path(owner["record"]), root=root))
        writer = next((item for item in source.get("tasks", []) if item["id"] == owner["task_id"]), None)
    else:
        if (not reviewers or not _reviewer_agrees(reviewer, pack)
                or reviewer["state"] not in {"RUNNING", "QA"} or reviewer.get("agent_retired")):
            raise TaskGraphError("verification log requires an active or originally settled Full Reviewer")
        review_snap = snap
        snap, writer = writer_to_qa._read(root, entries, target)
        if (writer["state"] != "BUILD_VERIFIED" or writer.get("withdrawal")
                or set(writer["gates"]) - snap.approved_gates
                or writer_to_qa._delivery_identity(root, owner["pm_id"], target, writer) != owner):
            raise TaskGraphError("verification log requires the current verified Full Writer")
        _validate_current_writer_log(root, owner, data, snap, writer, pack, review_snap, reviewer)
    if (writer is None or writer["task_type"] != "writer" or writer["workflow_level"] != "Full"
            or writer["request_id"] != owner["request_id"]):
        raise TaskGraphError("verification log differs from the original completed Full Writer")
    if settled_snapshot is not None and writer_to_qa._delivery_identity(root, owner["pm_id"], target, writer) != owner:
        raise TaskGraphError("verification log differs from the settled Writer binding")
    _native_writer_run(index, owner, writer, data)


def validate_log_reference(reference, check, pack, expected, receipt, *, settled_review=None):
    """Validate composed original bytes during regular receipt validation and settlement."""
    serialized = reference.removeprefix(RUN_REFERENCE_PREFIX)
    reviewer_record = None
    if serialized.startswith("{"):
        fields = records.decode(serialized.encode("utf-8"))
        if (not isinstance(fields, dict) or set(fields) != {"path", "sha256", "reviewer_record"}
                or not foundation.is_light_reviewer(pack["task"])):
            raise TaskGraphError("verification log has an invalid Light Reviewer reference")
        reviewer_record = str(evidence_path({"path": fields["reviewer_record"], "sha256": fields["sha256"]}))
        ref = {key: fields[key] for key in ("path", "sha256")}
    else:
        path, _, sha = serialized.rpartition("@")
        ref = {"path": path, "sha256": sha}
    original = records.decode(_evidence(ref, records.read_record, "original verification run"))
    snapshot = original.get("snapshot") if isinstance(original, dict) else None
    owner = snapshot.get("identity") if isinstance(snapshot, dict) else None
    if (not isinstance(owner, dict) or owner.get("request_id") != pack["task"]["request_id"]
            or not isinstance(owner.get("project"), str) or not isinstance(owner.get("pm_id"), str)):
        raise TaskGraphError("verification log requires the current handoff request")
    settled_snapshot = None
    if settled_review is not None:
        identity, settled_snapshot = settled_review
        if (not foundation.is_full_reviewer(pack["task"]) or receipt["audit_result"] != "PASS"
                or any(owner.get(key) != identity[key] for key in ("project", "pm_id", "request_id"))
                or settled_snapshot.descriptor["path"] != identity["record"]
                or pack["task"]["id"] != identity["task_id"]
                or pack["task"]["agent_ref"] != identity["agent_ref"]
                or owner["task_id"] == identity["task_id"] and owner["record"] != identity["record"]):
            raise TaskGraphError("verification log differs from the settled Review identity")
    data = _read_run(Path(owner["project"]), owner["pm_id"], owner["request_id"], ref)
    if owner["task_id"] == pack["task"]["id"]:
        if (owner["agent_ref"] != pack["task"]["agent_ref"]
                or reviewer_record not in (None, owner["record"])):
            raise TaskGraphError("verification log differs from the current bound Reviewer pack")
        if data["task_pack"]["sha256"] != expected["task_pack_sha256"]:
            _validate_light_receipt_pack(Path(owner["project"]), owner, data["task_pack"], pack, expected, receipt)
        elif foundation.is_light_reviewer(pack["task"]):
            _validate_light_own_log(Path(owner["project"]), owner, pack, expected, receipt)
    elif foundation.is_light_reviewer(pack["task"]):
        _validate_light_writer_log(Path(owner["project"]), owner, data, pack, expected, receipt, reviewer_record)
    else:
        _validate_full_writer_log(Path(owner["project"]), owner, data, pack, expected, receipt,
                                  settled_snapshot=settled_snapshot)
    if receipt["audit_result"] == "PASS" and data["result"]["status"] != "passed":
        raise TaskGraphError("PASS requires the expected completed verification outcome")
    if (data["result"]["command"] != check["command"] or data["result"]["exit_code"] != check["exit_code"]
            or type(check["exit_code"]) is not int):
        raise TaskGraphError("verification log does not match its original execution outcome")
    return ref["sha256"], data


def compose(root, pm_id, original, agent_id, pack_ref, decisions):
    """Resolve only the explicit run references added by the bound Reviewer."""
    if "verification_runs" not in decisions:
        return decisions
    decisions = deepcopy(decisions)
    refs = decisions.pop("verification_runs")
    if not isinstance(refs, list) or not refs:
        raise TaskGraphError("verification_runs requires explicit original run references")
    authority = _authority(root, pm_id, original, agent_id, pack_ref)
    if authority[4]["task_type"] != "qa":
        raise TaskGraphError("verification run composition requires the current independent Reviewer")
    details = decisions.get("review_details")
    if not isinstance(details, dict) or not isinstance(details.get("verification"), list):
        raise TaskGraphError("Reviewer decisions require a verification list")
    seen = set()
    for selection in refs:
        ref = selection
        recorded_environment = isinstance(selection, dict) and "environment" in selection
        if recorded_environment:
            if set(selection) != {"path", "sha256", "environment"} or selection["environment"] != "recorded_writer":
                raise TaskGraphError("verification run environment must identify the original recorded Writer environment")
            ref = {key: selection[key] for key in ("path", "sha256")}
        path = evidence_path(ref)
        if path in seen:
            raise TaskGraphError("verification run references must be distinct")
        seen.add(path)
        result = _compare(root, pm_id, ref, authority, pack_ref, allow_writer=True,
                          recorded_writer_environment=recorded_environment)
        if result["exit_code"] is None or (decisions.get("audit_result") == "PASS" and result["status"] != "passed"):
            raise TaskGraphError("selected verification run does not provide the required completed outcome")
        if recorded_environment:
            capability = decisions.get("review_method", {}).get("capability_evidence")
            notice = f"recorded-writer-environment:{ref['sha256']}"
            if not isinstance(capability, list):
                raise TaskGraphError("recorded Writer environment requires an explicit review method")
            if notice not in capability:
                capability.append(notice)
        location = str(path) + "@" + ref["sha256"]
        if foundation.is_light_reviewer(authority[4]):
            location = writer_to_qa._encoded({**ref, "reviewer_record": str(original)}).decode("utf-8").strip()
        details["verification"].append({"command": result["command"], "exit_code": result["exit_code"],
                                        "log_ref": RUN_REFERENCE_PREFIX + location})
    return decisions
