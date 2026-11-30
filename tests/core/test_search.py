"""Text search returns visible boxes without mutating the working PDF."""

from math import ceil, floor

import pymupdf
import pytest
from PIL import Image, ImageChops

from frpdf.core.document import PdfDocument


def _searchable_pdf(rotation: int) -> bytes:
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=380, height=550)
        page.insert_text((85, 120), "FRPDF Anchor", fontsize=14, color=(1, 0, 0))
        page.insert_text((120, 200), "中文查找", fontname="china-s", fontsize=14)
        page.insert_text((85, 45), "OUTSIDE CROP", fontsize=14)
        page.set_cropbox(pymupdf.Rect(40, 60, 330, 480))
        page.set_rotation(rotation)
        return pdf.tobytes()


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_search_box_encloses_matching_raster_pixels_on_shifted_crop(rotation: int) -> None:
    with PdfDocument.from_bytes(_searchable_pdf(rotation)) as document:
        (box,) = document.search_page(0, "  frpdf anchor  ")
        assert document.search_page(0, "OUTSIDE CROP") == []
        assert len(document.search_page(0, "中文查找")) == 1

        x0, y0, x1, y1 = box
        width, height = document.page_size(0)
        assert 0 <= x0 < x1 <= width
        assert 0 <= y0 < y1 <= height

        scale = 2
        raster = document.render(0, scale)
        image = Image.frombytes("RGB", (raster.width, raster.height), raster.samples)
        red, green, _ = image.split()
        ink = ImageChops.subtract(red, green).getbbox()
        assert ink is not None
        assert floor(x0 * scale) <= ink[0] < ink[2] <= ceil(x1 * scale)
        assert floor(y0 * scale) <= ink[1] < ink[3] <= ceil(y1 * scale)


def test_search_on_rotated_page_preserves_existing_journal_and_redo() -> None:
    with PdfDocument.from_bytes(_searchable_pdf(90)) as document:
        raw = document._pdf
        raw.journal_start_op("Rotate page")
        try:
            raw[0].set_rotation(180)
        finally:
            raw.journal_stop_op()
        raw.journal_undo()
        position = raw.journal_position()
        assert position == (0, 1)
        page_xref = raw.page_xref(0)
        page_object = raw.xref_object(page_xref)

        assert document.search_page(0, "Anchor")
        assert raw.journal_position() == position
        assert raw.xref_object(page_xref) == page_object
        assert raw[0].rotation == 90

        raw.journal_redo()
        assert raw[0].rotation == 180
        assert raw.journal_position() == (1, 1)


def test_search_blank_missing_invalid_text_and_page() -> None:
    with PdfDocument.from_bytes(_searchable_pdf(0)) as document:
        assert document.search_page(0, " \t ") == []
        assert document.search_page(0, "absent") == []
        with pytest.raises(ValueError, match="空字符"):
            document.search_page(0, "Anchor\0suffix")
        with pytest.raises(IndexError, match="页码"):
            document.search_page(1, "Anchor")
