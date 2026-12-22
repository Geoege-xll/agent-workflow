"""单树 Full 的验收快照。只供恢复和 Stop 解释历史，不参与当前交付授权。"""

import copy
from dataclasses import dataclass
from pathlib import Path

from lib.documents.standard_paths import builtin_source_path
from lib.harness.qa import foundation, projection
from lib.harness.settlement import closeout
from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError


def _builtin_leaves(source):
    return {name: leaf["content_fingerprint"] for leaf in source["standards_contract"]["leaves"]
            if (name := builtin_source_path(leaf["path"]))}


def frozen_standards(source):
    """只保全原图实际采用的内置规则原文。项目文档仍按已有投影合同保全。"""
    from lib.documents.validate_project_docs import read_builtin_standard_sources

    leaves = _builtin_leaves(source)
    if not leaves:
        return {}
    sources = read_builtin_standard_sources(Path(__file__).resolve().parents[3])
    if any(records.digest(sources[name].encode()) != sha for name, sha in leaves.items()):
        raise TaskGraphError("built-in standards changed before QA publication")
    return {name: sources[name] for name in leaves}


def _original_rules(index, entry, qa, original, leaves):
    from lib.harness.dispatch import historical_evidence
    from lib.runtime.safe_text import read_file

    # 上一版未在 PASS 中保存规则原文。仅从原 PM 私有领取绑定的实体包读取，
    # 不执行旧包，也不接受任务图或命令行指向的其他目录。
    claim = entry["claims"][qa["id"]]
    target = {"record": str(original), "request_id": qa["request_id"], "task_id": qa["id"]}
    if claim["target"] != target or claim["previous_sha256"] != qa["claim_basis_sha256"]:
        raise TaskGraphError("original QA claim changed")
    if qa["agent_ref"]["host"] == "codex":
        binding = records.decode(historical_evidence._private_body(historical_evidence._codex_worker_receipt(index, target)))
        if binding["claim"] != claim or binding["role"] != qa["role"]:
            raise TaskGraphError("original Codex Review source changed")
        package = Path(binding["source"]["root"])
        expected = binding["source"]["manifest_sha256"]
    elif qa["agent_ref"]["host"] == "claude":
        package, expected = historical_evidence.read_claude_source(index, claim, qa["role"])
    else:
        raise TaskGraphError("missing original Review source")
    if not package.is_absolute() or package.resolve(strict=True) != package:
        raise TaskGraphError("invalid original package root")
    body = read_file(package / "sources.json")
    if not body or records.digest(body) != expected:
        raise TaskGraphError("original package manifest changed")
    payload = records.decode(body)["payload_sha256"]
    if any(payload.get(name) != sha for name, sha in leaves.items()):
        raise TaskGraphError("original package rules differ from the reviewed fingerprints")
    return {name: read_file(package / name) for name in leaves}


def retired_catalog(root, pm_id, index, entry, source, original):
    """只供恢复已退役的单树图。用真正的原始规则及其冻结摘要重验图，不签发任何授权。"""
    from lib.harness.dispatch import qa_settlement
    from lib.harness.task_graph import cli
    from lib.harness.task_graph.standards import historical_builtin_catalog

    tasks = source["tasks"]
    qa = next(task for task in tasks if foundation.is_full_reviewer(task) and "qa_batch_parent" not in task)
    if (source.get("worktree_integrations") or qa["state"] != "QA_PASSED"
            or not all(t.get("agent_retired") is True and t["id"] in source[closeout.FIELD] for t in tasks)):
        raise TaskGraphError("current standards required for unfinished graph")
    seal = qa_settlement.retired_seal(root, pm_id, index, original, qa)
    leaves = _builtin_leaves(source)
    if "accepted_standards" in seal:
        sources = {name: text.encode() for name, text in seal["accepted_standards"].items()}
    else:
        sources = _original_rules(index, entry, qa, original, leaves)
    if not leaves or sources.keys() != leaves.keys():
        raise TaskGraphError("incomplete historical standards")
    catalog = historical_builtin_catalog(source, sources)
    cli._execute("validate", source, root=root, record_path=original, builtin_catalog=catalog)
    return catalog


