"""跨包状态协议。版本只表示持久数据的读写语义，与插件发行号独立演进。"""

from contextlib import ExitStack, contextmanager
from itertools import groupby
import os
from pathlib import Path


# 0.3.29 已持久化同一格式。基线登记是必需证据，不能只凭 user_version 推断存在。
# 持久格式未变，单独声明本包支持宿主隔离，防止新入口激活仍读旧共享池的历史代码。
HOST_SCOPED = True
SESSION_GUARDS = 1
CLEANUP_INVENTORY = True
DETACHED_ORIGINS = True
STATE_VERSION = 1
LEDGER_VERSION = 1
INDEX_VERSION = 1


def _validate_record(payload, file):
    # 只核对持久协议，不能用候选包的当前工程规则或此刻工作树的文档替换登记时的事实。
    from lib.harness.dispatch import admission_cli, continuation
    from lib.harness.task_graph import task_intent
    from lib.harness.task_graph.model import TaskGraphError, VALID_STATES, VALID_TASK_TYPES

    if type(payload.get("schema_version")) is not int or payload["schema_version"] != 2:
        raise TaskGraphError("unsupported task record schema_version")
    tasks = admission_cli.authoritative_tasks(payload)
    continuation.validate_references(tasks)
    for task in tasks:
        task_intent.validate_intent(task)
    if len({task["id"] for task in tasks}) != len(tasks) or any(
            task["state"] not in VALID_STATES or task["task_type"] not in VALID_TASK_TYPES for task in tasks):
        raise TaskGraphError("duplicate identity or unsupported task state")


def _check_packs(root, facts):
    """只读签发时的两份原包。不得以当前图或候选规则重导已签发的合同。"""
    from lib.harness.dispatch import task_delivery
    from lib.harness.task_graph import records
    from lib.harness.task_graph.model import TaskGraphError

    identity = facts["identity"]
    target = identity["target"]

    def load(reference):
        path = task_delivery.evidence_path(reference)
        if records.record_path(path, root=root) == path:
            raise TaskGraphError("missing durable task pack")
        pack = records.decode(records.read_record(path, root=root))
        task = pack["task"]
        if (type(pack["schema_version"]) is not int or pack["schema_version"] != 2
                or task["id"] != target["task_id"] or task["request_id"] != target["request_id"]
                or task["role"] != identity["role"] or task["agent_ref"] != identity["agent_ref"]
                or [task.get("task_revision"), task.get("qa_review_revision")] != facts["revision"]):
            raise TaskGraphError("task pack differs from its issued identity")
        return pack

    try:
        complete = load(facts["complete"])
        formal = complete if facts["formal"] == facts["complete"] else load(facts["formal"])
        # 原签收入口同时核对定位、请求槽、签发身份派生的文件名和完整字节摘要。
        task_delivery._retained_packs(root, identity, complete, formal, facts)
    except task_delivery.ERRORS as exc:
        raise TaskGraphError("missing or changed original delivery task pack") from exc


def _delivery(root, index, target, ref, claim, role, source, slot, summary, *, detached=None):
    from lib.harness.dispatch import execution_slots, legacy_index, private_storage, task_delivery
    from lib.harness.task_graph import records
    from lib.harness.task_graph.model import TaskGraphError

    # 两端首签顺序不同。只有标记与授权同时不存在才可能是尚未签发的绑定，
    # 任一半写、Codex preparing 或凭据丢失都必须留给原 PM 处理。
    original = task_delivery._file(index, ref, historical_claim=claim["previous_sha256"])
    marker = original.with_suffix(".issued")
    raw = private_storage.read_private_bytes(marker)
    try:
        grant = task_delivery._read_original(original, ref)
    except task_delivery.MissingAcceptance as missing:
        # 只保留本次预检所需的签发事实，绝不把未知结果返回给签收、核销或验收入口。
        # 仍须核对原私有标记、身份、双原包、执行回执和租约。需要已签回执的解绑不适用。
        grant = missing.grant
        summary["missing_acceptance_slots"] += 1
    if (raw is None) != (grant is None):
        raise TaskGraphError("incomplete delivery marker and grant; recover the original issuance")
    if grant is not None:
        seal = records.decode(raw)
        codex = ref["host"] == "codex"
        # _read 已用 Codex 私有首签验证完整授权。Claude 只留 v1 防重放标记。
        if (type(seal["schema_version"]) is not int or codex != ("authorization" in grant)
                or not codex and seal != {"schema_version": 1}):
            raise TaskGraphError("invalid original delivery marker")
        facts = grant["facts"]
        expected = {**legacy_index.index_scope(root, index.parent.name), "target": target, "agent_ref": ref,
                    "claim": claim, "role": role, "source": source}
        if facts["identity"] != expected or not (isinstance(facts["thread"], str) and facts["thread"]
                                                if codex else facts["thread"] is None):
            raise TaskGraphError("bound delivery differs from its original source or claim")
        _check_packs(root, facts)

    if detached is not None:
        # 已撤销管理权的任务仍受保护，不能按尚未签发的绑定放行，也不能恢复执行。
        conn, revision = detached
        if not grant or grant["accepted"] is None or grant["facts"]["revision"] != [revision, None]:
            raise TaskGraphError("missing original accepted delivery for detached writer")
        if ref["host"] == "codex":
            execution_slots.verify(index, target, ref, grant, marker, detached=conn)
        return

    if slot is not None and ref["host"] == "codex":
        # 回执版本决定是否归还写租约。复用恢复入口核对回执签名、原领取、实例、
        # operations 的代次和摘要，再核对签名正文对应的实际槽位。只读，不恢复执行。
        receipt = execution_slots.verify(index, target, ref, grant, marker)
        expected_slot = "bound" if receipt is None else ("resumed" if receipt["resumed"] else "released")
        if slot != expected_slot:
            raise TaskGraphError("execution slot differs from its signed receipt")


