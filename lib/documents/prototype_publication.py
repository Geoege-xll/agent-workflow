"""Recoverable cross-directory publication of verified prototype entry objects."""
from contextlib import contextmanager
import hashlib
import os
import re
import stat
from pathlib import Path
import uuid

from lib.documents import prototype_review as review
from lib.documents import validate_prototype_workspace as workspace
from lib.documents.prototype_targets import json_bytes
from lib.runtime.platform_fs import directory_path_binding, rename_exchange, rename_no_replace

JOURNAL = ".xy-entry-publication"
MANIFEST = "manifest.json"
COMMIT = "committed"
CHECKSUM = "manifest.sha256"
FINALIZED = "finalized"
INTENT = "intent.json"
INTENT_SHA = "intent.sha256"


def _identity(info):
    # rename 会改变 ctime；原有 inode、所有者、模式、链接数、大小和 mtime 仍须精确匹配。
    return [info.st_dev, info.st_ino, info.st_uid, info.st_gid, info.st_mode,
            info.st_nlink, info.st_size, info.st_mtime_ns]


def _directory_identity(fd):
    info = os.fstat(fd)
    return [info.st_dev, info.st_ino, info.st_uid, info.st_gid, info.st_mode]


def _node(fd, name, kind):
    try:
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if info.st_uid != os.getuid():
        raise ValueError("交付节点属主改变：" + name)
    if kind == "file" and stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
        payload = hashlib.sha256(review._read_at(fd, name, workspace.MAX_TEXT_FILE_SIZE)).hexdigest()
    elif kind == "link" and stat.S_ISLNK(info.st_mode):
        payload = os.readlink(name, dir_fd=fd)
    elif kind == "viewer" and stat.S_ISDIR(info.st_mode):
        directory = workspace._open_directory_at(fd, name, "交付浏览目录")
        try:
            if not os.path.samestat(info, os.fstat(directory)):
                raise ValueError("交付浏览目录改变")
            payload = {child: _node(directory, child, "file") for child in sorted(os.listdir(directory))}
        finally:
            os.close(directory)
    else:
        raise ValueError("交付节点类型改变：" + name)
    if _identity(os.stat(name, dir_fd=fd, follow_symlinks=False)) != _identity(info):
        raise ValueError("交付节点读取期间改变：" + name)
    return [_identity(info), payload]


def _value(node, kind):
    if node is None:
        return None
    payload = node[1]
    if kind == "viewer":
        return {name: child[1] for name, child in payload.items()}
    return payload


def _expected(value, kind):
    if value is None or kind == "link":
        return value
    if kind == "file":
        return hashlib.sha256(value).hexdigest()
    return {name: hashlib.sha256(body).hexdigest() for name, body in value.items()}


def _stage(fd, name, kind, body, mode, verify):
    verify()
    if kind == "file":
        review._write_at(fd, name, body, mode=mode)
    elif kind == "link":
        os.symlink(body, name, dir_fd=fd)
    else:
        os.mkdir(name, mode, dir_fd=fd)
        viewer = workspace._open_directory_at(fd, name, "交付浏览暂存目录")
        try:
            verify_viewer = _directory_member_binding(fd, viewer, name, verify)
            for child, data in body.items():
                verify_viewer()
                review._write_at(viewer, child, data, mode=0o644)
            verify_viewer()
            os.fsync(viewer)
        finally:
            os.close(viewer)
    os.fsync(fd)
    verify()


def _same_staging(actual, expected, kind):
    if actual == expected:
        return True
    # 已获得提交/回滚后，删除暂存 viewer 的进程可能中途退出。只接受同一目录
    # inode 和原清单的严格子集，任何后来加入/改变的文件都保留。
    return (kind == "viewer" and actual is not None and expected is not None
            and actual[0][:6] == expected[0][:6]
            and all(expected[1].get(name) == child for name, child in actual[1].items()))


