"""区分当前执行包和原领取来源。历史路径只作身份字段，不能用来查找或执行代码。"""

from pathlib import Path

from lib.harness.task_graph import records
from lib.harness.task_graph.model import TaskGraphError
from lib.runtime.safe_text import read_file


def reader(package):
    """读取已由受管入口校验的当前实体，供签发、执行及回执展示。"""
    body = read_file(package / "sources.json")
    if not body:
        raise TaskGraphError("missing current reader manifest")
    return {"source_root": str(package), "source_sha256": records.digest(body),
            "plugin_version": records.decode(body)["plugin_version"]}


def retained(root, host, digest):
    """只信任本端运行时已核验并保留的历史证明，缺少任一锚点均阻断。"""
    from plugins.runtime_store import retained_source

    if not Path(root).is_absolute() or str(Path(root)) != root or ".." in Path(root).parts:
        raise TaskGraphError("invalid original package path")
    try:
        source = retained_source(Path(root), host, digest)
    except RuntimeError as exc:
        raise TaskGraphError("unverified original package") from exc
    if source["root"] != root or source["manifest_sha256"] != digest:
        raise TaskGraphError("original source mismatch")
    return source


def historical(package, root, host, digest):
    """同一路径也可能重新安装不同构建，跨构建时必须同时验证当前包和原来源。"""
    current = reader(package)
    if (root, digest) == (current["source_root"], current["source_sha256"]):
        return None
    from plugins.runtime_store import resolve_runtime

    try:
        if resolve_runtime(package) != package:
            raise TaskGraphError("inactive reader")
    except RuntimeError as exc:
        raise TaskGraphError("invalid active reader") from exc
    return retained(root, host, digest)
