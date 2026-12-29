"""插件原型工具的私有离线装配、完整性复核与显式归档读取。

项目始终拥有业务原型；这里的包仅是可重建派生物。所有读写操作
都以已打开的真实目录描述符为锚点，不沿用户提供的符号链接执行写入。
"""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
import fcntl
import copy
import html
from html.parser import HTMLParser
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import stat
import uuid
from urllib.parse import unquote, urlsplit

from product.release_channels import VERSION_SOURCE, version_from_bytes
from lib.documents.safe_documents import digest, normalized_relative, snapshot
from lib.documents import validate_prototype_workspace as workspace
from lib.documents.prototype_targets import (check_archive_context, check_context, capture_targets,
    FeedbackError, _identifier, _relative, _requirements, MAX_PAGES,
    json_bytes, review_id)
# 文件交付入口沿用这里的 validate_docs 导出；评审使用额外要求唯一 docs 节的显式入口。
from lib.project.validate_project_config import validate_docs as validate_docs, validate_explicit_docs
from lib.runtime.platform_fs import user_storage_root
from lib.prototype.review_assembly import (
    LEGACY_TOOL_ASSETS, V3_TOOL_ASSETS, V4_TOOL_ASSETS,
    _assemble, _render_index,
)
from lib.runtime.task_sources import validate_task_source

TOOL_ROOT = Path(__file__).resolve().parents[2]
LIVE_TOOL_ASSETS = ("delivery.html", "review.html", "live-workspace.js", "live-connection.js",
               "canvas-host.js", "live.css", "workspace.css", "review-state.js", "review-camera.js",
               "feedback.js", "feedback.css", "page-shell.js", "THIRD_PARTY_NOTICES.txt",
               "file-entry.js", "file-delivery.js", "file-page.js", "canvas-presentation.js",
               "tool-theme.css", "solid-glass-LICENSE.txt")
# 公开旧别名仍属于默认prepare/capture_tool的V4语义；新消费者必须明确选择live。
TOOL_ASSETS = V4_TOOL_ASSETS
MAX_BUNDLE_FILES = 300
MAX_MANIFEST_BYTES = 256 * 1024


def project_id(root: Path) -> str:
    fd = workspace._open_root(root, "评审项目根")
    try:
        info = os.fstat(fd)
        return digest(json_bytes([str(root), info.st_dev, info.st_ino]))
    finally:
        os.close(fd)


def _payload(version: bytes, files: dict[str, bytes], *, format_version: int = 4) -> str:
    # 长度前缀固定路径/字节边界，不能用简单字符串拼接产生歧义。
    import hashlib
    value = hashlib.sha256(f"agent-workflow/prototype-review-tool/v{format_version}\0".encode("ascii"))
    for name, body in [("version", version)] + sorted(files.items()):
        encoded = name.encode("utf-8")
        value.update(len(encoded).to_bytes(8, "big")); value.update(encoded)
        value.update(len(body).to_bytes(8, "big")); value.update(body)
    return value.hexdigest()


def capture_tool(*, format_version: int = 4) -> tuple[dict, dict[str, bytes]]:
    """只读取当前物理代码根中的固定白名单，不接受项目或 CLI 指定工具根。"""
    version_path = TOOL_ROOT / VERSION_SOURCE
    captures = {version_path: snapshot(version_path)}
    assets = {}
    if format_version not in {4, 5}: raise ValueError("工具捕获仅支持格式4或5")
    for name in V4_TOOL_ASSETS if format_version == 4 else LIVE_TOOL_ASSETS:
        path = TOOL_ROOT / "templates/prototype" / name
        captures[path] = snapshot(path)
        assets[name] = captures[path][0]
    version_raw = captures[version_path][0]
    version = version_from_bytes(version_raw)
    for path, expected in captures.items():
        if snapshot(path) != expected:
            raise ValueError("工具载荷在读取期间变化")
    return {"version": version, "payload_sha256": _payload(version_raw, assets, format_version=format_version)}, {
        **{"tool/" + name: body for name, body in assets.items()}, "tool/version.txt": version_raw}


