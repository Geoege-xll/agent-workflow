"""任务图的显式记录操作；不派发、不运行测试、不生成批准或 QA 结论。

只处理 PM 已决定的局部变更，复用现有图校验器。文件指纹是字节身份，不是行为
正确性的证据；固定机械操作集中在这里，避免每次任务再生成一组临时 Python。
"""

from __future__ import annotations

import copy
from contextlib import ExitStack, contextmanager
import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import stat
import tempfile
from typing import Any, Callable
import unicodedata
from lib.harness.task_graph.solution_confirmation import (
    EXECUTING_OR_DELIVERED, bind_decisions, decision_gates, record_approvals,
)

from lib.hosts.dispatch_contract import DEFAULT_DISPATCH, DispatchPolicy
from lib.hosts.handoff import (
    HandoffPolicy, SCRATCH_SLOT_RE, SYSTEM_HANDOFF,
    project_scratch_base as _project_scratch_base, validated_scratch_slot as _validated_scratch_slot,
)
from lib.harness.task_graph import task_intent
from lib.harness.task_graph.writer_prerequisites import recheck_visual_publication, record_visuals, require_writer

from lib.harness.dispatch.continuation import active as _running, check_binding
from lib.runtime.safe_text import read_file
from lib.harness.task_graph.model import TaskGraphError, SATISFIED_DEPENDENCY_STATES, exclusive_paths
from lib.runtime.task_sources import PLUGIN_ENV, project_root, read_builtin_source, validate_task_source
from lib.documents.standard_paths import builtin_source_path


SET_FIELDS = frozenset({
    "controlled_document_projection",
    "agent_ref", "agent_retired", "handoff_assessment",
    "state", "owned_paths", "semantic_locks", "input_contracts", "output_contracts",
    "acceptance_evidence", "verification_commands", "controlled_document_access", "solution_decisions",
})
APPEND_FIELDS = SET_FIELDS - {"controlled_document_projection", "state", "controlled_document_access", "agent_ref", "agent_retired", "handoff_assessment", "solution_decisions"}
COMPLETED_STATES = {"BUILD_VERIFIED", "QA_SCOPE_READY", "QA", "QA_PASSED", "RESULT_VERIFIED"}
QA_STANDARDS_SUPPLEMENT_PREFIX = "QA standards supplement: "


def qa_supplement_receipts(task):
    if task.get("task_type") != "qa":
        return []
    return [item for item in task.get("acceptance_evidence", [])
            if isinstance(item, str) and item.startswith(QA_STANDARDS_SUPPLEMENT_PREFIX)]


def digest(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """所有任务记录入口拒绝嵌套对象中的重复键，避免后一项静默覆盖前一项。"""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise TaskGraphError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def decode(body: bytes | str) -> Any:
    """原始记录必须是 UTF-8；查询入口已读取的文字沿用同一套 JSON 字段检查。"""
    text = body.decode("utf-8") if isinstance(body, bytes) else body
    return json.loads(text, object_pairs_hook=_unique_object)


def record_path(path: Path, *, root: Path | None = None) -> Path:
    """获取当前权威的物理定位；调用方仍用原定位标识任务和回执。"""
    from lib.harness.dispatch.historical_evidence import record_storage

    return record_storage(path.absolute(), root=root)


def same_record(left: Path, right: Path) -> bool:
    if str(left) == str(right):
        return True
    try:
        return record_path(left).samefile(record_path(right))
    except FileNotFoundError:
        return False


def read_record(path: Path, *, root: Path | None = None) -> bytes:
    body = read_file(record_path(path, root=root))
    if body is None:
        raise TaskGraphError(f"missing record: {path}")
    return body


def _identity(path: Path) -> tuple[int, ...]:
    info = path.lstat()
    return (info.st_dev, info.st_ino, stat.S_IMODE(info.st_mode), info.st_size,
            info.st_mtime_ns, info.st_ctime_ns, info.st_nlink)


@contextmanager
def _publication_lock(path: Path):
    """同目录的协作写者互斥，不创建锁文件；无法取得锁时拒写而不是降级裸写。

    目录 fd 不随目标文件替换而失效，进程退出时锁自动释放。此锁仅约束使用本工具
    的协作写者，不宣称能阻止外部编辑器对旧 inode 或目标路径的非协作写入。
    """
    try:
        import fcntl
    except ImportError as exc:
        raise TaskGraphError("record publication requires supported directory advisory locking") from exc
    descriptor = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                         | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise TaskGraphError("record directory is busy or advisory locking is unavailable; do not retry blindly") from exc
        yield
    finally:
        os.close(descriptor)


def historical_fail_operation(patch: dict | None):
    changes = patch.get("tasks") if isinstance(patch, dict) else None
    if not isinstance(changes, dict):
        return None
    for task_id, operations in changes.items():
        if isinstance(operations, dict) and "recover_historical_fail" in operations:
            if set(patch) != {"tasks"} or len(changes) != 1 or set(operations) != {"recover_historical_fail"}:
                raise TaskGraphError("recover_historical_fail must be the only operation for one Reviewer")
            return task_id, operations["recover_historical_fail"]
    return None


def publish(path: Path, body: bytes, expected: str, *, root: Path | None = None,
            task_update: dict | None = None, bound_export: dict | None = None,
            policy: DispatchPolicy = DEFAULT_DISPATCH,
            recheck_pm_approval: Callable[[], None] | None = None,
            recovery=None) -> bool:
    """持协作锁核对旧指纹，再以原子替换发布；读者只见完整旧文件或新文件。

    不移走正式文件、不创建硬链接或常驻锁文件。PM 是该记录的单一写入者；
    手工编辑应暂停此文件的自动更新。已检测冲突拒写，但非协作写者在最后检查
    与替换间的竞态不在保证范围内，也不承诺文件系统断电后的事务持久性。
    """
    from lib.harness.dispatch.legacy_records import original_locator
    from lib.harness.dispatch.historical_evidence import published_record_path
    from lib.harness.qa.foundation import validate_publication
    from lib.harness.task_graph.shared_solution_records import publication

    logical = original_locator(path.absolute(), root=root)
    path = published_record_path(logical, root=root)
    initial = read_file(path)
    historical_fail = historical_fail_operation(task_update)
    with ExitStack() as locks:
        if historical_fail is not None:
            from lib.harness.dispatch.historical_evidence import registered_task_reader
            from lib.harness.qa.foundation import historical_fail_evidence, historical_fail_target
            from lib.harness.task_graph.cli import _execute
            from lib.hosts.factory import packaged_host

            if root is None or initial is None:
                raise TaskGraphError("historical QA FAIL requires the registered authoritative original graph")
            task_id, proof = historical_fail
            pm_id, request_id = historical_fail_target(proof)
            if packaged_host() not in (None, "codex"):
                raise TaskGraphError("historical QA FAIL requires the original Codex host")
            # 池锁必须先于原记录发布锁，沿用登记与领取的顺序。原件及证据仍在
            # 下面的 CAS 锁内复核，观察到的旧 SHA 不能覆盖并发更新。
            target = {"record": str(logical), "request_id": request_id, "task_id": task_id}
            validate_snapshot = None
            if "standards_sources" in proof:
                def validate_snapshot(graph, file):
                    # 从池锁内按期望 SHA 读取的原件取得规范叶，普通准入无需读历史证据。
                    _, catalog = historical_fail_evidence(graph, proof, file)
                    _execute("ready", graph, root=root, record_path=file, builtin_catalog=catalog)

            registered = locks.enter_context(registered_task_reader(root, pm_id, target,
                                                                   validate_snapshot=validate_snapshot))
            snapshot, _ = registered(expected)
            if not same_record(Path(snapshot.descriptor["path"]), logical):
                raise TaskGraphError("historical QA FAIL requires the exact registered original")
        locks.enter_context(publication(logical, initial, body, physical=path))
        if published_record_path(logical, root=root) != path:
            raise TaskGraphError(f"record authority changed during publication: {logical}")
        before = read_file(path)
        actual = "missing" if before is None else digest(before)
        if expected != actual:
            raise TaskGraphError(f"record fingerprint changed: {path}; expected {expected}, got {actual}")
        if before == body:
            return False
        identity = _identity(path) if before is not None else None
        # 发布锁内复核本轮新结算的独立证据，拒绝把待覆盖记录用作自己的完成证据。
        # 普通发布与历史收据不新增扫描；纯 update 仍不持有隐式输出路径。
        from lib.harness.settlement.result import validate_new_settlement_sources
        if before is not None and task_update is None:
            # 普通 publish 同时服务导出工件；已有 Light 权威或 Full 图的撤回标记和
            # 修订合同只通过有 CAS 的 update 演进。非任务文件沿用原始字节发布合同。
            def authoritative_tasks(raw):
                try:
                    record = decode(raw)
                except (ValueError, UnicodeError):
                    return {}
                if not isinstance(record, dict) or record.get("schema_version") != 2:
                    return {}
                rows = record.get("tasks")
                if isinstance(record.get("task"), dict) and record["task"].get("workflow_level") == "Light":
                    rows = [record["task"]]
                if not isinstance(rows, list):
                    return {}
                return {row["id"]: row for row in rows if isinstance(row, dict) and isinstance(row.get("id"), str)}
            previous = authoritative_tasks(before)
            if previous:
                current = authoritative_tasks(body)
                for task_id in previous.keys() | current.keys():
                    older, newer = previous.get(task_id, {}), current.get(task_id, {})
                    if qa_supplement_receipts(older) != qa_supplement_receipts(newer):
                        raise TaskGraphError("QA supplement receipts require the original FAIL")
                    if older != newer and task_intent.RECORD_FIELDS.intersection(older.keys() | newer.keys()):
                        raise TaskGraphError("existing withdrawal or revision requires authoritative update")
                    if older and newer and older != newer and (not bound_export or newer.get("agent_ref") != bound_export):
                        # task --output 同样可以 CAS 覆盖已有 Light 文件。若目标就是
                        # 原件，不可借未核实的输入补绑历史别名。真正已绑定的权威原件
                        # 仍可把同一身份同步到之前导出的交接包；已领取的原件由上方保护。
                        policy.guard_public_update(older, {"set": newer})
        validate_new_settlement_sources(path, before, body, read=read_record, decode=decode)
        if historical_fail is not None:
            from lib.harness.task_graph.cli import _execute

            rechecked = update(decode(before), task_update, root, lambda command, graph: _execute(
                command, graph, root=root, record_path=logical), record_sha=expected, original_path=logical)
            if decode(body) != rechecked:
                raise TaskGraphError("historical QA FAIL changed before publication")
        validate_publication(logical, before, body, root=root,
                             historical_task_id=historical_fail[0] if historical_fail is not None else None)
        if task_update and "supplement_qa_standards" in task_update:
            proof = task_update["supplement_qa_standards"]
            if any(same_record(Path(proof[field]["path"]), logical) for field in ("task_pack", "handoff")):
                raise TaskGraphError("standards supplement requires independent original QA evidence")
            prior, next_value = decode(before), decode(body)
            if "task" in prior:
                from lib.harness.task_graph.cli import pack_snapshot
                prior, next_value = pack_snapshot(prior), pack_snapshot(next_value)
            if next_value != _supplement_qa_standards(prior, proof, root):
                raise TaskGraphError("standards supplement changed before publication")
        if task_update:
            proofs = {key: ops["rework_from_qa"] for key, ops in task_update.get("tasks", {}).items()
                      if "rework_from_qa" in ops}
            if proofs:
                # 和原子 PASS 一样，在正式发布锁内重读 FAIL、实际范围与原始包。
                # 一份 FAIL 可覆盖多个 Writer，逐项都用更新前的同一图复查。
                from lib.harness.qa.foundation import return_writer_for_rework
                original = decode(before)
                for task in original["tasks"]:
                    if task["id"] in proofs:
                        return_writer_for_rework(original, copy.deepcopy(task), proofs[task["id"]], root=root, record_path=logical)

        recheck_visual_publication(before, body, root)
        if root is not None and task_update and before is not None:
            from lib.harness.dispatch.historical_evidence import preserve_receipts
            from lib.harness.dispatch.writer_to_qa import verify_publication
            from lib.harness.settlement import closeout

            previous, current = decode(before), decode(body)
            verify_publication(root, logical, previous, current, actual, digest(body))
            if previous.get(closeout.FIELD) != current.get(closeout.FIELD):
                closeout.preserve_manifest_items(root, logical, previous, current)
            preserve_receipts(root, logical, current, previous)
            if historical_fail is not None:
                from lib.harness.dispatch.legacy_records import is_temporary_original, preserve_original
                from lib.harness.qa.foundation import historical_fail_references

                for reference in historical_fail_references(historical_fail[1]).values():
                    source = Path(reference["path"])
                    if is_temporary_original(root, source):
                        preserve_original(root, source, reference["sha256"])
        mode = identity[2] if identity else 0o600
        descriptor, raw = tempfile.mkstemp(prefix=f".{path.name}.workflow-", dir=path.parent)
        temporary = Path(raw)
        try:
            with os.fdopen(descriptor, "wb") as output:
                output.write(body)
                os.fchmod(output.fileno(), mode)
                output.flush()
                os.fsync(output.fileno())
            if read_file(path) != before or (identity is not None and _identity(path) != identity):
                raise TaskGraphError(f"record changed before publication: {path}")
            from lib.harness.dispatch import legacy_ledger
            recheck = (task_update or {}).get("replan", {}).get("recheck_writers")
            with legacy_ledger.publication(root, logical, path, before, body, export=task_update is None,
                                             recovery=recovery, recheck=bool(recheck)):
                # 验证及等待发布锁期间也可能恢复出新分段。只在即将替换原件时
                # 核对接手授权依据，变化则保留原件并沿原有账本路径撤销预留。
                if recheck_pm_approval is not None:
                    recheck_pm_approval()
                os.replace(temporary, path)
                if logical != path:
                    with _scratch_directory(path.parent) as parent:
                        os.fsync(parent)
        finally:
            temporary.unlink(missing_ok=True)
    return True


def _object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TaskGraphError(f"{label} must be an object")
    return value


def _append(target: dict[str, Any], field: str, values: Any) -> None:
    """有序去重追加，不截断其他已批准内容，也不默认新建缺失的合同字段。"""
    if not isinstance(values, list) or not isinstance(target.get(field), list):
        raise TaskGraphError(f"append {field} requires an existing array and array values")
    for value in values:
        if value not in target[field]:
            target[field].append(copy.deepcopy(value))


def _relative_file(root: Path, relative: str) -> Path:
    """指纹只读取明确列出的根内普通文件，不递归扫描依赖、worktree 或证据目录。"""
    if (not isinstance(relative, str) or not relative or "\\" in relative
            or Path(relative).is_absolute() or Path(relative).as_posix() != relative
            or ".." in Path(relative).parts):
        raise TaskGraphError(f"fingerprint path must be a normalized root-relative file: {relative!r}")
    path = root / relative
    for parent in path.parents:
        if parent == root:
            break
        if parent.is_symlink():
            raise TaskGraphError(f"fingerprint parent is a symlink: {parent}")
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise TaskGraphError(f"fingerprint target must be a single-link regular file: {path}")
    return path


def file_digest(root: Path, relative: str) -> str:
    path = _relative_file(root, relative)
    info = path.stat()
    hasher = hashlib.sha256()
    # 构建产物可以很大，流式读取；不解析或执行文件内容。
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(descriptor, "rb") as stream:
        opened = os.fstat(stream.fileno())
        if (opened.st_dev, opened.st_ino, opened.st_nlink) != (info.st_dev, info.st_ino, 1):
            raise TaskGraphError(f"fingerprint target changed while opening: {path}")
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    current = path.lstat()
    if (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_mode, 1) != (
            current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns, current.st_mode, current.st_nlink):
        raise TaskGraphError(f"fingerprint target changed while reading: {path}")
    return hasher.hexdigest()


def document_digest(root: Path, relative: str) -> str:
    """受控文档才可读取固定内置源，普通指纹 API 保持项目根和链接拒绝边界。

    判断顺序必须先做精确内置来源分类；不能凭 .agent-workflow 前缀、项目软链或
    外部 core_root 获得读取权限。项目索引、专项叶及其他文档仍使用 file_digest。
    """
    validate_task_source({}, root=root)
    if relative.startswith(".agent-workflow/"):
        raise TaskGraphError("obsolete .agent-workflow document source")
    if builtin_source_path(relative) is not None and PLUGIN_ENV in os.environ:
        return digest(read_builtin_source(relative))
    return file_digest(root, relative)


def fingerprints(root: Path, manifest: Any, selected: list[str]) -> dict[str, Any]:
    """列表生成指纹，已有映射核对指纹；可直接选择既有回执字段而无需改写回执。"""
    root = project_root(root)
    if selected:
        document = _object(manifest, "fingerprint receipt")
        manifest = {}
        for field in selected:
            for path, expected in _object(document.get(field), f"receipt.{field}").items():
                if path in manifest and manifest[path] != expected:
                    raise TaskGraphError(f"conflicting expected fingerprints: {path}")
                manifest[path] = expected
    if not isinstance(manifest, (list, dict)) or not manifest:
        raise TaskGraphError("fingerprint input must be a non-empty path array or expected SHA-256 map")
    if isinstance(manifest, dict) and any(
            not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value)
            for value in manifest.values()):
        raise TaskGraphError("expected fingerprints must be lowercase SHA-256 values")
    values = {name: file_digest(root, name) for name in manifest}
    changed = [name for name, value in values.items() if isinstance(manifest, dict) and manifest[name] != value]
    # 核对现有回执只返回摘要，避免把上千条已有指纹再送回模型；新建清单才输出映射。
    result = {"matched": not changed, "checked": len(values), "changed": changed}
    if isinstance(manifest, list):
        result["fingerprints"] = values
    return result


