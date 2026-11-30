"""Verify rendered and native image outputs from the real to-images CLI."""

from __future__ import annotations

import os
import subprocess
import sys
from io import BytesIO
from pathlib import Path

import pikepdf
import pymupdf
import pytest
from PIL import Image


def _convert(*args: Path | str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "frpdf", "cli", "to-images", *map(str, args)],
        env=dict(os.environ, PYTHONUTF8="1"),
        capture_output=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )


def _source(path: Path) -> None:
    with pymupdf.open() as pdf:
        for width, height, rotation in ((110, 80, 0), (84, 100, 90), (60, 73, 0)):
            page = pdf.new_page(width=width, height=height)
            page.draw_rect(pymupdf.Rect(12, 15, 50, 65), fill=(0.8, 0.2, 0.1))
            page.set_rotation(rotation)
        pdf.save(path)


@pytest.mark.visual
def test_convert_png_preserves_selected_page_pixels_and_rotation(tmp_path: Path) -> None:
    source, output = tmp_path / "原文.pdf", tmp_path / "图片"
    _source(source)
    original = source.read_bytes()

    result = _convert(source, "--pages", "2-3", "--dpi", "144", "-o", output)
    assert result.returncode == 0, result.stderr
    paths = [Path(line) for line in result.stdout.splitlines()]
    assert [path.name for path in paths] == ["原文_2.png", "原文_3.png"]
    assert source.read_bytes() == original
    with pymupdf.open(source) as pdf:
        for path, index in zip(paths, (1, 2), strict=True):
            pixmap = pdf[index].get_pixmap(dpi=144)
            with Image.open(path) as image:
                assert image.size == (pixmap.width, pixmap.height)
                assert image.tobytes() == pixmap.samples
                assert image.info["dpi"][0] == pytest.approx(144, abs=0.1)


@pytest.mark.visual
def test_convert_tiff_frames_and_centered_long_png(tmp_path: Path) -> None:
    source = tmp_path / "source.pdf"
    tiff_dir, long_dir = tmp_path / "tiff", tmp_path / "long"
    _source(source)

    tiff = _convert(source, "--multipage", "--dpi", "72", "-o", tiff_dir)
    long = _convert(source, "--long", "--dpi", "72", "-o", long_dir)
    assert tiff.returncode == 0, tiff.stderr
    assert long.returncode == 0, long.stderr
    with pymupdf.open(source) as pdf:
        pixmaps = [page.get_pixmap(dpi=72) for page in pdf]

    with Image.open(tiff_dir / "source.tiff") as image:
        assert image.n_frames == 3
        for index, pixmap in enumerate(pixmaps):
            image.seek(index)
            assert image.size == (pixmap.width, pixmap.height)
            assert image.tobytes() == pixmap.samples

    with Image.open(long_dir / "source_long.png") as canvas:
        assert canvas.size == (110, 237)
        top = 0
        for pixmap in pixmaps:
            left = (canvas.width - pixmap.width) // 2
            with canvas.crop((left, top, left + pixmap.width, top + pixmap.height)) as image:
                assert image.tobytes() == pixmap.samples
            if left > 0:
                assert canvas.getpixel((0, top + 20)) == (255, 255, 255)
            top += pixmap.height


def test_jpg_rectangles_and_oversized_long_rejection(tmp_path: Path) -> None:
    source = tmp_path / "source.pdf"
    _source(source)
    output = tmp_path / "jpg"
    result = _convert(source, "--format", "jpeg", "--dpi", "72", "--pages", "1", "-o", output)
    assert result.returncode == 0, result.stderr
    with Image.open(output / "source_1.jpg") as image:
        assert image.format == "JPEG" and image.size == (110, 80)

    tall = tmp_path / "tall.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page(width=20, height=33_000)
        pdf.new_page(width=20, height=33_000)
        pdf.save(tall)
    output = tmp_path / "tall-output"
    result = _convert(tall, "--format", "jpg", "--long", "--dpi", "72", "-o", output)
    assert result.returncode == 1
    assert "65500" in result.stderr
    assert not output.exists()
    assert not list(tmp_path.glob(".frpdf-*"))


