"""受管 file 入口的唯一发布边界；公开目录不包含浏览器或管理凭据。"""
from __future__ import annotations

from contextlib import contextmanager
from html.parser import HTMLParser
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import uuid

from lib.documents import prototype_review as review
from lib.documents import prototype_publication as publication
from lib.documents import validate_prototype_workspace as workspace
from lib.documents.safe_documents import snapshot
from lib.documents.prototype_targets import _object, json_bytes
from lib.runtime.platform_fs import directory_path_binding

MOUNT = ".xy-prototype-entry"
VIEWER = "xy-viewer"
ENTRY = '<script src="xy-viewer/entry.js" data-xy-delivery-entry="1" charset="utf-8"></script>'
LEGACY_ENTRY = ENTRY.replace(VIEWER, MOUNT)
IGNORE = b"/.xy-prototype-entry/"
CATALOG_PREFIX = b"window.XYFileDeliveryEntry.receiveCatalog("
# 项目交付目录与单次评审是两个不同权限范围：目录可覆盖256页，单次live评审
# 仍由prototype_targets.MAX_PAGES限制16页；不能因复用常量而截断整个项目目录。
MAX_DELIVERY_PAGES = 256


def directory_sha256(root, prototype):
    """与浏览器new URL('.', originalFileURL).href同口径；发布中只存摘要。

    调用者先按no-follow验证实际root/prototype，不能resolve用户传入的链接别名。
    file URI使用UTF-8百分号编码并保留目录末尾斜线，复制旧挂载不会继承原目录信任。
    """
    uri = (Path(root) / prototype).as_uri().rstrip("/") + "/"
    return hashlib.sha256(uri.encode("utf-8")).hexdigest()


class PreparationError(ValueError):
    code = "preparation_required"


class _Presentation(HTMLParser):
    """仅投影已存在的声明；动态CSS尺寸由子页测量，不猜平台或统一视口。"""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.platform = self.display = ""
        self.groups = None
        self.frames = []
        self.plan_source = ""

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if tag == "body":
            if "data-prototype-group" in attrs:
                self.groups = group_path(attrs["data-prototype-group"] or "")
            self.platform = attrs.get("data-prototype-platform", "")
            self.display = attrs.get("data-prototype-display", "")
            self.plan_source = attrs.get("data-prototype-plan-source", "")
        if "prototype-frame" in attrs.get("class", "").split():
            sizes = {}
            for axis in ("width", "height"):
                matches = re.findall(r"(?:^|;)\s*--prototype-frame-" + axis + r"\s*:\s*([0-9]+(?:\.[0-9]+)?)px\s*(?=;|$)", attrs.get("style", ""))
                if len(matches) == 1 and 1 <= float(matches[0]) <= 16384:
                    number = float(matches[0])
                    sizes[axis] = int(number) if number.is_integer() else number
            self.frames.append(sizes if set(sizes) == {"width", "height"} else None)


def group_path(raw):
    """只接受作者指定的层级。显式空串表示退回未分组，未提供则保留原登记。"""
    if raw == "":
        return []
    labels = [part.strip() for part in raw.split("/")]
    if len(labels) > 32 or any(not label or len(label) > 1024 or any(ord(c) < 32 for c in label) for label in labels):
        raise ValueError("分组须为 1 至 32 个用 / 分隔的非空名称")
    return [{"label": label, "open": False} for label in labels]


def presentation(body):
    parser = _Presentation()
    parser.feed(body.decode("utf-8")); parser.close()
    for value in (parser.platform, parser.display):
        if len(value) > 128 or any(ord(char) < 32 for char in value): raise ValueError("原稿展示声明无效")
    return {"platform": parser.platform, "display": parser.display,
        "groups": parser.groups, "viewport": parser.frames[0] if len(parser.frames) == 1 else None, "plan_source": parser.plan_source}


def _entry_span(body):
    """只承认冻结的逐字标签，而且必须先于一切业务脚本；近似标签一律拒绝。"""
    text = body.decode("utf-8")
    offsets = [0]
    # HTMLParser行号只按LF递增；CRLF的CR仍属于该行原字节，不能用splitlines
    # 把单独CR也当换行，否则受管标签移除位置会偏移。
    for line in text.split("\n")[:-1]: offsets.append(offsets[-1] + len(line) + 1)
    # HTML注释中的模板示例不算入口；用原始位置记录真实script，避免移除注释示例
    # 或脚本文字后让匿名节点偏移与浏览器真正执行的标签不一致。
    class Scripts(HTMLParser):
        def __init__(self): super().__init__(); self.scripts = []; self.entries = []
        def handle_starttag(self, tag, attributes):
            if tag != "script": return
            attrs = dict(attributes); self.scripts.append(self.get_starttag_text())
            if any(prefix in (attrs.get("src") or "") for prefix in (MOUNT, VIEWER + "/entry.js")) or "data-xy-delivery-entry" in attrs:
                line, column = self.getpos()
                position = offsets[line - 1] + column
                self.entries.append((position, self.get_starttag_text()))
                if len(self.entries) > 1: raise PreparationError("受管入口不能重复")
    parser = Scripts(); parser.feed(text); parser.close()
    if not parser.entries: return None
    position, start = parser.entries[0]
    tag = start + "</script>"
    if parser.scripts[0] != start or tag not in (ENTRY, LEGACY_ENTRY):
        raise PreparationError("受管入口必须是首个逐字匹配的经典脚本")
    if text[position:position + len(tag)] != tag: raise PreparationError("受管入口标签已改变")
    return position, position + len(tag)


def entry_present(body):
    return _entry_span(body) is not None


def portable_entry(body):
    span = _entry_span(body)
    return bool(span and body.decode("utf-8")[slice(*span)] == ENTRY)