def _documents(task: dict[str, Any]) -> list[dict[str, Any]]:
    """在做局部文档操作前检查容器，坏补丁按输入错误报告而不是抛出内部异常。"""
    access = _object(task.get("controlled_document_access", {}), "controlled_document_access")
    documents = access.get("documents", [])
    if not isinstance(documents, list) or any(not isinstance(doc, dict) or not isinstance(doc.get("path"), str) for doc in documents):
        raise TaskGraphError("controlled_document_access.documents must contain document objects")
    return documents


def _document_contract(task: dict[str, Any]) -> Any:
    """读取说明不是功能合同；仅忽略 reason，仍比较范围、规则、指纹和读取方式。

    新需求必须落在真实输入／输出等合同中，不能藏在 reason 里取得完成态豁免。
    查询定位、文档增删等其他变化仍按原有合同变更处理，不扩大本次例外。
    """
    access = task.get("controlled_document_access")
    if access is None:
        return None
    result = copy.deepcopy(_object(access, "controlled_document_access"))
    result["documents"] = [{key: value for key, value in document.items() if key != "reason"}
                           for document in _documents(task)]
    return result


def _completed(task: dict[str, Any]) -> bool:
    # 显式 QA 节点的 QA 是正在审查，不是已完成；重审可回到 QA／RUNNING。
    return task["state"] in COMPLETED_STATES and not _running(task)


