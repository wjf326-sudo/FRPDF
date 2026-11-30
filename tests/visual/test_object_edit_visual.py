"""Compare public object edits with independently authored page streams."""

from __future__ import annotations

from collections.abc import Iterator
from io import BytesIO
from pathlib import Path
from typing import Literal

import pikepdf
import pymupdf
import pytest
from PIL import Image, ImageDraw

from frpdf.core import objects
from frpdf.core.content_stream import PaintKind
from frpdf.core.document import PdfDocument
from frpdf.core.geometry import Rect
from frpdf.visual_report import VisualDiff, capture, compare, write_report

pytestmark = pytest.mark.visual

REPORT = Path(__file__).resolve().parents[2] / "reports" / "visual" / "m7"
PAGE_SIZE = (420, 300)

type Snapshot = tuple[Image.Image, ...]
type Evidence = list[tuple[str, VisualDiff]]


@pytest.fixture(scope="module")
def object_report() -> Iterator[Evidence]:
    results: Evidence = []
    yield results
    if results:
        path = write_report(REPORT, results)
        html = path.read_text(encoding="utf-8").replace("文字编辑视觉回归", "图片与图形视觉回归")
        path.write_text(html, encoding="utf-8")


def _picture(size: tuple[int, int], background: str, stripes: str) -> bytes:
    image = Image.new("RGB", size, background)
    drawing = ImageDraw.Draw(image)
    for x in range(1, size[0], 5):
        drawing.line((x, 0, x + 3, size[1]), fill=stripes, width=2)
    output = BytesIO()
    image.save(output, format="JPEG", quality=95, subsampling=0)
    return output.getvalue()


def _new_page(pdf: pymupdf.Document) -> pymupdf.Page:
    return pdf.new_page(width=PAGE_SIZE[0], height=PAGE_SIZE[1])


def _page_stream(page: pymupdf.Page, stream: bytes) -> None:
    pdf = page.parent
    xref = pdf.get_new_xref()
    pdf.update_object(xref, "<<>>")
    pdf.update_stream(xref, stream)
    page.set_contents(xref)


def _image_name(page: pymupdf.Page, data: bytes) -> tuple[int, bytes]:
    xref = page.insert_image((0, 0, 20, 20), stream=data)
    name = next(entry[7] for entry in page.get_images() if entry[0] == xref)
    return xref, name.encode("ascii")


def _clipped_fixture(image: bytes, matrix: bytes, *, curved: bool) -> bytes:
    clip = b".13 .12 .73 .71 re W* n\n"
    if curved:
        clip = (
            b".11 .12 m .82 .12 l .97 .14 .96 .68 .79 .87 c "
            b".62 1.02 .17 .88 .13 .67 c h .37 .32 .20 .24 re W* n\n"
        )
    with pymupdf.open() as pdf:
        page = _new_page(pdf)
        _, name = _image_name(page, image)
        _page_stream(
            page,
            b"q .91 .95 .98 rg 0 0 420 300 re f Q\n"
            b"q .56 .69 .77 RG 1 w 8 181 m 411 181 l S Q\n"
            b"q " + matrix + b" cm\n" + clip + b"q /" + name + b" Do Q\nQ\n"
            b"q .21 .44 .42 rg 326 217 47 32 re f Q\n",
        )
        return pdf.tobytes(garbage=3, deflate=True)


def _fixed_clip_fixture(image: bytes, placement: bytes, *, curved: bool = False) -> bytes:
    clip = b"100 105 140 100 re W n"
    if curved:
        clip = b"100 105 m 240 105 l 240 165 211 205 170 205 c 130 205 102 177 100 105 c h W n"
    with pymupdf.open() as pdf:
        page = _new_page(pdf)
        _, name = _image_name(page, image)
        _page_stream(
            page,
            b"q " + clip + b" q " + placement + b" cm /" + name + b" Do Q "
            b".2 .53 .34 rg 103 171 17 19 re f Q",
        )
        return pdf.tobytes(garbage=3, deflate=True)


def _form(pdf: pymupdf.Document, child: int) -> int:
    ref = pdf.get_new_xref()
    pdf.update_object(
        ref,
        f"<< /Type /XObject /Subtype /Form /BBox [0 0 1 1] "
        f"/Resources << /XObject << /Child {child} 0 R >> >> >>",
    )
    pdf.update_stream(ref, b"q /Child Do Q")
    return ref