def prepared_page(body, *, legacy=False):
    """Project the exact allowed change before landing or resuming a managed page."""
    tag = LEGACY_ENTRY if legacy else ENTRY
    span = _entry_span(body)
    if span:
        text = body.decode("utf-8")
        return (text[:span[0]] + tag + text[span[1]:]).encode("utf-8")
    matches = list(re.finditer(br"<head(?:\s[^>]*)?>", body, re.I))
    if len(matches) != 1:
        raise ValueError("原稿必须有唯一head标签")
    end = matches[0].end()
    result = body[:end] + tag.encode() + body[end:]
    if not entry_present(result):
        raise PreparationError("无法安全插入首个受管入口")
    return result


def strip_entry(body):
    """只能在原字节定位注入完成后调用，避免匿名节点的来源偏移发生漂移。"""
    span = _entry_span(body)
    text = body.decode("utf-8")
    return (text[:span[0]] + text[span[1]:]).encode("utf-8") if span else body


def _read_optional(fd, name, limit=workspace.MAX_TEXT_FILE_SIZE):
    try: os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError: return None
    return review._read_at(fd, name, limit)


def _single_cas(fd, name, expected, body, kind, *, mode=0o600, verify=None):
    # Standalone fd-only CAS callers own their directory authority. The live
    # catalog writer provides the actual path and original lock verification.
    verify = verify or (lambda: None)
    verify()
    before = publication._node(fd, name, kind)
    if publication._value(before, kind) != publication._expected(expected, kind):
        raise ValueError("文件在准备期间改变，用户修改已保留：" + name)
    if expected == body:
        verify()
        return
    temporary = ".entry-writing-" + uuid.uuid4().hex
    if before is not None:
        mode = stat.S_IMODE(before[0][4])
    publication._stage(fd, temporary, kind, body, mode, verify)
    after = publication._node(fd, temporary, kind)
    row = dict(name=name, slot=temporary, kind=kind, before=before, after=after)
    try:
        verify()
        publication._apply(row, fd, fd)
        verify()
    except BaseException:
        publication._rollback(row, fd, fd, verify)
        raise
    if before is not None:
        publication._remove(fd, temporary, kind, before, verify)
    verify()


def _cas(fd, name, expected, body, *, mode=0o600, verify=None):
    """Publish with kernel-enforced no-overwrite or exchange, retaining a competing original."""
    _single_cas(fd, name, expected, body, "file", mode=mode, verify=verify)


def _shell(tools):
    html = tools["tool/delivery.html"].decode("utf-8").replace('"/assets/', '"assets/')
    # JSON按JS字符串字面值编码，额外转义HTML敏感字符，模板只有唯一可信来源。
    encoded = json.dumps(html, ensure_ascii=True).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return ("window.XYFileDeliveryEntry.receiveShell(" + encoded + ");\n").encode()


def _cache_files(tools):
    return {**{name.removeprefix("tool/"): body for name, body in tools.items()}, "shell.js": _shell(tools)}


def _publish_cache(data_dir, tool, tools):
    """工具按payload只缓存一份；先写完整不可变目录，再原子发布可见名字。"""
    path, root_fd = review._data_root(data_dir, create=True)
    tools_fd = -1
    try:
        tools_fd = review._child(root_fd, "tools")
        # 多项目共享同payload缓存，复用目录锁避免跨项目同时首次发布。
        with review._lock(tools_fd):
            expected = _cache_files(tools)
            try: final = review._child(tools_fd, tool["payload_sha256"], create=False)
            except ValueError:
                # _child把缺失目录映射为安全校验错误，先确认确实不存在，不能覆盖篡改目录。
                try: os.stat(tool["payload_sha256"], dir_fd=tools_fd, follow_symlinks=False)
                except FileNotFoundError: final = -1
                else: raise
            if final >= 0:
                try:
                    if set(os.listdir(final)) != set(expected): raise ValueError("不可变工具缓存清单改变")
                    for name, body in expected.items():
                        if review._read_at(final, name) != body: raise ValueError("不可变工具缓存摘要改变")
                finally: os.close(final)
            else:
                temporary = ".entry-cache-" + uuid.uuid4().hex
                cache_fd = review._child(tools_fd, temporary)
                try:
                    for name, body in expected.items(): review._write_at(cache_fd, name, body)
                    os.rename(temporary, tool["payload_sha256"], src_dir_fd=tools_fd, dst_dir_fd=tools_fd)
                    os.fsync(tools_fd)
                finally: os.close(cache_fd)
        return path / "tools" / tool["payload_sha256"]
    finally:
        if tools_fd >= 0: os.close(tools_fd)
        os.close(root_fd)


@contextmanager
def _delivery(root, data_dir, *, create=False):
    identity = review.project_id(Path(root))
    path, root_fd = review._data_root(data_dir, create=create)
    project_fd = delivery_fd = -1
    try:
        project_fd = review._child(root_fd, identity, create=create)
        delivery_fd = review._child(project_fd, "delivery", create=create)
        yield path / identity / "delivery", delivery_fd
    finally:
        if delivery_fd >= 0: os.close(delivery_fd)
        if project_fd >= 0: os.close(project_fd)
        os.close(root_fd)


@contextmanager
def _project_data(root, data_dir):
    _, root_fd = review._data_root(data_dir, create=False)
    project_fd = -1
    try:
        project_fd = review._child(root_fd, review.project_id(Path(root)), create=False)
        yield project_fd
    finally:
        if project_fd >= 0: os.close(project_fd)
        os.close(root_fd)


def _migration_history(fd, root, prototype):
    name = "entry-migrations.json"
    raw = _read_optional(fd, name)
    identity = review.project_id(Path(root))
    directory = directory_sha256(root, prototype)
    value = (review._closed_json(raw) if raw is not None else
             dict(schema_version=1, project_id=identity, directory_sha256=directory, entries=[]))
    _object(value, {"schema_version", "project_id", "directory_sha256", "entries"}, "入口迁移历史")
    if (type(value["schema_version"]) is not int or value["schema_version"] != 1
            or value["project_id"] != identity or value["directory_sha256"] != directory
            or not isinstance(value["entries"], list)):
        raise PreparationError("入口迁移历史不属于本项目")
    for row in value["entries"]:
        _object(row, {"page", "before", "after", "fingerprint"}, "入口迁移记录")
        if (Path(review._relative(row["page"], "迁移页面")).parent != Path(prototype)
                or any(not isinstance(row[key], str) or not re.fullmatch(r"[a-f0-9]{64}", row[key])
                       for key in ("before", "after", "fingerprint"))):
            raise PreparationError("入口迁移历史字段无效")
    return raw, value


