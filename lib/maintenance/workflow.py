"""Maintenance transactions independent of normal Harness orchestration."""

from contextlib import contextmanager, nullcontext
import os
from pathlib import Path
import re
import secrets
import stat
import time

from lib.harness.dispatch import plan_objects, private_storage, session_flow, session_integration, session_storage, write_guard
from lib.hosts.host_events import SESSION_UUID
from lib.maintenance import authorization, filesystem
from lib.runtime import private_files, record_io as records
from lib.runtime.contracts import Fault, TaskGraphError, fault_details, require
from lib.runtime.platform_fs import directory_lock, directory_path_binding
from plugins import runtime_store
from plugins.maintenance import component_store


SHA = re.compile(r"[0-9a-f]{64}\Z")
NONCE = re.compile(r"[0-9a-f]{32}\Z")
MAINTENANCE = "maintenance-transactions"
_PROTECTED = session_flow.ACTIVE | {"awaiting_qa", "documenting"}
_STABLE = {"queued", "paused", "failed", "cancelled", "awaiting_preparation", "awaiting_visual",
           "accepted", "closed", "consulted", "reverified", "abandoned"}


def _fault(path, error):
    return {"path": str(path), **fault_details(error), "detail": str(error)}


def _plan_identity(folder, state, host):
    project, identity, pm = state["identity"]
    root = Path(project)
    require(pm.startswith(host + ":") and SESSION_UUID.fullmatch(pm.partition(":")[2])
            and private_storage.physical_name(root, directory=True) == root
            and private_storage.node_identity(root) == identity
            and folder.name == records.digest(private_storage.json_body([project, pm])),
            "private plan identity or root does not match", code=Fault.CHANGED)
    return root, pm


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _native_data_for_scope(root, host):
    if root.name != session_storage.STABLE:
        return root
    data = runtime_store.plugin_data_root(host)
    parent = session_storage.namespace(data, host)
    require(parent is not None and root == parent / session_storage.STABLE,
            "maintenance history scope differs from the current native account", code=Fault.PERMISSION)
    return data


@contextmanager
def _base(root, host=None):
    info = filesystem.physical(root)
    require(stat.S_ISDIR(info.st_mode), "maintenance root must be a directory")
    parent = session_storage.namespace(_native_data_for_scope(root, host), host) if host else None
    account = directory_lock(parent, deadline=time.monotonic()+5) if parent else nullcontext()
    with account, directory_lock(root, deadline=time.monotonic() + 5) as fd:
        require(os.path.samestat(info, os.fstat(fd)), "maintenance root changed", code=Fault.CHANGED)
        verify = directory_path_binding(root, fd)
        verify()
        yield fd, verify
        verify()


