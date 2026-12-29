"""私有计划的版本兼容读写与事务锁。"""

from contextlib import ExitStack, contextmanager, nullcontext
from contextvars import ContextVar
from copy import deepcopy
import os
import json
import re
from pathlib import Path
import time

from lib.runtime import record_io as records
from lib.runtime.contracts import Fault, TaskGraphError, require
from lib.harness.dispatch import plan_objects
from lib.runtime.platform_fs import directory_lock, directory_path_binding
from lib.runtime.private_files import (
    MAX_INDEX_BYTES, _project_directory, physical_name, node_identity,
    require_private_directory, _require_private_file, read_private_bytes,
    sync_directory, json_body, save_json, store_bytes,
)


# 仅单体历史计划沿用旧读取上限；新提交和每个不可变原件使用普通记录限额。
MAX_PLAN_BYTES = 64 * 1024 * 1024
# Transport size cap, not a token estimator. The native output's full byte-for-byte
# read is the authority check; e.g. 35 KiB of ordinary activation text is ~9k tokens.
# Allow generous envelope room below the private-record bound, and reject oversized
# packets before publication. A host truncation still fails activation_read_result.
MAX_CODEX_HANDOFF_BYTES = 112_000
_offline_repair = ContextVar("verified_offline_repair", default=None)
_plan_materials = ContextVar("locked_native_plan_origins", default=None)


@contextmanager
def offline_recovery(host, base, package, pin, origins=None, *, identity=None):
    """Only the verified independent maintenance entry may use this scope.

    The plan transaction still checks the active pointer under its normal
    publication lock. A different activated build must be restored first.
    """
    token = _offline_repair.set((host, base, package, pin, dict(origins or {}), identity))
    try:
        yield
    finally:
        _offline_repair.reset(token)


def offline_active(host, base, root, pm, folder):
    scope = _offline_repair.get()
    return bool(scope and scope[:2] == (host, base) and scope[5] == (root, pm, folder, node_identity(folder)))


def offline_origin(host, base, package, origin):
    """Return the original plan's recorded source only during its offline recovery."""
    scope = _offline_repair.get()
    if scope and scope[0] == host and scope[2] == package and base in (None, scope[1]):
        return scope[4].get(str(origin))
    return None



def plan_origin(host, base, package, origin):
    """Only a committed, identity-checked plan can pin historical material."""
    scope = _plan_materials.get()
    if scope and scope[:3] == (host, base, package):
        return scope[3].get(str(origin))
    return None


def _read_plan(path, *, current_only=False, objects=None, supports_objects=True):
    raw = plan_objects.read_bytes(path, MAX_PLAN_BYTES)
    marker = plan_objects.read_bytes(path.with_name(path.name + ".committed"), MAX_INDEX_BYTES)
    if marker is not None:
        require(raw is not None, "missing original committed workflow plan")
        objects = objects or plan_objects.PlanObjects(path)
        require(marker == objects.owner.encode("ascii"), "workflow plan ownership marker changed")
    if objects is not None:
        objects.base_raw = raw
    if raw is None:
        require(not os.path.lexists(path.parent / "plan-objects"),
                "missing original committed workflow plan or unpublished objects; preserve originals for recovery")
        return None
    state = records.decode(raw)
    require(isinstance(state, dict), "workflow plan must be a JSON object")
    if "format" not in state:
        require(marker is None, "committed workflow plan cannot fall back to legacy JSON")
        require(supports_objects or len(raw) <= MAX_INDEX_BYTES,
                "legacy target may not read this large workflow plan; preserve the original runtime", code=Fault.INCOMPATIBLE)
        if objects is not None:
            objects.base_history = deepcopy(state.get("history", []))
        return state
    require(supports_objects, "target runtime cannot read object-backed workflow plans; downgrade refused", code=Fault.INCOMPATIBLE)
    require(marker is not None, "missing ownership marker for object-backed workflow plan; preserve originals for recovery")
    objects = objects or plan_objects.PlanObjects(path)
    require(set(state) == {"format", "owner", "current", "history", "checksum"}
            and state["format"] == plan_objects.FORMAT and state["owner"] == objects.owner
            and state["checksum"] == records.json_digest([objects.owner, state["current"], state["history"]]),
            "unverified workflow plan commit")
    current = objects.load(state["current"])
    require(isinstance(current, dict) and "history" not in current, "invalid current workflow state")
    if state["history"] is not None:
        if current_only:
            objects.verify_reference(state["history"])
        else:
            history = objects.load(state["history"])
            require(isinstance(history, list), "invalid workflow history")
            current["history"] = history
            objects.base_history_ref = state["history"]
    objects.base_history = deepcopy(current.get("history", []))
    return current


