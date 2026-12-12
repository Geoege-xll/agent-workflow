#!/usr/bin/env python3
"""供用户在 macOS／Linux 终端直接运行的独立 Claude Code 安装入口。"""

import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile


MARKET = "xy-workflow"
PLUGIN = "xy-workflow@xy-workflow"
URL = "https://github.com/Geoege-xll/agent-workflow.git"
REF = "xy-workflow-claude-stable"


def unique_object(pairs):
    """重复字段可能隐藏冲突的市场来源。"""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("用户设置中有重复 JSON 字段，请先处理冲突")
        result[key] = value
    return result


def read_settings(path):
    """从用户设置的普通文件读取正式市场声明。"""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {}
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("用户 settings.json 必须是独立普通文件")
        raw = stream.read()
    settings = json.loads(raw, object_pairs_hook=unique_object)
    if not isinstance(settings, dict):
        raise ValueError("用户 settings.json 必须是 JSON 对象")
    return settings


@contextmanager
def install_lock(directory):
    # 在物理用户目录上加锁，多个项目启动的安装器共享同一把锁，无需持久化标记或拒绝记录。
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def check_declaration(settings):
    """同时核对用户设置中的市场来源和官方列表，避免使用旧缓存。"""
    declarations = settings.get("extraKnownMarketplaces", {})
    if not isinstance(declarations, dict):
        raise ValueError("用户设置中的市场声明格式不兼容")
    if MARKET in declarations:
        declaration = declarations[MARKET]
        if not isinstance(declaration, dict) or declaration.get("source") != {"source": "git", "url": URL, "ref": REF}:
            raise ValueError("用户设置已声明不同来源的同名市场")


def claude(cwd, *args, listing=False):
    # 管理命令从临时空目录运行，避免某个项目的启停设置或附加市场影响用户级判断。
    # 父进程已把自定义配置目录转成绝对路径，切换 CLI 工作目录后仍指向同一位置。
    result = subprocess.run(["claude", "plugin", *args], cwd=cwd, check=True, timeout=180,
                            stdout=subprocess.PIPE if listing else None, text=True)
    if listing:
        rows = json.loads(result.stdout)
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError("Claude 官方列表格式不可识别")
        return rows


def check_market(cwd):
    rows = [r for r in claude(cwd, "marketplace", "list", "--json", listing=True) if r.get("name") == MARKET]
    if not rows:
        return False
    if len(rows) != 1 or tuple(rows[0].get(k) for k in ("source", "url", "ref")) != ("git", URL, REF):
        raise ValueError("同名市场的来源与正式 Git 地址或分支不一致，请通过 Claude 检查现有市场")
    return True


def user_plugin(cwd):
    rows = [r for r in claude(cwd, "list", "--json", listing=True) if r.get("id") == PLUGIN]
    if any(r.get("scope") not in ("user", "project", "local", "managed") for r in rows):
        raise ValueError("官方列表未明确插件的安装范围")
    matches = [r for r in rows if r["scope"] == "user"]
    if len(matches) > 1 or (matches and type(matches[0].get("enabled")) is not bool):
        raise ValueError("用户级插件的启用状态不明确")
    return matches[0] if matches else None


def install(cwd, path):
    check_declaration(read_settings(path))
    known = check_market(cwd)
    previous = user_plugin(cwd)
    if not known:
        if previous is not None:
            raise ValueError("已有用户级安装但缺少匹配的市场来源，请先核实原安装")
        claude(cwd, "marketplace", "add", URL + "#" + REF, "--scope", "user")
        if not check_market(cwd):
            raise ValueError("添加市场后未找到预期正式来源")
    if previous is None:
        claude(cwd, "install", PLUGIN, "--scope", "user")
    current = user_plugin(cwd)
    if current is None or not check_market(cwd):
        raise ValueError("官方列表未确认来自预期市场的用户级安装")
    if not current["enabled"]:
        raise ValueError("用户级插件已停用。如需启用，请运行 claude plugin enable " + PLUGIN + " --scope user")
    check_declaration(read_settings(path))


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    root = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").expanduser().resolve()
    os.environ["CLAUDE_CONFIG_DIR"] = str(root)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    settings = root / "settings.json"
    with tempfile.TemporaryDirectory(prefix="xy-claude-install-") as cwd:
        with install_lock(root):
            install(cwd, settings)
    print("已核实正式市场与用户级插件启用状态。")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit("安装未完成：" + str(error))
