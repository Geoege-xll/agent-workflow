"""Safe JSON decoding, SHA-256 digests, file fingerprints, and nofollow directory access."""

from __future__ import annotations

import os
from pathlib import Path
import re
from typing import Any

from lib.runtime.contracts import TaskGraphError
from lib.runtime.record_io import (
    decode, digest, file_digest, json_digest, _scratch_directory,
)
from lib.runtime.plugin_resources import PLUGIN_ENV, builtin_source_path, read_builtin_source
from lib.runtime.safe_text import read_file
from lib.runtime.task_sources import project_root, validate_task_source


def read_record(path: Path, *, root: Path | None = None) -> bytes:
    body = read_file(path.absolute())
    if body is None:
        raise TaskGraphError(f"missing record: {path}")
    return body


def _object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TaskGraphError(f"{label} must be an object")
    return value


def document_digest(root: Path, relative: str) -> str:
    """Controlled documents may read the pinned built-in source; ordinary files stay project-scoped."""
    validate_task_source({}, root=root)
    if relative.startswith(".agent-workflow/"):
        raise TaskGraphError("obsolete .agent-workflow document source")
    if builtin_source_path(relative) is not None and PLUGIN_ENV in os.environ:
        return digest(read_builtin_source(relative))
    return file_digest(root, relative)


def fingerprints(root: Path, manifest: Any, selected: list[str]) -> dict[str, Any]:
    root = project_root(root)
    if selected:
        document = _object(manifest, "fingerprint receipt")
        manifest = {}
        for field in selected:
            for path, expected in _object(document.get(field), f"receipt.{field}").items():
                if path in manifest and manifest[path] != expected:
                    raise TaskGraphError(f"conflicting expected fingerprints: {path}")
                manifest[path] = expected
    if not isinstance(manifest, (list, dict)) or not manifest:
        raise TaskGraphError("fingerprint input must be a non-empty path array or expected SHA-256 map")
    if isinstance(manifest, dict) and any(
            not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value)
            for value in manifest.values()):
        raise TaskGraphError("expected fingerprints must be lowercase SHA-256 values")
    values = {name: file_digest(root, name) for name in manifest}
    changed = [name for name, value in values.items() if isinstance(manifest, dict) and manifest[name] != value]
    result = {"matched": not changed, "checked": len(values), "changed": changed}
    if isinstance(manifest, list):
        result["fingerprints"] = values
    return result
