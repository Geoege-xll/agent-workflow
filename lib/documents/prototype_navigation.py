#!/usr/bin/env python3
"""区分唯一评审依据与只供阅读的引用，不渲染文档或回扫反向链接。"""

from __future__ import annotations

# 直接脚本只信任自身物理位置确定的核心根，避免异 cwd 或 PYTHONPATH 中的
# 同名模块劫持内部依赖；正常包导入沿用调用方已选择的固定核心。
if not __package__:
    import sys as _sys
    from pathlib import Path as _Path
    _sys.path.insert(0, str(_Path(__file__).resolve().parents[2]))

import os
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit

from lib.documents.document_links import document_prose
from lib.documents.markdown_headings import markdown_anchors
from lib.documents.markdown_links import document_links
from lib.documents.plan_documents import local_target
from lib.documents.safe_documents import digest, normalized_relative, snapshot
from lib.project.validate_project_config import validate_docs
from lib.runtime.task_sources import validate_task_source


class RequirementNavigation:
    """复用文档模型的安全读取，仅保留本次明确导航输入的并发核对信息。"""

    def __init__(self, project: Path, prototype: PurePosixPath, *, adapter: str | None) -> None:
        self.project = project.absolute()
        self.prototype = self.project / prototype
        self.adapter = adapter
        self.plans: Path | None = None
        self.inputs: dict[Path, tuple[str, tuple]] = {}
        self.delivery_inputs: set[Path] = set()

    def _capture(self, path: Path) -> bytes:
        # 不另建文件系统读取层；链接、FIFO、硬链接、UTF-8 和单文件限额均由模型入口处理。
        body, node_identity = snapshot(path)
        current = (digest(body), node_identity)
        if path in self.inputs and self.inputs[path] != current:
            raise ValueError(f"需求导航输入在检查期间变化：{path}")
        self.inputs[path] = current
        return body

    def _configure(self) -> None:
        if self.plans is not None:
            return
        # 适配器是本次项目画像/任务已经选定的输入，不能在原型阶段重新按存在性猜测。
        # 插件和源树入口均拒绝中央任务，绝不按旧任务绑定改选另一个适配器。
        if self.adapter is None:
            raise ValueError("需求导航必须传入本次明确选择的项目适配器 --adapter")
        validate_task_source({}, root=self.project)
        config = self.project / normalized_relative(self.adapter)
        self.delivery_inputs.add(config)
        errors: list[str] = []
        docs = validate_docs(self._capture(config).decode("utf-8").splitlines(), self.project, errors)
        if errors:
            raise ValueError("需求导航的 docs 配置无效：" + "; ".join(errors))
        if self.prototype != self.project / docs["standards_root"] / "prototype":
            raise ValueError("需求导航只适用于配置 docs.standards_root 下的原型目录")
        self.plans = self.project / docs["plans"]

    def _references(self, source: Path) -> set[str]:
        prose = document_prose(self._capture(source).decode("utf-8"))
        paths = set()
        for _, link in document_links(prose):
            url = urlsplit(link.raw)
            if not url.scheme and not url.netloc and not url.query and url.path.endswith(".md"):
                paths.add(unquote(url.path, errors="strict").removeprefix("./"))
        return paths

    def validate(self, page: PurePosixPath, source_raw: str, links: list[tuple[str, str]],
                 notes: tuple[str, ...] = ()) -> None:
        """Markdown 必选，历史同名 HTML 可选；二者都只允许安全的实际文件。

        HTML 已停止生成，因此不能以旧页的原稿摘要阻断 Markdown 修订。可选链接
        仍须真实存在且通过相同读取/竞态边界；这里不把历史页当成当前批准或新鲜证据。
        """
        if not source_raw and not links and not notes:
            return
        if not source_raw or not links:
            raise ValueError("需求导航须声明唯一 Markdown 来源和 Markdown 链接；同名历史 HTML 链接可选")
        relative = normalized_relative(source_raw)
        if relative.suffix != ".md" or any(part.startswith(".") for part in relative.parts):
            raise ValueError("需求导航来源须为规范的项目相对 Markdown 路径")
        self._configure()
        source = self.project / relative
        if not source.is_relative_to(self.plans):
            raise ValueError("需求导航来源必须位于配置 docs.plans 下")
        self.delivery_inputs.add(source)
        # Only the declared document can supply requirements. Resolve the entire
        # navigation before reading any supplemental document, regardless of order.
        targets = [(kind, raw, local_target(self.project, self.prototype / page, raw, inspect_only=True))
                   for kind, raw in links]
        if sum(kind == "markdown" and path == source for kind, _, path in targets) != 1:
            raise ValueError("需求导航须有且仅有一个链接指向声明的 Markdown 来源")
        if len({path for _, _, path in targets}) != len(targets):
            raise ValueError("需求导航目标重复")
        references = None
        for kind, raw, target in targets:
            if kind == "html" and target == source.with_suffix(".html"):
                self.delivery_inputs.add(target)
                self._capture(target)
            elif kind == "markdown" and target == source:
                self._check_markdown(source, raw)
            elif (kind == "markdown" and target and target.suffix == ".md"
                  and not any(part.startswith(".") for part in target.relative_to(self.project).parts)):
                # A plan's own references are navigation only. Do not recursively
                # load its dependencies or publish their contents on the server.
                if references is None:
                    references = self._references(source)
                if Path(os.path.relpath(target, source.parent)).as_posix() not in references:
                    raise ValueError("补充导航须由主需求直接引用")
                self._check_markdown(target, raw)
            else:
                raise ValueError(f"需求导航 {kind} 链接未指向声明来源的对应文件：{raw!r}")
        for raw in notes:
            target = local_target(self.project, self.prototype / page, raw, inspect_only=True)
            if (not target or not target.is_relative_to(self.plans) or target.suffix != ".md"
                    or any(part.startswith(".") for part in target.relative_to(self.plans).parts)):
                raise ValueError("开发说明引用须位于配置的需求目录内")
            self._check_markdown(target, raw)

    def _check_markdown(self, target: Path, raw: str) -> None:
        body = self._capture(target)
        if fragment := urlsplit(raw).fragment:
            anchor = unquote(fragment, errors="strict")
            if anchor not in markdown_anchors(body.decode("utf-8")):
                raise ValueError(f"需求导航 {raw!r} 找不到 ATX 标题或单行显式锚点 #{anchor}")

    def require_current_inputs(self) -> None:
        """返回原型证据前复核已读输入，不能把期间被替换的文档绑定到成功结果。"""
        for path in self.inputs:
            self._capture(path)