def migration_allows(root, prototype, path, raw, candidate, fingerprint):
    """An alternate historical byte projection needs a recorded completed landing."""
    if strip_entry(raw) != strip_entry(candidate):
        return False
    directory = mounted_store(root, prototype, review._mount_data_dir.get())
    with _project_data(root, directory) as fd:
        _, history = _migration_history(fd, root, prototype)
    prior = hashlib.sha256(candidate).hexdigest()
    current = hashlib.sha256(raw).hexdigest()
    reachable = {row["after"] for row in history["entries"] if row["page"] == path
                 and row["before"] == prior and row["fingerprint"] == fingerprint}
    # 多次已登记入口迁移可连接同一正文的历史投影；完整旧依赖摘要仍由调用方重算。
    for row in history["entries"]:
        if row["page"] == path and row["before"] in reachable:
            reachable.add(row["after"])
    return current in reachable


def _catalog_payload(raw):
    if not raw.startswith(CATALOG_PREFIX) or not raw.endswith(b");\n"): raise ValueError("公开目录回调无效")
    return review._closed_json(raw[len(CATALOG_PREFIX):-3])


def _catalog(fd):
    return _validate_catalog(_catalog_payload(review._read_at(fd, "catalog.js", review.MAX_MANIFEST_BYTES)))


def _validate_catalog(value):
    """生产者与消费者共用同一封闭字段校验，禁止发布本模块自己无法再读取的目录。"""
    fields = {"schema_version", "project_id", "directory_sha256", "tool", "pages"}
    if isinstance(value, dict) and "legacy_pages" in value:
        fields.add("legacy_pages")
    _object(value, fields, "公开交付目录")
    if type(value["schema_version"]) is not int or value["schema_version"] != 1: raise ValueError("公开目录版本无效")
    _object(value["tool"], {"version", "payload_sha256"}, "公开工具身份")
    if any(not isinstance(field, str) or not re.fullmatch(r"[a-f0-9]{64}", field) for field in (value["project_id"], value["directory_sha256"], value["tool"]["payload_sha256"])): raise ValueError("公开身份无效")
    if not isinstance(value["tool"]["version"], str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+_-]{0,127}", value["tool"]["version"]): raise ValueError("公开工具版本无效")
    if not isinstance(value["pages"], list) or not 1 <= len(value["pages"]) <= MAX_DELIVERY_PAGES: raise ValueError("公开页面数量无效")
    names = set()
    for page in value["pages"]:
        _object(page, {"name", "path", "label", "groups", "platform", "display", "viewport", "plan_source", "binding"}, "公开页面")
        name = page["name"]
        if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]*\.html", name) or name == "index.html" or name in names: raise ValueError("公开页面名称无效")
        names.add(name)
        relative = review._relative(page["path"], "公开页面路径")
        if Path(relative).name != name: raise ValueError("公开页面路径不匹配")
        for key, limit in (("label", 1024), ("platform", 128), ("display", 128), ("plan_source", 1024)):
            text = page[key]
            if not isinstance(text, str) or len(text) > limit or (key != "label" and any(ord(char) < 32 for char in text)): raise ValueError("公开页面文字无效")
        if not page["label"]: raise ValueError("公开页面标签不能为空")
        if page["plan_source"]: review._relative(page["plan_source"], "页面需求路径")
        if not isinstance(page["groups"], list) or len(page["groups"]) > 32: raise ValueError("公开分组无效")
        for group in page["groups"]:
            _object(group, {"label", "open"}, "公开分组")
            if not isinstance(group["label"], str) or not 1 <= len(group["label"]) <= 1024 or type(group["open"]) is not bool: raise ValueError("公开分组字段无效")
        if page["viewport"] is not None:
            size = _object(page["viewport"], {"width", "height"}, "公开尺寸")
            if any(type(number) not in (int, float) or not 1 <= number <= 16384 for number in size.values()): raise ValueError("公开尺寸范围无效")
        if page["binding"] is not None:
            binding = _object(page["binding"], {"request_id", "review_id", "instance", "origin"}, "公开绑定")
            review._identifier(binding["request_id"], "绑定请求")
            if (not isinstance(binding["review_id"], str) or not re.fullmatch(r"[a-f0-9]{64}", binding["review_id"])
                or not isinstance(binding["instance"], str) or not re.fullmatch(r"[a-f0-9]{48}", binding["instance"])): raise ValueError("公开修订或实例无效")
            if not isinstance(binding["origin"], str): raise ValueError("公开评审来源无效")
            match = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})", binding["origin"])
            if not match or int(match[1]) > 65535: raise ValueError("公开评审来源无效")
    if "legacy_pages" in value:
        pending = value["legacy_pages"]
        if (not isinstance(pending, list) or not pending or not all(isinstance(item, str) and item in names for item in pending)
                or pending != sorted(set(pending))):
            raise ValueError("历史入口清单无效")
    if len({str(Path(page["path"]).parent) for page in value["pages"]}) != 1: raise ValueError("公开目录页面必须同目录")
    return value


def _catalog_bytes(value):
    _validate_catalog(value)
    body = CATALOG_PREFIX + json_bytes(value) + b");\n"
    if len(body) > review.MAX_MANIFEST_BYTES: raise ValueError("公开交付目录超过字节限额；现有目录未改变")
    return body


def _write_catalog(fd, value, *, verify=None):
    # callback载荷是封闭JSON；不允许额外语句、JSONP参数或隐藏的权限字段。
    _cas(fd, "catalog.js", _read_optional(fd, "catalog.js"), _catalog_bytes(value), verify=verify)