class _Navigation(HTMLParser):
    """只投影旧索引的文本与分组，不执行或信任其中的脚本/样式。"""
    def __init__(self, selected: set[str]):
        super().__init__(convert_charrefs=True)
        self.selected = selected
        self.groups = []
        self.result = {}
        self.summary = None
        self.anchor = None

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "details":
            self.groups.append({"label": "", "open": "open" in values})
        elif tag == "summary" and self.groups:
            self.summary = self.groups[-1]
        elif tag == "a":
            href = values.get("href", "")
            # 旧业务索引可能用 ./page.html 或 page.html#state。这里只将本地
            # 路径规范化后匹配已选叶页面，保留原标签/分组；外部、越界及未选
            # 链接不能因此获得加载权限，更不把旧href作为新viewer的地址。
            split = urlsplit(href)
            target = posixpath.normpath(unquote(split.path)) if not split.scheme and not split.netloc else ""
            if target in self.selected:
                if target in self.result:
                    raise ValueError("旧索引重复登记选定页面：" + target)
                self.anchor = {"label": "", "groups": [group.copy() for group in self.groups]}
                self.result[target] = self.anchor

    def handle_endtag(self, tag):
        if tag == "details" and self.groups:
            self.groups.pop()
        elif tag == "summary":
            self.summary = None
        elif tag == "a":
            self.anchor = None

    def handle_data(self, data):
        if self.summary is not None:
            self.summary["label"] += data
        if self.anchor is not None:
            self.anchor["label"] += data


def navigation_data(index: bytes | None, pages: list[dict], files: dict[str, bytes]) -> list[dict]:
    parser = _Navigation({Path(page["path"]).name for page in pages})
    if index is not None:
        parser.feed(index.decode("utf-8")); parser.close()
    result = []
    for page in pages:
        path = page["path"]
        name = Path(path).name
        found = parser.result.get(name)
        if found is None:
            match = re.search(r"<title(?:\s[^>]*)?>(.*?)</title\s*>", files[path].decode("utf-8"), re.I | re.S)
            label = html.unescape(match[1]) if match else name
            found = {"label": label, "groups": []}
        label = found["label"].strip()
        if not label or len(label) > 1024 or any(not group["label"].strip() or len(group["label"]) > 1024 for group in found["groups"]):
            raise ValueError("原型索引的页面或分组标签为空/超限")
        result.append({"name": name, "path": path, "url": "project/" + path,
                       "label": label, "groups": found["groups"]})
    return result