def test_extract_embedded_shared_jpeg_and_inline_image(tmp_path: Path) -> None:
    native = tmp_path / "native.pdf"
    inline = Path(__file__).resolve().parents[1] / "corpus" / "synthetic" / "inline_image.pdf"
    with BytesIO() as payload, Image.new("RGB", (8, 5), (180, 80, 23)) as image:
        image.save(payload, format="JPEG", quality=75)
        jpeg = payload.getvalue()
    with pymupdf.open() as pdf:
        placement = pymupdf.Rect(20, 20, 100, 70)
        xref = pdf.new_page().insert_image(placement, stream=jpeg)
        pdf.new_page().insert_image(placement, xref=xref)
        pdf.save(native)

    output = tmp_path / "嵌入图片"
    result = _convert(native, inline, "--embedded", "-o", output)
    assert result.returncode == 0, result.stderr
    paths = [Path(line) for line in result.stdout.splitlines()]
    assert [path.name for path in paths] == ["native_p1_img1.jpg", "inline_image_p1_img1.png"]
    assert paths[0].read_bytes() == jpeg
    with Image.open(paths[1]) as image:
        assert image.size == (4, 4)
    assert len(list(output.iterdir())) == 2


def test_extract_distinct_jpeg_streams_even_with_identical_pixels(tmp_path: Path) -> None:
    source, output = tmp_path / "same-pixels.pdf", tmp_path / "embedded"
    encoded = []
    for marker in (b"page image", b"nested Form image", b"unused resource"):
        with BytesIO() as payload, Image.new("RGB", (4, 3), (100, 130, 165)) as image:
            image.save(payload, format="JPEG", comment=marker)
            encoded.append(payload.getvalue())
    with pikepdf.Pdf.new() as pdf:
        page = pdf.add_blank_page(page_size=(230, 200))
        images = [
            pdf.make_stream(
                data,
                Type=pikepdf.Name.XObject,
                Subtype=pikepdf.Name.Image,
                Width=4,
                Height=3,
                ColorSpace=pikepdf.Name.DeviceRGB,
                BitsPerComponent=8,
                Filter=pikepdf.Name.DCTDecode,
            )
            for data in encoded
        ]
        form = pdf.make_stream(
            b"q 72 0 0 60 127 70 cm /A Do Q",
            Type=pikepdf.Name.XObject,
            Subtype=pikepdf.Name.Form,
            BBox=pikepdf.Array([0, 0, 230, 200]),
            Resources=pikepdf.Dictionary(XObject=pikepdf.Dictionary(A=images[1])),
        )
        page.Resources = pikepdf.Dictionary(
            XObject=pikepdf.Dictionary(A=images[0], Unused=images[2], Group=form)
        )
        page.Contents = pdf.make_stream(b"q 72 0 0 60 25 70 cm /A Do Q /Group Do")
        pdf.save(source)

    result = _convert(source, "--embedded", "-o", output)
    assert result.returncode == 0, result.stderr
    paths = [Path(line) for line in result.stdout.splitlines()]
    assert [path.read_bytes() for path in paths] == encoded[:2]


@pytest.mark.parametrize("named_colorspace", [False, True])
def test_extract_inline_image_with_two_pixel_edge(tmp_path: Path, named_colorspace: bool) -> None:
    source, output = tmp_path / "tiny.pdf", tmp_path / "embedded"
    pixels = bytes((1, 30, 200, 12, 128, 24, 50, 8, 29, 4, 129, 70, 90, 70, 40, 150, 5, 32))
    with pikepdf.Pdf.new() as pdf:
        page = pdf.add_blank_page(page_size=(110, 100))
        if named_colorspace:
            page.Resources.ColorSpace = pikepdf.Dictionary(AuditRGB=pikepdf.Name.DeviceRGB)
        page.Contents = pdf.make_stream(
            b"q 90 0 0 60 10 15 cm BI /W 3 /H 2 /CS "
            + (b"/AuditRGB" if named_colorspace else b"/RGB")
            + b" /BPC 8 /F /AHx ID "
            + pixels.hex().encode("ascii")
            + b"> EI Q"
        )
        pdf.save(source)

    result = _convert(source, "--embedded", "-o", output)
    assert result.returncode == 0, result.stderr
    with Image.open(output / "tiny_p1_img1.png") as image:
        assert image.size == (3, 2)
        assert image.tobytes() == pixels