def _link_value(fd, name):
    try: return os.readlink(name, dir_fd=fd)
    except FileNotFoundError: return None


def _link_cas(fd, name, expected, target):
    _single_cas(fd, name, expected, str(target), "link")


def _historical_mount_store(target, identity):
    """Recognize only the exact prior host-owned delivery for this physical project."""
    store = Path(target).parent.parent
    if (store.parent.parent in {Path.home() / f".{host}/plugins/data" for host in ("codex", "claude")}
            and re.fullmatch(r"xy-workflow(?:-[A-Za-z0-9_.-]+)?", store.parent.name)
            and store.name == "prototype-reviews" and target == str(store / identity / "delivery")):
        return store


def _retired_mount(target, root, identity):
    """Only replace a missing delivery from this user's former official installation."""
    if (store := _historical_mount_store(target, identity)) is None:
        return False
    with review._optional_saved_directory(_delivery(root, store)) as saved:
        return saved is None


def _mounted_data_dir(prototype_fd, root, data_dir, *, repair=False):
    target = _link_value(prototype_fd, MOUNT)
    identity = review.project_id(Path(root))
    for selected in review.mount_candidates(data_dir):
        review.require_external_data_dir(root, selected)
        if target is None or target == str(selected / identity / "delivery"):
            return selected
    # 仅从本项目已经存在、精确匹配的官方历史挂载定位旧根。不会枚举用户的
    # 其他版本目录，也不会在显式data-dir或宿主指定根存在时静默跨根。
    if (data_dir is None and review._mount_data_dir.get() is None
            and not os.environ.get("XY_WORKFLOW_PROTOTYPE_DATA_DIR")):
        if (historical := _historical_mount_store(target, identity)) is not None:
            review.require_external_data_dir(root, historical)
            with review._optional_saved_directory(_delivery(root, historical)) as saved:
                if saved is not None:
                    return historical
    if repair and _retired_mount(target, root, identity):
        return review.selected_data_dir(data_dir)
    raise PreparationError("受管入口属于另一数据目录（可能是历史挂载）；保留原链接和文件，不能自动迁移")


def mounted_store(root, prototype, data_dir=None):
    """Select the same store when publishing historical offline review bundles."""
    project_fd = workspace._open_root(root, "评审项目")
    fd = -1
    try:
        relative = workspace._safe_relative_path(str(prototype), "原型目录")
        fd = workspace._walk_directory(project_fd, relative, "原型目录")
        selected = _mounted_data_dir(fd, root, data_dir)
        if MOUNT in os.listdir(fd):
            verify_mount(fd, root, prototype, expected_data_dir=selected)
        return selected
    finally:
        if fd >= 0:
            os.close(fd)
        os.close(project_fd)


def verify_mount(prototype_fd, root, prototype, *, expected_data_dir=None, viewer_files=None, portable=False, repair=False, publishing=False):
    """受管链接的窄例外：只信任本项目私有发布目录和摘要完全一致的工具闭包。"""
    verify_path = directory_path_binding(Path(root) / prototype, prototype_fd)
    if not publishing and publication.JOURNAL in os.listdir(prototype_fd):
        raise PreparationError("交付迁移中断或正在发布；请重新执行原 prepare-delivery 或 migrate-delivery")
    mounted = _link_value(prototype_fd, MOUNT)
    # Reattaching a missing link is reserved for the locked PM publisher.
    if mounted is None and (not repair or viewer_files is None):
        raise PreparationError("交付入口未准备，请执行 prepare-delivery")
    if mounted is not None:
        info = os.stat(MOUNT, dir_fd=prototype_fd, follow_symlinks=False)
        if not stat.S_ISLNK(info.st_mode) or info.st_uid != os.getuid(): raise PreparationError("受管入口链接类型或属主无效")
    identity = review.project_id(Path(root))
    # Match only the explicit or official host stores. A mount cannot introduce
    # an arbitrary data root, including another user's or project's directory.
    data_dir = _mounted_data_dir(prototype_fd, root, expected_data_dir, repair=repair)
    target = data_dir / identity / "delivery"
    with review._optional_saved_directory(_delivery(root, data_dir)) as saved:
        if not saved or not os.listdir(saved[1]):
            if repair and VIEWER in os.listdir(prototype_fd):
                value = _recover_viewer(prototype_fd, root, prototype, viewer_files)
                verify_path()
                return value
            if repair and mounted is not None:
                verify_path()
                return None
            raise PreparationError("交付登记缺失，不能核验原入口")
        published, fd = saved
        verify_delivery = directory_path_binding(published, fd)
        if target != published: raise PreparationError("受管入口发布目录不匹配")
        value = _catalog(fd)
        if value["project_id"] != identity or any(str(Path(page["path"]).parent) != str(prototype) for page in value["pages"]): raise PreparationError("受管目录页面不属于当前原型目录")
        if value["directory_sha256"] != directory_sha256(root, prototype): raise PreparationError("交付目录已移动或复制；请在当前项目重新准备入口")
        cache = data_dir / "tools" / value["tool"]["payload_sha256"]
        expected_links = {"entry.js": cache / "file-entry.js", "shell.js": cache / "shell.js", "assets": cache}
        for name, expected in expected_links.items():
            linked = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if not stat.S_ISLNK(linked.st_mode) or linked.st_uid != os.getuid() or os.readlink(name, dir_fd=fd) != str(expected): raise PreparationError("受管工具引用已改变")
        if set(os.listdir(fd)) != {"entry.js", "shell.js", "assets", "catalog.js"}: raise PreparationError("受管发布目录出现未知文件")
        tools, capabilities = read_tool_snapshot(data_dir, value["tool"])
        if VIEWER in os.listdir(prototype_fd):
            if not capabilities["portable"]:
                raise PreparationError("历史工具不含可移植浏览格式，保留原件")
            viewer = workspace._open_directory_at(prototype_fd, VIEWER, "原型浏览工具")
            try:
                expected = _viewer_files(tools, value)
                if repair:
                    # 缺失的已知资产可由锁内发布器补回，但不覆盖改变的原件。
                    present = set(os.listdir(viewer))
                    expected = {k: v for k, v in expected.items() if k in present}
                _check_viewer(viewer, expected)
                if viewer_files is not None:
                    viewer_files.update(expected)
            finally:
                os.close(viewer)
        elif portable and not repair:
            raise PreparationError("原型浏览工具目录缺失，请重新准备交付入口")
        verify_delivery()
    verify_path()
    if _link_value(prototype_fd, MOUNT) != mounted: raise PreparationError("受管链接在验证期间改变")
    return value