def capture_review(root: str | Path, adapter: str, plan: str, request_id: str,
                    pages: list[str] | None, *, tool: dict, format_version: int = 4,
                    navigation_source: str = "offline_index", data_dir=None, historical_pages=None) -> tuple[dict, dict, dict, list]:
    """无条件确认项目画像与来源，再复用原校验器；导航缺失不能跳过这些边界。"""
    if type(format_version) is not int or format_version != 4:
        raise FeedbackError("来源捕获仅支持当前离线4或活动5")
    if navigation_source not in ("offline_index", "registered_pages"):
        raise FeedbackError("导航来源须为离线索引或活动源登记页")
    project = Path(root)
    if not project.is_absolute() or ".." in project.parts or "\\" in str(project):
        raise FeedbackError("项目根必须是无父跳转的实际绝对目录")
    # 使用原校验器逐祖先 no-follow 打开目录；不能先 resolve 后把符号链接别名洗成安全路径。
    descriptor = workspace._open_root(project, "反馈项目根")
    workspace.os.close(descriptor)
    _identifier(request_id, "请求 ID")
    adapter = _relative(adapter, "适配器路径")
    plan = _relative(plan, "需求路径")
    # 先拒绝带中央标记的项目，随后始终读取调用方显式指定并已验证的相对适配器路径。
    validate_task_source({}, root=project)
    captures = {}

    def capture(path):
        current = snapshot(path)
        if path in captures and captures[path] != current:
            raise FeedbackError("反馈来源在读取期间发生变化：" + path.name)
        captures[path] = current
        return current[0]

    adapter_body = capture(project / adapter)
    adapter_text = adapter_body.decode("utf-8")
    errors = []
    try:
        docs = validate_explicit_docs(adapter_text, project, errors)
    except ValueError as exc:
        raise FeedbackError(str(exc)) from exc
    if errors:
        raise FeedbackError("适配器文档配置无效：" + "; ".join(errors))
    prototype = _relative(docs["standards_root"].rstrip("/") + "/prototype", "原型根")
    plans = normalized_relative(docs["plans"].rstrip("/"))
    relative_plan = normalized_relative(plan)
    if (relative_plan.suffix != ".md" or not relative_plan.is_relative_to(plans)
            or any(part.startswith(".") for part in relative_plan.parts)):
        raise FeedbackError("需求来源必须是所选 adapter 的 docs.plans 内 Markdown")
    plan_body = capture(project / plan)
    prototype_path = project / prototype
    descriptor = workspace._open_root(prototype_path, "反馈原型根")
    workspace.os.close(descriptor)
    if pages is None:
        chosen = sorted((Path(prototype) / path.name).as_posix() for path in prototype_path.iterdir()
                        if path.name != "index.html" and path.suffix.lower() in {".html", ".htm"})
    else:
        if not isinstance(pages, list):
            raise FeedbackError("pages 必须是项目相对 HTML 路径数组")
        chosen = [_relative(page, "页面路径") for page in pages]
    if not 1 <= len(chosen) <= MAX_PAGES or len(chosen) != len(set(chosen)):
        raise FeedbackError("须选择 1 至 16 个不重复页面")
    for page in chosen:
        if Path(page).parent != Path(prototype) or Path(page).name == "index.html":
            raise FeedbackError("评审页面须为配置原型根下的具体 HTML")
    chosen.sort()
    for page in chosen:
        body = capture(project / page).decode("utf-8")
        parser = workspace.PageParser(page)
        parser.feed(body)
        parser.close()
        if parser.plan_source and parser.plan_source != plan:
            raise FeedbackError("评审页面已绑定另一份需求 Markdown：" + page)
    # 只在本次来源捕获中向工作区依赖验证传递已选数据根。挂载本身不能
    # 选择根；即使目标合法也不能打开另一根中的历史工具或公开目录。
    with selected_mount_data_dir(root, data_dir):
        evidence = workspace.capture_selected_pages(project, prototype, pages=[Path(page).name for page in chosen], adapter=adapter,
                                                    historical_pages=historical_pages)
    from lib.documents.prototype_file_entry import strip_entry
    for page in chosen:
        original = captures[project / page][0]
        selected = evidence["files"][page]
        if selected != original and (not historical_pages or strip_entry(selected) != strip_entry(original)):
            raise FeedbackError("评审来源在读取期间变化：" + page)
    metadata = {page: capture_targets(page, evidence["files"][page]) for page in chosen}
    index_path = prototype_path / "index.html"
    # 离线4保留业务索引字节、标签、分组及读取竞态的原合同。
    # live必须显式选择登记页：完全不读取可选旧index，防止已退役工具壳的新增/
    # 改字让业务原稿不变的评审失效，也不能从旧壳重新引入过期目录标签或分组。
    index_snapshot = snapshot(index_path, required=False) if navigation_source == "offline_index" else None
    index_body = index_snapshot[0] if index_snapshot is not None else None
    registered_navigation = (navigation_data(None, evidence["pages"], evidence["files"])
                             if navigation_source == "registered_pages" else None)
    navigation_digest = (digest(index_body or b"") if navigation_source == "offline_index"
                         else digest(json_bytes(registered_navigation)))
    plan_sha256 = digest(plan_body)
    context = {"schema_version": 4, "request_id": request_id, "adapter": adapter, "prototype_root": prototype,
               "plan_source": plan, "plan_sha256": plan_sha256,
               "requirements": _requirements(plan_body),
               "pages": evidence["pages"], "project_id": project_id(project),
               "adapter_sha256": digest(adapter_body), "navigation_sha256": navigation_digest,
               "tool": copy.deepcopy(tool)}
    source_kind = "live" if navigation_source == "registered_pages" else "offline"
    context["source_kind"] = source_kind
    context["review_id"] = review_id(context)
    check_context(context, compact_source=source_kind)
    # adapter/Markdown/节点元数据均由 snapshot 末尾复查，防止绑定检查与结果之间被替换。
    for path in tuple(captures):
        capture(path)
    if navigation_source == "offline_index" and snapshot(index_path, required=False) != index_snapshot:
        raise FeedbackError("旧索引在评审捕获期间发生变化")
    files = dict(evidence["files"])
    files[plan] = plan_body
    navigation = navigation_data(index_body, evidence["pages"], files) if navigation_source == "offline_index" else registered_navigation
    return context, metadata, files, navigation



