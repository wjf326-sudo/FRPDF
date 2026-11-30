"""Render actual text edits on the synthetic corpus and publish their pixel diffs."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pymupdf
import pytest
from PIL import Image

from frpdf.core.document import PdfDocument
from frpdf.core.fonts import FontResolver
from frpdf.core.geometry import Rect
from frpdf.core.text_edit import (
    delete_block,
    layout_block_text,
    move_block,
    replace_block,
    rewrite_block,
)
from frpdf.core.text_model import TextBlock, extract_blocks
from frpdf.visual_report import VisualDiff, capture, compare, write_report

pytestmark = pytest.mark.visual

ROOT = Path(__file__).resolve().parents[2]
CORPUS = ROOT / "tests" / "corpus" / "synthetic"


@pytest.fixture(scope="module")
def report_cases() -> Iterator[list[tuple[str, VisualDiff]]]:
    cases: list[tuple[str, VisualDiff]] = []
    yield cases
    if cases:
        write_report(ROOT / "reports" / "visual", cases)


def _selected(document: PdfDocument, text: str) -> TextBlock:
    (block,) = [entry for entry in extract_blocks(document, 0) if text in entry.text]
    assert block.editable, block.reason
    return block


def _record(
    report_cases: list[tuple[str, VisualDiff]],
    title: str,
    before: Image.Image,
    page: pymupdf.Page,
    bbox: Rect | None,
) -> VisualDiff:
    diff = compare(before, capture(page), page.rect, bbox)
    report_cases.append((title, diff))
    assert diff.passed and diff.outside_ratio < 0.001, (
        f"{title}：编辑区域外 {diff.outside_changed}/{diff.outside_pixels} 个像素变化"
    )
    return diff


def test_visual_rewrite_preserves_mixed_text_and_exact_pixels(
    report_cases: list[tuple[str, VisualDiff]],
) -> None:
    with PdfDocument.open(CORPUS / "zh_en_mixed.pdf") as document:
        before = capture(document._pdf[0])
        original = document._pdf[0].get_text()
        selected = _selected(document, "中英混排")
        edit = rewrite_block(document, 0, selected)
        page = document._pdf[0]
        diff = _record(report_cases, "中英混排同文回写", before, page, edit.bbox)
        assert page.get_text() == original and diff.before.tobytes() == diff.after.tobytes()


def test_visual_replace_preserves_right_column(
    report_cases: list[tuple[str, VisualDiff]],
) -> None:
    replacement = "新增文本"
    with PdfDocument.open(CORPUS / "two_column.pdf") as document:
        before = capture(document._pdf[0])
        selected = _selected(document, "左栏第一")
        neighbor = _selected(document, "右栏第一")
        runs = layout_block_text(document, 0, selected, replacement, FontResolver(system_fonts=()))
        edit = replace_block(document, 0, selected, runs)
        page = document._pdf[0]
        diff = _record(report_cases, "双栏左侧文字替换", before, page, edit.bbox)

        actual = page.get_text()
        assert replacement in actual and all(
            line not in actual for line in selected.text.splitlines()
        )
        kept = _selected(document, "右栏第一")
        assert kept.text == neighbor.text and kept.bbox == pytest.approx(neighbor.bbox, abs=0.5)
        assert diff.before.tobytes() != diff.after.tobytes()


def test_visual_delete_preserves_image_and_drawing_resources(
    report_cases: list[tuple[str, VisualDiff]],
) -> None:
    with PdfDocument.open(CORPUS / "text_over_image.pdf") as document:
        page = document._pdf[0]
        before = capture(page)
        images = [(item["bbox"], item["digest"]) for item in page.get_image_info(hashes=True)]
        drawings = page.get_drawings()
        selected = _selected(document, "叠在图片上")
        assert images
        edit = delete_block(document, 0, selected)
        page = document._pdf[0]
        diff = _record(report_cases, "图片上的前景文字删除", before, page, edit.bbox)

        assert selected.text not in page.get_text()
        assert [
            (item["bbox"], item["digest"]) for item in page.get_image_info(hashes=True)
        ] == images
        assert page.get_drawings() == drawings
        assert diff.before.tobytes() != diff.after.tobytes()


def test_visual_move_uses_display_coordinates_on_an_offset_cropbox(
    report_cases: list[tuple[str, VisualDiff]],
) -> None:
    with PdfDocument.open(CORPUS / "cropbox_offset.pdf") as document:
        page = document._pdf[0]
        before = capture(page)
        crop = tuple(page.cropbox)
        (original,) = page.search_for("INSIDE-CROP")
        selected = _selected(document, "INSIDE-CROP")
        neighbor = _selected(document, "裁剪框内的文字")
        dx, dy = 25, -45
        edit = move_block(document, 0, selected, dx, dy)
        page = document._pdf[0]
        diff = _record(report_cases, "偏移裁剪框内文字移动", before, page, edit.bbox)

        (current,) = page.search_for("INSIDE-CROP")
        assert tuple(current) == pytest.approx(tuple(original + (dx, dy, dx, dy)), abs=0.5)
        assert _selected(document, neighbor.text).bbox == pytest.approx(neighbor.bbox, abs=0.5)
        assert tuple(page.cropbox) == crop and diff.before.tobytes() != diff.after.tobytes()


def test_visual_shared_header_edit_keeps_peer_page_pixel_exact(
    report_cases: list[tuple[str, VisualDiff]],
) -> None:
    with PdfDocument.open(CORPUS / "shared_form_header.pdf") as document:
        before = capture(document._pdf[0])
        peer_before = capture(document._pdf[1])
        peer_text = document._pdf[1].get_text()
        selected = _selected(document, "SHARED-HEADER")
        edit = delete_block(document, 0, selected)
        changed = document._pdf[0]
        peer = document._pdf[1]
        _record(report_cases, "共享页眉删除：编辑页", before, changed, edit.bbox)
        unchanged = _record(report_cases, "共享页眉删除：另一页", peer_before, peer, None)

        assert "SHARED-HEADER" not in changed.get_text()
        assert "SHARED-HEADER" in peer_text and peer.get_text() == peer_text
        assert (
            unchanged.outside_changed == 0
            and unchanged.before.tobytes() == unchanged.after.tobytes()
        )
