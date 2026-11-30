"""Validate the compression CLI, rendered output, and independent cleanup options."""

from __future__ import annotations

import io
import os
import subprocess
import sys
from pathlib import Path

import pikepdf
import pymupdf
import pytest
from PIL import Image

_SCRIPT = "FRPDF_TEST_SCRIPT"
_ATTACHMENT = b"FRPDF_TEST_ATTACHMENT"
_RECT = pymupdf.Rect(20, 20, 164, 164)


def _make_source(path: Path, *, encrypted: bool = False) -> None:
    gray = Image.effect_noise((720, 720), 60)
    image = io.BytesIO()
    Image.merge("RGB", (gray, Image.new("L", gray.size, 24), gray)).save(image, format="PNG")
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=400, height=410)
        xref = page.insert_image(_RECT, stream=image.getvalue())
        page.draw_rect(pymupdf.Rect(280, 40, 360, 95), fill=(0, 0.6, 1))
        page.insert_text((35, 220), "Compression test text")
        page.insert_link(
            {
                "kind": pymupdf.LINK_URI,
                "from": pymupdf.Rect(30, 205, 180, 225),
                "uri": "https://example.com/compression-test",
            }
        )
        pdf.xref_set_key(page.xref, "Thumb", f"{xref} 0 R")
        pdf.set_metadata({"title": "Catalog title"})
        pdf.set_xml_metadata("<test>Compression test metadata</test>")
        pdf.embfile_add("keep.txt", _ATTACHMENT)
        pdf.xref_set_key(pdf.pdf_catalog(), "OpenAction", f"<</S/JavaScript/JS(/*{_SCRIPT}*/)>>")
        if encrypted:
            pdf.save(
                path,
                encryption=pymupdf.PDF_ENCRYPT_AES_256,
                user_pw="reader-secret",
                owner_pw="owner-secret",
                permissions=pymupdf.PDF_PERM_MODIFY,
            )
        else:
            pdf.save(path)


def _compress(*args: str | Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "frpdf", "cli", "compress", *map(str, args)],
        env=dict(os.environ, PYTHONUTF8="1"),
        encoding="utf-8",
        capture_output=True,
        check=False,
        timeout=40,
    )


@pytest.mark.visual
def test_lossless_compression_keeps_pixels_and_catalog(tmp_path: Path) -> None:
    source, output = tmp_path / "原文件.pdf", tmp_path / "无损.pdf"
    _make_source(source)
    before = source.read_bytes()
    result = _compress(source, "-o", output, "--preset", "lossless")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [str(output)]
    assert source.read_bytes() == before
    assert output.stat().st_size < len(before)
    with pymupdf.open(source) as original, pymupdf.open(output) as compressed:
        assert compressed[0].get_text() == original[0].get_text()
        assert compressed[0].get_pixmap(dpi=108).samples == original[0].get_pixmap(dpi=108).samples
        assert compressed.metadata == original.metadata
        assert compressed.get_xml_metadata() == original.get_xml_metadata()
        assert compressed.embfile_get("keep.txt") == _ATTACHMENT
        assert compressed[0].get_links()[0]["uri"] == original[0].get_links()[0]["uri"]
    with pikepdf.open(output, attempt_recovery=False) as pdf:
        assert pdf.check_pdf_syntax() == []
        assert _SCRIPT in str(pdf.Root.OpenAction.JS)


@pytest.mark.visual
@pytest.mark.parametrize(
    ("arguments", "pixels", "gray"),
    [
        (("--preset", "recommended"), 300, False),
        (("--preset", "strong"), 192, False),
        (
            (
                "--preset",
                "custom",
                "--dpi-threshold",
                "160",
                "--dpi-target",
                "110",
                "--quality",
                "73",
                "--grayscale",
            ),
            220,
            True,
        ),
    ],
)
def test_lossy_presets_resize_with_text_and_optional_grayscale(
    tmp_path: Path, arguments: tuple[str, ...], pixels: int, gray: bool
) -> None:
    source, output = tmp_path / "source.pdf", tmp_path / "compressed.pdf"
    _make_source(source)
    result = _compress(source, "-o", output, *arguments)
    assert result.returncode == 0, result.stderr
    assert output.stat().st_size < source.stat().st_size
    with pymupdf.open(output) as pdf:
        assert pdf.get_page_images(0)[0][2:4] == (pixels, pixels)
        assert pdf[0].get_text().strip() == "Compression test text"
        color = pdf[0].get_pixmap().pixel(315, 65)
        assert (len(set(color)) == 1) == gray