def _source(root, index, entry, path, task, slot, verify_source, summary, *, detached=None):
    from lib.harness.dispatch import private_storage, historical_evidence
    from lib.harness.task_graph import records
    from lib.harness.task_graph.model import TaskGraphError

    host = task.get("native_creation_host")
    if host not in ("codex", "claude") or task.get("agent_retired"):
        return
    target = {"record": path, "request_id": task["request_id"], "task_id": task["id"]}
    claim = historical_evidence._original_claim({path: entry}, target, None, action="runtime upgrade")
    if claim["previous_sha256"] != task.get("claim_basis_sha256"):
        raise TaskGraphError("claim does not match original task")
    preparation = historical_evidence.read_writer_preparation(index, claim)
    if detached is not None and (not preparation or claim["prior_state"] != task.get("claim_prior_state")):
        raise TaskGraphError("missing detached writer preparation or changed prior state")
    if host == "codex":
        body = historical_evidence._private_body(historical_evidence._codex_worker_receipt(index, target))
        if not body or not historical_evidence.codex_ack_required(claim):
            raise TaskGraphError("missing original Codex source seal")
        seal = records.decode(body)
        package = Path(seal["source"]["root"])
        sha = seal["source"]["manifest_sha256"]
        proof = verify_source(package, host, sha)
        if proof is None:
            # 只核验、不返回证明的调用方必须仍有完整物理来源，不能回退到池内自报。
            from plugins.source_pack import codex_worker_source
            proof = codex_worker_source(package)
        if (type(seal.get("schema_version")) is not int or seal != {
                "schema_version": 1, "claim": claim, "role": task["role"], "source": proof}):
            raise TaskGraphError("invalid original Codex source seal")
    else:
        if preparation is None:
            package, sha = historical_evidence.read_claude_source(index, claim, task["role"])
        else:
            launch = preparation["launch"]
            package, sha = Path(launch["package"]), launch["sources_sha256"]
        proof = verify_source(package, host, sha)
    if preparation is not None:
        launch = preparation["launch"]
        if (launch["host"], launch["role"], launch["package"], launch["sources_sha256"]) != (
                host, task["role"], str(package), sha):
            raise TaskGraphError("original preparation has a different package or role")
    # 仅统计首次领取来自宿主入口的数量。核验依据由运行时与活动指针一同持久化。
    if not package.is_relative_to(private_storage.state_home().parent / "runtime"):
        summary["fixed_entry_claims"] += 1
    if (ref := task.get("agent_ref")) is not None:
        if ref["host"] != host:
            raise TaskGraphError("bound native host changed")
        version = (records.decode(historical_evidence.read_file(package / "sources.json"))["plugin_version"]
                   if proof is None else proof["version"])
        source = {"source_root": str(package), "source_sha256": sha, "plugin_version": version}
        _delivery(root, index, target, ref, claim, task["role"], source, slot, summary, detached=detached)


