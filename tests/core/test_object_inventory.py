"""Check page object geometry and isolation against real PDF rendering."""

from pathlib import Path

import pymupdf
import pytest
from spikes.image_trial import build_curved_clip

from frpdf.core._object_inventory import inspect_page, private_paint_scope
from frpdf.core.content_stream import PaintKind
from frpdf.core.document import PdfDocument
from frpdf.core.geometry import (
    display_rect_transform,
    image_placement_matrix,
    invert_matrix,
    pdf_to_display,
    scale_about,
    transform_point,
)

_CORPUS = Path(__file__).resolve().parents[1] / "corpus" / "synthetic"


def _image(page: pymupdf.Page) -> str:
    pixels = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 2, 2), False)
    pixels.set_rect(pixels.irect, (200, 30, 40))
    pixels.set_pixel(0, 0, (30, 40, 200))
    page.insert_image(pymupdf.Rect(100, 100, 110, 110), stream=pixels.tobytes("png"))
    return page.get_images()[0][7]


def _replace_contents(page: pymupdf.Page, content: str) -> pymupdf.Page:
    pdf = page.parent
    xref = pdf.get_new_xref()
    pdf.update_object(xref, "<<>>")
    pdf.update_stream(xref, content.encode("ascii"))
    page.set_contents(xref)
    return pdf.reload_page(page)


@pytest.mark.visual
@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_crop_rotation_preserve_display_position_and_upright_image(rotation: int) -> None:
    with pymupdf.open() as document:
        page = document.new_page(width=420, height=600)
        page.set_cropbox(pymupdf.Rect(50, 80, 360, 515))
        name = _image(page)
        page.set_rotation(rotation)
        target = (80.0, 60.0, 144.0, 100.0)
        place = image_placement_matrix(page, target)
        words = " ".join(f"{value:.9g}" for value in place)
        page = _replace_contents(page, f"q {words} cm /{name} Do Q")

        to_display = pdf_to_display(page)
        anchor = (80.0, 60.0)
        native_anchor = transform_point(anchor, invert_matrix(to_display))
        native_scale = display_rect_transform(page, scale_about(2, 3, anchor))
        assert transform_point(native_anchor, native_scale) == native_anchor
        data = document.tobytes()

    with PdfDocument.from_bytes(data) as working:
        page = working._pdf[0]
        _, (image,) = inspect_page(page, 7)
        assert page.rotation == rotation and working._pdf.journal_position() == (0, 0)
        assert image.kind is PaintKind.IMAGE and image.editable
        assert image.bbox == image.visible_bbox == target and image.revision == 7
        pixels = page.get_pixmap()
        assert pixels.pixel(86, 66) == (30, 40, 200)
        assert pixels.pixel(138, 94) == (200, 30, 40)
        assert pixels.pixel(79, 66) == (255, 255, 255)


def test_form_is_atomic_and_direct_image_matches_past_nested_image() -> None:
    with pymupdf.open() as source, pymupdf.open() as document:
        _image(source.new_page(width=200, height=200))
        page = document.new_page(width=300, height=300)
        page.show_pdf_page(pymupdf.Rect(0, 0, 200, 200), source, 0)
        _image(page)

        _, objects = inspect_page(page, 0)
        assert len(page.get_image_info()) == 2
        assert [item.kind for item in objects] == [PaintKind.FORM, PaintKind.IMAGE]
        assert objects[0].editable
        assert not objects[1].editable  # Native occurrences have the same complete affine.
        page = _replace_contents(
            page, page.read_contents().decode().replace("100 190 cm", "220 190 cm")
        )
        _, objects = inspect_page(page, 0)
        assert all(item.editable for item in objects)


