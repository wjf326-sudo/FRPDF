"""Coordinate units shared by the page viewer and PDF engine."""

from collections.abc import Iterator
from contextlib import contextmanager
from math import isfinite

import pymupdf

type Rect = tuple[float, float, float, float]
type Matrix6 = tuple[float, float, float, float, float, float]

IDENTITY_MATRIX: Matrix6 = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
_IMAGE_AXIS_FLIP: Matrix6 = (1.0, 0.0, 0.0, -1.0, 0.0, 1.0)


def concat_matrix(left: Matrix6, right: Matrix6) -> Matrix6:
    """Compose two PDF matrices, applying ``left`` before ``right`` to row vectors."""
    a, b, c, d, e, f = left
    g, h, i, j, k, m = right
    return (
        a * g + b * i,
        a * h + b * j,
        c * g + d * i,
        c * h + d * j,
        e * g + f * i + k,
        e * h + f * j + m,
    )


def invert_matrix(matrix: Matrix6) -> Matrix6:
    """Invert a finite PDF affine transform or raise ValueError for a singular transform."""
    a, b, c, d, e, f = matrix
    determinant = a * d - b * c
    if not determinant or not isfinite(determinant):
        raise ValueError("对象变换矩阵不可逆")
    inverse = (
        d / determinant,
        -b / determinant,
        -c / determinant,
        a / determinant,
        (c * f - d * e) / determinant,
        (b * e - a * f) / determinant,
    )
    if not all(isfinite(value) for value in inverse):
        raise ValueError("对象变换矩阵超出有效范围")
    return inverse


def pdf_to_display(page: pymupdf.Page) -> Matrix6:
    """Map native PDF points to visible top-left coordinates with crop and rotation."""
    mu = pymupdf.mupdf
    matrix = mu.FzMatrix()
    mu.pdf_page_transform(page._pdf_page(), mu.FzRect(), matrix)
    return matrix.a, matrix.b, matrix.c, matrix.d, matrix.e, matrix.f


def display_rect_transform(page: pymupdf.Page, matrix: Matrix6) -> Matrix6:
    """Express a display-space affine transform in the page's native PDF space."""
    to_display = pdf_to_display(page)
    return concat_matrix(concat_matrix(to_display, matrix), invert_matrix(to_display))


def image_info_matrix(ctm: Matrix6, to_display: Matrix6) -> Matrix6:
    """Convert a PDF image placement to the renderer's top-left image transform."""
    return concat_matrix(concat_matrix(_IMAGE_AXIS_FLIP, ctm), to_display)


def image_placement_matrix(page: pymupdf.Page, rect: Rect) -> Matrix6:
    """Place an upright image into a rectangle expressed in displayed page points."""
    x0, y0, x1, y1 = rect
    to_display: Matrix6 = (x1 - x0, 0.0, 0.0, y1 - y0, x0, y0)
    return concat_matrix(
        concat_matrix(_IMAGE_AXIS_FLIP, to_display), invert_matrix(pdf_to_display(page))
    )


def scale_about(sx: float, sy: float, anchor: tuple[float, float]) -> Matrix6:
    """Scale independently on each axis while keeping the anchor fixed."""
    x, y = anchor
    return sx, 0.0, 0.0, sy, x * (1 - sx), y * (1 - sy)


def transform_point(point: tuple[float, float], matrix: Matrix6) -> tuple[float, float]:
    """Apply a PDF affine matrix to a point in its input coordinate space."""
    x, y = point
    a, b, c, d, e, f = matrix
    return a * x + c * y + e, b * x + d * y + f


def transform_rect(rect: Rect, matrix: Matrix6) -> Rect:
    """Return axis-aligned bounds of all four transformed rectangle corners."""
    x0, y0, x1, y1 = rect
    xs, ys = zip(
        *(transform_point((x, y), matrix) for x in (x0, x1) for y in (y0, y1)), strict=True
    )
    return min(xs), min(ys), max(xs), max(ys)


def display_scale(zoom: float, logical_dpi: float, pixel_ratio: float = 1.0) -> float:
    """Return display pixels per point, optionally counting physical device pixels."""
    return zoom * logical_dpi * pixel_ratio / 72.0


def clip_display_rect(rect: pymupdf.Rect, page_bounds: pymupdf.Rect) -> Rect | None:
    """Return the visible portion of a display-space rectangle in PDF points."""
    visible = rect & page_bounds
    if visible.is_empty or visible.is_infinite:
        return None
    return visible.x0, visible.y0, visible.x1, visible.y1


def edit_region_pixels(
    rect: Rect, page_rect: pymupdf.Rect, scale: float, pad: float = 2
) -> pymupdf.IRect:
    """Expand and clip a display-point edit rectangle, then map it to page pixels."""
    region = (pymupdf.Rect(rect) + (-pad, -pad, pad, pad)) & page_rect
    if region.is_empty:
        return pymupdf.IRect()
    x, y = page_rect.top_left
    return ((region + (-x, -y, -x, -y)) * pymupdf.Matrix(scale, scale)).irect


def display_to_pdf_matrix(page: pymupdf.Page) -> pymupdf.Matrix:
    """Map displayed page points to native PDF coordinates."""
    return page.derotation_matrix * ~page.transformation_matrix


def pdf_translation_for_display_delta(
    page: pymupdf.Page, delta: tuple[float, float]
) -> pymupdf.Matrix:
    """Turn a displayed displacement into a native PDF translation matrix."""
    inverse = display_to_pdf_matrix(page)
    origin = pymupdf.Point(0, 0) * inverse
    moved = pymupdf.Point(delta) * inverse - origin
    return pymupdf.Matrix(1, 0, 0, 1, moved.x, moved.y)


def donor_page_placement(
    target: pymupdf.Page, donor: pymupdf.Page
) -> tuple[pymupdf.Rect, pymupdf.Matrix]:
    """Return the donor's native page bounds and its mapping onto target display points."""
    donor_to_pdf = display_to_pdf_matrix(donor)
    return donor.rect * donor_to_pdf, ~donor_to_pdf * display_to_pdf_matrix(target)


@contextmanager
def full_page_for_text(page: pymupdf.Page) -> Iterator[pymupdf.Matrix]:
    """Temporarily use the unrotated full MediaBox, restoring the page on exit."""
    rotation, crop = page.rotation, page.cropbox
    if rotation:
        page.set_rotation(0)
    to_pdf = ~page.transformation_matrix
    change_crop = crop != page.mediabox
    try:
        if change_crop:
            page.set_cropbox(page.mediabox)
        yield to_pdf * page.transformation_matrix
    finally:
        if change_crop:
            page.set_cropbox(crop)
        if rotation:
            page.set_rotation(rotation)