def default_data_dir() -> Path:
    # An explicit client-launch selection supports historical or isolated review
    # stores. Never infer authority from a project's mount.
    if selected := os.environ.get("XY_WORKFLOW_PROTOTYPE_DATA_DIR"):
        return Path(selected)
    return user_storage_root() / "prototype-reviews"


def selected_data_dir(data_dir=None) -> Path:
    """单个物理操作只使用已选定的一个数据根。"""
    return default_data_dir() if data_dir is None else Path(data_dir)


def require_external_data_dir(root: str | Path, data_dir=None) -> None:
    """评审数据必须在项目外，显式测试目录也不能偷偷变成项目写入口。"""
    project = Path(root)
    selected = selected_data_dir(data_dir)
    if not selected.is_absolute() or ".." in selected.parts or "\\" in str(selected):
        raise ValueError("data-dir 必须是无父跳转的实际绝对目录")
    if selected.is_relative_to(project):
        raise ValueError("评审 data-dir 必须位于物理项目之外的用户级私有数据目录")


# 现有工作区验证器的窄挂载例外没有 data-dir 参数。只在明确来源捕获期间
# 传递所选根，离开调用即还原，避免跨线程／请求共享测试数据根。
_mount_data_dir = ContextVar("prototype_mount_data_dir", default=None)


@contextmanager
def selected_mount_data_dir(root, data_dir):
    require_external_data_dir(root, data_dir)
    token = _mount_data_dir.set(Path(data_dir) if data_dir is not None else None)
    try:
        yield
    finally:
        _mount_data_dir.reset(token)


def mount_data_dir(expected=None) -> Path:
    return selected_data_dir(expected if expected is not None else _mount_data_dir.get())


def mount_candidates(expected=None):
    """Only an explicit store or the two official local plugin stores qualify."""
    explicit = expected if expected is not None else _mount_data_dir.get()
    current = selected_data_dir(explicit)
    yield current
    if explicit is not None or os.environ.get("XY_WORKFLOW_PROTOTYPE_DATA_DIR"):
        return
    # The physical PM root selected by the host identifies the plugin data name.
    # Derive its counterpart only under the standard per-user host directories.
    home = Path.home()
    for host, other in (("codex", "claude"), ("claude", "codex")):
        parent = home / ("." + host) / "plugins/data"
        if current.parent.parent == parent and current.name == "prototype-reviews":
            yield home / ("." + other) / "plugins/data" / current.parent.name / current.name


def _private(info, label):
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise ValueError(label + "必须是当前用户独占的私有目录")


def _child(parent: int, name: str, *, create: bool = True) -> int:
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
        except FileExistsError:
            pass
    fd = workspace._open_directory_at(parent, name, "评审数据目录")
    try:
        _private(os.fstat(fd), "评审数据目录")
    except BaseException:
        os.close(fd); raise
    return fd


def _data_root(data_dir: str | Path | None, *, create: bool) -> tuple[Path, int]:
    path = selected_data_dir(data_dir)
    if not path.is_absolute() or ".." in path.parts or "\\" in str(path):
        raise ValueError("data-dir 必须是无父跳转的实际绝对目录")
    # 允许建立缺失的用户数据祖先；每个组件均在已打开父目录下 mkdir/open，
    # 不通过 exists/resolve 把符号链接祖先洗成安全目录。
    fd = workspace._open_root(path.anchor, "用户数据锚点")
    try:
        for part in path.parts[1:]:
            if create:
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            next_fd = workspace._open_directory_at(fd, part, "用户数据目录")
            os.close(fd); fd = next_fd
        _private(os.fstat(fd), "data-dir")
        return path, fd
    except BaseException:
        os.close(fd); raise


@contextmanager
def _request_directory(context: dict, data_dir, *, create: bool):
    path, root_fd = _data_root(data_dir, create=create)
    project_fd = request_fd = -1
    try:
        project_fd = _child(root_fd, context["project_id"], create=create)
        request_fd = _child(project_fd, context["request_id"], create=create)
        yield path / context["project_id"] / context["request_id"], request_fd
    finally:
        if request_fd >= 0: os.close(request_fd)
        if project_fd >= 0: os.close(project_fd)
        os.close(root_fd)


