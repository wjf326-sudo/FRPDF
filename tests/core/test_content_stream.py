"""Independent checks for PDF graphics state, object boundaries, and unparse."""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest

from frpdf.core.content_stream import (
    ContentStreamError,
    PaintKind,
    XObjectResource,
    parse_content_stream,
    parse_page_contents,
    serialize_content_stream,
)
from frpdf.core.geometry import display_to_pdf_matrix

CORPUS = Path(__file__).resolve().parents[1] / "corpus" / "synthetic"
IMAGE = XObjectResource(xref=11, kind=PaintKind.IMAGE)


def test_nested_graphics_states_preserve_matrix_order_and_inherited_clip() -> None:
    result = parse_content_stream(
        b"q 2 0 0 3 10 20 cm 0 0 5 4 re W* n /I Do q 0 1 -1 0 4 5 cm /I Do Q /I Do Q /I Do",
        {"I": IMAGE},
    )
    assert len(result.instructions) == 13 and len(result.scopes) == 2
    assert [item.kind for item in result.objects] == [PaintKind.IMAGE] * 4
    assert [(item.start, item.stop) for item in result.objects] == [
        (5, 6),
        (8, 9),
        (10, 11),
        (12, 13),
    ]
    assert {(item.name, item.xref) for item in result.objects} == {("I", 11)}

    outer, inner, restored, outside = result.objects
    assert outer.ctm == restored.ctm == pytest.approx((2, 0, 0, 3, 10, 20))
    assert inner.ctm == pytest.approx((0, 3, -2, 0, 18, 35))
    assert outside.ctm == pytest.approx((1, 0, 0, 1, 0, 0))
    assert outer.bbox == restored.bbox == pytest.approx((10, 20, 12, 23))
    assert inner.bbox == pytest.approx((16, 35, 18, 38))
    assert outside.bbox == pytest.approx((0, 0, 1, 1))
    assert [item.scope_starts for item in result.objects] == [(0,), (0, 6), (0,), ()]

    (clip,) = result.clips
    assert (clip.start, clip.stop, clip.operator, clip.scope_start) == (2, 5, "W*", 0)
    assert clip.bbox == pytest.approx((10, 20, 20, 32))
    assert outer.clips == inner.clips == restored.clips == (clip,)
    assert outside.clips == ()


def test_form_is_atomic_and_resolved_bbox_includes_the_form_matrix() -> None:
    form = XObjectResource(
        xref=21, kind=PaintKind.FORM, bbox=(-2, -1, 3, 4), matrix=(1, 0, 0, 1, 6, 9)
    )
    result = parse_content_stream(b"q 2 0 0 3 10 20 cm /F Do Q /Missing Do", {"F": form})
    known, unknown = result.objects
    assert (known.kind, known.name, known.xref, known.start, known.stop) == (
        PaintKind.FORM,
        "F",
        21,
        2,
        3,
    )
    assert known.ctm == pytest.approx((2, 0, 0, 3, 10, 20))
    assert known.bbox == pytest.approx((18, 44, 28, 59))
    assert unknown.kind is PaintKind.UNKNOWN_XOBJECT and unknown.name == "Missing"
    assert unknown.xref is None and unknown.bbox is None


def test_text_clip_is_applied_after_et_and_restored_by_q_scope() -> None:
    result = parse_content_stream(
        b"q 0 0 80 90 re W n /I Do BT /F1 12 Tf 7 Tr (Mask) Tj ET "
        b"0 0 m 10 0 l 10 15 l h S /I Do Q /I Do",
        {"I": IMAGE},
    )
    assert [item.kind for item in result.objects] == [
        PaintKind.IMAGE,
        PaintKind.PATH,
        PaintKind.IMAGE,
        PaintKind.IMAGE,
    ]
    path_clip, text_clip = result.clips
    assert path_clip.operator == "W" and path_clip.bbox == pytest.approx((0, 0, 80, 90))
    assert text_clip.operator == "Tr" and text_clip.bbox is None
    assert path_clip.scope_start == text_clip.scope_start == 0
    first, path, inside, outside = result.objects
    assert first.clips == (path_clip,)
    assert path.clips == inside.clips == (path_clip, text_clip)
    assert outside.clips == ()
    assert (path.start, path.stop) == (10, 15)
    assert path.bbox == pytest.approx((0, 0, 10, 15))


