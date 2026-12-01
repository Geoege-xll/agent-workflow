#!/usr/bin/env python3
"""仅在自然 HOME 的 GitHub 临时 runner 验证官方 Git 安装；不启动模型或会话。"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import pwd
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.request


ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "Geoege-xll/agent-workflow"
REMOTE = "https://github.com/" + REPOSITORY + ".git"
sys.path.insert(0, str(ROOT))
# 发布工具随源码仓交付，远程验收直接复用其只读身份合同与 Git 树读取器。
sys.path.insert(0, str(ROOT / "packaging"))
from build_candidates import validate_component_metadata
from git_tree_reader import tree_blobs
from publish_plugin_sources import expected_artifacts, native_binding, validate_published_component
from product.command_identity import load_identity
from product.release_channels import CHANNELS, validate_channel, version_channel
IDENTITY = load_identity(ROOT)
MARKETPLACE = IDENTITY["marketplaces"]["stable"]
PLUGIN = IDENTITY["plugin_name"]
FIXTURES = ROOT / "tests/packaging/fixtures/native-install"
VERSIONS = {"codex": "0.167.0", "claude": "2.1.311", "antigravity": "1.5.6"}


def require_fresh_runner(environment):
    """先验证自然账号边界；绝不在开发机伪造 HOME、借用凭证或覆盖已有同名插件。"""
    home = Path(environment.get("HOME", "")).resolve()
    natural = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
    if (environment.get("GITHUB_ACTIONS") != "true"
            or environment.get("RUNNER_ENVIRONMENT") != "github-hosted"
            or platform.system() != "Linux" or platform.machine() != "x86_64"
            or home != natural or environment.get("HOME") != "/home/runner"):
        raise ValueError("真实安装验收只允许自然 /home/runner 的 GitHub Linux x64 临时 runner")
    forbidden = ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "GEMINI_CLI_HOME", "OPENAI_API_KEY",
                 "ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "GOOGLE_API_KEY", "GEMINI_API_KEY")
    if any(environment.get(key) for key in forbidden):
        raise ValueError("临时安装验收不能使用自定义宿主目录或模型认证环境变量")
    if any((home / name).exists() for name in (".codex/auth.json", ".claude/.credentials.json",
                                               ".gemini/oauth_creds.json")):
        raise ValueError("临时安装验收不接受已有模型登录记录")
    if not re.fullmatch(r"[0-9a-f]{40}", environment.get("GITHUB_SHA", "")):
        raise ValueError("验收必须绑定当前 main 的完整 SHA")
    return home


def command(arguments, cwd, *, as_json=False, raw=False):
    """所有外部命令设定时限；不执行 shell，也不把宿主列表/配置原文写入最终证据。"""
    completed = subprocess.run([str(argument) for argument in arguments], cwd=cwd,
                               capture_output=True, text=not raw, timeout=180, check=True)
    if raw:
        return completed.stdout
    return json.loads(completed.stdout) if as_json else completed.stdout.strip()


def install_agy(vendor):
    """使用已只读核实的官方固定归档与 SHA512；不调用会追随 latest 的安装脚本。"""
    record = json.loads((FIXTURES / "antigravity-linux-amd64.json").read_text())
    with urllib.request.urlopen(record["url"], timeout=60) as response:
        body = response.read()
    if hashlib.sha512(body).hexdigest() != record["sha512"]:
        raise ValueError("官方 Antigravity 归档与固定 SHA512 不一致")
    with tarfile.open(fileobj=io.BytesIO(body), mode="r:gz") as archive:
        member = archive.getmember("antigravity")
        if not member.isfile():
            raise ValueError("官方 Antigravity 归档中的预期二进制不是普通文件")
        # 只读目标成员并自行写出固定文件名，避免 tar 路径、链接或权限元数据影响 runner。
        executable = vendor / "agy"
        with archive.extractfile(member) as source:
            executable.write_bytes(source.read())
        executable.chmod(0o755)
    return executable


def installed_rows(host, payload):
    return payload["installed"] if host == "codex" else payload


def plugin_row(host, payload, channel="stable"):
    if channel not in CHANNELS:
        raise ValueError("未知安装渠道")
    marketplace = IDENTITY["marketplaces"][channel]
    rows = installed_rows(host, payload)
    matches = [row for row in rows if (row.get("name") == PLUGIN if host == "antigravity"
               else row.get("pluginId", row.get("id")) == PLUGIN + "@" + marketplace)]
    if len(matches) != 1:
        raise ValueError("官方列表没有唯一发现当前插件：" + host)
    return matches[0]


def validate_distribution(record, host, expected_revision, expected_version, channel=None):
    """安装前先拒绝错误宿主、来源和版本，避免先安装再发现分发记录不属于本次验收。"""
    channel = version_channel(expected_version) if channel is None else validate_channel(expected_version, channel)
    branch = "refs/heads/plugins-" + host + "-" + channel
    if (record["schema_version"] != 1 or record["managed_by"] != "agent-workflow-plugin-source-v1"
            or record["repository"] != REPOSITORY or record["host"] != host
            or record["channel"] != channel or record["ref"] != branch
            or record["source_revision"] != expected_revision or record["version"] != expected_version):
        raise ValueError("Git 分发记录与本次来源/版本/宿主不一致")
    # 独立组件有自己的版本。先从唯一 Native ZIP 名称解析并核实渠道，再按
    # 发布器的同一合同列出三个宿主各自的主包及 local-source，校验精确路径集合。
    native_version, _ = native_binding(record)
    expected = expected_artifacts({"workflow": expected_version, "native-config": native_version})
    hashes = record["artifacts_sha256"]
    primary = "workflow/" + IDENTITY["artifact_prefix"] + "-" + host + "-" + expected_version + ".zip"
    if (not re.fullmatch(r"[0-9a-f]{64}", record["candidate_sha256"])
            or not re.fullmatch(r"[0-9a-f]{64}", record["source_tree_sha256"])
            or set(hashes) != set(expected)
            or any(not re.fullmatch(r"[0-9a-f]{64}", value) for value in hashes.values())
            or record["plugin_zip_sha256"] != hashes.get(primary)):
        raise ValueError("Git 分发记录缺少七候选摘要或宿主主 ZIP 摘要绑定")


class FileClosureMismatch(ValueError):
    """只携带缓存根以内的相对文件名；不读取或输出宿主配置、认证或文件内容。"""

    def __init__(self, host, missing, extra):
        self.details = {"missing_files": sorted(missing), "extra_files": sorted(extra)}
        super().__init__("官方安装缓存文件集合与分发记录不一致：" + host + "；"
                         + json.dumps(self.details, ensure_ascii=False, sort_keys=True))


@contextmanager
def evidence_receipt(output, evidence):
    """失败仍保留已经完成的宿主证据与精确失败阶段，随后继续抛错保持 CI 红灯。"""
    try:
        yield
    except Exception as error:
        progress = evidence.pop("progress", {})
        evidence["status"] = "INSTALL_DISCOVERY_BYTES_FAILED"
        evidence["failure"] = {**progress, "type": type(error).__name__, "message": str(error),
                               **getattr(error, "details", {})}
        raise
    else:
        evidence.pop("progress", None)
    finally:
        # 证据仅含版本、公开提交/摘要、阶段及缓存相对名单，不收集 HOME 配置或原始列表。
        output.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n")


def verified_git_metadata(root, host, distribution_commit, channel="alpha"):
    """只分离真实 CI 已证实由 AGY Git 安装保留的 .git；身份未核实则仍拒绝验收。"""
    metadata = root / ".git"
    if host != "antigravity" or (not metadata.exists() and not metadata.is_symlink()):
        return set(), None
    if (metadata.is_symlink() or not metadata.is_dir()
            or not re.fullmatch(r"[0-9a-f]{40}", distribution_commit or "")):
        raise ValueError("AGY Git 管理目录必须是普通目录，并绑定本次分发完整 commit")
    entries = list(metadata.rglob("*"))
    if any(path.is_symlink() or not (path.is_file() or path.is_dir()) for path in entries):
        raise ValueError("AGY Git 管理目录不能包含符号链接或非普通文件")
    # 不读出 config 原文，也不运行任何 hook；仅向 Git 查询工作树和公开来源身份。
    git_root = command(["git", "rev-parse", "--show-toplevel"], root)
    git_dir = command(["git", "rev-parse", "--absolute-git-dir"], root)
    head = command(["git", "rev-parse", "HEAD"], root)
    branch = command(["git", "symbolic-ref", "--short", "HEAD"], root)
    origin = command(["git", "remote", "get-url", "origin"], root)
    if (Path(git_root).resolve() != root or Path(git_dir).resolve() != metadata
            or head != distribution_commit or branch != "plugins-antigravity-" + channel
            or origin not in {REMOTE, REMOTE.removesuffix(".git")}):
        raise ValueError("AGY 缓存 Git 工作树/HEAD/分支/origin 与本次官方分发身份不一致")
    names = {path.relative_to(root).as_posix() for path in entries if path.is_file()}
    return names, {"path": ".git", "files": len(names), "head": head,
                   "branch": branch, "origin": origin}


def verify_git_tree(reference, commit, record, host):
    # 读取 Git 对象元数据并按对象 ID 取字节，和发布器保持同一普通文件合同。
    # 外层记录不摘要自身，但与其它文件一样具有固定类型及模式。
    expected = {**record["files"], "distribution.json": {"mode": "100644"}}
    prefix = "" if host == "antigravity" else "plugins/" + PLUGIN + "/"
    descriptor_name = prefix + "plugins/maintenance/component.json"
    if descriptor_name not in record["files"]:
        raise ValueError("远程 Git 分发缺少插件绑定的组件描述")
    seen = set()
    with tree_blobs(reference, commit) as entries:
        for name, mode, body in entries:
            if name not in expected or name in seen:
                raise ValueError("远程 Git 文件闭包与分发记录不一致：" + host)
            seen.add(name)
            if expected[name]["mode"] != mode:
                raise ValueError("远程 Git 文件模式与分发记录不一致：" + host + "/" + name)
            if name == "distribution.json":
                continue
            if hashlib.sha256(body).hexdigest() != expected[name]["sha256"]:
                raise ValueError("远程 Git 文件摘要与分发记录不一致：" + host + "/" + name)
            if name == descriptor_name:
                # 用实际 Git 中已校验的描述交叉核对独立版本。保留历史 alpha
                # 尚未冻结的空摘要；一旦具有冻结摘要，就必须对应同一候选 ZIP。
                native_version, native_hash = native_binding(record)
                name = f"native-agent-config-{native_version}.zip"
                binding = validate_component_metadata(body, name, native_version, native_hash)
                validate_published_component(record["channel"], binding, body)
    if seen != set(expected):
        raise ValueError("远程 Git 文件闭包与分发记录不一致：" + host)


def verify_installed(root, record, host, expected_revision, expected_version, *, distribution_commit=None, channel=None):
    """以分发提交的完整文件摘要核对真实安装缓存；不修补、重打包或写入缓存。"""
    channel = version_channel(expected_version) if channel is None else validate_channel(expected_version, channel)
    validate_distribution(record, host, expected_revision, expected_version, channel)
    prefix = "" if host == "antigravity" else "plugins/" + IDENTITY["plugin_name"] + "/"
    files = {name[len(prefix):]: row for name, row in record["files"].items()
             if name.startswith(prefix) and name != "distribution.json"}
    if not files or "sources.json" not in files:
        raise ValueError("Git 分发记录缺少插件来源闭包")
    # 先核实 AGY 保留的 Git 目录，随后才允许从插件载荷中分离其完整子树。
    _, metadata_evidence = verified_git_metadata(root, host, distribution_commit, channel)
    directories = {parent for name in files for parent in Path(name).parents}
    actual = {}
    for path in root.rglob("*"):
        relative = path.relative_to(root)
        if metadata_evidence is not None and relative.parts[0] == ".git":
            continue
        name = relative.as_posix()
        mode = path.lstat().st_mode
        if stat.S_ISDIR(mode) and relative in directories:
            continue
        # Claude 的原生客户端会在插件根留下空的会话占用目录。
        if host == "claude" and name == ".in_use" and stat.S_ISDIR(mode) and not any(path.iterdir()):
            continue
        # AGY 从整个分发根安装，允许保留与该提交一致的普通分发记录。
        # 其它宿主的同名文件，以及多出的目录、链接、特殊节点，都参与差异检查。
        if host == "antigravity" and name == "distribution.json":
            if not stat.S_ISREG(mode) or mode & 0o111 or json.loads(path.read_bytes()) != record:
                raise ValueError("AGY 缓存的分发记录与本次提交不一致")
            continue
        actual[name] = path
    if set(actual) != set(files):
        raise FileClosureMismatch(host, set(files) - set(actual), set(actual) - set(files))
    for name, item in files.items():
        path = actual[name]
        mode = path.lstat().st_mode
        # 可执行资源允许安装时的 umask 收紧组和其他用户权限；普通资源则不应
        # 拥有任何执行位，不能把仅组可执行的文件误判为普通的 100644 载荷。
        mode_matches = (item["mode"] == "100755" and bool(mode & stat.S_IXUSR)
                        or item["mode"] == "100644" and not mode & 0o111)
        if not stat.S_ISREG(mode) or not mode_matches or hashlib.sha256(path.read_bytes()).hexdigest() != item["sha256"]:
            raise ValueError("官方安装缓存字节与分发记录不一致：" + host + "/" + name)
    sources = json.loads((root / "sources.json").read_text())
    if sources["host"] != host or sources["plugin_version"] != expected_version:
        raise ValueError("已安装 sources.json 宿主/版本不一致")
    detail = {"files": len(files), "source_revision": expected_revision, "version": expected_version,
              "sources_sha256": hashlib.sha256((root / "sources.json").read_bytes()).hexdigest()}
    if metadata_evidence is not None:
        detail["verified_git_metadata"] = metadata_evidence
    return detail


def smoke(vendor, output, channel="stable"):
    home = require_fresh_runner(os.environ)
    runner_temp = Path(os.environ["RUNNER_TEMP"]).resolve()
    vendor = vendor.resolve(strict=True)
    output = output.absolute()
    if not vendor.is_relative_to(runner_temp) or not output.is_relative_to(runner_temp):
        raise ValueError("官方客户端与证据必须位于本次 runner 临时目录")
    version = (ROOT / "product/PLUGIN_VERSION").read_text().strip()
    validate_channel(version, channel)
    marketplace = IDENTITY["marketplaces"][channel]
    revision = os.environ["GITHUB_SHA"]
    evidence = {"status": "INSTALL_DISCOVERY_BYTES_VERIFIED", "verification_revision": revision,
                "version": version, "channel": channel, "runtime_verified": False, "model_sessions_started": 0, "hosts": {}}
    published_revision = None
    candidate_binding = None
    with tempfile.TemporaryDirectory(prefix="awf-official-install-", dir=runner_temp) as temporary, evidence_receipt(output, evidence):
        work = Path(temporary)
        # 下载、固定摘要校验和解包都可能失败。先进入回执保护范围，使 CI 的
        # 汇总及上传步骤在准备失败时也能取得具体的宿主和阶段。
        evidence["progress"] = {"host": "antigravity", "stage": "client_preparation"}
        clients = {"codex": vendor / "node_modules/.bin/codex", "claude": vendor / "node_modules/.bin/claude",
                   "antigravity": install_agy(vendor)}
        for host, client in clients.items():
            evidence["progress"] = {"host": host, "stage": "client_preflight"}
            cli_version = command([client, "--version"], work)
            if not re.search(r"(?<![0-9.])" + re.escape(VERSIONS[host]) + r"(?![0-9.])", cli_version):
                raise ValueError("官方客户端版本与固定测试版本不符：" + host)
            before = command([client, "plugin", "list", "--json"], work, as_json=True)
            if any(PLUGIN in str(row.get("name", row.get("id", row.get("pluginId", ""))))
                   for row in installed_rows(host, before)):
                raise ValueError("临时 runner 已有同名插件；拒绝覆盖：" + host)
            # 先读取服务器分发提交；安装后再 fetch 一次，拒绝验收期间分支移动导致的混源。
            evidence["progress"]["stage"] = "distribution_source_verification"
            reference = work / host
            reference.mkdir()
            command(["git", "init", "--quiet", reference], work)
            branch = "refs/heads/plugins-" + host + "-" + channel
            command(["git", "fetch", "--quiet", "--depth=1", REMOTE, branch], reference)
            commit = command(["git", "rev-parse", "FETCH_HEAD"], reference)
            record_body = command(["git", "show", commit + ":distribution.json"], reference)
            record = json.loads(record_body)
            # 发布器会对同版本同载荷保留旧来源提交；文档更新不能强迫改写已发布分支。
            # 三个宿主仍必须绑定同一个完整来源 SHA，且安装版本必须等于本次验证源码版本。
            source_revision = record["source_revision"]
            if not re.fullmatch(r"[0-9a-f]{40}", source_revision):
                raise ValueError("Git 分发记录不是完整来源 SHA")
            if published_revision is None:
                published_revision = source_revision
                evidence["source_revision"] = source_revision
            if source_revision != published_revision:
                raise ValueError("三个宿主的 Git 分发来源 SHA 不一致")
            validate_distribution(record, host, source_revision, version, channel)
            binding = (record["source_tree_sha256"], record["candidate_sha256"], record["artifacts_sha256"])
            if candidate_binding is None:
                candidate_binding = binding
            if binding != candidate_binding:
                raise ValueError("三个宿主并非来自同一个七附件候选")
            verify_git_tree(reference, commit, record, host)
            evidence["progress"]["stage"] = "official_git_installation"
            if host in {"codex", "claude"}:
                source = REMOTE if host == "codex" else REMOTE + "#plugins-claude-" + channel
                arguments = [client, "plugin", "marketplace", "add", source]
                if host == "codex":
                    arguments.extend(["--ref", "plugins-codex-" + channel])
                command(arguments + ["--json"], work, as_json=True)
                install = [client, "plugin", "add" if host == "codex" else "install", PLUGIN + "@" + marketplace]
                if host == "claude":
                    install.extend(["--scope", "user"])
                result = command(install + ["--json"], work, as_json=True)
            else:
                command([client, "plugin", "install", "https://github.com/" + REPOSITORY + "/tree/plugins-antigravity-" + channel], work)
                command([client, "plugin", "enable", PLUGIN], work)
            evidence["progress"]["stage"] = "native_list_discovery"
            after = command([client, "plugin", "list", "--json"], work, as_json=True)
            row = plugin_row(host, after, channel)
            if row.get("version") != version or not row.get("enabled"):
                raise ValueError("官方宿主没有发现并启用预期版本：" + host)
            installed = Path(result["installedPath"] if host == "codex" else
                             row["installPath"] if host == "claude" else row["path"]).resolve(strict=True)
            if not installed.is_relative_to(home):
                raise ValueError("官方安装结果不在自然 runner HOME 中：" + host)
            evidence["progress"]["stage"] = "installed_file_closure_verification"
            detail = verify_installed(installed, record, host, source_revision, version, distribution_commit=commit, channel=channel)
            evidence["progress"]["stage"] = "distribution_tip_recheck"
            command(["git", "fetch", "--quiet", "--depth=1", REMOTE, branch], reference)
            if command(["git", "rev-parse", "FETCH_HEAD"], reference) != commit:
                raise ValueError("验收期间 Git 分发分支移动；本轮证据无效")
            evidence["hosts"][host] = {**detail, "cli_version": VERSIONS[host], "distribution_commit": commit,
                                       "native_list_discovered": True, "enabled": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vendor-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--channel", choices=CHANNELS, default="stable", help="显式安装渠道；必须匹配源码版本")
    arguments = parser.parse_args()
    smoke(arguments.vendor_dir, arguments.output, arguments.channel)


if __name__ == "__main__":
    main()