def read_plan(path: Path, *, current_only=False, supports_objects=True, objects=None) -> dict | None:
    """读取旧 JSON 或已发布的完整计划。锁内读写复用本次已核验原件。"""
    return _read_plan(path, current_only=current_only, supports_objects=supports_objects, objects=objects)


def save_plan(path: Path, state: dict, *, objects=None) -> None:
    """调用者持计划锁。先逐个核对不可变原件，再原子发布小型提交指针。"""
    require(isinstance(state, dict), "workflow plan must be a JSON object")
    if objects is None:
        objects = plan_objects.PlanObjects(path)
        read_plan(path, objects=objects)
    history = state.get("history", [])
    require(isinstance(history, list) and history[:len(objects.base_history)] == objects.base_history,
            "workflow history is immutable")
    marker = path.with_name(path.name + ".committed")
    # A first publication must establish the durable ownership fence before any
    # objects or commit pointer are written. The pointer is the only commit.
    # An interrupted first publication with a fence but no pointer is ambiguous
    # with loss of a previously committed pointer and must fail closed.
    if objects.base_raw is None and not os.path.lexists(marker):
        store_bytes(marker, objects.owner.encode("ascii"))
    current = objects.encode({key: value for key, value in state.items() if key != "history"})
    history = state.get("history")
    require("history" not in state or isinstance(history, list), "invalid workflow history")
    history_ref = objects.encode_history(history) if history is not None else None
    pointer = dict(format=plan_objects.FORMAT, owner=objects.owner, current=current, history=history_ref,
                   checksum=records.json_digest([objects.owner, current, history_ref]))
    raw = plan_objects.body(pointer)
    require(len(raw) <= MAX_INDEX_BYTES, "workflow plan commit exceeds safe size limit", code=Fault.SIZE)
    # 无变化不替换已验证的提交。中途失败仅可能留下未引用原件，旧提交仍有效。
    objects.verify_unchanged()
    previous = plan_objects.read_bytes(path, MAX_PLAN_BYTES)
    require(previous == objects.base_raw, "workflow plan changed before publication")
    new_fence = not os.path.lexists(marker)
    try:
        if new_fence:
            store_bytes(marker, objects.owner.encode("ascii"))
        require(plan_objects.read_bytes(marker, MAX_INDEX_BYTES) == objects.owner.encode("ascii"),
                "workflow plan ownership marker changed before publication")
        if previous != raw:
            store_bytes(path, raw)
    except OSError:
        # During legacy migration, the unmodified legacy pointer remains
        # authoritative after a detected publication failure. A process crash
        # leaves the fence and requires explicit recovery of the preserved bytes.
        if (new_fence and previous is not None and "format" not in records.decode(previous)
                and plan_objects.read_bytes(path, MAX_PLAN_BYTES) == previous
                and plan_objects.read_bytes(marker, MAX_INDEX_BYTES) == objects.owner.encode("ascii")):
            marker.unlink()
            sync_directory(path.parent)
        raise
    if previous != raw:
        objects.base_raw = raw
        objects.base_history = deepcopy(state.get("history", []))
        objects.base_history_ref = history_ref


