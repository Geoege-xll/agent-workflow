"""宿主角色配置原件与模型覆盖字段的验证。"""
from pathlib import Path
from hashlib import sha256
import tomllib

from lib.runtime.safe_text import read_file
from lib.runtime.contracts import require as _require


def _check_shadow(directory, role, expected=None):
    config = read_file(directory / "config.toml")
    settings = tomllib.loads(config.decode()).get("agents", {}) if config else {}
    _require(isinstance(settings, dict) and role not in settings, "conflicting Codex agent settings")
    paths = [directory / entry["config_file"] for entry in settings.values()
             if isinstance(entry, dict) and entry.get("config_file")]
    agents = directory / "agents"
    _require(not directory.is_symlink() and not agents.is_symlink(), "unsafe native role path")
    if agents.exists():
        paths.extend(p for p in agents.iterdir() if p.suffix == ".toml" and p != expected)
    for path in dict.fromkeys(paths):
        body = read_file(path)
        if body:
            _require(tomllib.loads(body.decode()).get("name") != role, "conflicting Codex role definition")


def _codex_definition(root, role, directory, template, *, package, optional=False):
    for scope in (root, *root.parents):
        _check_shadow(scope / ".codex", role)
        if (scope / ".git").exists() or not any((p / ".git").exists() for p in scope.parents):
            break
    path = directory / "agents" / (role + ".toml")
    _check_shadow(directory, role, path)
    body = read_file(path)
    if optional and body is None:
        return None
    _require(body, "missing named Codex role definition")
    actual, expected = (tomllib.loads(text.decode()) for text in (body, read_file(package / template)))
    _require(expected.get("name") == role and all(expected.get(k) and actual.get(k) == expected[k]
             for k in ("name", "description", "developer_instructions")), "Codex role definition mismatch")
    return sha256(body).hexdigest(), actual


def _check_overrides(overrides, arguments):
    for key, option in (("model", "model"), ("model_reasoning_effort", "reasoning_effort")):
        if key in overrides and option in arguments:
            _require(overrides[key] == arguments[option], f"named Codex role conflicts with requested {key}")
