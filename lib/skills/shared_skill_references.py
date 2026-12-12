"""定位固定 Impeccable 参考的已校验共享副本，始终由当前物理包授权。"""

from __future__ import annotations

from collections.abc import Callable
import hashlib
import json
from pathlib import Path

from product.release_channels import VERSION_SOURCE, version_from_bytes
from lib.documents.prototype_templates import resolve_resources
from lib.runtime.platform_fs import user_storage_root
from lib.skills.selected_skills import IMPECCABLE_ROOT, SHARED_IMPECCABLE_REFERENCE, VENDOR, locked_file, read_regular


def resolve(root: Path, item: dict, *, provision: bool, verify_source: Callable[[str, str], None] | None,
            home: Path | None = None) -> tuple[dict, bytes]:
    """只发布固定参考及其许可证和来源，无宿主可执行权。缺整组时返回包内原字节。"""
    version_body = read_regular(root, VERSION_SOURCE, max_bytes=128)
    if verify_source is not None:
        verify_source(VERSION_SOURCE, hashlib.sha256(version_body).hexdigest())
    version = version_from_bytes(version_body)

    relative = f"{IMPECCABLE_ROOT}/{SHARED_IMPECCABLE_REFERENCE}"
    source_path = f"{VENDOR}/impeccable/{relative}"
    name = Path(relative).name
    body, digest = locked_file(root, "impeccable", item, relative, verify_source)
    source = {
        "repository": item["repository"], "commit": item["commit"], "version": item["version"],
        "archive_sha256": item["archive_sha256"],
    }
    assets = {name: body}
    for origin in (item["license"], item["notice"]):
        assets[Path(origin).name], _ = locked_file(root, "impeccable", item, origin, verify_source)
    # 将固定上游身份和原始文件名纳入共享组摘要，避免不同上游提交碰巧具有同一参考正文。
    assets["provenance.json"] = json.dumps(
        {**source, "reference": source_path, "reference_sha256": digest},
        sort_keys=True, separators=(",", ":"),
    ).encode("ascii")
    result = resolve_resources("skills", "impeccable", version, assets, provision=provision, home=home)
    reference = {"path": source_path, "source_path": str(root / source_path), "sha256": digest}
    if result["status"] == "ready":
        shared_path = Path(result["assets"][name]["path"])
        storage_home = user_storage_root(home).parent
        # 重新打开会被传给分页器的物理原件时仍以包内摘要核对，避免两次打开之间的替换。
        body = read_regular(storage_home, shared_path.relative_to(storage_home).as_posix(),
                            max_bytes=len(body), expected_mode=0o400)
        if hashlib.sha256(body).hexdigest() != digest:
            raise ValueError("shared selected skill reference changed before reading")
        reference["shared_path"] = str(shared_path)
    return {**result, "plugin_root": str(root), "upstream": source, "reference": reference}, body