def _supplement_qa_standards(payload: dict[str, Any], value: Any, root: Path | None) -> dict[str, Any]:
    """只从当前同一位 Reviewer 的正式 FAIL 推导漏派条款，保留原审批、锁和历史。"""
    from lib.delivery.native_handoff import decode_handoff_json
    from lib.delivery.qa_handoff_cli import validate_qa_handoff
    from lib.harness.qa.foundation import _evidence_bytes, _json_digest, is_full_reviewer, is_light_reviewer, light_review_evidence
    from lib.harness.task_graph.fields import is_within
    from lib.documents.validate_project_docs import STANDARD_RULE_RE

    fields = {"reviewer_id", "task_pack", "handoff"}
    if not isinstance(value, dict) or set(value) != fields or root is None:
        raise TaskGraphError("supplement_qa_standards requires the original Reviewer and two byte references")
    result = copy.deepcopy(payload)
    tasks = {task["id"]: task for task in result["tasks"]}
    qa = tasks.get(value["reviewer_id"]) if isinstance(value["reviewer_id"], str) else None
    light = is_light_reviewer(qa) if qa else False
    if (not qa or not (light or is_full_reviewer(qa)) or qa["state"] != "FAILED" or not qa.get("agent_ref")
            or qa.get("agent_retired") or not qa.get("qa_failed_pack_fingerprint") or qa.get("request_receipt")):
        raise TaskGraphError("standards supplement requires the same current independent failed Reviewer")
    if light:
        proof = {key: value[key] for key in ("task_pack", "handoff")}
        if proof != qa.get("qa_failure_receipt"):
            raise TaskGraphError("standards supplement requires the exact latest registered Light QA FAIL")
        handoff, scope = light_review_evidence(payload, qa, proof, verdict="FAIL", root=root, replay=True)
        if scope != qa["qa_result_scope"]:
            raise TaskGraphError("standards supplement requires the unchanged Light QA FAIL review scope")
    else:
        bodies = _evidence_bytes(value)
        pack = decode(bodies["task_pack"])
        if not isinstance(pack, dict) or _json_digest(pack) != qa["qa_failed_pack_fingerprint"]:
            raise TaskGraphError("standards supplement requires the exact latest failed QA pack")
        handoff = decode_handoff_json(bodies["handoff"])
        if not isinstance(handoff, dict):
            raise TaskGraphError("standards supplement requires the original structured FAIL handoff")
        validate_qa_handoff(handoff, bodies["task_pack"])
        ref = handoff["handoff_ref"]
        if (handoff["audit_result"] != "FAIL" or ref["agent_ref"] != qa["agent_ref"]
                or ref["agent_alias"] != qa["agent_alias"] or ref["request_id"] != qa["request_id"]
                or ref["task_id"] != qa["id"] or pack.get("qa_checkpoint", {}).get("kind") not in ("request", "batch")
                or ("qa_scope_ref" in qa and handoff["review_method"]["scope_ref"] != qa["qa_scope_ref"])):
            raise TaskGraphError("standards supplement requires the same Reviewer's original request FAIL")
    contract = result["standards_contract"]
    coverage = handoff["standards_policy_coverage"]
    if any(coverage[key] != contract[key] for key in ("index_path", "index_fingerprint", "root")):
        raise TaskGraphError("standards supplement requires the unchanged standards authority")
    if contract["index_fingerprint"] is not None and document_digest(root, contract["index_path"]) != contract["index_fingerprint"]:
        raise TaskGraphError("standards supplement index changed since the failed review")

    def identity(path):
        return builtin_source_path(path) or path

    leaves = {identity(leaf["path"]): leaf for leaf in contract["leaves"]}
    owners = {rule: source for source, leaf in leaves.items() for rule in leaf["rule_ids"]}
    access = qa.get("controlled_document_access")
    if access is None:
        if light:
            raise TaskGraphError("standards supplement requires the existing Light QA project adapter")
        adapters = {tasks[writer]["controlled_document_access"]["adapter"]
                    for writer in pack["qa_checkpoint"]["writer_ids"]
                    if writer in tasks and tasks[writer].get("controlled_document_access")}
        if len(adapters) != 1:
            raise TaskGraphError("standards supplement requires one existing reviewed project adapter")
        access = qa["controlled_document_access"] = {"adapter": adapters.pop(), "documents": []}
    documents = {identity(doc["path"]): doc for doc in access["documents"]}
    selected = ({rule for leaf in leaves.values() for rule in leaf["rule_ids"]} if light
                else set(coverage["task_pack_rule_ids"]))
    authenticated_sources = {}
    missing = []
    added_rules = {}
    for check in coverage["rule_checks"]:
        rule = check["rule_id"]
        if rule in selected or check["disposition"] == "not_applicable":
            continue
        source = identity(check["source_path"])
        leaf = leaves.get(source)
        if (leaf is None or leaf["domain"] != check["domain"]
                or leaf["content_fingerprint"] != check["source_fingerprint"]
                or owners.get(rule, source) != source):
            raise TaskGraphError("standards supplement must use the same already-declared source for " + rule)
        if source not in authenticated_sources:
            builtin = builtin_source_path(source)
            if builtin is None:
                raw = read_file(root / source)
            elif PLUGIN_ENV in os.environ:
                raw = read_builtin_source(builtin)
            else:
                raw = read_file(Path(__file__).resolve().parents[3] / builtin)
            if raw is None or digest(raw) != leaf["content_fingerprint"]:
                raise TaskGraphError("standards supplement source bytes changed: " + source)
            authenticated_sources[source] = STANDARD_RULE_RE.findall(raw.decode("utf-8"))
        matches = [severity for rule_id, severity in authenticated_sources[source] if rule_id == rule]
        if matches != [check["severity"]]:
            raise TaskGraphError("standards supplement rule or severity differs from source: " + rule)
        doc = documents.get(source)
        if doc is None:
            doc = {"path": leaf["path"], "content_fingerprint": leaf["content_fingerprint"], "mode": "targeted",
                   "reason": ("Recheck the same request against the applicable clauses that the original "
                              "independent review identified as missing from the assignment."),
                   "rule_ids": [], "sections_or_queries": [], "applies_to": []}
            documents[source] = doc
            access["documents"].append(doc)
        if doc["mode"] == "skip" or doc["content_fingerprint"] != leaf["content_fingerprint"]:
            raise TaskGraphError("standards supplement cannot replace a skipped or stale Reviewer source")
        if rule in doc["rule_ids"]:
            continue
        if rule not in leaf["rule_ids"]:
            leaf["rule_ids"].append(rule)
            # 漏派给 QA 的规则可能早已属于同一规范叶。只记经本次 FAIL 核实、
            # 确实首次追加到 Full 原图的条款，不能从补录回执的全部 rule_ids 反推。
            if not light:
                added_rules.setdefault(leaf["path"], []).append(rule)
        doc["rule_ids"].append(rule)
        if light:
            required = contract[f"required_{leaf['domain']}_rule_ids"]
            if rule not in required:
                required.append(rule)
        if doc["mode"] == "targeted" and check["source_anchor"] not in doc["sections_or_queries"]:
            doc["sections_or_queries"].append(check["source_anchor"])
        for path in check["affected_paths"]:
            if not any(is_within(path, declared) for declared in doc["applies_to"]):
                doc["applies_to"].append(path)
        missing.append(rule)
    if not missing:
        raise TaskGraphError("original FAIL does not identify any remaining omitted applicable standards")
    # 按原证据引用持久保留同轮 FAIL，而不是把补录自身登记成新结论。
    receipt = {key: value[key] for key in ("task_pack", "handoff")} | {"rule_ids": sorted(missing)}
    if added_rules:
        receipt["added_rules"] = added_rules
    qa.setdefault("acceptance_evidence", []).append(QA_STANDARDS_SUPPLEMENT_PREFIX + json.dumps(
        receipt, ensure_ascii=False, sort_keys=True))
    return result


def _update_active_locks(payload: dict, result: dict, root=None, original_path=None) -> None:
    """只移除旧任务实际持有的锁。只读范围不吞掉同名外部锁，旧版租约按原领取保留。"""
    from lib.harness.dispatch import legacy_ledger

    previous = [task for task in payload["tasks"] if _running(task)]
    current = [task for task in result["tasks"] if _running(task)]
    old_paths = set(payload.get("active_paths", []))
    legacy = {}
    if (root and original_path and any(task["task_type"] != "writer" and old_paths.intersection(task["owned_paths"])
                                      for task in previous) and legacy_ledger.available(root)):
        with legacy_ledger.connect(root) as conn:
            for task in previous:
                if task["task_type"] != "writer":
                    legacy[task["id"]] = legacy_ledger.leased_paths(conn, original_path, task)

    def paths(tasks):
        return {name for task in tasks for name in legacy.get(task["id"], exclusive_paths(task))}

    old_locks = set(payload.get("active_semantic_locks", []))
    result["active_paths"] = sorted((old_paths - paths(previous)) | paths(current))
    result["active_semantic_locks"] = sorted(
        (old_locks - {lock for task in previous for lock in task["semantic_locks"]})
        | {lock for task in current for lock in task["semantic_locks"]})


def preview_replan(payload, patch, root, validate, *, record_sha, original_path, check_replan=None):
    """预检通过才返回可提交补丁；复用 update 的整图校验，完全不进入发布路径。"""
    if not isinstance(patch, dict) or set(patch) != {"replan"} or "task" in payload:
        raise TaskGraphError("update --dry-run requires an exclusive replan on the authoritative Full graph")
    from lib.harness.feedback.replan import prepare_preview

    prepared, diagnostics = prepare_preview(payload, patch["replan"], root)
    report = {"status": "blocked", "sha256": record_sha, "diagnostics": diagnostics}
    if any(item["status"] == "error" for item in diagnostics):
        return report
    normalized = {"replan": prepared}
    try:
        update(payload, normalized, root, validate, record_sha=record_sha, original_path=original_path,
               check_replan=check_replan)
    except TaskGraphError as exc:
        diagnostics.append({"field": "replan", "status": "error", "message": str(exc)})
        return report
    return {**report, "status": "validated", "patch": normalized}


