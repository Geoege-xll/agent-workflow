"""在登记、派发和交付的既有边界检查项目文档，不把当前工作树反推成历史授权。"""

from collections import Counter
import os
from pathlib import Path
import secrets
import stat
import sys
import unicodedata

from lib.documents.knowledge import adapter_layout, execution_lines
from lib.documents.plan_documents import parse_plan
from lib.documents.safe_documents import identity, snapshot
from lib.documents.standard_paths import canonical_standard_path
from lib.harness.dispatch import private_storage, legacy_ledger
from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError


def _accepted_digest(plan):
    # 允许追加草稿、范围和进度。仅保护主题身份、已交付行为、验收版本和证据。
    from lib.documents.plan_documents import SECTIONS
    return records.digest(private_storage.json_body([
        plan.topic_id, plan.accepted_version, plan.stage == "removed",
        plan.sections.get(SECTIONS[4]), plan.approval_basis, plan.acceptance_evidence]))


def _mount_digest(path, node):
    # 只固定原始链接文本，绝不跟随或以目标反选可信目录。与普通文件摘要分开，
    # 防止后续把链接送入常规文件读取器，或仅凭目标相同就认可交付工具。
    target = os.readlink(bytes(path))
    if list(identity(path.lstat())) != node:
        raise TaskGraphError("prototype mount changed during inspection")
    return records.digest(target)


def _inventory(root, *, initial=False, prototype=None):
    """从文档根遍历，包含未跟踪和忽略路径。二进制文件流式取摘要，特殊节点不跟随。"""
    files = {}
    pending = [root / "docs"]
    while pending:
        path = pending.pop()
        try:
            info = path.lstat()
        except FileNotFoundError:
            if path == root / "docs":
                continue
            raise
        if stat.S_ISDIR(info.st_mode):
            # 子目录不可借助同名链接替换其父目录。
            if path.resolve(strict=True) != path:
                raise TaskGraphError("unsafe project document directory")
            pending.extend(path.iterdir())
            if identity(path.lstat()) != identity(info):
                raise TaskGraphError("document tree changed during inspection")
            continue
        name = path.relative_to(root).as_posix()
        item = {"node": list(identity(info))}
        if initial and path.suffix == ".md" and stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
            # 历史稿可能含旧执行段、损坏编码等。对未动文件不补验旧规则，只为修改后
            # 的逐行增量比较记录可识别材料的摘要，不能把已存在的旧行当成本轮新增。
            try:
                raw, node = snapshot(path)
            except (UnicodeError, ValueError):
                # 内容非文本的旧稿也可按摘要证明未改动。
                item["sha256"] = records.file_digest(root, name)
            else:
                if node != identity(info):
                    raise TaskGraphError("document changed before registration")
                item["sha256"] = records.digest(raw)
                text = raw.decode()
                item["lines"] = execution_lines(text)
                if "主题 ID" in text:
                    try:
                        plan = parse_plan(text, name, selected=True)
                    except ValueError:
                        pass  # 未选用的历史稿仍按原规则处理。
                    else:
                        item["accepted"] = _accepted_digest(plan)
        elif initial and prototype is not None and stat.S_ISLNK(info.st_mode):
            from lib.documents.prototype_file_entry import MOUNT
            if path == root / prototype / MOUNT:
                item["target_sha256"] = _mount_digest(path, item["node"])
        elif initial and stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
            item["sha256"] = records.file_digest(root, name)
            if prototype is not None and path == root / prototype / ".gitignore":
                from lib.documents.prototype_file_entry import delivery_ignore

                # 只记精确后像的散列。无法按文本读取的历史忽略文件仍受旧字节保护，
                # 不允许把它视作不存在，也不借此授予目录内其他隐藏文件权限。
                try:
                    raw, node = snapshot(path)
                except ValueError:
                    pass
                else:
                    if node != identity(info):
                        raise TaskGraphError("prototype ignore file changed during registration")
                    item["prepared_sha256"] = records.digest(delivery_ignore(raw))
        files[name] = item
    return files


def _identity(root, data, original, entry, request):
    return {"project": str(root), "node": data["project_node"], "record": original,
            "parent": entry["parent_node"], "request": request}