def _inventory(root, host):
    plans, errors, owned = [], [], set()
    data = _native_data_for_scope(root, host)
    seen = set()
    for base in session_storage.roots(data, host):
        parent = base / "workflows"
        if os.path.lexists(parent):
            require(not filesystem.physical(parent).st_mode & 0o077, "workflow parent is not private", code=Fault.PERMISSION)
            for folder in sorted(parent.iterdir()):
                try:
                    require(SHA.fullmatch(folder.name), "unknown workflow directory")
                    require(folder.name not in seen, "conflicting native PM histories", code=Fault.CHANGED)
                    seen.add(folder.name)
                    require(not filesystem.physical(folder).st_mode & 0o077, "workflow directory is not private", code=Fault.PERMISSION)
                    with directory_lock(folder, shared=True, deadline=time.monotonic() + 5):
                        file = folder / "plan.json"
                        objects = plan_objects.PlanObjects(file)
                        state = private_storage.read_plan(file, objects=objects)
                        if state is None and base.name == session_storage.STABLE:
                            # SessionStart may reserve an empty physical leaf before the PM
                            # proposes anything. Only its registered original can be empty.
                            require(session_storage.registered_identity(data, host, folder) is not None
                                    and not any(folder.iterdir()), "unknown empty native history", code=Fault.MISSING)
                            continue
                        require(state is not None, "missing committed workflow original", code=Fault.MISSING)
                        project, pm = _plan_identity(folder, state, host)
                        require(session_storage.locate(data, project, pm) == folder,
                                "workflow history location differs", code=Fault.CHANGED)
                        require(isinstance(state["tasks"], dict), "invalid private plan", code=Fault.CORRUPT)
                        jobs = list(session_integration.jobs(state["tasks"]))
                        require(all(job["status"] in _PROTECTED | _STABLE for job in jobs),
                                "unknown workflow status requires inspection", code=Fault.CORRUPT)
                        guards = write_guard.view(project)
                        active = (state.get("recover_guard") or any(job.get("guard") or job["status"] in _PROTECTED for job in jobs)
                                  or any(row["owner"].startswith(pm + "/") for row in guards))
                        plans.append({"folder": folder, "state": state, "objects": objects, "project": project,
                                      "pm": pm, "protected": bool(active)})
                        if base == root:
                            owned.update({root, parent, folder})
                            if objects.verified:
                                owned.add(objects.folder)
                except (OSError, ValueError, RuntimeError, KeyError, TypeError, RecursionError) as exc:
                    errors.append(_fault(folder, exc))
    store = root / "runtime"
    runtime_state = None
    if os.path.lexists(store):
        try:
            filesystem.physical(store)
            runtime_state = runtime_store._state(store, host)
            if runtime_state:
                for pin in runtime_state["retained"]:
                    runtime_store._installed_manifest(store, pin, host)
                    # Immutable runtime payloads and host-managed caches are
                    # never made writable by ordinary permission repair.
                    owned.update({root, store})
        except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
            errors.append(_fault(store, exc))
    components = root / "components" / component_store.PRODUCT
    component_status = None
    if os.path.lexists(components):
        try:
            registry = component_store.registry_record(components)
            require(registry is not None, "component inventory not published", code=Fault.COMPONENT_REGISTRY)
            component_store.verified_version(components, registry["version"], registry["sha256"])
            from lib.harness.dispatch.session_roles import PACKAGE
            descriptor = component_store.descriptor(PACKAGE / "plugins/maintenance/component.json")
            component_status = {"version": registry["version"], "sha256": registry["sha256"],
                                "matches_package": registry["version"] == descriptor["version"] and
                                registry["sha256"] == descriptor["artifact"]["sha256"]}
            # The independent component owner verifies existing registry and
            # artifact before any mutable parent receives its owner-write bit.
            owned.update({root, components.parent, components, components / "artifacts", components / "versions"})
            if registry["version"] == descriptor["version"] and not component_status["matches_package"]:
                raise component_store.ComponentError("component_version_conflict")
        except (component_store.ComponentError, OSError, ValueError, KeyError, TypeError) as exc:
            errors.append(_fault(components, exc))
    return plans, errors, owned, runtime_state, component_status


def _handoffs(root, plan, references, markers):
    folder = plan["folder"]
    receipts = folder / "handoff-ownership"
    if not os.path.lexists(receipts):
        return []
    require(not filesystem.physical(receipts).st_mode & 0o077, "handoff receipts are not private", code=Fault.PERMISSION)
    rows = []
    for proof in sorted(receipts.iterdir()):
        body = plan_objects.read_bytes(proof, private_storage.MAX_INDEX_BYTES)
        saved = records.decode(body)
        name = saved["name"]
        require(set(saved) == {"name", "size", "sha256", "node", "owner"}
                and isinstance(name, str) and (re.fullmatch(r"xy-[0-9a-f]{32}\.(?:activation\.txt|review\.json)", name)
                     or private_storage.REVIEW_FILE_NAME.fullmatch(name))
                and proof.name == records.digest(name.encode())
                and saved["owner"] == plan["objects"].owner, "handoff ownership proof invalid", code=Fault.CORRUPT)
        target = folder / name
        if str(target) in references or name.split(".", 1)[0] in markers:
            continue
        if os.path.lexists(target):
            row = filesystem.file_row(root, target, effect="清除未发布交接原件", recovery="删除后不可恢复")
            require(saved["node"] == [row["stamp"][0], row["stamp"][1], row["stamp"][-1]]
                    and saved["sha256"] == row["sha256"] and saved["size"] == row["size"],
                    "registered handoff changed", code=Fault.CHANGED)
            rows.append(row)
        rows.append(filesystem.file_row(root, proof, effect="清除对应交接所有权记录", recovery="删除后不可恢复"))
    return rows


