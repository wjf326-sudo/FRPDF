"""Identify top-level page objects and cross-check their visible placement."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any, cast

import pymupdf

from frpdf.core.content_stream import (
    GraphicsScope,
    PaintKind,
    PaintObject,
    ParsedStream,
    _form_geometry,
    parse_page_contents,
)
from frpdf.core.geometry import (
    Matrix6,
    Rect,
    clip_display_rect,
    image_info_matrix,
    invert_matrix,
    pdf_to_display,
    transform_rect,
)

_IMAGE_KINDS = {PaintKind.IMAGE, PaintKind.INLINE_IMAGE}
_STROKE_OPERATORS = {"S", "s", "B", "B*", "b", "b*"}
_PATH_CONSTRUCTION = frozenset("m l c v y h re".split())
_PATH_TERMINATION = _STROKE_OPERATORS | {"f", "F", "f*", "n"}
_SCOPED_OPERATORS = (
    _PATH_CONSTRUCTION
    | _PATH_TERMINATION
    | frozenset("q Q cm W W* w J j M d ri i gs CS cs SC SCN sc scn G g RG rg K k Do".split())
    | {"INLINE IMAGE"}
)
_BOUNDS_TOLERANCE = 0.02
_BACKGROUND_SPAN = 0.98


@dataclass(frozen=True, slots=True)
class PageObject:
    """A drawable object tied to a page and revision, with display-space geometry."""

    page_no: int
    revision: int
    kind: PaintKind
    bbox: Rect
    visible_bbox: Rect | None
    paints: tuple[PaintObject, ...]
    xref: int | None = None
    is_background: bool = False
    reason: str | None = None

    @property
    def editable(self) -> bool:
        """Whether all selected paint instructions can be safely changed."""
        return self.reason is None


def _private_scopes(parsed: ParsedStream) -> dict[int, tuple[GraphicsScope, ...]]:
    if not parsed.scopes:
        return {}
    paint_by_scope: dict[int, PaintObject | None] = {}
    for paint in parsed.objects:
        for start in paint.scope_starts:
            paint_by_scope[start] = paint if start not in paint_by_scope else None

    path_open = text_open = False
    clear_boundaries = set()
    blocked = set(parsed.other_paints)
    for index, instruction in enumerate(parsed.instructions):
        op = str(instruction.operator)
        if op not in _SCOPED_OPERATORS:
            blocked.add(index)
        if op in _PATH_CONSTRUCTION:
            path_open = True
        elif op in _PATH_TERMINATION:
            path_open = False
        elif op == "BT":
            text_open = True
        elif op == "ET":
            text_open = False
        elif op in {"q", "Q"} and not path_open and not text_open:
            clear_boundaries.add(index)

    blocked_indexes = sorted(blocked)
    scopes: dict[int, list[GraphicsScope]] = {}
    for scope in parsed.scopes:
        paint = paint_by_scope.get(scope.start)
        if paint is None or scope.start not in clear_boundaries:
            continue
        end = scope.stop - 1
        first_blocked = bisect_right(blocked_indexes, scope.start)
        if (
            end not in clear_boundaries
            or not scope.start < paint.start < paint.stop <= end
            or (first_blocked < len(blocked_indexes) and blocked_indexes[first_blocked] < end)
        ):
            continue
        scopes.setdefault(paint.start, []).append(scope)
    return {start: tuple(entries) for start, entries in scopes.items()}


def _contains_clip(scope: GraphicsScope, start: int, stop: int) -> bool:
    return scope.start < start and stop < scope.stop


def _select_scope(
    scopes: tuple[GraphicsScope, ...], paint: PaintObject, require_clip: bool
) -> GraphicsScope | None:
    if not require_clip:
        return scopes[-1] if scopes else None
    return next(
        (
            scope
            for scope in scopes
            if any(_contains_clip(scope, clip.start, clip.stop) for clip in paint.clips)
        ),
        None,
    )


def private_paint_scope(
    parsed: ParsedStream, paint: PaintObject, *, require_clip: bool = False
) -> GraphicsScope | None:
    """Identify a complete graphics scope that paints only this object.

    With require_clip, return the outermost safe scope carrying an active clip;
    otherwise return the innermost safe scope for the paint itself.
    """
    return _select_scope(_private_scopes(parsed).get(paint.start, ()), paint, require_clip)


def _close_bounds(first: Sequence[float], second: Sequence[float]) -> bool:
    return all(abs(a - b) <= _BOUNDS_TOLERANCE for a, b in zip(first, second, strict=True))


def _unique_ordered_matches[T, U](
    expected: Sequence[T], observed: Sequence[U], matches: Callable[[T, U], bool]
) -> dict[int, int]:
    """Match unique positions in an ordered subsequence, allowing extra observed paints."""
    earliest = []
    cursor = 0
    for item in expected:
        while cursor < len(observed) and not matches(item, observed[cursor]):
            cursor += 1
        if cursor == len(observed):
            return {}
        earliest.append(cursor)
        cursor += 1

    unique = {}
    cursor = len(observed) - 1
    for index in reversed(range(len(expected))):
        while cursor > earliest[index] and not matches(expected[index], observed[cursor]):
            cursor -= 1
        if cursor == earliest[index]:
            unique[index] = cursor
        cursor -= 1
    return unique


def page_image_details(page: pymupdf.Page) -> list[dict[str, Any]]:
    """Read image placements in rotated display points without altering the page."""
    display_list = page.get_displaylist(annots=False)
    text_page = pymupdf.TextPage(display_list.get_textpage(pymupdf.TEXT_PRESERVE_IMAGES))
    return text_page.extractIMGINFO(hashes=False)


def _verified_images(
    page: pymupdf.Page, paints: tuple[PaintObject, ...], to_display: Matrix6
) -> set[int]:
    images = [paint for paint in paints if paint.kind in _IMAGE_KINDS and paint.bbox is not None]
    if not images:
        return set()
    expected = [
        (
            transform_rect(cast(Rect, paint.bbox), to_display),
            image_info_matrix(paint.ctm, to_display),
        )
        for paint in images
    ]
    info = page_image_details(page)

    def matches(placement: tuple[Rect, Matrix6], native: dict[str, Any]) -> bool:
        return _close_bounds(placement[0], native["bbox"]) and _close_bounds(
            placement[1], native["transform"]
        )

    return {images[index].start for index in _unique_ordered_matches(expected, info, matches)}


def _path_bounds(
    page: pymupdf.Page, parsed: ParsedStream, to_display: Matrix6
) -> dict[int, tuple[Rect, dict[str, Any]]]:
    paths = [paint for paint in parsed.objects if paint.kind is PaintKind.PATH and paint.bbox]
    if not paths:
        return {}
    drawings: list[dict[str, Any]] = []
    layer: list[tuple[str, Rect]] = []
    mu = pymupdf.mupdf
    for device in (
        pymupdf.JM_new_lineart_device_Device(drawings, False, None),
        pymupdf.JM_new_bbox_device(layer, False),
    ):
        try:
            mu.fz_run_page_contents(page.this, device, mu.FzMatrix(), mu.FzCookie())
        finally:
            mu.fz_close_device(device)
    for drawing in drawings:
        drawing["rect"] = pymupdf.Rect(drawing["rect"])

    def matches(expected: tuple[Rect, str], drawing: dict[str, Any]) -> bool:
        return expected[1] == drawing["type"] and _close_bounds(expected[0], drawing["rect"])

    expected = []
    for paint in paths:
        operator = str(parsed.instructions[paint.stop - 1].operator)
        kind = "s" if operator in {"S", "s"} else "fs" if operator in _STROKE_OPERATORS else "f"
        expected.append((transform_rect(cast(Rect, paint.bbox), to_display), kind))
    placements = {}
    for path_no, drawing_no in _unique_ordered_matches(expected, drawings, matches).items():
        drawing = drawings[drawing_no]
        seqno = drawing["seqno"]
        tags = {"f": ("fill-path",), "s": ("stroke-path",), "fs": ("fill-path", "stroke-path")}
        kinds = tags[drawing["type"]]
        painted = layer[seqno : seqno + len(kinds)]
        if tuple(tag for tag, _ in painted) == kinds:
            placements[paths[path_no].start] = (_union([rect for _, rect in painted]), drawing)
    return placements


def _union(rectangles: Sequence[Rect]) -> Rect:
    x0, y0, x1, y1 = zip(*rectangles, strict=True)
    return min(x0), min(y0), max(x1), max(y1)


def _reason(
    paint: PaintObject,
    image_verified: bool,
    stroke_verified: bool,
    scopes: tuple[GraphicsScope, ...],
) -> str | None:
    if paint.bbox is None or paint.kind is PaintKind.UNKNOWN_XOBJECT:
        return "无法确认对象的资源或位置"
    if paint.interleaved and not scopes:
        return "路径与其他绘制操作交错，不能单独编辑"
    if any(clip.operator == "Tr" for clip in paint.clips):
        return "对象受文字裁剪限制"
    clip_scope = _select_scope(scopes, paint, True)
    for clip in paint.clips:
        if clip.bbox is None or (
            not clip.rectangular
            and (clip_scope is None or not _contains_clip(clip_scope, clip.start, clip.stop))
        ):
            return "对象带有复杂裁剪，不能安全编辑"
    try:
        invert_matrix(paint.ctm)
    except ValueError:
        return "对象变换矩阵不可逆"
    if paint.kind in _IMAGE_KINDS and not image_verified:
        return "图片位置与原始页面绘制信息不一致"
    if not stroke_verified:
        return "无法确认图形描边的边界"
    return None


def _visible(
    bbox: Rect, page_bounds: pymupdf.Rect, paint: PaintObject, to_display: Matrix6
) -> Rect | None:
    area = pymupdf.Rect(bbox)
    for clip in paint.clips:
        if clip.bbox is not None:
            area &= pymupdf.Rect(transform_rect(clip.bbox, to_display))
    return clip_display_rect(area, page_bounds)


def _is_background(
    parsed: ParsedStream, paint: PaintObject, visible: Rect | None, page_bounds: pymupdf.Rect
) -> bool:
    if visible is None or (
        visible[2] - visible[0] < page_bounds.width * _BACKGROUND_SPAN
        or visible[3] - visible[1] < page_bounds.height * _BACKGROUND_SPAN
    ):
        return False
    a, b, c, d, _, _ = paint.ctm
    if not ((b == 0 and c == 0) or (a == 0 and d == 0)) or any(
        not clip.rectangular for clip in paint.clips
    ):
        return False
    if paint.kind in _IMAGE_KINDS:
        return True
    if paint.kind is not PaintKind.PATH:
        return False
    if str(parsed.instructions[paint.stop - 1].operator) not in {"f", "F", "f*"}:
        return False
    construction = tuple(
        op
        for instruction in parsed.instructions[paint.start : paint.stop - 1]
        if (op := str(instruction.operator)) in _PATH_CONSTRUCTION
    )
    return construction in (("re",), ("re", "h"))


def _degenerate_forms(page: pymupdf.Page, parsed: ParsedStream) -> set[int]:
    form_xrefs = {
        paint.xref
        for paint in parsed.objects
        if paint.kind is PaintKind.FORM and paint.xref is not None
    }
    if not form_xrefs:
        return set()
    pdf = pymupdf.mupdf.pdf_document_from_fz_document(page.parent.this)
    unavailable = set()
    for xref in form_xrefs:
        _, matrix = _form_geometry(pdf, xref)
        try:
            invert_matrix(matrix)
        except ValueError:
            unavailable.add(xref)
    return unavailable


def _inventory_objects(
    page: pymupdf.Page,
    parsed: ParsedStream,
    revision: int,
    to_display: Matrix6,
    verified: set[int],
    paths: dict[int, tuple[Rect, dict[str, Any]]],
) -> list[PageObject]:
    page_bounds = page.rect
    objects = []
    private_scopes = _private_scopes(parsed)
    degenerate_forms = _degenerate_forms(page, parsed)
    for paint in parsed.objects:
        rendered = paths.get(paint.start)
        if rendered is not None:
            bbox = rendered[0]
        elif paint.bbox is not None:
            bbox = transform_rect(paint.bbox, to_display)
        else:
            bbox = (0.0, 0.0, 0.0, 0.0)
        visible = _visible(bbox, page_bounds, paint, to_display)
        operator = str(parsed.instructions[paint.stop - 1].operator)
        stroke_verified = operator not in _STROKE_OPERATORS or rendered is not None
        reason = _reason(
            paint, paint.start in verified, stroke_verified, private_scopes.get(paint.start, ())
        )
        if paint.kind is PaintKind.FORM and paint.xref in degenerate_forms:
            reason = reason or "对象变换矩阵不可逆"
        if reason is None and visible is None:
            reason = "对象不在可见页面内"
        if paint.kind is PaintKind.IMAGE and paint.xref is not None:
            if page.parent.xref_get_key(paint.xref, "ImageMask")[1] == "true":
                reason = reason or "图像遮罩不能按普通图片编辑"
        objects.append(
            PageObject(
                page.number,
                revision,
                paint.kind,
                bbox,
                visible,
                (paint,),
                paint.xref,
                _is_background(parsed, paint, visible, page_bounds),
                reason,
            )
        )
    return objects


def _group_paths(
    page: pymupdf.Page, objects: list[PageObject], paths: dict[int, tuple[Rect, dict[str, Any]]]
) -> tuple[PageObject, ...]:
    candidates = [
        item
        for item in objects
        if item.kind is PaintKind.PATH and not item.is_background and item.paints[0].start in paths
    ]
    if len(candidates) < 2:
        return tuple(objects)
    drawings = [paths[item.paints[0].start][1] for item in candidates]
    clusters = page.cluster_drawings(drawings=drawings)
    groups: dict[int, list[PageObject]] = {}
    for item, drawing in zip(candidates, drawings, strict=True):
        memberships = [
            index for index, cluster in enumerate(clusters) if cluster.contains(drawing["rect"])
        ]
        if len(memberships) == 1:
            groups.setdefault(memberships[0], []).append(item)
    grouped = {}
    absorbed = set()
    for group in groups.values():
        clips = group[0].paints[0].clips
        if len(group) < 2 or any(
            not item.editable or item.paints[0].clips != clips for item in group
        ):
            continue
        grouped[group[0].paints[0].start] = replace(
            group[0],
            bbox=_union([item.bbox for item in group]),
            visible_bbox=_union([cast(Rect, item.visible_bbox) for item in group]),
            paints=tuple(item.paints[0] for item in group),
        )
        absorbed.update(item.paints[0].start for item in group[1:])
    return tuple(
        grouped.get(item.paints[0].start, item)
        for item in objects
        if item.paints[0].start not in absorbed
    )


def inspect_page(page: pymupdf.Page, revision: int) -> tuple[ParsedStream, tuple[PageObject, ...]]:
    """Parse and inventory page objects without modifying PDF data or its journal."""
    parsed = parse_page_contents(page)
    to_display = pdf_to_display(page)
    verified = _verified_images(page, parsed.objects, to_display)
    paths = _path_bounds(page, parsed, to_display)
    objects = _inventory_objects(page, parsed, revision, to_display, verified, paths)
    return parsed, _group_paths(page, objects, paths)