def _location(root, data, original, entry, request):
    with legacy_ledger.connect(root) as conn:
        binding = legacy_ledger.bound_document(conn, data["pm"], original, request)
    return private_storage.document_path(root, binding["sha256"]), {
        "identity": _identity(root, data, original, entry, request), "binding": binding}


def _workspaces(root, entry, request):
    return {str(root): private_storage.node_identity(root),
            **{member["root"]: member["node"] for member in entry["members"].values()
               if member["request"] == request}}


def _layout(root, tasks):
    adapter, docs, _ = adapter_layout(root)
    if adapter and any(task.get("controlled_document_access", {}).get("adapter", adapter) != adapter
                       for task in tasks):
        raise TaskGraphError("document policy requires the selected project adapter")
    return {"adapter": adapter, "docs": docs}


def _owner(task, path):
    return task["task_type"] == "writer" and any(path.is_relative_to(name) for name in task["owned_paths"])


def _prototype(path, docs, tasks):
    return (path.suffix in {".html", ".htm", ".css", ".js", ".mjs", ".svg"} and docs
            and path.is_relative_to(Path(docs["standards_root"]) / "prototype")
            and any(task.get("role") == "xy-uiux" and task.get("surface_kind") == "design_ui"
                    and task.get("design_mode") != "standards_only" and _owner(task, path) for task in tasks))


def _grants(root, tasks, docs):
    for task in tasks:
        if task["task_type"] != "writer":
            continue
        for name in task.get("owned_paths", ()):
            path = Path(name)
            if not path.is_relative_to("docs"):
                continue
            if path.suffix == ".md" or _prototype(path, docs, [task]):
                continue
            # 目录授权仍须逐文件复核，扩展名和目录名都不是授予其他产物的通行证。
            if not path.suffix or (root / path).is_dir():
                continue
            raise TaskGraphError(f"execution artifacts belong in Harness, not project documents: {path}")


def check_destination(root, path):
    """禁止主动在项目文档下产生任务原件或导出包，先处理相对路径和实际目录别名。"""
    destination = Path(path).resolve()
    if (destination.is_relative_to(root / "docs")
            or (root / "docs").exists() and any(parent.samefile(root / "docs")
                                                 for parent in destination.parents if parent.exists())):
        raise TaskGraphError("task records belong in Harness, not project documents")


def register(root, data, original, entry, previous, snap, *, mount_review=None):
    """持 PM 登记锁，在索引发布前为新请求固定前像。同路径重新登记不能覆盖仍在用的基线。"""
    check_destination(root, original)
    existing = {member["request"] for member in (previous or {}).get("members", {}).values()}
    requests = {task["request_id"] for task in snap.tasks}
    from lib.harness.dispatch.document_projection import FIELD, paths
    for task in snap.tasks:
        if (task["task_type"] == "writer" and task["workflow_level"] == "Full"
                and task["id"] not in (previous or {}).get("members", {})):
            paths(root, task.get("controlled_document_access", {}).get("adapter"), task.get(FIELD))
    layout = _layout(root, snap.tasks)
    _grants(root, snap.tasks, layout["docs"])
    documents = {}
    for request in requests:
        if request in existing:
            check(root, data, original, snap.tasks, request, snap.source["standards_contract"], entry=entry,
                  mount_review=mount_review)
            continue
        key = _identity(root, data, original, entry, request)
        workspaces = _workspaces(root, entry, request)
        prototype = Path(layout["docs"]["standards_root"]) / "prototype" if layout["docs"] else None
        baseline = {"identity": key, "original_sha256": snap.descriptor["sha256"], "layout": layout,
                    "registration": secrets.token_hex(32), "workspace_nodes": workspaces,
                    "workspaces": {workspace: _inventory(Path(workspace), initial=True, prototype=prototype)
                                   for workspace in workspaces}}
        # 只在内存准备字节。待登记事务通过所有权、占用和原件核验后再发布。
        documents[request] = private_storage.json_body(
            {"baseline": baseline, "sha256": records.digest(private_storage.json_body(baseline))})
    return documents


