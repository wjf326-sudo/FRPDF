"""阶段 0.2 / 0.3 视觉判据和报告。"""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest
from PIL import Image
from spikes.blank_redaction_control import control, micro_sample
from spikes.trial_visual import (
    _ink_count,
    compare,
    neighbor_strokes_changed,
    render_baseline,
    write_report,
)

pytestmark = pytest.mark.visual


def _sample() -> pymupdf.Document:
    doc = pymupdf.open()
    page = doc.new_page(width=180, height=220)
    page.set_cropbox(pymupdf.Rect(20, 30, 160, 200))
    page.insert_text((15, 40), "trial", fontname="helv", fontsize=14)
    return doc


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_change_is_measured_inside_rotated_cropbox(tmp_path: Path, rotation: int) -> None:
    with _sample() as before, _sample() as after:
        box = pymupdf.Rect(36, 31, 45, 40)
        after[0].draw_rect(box, fill=(0, 0, 0))
        before[0].set_rotation(rotation)
        after[0].set_rotation(rotation)
        result = compare(before[0], after[0], box, "mixed", tmp_path / "images", "one")
        assert result["ok"] and result["inside_changed"] > 0
        assert result["outside_changed"] == 0
        assert all((tmp_path / name).is_file() for name in result["images"])


def test_same_text_requires_stable_ink_despite_whitespace() -> None:
    with _sample() as before, _sample() as after:
        large_box = (0, 0, 137, 165)
        unchanged = compare(before[0], after[0], large_box, "same")
        assert unchanged["ok"] and unchanged["inside_ratio"] == 0
        after[0].insert_text((25, 65), "extra", fontsize=14)
        changed = compare(before[0], after[0], large_box, "same")
        assert not changed["ok"] and changed["inside_ratio"] > 0.05
        assert changed["outside_changed"] == 0


def test_outside_change_and_no_op_replacement_do_not_pass() -> None:
    with _sample() as before, _sample() as after:
        box = pymupdf.Rect(10, 20, 43, 44)
        assert not compare(before[0], after[0], box, "short")["ok"]
        after[0].draw_rect(pymupdf.Rect(80, 80, 115, 100), fill=(0, 0, 1))
        result = compare(before[0], after[0], box, "same")
        assert not result["ok"] and result["outside_ratio"] > 0.001


def test_opaque_colored_background_does_not_hide_lost_text() -> None:
    with pymupdf.open() as before, pymupdf.open() as after:
        for doc in (before, after):
            page = doc.new_page(width=200, height=170)
            page.draw_rect(page.rect, fill=(0.7, 0.3, 0.2))
        before[0].insert_text((80, 95), "ABC", fontsize=12)
        result = compare(before[0], after[0], (10, 10, 190, 160), "same")
        assert not result["ok"] and result["inside_ratio"] > 0.8
        assert result["ink_method"] == "单色底前景"


def test_complex_background_uses_edge_estimate() -> None:
    before = Image.new("RGB", (16, 16))
    for y in range(before.height):
        for x in range(before.width):
            before.putpixel((x, y), (x * 16, y * 16, 30))
    count, method = _ink_count(before, before)
    assert method == "复杂背景边缘估算" and count == 255


def test_tiny_outside_change_is_flagged_independently() -> None:
    with _sample() as before, _sample() as after:
        image = render_baseline(before[0])
        after[0].draw_rect(pymupdf.Rect(80, 80, 80.5, 80.5), fill=(0, 0, 0))
        result = compare(before[0], after[0], (15, 20, 44, 45), "same", before_image=image)
        assert result["ok"] and 0 < result["outside_ratio"] < 0.001
        assert result["outside_review"]


def test_detects_neighbor_stroke_width_and_keeps_duplicate_glyphs() -> None:
    with pymupdf.open() as before, pymupdf.open() as after:
        for doc, width in ((before, 0.02), (after, 0.05)):
            page = doc.new_page()
            page.insert_text((25, 65), "AB", render_mode=2, border_width=width)
            # 两个相同坐标的 B 共用字符和基线，第二个描边图元两版完全一致。
            page.insert_text((25, 65), "AB", render_mode=2, border_width=0.08)
        assert neighbor_strokes_changed(before[0], after[0], set()) == 2
        assert neighbor_strokes_changed(before[0], after[0], {(25.0, 65.0)}) == 1
        assert neighbor_strokes_changed(before[0], before[0], set()) == 0


def test_reading_rotated_journal_preserves_undo_position() -> None:
    with _sample() as before, _sample() as after:
        for doc in (before, after):
            page = doc[0]
            page.insert_text((25, 65), "AB", render_mode=2)
            page.set_rotation(90)
        after.journal_enable()
        position = after.journal_position()
        assert neighbor_strokes_changed(before[0], after[0], set()) == 0
        assert after.journal_position() == position
        assert after[0].rotation == 90


def test_blank_control_rejects_text_and_records_control_counts() -> None:
    payload = micro_sample()
    with pytest.raises(ValueError, match="白底且没有文字"):
        control(payload, "synthetic", 1, pymupdf.Rect(24, 33, 90, 80))
    case = control(payload, "synthetic", 1, pymupdf.Rect(1, 1, 6, 6))
    assert case["glyphs_intersecting_box"] == 0
    assert case["annotation_only_pixels_annots_off"] == case["changed_pixels_in_box"] == 0
    assert case["changed_pixels_after_hiding_text_without_forms"] == 0
    assert case["changed_pixels_outside_box"] == case["changed_pixels_annots_off"]


def test_report_links_to_files_and_counts_readonly_cases(tmp_path: Path) -> None:
    base = {"file_id": "<case>", "group": "普通", "block": "1", "page": 1, "mode": "same"}
    rows = [dict(base, status="pass"), dict(base, status="readonly", reason="共享页眉")]
    skipped = [{"file_id": "empty", "page": 2, "reason": "扫描页"}]
    write_report(tmp_path, {"skipped": skipped}, rows)
    overview = (tmp_path / "index.html").read_text(encoding="utf-8")
    assert "50.000%" in overview and "共享页眉" in overview
    assert "empty" in overview and "扫描页" in overview
    assert "&lt;case&gt;" in overview and "<case>" not in overview
    subpage = next(tmp_path.glob("file-*.html"))
    assert subpage.name in overview and "共享页眉" in subpage.read_text("utf-8")