def test_form_with_rank_one_intrinsic_matrix_is_read_only() -> None:
    with pymupdf.open() as source, pymupdf.open() as document:
        source.new_page(width=100, height=100).draw_rect((0, 0, 100, 100), fill=(1, 0, 0))
        page = document.new_page(width=300, height=300)
        page.show_pdf_page(pymupdf.Rect(0, 100, 100, 200), source, 0)
        xref = next(xref for xref, _, invoker, _ in page.get_xobjects() if invoker == 0)
        document.xref_set_key(xref, "Matrix", "[1 1 1 1 0 0]")
        page = document.reload_page(page)

        _, (form,) = inspect_page(page, 0)
        assert form.kind is PaintKind.FORM and form.xref == xref and not form.editable
        assert form.reason == "对象变换矩阵不可逆"


def test_only_dedicated_curved_clip_can_move() -> None:
    with pymupdf.open(stream=build_curved_clip()) as document:
        page = document[0]
        parsed, (image,) = inspect_page(page, 0)
        assert image.editable
        assert private_paint_scope(parsed, image.paints[0], require_clip=True) is not None

        original = page.read_contents().decode()
        name = page.get_images()[0][7]
        page = _replace_contents(page, original.rsplit("Q", 1)[0] + f" /{name} Do Q")
        parsed, images = inspect_page(page, 0)
        assert len(images) == 2 and all(not item.editable for item in images)
        assert all(item.reason == "对象带有复杂裁剪，不能安全编辑" for item in images)
        assert all(
            private_paint_scope(parsed, item.paints[0], require_clip=True) is None
            for item in images
        )


def test_text_clip_and_path_crossing_graphics_scope_are_read_only() -> None:
    with pymupdf.open() as document:
        page = document.new_page(width=300, height=300)
        page.insert_text((10, 50), "HELLO")
        name = _image(page)
        page = _replace_contents(
            page,
            f"q BT /helv 20 Tf 7 Tr 30 80 Td (Clip) Tj ET 40 0 0 40 10 50 cm /{name} Do Q "
            "10 180 m q 80 180 l 2 w S Q",
        )
        parsed, (image, path) = inspect_page(page, 0)
        assert image.reason == "对象受文字裁剪限制"
        assert not path.editable and path.paints[0].interleaved
        assert private_paint_scope(parsed, path.paints[0]) is None


def test_vector_group_uses_individual_private_scopes_and_leaves_background_separate() -> None:
    with pymupdf.open() as document:
        page = document.new_page(width=300, height=120)
        page.draw_rect(page.rect, fill=(0.9, 0.9, 0.9), color=None)
        page.draw_rect((120, 10, 140, 30), fill=(1, 0, 0), color=None)
        page.draw_rect((142, 10, 160, 30), fill=(0, 0, 1), color=None)
        page.draw_line((195, 40), (245, 40), width=4)
        page.set_rotation(90)
        data = document.tobytes()

    with PdfDocument.from_bytes(data) as working:
        page = working._pdf[0]
        parsed, (background, group, line) = inspect_page(page, 0)
        assert page.rotation == 90 and working._pdf.journal_position() == (0, 0)
        assert background.is_background and background.editable
        assert group.editable and len(group.paints) == 2
        assert group.bbox == (90.0, 120.0, 110.0, 160.0)
        assert line.editable and line.bbox == (78.0, 193.0, 82.0, 247.0)
        assert all(private_paint_scope(parsed, paint) is not None for paint in group.paints)


def test_clipped_image_retains_uncut_and_visible_bounds() -> None:
    with pymupdf.open(_CORPUS / "clipped_image.pdf") as document:
        parsed, (image,) = inspect_page(document[0], 0)
        assert image.editable
        assert image.bbox == (80.0, 80.0, 320.0, 320.0)
        assert image.visible_bbox == (140.0, 140.0, 260.0, 260.0)
        assert private_paint_scope(parsed, image.paints[0], require_clip=True) is not None


def test_image_with_full_page_bbox_but_uncovered_corners_is_not_background() -> None:
    with pymupdf.open() as document:
        page = document.new_page(width=200, height=200)
        name = _image(page)
        page = _replace_contents(page, f"q 100 100 -100 100 100 0 cm /{name} Do Q")
        _, (image,) = inspect_page(page, 0)
        assert image.editable and image.bbox == (0.0, 0.0, 200.0, 200.0)
        assert not image.is_background