@contextmanager
def _optional_saved_directory(directory):
    # 只将打开精确目录时的 ENOENT 视为未登记。进入目录后，缺少清单或载荷
    # 属于损坏，不能悄悄回退到另一来源；链接和权限错误也不能视为不存在。
    with ExitStack() as stack:
        try:
            handle = stack.enter_context(directory)
        except workspace.ValidationError as exc:
            if not isinstance(exc.__cause__, FileNotFoundError):
                raise
            handle = None
        yield handle


def request_data_dir(root, request_id, data_dir=None, *, review_id=None, live=False, adapter=None):
    """Locate an exact saved request/revision in the allowed stores only."""
    _identifier(request_id, "请求ID")
    if review_id is not None and not re.fullmatch(r"[a-f0-9]{64}", review_id):
        raise FeedbackError("评审摘要无效")
    if data_dir is not None:
        require_external_data_dir(root, data_dir)
        return selected_data_dir(data_dir)
    identity = {"project_id": project_id(Path(root)), "request_id": request_id}
    found = []
    candidates = list(mount_candidates(data_dir))
    # 服务状态和短引用必须与打开入口使用同一可信历史根。只从实际适配器的
    # 原型目录读取、校验项目挂载，绝不枚举其他安装或任意用户目录。
    if _mount_data_dir.get() is None and not os.environ.get("XY_WORKFLOW_PROTOTYPE_DATA_DIR"):
        from lib.documents.prototype_file_entry import mounted_store, MOUNT
        from lib.documents.validate_project_docs import project_docs_layout
        project = Path(root)
        adapters = [adapter] if adapter else ["project.yaml", ".awf/project.yaml"]
        for name in adapters:
            if not os.path.lexists(project / name):
                continue
            _, docs = project_docs_layout(project, Path(name))
            prototype = Path(docs["standards_root"]) / "prototype"
            if not os.path.lexists(project / prototype / MOUNT):
                continue
            mounted = mounted_store(project, prototype)
            if mounted not in candidates:
                candidates.append(mounted)
    for candidate in candidates:
        require_external_data_dir(root, candidate)
        with _optional_saved_directory(_request_directory(identity, candidate, create=False)) as handle:
            if handle is None:
                continue
            if review_id is not None:
                parent = handle[1]
                with ExitStack() as nested:
                    try:
                        if live:
                            parent = _child(parent, "live", create=False)
                            nested.callback(os.close, parent)
                        descriptor = _child(parent, review_id, create=False)
                        nested.callback(os.close, descriptor)
                    except workspace.ValidationError as exc:
                        if isinstance(exc.__cause__, FileNotFoundError):
                            continue
                        raise
            found.append(candidate)
    if len(found) > 1:
        raise FeedbackError("相同请求存在于多个授权数据根，需明确选定原根")
    return found[0] if found else candidates[0]


def _read_saved_review(read, data_dir):
    value = read(selected_data_dir(data_dir))
    if value is None:
        raise FeedbackError("当前数据根没有找到精确的评审修订；请重新准备评审")
    return value


@contextmanager
def _lock(directory_fd: int):
    # 直接锁已验证的目录 inode，不创建可被另一个首次发布进程抢建的锁文件。
    # macOS 并发 O_CREAT|O_NOFOLLOW 可返回瞬时 ENOENT；目录锁同时消除此
    # 创建竞态，并确保锁身份与实际写入目录完全一致。
    fd = os.dup(directory_fd)
    try:
        # 非阻塞锁明确报告忙碌；不无限等待另一个失控进程。
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("同请求正在发布，请稍后重试；现有包未改变") from exc
        yield
    finally:
        os.close(fd)


@contextmanager
def _project_lock(context: dict, data_dir):
    # 公开交付目录跨请求共享项目锁，避免并发覆盖各自的页面登记。
    _, root_fd = _data_root(data_dir, create=True)
    project_fd = -1
    try:
        project_fd = _child(root_fd, context["project_id"])
        with _lock(project_fd): yield project_fd
    finally:
        if project_fd >= 0: os.close(project_fd)
        os.close(root_fd)


def _read_at(root_fd: int, relative: str, limit=workspace.MAX_DEPENDENCY_SIZE) -> bytes:
    path = PurePosixPath(normalized_relative(relative).as_posix())
    fd = workspace._open_dependency_at(root_fd, path, "评审包文件 " + relative)
    try:
        before = os.fstat(fd)
        if before.st_uid != os.getuid():
            raise ValueError("评审包文件必须属于当前用户")
        body = workspace._read_descriptor(fd, relative, limit)
        if workspace._file_identity(before) != workspace._file_identity(os.fstat(fd)):
            raise ValueError("评审包文件读取期间变化")
        return body
    finally:
        os.close(fd)


