"""定向检查项目 Markdown 可点击的本地引用，错误定位在实际引用方。"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from html import unescape
from html.parser import HTMLParser
from itertools import groupby
from pathlib import Path
import re
from typing import Iterable, Iterator
from urllib.parse import unquote, urlsplit

from lib.documents.markdown_headings import iter_visible_lines, markdown_anchors, visible_markdown_lines
from lib.documents.markdown_links import document_links, prose_lines, without_html_blocks
from lib.documents.safe_documents import identity, snapshot


_QUOTE = re.compile(r"^(?: {0,3}>[ \t]?)+")
_LIST_ITEM = re.compile(r"^ {0,3}(?:[-+*]|[0-9]{1,9}[.)])(?P<gap>[ \t]+|$)")
_ENTITY = re.compile(r"&(?:#[0-9]+|#[xX][0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]+);")
_FILE_SHA = re.compile(r"[ \t]+SHA256=(\S*)")


def _list_contents(lines: Iterable[str]) -> Iterator[tuple[int | None, str]]:
    """按条目标记宽度分出同层各列表项，保留每个物理行及条目内的相对缩进。"""
    item = None
    indent = 0
    for number, line in enumerate(lines):
        # Markdown 的制表位宽四列；只展开前导缩进，不改链接地址和正文中的字符。
        prefix = len(line) - len(line.lstrip(" \t"))
        line = line[:prefix].expandtabs(4) + line[prefix:]
        if item is not None and (not line.strip() or line.startswith(" " * indent)):
            yield item, line[indent:]
            continue
        marker = _LIST_ITEM.match(line)
        if marker:
            # 标记后的一至四格属于条目缩进。五格及以上只消费一格，余下四格
            # 是条目内真正的代码缩进。空项也按标记后占一格确定后续正文列。
            gap = len(marker[0].expandtabs(4)) - marker.start("gap")
            indent = marker.start("gap") + (gap if 1 <= gap <= 4 else 1)
            item = number
            extra = gap - 1 if gap > 4 else 0
            yield item, " " * extra + line[marker.end():]
        else:
            item = None
            yield None, line


def _list_prose(lines: Iterable[str], depth: int = 0) -> Iterator[str]:
    """先去除每层条目的相对缩进，再用同一围栏和代码屏蔽器读取其正文。"""
    for item, block in groupby(_list_contents(without_html_blocks(lines)), key=lambda row: row[0]):
        contents = (content for _, content in block)
        if item is None:
            yield from prose_lines(contents)
        else:
            # 在进入嵌套列表前屏蔽本层围栏；代码示例里的列表标记不能开启新项。
            # 超深容器明确报错，避免恶意同一行反复嵌套耗尽解释器栈并误报检查通过。
            if depth >= 32:
                raise ValueError("列表嵌套超过 32 层，无法完整检查链接")
            masked = iter_visible_lines(contents, hide_comments=True, list_fences=True)
            yield from _list_prose(masked, depth + 1)


def document_prose(body: str) -> Iterator[str]:
    """引用块里也能出现可点击链接；去掉引用标记后仍须屏蔽该块里的围栏和行内代码。"""
    def quote_content(line: str) -> tuple[int, str]:
        prefix = _QUOTE.match(line)
        return (prefix[0].count(">"), line[prefix.end():]) if prefix else (0, line)

    # 先遮住外层围栏，再按连续引用层级处理。一个引用块里的未闭合围栏不应吞掉块外的正文。
    # 各层只移除行首标记；每个输入行仍输出一行，以便将断链准确定位到作者的实际来源。
    for depth, block in groupby(map(quote_content, visible_markdown_lines(body)), key=lambda row: row[0]):
        lines = (content for _, content in block)
        if depth:
            lines = iter_visible_lines(lines, hide_comments=True, list_fences=True)
        yield from _list_prose(lines)


HTML_SUFFIXES = {".html", ".htm"}


class _HtmlAnchors(HTMLParser):
    """收集静态文档中的真实节点；脚本字串、注释、模板和文本示例不会生成链接目标。"""

    CDATA_CONTENT_ELEMENTS = ("script", "style", "textarea", "title", "xmp", "iframe", "noembed", "noframes")

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.anchors = set()
        self.templates = 0

    def handle_starttag(self, tag, attributes):
        if not self.templates:
            # 同名属性在 HTML 中以首个为准，普通元素的 name 并非命名锚点。
            attrs = dict(reversed(attributes))
            for name in ("id", "name") if tag == "a" else ("id",):
                if attrs.get(name):
                    self.anchors.add(attrs[name])
        if tag == "template":
            self.templates += 1

    def handle_endtag(self, tag):
        if tag == "template" and self.templates:
            self.templates -= 1


def decoded_link(raw: str) -> str:
    # 只展开带分号的实体和 Markdown 转义的括号，文件名中的 &copy.md 保持原样。
    return re.sub(r"\\([()])", r"\1", _ENTITY.sub(lambda match: unescape(match[0]), raw))


def target_anchors(path):
    # 目标沿用同一单链接、无软链祖先、UTF-8 和大小上限。解析器仅消费静态文本。
    data, _ = snapshot(path)
    text = data.decode("utf-8")
    if path.suffix.lower() in HTML_SUFFIXES:
        parser = _HtmlAnchors()
        parser.feed(text)
        parser.close()
        return parser.anchors
    return markdown_anchors(text)


def _check_links(root, source, body, read_anchors, references, *, html_only=False, on_target=None):
    from lib.documents.plan_documents import local_target
    errors = []
    label = source.relative_to(root).as_posix()
    own_anchors = None
    for number, link, claimed_sha in references:
        try:
            # Markdown 只在实体带分号时解码；例如文件名里的 &copy.md 应保留原样。
            raw = decoded_link(link.raw)
            if any(ord(char) < 32 or ord(char) == 127 for char in raw):
                raise ValueError("链接中含控制字符")
            address = urlsplit(raw)
            # 网络地址、mailto 等交由阅读器处理，既不联网也不检查站外片段。
            if html_only:
                suffix = Path(unquote(address.path, errors="strict")).suffix.lower()
                if not address.fragment or suffix not in HTML_SUFFIXES:
                    continue
            if address.scheme == "file":
                raise ValueError("本地链接须相对于项目文档")
            if on_target is not None and (raw.startswith("/") or re.match(r"^[A-Za-z]:", raw)):
                raise ValueError("本地链接须相对于项目文档")
            if address.netloc or address.scheme:
                if claimed_sha is not None:
                    raise ValueError("SHA256 声明须紧接项目内文件链接")
                continue
            target = source
            if address.path:
                target = local_target(root, source, address.path, inspect_only=True, allow_spaces=True)
            if on_target is not None:
                target = on_target(target, claimed_sha, bool(address.path))
            if not address.fragment or target.suffix.lower() not in {".md", *HTML_SUFFIXES} or target.is_dir():
                continue
            fragment = unquote(address.fragment, errors="strict")
            # 自身片段用读取链接的同一份正文，避免文件恰在两次读取间变更时混用版本。
            if target == source:
                if own_anchors is None:
                    own_anchors = markdown_anchors(body)
                anchors = own_anchors
            else:
                anchors = read_anchors(target)
            if fragment not in anchors:
                kind = "HTML id 或 a[name]" if target.suffix.lower() in HTML_SUFFIXES else "ATX 标题或单行显式锚点"
                raise ValueError(f"找不到 {kind} #{fragment}")
        except FileNotFoundError:
            errors.append(f"{label}:{number}: 目标不存在：{link.raw!r}")
        except (OSError, ValueError) as exc:
            errors.append(f"{label}:{number}: {link.raw!r}：{exc}")
    return errors


def body_link_errors(root, source, body, read_anchors, *, html_only=False):
    references = ((number, link, None) for number, link in document_links(document_prose(body)))
    return _check_links(root, source, body, read_anchors, references, html_only=html_only)


def _projection_references(body):
    lines = list(document_prose(body))
    for number, link in document_links(lines, include_images=True):
        # 只有紧接真实链接的标记才声明文件摘要。Markdown 示例、单独的历史摘要
        # 及 QA handoff 摘要不属于文件声明。
        claim = _FILE_SHA.match(lines[number - 1], link.end)
        yield number, link, claim[1] if claim else None


@dataclass(frozen=True)
class ProjectionDocument:
    before: str
    after: str
    file_identity: tuple[int, ...]


def projection_link_errors(root: Path, documents: dict[Path, ProjectionDocument], digest_file, *,
                           acceptance_lines: dict[Path, tuple[int | None, int]]) -> list[str]:
    """检查验收行采用的全部引用、其他增量及直接 Markdown 证据；保留旧验收引用的去向。"""
    targets = set()
    errors = []
    projected_paths = {}
    for path, document in documents.items():
        existing = projected_paths.get(document.file_identity)
        if existing is not None and documents[existing].after != document.after:
            return [f"{path.relative_to(root)}: 同一文件的候选后像不一致"]
        projected_paths[document.file_identity] = path

    @lru_cache(maxsize=32)
    def read_anchors(target: Path) -> set[str]:
        # 跨文件片段也使用同批已核对的 Markdown 后像，避免混用两个版本。
        if target.suffix.lower() == ".md" and target in documents:
            return markdown_anchors(documents[target].after)
        return target_anchors(target)

    def check_target(target, claimed_sha, has_path):
        if has_path and target.suffix.lower() == ".md":
            # 路径已通过项目内及节点安全检查。只匹配实际快照身份，避免把同名的不同文件当作后像。
            observed_identity = identity(target.lstat())
            document = documents.get(target)
            if document is not None and document.file_identity != observed_identity:
                raise ValueError(f"链接核验期间候选文档变化：{target.relative_to(root)}")
            target = projected_paths.get(observed_identity, target)
        if claimed_sha is not None:
            if not has_path or not re.fullmatch(r"[0-9a-fA-F]{64}", claimed_sha) or not target.is_file():
                raise ValueError("SHA256 声明须绑定普通文件和 64 位十六进制摘要")
            if digest_file(target) != claimed_sha.lower():
                raise ValueError("SHA256 与链接文件的实际字节不符")
        return target

    def collect_target(target, claimed_sha, has_path):
        target = check_target(target, claimed_sha, has_path)
        if has_path and target.suffix.lower() == ".md" and target.is_file():
            targets.add(target)
        return target

    for source, document in documents.items():
        before, after = document.before, document.after
        old_line, new_line = acceptance_lines.get(source, (None, None))
        old_statement = before.splitlines()[old_line - 1] if old_line is not None else None
        after_lines = after.splitlines()
        previous = Counter()
        historical_targets = set()
        for number, link, sha in _projection_references(before):
            previous[(link.raw, link.label, sha)] += 1
            if number == old_line:
                historical_targets.add(link.raw)
        current = []
        for number, link, sha in _projection_references(after):
            reference = (link.raw, link.label, sha)
            # 本轮验收行即使沿用原链接也须验证实际文件；其它行只查增量，以保留历史快照。
            if number == new_line or not previous[reference]:
                current.append((number, link, sha))
            if previous[reference]:
                previous[reference] -= 1
            # 正文中的同名导航不能掩盖历史验收依据的删除。证据保留在当前栏或原样保全的旧行。
            if number == new_line or after_lines[number - 1] == old_statement:
                historical_targets.discard(link.raw)
        for missing in sorted(historical_targets):
            errors.append(f"{source.relative_to(root)}:{old_line}: 旧验收证据链接须保留可恢复的引用：{missing!r}")
        # 主题新增或采用的材料是直接证据。索引只允许追加已核实主题的导航，
        # 不能因这条导航把该主题所有不参与本轮的历史引用升级为当前证据。
        on_target = collect_target if source in acceptance_lines else check_target
        errors.extend(_check_links(root, source, after, read_anchors, current, on_target=on_target))
    for target in sorted(targets):
        try:
            if target in documents:
                body = documents[target].after  # 复用同批已经核对过字节摘要的后像。
            else:
                data, _ = snapshot(target)
                body = data.decode("utf-8")
            errors.extend(_check_links(root, target, body, read_anchors, _projection_references(body),
                                       on_target=check_target))
        except (OSError, ValueError) as exc:
            errors.append(f"{target.relative_to(root)}: {exc}")
    return errors


def validate_document_links(root: Path, documents: list[Path]) -> list[str]:
    """只读检查指定来源及直接目的地，按引用方与实际行号报告错误。"""
    from lib.documents.plan_documents import project_directory, project_path
    root = project_directory(root)
    errors = []
    checked = set()
    read_anchors = lru_cache(maxsize=32)(target_anchors)
    for selected in documents:
        try:
            source = project_path(root, selected)
            if source.suffix.lower() != ".md":
                raise ValueError("--document 须指定项目内的 Markdown (.md) 文件")
            if source in checked:
                continue
            checked.add(source)
            data, _ = snapshot(source)
            errors.extend(body_link_errors(root, source, data.decode("utf-8"), read_anchors))
        except (OSError, ValueError) as exc:
            errors.append(f"{selected}: {exc}")
    return errors