def _orphan_objects(root, plan, references):
    objects = plan["objects"]
    if not objects.verified:
        return []  # Legacy JSON supplies no independent object ownership proof.
    known = {"plan.json", "plan.json.committed", "plan-objects", "handoff-ownership", "native-command-evidence"}
    require(all(child.name in known or re.fullmatch(r"xy-[0-9a-f]{32}(?:\.(?:activation\.txt|review\.json))?|pretool-[0-9a-f]{64}", child.name)
                or private_storage.REVIEW_FILE_NAME.fullmatch(child.name)
                for child in plan["folder"].iterdir()), "unclassified plan originals require inspection", code=Fault.CORRUPT)
    reachable = set(objects.verified)
    rows = []
    for file in sorted(objects.folder.iterdir()):
        if file.name in reachable or file.name in references or str(file) in references:
            continue
        require(SHA.fullmatch(file.name), "unknown plan object", code=Fault.CORRUPT)
        # Verify the actual salted object and its complete structure. A corrupt
        # or incomplete orphan cannot be safely reclaimed by its name alone.
        orphan = plan_objects.PlanObjects(plan["folder"] / "plan.json")
        orphan.load(file.name)
        rows.append(filesystem.file_row(root, file, effect="清除不可达计划原件", recovery="删除后不可恢复"))
    objects.verify_unchanged()
    return rows


def _preview(root, host, operation, root_fd, authority):
    plans, errors, owned, runtime_state, component_status = _inventory(root, host)
    pending = []
    if filesystem.exists_at(root_fd, MAINTENANCE):
        with filesystem.directory(root_fd, root, (MAINTENANCE,), authority=authority) as (transactions_fd, parent_chain, verify_parent):
            private_storage.require_private_directory(transactions_fd)
            names = sorted(os.listdir(transactions_fd))
            verify_parent()
            for name in names:
                node = root / MAINTENANCE / name
                try:
                    require(NONCE.fullmatch(name), "unknown maintenance transaction", code=Fault.CORRUPT)
                    with filesystem.directory(root_fd, root, (MAINTENANCE, name), authority=verify_parent) as (fd, chain, verify):
                        private_storage.require_private_directory(fd)
                        require(chain[:-1] == parent_chain, "maintenance transaction moved", code=Fault.CHANGED)
                        if filesystem.exists_at(fd, "journal.json"):
                            journal = _read_object(Path("journal.json"), parent_fd=fd)
                            with _quarantine(root, root_fd, name, fd, chain, verify) as (_, quarantine_chain, verify_quarantine):
                                require(journal.get("parents") == quarantine_chain, "maintenance journal directory changed", code=Fault.CHANGED)
                                if not filesystem.exists_at(fd, "result.json"):
                                    pending.append(name)
                                else:
                                    result = _read_object(Path("result.json"), parent_fd=fd)
                                    require(result.get("status") in {"completed", "reconciled"}, "unknown maintenance result", code=Fault.CORRUPT)
                                verify_quarantine()
                        else:
                            proposal = _read_object(Path("proposal.json"), parent_fd=fd)
                            require(proposal.get("parents") == chain, "maintenance proposal directory changed", code=Fault.CHANGED)
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    errors.append(_fault(node, exc))
            verify_parent()
    references = {string for plan in plans for string in _strings(plan["state"])}
    objects, retained = [], list(errors)
    if operation == "cleanup" and pending:
        retained.append({"code": str(Fault.PENDING), "next_action": "recover_cleanup_transaction", "transactions": pending})
    if operation == "cleanup" and not errors and not pending:
        for plan in plans:
            folder = plan["folder"]
            if plan["protected"]:
                retained.append({"path": str(folder), "code": str(Fault.BUSY),
                                 "next_action": "verify_original_process_stop"})
                continue
            if not folder.is_relative_to(root):
                retained.append({"path": str(folder), "code": str(Fault.PERMISSION),
                                 "next_action": "use_original_history_maintenance_scope"})
                continue
            try:
                # An inactive plan can have queued tasks; the base lock excludes
                # any cooperating plan publication during this observation.
                with directory_lock(folder, deadline=time.monotonic() + 5):
                    if plan["objects"].verified:
                        plan["objects"].verify_unchanged()
                    markers = {s for s in references if re.fullmatch(r"xy-[0-9a-f]{32}", s)}
                    rows = _orphan_objects(root, plan, references) + _handoffs(root, plan, references, markers)
                    objects.extend(rows)
            except (OSError, ValueError, RuntimeError, KeyError, TypeError, RecursionError) as exc:
                retained.append(_fault(folder, exc))
    elif operation == "permissions":
        for node in sorted(owned):
            try:
                row = filesystem.permission_row(root, node)
                if row:
                    objects.append(row)
            except (OSError, ValueError, RuntimeError) as exc:
                retained.append(_fault(node, exc))
    anchors = [{"folder": str(plan["folder"]), "pm": plan["pm"],
                "project": str(plan["project"]), "protected": plan["protected"],
                "digest": records.digest(plan["objects"].base_raw)} for plan in plans]
    # All roots, immutable plan pointers, concrete object identities, sizes and
    # byte digests contribute to the same scope. No caller controls file paths.
    plan = {"host": host, "root": str(root), "root_node": private_storage.node_identity(root),
            "operation": operation, "objects": objects, "count": len(objects), "bytes": sum(row["size"] for row in objects),
            "plans": anchors, "retained": retained, "pending_transactions": pending, "component": component_status, "runtime": (
                {"active": runtime_state["active"], "previous": runtime_state["previous"],
                 "retained": runtime_state["retained"], "pointer": records.json_digest(runtime_state),
                 "pending_cleanup": runtime_store._pending_cleanup(runtime_state)} if runtime_state else None)}
    return dict(plan, revision=records.json_digest(plan))


