"""Codex 角色固定的最小引导。仅由受管前缀以隔离 -c 模式执行，只依赖标准库。"""

import hashlib
import json
import os
from pathlib import Path
import stat
import sys
from types import SimpleNamespace


def _claim_source(project, args):
    """隔离引导阶段仅使用标准库。私有原领取选定来源，命令行不能另给来源摘要。"""

    def digest(body):
        return hashlib.sha256(body).hexdigest()

    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate key")
        return result

    def private_json(directory, name):
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(name, flags, dir_fd=directory), "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or info.st_size > 4 * 1024 * 1024):
                raise ValueError("unsafe private workflow state")
            body = stream.read(4 * 1024 * 1024 + 1)
            if len(body) > 4 * 1024 * 1024:
                raise ValueError("oversized workflow state")
            return json.loads(body, object_pairs_hook=unique)

    # 此时还不能导入包内代码。只接受原签发命令的物理位置，已有宿主值不可覆盖。
    # 逐级 openat 拒绝链接，在校验首签和来源之后才允许原始 helper 使用该目录。
    raw = args.plugin_data
    data = Path(raw)
    if (not args.pm_id.startswith("codex:") or os.environ.get("PLUGIN_DATA", raw) != raw
            or not data.is_absolute() or str(data) != raw or ".." in data.parts
            or data in (Path(data.anchor), Path.home()) or data.is_relative_to(project)
            or project.is_relative_to(data) or ".xy-workflow" in (part.casefold() for part in data.parts)):
        raise ValueError("invalid private workflow state")
    state = data / "task-pools"
    pm = digest(args.pm_id.encode())
    slot = state / "projects" / digest(str(project).encode()) / pm
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(slot.anchor, flags)
    try:
        current = Path(slot.anchor)
        for part in slot.parts[1:]:
            current /= part
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            info = os.fstat(fd)
            if current == data.parent and info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX:
                raise ValueError("unsafe workflow parent")
            if current == data and (info.st_uid != os.getuid() or info.st_mode & 0o022):
                raise ValueError("unsafe plugin data")
            if current.is_relative_to(state) and (info.st_uid != os.getuid() or info.st_mode & 0o077):
                raise ValueError("unsafe private workflow directory")
        index = private_json(fd, "index.json")
        record, = (name for name, entry in index["records"].items()
                   if entry["members"].get(args.task_id, {}).get("request") == args.request_id)
        claim = index["records"][record]["claims"][args.task_id]
        key = digest(json.dumps([record, args.request_id, args.task_id],
                                ensure_ascii=False, separators=(",", ":")).encode())
        seal = private_json(fd, "codex-worker-" + key + ".json")
        ref = {"host": "codex", "agent_id": args.agent_id}
        delivery = digest(json.dumps(ref, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode())
        stem = "task-delivery-" + delivery
        try:
            pointer = private_json(fd, stem + ".current")
        except FileNotFoundError:
            # 首次签发没有代次指针。下方仍须匹配本次命令摘要及领取，绝不扫描历史授权。
            pass
        else:
            generation = pointer["generation"]
            if set(pointer) != {"generation"} or not isinstance(generation, str):
                raise ValueError("invalid delivery generation")
            if generation != "original":
                if len(generation) != 64 or any(c not in "0123456789abcdef" for c in generation):
                    raise ValueError("invalid delivery generation")
                stem += "-" + generation
        grant = private_json(fd, stem + ".json")
    finally:
        os.close(fd)
    if (index["schema_version"] != 1 or index["project"] != str(project) or index["pm"] != pm
            or claim["status"] != "claimed"
            or claim["target"] != {"record": record, "request_id": args.request_id, "task_id": args.task_id}
            or seal["schema_version"] != 1 or seal["role"] != args.role or seal["claim"] != claim):
        raise ValueError("invalid original claim")
    source = seal["source"]
    facts = grant["facts"]
    identity = facts["identity"]
    if (source["root"] != identity["source"]["source_root"] or facts["plugin_data"] != raw or identity["agent_ref"] != ref
            or identity["claim"] != claim or identity["source"]["source_sha256"] != source["manifest_sha256"]
            or not facts["thread"] or facts["thread"] != os.environ.get("CODEX_THREAD_ID")):
        raise ValueError("wrong physical package")
    # 仅补齐本次隔离进程的宿主值。实际读取器继续持锁核验完整签名、原件及修订。
    os.environ.setdefault("PLUGIN_DATA", raw)
    return _reader(data, source, unique), index["project_node"]


def _reader(data, original, unique):
    """导入前由已固定的引导核实当前清单。旧根和摘要仍由原领取及交付身份约束。"""
    store = data / "runtime"

    def checked(path):
        # 固定名称、当前所有者和物理节点。活动指针只提供候选摘要，不接受外部提供的代码路径。
        if path.resolve(strict=True) != path:
            raise ValueError("unsafe reader path")
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(path, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid()
                    or info.st_mode & 0o022 or info.st_size > 4 * 1024 * 1024):
                raise ValueError("unsafe reader metadata")
            body = stream.read(4 * 1024 * 1024 + 1)
        if len(body) > 4 * 1024 * 1024:
            raise ValueError("oversized reader metadata")
        return body

    root = Path.cwd()
    try:
        (store / "active.json").lstat()
    except FileNotFoundError:
        # 从未启用运行时的固定安装仅能读取自己的领取。不能用指针丢失降级。
        if root.is_relative_to(store) or original["root"] != str(root):
            raise ValueError("missing reader anchor")
        try:
            (store / "initialized").lstat()
        except FileNotFoundError:
            return original
        raise ValueError("missing runtime pointer")
    for directory in (store, root.parent, root):
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise ValueError("unsafe runtime directory")
    state = json.loads(checked(store / "active.json"), object_pairs_hook=unique)
    pin = state["active"]
    if (state["host"] != "codex" or root.name != "codex" or root.parent.parent != store
            or root.parent.name != pin or pin not in state["retained"]):
        raise ValueError("inactive reader")
    candidate = checked(root.parent / "candidate-manifest.json")
    if hashlib.sha256(candidate).hexdigest() != pin:
        raise ValueError("wrong reader candidate")
    sha = json.loads(candidate, object_pairs_hook=unique)["runtime_sources_sha256"]["codex"]
    manifest = checked(root / "sources.json")
    if hashlib.sha256(manifest).hexdigest() != sha:
        raise ValueError("wrong reader manifest")
    metadata = json.loads(manifest, object_pairs_hook=unique)
    names = ("workflow-sources.json", "plugins/source_pack.py", "plugins/codex_worker.py", "lib/python_runtime.sh")
    return {"root": str(root), "version": metadata["plugin_version"], "manifest_sha256": sha,
            "resources": {name: metadata["payload_sha256"][name] for name in names}}


def _verified_entry(source):
    # 仅执行可信读取器固定的同一次读取的字节。禁止跟随目录链接或借助 Python 模块搜索路径。
    # 私有目录从原命令传入，执行前还要按当前已核实的清单摘要复核入口，
    # 不能只相信该目录中另一份来源 seal 自报的入口摘要。
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open("sources.json", flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("unsafe manifest")
        manifest = stream.read(4 * 1024 * 1024 + 1)
    relative = "plugins/source_pack.py"
    if (len(manifest) > 4 * 1024 * 1024 or hashlib.sha256(manifest).hexdigest() != source["manifest_sha256"]
            or json.loads(manifest)["payload_sha256"][relative] != source["resources"][relative]):
        raise ValueError("wrong manifest")
    directory = os.open("plugins", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open("source_pack.py", flags, dir_fd=directory)
    finally:
        os.close(directory)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("unsafe entry")
        limit = 16 * 1024 * 1024
        body = stream.read(limit + 1)
    if len(body) > limit or hashlib.sha256(body).hexdigest() != source["resources"][relative]:
        raise ValueError("wrong entry")
    filename = str(Path.cwd() / relative)
    namespace = {"__file__": filename, "__name__": "_verified_source_pack"}
    exec(compile(body, filename, "exec", dont_inherit=True), namespace)
    return namespace["_codex_worker"]


def _reject_worker(*, command=False) -> int:
    # 尚未核实原包时只能使用当前固定入口中的常量。私有锚点读取和后续身份校验
    # 共用同一份拒绝响应，不能通过切换 PM、任务或角色探测他人的绑定是否存在。
    if command:
        reason, stage, action = "delivery_command_required", "bootstrap", "use_delivery_command"
        recovery = "请原 PM 用 resume-view 确认 issued 后，由原实例原样执行完整 delivery_command。"
    else:
        reason, stage, action = "instance_unverified", "instance", "recheck_original_bound_delivery"
        recovery = "请原 PM 核对项目、原来源证明、当前读取器及实例绑定，回到原实例执行，勿修改线程身份或交付参数。"
    print(json.dumps({"status": "blocked", "error": "bound delivery unavailable", "reason": reason,
                      "stage": stage, "retained_state": "unchanged", "next_action": action,
                      "recovery": recovery}, ensure_ascii=False), file=sys.stderr)
    return 2


def main():
    # 精确匹配签发顺序，不允许缩写、重复选项或 argparse 回显私有参数。
    fields = ("role", "project", "pm_id", "request_id", "task_id", "agent_id", "plugin_data", "delivery_sha256")
    if (sys.argv[:2] != ["-c", "codex-worker"] or not sys.flags.isolated or not sys.flags.no_site
            or not sys.flags.dont_write_bytecode or not sys.flags.utf8_mode
            or len(sys.argv) != 2 + 2 * len(fields)
            or sys.argv[2::2] != ["--" + key.replace("_", "-") for key in fields]):
        return _reject_worker(command=True)
    args = SimpleNamespace(**dict(zip(fields, sys.argv[3::2], strict=True)))
    try:
        project = Path(args.project)
        if not project.is_absolute() or str(project.resolve(strict=True)) != args.project:
            return _reject_worker()
        args.project = project
        source, node = _claim_source(project, args)
        return _verified_entry(source)(args, source, node, _reject_worker)
    except (ValueError, OSError, KeyError, TypeError, AttributeError, RuntimeError, ImportError, SyntaxError):
        return _reject_worker()


if __name__ == "__main__":
    raise SystemExit(main())
