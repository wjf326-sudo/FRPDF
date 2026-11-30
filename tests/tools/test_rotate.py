"""Test batch rotation using real CLI workers and freshly opened outputs."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pikepdf
import pymupdf
import pytest

_ATTACHMENT = b"catalog attachment kept by page rotation"
_XMP = (
    '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
    '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
    '<rdf:Description xmlns:xmp="http://ns.adobe.com/xap/1.0/" rdf:about="" '
    'xmp:CreatorTool="FRPDF rotation test"/>'
    "</rdf:RDF></x:xmpmeta>"
)


def _make_source(
    path: Path, *, count: int = 4, marker: str = "source", encrypted: bool = False
) -> None:
    with pymupdf.open() as pdf:
        for index in range(count):
            page = pdf.new_page(width=280 + index * 10, height=410)
            page.draw_rect(pymupdf.Rect(30, 28, 90 + index, 54), fill=(0, 0.5, 1))
            page.insert_text((70, 115), f"{marker}-{index + 1}")
            page.set_rotation(90 * index)
        pdf.set_page_labels([{"startpage": 0, "prefix": "PAGE-", "style": "D", "firstpagenum": 8}])
        pdf.set_toc([[1, "First bookmark", 1], [2, "Last bookmark", count]])
        pdf.set_metadata({"title": "Rotation catalog", "author": "FRPDF"})
        pdf.set_xml_metadata(_XMP)
        pdf.embfile_add("catalog.txt", _ATTACHMENT)
        if encrypted:
            pdf.save(
                path,
                encryption=pymupdf.PDF_ENCRYPT_AES_256,
                user_pw="reader-secret",
                owner_pw="owner-secret",
                permissions=pymupdf.PDF_PERM_MODIFY | pymupdf.PDF_PERM_ASSEMBLE,
            )
        else:
            pdf.save(path)
    if not encrypted:
        with pikepdf.Pdf.open(path, allow_overwriting_input=True) as saved:
            saved.Root.PageMode = pikepdf.Name.UseOutlines
            saved.save(path)


def _rotate(*args: str | Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "frpdf", "cli", "rotate", *map(str, args)],
        env=dict(os.environ, PYTHONUTF8="1"),
        encoding="utf-8",
        capture_output=True,
        check=False,
        timeout=35,
    )


@pytest.mark.visual
@pytest.mark.parametrize(
    ("angle", "selection", "rotations"),
    [
        ("180", (), (180, 270, 0, 90)),
        ("90", ("--odd",), (90, 90, 270, 270)),
        ("270", ("--even",), (0, 0, 180, 180)),
        ("90", ("--pages", "2-3"), (0, 180, 270, 270)),
    ],
)
def test_rotation_selection_is_additive_and_preserves_the_catalog(
    tmp_path: Path, angle: str, selection: tuple[str, ...], rotations: tuple[int, ...]
) -> None:
    source, output = tmp_path / "原文.pdf", tmp_path / "旋转.pdf"
    _make_source(source)
    before = source.read_bytes()
    result = _rotate(source, "-o", output, "--angle", angle, *selection)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [str(output)]
    assert source.read_bytes() == before
    with pymupdf.open(source) as reference, pymupdf.open(output) as actual:
        assert not actual.is_repaired
        assert actual.get_toc() == reference.get_toc()
        assert actual.metadata["title"] == reference.metadata["title"] == "Rotation catalog"
        assert actual.get_xml_metadata() == reference.get_xml_metadata()
        assert "FRPDF rotation test" in actual.get_xml_metadata()
        assert actual.embfile_get("catalog.txt") == _ATTACHMENT
        assert actual.xref_get_key(actual.pdf_catalog(), "PageMode") == ("name", "/UseOutlines")
        assert [page.rotation for page in actual] == list(rotations)
        for page, source_page, expected in zip(actual, reference, rotations, strict=True):
            source_page.set_rotation(expected)
            assert page.get_label() == source_page.get_label()
            assert page.get_text() == source_page.get_text()
            assert page.get_pixmap(dpi=108).samples == source_page.get_pixmap(dpi=108).samples
    with pikepdf.Pdf.open(output, attempt_recovery=False) as pdf:
        assert pdf.check_pdf_syntax() == []


def test_rotation_preserves_original_passwords_and_permissions(tmp_path: Path) -> None:
    source, output = tmp_path / "encrypted.pdf", tmp_path / "rotated.pdf"
    _make_source(source, encrypted=True)
    before = source.read_bytes()
    secret = tmp_path / "pass.txt"
    secret.write_text("reader-secret\n", encoding="utf-8")

    result = _rotate(source, "-o", output, "--angle", "90", "--password-file", f"1={secret}")
    assert result.returncode == 0, result.stderr
    assert "reader-secret" not in result.stderr
    assert source.read_bytes() == before
    with pytest.raises(pikepdf.PasswordError):
        pikepdf.Pdf.open(output, attempt_recovery=False)
    with (
        pikepdf.Pdf.open(source, password="reader-secret", attempt_recovery=False) as original,
        pikepdf.Pdf.open(output, password="reader-secret", attempt_recovery=False) as rotated,
        pikepdf.Pdf.open(output, password="owner-secret", attempt_recovery=False) as owner,
    ):
        assert rotated.is_encrypted and rotated.encryption.R == original.encryption.R
        assert rotated.encryption.P == original.encryption.P
        assert owner.owner_password_matched and rotated.user_password_matched
        assert rotated.check_pdf_syntax() == []
        assert [int(page.obj.Rotate) for page in rotated.pages] == [90, 180, 270, 0]


def test_rotation_batch_deduplicates_names_and_publishes_atomically(tmp_path: Path) -> None:
    first, second = tmp_path / "one" / "same.pdf", tmp_path / "two" / "same.pdf"
    first.parent.mkdir()
    second.parent.mkdir()
    _make_source(first, marker="first")
    _make_source(second, count=2, marker="second")
    before = (first.read_bytes(), second.read_bytes())
    output = tmp_path / "batch"

    failed = _rotate(first, second, "-o", output, "--angle", "90", "--pages", "3")
    assert failed.returncode == 1
    assert "范围" in failed.stderr
    assert not output.exists()
    assert not list(tmp_path.glob(".frpdf-*"))

    result = _rotate(first, second, "-o", output, "--angle", "90")
    assert result.returncode == 0, result.stderr
    expected = [output / "same_rotated.pdf", output / "same_2_rotated.pdf"]
    assert result.stdout.splitlines() == [str(path) for path in expected]
    with pymupdf.open(expected[0]) as one, pymupdf.open(expected[1]) as two:
        assert one[0].get_text().strip() == "first-1" and one[0].rotation == 90
        assert two[0].get_text().strip() == "second-1" and two[0].rotation == 90
    assert (first.read_bytes(), second.read_bytes()) == before


def test_rotation_only_replaces_an_output_when_requested(tmp_path: Path) -> None:
    source, output = tmp_path / "source.pdf", tmp_path / "existing.pdf"
    _make_source(source, count=1)
    output.write_bytes(b"existing")
    unapproved = _rotate(source, "-o", output, "--angle", "90")
    assert unapproved.returncode == 1
    assert output.read_bytes() == b"existing"

    result = _rotate(source, "-o", output, "--angle", "90", "--overwrite")
    assert result.returncode == 0, result.stderr
    with pymupdf.open(output) as pdf:
        assert pdf[0].rotation == 90
    assert not list(tmp_path.glob(".frpdf-*"))
