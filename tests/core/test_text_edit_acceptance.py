"""Exercise text editing through rendering, history, and persisted PDF output."""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest
from PIL import Image, ImageChops

from frpdf.core.document import PdfDocument
from frpdf.core.fonts import FontRequest, FontResolver
from frpdf.core.text_edit import add_text, delete_block, layout_block_text, replace_block
from frpdf.core.text_layout import PositionedRun, RunStyle, StyledText, layout_paragraphs
from frpdf.core.text_model import Align, TextBlock, extract_blocks

CORPUS = Path(__file__).resolve().parents[1] / "corpus" / "synthetic"
OLD = "OBSOLETEFRPDF"
NEIGHBORS = ("KEEP-UPPER", "KEEP-LOWER")


def _source(*, include_target: bool = True) -> bytes:
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=400, height=270)
        page.draw_rect((40, 93, 250, 146), color=(0, 0.5, 0.7), fill=(0.7, 0.93, 0.9))
        pixel = pymupdf.Pixmap(pymupdf.csRGB, (0, 0, 10, 10), False)
        pixel.clear_with(200)
        page.insert_image((55, 95, 122, 145), pixmap=pixel, keep_proportion=False)
        page.draw_line((42, 111), (243, 125), color=(0.8, 0.2, 0.4), width=1.3)
        page.insert_text((55, 70), NEIGHBORS[0], fontsize=13)
        if include_target:
            page.insert_text((55, 120), OLD, fontsize=13)
        page.insert_text((55, 185), NEIGHBORS[1], fontsize=13)
        pdf.new_page(width=350, height=240).insert_text((45, 60), "SECOND-PAGE")
        pdf.set_metadata({"title": "Text edit verification", "author": "FRPDF Test"})
        pdf.set_xml_metadata("<verification>keep all metadata</verification>")
        pdf.set_toc([[1, "Keep bookmark", 2]])
        pdf.set_page_labels([{"startpage": 0, "prefix": "T-", "style": "D", "firstpagenum": 4}])
        pdf.embfile_add("fixture.txt", b"keep attachment")
        return pdf.tobytes()


def _target(document: PdfDocument) -> TextBlock:
    return next(item for item in extract_blocks(document, 0) if item.text == OLD)


def _pixels(document: PdfDocument) -> tuple[bytes, ...]:
    return tuple(document.render(index, 2).samples for index in range(document.page_count))


def _bounds(page: pymupdf.Page, text: str) -> tuple[float, float, float, float]:
    (match,) = page.search_for(text)
    return tuple(match)


def _color_image(document: PdfDocument) -> Image.Image:
    bitmap = document.render(0, 2)
    return Image.frombytes("RGB", (bitmap.width, bitmap.height), bitmap.samples)


@pytest.mark.visual
def test_replace_removes_original_content_and_reopens_with_metadata_and_history(
    tmp_path: Path,
) -> None:
    source = _source()
    replacement = "中文编辑 A12"
    target = tmp_path / "文字修改.pdf"
    old_bytes = OLD.encode("ascii")
    with PdfDocument.from_bytes(source) as document:
        before = _pixels(document)
        original_view = _color_image(document)
        original_page = document._pdf[0]
        original_neighbors = tuple(_bounds(original_page, word) for word in NEIGHBORS)
        image_rects = [image["bbox"] for image in original_page.get_image_info()]
        block = _target(document)
        assert block.editable
        runs = layout_block_text(document, 0, block, replacement, FontResolver(system_fonts=()))
        result = replace_block(document, 0, block, runs)
        assert result.removed == len(OLD) and result.inserted >= len(replacement.strip())

        after = _pixels(document)
        assert after[0] != before[0] and after[1] == before[1]
        changed = ImageChops.difference(original_view, _color_image(document)).getbbox()
        assert changed is not None
        allowed = (pymupdf.Rect(result.bbox) + (-2, -2, 2, 2)) * pymupdf.Matrix(2, 2)
        assert allowed.irect.contains(pymupdf.IRect(changed))
        assert document.undo() and _pixels(document) == before
        assert document.redo() and _pixels(document) == after
        assert document.save_as(target) == target

    with PdfDocument.open(target) as reopened:
        pdf = reopened._pdf
        page = pdf[0]
        assert OLD not in page.get_text() and not page.search_for(OLD)
        assert replacement in page.get_text().splitlines()
        assert tuple(_bounds(page, word) for word in NEIGHBORS) == original_neighbors
        assert [image["bbox"] for image in page.get_image_info()] == image_rects
        assert pdf[1].get_text().strip() == "SECOND-PAGE" and _pixels(reopened) == after
        assert pdf.metadata["title"] == "Text edit verification"
        assert pdf.metadata["author"] == "FRPDF Test"
        assert pdf.get_xml_metadata() == "<verification>keep all metadata</verification>"
        assert pdf.get_toc() == [[1, "Keep bookmark", 2]]
        assert (page.get_label(), pdf[1].get_label()) == ("T-4", "T-5")
        assert pdf.embfile_get("fixture.txt") == b"keep attachment"
        old_hex = old_bytes.hex().encode("ascii")
        for xref in range(1, pdf.xref_length()):
            if pdf.xref_is_stream(xref):
                stream = pdf.xref_stream(xref)
                assert old_bytes not in stream and old_hex not in stream.lower()


