"""Publish durable PDF saves without serializing or mutating the working journal."""

from __future__ import annotations

import logging
import os
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from tempfile import TemporaryDirectory

import pymupdf

from frpdf.core.document import PdfDocument, PdfHistoryError, PdfReadOnlyError, _copy_pdf_graph
from frpdf.core.fonts import has_protected_embedded_font
from frpdf.core.snapshots import document_signature, write_checkpoint

logger = logging.getLogger(__name__)


class PdfSaveError(RuntimeError):
    """A PDF could not be safely written and published."""


class PdfSaveBusyError(PdfSaveError):
    """A PDF could not replace the existing target file."""


class _FontSubsetError(PdfSaveError):
    """Font rewriting failed or changed the content visible after reopening."""


class EncryptionChoice(Enum):
    """How to handle an already encrypted source when writing its copy."""

    KEEP = "keep"
    REMOVE = "remove"


@dataclass(frozen=True, slots=True)
class SaveOptions:
    """Options for a complete, nonincremental save or export."""

    compress_images: bool = False
    clear_metadata: bool = False
    encryption: EncryptionChoice | None = None


_CRYPTO_FIELDS = (
    "Filter",
    "SubFilter",
    "V",
    "R",
    "Length",
    "P",
    "EncryptMetadata",
    "StmF",
    "StrF",
    "EFF",
    "CF",
    "O",
    "U",
    "OE",
    "UE",
    "Perms",
)


def _crypto_signature(pdf: pymupdf.Document) -> tuple[tuple[str, str], ...]:
    return (
        pdf.xref_get_key(-1, "ID"),
        *(pdf.xref_get_key(-1, f"Encrypt/{key}") for key in _CRYPTO_FIELDS),
    )


def _attach_original_encryption(copy: pymupdf.Document, password: str) -> None:
    mu = pymupdf.mupdf
    raw = mu.pdf_document_from_fz_document(copy.this)
    trailer = raw.pdf_trailer()
    encrypt = trailer.pdf_dict_gets("Encrypt")
    identity = trailer.pdf_dict_gets("ID")
    # The copied objects are already decoded. Attach the original password handler
    # to the detached document so it can encrypt those objects during full writing.
    crypt = mu.ll_pdf_new_crypt(encrypt.m_internal, identity.m_internal)
    if crypt is None:
        raise PdfSaveError("无法在副本中保留原 PDF 加密")
    raw.m_internal.crypt = crypt
    if not raw.pdf_authenticate_password(password):
        raise PdfSaveError("无法验证原 PDF 的加密密码，文件未写入")
    copy.init_doc()


def _verify_output(
    path: Path,
    expected: tuple[object, ...],
    crypto: tuple[tuple[str, str], ...] | None,
    password: str | None,
    compare_pages_with: pymupdf.Document | None,
) -> None:
    with pymupdf.open(path) as reopened:
        if not reopened.is_pdf or reopened.is_repaired:
            raise PdfSaveError("保存的 PDF 无法完整重新打开")
        has_encryption = reopened.xref_get_key(-1, "Encrypt")[0] != "null"
        if has_encryption != (crypto is not None):
            raise PdfSaveError("保存结果的加密状态与所选选项不一致")
        if crypto is not None:
            if password is None or not reopened.authenticate(password):
                raise PdfSaveError("保存结果无法用原密码打开")
            if _crypto_signature(reopened) != crypto:
                raise PdfSaveError("保存结果的原密码保护或权限发生变化")
        if document_signature(reopened) != expected:
            raise PdfSaveError("保存结果的页面结构或文档信息与导出副本不一致")
        if compare_pages_with is not None:
            _verify_page_rendering(compare_pages_with, reopened)


def _verify_page_rendering(
    original: pymupdf.Document,
    reopened: pymupdf.Document,
    *,
    source_pages: Sequence[int] | None = None,
) -> None:
    indexes = range(original.page_count) if source_pages is None else source_pages
    for output_index, source_index in enumerate(indexes):
        source = original[source_index]
        before = source.get_displaylist()
        after = reopened[output_index].get_displaylist()
        scale = min(1.5, 2048 / max(source.rect.width, source.rect.height, 1))
        matrix = pymupdf.Matrix(scale, scale)
        source_image = before.get_pixmap(matrix=matrix)
        saved_image = after.get_pixmap(matrix=matrix)
        original_text = pymupdf.TextPage(before.get_textpage(pymupdf.TEXTFLAGS_TEXT)).extractText()
        saved_text = pymupdf.TextPage(after.get_textpage(pymupdf.TEXTFLAGS_TEXT)).extractText()
        if source_image.samples_mv != saved_image.samples_mv or original_text != saved_text:
            raise _FontSubsetError(f"重开 PDF 后第 {source_index + 1} 页的显示或文字发生变化")