def _remove(fd, name, kind, node, verify):
    verify()
    if not _same_staging(_node(fd, name, kind), node, kind):
        raise ValueError("暂存原件已变化，保留以供恢复：" + name)
    if kind == "viewer":
        directory = workspace._open_directory_at(fd, name, "交付浏览暂存目录")
        try:
            verify_directory = _directory_member_binding(fd, directory, name, verify)
            for child in os.listdir(directory):
                verify_directory()
                if _node(directory, child, "file") != node[1].get(child):
                    raise ValueError("暂存浏览原件已变化")
                verify_directory()
                os.unlink(child, dir_fd=directory)
            verify_directory()
            os.fsync(directory)
        finally:
            os.close(directory)
        verify()
        os.rmdir(name, dir_fd=fd)
    else:
        verify()
        os.unlink(name, dir_fd=fd)
    os.fsync(fd)
    verify()


def _operation_name(side, name, kind):
    if side == "project":
        return ((kind == "link" and name == ".xy-prototype-entry")
                or (kind == "viewer" and name == "xy-viewer")
                or (kind == "file" and (name == ".gitignore" or
                    bool(re.fullmatch(r"[a-z0-9][a-z0-9-]*\.html", name)) and name != "index.html")))
    if side == "ledger":
        return kind == "file" and name == "entry-migrations.json"
    return side == "delivery" and ((kind == "link" and name in {"entry.js", "shell.js", "assets"})
                                    or (kind == "file" and name == "catalog.js"))


def _apply(row, target, staging):
    name, slot, kind = row["name"], row["slot"], row["kind"]
    before, after = row["before"], row["after"]
    if _node(target, name, kind) != before or _node(staging, slot, kind) != after:
        raise ValueError("交付原件或暂存文件发生变化：" + name)
    if before is None:
        rename_no_replace(slot, name, staging, target)
    else:
        # 真正原子交换：竞态出现时原位置的新对象也只会进入私有暂存目录，绝不被覆盖销毁。
        rename_exchange(slot, name, staging, target)
    os.fsync(target)
    os.fsync(staging)
    if _node(target, name, kind) != after or _node(staging, slot, kind) != before:
        raise ValueError("交付竞争修改已保留：" + name)


def _rollback(row, target, staging, verify):
    name, slot, kind = row["name"], row["slot"], row["kind"]
    before, after = row["before"], row["after"]
    actual = _node(target, name, kind)
    try:
        saved = _node(staging, slot, kind)
    except ValueError:
        # 内核交换时竞争者可能把原路径换成另一节点类型。只在目标仍为我们的
        # 完整后像时归还它的对象，否则原竞争节点保存在可定位的暂存路径中。
        if actual == after:
            verify()
            rename_exchange(slot, name, staging, target)
            os.fsync(target)
            os.fsync(staging)
        raise
    if actual == after:
        verify()
        if saved is None and before is None:
            rename_no_replace(name, slot, target, staging)
        elif saved is not None:
            rename_exchange(slot, name, staging, target)
        else:
            raise ValueError("缺少迁移前原件，暂存日志已保留：" + name)
        os.fsync(target)
        os.fsync(staging)
        verify()
        actual, saved = _node(target, name, kind), _node(staging, slot, kind)
    # 暂存后像仍在意味着本操作尚未交换（或刚已归还竞争编辑），可以安全
    # 清除我们的后像并保留用户当前内容。原件仍在暂存的情形才需要人工回收。
    if actual != before and not _same_staging(saved, after, kind):
        raise ValueError("交付原件存在竞争编辑；保留原目录和暂存日志：" + name)
    if saved is not None and not _same_staging(saved, after, kind):
        raise ValueError("迁移前原件仍在暂存，保留原件：" + name)
    if saved is not None:
        _remove(staging, slot, kind, after, verify)


def _cleanup_committed(row, target, staging, verify):
    name, slot, kind = row["name"], row["slot"], row["kind"]
    if _node(target, name, kind) != row["after"]:
        raise ValueError("交付提交后出现用户修改，保留恢复原件：" + name)
    saved = _node(staging, slot, kind)
    if saved is not None:
        _remove(staging, slot, kind, row["before"], verify)