# 已核对的发行资源由实际文件闭包识别，不以插件版本号推断格式。
# RC8从RC9发行包及逐文件逆向patch复原，RC9与806fd63a一致；其余值来自Git原件。
HISTORICAL_LIVE_ASSETS = {
    "47f33299c5a190d227eff9f9177cef914cbaae722acea41329f22f0882cff44e": "RC7",
    "40321d876696e56d4ad3acda73059e492d6bbb2d5490bd08b5a51a87b8d74a37": "RC8",
    "0687d9941c89973e4086cee64cd8226152b9303cb44982825e20904d997954e6": "RC9/806fd63a",
    "c0734b12f8955e8c534fc08f75356c8fc93a1213e73e367b40ac11b8b5383733": "d374229b",
    "60c41f6894315c795835173ee2bca3b0bdc1ae4760644544492a944b6b56e738": "ebe47975",
    "c175630618dd61dcbb9aae54d2b407ca013b2b8c30069f501b15dbc20fe4cbd8": "264646ca/80ff453c",
    "bd630802106c7fd66a4e05404fe9a666abbc5b253054385a8c0730432a2e5475": "3c899e33",
    "04cfc8d81531823c788f1dce0de1b123efbf625f5ba5d6041a69b2820eb95666": "ebe47975^",
}
LEGACY_LIVE_ASSETS = tuple(name for name in review.LIVE_TOOL_ASSETS
                           if name not in {"tool-theme.css", "solid-glass-LICENSE.txt"})


def _asset_digest(assets):
    return hashlib.sha256(json_bytes({name: hashlib.sha256(body).hexdigest()
                                     for name, body in assets.items()})).hexdigest()


def read_tool_snapshot(data_dir, identity):
    """读取完整、可信的工具快照。未知闭包不得获得业务原稿或评审写权限。"""
    # identity来自已通过封闭合同检查的公开目录或live元数据。不沿目录链接。
    path = review.selected_data_dir(data_dir) / "tools" / identity["payload_sha256"]
    fd = workspace._open_root(path, "不可变工具缓存")
    try:
        review._private(os.fstat(fd), "不可变工具缓存")
        present = set(os.listdir(fd))
        names = next((names for names in (review.LIVE_TOOL_ASSETS, LEGACY_LIVE_ASSETS)
                      if present == set(names) | {"version.txt", "shell.js"}), None)
        if names is None:
            raise PreparationError("不可变工具清单不是当前格式或受支持历史格式；保留原件")
        version = review._read_at(fd, "version.txt")
        assets = {name: review._read_at(fd, name) for name in names}
        if (version.decode("utf-8").strip() != identity["version"] or
                review._payload(version, assets, format_version=5) != identity["payload_sha256"]):
            raise PreparationError("不可变工具版本或摘要不匹配")
        tools = {"tool/" + name: body for name, body in assets.items()}
        tools["tool/version.txt"] = version
        if review._read_at(fd, "shell.js") != _shell(tools):
            raise PreparationError("唯一交付外壳已改变")
        _, current = review.capture_tool(format_version=5)
        current_assets = {name: current["tool/" + name] for name in review.LIVE_TOOL_ASSETS}
        source = "current" if assets == current_assets else HISTORICAL_LIVE_ASSETS.get(_asset_digest(assets))
        if source is None:
            raise PreparationError("不可变工具清单不是当前格式或受支持历史格式；保留原件")
        # 最早的17项格式只有本机页面，无静态主题闭包；可显式迁移，不能用当前
        # 服务渲染未知合同。早期19项同样无portable producer，记作旧本机能力。
        portable = names == review.LIVE_TOOL_ASSETS and source not in {"ebe47975", "264646ca/80ff453c"}
        return tools, {"source": source, "format": 5, "portable": portable}
    finally:
        os.close(fd)


# Static, flat files only. No links, host scripts, private state or business copies.
VIEWER_ASSETS = ("file-page.js", "file-delivery.js", "canvas-presentation.js", "canvas-host.js",
                 "review-camera.js", "tool-theme.css", "workspace.css", "live.css", "feedback.css",
                 "THIRD_PARTY_NOTICES.txt", "solid-glass-LICENSE.txt")


def _viewer_files(tools, catalog):
    files = {name: tools["tool/" + name] for name in VIEWER_ASSETS}
    files["entry.js"] = tools["tool/file-entry.js"]
    html = tools["tool/delivery.html"]
    for name in ("review-state.js", "live-connection.js", "live-workspace.js"):
        html = html.replace(f'<script src="/assets/{name}" defer></script>'.encode(), b"")
    files["shell.js"] = _shell({"tool/delivery.html": html})
    legacy = set(catalog.get("legacy_pages", []))
    pages = [dict(page, binding=None) for page in catalog["pages"] if page["name"] not in legacy]
    public = dict(schema_version=1, portable=True, pages=pages, directory_sha256=catalog["directory_sha256"])
    files["catalog.js"] = CATALOG_PREFIX + json_bytes(public) + b");\n"
    return files