@pytest.mark.visual
def test_deleting_foreground_matches_independently_drawn_background() -> None:
    with (
        PdfDocument.from_bytes(_source()) as document,
        PdfDocument.from_bytes(_source(include_target=False)) as background,
    ):
        before = _pixels(document)
        assert delete_block(document, 0, _target(document)).removed == len(OLD)
        assert document._pdf[0].get_text() == background._pdf[0].get_text()
        assert _pixels(document) == _pixels(background)
        assert document.undo() and _pixels(document) == before
        assert document.redo() and _pixels(document) == _pixels(background)


def test_wrapping_right_aligned_mixed_style_runs_preserves_pdf_origins() -> None:
    resolver = FontResolver(system_fonts=())
    first, second = "甲乙丙", "丁戊己庚"
    (plain,) = resolver.resolve(first, FontRequest("宋体"))
    (bold,) = resolver.resolve(second, FontRequest("宋体", bold=True))
    fragments = [
        StyledText(first, RunStyle(plain.face, 16, color=0x204060)),
        StyledText(second, RunStyle(bold.face, 16, color=0x803020)),
    ]
    runs = layout_paragraphs([fragments], (55, 88, 137, 160), Align.RIGHT, 27, first_baseline=110)
    assert [run.text for run in runs] == ["甲乙丙", "丁戊", "己庚"]
    assert [run.baseline for run in runs] == [110, 110, 137]
    for run in runs[1:]:
        advance = run.style.font.mupdf_font().text_length(run.text, fontsize=run.style.size)
        assert run.x + advance == pytest.approx(137)

    with PdfDocument.from_bytes(_source()) as document:
        # Add on the second page to exercise real layout positions independently of the fixture.
        assert add_text(document, 1, runs).inserted == len(first + second)
        extracted = {
            "".join(char["c"] for char in span["chars"]): tuple(span["chars"][0]["origin"])
            for block in document._pdf[1].get_text("rawdict")["blocks"]
            for line in block.get("lines", ())
            for span in line["spans"]
        }
        for run in runs:
            assert extracted[run.text] == pytest.approx((run.x, run.baseline), abs=0.01)


@pytest.mark.parametrize(
    "text", ["插入一段常用中文测试文字", "编辑后的中文段落包含简体汉字 ABC 2026"]
)
def test_adding_chinese_saves_small_and_preserves_input_characters(
    tmp_path: Path, text: str
) -> None:
    source = _source()
    (resolved,) = FontResolver(system_fonts=()).resolve(text)
    target = tmp_path / "新增中文.pdf"
    with PdfDocument.from_bytes(source) as document:
        run = PositionedRun(text, RunStyle(resolved.face, 14), 55, 225)
        add_text(document, 0, (run,))
        document.save_as(target)
    assert target.stat().st_size - len(source) < 200 * 1024
    with pymupdf.open(target) as reread:
        extracted = reread[0].get_text()
        assert text in extracted.splitlines() and "\ufffd" not in extracted
        embedded = [font for font in reread[0].get_fonts(full=True) if font[1] == "otf"]
        assert embedded and reread.extract_font(embedded[0][0])[3]


def test_shared_header_edit_changes_only_the_selected_occurrence() -> None:
    with PdfDocument.open(CORPUS / "shared_form_header.pdf") as document:
        before = _pixels(document)
        target = next(
            block for block in extract_blocks(document, 0) if "SHARED-HEADER" in block.text
        )
        assert target.editable
        delete_block(document, 0, target)
        assert "SHARED-HEADER" not in document._pdf[0].get_text()
        assert "PAGE-1-BODY" in document._pdf[0].get_text()
        assert "SHARED-HEADER" in document._pdf[1].get_text()
        assert _pixels(document)[1] == before[1]
        assert document.undo() and _pixels(document) == before