@contextmanager
def _external_stage(data_dir, identity, stage_id, *, create, ledger_fd, verify):
    _, root_fd = review._data_root(data_dir, create=False)
    project_fd = stage_fd = -1
    name = "delivery-publication-" + stage_id
    try:
        project_fd = review._child(root_fd, identity, create=False)
        if not os.path.samestat(os.fstat(project_fd), os.fstat(ledger_fd)):
            raise ValueError("迁移暂存目录不在原锁内")
        verify()
        if create:
            os.mkdir(name, 0o700, dir_fd=project_fd)
            os.fsync(project_fd)
        stage_fd = review._child(project_fd, name, create=False)
        verify()
        yield stage_fd, project_fd, name
    finally:
        if stage_fd >= 0: os.close(stage_fd)
        if project_fd >= 0: os.close(project_fd)
        os.close(root_fd)


def _validate(raw, prototype_fd, published, data_dir, identity, verify, *, intent=False):
    verify()
    state = review._closed_json(raw)
    if (not isinstance(state, dict) or set(state) != {"id", "project", "store", "project_node", "delivery_node", "operations"}
            or not isinstance(state["id"], str) or not re.fullmatch(r"[a-f0-9]{32}", state["id"])
            or state["project"] != identity or state["store"] != str(data_dir)
            or state["project_node"] != _directory_identity(prototype_fd)
            or state["delivery_node"] != _directory_identity(published)
            or not isinstance(state["operations"], list)):
        raise ValueError("迁移日志不属于当前原型和受管登记")
    pairs = set()
    for i, row in enumerate(state["operations"]):
        if (not isinstance(row, dict) or set(row) != {"side", "name", "kind", "slot", "before", "after"}
                or not all(isinstance(row[key], str) for key in ("side", "name", "kind", "slot"))
                or row["slot"] != str(i) or not _operation_name(row["side"], row["name"], row["kind"])
                or (row["side"], row["name"]) in pairs or not intent and not isinstance(row["after"], list)):
            raise ValueError("迁移日志节点无效")
        pairs.add((row["side"], row["name"]))
    return state


def _finish(prototype_fd, published, journal_fd, external, ledger_fd, raw, verify, *, committed):
    state = review._closed_json(raw)
    operation = _cleanup_committed if committed else _rollback
    rows = state["operations"] if committed else reversed(state["operations"])
    errors = []
    for row in rows:
        verify()
        try:
            if row["side"] == "project":
                operation(row, prototype_fd, journal_fd, verify)
            else:
                operation(row, ledger_fd if row["side"] == "ledger" else published, external, verify)
        except (OSError, ValueError) as exc:
            errors.append(str(exc))
        verify()
    if errors:
        raise ValueError("；".join(errors))
    expected = {MANIFEST, CHECKSUM, INTENT, INTENT_SHA} | ({COMMIT} if committed else set())
    if set(os.listdir(journal_fd)) != expected or os.listdir(external):
        raise ValueError("迁移暂存目录存在未知原件，保留日志")


def _retire(prototype_fd, journal, state, verify):
    # 经过完整收尾后关闭日志可见入口。若退出发生在删除纯元数据之后，原件已
    # 处于完整提交/回滚状态，不会重放任何写入。
    retired = JOURNAL + "-retired-" + state["id"]
    verify()
    if not os.path.samestat(os.stat(JOURNAL, dir_fd=prototype_fd, follow_symlinks=False), os.fstat(journal)):
        raise ValueError("迁移日志目录改变")
    rename_no_replace(JOURNAL, retired, prototype_fd, prototype_fd)
    os.fsync(prototype_fd)
    verify()
    def verify_retired():
        verify()
        if not os.path.samestat(os.stat(retired, dir_fd=prototype_fd, follow_symlinks=False), os.fstat(journal)):
            raise ValueError("退休迁移日志目录改变")
    for name in list(os.listdir(journal)):
        if name not in {INTENT, INTENT_SHA, MANIFEST, CHECKSUM, COMMIT, FINALIZED}:
            raise ValueError("退休迁移日志含未知文件，保留原件")
        verify_retired()
        os.unlink(name, dir_fd=journal)
    verify_retired()
    os.rmdir(retired, dir_fd=prototype_fd)
    os.fsync(prototype_fd)
    verify()