def _write_at(root_fd: int, relative: str, body: bytes, *, mode=0o400):
    path = normalized_relative(relative)
    parent = os.dup(root_fd)
    try:
        for part in path.parts[:-1]:
            child = _child(parent, part)
            os.close(parent); parent = child
        fd = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode, dir_fd=parent)
        try:
            view = memoryview(body)
            while view:
                count = os.write(fd, view)
                if count <= 0: raise OSError("评审包写入未取得进展")
                view = view[count:]
            os.fchmod(fd, mode)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.fsync(parent)
    finally:
        os.close(parent)


def _tree(root_fd: int, *, freeze=False, prefix="") -> set[str]:
    result = set()
    for name in os.listdir(root_fd):
        relative = prefix + name
        info = os.stat(name, dir_fd=root_fd, follow_symlinks=False)
        if stat.S_ISDIR(info.st_mode):
            fd = _child(root_fd, name, create=False)
            try:
                result.update(_tree(fd, freeze=freeze, prefix=relative + "/"))
                if freeze: os.fchmod(fd, 0o500)
            finally:
                os.close(fd)
        elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
            result.add(relative)
        else:
            raise ValueError("评审包混入非普通节点：" + relative)
        if len(result) > MAX_BUNDLE_FILES:
            raise ValueError("评审包文件数量超限")
    return result


def _closed_json(body: bytes) -> dict:
    def unique(pairs):
        value = {}
        for key, entry in pairs:
            if key in value: raise ValueError("评审数据包含重复字段")
            value[key] = entry
        return value
    return json.loads(body.decode("utf-8"), object_pairs_hook=unique,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError("非法JSON数字")))