def _subset_fonts(pdf: pymupdf.Document) -> bool:
    if has_protected_embedded_font(pdf):
        raise _FontSubsetError("现有字体的嵌入许可不允许子集化")
    try:
        return bool(pdf.subset_fonts(fallback=True))
    except (RuntimeError, ValueError, pymupdf.mupdf.FzErrorBase) as exc:
        raise _FontSubsetError("无法安全缩减嵌入字体") from exc


def _write_candidate(
    original: pymupdf.Document,
    pending: Path,
    options: SaveOptions,
    password: str | None,
    *,
    subset: bool,
    garbage: int = 3,
) -> tuple[tuple[object, ...], bool]:
    with _copy_pdf_graph(original) as copy:
        if password is not None:
            _attach_original_encryption(copy, password)
        elif options.encryption is EncryptionChoice.REMOVE:
            copy.xref_set_key(-1, "Encrypt", "null")
            copy.init_doc()
        if document_signature(copy, include_encryption=False) != document_signature(
            original, include_encryption=False
        ):
            raise PdfSaveError("整文档副本的页面结构或文档信息不一致")

        changed_fonts = subset and _subset_fonts(copy)
        if options.clear_metadata:
            copy.xref_set_key(-1, "Info", "null")
            copy.del_xml_metadata()
        copy.init_doc()
        expected = document_signature(copy)
        write_checkpoint(
            copy,
            pending,
            compress_images=options.compress_images,
            keep_encryption=password is not None,
            garbage=garbage,
        )
    return expected, changed_fonts


def _publish(document: PdfDocument, target: Path, options: SaveOptions) -> None:
    try:
        document._check_edit_access("保存 PDF")
    except (PdfHistoryError, PdfReadOnlyError) as exc:
        raise PdfSaveError(str(exc)) from exc
    if options.encryption is not None and not isinstance(options.encryption, EncryptionChoice):
        raise PdfSaveError("无效的加密选项，请选择保留或移除原 PDF 的密码保护")
    if document.is_encrypted and options.encryption is None:
        raise PdfSaveError("请先选择保留或移除原 PDF 的密码保护")
    original = document._pdf
    keep = document.is_encrypted and options.encryption is EncryptionChoice.KEEP
    password = document._opening_password if keep else None
    if keep and password is None:
        raise PdfSaveError("没有可用于保留原 PDF 加密的打开凭据")
    crypto = _crypto_signature(original) if keep else None

    try:
        with TemporaryDirectory(
            prefix="frpdf-save-", dir=target.parent, ignore_cleanup_errors=True
        ) as folder:
            pending = Path(folder) / "pending.pdf"
            try:
                expected, changed_fonts = _write_candidate(
                    original, pending, options, password, subset=True
                )
                _verify_output(
                    pending, expected, crypto, password, original if changed_fonts else None
                )
            except _FontSubsetError as error:
                logger.warning("%s，改用原嵌入字体保存", error)
                expected, _ = _write_candidate(original, pending, options, password, subset=False)
                _verify_output(pending, expected, crypto, password, original)
            try:
                os.replace(pending, target)
            except PermissionError as exc:
                raise PdfSaveBusyError(
                    "无法替换目标文件，请关闭占用它的程序并确认目标可写"
                ) from exc
    except PdfSaveError:
        raise
    except (OSError, RuntimeError, ValueError, pymupdf.mupdf.FzErrorBase) as exc:
        raise PdfSaveError("无法完整写入并核验 PDF，原文件未更改") from exc


def save_document(
    document: PdfDocument, path: Path | str | None = None, options: SaveOptions = SaveOptions()
) -> Path:
    """Atomically save the current revision, then adopt the path and the save checkpoint."""
    destination = path if path is not None else document.path
    if destination is None:
        raise PdfSaveError("请指定保存文件名")
    target = Path(os.path.abspath(destination))
    _publish(document, target, options)
    document.path = target
    document.mark_saved()
    return target


def export_pdf(
    document: PdfDocument, path: Path | str, options: SaveOptions = SaveOptions()
) -> Path:
    """Atomically write a distinct PDF copy while retaining the editor's history state."""
    target = Path(os.path.abspath(path))
    source = document.path
    try:
        if source is not None and (
            target.resolve() == source.resolve()
            or (target.is_file() and source.is_file() and target.samefile(source))
        ):
            raise PdfSaveError("导出副本不能覆盖当前 PDF，请使用保存")
    except OSError as exc:
        raise PdfSaveError("无法核验导出路径是否指向当前 PDF") from exc
    _publish(document, target, options)
    return target