def _recover_staging(prototype_fd, published, journal, data_dir, identity, verify_authority, ledger_fd):
    """Before the full manifest is durable, no business object has been exchanged."""
    verify = _directory_member_binding(prototype_fd, journal, JOURNAL, verify_authority)
    raw = review._read_at(journal, INTENT, review.MAX_MANIFEST_BYTES * 16)
    if review._read_at(journal, INTENT_SHA) != hashlib.sha256(raw).hexdigest().encode():
        raise ValueError("交付暂存意图不完整，保留原件")
    state = _validate(raw, prototype_fd, published, data_dir, identity, verify, intent=True)
    retained = []
    for row in state["operations"]:
        verify()
        target = prototype_fd if row["side"] == "project" else ledger_fd if row["side"] == "ledger" else published
        if _node(target, row["name"], row["kind"]) != row["before"]:
            raise ValueError("暂存意图与当前原件不一致，保留原件")
    with review._optional_saved_directory(_external_stage(data_dir, identity, state["id"], create=False,
                                                          ledger_fd=ledger_fd, verify=verify)) as saved:
        external = saved[0] if saved else None
        verify_external = directory_path_binding(Path(data_dir) / identity / saved[2], external) if saved else verify
        def verify_members():
            verify()
            verify_external()
        for row in state["operations"]:
            verify_members()
            staging = journal if row["side"] == "project" else external
            if staging is None: continue
            try:
                node = _node(staging, row["slot"], row["kind"])
                if node is not None and _value(node, row["kind"]) == row["after"]:
                    _remove(staging, row["slot"], row["kind"], node, verify_members)
            except (OSError, ValueError):
                # 未知/未写完的暂存文件保留；它们从未取得原件覆盖权限。
                continue
        if saved:
            external, parent, name = saved
            verify()
            verify_external()
            if os.listdir(external):
                retired = name + "-aborted"
                rename_no_replace(name, retired, parent, parent)
                retained.append(str(Path(data_dir) / identity / retired))
            else:
                os.rmdir(name, dir_fd=parent)
            os.fsync(parent)
            verify()
    metadata = {INTENT, INTENT_SHA, MANIFEST, CHECKSUM}
    if set(os.listdir(journal)) <= metadata:
        verify()
        _retire(prototype_fd, journal, state, verify_authority)
    else:
        retired = JOURNAL + "-aborted-" + state["id"]
        verify()
        rename_no_replace(JOURNAL, retired, prototype_fd, prototype_fd)
        os.fsync(prototype_fd)
        verify_authority()
        retained.append(retired)
    return retained


def _bound_authority(published, data_dir, identity, verify_authority, ledger_fd):
    verify_delivery = directory_path_binding(Path(data_dir) / identity / "delivery", published)
    verify_ledger = directory_path_binding(Path(data_dir) / identity, ledger_fd)

    def verify():
        verify_authority()
        verify_ledger()
        verify_delivery()

    verify()
    return verify


def _directory_member_binding(prototype_fd, journal, name, verify):
    def bound():
        verify()
        if not os.path.samestat(os.stat(name, dir_fd=prototype_fd, follow_symlinks=False), os.fstat(journal)):
            raise ValueError("迁移成员目录改变：" + name)
    bound()
    return bound


