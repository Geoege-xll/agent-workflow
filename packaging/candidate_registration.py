#!/usr/bin/env python3
"""只读核对冻结候选和三个实际本地安装源，输出独立维护者可交给原生客户端的参数。"""

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import zipfile

from publish_plugin_sources import HOSTS, IDENTITY, MANIFEST, MARKET, archive_files, digest, expected_artifacts
from publish_plugin_sources import validate_local_source
from build_candidates import candidate_version, validate_component_metadata
from build_plugin import HOST_RESOURCE_TARGETS, validate_manifest
from product.release_channels import VERSION_SOURCE, compare_versions, version_from_bytes
from scripts.verify_claude_candidate import file_bytes, parse_json, physical_path, verify_tree


def directory(path):
    physical = physical_path(str(path))
    if not physical.is_dir():
        raise ValueError("需要物理目录：" + str(path))
    return physical


def project_target(project, relative, *, folder=False):
    # 目标可能尚未创建；已有祖先和节点必须保持项目内物理类型，不能由符号链接
    # 将请求指向其它账户或项目。登记端真正消费时仍需对当时的目标重新核验。
    target = project / relative
    if target.resolve() != target or any(p.exists() and not p.is_dir() for p in target.parents):
        raise ValueError("登记目标路径含链接或非目录祖先：" + str(target))
    if target.exists() and not (target.is_dir() if folder else target.is_file() and target.stat().st_nlink == 1):
        raise ValueError("登记目标类型不符：" + str(target))
    return str(target)


def frozen_manifest(root, pin):
    body = file_bytes(root / "candidate-manifest.json", 1024 * 1024)
    if not re.fullmatch(r"[0-9a-f]{64}", pin) or digest(body) != pin:
        raise ValueError("清单与操作者指定的 SHA-256 不符")
    manifest = parse_json(body)
    source = manifest["source"]
    # 本地候选允许构建自含未提交改动的冻结树；以调用者给的字节摘要为锚，
    # 保留 tree_sha256 与 dirty。正式发布的干净提交约束仍归远程发布器负责。
    if (type(manifest["schema_version"]) is not int or manifest["schema_version"] != 1
            or manifest["status"] != "BUILD_VERIFIED" or manifest["runtime_verified"] is not False
            or type(source["dirty"]) is not bool or not re.fullmatch(r"[0-9a-f]{40}", source["revision"])
            or not re.fullmatch(r"[0-9a-f]{64}", source["tree_sha256"])):
        raise ValueError("冻结清单的构建状态或源码身份无效")
    expected = expected_artifacts(candidate_version(manifest))
    rows = manifest["artifacts"]
    if not isinstance(rows, list) or len(rows) != len(expected):
        raise ValueError("冻结清单必须含七个原始归档")
    index = {}
    for row in rows:
        name = row["path"]
        if (name not in expected or not re.fullmatch(r"[0-9a-f]{64}", row["sha256"])
                or any(row.get(key) != value for key, value in expected[name].items())):
            raise ValueError("归档的路径、宿主、版本或种类不符")
        index[(row.get("host"), row["kind"])] = row
    if ({row["path"] for row in index.values()} != set(expected)
            or {p.relative_to(root).as_posix() for p in root.rglob("*.zip")} != set(expected)):
        raise ValueError("冻结清单或候选目录的归档集合不符")
    return manifest, index


def pinned_bytes(root, row):
    path = root / row["path"]
    body = file_bytes(path)
    if digest(body) != row["sha256"]:
        raise ValueError("归档与冻结清单摘要不符：" + row["path"])
    return body


def check_tree(root, files):
    verify_tree(root, {path: (hashlib.sha256(body).digest(), len(body), int(mode, 8) & 0o111)
                       for path, (body, mode) in files.items()})