def _form_resource(page: pymupdf.Page, form: int) -> None:
    pdf = page.parent
    resources = (
        pdf.get_new_xref() if pdf.xref_get_key(page.xref, "Resources")[0] != "xref" else None
    )
    if resources is not None:
        pdf.update_object(resources, "<<>>")
        pdf.xref_set_key(page.xref, "Resources", f"{resources} 0 R")
    kind, value = pdf.xref_get_key(page.xref, "Resources")
    assert kind == "xref"
    pdf.xref_set_key(int(value.split()[0]), "XObject/Nested", f"{form} 0 R")


def _shared_fixture(
    original: bytes,
    first: Literal["original", "replace", "remove"],
    second: bool,
    replacement: bytes | None = None,
) -> bytes:
    with pymupdf.open() as pdf:
        page = _new_page(pdf)
        image, shared_name = _image_name(page, original)
        nested = _form(pdf, _form(pdf, image))
        _form_resource(page, nested)
        first_paint = b""
        if first == "original":
            first_paint = b"/" + shared_name + b" Do "
        if first == "replace":
            assert replacement is not None
            _, new_name = _image_name(page, replacement)
            first_paint = b"q .25 0 0 1 .375 0 cm /" + new_name + b" Do Q "
        second_paint = b"q 80 0 0 40 150 220 cm /" + shared_name + b" Do Q\n" if second else b""
        _page_stream(
            page,
            b"q .94 .97 .98 rg 0 0 420 300 re f Q\n"
            b"q 80 0 0 40 32 220 cm "
            + first_paint
            + b".0125 0 0 .025 -.4 -5.5 cm 42 170 m 87 165 l 92 145 l Q "
            b"83 142 l h .1 .59 .37 rg f\n"
            + second_paint
            + b"q 80 0 0 40 294 220 cm /Nested Do Q\n",
        )
        peer = _new_page(pdf)
        _form_resource(peer, nested)
        _page_stream(peer, b"q 100 0 0 50 85 170 cm /Nested Do Q\n")
        return pdf.tobytes(garbage=3, deflate=True)


def _graph_fixture(image: bytes, chart: bytes | None, object_form: bytes | None) -> bytes:
    with pymupdf.open() as pdf:
        page = _new_page(pdf)
        image_ref, _ = _image_name(page, image)
        nested = _form(pdf, _form(pdf, image_ref))
        _form_resource(page, nested)
        stream = b"q .48 .58 .66 RG 1 w 23 30 m 400 30 l S Q\n"
        if chart is not None:
            stream += (
                b"q " + chart + b" cm .84 .91 .94 rg 0 0 86 45 re f "
                b".17 .39 .53 rg 9 13 18 15 re f .7 .46 .38 rg 38 6 20 31 re f Q\n"
            )
        if object_form is not None:
            stream += b"q " + object_form + b" cm /Nested Do Q\n"
        _page_stream(page, stream)
        peer = _new_page(pdf)
        _form_resource(peer, nested)
        _page_stream(peer, b"q 100 0 0 50 85 162 cm /Nested Do Q\n")
        return pdf.tobytes(garbage=3, deflate=True)


def _snapshot(pdf: pymupdf.Document) -> Snapshot:
    return tuple(capture(page) for page in pdf)


def _reference(data: bytes) -> Snapshot:
    with pymupdf.open(stream=data) as pdf:
        return _snapshot(pdf)


def _same(actual: Snapshot, expected: Snapshot) -> None:
    assert tuple(image.tobytes() for image in actual) == tuple(
        image.tobytes() for image in expected
    )


def _effect(
    before: Snapshot,
    after: Snapshot,
    page: pymupdf.Page,
    bbox: Rect,
    title: str,
    report: Evidence,
) -> None:
    result = compare(before[0], after[0], page.rect, bbox)
    report.append((title, result))
    assert result.inside_changed > 0 and result.outside_changed == 0
    _same(after[1:], before[1:])


def _image(document: PdfDocument, box: Rect) -> objects.PageObject:
    return _object(document, PaintKind.IMAGE, box)