def update(payload: dict[str, Any], patch: Any, root: Path | None,
           validate: Callable[[str, dict[str, Any]], dict[str, Any]], *,
           record_sha: str | None = None, original_path: Path | None = None, native_predecessor=None, check_replan=None) -> dict[str, Any]:
    """只记录 PM 明示的任务修订或对当前方案的用户批准，不推导依赖、角色与 QA 策略。"""
    patch = _object(patch, "update patch")
    changes = patch.get("tasks", {})
    if isinstance(changes, dict) and any(isinstance(operation, dict) and "settle" in operation
                                         for operation in changes.values()):
        selected_root = project_root(root)
        marker = selected_root / ".agent-workflow/runtime.json"
        if ("runtime_binding" in payload or marker.exists() or marker.is_symlink()
                or any(name in os.environ for name in ("AGENT_WORKFLOW_RUNTIME_BINDING", "AGENT_WORKFLOW_PROJECT_ROOT",
                                                       "AGENT_WORKFLOW_CONFIG_PATH", "AGENT_WORKFLOW_CORE_ROOT"))):
            raise TaskGraphError("3.0 settlement rejects central runtime_binding and bridge context")
    # 在验证补丁和刷新文档之前拒绝退役来源。
    validate_task_source(payload, root=root)
    historical_fail = historical_fail_operation(patch)
    if historical_fail is not None:
        # 独占恢复仅修改原 Reviewer 的失败记录及自己的锁，避免使其他请求的旧证据失效。
        from lib.harness.qa.foundation import historical_fail_evidence, recover_historical_fail
        from lib.harness.task_graph.cli import _execute

        if root is None or original_path is None or record_sha is None:
            raise TaskGraphError("historical QA FAIL requires the authoritative original graph and SHA")
        task_id, proof = historical_fail
        bodies, catalog = historical_fail_evidence(payload, proof, original_path)
        _execute("validate", payload, root=root, builtin_catalog=catalog)
        result = copy.deepcopy(payload)
        task = next((row for row in result["tasks"] if row["id"] == task_id), None)
        if task is None:
            raise TaskGraphError(f"unknown task ID: {task_id}")
        task.update(recover_historical_fail(payload, task, proof, bodies, root=root, record_path=original_path,
                                            record_sha=record_sha, builtin_catalog=catalog))
        task["qa_review_revision"] += 1
        _update_active_locks(payload, result, root, original_path)
        _execute("validate", result, root=root, builtin_catalog=catalog)
        return result
    if "supplement_qa_standards" in patch:
        if set(patch) != {"supplement_qa_standards"}:
            raise TaskGraphError("standards supplement must be a separate original-graph update")
        result = _supplement_qa_standards(payload, patch["supplement_qa_standards"], root)
        validate("validate", result)
        return result
    choice_ops = set(patch) & {"approve_solutions", "revoke_solutions", "approve_visuals"}
    if set(patch) - {"tasks", "capacity", "refresh_documents", "integrations", "replan"} - choice_ops:
        raise TaskGraphError("update patch supports only tasks, capacity, refresh_documents, integrations, "
                             "replan, approve_solutions, revoke_solutions or approve_visuals")
    result = copy.deepcopy(payload)
    if "replan" in patch:
        if set(patch) != {"replan"}:
            raise TaskGraphError("replan must be a separate original-graph update")
        from lib.harness.feedback.replan import correct_plan
        correct_plan(result, patch["replan"], registered=check_replan is not None)
    if choice_ops:
        if len(patch) != 1:
            raise TaskGraphError("solution approval or revocation must be a separate update of the current decision")
        operation = next(iter(choice_ops))
        if operation == "approve_visuals":
            record_visuals(result, patch[operation], root)
        else:
            record_approvals(result, patch[operation], operation=operation)
    indexed = {task["id"]: task for task in result["tasks"]}
    old = {task["id"]: task for task in payload["tasks"]}
    changes = _object(patch.get("tasks", {}), "patch.tasks")
    changed_contracts = set()
    freezing_qa = set()
    revised_solution_gates = set()
    for task_id, operations in changes.items():
        if task_id not in indexed:
            raise TaskGraphError(f"unknown task ID: {task_id}")
        operations = _object(operations, f"patch.tasks.{task_id}")
        task = indexed[task_id]
        if "rework_from_qa" in operations:
            # 同一失败回执可涉及图内多项 Writer。按补丁前的同一快照逐项验真，
            # 在同一原图 CAS 内整体返回，任一角色、路径、证据不符均不写入。
            if set(patch) != {"tasks"} or not all(isinstance(entry, dict) and set(entry) == {"rework_from_qa"}
                                                 for entry in changes.values()):
                raise TaskGraphError("rework_from_qa requires a separate Writer rework update")
            from lib.harness.qa.foundation import return_writer_for_rework
            return_writer_for_rework(payload, task, operations["rework_from_qa"], root=root, record_path=original_path)
            continue
        intent = task_intent.CONTROL_OPS.intersection(operations)
        if intent:
            name = next(iter(intent))
            # 同一原图可原子标记多个任务撤回；其它确认和交付必须针对单项单独
            # 记录，不能在一个事务里先改约定、再伪造它已送达或已完成。
            grouped_withdraw = name == "withdraw" and all(isinstance(entry, dict) and set(entry) == {"withdraw"}
                                                         for entry in changes.values())
            if set(operations) != {name} or set(patch) != {"tasks"} or len(changes) != 1 and not grouped_withdraw:
                raise TaskGraphError("task intent requires an exclusive update")
            if name == "ack_revision":
                task_intent.check_delivery(payload, task)
                require_writer(payload, task, root)
            task_intent.apply_control(task, name, operations[name], record_sha=record_sha)
            continue
        if "revision_result" in operations:
            if set(patch) != {"tasks"} or len(changes) != 1:
                raise TaskGraphError("revision_result requires a separate single-task update")
            task_intent.check_delivery(payload, task)
            require_writer(payload, task, root)
        # 独立仅原型单包是新准入分支，从第一次原生派发开始就有领取回执。
        # 历史 Full 图及普通 Light 记录继续使用原更新协议。领取后正式结果仍由
        # ordinary_operations 检查宿主绑定；不能用普通 set 直接开工或从待派跳到交付。
        if (task["workflow_level"] == "Light" and payload.get("request_scope", {}).get(task["request_id"]) == "prototype_only"
                and isinstance(operations.get("set"), dict) and "agent_ref" not in task):
            fields = operations["set"]
            if ((isinstance(fields.get("state"), str) and fields["state"] in EXECUTING_OR_DELIVERED)
                    or "agent_ref" in fields and "claim_basis_sha256" not in task):
                raise TaskGraphError("standalone prototype dispatch requires a claim before native binding or delivery")
        full_reviewer = task["task_type"] == "qa" and task["workflow_level"] == "Full"
        update = operations.get("set")
        if task["task_type"] == "qa" and task["state"] == "FAILED" and (
                (isinstance(update, dict) and "controlled_document_access" in update) or "documents" in operations):
            raise TaskGraphError("failed Reviewer documents require supplement_qa_standards")
        resume = operations == {"set": {"state": "QA"}} or operations == {"set": {"state": "RUNNING"}}
        if full_reviewer and task.get("task_revision") and task.get("qa_result_scope") and resume and task["state"] in {"FAILED", "DECLARED"}:
            if set(patch) != {"tasks"} or len(changes) != 1:
                raise TaskGraphError("QA rework requires a separate update for the original Reviewer")
            from lib.harness.task_graph.cli import task_pack_with_review_scope
            # Foundation 与集成工作树使用既有检查点、实际内容及集成证明，不要求
            # 普通单仓才拥有的 freeze_qa_scope。普通冻结过期仍会在这个入口被拒绝。
            _, scope = task_pack_with_review_scope(payload, task_id, root=root, require_current_qa=True, record_path=original_path)
            if not task_intent.reopen_changed_review(task, old[task_id], scope):
                raise TaskGraphError("QA rework requires a changed review scope and its original Reviewer")
        operations = task_intent.ordinary_operations(task, operations)
        failing = full_reviewer and operations.get("set", {}).get("state") == "FAILED" and _running(old[task_id])
        failed_pack = False
        current_frozen_review = False
        if failing and task.get("agent_ref") and not task.get("agent_retired"):
            from lib.harness.qa.foundation import is_ordinary_reviewer
            current_frozen_review = (is_ordinary_reviewer(task) and "claim_basis_sha256" in task
                                     and "qa_scope_ref" in task)
            # 保留旧修订流程；正式领取的 Reviewer 在 Foundation 或隔离工作树的初审
            # 同样需要原包，以便把真实 FAIL 交还首次交付的原生 Writer。
            failed_pack = current_frozen_review or any(
                row["request_id"] == task["request_id"] and row["task_type"] == "writer"
                and (row.get("revision_result") or "claim_basis_sha256" in task and row.get("agent_ref"))
                for row in payload["tasks"])
        if failed_pack or full_reviewer and task.get("task_revision") and (failing or "accept_request" in operations):
            from lib.harness.task_graph.cli import task_pack_with_review_scope
            from lib.harness.qa.foundation import _json_digest
            # 普通 Full 补派也需要保存当轮冻结包。补派及 Writer 返工仍分别核对
            # 原包字节、正式 FAIL 和各自的权限；保存指纹不授权返工。
            pack, task["qa_result_scope"] = task_pack_with_review_scope(
                payload, task_id, root=root, require_current_qa=current_frozen_review, record_path=original_path)
            if failed_pack:
                task["qa_failed_pack_fingerprint"] = _json_digest(pack)
        if set(operations) - {"set", "append", "documents", "checkpoint", "settle", "accept_foundation", "record_qa_fail",
                              "accept_request", "accept_batch", "freeze_qa_scope", "record_qa_projection"}:
            raise TaskGraphError(f"unsupported task update operation: {task_id}")
        if "accept_batch" in operations:
            if (set(operations) != {"accept_batch"} or set(patch) != {"tasks"} or len(changes) != 1
                    or not task.get("qa_batch") or not _running(task) or not task.get("agent_ref")
                    or task.get("agent_retired")):
                raise TaskGraphError("batch acceptance requires the active original independent Reviewer")
            # 仅原生结算入口提供带权限的回执。后续发布锁还须复核私有封存和原包证据。
            task.setdefault("qa_batch_receipts", []).append(copy.deepcopy(operations["accept_batch"]))
            for field in ("qa_batch", "qa_scope_ref", "qa_scope_fingerprint", "qa_projection_baselines"):
                task.pop(field, None)
            task["state"] = "DECLARED"
        acceptance = set(operations) & {"accept_foundation", "accept_request"}
        if acceptance:
            if len(acceptance) != 1 or set(operations) != acceptance or set(patch) != {"tasks"} or len(changes) != 1:
                raise TaskGraphError("QA checkpoint acceptance must be the only operation for one task")
            from lib.harness.qa.foundation import accept
            operation = next(iter(acceptance))
            task.update(accept(payload, old[task_id], operations[operation], root=root, record_path=original_path,
                               kind="foundation" if operation == "accept_foundation" else "request"))
        if "record_qa_fail" in operations:
            if set(operations) != {"record_qa_fail"} or set(patch) != {"tasks"} or len(changes) != 1:
                raise TaskGraphError("record_qa_fail must be the only operation for one task")
            from lib.harness.qa.foundation import record_light_fail
            task.update(record_light_fail(payload, old[task_id], operations["record_qa_fail"], root=root,
                                          record_path=original_path))
        if "record_qa_projection" in operations:
            # PM 单独登记验收后的实际差异，不允许同一补丁替换受审合同、批准或回执。
            if len(operations) != 1 or set(patch) != {"tasks"} or len(changes) != 1:
                raise TaskGraphError("record_qa_projection must be the only operation for one task")
            from lib.harness.qa.foundation import current_request_receipt
            task["qa_projection"] = copy.deepcopy(operations["record_qa_projection"])
            from lib.harness.qa.projection import verify_projection
            verify_projection(result, task, project_root(root))
            if not current_request_receipt(result, task, root=root, record_path=original_path):
                raise TaskGraphError("QA projection does not reproduce the accepted request and exact document delta")
        if "freeze_qa_scope" in operations:
            # PM 必须先固定已见范围，再用独立操作验收回执，避免将自报审查范围
            # 与结论在同一次写入中升级为权威。
            if set(operations) != {"freeze_qa_scope"} or set(patch) != {"tasks"} or len(changes) != 1:
                raise TaskGraphError("freeze_qa_scope must be the only operation for one task")
            if "foundation_task_id" in task:
                from lib.harness.qa.foundation import valid_receipt
                if not valid_receipt(payload, old[task_id], root=root):
                    raise TaskGraphError("freeze_qa_scope requires a current Foundation checkpoint before final review")
            scope_input = operations["freeze_qa_scope"]
            if task["task_type"] == "qa" and task["workflow_level"] == "Light":
                from lib.harness.qa.foundation import light_scope_fingerprint
                if task.get("agent_retired") or not (_running(task) or task["state"] in task_intent.PENDING | {"FAILED"}):
                    raise TaskGraphError("Light QA scope freeze requires a pending or original re-reviewable Reviewer")
                fingerprint = light_scope_fingerprint(scope_input, root=root)
                if task.get("qa_result_scope", fingerprint) != fingerprint:
                    raise TaskGraphError("Light QA scope differs from its registered FAIL; confirm the changed review before refreezing")
                prior = task.get("qa_scope_fingerprint")
                if prior is not None and prior != fingerprint:
                    task["qa_review_revision"] = task.get("qa_review_revision", 0) + 1
                task["qa_scope_ref"] = copy.deepcopy(scope_input)
                task["qa_scope_fingerprint"] = fingerprint
                continue
            task.pop("qa_projection_baselines", None)
            if isinstance(scope_input, dict) and "batch_writer_ids" in scope_input:
                from lib.harness.qa.batches import selection
                if set(scope_input) != {"batch_writer_ids", "scope_ref"} or task.get("agent_retired"):
                    raise TaskGraphError("invalid batch scope or retired Reviewer")
                selected = selection(result, task, scope_input["batch_writer_ids"])
                if _running(task) and selected != task.get("qa_batch"):
                    raise TaskGraphError("cannot replace an active QA batch")
                task["qa_batch"] = selected
                scope_input = scope_input["scope_ref"]
            elif "qa_batch" in task:
                if _running(task):
                    raise TaskGraphError("cannot replace an active QA batch")
                task.pop("qa_batch")
            from lib.harness.dispatch.document_projection import required_paths
            required = required_paths(project_root(root), result, task)
            if required and not (isinstance(scope_input, dict) and "projection_paths" in scope_input):
                scope_input = {"scope_ref": scope_input, "projection_paths": sorted(required)}
            if isinstance(scope_input, dict) and set(scope_input) == {"scope_ref", "projection_paths"}:
                from lib.harness.qa.projection import capture_baselines
                scoped_task = {**task, "qa_scope_ref": scope_input["scope_ref"]}
                task["qa_projection_baselines"] = capture_baselines(result, scoped_task, project_root(root),
                                                                    scope_input["projection_paths"])
                if required - task["qa_projection_baselines"].keys():
                    raise TaskGraphError("projection_paths must include every required document")
                scope_input = scope_input["scope_ref"]
            task["qa_scope_ref"] = copy.deepcopy(scope_input)
            freezing_qa.add(task_id)
        if "settle" in operations:
            # 结果态、证据引用与可选退休必须作为同一事实原子发布；拒绝同补丁
            # 修改范围或其他任务，避免先改约定再拿旧结果结算。CAS仍由原CLI统一发布。
            if set(operations) != {"settle"} or set(patch) != {"tasks"} or len(changes) != 1:
                raise TaskGraphError("settle must be the only operation for exactly one task")
            from lib.harness.settlement.result import settle_task
            task_intent.check_delivery(payload, task)
            task.update(settle_task(payload, old[task_id], operations["settle"],
                                    read=read_record, decode=decode))
        fields = _object(operations.get("set", {}), "task.set")
        additions = _object(operations.get("append", {}), "task.append")
        if set(fields) - SET_FIELDS or set(additions) - APPEND_FIELDS:
            raise TaskGraphError("task update attempts to modify a protected or unsupported field")
        if fields.get("state") == "QA_PASSED" and task["workflow_level"] == "Full":
            raise TaskGraphError("Full request QA_PASSED requires accept_request")
        if fields.get("state") == "QA_PASSED" and task["task_type"] == "qa":
            raise TaskGraphError("Light request QA_PASSED requires accept_request")
        if fields.get("state") == "RESULT_VERIFIED":
            raise TaskGraphError("RESULT_VERIFIED requires the evidence-bound settle operation")
        if (task["task_type"] in {"read_only", "evidence"} and "state" in fields
                and fields["state"] != old[task_id]["state"]
                and isinstance(fields["state"], str) and fields["state"] in SATISFIED_DEPENDENCY_STATES):
            # 只读/证据任务不能借 Writer 的成功值绕开本轮证据结算。
            raise TaskGraphError("new read_only/evidence completion requires settle")
        for field, value in fields.items():
            if field == "agent_ref":
                # 在套用状态变更之前检查旧记录，身份不是新派发或完成态的凭据。
                check_binding(old[task_id], value)
                if native_predecessor is not None:
                    task["native_predecessor"] = native_predecessor
            if field in APPEND_FIELDS and not isinstance(value, list):
                raise TaskGraphError(f"set {field} requires an array")
        if "solution_decisions" in fields:
            previous = old[task_id]
            selected = decision_gates({**previous, "solution_decisions": fields["solution_decisions"]})
            if selected == decision_gates(previous):
                # 列表顺序、历史记录不含字段与显式空列表都不改变权威，保持原合同
                # 字节就不会令已完成的实现、QA 范围或回执仅因重排而失效。
                fields = {key: value for key, value in fields.items() if key != "solution_decisions"}
        task.update(copy.deepcopy(fields))
        if "solution_decisions" in fields:
            # 只重建 PM 显式重选的方案依赖，绝不开放 set.gates 改写需求、视觉或例外。
            # 已执行的 Writer 需要先停回待执行状态再接收修订，防止新版本依赖旧轮写权限。
            if _running(task) or _completed(task):
                raise TaskGraphError("changed solution_decisions require an explicit pending state")
            revised_solution_gates.update(gate for gate in task["gates"] if gate.startswith("solution_approved"))
            task["gates"] = [gate for gate in task["gates"] if not gate.startswith("solution_approved")]
            bind_decisions(task)
        # 退役只使身份不可再次执行，不证明底层已经停止；保留当前活动态与锁。
        # 拒绝复活和true→false，不能靠同补丁改状态绕过不可逆约束。
        if old[task_id].get("agent_retired") and not task.get("agent_retired"):
            raise TaskGraphError("agent_retired cannot be cleared")
        if (task.get("agent_retired") and _running(task)
                and task["state"] != old[task_id]["state"]):
            raise TaskGraphError("retired task cannot re-enter execution")
        for field, values in additions.items():
            _append(task, field, values)
        documents = _object(operations.get("documents", {}), "task.documents")
        for name, values in documents.items():
            matches = [doc for doc in _documents(task) if doc["path"] == name]
            if len(matches) != 1:
                raise TaskGraphError(f"document update requires one existing task reference: {name}")
            _append(matches[0], "applies_to", values)
        if "checkpoint" in operations:
            # 仅记录 PM 已核实的现有隔离单元 head；禁止替换根目录、基线或创建隔离身份。
            workspace = _object(task.get("execution_workspace"), "checkpoint requires existing execution_workspace")
            workspace["head_revision"] = copy.deepcopy(operations["checkpoint"])
        # 记录实际证据可以追加；实现输入、输出和规范合同变更则不能沿用旧完成态。
        # 此处先比较，再做单纯指纹刷新，使恢复检查点更新不会废弃无关构建证据。
        contract_fields = SET_FIELDS - {"state", "acceptance_evidence", "controlled_document_access", "agent_ref", "agent_retired", "handoff_assessment"}
        if (any(task.get(key) != old[task_id].get(key) for key in contract_fields)
                or _document_contract(task) != _document_contract(old[task_id])):
            changed_contracts.add(task_id)
    if revised_solution_gates:
        # 同一个决定可能被多个 Writer 消费。仅撤回所有任务都不再采用的旧版本，
        # 避免改动或撤下一个任务时误撤同请求其他流程仍在使用的明确批准。
        current_gates = {gate for task in result["tasks"] for gate in task["gates"]}
        obsolete = revised_solution_gates - current_gates
        if obsolete and "approved_gates" in result:
            result["approved_gates"] = [gate for gate in result["approved_gates"] if gate not in obsolete]
            for gate in obsolete:
                result.get("solution_approval_sources", {}).pop(gate, None)
    integrations = _object(patch.get("integrations", {}), "patch.integrations")
    for request_id, values in integrations.items():
        existing = _object(result.get("worktree_integrations", {}), "worktree_integrations")
        if request_id not in existing:
            raise TaskGraphError(f"integration update requires an existing request: {request_id}")
        values = _object(values, f"integrations.{request_id}")
        if set(values) - {"head_revision", "verification"}:
            raise TaskGraphError("integration update supports only head_revision and verification; identity is protected")
        # 不改集成位置、目标分支／基线，也不把旧验证回执自动改绑到新 head。
        # 保留失败或旧 head 的证据，原 qa-ready 会据此继续阻止进入集成 QA。
        _object(existing[request_id], "existing integration").update(copy.deepcopy(values))
    refresh = patch.get("refresh_documents", [])
    if not isinstance(refresh, list) or any(not isinstance(name, str) for name in refresh):
        raise TaskGraphError("refresh_documents must be an array of existing document paths")
    if refresh and root is None:
        raise TaskGraphError("refresh_documents requires --root")
    for name in dict.fromkeys(refresh):
        matches = [doc for task in result["tasks"] for doc in _documents(task) if doc["path"] == name]
        if not matches:
            raise TaskGraphError(f"no existing controlled-document reference: {name}")
        value = document_digest(project_root(root), name)
        for doc in matches:
            doc["content_fingerprint"] = value
    if "capacity" in patch:
        capacity = patch["capacity"]
        if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity < 0:
            raise TaskGraphError("capacity must be an integer >= 0")
        result["capacity"] = capacity
    from lib.harness.qa.batches import reviewed_writers
    from lib.harness.qa.foundation import (current_request_receipt, is_full_reviewer, is_light_reviewer, request_inputs,
                                          valid_receipt)
    for qa in result["tasks"]:
        if is_light_reviewer(qa):
            previous = old[qa["id"]]
            if _running(qa) and not _running(previous) and previous.get("agent_ref"):
                # 即使修复未更改任务合同，也不能把上一轮的内容等效包当成新的审查。
                qa["qa_review_revision"] = previous.get("qa_review_revision", 0) + 1
            if qa["state"] != "QA_PASSED":
                qa.pop("request_receipt", None)
            continue
        if "qa_failed_pack_fingerprint" in qa and qa["state"] != "FAILED":
            qa.pop("qa_failed_pack_fingerprint")
            if "task_revision" not in qa:
                qa.pop("qa_result_scope", None)
        if qa["state"] != "QA_PASSED":
            qa.pop("qa_projection", None)
        if qa.get("foundation_receipt") and not valid_receipt(result, qa, root=root):
            # 中间阶段返工若最终恢复成完全相同的文档与日志，也必须区分失效前的最终包。
            if qa.get("request_receipt"):
                qa["qa_review_revision"] = qa.get("qa_review_revision", 0) + 1
            qa.pop("foundation_receipt", None)
            qa.pop("request_receipt", None)
            qa.pop("qa_projection", None)
            # 已完成的最终QA不能在Foundation返工后复活；活跃Reviewer仍保留原状态
            # 与占用，PM必须先核实实际原生完成，再按同一节点恢复本轮审查。
            if qa["state"] == "QA_PASSED":
                qa["state"] = "DECLARED"
    # 先校验字段类型与完整合同，再派生锁，避免错误补丁在集合操作中抛出 TypeError。
    validate("validate", result)
    for qa in result["tasks"]:
        if not is_full_reviewer(qa):
            continue
        previous_qa = old[qa["id"]]
        if "accept_batch" in changes.get(qa["id"], {}):
            # 保持已签收轮次直到再次冻结，便于签回后丢失响应时原样重放。
            continue
        before = request_inputs(payload, previous_qa, reviewed_writers(payload, previous_qa))
        after = request_inputs(result, qa, reviewed_writers(result, qa))
        # 上一轮已通过、失败或中止后再审，即使 Writer 未改动，也拒绝迟到的上一轮结论。
        reopened = (previous_qa["state"] == "QA_PASSED" and qa["state"] != "QA_PASSED"
                    or _running(previous_qa) and not _running(qa) and qa["state"] != "QA_PASSED")
        stale = (qa["id"] in changes and qa.get("request_receipt") and qa["state"] == "QA_PASSED"
                 and not current_request_receipt(result, qa, root=root, record_path=original_path))
        # 阶段 PASS 本身是合法检查点迁移；在功能开始后才为最终审查递增轮次。
        if "foundation_task_id" in qa and (not qa.get("foundation_receipt") or not previous_qa.get("foundation_receipt")):
            continue
        if before != after or reopened or stale:
            if previous_qa.get("request_receipt") and not previous_qa.get("agent_retired"):
                receipt = previous_qa["request_receipt"]
                qa.setdefault("acceptance_evidence", []).append(
                    "Historical QA_PASSED: " + json.dumps(receipt, sort_keys=True, ensure_ascii=False))
            # 返工轮次由真实受审范围变化驱动，即使 Writer 重新确认后内容和日志
            # 文案相同，旧任务包仍然过期。旧 Reviewer 身份与其退役约束始终保留。
            qa["qa_review_revision"] = previous_qa.get("qa_review_revision", 0) + 1
            qa.pop("request_receipt", None)
            qa.pop("qa_projection", None)
            if qa["state"] == "QA_PASSED":
                qa["state"] = "DECLARED"
        if qa["id"] in freezing_qa:
            from lib.harness.task_graph.cli import export_task_pack
            candidate = {**result, "request_id": qa["request_id"]}
            if not _review_ready(candidate, qa, validate, root):
                raise TaskGraphError("freeze_qa_scope requires the current Writer barrier")
            pack = export_task_pack(result, qa["id"], root=root, require_current_qa=True,
                                    freezing_qa_scope=True, record_path=original_path)
            if task_intent.reopen_changed_review(qa, previous_qa, pack["task"]["qa_scope_fingerprint"]):
                # 在旧修订号下先比实际范围，防止单纯 bump 版本造成“确有返工”的假象；
                # 仅当范围真实变化才递增，再连同新合同版本原子冻结，复用原 Reviewer。
                pack = export_task_pack(result, qa["id"], root=root, require_current_qa=True,
                                        freezing_qa_scope=True, record_path=original_path)
            qa["qa_scope_fingerprint"] = pack["task"]["qa_scope_fingerprint"]
            if (qa["qa_scope_fingerprint"] != previous_qa.get("qa_scope_fingerprint")
                    and qa.get("qa_review_revision") == previous_qa.get("qa_review_revision")):
                qa["qa_review_revision"] = previous_qa.get("qa_review_revision", 0) + 1
    for task_id in changed_contracts:
        if _completed(old[task_id]) and _completed(indexed[task_id]):
            raise TaskGraphError(f"changed completed task scope/contract requires an explicit pending state: {task_id}")
    for task_id in changes:
        task = indexed[task_id]
        # 新活动态稍后按 ready 检查依赖、批准和锁；直接登记构建、可交 QA 或
        # Writer 交接态也必须使用同一份当前前置交付。仅关心本轮状态迁移，历史
        # 证据仍可查看或补记，不因后来重开原型而回写历史事实。
        if (task["state"] != old[task_id]["state"] and task["state"] in EXECUTING_OR_DELIVERED
                and not _running(task)):
            task_intent.check_delivery(result, task)
            require_writer(result, task, root)
    _update_active_locks(payload, result, root, original_path)
    # 新执行和运行中换锁都重用既有就绪规则；外部锁从原图扣除旧自有锁，不能被
    # 新增的 claim 吞掉。每次排除当前待查任务，仍保留其他运行中任务的真实锁。
    replanned = patch.get("replan", {}).get("change_writers", {})
    checking = [key for key in (*changes, *replanned) if indexed[key]["state"] != "STOP_REQUESTED"
                and _running(indexed[key]) and (key in replanned or old[key]["state"] != indexed[key]["state"]
                or any(old[key][field] != indexed[key][field] for field in ("owned_paths", "semantic_locks")))]
    for task_id in checking:
        candidate = copy.deepcopy(result)
        for task in candidate["tasks"]:
            if task["id"] == task_id:
                task["state"] = "DECLARED"
                if task["task_type"] == "qa":
                    # 只有 Full 图能证明请求内 Writer 已完成；Light 独立 QA 的完整单包
                    # 不携带兄弟任务，不能用该 barrier 逼它虚构 Full 图或手工改状态。
                    # 两分支仍先校验原合同/身份/退役，再在临时副本中复用 ready 的
                    # 依赖、批准和锁检查；正式记录始终保持 QA，发布仍由原 CAS 保护。
                    if task["workflow_level"] == "Full":
                        from lib.harness.qa.foundation import is_review_only_original
                        if is_review_only_original(candidate, task) and not old[task_id].get("agent_ref"):
                            # 首次领取尚未发布。使用仍受 CAS 保护的原审查身份核对跨原件
                            # 证据；本次领取生成的新指纹只进入实际发布结果。
                            for identity_field in task_intent.CLAIM_FIELDS:
                                if identity_field in old[task_id]:
                                    task[identity_field] = old[task_id][identity_field]
                                else:
                                    task.pop(identity_field, None)
                        candidate["request_id"] = task["request_id"]
                        if not _review_ready(candidate, task, validate, root):
                            raise TaskGraphError("QA running-state update is blocked by the existing request QA barrier")
                    from lib.harness.qa.foundation import project_qa_read_only
                    project_qa_read_only(task, candidate)
        _update_active_locks(payload, candidate, root, original_path)
        candidate["capacity"] = len(candidate["tasks"])
        if task_id not in validate("ready", candidate)["ready"]:
            raise TaskGraphError("RUNNING update is blocked by existing dependencies, gates or locks")
    if "replan" in patch:
        from lib.harness.feedback.replan import check_resources, preserve_unbound_handoffs
        if root:
            check_resources(root, result, old, original_path)
        preserve_unbound_handoffs(payload, result, root=root, record_path=original_path)
    # 普通更新、重排和池内首绑均不得改写正在执行的 PM 范围，或自行注入例外。
    # 专用入口持原 PM 池锁与准入锁，在发布前独立复核授权和原件 CAS。
    for key in old.keys() | indexed.keys():
        previous, current = old.get(key, {}), indexed.get(key, {})
        # 通用更新可追加其他证据，但不能用自由文本注入、替换或抹去正式补录。
        if qa_supplement_receipts(previous) != qa_supplement_receipts(current):
            raise TaskGraphError("QA supplement receipts require the original FAIL")
        if ("pm_exception" in current and "pm_exception" not in previous
                or previous.get("pm_return_sha256") != current.get("pm_return_sha256")
                or "pm_exception" in previous and (current != previous or
                    not set(previous["gates"]) <= set(result.get("approved_gates", [])))):
            raise TaskGraphError("PM execution requires its own admission or return before changes")
    for task_id in changed_contracts:
        task = indexed[task_id]
        if any(task.get(k) != old[task_id].get(k)
               for k in ("input_contracts", "output_contracts", "owned_paths", "controlled_document_projection")):
            from lib.harness.dispatch.document_projection import assess
            assess(task, changes[task_id].get("set", {}))
    if check_replan is not None:
        if "recheck_writers" in patch.get("replan", {}):
            replanned = {key for key, task in indexed.items() if task["task_type"] == "writer"
                         and task["state"] == "DECLARED" and old[key]["state"] == "BUILD_VERIFIED"}
        check_replan(result, replanned)
    return result