def _baseline(root, data, original, entry, request):
    path, expected = _location(root, data, original, entry, request)
    binding = expected["binding"]
    with private_storage.state_directory(path.parent, create=False):
        raw = private_storage.read_private_bytes(path)
    value = records.decode(raw) if raw else None
    baseline = value.get("baseline") if isinstance(value, dict) else None
    if (not isinstance(baseline, dict) or baseline.get("identity") != expected["identity"]
            or records.digest(raw) != binding["sha256"]
            or baseline.get("original_sha256") != binding["original_sha256"]
            or baseline.get("workspace_nodes") != _workspaces(root, entry, request)
            or records.digest(private_storage.json_body(baseline)) != value.get("sha256")):
        raise TaskGraphError("missing or changed document baseline for this registered request; "
                             "restore the original PM pool evidence or replan under a new reviewed request")
    return baseline, binding


def _unchanged(workspace, name, before, current):
    prior = before.get(name, {})
    node = current.get(name, {}).get("node")
    return prior.get("node") == node or bool(
        node and prior.get("sha256") and node[2] == prior["node"][2]
        and records.file_digest(workspace, name) == prior["sha256"])


def _renumbered(workspace, old, node, old_ignore, new_ignore):
    # 工作区已由 _baseline 按卷 UUID 和根 inode 复核。macOS 重启后 st_dev 可能漂移，
    # 只认同卷、同一链接与同一旁证文件同步换号，含纳秒时间的其余属性均须原样保留。
    # 这与未改动的历史文件同义，不解析旧目标，也不赋予原型工具或页面任何信任。
    return (sys.platform == "darwin" and old_ignore and old[0] != node[0]
            and node[1:] == old[1:] and stat.S_ISLNK(node[2]) and node[3] == 1
            and old_ignore[0] == old[0] and new_ignore[0] == node[0] == workspace.stat().st_dev
            and old_ignore[1:] == new_ignore[1:] and stat.S_ISREG(new_ignore[2]) and new_ignore[3] == 1)


def _prepared_files(workspace, layout, before, current, tasks, *, protection=None, mount_review=None):
    """先排除等价替换。只有真实的准备写入需要当前设计授权。"""
    docs = layout["docs"]
    if not docs:
        return set()
    from lib.documents import prototype_file_entry as delivery
    from lib.documents.prototype_review import mount_data_dir

    prototype = Path(docs["standards_root"]) / "prototype"
    ignore = (prototype / ".gitignore").as_posix()
    mount = (prototype / delivery.MOUNT).as_posix()
    prior = before.get(mount, {})
    node = current.get(mount, {}).get("node")
    # 恢复凭证只约束该登记的这个链接。它不改变历史文件、页面授权或历史 QA 判断。
    if protection and prior and "target_sha256" not in prior:
        root, binding, request = protection
        key = legacy_ledger.mount_key(binding, workspace)
        saved = legacy_ledger.protected_mount(root, key)
        if saved:
            prior = saved
    same_ignore = _unchanged(workspace, ignore, before, current)
    if same_ignore and prior.get("node") == node:
        return {mount, ignore}
    if not {mount, ignore} <= current.keys():
        raise TaskGraphError("prototype delivery requires its managed mount and ignore file")
    target = None
    if prior and prior["node"] != node:
        old = prior["node"]
        if not stat.S_ISLNK(node[2]) or node[3] != 1 or node[2:5] != old[2:5]:
            raise TaskGraphError("prototype mount type, mode, link count or target changed")
        target = _mount_digest(workspace / mount, node)
        if "target_sha256" in prior and target != prior["target_sha256"]:
            raise TaskGraphError("prototype mount target changed since registration")
        if same_ignore and _renumbered(workspace, old, node, before.get(ignore, {}).get("node"), current[ignore]["node"]):
            return {mount, ignore}
    candidates = [name for name in current if name.endswith(".html") and Path(name).parent == prototype]
    pages = [name for name in candidates
             if _prototype(Path(name), docs, tasks) and delivery.entry_present(snapshot(workspace / name)[0])]
    recover = False
    if not pages:
        # 无设计授权时，历史页只能复核既有挂载，不能授权新建或改写。
        # 旧基线未保存目标，只能认同一节点的时间漂移，不能按长度补推旧目标。
        if not prior or not same_ignore:
            raise TaskGraphError("new prototype mount or changed .gitignore requires an authorized design page")
        recover = "target_sha256" not in prior and node[:2] != prior["node"][:2]
        if recover and (mount_review is None or not protection):
            raise TaskGraphError("legacy prototype mount baseline lacks target evidence for a replaced link; "
                                 "original PM may use register --preview-mount")
        pages = [name for name in candidates if before.get(name, {}).get("sha256")
                 and _unchanged(workspace, name, before, current) and delivery.entry_present(snapshot(workspace / name)[0])]
        if not pages:
            raise TaskGraphError("prototype mount replacement requires an unchanged prepared page from registration")
    catalog = delivery.require_prepared(workspace, layout["adapter"], pages, data_dir=mount_data_dir())
    raw, ignore_node = snapshot(workspace / ignore)
    expected = (before[ignore].get("prepared_sha256") if ignore in before
                else records.digest(delivery.delivery_ignore(None)))
    if (records.digest(raw) != expected or ignore_node[2] & 0o111
            or ignore in before and ignore_node[2] != before[ignore]["node"][2]):
        raise TaskGraphError("prototype .gitignore must preserve user content and only ignore the managed entry")
    if recover:
        # 新保护只能从核验通过的当前发布开始。不得借同图设计权限确认其它页面的改写。
        if (any(not _unchanged(workspace, name, before, current)
                for name in (before.keys() | current.keys()) - {mount} if Path(name).is_relative_to(prototype))
                or _mount_digest(workspace / mount, node) != target):
            raise TaskGraphError("restore the registered prototype files before mount recovery")
        mount_review.append(dict(key=key, baseline=binding, request_id=request, workspace=str(workspace),
                                 mount=mount, link=dict(node=node, target_sha256=target),
                                 ignore_node=list(ignore_node), pages=sorted(pages),
                                 catalog_sha256=records.digest(private_storage.json_body(catalog))))
    return {mount, ignore}