def preview(root, host, operation):
    with _base(root, host) as (fd, authority):
        return _preview(root, host, operation, fd, authority)


def _read_object(path, *, parent_fd=None):
    body = plan_objects.read_bytes(path, private_storage.MAX_INDEX_BYTES, parent_fd=parent_fd)
    require(body is not None, "missing maintenance transaction original", code=Fault.MISSING)
    return records.decode(body)


@contextmanager
def _transaction(root, root_fd, authority, nonce, *, create=False):
    if create:
        filesystem.mkdir_at(root_fd, MAINTENANCE, authority, existing=True)
    with filesystem.directory(root_fd, root, (MAINTENANCE,), authority=authority) as (parent, identities, verify_parent):
        private_storage.require_private_directory(parent)
        if create:
            filesystem.mkdir_at(parent, nonce, verify_parent)
        with filesystem.directory(root_fd, root, (MAINTENANCE, nonce), authority=verify_parent) as (fd, chain, verify):
            require(chain[:-1] == identities, "maintenance transaction parent changed", code=Fault.CHANGED)
            private_storage.require_private_directory(fd)
            yield fd, chain, verify


@contextmanager
def _quarantine(root, root_fd, nonce, transaction_fd, transaction_chain, authority, *, create=False):
    if create:
        filesystem.mkdir_at(transaction_fd, "quarantine", authority)
    with filesystem.directory(root_fd, root, (MAINTENANCE, nonce, "quarantine"), authority=authority) as (fd, chain, verify):
        require(chain[:-1] == transaction_chain, "maintenance quarantine parent changed", code=Fault.CHANGED)
        private_storage.require_private_directory(fd)
        yield fd, chain, verify


def prepare_native(root, host, operation, project, pm):
    with _base(root, host) as (root_fd, authority):
        plan = _preview(root, host, operation, root_fd, authority)
        require(pm.startswith(host + ":") and any(row["pm"] == pm and row["project"] == str(project)
                for row in plan["plans"]), "native approval must use an original local PM", code=Fault.AUTHORIZATION)
        nonce = secrets.token_hex(16)
        question = authorization.native_question(plan, nonce)
        with _transaction(root, root_fd, authority, nonce, create=True) as (fd, chain, verify):
            record = {"plan": plan, "question": question, "project": str(project), "pm": pm, "parents": chain}
            private_files.save_json_at(fd, "proposal.json", record, verify)
        return {"plan": plan, "proposal": nonce, "question": question}