# Published, immutable static payloads. The page catalog is project-specific and
# verified separately. A surviving private tool cache always takes precedence.
HISTORICAL_VIEWERS = frozenset({
    "06d34adff98a63a8a29098215d440a4e60e5ff14840641d103111fbf01d6b4e7",  # RC7
    "33815773f8558b38dca4d0544a788bcef39bae756424ca15e383457fec37e628",  # RC8
    "50f48a1d44b7e3d84911d8d072882bc14fed7e1eea229a621b9de0f23db22d18",  # RC9/806fd63a
    "3237f65b059cc6c3fe7ce3ba7c8401a0901eaa5a31f3f099d32536cd0977f83d",  # d374229b
})


def _recover_viewer(fd, root, prototype, previous):
    """Rebuild a lost registration from a complete static viewer. Never restore a service URL."""
    tool, tools = review.capture_tool(format_version=5)
    viewer = workspace._open_directory_at(fd, VIEWER, "原型浏览工具")
    try:
        public = _catalog_payload(review._read_at(viewer, "catalog.js", review.MAX_MANIFEST_BYTES))
        _object(public, {"schema_version", "portable", "pages", "directory_sha256"}, "离线目录")
        if public.pop("portable") is not True or public["directory_sha256"] != directory_sha256(root, prototype):
            raise PreparationError("离线目录不属于当前项目")
        value = _validate_catalog(dict(public, project_id=review.project_id(Path(root)), tool=tool))
        if any(page["binding"] is not None or str(Path(page["path"]).parent) != str(prototype)
               for page in value["pages"]):
            raise PreparationError("离线目录包含非本地页面或评审绑定")
        expected = _viewer_files(tools, value)
        files = {name: review._read_at(viewer, name) for name in expected if name != "catalog.js"}
        digest = hashlib.sha256(json_bytes({k: hashlib.sha256(v).hexdigest() for k, v in files.items()})).hexdigest()
        if digest in HISTORICAL_VIEWERS:
            expected.update(files)
        _check_viewer(viewer, expected)
        if previous is not None:
            previous.update(expected)
        return value
    finally:
        os.close(viewer)


def _check_viewer(fd, expected):
    if set(os.listdir(fd)) != set(expected):
        raise PreparationError("原型浏览工具目录含未知文件或缺少文件，已保留原件")
    for name, body in expected.items():
        if review._read_at(fd, name) != body:
            raise PreparationError("原型浏览工具已修改，已保留原件：" + name)




def _configuration(root, adapter, pages):
    project = Path(root)
    if not project.is_absolute() or ".." in project.parts or "\\" in str(project): raise ValueError("项目根必须为实际绝对目录")
    adapter = review._relative(adapter, "适配器路径")
    # 与评审一致，先确认项目来源，再直接读取同一个显式适配器。
    review.validate_task_source({}, root=project)
    body, _ = snapshot(project / adapter)
    errors = []
    docs = review.validate_docs(body.decode("utf-8").splitlines(), project, errors)
    if errors: raise ValueError("适配器文档配置无效：" + "; ".join(errors))
    prototype = PurePosixPath(review._relative(docs["standards_root"].rstrip("/") + "/prototype", "原型目录"))
    if not isinstance(pages, list) or not 1 <= len(pages) <= MAX_DELIVERY_PAGES or len(pages) != len(set(pages)): raise ValueError("须显式选择1至256个不重复具体页面")
    for page in pages:
        relative = PurePosixPath(review._relative(page, "原稿页面"))
        if relative.parent != prototype or relative.name == "index.html" or not re.fullmatch(r"[a-z0-9][a-z0-9-]*\.html", relative.name): raise ValueError("交付准备页面必须位于配置原型根")
    return prototype


def delivery_ignore(previous: bytes | None) -> bytes:
    """与文档基线共同确定唯一允许的忽略文件后像，原有内容和换行均保留。"""
    body = previous or b""
    if IGNORE in body.splitlines():
        return body
    return body + (b"\n" if body and not body.endswith(b"\n") else b"") + IGNORE + b"\n"