@pytest.mark.parametrize(
    "flag", ("--scrub-metadata", "--scrub-thumbnails", "--scrub-attachments", "--scrub-javascript")
)
def test_compression_scrubbing_only_changes_requested_content(tmp_path: Path, flag: str) -> None:
    source, output = tmp_path / "source.pdf", tmp_path / "compressed.pdf"
    _make_source(source)
    result = _compress(source, "-o", output, "--preset", "lossless", flag)
    assert result.returncode == 0, result.stderr
    with pymupdf.open(output) as pdf:
        assert (pdf.metadata["title"] == "Catalog title") == (flag != "--scrub-metadata")
        assert bool(pdf.get_xml_metadata()) == (flag != "--scrub-metadata")
        assert bool(pdf.embfile_names()) == (flag != "--scrub-attachments")
        assert (pdf.xref_get_key(pdf[0].xref, "Thumb")[0] != "null") == (
            flag != "--scrub-thumbnails"
        )
        assert pdf[0].get_links()[0]["uri"] == "https://example.com/compression-test"
    with pikepdf.open(output, attempt_recovery=False) as pdf:
        assert (_SCRIPT in str(pdf.Root.OpenAction.JS)) == (flag != "--scrub-javascript")


def test_compression_that_saves_no_space_keeps_existing_files(tmp_path: Path) -> None:
    source, output = tmp_path / "already-compact.pdf", tmp_path / "existing.pdf"
    minimal_pdf = bytearray(b"%PDF-1.4\n")
    offsets = []
    objects = (
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 100 100]>>",
    )
    for number, obj in enumerate(objects, start=1):
        offsets.append(len(minimal_pdf))
        minimal_pdf.extend(f"{number} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(minimal_pdf)
    minimal_pdf.extend(b"xref\n0 4\n0000000000 65535 f \n")
    for offset in offsets:
        minimal_pdf.extend(f"{offset:010} 00000 n \n".encode())
    minimal_pdf.extend(f"trailer\n<</Root 1 0 R/Size 4>>\nstartxref\n{xref}\n%%EOF\n".encode())
    source.write_bytes(minimal_pdf)
    before = source.read_bytes()
    output.write_bytes(b"safe existing output")

    result = _compress(source, "-o", output, "--overwrite", "--preset", "lossless")
    assert result.returncode == 0, result.stderr
    assert not result.stdout
    assert "未缩小，保留原文件" in result.stderr
    assert output.read_bytes() == b"safe existing output"
    assert source.read_bytes() == before
    assert not list(tmp_path.glob(".frpdf-*"))


def test_encrypted_compression_keeps_password_and_permissions(tmp_path: Path) -> None:
    source, output = tmp_path / "protected.pdf", tmp_path / "compressed.pdf"
    _make_source(source, encrypted=True)
    before = source.read_bytes()
    password_file = tmp_path / "pass.txt"
    password_file.write_text("reader-secret\n", encoding="utf-8")
    result = _compress(source, "-o", output, "--password-file", f"1={password_file}")
    assert result.returncode == 0, result.stderr
    assert source.read_bytes() == before
    assert "reader-secret" not in result.stderr
    with pytest.raises(pikepdf.PasswordError):
        pikepdf.open(output, attempt_recovery=False)
    with (
        pikepdf.open(source, password="reader-secret") as original,
        pikepdf.open(output, password="reader-secret", attempt_recovery=False) as compressed,
        pikepdf.open(output, password="owner-secret") as owner,
    ):
        assert compressed.encryption.R == original.encryption.R
        assert compressed.encryption.P == original.encryption.P
        assert compressed.user_password_matched and owner.owner_password_matched


def test_batch_compression_cleans_outputs_when_a_later_source_fails(tmp_path: Path) -> None:
    source = tmp_path / "source.pdf"
    missing = tmp_path / "missing.pdf"
    output = tmp_path / "compressed"
    _make_source(source)
    result = _compress(source, missing, "-o", output)
    assert result.returncode == 1
    assert not output.exists()
    assert not list(tmp_path.glob(".frpdf-*"))