def _check_bundle(request_fd: int, context: dict, *, expected: dict[str, bytes] | None = None,
                  source_files: dict[str, bytes] | None = None, navigation: list[dict] | None = None,
                  archive=False) -> dict:
    fd = _child(request_fd, context["review_id"], create=False)
    try:
        manifest = _closed_json(_read_at(fd, "manifest.json", MAX_MANIFEST_BYTES))
        if (not isinstance(manifest, dict) or set(manifest) != {"schema_version", "context", "files"}
                or type(manifest["schema_version"]) is not int or manifest["schema_version"] not in ({2, 3, 4} if archive else {4})
                or manifest["context"] != context or not isinstance(manifest["files"], list)
                or not 1 <= len(manifest["files"]) < MAX_BUNDLE_FILES):
            raise ValueError("评审包清单不匹配")
        if archive:
            check_archive_context(manifest["context"], manifest["schema_version"])
        else:
            check_context(manifest["context"], compact_source="offline")
        files = {}
        for entry in manifest["files"]:
            if (not isinstance(entry, dict) or set(entry) != {"path", "size", "sha256"}
                    or not isinstance(entry["path"], str) or type(entry["size"]) is not int
                    or not 0 <= entry["size"] <= workspace.MAX_DEPENDENCY_SIZE
                    or not isinstance(entry["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])):
                raise ValueError("评审包文件记录无效")
            path = normalized_relative(entry["path"]).as_posix()
            if path == "manifest.json" or path in files: raise ValueError("评审包重复文件")
            body = _read_at(fd, path)
            if len(body) != entry["size"] or digest(body) != entry["sha256"]:
                raise ValueError("评审包文件损坏：" + path)
            files[path] = body
        if _tree(fd) != set(files) | {"manifest.json"}:
            raise ValueError("评审包包含清单外文件或缺失文件")
        # 格式由已校验清单决定，旧包永不按新资产白名单或新装配算法回验。
        format_version = manifest["schema_version"]
        asset_names = LEGACY_TOOL_ASSETS if format_version == 2 else V3_TOOL_ASSETS if format_version == 3 else V4_TOOL_ASSETS
        tool_paths = {"tool/" + name for name in asset_names} | {"tool/version.txt"}
        required_paths = tool_paths | {"index.html", "project/" + context["plan_source"]} | {
            "project/" + page["path"] for page in context["pages"]}
        if not required_paths.issubset(files) or {path for path in files if path.startswith("tool/")} != tool_paths:
            raise ValueError("评审包缺少入口、登记页面或固定工具载荷")
        if (files["tool/version.txt"].decode("utf-8").strip() != context["tool"]["version"]
                or _payload(files["tool/version.txt"], {name: files["tool/" + name] for name in asset_names}, format_version=format_version)
                != context["tool"]["payload_sha256"]):
            raise ValueError("评审包工具版本或摘要不匹配")
        if archive:
            # 归档没有当前原稿，不能声称当前来源有效。仍验证归档内已绑定的
            # Markdown、已保存的适配器，以及由冻结工具和登记导航组成的原入口。
            if digest(files["project/" + context["plan_source"]]) != context["plan_sha256"]:
                raise ValueError("归档需求来源摘要不匹配")
            adapter_path = "project/" + context["adapter"]
            if adapter_path in files and digest(files[adapter_path]) != context["adapter_sha256"]:
                raise ValueError("归档适配器摘要不匹配")
            if any(path not in tool_paths and path != "index.html" and not path.startswith("project/") for path in files):
                raise ValueError("归档包含未知顶层文件")
            boot_matches = re.findall(br'<script type="application/json" id="prototype-review-data">(.*?)</script>', files["index.html"], re.S)
            if len(boot_matches) != 1:
                raise ValueError("归档入口缺少唯一评审上下文")
            boot = _closed_json(boot_matches[0])
            if (not isinstance(boot, dict) or set(boot) != {"schema_version", "context", "pages"}
                    or type(boot["schema_version"]) is not int or boot["schema_version"] != format_version
                    or boot["context"] != context or not isinstance(boot["pages"], list)
                    or len(boot["pages"]) != len(context["pages"])):
                raise ValueError("归档入口上下文不匹配")
            for nav, page in zip(boot["pages"], context["pages"]):
                if (not isinstance(nav, dict) or set(nav) != {"name", "path", "url", "label", "groups"}
                        or nav["path"] != page["path"] or nav["name"] != Path(page["path"]).name
                        or nav["url"] != "project/" + page["path"]):
                    raise ValueError("归档入口导航与登记页面不匹配")
            if files["index.html"] != _render_index(context, boot["pages"], files["tool/index.html"], format_version=format_version):
                raise ValueError("归档入口与固定工具不匹配")
        if source_files is not None:
            original_tools = {path: files[path] for path in tool_paths}
            if format_version != 4:
                raise ValueError("历史归档不参与当前来源重建")
            expected = _assemble(context, source_files, original_tools, navigation)
        if expected is not None and files != {path: body for path, body in expected.items() if path != "manifest.json"}:
            raise ValueError("评审包派生文件不匹配真实来源与固定工具")
        return manifest
    finally:
        os.close(fd)


def _read_bundle(identity, data_dir, *, context=None, expected=None, source_files=None, navigation=None):
    with _optional_saved_directory(_request_directory(identity, data_dir, create=False)) as request:
        if request is None:
            return None
        _, request_fd = request
        try:
            os.stat(identity["review_id"], dir_fd=request_fd, follow_symlinks=False)
        except FileNotFoundError:
            return None
        if context is None:
            fd = _child(request_fd, identity["review_id"], create=False)
            try:
                manifest = _closed_json(_read_at(fd, "manifest.json", MAX_MANIFEST_BYTES))
            finally:
                os.close(fd)
            if (not isinstance(manifest, dict) or set(manifest) != {"schema_version", "context", "files"}
                    or type(manifest["schema_version"]) is not int or manifest["schema_version"] != 4):
                raise FeedbackError("短引用仅允许已有格式4评审包")
            context = check_context(manifest["context"], compact_source="offline")
            if any(context[key] != identity[key] for key in identity):
                raise FeedbackError("短引用与当前项目或不可变包来源不匹配")
        return _check_bundle(request_fd, context, expected=expected, source_files=source_files, navigation=navigation)


def validate_bundle(context: dict, *, data_dir=None, source_files=None, navigation=None, format_version=4) -> dict:
    if type(format_version) is not int or format_version != 4:
        raise ValueError("当前反馈只允许离线评审包4；旧包仅可显式归档读取")
    check_context(context, compact_source="offline")

    def read(directory):
        return _read_bundle(context, directory, context=context, source_files=source_files, navigation=navigation)

    manifest = _read_saved_review(read, data_dir)
    return manifest


def resolve_review_reference(root: str | Path, reference: dict, *, data_dir=None) -> dict:
    """短引用只定位当前项目 request/review 的精确对象，不允许扫描或绑定 latest。"""
    from lib.documents.prototype_handoff import check_review_reference

    reference = check_review_reference(reference)
    data_dir = request_data_dir(root, reference["request_id"], data_dir,
                                review_id=reference["review_id"])
    require_external_data_dir(root, data_dir)
    project = Path(root)
    if not project.is_absolute() or ".." in project.parts or "\\" in str(project):
        raise FeedbackError("项目根必须是无父跳转的实际绝对目录")
    identity = {"project_id": project_id(project), **reference}

    # 调用方仍须独立重读项目来源，并使用原包的装配规则对照派生字节。
    return _read_saved_review(lambda directory: _read_bundle(identity, directory), data_dir)["context"]


def inspect_archive(*, data_dir, project_id: str, request_id: str, review_id: str) -> dict:
    """只打开操作者显式选择的私有归档和精确修订；不读项目、不升级、不导入意见。"""
    if data_dir is None:
        raise FeedbackError("归档检查必须显式指定 data-dir")
    if any(not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value)
           for value in (project_id, review_id)):
        raise FeedbackError("归档项目或评审摘要无效")
    _identifier(request_id, "请求 ID")
    identity = {"project_id": project_id, "request_id": request_id, "review_id": review_id}
    with _request_directory(identity, data_dir, create=False) as (path, request_fd):
        fd = _child(request_fd, review_id, create=False)
        try:
            manifest = _closed_json(_read_at(fd, "manifest.json", MAX_MANIFEST_BYTES))
        finally:
            os.close(fd)
        if not isinstance(manifest, dict) or set(manifest) != {"schema_version", "context", "files"}:
            raise FeedbackError("归档评审清单无效")
        version = manifest["schema_version"]
        if type(version) is not int or version not in (2, 3, 4):
            raise FeedbackError("归档检查仅支持离线包2、3或4")
        context = check_archive_context(manifest["context"], version)
        if any(context[key] != value for key, value in identity.items()):
            raise FeedbackError("归档评审与指定项目、请求或修订身份不匹配")
        verified = _check_bundle(request_fd, context, archive=True)
        if verified != manifest:
            raise FeedbackError("归档清单在读取期间变化")
        bundle = path / review_id
        return {"status": "archived", "schema_version": version, "context": context,
                "bundle_path": str(bundle), "review_url": (bundle / "index.html").as_uri()}



def publish_bundle(context: dict, files: dict[str, bytes], tools: dict[str, bytes], navigation: list[dict], *, data_dir=None) -> dict:
    # 装配并创建任何目录前先校验来源，避免错误的live上下文留下不可重用的离线包。
    check_context(context, compact_source="offline")
    assembled = _assemble(context, files, tools, navigation)
    manifest = {"schema_version": 4, "context": context, "files": [
        {"path": path, "size": len(body), "sha256": digest(body)} for path, body in sorted(assembled.items())]}
    assembled["manifest.json"] = json_bytes(manifest)
    with _request_directory(context, data_dir, create=True) as (path, fd), _lock(fd):
        # 仅在所选当前根发布。即使历史根存在同名内容或中断的迁移，也不打开它。
        try:
            os.stat(context["review_id"], dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            reused = False
        else:
            _check_bundle(fd, context, expected=assembled)
            return {"bundle_path": str(path / context["review_id"]), "reused": True}
        stage = ".building-" + uuid.uuid4().hex
        os.mkdir(stage, 0o700, dir_fd=fd)
        stage_fd = _child(fd, stage, create=False)
        try:
            for name, body in assembled.items(): _write_at(stage_fd, name, body)
            _tree(stage_fd, freeze=True)
            os.fchmod(stage_fd, 0o500)
            os.fsync(stage_fd)
            # 同请求的进程通过私有 no-follow 锁串行发布；只发布完整目录，
            # 失败的独立 .building 目录保留可诊断，不触碰任何旧包。
            os.rename(stage, context["review_id"], src_dir_fd=fd, dst_dir_fd=fd)
            os.fsync(fd)
        finally:
            os.close(stage_fd)
        _check_bundle(fd, context, expected=assembled)
        return {"bundle_path": str(path / context["review_id"]), "reused": reused}
