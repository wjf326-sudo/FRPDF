"""Shrink PDFs with explicit image and document cleanup options."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

from frpdf.core.document import _copy_pdf_graph
from frpdf.core.export import (
    SaveOptions,
    _crypto_signature,
    _FontSubsetError,
    _verify_output,
    _write_candidate,
)
from frpdf.core.tools.models import (
    Progress,
    Spec,
    ToolCancelled,
    ToolError,
    ToolResult,
    check_cancelled,
)
from frpdf.core.tools.pdf import open_tool_pdf, unique_pdf_stem

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True, kw_only=True)
class CompressSpec(Spec):
    """Compress each source with a preset or explicit image options."""

    preset: str = "recommended"
    dpi_threshold: int | None = None
    dpi_target: int | None = None
    quality: int | None = None
    scrub_metadata: bool = False
    scrub_thumbnails: bool = False
    scrub_attachments: bool = False
    scrub_javascript: bool = False
    grayscale: bool = False
    passwords: tuple[str | None, ...] = field(default=(), repr=False)


def _image_settings(spec: CompressSpec) -> tuple[int, int, int] | None:
    presets = {"lossless": None, "recommended": (150, 150, 75), "strong": (100, 96, 60)}
    threshold, target, quality = spec.dpi_threshold, spec.dpi_target, spec.quality
    if spec.preset in presets:
        if any(value is not None for value in (threshold, target, quality)):
            raise ToolError("请在自定义压缩模式中指定 DPI 和质量")
        return presets[spec.preset]
    if spec.preset != "custom":
        raise ToolError("未知的压缩预设")
    if (
        type(threshold) is not int
        or type(target) is not int
        or not 0 < target <= threshold
        or type(quality) is not int
        or not 1 <= quality <= 100
    ):
        raise ToolError("自定义压缩需要正整数 DPI、目标 DPI 不超过阈值，质量为 1 到 100")
    return threshold, target, quality


def _rewrite_images(pdf: pymupdf.Document, settings: tuple[int, int, int], gray: bool) -> None:
    threshold, target, quality = settings
    # MuPDF accepts equality; PyMuPDF's high-level argument check rejects it.
    # Bicubic resizing reaches the target without rounding to a power-of-two ratio.
    native = pymupdf.mupdf
    options = native.PdfImageRewriterOptions()
    for category in ("color_lossy", "color_lossless", "gray_lossy", "gray_lossless", "bitonal"):
        prefix = f"{category}_image_"
        method = native.FZ_RECOMPRESS_FAX if category == "bitonal" else native.FZ_RECOMPRESS_JPEG
        setattr(options, prefix + "recompress_method", method)
        setattr(options, prefix + "subsample_method", native.FZ_SUBSAMPLE_BICUBIC)
        setattr(options, prefix + "subsample_threshold", threshold)
        setattr(options, prefix + "subsample_to", target)
        setattr(options, prefix + "recompress_quality", str(quality))
    pdf.rewrite_images(options=options, set_to_gray=gray)


def _blank_javascript(pdf: pymupdf.Document, progress: Progress) -> None:
    # Traverse direct actions as well as actions stored at their own xrefs.
    native = pymupdf.mupdf.pdf_document_from_fz_document(pdf.this)
    names = native.pdf_trailer().pdf_dict_gets("Root").pdf_dict_gets("Names")
    if names.pdf_is_dict():
        names.pdf_dict_dels("JavaScript")
    for xref in range(1, pdf.xref_length()):
        check_cancelled(progress)
        pending = [native.pdf_load_object(xref)]
        while pending:
            item = pending.pop()
            if item.pdf_is_indirect():
                continue
            if item.pdf_is_dict():
                action = item.pdf_dict_gets("S")
                if action.pdf_is_name() and action.pdf_to_name() == "JavaScript":
                    item.pdf_dict_puts("JS", item.pdf_new_text_string(""))
                pending.extend(item.pdf_dict_get_val(index) for index in range(item.pdf_dict_len()))
            elif item.pdf_is_array():
                pending.extend(item.pdf_array_get(index) for index in range(item.pdf_array_len()))


def _scrub(pdf: pymupdf.Document, spec: CompressSpec, progress: Progress) -> None:
    if spec.scrub_metadata or spec.scrub_thumbnails or spec.scrub_attachments:
        if spec.scrub_metadata:
            pdf.xref_set_key(-1, "Info", "null")
        pdf.scrub(
            attached_files=spec.scrub_attachments,
            clean_pages=False,
            embedded_files=spec.scrub_attachments,
            hidden_text=False,
            javascript=False,
            metadata=False,
            redactions=False,
            remove_links=False,
            reset_fields=False,
            reset_responses=False,
            thumbnails=spec.scrub_thumbnails,
            xml_metadata=spec.scrub_metadata,
        )
    if spec.scrub_javascript:
        _blank_javascript(pdf, progress)
    pdf.init_doc()


def _write_smaller(
    pdf: pymupdf.Document,
    output: Path,
    password: str | None,
    original_size: int,
    progress: Progress,
) -> int:
    options = SaveOptions()
    crypto = _crypto_signature(pdf) if password is not None else None
    check_cancelled(progress)
    try:
        expected, _ = _write_candidate(pdf, output, options, password, subset=True, garbage=4)
        check_cancelled(progress)
        size = output.stat().st_size
        if size < original_size:
            _verify_output(output, expected, crypto, password, pdf)
    except _FontSubsetError as error:
        logger.warning("%s，压缩时保留原嵌入字体", error)
        check_cancelled(progress)
        expected, _ = _write_candidate(pdf, output, options, password, subset=False, garbage=4)
        check_cancelled(progress)
        size = output.stat().st_size
        if size < original_size:
            _verify_output(output, expected, crypto, password, pdf)
    check_cancelled(progress)
    if size >= original_size:
        output.unlink()
    return size


def run(spec: CompressSpec, progress: Progress) -> ToolResult:
    """Stage validated compressed PDFs only when the candidate is smaller."""
    settings = _image_settings(spec)
    count = len(spec.inputs)
    if not count:
        raise ToolError("请选择要压缩的 PDF")
    passwords = spec.passwords or (None,) * count
    if len(passwords) != count:
        raise ToolError("密码必须与输入文件一一对应")

    check_cancelled(progress)
    if count > 1:
        spec.output.mkdir()
    outputs: list[Path] = []
    messages: list[str] = []
    stems: set[str] = set()
    for index, (source, password) in enumerate(zip(spec.inputs, passwords, strict=True)):
        check_cancelled(progress)
        output = (
            spec.output
            if count == 1
            else spec.output / f"{unique_pdf_stem(source, stems)}_compressed.pdf"
        )
        try:
            progress.update(index, count, f"正在打开 {source.name}")
            original_size = source.stat().st_size
            with open_tool_pdf(source, password) as document:
                if document.is_read_only:
                    raise ToolError("原 PDF 的权限禁止压缩")
                keep_password = document._opening_password if document.is_encrypted else None
                if document.is_encrypted and keep_password is None:
                    raise ToolError("没有可用于保留原 PDF 加密的打开凭据")
                with _copy_pdf_graph(document._pdf) as pdf:
                    if settings is not None:
                        progress.update(index, count, f"正在压缩图像 {source.name}")
                        check_cancelled(progress)
                        _rewrite_images(pdf, settings, spec.grayscale)
                    elif spec.grayscale:
                        pdf.recolor(1)
                    check_cancelled(progress)
                    _scrub(pdf, spec, progress)
                    progress.update(index, count, f"正在保存压缩文件 {source.name}")
                    new_size = _write_smaller(pdf, output, keep_password, original_size, progress)
        except ToolCancelled:
            raise
        except (OSError, RuntimeError, ValueError) as error:
            raise ToolError(f"{source.name}：{error}") from error
        status = "未缩小，保留原文件" if new_size >= original_size else "已生成压缩文件"
        messages.append(f"{source.name}：{original_size:,} 字节 → {new_size:,} 字节，{status}")
        if new_size < original_size:
            outputs.append(output)
    if count > 1 and not outputs:
        spec.output.rmdir()
    check_cancelled(progress)
    progress.update(count, count, "压缩完成")
    return ToolResult(tuple(outputs), tuple(messages))
