"""Split each input PDF into a separate file for each requested page group."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

from frpdf.core.document import PdfHistoryError, PdfReadOnlyError
from frpdf.core.page_ranges import parse_page_ranges
from frpdf.core.tools.models import Progress, Spec, ToolError, ToolResult, check_cancelled
from frpdf.core.tools.pdf import build_selection, open_tool_pdf, unique_pdf_stem, write_tool_pdf


@dataclass(frozen=True, slots=True, kw_only=True)
class SplitSpec(Spec):
    """Split files using one chosen grouping mode into a new directory."""

    pages_per_file: int | None = None
    ranges: str | None = None
    by_bookmarks: bool = False
    each_page: bool = False
    passwords: tuple[str | None, ...] = field(default=(), repr=False)


def _page_groups(spec: SplitSpec, source: pymupdf.Document) -> tuple[range, ...]:
    count = source.page_count
    if spec.ranges is not None:
        groups = []
        for token in spec.ranges.split(","):
            selected = parse_page_ranges(token, count)
            groups.append(range(selected[0], selected[-1] + 1))
        if len(set(groups)) != len(groups):
            raise ValueError("拆分范围不能重复")
        return tuple(groups)
    if spec.by_bookmarks:
        starts = {
            page - 1
            for level, _, page, details in source.get_toc(simple=False)
            if level == 1 and 1 <= page <= count and details.get("kind") == pymupdf.LINK_GOTO
        }
        if not starts:
            raise ValueError("未找到跳转到本文件页面的一级书签")
        boundaries = sorted(starts | {0, count})
        return tuple(
            range(start, end) for start, end in zip(boundaries, boundaries[1:], strict=False)
        )
    step = 1 if spec.each_page else spec.pages_per_file
    if type(step) is not int or step <= 0:
        raise ValueError("每份文件的页数必须是正整数")
    return tuple(range(start, min(start + step, count)) for start in range(0, count, step))


def run(spec: SplitSpec, progress: Progress) -> ToolResult:
    """Write all split files to the staged directory for atomic publication."""
    modes = (
        spec.pages_per_file is not None,
        spec.ranges is not None,
        spec.by_bookmarks,
        spec.each_page,
    )
    if sum(modes) != 1:
        raise ToolError("请选择一种拆分方式")
    count = len(spec.inputs)
    if not count:
        raise ToolError("请选择要拆分的 PDF")
    passwords = spec.passwords or (None,) * count
    if len(passwords) != count:
        raise ToolError("密码必须与输入文件一一对应")

    check_cancelled(progress)
    spec.output.mkdir()
    outputs: list[Path] = []
    stems: set[str] = set()
    for index, (path, password) in enumerate(zip(spec.inputs, passwords, strict=True)):
        check_cancelled(progress)
        stem = unique_pdf_stem(path, stems)
        try:
            with open_tool_pdf(path, password) as document:
                groups = _page_groups(spec, document._pdf)
                for part, pages in enumerate(groups):
                    check_cancelled(progress)
                    progress.update(
                        100 * index + 100 * part // len(groups),
                        100 * count,
                        f"正在拆分 {path.name}（{part + 1}/{len(groups)}）",
                    )
                    output = spec.output / f"{stem}_{pages.start + 1}-{pages.stop}.pdf"
                    with build_selection(document, pages) as pdf:
                        write_tool_pdf(pdf, output, progress)
                    outputs.append(output)
        except (PdfReadOnlyError, PdfHistoryError, ValueError) as error:
            raise ToolError(f"{path.name}：{error}") from error
    progress.update(100 * count, 100 * count, "拆分完成")
    return ToolResult(tuple(outputs))
