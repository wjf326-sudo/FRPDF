"""页面显示坐标与 PDF 内容流矩阵。

约定与 ``docs/PLAN.md`` 第 3.4、5.2 节一致：PDF 使用行向量，
``[x' y' 1] = [x y 1] × M``。``A @ B`` 表示先应用 A、再应用 B。
对象当前位置的 CTM 为 C、页面显示坐标中的用户变换为 T 时，
写在对象前面的矩阵是 ``X = C · T_pdf · C⁻¹``。
"""

from __future__ import annotations

import pymupdf

Rect = tuple[float, float, float, float]


class MatrixError(ValueError):
    """矩阵不可逆或页面对应关系无法确定。"""


class Matrix6:
    """PDF 六元仿射矩阵 ``(a, b, c, d, e, f)``。"""

    __slots__ = ("a", "b", "c", "d", "e", "f")

    def __init__(self, a: float, b: float, c: float, d: float, e: float, f: float) -> None:
        self.a = float(a)
        self.b = float(b)
        self.c = float(c)
        self.d = float(d)
        self.e = float(e)
        self.f = float(f)

    def __matmul__(self, other: Matrix6) -> Matrix6:
        """返回 ``self × other``，点先乘 self。"""
        return Matrix6(
            self.a * other.a + self.b * other.c,
            self.a * other.b + self.b * other.d,
            self.c * other.a + self.d * other.c,
            self.c * other.b + self.d * other.d,
            self.e * other.a + self.f * other.c + other.e,
            self.e * other.b + self.f * other.d + other.f,
        )

    def __iter__(self):
        yield self.a
        yield self.b
        yield self.c
        yield self.d
        yield self.e
        yield self.f

    def __repr__(self) -> str:
        values = ", ".join(f"{value:.6g}" for value in self)
        return f"Matrix6({values})"

    def apply(self, x: float, y: float) -> tuple[float, float]:
        """把点从当前用户空间变到父空间。"""
        return (
            self.a * x + self.c * y + self.e,
            self.b * x + self.d * y + self.f,
        )

    def inverse(self) -> Matrix6:
        """返回逆矩阵。"""
        determinant = self.a * self.d - self.b * self.c
        if abs(determinant) < 1e-12:
            raise MatrixError("矩阵不可逆")
        return Matrix6(
            self.d / determinant,
            -self.b / determinant,
            -self.c / determinant,
            self.a / determinant,
            (self.c * self.f - self.d * self.e) / determinant,
            (self.b * self.e - self.a * self.f) / determinant,
        )

    def as_tuple(self) -> tuple[float, float, float, float, float, float]:
        return (self.a, self.b, self.c, self.d, self.e, self.f)


IDENTITY = Matrix6(1, 0, 0, 1, 0, 0)
# get_image_info 把图片局部 (0, 0) 放在视觉左上角；PDF 的 (0, 0) 在左下角。
IMAGE_AXIS_FLIP = Matrix6(1, 0, 0, -1, 0, 1)


def translation(tx: float, ty: float) -> Matrix6:
    """返回平移矩阵。"""
    return Matrix6(1, 0, 0, 1, tx, ty)


def scaling(sx: float, sy: float) -> Matrix6:
    """返回以原点为中心的缩放矩阵。"""
    return Matrix6(sx, 0, 0, sy, 0, 0)


def scale_about(sx: float, sy: float, cx: float, cy: float) -> Matrix6:
    """返回绕 ``(cx, cy)`` 缩放的矩阵，点坐标与 cx、cy 同一空间。"""
    return translation(-cx, -cy) @ scaling(sx, sy) @ translation(cx, cy)


def pdf_page_matrix(page: pymupdf.Page) -> Matrix6:
    """返回 MuPDF ``pdf_page_transform``，包含 CropBox 和页面旋转。"""
    matrix = pymupdf.mupdf.FzMatrix()
    mediabox = pymupdf.mupdf.FzRect()
    pymupdf.mupdf.pdf_page_transform(page._pdf_page(), mediabox, matrix)
    return Matrix6(matrix.a, matrix.b, matrix.c, matrix.d, matrix.e, matrix.f)


def unrotated_display_matrix(page: pymupdf.Page) -> Matrix6:
    """PDF 用户空间到未旋转可见页坐标。

    ``get_image_info()`` 和文字 rawdict 都使用这套坐标：原点在 CropBox
    左上角，y 向下，不含 ``/Rotate``。PyMuPDF 在旋转不为 0 时会把
    ``page.transformation_matrix`` 换成不含 CropBox 平移的简化矩阵，
    因此这里用真实的页面矩阵右乘 ``derotation_matrix``。
    """
    return pdf_page_matrix(page) @ Matrix6(*page.derotation_matrix)


def user_to_pdf(page: pymupdf.Page, user: Matrix6) -> Matrix6:
    """把未旋转页面坐标中的变换换成 PDF 用户空间变换。"""
    display = unrotated_display_matrix(page)
    return display @ user @ display.inverse()


def object_matrix(ctm: Matrix6, user: Matrix6, page: pymupdf.Page) -> Matrix6:
    """返回插在对象前的 ``X = C · T · C⁻¹``。"""
    return ctm @ user_to_pdf(page, user) @ ctm.inverse()


def placed_image_matrix(ctm: Matrix6, page: pymupdf.Page) -> Matrix6:
    """预测 ``get_image_info(xrefs=True)`` 的 transform。"""
    return IMAGE_AXIS_FLIP @ ctm @ unrotated_display_matrix(page)


def bounds_of(points: list[tuple[float, float]]) -> Rect:
    """返回点集的轴对齐外框。"""
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    return (min(xs), min(ys), max(xs), max(ys))


def map_rect(rect: Rect, matrix: Matrix6) -> Rect:
    """用矩阵变换矩形四角并取外框。"""
    x0, y0, x1, y1 = rect
    return bounds_of(
        [matrix.apply(x, y) for x in (x0, x1) for y in (y0, y1)],
    )


def unit_bounds(matrix: Matrix6) -> Rect:
    """单位正方形经矩阵后的外框。"""
    return bounds_of([matrix.apply(x, y) for x in (0.0, 1.0) for y in (0.0, 1.0)])


def placement_bbox(ctm: Matrix6, page: pymupdf.Page) -> Rect:
    """图片放置矩形，坐标系与 ``get_image_info()`` 的 bbox 相同。"""
    return unit_bounds(ctm @ unrotated_display_matrix(page))


def intersect_rects(rects: list[Rect]) -> Rect | None:
    """返回轴对齐矩形的交集；空集返回 None。"""
    if not rects:
        return None
    left, top, right, bottom = rects[0]
    for other in rects[1:]:
        left, top = max(left, other[0]), max(top, other[1])
        right, bottom = min(right, other[2]), min(bottom, other[3])
    if left >= right or top >= bottom:
        return None
    return (left, top, right, bottom)


def union_rects(rects: list[Rect]) -> Rect | None:
    """返回外接矩形。"""
    usable = [rect for rect in rects if rect is not None]
    if not usable:
        return None
    return (
        min(rect[0] for rect in usable),
        min(rect[1] for rect in usable),
        max(rect[2] for rect in usable),
        max(rect[3] for rect in usable),
    )