def codex_install_action(installed, plugin):
    """只读核对实际安装目标。版本变化仍须经过原有的在途保护与宿主审阅。"""
    root = directory(installed)
    current = version_from_bytes(file_bytes(root / VERSION_SOURCE))
    manifest = parse_json(file_bytes(root / MANIFEST["codex"]))
    if (not isinstance(manifest, dict) or manifest.get("name") != IDENTITY["plugin_name"]
            or manifest.get("version") != current):
        raise ValueError("Codex 安装来源或版本不一致")
    order = compare_versions(current, version_from_bytes(plugin[VERSION_SOURCE][0]))
    if order > 0:
        raise ValueError("Codex 已安装版本较新，请单独核对回退材料")
    if order < 0:
        return "upgrade"
    try:
        check_tree(root, plugin)
    except (OSError, ValueError) as exc:
        raise ValueError("Codex 同版本载荷不同，禁止覆盖。使用独立候选市场或发布新版本") from exc
    return "reuse"


def check_codex_hooks(installed, plugin_id, hooks, notifications, *, thread_id, turn_id):
    """核对当前 App Server 客户端的发现结果与一次新会话的实际同步通知。无信任写入或持久凭证。"""
    name, _, market = plugin_id.partition("@")
    if not thread_id or not turn_id or name != IDENTITY["plugin_name"] or not market:
        raise ValueError("缺少当前 Codex 插件、线程或回合")
    source = str(directory(installed) / "hooks/hooks.json")
    expected = ["sessionStart", "stop"]
    selected = [h for h in hooks if h.get("pluginId") == plugin_id]
    if (len(selected) != len(expected) or {h.get("eventName") for h in selected} != set(expected)
            or any(h.get("source") != "plugin" or h.get("sourcePath") != source
                   or h.get("handlerType") != "command" or h.get("async") is not False
                   or h.get("enabled") is not True or h.get("trustStatus") != "trusted"
                   for h in selected)):
        raise ValueError("请在 /hooks 核对本次安装的来源、启用状态及信任")
    completed = []
    for message in notifications:
        if message.get("method") != "hook/completed":
            continue
        params = message["params"]
        run = params["run"]
        if (params.get("threadId"), params.get("turnId"), run.get("sourcePath")) != (thread_id, turn_id, source):
            continue
        if (run.get("source") != "plugin" or run.get("executionMode") != "sync"
                or run.get("handlerType") != "command" or run.get("status") != "completed"):
            raise ValueError("Codex Hook 未成功执行，保留原安装，检查 /hooks 及插件内容")
        completed.append(run["eventName"])
    if completed != expected:
        raise ValueError("缺少同一新回合唯一且有序的 SessionStart 和 Stop 完成通知")
    return completed