def _apply(root, root_fd, authority, plan):
    if plan["operation"] == "permissions":
        # 无需额外日志：权限修复只添加 owner-write，重新预检可继续中断的幂等修复。
        for item in plan["objects"]:
            authority()
            filesystem.repair_permission(root_fd, root, item)
        authority()
        return {"status": "completed", "completed": [item["path"] for item in plan["objects"]],
                "count": len(plan["objects"]), "bytes": 0, "revision": plan["revision"]}
    nonce = secrets.token_hex(16)
    completed = []
    try:
        with _transaction(root, root_fd, authority, nonce, create=True) as (transaction_fd, chain, verify_transaction):
            with _quarantine(root, root_fd, nonce, transaction_fd, chain, verify_transaction, create=True) as (quarantine_fd, quarantine_chain, verify_quarantine):
                private_files.save_json_at(transaction_fd, "journal.json", {"plan": plan, "parents": quarantine_chain}, verify_quarantine)
                for i, item in enumerate(plan["objects"]):
                    filesystem.remove_file(root_fd, root, item, quarantine_fd, str(i),
                                           verify_quarantine=verify_quarantine, authority=authority)
                    completed.append(item["path"])
                    # 每步原件记录独占发布，避免覆盖历史或竞争写入的日志。
                    private_files.save_json_at(transaction_fd, f"progress-{i}.json", {"completed": completed}, verify_quarantine)

                def verify_result():
                    verify_quarantine()
                    require(not os.listdir(quarantine_fd) and all(
                        not filesystem.original_present(root_fd, root, item, authority=authority) for item in plan["objects"]),
                        "maintenance result could not be observed", code=Fault.CHANGED)
                    verify_quarantine()

                private_files.save_json_at(transaction_fd, "result.json", {"status": "completed", "completed": completed},
                                           verify_result, rollback_publication=True)
    except (OSError, ValueError, RuntimeError) as exc:
        exc.maintenance_transaction = nonce
        raise
    return {"status": "completed", "transaction": nonce, "completed": completed,
            "count": len(completed), "bytes": plan["bytes"], "revision": plan["revision"]}


def apply_desktop(root, host, operation):
    plan = preview(root, host, operation)
    if not plan["objects"]:
        return {"status": "nothing_eligible", "plan": plan}
    if operation == "cleanup":
        private_storage.json_body({"plan": plan})
    authorization.approve_desktop(plan)
    with _base(root, host) as (fd, authority):
        actual = _preview(root, host, operation, fd, authority)
        require(actual == plan, "maintenance preview changed", code=Fault.CHANGED)
        return _apply(root, fd, authority, plan)


def apply_native(root, host, operation, nonce):
    require(NONCE.fullmatch(nonce), "invalid maintenance proposal")
    with _base(root, host) as (fd, authority):
        with _transaction(root, fd, authority, nonce) as (transaction_fd, chain, verify):
            record = _read_object(Path("proposal.json"), parent_fd=transaction_fd)
            require(record.get("parents") == chain, "maintenance proposal directory changed", code=Fault.CHANGED)
            require(not filesystem.exists_at(transaction_fd, "consumed.json"), "maintenance decision already consumed", code=Fault.AUTHORIZATION)
            plan = _preview(root, host, operation, fd, authority)
            require(plan == record["plan"] and authorization.native_question(plan, nonce) == record["question"],
                    "maintenance preview changed", code=Fault.CHANGED)
            require(any(row["pm"] == record["pm"] and row["project"] == record["project"] for row in plan["plans"]),
                    "maintenance decision changed PM or project", code=Fault.AUTHORIZATION)
            decision = authorization.observe_native(record["question"], Path(record["project"]), record["pm"])
            # 核验的原生决定先消费，随后才允许不可逆清理；目录移动时不得继续执行。
            private_files.save_json_at(transaction_fd, "consumed.json", {"event": decision}, verify)
            return _apply(root, fd, verify, plan)


