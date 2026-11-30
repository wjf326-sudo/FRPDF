"""Test the public text model against actual PDF content."""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest

from frpdf.core.document import PdfDocument
from frpdf.core.pages import rotate
from frpdf.core.text_model import Align, block_at, extract_blocks, page_edit_reason

CORPUS = Path(__file__).resolve().parents[1] / "corpus" / "synthetic"


def test_model_merges_lines_in_each_column_and_keeps_stable_ids() -> None:
    with PdfDocument.open(CORPUS / "two_column.pdf") as document:
        left, right = extract_blocks(document, 0)
        assert left.text.startswith("左栏")
        assert right.text.startswith("右栏")
        assert len(left.lines) == len(right.lines) == 2
        assert left.line_pitch == right.line_pitch == pytest.approx(30)
        assert left.align is right.align is Align.LEFT
        assert left.editable and right.editable
        assert left.id != right.id
        assert block_at(document, 0, (80, 150)) is left
        assert block_at(document, 0, (345, 180)) is right
        assert block_at(document, 0, (250, 150)) is None
        assert block_at(document, 0, (80, 157)) is None


@pytest.mark.parametrize("alignment", [Align.LEFT, Align.CENTER, Align.RIGHT])
def test_model_infers_alignment_without_merging_separate_paragraphs(alignment: Align) -> None:
    lines = ("Long centered or aligned line", "Shorter but overlapping", "A brief third line")
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        for index, text in enumerate(lines):
            width = pymupdf.get_text_length(text, fontsize=12)
            x = {Align.LEFT: 80, Align.CENTER: 240 - width / 2, Align.RIGHT: 380 - width}[alignment]
            page.insert_text((x, 60 + index * 15), text, fontsize=12)
        page.insert_text((80, 135), "Next paragraph", fontsize=12)
        data = pdf.tobytes()
    with PdfDocument.from_bytes(data) as document:
        first, second = extract_blocks(document, 0)
        assert first.text == "\n".join(lines)
        assert first.align is alignment
        assert first.line_pitch == pytest.approx(15)
        assert second.text == "Next paragraph"


def test_model_reconstructs_interleaved_column_lines() -> None:
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((45, 100), "Left opening")
        page.insert_text((320, 100), "Right opening")
        page.insert_text((45, 115), "Left continuation of the paragraph")
        page.insert_text((320, 115), "Right continuation with its own geometry")
        data = pdf.tobytes()
    with PdfDocument.from_bytes(data) as document:
        left, right = extract_blocks(document, 0)
        assert left.text == "Left opening\nLeft continuation of the paragraph"
        assert right.text == "Right opening\nRight continuation with its own geometry"


def test_model_detects_justification_from_pdf_word_spacing() -> None:
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=450, height=300)
        page.insert_font(fontname="helv")
        rows = [
            "Justified row with spacer gaps now",
            "Another row with spacer gaps used",
            "Final short justified row",
        ]
        ops = []
        for index, text in enumerate(rows):
            width = pymupdf.get_text_length(text, fontsize=12)
            space = (210 - width) / text.count(" ") if index < 2 else 0
            ops.append(f"BT /helv 12 Tf {space} Tw 1 0 0 1 50 {200 - index * 15} Tm ({text}) Tj ET")
        xref = pdf.get_new_xref()
        pdf.update_object(xref, "<<>>")
        pdf.update_stream(xref, "\n".join(ops).encode("ascii"))
        page.set_contents(xref)
        data = pdf.tobytes()
    with PdfDocument.from_bytes(data) as document:
        (block,) = extract_blocks(document, 0)
        assert block.align is Align.JUSTIFY
        assert block.text == "\n".join(rows)


def test_model_preserves_spaces_and_font_geometry_with_embedded_font() -> None:
    with PdfDocument.open(CORPUS / "zh_en_mixed.pdf") as document:
        (block,) = extract_blocks(document, 0)
        assert block.text.replace("\xa0", " ") == "中英混排 Mixed Latin 2026"
        chinese, latin = block.lines[0].spans
        assert chinese.font_xref > 0
        assert chinese.chars[0].text == "中"
        assert chinese.chars[0].origin == pytest.approx((72, 160))
        assert latin.chars[0].origin[0] > 72 and latin.size == pytest.approx(18)


def test_model_uses_render_coordinates_for_rotated_and_cropped_pages() -> None:
    with PdfDocument.open(CORPUS / "cropbox_offset.pdf") as document:
        blocks = extract_blocks(document, 0)
        assert "OUTSIDE-CROP" not in "".join(block.text for block in blocks)
        block = next(block for block in blocks if block.text == "INSIDE-CROP")
        assert block_at(document, 0, block.lines[0].spans[0].chars[0].origin) is block
        rotate(document, (0,), 90)
        rotated = next(
            block for block in extract_blocks(document, 0) if block.text == "INSIDE-CROP"
        )
        assert rotated.revision != block.revision
        assert "旋转" in rotated.reason
        x0, y0, x1, y1 = rotated.bbox
        assert block_at(document, 0, ((x0 + x1) / 2, (y0 + y1) / 2)) is rotated
        assert document.undo()
        restored = next(
            block for block in extract_blocks(document, 0) if block.text == "INSIDE-CROP"
        )
        assert restored.bbox == block.bbox and restored.editable


def test_model_rejects_hidden_rotated_and_overpainted_text_and_describes_scan() -> None:
    image = pymupdf.Pixmap(pymupdf.csRGB, (0, 0, 50, 50), False)
    image.clear_with(235)
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((90, 85), "Visible")
        page.insert_text((90, 135), "OCR only", render_mode=3)
        page.insert_text((90, 200), "Behind image")
        page.insert_image((80, 175, 240, 221), pixmap=image, keep_proportion=False)
        page.insert_text((320, 200), "Rotated", rotate=90)
        scan = pdf.new_page()
        scan.insert_image(scan.rect, pixmap=image)
        data = pdf.tobytes()
    with PdfDocument.from_bytes(data) as document:
        blocks = {block.text: block for block in extract_blocks(document, 0)}
        assert blocks["Visible"].editable
        assert "不可见" in blocks["OCR only"].reason
        assert "覆盖" in blocks["Behind image"].reason
        assert "旋转" in blocks["Rotated"].reason
        assert extract_blocks(document, 1) == []
        assert "扫描件" in page_edit_reason(document, 1)


def test_model_honors_document_modify_permission() -> None:
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((70, 80), "Read only")
        data = pdf.tobytes(
            encryption=pymupdf.PDF_ENCRYPT_AES_256,
            owner_pw="example-owner-password",
            permissions=pymupdf.PDF_PERM_PRINT,
        )
    with PdfDocument.from_bytes(data) as document:
        (block,) = extract_blocks(document, 0)
        assert not block.editable and "只读" in block.reason
