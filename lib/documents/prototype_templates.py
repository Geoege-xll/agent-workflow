"""按当前已校验插件的固定资源组，发布并定位用户级共享模板和文档规则。"""

from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
from typing import Iterable
import re
import stat
from uuid import uuid4

from lib.documents import validate_prototype_workspace as workspace
from lib.runtime.platform_fs import user_storage_root
from product.release_channels import parse_version


_NAMESPACE = re.compile(r"[a-z][a-z0-9-]*\Z")
_ASSET = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*\Z")
DOCUMENT_RESOURCE_GROUPS = {
    "templates": (
        "templates/docs/PROJECT.md",
        "templates/docs/PLAN.md",
        "templates/docs/ARCHITECTURE.md",
        "templates/docs/STANDARDS.md",
    ),
    "standards": (
        "platforms/shared/skills/xy-plan/references/requirements-markdown.md",
        "platforms/shared/skills/xy-plan/references/document-quality.md",
        "platforms/shared/skills/xy-workflow/references/plan-lifecycle.md",
        "platforms/shared/skills/xy-workflow/references/closeout.md",
    ),
}


@contextmanager
def _resource_directory(parent: int, name: str, *, create: bool = False, shared_root: bool = False):
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
        except FileExistsError:
            pass
    try:
        fd = workspace._open_directory_at(parent, name, "共享资源目录")
    except workspace.ValidationError as exc:
        # 缺失和危险路径是不同结果。不能把不安全的归属、软链接或非目录降级为未发布。
        if not create and isinstance(exc.__cause__, FileNotFoundError):
            yield None
            return
        raise
    try:
        info = os.fstat(fd)
        # 用户可能已建立可读的共享根。和任务池、组件一样接纳其当前属主和
        # 禁止他人写入的边界；下面由插件管理的目录仍只允许当前用户访问。
        restricted = 0o022 if shared_root else 0o077
        if info.st_uid != os.getuid() or info.st_mode & restricted:
            raise ValueError(f"unsafe owner or permissions for shared resource directory: {name}")
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _resource_root(storage: Path, namespace: str, group: str, *, create: bool):
    home = workspace._open_root(storage.parent, "共享资源用户主目录")
    try:
        with _resource_directory(home, storage.name, create=create, shared_root=True) as data:
            if data is None:
                yield None
                return
            with _resource_directory(data, namespace, create=create) as resource_type:
                if resource_type is None:
                    yield None
                    return
                with _resource_directory(resource_type, group, create=create) as resource:
                    yield resource
    finally:
        os.close(home)


def _verify_asset_names(directory: int, names: Iterable[str]) -> None:
    if set(os.listdir(directory)) != set(names):
        raise ValueError("shared resource set is incomplete or contains unexpected files")


def _read_asset(directory: int, name: str, size_limit: int) -> bytes:
    fd = workspace._open_regular_at(directory, name, "共享资源文件 " + name, size_limit=size_limit)
    try:
        before = os.fstat(fd)
        if before.st_uid != os.getuid() or stat.S_IMODE(before.st_mode) != 0o400:
            raise ValueError(f"shared resource file must be owned and read-only: {name}")
        body = workspace._read_descriptor(fd, name, size_limit)
        if workspace._file_identity(before) != workspace._file_identity(os.fstat(fd)):
            raise ValueError(f"shared resource changed during read: {name}")
        return body
    finally:
        os.close(fd)


def _verify_assets(directory: int, assets: dict[str, bytes]) -> None:
    _verify_asset_names(directory, assets)
    for name, expected in assets.items():
        if _read_asset(directory, name, len(expected)) != expected:
            raise ValueError(f"shared resource content mismatch: {name}")


def _publish_assets(directory: int, slot: str, assets: dict[str, bytes]) -> None:
    staging = ".building-" + uuid4().hex
    os.mkdir(staging, 0o700, dir_fd=directory)
    with _resource_directory(directory, staging) as stage:
        try:
            for name, body in assets.items():
                fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             0o400, dir_fd=stage)
                with os.fdopen(fd, "wb") as stream:
                    stream.write(body)
                    stream.flush()
                    os.fchmod(stream.fileno(), 0o400)
                    os.fsync(stream.fileno())
            _verify_assets(stage, assets)
            os.fsync(stage)
            # 受管发布锁定实际写入的父目录。只公布完整资源组，定位看不到半成品，
            # 异常中断遗留的临时目录不会被识别为已发布版本。
            os.rename(staging, slot, src_dir_fd=directory, dst_dir_fd=directory)
        except BaseException:
            for name in os.listdir(stage):
                if name in assets:
                    os.unlink(name, dir_fd=stage)
            os.rmdir(staging, dir_fd=directory)
            raise
        os.fsync(directory)


def _resource_slot(version: str, digests: dict[str, str]) -> tuple[str, str]:
    parse_version(version)
    # 路径同时限定发行版本和完整资源组摘要；不同候选的不同字节不会因发行号相同而混用。
    encoded = json.dumps(digests, sort_keys=True, separators=(",", ":")).encode("ascii")
    digest = hashlib.sha256(encoded).hexdigest()
    return version + "-" + digest, digest


