"""CLI 专用的候选核验和可恢复临时事务；业务项目在所有命令中均只读。"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import zipfile

from .candidate_hosts import observe_claude, preview, trial_images
from .candidate_sources import IDENTITY, LIMIT, archive_bytes, digest, load
from .contracts import ConfigError, ConflictError, HOSTS, absolute_path, json_bytes, unique_json
from .storage import _rename_directory_exclusive, directory, read


OBJECTS = {"before": "registration", "after": "candidate-record", "archive": "reserved.zip"}


def trial_root(identifier):
    if not re.fullmatch("[0-9a-f]{32}", identifier):
        raise ConfigError("临时事务 ID 无效")
    # 只使用操作系统的共享临时目录。调用者不能通过 TMPDIR、路径选项或持久记录
    # 将操作重定向到任意项目或真实宿主。私有随机子目录必须由本组件排他创建。
    base = Path("/private/tmp") if Path("/private/tmp").is_dir() else Path("/tmp")
    return base / f"native-config-trial-{os.getuid()}-{identifier}"


def private_dir(path):
    with directory(path) as handle:
        info = os.fstat(handle.fd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ConfigError("临时目录所有者或权限变化")
        return [info.st_dev, info.st_ino]


def create_file(fd, name, body):
    flags = os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY
    with os.fdopen(os.open(name, flags, 0o600, dir_fd=fd), "wb") as stream:
        stream.write(body)
        stream.flush()
        os.fsync(stream.fileno())


def object_id(fd, name):
    try:
        node = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=fd)
    except FileNotFoundError:
        return None
    with os.fdopen(node, "rb") as stream:
        before = os.fstat(node)
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid()
                or before.st_nlink != 1 or before.st_size > LIMIT):
            raise ConflictError("临时登记对象不再是受管普通文件")
        value = hashlib.file_digest(stream, "sha256").hexdigest()
        after = os.fstat(node)
        if (before.st_ctime_ns, before.st_size) != (after.st_ctime_ns, after.st_size):
            raise ConflictError("临时登记对象在读取期间改变")
        return [before.st_dev, before.st_ino, before.st_mode, value]



def receipt(identifier, base, pin):
    return f"{identifier}.{base[0]:x}.{base[1]:x}.{pin}"


def announce(identifier, base, close):
    # 调用者即使在复制半途中终止进程，仍可从该进程的 stderr 原始收据收口。
    print(json.dumps({"status": "trial_allocating", "transaction": identifier,
                      "trial_root": str(base), "close_receipt": close}), file=sys.stderr, flush=True)


def create_trial(root, report, version, manifest):
    rows = {row["host"]: row for row in manifest["artifacts"] if row["kind"] == "plugin"}
    payloads = {}
    for host, row in rows.items():
        source = root / "workflow" / f"{IDENTITY['artifact_prefix']}-{host}-{version}.zip"
        archive = archive_bytes(source)
        if digest(archive) != row["sha256"]:
            raise ConflictError(host + " 归档在预览后变化")
        before, after = trial_images(host, version, row["sha256"])
        payloads[host] = {"registration": before, "candidate-record": after, "reserved.zip": archive}
    identifier = secrets.token_hex(16)
    base = trial_root(identifier)
    with directory(base.parent) as parent:
        os.mkdir(base.name, 0o700, dir_fd=parent.fd)
    root_id = private_dir(base)
    close = receipt(identifier, root_id, "empty")
    announce(identifier, base, close)
    plan = {"schema_version": 1, "root": root_id, "transaction": identifier, "source": str(root),
            "version": version, "manifest_sha256": report["manifest_sha256"],
            "preview_sha256": report["preview_sha256"], "hosts": {}}
    try:
        with directory(base) as parent:
            fcntl.flock(parent.fd, fcntl.LOCK_EX)
            for host in HOSTS:
                os.mkdir(host, 0o700, dir_fd=parent.fd)
                path = base / host
                record = plan["hosts"][host] = {"dir": private_dir(path)}
                with directory(path) as handle:
                    for key, name in OBJECTS.items():
                        create_file(handle.fd, name, b"")
                        node = object_id(handle.fd, name)
                        node[3] = digest(payloads[host][name])
                        record[key] = node
                    os.fsync(handle.fd)
            body = json_bytes(plan)
            pinned = digest(body)
            close = receipt(identifier, root_id, pinned)
            announce(identifier, base, close)
            create_file(parent.fd, "plan.json", body)
            os.fsync(parent.fd)
            # 大文件开始复制之前，所有目标 inode、原始内容摘要和收口句柄已固定。
            for host in HOSTS:
                with directory(base / host) as handle:
                    for key, name in OBJECTS.items():
                        node = plan["hosts"][host][key]
                        with os.fdopen(os.open(name, os.O_WRONLY | os.O_NOFOLLOW, dir_fd=handle.fd), "wb") as stream:
                            info = os.fstat(stream.fileno())
                            if [info.st_dev, info.st_ino, info.st_mode] != node[:3] or info.st_nlink != 1 or info.st_size:
                                raise ConflictError(host + " 临时目标在复制前变化")
                            stream.write(payloads[host][name])
                            stream.flush()
                            os.fsync(stream.fileno())
                        if object_id(handle.fd, name) != node:
                            raise ConflictError(host + " 临时内容在复制后变化")
            create_file(parent.fd, "ready", pinned.encode("ascii"))
            os.fsync(parent.fd)
    except (OSError, ValueError):
        # 在确定可回收时立即清理；若检测到外部写入，保留现场和已经输出的收口句柄。
        close_trial(identifier, close)
        raise
    return {"status": "trial_ready", "transaction": identifier, "trial_root": str(base),
            "confirm": pinned, "close_receipt": close, "scope": "component_owned_temporary_files",
            "native_registration_verified": False, "native_trust_verified": False, "runtime_verified": False}


def current_phase(handle, host, record):
    names = ("registration", "stable-record", "candidate-record", "reserved.zip", "candidate.zip")
    actual = tuple(object_id(handle.fd, name) for name in names)
    before, after, archive = (record[key] for key in ("before", "after", "archive"))
    phases = ((before, None, after, archive, None), (before, None, after, None, archive),
              (None, before, after, None, archive), (after, before, None, None, archive))
    if actual not in phases:
        raise ConflictError(host + " 的临时登记或归档发生外部变化，已保留现场")
    return phases.index(actual)


def move_owned(handle, source, destination, expected):
    if object_id(handle.fd, source) != expected:
        raise ConflictError("准备移动的文件与原始快照不符")
    _rename_directory_exclusive(handle.fd, source, destination)
    # rename 只在目标缺失时发布。同名替换若恰好发生在检查之后，放回捕获的对象；
    # 另一个文件已占用原位时保留两者并报告冲突。
    if object_id(handle.fd, destination) != expected:
        _rename_directory_exclusive(handle.fd, destination, source)
        raise ConflictError("移动期间对象发生变化")
    os.fsync(handle.fd)


def change_trial(identifier, confirmation, action):
    base = trial_root(identifier)
    try:
        root_id = private_dir(base)
    except FileNotFoundError:
        if action == "trial-restore" and not base.with_name(base.name + ".closing").exists():
            return {"status": "trial_absent", "transaction": identifier, "native_registration_verified": False}
        raise
    with directory(base) as parent:
        current = os.fstat(parent.fd)
        if [current.st_dev, current.st_ino] != root_id:
            raise ConflictError("临时事务目录在打开期间变化")
        fcntl.flock(parent.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        body = read(base / "plan.json").body
        if body is None or digest(body) != confirmation:
            raise ConflictError("临时事务确认摘要不符")
        if read(base / "ready").body != confirmation.encode("ascii"):
            raise ConflictError("临时事务准备未完成，请使用创建时输出的收口凭据")
        plan = unique_json(body)
        if (type(plan["schema_version"]) is not int or plan["schema_version"] != 1 or plan["root"] != root_id
                or plan["transaction"] != identifier or set(plan["hosts"]) != set(HOSTS)):
            raise ConflictError("临时事务目录与原始凭据不匹配")
        order = HOSTS if action == "trial-register" else tuple(reversed(HOSTS))
        target = 3 if action == "trial-register" else 0
        states = {}
        for host in order:
            try:
                record = plan["hosts"][host]
                path = base / host
                if private_dir(path) != record["dir"]:
                    raise ConflictError("临时宿主目录身份不符")
                with directory(path) as handle:
                    current = os.fstat(handle.fd)
                    if [current.st_dev, current.st_ino] != record["dir"]:
                        raise ConflictError("临时宿主在打开期间变化")
                    steps = (("reserved.zip", "candidate.zip", record["archive"]),
                             ("registration", "stable-record", record["before"]),
                             ("candidate-record", "registration", record["after"]))
                    phase = current_phase(handle, host, record)
                    while phase != target:
                        index = phase if target == 3 else phase - 1
                        start, end, expected = steps[index]
                        if target == 0:
                            start, end = end, start
                        parent.check()
                        handle.check()
                        move_owned(handle, start, end, expected)
                        phase = current_phase(handle, host, record)
                    states[host] = "candidate" if phase == 3 else "original"
            except (OSError, ValueError) as error:
                raise ConflictError(host + " 临时事务未完成：" + str(error)) from error
    result = {"status": "trial_registered" if target == 3 else "trial_restored", "states": states,
              "scope": "component_owned_temporary_files", "transaction": identifier,
              "native_registration_verified": False, "native_trust_verified": False, "runtime_verified": False}
    if target == 0:
        result["restored_files"] = {host: {"inode": record["before"][1], "sha256": record["before"][3]}
                                    for host, record in plan["hosts"].items()}
        close = receipt(identifier, root_id, confirmation)
        try:
            result["cleanup"] = close_trial(identifier, close)["status"]
        except (OSError, ValueError) as error:
            result.update(cleanup="retained", cleanup_reason=str(error), close_receipt=close)
    return result



def verify_trial_files(base, parent, plan, ready, closing):
    allowed = {"ready", "plan.json", *HOSTS}
    if set(os.listdir(parent.fd)) - allowed:
        raise ConflictError("临时目录含第三方文件，保留现场")
    for host in HOSTS:
        try:
            physical = private_dir(base / host)
        except FileNotFoundError:
            if not closing and plan:
                raise ConflictError(host + " 临时目录缺失")
            continue
        if plan and physical != plan["hosts"][host]["dir"]:
            raise ConflictError(host + " 临时目录被替换")
        with directory(base / host) as handle:
            names = set(os.listdir(handle.fd))
            if names - set(OBJECTS.values()):
                raise ConflictError(host + " 临时登记仍生效或含第三方文件，请先检查并恢复")
            if plan and not closing and names != set(OBJECTS.values()):
                raise ConflictError(host + " 临时文件缺失")
            for key, name in OBJECTS.items():
                if name not in names:
                    continue
                node = object_id(handle.fd, name)
                if not plan:
                    if node[3] != digest(b""):
                        raise ConflictError(host + " 初始占位文件有外部内容")
                    continue
                expected = plan["hosts"][host][key]
                if node == expected:
                    continue
                if ready or node[:3] != expected[:3]:
                    raise ConflictError(host + " 临时文件已变化，保留现场")
                # 进程在复制中被终止时，只删除原 inode 上与同一已核验输入完全吻合的前缀。
                # 原件已移走时，空占位也能回收；无法证明来源的非空内容予以保留。
                if node[3] == digest(b""):
                    continue
                archive_sha = plan["hosts"][host]["archive"][3]
                if key == "archive":
                    name_on_disk = f"{IDENTITY['artifact_prefix']}-{host}-{plan['version']}.zip"
                    original = archive_bytes(absolute_path(plan["source"]) / "workflow" / name_on_disk)
                else:
                    original = trial_images(host, plan["version"], archive_sha)[key == "after"]
                if digest(original) != expected[3]:
                    raise ConflictError(host + " 中断前像的冻结输入已变化")
                actual = archive_bytes(base / host / name)
                if not original.startswith(actual):
                    raise ConflictError(host + " 部分副本含外部写入，保留现场")


def close_trial(identifier, confirmation):
    base = trial_root(identifier)
    match = re.fullmatch(r"([0-9a-f]{32})\.([0-9a-f]+)\.([0-9a-f]+)\.(empty|[0-9a-f]{64})", confirmation)
    if not match or match[1] != identifier:
        raise ConflictError("临时事务收口凭据无效")
    expected_root = [int(match[2], 16), int(match[3], 16)]
    pin = match[4]
    quarantine = base.with_name(base.name + ".closing")
    result = {"status": "trial_closed", "transaction": identifier, "native_registration_verified": False}
    with directory(base.parent) as system_tmp:
        def exists(name):
            try:
                os.stat(name, dir_fd=system_tmp.fd, follow_symlinks=False)
                return True
            except FileNotFoundError:
                return False
        at_root, closing = exists(base.name), exists(quarantine.name)
        if not at_root and not closing:
            return dict(result, status="trial_absent")
        if at_root and closing:
            raise ConflictError("收口目录已被占用，保留两处现场")
        location = quarantine if closing else base
        if private_dir(location) != expected_root:
            raise ConflictError("收口凭据与当前物理目录不匹配")
        def inspect(path, is_closing):
            with directory(path) as handle:
                raw = read(path / "plan.json").body
                ready = read(path / "ready").body
                if raw is None:
                    if ready is not None or (pin != "empty" and not is_closing and os.listdir(handle.fd) == []):
                        raise ConflictError("临时事务的计划与准备标志不符")
                    plan = None
                else:
                    if pin == "empty" or digest(raw) != pin:
                        raise ConflictError("需使用复制开始前输出的完整收口凭据")
                    plan = unique_json(raw)
                    if plan.get("root") != expected_root or plan.get("transaction") != identifier:
                        raise ConflictError("临时事务计划与物理目录不符")
                if ready is not None and ready != pin.encode("ascii"):
                    raise ConflictError("临时事务的准备标志被替换")
                verify_trial_files(path, handle, plan, ready is not None, is_closing)
        # dir_fd 的锁跨重命名保持；持有的外部父路径上下文不会在我们移动后误判自身变更。
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        fd = os.open(location.name, flags, dir_fd=system_tmp.fd)
        try:
            if [os.fstat(fd).st_dev, os.fstat(fd).st_ino] != expected_root:
                raise ConflictError("临时事务目录在打开期间变化")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            inspect(location, closing)
            if not closing:
                _rename_directory_exclusive(system_tmp.fd, base.name, quarantine.name)
                if private_dir(quarantine) != expected_root:
                    _rename_directory_exclusive(system_tmp.fd, quarantine.name, base.name)
                    raise ConflictError("临时目录在收口期间被替换")
                inspect(quarantine, True)
            for host in HOSTS:
                if host not in os.listdir(fd):
                    continue
                with directory(quarantine / host) as handle:
                    for name in OBJECTS.values():
                        try:
                            os.unlink(name, dir_fd=handle.fd)
                        except FileNotFoundError:
                            pass
                os.rmdir(host, dir_fd=fd)
            for name in ("ready", "plan.json"):
                try:
                    os.unlink(name, dir_fd=fd)
                except FileNotFoundError:
                    pass
            os.rmdir(quarantine.name, dir_fd=system_tmp.fd)
            os.fsync(system_tmp.fd)
        finally:
            os.close(fd)
    return result



def execute(args):
    try:
        kind = args.candidate_action
        if kind == "trial-close":
            result = close_trial(args.transaction, args.confirm)
        elif kind in ("trial-register", "trial-restore"):
            result = change_trial(args.transaction, args.confirm, kind)
        else:
            root = absolute_path(args.candidate_dir)
            projects = {host: absolute_path(getattr(args, host + "_project")) for host in HOSTS}
            plugins, manifest = load(root, args.manifest_sha256)
            version = manifest["versions"]["workflow"]
            result = preview(root, projects, args.manifest_sha256, plugins, manifest)
            if kind == "observe":
                result["claude_observation"] = observe_claude(root, projects["claude"], absolute_path(args.claude_home),
                                                             version, plugins["claude"])
            if kind == "trial-create":
                if args.confirm != result["preview_sha256"]:
                    raise ConflictError("项目或候选快照已变化，请重新预览")
                raw = read(root / "candidate-manifest.json").body
                if raw is None or digest(raw) != args.manifest_sha256:
                    raise ConflictError("冻结清单在预览后变化")
                result = create_trial(root, result, version, manifest)
        return result, 0
    except (KeyError, TypeError, AttributeError, OSError, ValueError, RuntimeError, zipfile.BadZipFile) as error:
        return {"status": "rejected", "error": str(error), "native_registration_verified": False}, 1