def store_handoff(path, body, *, plan_folder=None, native_limit=False):
    """Publish a readable original and, for plan-local handoffs, its ownership proof.

    An unregistered original is deliberately preserved after interruption. A
    subsequent identical bind may finish registration without replacing it.
    """
    require(len(body) <= MAX_INDEX_BYTES,
            "private handoff exceeds the safe read size", code=Fault.HANDOFF_SIZE)
    if native_limit:
        require(len(json.dumps(body.decode("utf-8"), ensure_ascii=False).encode("utf-8")) <= MAX_CODEX_HANDOFF_BYTES,
                "private handoff exceeds native transport size limit", code=Fault.HANDOFF_SIZE)
    prior = plan_objects.read_bytes(path, MAX_INDEX_BYTES)
    require(prior is None or prior == body, "existing private handoff differs", code=Fault.CHANGED)
    if prior is None:
        store_bytes(path, body)
    if path.parent != plan_folder:
        return
    info = path.lstat()
    receipt = {"name": path.name, "size": len(body), "sha256": records.digest(body),
               "node": [info.st_dev, info.st_ino, info.st_ctime_ns],
               "owner": plan_objects.PlanObjects(plan_folder / "plan.json").owner}
    proof_folder = plan_folder / "handoff-ownership"
    proof_folder.mkdir(mode=0o700, exist_ok=True)
    with records._scratch_directory(proof_folder) as descriptor:
        require_private_directory(descriptor)
    proof = proof_folder / records.digest(path.name.encode())
    saved = plan_objects.read_bytes(proof, MAX_INDEX_BYTES)
    raw = plan_objects.body(receipt)
    require(saved is None or saved == raw, "existing handoff ownership differs", code=Fault.CHANGED)
    if saved is None:
        store_bytes(proof, raw)


# 审查数据可能远大于单次原生输出容量。核心激活保持紧凑，证据按精确 UTF-8 分段，
# 沿用交接所有权回执。清单同时提交每段和完整逻辑部分的摘要，缺页或换页必须拒绝。
REVIEW_PAGE_CHARS = 12_000
REVIEW_MANIFEST_FORMAT = "xy-review-handoff-v1"
REVIEW_INDEX_FORMAT = "xy-review-index-v2"
REVIEW_FILE_NAME = re.compile(r"xy-[0-9a-f]{32}\.review-(?:(?:manifest|index)\.json|[0-9]{4}\.txt)")
REVIEW_SHARED_FIELDS = frozenset({"scope", "review_context", "review_runs", "review_changes"})
REVIEW_PACKET_FIELDS = frozenset({"marker", "reviewer", "thread", "workspace", "approval", "source_baseline",
                                  "git_bases", "writer", "writer_workspace", "delivery", "native_transcript_paths",
                                  "review_context"})


def _enumeration(value):
    """完整原件仍供确定性校验；模型索引只显示范围、数量及原值摘要。"""
    keys = sorted(value)
    return {"count": len(keys), "first": keys[0] if keys else None,
            "last": keys[-1] if keys else None, "sha256": records.json_digest(value)}


def _fingerprint(value):
    return (isinstance(value, list) and len(value) == 2 and isinstance(value[0], str)
            and re.fullmatch(r"[0-9a-f]{64}", value[0]) and type(value[1]) is int and not value[1] & ~0o111)


def _files_projection(files, *, delta=False):
    if not isinstance(files, dict):
        return files
    counts = {key: 0 for key in (("added", "deleted", "content", "mode", "content_and_mode", "unchanged")
                                if delta else ("present", "missing"))}
    exceptions = {}
    for path, value in files.items():
        if delta and isinstance(value, dict) and set(value) == {"before", "after"}:
            before, after = value["before"], value["after"]
            if before is None and _fingerprint(after):
                counts["added"] += 1
            elif after is None and _fingerprint(before):
                counts["deleted"] += 1
            elif _fingerprint(before) and _fingerprint(after):
                category = ("unchanged" if before == after else "mode" if before[0] == after[0]
                            else "content" if before[1] == after[1] else "content_and_mode")
                counts[category] += 1
                if category in {"unchanged", "mode", "content_and_mode"}:
                    exceptions[path] = value
            else:
                exceptions[path] = value
        elif not delta and _fingerprint(value):
            counts["present"] += 1
        elif not delta and value is None:
            counts["missing"] += 1
        else:
            exceptions[path] = value
    return {"mechanical_enumeration": _enumeration(files), "categories": counts, "exceptions": exceptions}


