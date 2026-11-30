"""Convert PDF pages with the bundled pdf2docx backend."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

import pymupdf

from frpdf.core.document import PdfDocument, PdfOpenError
from frpdf.core.page_ranges import parse_page_ranges
from frpdf.core.tools.models import (
    Progress,
    Spec,
    ToolCancelled,
    ToolError,
    ToolResult,
    check_cancelled,
)
from frpdf.core.tools.pdf import ensure_text_copy_allowed, unique_pdf_stem

_VENDOR_LOGGER = logging.getLogger("frpdf.vendor.pdf2docx.converter")
_VENDOR_PAGE = re.compile(r"\((\d+)/(\d+)\) Page (\d+)")
_WORD_TEXT = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t"


@dataclass(frozen=True, slots=True, kw_only=True)
class WordSpec(Spec):
    """Export one DOCX per source, with optional selected pages and passwords."""

    page_ranges: tuple[str | None, ...] = ()
    passwords: tuple[str | None, ...] = field(default=(), repr=False)


def _report(
    progress: Progress, source: Path, index: int, count: int, percent: int, message: str
) -> None:
    check_cancelled(progress)
    progress.update(100 * index + percent, 100 * count, f"{source.name}：{message}")


class _ConversionProgress(logging.Handler):
    """Translate the converter's phase and page messages into worker progress."""

    def __init__(self, report: Callable[[int, str], None], progress: Progress) -> None:
        super().__init__(logging.INFO)
        self.report = report
        self.progress = progress
        self.writing = False

    def emit(self, record: logging.LogRecord) -> None:
        check_cancelled(self.progress)
        text = record.getMessage()
        if "[2/4]" in text:
            self.report(20, "正在分析文档版面")
        elif "[3/4]" in text:
            self.report(30, "正在解析页面")
        elif "[4/4]" in text:
            self.writing = True
            self.report(75, "正在生成 Word 页面")
        elif match := _VENDOR_PAGE.fullmatch(text):
            current, count, page = map(int, match.groups())
            if self.writing:
                self.report(75 + 24 * (current - 1) // count, f"正在写入 PDF 第 {page} 页")
            else:
                self.report(30 + 45 * (current - 1) // count, f"正在解析 PDF 第 {page} 页")


def _has_visible_text(page: pymupdf.Page) -> bool:
    for span in page.get_texttrace():
        # MuPDF reports text rendering mode 3 for the invisible OCR layer.
        if span["type"] == 3 or span["opacity"] <= 0:
            continue
        for code, *_ in span["chars"]:
            if 0 < code <= 0x10FFFF and code != 0xFFFD:
                char = chr(code)
                if char.isprintable() and not char.isspace():
                    return True
    return False


def _select_pages(
    data: bytes, source: Path, password: str | None, selection: str | None
) -> tuple[int, ...]:
    with PdfDocument.from_bytes(data, password, path=source) as document:
        ensure_text_copy_allowed(document)
        return (
            tuple(range(document.page_count))
            if selection is None
            else parse_page_ranges(selection, document.page_count)
        )


def _preflight(
    pdf: pymupdf.Document, chosen: tuple[int, ...], report: Callable[[int, str], None]
) -> str | None:
    without_text = []
    for current, index in enumerate(chosen):
        report(20 * current // len(chosen), f"正在检查 PDF 第 {index + 1} 页的文字层")
        if not _has_visible_text(pdf[index]):
            without_text.append(index + 1)
    if len(without_text) == len(chosen):
        raise ToolError("所选页面没有可转换的可见文字。扫描件暂不支持 OCR")
    if not without_text:
        return None
    pages = "、".join(str(page) for page in without_text[:12])
    extra = f"等 {len(without_text)} 页" if len(without_text) > 12 else "页"
    warning = f"第 {pages} {extra}没有可转换的可见文字，可能是扫描页。扫描页文字无法识别"
    report(20, warning)
    return warning


def _convert(
    data: bytes,
    source: Path,
    password: str | None,
    chosen: tuple[int, ...],
    output: Path,
    report: Callable[[int, str], None],
    progress: Progress,
) -> str | None:
    from frpdf.vendor.pdf2docx import Converter
    from frpdf.vendor.pdf2docx.common.opencv import OpenCVUnavailableError

    handler = _ConversionProgress(report, progress)
    level, propagate = _VENDOR_LOGGER.level, _VENDOR_LOGGER.propagate
    _VENDOR_LOGGER.setLevel(logging.INFO)
    _VENDOR_LOGGER.propagate = False
    _VENDOR_LOGGER.addHandler(handler)
    try:
        with closing(Converter(pdf_file=str(source), password=password, stream=data)) as converter:
            # MuPDF measures text with page rotation suspended temporarily. The
            # converter's detached document can do this without an editor journal.
            pdf = converter.fitz_doc
            if pdf.needs_pass and not pdf.authenticate(password or ""):
                raise ToolError("PDF 密码不正确")
            warning = _preflight(pdf, chosen, report)
            converter.convert(
                str(output),
                pages=list(chosen),
                ignore_page_error=False,
                multi_processing=False,
                raw_exceptions=True,
            )
            if tuple(page.id for page in converter.pages if page.finalized) != chosen:
                raise ToolError("转换器未生成全部选择的页面")
    except OpenCVUnavailableError as error:
        raise ToolError(str(error)) from error
    finally:
        _VENDOR_LOGGER.removeHandler(handler)
        _VENDOR_LOGGER.setLevel(level)
        _VENDOR_LOGGER.propagate = propagate
        handler.close()

    check_cancelled(progress)
    with ZipFile(output) as document:
        name = "word/document.xml"
        if name not in document.namelist() or document.testzip() is not None:
            raise ToolError("生成的 Word 文档未通过完整性检查")
        body = ElementTree.fromstring(document.read(name))
        if not any((node.text or "").strip() for node in body.iter(_WORD_TEXT)):
            raise ToolError("转换结果没有可编辑文字，当前版式无法可靠转换为 Word")
    return warning


def run(spec: WordSpec, progress: Progress) -> ToolResult:
    """Write verified DOCX files to the tool worker's staged output."""
    count = len(spec.inputs)
    if not count:
        raise ToolError("请选择要转换的 PDF")
    ranges = spec.page_ranges or (None,) * count
    passwords = spec.passwords or (None,) * count
    if len(ranges) != count or len(passwords) != count:
        raise ToolError("页码范围和密码必须与输入文件一一对应")
    if count == 1 and spec.output.suffix.lower() != ".docx":
        raise ToolError("输出文件应使用 .docx 扩展名")

    check_cancelled(progress)
    if count > 1:
        spec.output.mkdir()
    stems: set[str] = set()
    messages: list[str] = []
    outputs: list[Path] = []
    for index, (source, selection, password) in enumerate(
        zip(spec.inputs, ranges, passwords, strict=True)
    ):
        report = partial(_report, progress, source, index, count)
        report(0, "正在读取 PDF")
        output = (
            spec.output if count == 1 else spec.output / f"{unique_pdf_stem(source, stems)}.docx"
        )
        try:
            data = source.read_bytes()
            chosen = _select_pages(data, source, password, selection)
            warning = _convert(data, source, password, chosen, output, report, progress)
        except ToolCancelled:
            raise
        except (PdfOpenError, ToolError, BadZipFile, OSError, ValueError, ImportError) as error:
            raise ToolError(f"{source.name}：{error}") from error
        except Exception as error:
            raise ToolError(f"{source.name}：Word 转换失败（{error}）") from error
        if warning is not None:
            messages.append(f"{source.name}：{warning}")
        report(100, "Word 转换完成")
        outputs.append(output)
    check_cancelled(progress)
    return ToolResult(tuple(outputs), tuple(messages))