def _review_ready(candidate, reviewer, validate, root):
    if "qa_batch_parent" not in reviewer:
        return validate("qa-ready", candidate)["qa_ready"]
    from lib.harness.task_graph.cli import _execute
    return _execute("qa-ready", candidate, root=root, reviewer_id=reviewer["id"])["qa_ready"]


@contextmanager
def _scratch_directory(name, *, parent: int | None = None, create: bool = False):
    """相对已打开的父目录创建/打开子目录；不提供跟随链接的降级路径。"""
    # macOS 的两个禁链标志互斥。绝对路径使用内核全路径保护，openat 子层只需
    # 禁止叶链接；其它平台在 _scratch_base_directory 中逐层固定祖先描述符。
    nofollow = getattr(os, "O_NOFOLLOW_ANY", os.O_NOFOLLOW) if parent is None else os.O_NOFOLLOW
    flags = os.O_RDONLY | os.O_DIRECTORY | nofollow | getattr(os, "O_CLOEXEC", 0)
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
        except FileExistsError:
            pass
    descriptor = os.open(name, flags, dir_fd=parent)
    try:
        yield descriptor
    finally:
        os.close(descriptor)


@contextmanager
def _scratch_base_directory(base: Path, *, create: bool = False):
    """固定系统临时根后只相对目录描述符操作受管子层，防止路径被替换后越界。"""
    temp_root = base.parent.parent
    with ExitStack() as stack:
        if getattr(os, "O_NOFOLLOW_ANY", 0):
            # 已获许可的临时根只需祖先具有路径穿越权限。原先从 / 开始逐层打开
            # /private 等目录会额外要求读取祖先；内核全路径禁链可在一次 open 中同样安全地固定根。
            descriptor = stack.enter_context(_scratch_directory(temp_root))
        else:
            descriptor = stack.enter_context(_scratch_directory(temp_root.anchor))
            for part in temp_root.parts[1:]:
                descriptor = stack.enter_context(_scratch_directory(part, parent=descriptor))
        descriptor = stack.enter_context(_scratch_directory(base.parent.name, parent=descriptor, create=create))
        descriptor = stack.enter_context(_scratch_directory(base.name, parent=descriptor, create=create))
        yield descriptor


