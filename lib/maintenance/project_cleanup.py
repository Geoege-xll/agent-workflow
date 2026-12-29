"""Read-only project cleanup inventory. Existing maintenance authority stays separate."""
from contextlib import ExitStack
import os
from pathlib import Path
import stat
import time

from lib.delivery.archive_equivalence import archive_evidence
from lib.harness.dispatch import private_storage, session_flow, session_integration, session_protected, write_guard
from lib.harness.qa import acceptance_retention
from lib.maintenance import filesystem
from lib.runtime import record_io
from lib.runtime.contracts import Fault, TaskGraphError, require
from lib.runtime.platform_fs import directory_lock, directory_path_binding
from lib.runtime.scope_fields import _scope_path, conservative_path_key, conservative_paths_overlap, is_within, safe_relative_path
from plugins import runtime_store


def _tree(root, name):
    target = _scope_path(root, name)
    nodes = {}
    aliases = set()

    def visit(path):
        relative = path.relative_to(root).as_posix()
        alias = conservative_path_key(relative)
        require(alias not in aliases and path.name.casefold() != ".git", "ambiguous or protected cleanup entry")
        aliases.add(alias)
        before = filesystem.stamp(filesystem.physical(path))
        if stat.S_ISDIR(before[4]):
            for child in sorted(path.iterdir()):
                visit(child)
            digest = None
        else:
            digest = record_io.file_digest(root, relative)
        require(before == filesystem.stamp(path.lstat()), "cleanup target changed during inspection", code=Fault.CHANGED)
        nodes[relative] = [before, digest]

    visit(target)
    # 目标节点一致还不足以证明父目录槽位一致，绑定到项目的物理父链。
    parents = {str(parent): filesystem.stamp(filesystem.physical(parent))[:5]
               for parent in target.parents if parent.is_relative_to(root)}
    return dict(nodes=nodes, parents=parents)


def _inputs(root, task):
    isolation_inputs = task.get("isolation", {}).get("scope", {}).get("inputs", [])
    paths = [*task.get("inputs", []), *isolation_inputs, *session_protected.inputs(task), *task.get("document_paths", []),
             *task.get("document_baseline", {}), task.get("adapter", "project.yaml"), task.get("prototype")]
    for name in paths:
        if name:
            yield root / name
    for receipt in (task.get("delivery", {}), task.get("review", {}), task.get("receipt", {})):
        for run in receipt.get("runs", []):
            yield root / run["path"]


def _runtime_references(plans):
    """Read only recorded runtime sources, with the same index contract as upgrade."""
    observations = {}
    for plan in plans:
        try:
            origins, incomplete = runtime_store.workflow_runtime_origins(plan["state"])
        except runtime_store.RuntimeFault as exc:
            raise TaskGraphError(str(exc), code=Fault.CORRUPT) from exc
        # 原来源应当是物理路径。即使原件已缺失，也不能忽略当前父链指向的其他位置，
        # 或将来源链接、非规范路径解释为与本次清理无关的完整索引。
        paths = {}
        for origin in origins:
            name = Path(origin)
            try:
                physical = name.resolve(strict=True)
            except FileNotFoundError:
                # 原来源可能只剩权威归档，允许缺失但仍能解析其已有父链。
                physical = name.resolve()
            except (OSError, RuntimeError):
                # 非严格 resolve 可能将循环链接或不可读路径原样返回，不能视为已核实。
                physical = None
            paths[origin] = str(physical) if physical is not None else None
        observations[(plan["project"], plan["pm"])] = (paths, incomplete)
    return observations


def classify(project, target, plans, proofs, *, currentness=None, runtime_references=None):
    """Classify references and record the acceptance checks consulted by this observation."""
    path = project / target
    findings = []
    if currentness is None:
        currentness = {}
    if runtime_references is None:
        runtime_references = _runtime_references(plans)

    def add(plan, kind, task=None):
        row = dict(classification=kind, pm=plan["pm"])
        if task:
            row.update(task=task["id"], revision=task["revision"])
        findings.append(row)

    for plan in plans:
        root, state, pm = plan["project"], plan["state"], plan["pm"]
        origins, incomplete = runtime_references[(root, pm)]
        if any(conservative_paths_overlap(path, original) or
               (physical is not None and conservative_paths_overlap(path, physical))
               for original, physical in origins.items()):
            add(plan, "protected_runtime")
        # 同宿主账户的其他项目也可使用本项目展开的包；旧历史缺完整来源索引时无法排除引用。
        if (incomplete or state.get("recover_guard") or any(original != physical for original, physical in origins.items())
                or (root == project and state.get("runtime_origins_complete") is not True)):
            add(plan, "protected_unknown")
        current = state["tasks"]
        jobs = list(session_integration.jobs(current))
        for task in [*jobs, *state.get("history", [])]:
            if "id" not in task or "paths" not in task:
                if root == project:
                    add(plan, "protected_unknown")
                continue
            if any(conservative_paths_overlap(path, source) for source in _inputs(root, task)):
                add(plan, "frozen_original", task)
            if root != project:
                if any(conservative_paths_overlap(path, root / name) for name in task["paths"]):
                    add(plan, "protected_unknown", task)
                continue
            if not any(conservative_paths_overlap(path, root / name) for name in task["paths"]):
                continue
            if task not in current.values() or len(session_integration._members(current, task)) > 1:
                add(plan, "protected_unknown", task)
                continue
            valid = task.get("status") == "closed" and session_flow._valid(
                root, pm, current, task, currentness.setdefault((root, pm), {}))
            kind = acceptance_retention.cleanup_classification(root, task, target, proofs, current_valid=valid)
            add(plan, kind or "protected_unknown", task)
    if not findings:
        return dict(path=target, classification="unclassified", findings=[])
    kinds = {row["classification"] for row in findings}
    if kinds <= {"proven_regenerable", "outside_acceptance"}:
        classification = "proven_regenerable" if "proven_regenerable" in kinds else "outside_acceptance"
    else:
        classification = "retain"
    return dict(path=target, classification=classification, findings=findings)