def prepare_delivery(root, adapter, pages, *, data_dir=None, group=None, legacy=False, migrate=False):
    """显式准备只挂载可信工具和元数据，不创建请求、不启动服务、幂等保留既有绑定。"""
    review.require_external_data_dir(root, data_dir)
    prototype = _configuration(root, adapter, pages)
    selected_groups = group_path(group) if group is not None else None
    tool, tools = review.capture_tool(format_version=5)
    identity = {"project_id": review.project_id(Path(root))}
    project_fd = workspace._open_root(root, "交付准备项目")
    fd = -1
    try:
        fd = workspace._walk_directory(project_fd, prototype, "交付原型目录")
        verify_project = directory_path_binding(Path(root), project_fd)
        verify_path = directory_path_binding(Path(root) / prototype, fd)
        delivery_dir = _mounted_data_dir(fd, root, data_dir, repair=not legacy)
        # 仅所选根有写权限；在建立锁和缓存前拒绝任何另一数据根的挂载。
        with review._project_lock(identity, delivery_dir) as locked:
            ledger_path = delivery_dir / identity["project_id"]
            verify_ledger = directory_path_binding(ledger_path, locked)

            def verify_authority():
                verify_project()
                verify_path()
                verify_ledger()

            verify_authority()
            retained_staging = []
            if publication.JOURNAL in os.listdir(fd):
                with _delivery(root, delivery_dir) as (_, published):
                    retained_staging = publication.recover(fd, published, delivery_dir, identity["project_id"],
                                                            verify_authority, ledger_fd=locked) or []
            previous_viewer = {}
            mounted_before = _link_value(fd, MOUNT)
            old = None
            if mounted_before is not None or (not legacy and VIEWER in os.listdir(fd)):
                old = verify_mount(fd, root, prototype, expected_data_dir=delivery_dir,
                                   viewer_files=previous_viewer, repair=not legacy)
            # 常规准备沿用已验证旧工具；明确迁移才替换工具闭包。保护同项目的
            # 全部仍登记评审，包含本次没有选中的页，不释放或重绑任何活动实例。
            if old and mounted_before is not None and old["tool"] != tool:
                pinned, capabilities = read_tool_snapshot(delivery_dir, old["tool"])
                if migrate:
                    if any(page["binding"] is not None for page in old["pages"]):
                        raise PreparationError("项目仍有评审绑定；先停止精确登记的评审再迁移工具")
                elif capabilities["portable"] or legacy:
                    tool, tools = old["tool"], pinned
                else:
                    raise PreparationError("历史工具需执行 migrate-delivery 再准备可移植入口")
            # 一次读取全部原稿并先验证全部待写内容；任一页失败都不进入部分写入。
            originals = {Path(page).name: review._read_at(fd, Path(page).name, workspace.MAX_TEXT_FILE_SIZE) for page in pages}
            # Validate the business closure once, even when a selected entry needs repair.
            with review.selected_mount_data_dir(root, delivery_dir):
                captured = workspace.capture_selected_pages(root, str(prototype),
                    pages=list(originals), adapter=adapter, preparing=not legacy)
                verify_authority()
                if any(captured["files"][page] != originals[Path(page).name] for page in pages):
                    raise PreparationError("原稿在交付准备期间改变")
            replacements = {}
            entries = {page["name"]: page for page in old["pages"]} if old else {}
            has_viewer = VIEWER in os.listdir(fd)
            pending = set(old.get("legacy_pages", [])) if old else set()
            if old and not has_viewer and "legacy_pages" not in old:
                # Both pre-portable catalogs and fully migrated catalogs omit this
                # field. Inspect only registered names, never scan or rewrite siblings.
                pending = {name for name in entries.keys() - originals.keys()
                           if not portable_entry(_read_optional(fd, name) or b"")}
            for page in pages:
                name = Path(page).name; body = originals[name]
                if legacy:
                    pending.add(name)
                else:
                    pending.discard(name)
                replacements[name] = prepared_page(body, legacy=legacy)
                if migrate and entries.get(name, {}).get("binding") and replacements[name] != body:
                    raise PreparationError("所选原稿仍有评审绑定；先停止该评审再迁移入口")
                parsed = review.navigation_data(None, [{"path": page}], {page: body})[0]
                previous = entries.get(name, {})
                display = presentation(body)
                declared = display.pop("groups")
                # 原稿声明可跨机器重建。旧稿只需显式登记一次；局部 prepare、重开服务
                # 和工具升级都不应抹掉已确认的目录信息。冲突时先纠正来源，避免静默改组。
                if selected_groups is not None and declared is not None and selected_groups != declared:
                    raise ValueError("显式分组与原稿声明冲突：" + name)
                groups = declared if declared is not None else selected_groups
                # 新登记或改组按操作方给出的清单排序，之后只重开/准备同组页面时保留位置。
                # 因此可按归档目录的分组顺序逐组恢复，单页后续修订不打乱其他登记。
                if groups is not None and groups != previous.get("groups"):
                    entries.pop(name, None)
                entries[name] = {key: parsed[key] for key in ("name", "path", "label")} | display | {
                    "groups": previous.get("groups", []) if groups is None else groups,
                    "binding": previous.get("binding") if previous.get("plan_source") == display["plan_source"] else None}
            if len(entries) > MAX_DELIVERY_PAGES: raise ValueError("项目登记页面总数超过256")
            verify_authority()
            cache = _publish_cache(delivery_dir, tool, tools)
            verify_authority()
            ignore = _read_optional(fd, ".gitignore")
            ignored = delivery_ignore(ignore)
            with _delivery(root, delivery_dir, create=True) as (target, published):
                verify_authority()
                if old is None and os.listdir(published):
                    raise PreparationError("交付登记在准备期间改变")
                # 发布目录从不放业务原稿。工具链接只允许本项目的显式受管路径。
                links = {"entry.js": cache / "file-entry.js", "shell.js": cache / "shell.js", "assets": cache}
                previous_catalog = _read_optional(published, "catalog.js")
                next_catalog = {"schema_version": 1, "project_id": identity["project_id"], "directory_sha256": directory_sha256(root, prototype),
                    "tool": tool, "pages": list(entries.values())}
                if pending:
                    next_catalog["legacy_pages"] = sorted(pending)
                next_body = _catalog_bytes(next_catalog)
                viewer = _viewer_files(tools, next_catalog) if previous_viewer or len(entries) > len(pending) else None
                operations = []
                if viewer is not None:
                    operations.append(("project", VIEWER, "viewer", previous_viewer if has_viewer else None, viewer, 0o755))
                for name, destination in links.items():
                    operations.append(("delivery", name, "link", _link_value(published, name), str(destination), 0o700))
                operations.append(("delivery", "catalog.js", "file", previous_catalog, next_body, 0o600))
                operations.append(("project", MOUNT, "link", mounted_before, str(target), 0o700))
                operations.extend(("project", name, "file", originals[name], body, 0o600) for name, body in replacements.items())
                operations.append(("project", ".gitignore", "file", ignore, ignored, 0o600))

                def verify():
                    verify_mount(fd, root, prototype, expected_data_dir=delivery_dir, portable=viewer is not None, publishing=True)

                # 仅记录实际受管标签变换及变换前完整依赖闭包，不为正文编辑生成迁移证明。
                # The held lock descriptor is also the registration ledger.
                # Reopening a replacement ledger would lose the original lock.
                ledger = locked
                prior, history = _migration_history(ledger, root, prototype)
                fingerprints = {page["path"]: page["dependency_fingerprint"] for page in captured["pages"]}
                for page in pages:
                    name = Path(page).name
                    if originals[name] == replacements[name]:
                        continue
                    record = dict(page=page, before=hashlib.sha256(originals[name]).hexdigest(),
                                  after=hashlib.sha256(replacements[name]).hexdigest(), fingerprint=fingerprints[page])
                    if record not in history["entries"]:
                        history["entries"].append(record)
                if history["entries"]:
                    operations.append(("ledger", "entry-migrations.json", "file", prior, json_bytes(history), 0o600))
                publication.publish(fd, published, delivery_dir, identity["project_id"], operations, verify,
                                    verify_authority, ledger_fd=ledger)
                verify_authority()
                # 已退役的中断暂存目录可能保留未知文件或纯日志；每次都显示
                # 精确路径，避免整目录分享时遗漏人工核对的恢复材料。
                retained_staging.extend(str(Path(root) / prototype / name) for name in os.listdir(fd)
                    if re.fullmatch(re.escape(publication.JOURNAL) + r"-(?:aborted|preparing|retired)-[a-f0-9]{32}", name))
                retained_staging.extend(str(delivery_dir / identity["project_id"] / name) for name in os.listdir(ledger)
                    if re.fullmatch(r"delivery-publication-[a-f0-9]{32}-aborted", name))
    finally:
        if fd >= 0: os.close(fd)
        os.close(project_fd)
    result = {"status": "prepared", "project_id": identity["project_id"], "pages": sorted(pages), "tool": tool}
    if retained_staging:
        result["retained_staging"] = sorted(set(str(Path(root) / prototype / path) if not Path(path).is_absolute() else path
                                               for path in retained_staging))
    return result