def _ignore_workspace_handoff(base: Path, parent: int) -> None:
    """原子发布仅对专用交接根生效的忽略规则，不覆盖用户文件或并发创建的规则。"""
    if read_file(base / ".gitignore") is None:
        import secrets
        temporary = ".ignore-" + secrets.token_hex(12)
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(b"*\n")
            try:
                os.link(temporary, ".gitignore", src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
            except FileExistsError:
                pass  # 另一个请求已发布；退出临时链接后统一检查现有字节。
        finally:
            os.unlink(temporary, dir_fd=parent)
    if read_file(base / ".gitignore") != b"*\n":
        raise TaskGraphError("AGY 交接目录含有不同的 .gitignore；请保留并核对现有内容")


def scratch_workspace(root: Path, request_id: str | None = None, *, handoff: HandoffPolicy = SYSTEM_HANDOFF) -> dict[str, Any]:
    """返回并按需创建项目的固定任务临时目录，同一请求重试与 QA 原地复用。"""
    # CLI 的原生子代理默认只能读所在工作区。只有 AGY 面向用户的交接目录
    # 采用项目内布局；准入锁、任务池私有索引和其余宿主仍使用原系统临时根。
    base = handoff.current_base(root)
    slot = _validated_scratch_slot(request_id)
    target = base / slot
    with _scratch_base_directory(base, create=True) as parent:
        if handoff.workspace_ignore:
            # 只在这个根的极短发布窗口互斥，同时请求不会把临时双链接当作坏规则。
            from lib.runtime.platform_fs import directory_lock
            with directory_lock(base, "agy-handoff-ignore", blocking=True):
                _ignore_workspace_handoff(base, parent)
        try:
            os.mkdir(slot, 0o700, dir_fd=parent)
            existed = False
        except FileExistsError:
            existed = True
        with _scratch_directory(slot, parent=parent) as descriptor:
            # 使用已打开的目录句柄修改当前身份，避免路径被并发替换。
            os.fchmod(descriptor, 0o700)
    return {
        "project_scratch_root": str(base),
        "request_id": "shared" if request_id is None else request_id,
        "reused": existed,
        "scratch_dir": str(target),
    }


def write_scratch_receipt(
    root: Path, request_id: str, destination: str, body: bytes, *, handoff: HandoffPolicy = SYSTEM_HANDOFF,
    registered_paths=None,
) -> tuple[int, ...]:
    """Publish a new receipt and return its physical metadata for an optional producer pin."""
    import secrets
    from lib.harness.dispatch.historical_evidence import published_record_path

    base = handoff.current_base(root)
    expected_slot = _validated_scratch_slot(request_id)
    path = Path(destination)
    if not path.is_absolute() or str(path) != destination or not path.is_relative_to(base):
        raise TaskGraphError("receipt must be an absolute physical request scratch path")
    parts = path.relative_to(base).parts
    if (len(parts) != 2 or parts[0] != expected_slot
            or path.suffix != ".json" or path.name.startswith(".")):
        raise TaskGraphError("receipt must be a new .json file directly in the selected request scratch slot")

    with _scratch_base_directory(base) as parent, _scratch_directory(expected_slot, parent=parent) as slot:
        directory_info = os.fstat(slot)
        if directory_info.st_uid != os.getuid() or stat.S_IMODE(directory_info.st_mode) & 0o077:
            raise TaskGraphError("receipt requires a private request scratch slot owned by the current user")
        if registered_paths is None:
            reserved = published_record_path(path, root=root) != path
        else:
            # The caller holds the project inventory lock. Reuse its verified inventory and
            # retain the physical binding check for previously archived durable originals.
            from lib.harness.dispatch.legacy_records import record_storage

            name = unicodedata.normalize("NFD", destination).casefold()
            reserved = record_storage(path, root=root) != path or any(
                unicodedata.normalize("NFD", str(original)).casefold() == name or (path.exists() and same_record(path, Path(original)))
                for original in registered_paths)
        if reserved:
            raise TaskGraphError("receipt path is reserved by a registered durable original")
        temporary = ".receipt-" + secrets.token_hex(12)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        descriptor = os.open(temporary, flags, 0o600, dir_fd=slot)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(body)
                stream.flush()
                os.fsync(stream.fileno())
                created = os.fstat(stream.fileno())
            # Exclusive publication keeps an existing receipt or other request file untouched.
            os.link(temporary, path.name, src_dir_fd=slot, dst_dir_fd=slot, follow_symlinks=False)
        finally:
            os.unlink(temporary, dir_fd=slot)
        published = os.stat(path.name, dir_fd=slot, follow_symlinks=False)
        if not os.path.samestat(created, published):
            raise TaskGraphError("receipt changed during publication")
        return _scratch_metadata(published)


SCRATCH_SAMPLE_LIMIT = 20


class ScratchCleanupError(TaskGraphError):
    """保留原始失败原因及实际成功计数；递归删除失败不能伪报整批未发生。"""

    def __init__(self, cause: Exception, report: dict[str, Any]):
        super().__init__(str(cause))
        self.report = {**report, "status": "failed", "cleaned": False, "error": str(cause)}


def _scratch_keep_paths(paths: tuple[str, ...]) -> tuple[str, ...]:
    """仅接受精确的跨宿主相对文件名，不把用户保留项解释为 glob 或目录授权。"""
    for value in paths:
        if (not isinstance(value, str) or not value.strip() or value != PurePosixPath(value).as_posix()
                or PurePosixPath(value).is_absolute() or PureWindowsPath(value).drive
                or value == "." or ".." in value.split("/") or "\\" in value
                or any(char in value for char in "*?[]")
                or any(unicodedata.category(char).startswith("C") for char in value)):
            raise TaskGraphError(f"scratch keep path must be a normalized relative file: {value!r}")
    return tuple(sorted(set(paths)))


def _scratch_metadata(info) -> tuple[int, ...]:
    """只描述元数据身份，不读取内容，也不把摘要称为文件内容 SHA。

    Windows 后端的 ctime 是创建时间；它只是快照中的一个字段，不能充当 NTFS
    changeTime。双方均依赖调用者先停止写者；保留时间戳的非协作写入不在保证内。
    """
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns, getattr(info, "st_file_attributes", 0))