def _object(document: PdfDocument, kind: PaintKind, box: Rect) -> objects.PageObject:
    (item,) = [
        candidate
        for candidate in objects.list_objects(document, 0)
        if candidate.kind is kind and candidate.bbox == pytest.approx(box, abs=0.01)
    ]
    assert item.editable, item.reason
    return item


def _native_boxes(page: pymupdf.Page, *expected: Rect) -> None:
    actual = sorted(tuple(item["bbox"]) for item in page.get_image_info())
    assert len(actual) == len(expected)
    for box, target in zip(actual, expected, strict=True):
        assert box == pytest.approx(target, abs=0.0005)


def _history(document: PdfDocument, stages: list[Snapshot]) -> None:
    for expected in reversed(stages[:-1]):
        assert document.undo()
        _same(_snapshot(document._pdf), expected)
    assert not document.can_undo and not document.is_dirty
    for expected in stages[1:]:
        assert document.redo()
        _same(_snapshot(document._pdf), expected)
    assert not document.can_redo


@pytest.mark.parametrize("curved", [False, True], ids=["rectangle", "curve-and-hole"])
def test_dedicated_clip_moves_and_scales_with_image(curved: bool, object_report: Evidence) -> None:
    image = _picture((28, 21), "#255898", "#efc36d")
    original_box: Rect = (30, 66, 120, 131)
    moved_box: Rect = (173, 118, 263, 183)
    scaled_box: Rect = (173, 118, 308, 215.5)
    title = "专属曲线与内孔裁剪" if curved else "专属矩形裁剪"
    with PdfDocument.from_bytes(
        _clipped_fixture(image, b"90 0 0 65 30 169", curved=curved)
    ) as document:
        initial = _snapshot(document._pdf)
        moved = objects.move_object(document, _image(document, original_box), 143, 52)
        after_move = _snapshot(document._pdf)
        _effect(initial, after_move, document._pdf[0], moved.bbox, f"{title}：移动", object_report)
        _native_boxes(document._pdf[0], moved_box)
        _same(after_move, _reference(_clipped_fixture(image, b"90 0 0 65 173 117", curved=curved)))

        scaled = objects.scale_object(document, _image(document, moved_box), 1.5, anchor=(173, 118))
        after_scale = _snapshot(document._pdf)
        _effect(
            after_move,
            after_scale,
            document._pdf[0],
            scaled.bbox,
            f"{title}：缩放",
            object_report,
        )
        _native_boxes(document._pdf[0], scaled_box)
        _same(
            after_scale,
            _reference(_clipped_fixture(image, b"135 0 0 97.5 173 84.5", curved=curved)),
        )
        _history(document, [initial, after_move, after_scale])


def test_shared_rectangle_clip_stays_fixed_and_reports_clipping(object_report: Evidence) -> None:
    image = _picture((28, 21), "#255898", "#efc36d")
    with PdfDocument.from_bytes(_fixed_clip_fixture(image, b"80 0 0 60 115 145")) as document:
        initial = _snapshot(document._pdf)
        original_box: Rect = (115, 95, 195, 155)
        moved_box: Rect = (205, 95, 285, 155)
        result = objects.move_object(document, _image(document, original_box), 90, 0)
        after = _snapshot(document._pdf)
        _effect(initial, after, document._pdf[0], result.bbox, "共享裁剪：固定边界", object_report)
        _same(after, _reference(_fixed_clip_fixture(image, b"80 0 0 60 205 145")))
        _native_boxes(document._pdf[0], moved_box)
        assert _image(document, moved_box).visible_bbox == pytest.approx((205, 95, 240, 155))
        assert any("裁剪" in warning for warning in result.warnings)
        _history(document, [initial, after])