def prepared_delivery(root, adapter, pages, *, data_dir=None):
    """校验当前项目的公开目录并返回其精确数据根，供服务启动后持续复核。"""
    review.require_external_data_dir(root, data_dir)
    prototype = _configuration(root, adapter, pages)
    project_fd = workspace._open_root(root, "交付项目")
    fd = -1
    try:
        fd = workspace._walk_directory(project_fd, prototype, "交付原型目录")
        verify_path = directory_path_binding(Path(root) / prototype, fd)
        try:
            delivery_dir = _mounted_data_dir(fd, root, data_dir)
            value = verify_mount(fd, root, prototype, expected_data_dir=delivery_dir)
        except PreparationError:
            raise
        except (OSError, ValueError) as exc: raise PreparationError("交付入口未准备或已失效；请显式执行 prepare-delivery --root --adapter --pages") from exc
        registered = {page["path"] for page in value["pages"]}
        for page in pages:
            raw = review._read_at(fd, Path(page).name)
            name = Path(page).name
            portable = VIEWER in os.listdir(fd) and name not in value.get("legacy_pages", [])
            if page not in registered or not entry_present(raw) or portable_entry(raw) != portable:
                raise PreparationError("具体原稿未准备；请显式执行 prepare-delivery")
        verify_path()
        return value, delivery_dir
    finally:
        if fd >= 0: os.close(fd)
        os.close(project_fd)



def diagnose_delivery(root, adapter, pages, *, data_dir=None):
    """只读说明实际格式、载荷及迁移影响，不探测端口或切换任一数据根。"""
    catalog, directory = prepared_delivery(root, adapter, pages, data_dir=data_dir)
    _, capabilities = read_tool_snapshot(directory, catalog["tool"])
    current, _ = review.capture_tool(format_version=5)
    return {"status": "ready", "tool": catalog["tool"], "capabilities": capabilities,
            "catalog_format": catalog["schema_version"], "selected_pages": sorted(pages),
            "migration_available": catalog["tool"] != current or bool(catalog.get("legacy_pages")),
            "review_bound_pages": sorted(page["path"] for page in catalog["pages"] if page["binding"] is not None),
            "next_action": "migrate-delivery" if catalog["tool"] != current or catalog.get("legacy_pages") else "open"}


def require_prepared(root, adapter, pages, *, data_dir=None):
    return prepared_delivery(root, adapter, pages, data_dir=data_dir)[0]


def publish_binding(root, adapter, pages, context, connection, *, data_dir=None):
    """不同请求合并同一项目公开目录；只能更新本次显式页，绝无active_request指针。"""
    review.require_external_data_dir(root, data_dir)
    # 先拒绝跨根挂载，再取得当前根的写锁，并在锁内重新校验。
    _, data_dir = prepared_delivery(root, adapter, pages, data_dir=data_dir)
    with review._project_lock(context, data_dir) as locked:
        ledger_path = Path(data_dir) / context["project_id"]
        verify_ledger = directory_path_binding(ledger_path, locked)
        value = require_prepared(root, adapter, pages, data_dir=data_dir)
        binding = {"request_id": context["request_id"], "review_id": context["review_id"],
            "instance": connection["instance"], "origin": "http://127.0.0.1:" + str(connection["port"])}
        for page in value["pages"]:
            if page["path"] in pages: page["binding"] = binding.copy()
            elif page["binding"] and page["binding"]["request_id"] == context["request_id"]:
                page["binding"] = None
        with _delivery(root, data_dir) as (path, fd):
            if path.parent != ledger_path:
                raise PreparationError("评审登记与原锁不符")
            verify_delivery = directory_path_binding(path, fd)
            def verify():
                verify_ledger()
                verify_delivery()
            _write_catalog(fd, value, verify=verify)


def withdraw_binding(root, connection, data_dir):
    """A retiring service may only withdraw links still pointing at its own instance."""
    context = connection["context"]
    with review._project_lock(context, data_dir) as locked, review._optional_saved_directory(_delivery(root, data_dir)) as saved:
        if not saved:
            return
        path, fd = saved
        ledger_path = Path(data_dir) / context["project_id"]
        if path.parent != ledger_path:
            raise PreparationError("评审登记与原锁不符")
        verify_ledger = directory_path_binding(ledger_path, locked)
        verify_delivery = directory_path_binding(path, fd)
        def verify():
            verify_ledger()
            verify_delivery()
        value = _catalog(fd)
        if value["project_id"] != context["project_id"]:
            raise PreparationError("评审登记与项目不符")
        for page in value["pages"]:
            binding = page["binding"]
            if (binding and binding["instance"] == connection["instance"]
                    and binding["request_id"] == context["request_id"]
                    and binding["review_id"] == context["review_id"]):
                page["binding"] = None
        _write_catalog(fd, value, verify=verify)