def _scratch_snapshot(parent: int, name: str, relative: str,
                      entries: dict[str, dict[str, Any]]) -> None:
    """只在已固定父目录中扫描当前请求，预览不创建目录、不改权限、不跟随链接。"""
    info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    metadata = _scratch_metadata(info)
    entry: dict[str, Any] = {"metadata": metadata}
    entries[relative] = entry
    if not stat.S_ISDIR(info.st_mode):
        return
    with _scratch_directory(name, parent=parent) as descriptor:
        if _scratch_metadata(os.fstat(descriptor)) != metadata:
            raise TaskGraphError(f"scratch directory changed while opening: {relative or '.'}")
        names = sorted(os.listdir(descriptor))
        entry["children"] = names
        for child in names:
            _scratch_snapshot(descriptor, child, f"{relative}/{child}" if relative else child, entries)
        # 扫描不是事务；扫描中可见的新增、替换或写入应让预览失败，不能生成混合快照。
        if (sorted(os.listdir(descriptor)) != names
                or _scratch_metadata(os.fstat(descriptor)) != metadata
                or _scratch_metadata(os.stat(name, dir_fd=parent, follow_symlinks=False)) != metadata):
            raise TaskGraphError(f"scratch directory changed while scanning: {relative or '.'}")


def _check_scratch_entry(info, expected: tuple[int, ...], relative: str,
                         removed_links: dict[tuple[int, int], int]) -> None:
    actual = _scratch_metadata(info)
    removed = removed_links.get(expected[:2], 0)
    if removed:
        # 同一 inode 在本槽内可能有多个硬链接。我们已成功 unlink 的别名会改变
        # 剩余别名的 nlink/ctime；只豁免这两个可解释的自身效果，仍核对身份、大小、
        # 权限、mtime 等字段。普通文件绝不为删除而 chmod 或改写内容。
        expected = (*expected[:3], expected[3] - removed, *expected[4:6], actual[6], expected[7])
    if actual != expected:
        raise TaskGraphError(f"scratch entry changed before removal: {relative or '.'}")


def _check_scratch_names(descriptor: int, expected: set[str], relative: str) -> None:
    if set(os.listdir(descriptor)) != expected:
        raise TaskGraphError(f"scratch directory entries changed while cleaning: {relative or '.'}")


