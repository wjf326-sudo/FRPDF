"""Copy selected pages without modifying the source PDFs."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from frpdf.core.document import PdfHistoryError, PdfReadOnlyError
from frpdf.core.page_ranges import parse_page_ranges
from frpdf.core.tools.merge import MergeSpec, combine_selected
from frpdf.core.tools.models import Progress, Spec, ToolError, ToolResult, check_cancelled
from frpdf.core.tools.pdf import build_selection, open_tool_pdf, unique_pdf_stem, write_tool_pdf


@dataclass(frozen=True, slots=True, kw_only=True)
class ExtractSpec(Spec):
    """Select pages by input and choose one PDF or a folder of single-page PDFs."""

    page_ranges: tuple[str | None, ...] = ()
    passwords: tuple[str | None, ...] = field(default=(), repr=False)
    each_page: bool = False


def run(spec: ExtractSpec, progress: Progress) -> ToolResult:
    """Extract selected pages in input and document order, preserving the sources."""
    if not spec.each_page:
        return combine_selected(
            MergeSpec(
                inputs=spec.inputs,
                output=spec.output,
                overwrite=spec.overwrite,
                page_ranges=spec.page_ranges,
                passwords=spec.passwords,
            ),
            progress,
            operation="提取",
        )

    count = len(spec.inputs)
    if not count:
        raise ToolError("请选择源 PDF")
    ranges = spec.page_ranges or (None,) * count
    passwords = spec.passwords or (None,) * count
    if len(ranges) != count or len(passwords) != count:
        raise ToolError("页码范围和密码必须与输入文件一一对应")

    check_cancelled(progress)
    spec.output.mkdir()
    outputs: list[Path] = []
    stems: set[str] = set()
    for index, (path, selection, password) in enumerate(
        zip(spec.inputs, ranges, passwords, strict=True)
    ):
        check_cancelled(progress)
        stem = unique_pdf_stem(path, stems)
        try:
            with open_tool_pdf(path, password) as document:
                chosen = (
                    range(document.page_count)
                    if selection is None
                    else parse_page_ranges(selection, document.page_count)
                )
                for part, page in enumerate(chosen):
                    check_cancelled(progress)
                    progress.update(
                        100 * index + 100 * part // len(chosen),
                        100 * count,
                        f"正在提取 {path.name} 第 {page + 1} 页",
                    )
                    output = spec.output / f"{stem}_{page + 1}-{page + 1}.pdf"
                    with build_selection(document, (page,)) as pdf:
                        write_tool_pdf(pdf, output, progress)
                    outputs.append(output)
        except (PdfReadOnlyError, PdfHistoryError, ValueError) as error:
            raise ToolError(f"{path.name}：{error}") from error
    progress.update(100 * count, 100 * count, "提取完成")
    return ToolResult(tuple(outputs))