def host_request(root, host, project, manifest, index, version_body, *, codex_installed=None):
    version = manifest["versions"]["workflow"]
    plugin_row = index[host, "plugin"]
    local_row = index[host, "local-source"]
    plugin = archive_files(pinned_bytes(root, plugin_row))
    local = archive_files(pinned_bytes(root, local_row))
    validate_local_source(plugin, local, host, manifest["channel"])
    if plugin[VERSION_SOURCE][0] != version_body:
        raise ValueError("插件与独立组件版本源不符：" + host)
    validate_manifest(host, parse_json(plugin[MANIFEST[host]][0]), version)
    name = IDENTITY["plugin_name"]
    provenance = parse_json(plugin["sources.json"][0])
    if (type(provenance["schema_version"]) is not int or provenance["schema_version"] != 1
            or provenance["host"] != host or provenance["plugin_name"] != name
            or provenance["product"] != "workflow-core" or provenance["plugin_version"] != version
            or provenance["payload_sha256"] != {p: digest(body) for p, (body, _) in plugin.items() if p != "sources.json"}):
        raise ValueError("插件载荷闭包或宿主身份不符：" + host)
    if missing := HOST_RESOURCE_TARGETS[host].keys() - plugin.keys():
        raise ValueError("缺少宿主发现资源：" + ", ".join(sorted(missing)))
    hook_resources = {name for name in plugin if name.casefold() == "hooks.json" or name.casefold().startswith("hooks/")}
    if extra := hook_resources - HOST_RESOURCE_TARGETS[host].keys():
        raise ValueError(host + " 候选含未声明的 Hook 资源：" + ", ".join(sorted(extra)))
    review_events = {"codex": ["SessionStart", "Stop"],
                     "claude": ["SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"],
                     "antigravity": ["PreToolUse", "PreInvocation", "Stop"]}[host]
    host_source = Path(__file__).resolve().parents[1] / "platforms" / host
    if host == "antigravity":
        hook_file = "hooks.json"
        declared = parse_json(plugin[hook_file][0])
        reference = parse_json(file_bytes(host_source / hook_file))
        if (json.dumps(declared, sort_keys=True) != json.dumps(reference, sort_keys=True)
                or {event for group in declared.values() for event in group} != set(review_events)):
            raise ValueError(host + " 候选 Hook 声明不匹配审阅范围")
    else:
        # 比对当前审阅合同的完整声明，同名事件内追加的动作也必须拒绝。
        hook_file = "hooks/hooks.json"
        declared = parse_json(plugin[hook_file][0])
        hook_source = hook_file if host == "codex" else "hooks.json"
        reference = parse_json(file_bytes(host_source / hook_source))
        if (json.dumps(declared, sort_keys=True) != json.dumps(reference, sort_keys=True)
                or set(declared["hooks"]) != set(review_events)):
            raise ValueError(host + " 候选 Hook 声明不匹配审阅范围")
        if host == "claude":
            entry = "hooks/session_start.py"
            if plugin[entry][0] != file_bytes(host_source / entry):
                raise ValueError(host + " 候选 Hook 入口与审阅源码字节不符")
    native = index[None, "standalone"]
    binding = validate_component_metadata(plugin["plugins/maintenance/component.json"][0],
                                          Path(native["path"]).name, native["version"], native["sha256"])
    if binding != manifest["maintenance_component"]:
        raise ValueError("候选维护组件绑定不符：" + host)

    market = directory(root / "workflow" / "local" / host)
    prefix = Path("plugins") / name if host in MARKET else Path(name)
    plugin_root = market / prefix
    # 构建器将主 ZIP 展开到实际市场目录，部分启动器在二次封装 local-source ZIP
    # 时模式会变化。物理目录沿主 ZIP 的执行位核验，市场索引则沿 local-source。
    expected_tree = {str(prefix / path): pair for path, pair in plugin.items()}
    if host in MARKET:
        expected_tree[MARKET[host]] = local[MARKET[host]]
    check_tree(market, expected_tree)

    request = {
        "host": host, "test_project": str(project), "plugin_name": name, "plugin_version": version,
        "plugin_root": str(plugin_root), "plugin_archive": str(root / plugin_row["path"]),
        "plugin_sha256": plugin_row["sha256"], "local_source_archive": str(root / local_row["path"]),
        "local_source_sha256": local_row["sha256"], "native_manifest": str(plugin_root / MANIFEST[host]),
    }
    if host in MARKET:
        marketplace = IDENTITY["marketplaces"]["local"]
        request.update(marketplace_path=str(market), marketplace_name=marketplace,
                       marketplace_manifest=str(market / MARKET[host]), plugin_id=name + "@" + marketplace)
    if host == "claude":
        # 这是独立核验器 read_pin 接受的输入。签发有期收据还取决于真实用户级登记。
        request["registration_scope_required_by_verifier"] = "user"
        request["candidate_pin"] = {"version": version, "marketplace_path": str(market), "sha256": plugin_row["sha256"],
                                    "source_revision": manifest["source"]["revision"]}
        request["registration_target"] = {"scope": "user", "source": "directory",
                                          "marketplace_path": str(market), "plugin_id": request["plugin_id"]}
        request["native_review"] = {"owner": "independent_maintainer", "entry": "claude_directory_marketplace",
                                    "candidate_receipt": {"purpose": "optional_maintenance_evidence",
                                                          "required_for_runtime": False}}
    elif host == "codex":
        stable_id = name + "@" + IDENTITY["marketplaces"]["stable"]
        request["registration_target"] = {
            "scope": "project", "marketplace_manifest": project_target(project, MARKET[host]),
            "plugin_directory": project_target(project, prefix, folder=True), "config": project_target(project, ".codex/config.toml"),
            "plugins": {request["plugin_id"]: {"enabled": True}, stable_id: {"enabled": False}},
        }
        request["native_review"] = {"owner": "codex_user", "entry": "/hooks", "events": review_events,
                                    "declaration_sha256": digest(plugin[hook_file][0]),
                                    "verification": ["hooks/list", "hook/completed"]}
        target = Path(request["registration_target"]["plugin_directory"])
        if target.exists() and any(target.iterdir()):
            request["registration_target"]["action"] = codex_install_action(target, plugin)
        if codex_installed is not None:
            request["installed_action"] = codex_install_action(codex_installed, plugin)
    else:
        request["install_folder"] = str(plugin_root)
        request["registration_target"] = {"scope": "project", "plugin_directory": project_target(project, Path(".agents/plugins") / name, folder=True)}
        request["native_review"] = {"owner": "independent_maintainer", "entry": "antigravity_local_plugin_folder",
                                    "events": review_events, "declaration_sha256": digest(plugin[hook_file][0])}
    return request