def recover_cleanup(root, host, nonce):
    """Reconcile a crash without deleting or overwriting an unknown object."""
    require(NONCE.fullmatch(nonce), "invalid maintenance transaction")
    with _base(root, host) as (fd, authority):
        with _transaction(root, fd, authority, nonce) as (transaction_fd, chain, verify_transaction):
            with _quarantine(root, fd, nonce, transaction_fd, chain, verify_transaction) as (quarantine_fd, quarantine_chain, verify_quarantine):
                journal = _read_object(Path("journal.json"), parent_fd=transaction_fd)
                plan = journal["plan"]
                require(journal.get("parents") == quarantine_chain and plan["root"] == str(root)
                        and plan["root_node"] == private_storage.node_identity(fd)
                        and plan["host"] == host and plan["operation"] == "cleanup"
                        and plan["revision"] == records.json_digest({k: v for k, v in plan.items() if k != "revision"}),
                        "maintenance transaction root or integrity changed", code=Fault.CHANGED)
                restored, retained, absent, present = [], [], [], []
                registered = {str(i) for i in range(len(plan["objects"]))}
                verify_quarantine()
                for name in os.listdir(quarantine_fd):
                    if name not in registered:
                        retained.append({"path": str(root / MAINTENANCE / nonce / "quarantine" / name),
                                         "code": str(Fault.CORRUPT), "next_action": "preserve_and_inspect_original"})
                verify_quarantine()
                for i, item in enumerate(plan["objects"]):
                    path = Path(item["path"])
                    try:
                        verify_quarantine()
                        if filesystem.exists_at(quarantine_fd, str(i)):
                            filesystem.restore_file(fd, root, item, quarantine_fd, str(i),
                                                    verify_quarantine=verify_quarantine, authority=authority)
                            restored.append(str(path))
                        elif filesystem.original_present(fd, root, item, authority=authority):
                            present.append(str(path))
                        else:
                            absent.append(str(path))
                        verify_quarantine()
                    except (OSError, ValueError) as exc:
                        # 隔离区身份失效时终止整个恢复，不能把已搬走的原件误报为缺失。
                        verify_quarantine()
                        retained.append(_fault(path, exc))
                result = {"status": "needs_review" if retained else "reconciled", "restored": restored, "present": present,
                          "absent": absent, "retained": retained, "next_action": "repeat_read_only_preflight"}

                def verify_result():
                    verify_quarantine()
                    require(not os.listdir(quarantine_fd) and all(
                        filesystem.original_present(fd, root, item, authority=authority) == (item["path"] not in absent)
                        for item in plan["objects"]), "maintenance recovery result changed", code=Fault.CHANGED)
                    verify_quarantine()

                if not retained:
                    verify_result()
                    if not filesystem.exists_at(transaction_fd, "result.json"):
                        private_files.save_json_at(transaction_fd, "result.json", result, verify_result, rollback_publication=True)
                return result


def register_history(data, host, project, pm, entry, entry_sha256):
    """Index the original ledger after an interrupted Codex SessionStart, without publishing credentials."""
    from lib.harness.dispatch import native_evidence
    from lib.hosts import pm_inputs
    require(host == 'codex' and Path.cwd() == project and SHA.fullmatch(entry_sha256),
            'history registration requires the original Codex project and source digest')
    owner = native_evidence._check_actor(project, pm, host)
    require(pm_inputs.verify_pm_session(host, owner, project), 'missing original PM evidence')
    require(session_storage.namespace(data, host) and session_storage.origin_base(data, host, entry) == data
            and entry.parent.name == 'xy-workflow' and not (data / 'runtime').exists(),
            'expected the fixed host marketplace entry')
    runtime_store._fixed_source(entry, host, entry_sha256)
    session_storage.register(data, project, pm, entry, entry_sha256, history_only=True)
    with session_storage.transaction(data, project, pm) as folder:
        with directory_lock(folder, shared=True, deadline=time.monotonic()+5):
            state = private_storage.read_plan(folder / 'plan.json')
            require(state and _plan_identity(folder, state, host) == (project, pm),
                    'invalid original history', code=Fault.CHANGED)
            return dict(status='indexed', tasks={key: job['status'] for key, job in state['tasks'].items()},
                        history=len(state.get('history', [])), credentials_issued=False,
                        next_action='resume_original_native_session')