def resolve_resources(namespace: str, group: str, version: str, assets: dict[str, bytes], *,
                      provision: bool, home: Path | None = None) -> dict:
    """使用受管调用者已校验的固定资源。显式 home 仅供包内隔离测试。"""
    if not _NAMESPACE.fullmatch(namespace) or not _NAMESPACE.fullmatch(group):
        raise ValueError("shared resource namespace and group must each be a single name")
    if not assets or any(not _ASSET.fullmatch(name) for name in assets):
        raise ValueError("shared resources require nonempty, single-file asset names")
    digests = {name: hashlib.sha256(body).hexdigest() for name, body in assets.items()}
    slot, group_digest = _resource_slot(version, digests)
    storage = user_storage_root(home)
    path = storage / namespace / group / slot
    identity = {"plugin_version": version, "sha256": group_digest}
    missing = {**identity, "status": "not_provisioned"}
    with _resource_root(storage, namespace, group, create=provision) as directory:
        if directory is None:
            return missing
        if provision:
            try:
                fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError("shared resources are being provisioned; retry the same command") from exc
        with _resource_directory(directory, slot) as published:
            if published is None:
                if not provision:
                    return missing
                _publish_assets(directory, slot, assets)
            else:
                _verify_assets(published, assets)
        return {**identity, "status": "ready", "assets": {
            name: {"path": str(path / name), "sha256": digest} for name, digest in digests.items()
        }}


def read_document_rule(logical_path: str, version: str, sources: dict[str, str]) -> tuple[Path, bytes] | None:
    """从当前包的已验证摘要定位标准组，打开选中规则并返回同一次读取的字节。"""
    digests = {Path(relative).name: sources[relative] for relative in DOCUMENT_RESOURCE_GROUPS["standards"]}
    slot, _ = _resource_slot(version, digests)
    storage = user_storage_root()
    with _resource_root(storage, "standards", "docs", create=False) as directory:
        if directory is None:
            return None
        with _resource_directory(directory, slot) as published:
            if published is None:
                return None
            _verify_asset_names(published, digests)
            name = Path(logical_path).name
            # 已发布槽的节点缺失或损坏均明确失败。只读缺少整槽时可由原入口读取固定包。
            body = _read_asset(published, name, workspace.MAX_TEXT_FILE_SIZE)
            if hashlib.sha256(body).hexdigest() != digests[name]:
                raise ValueError(f"shared resource content mismatch: {name}")
            return storage / "standards" / "docs" / slot / name, body


def check_page_shell(body: bytes) -> None:
    """New originals keep the common structure while the product slot remains project-owned."""
    from lib.documents.prototype_file_entry import presentation

    class Shell(workspace.PageParser):
        def __init__(self):
            super().__init__("prototype template")
            self.markers = []
            self.parents = []
            self.style = False
            self.inactive = []

        def handle_starttag(self, tag, attributes):
            depth = len(self.element_stack)
            super().handle_starttag(tag, attributes)
            attrs = dict(attributes)
            classes = (attrs.get("class") or "").split()
            if (tag in {"template", "noscript"} or "hidden" in attrs or "inert" in attrs
                    or re.search(r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\b",
                                 attrs.get("style", ""), re.I)):
                if tag not in workspace.HTML_VOID_ELEMENTS:
                    self.inactive.append(depth)
            if not self.inactive and "disabled" not in attrs and tag == "link" and attrs.get("rel") == "stylesheet" and attrs.get("href") in (
                    "prototype.css", "./prototype.css"):
                self.style = True
            if "prototype-placeholder" in classes:
                raise ValueError("replace the template placeholder")
            markers = [key for key in ("prototype-canvas", "prototype-header", "prototype-stage",
                                       "prototype-frame", "prototype-page-information", "prototype-contract")
                       if key in classes]
            if "data-prototype-page-content" in attrs:
                markers.append("content")
            parent = {"prototype-canvas": None, "prototype-header": "prototype-canvas",
                      "prototype-stage": "prototype-canvas", "prototype-frame": "prototype-stage",
                      "content": "prototype-frame", "prototype-page-information": "prototype-canvas",
                      "prototype-contract": "prototype-canvas"}
            for key in markers:
                if (self.inactive or len(markers) != 1 or parent[key] != (self.parents[-1][1] if self.parents else None)
                        or (key == "prototype-canvas" and tag != "body")
                        or (key == "prototype-contract" and tag != "details")):
                    raise ValueError("invalid prototype template nesting")
                self.markers.append(key)
                self.parents.append((depth, key))

        def handle_endtag(self, tag):
            super().handle_endtag(tag)
            while self.inactive and self.inactive[-1] >= len(self.element_stack):
                self.inactive.pop()
            while self.parents and self.parents[-1][0] >= len(self.element_stack):
                self.parents.pop()

        def handle_data(self, data):
            super().handle_data(data)
            if data.strip() == "产品页面内容" and self.parents and self.parents[-1][1] == "content":
                raise ValueError("replace the template example")

    parser = Shell()
    workspace._parse_html(parser, body.decode("utf-8"), "prototype template")
    display = presentation(body)
    if (parser.markers != ["prototype-canvas", "prototype-header", "prototype-stage", "prototype-frame",
                           "content", "prototype-page-information", "prototype-contract"]
            or not parser.style or not display["platform"].strip() or display["display"] not in ("fixed", "responsive")
            or (display["display"] == "fixed" and not display["viewport"])):
        raise ValueError("use the official page.html, prototype.css and platform canvas declarations")
