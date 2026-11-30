"""Verify the visual comparison threshold and report evidence."""

import json
from pathlib import Path

import pymupdf
from PIL import Image

from frpdf.visual_report import compare, write_report


def test_exact_threshold_is_enforced_and_tolerates_eight_levels() -> None:
    source = Image.new("RGB", (50, 20), (255, 255, 255))
    edited = source.copy()
    edited.putpixel((10, 10), (247, 255, 255))
    assert compare(source, edited, pymupdf.Rect(0, 0, 25, 10), None).passed
    edited.putpixel((10, 10), (255, 246, 255))
    diff = compare(source, edited, pymupdf.Rect(0, 0, 25, 10), None)
    assert diff.outside_changed == 1
    assert diff.outside_pixels == 1000
    assert not diff.passed


def test_padding_excludes_the_correct_pixels_and_writes_report(tmp_path: Path) -> None:
    source = Image.new("RGB", (50, 50), (255, 255, 255))
    edited = source.copy()
    edited.putpixel((16, 20), (0, 255, 255))
    edited.putpixel((15, 20), (255, 255, 0))
    diff = compare(source, edited, pymupdf.Rect(0, 0, 25, 25), (10, 10, 12, 12))
    assert diff.edit_pixels == (16, 16, 28, 28)
    assert diff.inside_changed == diff.outside_changed == 1
    assert diff.passed
    report = write_report(tmp_path, [("样本 <1>", diff)])
    assert "样本 &lt;1&gt;" in report.read_text(encoding="utf-8")
    assert len(list((tmp_path / "images").glob("*.png"))) == 3
    (metrics,) = json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))["cases"]
    assert metrics["outside_pixels"] == 50 * 50 - 12 * 12