def recover(prototype_fd, published, data_dir, identity, verify_authority, *, ledger_fd):
    """Retry under the original project lock. A durable commit only cleans; otherwise restore."""
    verify = _bound_authority(published, data_dir, identity, verify_authority, ledger_fd)
    if JOURNAL not in os.listdir(prototype_fd):
        return
    journal = review._child(prototype_fd, JOURNAL, create=False)
    try:
        verify_journal = _directory_member_binding(prototype_fd, journal, JOURNAL, verify)
        if not {MANIFEST, CHECKSUM} <= set(os.listdir(journal)):
            return _recover_staging(prototype_fd, published, journal, data_dir, identity, verify, ledger_fd)
        raw = review._read_at(journal, MANIFEST, review.MAX_MANIFEST_BYTES * 16)
        checksum = hashlib.sha256(raw).hexdigest().encode()
        if review._read_at(journal, CHECKSUM) != checksum:
            if COMMIT not in os.listdir(journal) and FINALIZED not in os.listdir(journal):
                return _recover_staging(prototype_fd, published, journal, data_dir, identity, verify, ledger_fd)
            raise ValueError("迁移日志摘要改变，保留原件")
        state = _validate(raw, prototype_fd, published, data_dir, identity, verify_journal)
        intent_raw = review._read_at(journal, INTENT, review.MAX_MANIFEST_BYTES * 16)
        if review._read_at(journal, INTENT_SHA) != hashlib.sha256(intent_raw).hexdigest().encode():
            raise ValueError("迁移意图日志摘要改变，保留原件")
        intent = _validate(intent_raw, prototype_fd, published, data_dir, identity, verify_journal, intent=True)
        if (len(intent["operations"]) != len(state["operations"]) or state["id"] != intent["id"]
                or any(dict(row, after=_value(row["after"], row["kind"])) != intended
                       for row, intended in zip(state["operations"], intent["operations"]))):
            raise ValueError("迁移意图与原件日志不一致，保留原件")
        committed = COMMIT in os.listdir(journal)
        if committed and review._read_at(journal, COMMIT) != checksum:
            raise ValueError("迁移提交标记改变，保留原件")
        finalized = FINALIZED in os.listdir(journal)
        if finalized and review._read_at(journal, FINALIZED) != checksum:
            raise ValueError("迁移收尾标记改变，保留原件")
        # 收尾标记出现在所有暂存原件已核对和移除后。此后仅移除空暂存目录，
        # 允许真实退出发生在删除它与关闭日志之间。
        with review._optional_saved_directory(_external_stage(data_dir, identity, state["id"], create=False,
                                                              ledger_fd=ledger_fd, verify=verify_journal)) as saved:
            if saved is None:
                if not finalized:
                    raise ValueError("迁移暂存目录缺失，保留原件")
            else:
                external, parent, name = saved
                verify_external = directory_path_binding(Path(data_dir) / identity / name, external)
                def verify_members():
                    verify_journal()
                    verify_external()
                if not finalized:
                    _finish(prototype_fd, published, journal, external, ledger_fd, raw, verify_members, committed=committed)
                    verify_members()
                    review._write_at(journal, FINALIZED, checksum)
                verify_members()
                if os.listdir(external):
                    raise ValueError("迁移暂存目录出现未知原件")
                os.rmdir(name, dir_fd=parent)
                os.fsync(parent)
                verify_journal()
        expected = {MANIFEST, CHECKSUM, INTENT, INTENT_SHA, FINALIZED} | ({COMMIT} if committed else set())
        if set(os.listdir(journal)) != expected:
            raise ValueError("迁移日志出现未知原件")
        verify_journal()
        _retire(prototype_fd, journal, state, verify)
    finally:
        os.close(journal)


