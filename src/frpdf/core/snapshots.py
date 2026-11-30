"""Whole-document, nonincremental checkpoints for page-tree transactions."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import pymupdf


class PdfSnapshotError(RuntimeError):
    """A whole-document checkpoint failed integrity validation."""


def document_signature(
    pdf: pymupdf.Document, *, include_encryption: bool = True
) -> tuple[object, ...]:
    """Record logical page and catalog state independently of physical object numbers."""
    pages = tuple((tuple(page.mediabox), tuple(page.cropbox), page.rotation) for page in pdf)
    metadata = {key: value for key, value in pdf.metadata.items() if key != "format"}
    if not include_encryption:
        metadata.pop("encryption", None)
    bookmarks = [
        (level, title, page, {key: value for key, value in detail.items() if key != "xref"})
        for level, title, page, detail in pdf.get_toc(simple=False)
    ]
    attachments = []
    for name in pdf.embfile_names():
        info = pdf.embfile_info(name)
        logical_info = {key: value for key, value in info.items() if key not in {"length", "size"}}
        attachments.append((name, logical_info, sha256(pdf.embfile_get(name)).digest()))
    return (
        pages,
        metadata,
        pdf.get_xml_metadata(),
        bookmarks,
        pdf.get_page_labels(),
        attachments,
        pdf.xref_get_key(pdf.pdf_catalog(), "PageMode"),
    )


def write_checkpoint(
    pdf: pymupdf.Document,
    path: Path,
    *,
    compress_images: bool = False,
    keep_encryption: bool = True,
    garbage: int = 3,
) -> None:
    """Write a disposable document in full without normalizing its catalog options."""
    mu = pymupdf.mupdf
    options = mu.PdfWriteOptions()
    options.do_garbage = garbage
    options.do_compress = 1
    options.do_compress_images = int(compress_images)
    options.do_use_objstms = 1
    options.do_encrypt = mu.PDF_ENCRYPT_KEEP if keep_encryption else mu.PDF_ENCRYPT_NONE
    options.do_preserve_metadata = 1
    options.dont_regenerate_id = 1
    mu.pdf_save_document(mu.pdf_document_from_fz_document(pdf.this), str(path), options)


def _open_checkpoint(data: bytes) -> pymupdf.Document:
    pdf = pymupdf.open(stream=data, filetype="pdf")
    if not pdf.is_pdf or pdf.is_repaired or pdf.page_count == 0:
        pdf.close()
        raise PdfSnapshotError("整文档快照无法完整打开")
    return pdf


def verify_checkpoint(path: Path, expected: tuple[object, ...]) -> tuple[pymupdf.Document, bytes]:
    """Reopen a written checkpoint from disk and verify its structure and seal."""
    data = path.read_bytes()
    reopened = _open_checkpoint(data)
    try:
        if document_signature(reopened) != expected:
            raise PdfSnapshotError("整文档快照重开后与写入前的页面或目录信息不一致")
        return reopened, sha256(data).digest()
    except BaseException:
        reopened.close()
        raise


@dataclass(frozen=True, slots=True)
class PdfSnapshot:
    """Verified before/after files kept for one snapshot history step."""

    directory: TemporaryDirectory[str]
    digest: bytes

    @property
    def after_path(self) -> Path:
        """Return the on-disk PDF used for redoing this step."""
        return Path(self.directory.name) / "after.pdf"

    def reopen(self) -> pymupdf.Document:
        """Check the sealed bytes on disk and open a fresh working handle."""
        data = self.after_path.read_bytes()
        if sha256(data).digest() != self.digest:
            raise PdfSnapshotError("整文档快照的校验和不一致，已保留当前状态")
        return _open_checkpoint(data)
