"""Verify object operations through the public editor API and native PDF history."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from io import BytesIO
from pathlib import Path

import pymupdf
import pytest
from PIL import Image

from frpdf.core import objects
from frpdf.core.content_stream import Instruction, PaintKind, parse_content_stream
from frpdf.core.document import PdfDocument
from frpdf.core.geometry import Rect
from frpdf.core.objects import EditResult, ObjectEditError, PageObject


def _asset(size: tuple[int, int], color: str, format: str = "JPEG") -> bytes:
    with BytesIO() as output:
        Image.new("RGB", size, color).save(output, format, quality=93)
        return output.getvalue()


def _shared_pdf() -> tuple[bytes, bytes]:
    original = _asset((40, 20), "#ac5028")
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=300, height=230)
        xref = page.insert_image((40, 40, 120, 80), stream=original)
        page.insert_image((100, 110, 180, 150), xref=xref)
        page.draw_rect((205, 95, 255, 152), color=(0.1, 0.3, 0.5), fill=(0.7, 0.8, 0.9))
        peer = pdf.new_page(width=300, height=230)
        peer.insert_image((40, 40, 120, 80), xref=xref)
        return pdf.tobytes(), original


def _images(document: PdfDocument, page: int) -> list[PageObject]:
    return [item for item in objects.list_objects(document, page) if item.kind == PaintKind.IMAGE]


def _raster(document: PdfDocument) -> tuple[bytes, ...]:
    return tuple(document.render(index, 2.0).samples for index in range(document.page_count))


@pytest.mark.visual
def test_setting_bounds_moves_and_resizes_in_one_history_step(tmp_path: Path) -> None:
    source, _ = _shared_pdf()
    with PdfDocument.from_bytes(source) as document:
        selected = _images(document, 0)[0]
        old = _raster(document)
        assert not objects.set_object_bounds(document, selected, selected.bbox).pages
        for invalid in ((4, 3, 4, 6), (4, 3, 6, 2), (float("nan"), 0, 12, 12)):
            with pytest.raises(ObjectEditError, match="对象边界"):
                objects.set_object_bounds(document, selected, invalid)
        assert not document.is_dirty and not document.can_undo

        bounds = (145.0, 32.0, 185.0, 92.0)
        result = objects.set_object_bounds(document, selected, bounds)
        assert result.pages == (0,)
        assert _images(document, 0)[0].bbox == pytest.approx(bounds, abs=0.02)
        new = _raster(document)
        assert new[0] != old[0] and new[1] == old[1]
        with pytest.raises(ObjectEditError, match="页面已变化"):
            objects.set_object_bounds(document, selected, selected.bbox)
        assert document.undo() and _raster(document) == old and not document.can_undo
        assert document.redo() and _raster(document) == new and not document.can_redo
        with PdfDocument.open(document.save_as(tmp_path / "bounds.pdf")) as reopened:
            assert _raster(reopened) == new


def test_image_sharing_counts_multiple_direct_draws_without_editing() -> None:
    source, _ = _shared_pdf()
    with PdfDocument.from_bytes(source) as document:
        original = _raster(document)
        for item in _images(document, 0) + _images(document, 1):
            sharing = objects.image_sharing(document, item)
            assert sharing == objects.ImageSharing(3, False, True) and sharing.is_shared
        assert _raster(document) == original
        assert not document.is_dirty and not document.can_undo and not document.can_redo


def test_image_sharing_disables_all_for_an_unsafe_direct_draw() -> None:
    source, _ = _shared_pdf()
    with pymupdf.open(stream=source) as pdf:
        page = pdf[1]
        image_draw = page.read_contents()
        page.insert_font(fontname="helv")
        stream = pdf.get_new_xref()
        pdf.update_object(stream, "<<>>")
        pdf.update_stream(
            stream, b"q BT /helv 24 Tf 7 Tr 45 165 Td (Clip) Tj ET\n" + image_draw + b"\nQ"
        )
        page.set_contents(stream)
        data = pdf.tobytes()
    with PdfDocument.from_bytes(data) as document:
        original = _raster(document)
        selected = _images(document, 0)[0]
        assert objects.image_sharing(document, selected) == objects.ImageSharing(3, False, False)
        with pytest.raises(ObjectEditError, match="无法安全识别"):
            objects.replace_image(document, selected, _asset((40, 20), "#185dba"), shared=True)
        assert _raster(document) == original and not document.can_undo


def _image_in_form(invocations: int, paints_image: bool) -> bytes:
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=300, height=230)
        image = page.insert_image((24, 24, 80, 52), stream=_asset((40, 20), "#ac5028"))
        name = page.get_images()[0][7]
        form = pdf.get_new_xref()
        pdf.update_object(
            form,
            f"<< /Type /XObject /Subtype /Form /BBox [0 0 30 30] "
            f"/Resources << /XObject << /NestedImage {image} 0 R >> >> >>",
        )
        nested = b"q 30 0 0 30 0 0 cm /NestedImage Do Q"
        pdf.update_stream(form, nested if paints_image else b"0 1 0 rg 0 0 30 30 re f")
        pdf.xref_set_key(
            page.xref,
            "Resources",
            f"<< /XObject << /{name} {image} 0 R /NestedForm {form} 0 R >> >>",
        )
        stream = pdf.get_new_xref()
        pdf.update_object(stream, "<<>>")
        slots = b"".join(
            f"\nq 1 0 0 1 {100 + 80 * index} 100 cm /NestedForm Do Q".encode()
            for index in range(invocations)
        )
        pdf.update_stream(stream, page.read_contents() + slots)
        page.set_contents(stream)
        return pdf.tobytes()


@pytest.mark.parametrize(("invocations", "paints_image"), [(0, True), (2, False), (2, True)])
def test_image_sharing_counts_actual_form_draws_only(invocations: int, paints_image: bool) -> None:
    with PdfDocument.from_bytes(_image_in_form(invocations, paints_image)) as document:
        (selected,) = _images(document, 0)
        assert len(document._pdf[0].get_images(full=True)) == 2  # Resource exists in every variant.
        sharing = objects.image_sharing(document, selected)
        used = invocations if paints_image else 0
        assert sharing == objects.ImageSharing(1 + used, bool(used), not used)
        assert sharing.is_shared is bool(used) and not document.can_undo

        replacement = _asset((40, 20), "#185dba")
        if used:
            original = _raster(document)
            with pytest.raises(ObjectEditError, match="Form 内使用"):
                objects.replace_image(document, selected, replacement, shared=True)
            assert _raster(document) == original and not document.can_undo
        else:
            assert objects.replace_image(document, selected, replacement, shared=True).pages == (0,)


@pytest.mark.parametrize(
    ("fit", "bounds", "visible"),
    [
        ("fit", (70, 40, 90, 80), (70, 40, 90, 80)),
        ("fill", (40, -20, 120, 140), (40, 40, 120, 80)),
        ("stretch", (40, 40, 120, 80), (40, 40, 120, 80)),
    ],
)
def test_replace_all_direct_uses_as_one_action(
    fit: objects.ImageFit, bounds: Rect, visible: Rect, tmp_path: Path
) -> None:
    source, original = _shared_pdf()
    replacement = _asset((17, 34), "#185dba")
    with PdfDocument.from_bytes(source) as document:
        before = _raster(document)
        selected = _images(document, 0)[0]
        old_xref = selected.xref
        result = objects.replace_image(document, selected, replacement, fit=fit, shared=True)
        assert result.pages == (0, 1)
        sites = _images(document, 0) + _images(document, 1)
        assert len(sites) == 3
        assert sites[0].bbox == pytest.approx(bounds, abs=0.02)
        assert sites[0].visible_bbox == pytest.approx(visible, abs=0.02)
        assert sites[2].bbox == pytest.approx(bounds, abs=0.02)
        assert sites[2].visible_bbox == pytest.approx(visible, abs=0.02)
        assert {site.xref for site in sites} == {sites[0].xref} and sites[0].xref != old_xref
        assert all(objects.extract_image(document, site).data == replacement for site in sites)
        assert document._pdf.extract_image(old_xref)["image"] == original
        changed = _raster(document)
        assert all(new != old for new, old in zip(changed, before, strict=True))
        assert document.undo() and _raster(document) == before
        assert not document.can_undo and document.can_redo
        assert document.redo() and _raster(document) == changed
        assert not document.can_redo
        target = document.save_as(tmp_path / "replaced-all.pdf")
        with PdfDocument.open(target) as reopened:
            assert _raster(reopened) == changed
            available = {entry[0] for page in reopened._pdf for entry in page.get_images(full=True)}
            assert len(available) == 1
            assert reopened._pdf.extract_image(available.pop())["image"] == replacement


def test_failure_on_second_shared_page_restores_first_page_and_redo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, _ = _shared_pdf()
    with PdfDocument.from_bytes(source) as document:
        baseline = _raster(document)
        objects.move_object(document, _images(document, 0)[0], 0, -15)
        moved = _raster(document)
        assert document.undo() and _raster(document) == baseline
        original = objects._replace_page_images
        pages: list[int] = []

        def fail_later(
            target: PdfDocument,
            page: pymupdf.Page,
            parsed: objects.ParsedStream,
            paints: tuple[objects.PaintObject, ...],
            xref: int,
            image: objects.ImageData,
            fit: objects.ImageFit,
        ) -> list[Rect]:
            pages.append(page.number)
            if page.number == 1:
                raise ObjectEditError("模拟第二页验证失败")
            return original(target, page, parsed, paints, xref, image, fit)

        monkeypatch.setattr(objects, "_replace_page_images", fail_later)
        selected = _images(document, 0)[0]
        with pytest.raises(ObjectEditError, match="第二页"):
            objects.replace_image(document, selected, _asset((20, 20), "#129fcf"), shared=True)
        assert pages == [0, 1]
        assert _raster(document) == baseline and document.can_redo and not document.can_undo
        assert document.redo() and _raster(document) == moved


def test_move_refuses_changes_between_disjoint_old_and_new_regions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, _ = _shared_pdf()
    with PdfDocument.from_bytes(source) as document:
        selected = _images(document, 0)[0]
        before = _raster(document)
        rewritten = objects._rewritten

        def contaminate(
            instructions: Sequence[Instruction],
            changes: Mapping[tuple[int, int], Sequence[Instruction]],
        ) -> tuple[Instruction, ...]:
            unwanted = parse_content_stream(b"q 1 0 0 rg 145 172 15 15 re f Q").instructions
            return (*rewritten(instructions, changes), *unwanted)

        monkeypatch.setattr(objects, "_rewritten", contaminate)
        with pytest.raises(ObjectEditError, match="区域外"):
            objects.move_object(document, selected, 155, 0)
        assert _raster(document) == before
        assert not document.can_undo and not document.can_redo and not document.is_dirty


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_insert_on_offset_crop_is_upright_and_preserves_transparent_export(rotation: int) -> None:
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=280, height=255)
        page.set_cropbox((31, 22, 240, 208))
        page.set_rotation(rotation)
        source = pdf.tobytes()
    with BytesIO() as output:
        raster = Image.new("RGBA", (16, 12), (230, 45, 10, 144))
        raster.paste((0, 25, 220, 255), (0, 0, 16, 5))
        raster.save(output, "PNG")
        data = output.getvalue()
    with PdfDocument.from_bytes(source) as document:
        baseline = _raster(document)
        result: EditResult = objects.insert_image(
            document, 0, (30, 32, 110, 92), data, fit="stretch"
        )
        assert result.bbox == pytest.approx((30, 32, 110, 92), abs=0.02)
        (item,) = _images(document, 0)
        assert item.bbox == pytest.approx((30, 32, 110, 92), abs=0.02)
        rgb = document.render(0, 2)
        pixels = Image.frombytes("RGB", (rgb.width, rgb.height), rgb.samples)
        assert pixels.getpixel((140, 80)) == (0, 25, 220)
        assert pixels.getpixel((140, 166))[0] > 220
        extracted = objects.extract_image(document, item)
        assert extracted.extension == "png"
        with Image.open(BytesIO(extracted.data)) as decoded:
            assert decoded.mode == "RGBA"
            assert decoded.getpixel((5, 8))[3] == 144
        after = _raster(document)
        assert document.undo() and _raster(document) == baseline
        assert document.redo() and _raster(document) == after


def test_inline_image_exports_and_uses_the_same_replacement_and_history() -> None:
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=140, height=110)
        content = pdf.get_new_xref()
        pdf.update_object(content, "<<>>")
        pdf.update_stream(
            content, b"q 60 0 0 50 25 35 cm BI /W 1 /H 1 /CS /RGB /BPC 8 ID \x30\x70\xd0 EI Q"
        )
        page.set_contents(content)
        source = pdf.tobytes()
    with PdfDocument.from_bytes(source) as document:
        original = _raster(document)
        (inline,) = objects.list_objects(document, 0)
        assert inline.kind == PaintKind.INLINE_IMAGE and inline.editable
        assert objects.image_sharing(document, inline) == objects.ImageSharing(1, False, False)
        asset = objects.extract_image(document, inline)
        with Image.open(BytesIO(asset.data)) as pixels:
            assert pixels.getpixel((0, 0)) == (48, 112, 208)
        objects.replace_image(document, inline, _asset((16, 20), "#c1433b"), fit="stretch")
        replaced = _raster(document)
        assert replaced != original
        (named,) = _images(document, 0)
        assert named.bbox == pytest.approx(inline.bbox, abs=0.02)
        assert document.undo() and _raster(document) == original
        assert document.redo() and _raster(document) == replaced


@pytest.mark.visual
def test_scale_and_delete_a_vector_group_on_a_rotated_cropbox() -> None:
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=330, height=260)
        page.draw_rect((52, 54, 81, 77), color=None, fill=(0.14, 0.52, 0.35))
        page.draw_rect((79, 62, 91, 81), color=None, fill=(0.52, 0.24, 0.14))
        page.draw_rect((192, 144, 224, 171), color=None, fill=(0.16, 0.34, 0.8))
        page.set_cropbox((25, 29, 305, 232))
        page.set_rotation(90)
        source = pdf.tobytes()
    with PdfDocument.from_bytes(source) as document:
        original = _raster(document)
        target, neighbor = objects.list_objects(document, 0)
        assert len(target.paints) == 2 and target.editable
        assert len(neighbor.paints) == 1 and neighbor.editable
        left, top, right, bottom = target.bbox
        objects.scale_object(document, target, 1.25, 1.5)
        scaled_image = _raster(document)
        scaled, stationary = objects.list_objects(document, 0)
        assert scaled.bbox == pytest.approx(
            (left, top, left + (right - left) * 1.25, top + (bottom - top) * 1.5), abs=0.02
        )
        assert stationary.bbox == neighbor.bbox
        objects.delete_object(document, scaled)
        deleted = _raster(document)
        (remaining,) = objects.list_objects(document, 0)
        assert remaining.bbox == neighbor.bbox
        assert document._pdf[0].rotation == 90
        assert document.undo() and _raster(document) == scaled_image
        assert document.undo() and _raster(document) == original
        assert document.redo() and _raster(document) == scaled_image
        assert document.redo() and _raster(document) == deleted
