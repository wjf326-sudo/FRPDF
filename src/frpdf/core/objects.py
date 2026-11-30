"""Read and edit top-level image, Form and vector occurrences in a PDF."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from io import BytesIO
from math import hypot, isfinite
from typing import Literal, cast

import pikepdf
import pymupdf
from PIL import Image, ImageChops

from frpdf.core._object_inventory import PageObject as PageObject
from frpdf.core._object_inventory import (
    _private_scopes,
    _select_scope,
    inspect_page,
    page_image_details,
)
from frpdf.core._object_resources import (
    ImageData,
    bind_image,
    create_image,
    drop_unused_resources,
    read_image,
)
from frpdf.core._text_stream import new_stream
from frpdf.core._text_validation import (
    PIXEL_SCALE,
    dependencies_unchanged,
    raster,
    snapshot_dependencies,
)
from frpdf.core.content_stream import (
    ContentStreamError,
    GraphicsScope,
    Instruction,
    PaintKind,
    PaintObject,
    ParsedStream,
    parse_content_stream,
    parse_page_contents,
    serialize_content_stream,
)
from frpdf.core.document import PdfDocument
from frpdf.core.geometry import (
    IDENTITY_MATRIX,
    Matrix6,
    Rect,
    clip_display_rect,
    concat_matrix,
    display_rect_transform,
    edit_region_pixels,
    image_info_matrix,
    image_placement_matrix,
    invert_matrix,
    pdf_to_display,
    scale_about,
    transform_rect,
)
from frpdf.core.text_model import _document_edit_reason

type ImageFit = Literal["fit", "fill", "stretch"]
type _Span = tuple[int, int]
_IMAGES = frozenset({PaintKind.IMAGE, PaintKind.INLINE_IMAGE})
_UNIT: Rect = (0.0, 0.0, 1.0, 1.0)
_TOLERANCE = 0.02


class ObjectEditError(ValueError):
    """An object is unavailable or a proposed edit could not be verified."""


@dataclass(frozen=True, slots=True)
class EditResult:
    """Affected pages and the enclosing display-point bounds on the selected page."""

    bbox: Rect
    warnings: tuple[str, ...] = ()
    pages: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class ExtractedImage:
    """Image bytes and the filename extension suitable for exporting them."""

    data: bytes
    extension: str


@dataclass(frozen=True, slots=True)
class ImageSharing:
    """Confirmed page and Form image draws and collective replacement eligibility."""

    occurrences: int
    has_nested_uses: bool
    can_replace_all: bool

    @property
    def is_shared(self) -> bool:
        """Whether the image is drawn more than once in the document."""
        return self.occurrences > 1


@dataclass(frozen=True, slots=True)
class _Placement:
    kind: PaintKind
    xref: int | None
    ctm: Matrix6
    visible: bool = False


@dataclass(frozen=True, slots=True)
class _PageCheck:
    page_no: int
    image: Image.Image
    shape: tuple[tuple[float, ...], tuple[float, ...], int]
    dependencies: dict[int, bytes]

    @classmethod
    def capture(cls, page: pymupdf.Page) -> _PageCheck:
        return cls(page.number, raster(page), _page_shape(page), snapshot_dependencies(page))

    def verify(
        self, document: PdfDocument, regions: Sequence[Rect], placements: Sequence[_Placement]
    ) -> None:
        page = document._pdf[self.page_no]
        if _page_shape(page) != self.shape:
            raise ObjectEditError("对象编辑意外改变了页面边界")
        if not dependencies_unchanged(page.parent, self.dependencies):
            raise ObjectEditError("对象编辑意外改变了已有内容流或共享资源")
        after = raster(page)
        if after.size != self.image.size:
            raise ObjectEditError("对象编辑意外改变了页面尺寸")
        diff = ImageChops.difference(self.image, after)
        for region in regions:
            allowed = edit_region_pixels(region, page.rect, PIXEL_SCALE)
            if not allowed.is_empty:
                diff.paste((0, 0, 0), tuple(allowed))
        if diff.getbbox() is not None:
            raise ObjectEditError("编辑区域外的页面像素发生变化，已取消修改")
        _verify_placements(page, placements)


def _page_shape(page: pymupdf.Page) -> tuple[tuple[float, ...], tuple[float, ...], int]:
    return tuple(page.rect), tuple(page.cropbox), page.rotation


def _page(document: PdfDocument, page_no: int) -> pymupdf.Page:
    if document.is_closed or not 0 <= page_no < document.page_count:
        raise ObjectEditError("找不到要编辑的 PDF 页面")
    return document._pdf[page_no]


def _read_page(page: pymupdf.Page, revision: int) -> tuple[ParsedStream, tuple[PageObject, ...]]:
    try:
        return inspect_page(page, revision)
    except (ContentStreamError, RuntimeError, pymupdf.mupdf.FzErrorBase) as error:
        raise ObjectEditError(f"无法安全识别页面对象：{error}") from error


def list_objects(
    document: PdfDocument, page_no: int, *, include_background: bool = False
) -> tuple[PageObject, ...]:
    """List paint occurrences in drawing order with display-space geometry and editability."""
    page = _page(document, page_no)
    _, objects = _read_page(page, document.revision(page_no))
    reason = _document_edit_reason(document)
    return tuple(
        replace(item, reason=item.reason or reason) if reason else item
        for item in objects
        if include_background or not item.is_background
    )


def _selection_key(obj: PageObject) -> tuple[tuple[PaintKind, int, int, str | None], ...]:
    return tuple((paint.kind, paint.start, paint.stop, paint.name) for paint in obj.paints)


def _selected(
    page: pymupdf.Page,
    obj: PageObject,
    revision: int,
    *,
    editing: bool = True,
) -> tuple[ParsedStream, PageObject]:
    if obj.revision != revision:
        raise ObjectEditError("页面已变化，请重新选择对象")
    parsed, objects = _read_page(page, revision)
    key = _selection_key(obj)
    for current in objects:
        if _selection_key(current) == key and _same_values(current.bbox, obj.bbox):
            if editing and current.reason:
                raise ObjectEditError(current.reason)
            return parsed, current
    raise ObjectEditError("找不到选中的对象，请重新选择")


@contextmanager
def _operation(document: PdfDocument, label: str) -> Iterator[None]:
    if document.is_closed:
        raise ObjectEditError("PDF 已关闭")
    if reason := _document_edit_reason(document):
        raise ObjectEditError(reason)
    try:
        with document.operation(label):
            yield
    except ObjectEditError:
        raise
    except (MemoryError, RuntimeError, ValueError, pymupdf.mupdf.FzErrorBase) as error:
        raise ObjectEditError(f"无法安全修改对象：{error}") from error


def _same_values(left: Sequence[float], right: Sequence[float]) -> bool:
    return len(left) == len(right) and all(
        abs(a - b) <= _TOLERANCE for a, b in zip(left, right, strict=True)
    )


def _instruction(operator: str, *operands: object) -> Instruction:
    return pikepdf.ContentStreamInstruction(list(operands), pikepdf.Operator(operator))


def _cm(matrix: Matrix6) -> Instruction:
    if not all(isfinite(value) for value in matrix):
        raise ObjectEditError("对象变换超出有效范围")
    return _instruction("cm", *matrix)


def _rewritten(
    source: Sequence[Instruction], changes: Mapping[_Span, Sequence[Instruction]]
) -> tuple[Instruction, ...]:
    output: list[Instruction] = []
    index = 0
    for (start, stop), replacement in sorted(changes.items()):
        if not index <= start < stop <= len(source):
            raise ObjectEditError("对象的指令范围重叠或无效")
        output.extend(source[index:start])
        output.extend(replacement)
        index = stop
    output.extend(source[index:])
    return tuple(output)


def _placements(parsed: ParsedStream, changes: Mapping[int, _Placement | None]) -> list[_Placement]:
    result = []
    for paint in parsed.objects:
        if paint.kind in _IMAGES:
            updated = changes.get(paint.start, _Placement(paint.kind, paint.xref, paint.ctm))
            if updated is not None:
                result.append(updated)
    return result


def _verify_placements(page: pymupdf.Page, expected: Sequence[_Placement]) -> None:
    actual = _placements(parse_page_contents(page), {})
    if len(actual) != len(expected) or any(
        seen.kind != wanted.kind
        or seen.xref != wanted.xref
        or not _same_values(seen.ctm, wanted.ctm)
        for seen, wanted in zip(actual, expected, strict=True)
    ):
        raise ObjectEditError("图片资源或页面位置与预期不一致，已取消修改")
    visible = [wanted for wanted in expected if wanted.visible]
    if visible:
        native = [item["transform"] for item in page_image_details(page)]
        display = pdf_to_display(page)
        for item in visible:
            transform = image_info_matrix(item.ctm, display)
            if not any(_same_values(value, transform) for value in native):
                raise ObjectEditError("无法用页面实际绘制核对图片位置，已取消修改")


def _write_page(
    document: PdfDocument,
    page: pymupdf.Page,
    instructions: Sequence[Instruction],
    check: _PageCheck,
    regions: Sequence[Rect],
    expected: Sequence[_Placement],
    possibly_unused: set[str] | None = None,
) -> None:
    page.set_contents(new_stream(page.parent, serialize_content_stream(instructions)))
    if possibly_unused:
        drop_unused_resources(page, possibly_unused, instructions)
    check.verify(document, regions, expected)


def _regions_bounds(regions: Sequence[Rect], fallback: Rect) -> Rect:
    result = pymupdf.Rect()
    for region in regions:
        result |= pymupdf.Rect(region)
    return cast(Rect, tuple(result)) if not result.is_empty else fallback


def _object_range(scopes: Mapping[int, tuple[GraphicsScope, ...]], paint: PaintObject) -> _Span:
    if paint.interleaved:
        scope = _select_scope(scopes.get(paint.start, ()), paint, False)
        if scope is None:
            raise ObjectEditError("对象指令与其他内容交错，无法安全修改")
        return scope.start, scope.stop
    return paint.start, paint.stop


def _transformed_regions(
    page: pymupdf.Page,
    paint: PaintObject,
    source: Rect,
    change: Matrix6,
    scope_start: int | None,
) -> tuple[Rect | None, bool]:
    bounds = pymupdf.Rect(transform_rect(source, change))
    fixed_clipping = not page.rect.contains(bounds)
    display = pdf_to_display(page)
    for clip in paint.clips:
        if clip.bbox is not None:
            original = transform_rect(clip.bbox, display)
            moves = scope_start is not None and clip.scope_start is not None
            moves = moves and clip.scope_start >= scope_start
            area = pymupdf.Rect(transform_rect(original, change) if moves else original)
            if not moves and not area.contains(bounds):
                fixed_clipping = True
            bounds &= area
    return clip_display_rect(bounds, page.rect), fixed_clipping


def _transform(document: PdfDocument, obj: PageObject, change: Matrix6, label: str) -> EditResult:
    if change == IDENTITY_MATRIX:
        _selected(_page(document, obj.page_no), obj, document.revision(obj.page_no))
        return EditResult(obj.bbox)
    if not all(isfinite(value) for value in change):
        raise ObjectEditError("请输入有效的对象变换")
    with _operation(document, label):
        page = _page(document, obj.page_no)
        parsed, current = _selected(page, obj, document.revision(obj.page_no))
        check = _PageCheck.capture(page)
        native_change = display_rect_transform(page, change)
        changes: dict[_Span, Sequence[Instruction]] = {}
        moved: dict[int, _Placement] = {}
        regions = [current.visible_bbox or current.bbox]
        clipping = False
        private = _private_scopes(parsed)
        for paint in current.paints:
            available = private.get(paint.start, ())
            scope = _select_scope(available, paint, True) if paint.clips else None
            if scope is None and paint.interleaved:
                scope = _select_scope(available, paint, False)
                if scope is None:
                    raise ObjectEditError("对象指令与其他内容交错，无法安全变换")
            start, stop = (scope.start, scope.stop) if scope else (paint.start, paint.stop)
            basis = scope.ctm if scope else paint.ctm
            local = concat_matrix(concat_matrix(basis, native_change), invert_matrix(basis))
            changes[start, stop] = (
                _instruction("q"),
                _cm(local),
                *parsed.instructions[start:stop],
                _instruction("Q"),
            )
            source = current.bbox
            if paint.kind != PaintKind.PATH and paint.bbox is not None:
                source = transform_rect(paint.bbox, pdf_to_display(page))
            visible, clipped = _transformed_regions(
                page, paint, source, change, scope.start if scope else None
            )
            if visible is not None:
                regions.append(visible)
            clipping |= clipped
            if paint.kind in _IMAGES:
                moved[paint.start] = _Placement(
                    paint.kind,
                    paint.xref,
                    concat_matrix(paint.ctm, native_change),
                    visible is not None,
                )
        _write_page(
            document,
            page,
            _rewritten(parsed.instructions, changes),
            check,
            regions,
            _placements(parsed, moved),
        )
        warnings = ("新位置受页面边界或固定裁剪限制",) if clipping else ()
        return EditResult(_regions_bounds(regions, current.bbox), warnings, (obj.page_no,))


def move_object(document: PdfDocument, obj: PageObject, dx: float, dy: float) -> EditResult:
    """Move the selected occurrence by display-space points in one undo step."""
    return _transform(document, obj, (1.0, 0.0, 0.0, 1.0, dx, dy), "移动对象")


def scale_object(
    document: PdfDocument,
    obj: PageObject,
    sx: float,
    sy: float | None = None,
    *,
    anchor: tuple[float, float] | None = None,
) -> EditResult:
    """Scale the selected occurrence from its top-left or a supplied display anchor."""
    sy = sx if sy is None else sy
    if not all(isfinite(value) and value > 0 for value in (sx, sy)):
        raise ObjectEditError("请输入大于零的缩放比例")
    origin = (obj.bbox[0], obj.bbox[1]) if anchor is None else anchor
    return _transform(document, obj, scale_about(sx, sy, origin), "缩放对象")


def set_object_bounds(document: PdfDocument, obj: PageObject, rect: Rect) -> EditResult:
    """Move and resize the selected object to uncut display bounds in one undo step."""
    if (
        len(rect) != 4
        or not all(isfinite(value) for value in rect)
        or rect[0] >= rect[2]
        or rect[1] >= rect[3]
    ):
        raise ObjectEditError("请输入具有有效宽度和高度的对象边界")
    x0, y0, x1, y1 = obj.bbox
    if x0 >= x1 or y0 >= y1:
        raise ObjectEditError("无法确认对象当前的宽度和高度")
    sx, sy = (rect[2] - rect[0]) / (x1 - x0), (rect[3] - rect[1]) / (y1 - y0)
    if not all(isfinite(value) and value > 0 for value in (sx, sy)):
        raise ObjectEditError("对象边界超出有效范围")
    offset = (1.0, 0.0, 0.0, 1.0, rect[0] - x0, rect[1] - y0)
    change = concat_matrix(scale_about(sx, sy, (x0, y0)), offset)
    return _transform(document, obj, change, "设置对象位置和尺寸")


def delete_object(document: PdfDocument, obj: PageObject) -> EditResult:
    """Delete exactly the selected occurrence and prune any proven unused resources."""
    with _operation(document, "删除对象"):
        page = _page(document, obj.page_no)
        parsed, current = _selected(page, obj, document.revision(obj.page_no))
        check = _PageCheck.capture(page)
        private = (
            _private_scopes(parsed) if any(paint.interleaved for paint in current.paints) else {}
        )
        changes = {_object_range(private, paint): () for paint in current.paints}
        removed = {paint.start: None for paint in current.paints if paint.kind in _IMAGES}
        names = {paint.name for paint in current.paints if paint.name is not None}
        region = current.visible_bbox or current.bbox
        _write_page(
            document,
            page,
            _rewritten(parsed.instructions, changes),
            check,
            (region,),
            _placements(parsed, removed),
            names,
        )
        return EditResult(region, pages=(obj.page_no,))


def _image_data(data: bytes) -> ImageData:
    try:
        return read_image(data)
    except ValueError as error:
        raise ObjectEditError(str(error)) from error


def _check_fit(fit: ImageFit) -> None:
    if fit not in ("fit", "fill", "stretch"):
        raise ObjectEditError("请选择适应、填充或拉伸图片")


def _fit_transform(ctm: Matrix6, image: ImageData, fit: ImageFit) -> Matrix6:
    if fit == "stretch":
        return IDENTITY_MATRIX
    width, height = hypot(*ctm[:2]), hypot(*ctm[2:4])
    if width == 0 or height == 0:
        raise ObjectEditError("现有图片的尺寸无效")
    ratio = image.width * height / (image.height * width)
    if not isfinite(ratio) or ratio <= 0:
        raise ObjectEditError("图片的宽高比超出有效范围")
    if (ratio >= 1.0) == (fit == "fit"):
        sx, sy = 1.0, 1.0 / ratio
    else:
        sx, sy = ratio, 1.0
    return scale_about(sx, sy, (0.5, 0.5))


def _draw_image(
    name: str, matrix: Matrix6, *, base: Matrix6 | None = None, crop: bool = False
) -> tuple[Instruction, ...]:
    parts = [_instruction("q")]
    if base is not None:
        parts.append(_cm(base))
    if crop:
        parts.extend((_instruction("re", 0, 0, 1, 1), _instruction("W"), _instruction("n")))
    if matrix != IDENTITY_MATRIX:
        parts.append(_cm(matrix))
    parts.extend((_instruction("Do", pikepdf.Name(f"/{name}")), _instruction("Q")))
    return tuple(parts)


def _editable_image(obj: PageObject) -> PaintObject:
    if obj.kind not in _IMAGES or len(obj.paints) != 1:
        raise ObjectEditError("请选择一个图片对象")
    return obj.paints[0]


def _nested_image_uses(
    pdf: pymupdf.Document,
    image: int,
    instructions: Sequence[Instruction],
    resources: pymupdf.mupdf.PdfObj,
    forms: dict[int, ParsedStream],
    active: frozenset[int] = frozenset(),
) -> Iterator[int]:
    xobjects = resources.pdf_dict_gets("XObject")
    for instruction in instructions:
        if str(instruction.operator) != "Do":
            continue
        reference = xobjects.pdf_dict_gets(str(instruction.operands[0])[1:])
        xref = reference.pdf_to_num()
        subtype = reference.pdf_dict_gets("Subtype").pdf_to_name()
        if subtype == "Image" and xref == image and active:
            yield xref
        if subtype != "Form":
            continue
        if xref <= 0 or xref in active or len(active) >= 32:
            raise ContentStreamError("无法安全追踪嵌套 Form 的图片")
        if xref not in forms:
            forms[xref] = parse_content_stream(pdf.xref_stream(xref))
        local = reference.pdf_dict_gets("Resources")
        yield from _nested_image_uses(
            pdf,
            image,
            forms[xref].instructions,
            resources if local.pdf_is_null() else local,
            forms,
            active | {xref},
        )


def _shared_targets(
    document: PdfDocument, xref: int
) -> tuple[ImageSharing, list[tuple[int, ParsedStream, tuple[PaintObject, ...]]]]:
    targets: list[tuple[int, ParsedStream, tuple[PaintObject, ...]]] = []
    direct = nested = 0
    safe = _document_edit_reason(document) is None
    forms: dict[int, ParsedStream] = {}
    mu = pymupdf.mupdf
    native = mu.pdf_document_from_fz_document(document._pdf.this)
    for page in document._pdf:
        try:
            # Resource enumeration is a quick prefilter. Only a confirmed Do contributes.
            if not any(entry[0] == xref for entry in page.get_images(full=True)):
                continue
            parsed, candidates = _read_page(page, document.revision(page.number))
            matching = tuple(
                paint
                for paint in parsed.objects
                if paint.kind == PaintKind.IMAGE and paint.xref == xref
            )
            direct += len(matching)
            if matching:
                editable = {item.paints[0].start for item in candidates if item.editable}
                safe &= all(paint.start in editable for paint in matching)
                targets.append((page.number, parsed, matching))
            page_dict = native.pdf_load_object(page.xref)
            resources = mu.pdf_dict_gets_inheritable(page_dict, "Resources")
            for _ in _nested_image_uses(document._pdf, xref, parsed.instructions, resources, forms):
                nested += 1
        except (ContentStreamError, ObjectEditError, RuntimeError, UnicodeError, mu.FzErrorBase):
            safe = False
    return ImageSharing(direct + nested, nested > 0, safe and bool(direct) and not nested), targets


def image_sharing(document: PdfDocument, obj: PageObject) -> ImageSharing:
    """Inspect image-use scope without writing any page or advancing the journal."""
    page = _page(document, obj.page_no)
    _, current = _selected(page, obj, document.revision(obj.page_no), editing=False)
    target = _editable_image(current)
    if target.xref is None:
        return ImageSharing(1, False, False)
    sharing, targets = _shared_targets(document, target.xref)
    if not any(index == page.number and target in paints for index, _, paints in targets):
        return replace(sharing, occurrences=max(sharing.occurrences, 1), can_replace_all=False)
    return sharing


def _replace_page_images(
    document: PdfDocument,
    page: pymupdf.Page,
    parsed: ParsedStream,
    targets: tuple[PaintObject, ...],
    xref: int,
    image: ImageData,
    fit: ImageFit,
) -> list[Rect]:
    check = _PageCheck.capture(page)
    name = bind_image(page, xref)
    display = pdf_to_display(page)
    changes: dict[_Span, Sequence[Instruction]] = {}
    placements: dict[int, _Placement] = {}
    regions: list[Rect] = []
    for paint in targets:
        matrix = _fit_transform(paint.ctm, image, fit)
        placement = concat_matrix(matrix, paint.ctm)
        old_box = transform_rect(_UNIT, concat_matrix(paint.ctm, display))
        new_box = transform_rect(_UNIT, concat_matrix(placement, display))
        old_visible, _ = _transformed_regions(page, paint, old_box, IDENTITY_MATRIX, None)
        visible, _ = _transformed_regions(page, paint, new_box, IDENTITY_MATRIX, None)
        if old_visible is not None:
            regions.append(old_visible)
        if fit == "fill" and visible is not None:
            visible = clip_display_rect(pymupdf.Rect(visible), pymupdf.Rect(old_box))
        if visible is not None:
            regions.append(visible)
        changes[paint.start, paint.stop] = _draw_image(name, matrix, crop=fit == "fill")
        placements[paint.start] = _Placement(PaintKind.IMAGE, xref, placement, visible is not None)
    instructions = _rewritten(parsed.instructions, changes)
    _write_page(
        document,
        page,
        instructions,
        check,
        regions,
        _placements(parsed, placements),
        {paint.name for paint in targets if paint.name is not None},
    )
    return regions


def replace_image(
    document: PdfDocument,
    obj: PageObject,
    data: bytes,
    *,
    fit: ImageFit = "fit",
    shared: bool = False,
) -> EditResult:
    """Replace one occurrence, or every confirmed top-level use of its shared image."""
    _check_fit(fit)
    image = _image_data(data)
    with _operation(document, "替换共享图片" if shared else "替换图片"):
        page = _page(document, obj.page_no)
        parsed, current = _selected(page, obj, document.revision(obj.page_no))
        target = _editable_image(current)
        if shared:
            if target.xref is None:
                raise ObjectEditError("内联图片没有共享资源，请选择只替换当前图片")
            sharing, pages = _shared_targets(document, target.xref)
            if sharing.has_nested_uses:
                raise ObjectEditError("共享图片仍在 Form 内使用，请选择只替换当前图片")
            if not sharing.can_replace_all:
                raise ObjectEditError("无法安全识别共享图片的所有绘制位置")
            if not any(index == page.number and target in paints for index, _, paints in pages):
                raise ObjectEditError("无法确认共享图片的绘制位置")
        else:
            pages = [(page.number, parsed, (target,))]
        xref = create_image(document._pdf, image)
        selected_regions: list[Rect] = []
        for page_no, stream, paints in pages:
            regions = _replace_page_images(
                document, _page(document, page_no), stream, paints, xref, image, fit
            )
            if page_no == obj.page_no:
                selected_regions = regions
        return EditResult(
            _regions_bounds(selected_regions, current.bbox), pages=tuple(row[0] for row in pages)
        )


def insert_image(
    document: PdfDocument, page_no: int, rect: Rect, data: bytes, *, fit: ImageFit = "fit"
) -> EditResult:
    """Append an image in a displayed page rectangle as one reversible action."""
    _check_fit(fit)
    if not all(isfinite(value) for value in rect) or rect[0] >= rect[2] or rect[1] >= rect[3]:
        raise ObjectEditError("请输入具有有效宽度和高度的图片框")
    image = _image_data(data)
    with _operation(document, "插入图片"):
        page = _page(document, page_no)
        if clip_display_rect(pymupdf.Rect(rect), page.rect) is None:
            raise ObjectEditError("图片框必须与页面相交")
        parsed = parse_page_contents(page)
        check = _PageCheck.capture(page)
        xref = create_image(page.parent, image)
        name = bind_image(page, xref)
        basis = image_placement_matrix(page, rect)
        matrix = _fit_transform(basis, image, fit)
        placement = concat_matrix(matrix, basis)
        bounds = transform_rect(_UNIT, concat_matrix(placement, pdf_to_display(page)))
        area = pymupdf.Rect(bounds)
        if fit == "fill":
            area &= pymupdf.Rect(rect)
        visible = clip_display_rect(area, page.rect)
        if visible is None:
            raise ObjectEditError("图片的可见部分未落在页面内")
        # The original page may leave its CTM or clipping path in effect. Give
        # the new overlay a clean initial graphics state regardless of its producer.
        instructions = (
            _instruction("q"),
            *parsed.instructions,
            _instruction("Q"),
            *_draw_image(name, matrix, base=basis, crop=fit == "fill"),
        )
        placement_check = _Placement(PaintKind.IMAGE, xref, placement, True)
        _write_page(
            document,
            page,
            instructions,
            check,
            (visible,),
            [*_placements(parsed, {}), placement_check],
        )
        warnings = ("图片超出页面的部分将被裁剪",) if not page.rect.contains(area) else ()
        return EditResult(visible, warnings, (page_no,))


def _extract_named_image(pdf: pymupdf.Document, xref: int) -> ExtractedImage:
    result = pdf.extract_image(xref)
    if not result or not result.get("image"):
        raise ObjectEditError("无法提取图片资源")
    mask = result.get("smask", 0)
    if not mask:
        return ExtractedImage(result["image"], result["ext"])
    # A soft mask is stored as a second stream. Combine it without lossy
    # recompression so the exported image retains its transparency.
    pixels = pymupdf.Pixmap(pdf, xref)
    if pixels.alpha:
        pixels = pymupdf.Pixmap(pixels, 0)
    if pixels.colorspace is not None and pixels.colorspace.n not in (1, 3):
        pixels = pymupdf.Pixmap(pymupdf.csRGB, pixels)
    alpha = pymupdf.Pixmap(pdf, mask)
    if (pixels.width, pixels.height) != (alpha.width, alpha.height):
        raise ObjectEditError("图片与软蒙版的尺寸不同，无法保真合并导出")
    rgba = pymupdf.Pixmap(pixels, alpha)
    return ExtractedImage(rgba.tobytes("png"), "png")


def _extract_inline_image(instruction: pikepdf.ContentStreamInlineImage) -> ExtractedImage:
    # pikepdf's inline convenience export sizes a temporary page to the image's
    # pixel dimensions. Externalize on a normal-size detached page so tiny and
    # large images can be extracted without changing the source or resampling.
    with pikepdf.Pdf.new() as scratch, BytesIO() as output:
        page = scratch.add_blank_page()
        page.Contents = pikepdf.Stream(scratch, serialize_content_stream((instruction,)))
        page.externalize_inline_images(min_size=0, shallow=True)
        resources = list(page.Resources.get("/XObject", {}).values())
        if len(resources) != 1:
            raise ObjectEditError("无法确认导出的内联图片数据")
        extension = pikepdf.PdfImage(resources[0]).extract_to(stream=output)
        return ExtractedImage(output.getvalue(), extension.lstrip("."))


def extract_image(document: PdfDocument, obj: PageObject) -> ExtractedImage:
    """Export one image as bytes, retaining the original encoding where possible."""
    page = _page(document, obj.page_no)
    parsed, current = _selected(page, obj, document.revision(obj.page_no), editing=False)
    paint = _editable_image(current)
    try:
        if paint.xref is not None:
            return _extract_named_image(page.parent, paint.xref)
        instruction = parsed.instructions[paint.start]
        if not isinstance(instruction, pikepdf.ContentStreamInlineImage):
            raise ObjectEditError("找不到内联图片数据")
        return _extract_inline_image(instruction)
    except ObjectEditError:
        raise
    except (
        OSError,
        RuntimeError,
        ValueError,
        pikepdf.PdfError,
        pikepdf.InvalidPdfImageError,
        pikepdf.NotExtractableError,
        pikepdf.UnsupportedImageTypeError,
        pymupdf.mupdf.FzErrorBase,
    ) as error:
        raise ObjectEditError(f"无法安全导出图片：{error}") from error