def _verify_scope(source, qa, writers, pack, files, seal):
    # 正式 PASS 要求实际读取值与采用的全部权威一致。因而可从原包和原图恢复这部分
    # 输入，仍须逐项复算当时的冻结范围及含审查轮次的检查点，不能直接相信文件清单。
    inputs = foundation.request_inputs(source, qa, writers)
    if pack.get("qa_supplemental_writers"):
        inputs["qa_supplemental_writers"] = pack["qa_supplemental_writers"]
    expected = foundation.request_authorities(
        qa, writers, pack["standards_contract"], pack.get("reviewed_ui_changes", []))
    authorities = {}
    for path, values in expected.items():
        authorities[path], = values
    inputs["prototype_authority"] = {
        ref["path"]: ref["content_fingerprint"] for writer in writers
        for ref in writer.get("ui_change", {}).get("design_authority_refs", [])
        if ref["kind"] == "prototype_contract"}
    checkpoint, scope = foundation.request_digests(qa, inputs, pack, files, authorities)
    if (checkpoint != pack["qa_checkpoint_fingerprint"] or scope != seal["scope_fingerprint"]
            or "qa_scope_ref" in qa and scope != pack["task"]["qa_scope_fingerprint"]):
        raise TaskGraphError("accepted files differ from the frozen QA checkpoint")


def _supplements(root, pm_id, rows, snap, pack, files):
    from lib.harness.dispatch.qa_settlement import _graph_bytes

    external = {(other.descriptor["path"], task["id"]): (other, task)
                for other, task in rows if other is not snap and task["task_type"] == "writer"}
    for accepted in pack.get("qa_supplemental_writers", []):
        ref = accepted["record"]
        other, task = external.pop((ref["path"], accepted["task_id"]))
        if (task["agent_ref"] != accepted["agent_ref"] or task.get("task_revision") != accepted["revision"]
                or task["state"] != "BUILD_VERIFIED"):
            return False
        # 另一个原件在退役时会改变 SHA。只逆投影这项登记增量，并要求恢复字节
        # 完全匹配 QA 冻结值；任何额外任务、合同或状态变动均不能继承旧 PASS。
        before = copy.deepcopy(other.source)
        for item in before.get("tasks", [before.get("task")]):
            if item["request_id"] == task["request_id"] and item.get("agent_retired"):
                before[closeout.FIELD].pop(item["id"])
                item.pop("agent_retired")
        if not before[closeout.FIELD]:
            before.pop(closeout.FIELD)
        if records.digest(_graph_bytes(before)) != ref["sha256"]:
            return False
        delivered = _verified_files(root, pm_id, Path(ref["path"]), task)
        if any(files[path] != delivered[path] or files[path][0] != sha
               for path, sha in accepted["files"].items()):
            return False
        for proof in accepted["evidence"]:
            closeout.verify_evidence(proof)
    return not external


def _verified_files(root, pm_id, original, writer, *, publications=None, index=None):
    from lib.harness.dispatch.legacy_records import BUILD_VERIFICATION_PREFIX
    from lib.harness.dispatch.writer_to_qa import _delivery_identity

    # 只取最后一次晋级的构建，复用清理前对已封存文件、检查日志及私有交付的核验。
    # 旧轮次即使文件字节相同，也不能代替本次领取和实际原生身份。
    entry = next(text for text in reversed(writer["acceptance_evidence"])
                 if text.startswith(BUILD_VERIFICATION_PREFIX))
    build = records.decode(entry[len(BUILD_VERIFICATION_PREFIX):])
    target = {"record": str(original), "request_id": writer["request_id"], "task_id": writer["id"]}
    identity = _delivery_identity(root, pm_id, target, writer)
    proof = build["verification"]
    data = records.decode(records.read_record(closeout.evidence_path(proof), root=root))
    if any(data[key] != value for key, value in identity.items()):
        raise TaskGraphError("retired Writer verification identity changed")
    tuple(closeout._build_references(entry, original))
    if publications is not None:
        from lib.harness.dispatch import writer_to_qa
        seal = writer_to_qa._read_seal(index, identity)
        publications[writer["id"]] = seal["previous_sha256"], seal["writer_sha256"]
    return build["files"]


def _legacy_files(source, deliveries, paths):
    # 旧封存没有独立文件表。同一文件允许先后交接，按依赖闭包选最后一位交付者，
    # 不按任务名、时间戳或数组顺序猜测，缺项和无序冲突都不能借用现工作树补齐。
    files = {}
    for path in paths:
        candidates = {key for key, delivery in deliveries.items() if path in delivery}
        last, = [key for key in candidates if candidates <= foundation.closure(source, key)]
        files[path] = deliveries[last][path]
    return files