def _selected_topic(workspace, name, tasks):
    # 大小写及 Unicode 等价拼写取决于项目所在卷。只归并同一实体，
    # 保留区分大小写卷上确实不同的两个主题。
    for task in tasks:
        for selected in task.get("controlled_document_projection", {}).get("affected_features", []):
            if selected == name:
                return True
            try:
                if (workspace / name).samefile(workspace / selected):
                    return True
            except FileNotFoundError:
                # 删除后无法再按节点核对，不能靠大小写或组合字符改写原件定位。
                if unicodedata.normalize("NFD", selected).casefold() == unicodedata.normalize("NFD", name).casefold():
                    return True
    return False


def _changed(workspace, path, prior, docs, tasks, *, standards=None):
    """先按真实配置和授权审查载体，再检查新增执行明细。既有主题允许 PM 与并行请求按主题维护。"""
    name = path.as_posix()
    if any(part.startswith(".") for part in path.parts):
        raise TaskGraphError(f"hidden document is outside project knowledge: {name}")
    if path.suffix != ".md" and not _prototype(path, docs, tasks):
        raise TaskGraphError(f"execution artifacts belong in Harness, not project documents: {name}")
    raw, node = snapshot(workspace / path)
    body = raw.decode()
    if node[2] & 0o111 or "\0" in body or execution_lines(body) - Counter(prior.get("lines", {})):
        raise TaskGraphError(f"execution detail belongs in Harness, not project documents: {name}")
    if name == docs.get("standards"):
        # PM 维护索引，不给 Writer 增加写权限。图校验已逐任务核对受控阅读与
        # 当前合同的一致性，这里还须让物理索引、适配器和合同的实际字节相符。
        if (not standards or standards["index_path"] != name
                or Path(standards["root"]) != Path(docs["standards_root"])
                or standards["index_fingerprint"] != records.digest(raw)):
            raise TaskGraphError(f"STANDARDS index requires the refreshed project fingerprint: {name}")
        return
    from lib.harness.qa.projection import projection_kind
    if docs and projection_kind(name, docs) == "plan":
        plan = parse_plan(body, name, selected=True)
        if _selected_topic(workspace, name, tasks):
            baseline = prior.get("accepted")
            preserved = baseline == _accepted_digest(plan) if baseline else plan.accepted_version == "none"
            if not preserved and not any(
                    task["state"] == "QA_PASSED" and doc["projected_sha256"] == records.digest(raw)
                    and (workspace / name).samefile(workspace / doc["path"])
                    for task in tasks for doc in task.get("qa_projection", {}).get("documents", [])):
                raise TaskGraphError(f"preserve the accepted topic baseline until QA projection: {name}")
        return
    if docs and path.is_relative_to(docs["standards_root"]) and not _prototype(path, docs, tasks):
        if not canonical_standard_path(name, docs["standards_root"]):
            raise TaskGraphError(f"invalid project standard path: {name}")
    if any(_owner(task, path) and name in task["owned_paths"] for task in tasks) or _prototype(path, docs, tasks):
        return
    if any(task["state"] == "QA_PASSED" and doc["path"] == name and doc["projected_sha256"] == records.digest(raw)
           for task in tasks for doc in task.get("qa_projection", {}).get("documents", [])):
        return
    raise TaskGraphError(f"document outside authorized Writer or PM projection paths: {name}")