def _paths_projection(paths):
    # 非规范列表不参与折叠，异常原值完整进入模型必读部分。
    if not isinstance(paths, list) or not all(isinstance(path, str) for path in paths):
        return paths
    if paths != sorted(set(paths)):
        return paths
    return {"mechanical_enumeration": _enumeration(paths)}


def _repositories_projection(rows):
    return [dict(row, changed_paths=_paths_projection(row["changed_paths"])) if "changed_paths" in row else row
            for row in rows]


def _scope_projection(scope):
    result = dict(scope)
    if "members" in result:
        result["members"] = [dict(member, repositories=_repositories_projection(member["repositories"]))
                             if "repositories" in member else member for member in result["members"]]
    return result


def _snapshot_projection(snapshot):
    result = dict(snapshot)
    for key in ("files", "inputs"):
        if key in result:
            result[key] = _files_projection(result[key])
    return result


def _changes_projection(rows):
    return [dict(row, **({"files": _files_projection(row["files"], delta=True)} if "files" in row else {}),
                 **({"repositories": _repositories_projection(row["repositories"])} if "repositories" in row else {}))
            for row in rows]


def _review_projection(field, value):
    # 只折叠现有交付合同的机械枚举，其他字段（含验收、历史意见、原件和陌生字段）保持原值。
    if field == "scope":
        return _scope_projection(value)
    if field == "approval" and "scope" in value:
        return dict(value, scope=_scope_projection(value["scope"]))
    if field == "review_changes":
        return _changes_projection(value)
    if field == "repositories":
        return _repositories_projection(value)
    if field == "source_baseline":
        return _snapshot_projection(value)
    if field in {"delivery", "joint_baseline"}:
        result = dict(value)
        for key, project in (("snapshot", _snapshot_projection), ("changed", _paths_projection),
                             ("repositories", _repositories_projection), ("member_changes", _changes_projection)):
            if key in result:
                result[key] = project(result[key])
        return result
    if field == "git_bases":
        return {path: (dict(base, committed=dict(base["committed"], changed_paths=_paths_projection(
            base["committed"]["changed_paths"]))) if "changed_paths" in base.get("committed", {}) else base)
                for path, base in value.items()}
    return value


def _review_pages(folder, marker, field, value, pages):
    text = plan_objects.body(value).decode("utf-8")
    section = {"field": field, "sha256": records.digest(text.encode("utf-8")), "pages": []}
    for offset in range(0, len(text), REVIEW_PAGE_CHARS):
        fragment = text[offset:offset + REVIEW_PAGE_CHARS]
        # Claude Read 按行返回；插入短行后仍能精确拼回原紧凑 JSON。
        raw = "\n".join(fragment[i:i + 1000] for i in range(0, len(fragment), 1000)).encode("utf-8")
        require(len(pages) < 1000, "review handoff has too many pages", code=Fault.HANDOFF_SIZE)
        path = folder / f"{marker}.review-{len(pages):04d}.txt"
        section["pages"].append({"path": str(path), "bytes": len(raw), "sha256": records.digest(raw)})
        pages.append((path, raw))
    return section


def _review_index(folder, marker, manifest, sections, pages):
    """索引列出原件的页范围及必读业务投影；机械页序号不逐页进入索引。"""
    index = {"format": REVIEW_INDEX_FORMAT, "marker": marker, "sections": [], "required": []}
    for section in manifest["sections"]:
        field = section["field"]
        original = sections[field]
        projected = _review_projection(field, original)
        raw_pages = section["pages"]
        index["sections"].append({"field": field, "first_page": raw_pages[0]["path"],
                                   "pages": len(raw_pages), "bytes": sum(p["bytes"] for p in raw_pages),
                                   "sha256": section["sha256"]})
        required = section if projected == original else _review_pages(folder, marker, field, projected, pages)
        index["required"].append(required)
    return index