def _recheck_currentness(plans, observed):
    """Repeat the original acceptance checks once, including their actual dependencies."""
    material = []
    for plan in plans:
        root, pm = plan["project"], plan["pm"]
        before = observed.get((root, pm))
        if not before:
            continue
        current = plan["state"]["tasks"]
        after = {}
        for name, generation in before:
            task = current.get(name)
            require(task is not None and task.get("generation") == generation,
                    "cleanup acceptance observations changed", code=Fault.CHANGED)
            session_flow._valid(root, pm, current, task, after)
        require(before == after, "cleanup acceptance observations changed", code=Fault.CHANGED)
        material.append([str(root), pm, [[name, generation, valid] for (name, generation), valid in before.items()]])
    return material


def preview(data, host, project, targets, mappings, *, expected=None):
    """Lock native account and each plan through classification and recheck all observations.

    The returned revision is an observation, not permission to delete. Another host,
    arbitrary external process and later operations require their own preflight.
    """
    from lib.maintenance import workflow
    from lib.harness.dispatch import session_storage
    names = [safe_relative_path(name, "cleanup target") for name in targets]
    require(names and len(names) == len(set(names)) and not any(
                conservative_paths_overlap(a, b) for i, a in enumerate(names) for b in names[i+1:]),
            "cleanup targets must be separate physical project paths")
    with workflow._base(data, host), ExitStack() as locks:
        def inventory_nodes():
            return {str(base): sorted(child.name for child in (base / "workflows").iterdir())
                    if (base / "workflows").exists() else None for base in session_storage.roots(data, host)}

        before_inventory = inventory_nodes()
        plans, errors, _, _, _ = workflow._inventory(data, host)
        require(not errors, "incomplete native history inventory; retain cleanup targets", code=Fault.CORRUPT)
        for plan in sorted(plans, key=lambda item: item["folder"]):
            folder = plan["folder"]
            descriptor = locks.enter_context(directory_lock(folder, shared=True, deadline=time.monotonic()+5))
            verify = directory_path_binding(folder, descriptor)
            verify()
            require(private_storage.read_plan(folder / "plan.json") == plan["state"], "cleanup plan changed", code=Fault.CHANGED)
            locks.callback(verify)
        runtime_references = _runtime_references(plans)
        guards = write_guard.view(project)
        trees = {name: _tree(project, name) for name in names}
        proofs = [archive_evidence(project, *mapping) for mapping in mappings]
        require(not any(conservative_paths_overlap(project / name, project / proof.archive)
                        for name in names for proof in proofs),
                "cleanup includes authoritative archive")
        currentness = {}
        rows = [classify(project, name, plans, proofs, currentness=currentness,
                         runtime_references=runtime_references) for name in names]
        for row in rows:
            nodes = trees[row["path"]]["nodes"]
            row["files"] = sum(digest is not None for _, digest in nodes.values())
            row["logical_bytes"] = sum(stamp[6] for stamp, digest in nodes.values() if digest is not None)
            if row["classification"] == "proven_regenerable":
                row["archive_equivalence"] = [dict(path=proof.target, archive=proof.archive, files=len(proof.files))
                    for proof in proofs if is_within(proof.target, row["path"])]
        if guards:
            for row in rows:
                row.update(classification="retain", shared_guard=True)
        # 同一宿主的计划锁保持到回读结束。外部进程可改工作树，故全部对象及归档再次核对。
        require(trees == {name: _tree(project, name) for name in names}
                and all(record_io._scoped_content(project, proof.archive) == proof.fingerprint for proof in proofs),
                "cleanup observations changed", code=Fault.CHANGED)
        # 计划锁只保证计划原件，不能阻止外部改动冻结文件、输入或原始回执。
        # 复用报告的当前性核验，只重核本次分类实际查询的任务及其依赖。
        # 当前有效意味着原批准、快照和回执均与计划中的冻结摘要一致。
        acceptance = _recheck_currentness(plans, currentness)
        require(runtime_references == _runtime_references(plans)
                and guards == write_guard.view(project) and before_inventory == inventory_nodes()
                and all(private_storage.read_plan(plan["folder"] / "plan.json") == plan["state"] for plan in plans),
                "cleanup observations changed", code=Fault.CHANGED)
        revision = record_io.json_digest([host, str(project), trees, rows, guards,
            [[plan["pm"], record_io.json_digest(plan["state"])] for plan in plans],
            [[str(root), pm, references] for (root, pm), references in runtime_references.items()],
            acceptance, [[proof.target, proof.archive, proof.fingerprint] for proof in proofs]])
        require(expected is None or expected == revision, "cleanup preview changed", code=Fault.CHANGED)
    return dict(status="checked", host=host, project=str(project), revision=revision, candidates=rows,
                native_history_checked=True, deletion_authorized=False)
