"""私有计划的版本兼容读写与事务锁。"""

from contextlib import contextmanager, nullcontext
from copy import deepcopy
import os
from pathlib import Path
import time

from lib.runtime import record_io as records
from lib.runtime.contracts import TaskGraphError, require
from lib.harness.dispatch import plan_objects
from lib.runtime.platform_fs import directory_lock
from lib.runtime.private_files import (
    MAX_INDEX_BYTES, _project_directory, physical_name, node_identity,
    require_private_directory, _require_private_file, read_private_bytes,
    sync_directory, json_body, save_json, store_bytes,
)


# 仅单体历史计划沿用旧读取上限；新提交和每个不可变原件使用普通记录限额。
MAX_PLAN_BYTES = 64 * 1024 * 1024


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
                "legacy target may not read this large workflow plan; preserve the original runtime")
        if objects is not None:
            objects.base_history = deepcopy(state.get("history", []))
        return state
    require(supports_objects, "target runtime cannot read object-backed workflow plans; downgrade refused")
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
    require(len(raw) <= MAX_INDEX_BYTES, "workflow plan commit exceeds safe size limit")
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


@contextmanager
def locked_plan(root, pm, folder, empty, *, write, require_existing, package):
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
    publication = directory_lock(base, shared=True) if write else nullcontext()
    with publication, directory_lock(folder, shared=not write, deadline=time.monotonic()+5):
        if write and os.path.lexists(base / "runtime"):
            from plugins import runtime_store
            host = pm.partition(":")[0]
            current = runtime_store._state(base / "runtime", host)
            require(not current or package == base / "runtime" / current["active"] / host,
                    "runtime changed before plan publication; retry from the installed entry")
        file = folder / "plan.json"
        objects = plan_objects.PlanObjects(file)
        state = read_plan(file, objects=objects)
        require(not require_existing or state is not None, "missing original session plan")
        if state is None:
            state = empty
        require(state["identity"] == identity, "workspace or session changed")
        yield state, (lambda: save_plan(file, state, objects=objects)) if write else None