def store_review_handoff(folder, marker, sections, *, plan_folder, indexed=False):
    require(re.fullmatch(r"xy-[0-9a-f]{32}", marker), "invalid review handoff marker")
    pages = []
    manifest = {"format": REVIEW_MANIFEST_FORMAT, "marker": marker,
                "sections": [_review_pages(folder, marker, field, value, pages) for field, value in sections.items()]}
    path = folder / f"{marker}.review-manifest.json"
    raw = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
    reference = {"path": str(path), "sha256": records.digest(raw)}
    if indexed:
        index = _review_index(folder, marker, manifest, sections, pages)
        index_path = folder / f"{marker}.review-index.json"
        index_raw = json.dumps(index, ensure_ascii=False, indent=2).encode("utf-8")
        reference.update(index_path=str(index_path), index_sha256=records.digest(index_raw))
    else:
        require(len(json.dumps(raw.decode("utf-8"), ensure_ascii=False).encode("utf-8")) <= MAX_CODEX_HANDOFF_BYTES,
                "review handoff manifest exceeds native transport size limit", code=Fault.HANDOFF_SIZE)
    # 清单与索引最后发布，中断重试只允许字节完全一致的原件。
    for page, body in pages:
        store_handoff(page, body, plan_folder=plan_folder, native_limit=True)
    store_handoff(path, raw, plan_folder=plan_folder, native_limit=not indexed)
    if indexed:
        store_handoff(index_path, index_raw, plan_folder=plan_folder, native_limit=True)
    return reference


def review_handoff_files(folder, marker, reference, *, required_fields=REVIEW_SHARED_FIELDS,
                         expected_sections=None, exact_sections=True, required_only=False):
    """完整验证全部原页及索引投影，返回可读原件或模型必读的精确子集。"""
    path = folder / f"{marker}.review-manifest.json"
    indexed = "index_path" in reference
    keys = {"path", "sha256", "index_path", "index_sha256"} if indexed else {"path", "sha256"}
    require(reference.get("path") == str(path) and set(reference) == keys,
            "wrong review handoff manifest location")
    raw = plan_objects.read_bytes(path, MAX_INDEX_BYTES)
    require(raw is not None and records.digest(raw) == reference["sha256"], "missing or changed review handoff manifest")
    manifest = records.decode(raw)
    require(set(manifest) == {"format", "marker", "sections"} and manifest["format"] == REVIEW_MANIFEST_FORMAT
            and manifest["marker"] == marker and isinstance(manifest["sections"], list), "invalid review handoff manifest")
    files = {str(path): reference["sha256"]}
    sections = {}
    original_pages = []
    for section in manifest["sections"]:
        field = section["field"]
        require(set(section) == {"field", "sha256", "pages"} and isinstance(field, str)
                and field not in sections and isinstance(section["pages"], list) and section["pages"],
                "invalid review handoff section")
        fragments = []
        for page in section["pages"]:
            ordinal = len(original_pages)
            target = folder / f"{marker}.review-{ordinal:04d}.txt"
            require(set(page) == {"path", "bytes", "sha256"} and page["path"] == str(target)
                    and ordinal < 1000, "invalid review handoff page")
            body = plan_objects.read_bytes(target, MAX_INDEX_BYTES)
            require(body is not None and len(body) == page["bytes"] and records.digest(body) == page["sha256"],
                    "missing or changed review handoff page")
            fragments.append(body.replace(b"\n", b""))
            files[str(target)] = page["sha256"]
            original_pages.append((target, body))
        content = b"".join(fragments)
        require(records.digest(content) == section["sha256"], "changed review handoff section")
        sections[field] = records.decode(content)
        if expected_sections is not None and field in expected_sections:
            require(content == plan_objects.body(expected_sections[field]), "review handoff differs from frozen delivery")
    require(required_fields <= sections.keys() and (expected_sections is None or expected_sections.keys() <= sections.keys()
            and (not exact_sections or sections.keys() == expected_sections.keys())), "incomplete review handoff sections")
    if not indexed:
        return files
    index_path = folder / f"{marker}.review-index.json"
    require(reference["index_path"] == str(index_path), "wrong review index location")
    index_raw = plan_objects.read_bytes(index_path, MAX_INDEX_BYTES)
    require(index_raw is not None and records.digest(index_raw) == reference["index_sha256"], "missing or changed review index")
    count = len(original_pages)
    index = _review_index(folder, marker, manifest, sections, original_pages)
    require(json.dumps(index, ensure_ascii=False, indent=2).encode("utf-8") == index_raw, "review index differs from complete original sections")
    for target, body in original_pages[count:]:
        require(plan_objects.read_bytes(target, MAX_INDEX_BYTES) == body, "missing or changed review handoff projection")
        files[str(target)] = records.digest(body)
    mandatory = {str(index_path): reference["index_sha256"]}
    for section in index["required"]:
        mandatory.update({page["path"]: page["sha256"] for page in section["pages"]})
    return mandatory if required_only else {**mandatory, **files}