def prepare(candidate_dir, manifest_sha256, projects, *, codex_installed=None):
    """成功仅表示输入核对完成；宿主尚须独立核实实际范围、恢复材料并审阅登记。"""
    root = directory(candidate_dir)
    manifest, index = frozen_manifest(root, manifest_sha256)
    if set(projects) != set(HOSTS):
        raise ValueError("每一端均需指定验收项目目录")
    targets = {host: directory(projects[host]) for host in HOSTS}
    for project in targets.values():
        if project.is_relative_to(root) or root.is_relative_to(project):
            raise ValueError("验收项目与冻结候选目录重叠：" + str(project))
    native = archive_files(pinned_bytes(root, index[None, "standalone"]))
    version_body = native[VERSION_SOURCE][0]
    version = manifest["versions"]["workflow"]
    if version_from_bytes(version_body) != version or parse_json(native["BUILD.json"][0])["version"] != version:
        raise ValueError("独立组件与候选版本源不符")
    requests = [host_request(root, host, targets[host], manifest, index, version_body,
                             codex_installed=codex_installed) for host in HOSTS]
    return {"status": "pending_independent_maintenance", "candidate_manifest": str(root / "candidate-manifest.json"),
            "manifest_sha256": manifest_sha256, "source": manifest["source"], "requests": requests,
            "maintenance_prerequisites": ["recheck_frozen_inputs_at_use", "confirm_native_scope_for_each_project",
                                          "record_existing_registration_and_recoverable_source",
                                          "retain_stable_installation_and_prior_evidence", "complete_host_native_review"],
            "installation_verified": False, "native_trust_verified": False, "runtime_verified": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--candidate-dir", required=True, help="含原始七包和 workflow/local 的冻结物理目录")
    parser.add_argument("--manifest-sha256", required=True, help="由独立授权记录提供的清单 SHA-256")
    parser.add_argument("--codex-installed-root", help="官方客户端报告的现有 Codex 插件物理目录")
    for host in HOSTS:
        parser.add_argument("--" + host + "-project", required=True, help="该宿主的实际验收项目物理绝对路径")
    args = parser.parse_args()
    try:
        result = prepare(args.candidate_dir, args.manifest_sha256, {h: getattr(args, h + "_project") for h in HOSTS},
                         codex_installed=args.codex_installed_root)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, zipfile.BadZipFile) as error:
        print(json.dumps({"status": "rejected", "error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