def test_open_path_marks_interleaved_image_without_absorbing_its_invocation() -> None:
    result = parse_content_stream(b"0 0 m 8 0 l /I Do 8 9 l S", {"I": IMAGE})
    objects = {paint.kind: paint for paint in result.objects}
    assert set(objects) == {PaintKind.IMAGE, PaintKind.PATH}

    image, path = objects[PaintKind.IMAGE], objects[PaintKind.PATH]
    assert (image.start, image.stop, image.name, image.xref) == (2, 3, "I", 11)
    assert (path.start, path.stop) == (0, 5)
    assert path.interleaved
    assert path.bbox == pytest.approx((0, 0, 8, 9))


@pytest.mark.parametrize("source", [b"Q", b"q /I Do", b"q q Q", b"q Q Q"])
def test_unbalanced_graphics_state_is_rejected(source: bytes) -> None:
    with pytest.raises(ContentStreamError):
        parse_content_stream(source, {"I": IMAGE})


@pytest.mark.parametrize(
    "source",
    [
        b"1 2",
        b"BI /W 1 /H 1 /CS /G /BPC 8 ID A",
        b"2 BT ET",
        b"1 1 2 2 re 1 W n",
        b"1 1 2 2 re 8 S",
        b"BT 7 Tr 1 (Mask) Tj ET",
    ],
)
def test_lost_tokens_and_invalid_operands_abort_parsing(source: bytes) -> None:
    with pytest.raises(ContentStreamError):
        parse_content_stream(source)


def test_legacy_name_bytes_roundtrip_without_a_false_resource_match() -> None:
    parsed = parse_content_stream(b"/R#e9 Do", {"R#e9": IMAGE})
    (unknown,) = parsed.objects
    assert unknown.kind is PaintKind.UNKNOWN_XOBJECT and unknown.xref is None
    output = serialize_content_stream(parsed.instructions)
    assert output.startswith(b"/R") and output.lower() == b"/r#e9 do"
    assert parse_content_stream(output).objects == parsed.objects


def _painted_image(raw: bytes) -> tuple[bytes, int]:
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=120, height=100)
        stream = pdf.get_new_xref()
        pdf.update_object(stream, "<<>>")
        pdf.update_stream(stream, raw)
        page.set_contents(stream)
        (image,) = page.get_image_info(xrefs=True)
        return page.get_pixmap(dpi=144).samples, image["xref"]


def test_inline_image_payload_survives_serialization_and_real_render() -> None:
    rgb = b"\x00\x80\xff\x1f\r\n\x20\xfe\x00\xff\x00\x10"
    source = b"q 40 0 0 38 20 23 cm BI /W 2 /H 2 /CS /RGB /BPC 8 ID\n" + rgb + b"\nEI Q"
    parsed = parse_content_stream(source)
    (inline,) = parsed.objects
    assert inline.kind is PaintKind.INLINE_IMAGE and inline.xref is None
    assert (inline.start, inline.stop) == (2, 3)
    assert inline.ctm == pytest.approx((40, 0, 0, 38, 20, 23))
    assert inline.bbox == pytest.approx((20, 23, 60, 61))

    encoded = serialize_content_stream(parsed.instructions)
    assert rgb in encoded
    replay = parse_content_stream(encoded)
    assert replay.objects == parsed.objects
    assert serialize_content_stream(replay.instructions) == encoded
    actual, xref = _painted_image(source)
    assert xref == 0 and _painted_image(encoded) == (actual, 0)
    assert actual != bytes([255]) * len(actual)


def test_real_shared_images_match_native_pdf_geometry_without_mutating_document() -> None:
    with pymupdf.open(CORPUS / "shared_image.pdf") as pdf:
        streams = tuple(page.read_contents() for page in pdf)
        page_dicts = tuple(pdf.xref_object(page.xref) for page in pdf)
        original = tuple(page.get_pixmap(dpi=96).samples for page in pdf)
        xrefs = set()
        boxes = set()
        for page in pdf:
            parsed = parse_page_contents(page)
            (paint,) = [item for item in parsed.objects if item.kind is PaintKind.IMAGE]
            (native,) = page.get_image_info(xrefs=True)
            assert paint.xref == native["xref"] and paint.xref > 0
            expected = pymupdf.Rect(native["bbox"]) * display_to_pdf_matrix(page)
            assert paint.bbox == pytest.approx(tuple(expected), abs=0.01)
            xrefs.add(paint.xref)
            boxes.add(paint.bbox)

        assert len(xrefs) == 1 and len(boxes) == 2
        assert tuple(page.read_contents() for page in pdf) == streams
        assert tuple(pdf.xref_object(page.xref) for page in pdf) == page_dicts
        assert tuple(page.get_pixmap(dpi=96).samples for page in pdf) == original
