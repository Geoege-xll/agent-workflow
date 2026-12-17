"""只读观察启动器绑定的物理插件。浏览器不能指定入口、数据目录或候选清单。"""

from __future__ import annotations

from hashlib import sha256
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading
import time

from product.release_channels import version_from_bytes
from .contracts import unique_json
from .storage import read
from .transport import service_version

_KEYS = {"codex": "PLUGIN_DATA", "claude": "CLAUDE_PLUGIN_DATA"}
_MANAGEMENT = {
    "codex": "在 Codex 的 /plugins 或桌面插件管理中核对安装和更新，再打开新会话。",
    "claude": "在 Claude Code 的 /plugin 中管理 xy-workflow，更新后重启会话。",
    "antigravity": "在 Antigravity 的插件管理中核对安装和更新。",
}
_pending = {}
_lock = threading.Lock()


def _source(host, project, plugin):
    # 信任来自启动器显式绑定。拒绝从项目目录、缓存搜索结果或请求参数寻找可执行入口。
    if (host not in _MANAGEMENT or plugin is None or not plugin.is_absolute()
            or plugin.resolve(strict=True) != plugin
            or project and plugin.is_relative_to(project.resolve())):
        raise ValueError
    body = read(plugin / "sources.json").body
    index = unique_json(body)
    version = version_from_bytes(read(plugin / "product/PLUGIN_VERSION").body)
    name = f".{host}-plugin/plugin.json"
    manifest = read(plugin / name).body
    native = unique_json(manifest)
    if (index["host"] != host or index["plugin_name"] != "xy-workflow" or native["name"] != "xy-workflow"
            or index["plugin_version"] != version or native["version"] != version
            or index["payload_sha256"][name] != sha256(manifest).hexdigest()):
        raise ValueError
    return {"path": str(plugin), "version": version, "sha256": sha256(body).hexdigest()}, index


def _invoke(host, project, plugin, action, revision=None):
    installed, index = _source(host, project, plugin)
    key = _KEYS[host]
    raw = os.environ[key]
    data = Path(raw)
    script = "plugins/runtime_store.py"
    if (not data.is_absolute() or data.resolve() != data or str(data) != raw
            or project and data.is_relative_to(project.resolve())
            or data.is_relative_to(plugin) or plugin.is_relative_to(data)
            or sha256(read(plugin / script).body).hexdigest() != index["payload_sha256"][script]):
        raise ValueError
    args = [sys.executable, "-IBS", plugin / script, action, "--host", host]
    if revision is not None:
        args.extend(("--expect-revision", revision))
    response = subprocess.run(args, cwd=plugin, stdin=subprocess.DEVNULL, capture_output=True,
                              env={key: raw, "PATH": os.defpath, "HOME": str(Path.home())}, timeout=45, check=True)
    info = unique_json(response.stdout)
    if action != "rollback" and info["installed"] != installed:
        raise ValueError
    return info, data


_ERRORS = (OSError, ValueError, RuntimeError, KeyError, AttributeError, TypeError, subprocess.SubprocessError)


def trusted_roots(host, project, plugin):
    try:
        return plugin, _invoke(host, project, plugin, "inspect")[1]
    except _ERRORS:
        raise ValueError("未能核验本端插件与数据目录") from None


def trusted_active(host, project, plugin):
    try:
        info, data = _invoke(host, project, plugin, "inspect")
        return Path(info["active"]["path"]), data
    except _ERRORS:
        raise ValueError("未能核验生效实体") from None


def version_view(host, project, plugin):
    component = service_version()
    result = dict(host=host, status="unavailable", installed=None, active=None, previous=None, retained=[],
                  component_version=component, compatibility="unknown", impact="未核实本端在办来源。",
                  management=_MANAGEMENT.get(host, ""), can_rollback=False, message="未绑定本端插件入口。")
    if plugin is None:
        return result
    try:
        result["installed"], _ = _source(host, project, plugin)
        if host not in _KEYS or not os.environ.get(_KEYS[host]):
            return {**result, "message": "宿主未提供独立运行时目录，无法核实生效构建。"}
        info, _ = _invoke(host, project, plugin, "inspect")
        matched = component == info["active"]["version"]
        count = len(set(info["retained"]) - {info["active"]["sha256"]})
        return {**result, **info, "status": "ready", "compatibility": "matched" if matched else "mismatch",
                "can_rollback": info["previous"] is not None,
                "impact": f"另保留 {count} 个历史构建。已领取任务继续使用原来源，新调用使用生效构建。",
                "message": "已核验本端实体。" if matched else "生效版本与配置组件不同，请核对配套版本。"}
    except _ERRORS:
        return {**result, "status": "blocked", "message": "入口、来源或运行时校验失败，请核对本端安装。"}


def version_rollback(host, project, plugin, *, confirm=None):
    """预览令牌只在本服务内存中保留两分钟，消费一次。最终比较和发布在运行时锁内完成。"""
    try:
        scope = (host, project, plugin, os.environ.get(_KEYS[host]))
        if confirm is None:
            info, _ = _invoke(host, project, plugin, "preview-rollback")
            token = secrets.token_urlsafe(32)
            with _lock:
                now = time.monotonic()
                for key in list(_pending):
                    if _pending[key][0] <= now or len(_pending) >= 64:
                        del _pending[key]
                _pending[token] = (now + 120, scope, info)
            return dict(status="preview", confirm=token, active=info["active"], previous=info["previous"],
                        impact=(f"本端已核验 {info['registrations']} 项登记，回滚后仍有 {info['other_origins']} 个"
                                "与目标不同的任务来源需保留。回滚影响本端所有项目的新调用，"
                                "保留在办原包和占用，不更改插件安装或配置组件。"))
        with _lock:
            expires, original, info = _pending.pop(confirm)
        if original != scope or time.monotonic() >= expires:
            raise ValueError
        published, _ = _invoke(host, project, plugin, "rollback", info["revision"])
        if (published.get("active") != info["previous"]["sha256"]
                or published.get("previous") != info["active"]["sha256"]):
            return dict(status="blocked", message="无法核对发布回执，请刷新并检查本端生效构建。")
        return dict(status="rolled_back", active=info["previous"], previous=info["active"])
    except _ERRORS:
        return dict(status="blocked", message="预览失效或本端校验未通过。请核对来源和在办登记，刷新后重新预览。")