def recover_plan(root, host, project, pm, package, pin, *, stopped_task=None):
    require(pm.startswith(host + ":") and SESSION_UUID.fullmatch(pm.partition(":")[2]), "invalid original PM")
    with _base(root, host):
        folder = session_storage.locate(root, project, pm)
        filesystem.physical(folder)
        with directory_lock(folder, shared=True, deadline=time.monotonic()+5) as descriptor:
            original_node = private_storage.node_identity(descriptor)
            verify_folder = directory_path_binding(folder, descriptor)
            state = private_storage.read_plan(folder / "plan.json")
            verify_folder()
        require(state is not None and _plan_identity(folder, state, host) == (project, pm),
                "missing matching original plan", code=Fault.MISSING)
    receipts, pending = [], []
    with private_storage.offline_recovery(host, root, package, pin, state.get("runtime_origins", {}),
                                          identity=(project, pm, folder, original_node)):
        if stopped_task is not None:
            task = state["tasks"].get(stopped_task)
            require(task and task.get("binding") and task["status"] in session_flow.RECOVERABLE
                    and not state.get("recover_guard"), "no single bound stop to reconcile")
            # No caller-supplied release, result or process evidence. The normal
            # stop transition verifies the exact original binding under lock.
            settled = session_flow.change(project, pm, "stop", dict(id=stopped_task), require_existing=True,
                                          expected_binding=task["binding"], report_feedback=False)
            return {"status": "reconciled", "receipts": [
                {"id": stopped_task, "action": "stop", "status": settled["status"]}]}
        for task in state["tasks"].values():
            for job in (task, task.get("integration")):
                if not job or job["status"] not in {"writing", "reviewing", "consulting"}:
                    continue
                binding = job.get("binding", {})
                if job["status"] == "writing" and (not binding.get("shared_workspace") or
                        job.get("ui") in {"prototype_first", "prototype_only"}):
                    pending.append({"id": task["id"], "action": "deliver", "code": str(Fault.PENDING),
                                    "next_action": "resume_original_delivery"})
                    continue
                action = {"writing": "deliver", "reviewing": "review", "consulting": "consult"}[job["status"]]
                route = action if job is task else "integrate"
                try:
                    outcome = session_flow.session_native.recovery_result(project, pm, binding)
                    data = dict(id=task["id"], original_outcome=True)
                    if route == "integrate":
                        data["phase"] = action
                    if action == "review":
                        data["verdict"] = outcome
                    if outcome in {"PASS", "DELIVERED"}:
                        data["auto_evidence"] = True
                    settled = session_flow.change(project, pm, route, data, require_existing=True,
                                                  expected_binding=binding, report_feedback=False)
                except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
                    pending.append({"id": task["id"], "action": route, **fault_details(exc)})
                else:
                    receipts.append({"id": task["id"], "action": route, "status": settled.get("status")})
        # No automatic abandonment. A missing launch record cannot prove that no work started.
        result = session_flow.change(project, pm, "recover", {}, require_existing=True)
    original = session_flow.view(project, pm)
    result["ready"] = original["ready"]
    return {"status": "reconciled", **result, "receipts": receipts, "pending_receipts": pending,
            "original": {"tasks": [{key: row[key] for key in ("id", "status", "revision", "next_action") if key in row}
                                   for row in original["tasks"]], "ready": original["ready"]}}


