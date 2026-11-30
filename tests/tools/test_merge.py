"""Check the real merge CLI and a fresh read of its output."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pikepdf
import pymupdf
import pytest


def _source(path: Path, marker: str, *, protected: bool = False, copy_allowed: bool = True) -> None:
    with pymupdf.open() as pdf:
        for index in range(4):
            page = pdf.new_page(width=300, height=400)
            page.draw_rect(pymupdf.Rect(40, 80, 100 + index * 20, 124), fill=(0, 0.5, 1))
            page.insert_text((40, 60), f"{marker}-{index + 1}")
            if index == 3:
                page.set_rotation(90)
        pdf.set_page_labels([{"startpage": 0, "prefix": f"{marker}-", "style": "D"}])
        pdf.set_toc([[1, "Start", 1], [2, "Child", 2], [1, "Last", 4]])
        last = pdf.get_toc(simple=False)[2][3]["xref"]
        pdf.xref_set_key(last, "A/D", f"[{pdf.page_xref(3)} 0 R /FitR 12 24 144 170]")
        if protected:
            permissions = pymupdf.PDF_PERM_COPY | pymupdf.PDF_PERM_ASSEMBLE if copy_allowed else 0
            pdf.save(
                path,
                encryption=pymupdf.PDF_ENCRYPT_AES_256,
                owner_pw="owner-key",
                user_pw="user-key",
                permissions=permissions,
            )
        else:
            pdf.save(path)


def _merge(*args: str | Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "frpdf", "cli", "merge", *map(str, args)],
        env=dict(os.environ, PYTHONUTF8="1"),
        encoding="utf-8",
        capture_output=True,
        check=False,
        timeout=30,
    )


@pytest.mark.visual
def test_merge_ranges_bookmarks_rotation_labels_and_pixels(tmp_path: Path) -> None:
    first, second, output = (tmp_path / name for name in ("第一份.pdf", "第二份.pdf", "合并.pdf"))
    _source(first, "A")
    _source(second, "B")

    result = _merge(
        first, second, "-o", output, "--pages", "1=2,4", "--pages", "2=1-2", "--file-bookmarks"
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [str(output)]
    with pymupdf.open(first) as a, pymupdf.open(second) as b, pymupdf.open(output) as merged:
        assert not merged.is_repaired
        assert [page.get_label() for page in merged] == ["A-2", "A-4", "B-1", "B-2"]
        assert merged.get_toc() == [
            [1, first.stem, 1],
            [2, "Child", 1],
            [2, "Last", 2],
            [1, second.stem, 3],
            [2, "Start", 3],
            [3, "Child", 4],
        ]
        assert [page.rotation for page in merged] == [0, 90, 0, 0]
        for page, reference in zip(merged, (a[1], a[3], b[0], b[1]), strict=True):
            assert page.get_text() == reference.get_text()
            assert page.get_pixmap(dpi=144).samples == reference.get_pixmap(dpi=144).samples
    with pikepdf.Pdf.open(output, attempt_recovery=False) as pdf:
        assert pdf.check_pdf_syntax() == []
        last = pdf.Root.Outlines.First.First.Next
        assert last.A.D[0].objgen == pdf.pages[1].obj.objgen
        assert list(last.A.D[1:]) == [pikepdf.Name.FitR, 12, 24, 144, 170]


def test_merge_opens_a_protected_file_and_keeps_inputs_unchanged(tmp_path: Path) -> None:
    first, second, output = (tmp_path / name for name in ("A.pdf", "B.pdf", "merged.pdf"))
    _source(first, "A")
    _source(second, "B", protected=True)
    secret = tmp_path / "password.txt"
    secret.write_text("user-key\n", encoding="utf-8")
    before = second.read_bytes()

    result = _merge(first, second, "-o", output, "--password-file", f"2={secret}")
    assert result.returncode == 0, result.stderr
    assert "user-key" not in result.stderr
    assert second.read_bytes() == before
    with pymupdf.open(output) as document:
        assert document.page_count == 8
        assert not document.is_repaired
        assert document[4].get_text().strip() == "B-1"
        assert document.get_toc()[-1] == [1, "Last", 8]


@pytest.mark.parametrize(
    ("secret_text", "copy_allowed", "message"),
    [
        (None, True, "需要打开密码"),
        ("wrong", True, "密码不正确"),
        ("user-key", False, "权限禁止复制"),
    ],
)
def test_merge_rejects_protection_errors_without_replacing_output(
    tmp_path: Path, secret_text: str | None, copy_allowed: bool, message: str
) -> None:
    first, second, output = (tmp_path / name for name in ("A.pdf", "B.pdf", "existing.pdf"))
    _source(first, "A")
    _source(second, "B", protected=True, copy_allowed=copy_allowed)
    output.write_bytes(b"existing destination")
    extra = []
    if secret_text is not None:
        secret = tmp_path / "password.txt"
        secret.write_text(secret_text, encoding="utf-8")
        extra = ["--password-file", f"2={secret}"]

    result = _merge(first, second, "-o", output, "--overwrite", *extra)
    assert result.returncode == 1
    assert message in result.stderr
    assert output.read_bytes() == b"existing destination"
    assert not list(tmp_path.glob(".frpdf-*"))