def test_local_edits_preserve_shared_occurrences_forms_path_and_disk_resources(
    object_report: Evidence, tmp_path: Path
) -> None:
    original = _picture((28, 14), "#b27a45", "#f4d6a9")
    replacement = _picture((14, 28), "#2e4eaa", "#94d9fa")
    original_box: Rect = (32, 40, 112, 80)
    replaced_box: Rect = (62, 40, 82, 80)
    sibling_box: Rect = (150, 40, 230, 80)
    nested_box: Rect = (294, 40, 374, 80)
    source = tmp_path / "source.pdf"
    data = _shared_fixture(original, "original", True)
    source.write_bytes(data)
    destination = tmp_path / "after.pdf"
    with PdfDocument.open(source) as document:
        initial = _snapshot(document._pdf)
        first = _image(document, original_box)
        assert first.xref == _image(document, sibling_box).xref
        _native_boxes(document._pdf[0], original_box, sibling_box, nested_box)
        assert len(document._pdf[0].get_drawings()) == 2
        extracted = objects.extract_image(document, first)
        assert extracted.data == original and extracted.extension.lower().lstrip(".") in {
            "jpg",
            "jpeg",
        }
        assert not document.can_undo and not document.is_dirty
        with pytest.raises(objects.ObjectEditError, match="Form"):
            objects.replace_image(document, first, replacement, shared=True)
        _same(_snapshot(document._pdf), initial)
        assert not document.can_undo and not document.is_dirty

        result = objects.replace_image(document, first, replacement, fit="fit", shared=False)
        replaced = _snapshot(document._pdf)
        _effect(
            initial, replaced, document._pdf[0], result.bbox, "共享图片：只替换首处", object_report
        )
        _same(replaced, _reference(_shared_fixture(original, "replace", True, replacement)))
        _native_boxes(document._pdf[0], replaced_box, sibling_box, nested_box)
        changed = _image(document, replaced_box)
        assert changed.xref != _image(document, sibling_box).xref
        assert objects.extract_image(document, changed).data == replacement

        result = objects.delete_object(document, changed)
        removed_new = _snapshot(document._pdf)
        _effect(
            replaced, removed_new, document._pdf[0], result.bbox, "删除独占替换图", object_report
        )
        _same(removed_new, _reference(_shared_fixture(original, "remove", True)))

        result = objects.delete_object(document, _image(document, sibling_box))
        removed_shared = _snapshot(document._pdf)
        _effect(
            removed_new,
            removed_shared,
            document._pdf[0],
            result.bbox,
            "共享图片：只删除当前处",
            object_report,
        )
        _same(removed_shared, _reference(_shared_fixture(original, "remove", False)))
        _native_boxes(document._pdf[0], nested_box)
        assert len(document._pdf[0].get_drawings()) == 2
        _history(document, [initial, replaced, removed_new, removed_shared])

        document.save_as(destination)
        with pymupdf.open(destination) as reopened:
            _same(_snapshot(reopened), removed_shared)
        with pikepdf.Pdf.open(destination) as reopened:
            remaining_images = [
                obj
                for obj in reopened.objects
                if isinstance(obj, pikepdf.Stream) and obj.get("/Subtype") == pikepdf.Name.Image
            ]
            assert len(remaining_images) == 1
            assert remaining_images[0].read_raw_bytes() == original
            assert set(reopened.pages[0].Resources.XObject.keys()) == {"/Nested"}
    assert source.read_bytes() == data


def test_insert_preserves_aspect_ratio_and_undo_redo(object_report: Evidence) -> None:
    image = _picture((28, 14), "#137956", "#f4cb78")
    with pymupdf.open() as source:
        page = _new_page(source)
        page.draw_rect((10, 10, 230, 190), color=None, fill=(0.93, 0.95, 0.98))
        original = source.tobytes()
        page.insert_image((60, 60, 180, 180), stream=image)
        expected = _snapshot(source)
    with PdfDocument.from_bytes(original) as document:
        initial = _snapshot(document._pdf)
        result = objects.insert_image(document, 0, (60, 60, 180, 180), image, fit="fit")
        inserted = _snapshot(document._pdf)
        _effect(
            initial, inserted, document._pdf[0], result.bbox, "插入图片：保持比例", object_report
        )
        _same(inserted, expected)
        _native_boxes(document._pdf[0], (60, 90, 180, 150))
        _history(document, [initial, inserted])