@contextmanager
def locked_plan(root, pm, folder, empty, *, write, require_existing, package, execution_base=None, observe=False):
    require(not (write and observe), "a partial plan cannot be written")
    identity = [str(root), node_identity(root), pm]
    empty = dict(identity=identity, **empty)
    require(not folder.is_relative_to(root) and not root.is_relative_to(folder.parent),
            "session state must be outside project")
    if require_existing:
        require(os.path.lexists(folder), "missing original session directory")
    elif not write and not os.path.lexists(folder):
        yield empty, None
        return
    for path in (folder.parent.parent, folder.parent, folder):
        if write and not os.path.lexists(path):
            path.mkdir(mode=0o700, exist_ok=True)
        require(path.resolve(strict=True) == path and path.is_dir() and path.stat().st_uid == os.getuid()
                and not path.stat().st_mode & (0o022 if path == folder.parent.parent else 0o077),
                "unsafe session directory")
    # Let PMs write independently, but serialize publication with a runtime switch.
    base = folder.parent.parent
    execution_base = execution_base or base
    with ExitStack() as publication:
        if write:
            for directory in sorted({base, execution_base}):
                publication.enter_context(directory_lock(directory, shared=True))
        deadline = None if observe else time.monotonic()+5
        plan_fd = publication.enter_context(directory_lock(folder, shared=not write, deadline=deadline))
        verify_folder = directory_path_binding(folder, plan_fd)
        scope = _offline_repair.get()
        if write and os.path.lexists(execution_base / "runtime"):
            from plugins import runtime_store
            host = pm.partition(":")[0]
            current = runtime_store._state(execution_base / "runtime", host)
            compatible = False
            if current and scope and scope[:3] == (host, execution_base, package):
                compatible = (scope[3] == current["active"] or
                              runtime_store.maintenance_plan_compatible(execution_base / "runtime", current, host, package))
            require(not current or package == execution_base / "runtime" / current["active"] / host
                    or compatible,
                    "runtime changed before plan publication; retry from the installed entry", code=Fault.INCOMPATIBLE)
        file = folder / "plan.json"
        objects = plan_objects.PlanObjects(file)
        state = read_plan(file, objects=objects, current_only=observe)
        require(not require_existing or state is not None, "missing original session plan")
        if state is None:
            state = empty
        require(state["identity"] == identity, "workspace or session changed")
        if scope and write:
            require(state.get("runtime_origins", {}) == scope[4], "original recovery source index changed", code=Fault.CHANGED)
        origins = state.get("runtime_origins", {})
        require(isinstance(origins, dict), "invalid original runtime source index", code=Fault.CORRUPT)
        token = _plan_materials.set((pm.partition(":")[0], execution_base, package, origins.copy()))
        def save():
            verify_folder()
            save_plan(file, state, objects=objects)
            verify_folder()

        try:
            verify_folder()
            yield state, save if write else None
            verify_folder()
        finally:
            _plan_materials.reset(token)