def check(root, data, original, tasks, request, standards, *, entry=None, mount_review=None):
    """复核真实工作区，独立于 Writer 的改动声明和 Git 状态，缺失证据不补采。"""
    if entry is None:
        entry = data["records"][original]
    baseline, binding = _baseline(root, data, original, entry, request)
    layout = _layout(root, tasks)
    if layout != baseline["layout"]:
        raise TaskGraphError("project document layout changed since registration; restore the reviewed adapter")
    _grants(root, tasks, layout["docs"])
    for location, before in baseline["workspaces"].items():
        workspace = Path(location)
        if workspace != root and not workspace.exists() and entry["footprint"]["settled"]:
            continue
        if (workspace.resolve(strict=True) != workspace
                or private_storage.node_identity(workspace) != baseline["workspace_nodes"][location]):
            raise TaskGraphError("document workspace changed since registration")
        # 对跨请求图，权限按本次受审请求和物理工作区相交。其他请求的合法主题事实
        # 仍按适配器的主题合同识别，不转借其他 Writer 对原型、规范和任意说明的权限。
        scoped = [task for task in tasks if task["request_id"] == request and task["id"] in entry["members"]
                  and entry["members"][task["id"]]["root"] == location]
        current = _inventory(workspace)
        prepared = _prepared_files(workspace, layout, before, current, scoped,
                                   protection=(root, binding, request), mount_review=mount_review)
        for name in current:
            if name not in prepared and not _unchanged(workspace, name, before, current):
                _changed(workspace, Path(name), before.get(name, {}), layout["docs"], scoped, standards=standards)
        for name in before.keys() - current.keys():
            if _selected_topic(workspace, name, scoped):
                raise TaskGraphError(f"preserve the accepted topic baseline until QA projection: {name}")
            if not any(_owner(task, Path(name)) for task in scoped):
                raise TaskGraphError(f"preserve pre-existing project document outside ownership: {name}")
    return binding


def check_publication(root, target, previous, current):
    """在原件 CAS 内复核新交付。读历史、失败和释放路径不被新的文档规则阻断。"""
    from lib.harness.dispatch.legacy_index import publication_index

    def tasks(record):
        return [record["task"]] if "task" in record else record.get("tasks", [])

    if (root is None or not isinstance(previous, dict) or not isinstance(current, dict)
            or current.get("schema_version") != 2 or not isinstance(tasks(previous), list)
            or not isinstance(tasks(current), list)):
        return
    prior = {task["id"]: task for task in tasks(previous)
             if isinstance(task, dict) and isinstance(task.get("id"), str)}
    selected = set()
    for task in tasks(current):
        if not isinstance(task, dict) or not isinstance(task.get("id"), str) or not isinstance(task.get("request_id"), str):
            continue
        old = prior.get(task["id"])
        if old and ((task.get("state") != old.get("state") and task.get("state") in records.COMPLETED_STATES)
                    or any(task.get(field) and task.get(field) != old.get(field)
                           for field in ("qa_projection", "request_receipt", "foundation_receipt", "qa_batch_receipts"))):
            selected.add(task["request_id"])
    if selected:
        data = publication_index(root, target, selected)
        if data is not None:
            for request in selected:
                check(root, data, str(target), tasks(current), request, current["standards_contract"])