def runtime_action(store, args):
    """Reuse the normal runtime transaction and archive contracts, without Hooks."""
    from argparse import Namespace
    identity = args.host, None, None
    operation = args.command.removeprefix("runtime-")
    if operation == "restore":
        require(bool(args.candidate_manifest) == bool(args.candidate_sha256), "candidate manifest and digest must be paired")
        manifest_path = args.candidate_manifest or args.manifest
        manifest_pin = args.candidate_sha256 or args.manifest_sha256
        path = store._store(args.host)
        with directory_lock(path, deadline=time.monotonic() + 5) as locked, _base(path.parent, args.host) as (root_fd, authority):
            verify_store = directory_path_binding(path, locked)
            authority()
            verify_store()
            state = store._state(path, args.host)
            require(state and state["active"] == manifest_pin,
                    "restore requires the original active candidate manifest", code=Fault.INCOMPATIBLE)
            target = path / state["active"]
            if os.path.lexists(target):
                store._installed(path, state["active"], args.host)
                return {"status": "already_verified", "active": state["active"]}
            body = store._read(manifest_path, private=False)
            _, artifact = store._parse_manifest(body, state["active"], args.host)
            raw = store._read(manifest_path.parent / artifact["path"], private=False)
            require(records.digest(raw) == artifact["sha256"], "active recovery archive digest differs", code=Fault.CORRUPT)
            stage_name = ".xy-restore-" + secrets.token_hex(16)
            with filesystem.directory(root_fd, path.parent, (path.name,), authority=authority) as (dest_fd, chain, verify_dest):
                require(os.path.samestat(os.fstat(dest_fd), os.fstat(locked)), "runtime lock directory changed", code=Fault.CHANGED)
                filesystem.mkdir_at(dest_fd, stage_name, verify_dest)
                stage = path / stage_name
                with filesystem.directory(root_fd, path.parent, (path.name, stage_name), authority=verify_dest) as (source_fd, source_chain, verify_source):
                    require(source_chain[:-1] == chain, "runtime recovery staging parent changed", code=Fault.CHANGED)
                    filesystem.mkdir_at(source_fd, state["active"], verify_source)
                    with filesystem.directory(source_fd, stage, (state["active"],), authority=verify_source) as (staged_fd, _, verify_staged):
                        staged = stage / state["active"]
                        filesystem.write_new_file(staged_fd, staged, (store.MANIFEST,), body, 0o600, verify_staged)
                        store._unpack(raw, staged / args.host, write_entry=lambda relative, content, mode: filesystem.write_new_file(
                            staged_fd, staged, (args.host, *relative.parts), content, mode, verify_staged))
                        store._installed(stage, state["active"], args.host)
                        verify_staged()
                        require(store._state(path, args.host) == state and not filesystem.exists_at(dest_fd, target.name),
                                "active recovery target changed", code=Fault.CHANGED)
                    filesystem.publish_directory(source_fd, staged.name, dest_fd, target.name, verify_source, verify_dest)
                    require(not os.listdir(source_fd), "runtime staging contains unknown entries", code=Fault.CHANGED)
                    verify_source()
                # 仅清除自己刚生成且仍为空的暂存目录。失败保留实体与原活动指针。
                filesystem.remove_directory(root_fd, path.parent, stage, source_chain[-1], chain, stage_name + "-empty")
                verify_dest()
            store._installed(path, state["active"], args.host)
            verify_store()
            authority()
            return {"status": "restored", "active": state["active"], "path": str(target)}
    if operation in {"preflight", "activate"}:
        manifest = args.candidate_manifest or args.manifest
        digest = args.candidate_sha256 or args.manifest_sha256
        require(bool(args.candidate_manifest) == bool(args.candidate_sha256), "candidate manifest and digest must be paired")
        return store._change(Namespace(command=operation, manifest=manifest, sha256=digest, backup=None,
                                       backup_sha256=None, origin_root=args.origin_root, origin_sha256=args.origin_sha256), identity)
    if operation in {"preview-cleanup", "cleanup"}:
        request = Namespace(command="preview-cleanup", sha256=args.active, backup=args.backup,
                            backup_sha256=args.backup_sha256)
        preview = store._change(request, identity)
        if operation == "preview-cleanup":
            return preview
        if preview["cleanup"]["count"]:
            authorization.approve_desktop(preview["cleanup"])
        request.command = "verify-upgrade"
        request.expect_revision = preview["revision"]
        request._approved_cleanup = preview["revision"]
        return store._change(request, identity)
    from lib.harness.dispatch.session_roles import PACKAGE
    identity = args.host, PACKAGE, records.digest(store._read(PACKAGE / "sources.json"))
    request = Namespace(command="preview-rollback")
    preview = store._change(request, identity)
    if operation == "preview-rollback":
        return preview
    target = preview["previous"]
    authorization.approve_desktop({"host": args.host, "root": str(args.data_root), "operation": "runtime-rollback",
                                   "objects": [{"path": target["path"], "size": 0, "effect": "切换活动运行时",
                                                "recovery": "保留当前运行时用于回滚"}], "bytes": 0})
    return store._change(Namespace(command="rollback", expect_revision=preview["revision"]), identity)


def guard_permissions(host, *, interactive=False):
    """Repair only the existing cross-host arbiter directory, preserving all guards."""
    root = write_guard.storage_root()

    def inspect():
        record = _read_object(root / "active.json")
        require(isinstance(record["guards"], list) and record["checksum"] == write_guard._digest(record["guards"]),
                "original shared guard record differs", code=Fault.CORRUPT)
        file = filesystem.physical(root / "initialized")
        require(stat.S_ISREG(file.st_mode) and file.st_size == 0, "shared guard ownership marker differs", code=Fault.CORRUPT)
        row = filesystem.permission_row(root, root)
        return {"host": host, "root": str(root), "root_node": private_storage.node_identity(root),
                "operation": "guard-permissions", "objects": [row] if row else [], "bytes": 0,
                "guard_count": len(record["guards"]), "guard_sha256": records.json_digest(record)}

    if not os.path.lexists(root):
        return {"status": "missing", "root": str(root), "code": str(Fault.MISSING), "next_action": "locate_original_evidence"}
    with _base(root):
        plan = inspect()
    if not interactive or not plan["objects"]:
        return plan
    authorization.approve_desktop(plan)
    with _base(root, host) as (fd, authority):
        require(inspect() == plan, "shared guard changed", code=Fault.CHANGED)
        authority()
        filesystem.repair_permission(fd, root, plan["objects"][0])
        authority()
        return {"status": "completed", "root": str(root), "guard_count": plan["guard_count"]}
