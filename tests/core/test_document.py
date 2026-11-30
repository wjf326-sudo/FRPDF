"""Exercise FRPDF's in-memory reader with self-contained PDF fixtures."""

import re
from pathlib import Path

import pymupdf
import pytest
from PIL import Image

from frpdf.core.document import (
    InvalidPdfError,
    PdfDocument,
    PdfInvalidPassword,
    PdfOpenError,
    PdfPasswordRequired,
)


def _one_page() -> bytes:
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=160, height=230)
        page.insert_text((20, 30), "FRPDF", fontname="helv")
        return pdf.tobytes()


def _encrypt(user: str, permissions: int) -> bytes:
    with pymupdf.open(stream=_one_page(), filetype="pdf") as pdf:
        return pdf.tobytes(
            encryption=pymupdf.PDF_ENCRYPT_AES_256,
            user_pw=user,
            owner_pw="owner",
            permissions=permissions,
        )


def test_open_in_memory_and_release_input_file(tmp_path: Path) -> None:
    path = tmp_path / "本机样本.pdf"
    path.write_bytes(_one_page())

    with PdfDocument.open(path) as document:
        path.rename(tmp_path / "已重命名.pdf")
        assert document.path == path
        assert document.page_count == 1
        assert document.page_size(0) == (160.0, 230.0)
        assert document.revision(0) == 0
        assert not document.is_repaired
        assert not document.is_encrypted
        assert not document.is_read_only
        assert document._pdf.journal_position() == (0, 0)
        raster = document.render(0, 1.0)
        assert (raster.width, raster.height, raster.stride) == (160, 230, 480)
        assert isinstance(raster.samples, bytes)
        assert min(raster.samples) < 255

    assert document.is_closed
    document.close()


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_crop_rotation_and_display_space_clip(rotation: int) -> None:
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=200, height=300)
        page.draw_rect((42, 53, 97, 121), color=None, fill=(1, 0, 0))
        page.set_cropbox(pymupdf.Rect(20, 30, 180, 260))
        page.set_rotation(rotation)
        data = pdf.tobytes()

    with PdfDocument.from_bytes(data) as document:
        width, height = document.page_size(0)
        assert (width, height) == ((230, 160) if rotation in (90, 270) else (160, 230))
        full = document.render(0, 2)
        assert (full.width, full.height) == (width * 2, height * 2)
        clip = (12.0, 10.0, width - 11.0, height - 8.0)
        partial = document.render(0, 2, clip)
        expected = Image.frombytes("RGB", (full.width, full.height), full.samples).crop(
            tuple(round(coord * 2) for coord in clip)
        )
        assert (partial.width, partial.height) == expected.size
        assert partial.samples == expected.tobytes()


def test_repaired_xref_is_reported() -> None:
    broken = re.sub(rb"(startxref\s*)\d+", rb"\g<1>1", _one_page())
    with PdfDocument.from_bytes(broken) as document:
        assert document.is_repaired
        assert document.page_count == 1
        assert min(document.render(0, 0.5).samples) < 255


def test_password_required_incorrect_and_authenticated() -> None:
    data = _encrypt("reader", pymupdf.PDF_PERM_MODIFY)
    with pytest.raises(PdfPasswordRequired):
        PdfDocument.from_bytes(data)
    with pytest.raises(PdfInvalidPassword):
        PdfDocument.from_bytes(data, "wrong")
    with PdfDocument.from_bytes(data, "reader") as document:
        assert document.is_encrypted
        assert not document.is_read_only
        assert document._pdf.journal_position() == (0, 0)
        assert min(document.render(0, 1).samples) < 255


@pytest.mark.parametrize(
    ("user", "password"), [("", None), ("reader", "reader"), ("", "owner"), ("reader", "owner")]
)
def test_restricted_pdf_opens_read_only(user: str, password: str | None) -> None:
    data = _encrypt(user, pymupdf.PDF_PERM_PRINT)
    with PdfDocument.from_bytes(data, password) as document:
        assert document.is_encrypted
        assert document.is_read_only
        assert document.page_count == 1


def test_empty_password_pdf_verifies_explicit_password() -> None:
    with pytest.raises(PdfInvalidPassword):
        PdfDocument.from_bytes(_encrypt("", pymupdf.PDF_PERM_PRINT), "wrong")


@pytest.mark.parametrize("data", [b"", b"broken file"])
def test_invalid_pdf_data(data: bytes) -> None:
    with pytest.raises(InvalidPdfError):
        PdfDocument.from_bytes(data)


def test_other_readable_format_is_rejected() -> None:
    with pymupdf.open(stream=_one_page(), filetype="pdf") as pdf:
        png = pdf[0].get_pixmap().tobytes("png")
    with pytest.raises(InvalidPdfError):
        PdfDocument.from_bytes(png)


def test_zero_page_pdf_is_rejected() -> None:
    data = re.sub(
        rb"/Count 1/Kids\[[^]]+\]",
        lambda match: b"/Count 0/Kids[]".ljust(len(match[0])),
        _one_page(),
    )
    with pytest.raises(InvalidPdfError, match="没有页面"):
        PdfDocument.from_bytes(data)


def test_unreadable_path_is_reported(tmp_path: Path) -> None:
    with pytest.raises(PdfOpenError, match="无法读取 PDF"):
        PdfDocument.open(tmp_path / "不存在.pdf")


def test_invalid_page_scale_and_clip_are_rejected() -> None:
    with PdfDocument.from_bytes(_one_page()) as document:
        for page_no in (-1, 1):
            with pytest.raises(IndexError):
                document.page_size(page_no)
            with pytest.raises(IndexError):
                document.revision(page_no)
            with pytest.raises(IndexError):
                document.render(page_no, 1)
        for scale in (-1.0, 0.0, float("inf"), float("nan")):
            with pytest.raises(ValueError, match="渲染比例"):
                document.render(0, scale)
        for clip in ((0.0, 0.0, 0.0, 5.0), (500.0, 500.0, 540.0, 540.0)):
            with pytest.raises(ValueError, match="裁剪区域"):
                document.render(0, 1, clip)
