"""指定项目的只读文件观察与三端原生审阅请求。临时登记沿用相同的插件身份。"""

from __future__ import annotations

from pathlib import Path

from ..activation_codecs import patch, state
from ..contracts import ConfigError, HOSTS, json_bytes, unique_json
from ..storage import directory_stamp, project_identity, read
from .sources import (
    ANTIGRAVITY_HOOK_FILE, HOOK_EVENTS, HOOK_FILE, LOCAL_ID, MANIFESTS, MARKET, MARKETS, NAME,
    RETIRED_HOOK_FILES, STABLE_ID, antigravity_hooks_match, digest,
)


def stored_files(project, host):
    if host == "codex":
        return {"marketplace": project / MARKETS[host], "config": project / ".codex/config.toml",
                "manifest": project / "plugins" / NAME / MANIFESTS[host]}
    if host == "claude":
        return {"project_settings": project / ".claude/settings.json",
                "local_settings": project / ".claude/settings.local.json"}
    return {"manifest": project / ".agents/plugins" / NAME / MANIFESTS[host]}


def preview(root, projects, pin, plugins, manifest):
    version = manifest["versions"]["workflow"]
    artifacts = {(row.get("host"), row["kind"]): row for row in manifest["artifacts"]}
    roots = [root, *(projects[host] for host in HOSTS)]
    identities = [project_identity(path) for path in roots]
    if len(set(identities)) != len(roots) or any(left.is_relative_to(right)
            for left in roots for right in roots if left != right):
        raise ConfigError("候选和三个专用项目必须是彼此独立且不嵌套的物理目录")
    requests = {}
    for host in HOSTS:
        observations = {}
        for key, path in stored_files(projects[host], host).items():
            snapshot = read(path)
            item = {"path": str(path), "exists": snapshot.body is not None,
                    "revision": snapshot.revision(), "parents": directory_stamp(path.parent)}
            if snapshot.body is not None:
                item["sha256"] = digest(snapshot.body)
            if key == "config":
                item["candidate_setting"] = state(host, snapshot.body, LOCAL_ID)
                item["stable_setting"] = state(host, snapshot.body, STABLE_ID)
            elif key == "manifest":
                item["matches_candidate_manifest"] = snapshot.body == plugins[host][MANIFESTS[host]][0]
            observations[key] = item
        hook_path = ANTIGRAVITY_HOOK_FILE if host == "antigravity" else HOOK_FILE
        hook = plugins[host].get(hook_path)
        hook_bytes = hook[0] if hook is not None else None
        requests[host] = {
            "project": str(projects[host]), "project_identity": project_identity(projects[host]),
            "plugin_name": NAME, "plugin_version": version,
            "source_revision": manifest["source"]["revision"], "source_tree_sha256": manifest["source"]["tree_sha256"],
            "archives": {kind: {"path": str(root / artifacts[host, kind]["path"]), "sha256": artifacts[host, kind]["sha256"]}
                         for kind in ("plugin", "local-source")},
            "observed_files": observations, "native_registration_scope": "user" if host == "claude" else "project",
            "review_required": True, "hooks_sha256": digest(hook_bytes) if hook_bytes is not None else None,
            "review_surface": {"codex": "Codex plugin and hook review", "claude": "Claude Code plugin manager",
                               "antigravity": "Antigravity App workspace plugin review"}[host],
        }
        request = requests[host]
        market_root = root / "workflow/local" / host
        if host in MARKETS:
            request["expected_source"] = {"marketplace_name": MARKET, "qualified_plugin": LOCAL_ID,
                                          "directory": str(market_root), "plugin_directory": str(market_root / "plugins" / NAME)}
        else:
            request["expected_source"] = {"type": "antigravity_app_workspace_plugin",
                                          "plugin_directory": str(market_root / NAME),
                                          "workspace_target": str(projects[host] / ".agents/plugins" / NAME)}
        if host in ("codex", "antigravity"):
            target = projects[host] / ("plugins" if host == "codex" else ".agents/plugins") / NAME
            request["existing_plugin_hooks"] = existing_plugin_hooks(target, host, hook_path, hook_bytes)
        if host == "codex":
            request["pending_hook_events"] = list(HOOK_EVENTS[host])
        if host == "claude":
            request["observed_scope"] = "project_settings_files"
    result = {"status": "pending_native_review", "manifest_sha256": pin, "plugin": NAME, "version": version,
              "candidate_dir": str(root), "candidate_dir_identity": identities[0], "requests": requests,
              "native_registration_verified": False, "native_trust_verified": False, "runtime_verified": False}
    result["preview_sha256"] = digest(json_bytes(result))
    return result


