"""Check all grouping modes through the split CLI and a fresh read of the files."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pikepdf
import pymupdf
import pytest


def _source(path: Path, marker: str = "source", *, count: int = 7, protected: bool = False) -> None:
    with pymupdf.open() as pdf:
        for number in range(1, count + 1):
            page = pdf.new_page(width=295, height=405)
            page.draw_rect(pymupdf.Rect(40, 80, 100 + number, 125), fill=(0, 0.5, 1))
            page.insert_text((40, 60), f"{marker}-{number}")
            if number == 4:
                page.set_rotation(90)
        pdf.set_page_labels([{"startpage": 0, "prefix": "P-", "style": "D"}])
        if count == 7:
            pdf.set_toc([[1, "One", 3], [2, "Child", 4], [1, "Same page", 3], [1, "Two", 6]])
            for target in (3, 6):
                pdf[2].insert_link(
                    {
                        "kind": pymupdf.LINK_GOTO,
                        "from": pymupdf.Rect(10, target * 20, 35, target * 20 + 15),
                        "page": target,
                        "to": pymupdf.Point(45, 80),
                    }
                )
        if protected:
            pdf.save(
                path,
                encryption=pymupdf.PDF_ENCRYPT_AES_256,
                owner_pw="owner-secret",
                user_pw="reader-secret",
                permissions=pymupdf.PDF_PERM_COPY | pymupdf.PDF_PERM_ASSEMBLE,
            )
        else:
            pdf.save(path)


def _split(*args: str | Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "frpdf", "cli", "split", *map(str, args)],
        env=dict(os.environ, PYTHONUTF8="1"),
        encoding="utf-8",
        capture_output=True,
        check=False,
        timeout=40,
    )


@pytest.mark.visual
def test_split_at_bookmarks_keeps_preface_navigation_and_page_appearance(tmp_path: Path) -> None:
    source = tmp_path / "原文.pdf"
    output = tmp_path / "章节"
    _source(source)
    before = source.read_bytes()

    result = _split(source, "-o", output, "--bookmarks")
    assert result.returncode == 0, result.stderr
    parts = [output / f"原文_{start}-{end}.pdf" for start, end in ((1, 2), (3, 5), (6, 7))]
    assert result.stdout.splitlines() == [str(path) for path in parts]
    assert source.read_bytes() == before
    with pymupdf.open(source) as original:
        index = 0
        for path in parts:
            with pikepdf.Pdf.open(path, attempt_recovery=False) as structural:
                assert structural.check_pdf_syntax() == []
            with pymupdf.open(path) as part:
                assert not part.is_repaired
                for page in part:
                    reference = original[index]
                    assert page.rotation == reference.rotation
                    assert page.get_label() == reference.get_label()
                    assert page.get_text() == reference.get_text()
                    assert page.get_pixmap(dpi=144).samples == reference.get_pixmap(dpi=144).samples
                    index += 1
        assert index == original.page_count
    with pymupdf.open(parts[1]) as middle:
        assert middle.get_toc() == [[1, "One", 1], [2, "Child", 2], [1, "Same page", 1]]
        assert [link["page"] for link in middle[0].get_links()] == [1]
    with pymupdf.open(parts[2]) as last:
        assert last.get_toc() == [[1, "Two", 1]]


@pytest.mark.parametrize(
    ("mode", "intervals"),
    [
        (("--every", "3"), ((1, 3), (4, 6), (7, 7))),
        (("--ranges", "1-2,4,6-"), ((1, 2), (4, 4), (6, 7))),
        (("--each-page",), tuple((n, n) for n in range(1, 8))),
    ],
)
def test_split_groups_cli(
    tmp_path: Path, mode: tuple[str, ...], intervals: tuple[tuple[int, int], ...]
) -> None:
    source, output = tmp_path / "source.pdf", tmp_path / "parts"
    _source(source)
    result = _split(source, "-o", output, *mode)
    assert result.returncode == 0, result.stderr
    parts = [output / f"source_{start}-{end}.pdf" for start, end in intervals]
    assert result.stdout.splitlines() == [str(path) for path in parts]
    for path, (start, end) in zip(parts, intervals, strict=True):
        with pymupdf.open(path) as part:
            assert [page.get_text().strip() for page in part] == [
                f"source-{index}" for index in range(start, end + 1)
            ]


def test_split_same_stems_and_password_file(tmp_path: Path) -> None:
    first, second = tmp_path / "a" / "名.pdf", tmp_path / "b" / "名.pdf"
    first.parent.mkdir()
    second.parent.mkdir()
    _source(first, "first", count=2)
    _source(second, "second", count=2, protected=True)
    before = second.read_bytes()
    password = tmp_path / "password.txt"
    password.write_text("reader-secret\n", encoding="utf-8")
    output = tmp_path / "parts"

    result = _split(first, second, "-o", output, "--every", "2", "--password-file", f"2={password}")
    assert result.returncode == 0, result.stderr
    assert "reader-secret" not in result.stderr
    assert second.read_bytes() == before
    expected = [output / "名_1-2.pdf", output / "名_2_1-2.pdf"]
    assert result.stdout.splitlines() == [str(path) for path in expected]
    with pymupdf.open(expected[0]) as one, pymupdf.open(expected[1]) as two:
        assert one[0].get_text().strip() == "first-1"
        assert two[0].get_text().strip() == "second-1"


@pytest.mark.parametrize(
    ("options", "message"),
    [
        (("--ranges", "7"), "范围"),
        (("--ranges", "1,1-1"), "范围不能重复"),
        (("--bookmarks",), "一级书签"),
    ],
)
def test_split_errors_leave_no_partial_output(
    tmp_path: Path, options: tuple[str, ...], message: str
) -> None:
    first, second = tmp_path / "good.pdf", tmp_path / "short.pdf"
    _source(first)
    _source(second, count=2)
    output = tmp_path / "parts"

    result = _split(first, second, "-o", output, *options)
    assert result.returncode == 1
    assert message in result.stderr
    assert not output.exists()
    assert not list(tmp_path.glob(".frpdf-*"))


def test_split_refuses_an_existing_output_directory(tmp_path: Path) -> None:
    source, output = tmp_path / "source.pdf", tmp_path / "parts"
    _source(source, count=2)
    output.mkdir()
    sentinel = output / "untouched.pdf"
    sentinel.write_bytes(b"existing file")

    result = _split(source, "-o", output, "--each-page")
    assert result.returncode == 1
    assert "输出已存在" in result.stderr
    assert list(output.iterdir()) == [sentinel]
    assert sentinel.read_bytes() == b"existing file"
    assert not list(tmp_path.glob(".frpdf-*"))
