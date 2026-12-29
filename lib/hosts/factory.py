"""从当前物理插件根核对宿主身份、元数据和载荷。"""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path

from lib.runtime.safe_text import read_material as read_file, read_material_json
from lib.runtime.contracts import TaskGraphError


ROOT = Path(__file__).resolve().parents[2]
ENTRY = "plugins/host-adapter.json"
MANIFESTS = {
    "codex": ".codex-plugin/plugin.json",
    "claude": ".claude-plugin/plugin.json",
    "antigravity": ".antigravity-plugin/plugin.json",
}


def _object(body: bytes | None, relative: str) -> dict:
    if body is None:
        raise TaskGraphError("missing host adapter resource: " + relative)
    value = json.loads(body)
    if not isinstance(value, dict):
        raise TaskGraphError("invalid host adapter resource: " + relative)
    return value


def packaged_metadata(root: Path) -> dict:
    value = read_material_json(root / "sources.json")
    if not isinstance(value, dict):
        raise TaskGraphError("missing or invalid host adapter resource: sources.json")
    return value


def packaged_host(root: Path = ROOT, *, provenance: dict | None = None,
                  expected: str | None = None, resources: tuple[str, ...] = ()) -> str | None:
    """核对实体插件的唯一组装入口及原生清单。源码模式只有真实构建树可用。"""
    source_file = "sources.json"
    markers = (source_file, "workflow-sources.json", ENTRY, *MANIFESTS.values(), "plugin.json")
    present = {name for name in markers if (root / name).exists() or (root / name).is_symlink()}
    if not present and provenance is None and expected is None and (root / "packaging/build_plugin.py").is_file():
        return None
    metadata = provenance if provenance is not None else packaged_metadata(root)
    host, payload = metadata.get("host"), metadata.get("payload_sha256")
    if (type(metadata.get("schema_version")) is not int or metadata["schema_version"] != 1
            or metadata.get("product") != "workflow-core" or not isinstance(host, str)
            or host not in MANIFESTS or not isinstance(payload, dict) or (expected is not None and host != expected)):
        raise TaskGraphError("plugin host adapter provenance does not match the physical package")
    manifest_name = MANIFESTS[host]
    if present.intersection((*MANIFESTS.values(), "plugin.json")) != {manifest_name}:
        raise TaskGraphError("plugin host adapter requires its unique native manifest")

    def verified(relative: str) -> bytes:
        body = read_file(root / relative)
        if body is None or sha256(body).hexdigest() != payload.get(relative):
            raise TaskGraphError("plugin host adapter payload digest mismatch: " + relative)
        return body

    entry = _object(verified(ENTRY), ENTRY)
    if type(entry.get("schema_version")) is not int or entry != {
        "schema_version": 1, "host": host, "manifest_target": manifest_name,
    }:
        raise TaskGraphError("plugin host adapter entry does not match the physical package")
    manifest = _object(verified(manifest_name), manifest_name)
    if (not isinstance(metadata.get("plugin_name"), str) or not isinstance(metadata.get("plugin_version"), str)
            or manifest.get("name") != metadata["plugin_name"] or manifest.get("version") != metadata["plugin_version"]):
        raise TaskGraphError("plugin host adapter native manifest has a different identity or version")
    # 普通 helper 已由 source_pack 核完整载荷。原生结果观察入口核对本次读取的固定资源。
    for relative in resources:
        verified(relative)
    return host


def packaged_payload(root: Path, host: str) -> dict:
    """Verify host identity once for a batch. Consumers must hash the actual bytes they use."""
    meta = packaged_metadata(root)
    packaged_host(root, provenance=meta, expected=host)
    return meta["payload_sha256"]