def _documents(source, qa, files):
    operation = qa.get("qa_projection", {})
    baselines = qa.get("qa_projection_baselines", {})
    entries = operation.get("documents", [])
    if not baselines.keys() <= {item["path"] for item in entries}:
        return False
    if operation:
        projection.validate_shape(qa)
        if "head_revision" in operation or operation["adapter"] != projection.reviewed_adapter(source, qa):
            return False
    for item in entries:
        prior = item["reviewed"]
        closeout.verify_evidence(prior)
        name = item["path"]
        if (prior["sha256"] == item["projected_sha256"]
                or name in baselines and baselines[name] != prior["sha256"]
                or name in files and files[name] != [prior["sha256"], 0]):
            return False
    return True


def settled(root, pm_id, index, rows):
    """在原 PM 锁内核对已退役请求。返回 None 走实时核验，证据失配返回 False。"""
    return _snapshot(root, pm_id, index, rows, retired_only=True)


def _snapshot(root, pm_id, index, rows, *, retired_only):
    from lib.harness.dispatch import qa_settlement

    reviewers = [(snap, task) for snap, task in rows if task["task_type"] == "qa" and "qa_batch_parent" not in task]
    if len(reviewers) != 1:
        return None
    snap, qa = reviewers[0]
    source = snap.source
    if (not foundation.is_full_reviewer(qa) or qa["state"] != "QA_PASSED"
            or qa["request_id"] in source.get("worktree_integrations", {})
            or retired_only and not all(task.get("agent_retired") for _, task in rows)):
        return None
    try:
        retired = [(other, task) for other, task in rows if task.get("agent_retired")]
        if (not qa.get("request_receipt")
                or any(other.external_occupancy or task.get("withdrawal") or not task.get("agent_ref") for other, task in rows)
                or any(not closeout.retired(other, task, pm_id=pm_id) for other, task in retired)):
            return False
        if retired and len(retired) != len(rows):
            return False
        if not retired_only and closeout._work_blocker(rows):
            return False
        if retired:
            closeout.verify_preservation(rows, pm_id=pm_id)
        original = Path(snap.descriptor["path"])
        seal, pack = qa_settlement.settled_pass(root, pm_id, index, original, qa, snap)
        writers = foundation.request_writers(source, qa, builtin_catalog=snap.historical_catalog)
        scope = qa.get("qa_scope_ref")
        if "foundation_task_id" in qa:
            # 最终原包包含已经生效的阶段回执；这里只确认同一阶段的原件仍在，
            # 绝不把已过期的 Foundation 当成在办功能的前置授权。
            if pack["task"]["foundation_receipt"] != qa["foundation_receipt"]:
                return False
            foundation._evidence_bytes(qa["foundation_receipt"], root=root)
        elif not scope:
            return False
        gates = foundation.review_gates(qa, writers, pack)
        # 独立 QA 原件没有本图 Writer。只有封存的综合包明确列出跨原件交付时，
        # 才继续由 _supplements 逐项复核身份、修订、原件和文件，不能凭空集合通过。
        if (not writers and not (foundation.is_ordinary_reviewer(qa) and pack.get("qa_supplemental_writers"))
                or any(w["state"] != "BUILD_VERIFIED" or w.get("withdrawal") for w in writers)
                or pack["qa_checkpoint"] != {"kind": "request", "writer_ids": [w["id"] for w in writers]}
                or pack["task"]["agent_ref"] != qa["agent_ref"] or pack["task"].get("qa_scope_ref") != scope
                or qa["request_receipt"]["scope_fingerprint"] != pack["qa_checkpoint_fingerprint"]
                or pack.get("requirements_fingerprint") != source.get("requirements_fingerprint")
                or set(pack["approved_gates"]) != gates or not gates <= set(source["approved_gates"])
                or pack.get("solution_approval_sources", {}) != {gate: ref for gate, ref in
                    source.get("solution_approval_sources", {}).items() if gate in gates}):
            return False
        # 跨请求前置 Writer 由冻结的传递闭包决定。仍按各自原 request_id 查交付，
        # 不要求其他请求已整体退役，也不能把其审核结果算成本次请求的 PASS。
        publications = None if retired_only else {}
        deliveries = {w["id"]: _verified_files(root, pm_id, original, w, publications=publications, index=index)
                      for w in writers}
        if "accepted_files" in seal:
            files = seal["accepted_files"]
        elif not scope or pack.get("qa_supplemental_writers"):
            return None
        else:
            files = _legacy_files(source, deliveries, foundation._frozen_scope_paths(scope))
        if (not isinstance(files, dict) or not _documents(source, qa, files)
                or not _supplements(root, pm_id, rows, snap, pack, files)):
            return False
        _verify_scope(source, qa, writers, pack, files, seal)
        if not retired_only:
            return _publication(root, index, snap, qa, writers, pack, files, seal, deliveries, publications)
        return True
    except (OSError, ValueError, KeyError, TypeError, AttributeError, StopIteration):
        # 一项旧证据不可读只阻断所属请求。不得因当前源码碰巧相同而降级为历史通过。
        return False


