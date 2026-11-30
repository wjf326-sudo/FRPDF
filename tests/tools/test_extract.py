"""Verify page extraction through the regular CLI, including failure rollback."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pikepdf
import pymupdf
import pytest


def _source(path: Path, prefix: str) -> None:
    path.parent.mkdir(exist_ok=True)
    with pymupdf.open() as pdf:
        for index in range(3):
            page = pdf.new_page(width=212, height=260)
            page.insert_text((20, 35), f"{prefix}-{index + 1}")
            page.draw_rect(pymupdf.Rect(20, 46, 80 + index * 13, 120), fill=(0.7, 0.2, 0.1))
        pdf[0].insert_link(
            {"kind": pymupdf.LINK_GOTO, "from": pymupdf.Rect(5, 4, 85, 20), "page": 2}
        )
        pdf[2].set_rotation(90)
        pdf.set_toc([[1, "First", 1], [1, "Last", 3]])
        pdf.set_page_labels([{"startpage": 0, "prefix": f"{prefix}-", "style": "D"}])
        pdf.save(path)


def _extract(*args: Path | str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "frpdf", "cli", "extract", *map(str, args)],
        env=dict(os.environ, PYTHONUTF8="1"),
        capture_output=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )


@pytest.mark.visual
def test_extract_combines_sparse_page_ranges_and_remaps_links(tmp_path: Path) -> None:
    first, second, output = [tmp_path / name for name in ("一.pdf", "二.pdf", "选页.pdf")]
    _source(first, "A")
    _source(second, "B")
    before = (first.read_bytes(), second.read_bytes())

    result = _extract(first, second, "-o", output, "--pages", "1=1,3", "--pages", "2=2-")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [str(output)]
    assert before == (first.read_bytes(), second.read_bytes())

    with pymupdf.open(first) as a, pymupdf.open(second) as b, pymupdf.open(output) as pdf:
        assert not pdf.is_repaired
        assert pdf.get_toc() == [[1, "First", 1], [1, "Last", 2], [1, "Last", 4]]
        assert [page.get_label() for page in pdf] == ["A-1", "A-3", "B-2", "B-3"]
        assert pdf[0].get_links()[0]["page"] == 1
        for page, source in zip(pdf, (a[0], a[2], b[1], b[2]), strict=True):
            assert page.get_text() == source.get_text()
            assert page.get_pixmap(dpi=144).samples == source.get_pixmap(dpi=144).samples
    with pikepdf.Pdf.open(output, attempt_recovery=False) as pdf:
        assert not pdf.check_pdf_syntax()


def test_extract_each_page_names_avoid_duplicate_input_stems(tmp_path: Path) -> None:
    first = tmp_path / "first" / "同名.pdf"
    second = tmp_path / "second" / "同名.pdf"
    output = tmp_path / "逐页"
    _source(first, "A")
    _source(second, "B")

    result = _extract(
        first, second, "-o", output, "--each-page", "--pages", "1=3", "--pages", "2=3"
    )
    assert result.returncode == 0, result.stderr
    paths = [Path(line) for line in result.stdout.splitlines()]
    assert [path.name for path in paths] == ["同名_3-3.pdf", "同名_2_3-3.pdf"]
    for path, expected in zip(paths, ("A-3", "B-3"), strict=True):
        with pymupdf.open(path) as pdf:
            assert pdf.page_count == 1 and not pdf.is_repaired
            assert pdf[0].get_text().strip() == expected
            assert pdf[0].get_label() == expected
            assert pdf[0].rotation == 90


def test_extract_supports_single_input_bare_range_and_protects_source(tmp_path: Path) -> None:
    source = tmp_path / "source.pdf"
    output = tmp_path / "result.pdf"
    _source(source, "A")
    before = source.read_bytes()

    result = _extract(source, "-o", output, "--pages", "2-3")
    assert result.returncode == 0, result.stderr
    with pymupdf.open(output) as pdf:
        assert [page.get_text().strip() for page in pdf] == ["A-2", "A-3"]
    unsafe = _extract(source, "-o", source, "--overwrite", "--pages", "2")
    assert unsafe.returncode == 1
    assert "输出不能覆盖输入" in unsafe.stderr
    assert source.read_bytes() == before


def test_extract_invalid_second_selection_leaves_no_partial_directory(tmp_path: Path) -> None:
    first, second, output = [tmp_path / name for name in ("A.pdf", "B.pdf", "partial")]
    _source(first, "A")
    _source(second, "B")

    result = _extract(
        first, second, "-o", output, "--each-page", "--pages", "1=1", "--pages", "2=9"
    )
    assert result.returncode == 1
    assert second.name in result.stderr and "页码范围" in result.stderr
    assert not output.exists()
    assert not list(tmp_path.glob(".frpdf-*"))
