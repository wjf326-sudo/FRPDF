"""阶段 0.6 编辑器一致性。"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pymupdf
import pytest
from spikes.editor_layout import (
    ERROR_LIMIT,
    FONT_SIZE,
    ORIGIN,
    LayoutMismatch,
    PdfLine,
    QtLine,
    assess,
    editor_point_size,
    layout_item,
    prepare_face,
    read_pdf_lines,
    run_all,
    write_pdf,
)
from spikes.trial_stream import new_stream

os.environ["QT_QPA_PLATFORM"] = "offscreen"
SAMPLE = "2026年，FRPDF 把中文和 English 放在一起。"


def test_point_size_cancels_logical_dpi_and_qt_uses_the_trial_face() -> None:
    assert editor_point_size(FONT_SIZE, 96) == 12
    face, digest = prepare_face()
    _item, lines, chosen = layout_item(SAMPLE, 160, face)
    assert chosen["item_type"] == "QGraphicsTextItem"
    assert chosen["family"] == "FRPDF Trial Noto Sans SC"
    assert chosen["pixel_size"] == int(FONT_SIZE)
    assert chosen["editor_point_size"] == pytest.approx(
        editor_point_size(FONT_SIZE, chosen["logical_dpi"])
    )
    assert len(digest) == 64
    assert len(lines) >= 2


def test_checker_rejects_a_shifted_line_end_and_a_changed_break() -> None:
    original = [QtLine("中文句子", 0, 4, 0.0, 64.0, 16.0)]
    aligned = [PdfLine("中文句子", 64.2, start_x=0.0, baseline=16.0)]
    assert all(
        row.ok and row.relative is not None and row.relative < ERROR_LIMIT
        for row in assess(original, aligned)
    )
    shifted = [PdfLine("中文句子", 64.0 + 64.0 * 0.02, start_x=0.0, baseline=16.0)]
    failed = assess(original, shifted)
    assert not failed[0].ok
    assert failed[0].relative is not None and failed[0].relative >= ERROR_LIMIT
    wrapped = [
        QtLine("中文", 0, 2, 0.0, 32.0, 16.0),
        QtLine("句子", 2, 4, 0.0, 32.0, 40.0),
    ]
    merged = [PdfLine("中文句子", 64.0, start_x=0.0, baseline=16.0)]
    assert any(not row.ok for row in assess(wrapped, merged))


def test_checker_requires_the_actual_punctuation() -> None:
    lines = [QtLine("年，PDF", 0, 5, 0.0, 68.0, 16.0)]
    folded = [PdfLine("年,PDF", 68.0, start_x=0.0, baseline=16.0)]
    assert not assess(lines, folded)[0].ok
    compatible_ideograph = [PdfLine("年，PDF", 68.0, start_x=0.0, baseline=16.0)]
    assert assess(lines, compatible_ideograph)[0].ok


@pytest.mark.visual
def test_written_pdf_origins_follow_qt_top_to_bottom(tmp_path: Path) -> None:
    face, _digest = prepare_face()
    _item, lines, _chosen = layout_item(SAMPLE, 160, face)
    path = tmp_path / "origins.pdf"
    write_pdf(lines, face, path)
    with pymupdf.open(path) as document:
        blocks = document[0].get_text("rawdict")["blocks"]
        origins = [
            line["spans"][0]["chars"][0]["origin"]
            for block in blocks
            for line in block.get("lines", [])
            if line["spans"] and line["spans"][0]["chars"]
        ]
    assert len(origins) == len(lines) >= 2
    assert [y for _x, y in origins] == sorted(y for _x, y in origins)
    for (x, y), line in zip(origins, lines, strict=True):
        assert x == pytest.approx(ORIGIN[0] + line.start_x, abs=0.05)
        assert y == pytest.approx(ORIGIN[1] + line.baseline, abs=0.05)


@pytest.mark.parametrize(("field", "delta"), [("start_x", 12.0), ("baseline", 8.0)])
def test_checker_rejects_a_shifted_reopened_pdf_line(
    tmp_path: Path, field: str, delta: float
) -> None:
    face, _digest = prepare_face()
    _item, lines, _chosen = layout_item(SAMPLE, 160, face)
    line = lines[0]
    moved = replace(line, **{field: getattr(line, field) + delta})
    path = tmp_path / "shifted.pdf"
    write_pdf([moved, *lines[1:]], face, path)
    measured = assess(lines, read_pdf_lines(path, face))
    assert not measured[0].ok
    assert all(row.ok for row in measured[1:])


def _rewrite_stream(source: Path, output: Path, mutate: Callable[[bytes], bytes]) -> None:
    with pymupdf.open(source) as document:
        page = document[0]
        content = page.read_contents()
        changed = mutate(content)
        assert changed != content
        page.set_contents(new_stream(document, changed))
        document.save(output, garbage=3, deflate=True)


@pytest.mark.parametrize(("old", "new"), [(b"0 Tr", b"3 Tr"), (b"0 0 0 rg", b"1 1 1 rg")])
def test_checker_rejects_invisible_text_with_valid_unicode(
    tmp_path: Path, old: bytes, new: bytes
) -> None:
    face, _digest = prepare_face()
    _item, lines, _chosen = layout_item(SAMPLE, 160, face)
    original = tmp_path / "visible.pdf"
    invisible = tmp_path / "invisible.pdf"
    write_pdf(lines, face, original)
    _rewrite_stream(original, invisible, lambda content: content.replace(old, new))
    with pymupdf.open(invisible) as document:
        page = document[0]
        assert page.get_text().strip()
        assert all(channel == 255 for channel in page.get_pixmap().samples)
    try:
        measured = assess(lines, read_pdf_lines(invisible, face))
    except LayoutMismatch as exc:
        assert "可见" in exc.reason
    else:
        assert any(not row.ok and "可见" in row.reason for row in measured)


def test_pdf_end_uses_actual_advance_of_the_scaled_last_glyph(tmp_path: Path) -> None:
    face, _digest = prepare_face()
    _item, lines, _chosen = layout_item("测A", 220.0, face)
    original = tmp_path / "normal-advance.pdf"
    scaled = tmp_path / "scaled-final-glyph.pdf"
    write_pdf(lines, face, original)

    def squeeze_last_glyph(content: bytes) -> bytes:
        return re.sub(
            rb"\[<([0-9a-fA-F]{4})([0-9a-fA-F]{4})>\]\s*TJ",
            rb"<\1> Tj 50 Tz <\2> Tj",
            content,
        )

    _rewrite_stream(original, scaled, squeeze_last_glyph)
    before = read_pdf_lines(original, face)[0]
    after = read_pdf_lines(scaled, face)[0]
    assert before.text == after.text == "测A"
    assert before.start_x == pytest.approx(after.start_x, abs=0.05)
    assert before.end_x - after.end_x == pytest.approx(4.864, abs=0.05)
    assert not assess(lines, [after])[0].ok


@pytest.mark.visual
def test_phase06_both_widths_stay_under_one_percent(tmp_path: Path) -> None:
    result = run_all(tmp_path)
    summary = result["summary"]
    assert summary["accepted"], summary["conclusion"]
    assert summary["max_relative_error"] < ERROR_LIMIT
    breaks = [tuple(case["breaks"]) for case in result["cases"]]
    assert breaks[0] != breaks[1]
    assert all(case["qt"]["item_type"] == "QGraphicsTextItem" for case in result["cases"])
    assert (tmp_path / "index.html").is_file()
    assert (tmp_path / "results.json").is_file()
    for case in result["cases"]:
        assert (tmp_path / case["pdf"]).is_file()
        assert all(line["ok"] and line["relative_percent"] < ERROR_LIMIT for line in case["lines"])