def _snapshot_keep_name(parent, slot, relative, entries):
    """把保留项绑定到快照中的目录项。名称不同必须由同一固定父目录的实际查找证明。"""
    if relative in entries and stat.S_ISREG(entries[relative]["metadata"][2]):
        return relative
    error = f"scratch keep path must be an existing regular file without linked ancestors: {relative}"
    if "" not in entries:
        raise TaskGraphError(error)
    with ExitStack() as stack:
        directory = stack.enter_context(_scratch_directory(slot, parent=parent))
        current = ""
        parts = PurePosixPath(relative).parts
        for index, part in enumerate(parts):
            entry = entries[current]
            if _scratch_metadata(os.fstat(directory)) != entry["metadata"]:
                raise TaskGraphError(f"scratch directory changed while resolving keep: {current or '.'}")
            try:
                metadata = _scratch_metadata(os.stat(part, dir_fd=directory, follow_symlinks=False))
            except FileNotFoundError as exc:
                raise TaskGraphError(error) from exc
            prefix = current + "/" if current else ""
            selected = prefix + part
            if selected not in entries:
                # 同目录硬链接可共享全部元数据，不能任选其一。只有内核确认的同一节点
                # 且名称拼写可唯一对应才采纳；敏感卷上不存在的拼写在上面的 stat 即拒绝。
                aliases = [prefix + name for name in entry["children"]
                           if entries[prefix + name]["metadata"] == metadata
                           and unicodedata.normalize("NFD", name).casefold()
                           == unicodedata.normalize("NFD", part).casefold()]
                if len(aliases) != 1:
                    raise TaskGraphError(error)
                selected, = aliases
            if entries[selected]["metadata"] != metadata:
                raise TaskGraphError(f"scratch entry changed while resolving keep: {selected}")
            current = selected
            if index < len(parts) - 1:
                if not stat.S_ISDIR(metadata[2]):
                    raise TaskGraphError(error)
                directory = stack.enter_context(_scratch_directory(part, parent=directory))
            elif not stat.S_ISREG(metadata[2]):
                raise TaskGraphError(error)
        return current


def _remove_scratch_item(parent: int, name: str, info, report: dict[str, Any], *, directory: bool = False) -> None:
    """成功后立即记账；Windows 后置 flush 失败时也核对名字是否已真正消失。"""
    def count() -> None:
        if directory:
            report["removed_directories"] += 1
        else:
            report["removed_files"] += 1
            if stat.S_ISREG(info.st_mode):
                report["removed_logical_bytes"] += info.st_size

    try:
        (os.rmdir if directory else os.unlink)(name, dir_fd=parent)
    except (OSError, ValueError):
        # 不把删除后的持久化错误说成没有删除。这里只确认精确名字缺失，不能改用
        # 路径递归补救，也不尝试删除任何同名替换项。
        try:
            os.stat(name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            count()
        raise
    count()


def _remove_scratch_tree(parent: int, name: str, relative: str,
                         entries: dict[str, dict[str, Any]], keep: set[str],
                         report: dict[str, Any], removed_links: dict[tuple[int, int], int]) -> bool:
    """按预览的固定集合删除，并返回此名字是否已移除；不吸收执行中新增的项。

    目录描述符固定遍历身份，逐项核对只能检测可见竞态，不提供原子的 POSIX
    compare-and-unlink。调用者必须先停止本任务写者；非协作恶意竞争不在保证内。
    """
    entry = entries[relative]
    info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    _check_scratch_entry(info, entry["metadata"], relative, removed_links)
    if not stat.S_ISDIR(info.st_mode):
        if relative in keep:
            return False
        # POSIX 只 unlink 符号链接本项；Windows 继续由原安全后端拒绝重解析点／硬链接。
        _remove_scratch_item(parent, name, info, report)
        if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
            identity = (info.st_dev, info.st_ino)
            removed_links[identity] = removed_links.get(identity, 0) + 1
        return True
    with _scratch_directory(name, parent=parent) as descriptor:
        opened = os.fstat(descriptor)
        _check_scratch_entry(opened, entry["metadata"], relative, removed_links)
        original_mode = stat.S_IMODE(opened.st_mode)
        widened = False
        remaining = set(entry["children"])
        try:
            if (original_mode & 0o700) != 0o700:
                os.fchmod(descriptor, original_mode | 0o700)
                widened = True
            # 每个目录只在遍历前后枚举集合，避免 N 个文件触发 N 次全目录扫描。
            # 遍历仅消费快照里的名字，逐项仍核对元数据；中途新增项始终不被删除，
            # 结束核对发现后报部分失败。静默前提并不变成可任意并发写入的许可。
            _check_scratch_names(descriptor, remaining, relative)
            for child in entry["children"]:
                child_path = f"{relative}/{child}" if relative else child
                if _remove_scratch_tree(descriptor, child, child_path, entries, keep, report, removed_links):
                    remaining.remove(child)
            _check_scratch_names(descriptor, remaining, relative)
            current = os.stat(name, dir_fd=parent, follow_symlinks=False)
            if (current.st_dev, current.st_ino) != (opened.st_dev, opened.st_ino):
                raise TaskGraphError(f"scratch directory changed while cleaning: {relative or '.'}")
        finally:
            # 保留祖先和失败后仍存在的目录都恢复原权限；只对已打开身份操作，不能
            # 用路径 chmod 恢复权限而误伤替换目录或链接指向的外部资源。
            if widened:
                os.fchmod(descriptor, original_mode)
    if remaining:
        return False
    # Windows 目录句柄不共享删除权限，先关闭子句柄，再相对仍固定的父目录删除。
    _remove_scratch_item(parent, name, info, report, directory=True)
    return True


def cleanup_scratch(root: Path, request_id: str | None = None, *, remove_all: bool = False,
                    dry_run: bool = False, keep: tuple[str, ...] = (), expected: str | None = None,
                    handoff: HandoffPolicy = SYSTEM_HANDOFF) -> dict[str, Any]:
    """预览／清理明确归属且已静默的请求；摘要绑定元数据，不承诺物理磁盘回收。

    --all 只供已核实全部归属及静默的显式人工管理；普通任务收口必须使用自己的
    request_id。该工具不从目录名推导授权，不更新图、QA 或实例生命周期状态。
    """
    if remove_all and request_id is not None:
        raise TaskGraphError("cleanup-scratch accepts either --request-id or --all, not both")
    if not remove_all and request_id is None:
        raise TaskGraphError("cleanup-scratch requires --request-id <id> or --all")
    if remove_all and keep:
        raise TaskGraphError("cleanup-scratch --all cannot be combined with --keep")
    if dry_run and expected is not None:
        raise TaskGraphError("cleanup-scratch --dry-run cannot be combined with --expect-sha256")
    if not dry_run and (not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected)):
        raise TaskGraphError("cleanup-scratch deletion requires --expect-sha256 from a prior --dry-run")
    kept = _scratch_keep_paths(keep)
    slot = None if remove_all else _validated_scratch_slot(request_id)
    base = handoff.cleanup_base(root, slot)
    target = base if slot is None else base / slot
    report: dict[str, Any] = {
        "target": str(target), "dry_run": dry_run, "snapshot_kind": "metadata",
        "kept_files": list(kept), "cleaned": False,
        "removed_files": 0, "removed_directories": 0, "removed_logical_bytes": 0,
        "planned_files": 0, "planned_directories": 0, "planned_logical_bytes": 0,
        "candidate_sample": [], "candidate_sample_truncated": False,
    }
    try:
        with ExitStack() as stack:
            entries: dict[str, dict[str, Any]] = {}
            names: list[str] = []
            exists = False
            # 只有初始目标不存在才是幂等空操作；扫描中丢失文件必须作为冲突失败。
            try:
                parent = stack.enter_context(_scratch_base_directory(base))
                info = os.fstat(parent) if remove_all else os.stat(target.name, dir_fd=parent, follow_symlinks=False)
                exists = True
            except FileNotFoundError:
                parent = None
            if exists:
                if not stat.S_ISDIR(info.st_mode):
                    raise TaskGraphError(f"scratch cleanup target must be a directory, not a link: {target}")
                if remove_all:
                    names = sorted(os.listdir(parent))
                    entries[""] = {"metadata": _scratch_metadata(info), "children": names}
                    selected = [name for name in names if SCRATCH_SLOT_RE.fullmatch(name)]
                    for name in selected:
                        _scratch_snapshot(parent, name, name, entries)
                    if (sorted(os.listdir(parent)) != names
                            or _scratch_metadata(os.fstat(parent)) != entries[""]["metadata"]):
                        raise TaskGraphError("project scratch root changed while scanning")
                else:
                    selected = [target.name]
                    _scratch_snapshot(parent, target.name, "", entries)
            else:
                selected = []
            kept_names = {_snapshot_keep_name(parent, target.name, relative, entries) for relative in kept}
            report["kept_files"] = sorted(kept_names)
            retained = set(kept_names)
            for relative in kept_names:
                retained.update(str(path) if str(path) != "." else "" for path in PurePosixPath(relative).parents)
            candidates = [path for path in sorted(entries) if path not in retained and not (remove_all and path == "")]
            for path in candidates:
                metadata = entries[path]["metadata"]
                if stat.S_ISDIR(metadata[2]):
                    report["planned_directories"] += 1
                else:
                    report["planned_files"] += 1
                    if stat.S_ISREG(metadata[2]):
                        report["planned_logical_bytes"] += metadata[4]
            report["candidate_sample"] = [path or "." for path in candidates[:SCRATCH_SAMPLE_LIMIT]]
            report["candidate_sample_truncated"] = len(candidates) > SCRATCH_SAMPLE_LIMIT
            snapshot = {"target": str(target), "request_id": request_id, "all": remove_all,
                        "keep": kept, "exists": exists, "entries": entries}
            report["exists"] = exists
            report["snapshot_sha256"] = digest(json.dumps(snapshot, sort_keys=True, ensure_ascii=False,
                                                         separators=(",", ":")).encode("utf-8"))
            if dry_run:
                return {**report, "status": "preview"}
            if report["snapshot_sha256"] != expected:
                raise TaskGraphError("scratch metadata snapshot changed; run --dry-run again before deletion")
            removed_links: dict[tuple[int, int], int] = {}
            remaining = set(names)
            if remove_all and exists:
                _check_scratch_names(parent, remaining, "")
            for name in selected:
                if _remove_scratch_tree(parent, name, name if remove_all else "", entries,
                                        kept_names, report, removed_links) and remove_all:
                    remaining.remove(name)
            if remove_all and exists:
                _check_scratch_names(parent, remaining, "")
            # 项目根始终保留；不在释放最后一个固定句柄后再按路径删除它。
            return {**report, "status": "applied", "cleaned": exists}
    except (OSError, ValueError) as exc:
        raise ScratchCleanupError(exc, report) from exc