def existing_plugin_hooks(target, host, relative, expected):
    """观察覆盖安装可能留下的旧声明及脚本；不加载或更改所选项目的插件。"""
    declaration = read(target / relative).body
    if declaration is None:
        state = "absent"
    elif expected is None:
        state = "unexpected"
    else:
        state = "matches_candidate" if declaration == expected else "differs_from_candidate"
    retired = []
    if host == "antigravity" and declaration is not None and declaration != expected:
        try:
            current_contract = antigravity_hooks_match(declaration)
        except ConfigError:
            current_contract = False
        if not current_contract:
            retired.append(str(target / relative))
    for name in RETIRED_HOOK_FILES[host]:
        if read(target / name).body is not None:
            retired.append(str(target / name))
    return {"declaration_path": str(target / relative), "declaration_state": state,
            "declaration_sha256": digest(declaration) if declaration is not None else None,
            "retired_files_present": retired}


def trial_images(host, version, archive_sha):
    """组件专用夹具。仅 Codex 采用真实启停语法，其他两端的登记记录有显式模拟标志。"""
    if host == "codex":
        initial = patch("codex", b'# isolated fixture\n[plugins."other@local"]\nenabled = true\n',
                        STABLE_ID, "enabled")
        active = patch("codex", patch("codex", initial, STABLE_ID, "disabled"), LOCAL_ID, "enabled")
        return initial, active
    stable = {"scope": "component_fixture", "host": host, "unrelated": "keep", "active": STABLE_ID}
    candidate = dict(stable, active=LOCAL_ID, version=version, archive_sha256=archive_sha)
    if host == "claude":
        candidate.update(marketplace=MARKET, modeled_scope="user")
    else:
        candidate.update(modeled_scope="workspace")
    return json_bytes(stable), json_bytes(candidate)


def observe_claude(root, project, home, version, plugin):
    """显式请求时从同一专用项目读取官方 CLI 列表。命令固定，观测不会修改登记。"""
    import subprocess

    project_identity(home)
    executable = "/opt/homebrew/bin/claude"
    env = {"HOME": str(home), "CLAUDE_CONFIG_DIR": str(home / ".claude"),
           "PATH": "/opt/homebrew/bin:/usr/bin:/bin", "DISABLE_AUTOUPDATER": "1",
           "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
    def rows(args):
        result = subprocess.run([executable, "plugin", *args, "list", "--json"], cwd=project,
                                env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
        if result.returncode:
            raise ConfigError("Claude 官方只读查询失败，退出码 " + str(result.returncode))
        values = unique_json(result.stdout)
        if not isinstance(values, list) or any(not isinstance(row, dict) for row in values):
            raise ConfigError("Claude 官方登记列表格式无效")
        return values
    try:
        markets, installed = rows(["marketplace"]), rows([])
    except subprocess.TimeoutExpired as exc:
        raise ConfigError("Claude 官方只读查询超时") from exc
    expected_market = root / "workflow/local/claude"
    selected = [row for row in markets if row.get("name") == MARKET]
    active = [row for row in installed if row.get("id") == LOCAL_ID]
    other_active = any(isinstance(row.get("id"), str) and row["id"].split("@")[0] == NAME
                       and row["id"] != LOCAL_ID and (row.get("enabled") or row.get("projectEnabled"))
                       for row in installed)
    source = expected_market / "plugins" / NAME
    cache = home / ".claude/plugins/cache" / MARKET / NAME / version
    matching = (len(selected) == 1 and selected[0].get("source") == "directory"
                and selected[0].get("path") == selected[0].get("installLocation") == str(expected_market)
                and len(active) == 1 and not other_active and active[0].get("scope") == "user"
                and active[0].get("version") == active[0].get("folderVersion") == version
                and active[0].get("enabled") is True and active[0].get("projectEnabled", False) is False
                and active[0].get("readFromFolder") == str(source)
                and active[0].get("installPath") in (str(cache), str(source)))
    # 列表只能证明登记。只读比对声明字节并单独报告，不把它升级为 Hook 信任或运行回执。
    matches_manifest = False
    if matching:
        locations = {source, Path(active[0]["installPath"])}
        matches_manifest = all(read(path / MANIFESTS["claude"]).body == plugin[MANIFESTS["claude"]][0]
                               for path in locations)
    return {"source": "claude_plugin_lists", "registration_fields_match": matching,
            "native_manifest_bytes_match": matches_manifest, "native_trust_verified": False, "runtime_verified": False}