def publish(prototype_fd, published, data_dir, identity, operations, verify, verify_authority, *, ledger_fd):
    """Prepare original/postimage identities; atomically swap each member under one durable journal."""
    verify_paths = _bound_authority(published, data_dir, identity, verify_authority, ledger_fd)
    # 幂等调用不创建日志、不改变任何目录的 inode 或 mtime。
    pending = []
    for side, name, kind, old, new, mode in operations:
        if not _operation_name(side, name, kind):
            raise ValueError("invalid publication member")
        target = prototype_fd if side == "project" else ledger_fd if side == "ledger" else published
        before = _node(target, name, kind)
        if _value(before, kind) != _expected(old, kind):
            raise ValueError("交付原件在准备期间改变：" + name)
        if old != new:
            pending.append((dict(side=side, name=name, kind=kind, slot=str(len(pending)), before=before,
                                 after=_expected(new, kind)), new, mode))
    if not pending:
        verify_paths()
        verify()
        verify_paths()
        return
    stage_id = uuid.uuid4().hex
    intent = dict(id=stage_id, project=identity, store=str(data_dir), project_node=_directory_identity(prototype_fd),
                  delivery_node=_directory_identity(published), operations=[row for row, _, _ in pending])
    original = json_bytes(intent)
    if len(original) > review.MAX_MANIFEST_BYTES * 16:
        raise ValueError("迁移意图日志超限")
    # 先完整写入意图，再原子发布日志名。此时还未复制任何业务正文或移动原件。
    preparing = JOURNAL + "-preparing-" + stage_id
    verify_paths()
    os.mkdir(preparing, 0o700, dir_fd=prototype_fd)
    journal = review._child(prototype_fd, preparing, create=False)
    established = False
    try:
        verify_preparing = _directory_member_binding(prototype_fd, journal, preparing, verify_paths)
        review._write_at(journal, INTENT, original)
        verify_preparing()
        review._write_at(journal, INTENT_SHA, hashlib.sha256(original).hexdigest().encode())
        verify_preparing()
        rename_no_replace(preparing, JOURNAL, prototype_fd, prototype_fd)
        os.fsync(prototype_fd)
        verify_journal = _directory_member_binding(prototype_fd, journal, JOURNAL, verify_paths)
        with _external_stage(data_dir, identity, stage_id, create=True, ledger_fd=ledger_fd,
                             verify=verify_journal) as (external, _, name):
            verify_external = directory_path_binding(Path(data_dir) / identity / name, external)
            def verify_members():
                verify_journal()
                verify_external()
            rows = []
            for row, new, mode in pending:
                verify_members()
                side, name, kind, before, slot = (row[key] for key in ("side", "name", "kind", "before", "slot"))
                target, staging = (prototype_fd, journal) if side == "project" else (ledger_fd if side == "ledger" else published, external)
                if _node(target, name, kind) != before:
                    raise ValueError("交付原件在准备期间改变：" + name)
                if before is not None:
                    mode = stat.S_IMODE(before[0][4])
                _stage(staging, slot, kind, new, mode, verify_members)
                verify_members()
                after = _node(staging, slot, kind)
                rows.append(dict(row, after=after))
            state = dict(intent, operations=rows)
            raw = json_bytes(state)
            if len(raw) > review.MAX_MANIFEST_BYTES * 16:
                raise ValueError("迁移日志超限")
            verify_members()
            review._write_at(journal, MANIFEST, raw)
            verify_members()
            review._write_at(journal, CHECKSUM, hashlib.sha256(raw).hexdigest().encode())
            verify_members()
            established = True
            for row in rows:
                verify_members()
                target, staging = (prototype_fd, journal) if row["side"] == "project" else (ledger_fd if row["side"] == "ledger" else published, external)
                _apply(row, target, staging)
                try:
                    verify_members()
                except (OSError, ValueError):
                    # Only undo this exchange if both exact images still occupy
                    # their recorded slots. The full journal remains for safe
                    # recovery once the physical parent is restored.
                    if (_node(target, row["name"], row["kind"]) == row["after"]
                            and _node(staging, row["slot"], row["kind"]) == row["before"]):
                        if row["before"] is None:
                            rename_no_replace(row["name"], row["slot"], target, staging)
                        else:
                            rename_exchange(row["slot"], row["name"], staging, target)
                        os.fsync(target)
                        os.fsync(staging)
                    raise
            verify_members()
            verify()
            verify_members()
            review._write_at(journal, COMMIT, hashlib.sha256(raw).hexdigest().encode())
            verify_members()
    except BaseException:
        verify_paths()
        if JOURNAL in os.listdir(prototype_fd) and (established or {INTENT, INTENT_SHA} <= set(os.listdir(journal))):
            recover(prototype_fd, published, data_dir, identity, verify_authority, ledger_fd=ledger_fd)
        raise
    finally:
        os.close(journal)
    recover(prototype_fd, published, data_dir, identity, verify_authority, ledger_fd=ledger_fd)