def _check_record(root, conn, index, data, row, verify_source, summary):
    from lib.harness.dispatch import admission_cli, legacy_records, private_storage, project_recovery, legacy_ledger
    from lib.harness.task_graph.model import TaskGraphError
    from lib.harness.qa import document_policy

    path = row["path"]
    entry = data["records"][path]
    legacy_records.verify_persisted_entry(root, path, entry)
    snap = legacy_records.snapshot(root, path, row["sha"], validate_snapshot=_validate_record)
    # 图 CAS 与显式登记不是同一步。仍按原身份、工作树和全部旧成员逐项核对，
    # 仅隔离同一已登记请求内尚未开始的新声明。任何执行、领取、交接字段都不能混入。
    legacy_records.check_binding(entry, snap, extend=True)
    added = snap.binding["members"].keys() - entry["members"].keys()
    if added:
        from lib.harness.task_graph import initialize, task_intent

        requests = {member["request"] for member in entry["members"].values()}
        declared = initialize.TASK_FIELDS | {"request_id", "state", "controlled_document_access", "qa_scope"}
        for task in snap.tasks:
            if task["id"] not in added:
                continue
            if (entry["kind"] != "graph" or task["request_id"] not in requests
                    or task["state"] not in task_intent.PENDING or task.keys() - declared
                    or task_intent.startup_recovery_history(task)):
                raise TaskGraphError("unregistered task has unexpected execution or request evidence")
        summary["unregistered_members"] += len(added)
    slots = legacy_ledger.check_projection(conn, root, snap, summary=summary)
    for request in sorted({task["request_id"] for task in snap.tasks}):
        # 使用交付方的原始双摘要、项目、工作树及请求绑定检查，不回填、不重签。
        document_policy._baseline(root, data, path, entry, request)
    for task in snap.tasks:
        slot = slots.get(task["id"])
        detached = None
        reason = task.get("withdrawal", {}).get("reason", "")
        if task["state"] == "STOP_REQUESTED" and reason.startswith("detach:"):
            if not legacy_ledger.revoked(conn, data["pm"], path, task, row["sha"]):
                raise TaskGraphError("missing detachment fence")
            before = admission_cli._sha(reason.removeprefix("detach:"))
            _, task = project_recovery._preimage(index, snap, task, before, hold=True)
            if (task["state"] != "RUNNING" or not task.get("agent_ref") or task.get("agent_retired")
                    or task.get("native_creation_host") not in ("codex", "claude")):
                raise TaskGraphError("missing detached writer binding")
            detached = conn, task.get("task_revision")
        elif (slot is None and task["task_type"] == "writer" and task["state"] in ("DECLARED", "BLOCKED", "READY")
              and task["state"] == task.get("claim_prior_state") and "agent_ref" not in task
              and task.get("native_creation_host") in ("codex", "claude")
              and task["id"] not in entry.get("claims", {})):
            # 旧版释放后新槽没有领取权。核对本代封存和前像，不把来源痕迹当作当前领取。
            owner, before = legacy_ledger.released_preimage(conn, data["pm"], path, task)
            if owner == data["pm"]:
                raise TaskGraphError("missing original claim in releasing PM slot")
            original = index.parent.parent / owner / index.name
            with private_storage.state_directory(original.parent, create=False):
                project_recovery._preimage(original, snap, task, before, hold=False)
            continue
        _source(root, index, entry, path, task, slot, verify_source, summary, detached=detached)


@contextmanager
def upgrade_guard(verify_source, *, expected_home=None):
    """只读冻结在办池，调用方在上下文内发布指针。任何异常都必须保留原运行时。"""
    from lib.harness.dispatch import legacy_index, private_storage, legacy_ledger
    from lib.runtime.platform_fs import directory_lock

    # 以候选实际运行时的路径解析结果反查入口预期，拒绝从覆盖变量或历史共享目录验空。
    home = private_storage.state_home()
    if expected_home is not None and home != expected_home:
        raise RuntimeError("候选历史记录位置与宿主插件数据目录不一致")
    projects = home / "projects"
    summary = {"state_version": STATE_VERSION, "registrations": 0, "missing_acceptance_slots": 0,
               "occupied_executions": 0, "leases": 0, "fixed_entry_claims": 0, "unregistered_members": 0}
    with ExitStack() as stack:
        try:
            directory = stack.enter_context(private_storage.state_directory(projects, create=False))
        except FileNotFoundError:
            if (expected_home is not None or private_storage.STATE_HOME_ENV in os.environ) and not home.is_dir():
                raise RuntimeError("configured historical state home is missing")
            yield summary
            return
        # 新槽登记共用 projects 锁。原 029 的既有项目还受项目槽锁、PM 锁及 SQLite
        # 读事务保护。所有 flock 立即失败，不在反向锁序等待写者或替其执行恢复。
        stack.enter_context(directory_lock(projects, "runtime-upgrade"))
        for key in sorted(os.listdir(directory)):
            project = projects / key
            location = key
            try:
                if not legacy_index.PM_SLOT_RE.fullmatch(key):
                    raise RuntimeError("invalid project pool key")
                stack.enter_context(private_storage.state_directory(project, create=False))
                stack.enter_context(directory_lock(project, "pm-task-pool-init", shared=True))
                root, conn, rows = stack.enter_context(legacy_ledger.upgrade_inventory(project, summary=summary))
                for owner, group in groupby(rows, key=lambda row: row["owner"]):
                    selected = list(group)
                    location = f"{root} / PM {owner}"
                    index, data = stack.enter_context(legacy_index.upgrade_index(
                        root, owner, {row["path"] for row in selected}))
                    for row in selected:
                        location = row["path"]
                        _check_record(root, conn, index, data, row, verify_source, summary)
                        summary["registrations"] += 1
            except (ValueError, RuntimeError, OSError, KeyError, TypeError, AttributeError, IndexError) as exc:
                raise RuntimeError(f"历史记录切换预检失败 [{location}] {exc}") from exc
        yield summary
