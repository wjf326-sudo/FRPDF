"""Merge selected pages and remap their bookmarks into the new PDF."""

from __future__ import annotations

from dataclasses import dataclass, field

import pymupdf

from frpdf.core.document import PdfHistoryError, PdfReadOnlyError
from frpdf.core.page_ranges import parse_page_ranges
from frpdf.core.pages import _copy_allowed, _copy_pages, _Label, _read_labels, _write_labels
from frpdf.core.tools.bookmarks import Bookmark, mapped_bookmarks, set_bookmarks
from frpdf.core.tools.models import Progress, Spec, ToolError, ToolResult, check_cancelled
from frpdf.core.tools.pdf import open_tool_pdf, write_tool_pdf


@dataclass(frozen=True, slots=True, kw_only=True)
class MergeSpec(Spec):
    """Request a merge in input order with optional page ranges and passwords per input."""

    page_ranges: tuple[str | None, ...] = ()
    passwords: tuple[str | None, ...] = field(default=(), repr=False)
    file_bookmarks: bool = False


def run(spec: MergeSpec, progress: Progress) -> ToolResult:
    """Build a new merged PDF and preserve the destination pages of supported bookmarks."""
    if len(spec.inputs) < 2:
        raise ToolError("请至少选择两份要合并的 PDF")
    return combine_selected(spec, progress, operation="合并")


def combine_selected(spec: MergeSpec, progress: Progress, *, operation: str) -> ToolResult:
    """Copy selected pages of one or more PDFs into a single staged result."""
    total = len(spec.inputs)
    if not total:
        raise ToolError("请选择源 PDF")
    ranges = spec.page_ranges or (None,) * total
    passwords = spec.passwords or (None,) * total
    if len(ranges) != total or len(passwords) != total:
        raise ToolError("页码范围和密码必须与输入文件一一对应")

    bookmarks: list[Bookmark] = []
    labels: list[_Label] = []
    has_labels = False
    with pymupdf.open() as output:
        destination = pymupdf.mupdf.pdf_document_from_fz_document(output.this)
        for index, (path, selection, password) in enumerate(
            zip(spec.inputs, ranges, passwords, strict=True)
        ):
            check_cancelled(progress)
            progress.update(index, total, f"正在{operation} {path.name}")
            try:
                with open_tool_pdf(path, password) as document:
                    _copy_allowed(document)
                    source = document._pdf
                    chosen = (
                        tuple(range(source.page_count))
                        if selection is None
                        else parse_page_ranges(selection, source.page_count)
                    )
                    offset = output.page_count
                    _copy_pages(output, source, list(chosen), offset)
                    original = pymupdf.mupdf.pdf_document_from_fz_document(source.this)
                    destination.m_internal.version = max(
                        destination.pdf_version(), original.pdf_version()
                    )
                    bookmarks.extend(
                        mapped_bookmarks(
                            source,
                            output,
                            chosen,
                            offset,
                            path.stem if spec.file_bookmarks else None,
                        )
                    )
                    source_labels = _read_labels(source)
                    has_labels = has_labels or source_labels is not None
                    labels.extend(
                        _Label("", "D", offset + number + 1)
                        if source_labels is None
                        else source_labels[page]
                        for number, page in enumerate(chosen)
                    )
            except (PdfReadOnlyError, PdfHistoryError, ValueError) as error:
                raise ToolError(f"{path.name}：{error}") from error
        if has_labels:
            _write_labels(output, labels)
        set_bookmarks(output, bookmarks)
        check_cancelled(progress)
        progress.update(total, total, f"正在保存{operation}后的 PDF")
        write_tool_pdf(output, spec.output, progress)
    return ToolResult((spec.output,))
