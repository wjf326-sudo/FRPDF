"""Read and write PDFs in tools without importing the desktop application."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pymupdf

from frpdf.core.document import PdfDocument, PdfOpenError
from frpdf.core.export import SaveOptions, _FontSubsetError, _verify_output, _write_candidate
from frpdf.core.pages import _copy_allowed, _copy_pages, _read_labels, _selection, _write_labels
from frpdf.core.tools.bookmarks import mapped_bookmarks, set_bookmarks
from frpdf.core.tools.models import Progress, ToolError, check_cancelled

logger = logging.getLogger(__name__)


def open_tool_pdf(path: Path, password: str | None = None) -> PdfDocument:
    """Open a local PDF with a filename in any password or read error."""
    try:
        return PdfDocument.open(path, password)
    except PdfOpenError as error:
        raise ToolError(f"{path.name}：{error}") from error


def ensure_text_copy_allowed(document: PdfDocument) -> None:
    """Respect the PDF's original text-copy permissions during conversion."""
    if document.is_encrypted:
        kind, permissions = document._pdf.xref_get_key(-1, "Encrypt/P")
        if kind != "int" or not (int(permissions) & pymupdf.PDF_PERM_COPY):
            raise ToolError("原 PDF 的权限禁止复制内容")


@contextmanager
def build_selection(document: PdfDocument, indexes: Iterable[int]) -> Iterator[pymupdf.Document]:
    """Build a detached PDF with the chosen pages and their local navigation."""
    selected = _selection(document, indexes)
    if not selected:
        raise ToolError("请选择至少一页")
    _copy_allowed(document)
    source = document._pdf
    with pymupdf.open() as output:
        _copy_pages(output, source, selected)
        native = pymupdf.mupdf.pdf_document_from_fz_document
        destination = native(output.this)
        destination.m_internal.version = max(
            destination.pdf_version(), native(source.this).pdf_version()
        )
        if (labels := _read_labels(source)) is not None:
            _write_labels(output, [labels[index] for index in selected])
        set_bookmarks(output, mapped_bookmarks(source, output, tuple(selected), 0))
        yield output


def unique_pdf_stem(path: Path, used: set[str]) -> str:
    """Allocate a source stem unique within a batch, including on Windows."""
    stem = path.stem
    candidate = stem
    suffix = 2
    while candidate.casefold() in used:
        candidate = f"{stem}_{suffix}"
        suffix += 1
    used.add(candidate.casefold())
    return candidate


def write_tool_pdf(pdf: pymupdf.Document, path: Path, progress: Progress) -> None:
    """Write a staged PDF using the editor's verified font-subsetting fallback."""
    check_cancelled(progress)
    options = SaveOptions()
    try:
        signature, changed_fonts = _write_candidate(pdf, path, options, None, subset=True)
        check_cancelled(progress)
        _verify_output(path, signature, None, None, pdf if changed_fonts else None)
    except _FontSubsetError as error:
        logger.warning("%s，保留原嵌入字体", error)
        check_cancelled(progress)
        signature, _ = _write_candidate(pdf, path, options, None, subset=False)
        _verify_output(path, signature, None, None, pdf)
    check_cancelled(progress)