def test_text_clipping_is_refused_without_changes(object_report: Evidence) -> None:
    image = _picture((28, 14), "#8c556b", "#efdd98")
    with pymupdf.open() as pdf:
        page = _new_page(pdf)
        _, name = _image_name(page, image)
        page.insert_font(fontname="helv")
        _page_stream(
            page,
            b"q BT /helv 120 Tf 30 150 Td 7 Tr (H) Tj 0 Tr ET "
            b"q 130 0 0 90 26 154 cm /" + name + b" Do Q Q",
        )
        original = pdf.tobytes()
    with PdfDocument.from_bytes(original) as document:
        (image_object,) = [
            candidate
            for candidate in objects.list_objects(document, 0)
            if candidate.kind is PaintKind.IMAGE
        ]
        assert not image_object.editable and image_object.reason and "裁剪" in image_object.reason
        page = document._pdf[0]
        source = page.read_contents()
        initial = _snapshot(document._pdf)
        with pytest.raises(objects.ObjectEditError, match="裁剪"):
            objects.move_object(document, image_object, 10, 20)
        after = _snapshot(document._pdf)
        object_report.append(("文字裁剪：安全拒绝", compare(initial[0], after[0], page.rect, None)))
        _same(after, initial)
        assert page.read_contents() == source
        assert not document.can_undo and not document.is_dirty


def test_shared_curve_clip_is_refused_without_changes(object_report: Evidence) -> None:
    image = _picture((28, 21), "#255898", "#efc36d")
    original = _fixed_clip_fixture(image, b"80 0 0 60 115 145", curved=True)
    with PdfDocument.from_bytes(original) as document:
        (image_object,) = [
            candidate
            for candidate in objects.list_objects(document, 0)
            if candidate.kind is PaintKind.IMAGE
        ]
        assert not image_object.editable and image_object.reason and "裁剪" in image_object.reason
        initial = _snapshot(document._pdf)
        with pytest.raises(objects.ObjectEditError, match="裁剪"):
            objects.move_object(document, image_object, 90, 0)
        after = _snapshot(document._pdf)
        report = compare(initial[0], after[0], document._pdf[0].rect, None)
        object_report.append(("共享曲线裁剪：安全拒绝", report))
        _same(after, initial)
        assert not document.can_undo and not document.is_dirty


def test_vector_group_and_nested_form_move_and_delete_independently(
    object_report: Evidence,
) -> None:
    image = _picture((28, 14), "#8c556b", "#efdd98")
    chart_matrix, chart_shift = b"1 0 0 1 35 130", b"1 0 0 1 140 76"
    form_matrix, form_shift = b"106 0 0 50 270 185", b"106 0 0 50 278 129"
    with PdfDocument.from_bytes(_graph_fixture(image, chart_matrix, form_matrix)) as document:
        initial = _snapshot(document._pdf)
        chart = _object(document, PaintKind.PATH, (35, 125, 121, 170))
        assert len(chart.paints) == 3
        result = objects.move_object(document, chart, 105, 54)
        chart_moved = _snapshot(document._pdf)
        _effect(
            initial, chart_moved, document._pdf[0], result.bbox, "矢量组：整体移动", object_report
        )
        _same(chart_moved, _reference(_graph_fixture(image, chart_shift, form_matrix)))

        form = _object(document, PaintKind.FORM, (270, 65, 376, 115))
        result = objects.move_object(document, form, 8, 56)
        form_moved = _snapshot(document._pdf)
        _effect(
            chart_moved,
            form_moved,
            document._pdf[0],
            result.bbox,
            "嵌套 Form：整体移动",
            object_report,
        )
        _same(form_moved, _reference(_graph_fixture(image, chart_shift, form_shift)))
        _native_boxes(document._pdf[0], (278, 121, 384, 171))

        result = objects.delete_object(
            document, _object(document, PaintKind.PATH, (140, 179, 226, 224))
        )
        chart_removed = _snapshot(document._pdf)
        _effect(
            form_moved,
            chart_removed,
            document._pdf[0],
            result.bbox,
            "矢量组：整体删除",
            object_report,
        )
        _same(chart_removed, _reference(_graph_fixture(image, None, form_shift)))

        result = objects.delete_object(
            document, _object(document, PaintKind.FORM, (278, 121, 384, 171))
        )
        form_removed = _snapshot(document._pdf)
        _effect(
            chart_removed,
            form_removed,
            document._pdf[0],
            result.bbox,
            "嵌套 Form：只删除本页",
            object_report,
        )
        _same(form_removed, _reference(_graph_fixture(image, None, None)))
        _history(document, [initial, chart_moved, form_moved, chart_removed, form_removed])