@dataclass(frozen=True)
class _Publication:
    review: int
    changes: dict[str, int]
    files: dict


def _publication(root, index, snap, qa, writers, pack, files, seal, deliveries, publications):
    from lib.harness.dispatch import legacy_ledger
    from lib.harness.dispatch.document_projection import pending
    from lib.harness.qa import batches, writer_outcome

    # 仅解释单树普通综合审查的文件变动。规范、原型、投影和非文件结果仍走
    # 实时校验。完整验收不能从某个批次、跨请求引用或仅有路径所有权推导。
    if (not foundation.is_ordinary_reviewer(qa) or pack.get("qa_supplemental_writers")
            or set(files) != set(foundation._frozen_scope_paths(qa["qa_scope_ref"]))
            or pending(root, snap.source, qa) or snap.historical_catalog):
        return None
    for child in batches.reviewers(snap.source, qa):
        if not batches.completed(child):
            return None
        # 综合检查点已绑定每个批次的最后一次回执。逐项核对原件字节，
        # 不用要求旧批次仍与当前工作树一致的再次派发检查。
        foundation._evidence_bytes(child["qa_batch_receipts"][-1], root=root)
    projected = projection.verify_projection(snap.source, qa, root) if qa.get("qa_projection") else {}
    current = dict(files)
    for name, (_, after) in projected.items():
        if name in current:
            current[name] = [after, 0]
    for name, values in foundation.request_authorities(qa, writers, pack["standards_contract"]).items():
        try:
            actual = foundation._authority_digest(root, name)
        except FileNotFoundError:
            actual = None
        if values != {projected[name][0] if name in projected else actual}:
            return None
    foundation._prototype_authority(root, writers, pack, True)
    writer_outcome.verify_review(root, qa, writers)
    order = legacy_ledger.publication_order(root, index.parent.name, snap)
    review = order[seal["previous_sha256"], seal["published_sha256"]]
    changes = {}
    for writer in writers:
        if writer["request_id"] != qa["request_id"]:
            continue
        sequence = order[publications[writer["id"]]]
        if not 0 < sequence < review:
            return None
        for name, value in deliveries[writer["id"]].items():
            if name in current and current[name] == value:
                changes[name] = max(changes.get(name, 0), sequence)
    return _Publication(review, changes, current)


def superseded(root, pm_id, index, entries, snapshots, rows):
    """仅供持锁恢复使用。原验收仍然属于原请求，不进入当前交付或依赖准入。"""
    from lib.harness.dispatch import historical_evidence

    prior = _snapshot(root, pm_id, index, rows, retired_only=False)
    if not prior:
        return False
    try:
        actual = {name: foundation._scoped_content(root, name) for name in prior.files}
        drift = {name for name, value in prior.files.items() if value != actual[name]}
        if not drift:
            return False
        candidates = []
        request = rows[0][1]["request_id"]
        for snap in snapshots:
            for task in snap.tasks:
                other = task["request_id"]
                if (other == request or task["state"] != "QA_PASSED" or not foundation.is_ordinary_reviewer(task)
                        or "qa_batch_parent" in task or "qa_scope_ref" not in task
                        or not drift.intersection(foundation._frozen_scope_paths(task["qa_scope_ref"]))):
                    continue
                related = closeout.request_tasks(snapshots, other)
                # 按请求过滤时只保证已锁住全部 Full 图；不得漏掉其它登记原件。
                if (set(historical_evidence._request_entries(entries, other)) != {s.descriptor["path"] for s, _ in related}
                        or historical_evidence._request_scope_errors(root, entries, snapshots, other)):
                    return False
                proof = _snapshot(root, pm_id, index, related, retired_only=False)
                if not proof:
                    return False
                if proof.review > prior.review:
                    candidates.append(proof)
        # 对每项取最后一次正式审查，回退到较早的已审字节也不能冒充最新交付。
        # 新 Writer 和新综合 PASS 都必须晚于原 PASS。不同请求可以各自覆盖部分文件。
        for name in drift:
            latest = max((p for p in candidates if name in p.files), key=lambda p: p.review, default=None)
            if not latest or latest.changes.get(name, 0) <= prior.review or latest.files[name] != actual[name]:
                return False
        return True
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False
